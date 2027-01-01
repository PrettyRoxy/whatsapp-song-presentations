import unittest
from unittest.mock import patch
from urllib.error import HTTPError, URLError

from app.evaluation_reports.evaluation_report import build_report
from app.song_processing import hymn_check

VERSES = ["Harbour light is burning brightly over silver water tonight for travellers",
          "Morning finds the weary sailor resting safe beside the shore again",
          "Lanterns swing along the quiet pier until the dawning breaks above"]
OPEN = ("<h3>Other</h3>\n<p>\n1. Nothing here is like the song we want at all\n</p>"
        "<h3>Harbour Light</h3>\n<p>\n" + "\n</p><p>\n".join(f"{n}. {text}" for n, text in enumerate(VERSES, 1))
        + "\n</p><p><i>Words: A. Writer.<br/>copyright: public domain.</i></p>\n<hr/>")
TIMELESS = "<div class='verses' x='y'><ol><li class=\"first\">" + "</li>\n<li>".join(VERSES) + "</li></ol></div>"


class HymnCheckTests(unittest.TestCase):
    def setUp(self):
        hymn_check._open_hymnal.cache_clear()
        self.addCleanup(hymn_check._open_hymnal.cache_clear)
        self.pages, self.asked = {hymn_check.OPEN_HYMNAL: OPEN}, []

        def fetch(url):
            self.asked.append(url)
            page = self.pages.get(url, HTTPError(url, 404, "", {}, None))
            if isinstance(page, Exception):
                raise page
            return page
        patcher = patch.object(hymn_check, "_fetch", fetch)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_a_missing_verse_is_named_by_its_first_words(self):
        self.assertEqual(hymn_check.check_hymn("Harbour light", [VERSES[0], VERSES[2]]),
                         {"source": "Open Hymnal", "missing": ["Morning finds the weary sailor resting safe"]})

    def test_all_verses_and_small_wording_differences_are_not_flagged(self):
        mine = [VERSES[0].replace("brightly", "softly"), VERSES[1].replace("weary", "tired"), VERSES[2], "Amen"]
        self.assertEqual(hymn_check.check_hymn("Harbour light", mine), {"source": "Open Hymnal", "missing": []})

    def test_the_second_hymnal_is_used_when_the_first_lacks_the_hymn_or_is_down(self):
        self.pages[hymn_check.TIMELESS_TRUTHS + "Harbour_Light_of_the_Sea/"] = TIMELESS
        for first in ("<h3>Other</h3><p>1. Something else entirely</p>", URLError("down")):
            hymn_check._open_hymnal.cache_clear()
            self.pages[hymn_check.OPEN_HYMNAL] = first
            self.assertEqual(hymn_check.check_hymn("#95 Harbour light Of The sea", VERSES[:2]),
                             {"source": "Timeless Truths", "missing": ["Lanterns swing along the quiet pier until"]})

    def test_labels_and_marks_are_not_part_of_the_opening(self):
        self.pages[hymn_check.OPEN_HYMNAL] = OPEN.replace("2. Morning", "\u0394 2. Morning").replace(
            "3. Lanterns", "Refrain: Lanterns")
        missing = hymn_check.check_hymn("Harbour light", [VERSES[0]])["missing"]
        self.assertEqual([opening.split()[0] for opening in missing], ["Morning", "Lanterns"])

    def test_not_found_and_unreachable_are_told_apart(self):
        self.assertIsNone(hymn_check.check_hymn("Zebra", ["Zebra quilt violet umbrella xylophone"])["source"])
        hymn_check._open_hymnal.cache_clear()
        self.pages[hymn_check.OPEN_HYMNAL] = TimeoutError("slow")
        self.assertEqual(hymn_check.check_hymn("Harbour light", VERSES)["source"], "unreachable")

    def test_only_hymns_are_checked_and_slides_never_change(self):
        slides = [{"section": "", "lines": [VERSES[0]], "source": {"id": "a", "name": "#95 Harbour light.pptx",
                                                                  "title": "Harbour light"}},
                  {"section": "Praise", "lines": ["Way maker"],
                   "source": {"id": "b", "name": "Way.pptx", "title": "Way"}}]
        content = {"title": "", "slides": slides, "evaluation": {"entries": []}}
        checked = hymn_check.with_verse_checks(content)
        self.assertEqual([check["slide_index"] for check in checked["evaluation"]["verse_checks"]], [0])
        self.assertEqual(checked["slides"], slides)
        self.assertNotIn("verse_checks", content["evaluation"])

    def test_the_verses_of_one_hymn_are_checked_together(self):
        content = {"title": "", "evaluation": {}, "slides": [
            {"section": "", "lines": [verse], "entry_index": index} for index, verse in enumerate(VERSES)]}
        checks = hymn_check.with_verse_checks(content, one_hymn=True)["evaluation"]["verse_checks"]
        self.assertEqual(checks, [{"slide_index": 0, "source": "Open Hymnal", "missing": []}])


class VerseReportTests(unittest.TestCase):
    def report(self, **check):
        return build_report({"title": "", "slides": [{"section": "", "lines": ["A"], "entry_index": 0}], "evaluation": {
            "entries": [{"entry_index": 0, "status": "matched"}],
            "verse_checks": [{"slide_index": 0, **check}]}}, {"url": "https://example.test"})

    def test_the_report_names_missing_verses_and_says_slides_are_unchanged(self):
        report = self.report(source="Open Hymnal", missing=["One", "Two"])
        problem = next(item for item in report["problems"] if item["heading"] == "A hymnal has more verses")
        self.assertIn("Open Hymnal has 2 verses not on the slides: “One…”; “Two…”.", problem["detail"])
        self.assertIn("the slides were not changed", problem["action"])
        self.assertIn("“One…”", report["songs"][0]["detail"])

    def test_the_report_says_when_verses_could_not_be_checked(self):
        for source, words in ((None, "no outside hymnal has 1 hymn"), ("unreachable", "unavailable for 1 hymn")):
            self.assertTrue(any(words in line for line in self.report(source=source, missing=[])["limitations"]))
        complete = self.report(source="Open Hymnal", missing=[])
        self.assertTrue(any("1 hymn has every verse" in line for line in complete["successes"]))
        self.assertFalse(any("not checked" in line for line in complete["limitations"]))


if __name__ == "__main__":
    unittest.main()
