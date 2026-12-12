"""Standby: the copy of an installation that took over while its machine is down.

The mark is a file (dida_core.standby); the api reads it, tells the adapters and
holds every command until the copy's own Zigbee and Matter have reported
(dida_api.standby). The radio plays the kept station list on the house's HEOS
player, because OPUS and its DAC stayed on the machine that fell.

No Postgres: the api side runs against a small stand-in for the two tables it
touches. Runs in the api image.
"""

from __future__ import annotations

import json
import types

import pytest
from dida_api import opus, radio_tuner
from dida_api import standby as api_standby
from dida_core import standby


class Pool:
    """`app_settings` as a dict and `entities` as a list — what these paths read."""

    def __init__(self, settings: dict | None = None, heos: list[str] | None = None) -> None:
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
        self.raw: list[tuple[str, dict]] = []
        self.nc = self

    async def publish_raw(self, subject, payload):
        self.raw.append((subject, json.loads(payload)))


def _app(pool=None):
    return types.SimpleNamespace(state=types.SimpleNamespace(pool=pool or Pool(), bus=Bus()))


# ── the mark ────────────────────────────────────────────────────────────────

def test_a_missing_directory_is_an_error_not_full_mode(monkeypatch, tmp_path):
    monkeypatch.setenv("DIDA_STANDBY_DIR", str(tmp_path / "not-mounted"))
    with pytest.raises(RuntimeError, match="not mounted"):
        standby.active()


def test_the_mark_and_the_settled_file(enter_standby):
    assert standby.active() is False and standby.settled() is False
    enter_standby()
    assert standby.active() is True and standby.settled() is False
    standby.mark_settled()
    assert standby.settled() is True


@pytest.mark.parametrize("mode, held", [
    ({"active": False}, False),
    ({"active": False, "settled": False}, False),
    ({"active": True, "settled": False}, True),
    ({"active": True}, True),
    ({"active": True, "settled": True}, False),
])
def test_commands_are_held_only_in_an_unsettled_standby(mode, held):
    assert standby.holds_commands(mode) is held


# ── what the api tells ──────────────────────────────────────────────────────

async def test_an_adapter_is_told_the_mode_and_whether_it_stands_aside(enter_standby):
    pool = Pool({"standby_offline": '["baba", "opus"]'})
    assert await api_standby.told(pool, "opus") == {"active": False, "settled": False, "offline": False}, \
        "outside standby nobody stands aside, whatever the list says"
    assert await api_standby.absent(pool) == []
    enter_standby()
    assert await api_standby.told(pool, "opus") == {"active": True, "settled": False, "offline": True}
    assert await api_standby.told(pool, "shelly") == {"active": True, "settled": False, "offline": False}
    assert await api_standby.absent(pool) == ["baba", "opus"]


def _reporters(monkeypatch, *, zigbee: bool, matter: bool, awaited=("zigbee", "matter")):
    async def has(value):
        return value

    async def awaited_(app):
        return list(awaited)

    monkeypatch.setattr(api_standby, "_PROBES", {"zigbee": lambda app: has(zigbee),
                                                 "matter": lambda app: has(matter)})
    monkeypatch.setattr(api_standby, "_awaited", awaited_)


def _notices(monkeypatch) -> list:
    sent: list = []

    async def notify(app):
        sent.append(1)

    monkeypatch.setattr(api_standby, "_notify", notify)
    return sent


async def test_full_mode_says_nothing_on_the_bus(monkeypatch):
    _reporters(monkeypatch, zigbee=True, matter=True)
    sent = _notices(monkeypatch)
    app = _app()
    await api_standby.tick(app)
    assert app.state.bus.raw == [] and sent == []
    assert standby.settled() is False


@pytest.mark.parametrize("zigbee, matter", [(False, False), (True, False), (False, True)])
async def test_commands_stay_held_until_both_zigbee_and_matter_report(monkeypatch, enter_standby,
                                                                    zigbee, matter):
    enter_standby()
    _reporters(monkeypatch, zigbee=zigbee, matter=matter)
    sent = _notices(monkeypatch)
    app = _app()
    await api_standby.tick(app)
    assert standby.settled() is False, "the gate opened with a reporter still silent"
    assert app.state.bus.raw == [("dida.standby", {"active": True, "settled": False})]
    assert sent == [], "the notice would be a command, and commands are held"


async def test_once_both_report_commands_pass_and_the_household_is_told_once(monkeypatch, enter_standby):
    enter_standby()
    _reporters(monkeypatch, zigbee=True, matter=True)
    sent = _notices(monkeypatch)
    app = _app()
    for _ in range(3):
        await api_standby.tick(app)
    assert standby.settled() is True
    assert app.state.bus.raw == [("dida.standby", {"active": True, "settled": True})] * 3
    assert sent == [1], "one notice, however long the house runs from standby"


async def test_an_installation_without_matter_waits_for_zigbee_alone(monkeypatch, enter_standby):
    enter_standby()
    _reporters(monkeypatch, zigbee=True, matter=False, awaited=("zigbee",))
    _notices(monkeypatch)
    await api_standby.tick(_app())
    assert standby.settled() is True


async def test_a_silent_runner_does_not_open_the_gate(monkeypatch):
    """Which reporters the installation runs comes from the runner; with no answer
    both count as running."""
    import dida_api.system as system

    async def nobody(app):
        return {}

    monkeypatch.setattr(system, "_enabled_by", nobody)
    assert await api_standby._awaited(_app()) == ["zigbee", "matter"]

    async def only_zigbee(app):
        return {"zigbee": True, "matter": False}

    monkeypatch.setattr(system, "_enabled_by", only_zigbee)
    assert await api_standby._awaited(_app()) == ["zigbee"]


async def test_the_notice_names_what_is_unavailable(monkeypatch, enter_standby):
    import dida_api.alerts as alerts

    enter_standby(settled=True)
    commands: list = []

    async def recipients(pool):
        return ["notify:ivo"]

    async def locales(pool):
        return {"notify:ivo": "hr"}

    async def say(pool, lang, msg):
        return [f"{lang}|{msg.text}|{msg.params}"]

    async def prepare(pool, entity_id, capability, command, args, *, source):
        return (entity_id, capability, command, args["message"], source)

    monkeypatch.setattr(alerts, "alert_recipients", recipients)
    monkeypatch.setattr(alerts, "target_locales", locales)
    monkeypatch.setattr(alerts, "say", say)
    monkeypatch.setattr(api_standby, "prepare_command", prepare)
    app = _app(Pool({"standby_offline": '["opus", "baba"]'}))

    async def publish_command(cmd):
        commands.append(cmd)

    app.state.bus.publish_command = publish_command
    await api_standby.tick(app)
    await api_standby.tick(app)
    assert commands == [("notify:ivo", "notify", "notify",
                         "hr|The house is running from the standby machine. Unavailable: {names}"
                         "|{'names': 'baba, opus'}", "system:standby")]


# ── the radio ───────────────────────────────────────────────────────────────

STATIONS = [{"id": 1, "name": "Radio Sljeme", "genre": "", "url": "http://radio.test/sljeme", "logo": None},
            {"id": 2, "name": "Yammat", "genre": "", "url": "http://radio.test/yammat", "logo": None}]


@pytest.fixture
def fresh_opus(monkeypatch):
    monkeypatch.setattr(opus, "_stations", (0.0, []))
    monkeypatch.setattr(opus, "_kept", None)


async def test_the_station_list_is_kept_whenever_opus_gives_it(monkeypatch, fresh_opus):
    async def get(pool, path, **params):
        return {"stations": [{"id": s["id"], "title": s["name"], "url": s["url"]} for s in STATIONS]}

    monkeypatch.setattr(opus, "get", get)
    pool = Pool()
    assert await opus.stations(pool) == STATIONS
    assert json.loads(pool.settings["radio_stations"]) == STATIONS


async def test_in_standby_the_stations_come_from_the_kept_list_and_opus_is_not_dialled(
        monkeypatch, fresh_opus, enter_standby):
    async def get(pool, path, **params):
        raise AssertionError("OPUS was dialled in standby")

    monkeypatch.setattr(opus, "get", get)
    enter_standby()
    pool = Pool({"radio_stations": json.dumps(STATIONS)})
    assert await opus.stations(pool) == STATIONS
    assert await opus.station(pool, 2) == {"uri": "http://radio.test/yammat", "title": "Yammat", "art": ""}
    with pytest.raises(opus.OpusStandby):
        await opus._http(pool)
    with pytest.raises(opus.OpusStandby, match="no station list was kept"):
        await opus.stations(Pool())


async def test_in_standby_the_tuner_plays_on_the_houses_one_heos_player(enter_standby):
    pool = Pool({"radio_player": "opus:dac"}, heos=["heos:marantz"])
    assert await radio_tuner.resolve_target(pool) == "opus:dac"
    enter_standby()
    assert await radio_tuner.resolve_target(pool) == "heos:marantz"
    assert await radio_tuner.resolve_target(Pool({"radio_player": "opus:dac"})) is None, \
        "with no HEOS player the tuner refuses, it does not fall back to the DAC that is not there"
    assert await radio_tuner.resolve_target(Pool(heos=["heos:a", "heos:b"])) is None


async def test_in_standby_next_plays_the_kept_station_on_heos(monkeypatch, fresh_opus, enter_standby):
    from dida_core import Command

    enter_standby(settled=True)
    pool = Pool({"radio_stations": json.dumps(STATIONS), "radio_current_id": "1"}, heos=["heos:marantz"])
    published: list = []

    async def prepare(pool, entity_id, capability, command, args, *, source):
        return (entity_id, capability, command, args["uri"])

    monkeypatch.setattr(radio_tuner, "prepare_command", prepare)
    bus = Bus()

    async def publish_command(cmd):
        published.append(cmd)

    bus.publish_command = publish_command
    cmd = Command(entity_id="radio:tuner", capability="media_transport", command="next", ts_ns=1,
                  source="rule:72")
    await radio_tuner.relay_command(pool, bus, cmd, await radio_tuner.resolve_target(pool))
    assert published == [("heos:marantz", "media_transport", "play_media", "http://radio.test/yammat")]
    assert pool.settings["radio_current_id"] == "2"
