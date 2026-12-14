import copy
import unittest

from presentation_creation.google_slides import FOLDER_MIME, SLIDES_MIME, GoogleSlidesPublisher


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
                    self.state.metadata["template"]["mimeType"] = "application/vnd.openxmlformats-officedocument.presentationml.presentation"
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
