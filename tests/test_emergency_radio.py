"""The radio on the emergency install: OPUS and its DAC stayed on the machine that
fell, so the tuner plays the station list the house kept on the house's one HEOS
player. No Postgres: a small stand-in for the two tables these paths touch. Runs in
the api image.
"""

from __future__ import annotations

import json
from typing import Any

import pytest
from dida_api import opus, radio_tuner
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
