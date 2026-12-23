import json
import os
import tempfile
import unittest
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
from unittest import mock

from app.presentation_creation import pipeline
from app.whatsapp_group import whatsapp_runner


class KeywordTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        runtime = Path(self.tmp.name)
        self.env = mock.patch.dict(os.environ, {"SONG_RUNTIME_DIR": str(runtime)})
        self.env.start()
        self.state = mock.patch.object(whatsapp_runner, "STATE", runtime / "whatsapp")
        self.state.start()
        self.secure = mock.patch.object(whatsapp_runner, "secure_state", lambda: None)
        self.secure.start()
        self.runtime = runtime

    def tearDown(self):
        self.secure.stop()
        self.state.stop()
        self.env.stop()
        self.tmp.cleanup()

    def run_keywords(self, *words):
        out = StringIO()
        with redirect_stdout(out):
            code = whatsapp_runner.manage_keywords(words[0] if words else None, list(words[1:]))
        return code, json.loads(out.getvalue())

    def test_built_in_keywords_apply_without_a_file(self):
        self.assertEqual(pipeline.configured_keywords(), pipeline.KEYWORDS)
        self.assertTrue(pipeline.matches_keywords("Sunday Song List"))

    def test_adding_a_word_saves_it_and_requests_a_backfill(self):
        code, result = self.run_keywords("add", "Hymns  for", "song list")
        self.assertEqual(code, 0)
        self.assertEqual(result["keywords"], [*pipeline.KEYWORDS, "Hymns for"])
        self.assertTrue(pipeline.matches_keywords("HYMNS FOR Sunday"))
        request = json.loads((self.runtime / "whatsapp" / "backfill-request.json").read_text(encoding="utf-8"))
        self.assertEqual(request["reason"], "keyword added: Hymns for")

    def test_re_adding_an_existing_word_does_not_request_a_backfill(self):
        self.run_keywords("add", "SONG LIST")
        self.assertFalse((self.runtime / "whatsapp" / "backfill-request.json").exists())

    def test_removing_words_and_keeping_at_least_one(self):
        self.run_keywords("remove", "service")
        self.assertNotIn("service", pipeline.configured_keywords())
        self.assertFalse(pipeline.matches_keywords("Thanksgiving service"))
        with self.assertRaises(ValueError):
            whatsapp_runner.manage_keywords("remove", list(pipeline.configured_keywords()))

    def test_unreadable_file_falls_back_to_built_in_words(self):
        pipeline.keywords_file().write_text("{not json", encoding="utf-8")
        with self.assertLogs(pipeline.__name__, "WARNING"):
            self.assertEqual(pipeline.configured_keywords(), pipeline.KEYWORDS)


if __name__ == "__main__":
    unittest.main()
