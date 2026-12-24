import tempfile
import unittest
from pathlib import Path

from app.song_processing.hymn_format import (
    hymn_rules,
    hymn_slides,
    is_hymn,
    load_rules,
    lyric_slides,
    without_format_lines,
)
from app.song_processing.learned_songs import learn_from_decks
from app.song_processing.song_enrichment import enrich_song_entries
from tests.test_learned_songs import FakeDrive, FakeSlides, page

RULES = {"verse_label": "Verse {number}", "chorus_label": "Chorus", "max_lines_together": 10, "closing_line": "Amen"}
V1, V2, V3 = (["Lantern morning over the harbour", "Silver water carries the song"],
              ["Winter orchards wait in the silence", "Every branch remembers the spring"],
              ["Evening travellers gather together", "Bread and candle light on the table"])
CHORUS = ["Glory rises over the mountain", "Glory rests on valley and shore"]
SHOWN = [["Verse 1", *V1, "Chorus", *CHORUS], ["Verse 2", *V2, "Chorus", *CHORUS],
         ["Verse 3", *V3, "Chorus", *CHORUS, "Amen"]]


def lines(stanzas, marked=None, **changes):
    return [slide["lines"] for slide in hymn_slides(stanzas, marked, {**RULES, **changes})]


def hymn(stanzas, name="#901- Lantern Morning.pptx"):
    return {"id": "h", "name": name, "title": "Lantern Morning", "slides": stanzas}


def make(record, posted=None, section=""):
    return enrich_song_entries({"title": "", "songs": [{"section": section, "lines": posted or V1}]},
                               {"songs": [record]})


class HymnLayoutTests(unittest.TestCase):
    def test_the_projects_rules_show_no_verse_heading(self):
        self.assertEqual([slide["lines"] for slide in hymn_slides([V1, CHORUS, V2], 1)],
                         [[*V1, "Chorus", *CHORUS], [*V2, "Chorus", *CHORUS, "Amen"]])

    def test_every_way_a_file_marks_its_chorus_gives_the_same_slides(self):
        for name, stanzas in {
            "on every slide": [V1 + CHORUS, V2 + CHORUS, V3 + CHORUS],
            "label line on every slide": [[*verse, "(REFRAIN)", *CHORUS] for verse in (V1, V2, V3)],
            "label on the same line": [[*verse, "Refrain: " + CHORUS[0], CHORUS[1]] for verse in (V1, V2, V3)],
            "own labelled slide once": [V1, ["Refrain", *CHORUS], V2, V3],
            "own slide after every verse": [V1, CHORUS, V2, CHORUS, V3, CHORUS],
            "label only after later verses": [[*V1, "Chorus", *CHORUS], [*V2, "(Chorus)"], [*V3, "(Chorus)"]],
        }.items():
            with self.subTest(name):
                self.assertEqual(lines(stanzas), SHOWN)
        self.assertEqual(lines([V1, CHORUS, V2, V3], marked=1), SHOWN)

    def test_a_chorus_sung_first_opens_the_hymn_and_follows_every_verse(self):
        self.assertEqual(lines([["Chorus", *CHORUS], V1, V2]), [
            ["Chorus", *CHORUS], ["Verse 1", *V1, "Chorus", *CHORUS], ["Verse 2", *V2, "Chorus", *CHORUS, "Amen"]])

    def test_no_chorus_is_invented(self):
        self.assertEqual(lines([V1, V2]), [["Verse 1", *V1], ["Verse 2", *V2, "Amen"]])
        # Two of four verses ending alike is chance, not a chorus.
        self.assertNotIn("Chorus", sum(lines([V1 + CHORUS, V2 + CHORUS, V3, V3[::-1]]), []))

    def test_answering_line_that_ends_the_verse_stays_in_the_verse(self):
        answer = "Nothing but the lantern of heaven"
        stanzas = [[verse[0], answer, verse[1], answer, *CHORUS] for verse in (V1, V2, V3)]
        self.assertEqual(lines(stanzas)[0], ["Verse 1", V1[0], answer, V1[1], answer, "Chorus", *CHORUS])

    def test_chorus_moves_to_the_next_slide_only_past_the_line_limit(self):
        self.assertEqual(lines([V1 + CHORUS, V2 + CHORUS], max_lines_together=4),
                         [SHOWN[0], [*SHOWN[1], "Amen"]])
        self.assertEqual(lines([V1 + CHORUS, V2 + CHORUS], max_lines_together=3), [
            ["Verse 1", *V1], ["Chorus", *CHORUS], ["Verse 2", *V2], ["Chorus", *CHORUS, "Amen"]])

    def test_amen_is_added_once_and_the_files_own_is_kept(self):
        self.assertEqual(lines([V1, [*V2, "AMEN!"]])[-1], ["Verse 2", *V2, "AMEN!"])
        self.assertEqual(lines([V1, V2, ["Amen"]])[-1], ["Verse 2", *V2, "Amen"])
        self.assertEqual(lines([V1, [*V2, "Alleluia! Amen!"]])[-1], ["Verse 2", *V2, "Alleluia! Amen!"])
        self.assertEqual(lines([V1, V2], closing_line="")[-1], ["Verse 2", *V2])

    def test_labels_can_be_turned_off(self):
        self.assertEqual(lines([[*V1, "(REFRAIN)", *CHORUS]], verse_label="", chorus_label=""),
                         [[*V1, *CHORUS, "Amen"]])


class HymnPipelineTests(unittest.TestCase):
    def test_hymns_are_recognised_by_file_or_message(self):
        for name in ("#256- Because he lives.pptx", "644 onward christian soldier.pptx", "Hymn- Singing glory.ppt"):
            self.assertTrue(is_hymn({"name": name}), name)
        for name in ("Way Maker.pptx", "050315.pptx", "2016 Fathers day.pptx", "Hymn Medley.pptx",
                     "4 with Long life.pptx"):
            self.assertFalse(is_hymn({"name": name}), name)
        self.assertTrue(is_hymn({"name": "x"}, lines=["*HYMN* {*256*} - BECAUSE HE LIVES"]))
        self.assertTrue(is_hymn({"name": "x"}, section="Hymns"))
        self.assertFalse(is_hymn({"name": "x"}, section="Praise", lines=["Sing hymns of joy"]))

    def test_rules_apply_to_hymns_only_and_lyric_checks_still_pass(self):
        stored = [V1, ["Refrain", *CHORUS], V2, V3]
        result = make(hymn(stored))
        self.assertEqual([slide["lines"] for slide in result["slides"]],
                         [[*V1, "Chorus", *CHORUS], [*V2, "Chorus", *CHORUS], [*V3, "Chorus", *CHORUS, "Amen"]])
        for key in ("source_fidelity", "completeness", "order_preserved", "repeats_preserved"):
            self.assertTrue(result["evaluation"][key], key)
        song = make(hymn([V1, V2], name="Lantern Morning.pptx"))
        self.assertEqual([slide["lines"] for slide in song["slides"]], [V1, V2])
        self.assertEqual(make(hymn([V1, V2], name="Lantern Morning.pptx"), section="Hymn")["slides"][1]["lines"],
                         [*V2, "Amen"])

    def test_an_update_builds_on_lyrics_not_headings(self):
        slides = make(hymn([V1, ["Refrain", *CHORUS], V2]))["slides"]
        self.assertEqual([slide["lines"] for slide in lyric_slides(slides)], [V1 + CHORUS, V2])

    def test_corrections_never_learn_headings_or_the_added_amen(self):
        content = make(hymn([V1 + CHORUS, V2 + CHORUS]))
        fixed = [list(slide["lines"]) for slide in content["slides"]]
        fixed[1][0] = "Winter orchard waits in the silence"

        def learn(pages, deck):
            drive = FakeDrive({"deck1": {"name": "n", "modifiedTime": "t1"}})
            with tempfile.TemporaryDirectory() as folder:
                return learn_from_decks([{"content": deck, "presentation": {"id": "deck1"}}], drive,
                                        FakeSlides({"deck1": [page("\n".join(p)) for p in pages]}),
                                        Path(folder) / "learned.json")["songs"]
        untouched = learn([slide["lines"] for slide in content["slides"]], content)
        self.assertEqual([song["slides"] for song in untouched], [[V1 + CHORUS, V2 + CHORUS]])
        learned = learn(fixed, content)
        self.assertEqual(learned[0]["slides"], [V1 + CHORUS, ["Winter orchard waits in the silence", V2[1], *CHORUS]])

    def test_headings_someone_deleted_are_not_missed(self):
        slide = {"lines": ["Verse 1", *V1, "Amen"], "format_lines": [0, 3]}
        self.assertEqual(without_format_lines(slide["lines"], slide), V1)
        self.assertEqual(without_format_lines(V1, slide), V1)


class RulesFileTests(unittest.TestCase):
    def test_the_projects_rules_file_is_valid(self):
        self.assertEqual(hymn_rules(), {**RULES, "verse_label": ""})

    def test_mistakes_name_the_rule(self):
        good = 'verse_label = "V"\nchorus_label = "C"\nclosing_line = ""\n'
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "rules.toml"
            for text, problem in ((good, "max_lines_together"), (good + 'max_lines_together = "ten"', "whole number"),
                                  (good + "max_lines_together = 0", "at least 1"),
                                  (good + "max_lines_together = 9\ncolour = 1", "colour"), ("verse_label = ", "read")):
                path.write_text(text, encoding="utf-8")
                with self.assertRaisesRegex(ValueError, problem):
                    load_rules(path)


if __name__ == "__main__":
    unittest.main()
