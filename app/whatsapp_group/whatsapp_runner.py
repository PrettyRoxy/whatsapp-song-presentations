"""Manage the local WhatsApp linked-device listener (no sending functionality).

Pair interactively: .venv/Scripts/python.exe -m app.whatsapp_group.whatsapp_runner pair
List linked groups: .venv/Scripts/python.exe -m app.whatsapp_group.whatsapp_runner groups
Select an exact group ID: .venv/Scripts/python.exe -m app.whatsapp_group.whatsapp_runner select GROUP_ID
Inspect connection: .venv/Scripts/python.exe -m app.whatsapp_group.whatsapp_runner status
Trigger words: ... whatsapp_runner keywords            (list)
               ... whatsapp_runner keywords add WORD   (add, then look back through the group)
               ... whatsapp_runner keywords remove WORD
Look back again without changing words: ... whatsapp_runner backfill
Install background intake after pairing and selection (commands run from project root):
    powershell.exe -NoProfile -ExecutionPolicy Bypass -File app/background_processing/windows_runner.ps1 \
-Component WhatsApp -Action Install

Follow the live pairing browser's instructions. Choose Continue to WhatsApp Web
if prompted. The current page may ask for the phone camera, opening WhatsApp,
then a second scan; older screens use Linked devices > Link a device. A refreshed
image is also saved at runtime/whatsapp/pairing-qr.png and deleted after linking.
Never share it or the auth folder. This is an unofficial client and may lead to
account restrictions. Filtering one group does not scope account access.
Qualifying text from all members, including this phone's own posts, is processed.
Messages before group activation are excluded. History is read only on request
(keywords add, backfill): the running listener re-reads up to 1000 recent group
messages, queues those posted since activation that match a trigger word, and
skips any already queued. The result is written to backfill-result.json.
Post-activation messages delivered after downtime are eligible and deduplicated,
but WhatsApp offline delivery is not guaranteed. No automatic replies are sent.
Install dependencies with npm ci using Node 22.12+ (the current project uses 24).
package.json pins the connector and patched browser/archive dependency overrides;
keep package-lock.json and verify live session restoration after updating them.

Stop the WhatsApp scheduled task before pairing or selecting another group. The
same Windows login must run pairing and background intake. Private sessions,
pending handoffs, status and rotating logs live in runtime/whatsapp/ (the
SONG_RUNTIME_DIR environment variable overrides runtime/). A profile
and process-held lock prevent concurrent owners. Revoked sessions need re-pairing.
The PC must stay awake, online and signed in. Pairing opens a browser window;
the installed listener runs headless afterward. There is no desktop application.
On Linux (e.g. a container) use python -m app.whatsapp_group.whatsapp_runner with the
same commands; node is found on PATH and the state folder is restricted to mode 0700.
The Node child receives SONG_PYTHON (this interpreter) to call back into Python.
"""

import argparse
import json
import logging
import os
import re
import shutil
import subprocess
import sys
from logging.handlers import RotatingFileHandler
from pathlib import Path

from app.background_processing.unattended import DEFAULT_STATE, _no_window, contain_child_processes, worker_lock

ROOT = Path(__file__).resolve().parents[2]
STATE = DEFAULT_STATE / "whatsapp"


def secure_state():
    STATE.mkdir(parents=True, exist_ok=True)
    if os.name != "nt":
        os.chmod(STATE, 0o700)
        return
    identity = subprocess.run(
        ["whoami.exe", "/user", "/fo", "csv", "/nh"],
        capture_output=True, text=True, check=True, **_no_window(),
    )
    match = re.search(r"S-1-\d+(?:-\d+)+", identity.stdout)
    if not match:
        raise ValueError("Cannot identify the Windows user for private WhatsApp session storage.")
    subprocess.run(
        ["icacls.exe", str(STATE), "/inheritance:r", "/grant:r",
         f"*{match.group()}:(OI)(CI)F", "*S-1-5-18:(OI)(CI)F"],
        capture_output=True, check=True, **_no_window(),
    )


def _find_node():
    return shutil.which("node.exe" if os.name == "nt" else "node")


def node_executable(command):
    config_path = STATE / "config.json"
    executable = None
    if command == "run" and config_path.is_file():
        configuration = json.loads(config_path.read_text(encoding="utf-8"))
        executable = configuration.get("node_executable")
    if not executable or not Path(executable).is_file():
        # Missing, or saved on another machine/OS (e.g. a Windows config in a container).
        executable = _find_node()
    if not executable or not Path(executable).is_file():
        raise ValueError(
            "Node.js is missing or its saved path changed. Install Node 22.12+ and select the group again.")
    return executable


def launch(command, group_id=None):
    secure_state()
    node = node_executable(command)
    args = [node, str(ROOT / "app" / "whatsapp_group" / "whatsapp_listener.cjs"), command]
    if group_id:
        args.append(group_id)
    environment = dict(os.environ, PYTHONIOENCODING="utf-8", SONG_PYTHON=sys.executable)
    if command == "status":
        result = subprocess.run(
            args, cwd=ROOT, env=environment, **_no_window(),
            capture_output=True, text=True, encoding="utf-8",
        )
        if sys.stdout is not None:
            print(result.stdout, end="", flush=True)
        if sys.stderr is not None:
            print(result.stderr, end="", file=sys.stderr, flush=True)
        return result.returncode
    with worker_lock(STATE):
        # Keep the Windows Job Object handle referenced for the process lifetime;
        # dropping it would release child-process containment.
        _job_handle = contain_child_processes()
        if command != "run":
            with subprocess.Popen(
                args, cwd=ROOT, env=environment, **_no_window(),
                stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, encoding="utf-8",
            ) as process:
                for line in process.stdout:
                    print(line, end="", flush=True)
                return process.wait()
        logger = logging.getLogger("whatsapp_listener")
        logger.setLevel(logging.INFO)
        handler = RotatingFileHandler(STATE / "listener.log", maxBytes=1_000_000, backupCount=3, encoding="utf-8")
        handler.setFormatter(logging.Formatter("%(asctime)s %(message)s"))
        logger.addHandler(handler)
        try:
            logger.info("WhatsApp listener process starting")
            process = subprocess.Popen(
                args, cwd=ROOT, env=environment, stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT, text=True, encoding="utf-8", errors="replace",
                **_no_window(),
            )
            for line in process.stdout:
                logger.info("%s", line.rstrip())
            process.stdout.close()
            code = process.wait()
            logger.info("WhatsApp listener exited with code %s", code)
            return code
        finally:
            logger.removeHandler(handler)
            handler.close()
        # _job_handle stays open until process exit; Windows also terminates the
        # Node and browser children when Task Scheduler forcibly stops this task.


def _write_private_json(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding="utf-8")
    if os.name != "nt":
        os.chmod(temporary, 0o600)
    os.replace(temporary, path)


def request_backfill(reason):
    """Ask the running listener to look back through the selected group."""
    secure_state()
    from datetime import UTC, datetime

    _write_private_json(STATE / "backfill-request.json",
                        {"requested_at": datetime.now(UTC).isoformat(timespec="seconds"), "reason": reason})


def manage_keywords(action, words):
    from app.presentation_creation import pipeline

    current = list(pipeline.configured_keywords())
    if action is None:
        print(json.dumps({"keywords": current, "file": str(pipeline.keywords_file())}, indent=2))
        return 0
    words = [" ".join(word.split()) for word in words if word.strip()]
    if action not in ("add", "remove") or not words:
        raise ValueError("Use: keywords, keywords add WORD..., or keywords remove WORD...")
    folded = [word.casefold() for word in current]
    if action == "add":
        added = [word for word in words if word.casefold() not in folded]
        updated = current + added
    else:
        drop = {word.casefold() for word in words}
        updated = [word for word in current if word.casefold() not in drop]
        if not updated:
            raise ValueError("At least one trigger word must remain.")
        added = []
    _write_private_json(pipeline.keywords_file(), {"keywords": updated})
    result = {"keywords": updated}
    if added:
        request_backfill("keyword added: " + ", ".join(added))
        result["backfill"] = ("requested: the running listener will look back through the group within "
                              "about 15 seconds; see backfill-result.json or status")
    print(json.dumps(result, indent=2))
    return 0


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("command", choices=("pair", "groups", "select", "run", "status", "keywords", "backfill"))
    parser.add_argument("arguments", nargs="*")
    args = parser.parse_args()
    if args.command == "keywords":
        try:
            return manage_keywords(args.arguments[0] if args.arguments else None, args.arguments[1:])
        except (OSError, ValueError) as error:
            print(f"Error: {error}", file=sys.stderr)
            return 1
    if args.command == "backfill":
        request_backfill("manual backfill")
        print(json.dumps({"backfill": "requested"}))
        return 0
    group_id = args.arguments[0] if args.arguments else None
    if (args.command == "select") != bool(group_id) or len(args.arguments) > 1:
        parser.error("Supply an exact GROUP_ID only with select.")
    try:
        return launch(args.command, group_id)
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        if sys.stderr is not None:
            print(f"Error: {error}", file=sys.stderr)
        if args.command == "run" and STATE.is_dir():
            with (STATE / "listener.log").open("a", encoding="utf-8") as handle:
                handle.write(f"Launcher failed: {error}\n")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
