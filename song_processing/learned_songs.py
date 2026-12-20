"""Learn complete songs from decks a person corrected in Google Slides.

When a song could not be completed (no library match) or was completed from the
online lyrics database, its slide is flagged in the report. If someone then
types the full lyrics into that slide in Drive, the next run reads the slide
back and stores it here as a library song, so the same song is filled in
automatically from then on. Only slides that still contain the posted lines
are learned, so a slide replaced with a different song is ignored.

State is one JSON file: {"version", "songs": [library records], "decks":
{presentation ID: Drive modifiedTime last read}}. Unchanged decks are skipped.
"""

import hashlib
import json
import os
import re
import tempfile
from pathlib import Path

_VERSION = 1
_WORD = re.compile(r"[^\W_]+", re.UNICODE)
_ENTRY_NUMBER = re.compile(r"^\s*\d+\s*[.)]\s*")


def _words(text):
    return [word.casefold() for word in _WORD.findall(text)]


def _contains(haystack, needle):
    return any(haystack[i:i + len(needle)] == needle for i in range(len(haystack) - len(needle) + 1))


def _load(path):
    try:
        state = json.loads(Path(path).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {"version": _VERSION, "songs": [], "decks": {}}, []
    except (OSError, ValueError):
        return {"version": _VERSION, "songs": [], "decks": {}}, [
            "Learned songs file is unreadable; starting it again from corrected decks."]
    if not isinstance(state, dict) or state.get("version") != _VERSION:
        return {"version": _VERSION, "songs": [], "decks": {}}, []
    return {"version": _VERSION, "songs": list(state.get("songs") or []),
            "decks": dict(state.get("decks") or {})}, []


def _save(path, state):
    path = Path(path)
    descriptor, temporary = tempfile.mkstemp(dir=path.parent, prefix=path.name, suffix=".tmp")
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            json.dump(state, handle, ensure_ascii=False, indent=1)
        os.replace(temporary, path)
    except BaseException:
        Path(temporary).unlink(missing_ok=True)
        raise


def _slide_text(page):
    """Each text shape on a page as a list of lines (Slides line breaks included)."""
    def shapes(elements):
        for element in elements:
            if "shape" in element:
                yield element
            yield from shapes(element.get("elementGroup", {}).get("children", []))

    for element in shapes(page.get("pageElements", [])):
        text = "".join(part.get("textRun", {}).get("content", "")
                       for part in element["shape"].get("text", {}).get("textElements", []))
        lines = [line.strip() for line in text.replace("\x0b", "\n").splitlines() if line.strip()]
        if lines:
            yield lines


def _flagged(content):
    """(entry index, slide position, posted lines) for songs a person may complete."""
    slides = content.get("slides", [])
    for entry in (content.get("evaluation") or {}).get("entries", []):
        index = entry.get("entry_index")
        reason = str(entry.get("reason", ""))
        if entry.get("status") == "unresolved" and "ambiguous" not in reason and "conflict" not in reason:
            position = next((i for i, slide in enumerate(slides) if slide.get("entry_index") == index), None)
        elif entry.get("origin") == "online":
            position = next((i for i, slide in enumerate(slides)
                             if (slide.get("source") or {}).get("id") == entry.get("source_id")), None)
        else:
            continue
        if position is not None:
            yield index, position, entry.get("supplied_lines") or slides[position]["lines"]


def _learned_lines(page, published, supplied):
    """The corrected lyrics on one page, or None if this slide was not completed."""
    published_words = _words(" ".join(published))
    texts = list(_slide_text(page))
    if not texts:
        return None
    # The lyric box is the shape sharing the most words with what was published.
    lines = max(texts, key=lambda lines: (len(set(_words(" ".join(lines))) & set(published_words)),
                                          len(" ".join(lines))))
    words = _words(" ".join(lines))
    if len(words) <= len(published_words) or words == published_words:
        return None
    lyric_lines = [_words(_ENTRY_NUMBER.sub("", line)) for line in supplied]
    longest = max(lyric_lines, key=len, default=[])
    # Keep the posted words: a slide rewritten as another song is not learned.
    if len(longest) >= 3 and not _contains(words, longest):
        return None
    return lines


def learn_from_decks(records, drive, slides_api, path):
    """Read corrected flagged slides from recent decks; return the learned library.

    ``records`` are presentation-history records ({"content", "presentation"}).
    Returns {"songs", "warnings", "fingerprint"} in the song_library format.
    """
    state, warnings = _load(path)
    songs = {song["key"]: song for song in state["songs"] if isinstance(song, dict) and song.get("key")}
    changed = bool(warnings)
    for record in records:
        content, deck_id = record["content"], record["presentation"]["id"]
        flagged = list(_flagged(content))
        if not flagged:
            continue
        try:
            deck = drive.files().get(fileId=deck_id, fields="id,name,modifiedTime,trashed",
                                     supportsAllDrives=True).execute()
        except Exception:
            continue  # Deleted or unshared decks have nothing left to learn.
        modified = deck.get("modifiedTime", "")
        if deck.get("trashed") or state["decks"].get(deck_id) == modified:
            continue
        try:
            pages = slides_api.presentations().get(presentationId=deck_id).execute().get("slides", [])
        except Exception:
            warnings.append(f"Could not read '{deck.get('name', deck_id)}' to learn corrected songs.")
            continue
        state["decks"][deck_id] = modified
        changed = True
        if len(pages) != len(content.get("slides", [])):
            continue  # Slides were added or removed; positions no longer line up.
        for index, position, supplied in flagged:
            lines = _learned_lines(pages[position], content["slides"][position]["lines"], supplied)
            if lines is None:
                continue
            title = _ENTRY_NUMBER.sub("", supplied[0]).strip() if supplied else lines[0]
            key = " ".join(_words(title)) or " ".join(_words(lines[0]))
            if key in songs and songs[key].get("modified_time", "") > modified:
                continue
            songs[key] = {"id": f"learned:{deck_id}:{index}", "key": key, "title": title,
                          "title_verified": True, "name": f"{title} (corrected in '{deck.get('name', '')}')",
                          "slides": [lines], "modified_time": modified, "origin": "learned"}
    state["songs"] = sorted(songs.values(), key=lambda song: song["key"])
    if changed:
        try:
            _save(path, state)
        except OSError:
            warnings.append("Could not save learned songs; they will be learned again next time.")
    fingerprint = hashlib.sha256(json.dumps(state["songs"], sort_keys=True).encode("utf-8")).hexdigest()
    return {"songs": state["songs"], "warnings": warnings, "fingerprint": fingerprint}
