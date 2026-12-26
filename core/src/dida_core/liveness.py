"""A core service's liveness, answered over the bus.

A service's own health marker lives in its container's /tmp, where the compose
healthcheck reads it — and where nothing else can. Docker marks the container
`unhealthy` and leaves it at that: `restart: unless-stopped` revives only one that
exited. So the api asks each core service on `dida.alive.<service>`, and the
service answers with the age of that same marker. An answer proves the process,
its event loop and its bus connection; the age proves its main loop still goes
round (or, for the engine, that it still judges itself healthy). No answer and a
stale marker are the same verdict: the service is down.
"""

from __future__ import annotations

import json
import logging
import os
import time
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from home_core.health import HealthMarker

    from dida_core.bus import Bus

log = logging.getLogger("dida.liveness")

#: The core services that answer. The alert evaluator asks exactly these.
LIVENESS_SERVICES: tuple[str, ...] = ("engine", "automation", "journal")

#: The compose healthcheck's own bound on the marker's age.
STALE_AFTER_S = 30.0


#: Its own namespace, never `dida.<service>.…`: `dida.journal.>` is a JetStream
#: stream, which would answer the request with a PubAck and store it.
LIVENESS_PREFIX = "dida.alive"


def liveness_subject(service: str) -> str:
    return f"{LIVENESS_PREFIX}.{service}"


def marker_age(marker: HealthMarker) -> float | None:
    """Seconds since the marker was last touched, or None when it never was."""
    try:
        return max(0.0, time.time() - os.stat(marker.path).st_mtime)
    except OSError:
        return None


async def serve_liveness(bus: Bus, service: str, marker: HealthMarker) -> None:
    """Answer `dida.alive.<service>` with {service, pid, loop_age_s}."""

    async def _answer(msg) -> None:
        age = marker_age(marker)
        body = {
            "service": service,
            "pid": os.getpid(),
            "loop_age_s": round(age, 1) if age is not None else None,
        }
        try:
            await msg.respond(json.dumps(body).encode())
        except Exception:
            log.warning("liveness reply failed (%s)", service, exc_info=True)

    await bus.nc.subscribe(liveness_subject(service), cb=_answer)
