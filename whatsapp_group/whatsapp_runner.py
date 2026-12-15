"""Manage the local WhatsApp linked-device listener (no sending functionality).

Pair interactively: .venv/Scripts/python.exe -m whatsapp_group.whatsapp_runner pair
List linked groups: .venv/Scripts/python.exe -m whatsapp_group.whatsapp_runner groups
Select an exact group ID: .venv/Scripts/python.exe -m whatsapp_group.whatsapp_runner select GROUP_ID
Inspect connection: .venv/Scripts/python.exe -m whatsapp_group.whatsapp_runner status
Install background intake after pairing and selection (commands run from project root):
    powershell.exe -NoProfile -ExecutionPolicy Bypass -File background_processing/windows_runner.ps1 \
-Component WhatsApp -Action Install

Follow the live pairing browser's instructions. Choose Continue to WhatsApp Web
if prompted. The current page may ask for the phone camera, opening WhatsApp,
then a second scan; older screens use Linked devices > Link a device. A refreshed
image is also saved at runtime/whatsapp/pairing-qr.png and deleted after linking.
Never share it or the auth folder. This is an unofficial client and may lead to
account restrictions. Filtering one group does not scope account access.
Qualifying text from all members, including this phone's own posts, is processed.
Messages before group activation are excluded; no history enumeration is done.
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
On Linux (e.g. a container) use python -m whatsapp_group.whatsapp_runner with the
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

from background_processing.unattended import DEFAULT_STATE, _no_window, contain_child_processes, worker_lock

ROOT = Path(__file__).resolve().parents[1]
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
    args = [node, str(ROOT / "whatsapp_group" / "whatsapp_listener.cjs"), command]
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


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("command", choices=("pair", "groups", "select", "run", "status"))
    parser.add_argument("group_id", nargs="?")
    args = parser.parse_args()
    if (args.command == "select") != bool(args.group_id):
        parser.error("Supply an exact GROUP_ID only with select.")
    try:
        return launch(args.command, args.group_id)
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        if sys.stderr is not None:
            print(f"Error: {error}", file=sys.stderr)
        if args.command == "run" and STATE.is_dir():
            with (STATE / "listener.log").open("a", encoding="utf-8") as handle:
                handle.write(f"Launcher failed: {error}\n")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
