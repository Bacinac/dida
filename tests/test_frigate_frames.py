"""Frigate's no-frames card is never shown as a camera's picture.

A camera whose Frigate pipeline has stopped still answers `latest.jpg` with HTTP
200: a black card with a warning icon and "No frames have been received, check
error logs". The fixtures are that card as Frigate 0.15.2 itself serves it (its
OpenCV resize and JPEG quality 70) at the frame check's height (36) and a tile's
(360). A real frame, a black night frame or sensor noise must not pass for it.
"""

from __future__ import annotations

import io
import random
from pathlib import Path
from types import SimpleNamespace
from typing import TYPE_CHECKING, cast

import pytest
from dida_api import camera as mod
from dida_api.errors import Refusal
from dida_core.frigate_frames import is_no_frames_card
from PIL import Image, ImageDraw

if TYPE_CHECKING:
    from dida_api.auth import AuthUser
    from starlette.requests import Request

FIX = Path(__file__).parent / "fixtures"
CARD_36 = (FIX / "frigate_no_frames_h36.jpg").read_bytes()
CARD_360 = (FIX / "frigate_no_frames_h360.jpg").read_bytes()


def _jpeg(im: Image.Image) -> bytes:
    buf = io.BytesIO()
    im.save(buf, "JPEG", quality=70)
    return buf.getvalue()


def _noise(w: int, h: int, top: int) -> bytes:
    rnd = random.Random(7)
    return _jpeg(Image.frombytes("L", (w, h), bytes(rnd.randint(0, top) for _ in range(w * h))))


def _scene() -> bytes:
    im = Image.new("RGB", (640, 360), (70, 90, 110))
    d = ImageDraw.Draw(im)
    d.rectangle((0, 220, 640, 360), fill=(40, 60, 30))
    d.ellipse((260, 60, 380, 180), outline=(250, 250, 250), width=12)
    d.text((120, 290), "No frames have been received, check error logs", fill=(255, 255, 255))
    return _jpeg(im)


@pytest.mark.parametrize("card", [CARD_36, CARD_360], ids=["h36", "h360"])
def test_the_card_frigate_serves_is_recognised(card):
    assert len(card) > 0
    assert is_no_frames_card(card)


@pytest.mark.parametrize(
    ("frame", "what"),
    [
        (_jpeg(Image.new("L", (640, 360), 0)), "a black night frame"),
        (_noise(640, 360, 14), "a dark, noisy night frame"),
        (_noise(640, 360, 255), "bright noise"),
        (_scene(), "a scene with a white ring and white text"),
        (b"\xff\xd8 not a jpeg", "bytes that are no image"),
    ],
)
def test_a_real_frame_is_not_the_card(frame, what):
    assert not is_no_frames_card(frame), what


def test_the_card_stretched_to_another_shape_is_a_real_frame():
    card = Image.open(io.BytesIO(CARD_360))
    assert is_no_frames_card(_jpeg(card))
    assert not is_no_frames_card(_jpeg(card.resize((480, 360))))


FRIGATE = {
    "stream": "terrace",
    "snapshot": "http://nvr.local/api/terrace/latest.jpg?height=480",
    "auth": "frigate",
}
REQ = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(pool=None)))


@pytest.fixture
def frigate_serves(monkeypatch):
    def use(body: bytes) -> None:
        async def _guard(request, entity_id, user):
            return None

        async def _descriptor(request, entity_id):
            return FRIGATE

        async def _fetch(desc, url, pool, *, timeout_s: float = 8.0):
            return SimpleNamespace(
                status_code=200, content=body, headers={"content-type": "image/jpeg"}
            )

        monkeypatch.setattr(mod, "_guard", _guard)
        monkeypatch.setattr(mod, "_camera_descriptor", _descriptor)
        monkeypatch.setattr(mod, "_fetch_upstream", _fetch)

    return use


async def test_the_tile_is_refused_the_card(frigate_serves):
    frigate_serves(CARD_360)
    with pytest.raises(Refusal) as err:
        await mod.camera_snapshot(
            "frigate:north:terrace",
            cast("Request", REQ),
            cast("AuthUser", object()),
            w=640,
            after=None,
            wait=0.0,
        )
    assert err.value.status_code == 503
    assert err.value.code == "camera.no_picture"


async def test_the_tile_gets_a_real_frame(frigate_serves):
    frame = _scene()
    frigate_serves(frame)
    r = await mod.camera_snapshot(
        "frigate:north:terrace",
        cast("Request", REQ),
        cast("AuthUser", object()),
        w=640,
        after=None,
        wait=0.0,
    )
    assert r.status_code == 200
    assert r.body == frame and len(frame) > 0
