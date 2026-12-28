import copy
import json
import unittest

from app.evaluation_reports.evaluation_report import build_report, report_notes
from app.song_processing.song_enrichment import enrich_song_entries
from app.song_processing.song_plan import check_plan_coverage

SOURCE = {
    "id": "private-source-id", "name": "Lantern River.pro", "title": "Lantern River",
    "modified_time": "2026-11-01T00:00:00Z",
    "slides": [["Silver lanterns guide our footsteps", "Through the quiet cedar valley"],
               ["Morning paints the distant hillside", "We will carry hope together"]],
}
PRESENTATION = {"id": "saved-deck", "url": "https://example.test/presentation"}


def prepared(*entries, songs=None, warnings=None):
    return enrich_song_entries(
        {"title": "Sunday songs", "songs": [
            {"section": section, "lines": lines} for section, lines in entries
        ]},
        {"songs": [copy.deepcopy(SOURCE)] if songs is None else songs,
         "warnings": warnings or []},
    )


def problem_text(report):
    return " ".join(" ".join(problem.values()) for problem in report["problems"])


class EvaluationReportTests(unittest.TestCase):
    def test_seven_unresolved_entries_map_to_eleven_slides_without_warning_flood(self):
        entry_for_slide = [0, 0, 1, 1, 2, 3, 3, 4, 5, 5, 6]
        warnings = [
            f"Excluded hidden-{i}.pro (private-{i}): Image-based audience slide has no editable lyrics; "
            f"provide the referenced media or a text lyric export: C:\\private\\image-{i}.png."
            for i in range(250)
        ] + [f"Excluded other-{i}.pdf (secret-{i}): unsupported song-library format." for i in range(4)]
        content = {
            "title": "Sunday songs",
            "slides": [{"entry_index": index, "section": "Praise", "lines": [f"Supplied opening {index + 1}"]}
                       for index in entry_for_slide],
            "warnings": warnings, "sources": [],
            "evaluation": {"entries": [{"entry_index": index, "status": "unresolved"} for index in range(7)],
                           "unresolved_entries": list(range(7)), "checks": [],
                           "source_fidelity": True, "order_preserved": True, "repeats_preserved": True},
        }
        report = build_report(content, PRESENTATION)
        self.assertEqual(report["counts"], {"slides": 11, "songs": 7, "matched": 0, "online": 0,
                                            "unresolved": 7, "library_issues": 254})
        self.assertEqual([song["slides"] for song in report["songs"]],
                         [[1, 2], [3, 4], [5], [6, 7], [8], [9, 10], [11]])
        self.assertTrue(all(song["status"] == "Unmatched excerpt" for song in report["songs"]))
        self.assertTrue(all("full lyrics" in song["action"] for song in report["songs"]))
        self.assertEqual(len(report["problems"]), 3)
        serialized = json.dumps(report)
        for diagnostic in ("private-", "hidden-", "C:\\private", "secret-", "image-249"):
            self.assertNotIn(diagnostic, serialized)
        notes = report_notes(report, "https://example.test/report.pdf")
        self.assertIn("No full songs were verified", notes)
        self.assertIn("11 slides", notes)
        self.assertIn("https://example.test/report.pdf", notes)
        self.assertIn("editable", notes)
        self.assertLess(len(notes), 2000)
        self.assertNotIn("Excluded", notes)

    def test_merged_entries_and_repeated_source_have_only_their_actual_slides(self):
        content = prepared(
            ("Praise", ["Silver lanterns guide our footsteps"]),
            ("Praise", ["Morning paints the distant hillside"]),
            ("Praise", ["Unidentified supplied opening"]),
            ("Praise", ["Silver lanterns guide our footsteps"]),
            ("Worship", ["Silver lanterns guide our footsteps"]),
        )
        report = build_report(content, PRESENTATION)
        self.assertEqual([song["slides"] for song in report["songs"]],
                         [[1, 2], [1, 2], [3], [4, 5], [6, 7]])
        self.assertEqual([song["section"] for song in report["songs"]],
                         ["Praise", "Praise", "Praise", "Praise", "Worship"])
        self.assertEqual([song["label"] for song in report["songs"]],
                         ["Lantern River", "Lantern River", "Unidentified supplied opening",
                          "Lantern River", "Lantern River"])
        self.assertEqual(report["counts"]["matched"], 4)
        self.assertEqual(report["counts"]["unresolved"], 1)

    def test_excerpt_number_prefix_is_removed_only_from_the_display_label(self):
        content = prepared(("Praise", ["1.Hallelujah supplied opening"]), songs=[])
        original_lines = copy.deepcopy(content["slides"][0]["lines"])
        report = build_report(content, PRESENTATION)
        self.assertEqual(report["songs"][0]["label"], "Hallelujah supplied opening")
        self.assertEqual(content["slides"][0]["lines"], original_lines)

    def test_numbered_source_title_is_not_changed(self):
        source = copy.deepcopy(SOURCE)
        source["title"] = "1. Lantern River"
        content = prepared(("Praise", ["Silver lanterns guide our footsteps"]), songs=[source])
        report = build_report(content, PRESENTATION)
        self.assertEqual(report["songs"][0]["label"], "1. Lantern River")

    def test_explicit_provenance_and_source_blocks_can_be_mixed_without_cross_mapping(self):
        content = prepared(
            ("Praise", ["Silver lanterns guide our footsteps"]),
            ("Worship", ["Silver lanterns guide our footsteps"]),
        )
        content["slides"][0]["source"]["entry_indices"] = [0]
        report = build_report(content, PRESENTATION)
        self.assertEqual([song["slides"] for song in report["songs"]], [[1, 2], [3, 4]])

    def test_explicit_slide_provenance_works_without_a_separate_sources_list(self):
        content = prepared(("Praise", ["Silver lanterns guide our footsteps"]))
        for slide in content["slides"]:
            slide["source"]["entry_indices"] = [0]
        content["sources"] = []
        report = build_report(content, PRESENTATION)
        self.assertEqual(report["songs"][0]["slides"], [1, 2])
        self.assertEqual(report["songs"][0]["label"], "Lantern River")

    def test_ambiguous_version_and_wording_conflict_have_different_remedies(self):
        alternate = copy.deepcopy(SOURCE)
        alternate.update(id="alternate-private-id", title="Another River")
        alternate["slides"] = [SOURCE["slides"][0], ["A different ending waits beyond us"]]
        ambiguous = build_report(prepared(
            ("Praise", ["Silver lanterns guide our footsteps"]), songs=[SOURCE, alternate]), PRESENTATION)
        conflict = build_report(prepared(
            ("Worship", ["Silver lanterns guide our footsteps", "We take the unexpected highway"])), PRESENTATION)
        self.assertEqual(ambiguous["songs"][0]["status"], "Version choice needed")
        self.assertIn("Choose", ambiguous["songs"][0]["action"])
        self.assertIn("version", ambiguous["songs"][0]["action"])
        self.assertEqual(conflict["songs"][0]["status"], "Wording conflict")
        self.assertIn("wording", conflict["songs"][0]["action"])
        self.assertEqual(ambiguous["songs"][0]["slides"], [1])
        self.assertEqual(conflict["songs"][0]["slides"], [1])
        self.assertEqual(ambiguous["counts"]["unresolved"], 1)
        self.assertEqual(conflict["counts"]["unresolved"], 1)

    def test_each_failed_source_check_requires_the_specific_correction(self):
        content = prepared(("Praise", ["Silver lanterns guide our footsteps"]))
        cases = (("source_fidelity", "wording"), ("completeness", "missing lyrics"),
                 ("order_preserved", "order"), ("repeats_preserved", "repeat"))
        for check, remedy in cases:
            with self.subTest(check=check):
                changed = copy.deepcopy(content)
                changed["evaluation"]["checks"][0][check] = False
                report = build_report(changed, PRESENTATION)
                song = report["songs"][0]
                self.assertEqual(song["status"], "Source checks need review")
                self.assertIn(remedy, song["action"])
                self.assertEqual(song["slides"], [1, 2])
                self.assertIn("No full songs were verified", report["overview"])
                self.assertEqual(report["counts"]["matched"], 1)

    def test_missing_check_evidence_cannot_be_replaced_by_aggregate_true_flags(self):
        content = prepared(("Praise", ["Silver lanterns guide our footsteps"]))
        content["evaluation"]["checks"] = []
        report = build_report(content, PRESENTATION)
        self.assertEqual(report["songs"][0]["status"], "Source checks unavailable")
        self.assertIn("No full songs were verified", report["overview"])
        self.assertIn("completeness", report["songs"][0]["detail"])
        self.assertIn("repeat", report["songs"][0]["action"])

    def test_one_missing_check_does_not_count_as_a_full_source_pass(self):
        content = prepared(("Praise", ["Silver lanterns guide our footsteps"]))
        del content["evaluation"]["checks"][0]["repeats_preserved"]
        report = build_report(content, PRESENTATION)
        self.assertEqual(report["songs"][0]["status"], "Source checks unavailable")
        self.assertIn("repeat instructions", report["songs"][0]["detail"])
        self.assertIn("No full songs were verified", report["overview"])

    def test_empty_song_set_never_passes_by_vacuous_true_checks(self):
        report = build_report({"slides": [], "evaluation": {
            "checks": [], "source_fidelity": True, "completeness": True,
            "order_preserved": True, "repeats_preserved": True, "complete": True,
        }}, PRESENTATION)
        self.assertEqual(report["counts"]["matched"], 0)
        self.assertTrue(report["problems"])
        self.assertIn("No full songs were verified", report["overview"])

    def test_grouping_fallback_preserves_message_and_requests_boundary_review(self):
        plan, warnings = check_plan_coverage({"title": "Sunday songs", "songs": [
            {"section": "Praise", "lines": ["Silver lanterns guide our footsteps"]},
        ]}, "Sunday songs\nPraise\n1. Silver lanterns guide our footsteps\n2. Unidentified supplied opening")
        content = enrich_song_entries(plan, {"songs": [SOURCE], "warnings": warnings})
        content["evaluation"]["segmentation_complete"] = False
        report = build_report(content, PRESENTATION)
        grouping = [problem for problem in report["problems"] if "grouping" in problem["heading"]]
        self.assertEqual(len(grouping), 1)
        self.assertIn("boundaries", grouping[0]["action"])
        self.assertEqual([song["slides"] for song in report["songs"]], [[1, 2], [3]])

    def test_readability_risk_names_only_affected_saved_slides(self):
        content = prepared(("Praise", ["Silver lanterns guide our footsteps"]),
                           ("Worship", ["Unknown supplied excerpt"]))
        content["evaluation"]["readability_risks"] = [{"slide_index": 1}, {"slide_index": 2}]
        report = build_report(content, PRESENTATION)
        self.assertIn("slides 2", report["songs"][0]["action"])
        self.assertIn("slides 3", report["songs"][1]["action"])
        self.assertNotIn("slides 3", report["songs"][0]["action"])
        fit = [problem for problem in report["problems"] if "slide fit" in problem["heading"]]
        self.assertIn("slides 2, 3", fit[0]["detail"])

    def test_non_image_library_failures_do_not_request_missing_image_media(self):
        warnings = [
            "Excluded unknown.pdf (private-format): unsupported song-library format.",
            "Could not read song.pro (private-read, HttpError); excluded until next sync.",
            "Drive reported an incomplete search for song folder private-folder; library may be incomplete.",
            "Excluded broken.pro (private-structure): Arrangement refers to missing cue group.",
        ]
        report = build_report(prepared(("Praise", ["Unknown supplied excerpt"]), songs=[], warnings=warnings),
                              PRESENTATION)
        self.assertEqual(report["counts"]["library_issues"], 4)
        self.assertEqual(len(report["problems"]), 5)
        self.assertIn("read access", problem_text(report))
        self.assertIn("complete the library import", problem_text(report))

    def test_unclassified_warnings_remain_visible_without_raw_diagnostics(self):
        report = build_report(prepared(
            ("Praise", ["Silver lanterns guide our footsteps"]), warnings=[
                "Unexpected private-request-id: C:\\secrets\\log.txt Traceback (most recent call last)",
                "Unhandled internal fingerprint abcdef0123456789abcdef0123456789",
            ]), PRESENTATION)
        other = report["problems"]
        self.assertEqual(len(other), 1)
        self.assertIn("processing log", other[0]["action"])
        for private in ("private-request-id", "secrets", "Traceback", "abcdef0123456789"):
            self.assertNotIn(private, json.dumps(report))

    def test_song_matched_by_title_only_asks_for_a_check(self):
        content = enrich_song_entries({"title": "", "songs": [{"section": "", "lines": ["Grace"]}]}, {"songs": [
            {"id": "g", "name": "Grace.pro", "title": "Grace", "slides": [["Quiet rivers carry morning light"]]}]})
        report = build_report(content, {"url": "https://example.com"})
        self.assertEqual(report["songs"][0]["status"], "Matched by title only")
        self.assertIn("Check songs matched by title only", problem_text(report))
        self.assertNotIn("Other warnings", problem_text(report))

    def test_different_wording_is_explained_and_asks_for_a_check(self):
        report = build_report(prepared(("Praise", ["Silver lanterns guide my footsteps",
                                                   "Through the quiet cedar valley"])), PRESENTATION)
        self.assertEqual(report["songs"][0]["status"], "Wording differs from post")
        self.assertIn("Check songs posted with different wording", problem_text(report))
        self.assertNotIn("Other warnings", problem_text(report))

    def test_all_checks_pass_still_requires_human_accuracy_and_visual_review(self):
        content = prepared(("Praise", ["Silver lanterns guide our footsteps"]))
        before = copy.deepcopy(content)
        report = build_report(content, PRESENTATION)
        self.assertEqual(report["songs"][0]["status"], "Full source checked")
        self.assertTrue(report["needs_review"])
        self.assertEqual(report["problems"], [])
        self.assertIn("human final review", report["verdict"])
        self.assertTrue(any("Visual fit" in limit and "not" in limit for limit in report["limitations"]))
        self.assertEqual(content, before)
        self.assertEqual(report["presentation_url"], PRESENTATION["url"])
        json.dumps(report)

    def test_unverified_saved_text_does_not_claim_a_successful_text_check(self):
        report = build_report(prepared(("Praise", ["Silver lanterns guide our footsteps"])),
                              PRESENTATION, published_text_verified=False)
        self.assertTrue(any("Saved text" in problem["heading"] for problem in report["problems"]))
        notes = report_notes(report, "https://example.test/report.pdf")
        self.assertNotIn("Saved and text-checked", notes)
        self.assertIn("has not been verified", notes)


if __name__ == "__main__":
    unittest.main()
