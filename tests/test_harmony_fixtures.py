"""The harmony adapter against the hub's own recorded answers.

The fixtures are dida-remote's tests/fixtures/dida, recorded from its build (the
hub's REST answers, its config files and its /ws frames), read from there through
tests/dida_remote_fixtures.py: one source, so a change of the hub's contract
breaks this suite instead of passing against a stale copy.

Run inside the harmony adapter image (tests/run.sh supplies DIDA_REMOTE_FIXTURES).
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, cast

import httpx
import pytest
from dida_adapter_harmony import adapter as adapter_mod
from dida_adapter_harmony.adapter import HarmonyAdapter
from dida_adapter_harmony.mapping import (
    POWER_OFF,
    POWER_OFF_LABEL,
    activity_options,
    build_button_map,
)
from dida_remote_fixtures import frames, load

if TYPE_CHECKING:
    from dida_core.bus import Bus
    from dida_core.health import StatusReporter


class StubBus:
    def __init__(self):
        self.entities = []
        self.states = []

    async def publish_entity(self, info):
        self.entities.append(info)

    async def publish_state(self, update):
        self.states.append(update)

    def values(self, entity_id: str, capability: str) -> list[Any]:
        return [
            s.value for s in self.states if s.entity_id == entity_id and s.capability == capability
        ]


def _adapter() -> tuple[HarmonyAdapter, StubBus]:
    a = HarmonyAdapter()
    bus = StubBus()
    a._bus = cast("Bus", bus)
    return a, bus


def test_activities_fixture_gives_ids_names_and_poweroff_first():
    labels, options = activity_options(load("activities.json"))
    acts = load("activities.json")["activities"]
    assert acts, "the fixture lists activities"
    assert options[0] == POWER_OFF and labels[POWER_OFF] == POWER_OFF_LABEL
    assert set(options[1:]) == {a["id"] for a in acts}, "every hub activity is an option, by id"
    assert labels["10"] == "Watch TV" and labels["11"] == "Media Player"
    by_order = [a["id"] for a in sorted(acts, key=lambda a: a["order"])]
    assert options[1:] == by_order, "the hub's display order"


def test_slot_map_fixture_routes_keys_of_the_running_activity():
    rf = load("sample_config/remote_slot1_map.json")["activities"]
    tv = build_button_map(rf, "10")
    assert tv["vol_up"] == ("1", "VolumeUp") and tv["vol_down"] == ("1", "VolumeDown")
    assert "ok" not in tv, "Watch TV binds no Select"
    media = build_button_map(rf, "11")
    assert media["ok"] == ("2", "Select")
    assert all(dev and cmd for dev, cmd in media.values()), (
        "only device_cmd bindings count (no poweroff)"
    )


def test_only_the_canonical_minus_one_entry_is_the_fallback():
    """Our hub knows the fallback map only as "-1"; a "default" key is nobody's."""
    rf = load("sample_config/remote_slot1_map.json")["activities"]
    assert "-1" not in rf and "default" not in rf
    assert build_button_map({**rf, "default": rf["11"]}, "99") == {}
    assert build_button_map({**rf, "-1": rf["11"]}, "99") == build_button_map(rf, "11") != {}


async def test_snapshot_frame_publishes_the_running_activity_and_seeds_the_config_version():
    a, bus = _adapter()
    snap = load("snapshot.json")
    assert snap["type"] == "snapshot"
    await a._on_ws(snap)
    assert (
        bus.values("harmony:hub", "source") == [snap["activity_state"]["activity"]] == [POWER_OFF]
    )
    rf = snap.get("rf_status")
    if isinstance(rf, dict) and rf.get("hub_config_version") is not None:
        assert a._cfg_version == rf["hub_config_version"] and not a._catalog_dirty


async def test_activity_switch_recording_publishes_each_activity_once_in_order():
    """The recording starts Watch TV and powers off again: `activity` names the
    activity that runs (still "-1" while starting, "10" while stopping)."""
    a, bus = _adapter()
    await a._on_ws(load("snapshot.json"))
    recording = frames("ws_activity_switch.ndjson")
    for frame in recording:
        await a._on_ws(frame)
    states = [f["activity"] for f in recording if f["type"] == "activity_state"]
    assert states[0] == POWER_OFF and "10" in states and states[-1] == POWER_OFF
    assert bus.values("harmony:hub", "source") == [POWER_OFF, "10", POWER_OFF], (
        "a change publishes once; progress frames publish nothing"
    )


async def test_button_recording_is_a_press_and_a_release_on_the_remote_entity():
    a, bus = _adapter()
    a._name = "Test Hub"
    try:
        for frame in frames("ws_button.ndjson"):
            await a._on_ws(frame)
    finally:
        a._stop_repeats()
    eid = "harmony:hub_remote1"
    assert [e.entity_id for e in bus.entities] == [eid], "the remote is declared once"
    assert bus.values(eid, "button") == ["VolumeUp", "VolumeUp:release"]


async def test_connect_reads_the_hub_name_and_catalog_from_the_fixtures(monkeypatch):
    answers = {
        "/api/activities": load("activities.json"),
        "/api/rf-mapping": load("sample_config/remote_slot1_map.json"),
        "/api/status": load("status.json"),
    }

    def hub(request: httpx.Request) -> httpx.Response:
        body = answers.get(request.url.path)
        return httpx.Response(200, json=body) if body is not None else httpx.Response(404)

    real = httpx.AsyncClient
    monkeypatch.setattr(
        adapter_mod.httpx,
        "AsyncClient",
        lambda **kw: real(**kw, transport=httpx.MockTransport(hub)),
    )
    monkeypatch.setattr(adapter_mod, "set_reachable", _noop)
    a, bus = _adapter()
    a._host = "hub.test"

    class Status:
        def connecting(self, *_):
            pass

    a.status = cast("StatusReporter", Status())
    await a._connect()
    try:
        assert a._name == load("status.json")["hub_name"] == "Test Hub"
        assert a._options[1:] and set(a._options[1:]) == {"10", "11"}
        hub_info = next(e for e in bus.entities if e.entity_id == "harmony:hub")
        assert hub_info.name == "Test Hub"
    finally:
        await a._close_client()


async def _noop(*_args, **_kwargs):
    return None


def test_fixture_source_missing_fails_loud(monkeypatch):
    import dida_remote_fixtures

    monkeypatch.delenv(dida_remote_fixtures.ENV, raising=False)
    with pytest.raises(RuntimeError, match="DIDA_REMOTE_FIXTURES is not set"):
        dida_remote_fixtures.load("status.json")
    monkeypatch.setenv(dida_remote_fixtures.ENV, "/nonexistent")
    with pytest.raises(RuntimeError, match="holds no dida-remote fixtures"):
        dida_remote_fixtures.load("status.json")
