"""Publish editable copies of a tagged Google Slides reference.

Install google-auth-oauthlib and google-api-python-client. Enable the Drive and
Slides APIs and download a Desktop app OAuth client JSON. The full Drive scope
is required to read an existing reference and destination without a Drive Picker;
OAuth consent is not limited to files created by this application. Tokens are
stored locally and must be treated as secrets.
"""

import json
from io import BytesIO
import os
from pathlib import Path
import uuid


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


def _shape_texts(elements):
    for element in elements:
        if "shape" in element:
            yield "".join(
                part.get("textRun", {}).get("content", "")
                for part in element["shape"].get("text", {}).get("textElements", [])
            )
        yield from _shape_texts(element.get("elementGroup", {}).get("children", []))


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

    def publish(self, content, template_id, folder_id, name):
        """Create a new presentation; never mutate the original reference."""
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
            requests.extend({"deleteObject": {"objectId": page["objectId"]}}
                            for page in presentation["slides"])
            self.slides.presentations().batchUpdate(
                presentationId=copy_id, body={"requests": requests},
            ).execute()
            result = {"id": copy_id, "url": "https://docs.google.com/presentation/d/" + copy_id + "/edit"}
            if "evaluation" in content:
                saved = self.slides.presentations().get(presentationId=copy_id).execute()
                if len(saved.get("slides", [])) != len(content["slides"]):
                    raise ValueError("Saved slide count differs from the generated content.")
                for page, expected in zip(saved["slides"], content["slides"]):
                    expected_text = " ".join("\n".join(expected["lines"]).split())
                    actual_texts = [" ".join(text.split()) for text in _shape_texts(page.get("pageElements", []))]
                    if expected_text not in actual_texts:
                        raise ValueError("Saved slide lyrics differ from the verified source content.")
                from evaluation_reports.evaluation_pdf import render_report_pdf
                from evaluation_reports.evaluation_report import build_report, report_notes

                report = build_report(content, result, published_text_verified=True)
                from googleapiclient.http import MediaIoBaseUpload

                upload = MediaIoBaseUpload(
                    BytesIO(render_report_pdf(report)),
                    mimetype="application/pdf", resumable=False,
                )
                report_file = self.drive.files().create(
                    body={"name": name + " - evaluation.pdf", "parents": [folder_id],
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
