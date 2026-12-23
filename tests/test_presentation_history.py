import copy
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

from app.presentation_creation.presentation_history import PresentationHistory


def content(line="You are good (3x)"):
    return {
        "title": "Sunday Song List",
        "slides": [{"section": "Praise", "lines": [line, "Forever faithful"]}],
    }


def presentation(identifier):
    return {"id": identifier, "url": f"https://docs.google.com/presentation/d/{identifier}/edit"}


class PresentationHistoryTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.path = Path(self.directory.name) / "history.sqlite3"

    def test_revisions_persist_without_losing_original_presentation(self):
        with PresentationHistory(self.path) as history:
            first = history.record("Sunday List", "original message", content(), presentation("original"))
            second = history.record(" SUNDAY\n LIST ", "updated message", content("You are kind (3x)"),
                                    presentation("revision"))
            self.assertEqual(first["version"], 1)
            self.assertEqual(second["version"], 2)
        with PresentationHistory(self.path) as history:
            self.assertEqual(history.lookup("sunday list"), second)
            self.assertEqual(history.find_source("Sunday List", "original message"), first)
            self.assertEqual(history.find_content("Sunday List", content()), first)
            self.assertEqual(first["presentation"], presentation("original"))

    def test_source_dedupe_normalizes_line_endings_and_outer_whitespace_only(self):
        with PresentationHistory(self.path) as history:
            saved = history.record("Sunday", "Song List\r\nYou are good (3x)", content(), presentation("original"))
            self.assertEqual(history.find_source("Sunday", " \nSong List\nYou are good (3x)\n"), saved)
            self.assertEqual(history.find_source("Sunday", "Song List\rYou are good (3x)"), saved)
            for changed in (
                "Song List\nYou  are good (3x)",
                "Song List\nYou are Good (3x)",
                "Song List\nYou are good (2x)",
                "Song List You are good (3x)",
            ):
                with self.subTest(message=changed):
                    self.assertIsNone(history.find_source("Sunday", changed))

    def test_generated_whitespace_changes_dedupe_but_lyric_changes_do_not(self):
        with PresentationHistory(self.path) as history:
            saved = history.record("Sunday", "message", content(), presentation("original"))
            spaced = {
                "title": " Sunday\nSong   List ",
                "slides": [{"section": " Praise\t", "lines": ["You  are\ngood (3x) ", " Forever   faithful"]}],
            }
            self.assertEqual(history.find_content("Sunday", spaced), saved)
            changes = [content("You are kind (3x)"), content("You are good (2x)"), content("you are good (3x)")]
            title_change = content()
            title_change["title"] = "Monday Song List"
            changes.append(title_change)
            section_change = content()
            section_change["slides"][0]["section"] = "Worship"
            changes.append(section_change)
            line_order = content()
            line_order["slides"][0]["lines"].reverse()
            changes.append(line_order)
            added_slide = content()
            added_slide["slides"].append({"section": "Worship", "lines": ["Amen"]})
            changes.append(added_slide)
            for changed in changes:
                with self.subTest(content=changed):
                    self.assertIsNone(history.find_content("Sunday", changed))

    def test_slide_order_is_significant(self):
        original = content()
        original["slides"].append({"section": "Worship", "lines": ["Amen"]})
        with PresentationHistory(self.path) as history:
            history.record("Sunday", "message", original, presentation("original"))
            reversed_slides = copy.deepcopy(original)
            reversed_slides["slides"].reverse()
            self.assertIsNone(history.find_content("Sunday", reversed_slides))

    def test_sets_have_independent_versions_and_duplicate_detection(self):
        with PresentationHistory(self.path) as history:
            history.record("Sunday", "message", content(), presentation("sunday"))
            self.assertIsNone(history.lookup("Monday"))
            self.assertIsNone(history.find_source("Monday", "message"))
            self.assertIsNone(history.find_content("Monday", content()))
            monday = history.record("Monday", "message", content(), presentation("monday"))
            self.assertEqual(monday["version"], 1)
            self.assertEqual(history.lookup("Sunday")["presentation"], presentation("sunday"))

    def test_corrupt_json_is_reported_without_replacing_history(self):
        for invalid in ("not json", '{"title": "broken", "slides": []}'):
            with self.subTest(stored=invalid):
                with PresentationHistory(self.path) as history:
                    if history.lookup("Sunday") is None:
                        history.record("Sunday", "original", content(), presentation("original"))
                with closing(sqlite3.connect(self.path)) as connection:
                    with connection:
                        connection.execute("UPDATE presentation_history SET content = ?", (invalid,))
                with PresentationHistory(self.path) as history:
                    with self.assertRaisesRegex(ValueError, "Corrupt presentation history JSON"):
                        history.lookup("Sunday")
                    with self.assertRaisesRegex(ValueError, "Corrupt presentation history JSON"):
                        history.record("Sunday", "changed", content("Changed"), presentation("changed"))
                # Repair the deliberately damaged fixture for the next corrupt form.
                with closing(sqlite3.connect(self.path)) as connection:
                    with connection:
                        connection.execute(
                            "UPDATE presentation_history SET content = ?",
                            ('{"title":"Sunday Song List","slides":[{"section":"Praise",'
                             '"lines":["You are good (3x)","Forever faithful"]}]}',))
                with PresentationHistory(self.path) as history:
                    restored = history.lookup("Sunday")
                    self.assertEqual(restored["version"], 1)
                    self.assertEqual(restored["presentation"], presentation("original"))


if __name__ == "__main__":
    unittest.main()
