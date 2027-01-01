import copy
import unittest

from app.presentation_creation.google_slides import (
    FOLDER_MIME,
    SLIDES_MIME,
    GoogleSlidesPublisher,
    fit_font_size,
)


class Request:
    def __init__(self, action):
        self.action = action

    def execute(self):
        return self.action()


def shape(identifier, *runs):
    return {"objectId": identifier, "shape": {"style": {"fontFamily": "Reference font"},
            "text": {"textElements": [{"textRun": {"content": run}} for run in runs]}}}


def texts(elements):
    result = []
    for element in elements:
        if "shape" in element:
            result.append("".join(run["textRun"]["content"]
                                  for run in element["shape"]["text"]["textElements"]))
        result.extend(texts(element.get("elementGroup", {}).get("children", [])))
    return result


class GoogleState:
    """Small stateful Drive/Slides seam, including duplicate insertion semantics."""

    def __init__(self):
        self.metadata = {
            "folder": {"mimeType": FOLDER_MIME, "capabilities": {"canAddChildren": True}},
            "template": {"mimeType": SLIDES_MIME, "capabilities": {"canEdit": True}},
        }
        self.decks = {"template": {"slides": [
            {"objectId": "cover", "pageElements": [shape("cover_text", "Discard this cover")]},
            {"objectId": "reference", "pageElements": [{"objectId": "group", "elementGroup": {
                "children": [{"objectId": "nested", "elementGroup": {"children": [
                    shape("lyrics", "{{LY", "RICS}}"),
                    shape("heading", "{{TITLE}} / {{SECTION}}"),
                ]}}],
            }}]},
            {"objectId": "end", "pageElements": []},
        ]}}
        self.copies = []
        self.deleted = []
        self.fail_update = False
        self.fail_delete = False
        self.notes = {}
        self.reports = {}
        self.fail_notes = False
        self.text_styles = []

    def files(self):
        return self

    def presentations(self):
        return self

    def get(self, **kwargs):
        if "fileId" in kwargs:
            return Request(lambda: copy.deepcopy(self.metadata[kwargs["fileId"]]))
        return Request(lambda: copy.deepcopy(self.decks[kwargs["presentationId"]]))

    def copy(self, **kwargs):
        def apply():
            identifier = "copy_" + str(len(self.copies) + 1)
            self.copies.append(identifier)
            self.decks[identifier] = copy.deepcopy(self.decks[kwargs["fileId"]])
            self.metadata[identifier] = copy.deepcopy(kwargs["body"])
            return {"id": identifier}
        return Request(apply)

    def create(self, **kwargs):
        def apply():
            identifier = "report_" + str(len(self.reports) + 1)
            upload = kwargs["media_body"]
            self.reports[identifier] = upload.getbytes(0, upload.size())
            self.metadata[identifier] = copy.deepcopy(kwargs["body"])
            return {"id": identifier}
        return Request(apply)

    def delete(self, **kwargs):
        def apply():
            if self.fail_delete:
                raise RuntimeError("private service detail")
            identifier = kwargs["fileId"]
            self.deleted.append(identifier)
            self.decks.pop(identifier, None)
            self.reports.pop(identifier, None)
            self.metadata.pop(identifier, None)
        return Request(apply)

    def font_styles(self):
        return [style for style in self.text_styles if "fontSize" in style["style"]]

    def batchUpdate(self, **kwargs):
        def apply():
            if self.fail_update:
                raise RuntimeError("private service detail")
            pages = self.decks[kwargs["presentationId"]]["slides"]
            for operation in kwargs["body"]["requests"]:
                if "duplicateObject" in operation:
                    data = operation["duplicateObject"]
                    index = next(i for i, page in enumerate(pages) if page["objectId"] == data["objectId"])
                    duplicate = copy.deepcopy(pages[index])
                    duplicate["objectId"] = data["objectIds"][data["objectId"]]
                    notes_id = duplicate["objectId"] + "_notes"
                    duplicate["slideProperties"] = {"notesPage": {
                        "notesProperties": {"speakerNotesObjectId": notes_id},
                    }}
                    self.notes[notes_id] = ""
                    pages.insert(index + 1, duplicate)
                elif "replaceAllText" in operation:
                    data = operation["replaceAllText"]
                    for page in pages:
                        if page["objectId"] in data["pageObjectIds"]:
                            self.replace(page["pageElements"], data["containsText"]["text"], data["replaceText"])
                elif "updateSlidesPosition" in operation:
                    data = operation["updateSlidesPosition"]
                    existing_order = [page["objectId"] for page in pages
                                      if page["objectId"] in data["slideObjectIds"]]
                    if existing_order != data["slideObjectIds"]:
                        raise ValueError("Slides position updates require existing page order")
                    selected = [next(page for page in pages if page["objectId"] == identifier)
                                for identifier in data["slideObjectIds"]]
                    remaining = [page for page in pages if page not in selected]
                    index = data["insertionIndex"]
                    pages[:] = remaining[:index] + selected + remaining[index:]
                elif "deleteObject" in operation:
                    identifier = operation["deleteObject"]["objectId"]
                    pages[:] = [page for page in pages if page["objectId"] != identifier]
                elif "insertText" in operation:
                    if self.fail_notes:
                        raise RuntimeError("private notes failure")
                    data = operation["insertText"]
                    self.notes[data["objectId"]] = data["text"]
                elif "updatePageProperties" in operation:
                    data = operation["updatePageProperties"]
                    next(page for page in pages if page["objectId"] == data["objectId"])["background"] = (
                        data["pageProperties"]["pageBackgroundFill"]["solidFill"]["color"]["rgbColor"])
                elif "updateTextStyle" in operation:
                    self.text_styles.append(operation["updateTextStyle"])
                else:
                    raise AssertionError("Unsupported Slides operation")
            return {}
        return Request(apply)

    def replace(self, elements, old, new):
        for element in elements:
            if "shape" in element:
                text = "".join(run["textRun"]["content"]
                               for run in element["shape"]["text"]["textElements"])
                element["shape"]["text"]["textElements"] = [{"textRun": {"content": text.replace(old, new)}}]
            self.replace(element.get("elementGroup", {}).get("children", []), old, new)


class GoogleSlidesTests(unittest.TestCase):
    def setUp(self):
        self.state = GoogleState()
        self.publisher = GoogleSlidesPublisher(self.state, self.state)
        self.content = {"title": "Sunday", "slides": [
            {"section": "Praise", "lines": ["You are good (3x)", "Forever"]},
            {"section": "Worship", "lines": ["Holy"]},
        ]}

    def publish(self):
        return self.publisher.publish(self.content, "template", "folder", "Sunday — revision 2")

    def test_copy_preserves_original_style_lyrics_order_and_repeat_instructions(self):
        original = copy.deepcopy(self.state.decks["template"])
        published = self.publish()
        self.assertEqual(self.state.decks["template"], original)
        self.assertEqual(self.state.metadata[published["id"]]["parents"], ["folder"])
        self.assertEqual(self.state.metadata[published["id"]]["name"], "Sunday — revision 2")
        pages = self.state.decks[published["id"]]["slides"]
        self.assertEqual([texts(page["pageElements"]) for page in pages], [
            ["You are good (3x)\nForever", "Sunday / Praise"],
            ["Holy", "Sunday / Worship"],
        ])
        for page in pages:
            lyric_shape = page["pageElements"][0]["elementGroup"]["children"][0]["elementGroup"]["children"][0]
            self.assertEqual(lyric_shape["shape"]["style"], {"fontFamily": "Reference font"})
        self.assertEqual(published["url"], "https://docs.google.com/presentation/d/copy_1/edit")

    def test_literal_template_tags_in_supplied_text_are_not_reinterpreted(self):
        self.content["slides"][0]["lines"] = ["Sing {{TITLE}} and {{SECTION}} (2x)"]
        self.content["slides"][0]["section"] = "{{LYRICS}}"
        result = self.publish()
        first = self.state.decks[result["id"]]["slides"][0]
        self.assertEqual(texts(first["pageElements"]), [
            "Sing {{TITLE}} and {{SECTION}} (2x)", "Sunday / {{LYRICS}}",
        ])

    def test_invalid_references_are_rejected_before_creating_a_copy(self):
        for mode in ("pptx", "readonly", "missing_tag", "two_lyrics_slides", "trashed"):
            with self.subTest(mode=mode):
                self.setUp()
                if mode == "pptx":
                    self.state.metadata["template"]["mimeType"] = (
                        "application/vnd.openxmlformats-officedocument.presentationml.presentation")
                elif mode == "readonly":
                    self.state.metadata["template"]["capabilities"]["canEdit"] = False
                elif mode == "trashed":
                    self.state.metadata["template"]["trashed"] = True
                elif mode == "missing_tag":
                    self.state.decks["template"]["slides"].pop(1)
                else:
                    self.state.decks["template"]["slides"].append({
                        "objectId": "extra", "pageElements": [shape("extra_text", "{{LYRICS}}")],
                    })
                with self.assertRaisesRegex(ValueError, "reference"):
                    self.publish()
                self.assertEqual(self.state.copies, [])

    def test_unwritable_or_invalid_destination_is_rejected_before_copy(self):
        for metadata in (
            {"mimeType": FOLDER_MIME, "capabilities": {"canAddChildren": False}},
            {"mimeType": FOLDER_MIME, "trashed": True, "capabilities": {"canAddChildren": True}},
            {"mimeType": SLIDES_MIME, "capabilities": {"canAddChildren": True}},
        ):
            with self.subTest(metadata=metadata):
                self.state.metadata["folder"] = metadata
                with self.assertRaisesRegex(ValueError, "destination"):
                    self.publish()
                self.assertEqual(self.state.copies, [])

    def test_failed_publish_deletes_only_incomplete_copy(self):
        original = copy.deepcopy(self.state.decks["template"])
        self.state.fail_update = True
        with self.assertRaisesRegex(ValueError, "publishing failed"):
            self.publish()
        self.assertEqual(self.state.deleted, ["copy_1"])
        self.assertNotIn("copy_1", self.state.decks)
        self.assertEqual(self.state.decks["template"], original)

    def test_failed_cleanup_reports_orphan_without_private_service_error(self):
        self.state.fail_update = True
        self.state.fail_delete = True
        with self.assertRaises(ValueError) as raised:
            self.publish()
        self.assertIn("copy_1", str(raised.exception))
        self.assertNotIn("private service detail", str(raised.exception))
        self.assertIn("copy_1", self.state.decks)

    def test_unresolved_lyrics_are_saved_with_an_evaluation_report_and_notes(self):
        self.content.update({
            "warnings": ["Entry 2: no reliable library song match; supplied excerpt retained."],
            "evaluation": {"unresolved_entries": [2], "source_fidelity": True},
            "sources": [],
        })
        result = self.publish()
        report = self.state.reports[result["report_id"]]
        self.assertTrue(report.startswith(b"%PDF-"))
        self.assertEqual(self.state.metadata[result["report_id"]]["mimeType"], "application/pdf")
        pages = self.state.decks[result["id"]]["slides"]
        notes_id = pages[0]["slideProperties"]["notesPage"]["notesProperties"]["speakerNotesObjectId"]
        self.assertIn(result["report_url"], self.state.notes[notes_id])
        self.assertEqual(len(pages), 2)

    def lyrics_box(self, height, unit="EMU", scale_y=None, font_pt=None):
        lyrics = self.state.decks["template"]["slides"][1]["pageElements"][0]["elementGroup"][
            "children"][0]["elementGroup"]["children"][0]
        lyrics["size"] = {"width": {"magnitude": 8000000, "unit": "EMU"},
                          "height": {"magnitude": height, "unit": unit}}
        if scale_y is not None:
            lyrics["transform"] = {"scaleX": 1, "scaleY": scale_y, "unit": "EMU"}
        if font_pt is not None:
            lyrics["shape"]["text"]["textElements"][0]["textRun"]["style"] = {
                "fontSize": {"magnitude": font_pt, "unit": "PT"}}

    def test_fit_font_size_fills_the_box_like_the_choir_decks(self):
        self.assertIsNone(fit_font_size(["Line"], None))
        self.assertIsNone(fit_font_size([], 300))
        # Reference decks (683 x 321pt box): one short line ~72pt, 12 lines ~26pt.
        self.assertEqual(fit_font_size(["You're worthy Lord 3x"], 321, 683), 72)
        twelve = fit_font_size(["Almighty God, You are my all in all"] * 12, 321, 683)
        self.assertTrue(20 <= twelve <= 28, twelve)
        four = fit_font_size(["Thank you Jesus, Thank you my Lord"] * 4, 321, 683)
        self.assertTrue(40 <= four <= 50, four)
        # Long lines wrap, so they get smaller text than short ones.
        self.assertLess(fit_font_size(["word " * 30] * 2, 321, 683), fit_font_size(["word"] * 2, 321, 683))
        self.assertEqual(fit_font_size(["Line"] * 40, 300, 600), 12)
        for count in range(1, 30):
            size = fit_font_size(["Line"] * count, 400, 600)
            self.assertLessEqual(size, 72)
            if size > 12:
                self.assertLessEqual(count * size * 1.2, 400 - 14.4)

    def test_long_song_shrinks_only_its_own_lyrics_shape(self):
        self.lyrics_box(300 * 12700, font_pt=32)
        self.content["slides"][0]["lines"] = [f"Line {i}" for i in range(20)]
        result = self.publish()
        pages = self.state.decks[result["id"]]["slides"]
        lyric_ids = [page["pageElements"][0]["elementGroup"]["children"][0]["elementGroup"][
            "children"][0]["objectId"] for page in pages]
        # (300 - 14.4) / (20 * 1.2) = 11.9 -> floored at 12pt; the one-line slide grows to 72pt.
        self.assertEqual(self.state.font_styles(), [{
            "objectId": lyric_id, "textRange": {"type": "ALL"},
            "style": {"fontSize": {"magnitude": size, "unit": "PT"}}, "fields": "fontSize",
        } for lyric_id, size in zip(lyric_ids, (12.0, 72.0), strict=True)])

    def test_box_height_uses_points_scale_and_default_font(self):
        self.lyrics_box(150, unit="PT", scale_y=2)
        self.content["slides"][0]["lines"] = [f"Line {i}" for i in range(10)]
        self.content.update({"warnings": [], "evaluation": {}, "sources": []})
        result = self.publish()
        # 300pt box: (300 - 14.4) / (10 * 1.2) = 23.8 -> 23.5pt; the short slide grows to 72pt.
        self.assertEqual([style["style"]["fontSize"]["magnitude"] for style in self.state.font_styles()],
                         [23.5, 72.0])
        self.assertIn("report_id", result)

    def test_unknown_box_sends_no_font_requests_and_short_slides_grow(self):
        self.publish()
        self.assertEqual(self.state.font_styles(), [])
        self.lyrics_box(300 * 12700)
        self.publish()
        self.assertEqual([style["style"]["fontSize"]["magnitude"] for style in self.state.font_styles()],
                         [72.0, 72.0])
        self.state.text_styles.clear()
        self.lyrics_box(300 * 12700, font_pt=72)
        self.publish()
        self.assertEqual(self.state.font_styles(), [])  # already the fitted size

    def test_font_update_failure_still_cleans_up(self):
        self.lyrics_box(100 * 12700)
        self.content["slides"][0]["lines"] = [f"Line {i}" for i in range(20)]
        original = self.state.batchUpdate
        calls = []

        def failing(**kwargs):
            calls.append(kwargs)
            if len(calls) == 2:
                raise RuntimeError("private service detail")
            return original(**kwargs)
        self.state.batchUpdate = failing
        with self.assertRaisesRegex(ValueError, "publishing failed"):
            self.publish()
        self.assertIn("updateTextStyle", calls[1]["body"]["requests"][0])
        self.assertEqual(self.state.deleted, ["copy_1"])

    def test_report_attachment_failure_removes_only_the_new_report_and_deck(self):
        original = copy.deepcopy(self.state.decks["template"])
        self.content.update({"warnings": ["Unmatched song"], "evaluation": {}})
        self.state.fail_notes = True
        with self.assertRaisesRegex(ValueError, "publishing failed"):
            self.publish()
        self.assertEqual(self.state.deleted, ["report_1", "copy_1"])
        self.assertEqual(self.state.reports, {})
        self.assertEqual(self.state.decks, {"template": original})


if __name__ == "__main__":
    unittest.main()
