"""One canonical song per record, persisted in a single Drive file by the queue worker."""

import hashlib
import json
from difflib import SequenceMatcher
from io import BytesIO

from app.song_processing.song_enrichment import TITLE_GUESSES, _key, _lyric_tokens, is_propresenter, same_song

FILE_NAME = "Song Memory.json"
_CHECKS = ("source_fidelity", "completeness", "order_preserved", "repeats_preserved")


def _words(song):
    return tuple(_lyric_tokens(line for stanza in song["slides"] for line in stanza))


def _encode(songs):
    return json.dumps({"format": "choir-song-memory-v1", "songs": songs},
                      ensure_ascii=False, sort_keys=True, indent=2).encode("utf-8")


def _similar(left, right):
    if left == right:
        return True
    if min(len(left), len(right)) < 12:
        return False
    matcher = SequenceMatcher(None, left, right, autojunk=False)
    return matcher.real_quick_ratio() >= .94 and matcher.quick_ratio() >= .94 and matcher.ratio() >= .94


class SongMemory:
    """A single writer. Refuse ambiguous files or external changes instead of overwriting."""

    def __init__(self, drive=None, folder=None):
        self.drive = drive
        self.folder = folder
        self.songs = []
        self.seen = {}
        self.warnings = []
        self.remote = None
        self.original = None
        self.writable = bool(folder)
        if folder:
            try:
                self.remote = self._find()
                if self.remote:
                    raw = drive.files().get_media(fileId=self.remote["id"], supportsAllDrives=True).execute()
                    data = json.loads(raw)
                    if data["format"] != "choir-song-memory-v1" or not isinstance(data["songs"], list):
                        raise ValueError
                    ids, lyrics = set(), set()
                    for song in data["songs"]:
                        words = _words(song)
                        if (not song["id"].startswith("memory:") or not words
                                or song["id"] in ids or words in lyrics
                                or not isinstance(song["slides"], list) or not song["slides"]
                                or not all(isinstance(stanza, list) and stanza for stanza in song["slides"])
                                or not isinstance(song.get("chorus", 0), int)
                                or not isinstance(song["sources"], list) or not song["sources"]
                                or not isinstance(song["aliases"], list)
                                or not all(isinstance(item, str) for item in (
                                    song["title"], song["name"], song["modified_time"],
                                    *song["aliases"], *song["sources"],
                                    *(line for stanza in song["slides"] for line in stanza)))
                                or song["origin"] not in ("learned", "memory", "online")):
                            raise ValueError
                        ids.add(song["id"])
                        lyrics.add(words)
                    self.songs = data["songs"]
                    self.original = _encode(self.songs)
            except Exception:
                self.writable = False
                self.warnings.append("Drive song memory is unavailable or ambiguous. No Drive memory was overwritten.")

    def _find(self):
        q = (f"'{self.folder}' in parents and trashed=false and "
             f"(name='{FILE_NAME}' or properties has {{ key='choirMemory' and value='v1' }})")
        result = self.drive.files().list(
            q=q, fields="nextPageToken,incompleteSearch,files(id,version)", pageSize=2,
            supportsAllDrives=True, includeItemsFromAllDrives=True).execute()
        files = result["files"]
        if len(files) > 1 or result.get("nextPageToken") or result.get("incompleteSearch"):
            raise ValueError("Cannot identify one memory file.")
        return files[0] if files else None

    def save(self):
        """A failed sync must not cause the already published deck to be retried."""
        raw = _encode(self.songs)
        if not self.writable or raw == self.original or not self.songs:
            return
        try:
            from googleapiclient.http import MediaIoBaseUpload

            if self._find() != self.remote:
                raise ValueError("Song memory changed during this run.")
            upload = MediaIoBaseUpload(BytesIO(raw), mimetype="application/json", resumable=False)
            params = {"media_body": upload, "fields": "id,version", "supportsAllDrives": True}
            if self.remote:
                call = self.drive.files().update(fileId=self.remote["id"], **params)
            else:
                body = {"name": FILE_NAME, "parents": [self.folder], "properties": {"choirMemory": "v1"}}
                call = self.drive.files().create(body=body, **params)
            self.remote = call.execute()
            self.original = raw
        except Exception:
            self.writable = False
            self.warnings.append("Could not sync song memory to Drive. The next run will retry from saved songs.")

    def fingerprint(self, library_hash):
        return hashlib.sha256(library_hash.encode() + _encode(self.songs)).hexdigest()

    def remember(self, source, lines, *, corrected_at="", stanzas=None, chorus=None):
        """Use stable source identity, equivalent lyrics and title aliases across decks.

        stanzas: the verses as separate lists (their lines joined equal ``lines``);
        chorus: index of a stanza shown after every verse.
        """
        stanzas = [list(stanza) for stanza in stanzas if stanza] if stanzas else [list(lines)]
        title = source.get("title") or lines[0]
        words = tuple(_lyric_tokens(lines))
        if not words or not _key(title):
            return
        sid = source["id"]
        if is_propresenter(source):
            # Replace a remembered copy from elsewhere, unless a person corrected it.
            incoming = {**source, "slides": stanzas}
            self.songs = [song for song in self.songs
                          if song["origin"] == "learned" or is_propresenter(song) or _words(song) == words
                          or not same_song(song, incoming)]
        matches = []
        conflicts = []
        for song in self.songs:
            same_id = sid == song["id"] or sid in song["sources"]
            same_title = _key(title) in {_key(name) for name in [song["title"], *song["aliases"]]}
            if same_id or _similar(words, _words(song)):
                matches.append(song)
            elif same_title:
                conflicts.append(song)
        if conflicts and not corrected_at and not is_propresenter(source) and all(map(is_propresenter, conflicts)):
            return  # An older deck's copy; the ProPresenter one is already remembered.
        if len(matches) > 1 or conflicts:
            warning = f"Song memory needs review for '{title}'. Kept existing lyrics unchanged."
            if warning not in self.warnings:
                self.warnings.append(warning)
            return
        origin = "learned" if corrected_at else "online" if source.get("origin") == "online" else "memory"
        if matches:
            song = matches[0]
            if sid != song["id"] and sid not in song["sources"]:
                song["sources"].append(sid)
            if _key(title) not in {_key(name) for name in [song["title"], *song["aliases"]]}:
                song["aliases"].append(title)
            # Same words, now with verse breaks: adopt the structure, never other words.
            if (len(song["slides"]) == 1 and len(stanzas) > 1 and _words(song) == words
                    and not (corrected_at and corrected_at < song.get("modified_time", ""))):
                song["slides"] = stanzas
                if chorus is not None:
                    song["chorus"] = chorus
                return
            # A later import or re-render must never undo a choir correction.
            if corrected_at:
                if corrected_at <= song.get("modified_time", ""):
                    return
            elif song["origin"] != "online" or origin != "memory":
                return
        else:
            identifier = hashlib.sha256(" ".join(words).encode()).hexdigest()
            song = {"id": "memory:" + identifier, "sources": [sid], "aliases": [], "title": title}
            self.songs.append(song)
        song.update(slides=stanzas, origin=origin, modified_time=corrected_at,
                    name=source.get("name") or title, title_verified=True)
        if chorus is not None:
            song["chorus"] = chorus
        else:
            song.pop("chorus", None)
        if source.get("url") and origin == "online":
            song["url"] = source["url"]
        else:
            song.pop("url", None)

    def capture(self, content):
        """Only capture entire checked expansions. Older decks can span several slides."""
        checks = (content.get("evaluation") or {}).get("checks", [])
        for source in content.get("sources", []):
            sid = source["id"]
            if sid.startswith("memory:") or source.get("match_basis") in TITLE_GUESSES:
                continue  # A guess is not remembered, so it stays flagged until a person corrects it.
            passed = [check for check in checks if check.get("source_id") == sid]
            if not passed or not all(check.get(key) is True for check in passed for key in _CHECKS):
                continue
            pages = [slide for slide in content["slides"] if (slide.get("source") or {}).get("id") == sid]
            # A song repeated in two service sections contributes its full lyrics once.
            if len(passed) > 1:
                if len(pages) != len(passed):
                    continue
                pages = pages[:1]
            rendered = (pages[0].get("source") or {}) if pages else {}
            stanzas = rendered.get("stanzas")
            if stanzas and all(isinstance(stanza, list) for stanza in stanzas):
                lines = [line for stanza in stanzas for line in stanza]
            else:
                stanzas = None
                lines = [line for slide in pages for line in slide["lines"]]
            if lines:
                self.remember(source, lines, stanzas=stanzas, chorus=rendered.get("chorus"))
