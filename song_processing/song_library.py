"""Read-only import of ProPresenter and PowerPoint lyrics from Google Drive.

This deliberately supports the field paths documented by the community 7.16
schema, not every ProPresenter format. No source file is changed or executed.
Schema: https://github.com/ChevM/ProPresenter-Proto/tree/HEAD/Proto%207.16
Only Presentation.cues -> Cue.actions -> Action.slide.presentation.base_slide
-> Slide.elements.element.text.rtf_data is read as lyrics. Notes, chart URLs,
stage layouts, document strings, and hidden/dynamically linked text are not lyrics.
Slide boundaries are retained; repeated identical slides are included only once.
Selected arrangement/group order comes first, followed by any remaining unique
stored content, so an arrangement cannot silently omit a verse from the library.

PowerPoint (.pptx/.pptm) decks are read from slide XML in presentation order.
Visible text boxes are lyrics; speaker notes, hidden slides, and slide-number,
date, and footer placeholders are not. Slides holding only pictures are rejected
as image-based, matching the ProPresenter rule.

Requires striprtf>=0.0.29,<0.1. The local JSON cache contains song data only.
"""

import hashlib
import io
import json
import os
import re
import tempfile
import zipfile
import zlib
from collections import deque
from pathlib import Path
from xml.etree import ElementTree

_CACHE_VERSION = 2
_FOLDER_MIME = "application/vnd.google-apps.folder"


def _varint(data, offset):
    value = 0
    for index in range(10):
        if offset >= len(data):
            raise ValueError("Truncated protobuf varint")
        byte = data[offset]
        offset += 1
        if index == 9 and byte > 1:
            raise ValueError("Oversized protobuf varint")
        value |= (byte & 127) << (7 * index)
        if not byte & 128:
            return value, offset
    raise ValueError("Oversized protobuf varint")


def _fields(data):
    """Decode one message; do not recursively interpret arbitrary byte strings."""
    result = {}
    offset = 0
    while offset < len(data):
        tag, offset = _varint(data, offset)
        number, wire = tag >> 3, tag & 7
        if not 0 < number < 2**29:
            raise ValueError("Invalid protobuf field number")
        if wire == 0:
            value, offset = _varint(data, offset)
        elif wire in (1, 2, 5):
            if wire == 2:
                length, offset = _varint(data, offset)
            else:
                length = 8 if wire == 1 else 4
            end = offset + length
            if end > len(data):
                raise ValueError("Truncated protobuf field")
            value = data[offset:end]
            offset = end
        else:
            raise ValueError("Unsupported protobuf wire type")
        result.setdefault(number, []).append((wire, value))
    return result


def _values(message, number, wire=2):
    values = message.get(number, ())
    if any(kind != wire for kind, _ in values):
        raise ValueError("Unexpected protobuf field type")
    return [value for _, value in values]


def _one(message, number, default=b"", wire=2):
    values = _values(message, number, wire)
    return values[-1] if values else default


def _text(message, number):
    try:
        return _one(message, number).decode("utf-8")
    except UnicodeDecodeError:
        raise ValueError("Invalid protobuf UTF-8 text") from None


def _uuid(data):
    return _text(_fields(data), 1) if data else ""


def _rtf_lines(data):
    try:
        from striprtf.striprtf import rtf_to_text
    except ImportError:
        raise ValueError("RTF import requires striprtf>=0.0.29,<0.1") from None
    if not data.lstrip().startswith(b"{\\rtf"):
        raise ValueError("Audience text is not supported RTF")
    if re.search(rb"\\bin\d", data):
        raise ValueError("Binary RTF audience text is unsupported")
    # striprtf is a converter, not a validator: reject incomplete groups rather
    # than silently indexing a truncated lyric. Escaped braces are literal text.
    depth = 0
    offset = 0
    while offset < len(data):
        byte = data[offset]
        if byte == 92:
            offset += 2
            if offset > len(data):
                raise ValueError("Truncated RTF escape")
            continue
        if byte == 123:
            depth += 1
        elif byte == 125:
            depth -= 1
            if depth < 0:
                raise ValueError("Unbalanced RTF groups")
        elif depth == 0 and not chr(byte).isspace():
            raise ValueError("Text outside RTF document")
        offset += 1
    if depth:
        raise ValueError("Unbalanced RTF groups")
    try:
        try:
            source = data.decode("utf-8")
        except UnicodeDecodeError:
            codepage = re.search(rb"\\ansicpg(\d+)", data)
            encoding = "cp" + codepage.group(1).decode("ascii") if codepage else "cp1252"
            source = data.decode(encoding)
        text = rtf_to_text(source, errors="strict")
        # RTF encodes supplementary characters as signed UTF-16 surrogate pairs.
        # striprtf returns those code units separately; combine without losing
        # real Unicode, and reject lone surrogates rather than caching bad text.
        text = text.encode("utf-16-le", errors="surrogatepass").decode("utf-16-le")
    except (UnicodeError, LookupError, ValueError, IndexError):
        raise ValueError("Malformed or unsupported RTF audience text") from None
    lines = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    while lines and lines[-1] == "":
        lines.pop()
    return lines


def _cue_slides(cue):
    slides = []
    for action_data in _values(cue, 10):
        action = _fields(action_data)
        slide_data = _one(action, 23)
        if not slide_data:
            continue
        action_type = _one(action, 9, 0, wire=0)
        if action_type not in (0, 11):
            continue
        presentation_data = _one(_fields(slide_data), 2)
        if not presentation_data:
            continue  # A PropSlide is not an audience presentation slide.
        presentation = _fields(presentation_data)
        base = _fields(_one(presentation, 1))
        lines = []
        media_paths = []
        for element_data in _values(base, 1):
            element = _fields(element_data)
            graphics = _fields(_one(element, 1))
            if _one(graphics, 16, 0, wire=0):
                continue
            fill = _fields(_one(graphics, 9))
            media = _fields(_one(fill, 3))
            url = _fields(_one(media, 2))
            media_path = _text(url, 1)
            if media_path:
                media_paths.append(media_path)
            text_data = _one(graphics, 13)
            if not text_data:
                continue
            # Data-linked text is an operator/chart/timer/etc. placeholder,
            # not reliable stored audience lyrics. Visibility links alone do
            # not replace the text, so retain those elements.
            links = [_fields(value) for value in _values(element, 6)]
            if any(any(number != 9 for number in link) for link in links):
                continue
            text = _fields(text_data)
            rtf = _one(text, 5)
            if rtf:
                lines.extend(_rtf_lines(rtf))
        if any(line.strip() for line in lines):
            slides.append(lines)
        elif media_paths:
            raise ValueError(
                "Image-based audience slide has no editable lyrics; provide the "
                "referenced media or a text lyric export: " + media_paths[0]
            )
    return slides


def parse_pro(data, filename=""):
    """Return {'title', 'slides', 'warnings'} or reject unsupported/bad input.

    This is a bounded-path protobuf reader, not a generic string scraper. Missing
    arrangement/group references reject the document instead of dropping verses.
    A stale selected-arrangement UUID with no arrangements (seen in real files)
    is harmless: cue groups remain authoritative in that case.
    """
    if not isinstance(data, bytes):
        raise ValueError("ProPresenter data must be bytes")
    presentation = _fields(data)
    title = _text(presentation, 3).strip() or Path(filename).stem
    cues = []
    cue_by_id = {}
    for raw in _values(presentation, 13):
        cue = _fields(raw)
        identifier = _uuid(_one(cue, 1))
        if identifier and identifier in cue_by_id:
            raise ValueError("Duplicate cue identifier")
        item = (identifier, _cue_slides(cue))
        cues.append(item)
        if identifier:
            cue_by_id[identifier] = item

    groups = []
    group_by_id = {}
    for raw in _values(presentation, 12):
        group = _fields(raw)
        identifier = _uuid(_one(_fields(_one(group, 1)), 1))
        members = [_uuid(value) for value in _values(group, 2)]
        if any(member not in cue_by_id for member in members):
            raise ValueError("Cue group refers to missing cue")
        if identifier and identifier in group_by_id:
            raise ValueError("Duplicate group identifier")
        groups.append(members)
        if identifier:
            group_by_id[identifier] = members

    arrangements = {}
    for raw in _values(presentation, 11):
        arrangement = _fields(raw)
        identifier = _uuid(_one(arrangement, 1))
        members = [_uuid(value) for value in _values(arrangement, 3)]
        if not identifier or identifier in arrangements:
            raise ValueError("Missing or duplicate arrangement identifier")
        if any(member not in group_by_id for member in members):
            raise ValueError("Arrangement refers to missing cue group")
        arrangements[identifier] = members
    selected = _uuid(_one(presentation, 10))
    if selected and arrangements:
        if selected not in arrangements:
            raise ValueError("Selected arrangement is missing")
        ordered_groups = [group_by_id[value] for value in arrangements[selected]]
    else:
        ordered_groups = groups
    ordered_cues = [cue_by_id[value] for group in ordered_groups for value in group]
    warnings = []
    if groups or arrangements:
        referenced = {identifier for identifier, _ in ordered_cues if identifier}
        unreferenced = sum(bool(slides) and (not identifier or identifier not in referenced)
                           for identifier, slides in cues)
        if unreferenced:
            warnings.append(
                f"Included {unreferenced} stored lyric cue(s) outside the selected arrangement/group order; "
                "their original cue order is used to preserve the entire stored song."
            )
    ordered_cues.extend(cues)  # Preserve unique verses excluded by arrangements.
    slides = []
    seen = set()
    for _, cue_slides in ordered_cues:
        for lines in cue_slides:
            key = tuple(lines)
            if key not in seen:
                seen.add(key)
                slides.append(lines)
    if not slides:
        raise ValueError("No supported audience lyric slides found")
    return {"title": title, "slides": slides, "warnings": warnings}


_PPTX_EXTENSIONS = (".pptx", ".pptm")
_SUPPORTED_EXTENSIONS = (".pro", *_PPTX_EXTENSIONS)
_PML = "{http://schemas.openxmlformats.org/presentationml/2006/main}"
_DML = "{http://schemas.openxmlformats.org/drawingml/2006/main}"
_REL = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}"
_PKG_REL = "{http://schemas.openxmlformats.org/package/2006/relationships}"
_NON_LYRIC_PLACEHOLDERS = {"sldNum", "dt", "ftr", "hdr"}
_MAX_XML_BYTES = 20_000_000
_TITLE_PREFIX = re.compile(r"^\s*#?\s*\d+\s*[-–.:)]*\s*")


def _pptx_xml(archive, name):
    """Parse one package part; any damaged or missing part rejects the deck."""
    try:
        info = archive.getinfo(name)
        if info.file_size > _MAX_XML_BYTES:
            raise ValueError("Oversized PowerPoint slide content")
        return ElementTree.fromstring(archive.read(info))
    except (KeyError, zipfile.BadZipFile, zlib.error, EOFError, RuntimeError,
            NotImplementedError, ElementTree.ParseError):
        raise ValueError(f"PowerPoint part {name} is missing or unreadable") from None


def _pptx_title(filename):
    """'#134- My Jesus, I Love Thee [Autosaved].pptx' -> 'My Jesus, I Love Thee'."""
    stem = Path(filename).stem.replace("[Autosaved]", "")
    return " ".join(_TITLE_PREFIX.sub("", stem).split()) or Path(filename).stem


def _pptx_slide_lines(root):
    lines = []
    for shape in root.iter(_PML + "sp"):
        placeholder = shape.find(f"{_PML}nvSpPr/{_PML}nvPr/{_PML}ph")
        if placeholder is not None and placeholder.get("type") in _NON_LYRIC_PLACEHOLDERS:
            continue
        body = shape.find(_PML + "txBody")
        if body is None:
            continue
        for paragraph in body.iter(_DML + "p"):
            current = [""]
            for child in paragraph:
                if child.tag in (_DML + "r", _DML + "fld"):
                    current[-1] += "".join(text.text or "" for text in child.iter(_DML + "t"))
                elif child.tag == _DML + "br":
                    current.append("")
            lines.extend(" ".join(line.replace("\v", " ").split()) for line in current)
    return [line for line in lines if line]


def parse_pptx(data, filename=""):
    """Return {'title', 'slides', 'warnings'} from a PowerPoint deck, or reject it."""
    if not isinstance(data, bytes):
        raise ValueError("PowerPoint data must be bytes")
    try:
        archive = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile:
        raise ValueError("Not a readable PowerPoint (.pptx) file") from None
    presentation = _pptx_xml(archive, "ppt/presentation.xml")
    relations = _pptx_xml(archive, "ppt/_rels/presentation.xml.rels")
    targets = {rel.get("Id"): rel.get("Target", "") for rel in relations.iter(_PKG_REL + "Relationship")}
    slides = []
    seen = set()
    hidden = 0
    # Presentation order comes from sldIdLst, not slide file numbering.
    for slide_id in presentation.iter(_PML + "sldId"):
        target = targets.get(slide_id.get(_REL + "id"), "")
        name = "ppt/" + target.lstrip("/").removeprefix("ppt/")
        root = _pptx_xml(archive, name)
        if root.get("show") == "0":
            hidden += 1
            continue
        lines = _pptx_slide_lines(root)
        if not lines:
            if next(root.iter(_PML + "pic"), None) is not None:
                raise ValueError("Image-based audience slide has no editable lyrics; provide "
                                 "a version with typed lyric text")
            continue
        key = tuple(lines)
        if key not in seen:
            seen.add(key)
            slides.append(lines)
    if not slides:
        raise ValueError("No supported audience lyric slides found")
    warnings = [f"Skipped {hidden} hidden slide(s)."] if hidden else []
    return {"title": _pptx_title(filename), "slides": slides, "warnings": warnings}


def parse_song_file(data, filename):
    """Dispatch by extension; callers only list supported extensions."""
    if filename.casefold().endswith(_PPTX_EXTENSIONS):
        return parse_pptx(data, filename)
    return parse_pro(data, filename)


def _valid_record(record):
    return (
        isinstance(record, dict)
        and all(isinstance(record.get(key), str) for key in ("id", "name", "modified_time", "title"))
        and isinstance(record.get("warnings", []), list)
        and all(isinstance(warning, str) for warning in record.get("warnings", []))
        and isinstance(record.get("slides"), list)
        and bool(record["slides"])
        and all(
            isinstance(slide, list) and bool(slide)
            and all(isinstance(line, str) for line in slide)
            and any(line.strip() for line in slide)
            for slide in record["slides"]
        )
    )


def _read_cache(path, folder_id, warnings):
    if not path.exists():
        return {}
    try:
        cache = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(cache, dict) or cache.get("version") != _CACHE_VERSION or cache.get("folder_id") != folder_id:
            raise ValueError
        entries = cache["entries"]
        if not isinstance(entries, dict):
            raise ValueError
        for identifier, entry in entries.items():
            if not isinstance(identifier, str) or not isinstance(entry, dict):
                raise ValueError
            if not isinstance(entry.get("modified_time"), str):
                raise ValueError
            if "record" in entry:
                if not _valid_record(entry["record"]) or entry["record"]["id"] != identifier:
                    raise ValueError
            elif not isinstance(entry.get("error"), str):
                raise ValueError
        return entries
    except (OSError, ValueError, KeyError, TypeError, UnicodeError):
        warnings.append("Song-library cache is unreadable, incompatible, or corrupted; rebuilding from Drive.")
        return {}


def _save_cache(path, folder_id, entries, warnings):
    temporary = None
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, prefix=path.name + ".",
                                         suffix=".tmp", delete=False) as handle:
            temporary = Path(handle.name)
            json.dump({"version": _CACHE_VERSION, "folder_id": folder_id, "entries": entries}, handle,
                      ensure_ascii=False)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
    except (OSError, ValueError):
        warnings.append("Cannot atomically save song-library cache; check cache-path permissions.")
    finally:
        if temporary is not None:
            try:
                temporary.unlink(missing_ok=True)
            except OSError:
                pass


def load_library(drive, folder_id, cache_path):
    """Discover every nested folder/page and import supported song files.

    Reuse unchanged file-ID/modifiedTime cache entries (including parse failures).
    Listing/download failures are explicit warnings, never successful empty songs.
    A fresh discovery removes deleted files. Only Drive list/get_media calls are
    issued; no writes, source downloads to disk, or credential caching occur.
    """
    from google.auth.exceptions import GoogleAuthError
    from googleapiclient.errors import HttpError
    from httplib2 import HttpLib2Error

    remote_errors = (OSError, HttpError, HttpLib2Error, GoogleAuthError)
    if not isinstance(folder_id, str) or not folder_id.strip():
        raise ValueError("A Google Drive song-library folder ID is required")
    warnings = []
    cache_path = Path(cache_path)
    cached = _read_cache(cache_path, folder_id, warnings)
    folders = deque([folder_id])
    visited = set()
    documents = {}
    complete_listing = True
    service = drive.files()
    while folders:
        current = folders.popleft()
        if current in visited:
            continue
        visited.add(current)
        token = None
        tokens = set()
        escaped = current.replace("\\", "\\\\").replace("'", "\\'")
        while True:
            try:
                response = service.list(
                    q=f"'{escaped}' in parents and trashed = false",
                    spaces="drive", pageSize=1000, pageToken=token,
                    fields="incompleteSearch,nextPageToken,files(id,name,mimeType,modifiedTime)",
                    supportsAllDrives=True, includeItemsFromAllDrives=True,
                ).execute()
                if not isinstance(response, dict) or not isinstance(response.get("files", []), list):
                    raise ValueError
                if response.get("incompleteSearch"):
                    complete_listing = False
                    warnings.append(f"Drive reported an incomplete search for song folder {current}; "
                                    "library may be incomplete.")
                for item in response.get("files", []):
                    if not isinstance(item, dict) or not all(isinstance(item.get(key), str) and item[key]
                                                             for key in ("id", "name", "mimeType")):
                        raise ValueError
                    if item["mimeType"] == _FOLDER_MIME:
                        folders.append(item["id"])
                    elif item["name"].startswith("~$"):
                        continue  # Office "owner" lock file left by an open document, not a song.
                    elif item["name"].casefold().endswith(_SUPPORTED_EXTENSIONS):
                        if not isinstance(item.get("modifiedTime"), str) or not item["modifiedTime"]:
                            warnings.append(f"Excluded {item['name']} ({item['id']}): missing Drive modifiedTime.")
                        else:
                            documents[item["id"]] = item
                    else:
                        warnings.append(f"Excluded {item['name']} ({item['id']}): unsupported song-library format.")
                token = response.get("nextPageToken")
                if not token:
                    break
                if not isinstance(token, str) or token in tokens:
                    raise ValueError
                tokens.add(token)
            except (*remote_errors, ValueError) as error:
                complete_listing = False
                warnings.append(f"Could not completely list Drive song folder {current} ({type(error).__name__}); "
                                "library may be incomplete.")
                break
    entries = {}
    songs = []
    for identifier, item in sorted(documents.items(), key=lambda pair: (pair[1]["name"].casefold(), pair[0])):
        stamp = item["modifiedTime"]
        prior = cached.get(identifier)
        if prior and prior["modified_time"] == stamp:
            entry = prior.copy()
            if "record" in entry:
                entry["record"] = dict(entry["record"], name=item["name"], modified_time=stamp)
        else:
            try:
                data = service.get_media(fileId=identifier, supportsAllDrives=True).execute()
            except remote_errors as error:
                warnings.append(
                    f"Could not read {item['name']} ({identifier}, {type(error).__name__}); excluded until next sync.")
                continue
            try:
                parsed = parse_song_file(data, item["name"])
                record = dict(parsed, id=identifier, name=item["name"], modified_time=stamp)
                entry = {"modified_time": stamp, "record": record}
            except ValueError as error:
                entry = {"modified_time": stamp, "error": str(error)}
        entries[identifier] = entry
        if "record" in entry:
            songs.append(entry["record"])
            warnings.extend(
                f"{item['name']} ({identifier}): {warning}"
                for warning in entry["record"].get("warnings", [])
            )
        else:
            warnings.append(f"Excluded {item['name']} ({identifier}): {entry['error']}.")
    # A failed listing proves neither deletion nor freshness. Keep old entries
    # only on disk for reuse after access returns, never in the current result.
    cache_entries = entries if complete_listing else {**cached, **entries}
    _save_cache(cache_path, folder_id, cache_entries, warnings)
    fingerprint_data = json.dumps({"version": _CACHE_VERSION, "folder_id": folder_id, "entries": entries},
                                  sort_keys=True, ensure_ascii=False).encode("utf-8")
    return {"songs": songs, "warnings": warnings, "fingerprint": hashlib.sha256(fingerprint_data).hexdigest()}
