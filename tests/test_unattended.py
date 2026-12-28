"""Queue durability and interrupted-publish safety; no network or real task changes."""

import json
import multiprocessing
import os
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from app.background_processing.unattended import (
    ROOT,
    claim_next,
    connect_queue,
    enqueue,
    finish,
    recover_interrupted,
    retry,
    worker_lock,
)


def _enqueue_in_process(state, barrier, results, message):
    connection = None
    try:
        connection = connect_queue(Path(state))
        barrier.wait(timeout=30)
        results.put(("ok", enqueue(connection, message, source_id="whatsapp:race")))
    except Exception as error:
        results.put(("error", repr(error)))
    finally:
        if connection is not None:
            connection.close()


class InboxTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.state = Path(self.directory.name)
        self.connection = connect_queue(self.state)
        self.addCleanup(lambda: self.connection.close())

    def test_pending_messages_survive_reopen_and_are_claimed_in_submission_order(self):
        first = enqueue(self.connection, "First Song List\nPraise", "Original set")
        second = enqueue(self.connection, "Second Song List\nWorship")
        self.connection.close()
        self.connection = connect_queue(self.state)
        row = claim_next(self.connection)
        self.assertEqual((row["id"], row["message"], row["set_name"]),
                         (first, "First Song List\nPraise", "Original set"))
        self.assertEqual(claim_next(self.connection)["id"], second)
        self.assertIsNone(claim_next(self.connection))

    def test_restart_requires_review_of_running_job_without_replaying_it(self):
        completed = enqueue(self.connection, "Completed Song List")
        self.assertEqual(claim_next(self.connection)["id"], completed)
        finish(self.connection, completed, "completed", {"url": "https://example.invalid/deck"})
        interrupted = enqueue(self.connection, "Interrupted Song List")
        self.assertEqual(claim_next(self.connection)["id"], interrupted)
        pending = enqueue(self.connection, "Untouched Song List")
        self.connection.close()
        self.connection = connect_queue(self.state)
        self.assertEqual(recover_interrupted(self.connection), 1)
        rows = {row["id"]: row for row in self.connection.execute("SELECT * FROM jobs")}
        self.assertEqual(rows[completed]["status"], "completed")
        self.assertIn("example.invalid/deck", rows[completed]["result"])
        self.assertEqual(rows[interrupted]["status"], "review")
        self.assertIn("Check Drive", rows[interrupted]["error"])
        self.assertEqual(claim_next(self.connection)["id"], pending)
        self.assertEqual(recover_interrupted(self.connection), 1)
        self.assertEqual(recover_interrupted(self.connection), 0)

    def test_reviewed_job_can_be_explicitly_requeued_but_completed_job_cannot(self):
        job = enqueue(self.connection, "Song List")
        claim_next(self.connection)
        finish(self.connection, job, "review", error="Remote result uncertain")
        retry(self.connection, job)
        row = self.connection.execute("SELECT * FROM jobs WHERE id=?", (job,)).fetchone()
        self.assertEqual(row["status"], "pending")
        self.assertIsNone(row["error"])
        self.assertIsNone(row["started_at"])
        with self.assertRaises(ValueError):
            retry(self.connection, job)
        claim_next(self.connection)
        finish(self.connection, job, "completed", {"status": "unchanged"})
        with self.assertRaises(ValueError):
            retry(self.connection, job)

    def test_finishing_nonrunning_job_does_not_discard_pending_work(self):
        job = enqueue(self.connection, "Song List")
        with self.assertRaises(ValueError):
            finish(self.connection, job, "completed")
        self.assertEqual(claim_next(self.connection)["id"], job)

    def test_empty_message_is_rejected_without_creating_work(self):
        with self.assertRaises(ValueError):
            enqueue(self.connection, " \n\t")
        self.assertIsNone(claim_next(self.connection))

    def test_existing_database_upgrade_preserves_pending_and_completed_jobs(self):
        self.connection.close()
        legacy_state = self.state / "legacy"
        legacy_state.mkdir()
        with sqlite3.connect(legacy_state / "inbox.sqlite3") as legacy:
            self.addCleanup(legacy.close)
            legacy.row_factory = sqlite3.Row
            legacy.executescript("""
                CREATE TABLE jobs (
                    id INTEGER PRIMARY KEY, message TEXT NOT NULL, set_name TEXT,
                    status TEXT NOT NULL CHECK(status IN
                        ('pending','running','completed','ignored','failed','review')),
                    submitted_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
                    started_at TEXT, finished_at TEXT, result TEXT, error TEXT
                );
                INSERT INTO jobs VALUES
                    (7, 'Original Song List', 'Sunday', 'pending',
                     '2026-11-30T10:00:00.000Z', NULL, NULL, NULL, NULL),
                    (8, 'Finished Song List', NULL, 'completed',
                     '2026-11-29T10:00:00.000Z', '2026-11-29T10:01:00.000Z',
                     '2026-11-29T10:02:00.000Z', '{"url":"https://example.invalid/saved"}', NULL);
            """)
            before = [dict(row) for row in legacy.execute("SELECT * FROM jobs ORDER BY id")]
        self.connection = connect_queue(legacy_state)
        upgraded = [dict(row) for row in self.connection.execute("SELECT * FROM jobs ORDER BY id")]
        self.assertEqual(upgraded, [dict(original, source_id=None, posted_at=None) for original in before])
        pending = claim_next(self.connection)
        self.assertEqual((pending["id"], pending["message"], pending["set_name"]),
                         (7, "Original Song List", "Sunday"))
        self.assertIsNone(claim_next(self.connection))
        new_job = enqueue(self.connection, "New Song List", source_id="whatsapp:new")
        self.assertEqual(enqueue(self.connection, "Replay", source_id="whatsapp:new"), new_job)
        dated = enqueue(self.connection, "Song List", posted_at=1766700000.0)
        self.assertEqual([self.connection.execute("SELECT posted_at FROM jobs WHERE id=?", (job,)).fetchone()[0]
                          for job in (new_job, dated)], [None, 1766700000.0])

    def test_source_replay_preserves_original_message_completed_and_review_results(self):
        for status in ("completed", "review"):
            with self.subTest(status=status):
                source_id = "whatsapp:" + status
                job = enqueue(self.connection, "Original Song List", "Sunday", source_id=source_id)
                self.assertEqual(claim_next(self.connection)["id"], job)
                finish(self.connection, job, status, {"url": "https://example.invalid/original"},
                       error="Check remote output" if status == "review" else None)
                before = dict(self.connection.execute("SELECT * FROM jobs WHERE id=?", (job,)).fetchone())
                self.assertEqual(enqueue(self.connection, "Changed Song List", "Monday",
                                         source_id=source_id), job)
                self.assertEqual(dict(self.connection.execute("SELECT * FROM jobs WHERE id=?", (job,)).fetchone()),
                                 before)
                self.assertIsNone(claim_next(self.connection))

    def test_same_message_from_distinct_sources_and_without_source_is_separate_work(self):
        jobs = [
            enqueue(self.connection, "Song List", source_id="whatsapp:first"),
            enqueue(self.connection, "Song List", source_id="whatsapp:second"),
            enqueue(self.connection, "Song List"),
            enqueue(self.connection, "Song List"),
        ]
        self.assertEqual(len(set(jobs)), 4)
        self.assertEqual([claim_next(self.connection)["id"] for _ in jobs], jobs)
        self.assertIsNone(claim_next(self.connection))

    def test_empty_source_ids_are_rejected_without_creating_work(self):
        for source_id in ("", " \n\t"):
            with self.subTest(source_id=source_id), self.assertRaisesRegex(ValueError, "Source ID"):
                enqueue(self.connection, "Song List", source_id=source_id)
        self.assertIsNone(claim_next(self.connection))

    def test_concurrent_processes_replaying_one_source_create_only_one_job(self):
        context = multiprocessing.get_context("spawn")
        barrier = context.Barrier(3)
        results = context.Queue()
        self.addCleanup(results.close)
        processes = [
            context.Process(target=_enqueue_in_process,
                            args=(str(self.state), barrier, results, message))
            for message in ("First Song List", "Second Song List")
        ]
        for process in processes:
            self.addCleanup(lambda process=process: process.terminate() if process.is_alive() else None)
            process.start()
        barrier.wait(timeout=30)
        responses = [results.get(timeout=30) for _ in processes]
        for process in processes:
            process.join(timeout=30)
            self.assertEqual(process.exitcode, 0)
        self.assertEqual([response[0] for response in responses], ["ok", "ok"])
        self.assertEqual(responses[0][1], responses[1][1])
        job = claim_next(self.connection)
        self.assertEqual(job["id"], responses[0][1])
        self.assertIn(job["message"], ("First Song List", "Second Song List"))
        self.assertIsNone(claim_next(self.connection))

    def test_runtime_paths_are_independent_of_callers_working_directory(self):
        probe = subprocess.run(
            [sys.executable, "-B", "-c",
             "import json; from app.background_processing.unattended import ROOT, DEFAULT_STATE; "
             "from app.whatsapp_group.whatsapp_runner import STATE; "
             "print(json.dumps([str(ROOT), str(DEFAULT_STATE), str(STATE)]))"],
            cwd=self.state, env=self.clean_env(PYTHONPATH=str(ROOT)),
            capture_output=True, text=True, encoding="utf-8", timeout=30,
        )
        self.assertEqual(probe.returncode, 0, probe.stderr)
        self.assertEqual(json.loads(probe.stdout), [
            str(ROOT), str(ROOT / "runtime"), str(ROOT / "runtime" / "whatsapp"),
        ])
        self.assertFalse((self.state / "runtime").exists())

    @staticmethod
    def clean_env(**extra):
        environment = {key: value for key, value in os.environ.items() if key != "SONG_RUNTIME_DIR"}
        environment.update(extra)
        return environment

    def test_runtime_dir_environment_variable_moves_queue_and_whatsapp_state(self):
        override = self.state / "mounted-volume"
        probe = subprocess.run(
            [sys.executable, "-B", "-c",
             "import json; from app.background_processing.unattended import DEFAULT_STATE; "
             "from app.whatsapp_group.whatsapp_runner import STATE; "
             "print(json.dumps([str(DEFAULT_STATE), str(STATE)]))"],
            cwd=ROOT, env=self.clean_env(SONG_RUNTIME_DIR=str(override)),
            capture_output=True, text=True, encoding="utf-8", timeout=30,
        )
        self.assertEqual(probe.returncode, 0, probe.stderr)
        self.assertEqual(json.loads(probe.stdout), [str(override), str(override / "whatsapp")])

    def test_worker_lock_rejects_a_second_owner_and_releases_on_exit(self):
        with worker_lock(self.state):
            with self.assertRaisesRegex(ValueError, "already running"):
                with worker_lock(self.state):
                    pass
        with worker_lock(self.state):
            pass

    @unittest.skipIf(os.name == "nt", "POSIX flock path")
    def test_posix_worker_lock_blocks_another_process(self):
        code = (
            "import sys; from pathlib import Path; "
            "from app.background_processing.unattended import worker_lock\n"
            "try:\n"
            "    with worker_lock(Path(sys.argv[1])): print('acquired')\n"
            "except ValueError: print('busy')\n"
        )
        def attempt():
            return subprocess.run(
                [sys.executable, "-B", "-c", code, str(self.state)], cwd=ROOT,
                capture_output=True, text=True, timeout=30,
            ).stdout.strip()
        with worker_lock(self.state):
            self.assertEqual(attempt(), "busy")
        self.assertEqual(attempt(), "acquired")

    @unittest.skipIf(os.name == "nt", "POSIX process-group handling")
    def test_posix_timeout_kills_the_whole_child_process_group(self):
        import time

        from app.background_processing.unattended import _run_contained
        marker = self.state / "grandchild.pid"
        script = (
            "import subprocess, sys, time\n"
            "child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'])\n"
            f"open({str(marker)!r}, 'w').write(str(child.pid))\n"
            "time.sleep(60)\n"
        )
        with self.assertRaises(subprocess.TimeoutExpired):
            _run_contained([sys.executable, "-c", script], "", dict(os.environ), timeout=3)
        grandchild = int(marker.read_text())
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            try:
                os.kill(grandchild, 0)
            except ProcessLookupError:
                break
            time.sleep(0.1)
        else:
            self.fail("Grandchild survived the process-group kill")

    def test_publish_job_uses_current_interpreter_and_platform_flags(self):
        from unittest import mock

        import app.background_processing.unattended as unattended
        completed = subprocess.CompletedProcess([], 0, "", "")
        with mock.patch.object(unattended, "_run_contained", return_value=completed) as run:
            status, result, error = unattended.publish_job(
                {"message": "Song List", "set_name": "Sunday", "posted_at": 1766700000.0})
        self.assertEqual(status, "ignored")
        command, message, environment, _ = run.call_args.args
        self.assertEqual(command[0], sys.executable)
        self.assertEqual(command[-4:], ["--set-name", "Sunday", "--posted-at", "1766700000.0"])
        self.assertEqual(environment["SONG_RUNNER_UNATTENDED"], "1")
        self.assertEqual(bool(unattended._no_window()), os.name == "nt")

    def run_with_alerts(self, *outcomes, accepts=lambda url: b"OK"):
        """Drain the queue with these job outcomes; returns the (url, text) pings sent."""
        import io
        from unittest import mock

        import app.background_processing.alerts as alerts
        import app.background_processing.unattended as unattended
        pings = []

        def urlopen(request, timeout):
            pings.append((request.full_url, request.data.decode()))
            return io.BytesIO(accepts(request.full_url))

        with mock.patch.object(unattended, "publish_job", side_effect=list(outcomes)), \
                mock.patch.object(unattended, "contain_child_processes"), \
                mock.patch.object(alerts, "urlopen", urlopen), \
                mock.patch.dict(os.environ, {"SONG_ALERT_URL": "https://hc.example/id"}):
            unattended.run_worker(self.state, once=True)
        return pings

    def test_a_failed_list_sends_an_alert_without_its_text(self):
        job = enqueue(self.connection, "Song List\nSecret lyric")
        pings = self.run_with_alerts(("review", None, "Error: Review required: which 'Secret lyric' changes?"))
        self.assertEqual([url for url, _ in pings], ["https://hc.example/id", "https://hc.example/id/fail"])
        self.assertIn(f"job {job} ", pings[1][1])
        self.assertIn("unclear", pings[1][1])
        self.assertNotIn("Secret", pings[1][1])

    def test_finished_and_skipped_messages_send_no_alert(self):
        for _ in range(3):
            enqueue(self.connection, "Song List")
        self.assertEqual(self.run_with_alerts(("completed", {}, None), ("ignored", {}, None),
                                              ("review", None, "Error: No deck made: the message has no songs")), [])

    def test_a_job_interrupted_by_a_restart_sends_an_alert(self):
        job = enqueue(self.connection, "Song List")
        claim_next(self.connection)
        self.assertIn(f"job {job} needs you: the program stopped", self.run_with_alerts()[1][1])

    def test_an_alert_that_cannot_be_sent_is_kept_and_never_stops_the_worker(self):
        import logging
        from unittest import mock

        import app.background_processing.unattended as unattended
        for _ in range(2):
            enqueue(self.connection, "Song List")
        self.run_with_alerts(("failed", None, "x"), ("completed", {}, None), accepts=lambda url: b"OK (not found)")
        rows = self.connection.execute("SELECT status FROM jobs ORDER BY id")
        self.assertEqual([row["status"] for row in rows], ["failed", "completed"])
        waiting = ["one", "two"]
        with mock.patch.object(unattended, "send_alert", side_effect=[OSError("offline"), None]) as send, \
                self.assertLogs("alert_test"):
            unattended.deliver_alerts(waiting, logging.getLogger("alert_test"))
            self.assertEqual(waiting, ["one", "two"])
            unattended.deliver_alerts(waiting, logging.getLogger("alert_test"))
        self.assertEqual((waiting, send.call_args.args), ([], ("one\ntwo",)))

    def test_alerts_are_off_without_an_address(self):
        from unittest import mock

        import app.background_processing.alerts as alerts
        with mock.patch.object(alerts, "urlopen") as urlopen, mock.patch.dict(os.environ, {"SONG_ALERT_URL": ""}):
            alerts.send_alert("x")
        urlopen.assert_not_called()

    def test_a_failed_tidy_is_logged_and_tried_again(self):
        import logging
        from unittest import mock

        import app.background_processing.unattended as unattended
        logger = logging.getLogger("tidy_test")
        for outcome, done in ((subprocess.CompletedProcess([], 0, '{"moved": []}', ""), True),
                              (subprocess.CompletedProcess([], 1, "", "Error: offline"), False),
                              (subprocess.TimeoutExpired("x", 1), False)):
            with mock.patch.object(unattended, "_run_contained", side_effect=[outcome]) as run, \
                    self.assertLogs(logger):
                self.assertEqual(unattended.tidy_drive(logger), done)
            self.assertEqual(run.call_args.args[0][-1], "--tidy")

    def test_contain_child_processes_is_a_posix_no_op(self):
        from app.background_processing.unattended import contain_child_processes
        if os.name == "nt":
            self.skipTest("Creating a Windows job object would bind the test process")
        self.assertIsNone(contain_child_processes())

    def test_node_executable_falls_back_when_saved_path_is_from_another_machine(self):
        from unittest import mock

        import app.whatsapp_group.whatsapp_runner as runner
        node = self.state / ("node.exe" if os.name == "nt" else "node")
        node.write_text("")
        (self.state / "config.json").write_text(
            json.dumps({"node_executable": "C:\\Program Files\\nodejs\\missing-node.exe"}), encoding="utf-8")
        with mock.patch.object(runner, "STATE", self.state), \
                mock.patch.object(runner, "_find_node", return_value=str(node)):
            self.assertEqual(runner.node_executable("run"), str(node))
        with mock.patch.object(runner, "STATE", self.state), \
                mock.patch.object(runner, "_find_node", return_value=None), \
                self.assertRaisesRegex(ValueError, "Node.js is missing"):
            runner.node_executable("run")

    @unittest.skipIf(os.name == "nt", "POSIX permissions")
    def test_posix_secure_state_restricts_folder_without_windows_tools(self):
        from unittest import mock

        import app.whatsapp_group.whatsapp_runner as runner
        target = self.state / "whatsapp"
        with mock.patch.object(runner, "STATE", target):
            runner.secure_state()
        self.assertEqual(target.stat().st_mode & 0o777, 0o700)

    def enqueue_cli(self, message, *options):
        return subprocess.run(
            [sys.executable, "-B", "-m", "app.background_processing.unattended", "--state-dir", str(self.state),
             "enqueue", *options],
            input=message, capture_output=True, text=True, encoding="utf-8",
            cwd=ROOT, timeout=30,
        )

    def test_source_only_cli_reports_actual_status_of_replayed_jobs(self):
        for status in ("completed", "review"):
            with self.subTest(status=status):
                source_id = "whatsapp:cli-" + status
                accepted = self.enqueue_cli("Original message", "--source-id", source_id)
                self.assertEqual(accepted.returncode, 0, accepted.stderr)
                result = json.loads(accepted.stdout)
                self.assertEqual(result["status"], "pending")
                self.assertEqual(claim_next(self.connection)["id"], result["job_id"])
                finish(self.connection, result["job_id"], status, {"url": "https://example.invalid/deck"})
                replay = self.enqueue_cli("Replacement message", "--source-id", source_id)
                self.assertEqual(replay.returncode, 0, replay.stderr)
                self.assertEqual(json.loads(replay.stdout), {"job_id": result["job_id"], "status": status})
                self.assertIsNone(claim_next(self.connection))

    def test_keyword_only_cli_ignores_unrelated_messages_and_accepts_normalized_keywords(self):
        ignored = self.enqueue_cli("Can someone bring water?", "--keyword-only",
                                   "--source-id", "whatsapp:unrelated")
        self.assertEqual(ignored.returncode, 0, ignored.stderr)
        result = json.loads(ignored.stdout)
        self.assertEqual(result["status"], "ignored")
        self.assertNotIn("job_id", result)
        self.assertIsNone(claim_next(self.connection))
        for message in ("Sunday SONG \n LIST\nPraise", "PRAISE \t AND\nWORSHIP"):
            with self.subTest(message=message):
                accepted = self.enqueue_cli(message, "--keyword-only")
                self.assertEqual(accepted.returncode, 0, accepted.stderr)
                job_id = json.loads(accepted.stdout)["job_id"]
                job = claim_next(self.connection)
                self.assertEqual((job["id"], job["message"]), (job_id, message))
                self.assertIsNone(claim_next(self.connection))

    def test_keyword_filter_does_not_hide_invalid_source_id(self):
        rejected = self.enqueue_cli("Unrelated message", "--keyword-only", "--source-id", " \t")
        self.assertNotEqual(rejected.returncode, 0)
        self.assertIn("Source ID", rejected.stderr)
        self.assertIsNone(claim_next(self.connection))


if __name__ == "__main__":
    unittest.main()
