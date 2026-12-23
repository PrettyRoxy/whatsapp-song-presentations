import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "deploy"))
import healthcheck  # noqa: E402

WORKER = b"python\0-m\0app.background_processing.unattended\0run\0"
LISTENER = b"python\0-m\0app.whatsapp_group.whatsapp_runner\0run\0"


class HealthcheckTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.proc = root / "proc"
        self.proc.mkdir()
        self.health = root / "runtime" / "whatsapp" / "health.json"
        self.health.parent.mkdir(parents=True)

    def tearDown(self):
        self.tmp.cleanup()

    def add_process(self, pid, cmdline):
        (self.proc / str(pid)).mkdir()
        (self.proc / str(pid) / "cmdline").write_bytes(cmdline)

    def write_state(self, state):
        self.health.write_text(json.dumps({"state": state, "detail": "d", "updated_at": "t", "pid": 9}))

    def run_check(self, uptime):
        with mock.patch.object(healthcheck, "container_uptime", return_value=uptime):
            return healthcheck.check(self.proc, self.health)

    def test_ready_with_both_processes_is_healthy(self):
        self.add_process(10, WORKER)
        self.add_process(11, LISTENER)
        self.write_state("ready")
        self.assertTrue(self.run_check(1000)[0])

    def test_missing_process_is_unhealthy(self):
        self.add_process(10, WORKER)
        self.write_state("ready")
        healthy, reason = self.run_check(1000)
        self.assertFalse(healthy)
        self.assertIn("listener", reason)

    def test_not_ready_is_unhealthy(self):
        self.add_process(10, WORKER)
        self.add_process(11, LISTENER)
        self.write_state("awaiting_scan")
        self.assertFalse(self.run_check(1000)[0])

    def test_missing_health_file_is_unhealthy(self):
        self.add_process(10, WORKER)
        self.add_process(11, LISTENER)
        self.assertFalse(self.run_check(1000)[0])

    def test_ready_status_left_by_a_previous_container_is_ignored(self):
        self.add_process(10, WORKER)
        self.add_process(11, LISTENER)
        self.write_state("ready")
        old = time.time() - 600
        os.utime(self.health, (old, old))
        healthy, reason = self.run_check(60)  # container started 60s ago
        self.assertFalse(healthy)
        self.assertIn("previous run", reason)

    def test_health_file_location_follows_env(self):
        self.assertEqual(
            healthcheck.health_file({"SONG_DATA_DIR": "/data"}).as_posix(), "/data/runtime/whatsapp/health.json"
        )
        self.assertEqual(healthcheck.health_file({"SONG_RUNTIME_DIR": "/x"}).as_posix(), "/x/whatsapp/health.json")


if __name__ == "__main__":
    unittest.main()
