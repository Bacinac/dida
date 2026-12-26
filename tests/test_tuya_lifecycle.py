"""Tuya's local decode → publish, and the guard that stops a poll undoing a command.

`mapping.py` is at 86.8%; `adapter.py` sits at 9.8% and holds the part that decides
WHAT reaches the bus. Two rules in it are the kind that fail silently:

  * a composite enum spans a power dp and a level dp, so one selector reads
    Off/L1/L2/L3 (the patio heater). Read the level alone and a heater that is OFF
    reports "Level 2" — the UI shows it running, and an automation conditioned on it
    fires against a cold device;
  * Tuya's `status()` lags a cycle behind `set_value()`, so the poll that lands right
    after a command reads the OLD value. Without a guard the UI snaps back the moment
    you press a button, the user presses again, and the device ends up toggled twice.

Both are pure functions of the device dict and the dps payload, so they test without
a socket — which is the whole reason this file exists rather than a mock of tinytuya.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import socket
import time
from typing import TYPE_CHECKING, Any, cast, override

import pytest
from dida_adapter_tuya.adapter import _STALE_REOPEN, TuyaAdapter, _fresh
from dida_core.health import StatusReporter

if TYPE_CHECKING:
    from dida_core.bus import Bus


@pytest.mark.parametrize("scale, raw, expected", [(0, 23, 23), (1, 230, 23), (2, -1250, -12.5)])
@pytest.mark.parametrize("as_json", [False, True])
def test_auto_mapping_preserves_numeric_scale_and_unit_through_canonical_validation(
    scale, raw, expected, as_json
):
    from dida_adapter_tuya.adapter import _readings
    from dida_adapter_tuya.cloud import auto_dps
    from dida_core import validate_state

    values = {"scale": scale, "unit": "°C"}
    mapping = {
        "1": {
            "code": "temp_current",
            "type": "Integer",
            "values": json.dumps(values) if as_json else values,
        }
    }
    dps, unmapped = auto_dps(mapping)
    assert not unmapped
    assert dps["1"] == {"cap": "temperature", "scale": scale, "unit": "°C"}
    readings = _readings({"dps": dps}, {"1": raw})
    assert readings == [("temperature", expected)]
    assert validate_state("temperature", readings[0][1]) == expected


def test_manual_numeric_mapping_stays_in_canonical_units():
    from dida_adapter_tuya.adapter import _readings

    assert _readings({"dps": {"1": "temperature"}}, {"1": 23}) == [("temperature", 23)]


def test_explicit_scaled_units_convert_to_canonical_units():
    from dida_adapter_tuya.mapping import decode

    assert decode("temperature", 770, scale=1, unit="°F") == 25
    assert decode("current", 1000, unit="mA") == 1
    assert decode("energy", 500, unit="Wh") == 0.5


@pytest.mark.parametrize("scale", [-1, 13, True, "1"])
def test_invalid_scale_fails_loudly(scale):
    from dida_adapter_tuya.mapping import decode

    with pytest.raises(ValueError, match="scale"):
        decode("temperature", 230, scale=scale)


class _Bus:
    def __init__(self) -> None:
        self.published: list[tuple[str, str, object]] = []

    async def publish_state(self, update) -> None:
        self.published.append((update.entity_id, update.capability, update.value))

    async def publish_entity(self, info) -> None:
        pass


@pytest.fixture
def rig():
    a = TuyaAdapter()
    a.status = StatusReporter("tuya")
    a._bus = cast("Bus", _Bus())
    return a


async def _emit(a, dev, dps):
    a._emit(dev, dev["slug"], dps)
    for _ in range(6):
        await asyncio.sleep(0)  # `_emit` spawns the publishes
    return a._bus.published


def _dev(dps, name="Patio Heater"):
    return {"id": "bf1234", "name": name, "slug": "patio_heater", "dps": dps}


async def test_a_plain_capability_is_published(rig):
    out = await _emit(rig, _dev({"1": "on_off"}), {"1": True})
    assert out == [("tuya:patio_heater", "on_off", True)]


async def test_a_dp_absent_from_the_payload_is_skipped(rig):
    """Tuya sends partial dps updates; treating a missing dp as a value would
    publish a default the device never reported."""
    out = await _emit(rig, _dev({"1": "on_off", "2": "temperature"}), {"1": True})
    assert [c for _, c, _ in out] == ["on_off"]


async def test_a_composite_enum_reads_OFF_when_the_power_dp_is_off(rig):
    """The heater is off. Reading the level dp alone would report Level 2 and show a
    cold device as running."""
    dev = _dev(
        {
            "3": {
                "cap": "enum",
                "options": ["Off", "Level 1", "Level 2"],
                "raw": [None, "level_1", "level_2"],
                "power_dp": "1",
            }
        }
    )
    out = await _emit(rig, dev, {"1": False, "3": "level_2"})
    assert ("tuya:patio_heater", "enum", "Off") in out


async def test_a_composite_enum_reads_the_LEVEL_when_the_power_dp_is_on(rig):
    dev = _dev(
        {
            "3": {
                "cap": "enum",
                "options": ["Off", "Level 1", "Level 2"],
                "raw": [None, "level_1", "level_2"],
                "power_dp": "1",
            }
        }
    )
    out = await _emit(rig, dev, {"1": True, "3": "level_2"})
    assert ("tuya:patio_heater", "enum", "Level 2") in out


async def test_the_enum_options_travel_with_the_value(rig):
    """Without them the UI has a value and no list to choose from."""
    dev = _dev(
        {
            "3": {
                "cap": "enum",
                "options": ["Off", "Level 1"],
                "raw": [None, "level_1"],
                "power_dp": "1",
            }
        }
    )
    out = await _emit(rig, dev, {"1": True, "3": "level_1"})
    assert any(c == "enum_options" for _, c, _ in out)


async def test_an_unmapped_raw_code_passes_through_rather_than_vanishing(rig):
    """A firmware update adding a level must not make the selector go blank."""
    dev = _dev(
        {
            "3": {
                "cap": "enum",
                "options": ["Off", "Level 1"],
                "raw": [None, "level_1"],
                "power_dp": "1",
            }
        }
    )
    out = await _emit(rig, dev, {"1": True, "3": "level_9"})
    assert ("tuya:patio_heater", "enum", "level_9") in out


async def test_an_unchanged_value_is_not_republished(rig):
    """The poll runs continuously; without the dedup every device would write to the
    state firehose several times a minute forever."""
    dev = _dev({"1": "on_off"})
    await _emit(rig, dev, {"1": True})
    rig._bus.published.clear()
    assert await _emit(rig, dev, {"1": True}) == []


def _commanded(a, key, value, deadline):
    a._last[key] = value
    a._cmd_pending[key] = (value, deadline)


async def test_a_LAGGING_poll_does_not_undo_a_command_just_sent(rig):
    """Tuya's status() lags behind set_value(). Without this guard the UI snaps back
    the instant you press a button — so the user presses again, and the device is
    toggled twice."""
    dev = _dev({"1": "on_off"})
    await _emit(rig, dev, {"1": False})  # known state: off
    rig._bus.published.clear()
    _commanded(rig, ("tuya:patio_heater", "on_off"), True, time.monotonic() + 1e6)

    assert await _emit(rig, dev, {"1": False}) == [], (
        "a stale poll overwrote the value we had just commanded"
    )


async def test_the_heater_keeps_its_commanded_level_until_it_reports_it_back(rig):
    """16.11.2026: a poll read the level from before the command, the rule's off
    branch saw "Off" and skipped the command, and the heater ran half an hour on an
    empty patio. The commanded value stands until the device confirms it."""
    key = ("tuya:patio_heater", "enum")
    dev = _dev(
        {
            "3": {
                "cap": "enum",
                "options": ["Off", "Level 1"],
                "raw": [None, "level_1"],
                "power_dp": 1,
            }
        }
    )
    await _emit(rig, dev, {"1": False, "3": "level_1"})
    rig._bus.published.clear()
    _commanded(rig, key, "Level 1", time.monotonic() + 1e6)

    assert await _emit(rig, dev, {"1": False, "3": "level_1"}) == [], "stale Off leaked through"
    assert await _emit(rig, dev, {"1": True, "3": "level_1"}) == [], "the confirmation is no change"
    assert key not in rig._cmd_pending

    assert await _emit(rig, dev, {"1": False, "3": "level_1"}) == [
        ("tuya:patio_heater", "enum", "Off")
    ], "once confirmed, a real change at the device must land at once"


async def test_an_unconfirmed_command_gives_way_to_the_device_after_the_deadline(rig):
    """A device that never takes the command must not be shown as if it had."""
    key = ("tuya:patio_heater", "on_off")
    dev = _dev({"1": "on_off"})
    await _emit(rig, dev, {"1": True})
    rig._bus.published.clear()
    _commanded(rig, key, False, 0.0)

    assert await _emit(rig, dev, {"1": True}) == [("tuya:patio_heater", "on_off", True)]
    assert key not in rig._cmd_pending


async def test_a_device_reporting_only_diagnostics_stays_diagnostic(rig):
    """A bare battery probe should not become a tile in the house view.

    `battery`, not `rssi`: the first draft of this used `rssi`, which is not a
    capability at all — `decode` returned None, `_emit` bailed on an empty reading
    list, and BOTH this test and the sticky one below passed without touching the
    curation logic. Sabotaging that logic left them green, which is how it was
    caught. A diagnostic capability that actually decodes is the whole test."""
    dev = _dev({"9": "battery"})
    out = await _emit(rig, dev, {"9": 80})
    assert out, "the fixture must produce a real reading, or this proves nothing"
    assert "tuya:patio_heater" not in rig._curated


async def test_one_primary_capability_makes_the_whole_entity_curated(rig):
    """A plug that also reports battery must NOT be hidden as diagnostic because
    of it."""
    dev = _dev({"1": "on_off", "9": "battery"})
    await _emit(rig, dev, {"1": True, "9": 80})
    assert "tuya:patio_heater" in rig._curated


async def test_curation_is_STICKY_across_partial_updates(rig):
    """Tuya sends partial dps: a later update carrying only the diagnostic dp must
    not flip an already-curated device back to hidden."""
    dev = _dev({"1": "on_off", "9": "battery"})
    await _emit(rig, dev, {"1": True, "9": 80})
    out = await _emit(rig, dev, {"9": 70})
    assert out, "the second update must carry a reading, or stickiness is untested"
    assert "tuya:patio_heater" in rig._curated


async def test_nothing_decodable_publishes_nothing(rig):
    out = await _emit(rig, _dev({"1": "on_off"}), {"7": "unknown-dp"})
    assert out == []


# --- reachability: the verdict from the source, edge-triggered --------------------


class _ReachBus:
    def __init__(self) -> None:
        self.reach: list[Any] = []

    async def publish_reachability(self, event) -> None:
        self.reach.append(event)

    async def publish_state(self, update) -> None:
        pass

    async def publish_entity(self, info) -> None:
        pass


def _rkeys(bus):
    return [(e.device_key, e.reachable) for e in bus.reach]


async def test_only_the_device_past_the_poll_horizon_flips(rig):
    import time as _time

    now = _time.monotonic()
    rig._seen = {"dead1": now - 9999, "live1": now}
    rig._bus = _ReachBus()
    desired = {
        "dead1": {"id": "dead1", "name": "Patio Heater"},
        "live1": {"id": "live1", "name": "Desk Plug"},
    }
    await rig._publish_reach_verdicts(desired, now - 60)
    assert ("patio_heater", False) in _rkeys(rig._bus)
    assert ("desk_plug", True) in _rkeys(rig._bus)
    assert len(rig._bus.reach) == 2
    await rig._publish_reach_verdicts(desired, now - 60)
    assert len(rig._bus.reach) == 2, "an unchanged verdict is not re-published"


# --- a stale persistent socket: every query acknowledged, never with a status -------


class _Handle:
    def __init__(self, reply) -> None:
        self.reply = reply
        self.polls = 0
        self.closed = False

    def status(self):
        self.polls += 1
        return self.reply

    def close(self) -> None:
        self.closed = True


class _FastCfg:
    def int(self, key, default):
        return 0


async def _poll_until(rig, handles, done):
    made: list[Any] = []

    def make(dev):
        made.append(handles[min(len(made), len(handles) - 1)])
        return made[-1]

    rig._make_handle = make
    rig._cfg = _FastCfg()
    task = asyncio.create_task(
        rig._poll_device(
            {
                "id": "bf1234",
                "name": "Strip Patio Left R",
                "ip": "192.0.2.75",
                "dps": {"20": "on_off"},
            }
        )
    )
    try:
        for _ in range(400):
            await asyncio.sleep(0.005)
            if done(made):
                return made
        raise AssertionError(f"poll loop never reached the expected state: {made}")
    finally:
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task


async def test_a_socket_answering_without_a_status_is_reopened(rig):
    stale, fresh = _Handle(None), _Handle({"dps": {"20": True}})
    await _poll_until(rig, [stale, fresh], lambda made: fresh.polls > 0 and rig._bus.published)
    assert stale.closed
    assert stale.polls == _STALE_REOPEN
    assert "bf1234" in rig._seen
    assert ("tuya:strip_patio_left_r", "on_off", True) in rig._bus.published


class _Script(_Handle):
    """Answers from a list, then repeats the last answer."""

    def __init__(self, replies) -> None:
        super().__init__(None)
        self.replies = list(replies)

    @override
    def status(self):
        self.polls += 1
        return self.replies[min(self.polls, len(self.replies)) - 1]


async def test_a_failure_streak_is_said_once_and_the_recovery_once(rig, caplog):
    # A strip switched off at the wall used to write 1 901 warnings a day.
    down = {"Error": "Network Error: Device Unreachable", "Err": "905"}
    handle = _Script([down] * 6 + [{"dps": {"20": True}}])
    with caplog.at_level(logging.DEBUG, logger="dida.adapter.tuya"):
        await _poll_until(rig, [handle], lambda made: rig._bus.published)
    said = [(r.levelno, r.getMessage()) for r in caplog.records if "Strip Patio" in r.getMessage()]
    assert [lvl for lvl, _ in said if lvl >= logging.WARNING] == [logging.WARNING]
    assert sum(lvl == logging.DEBUG for lvl, _ in said) == 5
    assert any(lvl == logging.INFO and "after 6 failed poll(s)" in m for lvl, m in said)


async def test_a_status_carrying_only_unmapped_dps_still_counts_as_alive(rig):
    alive = _Handle({"dps": {"25": "scene-data"}})
    await _poll_until(rig, [alive], lambda made: alive.polls > _STALE_REOPEN)
    assert "bf1234" in rig._seen
    assert rig._bus.published == []
    assert not alive.closed, "a device that answers with a status is never reopened"


# --- a controller that drops off the network comes back ON ------------------------


class _SeqHandle:
    """Answers each poll with the next reply (the last one repeats) and records writes."""

    def __init__(self, replies, write_reply=None) -> None:
        self.replies = list(replies)
        self.polls = 0
        self.writes: list[Any] = []
        self.write_reply = write_reply

    def status(self):
        reply = self.replies[min(self.polls, len(self.replies) - 1)]
        self.polls += 1
        return reply

    def set_value(self, dp, value):
        self.writes.append((dp, value))
        return self.write_reply

    def close(self) -> None:
        pass


class _JournalBus(_Bus):
    def __init__(self) -> None:
        super().__init__()
        self.journal: list[Any] = []

    async def publish_journal(self, event) -> None:
        self.journal.append(event.kind)


async def _outage(rig, restore, write_reply=None):
    """19.11.2026: Strip Patio Left L lost the network twice in an hour and came back
    ON each time; the controller has no power-on DP to say otherwise."""
    rig._bus = _JournalBus()
    rig._cfg = _FastCfg()
    handle = _SeqHandle(
        [
            {"dps": {"20": False}},
            {"Error": "Network Error: Unable to Connect"},
            {"dps": {"20": True}},
        ],
        write_reply,
    )
    rig._make_handle = lambda dev: handle
    dev = {
        "id": "bf7821",
        "name": "Strip Patio Left L",
        "ip": "192.0.2.74",
        "dps": {"20": "on_off"},
    }
    if restore:
        dev["restore"] = True
    task = asyncio.create_task(rig._poll_device(dev))
    try:
        for _ in range(400):
            await asyncio.sleep(0.005)
            if handle.polls > 4:
                break
    finally:
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task
    return handle


async def test_a_device_set_to_restore_gets_its_pre_outage_off_back(rig):
    handle = await _outage(rig, restore=True)
    assert handle.writes == [(20, False)]
    assert ("tuya:strip_patio_left_l", "on_off", True) not in rig._bus.published, (
        "the comeback ON must not reach the engine"
    )
    assert "state_restored" in rig._bus.journal


async def test_without_restore_the_comeback_value_is_reported_as_it_is(rig):
    handle = await _outage(rig, restore=False)
    assert handle.writes == []
    assert ("tuya:strip_patio_left_l", "on_off", True) in rig._bus.published


async def test_a_failed_restore_is_loud_and_the_device_is_shown_as_it_is(rig):
    handle = await _outage(
        rig, restore=True, write_reply={"Error": "Network Error: Unable to Connect"}
    )
    assert handle.writes == [(20, False)]
    assert ("tuya:strip_patio_left_l", "on_off", True) in rig._bus.published
    assert "command_failed" in rig._bus.journal


async def test_a_write_the_device_never_took_is_rejected_not_shown_as_done(rig):
    """tinytuya returns the network error instead of raising; read as success, the
    UI showed the strip off while it kept burning (19.11.2026, 16:15)."""
    from dida_core import Command, CommandRejected

    dev = {
        "id": "bf7821",
        "name": "Strip Patio Left L",
        "ip": "192.0.2.74",
        "dps": {"20": "on_off"},
    }
    rig._by_slug["strip_patio_left_l"] = dev
    rig._handles["bf7821"] = _SeqHandle(
        [], write_reply={"Error": "Network Error: Unable to Connect"}
    )
    rig._last[("tuya:strip_patio_left_l", "on_off")] = True
    with pytest.raises(CommandRejected, match="Unable to Connect"):
        await rig.handle_command(
            Command(
                entity_id="tuya:strip_patio_left_l",
                capability="on_off",
                command="turn_off",
                ts_ns=0,
            )
        )
    assert rig._last[("tuya:strip_patio_left_l", "on_off")] is True
    assert rig._bus.published == []


# --- frames the device pushed on its own must not be read as the poll's answer ----


class _PushingHandle:
    """A persistent socket holding frames the device sent unasked (DP changes,
    write echoes). tinytuya reads one frame per request, so unread pushes would
    be returned in place of the answer, ever further behind."""

    def __init__(self, stale: int, reply) -> None:
        self.socket, self._device = socket.socketpair()
        self._device.sendall(b"x" * stale)
        self.reply = reply
        self.drained = 0

    def receive(self):
        self.socket.recv(1)
        self.drained += 1
        return {"dps": {"1": True, "5": "level_2"}}

    def status(self):
        return self.reply

    def close(self) -> None:
        self.socket.close()
        self._device.close()


def test_frames_pushed_by_the_device_are_drained_before_the_status_query():
    handle = _PushingHandle(stale=3, reply={"dps": {"1": False, "5": "level_1"}})
    try:
        assert _fresh(handle, handle.status) == {"dps": {"1": False, "5": "level_1"}}
        assert handle.drained == 3
        assert _fresh(handle, handle.status) == {"dps": {"1": False, "5": "level_1"}}
        assert handle.drained == 3, "an empty socket must be asked at once, not read"
    finally:
        handle.close()
