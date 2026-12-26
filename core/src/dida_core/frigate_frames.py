"""Frigate's "No frames have been received, check error logs" card, told apart
from a real frame.

When a camera's pipeline stops delivering frames, Frigate's `latest.jpg` still
answers HTTP 200 with a fixed card (`frigate/images/camera-error.jpg`, black
with a warning icon and that sentence) scaled to the requested height. Nothing
in the response says so; only the pixels do. Comparing bytes would break on any
Frigate whose OpenCV encodes differently, so the frame is reduced to a 32x18
grey thumbnail and compared to the card's: Pearson correlation for the shape
(icon and text where the card has them; a black or noisy night frame has none,
so it correlates near 0) and the mean difference for the level.

Measured on Frigate 0.15.2: the card at heights 18-1080 and JPEG
quality 70/90 correlates 0.94-1.00 with a mean difference of at most 2.7; real
frames of the same camera at every hour of the day and night correlate at most
0.44 with a mean difference of at least 38.
"""

from __future__ import annotations

import io

from PIL import Image

_W, _H = 32, 18
_CARD = bytes.fromhex(
    "0200000000000000000000000000000000000000000000000000000000000000"
    "0200000000000000000000000000000000000000000000000000000000000000"
    "0200000000000000000000000000000000000000000000000000000000000000"
    "02000000000000000000000000003684824a0000000000000000000000000000"
    "0200000000000000000000000008781637652700000000000000000000000000"
    "02000000000000000000000000284c16361b5700000000000000000000000000"
    "02000000000000000000000000057f1023751f00000000000000000000000000"
    "0200000000000000000000000000238281330000000000000000000000000000"
    "0200000000000000000000000000000000000000000000000000000000000000"
    "0200000000000000000000000000000000000000000000000000000000000000"
    "0200000000000000000000000000000000000000000000000000000000000000"
    "0200000000000000000000000000000000000000000000000000000000000000"
    "0200000000000000000000000000000000000000000000000000000000000000"
    "02000000170b13120b0f0d071411080e0f0b0e031413050f1009101000000000"
    "020000001c0e112417141d0e2021081e191a1d081a1c0f141908182b00000000"
    "0200000000000000000000000000000000000000000000000000000000000000"
    "0200000000000000000000000000000000000000000000000000000000000000"
    "0200000000000000000000000000000000000000000000000000000000000000"
)
_MIN_CORR = 0.8
_MAX_DIFF = 10.0


def _thumb(jpeg: bytes) -> bytes | None:
    try:
        im = Image.open(io.BytesIO(jpeg))
        w, h = im.size
        # The card is 16:9 at any requested height; a frame of another shape is real.
        if abs(w * _H - h * _W) > max(w, h) * 0.02 * _H:
            return None
        im.draft("L", (_W * 2, _H * 2))
        return im.convert("L").resize((_W, _H), Image.Resampling.BOX).tobytes()
    except OSError:
        return None


def is_no_frames_card(jpeg: bytes) -> bool:
    """True when `jpeg` is Frigate's no-frames card rather than a camera's frame."""
    cells = _thumb(jpeg)
    if cells is None:
        return False
    n = len(cells)
    diff = sum(abs(a - b) for a, b in zip(cells, _CARD, strict=True)) / n
    if diff > _MAX_DIFF:
        return False
    ma, mb = sum(cells) / n, sum(_CARD) / n
    va = sum((a - ma) ** 2 for a in cells)
    vb = sum((b - mb) ** 2 for b in _CARD)
    if va == 0:
        return False
    cov = sum((a - ma) * (b - mb) for a, b in zip(cells, _CARD, strict=True))
    return bool(cov / (va * vb) ** 0.5 >= _MIN_CORR)
