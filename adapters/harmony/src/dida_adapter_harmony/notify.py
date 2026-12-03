"""Pictures for a notification on a touchscreen remote (API.md 7.7).

The hub takes an icon of at most 8 KB drawn at 40x40 and a camera frame of at
most 36 KB fitted to the 240x320 screen; anything larger is refused whole. A
camera's frame is a few hundred kB, so it is scaled and re-encoded here."""

from __future__ import annotations

import io
from pathlib import Path

from PIL import Image

from dida_adapter_harmony.mapping import (
    NOTIFY_FRAME_MAX,
    NOTIFY_FRAME_SIZE,
    NOTIFY_ICON_MAX,
    NOTIFY_ICON_SIZE,
)

# ui/static/icon-192.png, copied in by the Dockerfile (brand/README.md derives it).
ICON_PATH = Path(__file__).with_name("icon.png")

_QUALITIES = (80, 70, 60, 50, 40, 30)


def frame_jpeg(data: bytes) -> bytes:
    """A JPEG of `data` fitted inside the remote's screen and small enough for
    the hub. Raises ValueError when no quality gets it under the limit."""
    with Image.open(io.BytesIO(data)) as src:
        img = src.convert("RGB")
    img.thumbnail(NOTIFY_FRAME_SIZE, Image.Resampling.LANCZOS)
    for q in _QUALITIES:
        out = io.BytesIO()
        img.save(out, "JPEG", quality=q, optimize=True)
        if out.tell() <= NOTIFY_FRAME_MAX:
            return out.getvalue()
    raise ValueError(f"frame stays above {NOTIFY_FRAME_MAX} bytes at quality {_QUALITIES[-1]}")


def icon_png(path: Path = ICON_PATH) -> bytes:
    """The DIDA tile at the remote's icon size."""
    with Image.open(path) as src:
        img = src.convert("RGBA")
    img = img.resize((NOTIFY_ICON_SIZE, NOTIFY_ICON_SIZE), Image.Resampling.LANCZOS)
    out = io.BytesIO()
    img.save(out, "PNG", optimize=True)
    if out.tell() > NOTIFY_ICON_MAX:
        raise ValueError(f"icon is {out.tell()} bytes, the hub takes {NOTIFY_ICON_MAX}")
    return out.getvalue()
