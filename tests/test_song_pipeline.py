import io
import json
import os
import runpy
import unittest
from argparse import Namespace
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError, URLError

pipeline = runpy.run_path(str(Path(__file__).resolve().parents[1] / "app" / "presentation_creation" / "pipeline.py"))


class SongPipelineTests(unittest.TestCase):
    def test_keyword_matches_ignore_case_and_line_wrapping(self):
        with patch.dict(pipeline["matches_keywords"].__globals__, {"KEYWORDS": ("song list",)}):
            self.assertTrue(pipeline["matches_keywords"]("Nov 30th SONG\nLIST\nPraise"))

    def test_unrelated_message_does_not_require_api_access(self):
        with patch.dict(os.environ, {}, clear=True):
            self.assertIsNone(pipeline["generate_slide_content"]("Hello everyone"))

    def test_either_configured_keyword_is_enough(self):
        with patch.dict(pipeline["matches_keywords"].__globals__, {"KEYWORDS": ("song list", "praise and worship")}):
            for message in ("Song List for Saturday", "PRAISE AND WORSHIP", "Song List: Praise and Worship"):
                with self.subTest(message=message):
                    self.assertTrue(pipeline["matches_keywords"](message))
            self.assertFalse(pipeline["matches_keywords"]("Rehearsal on Saturday"))

    def test_service_is_a_trigger_word(self):
        for message in ("Sunday 27 December Service", "SERVICE SONGS\nHoly Holy Holy", "Thanksgiving service"):
            with self.subTest(message=message):
                self.assertTrue(pipeline["matches_keywords"](message))

    def test_source_lyrics_and_repeat_instruction_are_preserved(self):
        message = "Nov 30th Song List\nPraise\nYou are good (3x)"
        content = {
            "title": "Nov 30th Song List",
            "slides": [{"section": "Praise", "lines": ["You are good (3x)"]}],
        }
        self.assertEqual(pipeline["validate_slide_content"](content, message), content)

    def test_invented_lyrics_are_rejected(self):
        content = {
            "title": "Song List",
            "slides": [{"section": "", "lines": ["Lyrics not supplied by the sender"]}],
        }
        with self.assertRaisesRegex(ValueError, "not present"):
            pipeline["validate_slide_content"](content, "Song List\nYou are good")

    def test_empty_slide_content_is_rejected(self):
        with self.assertRaisesRegex(ValueError, "no slide content"):
            pipeline["validate_slide_content"]({"title": "Song List", "slides": []}, "Song List")

    def test_blank_lines_and_empty_slides_are_dropped_not_fatal(self):
        content = {
            "title": "Song List",
            "slides": [
                {"section": "Praise", "lines": ["You are good", "  "]},
                {"section": "Praise", "lines": []},
            ],
        }
        self.assertEqual(
            pipeline["validate_slide_content"](content, "Song List\nPraise\nYou are good"),
            {"title": "Song List", "slides": [{"section": "Praise", "lines": ["You are good"]}]},
        )
        only_blank = {"title": "Song List", "slides": [{"section": "", "lines": [""]}]}
        with self.assertRaisesRegex(ValueError, "no slide content"):
            pipeline["validate_slide_content"](only_blank, "Song List")

    def test_ambiguous_update_requires_review_instead_of_publishing(self):
        with self.assertRaisesRegex(ValueError, "Review required"):
            pipeline["validate_slide_content"](
                {"needs_review": "Which of the two repeated songs should change?"},
                "Change the repeated song",
            )

    def test_truncated_generation_is_rejected_even_with_parseable_json(self):
        response = {
            "candidates": [{
                "finishReason": "MAX_TOKENS",
                "content": {"parts": [{"text": json.dumps({
                    "title": "Song List",
                    "slides": [{"section": "", "lines": ["You are good"]}],
                })}]},
            }],
        }
        generate = pipeline["generate_slide_content"]
        with (
            patch.dict(os.environ, {"GEMINI_API_KEY": "test-key"}),
            patch.dict(generate.__globals__, {
                "urlopen": lambda *args, **kwargs: io.StringIO(json.dumps(response)),
            }),
            self.assertRaisesRegex(ValueError, "MAX_TOKENS"),
        ):
            generate("Song List\nPraise and Worship\nYou are good")

    def test_song_split_under_its_numbered_heading_is_merged_before_enrichment(self):
        heading = "1.Hark! the herald angels sing"
        message = f"Christmas Song List\n{heading}\nHark the herald angels sing\nGlory to the newborn King"
        response = {"candidates": [{"finishReason": "STOP", "content": {"parts": [{"text": json.dumps({
            "title": "Christmas Song List",
            "songs": [
                {"section": heading, "lines": [heading, "Hark the herald angels sing"]},
                {"section": heading, "lines": ["Glory to the newborn King"]},
            ],
        })}]}}]}
        captured = []

        def fake_enrich(plan, library):
            captured.append(plan)
            return {"warnings": [], "evaluation": {}}

        generate = pipeline["generate_slide_content"]
        with (
            patch.dict(os.environ, {"GEMINI_API_KEY": "test-key"}),
            patch.dict(generate.__globals__, {
                "urlopen": lambda *args, **kwargs: io.StringIO(json.dumps(response)),
            }),
            patch("app.song_processing.song_enrichment.enrich_song_entries", fake_enrich),
        ):
            generate(message, library={"fingerprint": "test"})
        self.assertEqual(captured[0]["songs"], [{"section": heading, "lines": [
            heading, "Hark the herald angels sing", "Glory to the newborn King",
        ]}])

    def test_altered_model_output_for_a_new_list_falls_back_to_the_posted_lines(self):
        message = "*CHRISTMAS SERVICE DECEMBER 25TH*\n\n*HYMN* {*256*} - BECAUSE HE LIVES"
        response = {"candidates": [{"finishReason": "STOP", "content": {"parts": [{"text": json.dumps({
            "title": "Christmas Service December 25th",
            "songs": [{"section": "Hymn 256", "lines": ["Because He Lives"]}],
        })}]}}]}
        captured = []

        def fake_enrich(plan, library):
            captured.append(plan)
            return {"warnings": [], "evaluation": {}}

        generate = pipeline["generate_slide_content"]
        with (
            patch.dict(os.environ, {"GEMINI_API_KEY": "test-key"}),
            patch.dict(generate.__globals__, {
                "urlopen": lambda *args, **kwargs: io.StringIO(json.dumps(response)),
            }),
            patch("app.song_processing.song_enrichment.enrich_song_entries", fake_enrich),
        ):
            result = generate(message, library={"fingerprint": "test"})
        self.assertEqual(captured[0]["title"], "*CHRISTMAS SERVICE DECEMBER 25TH*")
        self.assertEqual(captured[0]["songs"], [{"section": "", "lines": ["*HYMN* {*256*} - BECAUSE HE LIVES"]}])
        self.assertFalse(result["evaluation"]["segmentation_complete"])

    def ask(self, *replies, clock=None):
        """Generate a deck while Gemini gives each reply in turn; returns (result, waits, calls)."""
        generate, waits, calls = pipeline["generate_slide_content"], [], []

        def urlopen(request, timeout=None):
            calls.append(request)
            reply = replies[min(len(calls), len(replies)) - 1]
            if isinstance(reply, int):
                raise HTTPError("https://x", reply, "error", {}, None)
            if isinstance(reply, Exception):
                raise reply
            return io.StringIO(json.dumps(reply))

        fake_time = Namespace(sleep=waits.append, monotonic=clock or (lambda: sum(waits)))
        with (patch.dict(os.environ, {"GEMINI_API_KEY": "test-key"}),
              patch.dict(generate.__globals__, {"urlopen": urlopen, "time": fake_time})):
            try:
                result = generate("Song List\nYou are good")
            except ValueError as error:
                result = str(error)
        return result, waits, len(calls)

    def test_a_busy_gemini_is_tried_again(self):
        good = {"candidates": [{"finishReason": "STOP", "content": {"parts": [{"text": json.dumps(
            {"title": "Song List", "slides": [{"section": "", "lines": ["You are good"]}]})}]}}]}
        result, waits, calls = self.ask(503, 429, URLError("offline"), TimeoutError(), ConnectionResetError(), good)
        self.assertEqual(result["slides"], [{"section": "", "lines": ["You are good"]}])
        self.assertEqual((waits, calls), ([10, 30, 60, 120, 240], 6))

    def test_retries_end_and_other_errors_are_not_retried(self):
        result, waits, calls = self.ask(503)
        self.assertIn("HTTP 503", result)
        self.assertEqual((sum(waits), calls), (460, 6))
        for code in (400, 403, 404):
            result, waits, calls = self.ask(code)
            self.assertIn(f"HTTP {code}", result)
            self.assertEqual((waits, calls), ([], 1))
        ticks = iter(range(0, 10_000, 200))  # Each try hangs: stop early, within the job's time limit.
        result, waits, calls = self.ask(TimeoutError(), clock=lambda: next(ticks))
        self.assertIn("Could not reach Gemini", result)
        self.assertEqual((waits, calls), ([10, 30], 3))

    def test_blocked_prompt_is_reported_without_missing_candidate_error(self):
        generate = pipeline["generate_slide_content"]
        with (
            patch.dict(os.environ, {"GEMINI_API_KEY": "test-key"}),
            patch.dict(generate.__globals__, {
                "urlopen": lambda *args, **kwargs: io.StringIO(
                    '{"promptFeedback": {"blockReason": "SAFETY"}}'
                ),
            }),
            self.assertRaisesRegex(ValueError, "blocked the message"),
        ):
            generate("Song List\nPraise and Worship\nYou are good")

    def test_whatsapp_mentions_are_removed_but_lyrics_and_emails_kept(self):
        message = ("Song List\nI will sing your praise @2345528113808\n"
                   "@164020573180067 @191285176610939\nWrite to choir@church.org\n"
                   "Hallelujah @ 3 o'clock")
        self.assertEqual(pipeline["remove_mentions"](message),
                         "Song List\nI will sing your praise\n"
                         "Write to choir@church.org\nHallelujah @ 3 o'clock")

    def test_title_only_song_mode_output_can_be_empty_for_source_fallback(self):
        validate = pipeline["validate_slide_content"]
        content = {"title": "Christmas Service", "slides": []}
        self.assertEqual(validate(content, "Christmas Service\nHymn 256", allow_empty=True)["slides"], [])
        with self.assertRaises(ValueError):
            validate(content, "Christmas Service\nHymn 256")

    def test_message_heading_is_dropped_from_the_start_of_a_song(self):
        plan = {"title": "", "songs": [
            {"section": "", "lines": ["*CHRISTMAS SERVICE*", "*HYMN* 256 - BECAUSE HE LIVES"]},
            {"section": "", "lines": ["*Christmas Service*"]},
        ]}
        self.assertEqual(pipeline["_without_heading"](plan, "*CHRISTMAS SERVICE*")["songs"],
                         [{"section": "", "lines": ["*HYMN* 256 - BECAUSE HE LIVES"]}])

    def test_group_mentions_and_invisible_characters_are_removed(self):
        message = "*CHRISTMAS SERVICE DECEMBER 25TH*\n\n*HYMN* {*256*} - BECAUSE HE LIVES\n\u200b@all"
        self.assertEqual(pipeline["remove_mentions"](message),
                         "*CHRISTMAS SERVICE DECEMBER 25TH*\n\n*HYMN* {*256*} - BECAUSE HE LIVES")
        self.assertEqual(pipeline["remove_mentions"]("Praise @Everyone\nfall@all.org"), "Praise\nfall@all.org")


if __name__ == "__main__":
    unittest.main()
