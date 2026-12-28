"""The radio on the emergency install: OPUS and its DAC stayed on the machine that
fell, so the tuner plays the station list the house kept on the house's one HEOS
player, and the media page's play refuses a player nobody answers for. No Postgres:
a small stand-in for the tables these paths touch. Runs in the api image.
"""

from __future__ import annotations

import json
from typing import Any, cast, override

import pytest
from dida_api import entities, opus, opus_media, radio_tuner
from dida_api.auth import AuthUser
from dida_api.errors import Refusal
from dida_core.need import need


class Pool:
    """`app_settings` as a dict and `entities` as a list — what these paths read."""

    def __init__(
        self, settings: dict[str, Any] | None = None, heos: list[str] | None = None
    ) -> None:
        self.settings = dict(settings or {})
        self.heos = list(heos or [])

    async def fetchval(self, sql, key):
        assert "app_settings" in sql
        return self.settings.get(key)

    async def execute(self, sql, key, value):
        assert sql.startswith("INSERT INTO app_settings")
        self.settings[key] = value

    async def fetch(self, sql, *args):
        assert "adapter = 'heos'" in sql
        return [{"entity_id": e} for e in self.heos]


class Bus:
    def __init__(self) -> None:
        self.published: list[Any] = []

    async def publish_command(self, cmd):
        self.published.append(cmd)


STATIONS = [
    {"id": 1, "name": "Radio Sljeme", "genre": "", "url": "http://radio.test/sljeme", "logo": None},
    {"id": 2, "name": "Yammat", "genre": "", "url": "http://radio.test/yammat", "logo": None},
]


@pytest.fixture
def fresh_opus(monkeypatch):
    monkeypatch.setattr(opus, "_stations", (0.0, []))
    monkeypatch.setattr(opus, "_kept", None)


@pytest.fixture
def holding(monkeypatch):
    monkeypatch.setenv("DIDA_EMERGENCY", "1")


async def test_the_station_list_is_kept_whenever_opus_gives_it(monkeypatch, fresh_opus):
    async def get(pool, path, **params):
        return {
            "stations": [{"id": s["id"], "title": s["name"], "url": s["url"]} for s in STATIONS]
        }

    monkeypatch.setattr(opus, "get", get)
    pool = Pool()
    assert await opus.stations(pool) == STATIONS
    assert json.loads(pool.settings["radio_stations"]) == STATIONS


async def test_holding_the_house_the_stations_come_from_the_kept_list_and_opus_is_not_dialled(
    monkeypatch, fresh_opus, holding
):
    async def get(pool, path, **params):
        raise AssertionError("OPUS was dialled from the emergency install")

    monkeypatch.setattr(opus, "get", get)
    pool = Pool({"radio_stations": json.dumps(STATIONS)})
    assert await opus.stations(pool) == STATIONS
    assert await opus.station(pool, 2) == {
        "uri": "http://radio.test/yammat",
        "title": "Yammat",
        "art": "",
    }
    with pytest.raises(opus.OpusAway):
        await opus._http(pool)
    with pytest.raises(opus.OpusAway, match="kept no station list"):
        await opus.stations(Pool())


async def test_the_tuner_plays_on_the_houses_one_heos_player(monkeypatch):
    pool = Pool({"radio_player": "opus:dac"}, heos=["heos:marantz"])
    assert await radio_tuner.resolve_target(pool) == "opus:dac"
    monkeypatch.setenv("DIDA_EMERGENCY", "1")
    assert await radio_tuner.resolve_target(pool) == "heos:marantz"
    assert await radio_tuner.resolve_target(Pool({"radio_player": "opus:dac"})) is None, (
        "with no HEOS player the tuner refuses, it does not fall back to the DAC that is not there"
    )
    assert await radio_tuner.resolve_target(Pool(heos=["heos:a", "heos:b"])) is None


async def test_next_plays_the_kept_station_on_heos(monkeypatch, fresh_opus, holding):
    from dida_core import Command

    pool = Pool(
        {"radio_stations": json.dumps(STATIONS), "radio_current_id": "1"}, heos=["heos:marantz"]
    )

    async def prepare(pool, entity_id, capability, command, args, *, source):
        return (entity_id, capability, command, args["uri"])

    monkeypatch.setattr(radio_tuner, "prepare_command", prepare)
    bus = Bus()
    cmd = Command(
        entity_id="radio:tuner",
        capability="media_transport",
        command="next",
        ts_ns=1,
        source="rule:72",
    )
    await radio_tuner.relay_command(
        pool, bus, cmd, need(await radio_tuner.resolve_target(pool), "the target")
    )
    assert bus.published == [
        ("heos:marantz", "media_transport", "play_media", "http://radio.test/yammat")
    ]
    assert pool.settings["radio_current_id"] == "2"


class House(Pool):
    """The media page's play asks more: is the player a device of the house, and
    does anybody answer for it."""

    def __init__(self, settings: dict[str, Any], reachable: dict[str, bool]) -> None:
        super().__init__(settings)
        self.reachable = reachable

    @override
    async def fetchval(self, sql, key):
        if "app_settings" in sql:
            return self.settings.get(key)
        if entities.REACHABLE in sql:
            return self.reachable.get(key)
        assert sql == "SELECT 1 FROM entities WHERE entity_id = $1"
        return 1 if key in self.reachable else None


@pytest.fixture
def pressed(monkeypatch):
    """`play` as the page calls it: the person may see and control every player,
    and what would go on the bus is kept."""
    bus = Bus()

    async def nothing_hidden(pool, user, entity_id):
        return False

    async def allowed(pool, user, entity_id, capability):
        return None

    async def prepare(pool, entity_id, capability, command, args, *, source):
        return (entity_id, capability, command, args["uri"])

    monkeypatch.setattr(opus_media, "is_hidden", nothing_hidden)
    monkeypatch.setattr(opus_media, "require_control", allowed)
    monkeypatch.setattr(opus_media, "prepare_command", prepare)

    async def press(pool, player_id, station_id):
        state = type("S", (), {"pool": pool, "bus": bus})()
        request = type("R", (), {"app": type("A", (), {"state": state})()})()
        body = opus_media.PlayIn(player_id=player_id, kind="station", id=station_id)
        user = AuthUser(id=1, username="ivo", role="admin")
        return await opus_media.play(body, cast("Any", request), user)

    return press, bus


async def test_a_station_for_a_player_nobody_answers_for_is_refused_where_play_was_pressed(
    fresh_opus, holding, pressed
):
    """28 Dec, holding the house: six stations were sent from the media page to the
    DAC on the machine that had fallen; each answered 200 and failed in the adapter."""
    press, bus = pressed
    pool = House(
        {"radio_stations": json.dumps(STATIONS)}, {"opus:dac": False, "heos:marantz": True}
    )
    with pytest.raises(Refusal) as refused:
        await press(pool, "opus:dac", 2)
    assert (refused.value.status_code, refused.value.code) == (409, "player.unreachable")
    assert bus.published == [], "no order for a device nobody answers for"


async def test_holding_the_house_the_page_plays_a_kept_station_on_a_player_that_answers(
    fresh_opus, holding, pressed
):
    press, bus = pressed
    pool = House(
        {"radio_stations": json.dumps(STATIONS)}, {"opus:dac": False, "heos:marantz": True}
    )
    assert await press(pool, "heos:marantz", 2) == {"ok": True, "title": "Yammat"}
    assert bus.published == [
        ("heos:marantz", "media_transport", "play_media", "http://radio.test/yammat")
    ]


async def test_the_page_refuses_by_the_verdict_the_device_list_shows():
    """One rule for both: what `/entities` calls unreachable is what play refuses."""

    class Asked:
        sql = ""

        async def fetchval(self, sql, entity_id):
            self.sql = sql
            return None

    pool = Asked()
    assert await entities.reachable(pool, "opus:dac") is False, "no verdict row is no player"
    assert entities.REACHABLE in pool.sql
    assert "adapter_liveness l ON l.adapter = e.adapter" in pool.sql, "a silent adapter counts"
