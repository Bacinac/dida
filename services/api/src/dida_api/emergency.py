"""Whether this api runs on an emergency install holding the house (deploy/emergency/).

The answer comes from the environment and not from the database, because the
database here is the house's copy, overwritten every few minutes while the install
stands by, and cannot tell the two installs apart. An emergency install runs its
api only while it holds the house, so being one is holding it.
"""

from __future__ import annotations

import json
import os
import time
from typing import Any

#: Written by deploy/emergency/watch.sh every few seconds while it holds the house.
VERDICT = "/backups/emergency-takeover.json"
#: The watcher rewrites the verdict every round (5 s); one this old means the
#: watcher stopped, and with it everything that starts the stack again.
VERDICT_STALE_S = 60
WATCH = "emergency-watch"


def holding() -> bool:
    return os.environ.get("DIDA_EMERGENCY") == "1"


def takeover() -> dict[str, Any] | None:
    """How whole the takeover stands, for /healthz: None on any install that is not
    an emergency install holding the house. The house's other installation reads it
    through the house's public address, so a takeover that stands half done is
    reported by a stack that is not this one."""
    if not holding():
        return None
    try:
        with open(VERDICT, encoding="utf-8") as fh:
            verdict = json.load(fh)
        fresh = time.time() - float(verdict["at"]) <= VERDICT_STALE_S
        down = [str(s) for s in verdict["down"]]
        whole = verdict["whole"] is True
    except OSError, ValueError, KeyError, TypeError:
        return {"whole": False, "down": [WATCH]}
    if not fresh:
        return {"whole": False, "down": [*down, WATCH]}
    return {"whole": whole and not down, "down": down}
