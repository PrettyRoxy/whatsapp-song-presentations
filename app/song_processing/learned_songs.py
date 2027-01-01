"""Sync completed and corrected songs with Drive and keep a private local mirror."""

import json
import os
import re
import tempfile
from difflib import SequenceMatcher
from pathlib import Path

from app.presentation_creation.presentation_history import deck_records
from app.song_processing.hymn_format import without_format_lines
from app.song_processing.song_memory import SongMemory

_VERSION = 2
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
    if not isinstance(state, dict) or state.get("version") not in (1, _VERSION):
        return {"version": _VERSION, "songs": [], "decks": {}}, []
    return state, []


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


def _lyric_box(page, published):
    """The page's lyric box lines and whether its notes say [song complete]."""
    published_words = set(_words(" ".join(published)))
    texts = list(_slide_text(page))
    if not texts:
        return None, False
    # The lyric box is the shape sharing the most words with what was published.
    lines = max(texts, key=lambda lines: (len(set(_words(" ".join(lines))) & published_words),
                                          len(" ".join(lines))))
    notes = page.get("slideProperties", {}).get("notesPage", {})
    confirmed = any(line.casefold() == "[song complete]" for block in _slide_text(notes) for line in block)
    return lines, confirmed


def _learned_lines(page, published, *, matched=False):
    """Keep a strong connection to the original song when a lyric box is edited."""
    lines, confirmed = _lyric_box(page, published)
    if lines is None:
        return None
    return _decide(lines, published, confirmed, matched)


def _decide(lines, published, confirmed, matched):
    published_words = _words(" ".join(published))
    words = _words(" ".join(lines))
    if confirmed and published_words and _contains(words, published_words):
        return lines
    if words == published_words or not words:
        return None
    if matched:
        # Accept spelling fixes, including same-length edits, but not truncated songs.
        if len(words) < len(published_words) * .95:
            return None
        if SequenceMatcher(None, published_words, words, autojunk=False).ratio() >= .8:
            return lines
        return None
    # Ignore a typo fix, annotation, or added repeat on an incomplete excerpt.
    if (len(words) < len(published_words) + 5 or len(lines) <= len(published)
            or len(set(words) - set(published_words)) < 3):
        return None
    if not published_words or not _contains(words, published_words):
        return None
    return lines


def song_groups(slides):
    """Consecutive slides of one song (a song now spans one slide per verse)."""
    groups = []
    for index, slide in enumerate(slides):
        source = slide.get("source")
        if source:
            key = ("source", source.get("id"), slide.get("section", ""))
        elif "entry_index" in slide:
            key = ("entry", slide["entry_index"])
        else:
            continue
        if groups and groups[-1]["key"] == key and groups[-1]["indices"][-1] == index - 1:
            groups[-1]["indices"].append(index)
        else:
            groups.append({"key": key, "indices": [index]})
    return groups


def _read_corrections(memory, content, pages, deck_id, modified):
    if len(pages) != len(content["slides"]):
        return
    for group in song_groups(content["slides"]):
        slides = [content["slides"][index] for index in group["indices"]]
        boxes = [_lyric_box(pages[index], slide["lines"]) for index, slide in zip(group["indices"], slides,
                                                                                   strict=True)]
        if any(lines is None for lines, _ in boxes):
            continue
        source = slides[0].get("source")
        # Headings and an added Amen come from the hymn rules; they are never lyrics.
        supplied = [line for slide in slides for line in without_format_lines(slide["lines"], slide)]
        stanzas = []
        for slide, (box, _) in zip(slides, boxes, strict=True):
            box = without_format_lines(box, slide)
            if slide.get("continues") and stanzas:
                stanzas[-1].extend(box)  # a chorus on its own slide belongs to its verse
            else:
                stanzas.append(list(box))
        edited = [line for stanza in stanzas for line in stanza]
        lines = _decide(edited, supplied, any(confirmed for _, confirmed in boxes), bool(source))
        if lines is None:
            continue
        if not source:
            title = _ENTRY_NUMBER.sub("", supplied[0]).strip()
            source = {"id": f"learned:{deck_id}:{group['indices'][0]}", "title": title, "name": title}
        # Remember each slide as a verse so the song is shown the same way next time.
        memory.remember({k: v for k, v in source.items() if k not in ("stanzas", "chorus")}, lines,
                        corrected_at=modified, stanzas=stanzas)


def sync_memory(records, drive, slides_api, path, folder=None):
    """Load Drive first, recover pending local changes and check recent published slides."""
    memory = SongMemory(drive, folder)
    state, warnings = _load(path)
    memory.warnings.extend(warnings)
    if state.get("folder") not in (None, folder):
        state = {}
    if state.get("version") == 1:
        for song in state.get("songs", []):
            memory.remember(song, [line for part in song["slides"] for line in part],
                            corrected_at=song.get("modified_time") or "0000")
        state = {}
    elif not memory.songs and (not memory.writable or not memory.remote):
        memory.songs = state.get("songs", [])
    elif state.get("pending"):
        for song in state.get("songs", []):
            source = {**song, "id": song["sources"][0]}
            memory.remember(source, [line for part in song["slides"] for line in part],
                            corrected_at=song["modified_time"], stanzas=song["slides"], chorus=song.get("chorus"))
    seen = state.get("decks", {}) if memory.songs or not folder else {}
    decks = []
    for record in records:
        content = record["content"]
        if not content.get("evaluation"):
            continue
        memory.capture(content)
        if content.get("generation_profile") == "library-song-expansion-v3":
            continue  # Individual slides may contain just one stanza.
        decks.extend(deck_records(record))
    for record in decks:
        content, deck_id = record["content"], record["presentation"]["id"]
        try:
            deck = drive.files().get(fileId=deck_id, fields="id,name,modifiedTime,trashed",
                                     supportsAllDrives=True).execute()
            modified = deck["modifiedTime"]
            if deck.get("trashed") or seen.get(deck_id) == modified:
                continue
            pages = slides_api.presentations().get(presentationId=deck_id).execute()["slides"]
        except Exception:
            memory.warnings.append("An earlier deck could not be checked for corrections.")
            continue
        _read_corrections(memory, content, pages, deck_id, modified)
        seen[deck_id] = modified
    memory.seen = seen
    save_memory(memory, path)
    return memory


def save_memory(memory, path):
    memory.save()
    try:
        _save(path, {"version": _VERSION, "folder": memory.folder, "songs": memory.songs,
                     "decks": memory.seen, "pending": bool(memory.folder and not memory.writable)})
    except OSError:
        memory.warnings.append("Could not save the local song memory cache.")


def learn_from_decks(records, drive, slides_api, path):
    """Local-only mode for offline callers."""
    memory = sync_memory(records, drive, slides_api, path)
    return {"songs": memory.songs, "warnings": memory.warnings, "fingerprint": memory.fingerprint("")}
