import tempfile
import unittest
from argparse import Namespace
from pathlib import Path
from unittest.mock import patch

from app.presentation_creation import google_slides, pipeline
from app.presentation_creation.google_slides import GoogleSlidesPublisher
from app.rules import load_slide_rules, slide_rules

LIBRARY = {"songs": [], "warnings": [], "fingerprint": "f"}
START, DONE, LATER = "2026-12-20T10:00:00.000Z", "2026-12-20T10:00:09.000Z", "2026-12-20T11:30:00.000Z"


class HttpError(Exception):
    def __init__(self, status):
        self.resp = Namespace(status=status)


class Google:
    """Drive and Slides in one, holding files as {id: {trashed, modifiedTime, pages}}."""

    def __init__(self, **files):
        self.data = files

    def files(self):
        return self

    presentations = files

    def get(self, fileId=None, presentationId=None, **_):
        def run():
            if (fileId or presentationId) not in self.data:
                raise HttpError(404)
            item = self.data[fileId or presentationId]
            if isinstance(item, Exception):
                raise item
            if presentationId:
                return {"slides": [{"pageElements": [{"shape": {"text": {"textElements": [
                    {"textRun": {"content": text}}]}}}]} for text in item["pages"]]}
            return {"createdTime": START, "modifiedTime": item.get("modifiedTime", DONE),
                    "trashed": item.get("trashed", False)}
        return Namespace(execute=run)

    def update(self, fileId, body, **_):
        return Namespace(execute=lambda: self.data[fileId].update(body))

    def trashed(self):
        return {name for name, item in self.data.items() if isinstance(item, dict) and item.get("trashed")}


def record(name, *lines, version=1):
    return {"version": version, "content": {"slides": [{"section": "", "lines": list(lines)}]},
            "presentation": {"id": name, "url": f"https://x/{name}", "report_id": f"{name}_pdf"}}


class RulesFileTests(unittest.TestCase):
    def test_the_projects_rules_file_is_valid(self):
        self.assertEqual(slide_rules(), {
            "largest_text": 72, "smallest_text": 12, "crowded_slide_rows": 24,
            "skip_messages_without_songs": True, "trash_unedited_old_decks": True})

    def test_mistakes_name_the_rule(self):
        good = Path("config/slide_rules.toml")
        good = (Path(__file__).resolve().parents[1] / good).read_text(encoding="utf-8")
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "slide_rules.toml"
            for old, new, problem in (("largest_text = 72", "largest_text = 8", "smallest_text must not"),
                                      ("largest_text = 72", 'largest_text = "big"', "largest_text must be a whole"),
                                      ("_songs = true", "_songs = 1", "true or false"),
                                      ("smallest_text = 12", "", "smallest_text")):
                self.assertIn(old, good)
                path.write_text(good.replace(old, new), encoding="utf-8")
                with self.assertRaisesRegex(ValueError, problem):
                    load_slide_rules(path)

    def test_text_sizes_come_from_the_rules(self):
        with patch.object(google_slides, "slide_rules", lambda: {"largest_text": 40, "smallest_text": 20}):
            self.assertEqual(google_slides.fit_font_size(["Line"], 300, 600), 40)
            self.assertEqual(google_slides.fit_font_size(["Line"] * 60, 300, 600), 20)


class SongListTests(unittest.TestCase):
    def test_only_messages_with_songs_count(self):
        nothing = {"evaluation": {"matched_count": 0}}
        for message in ("Christmas Service Programme\nOpening prayer\nBible reading by Sister Ada",
                        "Service starts at 10 on the 25th", "We will sing hymns at the service"):
            self.assertFalse(pipeline.has_songs(message, nothing), message)
        for message in ("Sunday service\n1. Unknown new song", "Service\n*PRAISE*\nUnknown words",
                        "Service\n*HYMN* {*612*}", "Song  List\nUnknown words"):
            self.assertTrue(pipeline.has_songs(message, nothing), message)
        programme = "Christmas Service Programme"
        self.assertTrue(pipeline.has_songs(programme, {"evaluation": {"matched_count": 1}}))
        self.assertTrue(pipeline.has_songs(programme, {**nothing, "warnings": ["Online lyrics lookup failed: down"]}))


class OldDeckTests(unittest.TestCase):
    def trash(self, records, **files):
        google = Google(**files)
        return GoogleSlidesPublisher(google, google).trash_old_decks(records), google.trashed()

    def test_unedited_deck_and_its_report_are_trashed(self):
        result, trashed = self.trash([record("old", "Line one", "Line two")],
                                     old={"pages": ["Line one\nLine two\n"]}, old_pdf={})
        self.assertEqual((result, trashed), ((1, []), {"old", "old_pdf"}))

    def test_edited_decks_are_kept_with_their_report(self):
        for change in ({"pages": ["Line one changed"]}, {"pages": ["Line one", "Extra"]},
                       {"pages": ["Line one"], "modifiedTime": LATER}):  # e.g. a new colour or picture
            with self.subTest(change):
                result, trashed = self.trash([record("old", "Line one")], old=change, old_pdf={})
                self.assertEqual((result, trashed), ((0, ["https://x/old"]), set()))

    def test_missing_trashed_and_unreadable_decks_never_stop_the_job(self):
        result, trashed = self.trash(
            [record("gone", "A"), record("binned", "A"), record("broken", "A"), record("old", "A")],
            binned={"pages": ["A"], "trashed": True}, broken=HttpError(500), old={"pages": ["A"]}, old_pdf={})
        self.assertEqual((result, trashed), ((1, ["https://x/broken"]), {"binned", "old", "old_pdf"}))


class Publisher(GoogleSlidesPublisher):
    def subfolder(self, parent_id, name):
        return parent_id

    def publish(self, content, template_id, folder_id, name):
        deck = f"deck{sum(not key.endswith('_pdf') for key in self.drive.data) + 1}"
        self.drive.data[deck] = {"pages": ["\n".join(slide["lines"]) for slide in content["slides"]]}
        self.drive.data[deck + "_pdf"] = {}
        return {"id": deck, "url": f"https://x/{deck}", "report_id": deck + "_pdf"}


class PublishFlowTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        root = Path(folder.name)
        (root / "s.json").write_text('{"template_id": "t", "folder_id": "f"}', encoding="utf-8")
        self.args = Namespace(set_name=None, history=root / "h.sqlite3", settings=root / "s.json", template_id=None,
                              folder_id=None, credentials=None, token=None)
        self.google = Google()

    def post(self, message):
        def generate(text, previous=None, **_):
            return {"title": "", "slides": [{"section": "", "lines": text.splitlines()[1:]}]}
        with patch.object(google_slides, "connect_google", lambda *_: Publisher(self.google, self.google)), \
                patch.object(pipeline, "generate_slide_content", generate):
            return pipeline.publish_message(message, self.args)

    def test_a_changed_list_replaces_the_old_deck(self):
        self.assertNotIn("old_decks_trashed", self.post("Song list\nFirst"))
        second = self.post("Song list\nSecond")
        self.assertEqual((second["old_decks_trashed"], self.google.trashed()), (1, {"deck1", "deck1_pdf"}))
        self.assertEqual(self.post("Song list\nSecond")["status"], "unchanged")

    def test_reposting_an_older_list_makes_a_fresh_deck_not_a_link_to_the_trash(self):
        self.post("Song list\nFirst")
        self.post("Song list\nSecond")
        third = self.post("Song list\nFirst")
        self.assertEqual((third["status"], third["id"]), ("created", "deck3"))
        self.assertNotIn("deck3", self.google.trashed())

    def test_the_rule_can_be_turned_off(self):
        with patch.object(pipeline, "slide_rules", lambda: {**slide_rules(), "trash_unedited_old_decks": False}):
            self.post("Song list\nFirst")
            self.post("Song list\nSecond")
            self.assertEqual(self.post("Song list\nFirst")["id"], "deck1")
        self.assertEqual(self.google.trashed(), set())


if __name__ == "__main__":
    unittest.main()
