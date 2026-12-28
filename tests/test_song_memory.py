import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from app.presentation_creation.pipeline import publish_message
from app.song_processing.learned_songs import sync_memory
from app.song_processing.song_enrichment import enrich_song_entries
from app.song_processing.song_memory import SongMemory
from tests.test_learned_songs import FULL, POSTED, Call, FakeDrive, FakeSlides, page

SOURCE = {"id": "library-song", "name": "Bright Morning.pptx", "title": "Bright Morning", "slides": [FULL]}


def expand(lines, songs=None, memory=None):
    plan = {"title": "Sunday Song List", "songs": [{"section": "Praise", "lines": lines}]}
    return enrich_song_entries(plan, {"songs": songs or [], "memory": memory or []})


class Drive(FakeDrive):
    def __init__(self):
        super().__init__({"deck": {"modifiedTime": "2026-01-01"}})
        self.files_written = []
        self.raw = None
        self.version = 0
        self.extra = []

    def list(self, **kwargs):
        return Call(lambda: {"files": ([{"id": "db", "version": self.version}] if self.raw else []) + self.extra})

    def get_media(self, **kwargs):
        return Call(lambda: self.raw)

    def write(self, kind, upload):
        def run():
            self.files_written.append(kind)
            self.raw = upload.getbytes(0, upload.size())
            self.version += 1
            return {"id": "db", "version": self.version}
        return Call(run)

    def create(self, body, media_body, **kwargs):
        assert body["parents"] == ["root"]
        return self.write("create", media_body)

    def update(self, fileId, media_body, **kwargs):
        assert fileId == "db"
        return self.write("update", media_body)


class SongMemoryTests(unittest.TestCase):
    def setUp(self):
        self.drive = Drive()
        self.memory = SongMemory(self.drive, "root")
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "memory.json"

    def test_full_song_persists_only_once_and_alias_or_chorus_recalls_it(self):
        full = expand(POSTED, [SOURCE])
        self.memory.capture(full)
        self.memory.capture(full)
        self.memory.remember({"id": "copy", "title": "Other Name"}, [" ".join(FULL).upper() + "!"])
        self.memory.save()
        restored = SongMemory(self.drive, "root")
        restored.capture(full)
        restored.save()
        self.assertEqual(self.drive.files_written, ["create"])
        self.assertEqual(len(restored.songs), 1)
        for lines in (["Bright Morning"], ["Other Name"], [FULL[1]], POSTED):
            result = expand(lines, memory=restored.songs)
            self.assertEqual(result["slides"][0]["lines"], FULL)
            self.assertEqual(result["evaluation"]["entries"][0]["origin"], "memory")

    def test_verses_are_remembered_separately_and_merged_songs_gain_verse_breaks(self):
        verses = [["Lantern verse one line a", "Lantern verse one line b"],
                  ["Lantern verse two line a", "Lantern verse two line b"]]
        library_song = {"id": "lantern", "name": "Lantern.pptx", "title": "Lantern Hymn", "slides": verses}
        flat = [line for verse in verses for line in verse]
        # Remembered before verses were kept: one block.
        self.memory.remember({"id": "lantern", "title": "Lantern Hymn"}, flat)
        self.assertEqual(len(self.memory.songs[0]["slides"]), 1)
        # Read with the library present, the remembered song is shown verse by verse.
        result = expand(["Lantern verse one line a"], [library_song], self.memory.songs)
        self.assertEqual([slide["lines"] for slide in result["slides"]], verses)
        # Capturing the verse-by-verse deck upgrades the stored structure, not the words.
        self.memory.capture(expand(["Lantern verse one line a"], [library_song]))
        self.assertEqual(self.memory.songs[0]["slides"], verses)
        self.memory.save()
        restored = SongMemory(self.drive, "root")
        self.assertEqual(restored.songs[0]["slides"], verses)
        self.assertEqual([slide["lines"] for slide in expand(["Lantern Hymn"], memory=restored.songs)["slides"]],
                         verses)

    def test_different_words_same_title_do_not_overwrite_or_duplicate(self):
        self.memory.remember(SOURCE, FULL)
        self.memory.remember(dict(SOURCE, id="other"), ["An unrelated song called Bright Morning"])
        self.assertEqual(len(self.memory.songs), 1)
        self.assertEqual(self.memory.songs[0]["slides"], [FULL])
        self.assertTrue(self.memory.warnings)

    def test_propresenter_file_replaces_remembered_powerpoint_copy(self):
        for changed in ("We lift our voices higher", "A wholly new closing line that nobody sang before today"):
            with self.subTest(changed=changed):
                memory = SongMemory()
                old_deck = expand(POSTED, [SOURCE])
                memory.capture(old_deck)
                words = FULL[:-1] + [changed]
                pro = {"id": "pro", "name": "Bright Morning.pro", "title": "Bright Morning", "slides": [words]}
                for lines in (POSTED, ["Bright Morning"], ["Bright Morning", changed]):
                    result = expand(lines, [SOURCE, pro], memory.songs)
                    self.assertEqual([source["id"] for source in result["sources"]], ["pro"])
                    self.assertEqual(result["slides"][0]["lines"], words)
                # Both decks are captured again on every run: the result stays put and quiet.
                for _ in range(2):
                    memory.capture(result)
                    memory.capture(old_deck)
                    self.assertEqual([song["slides"] for song in memory.songs], [[words]])
                self.assertEqual(memory.warnings, [])

    def test_a_guessed_title_is_not_remembered(self):
        self.memory.capture(expand(["Grace"], [dict(SOURCE, title="Grace", name="Grace.pro")]))
        different = expand([POSTED[0].replace("the", "a"), *FULL[1:]], [SOURCE])
        self.assertEqual(different["evaluation"]["similar_entries"], [0])
        self.memory.capture(different)
        self.assertEqual(self.memory.songs, [])

    def test_corrected_lyrics_beat_the_propresenter_file(self):
        corrected = FULL[:-1] + ["We lift our voices higher"]
        pro = dict(SOURCE, id="pro", name="Bright Morning.pro")
        self.memory.remember(SOURCE, FULL)
        self.memory.remember(pro, corrected, corrected_at="2026-01-02")
        self.memory.capture(expand(POSTED, [pro]))
        self.assertEqual([song["slides"] for song in self.memory.songs], [[corrected]])
        self.assertEqual(expand(POSTED, [SOURCE, pro], self.memory.songs)["slides"][0]["lines"], corrected)

    def test_failed_checks_and_excerpts_never_seed(self):
        self.memory.capture(expand(POSTED))
        bad = expand(POSTED, [SOURCE])
        bad["evaluation"]["checks"][0]["completeness"] = False
        self.memory.capture(bad)
        self.assertFalse(self.memory.songs)

    def test_complete_post_confirmed_in_notes_and_repeated_sections(self):
        confirmed = page("\n".join(FULL))
        confirmed["slideProperties"] = {"notesPage": page("[song complete]")}
        records = [{"presentation": {"id": "deck"}, "content": expand(FULL)}]
        memory = sync_memory(records, self.drive, FakeSlides({"deck": [confirmed]}), self.path, "root")
        self.assertEqual(memory.songs[0]["slides"], [FULL])
        plan = {"songs": [{"section": section, "lines": POSTED} for section in ("Praise", "Closing")]}
        self.memory.capture(enrich_song_entries(plan, {"songs": [SOURCE]}))
        self.assertEqual(len(self.memory.songs), 1)
        self.assertEqual(self.memory.songs[0]["slides"], [FULL])

    def test_upload_failure_retries_from_mirror_even_without_history(self):
        self.memory.remember(SOURCE, FULL)
        from app.song_processing.learned_songs import save_memory
        with patch.object(self.drive, "create", side_effect=OSError):
            save_memory(self.memory, self.path)
        self.assertTrue(self.memory.warnings)
        sync_memory([], self.drive, None, self.path, "root")
        self.assertEqual(len(SongMemory(self.drive, "root").songs), 1)

    def test_retry_after_a_failed_save_keeps_every_verse(self):
        verses = [["Lantern verse one a", "Lantern verse one b"], ["Lantern verse two a", "Lantern verse two b"]]
        song = {"id": "memory:x", "sources": ["lantern"], "aliases": [], "title": "Lantern", "name": "Lantern",
                "origin": "memory", "modified_time": "", "title_verified": True, "slides": verses}
        self.path.write_text(json.dumps({"version": 2, "folder": "root", "pending": True, "decks": {},
                                         "songs": [song]}), encoding="utf-8")
        self.memory.remember({"id": "other", "title": "Other"}, FULL)
        self.memory.save()
        memory = sync_memory([], self.drive, None, self.path, "root")
        self.assertIn(verses, [saved["slides"] for saved in memory.songs])

    def test_one_word_choir_edit_beats_original_and_stays_unique(self):
        content = expand(POSTED, [SOURCE])
        records = [{"presentation": {"id": "deck"}, "content": content}]
        corrected = FULL[:-1] + ["We lift our voices higher"]
        slides = FakeSlides({"deck": [page("\n".join(FULL))]})
        first = sync_memory(records, self.drive, slides, self.path, "root")
        self.drive.decks["deck"]["modifiedTime"] = "2026-01-02"
        slides.pages["deck"] = [page("\n".join(corrected))]
        sync_memory(records, self.drive, slides, self.path, "root")
        self.path.unlink()
        last = sync_memory(records, self.drive, slides, self.path, "root")
        self.assertEqual(self.drive.files_written, ["create", "update"])
        self.assertEqual(len(last.songs), 1)
        self.assertEqual(first.songs[0]["id"], last.songs[0]["id"])
        self.assertEqual(expand(POSTED, [SOURCE], last.songs)["slides"][0]["lines"], corrected)

    def test_duplicate_file_malformed_data_and_external_edits_fail_closed(self):
        self.memory.remember(SOURCE, FULL)
        self.memory.save()
        other = SongMemory(self.drive, "root")
        self.drive.version += 1
        other.remember({"id": "x", "title": "Another song"}, ["new song over the rainbow"])
        other.save()
        self.assertTrue(other.warnings)
        self.drive.extra.append({"id": "duplicate"})
        self.assertFalse(SongMemory(self.drive, "root").writable)
        self.drive.extra.clear()
        self.drive.raw = b"{"
        self.assertFalse(SongMemory(self.drive, "root").writable)
        self.assertEqual(self.drive.files_written, ["create"])

    def test_verified_online_source_retains_review_flag(self):
        self.memory.remember(dict(SOURCE, origin="online", url="https://example.com"), FULL)
        result = expand(POSTED, memory=self.memory.songs)
        self.assertEqual(result["evaluation"]["online_count"], 1)
        self.assertTrue(result["evaluation"]["needs_review"])

    def test_publish_saves_after_success_and_replay_creates_no_duplicate(self):
        args = MagicMock(set_name=None, history=self.path.parent / "history.db", settings=self.path,
                         template_id=None, folder_id=None, posted_at=None)
        self.path.write_text(json.dumps({"folder_id": "root", "library_folder_id": "lib",
                                        "template_id": "theme", "online_lyrics": False}))
        publisher = MagicMock(drive=self.drive, slides=FakeSlides({"deck": [page("\n".join(FULL))]}))
        publisher.publish.side_effect = [ValueError("publish failed"), {"id": "deck", "url": "https://test"}]
        library = {"songs": [SOURCE], "warnings": [], "fingerprint": "lib"}
        message = "Sunday Song List\n" + POSTED[0]
        with (patch("app.presentation_creation.google_slides.connect_google", return_value=publisher),
              patch("app.song_processing.song_library.load_library", return_value=library),
              patch("app.presentation_creation.pipeline.generate_slide_content",
                    return_value=expand(POSTED, [SOURCE]))):
            with self.assertRaisesRegex(ValueError, "publish failed"):
                publish_message(message, args)
            self.assertIsNone(self.drive.raw)
            self.assertEqual(publish_message(message, args)["status"], "created")
            self.assertEqual(publish_message(message, args)["status"], "unchanged")
        self.assertEqual(len(json.loads(self.drive.raw)["songs"]), 1)
        self.assertEqual(publisher.publish.call_count, 2)
