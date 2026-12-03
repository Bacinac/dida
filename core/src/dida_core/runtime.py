"""Shared service entrypoint: uvloop + graceful shutdown in one place.

Replaces the per-service `uvloop.install(); asyncio.run(main())` boilerplate.
`uvloop.run()` avoids Python 3.14's deprecated event-loop-policy API.
"""

from __future__ import annotations

from collections.abc import Coroutine
from typing import Any

import uvloop


def run_service(main: Coroutine[Any, Any, Any]) -> None:
    """Run a DIDA service coroutine on uvloop until it returns."""
    uvloop.run(main)
