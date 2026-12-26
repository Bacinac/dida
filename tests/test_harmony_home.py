"""The Elite's Home screen: a press of a Home item reaches DIDA as the remote's button
event `house:<key>`, and the automation service sends the item's on_off command.

No DB/NATS: a fake pool answers harmony_house and the entity query, a fake bus
records the commands. A release, a held key's repeats, a stale replay, another
remote's key and an ordinary key send nothing; a light switched on from Home is held
against rules like one switched by hand.
"""

import asyncio
import time
from typing import TYPE_CHECKING, cast

from dida_automation.__main__ import AutomationEngine, Rule
from dida_core import Action, AutomationDef, StateUpdate, Trigger
from doubles import fake

if TYPE_CHECKING:
    from asyncpg import Pool as RealPool
    from dida_core.bus import Bus

REMOTE = "harmony:hub_remote1"
GATE = "virtual:car_gate"
LAMP = "mqtt:living_lamp"
FP2 = "homekit:living"


class FakeBus:
    def __init__(self):
        self.commands = []

    async def publish_command(self, cmd):
        self.commands.append(cmd)

    async def publish_state(self, upd):
        pass

    async def publish_journal(self, event):
        pass


class Pool:
    def __init__(self):
        self.held = {}
        self.runs = []

    async def fetch(self, sql, *a):
        if "harmony_house" in sql:
            return [
                {"slot": 1, "item": "car_gate", "entity_id": GATE, "command": "turn_on"},
                {"slot": 1, "item": "lamp", "entity_id": LAMP, "command": "toggle"},
                {"slot": 2, "item": "lamp", "entity_id": GATE, "command": "turn_on"},
            ]
        if "manual_overrides" in sql:
            return []
        if "FROM entities" in sql:
            return [
                {
                    "entity_id": LAMP,
                    "area_id": 1,
                    "device_type": "light",
                    "capabilities": ["on_off"],
                    "hidden_caps": [],
                },
                {
                    "entity_id": FP2,
                    "area_id": 1,
                    "device_type": "sensor",
                    "capabilities": ["occupancy"],
                    "hidden_caps": [],
                },
            ]
        return []

    async def execute(self, sql, *a):
        if sql.startswith("INSERT INTO manual_overrides"):
            self.held.setdefault(a[0], a[1])
        elif sql.startswith("INSERT INTO automation_runs"):
            self.runs.append(a)

    async def fetchval(self, *a):
        return None

    async def fetchrow(self, *a):
        return None


def upd(eid, cap, val, age_s=0.0):
    now = time.time_ns()
    return StateUpdate(
        entity_id=eid,
        capability=cap,
        value=val,
        adapter="test",
        ts_ns=now,
        received_ns=now - int(age_s * 1e9),
    )


async def _engine():
    pool = Pool()
    eng = AutomationEngine(cast("Bus", FakeBus()), cast("RealPool", pool))
    await eng._manual.refresh()
    await eng._house.refresh()
    return eng, pool


async def test_a_home_press_sends_the_items_command():
    eng, _ = await _engine()
    await eng.on_event(upd(REMOTE, "button", "house:car_gate"))
    await eng.on_event(upd(REMOTE, "button", "house:car_gate:release"))
    await eng.on_event(upd(REMOTE, "button", "house:lamp"))
    await asyncio.sleep(0.02)
    sent = [
        (c.entity_id, c.capability, c.command, c.source) for c in fake(eng._bus, FakeBus).commands
    ]
    assert sent == [
        (GATE, "on_off", "turn_on", "harmony-home:1:car_gate"),
        (LAMP, "on_off", "toggle", "harmony-home:1:lamp"),
    ]


async def test_a_press_twice_is_sent_twice():
    eng, _ = await _engine()
    await eng.on_event(upd(REMOTE, "button", "house:lamp"))
    await eng.on_event(upd(REMOTE, "button", "house:lamp"))
    await asyncio.sleep(0.02)
    assert [c.command for c in fake(eng._bus, FakeBus).commands] == ["toggle", "toggle"]


async def test_only_a_fresh_press_of_a_known_item_does_anything():
    eng, _ = await _engine()
    for value in (
        "house:lamp:hold",
        "house:lamp:release",
        "house:unknown",
        "house:",
        "VolumeUp",
        "house:toolongkey",
    ):
        await eng.on_event(upd(REMOTE, "button", value))
    await eng.on_event(upd(REMOTE, "button", "house:lamp", age_s=120))
    await eng.on_event(upd("harmony:hub_remote7", "button", "house:lamp"))
    await eng.on_event(upd("mqtt:hub_remote1", "button", "house:lamp"))
    await asyncio.sleep(0.02)
    assert fake(eng._bus, FakeBus).commands == []


async def test_each_remote_has_its_own_items():
    eng, _ = await _engine()
    await eng.on_event(upd("harmony:hub_remote2", "button", "house:lamp"))
    await asyncio.sleep(0.02)
    assert [(c.entity_id, c.command) for c in fake(eng._bus, FakeBus).commands] == [
        (GATE, "turn_on")
    ]


async def test_a_light_switched_on_from_home_is_held_against_rules():
    eng, pool = await _engine()
    eng._rules = [
        Rule(
            5,
            "living-off",
            AutomationDef(
                triggers=[Trigger(entity_id=FP2, capability="occupancy", to=False)],
                actions=[Action(entity_id=LAMP, capability="on_off", command="turn_off")],
            ),
        )
    ]
    eng._last = {(FP2, "occupancy"): True, (LAMP, "on_off"): False}
    await eng.on_event(upd(REMOTE, "button", "house:lamp"))
    await asyncio.sleep(0.02)
    await eng.on_event(upd(LAMP, "on_off", True))
    await eng.on_event(upd(FP2, "occupancy", False))
    await asyncio.sleep(0.02)
    assert [c.command for c in fake(eng._bus, FakeBus).commands] == ["toggle"]
    assert LAMP in pool.held


async def test_each_remote_learns_its_items_states_on_a_change():
    eng, _ = await _engine()
    eng._last[(LAMP, "on_off")] = True
    await eng._house.report(eng._snapshot())
    sent = {c.entity_id: c for c in fake(eng._bus, FakeBus).commands}
    assert sent[REMOTE].capability == sent[REMOTE].command == "house_state"
    assert sent[REMOTE].args == {"car_gate": "unknown", "lamp": "on"}
    assert sent["harmony:hub_remote2"].args == {"lamp": "unknown"}
    fake(eng._bus, FakeBus).commands.clear()
    await eng._house.report(eng._snapshot())
    assert fake(eng._bus, FakeBus).commands == []
    eng._last[(GATE, "on_off")] = True
    await eng._house.report(eng._snapshot())
    assert [(c.entity_id, c.args) for c in fake(eng._bus, FakeBus).commands] == [
        (REMOTE, {"car_gate": "on", "lamp": "on"}),
        ("harmony:hub_remote2", {"lamp": "on"}),
    ]


async def test_the_states_are_reported_again_after_a_minute(monkeypatch):
    from dida_automation import house

    eng, _ = await _engine()
    await eng._house.report(eng._snapshot())
    fake(eng._bus, FakeBus).commands.clear()
    now = time.time_ns()
    monkeypatch.setattr(house.time, "time_ns", lambda: now + house.REPORT_EVERY_NS)
    await eng._house.report(eng._snapshot())
    assert len(fake(eng._bus, FakeBus).commands) == 2
