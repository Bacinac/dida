"""DIDA keeps each BABA install's position: the zone its location names.

Run inside the baba adapter image (has aiohttp + dida_adapter_baba):
    docker run --rm -v /mnt/docker/dida:/w -w /w --entrypoint sh dida/adapter-baba:latest \
      -c "python -m pytest tests/test_baba_site_position.py"
"""

import json
from typing import TYPE_CHECKING, Any, cast

import pytest
from conftest import FakeBroker
from dida_adapter_baba.adapter import BabaAdapter
from dida_core.baba_sites import parse_sites
from doubles import fake

if TYPE_CHECKING:
    from aiohttp import ClientSession
    from dida_core.adapter_config import AdapterConfig
    from dida_core.broker import Broker

API = "http://198.51.100.11:8080"
HOME = {"id": 7, "name": "Home", "latitude": 10.5, "longitude": 20.25, "radius_m": 150}


class _Resp:
    def __init__(self, status=200, payload=None):
        self.status = status
        self._payload = payload

    async def json(self, content_type=None):
        return self._payload

    def raise_for_status(self):
        if self.status >= 400:
            raise RuntimeError(f"HTTP {self.status}")

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False


class _Session:
    def __init__(self, *answers: _Resp):
        self.answers = list(answers)
        self.calls: list[tuple[str, str, object, dict[str, str]]] = []

    def _next(self, method, url, body, headers):
        self.calls.append((method, url, body, headers))
        return self.answers.pop(0)

    def put(self, url, json=None, headers=None, **_kw):
        return self._next("PUT", url, json, headers or {})

    def delete(self, url, headers=None, **_kw):
        return self._next("DELETE", url, None, headers or {})


class _Status:
    def __init__(self):
        self.last: tuple[str, str] = ("", "")

    def ok(self, detail=""):
        self.last = ("ok", detail)

    def error(self, detail=""):
        self.last = ("error", detail)

    def idle(self, detail=""):
        self.last = ("idle", detail)


def _adapter(site: dict[str, Any], *answers: _Resp, zones=(HOME,)):
    a = BabaAdapter()
    a.status = cast("Any", _Status())
    a.broker = cast("Broker", FakeBroker(zones=list(zones)))
    a._session = cast("ClientSession", _Session(*answers))
    raw = json.dumps([{"nats_url": "nats://198.51.100.11:4222", **site}])
    a._cfg = cast("AdapterConfig", type("C", (), {"get": lambda self, k, d="": raw})())
    return a


def _calls(a: BabaAdapter):
    return fake(a._session, _Session).calls


PLACED = _Resp(200, {"lat": 10.5, "lon": 20.25, "source": "dida"})


@pytest.mark.asyncio
async def test_a_location_with_a_zone_takes_that_zones_position():
    a = _adapter({"name": "Kuća", "api_url": API, "peer_key": "PEER", "zone": "7"}, PLACED)
    await a._place_sites()
    assert _calls(a) == [
        (
            "PUT",
            f"{API}/system/site",
            {"lat": 10.5, "lon": 20.25},
            {"X-Peer-Key": "PEER"},
        )
    ]
    assert a._place_error == {}


@pytest.mark.asyncio
async def test_an_unchanged_position_is_not_sent_every_round_but_a_moved_zone_is():
    a = _adapter({"name": "Kuća", "api_url": API, "peer_key": "PEER", "zone": "7"}, PLACED, PLACED)
    await a._place_sites()
    await a._place_sites()
    assert len(_calls(a)) == 1
    fake(a.broker, FakeBroker).answers["zones"] = [{**HOME, "latitude": 10.75}]
    await a._place_sites()
    assert [c[2] for c in _calls(a)] == [
        {"lat": 10.5, "lon": 20.25},
        {"lat": 10.75, "lon": 20.25},
    ]


@pytest.mark.asyncio
async def test_a_renamed_zone_keeps_its_location():
    renamed = {**HOME, "name": "Somewhere else"}
    a = _adapter(
        {"name": "Kuća", "api_url": API, "peer_key": "PEER", "zone": "7"}, PLACED, zones=(renamed,)
    )
    await a._place_sites()
    assert a._place_error == {}
    assert [(c[0], c[2]) for c in _calls(a)] == [("PUT", {"lat": 10.5, "lon": 20.25})]


@pytest.mark.asyncio
async def test_a_zone_that_took_the_old_name_is_not_taken_for_it():
    other = {"id": 9, "name": "Home", "latitude": 1.0, "longitude": 2.0, "radius_m": 50}
    a = _adapter({"name": "Kuća", "api_url": API, "peer_key": "PEER", "zone": "7"}, zones=(other,))
    await a._place_sites()
    assert a._place_error == {"Kuća": "its zone no longer exists"}
    assert _calls(a) == []


@pytest.mark.asyncio
async def test_a_zone_that_does_not_exist_is_said_on_the_card():
    a = _adapter({"name": "Kuća", "api_url": API, "peer_key": "PEER", "zone": "8"})
    await a._place_sites()
    assert _calls(a) == []
    assert a._place_error == {"Kuća": "its zone no longer exists"}
    assert fake(a.status, _Status).last[0] == "error"
    assert "its zone no longer exists" in fake(a.status, _Status).last[1]


@pytest.mark.asyncio
async def test_a_refused_peer_key_is_said_on_the_card():
    a = _adapter({"name": "Kuća", "api_url": API, "peer_key": "PEER", "zone": "7"}, _Resp(401))
    await a._place_sites()
    assert a._place_error == {"Kuća": "BABA refused the peer key (401)"}


@pytest.mark.asyncio
async def test_an_emptied_zone_releases_the_position_once():
    site = {"name": "Kuća", "api_url": API, "peer_key": "PEER", "zone": "7"}
    a = _adapter(site, PLACED, _Resp(200, {"lat": 10.5, "lon": 20.25, "source": None}))
    await a._place_sites()
    raw = json.dumps([{"nats_url": "nats://198.51.100.11:4222", **site, "zone": ""}])
    a._cfg = cast("AdapterConfig", type("C", (), {"get": lambda self, k, d="": raw})())
    await a._place_sites()
    await a._place_sites()
    assert [(m, u) for m, u, _, _ in _calls(a)] == [
        ("PUT", f"{API}/system/site"),
        ("DELETE", f"{API}/system/site/source"),
    ]
    assert fake(a.broker, FakeBroker).asked("zones") == [{}]


@pytest.mark.asyncio
async def test_a_location_without_a_zone_never_reads_the_zones():
    a = _adapter({"name": "Cabin", "api_url": API, "peer_key": "PEER"}, _Resp(404))
    await a._place_sites()
    assert fake(a.broker, FakeBroker).calls == []
    assert a._place_error == {}


def test_the_zone_survives_parsing():
    (s,) = parse_sites(json.dumps([{"nats_url": "nats://x:4222", "zone": " 7 "}]))
    assert s.zone == "7"
