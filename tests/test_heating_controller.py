"""The heating controller against a fake house: what it writes to the valves, when
it fires the boiler, and — the part that matters most — every case where it must
refuse to heat and say why.

The controller is driven with a stub pool (the four queries it makes) and a stub
bus that records commands, so a whole heating season's worth of situations runs in
milliseconds. Times are supplied, never slept through.
"""

import json
import time
from typing import TYPE_CHECKING, Any, cast

import pytest
from dida_automation import heating as H
from dida_automation.heating import HeatingController
from doubles import fake

if TYPE_CHECKING:
    from asyncpg import Pool
    from dida_core.bus import Bus


class Row(dict[str, Any]):
    """asyncpg rows are mappings; dict is close enough for the columns we read."""


class FakeBus:
    def __init__(self):
        self.commands = []
        self.states = []

    async def publish_command(self, cmd):
        self.commands.append(cmd)

    async def publish_state(self, update):
        self.states.append(update)


class FakePool:
    """Dispatches the controller's queries by shape. `entities` is what each room
    CONTAINS (entity_id, area_id, capabilities) — the same registry the derivation
    reads; `state` is {(entity_id, capability): (value, age_seconds)}, or with a
    third element when the value last CHANGED longer ago than it was last reported."""

    def __init__(
        self,
        settings: dict[str, Any],
        rooms: list[tuple[int, str, dict[str, Any] | None]],
        state: dict[tuple[str, str], Any],
        entities: list[tuple[str, int | None, list[str]]],
    ):
        self.settings = settings
        self.rooms = rooms
        self.state = state
        self.entities = entities

    async def fetchval(self, sql, *args):
        if "current_state" in sql:  # a command's device limits
            value = self.state.get((args[0], args[1]))
            return value[0] if value else None
        assert "app_settings" in sql
        return json.dumps(self.settings)

    async def fetch(self, sql, *args):
        if "adapter_config" in sql:
            return []
        if "sensor_config" in sql:
            return [Row(id=i, sensor_config=None) for i, _, _ in self.rooms]
        if "FROM entities" in sql:
            return [Row(entity_id=e, area_id=a, capabilities=c) for e, a, c in self.entities]
        if "FROM areas" in sql:
            return [Row(id=i, name=n, kind=None, heating_config=c) for i, n, c in self.rooms]
        assert "current_state" in sql
        wanted = set(args[0])
        now = time.time()
        return [
            Row(
                entity_id=eid,
                capability=cap,
                value=val[0],
                updated_at=_Stamp(now - val[1]),
                changed_at=_Stamp(now - val[-1]),
            )
            for (eid, cap), val in self.state.items()
            if eid in wanted
        ]


class _Stamp:
    def __init__(self, epoch: float):
        self._epoch = epoch

    def timestamp(self) -> float:
        return self._epoch


BOILER = "shelly:relay:switch_0"
SENSOR = "mqtt:thbedroom"
VALVE = "mqtt:trbedroom"


def settings(**over) -> dict[str, Any]:
    base = {
        "enabled": True,
        "boiler": BOILER,
        "mode": "comfort",
        "outdoor": "eco:outdoor",
        "targets": {"comfort": 21.0},
    }
    base.update(over)
    return base


def room(**over) -> dict[str, Any]:
    # No sensor, no valves: the room's own entities supply both. A config that had
    # to name them would be the same fact written down twice.
    base = {}
    base.update(over)
    return base


# The bedroom as the registry knows it: a wall thermometer and a TRV, both assigned
# to the room; the boiler relay lives elsewhere in the house.
ENTITIES = [
    (SENSOR, 7, ["battery", "humidity", "temperature"]),
    (VALVE, 7, ["open_close", "target_temperature", "temperature"]),
    (BOILER, 17, ["on_off", "temperature"]),
]


def house(
    state_over=None,
    *,
    settings_over=None,
    room_over=None,
    boiler_on=False,
    outdoor=5.0,
    entities=None,
):
    state: dict[tuple[str, str], Any] = {
        (SENSOR, "temperature"): (19.0, 60),
        (VALVE, "target_temperature"): (15.0, 60),
        (BOILER, "on_off"): (boiler_on, 60),
        ("eco:outdoor", "temperature"): (outdoor, 60),
    }
    state.update(state_over or {})
    return FakePool(
        settings(**(settings_over or {})),
        [(7, "Bedroom", room(**(room_over or {})))],
        state,
        list(ENTITIES if entities is None else entities),
    )


async def run(pool, unreachable=()) -> tuple[HeatingController, FakeBus]:
    bus = FakeBus()
    ctrl = HeatingController(cast("Bus", bus), pool, lambda: frozenset(unreachable))
    await ctrl.reload()
    await ctrl.tick()
    return ctrl, bus


def commands(bus, entity=None):
    return [c for c in bus.commands if entity is None or c.entity_id == entity]


def published(bus, entity, capability):
    hits = [s.value for s in bus.states if s.entity_id == entity and s.capability == capability]
    return hits[-1] if hits else None


async def test_a_room_is_heated_because_it_holds_a_valve():
    """No config at all: the room is on the page and under control purely because a
    TRV is assigned to it, and its thermometer comes from the same place."""
    pool = house()
    pool.rooms = [(7, "Bedroom", None)]
    ctrl, bus = await run(pool)
    assert [r.area_id for r in ctrl._rooms] == [7]
    assert ctrl._rooms[0].valves == [VALVE] and ctrl._rooms[0].sensors == [SENSOR]
    assert [c.command for c in commands(bus, BOILER)] == ["turn_on"]


async def test_a_room_without_a_valve_is_not_a_heated_room():
    pool = house(entities=[(SENSOR, 7, ["temperature"]), (BOILER, 17, ["on_off"])])
    pool.rooms = [(7, "Bedroom", None)]
    ctrl, bus = await run(pool)
    assert ctrl._rooms == []
    assert bus.commands == []


@pytest.mark.parametrize("enabled", [True, False])
async def test_removing_the_last_valve_stops_a_running_boiler(enabled):
    pool = house(boiler_on=True)
    ctrl, bus = await run(pool)
    ctrl._boiler_since = time.time()
    pool.entities = [(SENSOR, 7, ["temperature"]), (BOILER, 17, ["on_off"])]
    pool.settings["enabled"] = enabled
    await ctrl.reload()
    assert not ctrl._rooms
    await ctrl.tick()
    assert commands(bus, BOILER)[-1].command == "turn_off"
    assert published(bus, "heating:system", "number") == 0.0


async def test_invalid_last_room_still_stops_a_running_boiler():
    ctrl, bus = await run(house(boiler_on=True, room_over={"offset": "bad"}))
    assert not ctrl._rooms
    assert commands(bus, BOILER)[-1].command == "turn_off"


async def test_a_config_may_still_override_what_the_room_contains():
    """The escape hatch stays: name a sensor and it wins over the room's own."""
    pool = house({("mqtt:other", "temperature"): (15.0, 60)}, room_over={"sensor": "mqtt:other"})
    ctrl, _ = await run(pool)
    assert ctrl._rooms[0].sensors == ["mqtt:other"]
    assert ctrl._rooms[0].temperature == 15.0


async def test_cold_room_gets_its_setpoint_and_fires_the_boiler():
    ctrl, bus = await run(house())
    setpoint = commands(bus, VALVE)
    assert [c.command for c in setpoint] == ["set_temperature"]
    assert setpoint[0].args["value"] == H.OPEN_SETPOINT
    assert published(bus, "heating:room:7", "target_temperature") == 21.0
    assert [c.command for c in commands(bus, BOILER)] == ["turn_on"]
    assert published(bus, "heating:room:7", "text") == H.ST_WAITING
    assert published(bus, "heating:room:7", "binary") is True
    assert ctrl._rooms[0].demand is True


async def test_commands_carry_the_heating_source():
    """Every write is attributable in the command audit trail."""
    _, bus = await run(house())
    assert all(c.source.startswith("heating") for c in bus.commands)


async def test_warm_room_does_not_fire_the_boiler():
    _, bus = await run(house({(SENSOR, "temperature"): (22.0, 60)}))
    assert commands(bus, BOILER) == []
    assert published(bus, "heating:room:7", "text") == H.ST_IDLE


async def test_master_switch_off_drives_nothing():
    _, bus = await run(house(settings_over={"enabled": False, "boiler": ""}))
    assert bus.commands == [], "a house with heating off must not write anywhere"
    assert published(bus, "heating:room:7", "text") == H.ST_OFF


async def test_disabled_room_gets_the_frost_setpoint():
    """Switching a room off is not the same as abandoning it — the radiator still
    has water in it."""
    _, bus = await run(house(room_over={"enabled": False}))
    assert commands(bus, VALVE)[0].args["value"] == 8.0
    assert commands(bus, BOILER) == []


async def test_summer_cutoff_blocks_heating():
    _, bus = await run(house(outdoor=25.0))
    assert commands(bus, BOILER) == []
    assert commands(bus, VALVE)[0].args["value"] == 8.0, "valves park at frost out of season"
    assert published(bus, "heating:room:7", "text") == H.ST_SUMMER


async def test_the_valves_own_flag_is_used_only_where_nothing_better_exists():
    """A room with no thermometer of its own has nothing to reason from, so the
    valve's built-in guess is all there is."""
    pool = house(
        {(f"{VALVE}:window_open", "binary"): (True, 30), (VALVE, "temperature"): (19.0, 60)},
        entities=[(VALVE, 7, ["target_temperature", "temperature"]), (BOILER, 17, ["on_off"])],
    )
    _, bus = await run(pool)
    assert commands(bus, VALVE)[0].args["value"] == 8.0
    assert commands(bus, BOILER) == []
    assert published(bus, "heating:room:7", "text") == H.ST_WINDOW


async def test_a_room_with_a_thermometer_ignores_the_valves_guess():
    """The valve reads the air at the radiator; the room has a better witness, and
    two answers to one question is how a house ends up arguing with itself."""
    _, bus = await run(house({(f"{VALVE}:window_open", "binary"): (True, 30)}))
    assert published(bus, "heating:room:7", "text") == H.ST_WAITING


async def test_our_own_detection_pauses_a_room_that_cools_too_fast():
    """No contact sensor, no reliance on the valve: a degree and a half gone in a
    tick is not weather."""
    pool = house()
    ctrl, bus = await run(pool)
    assert published(bus, "heating:room:7", "text") == H.ST_WAITING
    pool.state[(SENSOR, "temperature")] = (17.0, 30)  # someone opened the window
    await ctrl.tick()
    assert published(bus, "heating:room:7", "text") == H.ST_WINDOW
    assert commands(bus, VALVE)[-1].args["value"] == 8.0, "the valve is parked at frost"
    assert ctrl._rooms[0].demand is False, "and it stops asking for the boiler"

    pool.state[(SENSOR, "temperature")] = (17.4, 30)  # …and shut it again
    await ctrl.tick()
    assert published(bus, "heating:room:7", "text") == H.ST_WAITING, "recovery ends the pause"


async def test_our_own_detection_gives_up_rather_than_freeze_the_house():
    """A room that never recovers is a cold house, not an open window."""
    pool = house(settings_over={"window_max_pause_s": 60})
    ctrl, bus = await run(pool)
    pool.state[(SENSOR, "temperature")] = (17.0, 30)
    await ctrl.tick()
    assert published(bus, "heating:room:7", "text") == H.ST_WINDOW
    ctrl._window_since[7] = time.time() - 120  # the cap has passed
    await ctrl.tick()
    assert published(bus, "heating:room:7", "text") == H.ST_WAITING

    # …and it must STAY heating. The samples that opened the pause are still the
    # room's recent history, so leaving them in the trace makes the next tick see
    # the same drop and start a fresh pause — the cap would cap nothing, and a room
    # in a cold snap (exactly what it exists for) would never be heated at all.
    for _ in range(3):
        await ctrl.tick()
        assert published(bus, "heating:room:7", "text") == H.ST_WAITING, (
            "the cap must not be defeated by re-detecting the same drop"
        )

    # A genuinely NEW drop, measured after the pause, still pauses the room again.
    pool.state[(SENSOR, "temperature")] = (15.0, 30)
    await ctrl.tick()
    await ctrl.tick()
    assert published(bus, "heating:room:7", "text") == H.ST_WINDOW, (
        "a fresh fall is still a window — the cap suppresses the OLD drop, not detection"
    )


async def test_stale_reading_does_not_heat():
    """A sensor that stopped reporting is a fault, not a cold room: heating on a
    two-day-old number is how a house ends up at 30 °C."""
    _, bus = await run(house({(SENSOR, "temperature"): (19.0, 3 * 3600)}))
    assert commands(bus, BOILER) == []
    assert published(bus, "heating:room:7", "text") == H.ST_STALE


async def test_missing_sensor_is_reported_as_such():
    pool = house()
    del pool.state[(SENSOR, "temperature")]
    _, bus = await run(pool)
    assert commands(bus, BOILER) == []
    assert published(bus, "heating:room:7", "text") == H.ST_NO_SENSOR


async def test_a_room_with_no_thermometer_falls_back_to_the_valve():
    """Biased by the radiator, but a room with only a TRV in it is still heated."""
    pool = house(
        {(VALVE, "temperature"): (18.0, 60)},
        entities=[(VALVE, 7, ["target_temperature", "temperature"]), (BOILER, 17, ["on_off"])],
    )
    ctrl, bus = await run(pool)
    assert ctrl._rooms[0].sensors == []
    assert ctrl._rooms[0].temperature == 18.0
    assert [c.command for c in commands(bus, BOILER)] == ["turn_on"]


async def test_setpoint_is_not_rewritten_once_the_valve_agrees():
    pool = house({(VALVE, "target_temperature"): (H.OPEN_SETPOINT, 60)})
    _, bus = await run(pool)
    assert commands(bus, VALVE) == [], "the valve is already open"


async def test_setpoint_is_clamped_to_the_valve_limits():
    pool = house({(f"{VALVE}:max_temperature", "number"): (20.0, 60)})
    _, bus = await run(pool)
    assert commands(bus, VALVE)[0].args["value"] == 20.0


async def test_a_valve_that_never_echoes_is_reported_faulty():
    """The failure this whole verification exists for: a TRV with a flat battery
    takes the command and does nothing. It must show as broken, not as heating."""
    pool = house()
    ctrl, bus = await run(pool)
    assert published(bus, "heating:room:7", "text") == H.ST_WAITING
    # …the write is now older than the window a slow battery TRV is given
    ctrl._written[VALVE] = (H.OPEN_SETPOINT, time.monotonic() - H.VERIFY_S - 1)
    bus.commands.clear()
    await ctrl.tick()
    assert published(bus, "heating:room:7", "text") == H.ST_VALVE_ERROR
    assert [c.command for c in commands(bus, VALVE)] == ["set_temperature"], "and it is retried"
    await ctrl.tick()
    assert published(bus, "heating:room:7", "text") == H.ST_VALVE_ERROR, (
        "broken between retries too, not for one tick every quarter hour"
    )


async def test_a_faulty_valve_that_takes_the_setting_is_healthy_again():
    pool = house()
    ctrl, bus = await run(pool)
    ctrl._written[VALVE] = (H.OPEN_SETPOINT, time.monotonic() - H.VERIFY_S - 1)
    await ctrl.tick()
    assert published(bus, "heating:room:7", "text") == H.ST_VALVE_ERROR
    pool.state[(VALVE, "target_temperature")] = (H.OPEN_SETPOINT, 60)
    await ctrl.tick()
    assert published(bus, "heating:room:7", "text") == H.ST_WAITING


async def test_a_faulty_valve_is_written_as_soon_as_it_reports_again():
    """A head paired again comes back on its factory setpoint; the slow retry would
    leave its radiator cold for up to a quarter of an hour."""
    pool = house({(VALVE, "target_temperature"): (15.0, 3600)})
    ctrl, bus = await run(pool)
    ctrl._written[VALVE] = (H.OPEN_SETPOINT, time.monotonic() - H.VERIFY_S - 1)
    await ctrl.tick()
    ctrl._sent[VALVE] = time.monotonic() - H.RESEND_S - 1
    bus.commands.clear()
    await ctrl.tick()
    assert commands(bus, VALVE) == [], "silent since the last write: the slow pace"
    pool.state[(VALVE, "target_temperature")] = (15.0, 5)
    await ctrl.tick()
    assert [c.args["value"] for c in commands(bus, VALVE)] == [H.OPEN_SETPOINT]
    await ctrl.tick()
    assert len(commands(bus, VALVE)) == 1, "one write per report, not one per tick"


@pytest.mark.parametrize("published_before,calling", [(True, True), (False, False), (None, False)])
async def test_a_restart_inside_the_band_keeps_what_the_room_was_doing(published_before, calling):
    """At 21.0 against 21 a climbing room keeps calling and a cooling one does not;
    only the demand published before the restart can tell which this is."""
    before = (
        {} if published_before is None else {("heating:room:7", "binary"): (published_before, 60)}
    )
    _, bus = await run(house({(SENSOR, "temperature"): (21.0, 60), **before}))
    assert published(bus, "heating:room:7", "binary") is calling


async def test_a_write_lost_on_the_way_is_sent_again():
    """A command published while the valve's adapter restarts never arrives. Waiting
    out the whole verification window would leave the room on the old setpoint for a
    quarter of an hour and then blame a healthy valve."""
    ctrl, bus = await run(house())
    bus.commands.clear()
    await ctrl.tick()
    assert commands(bus, VALVE) == [], "too soon to tell a lost write from a slow echo"
    ctrl._sent[VALVE] = time.monotonic() - H.RESEND_S - 1
    await ctrl.tick()
    assert [c.args["value"] for c in commands(bus, VALVE)] == [H.OPEN_SETPOINT]
    assert published(bus, "heating:room:7", "text") == H.ST_WAITING, "not yet a faulty valve"


async def test_a_valve_on_its_own_programme_is_put_back_to_manual():
    pool = house(
        {
            (f"{VALVE}:preset", "enum"): ("schedule", 60),
            (f"{VALVE}:preset", "enum_options"): ('["schedule", "manual"]', 60),
        }
    )
    _, bus = await run(pool)
    presets = commands(bus, f"{VALVE}:preset")
    assert [c.args["value"] for c in presets] == ["manual"]


async def test_min_burn_keeps_a_satisfied_house_running():
    """A boiler that just fired is not stopped two minutes later."""
    pool = house({(SENSOR, "temperature"): (22.0, 60)}, boiler_on=True)
    bus = FakeBus()
    ctrl = HeatingController(cast("Bus", bus), cast("Pool", pool), frozenset)
    await ctrl.reload()
    ctrl._boiler_on, ctrl._boiler_since = True, time.time() - 60  # just fired
    await ctrl.tick()
    assert commands(bus, BOILER) == [], "the minimum burn has not elapsed"
    ctrl._boiler_since = time.time() - 400
    await ctrl.tick()
    assert [c.command for c in commands(bus, BOILER)] == ["turn_off"]


async def test_a_restart_does_not_hold_the_boiler_hostage():
    """The anti-cycling clock lives in this process, so the first pass after a
    deploy must be free to act rather than sit out a full minimum-rest."""
    _, bus = await run(house())
    assert [c.command for c in commands(bus, BOILER)] == ["turn_on"]


async def test_switching_the_master_on_fires_an_idle_boiler_at_once():
    """Ticks under master off do not touch the boiler, so they must not restart its
    rest either — the house would wait out ten minutes it already waited months."""
    pool = house(settings_over={"enabled": False})
    ctrl, bus = await run(pool)
    await ctrl.tick()
    assert commands(bus, BOILER) == []
    pool.settings["enabled"] = True
    await ctrl.reload()
    await ctrl.tick()
    assert [c.command for c in commands(bus, BOILER)] == ["turn_on"]


async def test_a_running_boiler_stops_when_every_valve_is_shut():
    """Demand with every valve confirmed closed means the pump is working against a
    dead circuit — the one case that overrides the room's own call for heat."""
    pool = house({(VALVE, "open_close"): (40, 30)}, boiler_on=True)
    ctrl, bus = await run(pool)
    assert commands(bus, BOILER) == []
    pool.state[(VALVE, "open_close")] = (0, 30)
    await ctrl.tick()
    assert [c.command for c in commands(bus, BOILER)] == ["turn_off"]


async def test_a_head_that_only_ever_reports_shut_proves_nothing():
    """Some heads report 0 % whatever the valve does. Read as shut, they would stop
    a boiler that is heating radiators through valves that are wide open."""
    pool = house({(VALVE, "open_close"): (0, 30)}, boiler_on=True)
    ctrl, bus = await run(pool)
    await ctrl.tick()
    assert commands(bus, BOILER) == []


async def test_an_unknown_valve_position_never_blocks_a_start():
    """Only positive evidence stops the boiler: the four TRVs that report no
    position at all must not be read as 'shut'."""
    pool = house(boiler_on=False)
    _, bus = await run(pool)
    assert [c.command for c in commands(bus, BOILER)] == ["turn_on"]


async def test_empty_house_uses_the_away_setpoint():
    pool = house(
        {("helper:house_empty", "boolean"): (True, 60, 3600)},
        settings_over={
            "away_helper": "helper:house_empty",
            "targets": {"comfort": 21.0, "away": 16.0},
        },
    )
    _, bus = await run(pool)
    assert published(bus, "heating:room:7", "target_temperature") == 16.0


async def test_a_house_empty_for_a_moment_is_not_away():
    """The flag follows phones; one GPS fix off by a street is not an empty house."""
    pool = house(
        {("helper:house_empty", "boolean"): (True, 60, 120)},
        settings_over={
            "away_helper": "helper:house_empty",
            "targets": {"comfort": 21.0, "away": 16.0},
        },
    )
    _, bus = await run(pool)
    assert published(bus, "heating:room:7", "target_temperature") == 21.0


async def test_the_room_thermometer_opens_and_shuts_the_valve():
    """The valve is an actuator. Its own thermometer sits on the radiator — here it
    reads 30 on a hot one — and is not asked: the room is at 19, so it opens."""
    pool = house({(VALVE, "temperature"): (30.0, 60)})
    ctrl, bus = await run(pool)
    assert [c.args["value"] for c in commands(bus, VALVE)] == [H.OPEN_SETPOINT]
    assert published(bus, "heating:room:7", "target_temperature") == 21.0
    pool.state[(VALVE, "target_temperature")] = (H.OPEN_SETPOINT, 30)
    pool.state[(SENSOR, "temperature")] = (21.5, 30)
    bus.commands.clear()
    await ctrl.tick()
    assert [c.args["value"] for c in commands(bus, VALVE)] == [H.SHUT_SETPOINT]


async def test_without_a_room_thermometer_the_valve_regulates_itself():
    """No better witness than the valve's own reading, so the valve keeps deciding."""
    pool = house(
        {(VALVE, "temperature"): (18.0, 60)},
        entities=[(VALVE, 7, ["target_temperature", "temperature"]), (BOILER, 17, ["on_off"])],
    )
    _, bus = await run(pool)
    assert [c.args["value"] for c in commands(bus, VALVE)] == [21.0]


@pytest.mark.parametrize(
    "left,handed", [(H.OPEN_SETPOINT, [21.0]), (H.SHUT_SETPOINT, [21.0]), (19.0, [])]
)
async def test_switching_heating_off_hands_every_valve_back(left, handed):
    pool = house({(VALVE, "target_temperature"): (left, 60)}, settings_over={"enabled": False})
    _, bus = await run(pool)
    assert [c.args["value"] for c in commands(bus, VALVE)] == handed


ROOM_PRESENCE = "esphome:study:occupancy"
WITH_PRESENCE = [*ENTITIES, (ROOM_PRESENCE, 7, ["occupancy"])]


def empty_room(presence, **room_over):
    return house(
        {(SENSOR, "temperature"): (21.5, 60), **presence},
        settings_over={"targets": {"comfort": 22.0, "eco": 19.0}},
        room_over={"eco_when_empty": True, **room_over},
        entities=WITH_PRESENCE,
    )


async def test_a_room_nobody_is_in_runs_eco():
    """Quiet for longer than the hold: comfort drops to eco, and the card says why
    the target is lower rather than just showing a smaller number."""
    _, bus = await run(empty_room({(ROOM_PRESENCE, "occupancy"): (False, 60, 3600)}))
    assert published(bus, "heating:room:7", "target_temperature") == 19.0
    assert published(bus, "heating:room:7", "text") == H.ST_VACANT
    assert not commands(bus, BOILER), "21.5 in an empty room is warm enough"


@pytest.mark.parametrize(
    "presence",
    [
        {(ROOM_PRESENCE, "occupancy"): (True, 60, 3600)},  # someone is in
        {(ROOM_PRESENCE, "occupancy"): (False, 60, 600)},  # just left
        {},  # never reported
    ],
)
async def test_a_room_someone_might_be_in_stays_comfortable(presence):
    _, bus = await run(empty_room(presence))
    assert published(bus, "heating:room:7", "target_temperature") == 22.0
    assert published(bus, "heating:room:7", "text") == H.ST_WAITING


async def test_a_presence_sensor_that_dropped_off_cannot_vouch_for_an_empty_room():
    _, bus = await run(
        empty_room({(ROOM_PRESENCE, "occupancy"): (False, 60, 3600)}), unreachable={ROOM_PRESENCE}
    )
    assert published(bus, "heating:room:7", "target_temperature") == 22.0


async def test_an_empty_room_stays_comfortable_unless_it_asked_for_eco():
    _, bus = await run(
        empty_room({(ROOM_PRESENCE, "occupancy"): (False, 60, 3600)}, eco_when_empty=False)
    )
    assert published(bus, "heating:room:7", "target_temperature") == 22.0


async def test_unchanged_decisions_are_not_republished():
    """Re-emitting every value each tick would bury the transitions in history."""
    ctrl, bus = await run(house())
    bus.states.clear()
    await ctrl.tick()
    assert bus.states == []


async def test_invalid_room_config_is_skipped_not_fatal(caplog):
    pool = house()
    pool.rooms.append((9, "Broken", {"offset": 99}))
    ctrl, bus = await run(pool)
    assert [r.area_id for r in ctrl._rooms] == [7], "the bad room is dropped, the good one runs"
    assert [c.command for c in commands(bus, BOILER)] == ["turn_on"]
    # …and it says so ONCE: a config that stays broken must not fill the log with
    # the same line every half-minute for the rest of the winter. Proven against a
    # FRESH controller, so the first reload is seen to log before the repeats are
    # seen not to — a silent logger would fail this, not pass it.
    caplog.set_level("ERROR", logger="dida.automation.heating")
    caplog.clear()
    fresh = HeatingController(cast("Bus", FakeBus()), cast("Pool", pool), frozenset)
    await fresh.reload()
    assert len([r for r in caplog.records if "invalid" in r.message]) == 1, "the fault is reported"
    await fresh.reload()
    await fresh.reload()
    assert len([r for r in caplog.records if "invalid" in r.message]) == 1, "…and not repeated"


async def test_a_room_that_may_not_start_the_boiler_does_not():
    """The toilet being half a degree down is a poor reason to fire the burner."""
    pool = house(room_over={"can_call_boiler": False})
    _, bus = await run(pool)
    assert commands(bus, BOILER) == [], "it wants heat, but it may not ask for it"
    assert commands(bus, VALVE)[0].args["value"] == H.OPEN_SETPOINT, (
        "…and it takes heat the boiler makes for others"
    )


async def test_a_room_that_may_not_start_the_boiler_does_not_keep_it_burning():
    """It takes heat while the boiler runs for someone else — once nobody else is
    calling, a room still 2 °C short is no reason to keep burning (24.10.2026: two
    such rooms held the house's boiler on for twenty minutes)."""
    _, bus = await run(house(room_over={"can_call_boiler": False}, boiler_on=True))
    assert published(bus, "heating:room:7", "binary") is True, "the room still wants heat"
    assert [c.command for c in commands(bus, BOILER)] == ["turn_off"]


async def test_heating_means_the_boiler_is_running():
    """A room that calls while the boiler is off is waiting for it, not heating — the
    card read "Heating" over a cold radiator in a room barred from firing it."""
    _, bus = await run(house(boiler_on=True))
    assert published(bus, "heating:room:7", "text") == H.ST_HEATING
    _, bus = await run(house(room_over={"can_call_boiler": False}))
    assert published(bus, "heating:room:7", "text") == H.ST_WAITING


async def test_the_boiler_waits_for_a_quorum():
    pool = house(settings_over={"min_calling": 2})
    _, bus = await run(pool)
    assert commands(bus, BOILER) == [], "one room calling is not enough to start"


async def test_a_room_offset_shifts_the_house_setpoint():
    _, bus = await run(house(room_over={"offset": -1.5}))
    assert published(bus, "heating:room:7", "target_temperature") == 19.5


async def test_a_contact_sensor_in_the_room_pauses_it():
    """A window sensor is a better witness than a valve inferring a draught."""
    pool = house(
        {("mqtt:windowbedroom", "contact"): (True, 30)},
        entities=[*ENTITIES, ("mqtt:windowbedroom", 7, ["contact", "battery"])],
    )
    _, bus = await run(pool)
    assert published(bus, "heating:room:7", "text") == H.ST_WINDOW
    assert commands(bus, VALVE)[0].args["value"] == 8.0
    assert commands(bus, BOILER) == []


async def test_the_valves_own_detection_is_switched_on_only_where_it_is_needed():
    """A room with no thermometer has nothing else to detect with, so the valve's
    built-in version — which ships OFF — is switched on for it."""
    pool = house(
        {(f"{VALVE}:window_detection", "boolean"): (False, 60), (VALVE, "temperature"): (19.0, 60)},
        entities=[(VALVE, 7, ["target_temperature", "temperature"]), (BOILER, 17, ["on_off"])],
    )
    _, bus = await run(pool)
    assert [c.command for c in commands(bus, f"{VALVE}:window_detection")] == ["turn_on"]


async def test_the_valve_does_not_second_guess_our_own_detection():
    pool = house({(f"{VALVE}:window_detection", "boolean"): (True, 60)})
    _, bus = await run(pool)
    assert [c.command for c in commands(bus, f"{VALVE}:window_detection")] == ["turn_off"]


async def test_a_room_with_a_contact_sensor_leaves_the_valve_detection_alone():
    """With a real sensor the valve's guesswork is redundant — and it closing the
    radiator on its own is exactly the second controller we avoid everywhere else."""
    pool = house(
        {
            (f"{VALVE}:window_detection", "boolean"): (True, 60),
            ("mqtt:windowbedroom", "contact"): (False, 30),
        },
        entities=[*ENTITIES, ("mqtt:windowbedroom", 7, ["contact"])],
    )
    _, bus = await run(pool)
    assert [c.command for c in commands(bus, f"{VALVE}:window_detection")] == ["turn_off"]


async def test_window_pause_off_switches_the_valve_detection_off_too():
    pool = house(
        {(f"{VALVE}:window_detection", "boolean"): (True, 60)}, room_over={"window_pause": False}
    )
    _, bus = await run(pool)
    assert [c.command for c in commands(bus, f"{VALVE}:window_detection")] == ["turn_off"]


# A Sonoff head: no presets, its programme is a system mode, and it exposes an opening
# limit, a PID, an external-thermometer input and a fault register.
SONOFF = {
    (f"{VALVE}:system_mode", "enum"): ("auto", 60),
    (f"{VALVE}:system_mode", "enum_options"): ('["off", "auto", "heat"]', 60),
    (f"{VALVE}:heating_valve_position", "number"): (50.0, 60),
    (f"{VALVE}:heating_valve_position", "number_options"): (
        '{"min": 0, "max": 100, "step": 1}',
        60,
    ),
    (f"{VALVE}:smart_temperature_control", "boolean"): (True, 60),
    (f"{VALVE}:temperature_sensor_select", "enum"): ("local_temperature", 60),
    (f"{VALVE}:temperature_sensor_select", "enum_options"): (
        '["local_temperature", "remote_temperature", "remote_source_offline"]',
        60,
    ),
    (f"{VALVE}:external_temperature_input", "number_options"): (
        '{"min": 0, "max": 99.9, "step": 0.1}',
        60,
    ),
    (f"{VALVE}:fault_status", "text"): ("none", 60),
}


def options(bus, facet):
    return [c.args.get("value", c.command) for c in commands(bus, f"{VALVE}:{facet}")]


async def test_a_head_without_presets_is_held_in_heat_not_on_its_programme():
    _, bus = await run(house(SONOFF))
    assert options(bus, "system_mode") == ["heat"]


async def test_a_head_with_presets_is_held_by_its_preset_alone():
    pool = house(
        {
            (f"{VALVE}:preset", "enum"): ("manual", 60),
            (f"{VALVE}:system_mode", "enum"): ("auto", 60),
            (f"{VALVE}:system_mode", "enum_options"): ('["heat", "auto", "off"]', 60),
        }
    )
    _, bus = await run(pool)
    assert commands(bus, f"{VALVE}:system_mode") == [], "a Tuya head's mode follows its preset"


async def test_a_head_opens_fully_while_heating_with_its_pid_off():
    _, bus = await run(house(SONOFF))
    assert options(bus, "heating_valve_position") == [H.HEATING_VALVE_POSITION]
    smart = commands(bus, f"{VALVE}:smart_temperature_control")
    assert [(c.command, c.args) for c in smart] == [("turn_off", {})]


async def test_the_room_reading_is_fed_to_a_head_that_takes_one():
    ctrl, bus = await run(house(SONOFF))
    assert options(bus, "external_temperature_input") == [19.0]
    assert options(bus, "temperature_sensor_select") == ["remote_temperature"]

    fake(ctrl._pool, FakePool).state[(f"{VALVE}:external_temperature_input", "number")] = (19.0, 5)
    bus.commands.clear()
    await ctrl.tick()
    assert options(bus, "external_temperature_input") == [], (
        "an echoed, recent reading is not resent"
    )

    ctrl._sent[f"{VALVE}:external_temperature_input"] = time.monotonic() - H.FEED_S - 1
    await ctrl.tick()
    assert options(bus, "external_temperature_input") == [19.0], (
        "but it is refreshed before the head gives up on it"
    )


async def test_a_moving_room_reading_is_fed_again():
    ctrl, bus = await run(house(SONOFF))
    fake(ctrl._pool, FakePool).state[(f"{VALVE}:external_temperature_input", "number")] = (19.0, 5)
    fake(ctrl._pool, FakePool).state[(SENSOR, "temperature")] = (19.0 + H.FEED_DELTA, 5)
    ctrl._sent[f"{VALVE}:external_temperature_input"] = time.monotonic() - H.RESEND_S - 1
    bus.commands.clear()
    await ctrl.tick()
    assert options(bus, "external_temperature_input") == [19.2]


async def test_a_head_that_never_takes_the_reading_is_a_valve_error_and_written_less():
    """A head that stops taking writes never echoes the reading, so it looks as if the
    room moved on every tick: it must be resent like any unechoed write, then
    reported and slowed down, not written every two minutes for good."""
    feed = f"{VALVE}:external_temperature_input"
    ctrl, bus = await run(house({**SONOFF, (feed, "number"): (17.0, 3600)}))
    assert options(bus, "external_temperature_input") == [19.0]
    bus.commands.clear()
    await ctrl.tick()
    assert options(bus, "external_temperature_input") == [], (
        "too soon to tell a lost write from a slow echo"
    )
    ctrl._sent[feed] = time.monotonic() - H.RESEND_S - 1
    await ctrl.tick()
    assert options(bus, "external_temperature_input") == [19.0]
    assert published(bus, "heating:room:7", "text") != H.ST_VALVE_ERROR, "not yet a faulty valve"

    ctrl._written[feed] = (19.0, time.monotonic() - H.VERIFY_S - 1)
    ctrl._sent[feed] = time.monotonic() - H.RESEND_S - 1
    bus.commands.clear()
    await ctrl.tick()
    assert published(bus, "heating:room:7", "text") == H.ST_VALVE_ERROR
    assert options(bus, "external_temperature_input") == [], (
        "a broken head is retried at the slow pace"
    )
    ctrl._sent[feed] = time.monotonic() - H.VERIFY_S - 1
    await ctrl.tick()
    assert options(bus, "external_temperature_input") == [19.0]

    fake(ctrl._pool, FakePool).state[(feed, "number")] = (19.0, 5)
    await ctrl.tick()
    assert published(bus, "heating:room:7", "text") != H.ST_VALVE_ERROR, (
        "an echo makes it healthy again"
    )


async def test_a_room_that_moves_while_the_head_echoes_is_never_a_valve_error():
    feed = f"{VALVE}:external_temperature_input"
    ctrl, _ = await run(house(SONOFF))
    fake(ctrl._pool, FakePool).state[(feed, "number")] = (19.0, 5)
    await ctrl.tick()
    assert feed not in ctrl._written, "an echoed reading leaves nothing pending"
    fake(ctrl._pool, FakePool).state[(SENSOR, "temperature")] = (19.4, 5)
    ctrl._sent[feed] = time.monotonic() - H.RESEND_S - 1
    await ctrl.tick()
    assert ctrl._written[feed][0] == 19.4
    fake(ctrl._pool, FakePool).state[(feed, "number")] = (19.4, 5)
    await ctrl.tick()
    assert feed not in ctrl._written


async def test_a_head_in_a_room_without_a_thermometer_uses_its_own():
    pool = house(
        {
            **SONOFF,
            (f"{VALVE}:temperature_sensor_select", "enum"): ("remote_temperature", 60),
            (VALVE, "temperature"): (19.0, 60),
        },
        entities=[(VALVE, 7, ["target_temperature", "temperature"]), (BOILER, 17, ["on_off"])],
    )
    _, bus = await run(pool)
    assert options(bus, "temperature_sensor_select") == ["local_temperature"]
    assert options(bus, "external_temperature_input") == []


async def test_a_sensor_vocabulary_we_do_not_know_is_a_valve_error_not_a_crash():
    pool = house(
        {
            **SONOFF,
            (f"{VALVE}:temperature_sensor_select", "enum"): ("internal", 60),
            (f"{VALVE}:temperature_sensor_select", "enum_options"): (
                '["internal", "external", "external_2", "external_3"]',
                60,
            ),
        }
    )
    _, bus = await run(pool)
    assert options(bus, "temperature_sensor_select") == []
    assert published(bus, "heating:room:7", "text") == H.ST_VALVE_ERROR
    assert commands(bus, BOILER), "the rest of the tick still runs"


async def test_a_fault_the_head_reports_is_a_valve_error():
    _, bus = await run(
        house(
            {**SONOFF, (f"{VALVE}:fault_status", "text"): ("valve_adjustment_issue_detected", 60)}
        )
    )
    assert published(bus, "heating:room:7", "text") == H.ST_VALVE_ERROR
    _, bus = await run(house(SONOFF))
    assert published(bus, "heating:room:7", "text") != H.ST_VALVE_ERROR


async def test_a_setting_the_head_will_not_take_is_a_valve_error():
    ctrl, _ = await run(house(SONOFF))
    ctrl._written[f"{VALVE}:heating_valve_position"] = (
        H.HEATING_VALVE_POSITION,
        time.monotonic() - H.VERIFY_S - 1,
    )
    ctrl._bus = bus = cast("Bus", FakeBus())
    await ctrl.tick()
    assert published(bus, "heating:room:7", "text") == H.ST_VALVE_ERROR


async def test_a_sonoff_heads_window_detection_follows_the_room_too():
    _, bus = await run(house({**SONOFF, (f"{VALVE}:open_window", "boolean"): (True, 60)}))
    assert [c.command for c in commands(bus, f"{VALVE}:open_window")] == ["turn_off"]


# A Monday in a Zagreb winter, so "half five in the morning" means that here too.
def monday_at(hour: int, minute: int = 0) -> float:
    from datetime import datetime
    from zoneinfo import ZoneInfo

    return datetime(2026, 1, 5, hour, minute, tzinfo=ZoneInfo("Europe/Zagreb")).timestamp()


PREHEAT_HOUSE = {
    "mode": "auto",
    "schedule": [
        {"days": [0, 1, 2, 3, 4, 5, 6], "at": "06:30", "profile": "comfort"},
        {"days": [0, 1, 2, 3, 4, 5, 6], "at": "23:00", "profile": "night"},
    ],
    "targets": {"comfort": 21.0, "night": 18.0},
    "preheat_rate": 20.0,
    "preheat_reference": 10.0,
    "preheat_cold_factor": 0.04,
}


async def test_the_room_is_warm_at_half_six_not_starting_then():
    """Optimum start. 18 → 21 with 5 °C outside is 3 × 20 × 1.2 = 72 minutes, so the
    climb begins around 05:18 and the room ARRIVES at the scheduled temperature."""
    pool = house({(SENSOR, "temperature"): (18.0, 60)}, settings_over=PREHEAT_HOUSE, outdoor=5.0)
    bus = FakeBus()
    ctrl = HeatingController(cast("Bus", bus), cast("Pool", pool), frozenset)
    await ctrl.reload()

    await ctrl.tick(monday_at(4, 30))
    assert ctrl._rooms[0].target == 18.0, "still the night step, two hours out"
    assert ctrl._rooms[0].status == H.ST_IDLE

    await ctrl.tick(monday_at(5, 30))
    assert ctrl._rooms[0].target == 21.0, "inside the climb, so the morning target already"
    assert ctrl._rooms[0].status == H.ST_PREHEAT


@pytest.mark.parametrize("someone_in,target", [(False, 18.0), (True, 21.0)])
async def test_an_empty_room_does_not_climb_to_comfort(someone_in, target):
    """At 05:30 an occupied room is already climbing to 21 for half six. An empty one
    would only be held at eco when comfort starts, so climbing past it is gas spent
    on nobody: 18 → 19 needs 24 minutes, so at 05:30 it is still at night."""
    since = time.time() - monday_at(4, 0)
    pool = house(
        {
            (SENSOR, "temperature"): (18.0, 60),
            (ROOM_PRESENCE, "occupancy"): (someone_in, 60, since),
        },
        settings_over={**PREHEAT_HOUSE, "targets": {"comfort": 21.0, "eco": 19.0, "night": 18.0}},
        room_over={"eco_when_empty": True},
        entities=WITH_PRESENCE,
    )
    bus = FakeBus()
    ctrl = HeatingController(cast("Bus", bus), cast("Pool", pool), frozenset)
    await ctrl.reload()
    await ctrl.tick(monday_at(5, 30))
    assert ctrl._rooms[0].target == target


async def test_a_colder_morning_starts_earlier():
    pool = house({(SENSOR, "temperature"): (18.0, 60)}, settings_over=PREHEAT_HOUSE, outdoor=-10.0)
    bus = FakeBus()
    ctrl = HeatingController(cast("Bus", bus), cast("Pool", pool), frozenset)
    await ctrl.reload()
    # -10 outside stretches the same climb to 3 × 20 × 1.8 = 108 min → from ~04:42.
    await ctrl.tick(monday_at(4, 30))
    assert ctrl._rooms[0].target == 18.0
    await ctrl.tick(monday_at(5, 0))
    assert ctrl._rooms[0].status == H.ST_PREHEAT, "colder outside, so it sets off sooner"


async def test_a_pinned_mode_is_not_second_guessed_by_preheat():
    """`comfort` pinned is a statement about now; starting early would override the
    person who just made it."""
    sched = [{"days": [0, 1, 2, 3, 4, 5, 6], "at": "06:30", "profile": "comfort"}]
    pool = house(settings_over={"mode": "comfort", "schedule": sched})
    ctrl, _ = await run(pool)
    assert ctrl._rooms[0].status == H.ST_WAITING


async def test_the_frost_floor_rises_with_the_weather():
    """A room switched off in a cold snap gets a higher freeze guard, not the mild
    one it would hold in April."""
    pool = house(
        outdoor=-10.0,
        room_over={"enabled": False},
        settings_over={"frost_target": 8.0, "frost_per_degree": 0.3},
    )
    _, bus = await run(pool)
    assert commands(bus, VALVE)[0].args["value"] == 11.0


# --- a device that dropped off the network is not a witness ----------------------


async def test_a_window_contact_that_dropped_off_while_open_does_not_hold_the_room_at_frost():
    open_window = {("mqtt:windowbedroom", "contact"): (True, 30)}
    with_contact = [*ENTITIES, ("mqtt:windowbedroom", 7, ["contact", "battery"])]
    _, bus = await run(
        house(open_window, entities=with_contact), unreachable=["mqtt:windowbedroom"]
    )
    assert published(bus, "heating:room:7", "text") == H.ST_WAITING
    _, bus = await run(house(open_window, entities=with_contact))
    assert published(bus, "heating:room:7", "text") == H.ST_WINDOW


async def test_an_unreachable_thermometer_is_stale_at_once_not_after_two_hours():
    _, bus = await run(house(), unreachable=[SENSOR])
    assert published(bus, "heating:room:7", "text") == H.ST_STALE
    assert commands(bus, BOILER) == []


async def test_no_boiler_decision_on_a_relay_that_is_not_reporting(caplog):
    caplog.set_level("ERROR", logger="dida.automation.heating")
    ctrl, bus = await run(house(), unreachable=[BOILER])
    assert commands(bus, BOILER) == []
    assert published(bus, "heating:system", "binary") is None
    await ctrl.tick()
    assert len([r for r in caplog.records if "state unknown" in r.message]) == 1
    _, bus = await run(house())
    assert [c.command for c in commands(bus, BOILER)] == ["turn_on"]
