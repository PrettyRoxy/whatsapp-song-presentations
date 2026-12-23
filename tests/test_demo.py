import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


class OfflineDemoTests(unittest.TestCase):
    def test_demo_runs_end_to_end_without_accounts(self):
        with tempfile.TemporaryDirectory() as out:
            run = subprocess.run([sys.executable, "-m", "demo", "--out", out], cwd=ROOT,
                                 capture_output=True, text=True, timeout=120,
                                 # No API key: the demo must not need any account.
                                 env={k: v for k, v in os.environ.items() if k != "GEMINI_API_KEY"})
            self.assertEqual(run.returncode, 0, run.stderr)
            content = json.loads((Path(out) / "content.json").read_text(encoding="utf-8"))
            # Gemini's split third song is merged: one slide per song.
            self.assertEqual(len(content["slides"]), 6)
            self.assertEqual([bool(s.get("source")) for s in content["slides"]], [True] * 5 + [False])
            self.assertIn("12-20-", (Path(out) / "slides.html").read_text(encoding="utf-8"))
            self.assertTrue((Path(out) / "evaluation.pdf").read_bytes().startswith(b"%PDF"))


if __name__ == "__main__":
    unittest.main()
