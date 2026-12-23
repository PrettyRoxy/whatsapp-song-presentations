import tempfile
import unittest
from pathlib import Path

from app.song_processing.learned_songs import learn_from_decks
from app.song_processing.song_enrichment import enrich_song_entries

POSTED = ["2. Brighter than the morning star you shine"]
FULL = ["Brighter than the morning star you shine", "Over every valley, over every hill",
        "We lift our voices high"]


class Call:
    def __init__(self, run):
        self.run = run

    def execute(self):
        return self.run()


class FakeDrive:
    def __init__(self, decks):
        self.decks = decks

    def files(self):
        return self

    def get(self, fileId, **_):
        def run():
            if fileId not in self.decks:
                raise RuntimeError("404 not found")
            return {"id": fileId, **self.decks[fileId]}
        return Call(run)


class FakeSlides:
    def __init__(self, pages):
        self.pages = pages
        self.reads = []

    def presentations(self):
        return self

    def get(self, presentationId):
        self.reads.append(presentationId)
        return Call(lambda: {"slides": self.pages[presentationId]})


def page(*texts):
    return {"pageElements": [{"shape": {"text": {"textElements": [{"textRun": {"content": text}}]}}}
                             for text in texts]}


def published(posted=POSTED):
    content = enrich_song_entries({"title": "Sunday Song List", "songs": [
        {"section": "Praise", "lines": posted}]}, {"songs": []})
    return {"content": content, "presentation": {"id": "deck1", "url": "https://example.test/deck1"}}


class LearnedSongTests(unittest.TestCase):
    def learn(self, lyric_text, modified="t1", slides=None):
        slides = slides or FakeSlides({"deck1": [page("Sunday Song List", lyric_text)]})
        drive = FakeDrive({"deck1": {"name": "Sunday Song List", "modifiedTime": modified}})
        return learn_from_decks([published()], drive, slides, self.path), slides

    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.path = Path(self.temporary.name) / "learned_songs.json"

    def tearDown(self):
        self.temporary.cleanup()

    def test_completed_slide_is_learned_and_fills_in_the_next_post(self):
        learned, _ = self.learn("\n".join(FULL))
        self.assertEqual(len(learned["songs"]), 1)
        later = enrich_song_entries({"title": "Next Sunday", "songs": [
            {"section": "Praise", "lines": ["Brighter than the morning star you shine"]}]}, learned)
        self.assertEqual([line for slide in later["slides"] for line in slide["lines"]], FULL)
        self.assertEqual(later["evaluation"]["unresolved_entries"], [])

    def test_untouched_or_replaced_slides_are_not_learned(self):
        untouched, _ = self.learn("Brighter than the morning star you shine")
        self.assertEqual(untouched["songs"], [])
        replaced, _ = self.learn("A completely different hymn\nWith other words entirely\nAnd a third line", "t2")
        self.assertEqual(replaced["songs"], [])

    def test_unchanged_deck_is_not_read_again_and_learning_persists(self):
        first, slides = self.learn("\n".join(FULL))
        second, _ = self.learn("\n".join(FULL), slides=slides)
        self.assertEqual(slides.reads, ["deck1"])
        self.assertEqual(second["songs"], first["songs"])
        self.assertEqual(second["fingerprint"], first["fingerprint"])

    def test_corrections_across_a_songs_verse_slides_are_learned_together(self):
        verses = [["Harbour light verse one a", "Harbour light verse one b", "Harbour light verse one c"],
                  ["Harbour light verse two a", "Harbour light verse two b", "Harbour light verse two c"]]
        library = {"songs": [{"id": "harbour", "name": "Harbour.pptx", "title": "Harbour Light", "slides": verses}]}
        content = enrich_song_entries({"title": "Sunday Song List", "songs": [
            {"section": "Praise", "lines": ["Harbour light verse one a"]}]}, library)
        self.assertEqual(len(content["slides"]), 2)
        fixed = [verses[0], ["Harbor light verse two a", "Harbour light verse two b", "Harbour light verse two c"]]
        slides = FakeSlides({"deck1": [page("\n".join(fixed[0])), page("\n".join(fixed[1]))]})
        drive = FakeDrive({"deck1": {"name": "Sunday Song List", "modifiedTime": "t9"}})
        learned = learn_from_decks([{"content": content, "presentation": {"id": "deck1"}}], drive, slides, self.path)
        self.assertEqual(len(learned["songs"]), 1)
        self.assertEqual(learned["songs"][0]["slides"], fixed)

    def test_deck_with_added_slides_is_skipped(self):
        slides = FakeSlides({"deck1": [page("\n".join(FULL)), page("Announcements")]})
        learned, _ = self.learn("", slides=slides)
        self.assertEqual(learned["songs"], [])


if __name__ == "__main__":
    unittest.main()
