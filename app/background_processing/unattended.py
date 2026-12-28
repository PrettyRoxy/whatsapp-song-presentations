"""Durable local inbox for the song-presentation worker (Windows or Linux/POSIX).

Queue a UTF-8 message: python -m app.background_processing.unattended enqueue --message-file message.txt
Or pipe message text to: python -m app.background_processing.unattended enqueue
Inspect jobs: python -m app.background_processing.unattended status
Run in the foreground: python -m app.background_processing.unattended run [--once]
Retry a failed/review job after checking Drive:
    python -m app.background_processing.unattended retry JOB_ID --acknowledge-duplicate-risk
On Windows, install/manage background execution with app/background_processing/windows_runner.ps1;
on Linux (e.g. a container) run the "run" command under a process supervisor.

Run module commands from the project root. Data paths resolve from that root.
The inbox is runtime/inbox.sqlite3 (SONG_RUNTIME_DIR overrides the runtime/ folder);
it contains private message text and results.
Jobs run sequentially. Pending jobs survive restarts. Interrupted publishes require
manual review: remote publishing and local history cannot be committed atomically.
There are no automatic job retries. Optional receive-only WhatsApp intake is
managed by python -m app.whatsapp_group.whatsapp_runner and
app/background_processing/windows_runner.ps1 -Component WhatsApp.
External intake can use enqueue --keyword-only --source-id SOURCE_MESSAGE_ID;
replayed IDs return the original job without changing its state or message.
"""

import argparse
import json
import logging
import os
import runpy
import sqlite3
import subprocess
import sys
import time
from contextlib import contextmanager
from logging.handlers import RotatingFileHandler
from pathlib import Path

from app.background_processing.alerts import alert_text, send_alert
from app.presentation_creation.service_date import local_day

ROOT = Path(__file__).resolve().parents[2]
DEFAULT_STATE = Path(os.environ.get("SONG_RUNTIME_DIR") or ROOT / "runtime")


def _no_window():
    """subprocess keyword arguments hiding console windows; empty off Windows."""
    return {"creationflags": subprocess.CREATE_NO_WINDOW} if os.name == "nt" else {}


def connect_queue(state):
    state.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(state / "inbox.sqlite3", timeout=30)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA journal_mode=WAL")
    with connection:
        # Serialize schema inspection and upgrades across intake/worker processes.
        connection.execute("BEGIN IMMEDIATE")
        connection.execute("""CREATE TABLE IF NOT EXISTS jobs (
            id INTEGER PRIMARY KEY,
            message TEXT NOT NULL,
            set_name TEXT,
            status TEXT NOT NULL CHECK(status IN
                ('pending','running','completed','ignored','failed','review')),
            submitted_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
            started_at TEXT,
            finished_at TEXT,
            result TEXT,
            error TEXT,
            source_id TEXT,
            posted_at REAL
        )""")
        columns = {row["name"] for row in connection.execute("PRAGMA table_info(jobs)")}
        if "source_id" not in columns:
            connection.execute("ALTER TABLE jobs ADD COLUMN source_id TEXT")
        if "posted_at" not in columns:
            connection.execute("ALTER TABLE jobs ADD COLUMN posted_at REAL")
        connection.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS jobs_source_id ON jobs(source_id) "
            "WHERE source_id IS NOT NULL"
        )
    return connection


def enqueue(connection, message, set_name=None, source_id=None, posted_at=None):
    """Return the durable job ID; a source replay never modifies the original job."""
    if not message.strip():
        raise ValueError("Supply a non-empty message.")
    if set_name is not None and not set_name.strip():
        raise ValueError("Set name cannot be empty.")
    if source_id is not None and not source_id.strip():
        raise ValueError("Source ID cannot be empty.")
    with connection:
        cursor = connection.execute(
            "INSERT INTO jobs(message,set_name,status,source_id,posted_at) VALUES (?,?,'pending',?,?) "
            "ON CONFLICT(source_id) WHERE source_id IS NOT NULL DO NOTHING",
            (message, set_name, source_id, posted_at),
        )
        if source_id is not None:
            return connection.execute(
                "SELECT id FROM jobs WHERE source_id=?", (source_id,),
            ).fetchone()["id"]
        return cursor.lastrowid


def claim_next(connection):
    with connection:
        connection.execute("BEGIN IMMEDIATE")
        row = connection.execute(
            "SELECT * FROM jobs WHERE status='pending' ORDER BY id LIMIT 1"
        ).fetchone()
        if row is not None:
            connection.execute(
                "UPDATE jobs SET status='running', started_at=strftime('%Y-%m-%dT%H:%M:%fZ','now') WHERE id=?",
                (row["id"],),
            )
    return row


def recover_interrupted(connection):
    with connection:
        return connection.execute(
            "UPDATE jobs SET status='review', error=?, "
            "finished_at=strftime('%Y-%m-%dT%H:%M:%fZ','now') WHERE status='running'",
            ("Worker stopped during processing. Check Drive and presentation history before retrying; "
             "output may already exist.",),
        ).rowcount


def finish(connection, job_id, status, result=None, error=None):
    with connection:
        changed = connection.execute(
            "UPDATE jobs SET status=?,result=?,error=?, "
            "finished_at=strftime('%Y-%m-%dT%H:%M:%fZ','now') WHERE id=? AND status='running'",
            (status, json.dumps(result, ensure_ascii=False) if result is not None else None,
             error, job_id),
        ).rowcount
    if changed != 1:
        raise ValueError("Cannot finish a job that is not running.")


def retry(connection, job_id):
    with connection:
        changed = connection.execute(
            "UPDATE jobs SET status='pending',started_at=NULL,finished_at=NULL,result=NULL,error=NULL "
            "WHERE id=? AND status IN ('failed','review')", (job_id,),
        ).rowcount
    if changed != 1:
        raise ValueError("Only failed or review jobs can be retried; check the job ID and status.")


@contextmanager
def worker_lock(state):
    """A process-held lock releases on termination, unlike a PID file.

    Windows uses msvcrt byte-range locking; POSIX uses fcntl.flock.
    """
    state.mkdir(parents=True, exist_ok=True)
    with (state / "worker.lock").open("a+b") as handle:
        if os.name == "nt":
            import msvcrt

            if handle.seek(0, os.SEEK_END) == 0:
                handle.write(b"0")
                handle.flush()
            handle.seek(0)
            try:
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            except OSError:
                raise ValueError("A worker is already running for this inbox.") from None
            try:
                yield
            finally:
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl

            try:
                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError:
                raise ValueError("A worker is already running for this inbox.") from None
            try:
                yield
            finally:
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


def contain_child_processes():
    """Windows kills inherited CLI children if the worker is forcibly stopped.

    Keep the job handle open until process exit. Closing it explicitly would also
    terminate this worker, which is itself assigned to the job.

    On POSIX this is a no-op returning None: publish_job starts each child in its
    own session and kills that process group on timeout, and in a container the
    supervisor/init stops the whole process tree.
    """
    if os.name != "nt":
        return None
    import ctypes
    from ctypes import wintypes

    class Limits(ctypes.Structure):
        _fields_ = [
            ("process_time", ctypes.c_longlong), ("job_time", ctypes.c_longlong),
            ("flags", wintypes.DWORD), ("min_working_set", ctypes.c_size_t),
            ("max_working_set", ctypes.c_size_t), ("active_processes", wintypes.DWORD),
            ("affinity", ctypes.c_size_t), ("priority", wintypes.DWORD),
            ("scheduling", wintypes.DWORD),
        ]

    class ExtendedLimits(ctypes.Structure):
        _fields_ = [
            ("basic", Limits), ("io", ctypes.c_ulonglong * 6),
            ("process_memory", ctypes.c_size_t), ("job_memory", ctypes.c_size_t),
            ("peak_process_memory", ctypes.c_size_t), ("peak_job_memory", ctypes.c_size_t),
        ]

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.CreateJobObjectW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR]
    kernel.CreateJobObjectW.restype = wintypes.HANDLE
    kernel.SetInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
    kernel.SetInformationJobObject.restype = wintypes.BOOL
    kernel.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
    kernel.AssignProcessToJobObject.restype = wintypes.BOOL
    kernel.GetCurrentProcess.restype = wintypes.HANDLE
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    handle = kernel.CreateJobObjectW(None, None)
    if not handle:
        raise ctypes.WinError(ctypes.get_last_error())
    limits = ExtendedLimits()
    limits.basic.flags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
    if not kernel.SetInformationJobObject(handle, 9, ctypes.byref(limits), ctypes.sizeof(limits)):
        error = ctypes.get_last_error()
        kernel.CloseHandle(handle)
        raise ctypes.WinError(error)
    if not kernel.AssignProcessToJobObject(handle, kernel.GetCurrentProcess()):
        error = ctypes.get_last_error()
        kernel.CloseHandle(handle)
        raise ctypes.WinError(error)
    return handle


def _run_contained(command, message, environment, timeout):
    """Run a child to completion; on POSIX a timeout kills its whole process group."""
    if os.name == "nt":
        return subprocess.run(
            command, input=message, cwd=ROOT, env=environment,
            capture_output=True, text=True, encoding="utf-8", timeout=timeout,
            **_no_window(),
        )
    import signal

    with subprocess.Popen(
        command, cwd=ROOT, env=environment, stdin=subprocess.PIPE,
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, encoding="utf-8",
        start_new_session=True,
    ) as process:
        try:
            stdout, stderr = process.communicate(message, timeout=timeout)
        except subprocess.TimeoutExpired:
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            process.communicate()
            raise
        except BaseException:
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            raise
    return subprocess.CompletedProcess(command, process.returncode, stdout, stderr)


def publish_job(job, timeout=1800):
    command = [sys.executable, "-B", "-m", "app.presentation_creation.pipeline", "--publish"]
    if job["set_name"]:
        command.extend(["--set-name", job["set_name"]])
    if job["posted_at"] is not None:
        command.extend(["--posted-at", str(job["posted_at"])])
    environment = dict(os.environ, PYTHONIOENCODING="utf-8", SONG_RUNNER_UNATTENDED="1")
    try:
        process = _run_contained(command, job["message"], environment, timeout)
    except subprocess.TimeoutExpired:
        return "review", None, "Processing exceeded 30 minutes. Check Drive before retrying; output may already exist."
    except OSError as error:
        return "failed", None, f"Could not launch the publisher: {error}"
    if process.returncode != 0:
        # Even a failed CLI may have written remotely before it lost connectivity.
        return "review", None, (process.stderr.strip()[-4000:] or "Publisher failed; check Drive before retrying.")
    if not process.stdout.strip():
        return "ignored", {"status": "ignored", "reason": "No configured keyword matched."}, None
    try:
        result = json.loads(process.stdout)
        if (not isinstance(result, dict) or result.get("status") not in ("created", "unchanged")
                or not result.get("url")):
            raise ValueError
    except (ValueError, TypeError):
        return "review", None, "Publisher returned an unexpected result. Check Drive before retrying."
    return "completed", result, None


def tidy_drive(logger, timeout=300):
    """File past services in Drive; False if it should be tried again later."""
    command = [sys.executable, "-B", "-m", "app.presentation_creation.pipeline", "--tidy"]
    environment = dict(os.environ, PYTHONIOENCODING="utf-8", SONG_RUNNER_UNATTENDED="1")
    try:
        process = _run_contained(command, "", environment, timeout)
    except (OSError, subprocess.TimeoutExpired) as error:
        logger.warning("Could not tidy the Drive folder: %s", type(error).__name__)
        return False
    logger.info("Tidied the Drive folder: %s",
                process.stdout.strip() if process.returncode == 0 else process.stderr.strip()[-500:])
    return process.returncode == 0


def deliver_alerts(alerts, logger):
    """Send waiting alerts as one; they stay in the list to try again if that fails."""
    try:
        send_alert("\n".join(alerts))
    except (OSError, ValueError) as error:  # Never let an alert stop the worker.
        logger.warning("Could not send an alert: %s", type(error).__name__)
    else:
        alerts.clear()


def run_worker(state, once=False):
    with worker_lock(state):
        # Keep the Windows Job Object handle referenced for the process lifetime;
        # dropping it would release child-process containment.
        _job_handle = contain_child_processes()
        handler = RotatingFileHandler(state / "worker.log", maxBytes=1_000_000, backupCount=3, encoding="utf-8")
        logger = logging.getLogger("song_worker")
        logger.setLevel(logging.INFO)
        handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
        logger.addHandler(handler)
        connection = connect_queue(state)
        try:
            interrupted = [row["id"] for row in connection.execute("SELECT id FROM jobs WHERE status='running'")]
            recovered = recover_interrupted(connection)
            alerts, alert_at = [alert_text(job_id, "Worker stopped") for job_id in interrupted], 0
            logger.info("Worker started; interrupted jobs requiring review: %s", recovered)
            tidied, tidy_at = None, 0
            while True:
                job = claim_next(connection)
                if job is None:
                    if alerts and time.monotonic() >= alert_at:
                        deliver_alerts(alerts, logger)
                        alert_at = time.monotonic() + 300
                    if once:
                        break
                    if local_day() != tidied and time.monotonic() >= tidy_at:  # Once a day, when idle.
                        today = local_day()
                        if tidy_drive(logger):
                            tidied = today
                        else:
                            tidy_at = time.monotonic() + 3600
                    time.sleep(2)
                    continue
                logger.info("Job %s started", job["id"])
                status, result, error = publish_job(job)
                finish(connection, job["id"], status, result, error)
                logger.info("Job %s %s", job["id"], status)
                if status in ("failed", "review") and (text := alert_text(job["id"], error)):
                    alerts.append(text)
                    alert_at = 0
            logger.info("Worker stopped")
        except Exception:
            logger.exception("Worker stopped unexpectedly; active job will require review on restart")
            raise
        finally:
            connection.close()
            logger.removeHandler(handler)
            handler.close()
        # _job_handle deliberately remains open until this process exits.


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--state-dir", type=Path, default=DEFAULT_STATE)
    commands = parser.add_subparsers(dest="command", required=True)
    submit = commands.add_parser("enqueue", help="Durably queue a message; reads stdin if no file is supplied")
    submit.add_argument("--message-file", type=Path)
    submit.add_argument("--set-name")
    submit.add_argument("--source-id", help="Stable source event ID; replay returns the original job")
    submit.add_argument("--posted-at", type=float, help="Unix time the message was posted")
    submit.add_argument("--keyword-only", action="store_true",
                        help="Ignore messages without a configured song-list keyword")
    run = commands.add_parser("run", help="Run the sequential background worker")
    run.add_argument("--once", action="store_true", help="Drain pending jobs and exit")
    commands.add_parser("status", help="Show the newest 30 jobs without printing message text")
    commands.add_parser("test-alert", help="Send a test alert to SONG_ALERT_URL")
    again = commands.add_parser("retry", help="Requeue a reviewed job; may duplicate remote output")
    again.add_argument("job_id", type=int)
    again.add_argument("--acknowledge-duplicate-risk", action="store_true", required=True)
    args = parser.parse_args()
    state = args.state_dir.resolve()
    try:
        if args.command == "run":
            run_worker(state, args.once)
            return 0
        if args.command == "test-alert":
            if not os.environ.get("SONG_ALERT_URL", "").strip():
                raise ValueError("Set SONG_ALERT_URL to the check's ping URL first.")
            send_alert("Test alert: song list alerts are working.")
            print("Test alert sent; check your email.")
            return 0
        connection = connect_queue(state)
        try:
            if args.command == "enqueue":
                message = args.message_file.read_text(encoding="utf-8-sig") if args.message_file else sys.stdin.read()
                if args.source_id is not None and not args.source_id.strip():
                    raise ValueError("Source ID cannot be empty.")
                if args.keyword_only:
                    pipeline_path = str(ROOT / "app" / "presentation_creation" / "pipeline.py")
                    matches_keywords = runpy.run_path(pipeline_path)["matches_keywords"]
                    if not matches_keywords(message):
                        print(json.dumps({"status": "ignored", "reason": "No configured keyword matched."}))
                        return 0
                job_id = enqueue(connection, message, args.set_name, source_id=args.source_id,
                                 posted_at=args.posted_at)
                status = connection.execute("SELECT status FROM jobs WHERE id=?", (job_id,)).fetchone()["status"]
                print(json.dumps({"job_id": job_id, "status": status}))
            elif args.command == "retry":
                retry(connection, args.job_id)
                print(json.dumps({"job_id": args.job_id, "status": "pending"}))
            else:
                rows = connection.execute(
                    "SELECT id,status,submitted_at,started_at,finished_at,result,error "
                    "FROM jobs ORDER BY id DESC LIMIT 30"
                ).fetchall()
                print(json.dumps([dict(row) for row in rows], ensure_ascii=False, indent=2))
        finally:
            connection.close()
        return 0
    except (OSError, ValueError, sqlite3.Error) as error:
        if sys.stderr is not None:
            print(f"Error: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
