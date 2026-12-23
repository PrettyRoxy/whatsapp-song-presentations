"""Docker HEALTHCHECK for the song container (stdlib only).

Healthy when both supervised processes are running and the WhatsApp listener
reports state "ready" in a status file written since this container started.
Docker's start period covers the time it takes to connect. Exits 0 when
healthy, 1 otherwise, printing one reason line either way.
"""

from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path

PROCESSES = {
    "worker": "app.background_processing.unattended run",
    "listener": "app.whatsapp_group.whatsapp_runner run",
}


def health_file(env: dict[str, str]) -> Path:
    runtime = env.get("SONG_RUNTIME_DIR") or os.path.join(env.get("SONG_DATA_DIR", "/data"), "runtime")
    return Path(runtime) / "whatsapp" / "health.json"


def running_cmdlines(proc: Path) -> list[str]:
    lines = []
    for entry in proc.iterdir():
        if not entry.name.isdigit():
            continue
        try:
            raw = (entry / "cmdline").read_bytes()
        except OSError:
            continue
        lines.append(raw.replace(b"\0", b" ").decode("utf-8", "replace").strip())
    return lines


def container_uptime(proc: Path) -> float:
    """Seconds since PID 1 (tini) started, i.e. since the container started."""
    try:
        system_uptime = float((proc / "uptime").read_text().split()[0])
        stat = (proc / "1" / "stat").read_text()
        # Field 22 (starttime, clock ticks); split after the ")" that ends comm.
        start_ticks = int(stat.rsplit(")", 1)[1].split()[19])
        return system_uptime - start_ticks / os.sysconf("SC_CLK_TCK")
    except (OSError, ValueError, IndexError):
        return float("inf")  # unknown: do not treat the status file as stale


def check(proc: Path, health: Path) -> tuple[bool, str]:
    cmdlines = running_cmdlines(proc)
    for name, needle in PROCESSES.items():
        if not any(needle in line for line in cmdlines):
            return False, f"{name} process not running ({needle})"

    # No grace logic here: Docker's --start-period already ignores failures while
    # the container starts, but takes the first success as final.
    try:
        written = health.stat().st_mtime
        data = json.loads(health.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return False, f"{health} not written yet"
    except (OSError, ValueError) as error:
        return False, f"{health} unreadable: {error}"
    # health.json lives on the persistent volume: ignore one left by a previous container.
    if time.time() - written > container_uptime(proc):
        return False, "WhatsApp status is from a previous run; listener has not reported yet"

    state = data.get("state") if isinstance(data, dict) else None
    if state != "ready":
        detail = data.get("detail", "") if isinstance(data, dict) else ""
        return False, f"WhatsApp state {state!r}: {detail}".rstrip(": ")
    return True, f"ok: worker and listener running, WhatsApp ready since {data.get('updated_at', '?')}"


def main() -> int:
    healthy, reason = check(Path("/proc"), health_file(dict(os.environ)))
    print(reason)
    return 0 if healthy else 1


if __name__ == "__main__":
    sys.exit(main())
