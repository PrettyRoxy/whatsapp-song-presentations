"""Synthetic original lyric fixtures: no church files or credentials are needed."""

import io
import json
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

from app.song_processing.song_library import load_library, parse_pptx, parse_pro

_P = 'xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main"'
_A = 'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main"'
_R = 'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"'


def pptx_shape(*paragraphs, placeholder=None):
    """Each paragraph is a list of runs; None inserts a soft line break."""
    ph = f'<p:nvPr><p:ph type="{placeholder}"/></p:nvPr>' if placeholder else "<p:nvPr/>"
    body = "".join(
        "<a:p>" + "".join("<a:br/>" if run is None else f"<a:r><a:t>{run}</a:t></a:r>" for run in runs) + "</a:p>"
        for runs in paragraphs)
    return f"<p:sp><p:nvSpPr>{ph}</p:nvSpPr><p:txBody>{body}</p:txBody></p:sp>"


def pptx(slides, order=None, notes="Operator note: start softly"):
    """slides: list of (shapes_xml, hidden) stored as slide1..N; order lists file numbers."""
    order = order or list(range(1, len(slides) + 1))
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        ids = "".join(f'<p:sldId id="{255 + n}" r:id="rId{n}"/>' for n in order)
        archive.writestr("ppt/presentation.xml",
                         f"<p:presentation {_P} {_R}><p:sldIdLst>{ids}</p:sldIdLst></p:presentation>")
        rels = "".join(f'<Relationship Id="rId{n}" Target="slides/slide{n}.xml"/>' for n in range(1, len(slides) + 1))
        archive.writestr("ppt/_rels/presentation.xml.rels",
                         f'<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">{rels}</Relationships>')
        for number, (shapes, hidden) in enumerate(slides, 1):
            show = ' show="0"' if hidden else ""
            archive.writestr(f"ppt/slides/slide{number}.xml",
                             f"<p:sld {_P} {_A}{show}><p:cSld><p:spTree>{shapes}</p:spTree></p:cSld></p:sld>")
        archive.writestr("ppt/notesSlides/notesSlide1.xml",
                         f"<p:notes {_P} {_A}><p:cSld><p:spTree>{pptx_shape([notes])}</p:spTree></p:cSld></p:notes>")
    return buffer.getvalue()


def varint(value):
    result = bytearray()
    while value > 127:
        result.append((value & 127) | 128)
        value >>= 7
    result.append(value)
    return bytes(result)


def field(number, value):
    if isinstance(value, int):
        return varint(number << 3) + varint(value)
    if isinstance(value, str):
        value = value.encode("utf-8")
    return varint((number << 3) | 2) + varint(len(value)) + value


def uid(value):
    return field(1, value)


def audience_slide(rtf, *, hidden=False, linked=False):
    text = field(5, rtf)
    graphics = field(13, text)
    if hidden:
        graphics += field(16, 1)
    element = field(1, graphics)
    if linked:
        element += field(6, field(5, b""))  # A chart-text data link.
    base = field(1, element)
    notes = field(1, r"{\rtf1 Secret operator instruction}")
    presentation = field(1, base) + field(2, notes) + field(4, field(1, "private chart"))
    return field(9, 11) + field(23, field(2, presentation))


def cue(identifier, text=None, *, rtf=None, extra_actions=()):
    result = field(1, uid(identifier)) + field(2, "Not an audience lyric")
    if text is not None:
        rtf = "{\\rtf1 " + text + "}"
    if rtf is not None:
        result += field(10, audience_slide(rtf))
    return result + b"".join(field(10, action) for action in extra_actions)


def group(identifier, cue_ids):
    return (field(1, field(1, uid(identifier)) + field(2, "Rehearsal group"))
            + b"".join(field(2, uid(value)) for value in cue_ids))


def arrangement(identifier, group_ids):
    return field(1, uid(identifier)) + b"".join(field(3, uid(value)) for value in group_ids)


def document(cues=(), groups=(), arrangements=(), selected=None):
    result = field(3, "Lantern at Daybreak") + field(7, "Document notes, not lyrics")
    result += b"".join(field(13, value) for value in cues)
    result += b"".join(field(12, value) for value in groups)
    result += b"".join(field(11, value) for value in arrangements)
    if selected is not None:
        result += field(10, uid(selected))
    return result


class ProPresenterParsingTests(unittest.TestCase):
    def test_selected_arrangement_orders_slides_and_keeps_unselected_verse(self):
        data = document(
            [cue("a", "Lanterns wake"), cue("b", "Footsteps shine"), cue("c", "Roads unfold")],
            [group("verse", ["a"]), group("bridge", ["b"]), group("extra", ["c"])],
            [arrangement("live", ["bridge", "verse", "bridge"])],
            "live",
        )
        result = parse_pro(data)
        self.assertEqual(result["slides"], [["Footsteps shine"], ["Lanterns wake"], ["Roads unfold"]])
        self.assertTrue(any("outside the selected arrangement/group order" in warning
                            for warning in result["warnings"]))

    def test_group_and_cue_order_without_arrangements(self):
        data = document(
            [cue("a", "First stored"), cue("b", "Second stored"), cue("c", "Ungrouped ending")],
            [group("g", ["b", "a"])],
            selected="stale UUID found in real exports",
        )
        self.assertEqual(parse_pro(data)["slides"], [["Second stored"], ["First stored"], ["Ungrouped ending"]])

    def test_unique_slide_content_does_not_replay_chorus_or_repeat_annotation(self):
        data = document([
            cue("a", r"Carry the lantern (3x)\line Through the gate"),
            cue("b", "Let the morning in"),
            cue("c", r"Carry the lantern (3x)\line Through the gate"),
        ])
        self.assertEqual(parse_pro(data)["slides"],
                         [["Carry the lantern (3x)", "Through the gate"], ["Let the morning in"]])

    def test_rtf_preserves_unicode_escaped_braces_and_surrogate_pairs(self):
        rtf = r"{\rtf1\ansi\ansicpg1252\uc1 Caf\'e9 \u233? \{lantern\} \u-10179?\u-8576?\line Ọjọ́ tuntun}"
        self.assertEqual(parse_pro(document([cue("a", rtf=rtf)]))["slides"], [["Café é {lantern} 🚀", "Ọjọ́ tuntun"]])

    def test_notes_charts_stage_actions_hidden_and_linked_text_are_excluded(self):
        stage = field(9, 1) + field(27, field(1, r"{\rtf1 Stage-only words}"))
        hidden = audience_slide(r"{\rtf1 Hidden operator words}", hidden=True)
        chart = audience_slide(r"{\rtf1 Chord-only words}", linked=True)
        data = document([cue("a", "Lantern over water", extra_actions=[stage, hidden, chart])])
        self.assertEqual(parse_pro(data)["slides"], [["Lantern over water"]])

    def test_malformed_documents_reject_instead_of_returning_partial_lyrics(self):
        cases = [
            b"", b"not a protobuf", b"\x00", b"\x6a\xff", b"\x6b", b"\x80" * 11,
            document([cue("a", "A valid stanza"), cue("b", rtf=r"{\rtf1 Incomplete")]),
            document([cue("a", rtf=r"{\rtf1 \u-10179?}")]),
            document([cue("a", "A valid stanza")], [group("g", ["missing"])]),
            document([cue("a", "A valid stanza")], [group("g", ["a"])], [arrangement("arr", ["missing"])]),
            document([cue("a", "A valid stanza")], [group("g", ["a"])], [arrangement("arr", ["g"])], "missing"),
        ]
        for data in cases:
            with self.subTest(data_size=len(data)), self.assertRaises(ValueError):
                parse_pro(data)

    def test_notes_only_or_whitespace_document_is_not_a_song(self):
        for data in (document(), document([cue("a")]), document([cue("a", "   ")])):
            with self.subTest(data_size=len(data)), self.assertRaisesRegex(ValueError, "No supported audience"):
                parse_pro(data)

    def test_image_only_slide_rejects_entire_song_instead_of_omitting_verse(self):
        url = field(1, r"C:\ProPresenter\Media\Import\original-slide.jpg")
        fill = field(3, field(2, url))
        graphics = field(9, fill) + field(13, field(5, r"{\rtf0\ansi\f0\fs100 }"))
        base = field(1, field(1, graphics))
        image_action = field(9, 11) + field(23, field(2, field(1, base)))
        data = document([
            cue("text", "A readable opening"),
            cue("image", extra_actions=[image_action]),
        ])
        with self.assertRaisesRegex(ValueError, "Image-based.*original-slide.jpg"):
            parse_pro(data)


class PowerPointParsingTests(unittest.TestCase):
    def test_presentation_order_line_breaks_and_non_lyric_text(self):
        data = pptx([
            (pptx_shape(["Lanterns ", "wake", None, "Footsteps   shine"])
             + pptx_shape(["7"], placeholder="sldNum"), False),
            (pptx_shape(["Opening line"], ["Second line"]), False),
            (pptx_shape(["Hidden operator words"]), True),
        ], order=[2, 1, 3])
        result = parse_pptx(data, "#134- Lantern Song [Autosaved].pptx")
        self.assertEqual(result["slides"], [["Opening line", "Second line"], ["Lanterns wake", "Footsteps shine"]])
        self.assertEqual(result["title"], "Lantern Song")
        self.assertNotIn("Operator note", json.dumps(result))

    def test_repeated_identical_slides_are_included_once(self):
        chorus = (pptx_shape(["Carry the lantern (3x)"]), False)
        data = pptx([chorus, (pptx_shape(["A verse between"]), False), chorus])
        self.assertEqual(parse_pptx(data, "a.pptx")["slides"],
                         [["Carry the lantern (3x)"], ["A verse between"]])

    def test_picture_only_slide_rejects_deck_instead_of_omitting_verse(self):
        data = pptx([(pptx_shape(["A typed verse"]), False), ("<p:pic/>", False)])
        with self.assertRaisesRegex(ValueError, "Image-based"):
            parse_pptx(data, "a.pptx")

    def test_damaged_or_empty_decks_are_rejected(self):
        good = pptx([(pptx_shape(["A typed verse"]), False)])
        for data in (b"", b"not a zip", good[: len(good) // 2], pptx([(pptx_shape(["  "]), False)])):
            with self.subTest(size=len(data)), self.assertRaises(ValueError):
                parse_pptx(data, "a.pptx")


class Request:
    def __init__(self, operation):
        self.operation = operation

    def execute(self):
        return self.operation()


class MemoryDrive:
    """A stateful paginated source for cache/discovery boundary tests."""

    def __init__(self):
        self.pages = {}
        self.data = {}
        self.downloads = []
        self.fail_downloads = set()
        self.fail_folders = set()

    def files(self):
        return self

    def list(self, **kwargs):
        folder = kwargs["q"].split("'")[1]
        def execute():
            if folder in self.fail_folders:
                raise OSError("fixture folder unavailable")
            return self.pages.get((folder, kwargs.get("pageToken")), {"files": []})
        return Request(execute)

    def get_media(self, fileId, **kwargs):
        def execute():
            self.downloads.append(fileId)
            if fileId in self.fail_downloads:
                raise OSError("fixture download unavailable")
            return self.data[fileId]
        return Request(execute)


def drive_file(identifier, name=None, modified="t1", folder=False):
    return {
        "id": identifier, "name": name or identifier + ".pro", "modifiedTime": modified,
        "mimeType": "application/vnd.google-apps.folder" if folder else "application/octet-stream",
    }


class SongLibraryCacheTests(unittest.TestCase):
    def test_nested_paginated_sync_reuses_updates_and_removes_records(self):
        drive = MemoryDrive()
        drive.pages[("root", None)] = {"files": [drive_file("a"), drive_file("sub", folder=True)],
                                       "nextPageToken": "p2"}
        drive.pages[("root", "p2")] = {"files": [drive_file("b")]}
        drive.pages[("sub", None)] = {"files": [drive_file("c"), drive_file("root", folder=True)]}
        drive.data = {identifier: document([cue(identifier, lyric)])
                      for identifier, lyric in (("a", "Amber morning"), ("b", "Blue river"), ("c", "Copper sky"))}
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "library.json"
            first = load_library(drive, "root", path)
            self.assertEqual({song["id"] for song in first["songs"]}, {"a", "b", "c"})
            self.assertEqual(first["warnings"], [])
            second = load_library(drive, "root", path)
            self.assertEqual(second["fingerprint"], first["fingerprint"])
            self.assertEqual(drive.downloads, ["a", "b", "c"])
            drive.pages[("root", None)] = {"files": [drive_file("a", modified="t2"), drive_file("sub", folder=True)]}
            drive.data["a"] = document([cue("a", "Amber evening")])
            third = load_library(drive, "root", path)
            self.assertEqual({song["id"] for song in third["songs"]}, {"a", "c"})
            self.assertEqual(next(song["slides"] for song in third["songs"] if song["id"] == "a"), [["Amber evening"]])
            self.assertEqual(drive.downloads, ["a", "b", "c", "a"])
            self.assertNotEqual(third["fingerprint"], first["fingerprint"])
            self.assertEqual(set(json.loads(path.read_text(encoding="utf-8"))["entries"]), {"a", "c"})

    def test_invalid_files_warn_and_do_not_prevent_usable_song(self):
        drive = MemoryDrive()
        drive.pages[("root", None)] = {"files": [drive_file("good"), drive_file("bad"), drive_file("offline"),
                                                 drive_file("other", "chart.pdf"),
                                                 drive_file("lock", "~$good.pptx")]}
        drive.data = {"good": document([cue("a", "The lantern stays")]), "bad": b"bad"}
        drive.fail_downloads.add("offline")
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "library.json"
            first = load_library(drive, "root", path)
            self.assertEqual([song["id"] for song in first["songs"]], ["good"])
            self.assertEqual(len(first["warnings"]), 3)
            self.assertTrue(any("bad.pro" in value for value in first["warnings"]))
            self.assertTrue(any("offline.pro" in value for value in first["warnings"]))
            second = load_library(drive, "root", path)
            self.assertEqual([song["id"] for song in second["songs"]], ["good"])
            self.assertEqual(drive.downloads.count("bad"), 1)
            self.assertEqual(drive.downloads.count("lock"), 0)
            self.assertEqual(drive.downloads.count("offline"), 2)

    def test_corrupted_cache_warns_and_rebuilds(self):
        drive = MemoryDrive()
        drive.pages[("root", None)] = {"files": [drive_file("a")]}
        drive.data["a"] = document([cue("a", "The lantern returns")])
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "library.json"
            path.write_text("{broken", encoding="utf-8")
            result = load_library(drive, "root", path)
            self.assertEqual(result["songs"][0]["slides"], [["The lantern returns"]])
            self.assertTrue(any("cache" in warning and "rebuilding" in warning for warning in result["warnings"]))
            self.assertIn("a", json.loads(path.read_text(encoding="utf-8"))["entries"])

    def test_importer_version_change_rebuilds_unchanged_source(self):
        drive = MemoryDrive()
        drive.pages[("root", None)] = {"files": [drive_file("a")]}
        drive.data["a"] = document([cue("a", "A lantern for tomorrow")])
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "library.json"
            first = load_library(drive, "root", path)
            with patch("app.song_processing.song_library._CACHE_VERSION", 100):
                second = load_library(drive, "root", path)
            self.assertEqual(drive.downloads, ["a", "a"])
            self.assertNotEqual(first["fingerprint"], second["fingerprint"])
            self.assertTrue(any("rebuilding" in warning for warning in second["warnings"]))

    def test_folder_failure_warns_instead_of_trusting_stale_cache(self):
        drive = MemoryDrive()
        drive.pages[("root", None)] = {"files": [drive_file("a")]}
        drive.data["a"] = document([cue("a", "A lantern at the crossing")])
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "library.json"
            load_library(drive, "root", path)
            drive.fail_folders.add("root")
            result = load_library(drive, "root", path)
            self.assertEqual(result["songs"], [])
            self.assertTrue(any("incomplete" in warning for warning in result["warnings"]))
            drive.fail_folders.clear()
            recovered = load_library(drive, "root", path)
            self.assertEqual(recovered["songs"][0]["slides"], [["A lantern at the crossing"]])
            self.assertEqual(drive.downloads, ["a"])

    def test_failed_atomic_replace_keeps_previous_cache(self):
        drive = MemoryDrive()
        drive.pages[("root", None)] = {"files": [drive_file("a")]}
        drive.data["a"] = document([cue("a", "A lantern by the window")])
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "library.json"
            load_library(drive, "root", path)
            original = path.read_bytes()
            drive.pages[("root", None)] = {"files": []}
            with patch("app.song_processing.song_library.os.replace", side_effect=OSError("fixture write failure")):
                result = load_library(drive, "root", path)
            self.assertEqual(result["songs"], [])
            self.assertEqual(path.read_bytes(), original)
            self.assertTrue(any("atomically save" in warning for warning in result["warnings"]))
            self.assertEqual(set(Path(temporary).iterdir()), {path})


if __name__ == "__main__":
    unittest.main()
