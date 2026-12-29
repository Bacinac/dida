"""Regression tests for transition-aware automation triggering (audit A1/A2/A3).

Run inside the automation image (has dida_core + dida_automation installed):
    docker run --rm -v /mnt/docker/dida:/w -w /w --entrypoint sh dida/automation:latest \
      -c "python tests/test_automation_transitions.py"

No DB/NATS needed — a fake pool/bus stands in. Asserts:
  A1 — a `to=` trigger fires on the transition INTO the value, NOT on an
       unchanged re-report (the z2m-checkin / esphome-reconnect re-fire bug).
  A2 — a `for_seconds` hold does NOT restart on an unchanged re-report (a
       periodic reporter could otherwise push the fire out forever), and cancels
       when the value moves away.
  STALE — a JetStream-replayed event older than STALE_EVENT_NS updates the cache
       but never fires an action, and is cache-only for holds: it neither arms nor
       cancels one (H — a stale move-away must not drop a reconstructed hold).
"""

import asyncio
import contextlib
import time
from typing import TYPE_CHECKING, Any, cast, override

import msgspec
import pytest
from dida_automation.__main__ import (
    FIRE_RATE_LIMIT,
    STALE_EVENT_NS,
    AutomationEngine,
    Helper,
    Rule,
)
from dida_core import Action, AutomationDef, Condition, StateUpdate, Trigger
from dida_core.need import need
from doubles import fake

if TYPE_CHECKING:
    from asyncpg import Pool
    from dida_core.bus import Bus as RealBus


class FakeBus:
    def __init__(self):
        self.commands = []

    async def publish_command(self, cmd):
        self.commands.append(cmd)

    async def publish_state(self, upd):
        pass


class FakePool:
    async def execute(self, *a, **k):
        pass

    async def fetch(self, *a, **k):
        return []

    async def fetchval(self, *a, **k):
        return None

    async def fetchrow(self, *a, **k):
        return None


def upd(eid, cap, val, *, age_s: float = 0.0, source_lag_s: float = 0.0):
    # The staleness gate reads `received_ns`, the bus's own clock. Default = a fresh
    # event; age_s simulates a JetStream replay of an old one, source_lag_s a device
    # or peer whose clock runs behind.
    now = time.time_ns()
    return StateUpdate(
        entity_id=eid,
        capability=cap,
        value=val,
        adapter="test",
        ts_ns=now - int((age_s + source_lag_s) * 1e9),
        received_ns=now - int(age_s * 1e9),
    )


async def test_a1_fires_on_transition_not_on_rereport():
    eng = AutomationEngine(cast("RealBus", FakeBus()), cast("Pool", FakePool()))
    defn = AutomationDef(
        triggers=[Trigger(entity_id="mqtt:door", capability="contact", to=True)],
        actions=[Action(entity_id="mqtt:siren", capability="on_off", command="turn_on")],
    )
    eng._rules = [Rule(1, "alarm", defn)]
    eng._last = {("mqtt:door", "contact"): False}

    await eng.on_event(upd("mqtt:door", "contact", True))
    await asyncio.sleep(0.02)
    assert len(fake(eng._bus, FakeBus).commands) == 1, (
        "should fire once on the false->true transition"
    )

    await eng.on_event(upd("mqtt:door", "contact", True))  # unchanged re-report
    await asyncio.sleep(0.02)
    assert len(fake(eng._bus, FakeBus).commands) == 1, "must NOT re-fire on an unchanged re-report"


async def test_a2_hold_not_restarted_by_rereport():
    eng = AutomationEngine(cast("RealBus", FakeBus()), cast("Pool", FakePool()))
    defn = AutomationDef(
        triggers=[Trigger(entity_id="mqtt:pir", capability="occupancy", to=False, for_seconds=300)],
        actions=[Action(entity_id="mqtt:light", capability="on_off", command="turn_off")],
    )
    eng._rules = [Rule(2, "lights-off", defn)]
    eng._last = {("mqtt:pir", "occupancy"): True}

    await eng.on_event(upd("mqtt:pir", "occupancy", False))
    task1 = eng._pending.get((2, 0))
    assert task1 is not None, "hold should start on the true->false transition"

    await eng.on_event(upd("mqtt:pir", "occupancy", False))  # unchanged re-report
    assert eng._pending.get((2, 0)) is task1, "unchanged re-report must NOT restart the hold"

    await eng.on_event(upd("mqtt:pir", "occupancy", True))  # move away
    assert eng._pending.get((2, 0)) is None, "hold cancelled when value leaves the condition"
    await asyncio.sleep(0.02)
    assert task1.cancelled() or task1.done()


async def test_hold_fire_not_cancelled_by_moveaway():
    # Once a hold has passed its sleep + re-confirm and COMMITS to fire, a move-away
    # arriving mid-fire must NOT cancel the side-effecting sequence partway (a gate
    # left half-actuated). The fire un-registers from `_pending` before running, so
    # the move-away's cancel finds nothing to cancel.
    class ConfirmPool(FakePool):
        @override
        async def fetchval(self, *a, **k):
            return False  # re-confirm sees the value still held → proceed to fire

    eng = AutomationEngine(cast("RealBus", FakeBus()), cast("Pool", ConfirmPool()))
    defn = AutomationDef(
        triggers=[
            Trigger(entity_id="mqtt:pir", capability="occupancy", to=False, for_seconds=0.05)
        ],
        actions=[Action(entity_id="mqtt:gate", capability="on_off", command="turn_on")],
    )
    eng._rules = [Rule(3, "gate", defn)]
    eng._last = {("mqtt:pir", "occupancy"): True}

    seen: dict[str, Any] = {}

    async def slow_fire(rule, trig, update):
        seen["pending_at_fire"] = eng._pending.get((3, 0))  # must be None (un-registered)
        await asyncio.sleep(0.15)  # a multi-step physical sequence
        seen["done"] = True

    eng._fire = slow_fire
    await eng.on_event(upd("mqtt:pir", "occupancy", False))  # arm the hold
    assert eng._pending.get((3, 0)) is not None, "hold armed on the transition"

    await asyncio.sleep(
        0.10
    )  # for_seconds (0.05) elapses → sleep+reconfirm pass → _fire is now running
    await eng.on_event(upd("mqtt:pir", "occupancy", True))  # MOVE-AWAY mid-fire
    await asyncio.sleep(0.20)  # let the fire finish

    assert seen.get("pending_at_fire") is None, "hold un-registered from _pending BEFORE firing"
    assert seen.get("done") is True, "the fire ran to completion despite the mid-fire move-away"


async def test_reconstruct_holds_rearms_mid_countdown():
    # After a restart mid-hold, an enabled held rule whose value STILL equals `to`
    # re-arms the REMAINING time (a deploy mid-countdown mustn't leave lights on all
    # night); a rule whose value moved away is NOT re-armed.
    defn = AutomationDef(
        triggers=[Trigger(entity_id="mqtt:pir", capability="occupancy", to=False, for_seconds=300)],
        actions=[Action(entity_id="mqtt:light", capability="on_off", command="turn_off")],
    )

    class HeldPool(FakePool):
        @override
        async def fetchrow(self, *a, **k):
            return {
                "value": False,
                "age": 100.0,
                "evaluated": False,
            }  # value == to(False), 100s already elapsed

    eng = AutomationEngine(cast("RealBus", FakeBus()), cast("Pool", HeldPool()))
    eng._rules = [Rule(7, "lights-off", defn)]
    await eng.reconstruct_holds()
    task = eng._pending.get((7, 0))
    assert task is not None, "a mid-countdown hold is re-armed on boot"
    task.cancel()  # 200s remaining — don't actually wait it out
    with contextlib.suppress(asyncio.CancelledError):
        await task

    class MovedAwayPool(FakePool):
        @override
        async def fetchrow(self, *a, **k):
            return {
                "value": True,
                "age": 100.0,
                "evaluated": False,
            }  # value != to → no longer qualifies

    eng2 = AutomationEngine(cast("RealBus", FakeBus()), cast("Pool", MovedAwayPool()))
    eng2._rules = [Rule(8, "lights-off", defn)]
    await eng2.reconstruct_holds()
    assert eng2._pending.get((8, 0)) is None, "not re-armed once the value no longer qualifies"


@pytest.mark.parametrize("evaluated,fires", [(True, False), (None, True)])
async def test_a_boot_fires_an_expired_hold_only_if_no_run_evaluated_it(evaluated, fires):
    # Expired before the restart: evaluated by the instance that was running — acted
    # on or not — so a deploy leaves it be; expired while nothing ran, it fires now.
    defn = AutomationDef(
        triggers=[Trigger(entity_id="mqtt:pir", capability="occupancy", to=False, for_seconds=300)],
        actions=[Action(entity_id="mqtt:light", capability="on_off", command="turn_off")],
    )

    class ExpiredPool(FakePool):
        @override
        async def fetchrow(self, *a, **k):
            return {"value": False, "age": 400.0, "evaluated": evaluated}

        @override
        async def fetchval(self, *a, **k):
            return False

    bus = FakeBus()
    eng = AutomationEngine(cast("RealBus", bus), cast("Pool", ExpiredPool()))
    eng._rules = [Rule(9, "lights-off", defn)]
    await eng.reconstruct_holds()
    await asyncio.sleep(0.05)
    assert len(bus.commands) == (1 if fires else 0)


async def test_to_none_fires_only_on_change():
    eng = AutomationEngine(cast("RealBus", FakeBus()), cast("Pool", FakePool()))
    defn = AutomationDef(
        triggers=[Trigger(entity_id="mqtt:btn", capability="number")],
        actions=[Action(entity_id="mqtt:x", capability="on_off", command="turn_on")],
    )
    eng._rules = [Rule(3, "onchange", defn)]
    eng._last = {("mqtt:btn", "number"): 5.0}

    await eng.on_event(upd("mqtt:btn", "number", 5.0))  # unchanged
    await asyncio.sleep(0.02)
    assert len(fake(eng._bus, FakeBus).commands) == 0

    await eng.on_event(upd("mqtt:btn", "number", 6.0))  # changed
    await asyncio.sleep(0.02)
    assert len(fake(eng._bus, FakeBus).commands) == 1


async def test_stale_events_update_cache_but_never_act():
    stale_age = (STALE_EVENT_NS / 1e9) + 10
    eng = AutomationEngine(cast("RealBus", FakeBus()), cast("Pool", FakePool()))
    fire_defn = AutomationDef(
        triggers=[Trigger(entity_id="mqtt:door", capability="contact", to=True)],
        actions=[Action(entity_id="mqtt:siren", capability="on_off", command="turn_on")],
    )
    hold_defn = AutomationDef(
        triggers=[Trigger(entity_id="mqtt:pir", capability="occupancy", to=False, for_seconds=300)],
        actions=[Action(entity_id="mqtt:light", capability="on_off", command="turn_off")],
    )
    eng._rules = [Rule(1, "alarm", fire_defn), Rule(2, "lights-off", hold_defn)]
    eng._last = {("mqtt:door", "contact"): False, ("mqtt:pir", "occupancy"): True}

    # stale transition into `to` — cache updates, NO fire
    await eng.on_event(upd("mqtt:door", "contact", True, age_s=stale_age))
    await asyncio.sleep(0.02)
    assert len(fake(eng._bus, FakeBus).commands) == 0, (
        "stale replayed event must NOT fire an action"
    )
    assert eng._last[("mqtt:door", "contact")] is True, "stale event must still update the cache"

    # stale qualifying event — NO hold armed
    await eng.on_event(upd("mqtt:pir", "occupancy", False, age_s=stale_age))
    assert eng._pending.get((2, 0)) is None, "stale event must NOT arm a hold"

    # a stale move-away must NOT cancel a pending hold (H): it's older than the state
    # reconstruct armed from, and being stale it could never re-arm — only a FRESH
    # move-away cancels. First arm a REAL hold: the stale replay above already caught
    # the cache up to False, so a plain re-report of False is no longer a transition
    # (correctly won't arm) — we must go occupied→idle afresh to arm.
    await eng.on_event(upd("mqtt:pir", "occupancy", True))  # fresh: occupied again
    await eng.on_event(upd("mqtt:pir", "occupancy", False))  # fresh transition → arms
    hold = eng._pending.get((2, 0))
    assert hold is not None
    await eng.on_event(upd("mqtt:pir", "occupancy", True, age_s=stale_age))  # stale move-away
    assert eng._pending.get((2, 0)) is hold, "stale move-away must NOT cancel the hold (H)"
    await eng.on_event(upd("mqtt:pir", "occupancy", True))  # fresh move-away
    assert eng._pending.get((2, 0)) is None, "fresh move-away DOES cancel the hold"
    await asyncio.sleep(0.02)


async def test_a_source_clock_running_behind_does_not_make_triggers_stale():
    """A peer installation or a device whose clock lags reported every event as old,
    and every rule it triggered was skipped without a word."""
    eng = AutomationEngine(cast("RealBus", FakeBus()), cast("Pool", FakePool()))
    eng._rules = [
        Rule(
            1,
            "alarm",
            AutomationDef(
                triggers=[Trigger(entity_id="peer:door", capability="contact", to=True)],
                actions=[Action(entity_id="mqtt:siren", capability="on_off", command="turn_on")],
            ),
        )
    ]
    eng._last = {("peer:door", "contact"): False}
    await eng.on_event(upd("peer:door", "contact", True, source_lag_s=600))
    await asyncio.sleep(0.02)
    assert len(fake(eng._bus, FakeBus).commands) == 1


async def test_skipped_stale_triggers_are_recorded_once_per_burst(monkeypatch):
    monkeypatch.setattr("dida_automation.__main__.STALE_NOTE_DELAY_S", 0.01)
    journal = []

    async def _emit(bus, kind, **kw):
        journal.append((kind, kw))

    monkeypatch.setattr("dida_automation.__main__.emit_journal", _emit)
    runs = []
    eng = AutomationEngine(cast("RealBus", FakeBus()), cast("Pool", FakePool()))

    async def _record(rule, outcome, detail=""):
        runs.append((rule.id, outcome, detail))

    eng._record_run = _record
    eng._rules = [
        Rule(
            1,
            "motion",
            AutomationDef(
                triggers=[Trigger(entity_id="mqtt:pir", capability="occupancy", to=True)],
                actions=[Action(entity_id="mqtt:light", capability="on_off", command="turn_on")],
            ),
        )
    ]
    stale_age = (STALE_EVENT_NS / 1e9) + 10
    for value in (True, False, True):
        await eng.on_event(upd("mqtt:pir", "occupancy", value, age_s=stale_age))
    await eng.on_event(
        msgspec.structs.replace(upd("mqtt:pir", "occupancy", False), received_ns=None)
    )
    await eng.on_event(
        msgspec.structs.replace(upd("mqtt:pir", "occupancy", True), received_ns=None)
    )
    await asyncio.sleep(0.05)
    assert len(fake(eng._bus, FakeBus).commands) == 0
    assert runs == [(1, "stale", "3")], "one run-log row per burst, with the count"
    assert [k for k, _ in journal] == ["automation_stale"]
    assert journal[0][1]["data"]["count"] == 3


async def test_helper_transition_fires_consumer():
    """A computed helper's value change must fire a consumer's `to=` trigger.

    The helper is published by THIS service, but its value must still round-trip
    through on_event (as the engine's projection re-emits it) to advance _last —
    otherwise the consumer never sees the transition. Regression for the
    optimistic-_last bug that left the irrigation / mower `to=` consumers silent
    while the helper itself computed the right value.
    """
    # A bus that feeds every published helper state straight back into on_event,
    # exactly as the engine's projection would re-emit it on dida.events.
    holder = {}

    class RoundTripBus(FakeBus):
        @override
        async def publish_state(self, upd):
            await holder["eng"].on_event(msgspec.structs.replace(upd, received_ns=time.time_ns()))

    eng = AutomationEngine(cast("RealBus", RoundTripBus()), cast("Pool", FakePool()))
    holder["eng"] = eng

    # helper:zone → "Zone 1" once the sun dips below -0.5°, else "Off" (typed, no code).
    eng._helpers = {
        "helper:zone": Helper(
            "helper:zone",
            "Zone",
            "text",
            {
                "branches": [
                    {
                        "conditions": [
                            {
                                "entity_id": "astro:sun",
                                "capability": "sun_elevation",
                                "op": "<",
                                "value": -0.5,
                            }
                        ],
                        "value": "Zone 1",
                    }
                ],
                "default": "Off",
            },
        )
    }
    # Consumer: open a valve when helper:zone transitions INTO "Zone 1".
    defn = AutomationDef(
        triggers=[Trigger(entity_id="helper:zone", capability="text", to="Zone 1")],
        actions=[Action(entity_id="esphome:valve", capability="on_off", command="turn_on")],
    )
    eng._rules = [Rule(1, "irrigation", defn)]
    # Start settled: sun above the threshold, helper already "Off".
    eng._last = {("astro:sun", "sun_elevation"): 5.0, ("helper:zone", "text"): "Off"}
    eng._published = {("helper:zone", "text"): "Off"}

    # Sun drops below -0.5 → helper recomputes "Zone 1" → publishes → round-trip → fires.
    await eng.on_event(upd("astro:sun", "sun_elevation", -1.0))
    await asyncio.sleep(0.05)
    assert eng._last[("helper:zone", "text")] == "Zone 1", (
        "helper value advanced via the round-trip"
    )
    assert len(fake(eng._bus, FakeBus).commands) == 1, (
        "consumer must fire on the helper's Off->Zone 1 transition"
    )
    assert fake(eng._bus, FakeBus).commands[0].entity_id == "esphome:valve"

    # A further sun tick that keeps the helper at "Zone 1" must NOT re-publish or re-fire.
    await eng.on_event(upd("astro:sun", "sun_elevation", -1.2))
    await asyncio.sleep(0.05)
    assert len(fake(eng._bus, FakeBus).commands) == 1, (
        "unchanged helper value must not re-fire the consumer"
    )


async def test_runaway_firing_guard_auto_disables():
    # A rule that fires SUCCESSFULLY over and over (a feedback loop) never trips the
    # error breaker — the firing-rate guard must stop it. Drive _fire directly so
    # each completes before the next (no mode=single overlap masking the rate).
    eng = AutomationEngine(cast("RealBus", FakeBus()), cast("Pool", FakePool()))
    defn = AutomationDef(
        triggers=[Trigger(entity_id="mqtt:x", capability="number")],
        actions=[Action(entity_id="mqtt:y", capability="on_off", command="turn_on")],
    )
    rule = Rule(7, "loop", defn)
    eng._rules = [rule]

    for i in range(FIRE_RATE_LIMIT + 5):
        await eng._fire(rule, None, upd("mqtt:x", "number", float(i)))

    assert rule.disabled is True, "runaway rule must auto-disable"
    assert len(fake(eng._bus, FakeBus).commands) == FIRE_RATE_LIMIT, (
        f"must fire exactly {FIRE_RATE_LIMIT}× then stop, got {len(fake(eng._bus, FakeBus).commands)}"
    )
    # once disabled, further fires are a no-op (halted until reload drops it)
    await eng._fire(rule, None, upd("mqtt:x", "number", 999.0))
    assert len(fake(eng._bus, FakeBus).commands) == FIRE_RATE_LIMIT, (
        "a disabled rule must not fire again"
    )


async def test_cooldown_silences_the_second_crossing_of_one_visit():
    """A zone people WALK THROUGH reports every crossing truthfully: one visit
    crosses it on the way in and again on the way out, and the gate camera's own
    contract forbids the consumer from doctoring that state. The cooldown is where
    "don't tell me twice" belongs — the mirror stays exact, only firing is spaced."""
    eng = AutomationEngine(cast("RealBus", FakeBus()), cast("Pool", FakePool()))
    defn = AutomationDef(
        triggers=[Trigger(entity_id="baba:gate:zone", capability="occupancy", to=True)],
        actions=[Action(entity_id="mqtt:siren", capability="on_off", command="turn_on")],
        cooldown_seconds=300,
    )
    rule = Rule(3, "gate-person", defn)
    eng._rules = [rule]
    eng._last = {("baba:gate:zone", "occupancy"): False}

    await eng.on_event(upd("baba:gate:zone", "occupancy", True))
    await asyncio.sleep(0.02)
    assert len(fake(eng._bus, FakeBus).commands) == 1, "the arrival still fires"

    # Out of the zone and back in — a GENUINE transition, not a re-report.
    await eng.on_event(upd("baba:gate:zone", "occupancy", False))
    await eng.on_event(upd("baba:gate:zone", "occupancy", True))
    await asyncio.sleep(0.02)
    assert len(fake(eng._bus, FakeBus).commands) == 1, (
        "the way back out of the same visit stays silent"
    )
    assert len(rule.fires) == 1, "a suppressed match must not feed the runaway guard"

    # A cooldown is not a mute button: the next visit, past it, rings again.
    rule.last_fire = need(rule.last_fire, "the last fire") - 301
    await eng.on_event(upd("baba:gate:zone", "occupancy", False))
    await eng.on_event(upd("baba:gate:zone", "occupancy", True))
    await asyncio.sleep(0.02)
    assert len(fake(eng._bus, FakeBus).commands) == 2, (
        "a later visit fires once the cooldown lapsed"
    )


async def test_no_cooldown_leaves_every_transition_firing():
    eng = AutomationEngine(cast("RealBus", FakeBus()), cast("Pool", FakePool()))
    defn = AutomationDef(
        triggers=[Trigger(entity_id="mqtt:pir", capability="occupancy", to=True)],
        actions=[Action(entity_id="mqtt:siren", capability="on_off", command="turn_on")],
    )
    eng._rules = [Rule(4, "no-cooldown", defn)]
    eng._last = {("mqtt:pir", "occupancy"): False}
    for _ in range(3):
        await eng.on_event(upd("mqtt:pir", "occupancy", True))
        await eng.on_event(upd("mqtt:pir", "occupancy", False))
    await asyncio.sleep(0.02)
    assert len(fake(eng._bus, FakeBus).commands) == 3, "absent a cooldown, nothing is suppressed"


# --- an unreachable device is unknown, not its last value ----------------------
# 14.09: the living-room FP2 dropped off the network with its zones on "empty".
# The music rule read that memory as a reading and switched the room off around
# the people in it. A device the engine marks unreachable must read as unknown.


class RowsPool(FakePool):
    def __init__(self, rows=(), held=None):
        self.rows = list(rows)
        self.held = held

    @override
    async def fetch(self, sql, *a, **k):
        if "reachable" in sql:
            return [{"entity_id": e} for e in self.unreachable]
        return self.rows

    @override
    async def fetchval(self, *a, **k):
        return self.held

    unreachable: tuple[Any, ...] = ()


def _music_off():
    return AutomationDef(
        triggers=[Trigger(entity_id="esphome:kitchen", capability="occupancy", to=False)],
        conditions=[
            Condition(entity_id="homekit:living", capability="occupancy", op="==", value=False)
        ],
        actions=[Action(entity_id="denon:amp", capability="on_off", command="turn_off")],
    )


async def _kitchen_empties(unreachable):
    pool = RowsPool(
        rows=[{"entity_id": "homekit:living", "capability": "occupancy", "value": False}]
    )
    pool.unreachable = unreachable
    eng = AutomationEngine(cast("RealBus", FakeBus()), cast("Pool", pool))
    await eng.refresh_reachability()
    eng._rules = [Rule(9, "music-off", _music_off())]
    eng._last = {("esphome:kitchen", "occupancy"): True, ("homekit:living", "occupancy"): False}
    await eng.on_event(upd("esphome:kitchen", "occupancy", False))
    await asyncio.sleep(0.02)
    return fake(eng._bus, FakeBus).commands


async def test_a_condition_on_an_unreachable_device_does_not_pass_on_its_last_value():
    assert await _kitchen_empties(("homekit:living",)) == []


async def test_the_same_condition_passes_while_the_device_is_reachable():
    assert len(await _kitchen_empties(())) == 1


async def test_a_script_snapshot_leaves_the_unreachable_device_out():
    pool = RowsPool()
    pool.unreachable = ("homekit:living",)
    eng = AutomationEngine(cast("RealBus", FakeBus()), cast("Pool", pool))
    eng._last = {("homekit:living", "occupancy"): False, ("esphome:kitchen", "occupancy"): True}
    await eng.refresh_reachability()
    assert eng._snapshot() == {("esphome:kitchen", "occupancy"): True}


async def _hold_on(unreachable_after_arming):
    pool = RowsPool(held=False)
    eng = AutomationEngine(cast("RealBus", FakeBus()), cast("Pool", pool))
    defn = AutomationDef(
        triggers=[
            Trigger(entity_id="homekit:living", capability="occupancy", to=False, for_seconds=0.05)
        ],
        actions=[Action(entity_id="denon:amp", capability="on_off", command="turn_off")],
    )
    eng._rules = [Rule(10, "held-off", defn)]
    eng._last = {("homekit:living", "occupancy"): True}
    await eng.on_event(upd("homekit:living", "occupancy", False))
    pool.unreachable = unreachable_after_arming
    await eng.refresh_reachability()
    await asyncio.sleep(0.15)
    return fake(eng._bus, FakeBus).commands


async def test_a_hold_does_not_fire_on_a_device_that_went_unreachable_during_it():
    assert await _hold_on(("homekit:living",)) == []


async def test_a_hold_fires_when_the_device_stays_reachable():
    assert len(await _hold_on(())) == 1


async def test_a_helper_reading_a_device_is_recomputed_when_the_device_drops_off():
    published = []

    class Bus(FakeBus):
        @override
        async def publish_state(self, upd):
            published.append(upd.value)

    pool = RowsPool()
    eng = AutomationEngine(cast("RealBus", Bus()), cast("Pool", pool))
    eng._helpers = {
        "helper:room": Helper(
            "helper:room",
            "Room",
            "text",
            {
                "branches": [
                    {
                        "conditions": [
                            {
                                "entity_id": "homekit:living",
                                "capability": "occupancy",
                                "op": "==",
                                "value": False,
                            }
                        ],
                        "value": "empty",
                    }
                ],
                "default": "unknown",
            },
        )
    }
    eng._last = {("homekit:living", "occupancy"): False}
    eng._published = {("helper:room", "text"): "empty"}
    pool.unreachable = ("homekit:living",)
    await eng.refresh_reachability()
    await asyncio.sleep(0.05)
    assert published == ["unknown"]


@pytest.mark.parametrize(
    "run_mode,branches,runs",
    [
        ("single", ["on", "on", "on"], 1),
        ("queued", ["on", "on", "on"], 2),
        ("queued", ["on", "on", "off"], 3),
    ],
)
async def test_fires_landing_mid_run_are_dropped_or_run_after(run_mode, branches, runs):
    """Three sensors flip together while the first run is still going. A single rule
    drops the rest; a queued one runs the latest of each branch once the run ends, so
    repeats collapse and a different branch is never lost."""
    eng = AutomationEngine(cast("RealBus", FakeBus()), cast("Pool", FakePool()))
    defn = AutomationDef(
        triggers=[
            Trigger(entity_id=f"mqtt:pir{i}", capability="occupancy", to=True, id=b)
            for i, b in enumerate(branches)
        ],
        actions=[
            Action(entity_id="mqtt:lamp", capability="on_off", command="turn_on", delay_ms=50)
        ],
        run_mode=run_mode,
    )
    eng._rules = [Rule(5, "kitchen", defn)]
    eng._last = {(f"mqtt:pir{i}", "occupancy"): False for i in range(3)}
    for i in range(3):
        await eng.on_event(upd(f"mqtt:pir{i}", "occupancy", True))
    await asyncio.sleep(0.4)
    assert len(fake(eng._bus, FakeBus).commands) == runs
    assert not eng._firing and not eng._queued


def _activity_rule(rid: int, **trig) -> Rule:
    defn = AutomationDef(
        triggers=[Trigger(entity_id="harmony:hub", capability="source", **trig)],
        actions=[Action(entity_id="denon:amp", capability="on_off", command="turn_off")],
    )
    return Rule(rid, "activity", defn)


@pytest.mark.parametrize(
    ("steps", "fires"),
    [
        (["4", "-1"], 1),  # left SHIELD TV for PowerOff
        (["4", "1"], 1),  # left SHIELD TV for MUSIC
        (["1", "-1"], 0),  # a step that never was in SHIELD TV
        (["4", "4", "1"], 1),  # an unchanged re-report is no extra step out
    ],
)
async def test_from_fires_on_the_step_out_of_the_value(steps, fires):
    eng = AutomationEngine(cast("RealBus", FakeBus()), cast("Pool", FakePool()))
    eng._rules = [_activity_rule(20, from_="4")]
    for v in steps:
        await eng.on_event(upd("harmony:hub", "source", v))
        await asyncio.sleep(0.01)
    assert len(fake(eng._bus, FakeBus).commands) == fires


async def test_the_first_report_is_no_step_out_of_anything():
    """A boot with an empty cache sees the activity once, with nothing before it."""
    eng = AutomationEngine(cast("RealBus", FakeBus()), cast("Pool", FakePool()))
    eng._rules = [_activity_rule(21, from_="4")]
    await eng.on_event(upd("harmony:hub", "source", "-1"))
    await asyncio.sleep(0.01)
    assert fake(eng._bus, FakeBus).commands == []


async def test_from_and_to_fire_on_that_one_step_only():
    eng = AutomationEngine(cast("RealBus", FakeBus()), cast("Pool", FakePool()))
    eng._rules = [_activity_rule(22, from_="4", to="-1")]
    eng._last = {("harmony:hub", "source"): "4"}
    for v in ("1", "-1", "4", "-1"):
        await eng.on_event(upd("harmony:hub", "source", v))
        await asyncio.sleep(0.01)
    assert len(fake(eng._bus, FakeBus).commands) == 1, (
        "4->1 and 1->-1 are other steps; only 4->-1 fires"
    )


async def test_a_from_hold_measures_time_away_and_ignores_later_steps():
    eng = AutomationEngine(cast("RealBus", FakeBus()), cast("Pool", FakePool()))
    eng._rules = [_activity_rule(23, from_="4", for_seconds=300)]
    eng._last = {("harmony:hub", "source"): "4"}
    await eng.on_event(upd("harmony:hub", "source", "1"))
    held = eng._pending.get((23, 0))
    assert held is not None, "the step out of SHIELD TV arms the hold"
    await eng.on_event(upd("harmony:hub", "source", "-1"))
    assert eng._pending.get((23, 0)) is held, (
        "MUSIC -> PowerOff is still away: neither restart nor cancel"
    )
    await eng.on_event(upd("harmony:hub", "source", "4"))
    assert eng._pending.get((23, 0)) is None, "back in SHIELD TV cancels it"
    await asyncio.sleep(0.01)
    assert held.cancelled() or held.done()


async def test_a_from_hold_does_not_fire_when_the_value_came_back():
    class BackPool(FakePool):
        @override
        async def fetchval(self, *a, **k):
            return "4"  # the re-confirm finds the activity back where it started

    eng = AutomationEngine(cast("RealBus", FakeBus()), cast("Pool", BackPool()))
    eng._rules = [_activity_rule(24, from_="4", for_seconds=0.02)]
    eng._last = {("harmony:hub", "source"): "4"}
    await eng.on_event(upd("harmony:hub", "source", "1"))
    await asyncio.sleep(0.08)
    assert fake(eng._bus, FakeBus).commands == []


# --- a timed sequence outlives a restart --------------------------------------


class SequencePool(FakePool):
    """automation_sequences as the service writes it, kept across two engines."""

    def __init__(self) -> None:
        self.rows: dict[int, dict[str, Any]] = {}
        self.adapters: list[str] = []
        self.triggered: list[int] = []

    @override
    async def execute(self, *a, **k):
        sql, args = a[0], a[1:]
        if sql.startswith("INSERT INTO automation_sequences"):
            rid, actions, nxt, delay, by_hand = args
            self.rows[rid] = {
                "automation_id": rid,
                "actions": actions,
                "next_action": nxt,
                "due": time.monotonic() + delay,
                "by_hand": by_hand,
            }
        elif sql.startswith("DELETE FROM automation_sequences"):
            self.rows.pop(args[0], None)
        elif "SET last_triggered_at" in sql:
            self.triggered.append(args[0])

    @override
    async def fetch(self, *a, **k):
        if "FROM automation_sequences" in a[0]:
            return [
                {**row, "wait": max(0.0, row["due"] - time.monotonic())}
                for row in self.rows.values()
            ]
        if "FROM entities" in a[0]:
            return [{"adapter": name} for name in self.adapters]
        return []


def _gate_rule(rid: int = 30, wait_ms: float = 150) -> Rule:
    """A pulse, a wait, and the reset of the helper that triggered it."""
    defn = AutomationDef(
        triggers=[Trigger(entity_id="virtual:gate", capability="on_off", to=True)],
        actions=[
            Action(entity_id="mqtt:relay", capability="on_off", command="turn_on"),
            Action(entity_id="mqtt:relay", capability="on_off", command="turn_off", delay_ms=20),
            Action(
                entity_id="virtual:gate", capability="on_off", command="turn_off", delay_ms=wait_ms
            ),
        ],
    )
    return Rule(rid, "gate", defn)


def _sent(eng: AutomationEngine) -> list[tuple[str, str]]:
    return [(c.entity_id, c.command) for c in fake(eng._bus, FakeBus).commands]


async def _cut_mid_wait(pool: SequencePool, rule: Rule) -> AutomationEngine:
    """Fire `rule` and stop the service, as a restart does, during its long wait."""
    eng = AutomationEngine(cast("RealBus", FakeBus()), cast("Pool", pool))
    eng._rules = [rule]
    eng._last = {("virtual:gate", "on_off"): False}
    await eng.on_event(upd("virtual:gate", "on_off", True))
    await asyncio.sleep(0.08)  # past the pulse, inside the wait before the reset
    running = [t for t in asyncio.all_tasks() if t.get_name() == "fire gate"]
    assert len(running) == 1, "the sequence must still be running when the service stops"
    running[0].cancel()
    await asyncio.gather(*running, return_exceptions=True)
    return eng


async def test_a_sequence_cut_by_a_restart_is_finished_by_the_next_start():
    """The reset of the helper is the last action; dropped, the helper stays on and
    the rule, which triggers on its turning on, never runs again."""
    pool = SequencePool()
    before = await _cut_mid_wait(pool, _gate_rule())
    assert _sent(before) == [("mqtt:relay", "turn_on"), ("mqtt:relay", "turn_off")]
    assert pool.rows[30]["next_action"] == 2

    after = AutomationEngine(cast("RealBus", FakeBus()), cast("Pool", pool))
    after._rules = [_gate_rule()]
    await after.resume_sequences()
    assert 30 in after._firing, "a trigger during the resumed run must not start a second one"
    await asyncio.sleep(0.03)
    assert _sent(after) == [], "the reset must not come before it was due"
    await asyncio.sleep(0.3)
    assert _sent(after) == [("virtual:gate", "turn_off")], (
        "only the actions not yet sent, each once"
    )
    assert pool.rows == {}
    assert pool.triggered == [30]
    assert not after._firing


async def test_a_resumed_sequence_runs_as_it_started_not_as_the_rule_reads_now():
    pool = SequencePool()
    await _cut_mid_wait(pool, _gate_rule())
    edited = AutomationDef(
        triggers=[Trigger(entity_id="virtual:gate", capability="on_off", to=True)],
        actions=[Action(entity_id="mqtt:lamp", capability="on_off", command="turn_on")],
    )
    after = AutomationEngine(cast("RealBus", FakeBus()), cast("Pool", pool))
    after._rules = [Rule(30, "gate", edited)]
    await after.resume_sequences()
    await asyncio.sleep(0.3)
    assert _sent(after) == [("virtual:gate", "turn_off")]


async def test_a_sequence_that_finished_leaves_nothing_to_resume():
    pool = SequencePool()
    eng = AutomationEngine(cast("RealBus", FakeBus()), cast("Pool", pool))
    eng._rules = [_gate_rule(wait_ms=30)]
    eng._last = {("virtual:gate", "on_off"): False}
    await eng.on_event(upd("virtual:gate", "on_off", True))
    await asyncio.sleep(0.01)
    assert 30 in pool.rows, "a waiting sequence must be on record while it waits"
    await asyncio.sleep(0.2)
    assert len(_sent(eng)) == 3
    assert pool.rows == {}


async def test_a_sequence_that_failed_is_not_resumed():
    """Its error is on the rule; running the rest at the next start would be a
    second, unannounced attempt."""
    pool = SequencePool()
    eng = AutomationEngine(cast("RealBus", FakeBus()), cast("Pool", pool))
    broken = AutomationDef(
        triggers=[Trigger(entity_id="virtual:gate", capability="on_off", to=True)],
        actions=[
            Action(entity_id="mqtt:relay", capability="on_off", command="turn_on"),
            Action(entity_id="mqtt:relay", capability="on_off", command="no_such", delay_ms=30),
        ],
    )
    eng._rules = [Rule(31, "broken", broken)]
    eng._last = {("virtual:gate", "on_off"): False}
    await eng.on_event(upd("virtual:gate", "on_off", True))
    await asyncio.sleep(0.01)
    assert 31 in pool.rows
    await asyncio.sleep(0.2)
    assert _sent(eng) == [("mqtt:relay", "turn_on")]
    assert pool.rows == {}


async def test_the_sequence_of_a_rule_no_longer_enabled_is_dropped():
    pool = SequencePool()
    await _cut_mid_wait(pool, _gate_rule())
    after = AutomationEngine(cast("RealBus", FakeBus()), cast("Pool", pool))
    await after.resume_sequences()
    await asyncio.sleep(0.3)
    assert _sent(after) == []
    assert pool.rows == {}


async def test_a_resumed_sequence_waits_for_its_adapters_to_be_back():
    """A command is not stored on the bus: sent before the adapter listens again
    after a deploy, it is lost and the helper stays on after all."""
    pool = SequencePool()
    await _cut_mid_wait(pool, _gate_rule())
    pool.adapters = ["virtual"]
    after = AutomationEngine(cast("RealBus", FakeBus()), cast("Pool", pool))
    after._rules = [_gate_rule()]
    await after.resume_sequences()
    await asyncio.sleep(0.4)
    assert _sent(after) == [], "nothing is sent while the adapter is silent"
    assert 30 in pool.rows
    await after.on_heartbeat("virtual")
    await asyncio.sleep(0.4)
    assert _sent(after) == [("virtual:gate", "turn_off")]
    assert pool.rows == {}
