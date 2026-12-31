"""Docker HEALTHCHECK for the song container (stdlib only).

Healthy when both supervised processes are running and the WhatsApp listener,
which checks its connection every minute, has just reported state "ready".
With SONG_HEARTBEAT_URL set (a Healthchecks.io ping URL), each healthy run pings
it, so the owner is emailed when the pings stop: WhatsApp lost or server down.
Docker's start period covers the time it takes to connect. Exits 0 when
healthy, 1 otherwise, printing one reason line either way.
"""

from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path
from urllib.request import Request, urlopen

STALE_SECONDS = 300  # The listener reports every minute; silence means it is frozen.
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

    if time.time() - written > STALE_SECONDS:
        return False, "WhatsApp listener has stopped reporting its connection"

    state = data.get("state") if isinstance(data, dict) else None
    if state != "ready":
        detail = data.get("detail", "") if isinstance(data, dict) else ""
        return False, f"WhatsApp state {state!r}: {detail}".rstrip(": ")
    return True, f"ok: worker and listener running, WhatsApp connected at {data.get('updated_at', '?')}"


def heartbeat(url: str, healthy: bool, reason: str) -> None:
    """Ping when healthy; otherwise only log why, and let the missing pings raise the alarm."""
    if not url.startswith("https://"):
        return
    try:
        address = url.rstrip("/") + ("" if healthy else "/log")
        urlopen(Request(address, data=reason.encode("utf-8"), method="POST"), timeout=5).close()
    except (OSError, ValueError):
        pass  # The owner's alert must never make the container itself look unhealthy.


def main() -> int:
    healthy, reason = check(Path("/proc"), health_file(dict(os.environ)))
    print(reason)
    heartbeat(os.environ.get("SONG_HEARTBEAT_URL", "").strip(), healthy, reason)
    return 0 if healthy else 1


if __name__ == "__main__":
    sys.exit(main())
