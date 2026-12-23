"""Offline demo: run the real song pipeline on a sample message, no accounts needed.

    python -m demo            # uses the bundled example Gemini reply
    python -m demo --live     # calls Gemini for real (needs GEMINI_API_KEY)

Everything after Gemini is the production code path: source-text validation,
segmentation checks, split-song merging, library expansion, one-slide-per-song
layout with fitted font sizes, the dated Drive folder name, and the PDF report.
Only WhatsApp intake and the Google Slides/Drive upload are left out. Output goes
to demo_output/: slides.html (a preview of the deck) and evaluation.pdf.
"""

import argparse
import io
import json
import sys
from html import escape
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.evaluation_reports.evaluation_pdf import render_report_pdf  # noqa: E402
from app.evaluation_reports.evaluation_report import build_report  # noqa: E402
from app.presentation_creation import pipeline  # noqa: E402
from app.presentation_creation.google_slides import fit_font_size  # noqa: E402
from app.presentation_creation.service_date import service_folder_name  # noqa: E402

HERE = Path(__file__).resolve().parent
# A typical 16:9 template lyric box (720 x 405pt slide).
BOX_HEIGHT_PT, BOX_WIDTH_PT = 321.0, 683.0


def _recorded_gemini():
    """Stand in for the Gemini HTTP call with the bundled example reply."""
    plan = json.loads((HERE / "gemini_response.json").read_text(encoding="utf-8"))
    plan.pop("_note", None)
    body = {"candidates": [{"finishReason": "STOP",
                            "content": {"parts": [{"text": json.dumps(plan)}]}}]}

    class Response(io.BytesIO):
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

    return lambda request, timeout=None: Response(json.dumps(body).encode("utf-8"))


def _preview(content, folder):
    cards = []
    for number, slide in enumerate(content["slides"], 1):
        size = fit_font_size(slide["lines"], BOX_HEIGHT_PT, BOX_WIDTH_PT)
        # Scale points to the preview card (a 720pt-wide slide drawn 480px wide).
        px = size * 480 / 720
        lines = "<br>".join(escape(line) for line in slide["lines"])
        source = slide.get("source", {}).get("title")
        origin = f"Full lyrics from library: {escape(source)}" if source else "Kept exactly as posted"
        cards.append(
            f'<figure><div class="slide"><small>{escape(slide["section"])}</small>'
            f'<p style="font-size:{px:.1f}px">{lines}</p></div>'
            f"<figcaption>Slide {number} · {len(slide['lines'])} lines · {size:g}pt · {origin}</figcaption></figure>")
    return f"""<!DOCTYPE html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1"><title>Demo deck preview</title>
<style>body{{margin:0;padding:24px;font:16px/1.5 system-ui,sans-serif;background:#f4eef0;color:#1f1416}}
h1{{font-size:28px;margin:0 0 4px}}\
.grid{{display:grid;grid-template-columns:repeat(auto-fill,minmax(300px,480px));gap:20px}}
figure{{margin:0}}\
.slide{{aspect-ratio:16/9;background:#3a0f1c;color:#fff;border-radius:8px;padding:18px 22px;overflow:hidden;
display:flex;flex-direction:column;justify-content:center;text-align:center}}.slide small{{color:#f0b545}}
.slide p{{margin:6px 0 0;line-height:1.2}}figcaption{{font-size:14px;color:#5e4c51;margin-top:6px}}</style></head>
<body><h1>{escape(content["title"])}</h1>\
<p>Drive folder: <b>{escape(folder)}</b> · {len(content["slides"])} slides, one per verse</p>
<div class="grid">{"".join(cards)}</div></body></html>"""


def main():
    parser = argparse.ArgumentParser(description="Run the song pipeline offline on sample data.")
    parser.add_argument("--message", type=Path, default=HERE / "sample_message.txt")
    parser.add_argument("--library", type=Path, default=HERE / "sample_library.json")
    parser.add_argument("--out", type=Path, default=ROOT / "demo_output")
    parser.add_argument("--live", action="store_true", help="Call Gemini instead of the recorded reply")
    args = parser.parse_args()

    message = args.message.read_text(encoding="utf-8")
    library = json.loads(args.library.read_text(encoding="utf-8"))
    if args.live:
        content = pipeline.generate_slide_content(message, library=library)
    else:
        with patch.object(pipeline, "urlopen", _recorded_gemini()), \
                patch.dict("os.environ", {"GEMINI_API_KEY": "offline-demo"}):
            content = pipeline.generate_slide_content(message, library=library)

    folder = service_folder_name(message)
    report = build_report(content, {"id": "offline-demo", "url": "offline demo (not uploaded)"},
                          published_text_verified=False)
    args.out.mkdir(parents=True, exist_ok=True)
    (args.out / "slides.html").write_text(_preview(content, folder), encoding="utf-8")
    (args.out / "evaluation.pdf").write_bytes(render_report_pdf(report))
    (args.out / "content.json").write_text(json.dumps(content, indent=2, ensure_ascii=False), encoding="utf-8")

    print(f"{content['title']}  ->  Drive folder '{folder}'")
    for number, slide in enumerate(content["slides"], 1):
        source = slide.get("source", {}).get("title")
        how = f"expanded from library '{source}'" if source else "kept as posted"
        print(f"  slide {number}: {len(slide['lines']):2d} lines, {how}")
    print(f"  report: {report['counts']['matched']} matched, {report['counts']['unresolved']} kept as posted")
    print(f"Wrote {args.out / 'slides.html'} and {args.out / 'evaluation.pdf'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
