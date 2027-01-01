import tempfile
import unittest
from argparse import Namespace
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import patch

from app.presentation_creation import google_slides, pipeline
from app.presentation_creation.google_slides import GoogleSlidesPublisher
from app.presentation_creation.presentation_history import PresentationHistory
from app.presentation_creation.service_date import folder_name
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
            return {"createdTime": START, "modifiedTime": item.get("modifiedTime", DONE), "name": item.get("name", ""),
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
                        "Sunday Service Programme\n1. Praise & Worship – led by A\n2. Hymn 256\n3. Offering – led by B",
                        "Service starts at 10 on the 25th", "We will sing hymns at the service"):
            self.assertFalse(pipeline.has_songs(message, nothing), message)
        for message in ("Sunday service\n1. Unknown new song", "Service\n*PRAISE*\nUnknown words",
                        "Service\n*HYMN* {*612*}", "Song  List\nUnknown words"):
            self.assertTrue(pipeline.has_songs(message, nothing), message)
        programme = "Christmas Service Programme"
        self.assertTrue(pipeline.has_songs("Song list\n1. Opening prayer\n2. Offering", nothing))
        self.assertTrue(pipeline.has_songs(programme, {"evaluation": {"matched_count": 1}}))
        guessed = {"evaluation": {"matched_count": 1, "unmatched_count": 1, "title_guess_entries": [0]}}
        self.assertFalse(pipeline.has_songs(programme, guessed))  # "Welcome" is also a song's title.
        self.assertTrue(pipeline.has_songs(programme, {**nothing, "warnings": ["Online lyrics lookup failed: down"]}))


class ChangeDeckTests(unittest.TestCase):
    BASE = {"slides": [{"section": "", "lines": ["1. First song", "Its chorus"]}, {"section": "", "lines": ["Second"]}]}

    def allowed(self, message, songs, unresolved=(), guesses=()):
        changed, added = pipeline._song_changes([{"lines": lines} for lines in songs], self.BASE["slides"])
        return pipeline.can_change_deck(message, {"evaluation": {
            "songs_changed": changed, "added_entries": added, "unresolved_entries": list(unresolved),
            "title_guess_entries": list(guesses)}}, self.BASE)

    def test_chat_about_the_service_never_changes_its_deck(self):
        same = [["1. First song", "Its  chorus", "Its chorus"], ["Second"]]
        chat = "Good afternoon family\nPraise and worship was awesome today!"
        for message in (chat, "I also want to say the service was great", "The song list was great today"):
            # The deck's own songs may be unrecognised (or recognised only now): that proves nothing.
            for unresolved in ((), (0, 1)):
                self.assertFalse(self.allowed(message, same, unresolved), message)
        self.assertFalse(self.allowed(chat, [*same, ["Praise and worship was awesome today!"]], [0, 1, 2]))

    def test_real_changes_still_update_the_deck(self):
        both = [["1. First song", "Its chorus"], ["Second"]]
        self.assertTrue(self.allowed("Sunday service\nThird", [*both, ["Third"]], [0, 1]))
        self.assertTrue(self.allowed("Sunday service, please add\nThird", [*both, ["Third"]], [2]))
        self.assertTrue(self.allowed("Song list\nThird", [*both, ["Third"]], [2]))
        self.assertTrue(self.allowed("Sunday service without the second one", both[:1]))
        self.assertTrue(self.allowed("Sunday service, swap the order", both[::-1]))

    def test_a_programme_does_not_change_the_deck(self):
        both = [["1. First song", "Its chorus"], ["Second"]]
        programme = "Christmas Service Programme\n1. Welcome\n2. Opening prayer"
        self.assertFalse(self.allowed(programme, [*both, ["1. Welcome"]], guesses=[2]))
        self.assertFalse(self.allowed(programme, [*both, ["2. Opening prayer"]], [2]))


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
                google = Google(old={"name": "12-27-2026 Songs", **change},
                                old_pdf={"name": "12-27-2026 Songs - evaluation.pdf"})
                for _ in range(2):  # Marked as older once, however many updates follow.
                    result = GoogleSlidesPublisher(google, google).trash_old_decks([record("old", "Line one")])
                    self.assertEqual((result, google.trashed()), ((0, ["https://x/old"]), set()))
                self.assertEqual([google.data[name]["name"] for name in ("old", "old_pdf")],
                                 ["12-27-2026 Songs (older, edited)",
                                  "12-27-2026 Songs (older, edited) - evaluation.pdf"])
                self.assertEqual(google.data["old"]["modifiedTime"], change.get("modifiedTime", DONE))

    def test_missing_trashed_and_unreadable_decks_never_stop_the_job(self):
        result, trashed = self.trash(
            [record("gone", "A"), record("binned", "A"), record("broken", "A"), record("old", "A")],
            binned={"pages": ["A"], "trashed": True}, broken=HttpError(500), old={"pages": ["A"]}, old_pdf={})
        self.assertEqual((result, trashed), ((1, ["https://x/broken"]), {"binned", "old", "old_pdf"}))


class Publisher(GoogleSlidesPublisher):
    def service_folder(self, root_id, day, today):
        return folder_name(day)

    def publish(self, content, template_id, folder_id, name, reports_folder=None, black=False):
        deck = f"deck{sum(not key.endswith('_pdf') for key in self.drive.data) + 1}"
        self.drive.data[deck] = {"pages": ["\n".join(slide["lines"]) for slide in content["slides"]],
                                 "folder": folder_id, "name": name}
        self.drive.data[deck + "_pdf"] = {}
        return {"id": deck, "url": f"https://x/{deck}", "report_id": deck + "_pdf"}


def at(month, day, year=2026):
    return datetime(year, month, day, 17, tzinfo=UTC).timestamp()


FRIDAY = at(12, 25)  # The coming Sunday is 27 December.


class PublishFlowTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        root = Path(folder.name)
        (root / "s.json").write_text('{"template_id": "t", "folder_id": "f"}', encoding="utf-8")
        self.args = Namespace(set_name=None, history=root / "h.sqlite3", settings=root / "s.json", template_id=None,
                              folder_id=None, credentials=None, token=None)
        self.google = Google()
        self.bases = []

    def post(self, message, when=FRIDAY, unmatched=0):
        """Publish; the stand-in song reader adds an update's lines to the version it changes."""
        def generate(text, base=None, **_):
            self.bases.append(base and [slide["lines"] for slide in base["slides"]])
            slides = list(base["slides"]) if base and "add" in text else []
            return {"title": "", "slides": [*slides, {"section": "", "lines": text.splitlines()[1:]}],
                    "evaluation": {"unmatched_count": unmatched, "unresolved_entries": [len(slides)] * bool(unmatched),
                                   "added_entries": [len(slides)]}}
        self.args.posted_at = when
        with patch.object(google_slides, "connect_google", lambda *_: Publisher(self.google, self.google)), \
                patch.object(pipeline, "generate_slide_content", generate):
            return pipeline.publish_message(message, self.args)

    def live(self):
        return {(item["name"], item["folder"]) for name, item in self.google.data.items()
                if "folder" in item and not item.get("trashed")}

    def test_a_reworded_update_replaces_the_deck_for_that_service(self):
        self.post("Sunday 27 December Song List\nFirst")
        for update in ("27th December service, please add\nSecond", "Updated song list\nThird"):
            self.assertEqual(self.post(update)["old_decks_trashed"], 1)
        self.assertEqual(self.bases, [None, [["First"]], [["First"], ["Second"]]])
        self.assertEqual(self.live(), {("12-27-2026 Songs", "12-27-2026 Sunday Service")})

    def test_hymns_and_songs_for_one_service_keep_separate_decks(self):
        self.post("27 December service\nHYMN 256 - First")
        self.post("27 December service\n1. Second\n2. Third")
        self.assertEqual(self.google.trashed(), set())
        self.post("27 December hymns\n1. Fourth")
        self.post("27 December song list, please add\nFifth")
        self.assertEqual(self.google.trashed(), {"deck1", "deck1_pdf", "deck2", "deck2_pdf"})
        self.assertEqual(self.bases[-1], [["1. Second", "2. Third"]])
        self.assertEqual(self.live(), {
            ("12-27-2026 Hymns", "12-27-2026 Sunday Service"), ("12-27-2026 Songs", "12-27-2026 Sunday Service")})

    def test_a_hymn_can_be_added_to_the_songs_when_there_is_no_hymn_deck(self):
        self.post("27 December song list\n1. First")
        self.post("27 December service, please add\nHymn 256 Second")
        self.post("27 December song list, please add\n1. Third")
        self.assertEqual(self.bases[1:], [[["1. First"]], [["1. First"], ["Hymn 256 Second"]]])

    def test_a_whole_numbered_list_is_read_on_its_own(self):
        self.post("27 December song list\n1. First\n2. Second")
        self.post("Updated song list for 27 December\n1. Third\n2. Fourth")
        self.assertEqual(self.bases, [None, None])
        self.post("Song list 27 December, please add\n1. Fifth\n2. Sixth")
        self.assertEqual(self.bases[-1], [["1. Third", "2. Fourth"]])

    def test_the_same_plain_heading_in_another_week_is_another_service(self):
        self.post("Song list\nFirst")
        second = self.post("Song list\nFirst", at(1, 1, 2027))
        self.assertEqual((second["status"], self.google.trashed(), self.bases), ("created", set(), [None, None]))
        self.assertEqual(self.live(), {("12-27-2026 Songs", "12-27-2026 Sunday Service"),
                                       ("01-03-2027 Songs", "01-03-2027 Sunday Service")})
        self.assertEqual(self.post("Song list\nNew", at(1, 2, 2027))["version"], 2)

    def test_next_years_christmas_is_another_service(self):
        self.post("Christmas service December 25th\nFirst")
        self.assertEqual(self.post("Christmas service December 25th\nSecond", at(12, 20, 2027))["version"], 1)
        self.assertEqual(self.google.trashed(), set())

    def test_decks_from_before_dates_were_recorded_are_found_by_their_heading(self):
        with PresentationHistory(self.args.history) as history:
            for name in ("Song list", "*CHRISTMAS SERVICE DECEMBER 25TH*"):
                self.google.data[name] = {"pages": ["Old"]}
                history.record(name, name, {"title": "", "slides": [{"section": "", "lines": ["Old"]}]},
                               {"id": name, "url": "https://x/" + name})
        self.assertEqual(self.post("Service of 25 December\nNew")["version"], 2)
        self.assertEqual(self.post("Song list\nNew")["version"], 1)
        self.assertEqual(self.google.trashed(), {"*CHRISTMAS SERVICE DECEMBER 25TH*"})

    def test_an_older_message_never_replaces_a_newer_list(self):
        self.post("27 December song list\nNew")
        with self.assertRaisesRegex(ValueError, "newer list"):
            self.post("Song list for 27 December\nOld", at(12, 22))
        self.post("Song list\nOld", at(12, 15))  # Read back later: belongs to 20 December.
        self.assertEqual({folder for _, folder in self.live()},
                         {"12-27-2026 Sunday Service", "12-20-2026 Sunday Service"})
        self.assertEqual(self.google.trashed(), set())

    def test_an_update_posted_again_keeps_the_songs_it_added_to(self):
        self.post("27 December song list\nFirst")
        self.post("27 December service add\nSecond")
        self.post("27 December song list\nThird")
        self.post("27 December service add\nSecond")
        self.assertEqual(self.bases[-1], [["First"]])

    def test_a_programme_does_not_replace_the_deck(self):
        self.args.settings.write_text(
            '{"template_id": "t", "folder_id": "f", "library_folder_id": "l", "online_lyrics": false}',
            encoding="utf-8")
        memory = Namespace(songs=[], warnings=[], fingerprint=lambda _: "f", capture=lambda _: None)
        with patch("app.song_processing.song_library.load_library", lambda *_: dict(LIBRARY)), \
                patch("app.song_processing.learned_songs.sync_memory", lambda *_: memory), \
                patch("app.song_processing.learned_songs.save_memory", lambda *_: None):
            self.post("27 December song list\nFirst")
            with self.assertRaisesRegex(ValueError, "already has a deck"):
                self.post("27 December service programme\nOpening prayer", unmatched=1)
            with self.assertRaisesRegex(ValueError, "already has a deck"):
                self.post("27 December service programme\n1. Opening prayer\n2. Sermon", unmatched=2)
            self.assertEqual(self.google.trashed(), set())
            self.assertEqual(self.post("27 December service, add\nKnown song")["old_decks_trashed"], 1)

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
