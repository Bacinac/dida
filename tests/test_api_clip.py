"""The corner's stream link: what a box in the house is handed instead of a credential.

The Shield plays a camera or an OPUS film from `/api/clip/<token>`, unauthenticated:
the signed token is the capability. So the boundary is the token and what the box
learns from it. Pinned here: the link carries no go2rtc or OPUS credential and no
upstream address; a forged, altered, expired, foreign or out-of-scope token is
refused before anything upstream is asked; the house token goes to OPUS and never
back down; only the androidtv adapter may mint a link; and a person may put in a
corner only a camera they may watch themselves.

Run inside the api image:
    docker run --rm -v /mnt/docker/dida:/w -w /w --entrypoint sh dida/api:latest \
      -c "PYTHONPATH=/w/core/src:/w/services/api/src python -m pytest tests/test_api_clip.py"
"""

from __future__ import annotations

import json
import time
import types
from typing import TYPE_CHECKING, Any, cast

import httpx
import jwt
import pytest
from dida_api import broker, camera, clip, commands, opus
from dida_api.auth import AuthUser
from dida_api.errors import Refusal
from starlette.responses import StreamingResponse

if TYPE_CHECKING:
    from starlette.requests import Request

SECRET = "clip-test-secret-0123456789abcdef0123456789abcdef"
GO2RTC = "http://198.51.100.11:11984"
OPUS = "http://198.51.100.20:8000"
HOUSE_TOKEN = "OPUS-HOUSE-TOKEN-zzz"
DESC = {
    "auth": "baba",
    "site": "Kuća",
    "stream": "gate",
    "snapshot": f"{GO2RTC}/api/frame.jpeg?src=gate",
    "mp4": f"{GO2RTC}/api/stream.mp4?src=gate",
}


class _Pool:
    """Answers only the camera descriptor; anything else is a query the test did not expect."""

    def __init__(self) -> None:
        self.asked: list[str] = []

    async def fetchval(self, sql, *args):
        self.asked.append(sql)
        return json.dumps(DESC) if args and args[0] == "baba:gate" else None


HOME = {
    "name": "Kuća",
    "nats_url": "nats://198.51.100.11:4222",
    "go2rtc": GO2RTC,
    "go2rtc_user": "baba",
    "go2rtc_password": "G2PW",
    "api_url": "http://198.51.100.11:8080",
    "peer_key": "PEER",
}


@pytest.fixture(autouse=True)
def _upstreams(monkeypatch):
    async def site_config(pool, adapter, *, refresh=False):
        return json.dumps([HOME]) if adapter == "baba" else None

    monkeypatch.setattr(camera, "_site_config", site_config)

    async def base(pool):
        return OPUS

    async def configured(pool):
        return True

    async def house_token(pool):
        return HOUSE_TOKEN

    monkeypatch.setattr(opus, "base", base)
    monkeypatch.setattr(opus, "configured", configured)
    monkeypatch.setattr(opus, "house_token", house_token)


def _token(path: str) -> str:
    assert path.startswith("/api/clip/"), path
    return path.removeprefix("/api/clip/")


def _request(method="GET", headers=None, pool=None):
    state = types.SimpleNamespace(secret_key=SECRET, pool=pool or _Pool())
    return types.SimpleNamespace(
        app=types.SimpleNamespace(state=state), method=method, headers=headers or {}
    )


# --- the link ---------------------------------------------------------------------


@pytest.mark.parametrize("source", ["baba:gate", "opus:movie:7", "opus:episode:12"])
async def test_a_link_names_its_source_and_nothing_upstream(source):
    path = await clip.mint(_Pool(), SECRET, source)
    assert clip.source_of(SECRET, _token(path)) == source
    claims = jwt.decode(_token(path), options={"verify_signature": False})
    assert set(claims) == {"aud", "src", "exp"}
    for leak in ("198.51.100", "11984", "go2rtc", "G2PW", "PEER", HOUSE_TOKEN, "stream.mp4"):
        assert leak not in path and leak not in json.dumps(claims)


async def test_a_camera_link_lives_minutes_and_a_films_an_evening():
    now = time.time()
    live = jwt.decode(
        _token(await clip.mint(_Pool(), SECRET, "baba:gate")), options={"verify_signature": False}
    )
    film = jwt.decode(
        _token(await clip.mint(_Pool(), SECRET, "opus:movie:7")),
        options={"verify_signature": False},
    )
    assert live["exp"] - now <= clip.LIVE_TTL_S + 1 and clip.LIVE_TTL_S <= 15 * 60
    assert film["exp"] - now <= clip.FILM_TTL_S + 1


@pytest.mark.parametrize(
    "source", ["harmony:hub", "baba:nowhere", "opus:movie:0", "opus:artist:3", "", "baba:gate/../x"]
)
async def test_no_link_for_what_is_neither_a_camera_with_a_stream_nor_a_film(source):
    with pytest.raises(clip.ClipRefused):
        await clip.mint(_Pool(), SECRET, source)


async def test_no_film_link_without_opus(monkeypatch):
    async def configured(pool):
        return False

    monkeypatch.setattr(opus, "configured", configured)
    with pytest.raises(clip.ClipRefused, match="OPUS"):
        await clip.mint(_Pool(), SECRET, "opus:movie:7")


def _forge(claims: dict[str, Any], key: bytes | str | None = None, alg="HS256") -> str:
    return jwt.encode(claims, key if key is not None else clip._key(SECRET), algorithm=alg)


def _good() -> dict[str, Any]:
    return {"aud": clip.AUDIENCE, "src": "baba:gate", "exp": int(time.time()) + 60}


@pytest.mark.parametrize(
    "make",
    [
        pytest.param(lambda: _forge(_good(), key=clip._key("another-install")), id="foreign key"),
        pytest.param(lambda: _forge(_good(), key=SECRET), id="raw secret as key"),
        pytest.param(lambda: _forge({**_good(), "exp": int(time.time()) - 1}), id="expired"),
        pytest.param(
            lambda: _forge({k: v for k, v in _good().items() if k != "exp"}), id="no expiry"
        ),
        pytest.param(lambda: _forge({**_good(), "aud": "dida.snap"}), id="another audience"),
        pytest.param(
            lambda: _forge({k: v for k, v in _good().items() if k != "aud"}), id="no audience"
        ),
        pytest.param(lambda: _forge({**_good(), "src": "harmony:hub"}), id="source out of scope"),
        pytest.param(lambda: _forge({**_good(), "src": ["baba:gate"]}), id="source not a string"),
        pytest.param(lambda: jwt.encode(_good(), "", algorithm="none"), id="unsigned"),
        pytest.param(
            lambda: _forge(_good())[:-2] + ("AA" if not _forge(_good()).endswith("AA") else "BB"),
            id="altered",
        ),
        pytest.param(lambda: "short", id="not a token"),
    ],
)
async def test_a_link_that_is_not_ours_opens_nothing(make):
    token = make()
    assert clip.source_of(SECRET, token) is None
    pool = _Pool()
    with pytest.raises(Refusal) as refused:
        await clip.serve_clip(token, cast("Request", _request(pool=pool)))
    assert refused.value.status_code == 404
    assert pool.asked == [], "nothing is looked up for a link that is not ours"


async def test_a_good_camera_link_opens_its_camera():
    token = _token(await clip.mint(_Pool(), SECRET, "baba:gate"))
    reply = await clip.serve_clip(token, cast("Request", _request("HEAD")))
    assert reply.status_code == 200 and reply.media_type == "video/mp4"


# --- the film proxy -----------------------------------------------------------------


async def test_the_house_token_goes_to_opus_and_never_back(monkeypatch):
    asked: list[httpx.Request] = []

    def upstream(request: httpx.Request) -> httpx.Response:
        asked.append(request)
        return httpx.Response(
            206,
            content=b"\x00\x00\x00\x18ftypmp42",
            headers={
                "content-type": "video/mp4",
                "content-range": "bytes 0-11/99",
                "set-cookie": "opus=secret",
                "x-opus-token": HOUSE_TOKEN,
            },
        )

    real = httpx.AsyncClient
    monkeypatch.setattr(
        clip.httpx, "AsyncClient", lambda **kw: real(transport=httpx.MockTransport(upstream), **kw)
    )
    token = _token(await clip.mint(_Pool(), SECRET, "opus:movie:7"))
    reply = await clip.serve_clip(token, cast("Request", _request(headers={"range": "bytes=0-11"})))
    assert isinstance(reply, StreamingResponse)
    body = b"".join([c async for c in reply.body_iterator if isinstance(c, bytes)])

    (sent,) = asked
    assert sent.url.path == "/api/play/movie/7/stream"
    assert sent.headers[opus.TOKEN_HEADER] == HOUSE_TOKEN and sent.headers["range"] == "bytes=0-11"
    assert reply.status_code == 206 and body.startswith(b"\x00\x00\x00\x18ftyp")
    assert HOUSE_TOKEN not in json.dumps(dict(reply.headers))
    assert "set-cookie" not in reply.headers


# --- who may mint, who may show -------------------------------------------------------


@pytest.mark.parametrize("adapter", ["notify", "baba", "frigate", "opus", "tuya"])
async def test_only_the_box_adapter_may_mint_a_link(adapter):
    pool = _Pool()
    reply = await broker.answer(
        broker.Ctx(pool, SECRET), adapter, {"op": "clip", "args": {"source": "baba:gate"}}
    )
    assert f"not open to {adapter}" in reply["error"]
    assert pool.asked == []


async def test_the_box_adapter_gets_a_path_and_no_credential():
    reply = await broker.answer(
        broker.Ctx(_Pool(), SECRET), "androidtv", {"op": "clip", "args": {"source": "baba:gate"}}
    )
    assert clip.source_of(SECRET, _token(reply["result"])) == "baba:gate"
    assert "198.51.100" not in reply["result"]


async def test_a_refused_source_is_an_error_not_an_empty_link():
    reply = await broker.answer(
        broker.Ctx(_Pool(), SECRET), "androidtv", {"op": "clip", "args": {"source": "harmony:hub"}}
    )
    assert "error" in reply and "result" not in reply


NO_CAMERAS = AuthUser(id=9, username="guest", role="user", allowed_pages=["media"])


async def test_a_person_without_cameras_cannot_put_one_in_a_corner(monkeypatch):
    async def visible(pool, user, entity_id, capability):
        return None

    class _Bus:
        def __init__(self) -> None:
            self.commands: list[Any] = []

        async def publish_command(self, cmd):
            self.commands.append(cmd)

    monkeypatch.setattr(commands, "require_visible_control", visible)
    bus = _Bus()
    with pytest.raises(Refusal) as refused:
        await commands.dispatch_command(
            _Pool(),
            bus,
            NO_CAMERAS,
            "androidtv:corner",
            "corner",
            "show",
            {"source": "baba:gate"},
            source="test",
        )
    assert refused.value.code == "camera.not_found"
    assert bus.commands == []


async def test_a_film_needs_no_cameras_page():
    await clip.require_viewable(_Pool(), NO_CAMERAS, "opus:movie:7")
