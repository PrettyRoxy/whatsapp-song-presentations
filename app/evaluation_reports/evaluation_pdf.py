"""Render the plain-language evaluation model as a self-contained, linked PDF."""

import os
from functools import lru_cache
from io import BytesIO
from pathlib import Path
from xml.sax.saxutils import escape, quoteattr

import reportlab
from reportlab.lib import colors
from reportlab.lib.enums import TA_LEFT
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFError, TTFont
from reportlab.platypus import KeepTogether, PageBreak, Paragraph, SimpleDocTemplate, Spacer

_INK = colors.HexColor("#172B3A")
_MUTED = colors.HexColor("#465867")
_BLUE = colors.HexColor("#145A84")
_GREEN = colors.HexColor("#176044")
_AMBER = colors.HexColor("#8A420B")


@lru_cache(maxsize=1)
def _available_fonts():
    """Prefer local Unicode TTFs; the final option ships with ReportLab."""
    windows = Path(os.environ.get("WINDIR", "C:/Windows")) / "Fonts"
    bundled = Path(reportlab.__file__).parent / "fonts"
    candidates = [
        (windows / "arial.ttf", windows / "arialbd.ttf"),
        (windows / "arialuni.ttf", windows / "arialuni.ttf"),
        (Path("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"),
         Path("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf")),
        (Path("/usr/share/fonts/truetype/liberation2/LiberationSans-Regular.ttf"),
         Path("/usr/share/fonts/truetype/liberation2/LiberationSans-Bold.ttf")),
        (Path("/Library/Fonts/Arial.ttf"), Path("/Library/Fonts/Arial Bold.ttf")),
        (bundled / "Vera.ttf", bundled / "VeraBd.ttf"),
    ]
    available = []
    for index, (regular_path, bold_path) in enumerate(candidates):
        if not regular_path.is_file():
            continue
        regular = f"EvaluationRegular{index}"
        bold = f"EvaluationBold{index}"
        try:
            pdfmetrics.registerFont(TTFont(regular, str(regular_path)))
            pdfmetrics.registerFont(TTFont(bold, str(bold_path if bold_path.is_file() else regular_path)))
        except (OSError, TTFError):
            continue
        pdfmetrics.registerFontFamily(regular, normal=regular, bold=bold,
                                      italic=regular, boldItalic=bold)
        available.append((regular, bold))
    if not available:
        raise RuntimeError("No usable Unicode PDF font found, including ReportLab's bundled Vera font.")
    return tuple(available)


def _text_values(value):
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for item in value.values():
            yield from _text_values(item)
    elif isinstance(value, (list, tuple)):
        for item in value:
            yield from _text_values(item)


def _select_fonts(report):
    characters = {ord(character) for text in _text_values(report)
                  for character in text if not character.isspace()}
    choices = []
    for regular, bold in _available_fonts():
        supported = (set(pdfmetrics.getFont(regular).face.charToGlyph)
                     & set(pdfmetrics.getFont(bold).face.charToGlyph))
        missing = characters - supported
        if not missing:
            return regular, bold, set()
        choices.append((len(missing), regular, bold, missing))
    _, regular, bold, missing = min(choices, key=lambda item: item[0])
    return regular, bold, missing


def _plain(value):
    """User text is never interpreted as ReportLab paragraph markup."""
    return escape(str(value)).replace("\r\n", "\n").replace("\r", "\n").replace("\n", "<br/>")


def _slides_label(slides):
    """Compact consecutive one-based slide numbers without changing their values."""
    runs = []
    start = end = None
    for slide in slides:
        if start is None:
            start = end = slide
        elif slide == end + 1:
            end = slide
        else:
            runs.append(str(start) if start == end else f"{start}–{end}")
            start = end = slide
    if start is not None:
        runs.append(str(start) if start == end else f"{start}–{end}")
    return ", ".join(runs)


def render_report_pdf(report):
    """Return PDF bytes for build_report's model, without re-evaluating its findings.

    Short song cards stay together; long paragraphs and words may split across
    pages instead of being placed in unbreakable tables or oversized groups.
    Fonts are embedded locally; no network or external services are used.
    """
    regular, bold, missing = _select_fonts(report)
    base = dict(fontName=regular, fontSize=10.5, leading=15, textColor=_INK,
                alignment=TA_LEFT, splitLongWords=1, allowWidows=0, allowOrphans=0)
    styles = {
        "body": ParagraphStyle("EvaluationBody", spaceAfter=7, **base),
        "small": ParagraphStyle("EvaluationSmall", **{**base, "fontSize": 9, "leading": 13,
                                                     "textColor": _MUTED}, spaceAfter=7),
        "title": ParagraphStyle("EvaluationTitle", **{**base, "fontName": bold,
                                                     "fontSize": 23, "leading": 29}, spaceAfter=13),
        "verdict": ParagraphStyle("EvaluationVerdict", **{**base, "fontName": bold,
                                                         "fontSize": 14, "leading": 20,
                                                         "textColor": _AMBER if report["needs_review"] else _GREEN},
                                  spaceAfter=9),
        "section": ParagraphStyle("EvaluationSection", **{**base, "fontName": bold,
                                                         "fontSize": 14, "leading": 20},
                                  spaceBefore=13, spaceAfter=8, keepWithNext=True),
        "heading": ParagraphStyle("EvaluationHeading", **{**base, "fontName": bold,
                                                         "fontSize": 11, "leading": 16},
                                  spaceBefore=7, spaceAfter=4, keepWithNext=True),
    }
    styles["smallLead"] = ParagraphStyle("EvaluationSmallLead", parent=styles["small"],
                                         keepWithNext=True)
    styles["bodyLead"] = ParagraphStyle("EvaluationBodyLead", parent=styles["body"],
                                        keepWithNext=True)
    story = []

    def paragraph(text, style="body"):
        story.append(Paragraph(_plain(text), styles[style]))

    def labelled(label, text, style="body"):
        if text:
            story.append(Paragraph(f"<b>{_plain(label)}</b> {_plain(text)}", styles[style]))

    paragraph(report["title"], "title")
    paragraph(report["verdict"], "verdict")
    paragraph(report["overview"])
    counts = report["counts"]
    paragraph("  •  ".join(f"{counts[key]} {label}" for key, label in (
        ("slides", "slides"), ("songs", "songs"), ("matched", "matched"), ("online", "found online"),
        ("unresolved", "unresolved")) if key in counts), "small")
    presentation_url = report["presentation_url"]
    if presentation_url:
        # The label stays short even when the target URL is many thousands of characters.
        story.append(Paragraph(
            f'<link href={quoteattr(presentation_url)} color="#145A84"><u>Open the Google presentation</u></link>',
            styles["body"]))

    paragraph("What worked", "section")
    for success in report["successes"]:
        paragraph(success)

    paragraph("What needs attention", "section")
    for problem in report["problems"]:
        paragraph(problem["heading"], "heading")
        paragraph(problem["detail"])
        labelled("Next action:", problem["action"])
    if not report["problems"]:
        paragraph("No problems were identified by the checks covered in this report.")

    if report["songs"]:
        story.append(PageBreak())
        paragraph("Song-by-song review", "title")
        paragraph("Slide numbers below refer to the Google presentation, starting at slide 1.", "small")
        for song in report["songs"]:
            card_start = len(story)
            paragraph(f'{song["number"]}. {song["label"]}', "heading")
            metadata = []
            if song["section"]:
                metadata.append(f'Section: {song["section"]}')
            if song["slides"]:
                metadata.append(f'Slides: {_slides_label(song["slides"])}')
            if metadata:
                paragraph("  •  ".join(metadata), "smallLead")
            labelled("Status:", song["status"], "bodyLead")
            paragraph(song["detail"])
            labelled("Next action:", song["action"])
            story.append(Spacer(1, 5))
            card = story[card_start:]
            # Measure at the actual frame width, including ReportLab's default
            # six-point frame padding on each side. Only compact cards are
            # grouped; arbitrarily long labels/details remain free to split.
            frame_width = A4[0] - 46 * 2 - 12
            card_height = sum(item.wrap(frame_width, A4[1])[1]
                              + item.getSpaceBefore() + item.getSpaceAfter()
                              for item in card)
            if card_height <= 300:
                story[card_start:] = [KeepTogether(card)]
    # Keep scope caveats at the end, not on a nearly empty page immediately
    # before the deliberate song-review page break.

    if report["limitations"]:
        paragraph("What these checks cannot confirm", "section")
        for limitation in report["limitations"]:
            paragraph(limitation, "small")
    if missing:
        paragraph("Font display limitation", "heading")
        codes = ", ".join(f"U+{code:04X}" for code in sorted(missing))
        paragraph("Available local fonts cannot display every character in this report. "
                  "No wording was substituted. Check the original presentation for characters "
                  f"shown as missing glyphs: {codes}.", "small")

    buffer = BytesIO()
    document = SimpleDocTemplate(
        buffer, pagesize=A4, rightMargin=46, leftMargin=46, topMargin=43,
        bottomMargin=47, title=str(report["title"]), author="Song presentation review",
        pageCompression=1, allowSplitting=1,
    )

    def footer(canvas, doc):
        canvas.saveState()
        width, _ = A4
        canvas.setStrokeColor(colors.HexColor("#D6DFE5"))
        canvas.setLineWidth(0.5)
        canvas.line(doc.leftMargin, 33, width - doc.rightMargin, 33)
        canvas.setFont(regular, 8)
        canvas.setFillColor(_MUTED)
        canvas.drawString(doc.leftMargin, 20, "Song presentation review")
        canvas.drawRightString(width - doc.rightMargin, 20, f"Page {doc.page}")
        canvas.restoreState()

    document.build(story, onFirstPage=footer, onLaterPages=footer)
    return buffer.getvalue()
