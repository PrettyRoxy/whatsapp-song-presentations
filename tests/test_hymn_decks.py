import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app.presentation_creation import google_slides, pipeline
from app.presentation_creation.google_slides import GoogleSlidesPublisher
from app.presentation_creation.hymn_decks import hymn_parts
from app.presentation_creation.presentation_history import deck_records
from app.song_processing.learned_songs import learn_from_decks
from app.song_processing.song_enrichment import enrich_song_entries
from tests import test_slide_rules
from tests.test_google_slides import GoogleState, texts
from tests.test_learned_songs import FakeDrive, FakeSlides, page

LIBRARY = {"fingerprint": "t", "warnings": ["Excluded x: unsupported song-library format."], "songs": [{
    "id": "h95", "name": "#95 Harbour light.pptx", "title": "Harbour light", "modified_time": "2026-01-01T00:00:00Z",
    "slides": [["Harbour light is burning", "Over silver water"],
               ["Morning finds the sailor", "Safe beside the shore"]],
}]}
MESSAGE = ("Hymns\nFirst Hymn - Harbour light\nSecond Hymn\n1.Zebra quilt\nviolet\n2.Xylophone\n"
           "Third Hymn - Hymn 7 - Umbrella")


def content():
    return enrich_song_entries({"title": "Hymns", "songs": [
        {"section": "First Hymn", "lines": ["Harbour light"]},
        {"section": "Second Hymn", "lines": ["1.Zebra quilt", "violet", "2.Xylophone"]},
        {"section": "Third Hymn", "lines": ["Hymn 7 - Umbrella"]}]}, LIBRARY)


class HymnPartsTests(unittest.TestCase):
    def test_each_hymn_is_named_by_its_number_or_title(self):
        whole = content()
        parts = hymn_parts(whole, MESSAGE)
        self.assertEqual([name for name, _ in parts], ["Hymn 95", "Hymn - Zebra quilt", "Hymn 7"])
        self.assertEqual([slide for _, part in parts for slide in part["slides"]], whole["slides"])
        self.assertEqual([[entry["entry_index"] for entry in part["evaluation"]["entries"]] for _, part in parts],
                         [[0], [1], [2]])
        self.assertEqual([part["evaluation"]["unresolved_entries"] for _, part in parts], [[], [1], [2]])
        self.assertEqual([len(part["sources"]) for _, part in parts], [1, 0, 0])

    def test_a_number_only_in_the_message_is_used(self):
        whole = content()
        whole["slides"][0]["source"]["name"] = "Harbour light.pptx"
        self.assertEqual(hymn_parts(whole, "Hymns\n3.Hymn 96- Harbour Light")[0][0], "Hymn 96")
        self.assertEqual(hymn_parts(whole, "Hymns\nHarbour light\nHymn 96 - Other")[0][0], "Hymn - Harbour light")

    def test_numbered_verses_under_a_single_hymn_heading_stay_together(self):
        verses = enrich_song_entries({"title": "", "songs": [
            {"section": "", "lines": ["1.Zebra quilt", "violet"]}, {"section": "", "lines": ["2.Xylophone"]}]}, LIBRARY)
        names = {heading: [(name, len(part["slides"])) for name, part in hymn_parts(verses, heading + "\n1.Zebra")]
                 for heading in ("*SUNDAY SERVICE HYMN*", "Sunday service hymns")}
        self.assertEqual(names, {"*SUNDAY SERVICE HYMN*": [("Hymn - Zebra quilt", 2)],
                                 "Sunday service hymns": [("Hymn - Zebra quilt", 1), ("Hymn - Xylophone", 1)]})
        mixed = content()
        self.assertEqual(len(hymn_parts(mixed, "Sunday service hymn\n1. Harbour light")), 3)

    def test_slides_that_name_no_song_are_not_split(self):
        unnamed = {"title": "", "slides": [{"section": "", "lines": ["A"]}], "evaluation": {"entries": []}}
        self.assertEqual(hymn_parts(unnamed, ""), [])


class HymnDeckTests(unittest.TestCase):
    def setUp(self):
        self.state = GoogleState()
        self.publisher = GoogleSlidesPublisher(self.state, self.state)
        self.parts = hymn_parts(content(), MESSAGE)

    def test_every_hymn_gets_a_black_deck_with_white_text_and_a_report(self):
        result = self.publisher.publish_each(self.parts, "template", "folder")
        decks = result["decks"]
        self.assertEqual([self.state.metadata[deck["id"]]["name"] for deck in decks],
                         ["Hymn 95", "Hymn - Zebra quilt", "Hymn 7"])
        self.assertEqual([len(self.state.decks[deck["id"]]["slides"]) for deck in decks],
                         [deck["slides"] for deck in decks])
        self.assertEqual(len({deck["report_id"] for deck in decks}), 3)
        pages = [slide for deck in decks for slide in self.state.decks[deck["id"]]["slides"]]
        self.assertTrue(all(slide["background"] == {} for slide in pages))  # No colour parts: black.
        self.assertIn("Harbour light is burning", texts(pages[0]["pageElements"])[0])
        colours = [style["style"]["foregroundColor"]["opaqueColor"]["rgbColor"] for style in self.state.text_styles
                   if "foregroundColor" in style["style"]]
        self.assertGreaterEqual(len(colours), len(pages))
        self.assertTrue(all(colour == {"red": 1, "green": 1, "blue": 1} for colour in colours))

    def test_song_decks_are_white_on_black_too(self):
        result = self.publisher.publish(content(), "template", "folder", "Songs")
        slides = self.state.decks[result["id"]]["slides"]
        self.assertTrue(all(slide["background"] == {} for slide in slides))
        white = [style for style in self.state.text_styles if "foregroundColor" in style["style"]]
        self.assertGreaterEqual(len(white), len(slides))

    def test_a_failure_leaves_no_decks_behind(self):
        publish, calls = self.publisher.publish, []

        def second_fails(*args, **kwargs):
            calls.append(args)
            if len(calls) == 2:
                raise ValueError("busy")
            return publish(*args, **kwargs)
        with patch.object(self.publisher, "publish", second_fails), self.assertRaisesRegex(ValueError, "busy"):
            self.publisher.publish_each(self.parts, "template", "folder")
        self.assertEqual(set(self.state.decks), {"template"})
        self.assertEqual(self.state.reports, {})


class HymnFlowTests(unittest.TestCase):
    setUp = test_slide_rules.PublishFlowTests.setUp

    def publish_hymns(self, message, whole):
        self.args.posted_at = 1798218000.0  # 25 December 2026
        publisher = test_slide_rules.Publisher(self.google, self.google)
        with patch.object(google_slides, "connect_google", lambda *_: publisher), \
                patch.object(pipeline, "generate_slide_content", lambda *_, **__: whole):
            return pipeline.publish_message(message, self.args)

    def test_an_updated_hymn_list_replaces_every_old_hymn_deck_but_keeps_edited_ones(self):
        first = self.publish_hymns("27 December service hymns\n1. a\n2. b", content())
        self.assertEqual([deck["name"] for deck in first["decks"]], ["Hymn 95", "Hymn - Zebra quilt", "Hymn 7"])
        self.google.data["deck2"]["pages"][0] += " edited"
        shorter = enrich_song_entries({"title": "Hymns", "songs": [
            {"section": "First Hymn", "lines": ["Harbour light"]}]}, LIBRARY)
        second = self.publish_hymns("27 December service hymns\n1. a\n2. c", shorter)
        self.assertEqual((second["version"], second["old_decks_trashed"], second["old_decks_kept"]),
                         (2, 2, ["https://x/deck2"]))
        self.assertEqual(self.google.trashed(), {"deck1", "deck1_pdf", "deck3", "deck3_pdf"})
        self.assertEqual(self.publish_hymns("27 December service hymns\n1. a\n2. c", shorter)["status"], "unchanged")


class HymnMemoryTests(unittest.TestCase):
    def test_a_correction_in_one_hymns_deck_is_learned(self):
        whole = content()
        decks = [{"id": f"d{n}", "url": "u", "slides": len(part["slides"])}
                 for n, (_, part) in enumerate(hymn_parts(whole, MESSAGE))]
        record = {"content": whole, "presentation": {"id": "d0", "url": "u", "decks": decks}}
        pages = {deck["presentation"]["id"]: [page("\n".join(slide["lines"])) for slide in deck["content"]["slides"]]
                 for deck in deck_records(record)}
        pages["d2"] = [page("Umbrella over every street\nRaindrops falling softly down\n"
                            "Evening lanterns guide us home")]
        drive = FakeDrive({name: {"modifiedTime": "2026-12-28T00:00:00Z"} for name in pages})
        whole["slides"][-1]["lines"] = ["Umbrella over every street"]
        with tempfile.TemporaryDirectory() as folder:
            learned = learn_from_decks([record], drive, FakeSlides(pages), Path(folder) / "l.json")
        self.assertIn("Raindrops falling softly down",
                      [line for song in learned["songs"] for slide in song["slides"] for line in slide])



if __name__ == "__main__":
    unittest.main()
