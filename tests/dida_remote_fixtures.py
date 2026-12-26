"""The hub's recorded answers, read from dida-remote's tests/fixtures/dida.

One source: dida-remote records them from its own build, and DIDA's tests read
them from there instead of keeping a copy that would drift from the hub. The
runner (tests/run.sh) extracts them from dida-remote's pushed main and names the
folder in DIDA_REMOTE_FIXTURES. Without it the test fails; it never skips.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

ENV = "DIDA_REMOTE_FIXTURES"


def folder() -> Path:
    raw = os.environ.get(ENV, "").strip()
    if not raw:
        raise RuntimeError(
            f"{ENV} is not set: tests/run.sh extracts dida-remote's tests/fixtures/dida and names it"
        )
    path = Path(raw)
    if not (path / "status.json").is_file():
        raise RuntimeError(f"{ENV}={raw} holds no dida-remote fixtures (no status.json)")
    return path


def load(name: str) -> Any:
    return json.loads((folder() / name).read_text(encoding="utf-8"))


def frames(name: str) -> list[dict[str, Any]]:
    """One WebSocket frame per line of an .ndjson recording."""
    lines = (folder() / name).read_text(encoding="utf-8").splitlines()
    return [json.loads(line) for line in lines if line.strip()]
