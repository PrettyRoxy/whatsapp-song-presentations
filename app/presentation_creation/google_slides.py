"""Publish editable copies of a tagged Google Slides reference.

Install google-auth-oauthlib and google-api-python-client. Enable the Drive and
Slides APIs and download a Desktop app OAuth client JSON. The full Drive scope
is required to read an existing reference and destination without a Drive Picker;
OAuth consent is not limited to files created by this application. Tokens are
stored locally and must be treated as secrets.
"""

import json
import math
import os
import uuid
from datetime import datetime, timedelta
from io import BytesIO
from pathlib import Path

from app.presentation_creation.presentation_history import deck_records
from app.presentation_creation.service_date import folder_date, folder_name
from app.rules import slide_rules

SCOPES = (
    "https://www.googleapis.com/auth/drive",
    "https://www.googleapis.com/auth/presentations",
)
SLIDES_MIME = "application/vnd.google-apps.presentation"
FOLDER_MIME = "application/vnd.google-apps.folder"


def connect_google(credentials_path, token_path):
    """Authorize a desktop user, persist refresh credentials, and build clients."""
    credentials_path = Path(credentials_path)
    token_path = Path(token_path)
    if not credentials_path.is_file():
        raise ValueError(
            "Google OAuth credentials are missing. Download a Desktop app OAuth "
            "client JSON from Google Cloud, save it as credentials.json or use --credentials PATH."
        )
    try:
        from google.auth.transport.requests import Request
        from google.oauth2.credentials import Credentials
        from google_auth_oauthlib.flow import InstalledAppFlow
        from googleapiclient.discovery import build
    except ImportError:
        raise ValueError(
            "Google integration dependencies are missing. Install them with: "
            "python -m pip install google-auth-oauthlib google-api-python-client"
        ) from None

    try:
        configuration = json.loads(credentials_path.read_text(encoding="utf-8"))
        if "installed" not in configuration:
            raise ValueError
    except (OSError, ValueError, TypeError):
        raise ValueError("Google credentials must be a valid Desktop app OAuth client JSON.") from None

    credentials = None
    if token_path.is_file():
        try:
            credentials = Credentials.from_authorized_user_file(str(token_path))
        except (OSError, ValueError, TypeError):
            raise ValueError(
                "The saved Google token cannot be read. Remove it and authorize again."
            ) from None
        if not credentials.has_scopes(SCOPES):
            credentials = None
    try:
        if credentials and credentials.expired and credentials.refresh_token:
            credentials.refresh(Request())
        if not credentials or not credentials.valid:
            if os.environ.get("SONG_RUNNER_UNATTENDED") == "1":
                raise ValueError("Background publishing requires existing Google authorization.")
            flow = InstalledAppFlow.from_client_config(configuration, scopes=SCOPES)
            # Headless POSIX (e.g. a container shell): print the sign-in URL
            # instead of trying to launch a browser.
            headless = os.name != "nt" and not os.environ.get("DISPLAY")
            credentials = flow.run_local_server(
                port=0, access_type="offline", prompt="consent", open_browser=not headless)
        if not credentials.refresh_token:
            raise ValueError(
                "Google did not issue a refresh token. Revoke this app's access in "
                "your Google account and authorize again."
            )
    except ValueError:
        if os.environ.get("SONG_RUNNER_UNATTENDED") == "1":
            raise ValueError(
                "Unattended Google authorization failed. Stop the worker and complete "
                "Google sign-in in a foreground publish before retrying this job."
            ) from None
        raise ValueError(
            "Google authorization failed. Check the Desktop OAuth client, enabled "
            "Drive/Slides APIs, and OAuth consent/test-user settings; authorize again."
        ) from None
    except Exception:
        raise ValueError(
            "Google authorization or token refresh failed. Check connectivity and "
            "account access; if access was revoked, remove the token file and authorize again."
        ) from None

    temporary = token_path.with_name(token_path.name + "." + uuid.uuid4().hex + ".tmp")
    try:
        token_path.parent.mkdir(parents=True, exist_ok=True)
        descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(descriptor, "w", encoding="utf-8") as token_file:
            token_file.write(credentials.to_json())
        os.replace(temporary, token_path)
    except OSError:
        raise ValueError("Cannot securely save the Google token; check token-path permissions.") from None
    finally:
        if temporary.exists():
            temporary.unlink()
    try:
        return GoogleSlidesPublisher(
            build("drive", "v3", credentials=credentials, cache_discovery=False),
            build("slides", "v1", credentials=credentials, cache_discovery=False),
        )
    except Exception:
        raise ValueError("Cannot initialize Google Drive/Slides clients; check API access and connectivity.") from None


DEFAULT_FONT_PT = 28.0
PAST_FOLDER = "Past Services"
OLDER = " (older, edited)"
PUBLISH_TIME = timedelta(minutes=2)  # A deck changed later than this was changed by a person.
# A line of n characters at size f is about n * CHAR_WIDTH * f wide (fitted to the
# choir's reference decks, bold and centred), and each row takes f * LINE_SPACING
# (measured on the template's font; tighter spacing ran text off the slide).
CHAR_WIDTH = 0.48
LINE_SPACING = 1.2
INSET_PT = 7.2  # Slides' default text inset on each side.
EMU_PER_PT = 12700


def fit_font_size(lines, box_height_pt, box_width_pt=None):
    """Largest size (0.5pt steps, within the slide rules) at which the lines, wrapped to the box
    width, fill the box height without overflowing; None when the box is unknown."""
    if not lines or not box_height_pt or box_height_pt <= 0:
        return None
    height = box_height_pt - 2 * INSET_PT
    width = box_width_pt - 2 * INSET_PT if box_width_pt else None
    size, smallest = float(slide_rules()["largest_text"]), float(slide_rules()["smallest_text"])
    while size > smallest:
        rows = sum(max(1, math.ceil(len(line) * CHAR_WIDTH * size / width)) if width else 1
                   for line in lines)
        if rows * size * LINE_SPACING <= height:
            return size
        size -= 0.5
    return smallest


def _shapes(elements):
    for element in elements:
        if "shape" in element:
            yield element
        yield from _shapes(element.get("elementGroup", {}).get("children", []))


def _text_of(element):
    return "".join(
        part.get("textRun", {}).get("content", "")
        for part in element["shape"].get("text", {}).get("textElements", [])
    )


def _shape_texts(elements):
    for element in _shapes(elements):
        yield _text_of(element)


def _box_height_pt(element, axis="height"):
    height = element.get("size", {}).get(axis, {})
    magnitude = height.get("magnitude")
    if not magnitude:
        return None
    unit = height.get("unit", "EMU")
    if unit == "EMU":
        points = magnitude / EMU_PER_PT
    elif unit == "PT":
        points = magnitude
    else:
        return None
    scale = element.get("transform", {}).get("scaleY" if axis == "height" else "scaleX", 1)
    return points * (scale if scale else 1)


def _base_font_pt(element):
    for part in element["shape"].get("text", {}).get("textElements", []):
        size = part.get("textRun", {}).get("style", {}).get("fontSize", {})
        if size.get("magnitude") and size.get("unit", "PT") == "PT":
            return float(size["magnitude"])
    return DEFAULT_FONT_PT


def _lyrics_box(presentation):
    """Return (box height in pt or None, box width in pt or None, base font pt) of the {{LYRICS}} shape."""
    for page in presentation.get("slides", []):
        for element in _shapes(page.get("pageElements", [])):
            if "{{LYRICS}}" in _text_of(element):
                return _box_height_pt(element), _box_height_pt(element, "width"), _base_font_pt(element)
    return None, None, DEFAULT_FONT_PT


def _lyrics_page(presentation):
    pages = presentation.get("slides", [])
    matches = [page for page in pages if any(
        "{{LYRICS}}" in text for text in _shape_texts(page.get("pageElements", []))
    )]
    if len(matches) != 1:
        raise ValueError(
            "The reference must have exactly one slide containing {{LYRICS}} in a text shape "
            "(grouped shapes are supported). Optional tags are {{SECTION}} and {{TITLE}}."
        )
    return matches[0]["objectId"]


class GoogleSlidesPublisher:
    def __init__(self, drive, slides):
        self.drive = drive
        self.slides = slides

    def find_subfolder(self, parent_id, name):
        """ID of the folder called `name` inside `parent_id`, or None."""
        def quoted(value):
            return "'" + value.replace("\\", "\\\\").replace("'", "\\'") + "'"
        found = self.drive.files().list(
            q=(f"name = {quoted(name)} and {quoted(parent_id)} in parents and "
               f"mimeType = '{FOLDER_MIME}' and trashed = false"),
            fields="files(id)", pageSize=1, orderBy="createdTime",
            supportsAllDrives=True, includeItemsFromAllDrives=True,
        ).execute().get("files", [])
        return found[0]["id"] if found else None

    def subfolder(self, parent_id, name):
        """ID of the folder called `name` inside `parent_id`, creating it if missing.

        An existing folder with that exact name (made by the app or by hand) is
        reused, so every version for a service lands in the same place.
        """
        found = self.find_subfolder(parent_id, name)
        if found:
            return found
        created = self.drive.files().create(
            body={"name": name, "mimeType": FOLDER_MIME, "parents": [parent_id]},
            fields="id", supportsAllDrives=True,
        ).execute()
        return created["id"]

    def past_folder(self, root_id, day):
        """Where services of that year go once they are over: Past Services/2026."""
        return self.subfolder(self.subfolder(root_id, PAST_FOLDER), str(day.year))

    def service_folder(self, root_id, day, today):
        """The service's folder: at the top until its day is over, then in Past Services."""
        found = self.find_subfolder(root_id, folder_name(day))
        if found:
            return found
        return self.subfolder(self.past_folder(root_id, day) if day < today else root_id, folder_name(day))

    def move_past_services(self, root_id, today):
        """Move service folders whose day is over into Past Services; returns their names.

        Only folders named like "12-27-2026 Sunday Service" are touched.
        """
        folders, page = [], None
        while True:
            answer = self.drive.files().list(
                q=f"'{root_id}' in parents and mimeType = '{FOLDER_MIME}' and trashed = false",
                fields="nextPageToken,files(id,name)", pageSize=200, pageToken=page,
                supportsAllDrives=True, includeItemsFromAllDrives=True).execute()
            folders += answer.get("files", [])
            page = answer.get("nextPageToken")
            if not page:
                break
        moved = []
        for folder in folders:
            day = folder_date(folder["name"])
            if day is None or day >= today:
                continue
            target = self.past_folder(root_id, day)
            if self.find_subfolder(target, folder["name"]):
                continue  # Two folders for one service: leave both for a person to sort out.
            self.drive.files().update(fileId=folder["id"], addParents=target, removeParents=root_id,
                                      fields="id", supportsAllDrives=True).execute()
            moved.append(folder["name"])
        return moved

    def is_unedited(self, deck_id, content):
        """True only when a published deck is surely as it was made: no change after
        publishing finished, and the same words on the same slides."""
        deck = self.drive.files().get(
            fileId=deck_id, fields="createdTime,modifiedTime", supportsAllDrives=True).execute()
        created, modified = (datetime.fromisoformat(deck[key]) for key in ("createdTime", "modifiedTime"))
        if modified - created > PUBLISH_TIME:
            return False
        pages = self.slides.presentations().get(presentationId=deck_id).execute().get("slides", [])
        return len(pages) == len(content["slides"]) and all(
            " ".join(" ".join(slide["lines"]).split()) in
            [" ".join(text.split()) for text in _shape_texts(page.get("pageElements", []))]
            for page, slide in zip(pages, content["slides"], strict=True))

    def _mark_older(self, file_id):
        """Add OLDER to a file's name, keeping its last-changed time."""
        file = self.drive.files().get(fileId=file_id, fields="name,modifiedTime", supportsAllDrives=True).execute()
        if OLDER not in file["name"]:
            stem, dash, report = file["name"].partition(" - evaluation")
            self.drive.files().update(
                fileId=file_id, body={"name": stem + OLDER + dash + report, "modifiedTime": file["modifiedTime"]},
                supportsAllDrives=True).execute()

    def trash_old_decks(self, records):
        """Move earlier versions and their reports to the Drive trash unless edited.
        An edited one is kept, marked in its name so it is not taken for the new deck.

        Returns (number trashed, links kept because they were edited or unreadable).
        """
        trashed, kept = 0, []
        for record in [deck for saved in records for deck in deck_records(saved)]:
            old = record["presentation"]
            try:
                state = self.drive.files().get(
                    fileId=old["id"], fields="trashed", supportsAllDrives=True).execute()
                if state.get("trashed"):
                    continue
                if not self.is_unedited(old["id"], record["content"]):
                    self._mark_older(old["id"])
                    if old.get("report_id"):
                        self._mark_older(old["report_id"])
                    kept.append(old["url"])
                    continue
                for file_id in (old["id"], old.get("report_id")):
                    if file_id:
                        self.drive.files().update(
                            fileId=file_id, body={"trashed": True}, supportsAllDrives=True).execute()
                trashed += 1
            except Exception as error:
                # A deck deleted by hand is simply gone; anything else is left alone.
                if getattr(getattr(error, "resp", None), "status", None) != 404:
                    kept.append(old["url"])
        return trashed, kept

    def publish_each(self, parts, template_id, folder_id, reports_folder=None):
        """One black deck with its own report for each (name, content), or none at all."""
        decks = []
        try:
            for name, content in parts:
                deck = self.publish(content, template_id, folder_id, name, reports_folder, black=True)
                decks.append({**deck, "name": name, "slides": len(content["slides"])})
        except Exception as error:
            left = []
            for identifier in [deck.get(key) for deck in decks for key in ("id", "report_id")]:
                try:
                    if identifier:
                        self.drive.files().delete(fileId=identifier, supportsAllDrives=True).execute()
                except Exception:
                    left.append(identifier)
            if left:
                raise ValueError(f"{error} Remove these incomplete files manually: {', '.join(left)}") from None
            raise
        return {"id": decks[0]["id"], "url": decks[0]["url"], "decks": decks}

    def publish(self, content, template_id, folder_id, name, reports_folder=None, black=False):
        """Create a new presentation; never mutate the original reference.

        reports_folder: name of a folder beside the deck for its PDF report.
        black: white text on a black background instead of the reference's colours.
        """
        copy_id = None
        report_id = None
        try:
            folder = self.drive.files().get(
                fileId=folder_id, fields="id,mimeType,trashed,capabilities(canAddChildren)",
                supportsAllDrives=True,
            ).execute()
            if (folder.get("trashed") or folder.get("mimeType") != FOLDER_MIME
                    or not folder.get("capabilities", {}).get("canAddChildren")):
                raise ValueError("The destination must be a nontrashed Google Drive folder you can write to.")
            template = self.drive.files().get(
                fileId=template_id, fields="id,mimeType,trashed,capabilities(canEdit)",
                supportsAllDrives=True,
            ).execute()
            if (template.get("trashed") or template.get("mimeType") != SLIDES_MIME
                    or not template.get("capabilities", {}).get("canEdit")):
                raise ValueError(
                    "The reference must be an editable, nontrashed Google Slides presentation. "
                    "Convert a .pptx to Google Slides first and use the converted presentation ID."
                )
            source = self.slides.presentations().get(presentationId=template_id).execute()
            _lyrics_page(source)  # Reject invalid references before creating any copy.
            if not content.get("slides"):
                raise ValueError("Cannot publish a presentation without slide content.")
            copied = self.drive.files().copy(
                fileId=template_id, body={"name": name, "parents": [folder_id]},
                fields="id", supportsAllDrives=True,
            ).execute()
            copy_id = copied["id"]
            presentation = self.slides.presentations().get(presentationId=copy_id).execute()
            lyrics_id = _lyrics_page(presentation)
            box_height, box_width, base_font = _lyrics_box(presentation)
            requests = []
            new_pages = []
            # Duplicates are inserted after the reference; reverse creation keeps
            # the final pages in content order, as required by Slides positioning.
            for slide in reversed(content["slides"]):
                page_id = "lyrics_" + uuid.uuid4().hex
                new_pages.insert(0, page_id)
                requests.append({"duplicateObject": {
                    "objectId": lyrics_id, "objectIds": {lyrics_id: page_id},
                }})
                values = {
                    "{{LYRICS}}": "\n".join(slide["lines"]),
                    "{{SECTION}}": slide["section"],
                    "{{TITLE}}": content["title"],
                }
                # Rename template tags before inserting text containing literal tags.
                sentinels = {tag: "tag_" + uuid.uuid4().hex for tag in values}
                for replacements in (sentinels, {sentinels[tag]: value for tag, value in values.items()}):
                    for tag, value in replacements.items():
                        requests.append({"replaceAllText": {
                            "containsText": {"text": tag, "matchCase": True},
                            "replaceText": value, "pageObjectIds": [page_id],
                        }})
            requests.append({"updateSlidesPosition": {
                "slideObjectIds": new_pages, "insertionIndex": 0,
            }})
            if black:
                requests.extend({"updatePageProperties": {
                    "objectId": page_id, "fields": "pageBackgroundFill.solidFill.color",
                    "pageProperties": {"pageBackgroundFill": {"solidFill": {"color": {"rgbColor": {}}}}},
                }} for page_id in new_pages)
            requests.extend({"deleteObject": {"objectId": page["objectId"]}}
                            for page in presentation["slides"])
            self.slides.presentations().batchUpdate(
                presentationId=copy_id, body={"requests": requests},
            ).execute()
            result = {"id": copy_id, "url": "https://docs.google.com/presentation/d/" + copy_id + "/edit"}
            saved = None
            if box_height or black or "evaluation" in content:
                saved = self.slides.presentations().get(presentationId=copy_id).execute()
            if black:
                white = {"opaqueColor": {"rgbColor": {"red": 1, "green": 1, "blue": 1}}}
                self.slides.presentations().batchUpdate(presentationId=copy_id, body={"requests": [
                    {"updateTextStyle": {"objectId": element["objectId"], "textRange": {"type": "ALL"},
                                         "style": {"foregroundColor": white}, "fields": "foregroundColor"}}
                    for page in saved["slides"] for element in _shapes(page.get("pageElements", []))
                    if _text_of(element).strip()]}).execute()
            if box_height:
                # Slides API cannot autofit text: size each slide to fill its box,
                # larger for a few lines and smaller for a long verse.
                font_requests = []
                for page, slide in zip(saved.get("slides", []), content["slides"], strict=False):
                    size = fit_font_size(slide["lines"], box_height, box_width)
                    if size is None or size == base_font:
                        continue
                    expected_text = " ".join("\n".join(slide["lines"]).split())
                    target = next((element for element in _shapes(page.get("pageElements", []))
                                   if " ".join(_text_of(element).split()) == expected_text), None)
                    if target is not None:
                        font_requests.append({"updateTextStyle": {
                            "objectId": target["objectId"], "textRange": {"type": "ALL"},
                            "style": {"fontSize": {"magnitude": size, "unit": "PT"}},
                            "fields": "fontSize",
                        }})
                if font_requests:
                    self.slides.presentations().batchUpdate(
                        presentationId=copy_id, body={"requests": font_requests},
                    ).execute()
            if "evaluation" in content:
                if len(saved.get("slides", [])) != len(content["slides"]):
                    raise ValueError("Saved slide count differs from the generated content.")
                for page, expected in zip(saved["slides"], content["slides"], strict=False):
                    expected_text = " ".join("\n".join(expected["lines"]).split())
                    actual_texts = [" ".join(text.split()) for text in _shape_texts(page.get("pageElements", []))]
                    if expected_text not in actual_texts:
                        raise ValueError("Saved slide lyrics differ from the verified source content.")
                from app.evaluation_reports.evaluation_pdf import render_report_pdf
                from app.evaluation_reports.evaluation_report import build_report, report_notes

                report = build_report(content, result, published_text_verified=True)
                from googleapiclient.http import MediaIoBaseUpload

                upload = MediaIoBaseUpload(
                    BytesIO(render_report_pdf(report)),
                    mimetype="application/pdf", resumable=False,
                )
                report_file = self.drive.files().create(
                    body={"name": name + " - evaluation.pdf",
                          "parents": [self.subfolder(folder_id, reports_folder) if reports_folder else folder_id],
                          "mimeType": "application/pdf"},
                    media_body=upload, fields="id", supportsAllDrives=True,
                ).execute()
                report_id = report_file["id"]
                report_url = "https://drive.google.com/file/d/" + report_id + "/view"
                warnings = content.get("warnings", [])
                notes_id = saved["slides"][0].get("slideProperties", {}).get(
                    "notesPage", {}).get("notesProperties", {}).get("speakerNotesObjectId")
                if not notes_id:
                    raise ValueError("Cannot attach the evaluation report to the presentation's speaker notes.")
                note = report_notes(report, report_url)
                self.slides.presentations().batchUpdate(
                    presentationId=copy_id,
                    body={"requests": [{"insertText": {
                        "objectId": notes_id, "insertionIndex": 0, "text": note + "\n\n",
                    }}]},
                ).execute()
                result.update({"report_id": report_id, "report_url": report_url,
                               "warning_count": len(warnings)})
            return result
        except Exception as error:
            orphans = []
            for identifier in (report_id, copy_id):
                if identifier:
                    try:
                        self.drive.files().delete(fileId=identifier, supportsAllDrives=True).execute()
                    except Exception:
                        orphans.append(identifier)
            if orphans:
                raise ValueError(
                    "Publishing failed and cleanup could not delete incomplete output. "
                    "Remove these orphan files manually: " + ", ".join(orphans)
                ) from None
            if isinstance(error, ValueError):
                raise error from None
            raise ValueError(
                "Google Slides publishing failed. Check template/folder IDs, account permissions, "
                "enabled Drive/Slides APIs, and connectivity. No original presentation was modified."
            ) from None
