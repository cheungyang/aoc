"""Whether this host may tick, and the switches that stop it.

coding.db, the tick lock included, lives in each host's own `sessions/`, so
only one host may tick: two would each take their own lock and act on the same
PRs. *Which* host runs the scheduled tick is decided elsewhere: the tick is a
`script-executor` schedule, and the schedule runner only runs an agent's
schedules on the host that owns it (`core/channel/discord/ownership.py`,
switched with `!claim script-executor` / `!release`). Two switches stop a
host's ticks on top of that:

- The pause file (`sessions/coding_tick.paused`) is the operational one that
  `coding_admin.py pause` sets and `resume` clears. `sessions/` is gitignored,
  so pausing one host never pauses the other. It also stops manual
  `coding_tick.py` runs, which ownership does not gate.
- `CODING_TICK_ENABLED` (environment) is the hard, per-deployment setting. Set it
  to `0` on a host that must never tick.

The tick lock's owner carries the host name (`nas:12345`), so `coding_admin.py
status` says *where* the tick holding it runs.
"""
import os
import socket
import time
from typing import Tuple

TICK_ENABLED_ENV = "CODING_TICK_ENABLED"
HOST_NAME_ENV = "CODING_HOST_NAME"
PAUSE_FILE_ENV = "CODING_TICK_PAUSE_FILE"

_FALSY = ("0", "false", "no", "off")


def host_name() -> str:
    """This host's name as it appears in the tick lock's owner. `CODING_HOST_NAME` overrides it.

    The override exists because a container's hostname is its random id, which
    says nothing to a human reading `status`.
    """
    configured = (os.environ.get(HOST_NAME_ENV) or "").strip()
    name = configured or socket.gethostname().split(".")[0] or "host"
    # `:` separates the host from the process id in a lock owner.
    return name.replace(":", "_")


def pause_file_path() -> str:
    configured = (os.environ.get(PAUSE_FILE_ENV) or "").strip()
    if configured:
        return os.path.abspath(os.path.expanduser(configured))
    from graphs.coding.utils.repo import project_root
    return os.path.join(project_root(), "sessions", "coding_tick.paused")


def tick_enabled() -> Tuple[bool, str]:
    """(enabled, reason). The reason is empty when enabled."""
    if (os.environ.get(TICK_ENABLED_ENV) or "").strip().lower() in _FALSY:
        return False, f"{TICK_ENABLED_ENV} is off on this host."
    path = pause_file_path()
    if os.path.exists(path):
        try:
            with open(path, "r", encoding="utf-8") as f:
                note = f.read().strip()
        except OSError:
            note = ""
        return False, f"Ticking is paused on this host ({note or path})."
    return True, ""


def pause(reason: str) -> str:
    """Stops this host from starting new ticks. Idempotent. Returns the file path."""
    path = pause_file_path()
    os.makedirs(os.path.dirname(path), exist_ok=True)
    stamp = time.strftime("%Y-%m-%d %H:%M:%S")
    with open(path, "w", encoding="utf-8") as f:
        f.write(f"{reason} — {stamp} on {host_name()}\n")
    return path


def unpause() -> bool:
    """Lets this host tick again. Returns whether it was paused."""
    path = pause_file_path()
    if os.path.exists(path):
        os.remove(path)
        return True
    return False
