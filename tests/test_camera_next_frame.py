"""A wall tile follows the detector's own frame rate without making the source
encode the same frame twice.

BABA's detector still names each frame (`X-Frame-Seq`) and its age
(`X-Frame-Age-Ms`), and holds a request that names the frame the tile already
has until a newer one exists, or answers 204. The proxy passes both ways
through, and only to the source that has a frame clock: go2rtc and Frigate
would take `after` as noise, so they are asked exactly as before.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import TYPE_CHECKING, Any, cast

import pytest
from dida_api import camera as mod

if TYPE_CHECKING:
    from dida_api.auth import AuthUser
    from starlette.requests import Request

STILL = "http://baba.local:8000/cameras/c1/live.jpg?boxes=false"
SNAP = "http://baba.local:1984/api/frame.jpeg?src=west"
BABA = {"stream": "west", "still": STILL, "snapshot": SNAP, "auth": "baba"}
FRIGATE = {"stream": "court", "snapshot": "http://nvr.local/api/court/latest.jpg?h=360"}


class _Upstream:
    def __init__(self, status: int, headers: dict[str, str], body: bytes = b"") -> None:
        self.status, self.headers, self.body = status, headers, body
        self.asked: list[tuple[str, float]] = []

    async def __call__(self, desc, url, pool, *, timeout_s: float = 8.0):
        self.asked.append((url, timeout_s))
        return SimpleNamespace(
            status_code=self.status,
            content=self.body,
            headers={"content-type": "image/jpeg", **self.headers},
        )


@pytest.fixture
def camera(monkeypatch):
    def use(desc: dict[str, Any], upstream: _Upstream) -> None:
        async def _guard(request, entity_id, user):
            return None

        async def _descriptor(request, entity_id):
            return desc

        monkeypatch.setattr(mod, "_guard", _guard)
        monkeypatch.setattr(mod, "_camera_descriptor", _descriptor)
        monkeypatch.setattr(mod, "_fetch_upstream", upstream)

    return use


REQ = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(pool=None)))


async def _snap(eid: str, **kw):
    kw.setdefault("w", 640)
    kw.setdefault("after", None)
    kw.setdefault("wait", 0.0)
    return await mod.camera_snapshot(eid, cast("Request", REQ), cast("AuthUser", object()), **kw)


async def test_the_frame_the_tile_holds_is_named_to_the_detector(camera):
    up = _Upstream(200, {"x-frame-seq": "42", "x-frame-age-ms": "1100"}, b"\xff\xd8f")
    camera(BABA, up)
    r = await _snap("baba:west", after=41, wait=4.0)
    url, timeout = up.asked[0]
    assert url == f"{STILL}&after=41&wait=4"
    assert timeout > 4.0, "the proxy must outwait the source's own hold"
    assert r.status_code == 200 and r.body == b"\xff\xd8f"
    assert r.headers["x-frame-seq"] == "42"
    assert r.headers["x-frame-age-ms"] == "1100"
    assert r.headers["cache-control"] == "no-store"


async def test_no_newer_frame_is_a_204_with_the_held_frames_age(camera):
    camera(BABA, _Upstream(204, {"x-frame-seq": "41", "x-frame-age-ms": "6200"}))
    r = await _snap("baba:west", after=41, wait=4.0)
    assert r.status_code == 204
    assert r.body == b""
    assert r.headers["x-frame-seq"] == "41"
    assert r.headers["x-frame-age-ms"] == "6200"


async def test_the_first_frame_carries_its_sequence_without_waiting(camera):
    up = _Upstream(200, {"x-frame-seq": "7", "x-frame-age-ms": "900"}, b"\xff\xd8f")
    camera(BABA, up)
    r = await _snap("baba:west")
    assert up.asked[0][0] == STILL
    assert r.headers["x-frame-seq"] == "7"


async def test_a_source_without_a_frame_clock_is_asked_as_before(camera):
    up = _Upstream(200, {}, b"\xff\xd8f")
    camera(FRIGATE, up)
    r = await _snap("frigate:court", after=41, wait=4.0)
    assert up.asked == [(FRIGATE["snapshot"], 8.0)]
    assert r.status_code == 200
    assert "x-frame-seq" not in r.headers


async def test_a_width_beyond_the_detector_still_goes_to_the_full_frame_unclocked(camera):
    up = _Upstream(200, {}, b"\xff\xd8f")
    camera(BABA, up)
    await _snap("baba:west", w=1280, after=41, wait=4.0)
    url, timeout = up.asked[0]
    assert url == f"{SNAP}&width=1280"
    assert timeout == 8.0


async def test_an_upstream_error_is_no_frame(camera):
    camera(BABA, _Upstream(503, {}))
    with pytest.raises(mod.HTTPException) as e:
        await _snap("baba:west", after=41, wait=4.0)
    assert e.value.status_code == 404
