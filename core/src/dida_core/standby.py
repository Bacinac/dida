"""Standby: this installation is the copy that took over while its machine is down.

The mark is a file in `/run/dida`, written by `deploy/standby-start.sh` when the
hypervisor starts the copy. `/run` is a tmpfs of the guest and never part of the
replicated disk, so the mark cannot travel back: once the installation boots on
its own machine again it is in full mode with nothing to undo.

Only the api reads the files (it mounts the directory). It tells the adapters
over the bus — the broker op `standby` at their start and `dida.standby` while
the mode lasts — so an adapter learns the mode the way it learns everything else.

Until the copy has heard its own Zigbee and Matter, the machine it replaces may
still be running behind a cut network, so no command leaves: `settled` is the
second file, written by the api once both have reported.
"""

from __future__ import annotations

import os
from pathlib import Path

#: The api tells the mode here every few seconds while it lasts: `{active, settled}`.
STATE_SUBJECT = "dida.standby"
#: The status an adapter reports while its backend stayed on the machine that fell.
UNAVAILABLE = "unavailable"
UNAVAILABLE_DETAIL = "standby"

_MARK = "standby"
_SETTLED = "settled"
_NOTIFIED = "notified"


def directory() -> Path:
    return Path(os.environ.get("DIDA_STANDBY_DIR", "/run/dida"))


def _dir() -> Path:
    """A missing directory is a deployment error, never "full mode": the copy
    would run as if it were the house's only one."""
    d = directory()
    if not d.is_dir():
        raise RuntimeError(f"standby directory {d} is not mounted — the mode cannot be read")
    return d


def active() -> bool:
    return (_dir() / _MARK).exists()


def settled() -> bool:
    return (_dir() / _SETTLED).exists()


def mark_settled() -> None:
    (_dir() / _SETTLED).touch()


def notified() -> bool:
    return (_dir() / _NOTIFIED).exists()


def mark_notified() -> None:
    (_dir() / _NOTIFIED).touch()


def holds_commands(mode: dict) -> bool:
    """Whether an adapter that was told `mode` must refuse a command."""
    return bool(mode.get("active")) and not mode.get("settled")
