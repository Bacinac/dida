"""The hub says its config changed (API.md 10.10 `config_changed`, and the mtimes a
/ws snapshot carries); the adapter re-reads its catalog for the files it is built
from. The hub's config version does not move on every such write, so without this
an activity edited on the hub kept its old name and key map in DIDA until a
reconnect. Frames are dida-remote's recordings (tests/dida_remote_fixtures.py).
"""

from __future__ import annotations

import copy
from typing import TYPE_CHECKING, cast

from dida_adapter_harmony.adapter import HarmonyAdapter
from dida_core.need import need
from dida_remote_fixtures import frames, load
from doubles import fake

if TYPE_CHECKING:
    from dida_core.broker import Broker
    from dida_core.bus import Bus as RealBus
    from dida_core.health import StatusReporter


async def test_a_recorded_config_change_of_the_devices_queues_a_catalog_refresh():
    a = HarmonyAdapter()
    [frame] = frames("ws_config_changed.ndjson")
    assert frame["type"] == "config_changed" and "devices" in frame["files"]
    await a._on_ws(frame)
    assert a._catalog_dirty


async def test_activities_and_the_button_map_queue_it_too():
    for name in ("activities", "remote_map"):
        a = HarmonyAdapter()
        await a._on_ws({"type": "config_changed", "seq": 1, "ts": 1, "files": [name]})
        assert a._catalog_dirty, name


async def test_a_settings_write_leaves_the_catalog_alone():
    a = HarmonyAdapter()
    await a._on_ws({"type": "config_changed", "seq": 1, "ts": 1, "files": ["settings"]})
    assert not a._catalog_dirty


async def test_the_first_snapshot_only_seeds_the_config_mtimes():
    a = HarmonyAdapter()
    await a._on_ws(load("snapshot.json"))
    assert not a._catalog_dirty
    assert a._cfg_mtimes


async def test_a_snapshot_after_a_drop_with_moved_mtimes_queues_a_refresh():
    a = HarmonyAdapter()
    snap = load("snapshot.json")
    await a._on_ws(snap)
    await a._on_ws(snap)
    assert not a._catalog_dirty, "same mtimes: nothing was written"
    moved = copy.deepcopy(snap)
    moved["config"]["files"]["activities"] += 60
    await a._on_ws(moved)
    assert a._catalog_dirty


# --- a copy of the hub's setup, and the hub's access token -----------------------

import base64  # noqa: E402
import hashlib  # noqa: E402
import json  # noqa: E402
import time  # noqa: E402
import zlib  # noqa: E402

import httpx  # noqa: E402
import pytest  # noqa: E402
from dida_adapter_harmony import adapter as adapter_mod  # noqa: E402

TOKEN = "pat_3f8a9b0c1d2e3f405162738495a6b7c8"
ICON = b"\x89PNG\r\n\x1a\n" + b"icon" * 40


def _bundle() -> bytes:
    """A bundle as `GET /export/bundle` writes it (API.md 9.1), from the recorded
    activities and devices."""
    return json.dumps(
        {
            "version": 1,
            "timestamp": time.time(),
            "activities": load("activities.json"),
            "devices": load("devices.json"),
            "rf_slot_map": "1 2 3 4 5 6\n",
        },
        indent=2,
    ).encode()


class _LoginHub:
    """A hub with login on: every route but the icons under /assets/icons/ wants the
    Bearer token (API.md 11.5); `crc` overrides the bundle's checksum header."""

    def __init__(self, crc: str | None = None, login: bool = True):
        self.body, self.crc, self.login, self.asked = _bundle(), crc, login, []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        self.asked.append(path)
        if (
            self.login
            and not path.startswith("/assets/icons/")
            and request.headers.get("authorization") != f"Bearer {TOKEN}"
        ):
            return httpx.Response(401, json={"ok": False, "error": "Unauthorized"})
        if path == "/export/bundle":
            crc = self.crc or f"{zlib.crc32(self.body):08x}"
            return httpx.Response(200, content=self.body, headers={"X-Checksum-CRC32": crc})
        if path == "/api/custom-icons":
            return httpx.Response(
                200,
                json=[
                    {
                        "filename": "activity_12.png",
                        "url": "/assets/icons/activity_12.png",
                        "size": len(ICON),
                        "type": "activity",
                        "id": "12",
                    }
                ],
            )
        if path == "/assets/icons/activity_12.png":
            return httpx.Response(200, content=ICON)
        return httpx.Response(404)


class _Broker:
    def __init__(self):
        self.calls = []

    async def call(self, op, **args):
        self.calls.append((op, args))
        return "new"


def _backup_adapter(hub, token=TOKEN) -> HarmonyAdapter:
    a = HarmonyAdapter()
    a._token = token
    a._client = httpx.AsyncClient(
        base_url="http://hub:8089", headers=a._auth_headers(), transport=httpx.MockTransport(hub)
    )
    a.broker = cast("Broker", _Broker())
    return a


async def test_the_copy_carries_the_bundle_and_the_uploaded_icons_to_the_api():
    hub = _LoginHub()
    a = _backup_adapter(hub)
    await a._maybe_backup()
    [(op, args)] = fake(a.broker, _Broker).calls
    plain = zlib.decompress(base64.b64decode(args["copy"]))
    assert op == "harmony_hub_backup" and hashlib.sha256(plain).hexdigest() == args["sha256"]
    copy = json.loads(plain)
    assert copy["bundle"].encode() == hub.body and len(hub.body) > 0, "the bundle byte for byte"
    assert base64.b64decode(copy["icons"]["activity_12.png"]) == ICON
    assert a._backup_due - time.monotonic() > adapter_mod.BACKUP_EVERY_S - 60, (
        "the next one in a day"
    )


async def test_a_bundle_cut_short_on_the_way_is_never_kept():
    a = _backup_adapter(_LoginHub(crc="deadbeef"))
    await a._maybe_backup()
    assert fake(a.broker, _Broker).calls == []
    left = a._backup_due - time.monotonic()
    assert 0 < left <= adapter_mod.BACKUP_RETRY_S, "tried again after a pause, not on every poll"


async def test_an_icon_outside_the_hubs_icon_path_fails_the_copy():
    hub = _LoginHub()
    a = _backup_adapter(hub)
    real = hub.__call__

    def listing(request):
        if request.url.path == "/api/custom-icons":
            return httpx.Response(200, json=[{"url": "http://elsewhere.example/x.png"}])
        return real(request)

    a._client = httpx.AsyncClient(
        base_url="http://hub:8089",
        headers=a._auth_headers(),
        transport=httpx.MockTransport(listing),
    )
    with pytest.raises(ValueError, match="not under /assets/icons/"):
        await a._backup()
    assert fake(a.broker, _Broker).calls == []


async def test_a_copy_waits_until_the_hub_is_quiet_after_a_change():
    a = _backup_adapter(_LoginHub())
    a._backup_due = time.monotonic() + adapter_mod.BACKUP_EVERY_S
    await a._on_ws({"type": "config_changed", "seq": 1, "ts": 1, "files": ["settings"]})
    assert not a._catalog_dirty, "settings are not the catalog"
    left = a._backup_due - time.monotonic()
    assert 0 < left <= adapter_mod.BACKUP_SETTLE_S, "but a change of the setup is copied soon"
    await a._maybe_backup()
    assert fake(a.broker, _Broker).calls == [], "not while the hub may still be edited"


async def test_without_the_token_a_hub_with_login_on_refuses_and_says_why():
    hub = _LoginHub()
    a = _backup_adapter(hub, token="")
    with pytest.raises(PermissionError, match="access token"):
        await a._get(need(a._client, "the client"), "/api/activities")
    a = _backup_adapter(hub)
    assert await a._get(need(a._client, "the client"), "/api/custom-icons"), (
        "with the token it answers"
    )


async def test_the_token_comes_from_the_adapter_config_and_reaches_every_request(monkeypatch):
    hub = _LoginHub()
    answers = {
        "/api/activities": load("activities.json"),
        "/api/rf-mapping": load("sample_config/remote_slot1_map.json"),
        "/api/status": load("status.json"),
        "/api/rf/status": {},
    }

    def login(request):
        if request.headers.get("authorization") != f"Bearer {TOKEN}":
            return httpx.Response(401)
        body = answers.get(request.url.path)
        return httpx.Response(200, json=body) if body is not None else hub(request)

    real = httpx.AsyncClient
    monkeypatch.setattr(
        adapter_mod.httpx,
        "AsyncClient",
        lambda **kw: real(**kw, transport=httpx.MockTransport(login)),
    )

    async def _noop(*_a, **_k):
        return None

    monkeypatch.setattr(adapter_mod, "set_reachable", _noop)

    class Bus:
        async def publish_entity(self, _info):
            pass

    class Status:
        def connecting(self, *_):
            pass

    a = HarmonyAdapter()
    a._bus, a.status = cast("RealBus", Bus()), cast("StatusReporter", Status())
    a._host, a._token = "hub.test", TOKEN
    await a._connect()
    try:
        assert a._name == "Test Hub"
    finally:
        await a._close_client()
    a._token = ""
    with pytest.raises(PermissionError):
        await a._connect()
