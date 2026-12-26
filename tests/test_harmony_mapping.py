"""Regression tests for the Harmony hub <-> canonical mapping (HarmonyNG REST).

Run inside the harmony adapter image (dida_adapter_harmony installed):
    docker run --rm -v /mnt/docker/dida:/w -w /w --entrypoint sh dida/adapter-harmony:latest \
      -c "python -m pytest tests/test_harmony_mapping.py"

Covers activity_options (the `GET /api/activities` parse: Display-Order sorting,
PowerOff-leads-the-list, ids as the options and names as their labels) and build_button_map (the per-activity
`GET /api/rf-mapping` resolution: REMOTE_KEYS priority candidates, the "-1"
fallback the hub itself applies, str(activity_id) matching, and that only plain
device_cmd bindings count).
"""

from typing import TYPE_CHECKING, Any, cast, override

from dida_adapter_harmony.mapping import (
    POWER_OFF,
    POWER_OFF_LABEL,
    activity_options,
    build_button_map,
    button_entity,
)
from doubles import fake

if TYPE_CHECKING:
    from dida_core.bus import Bus


# --- button_entity -----------------------------------------------------------
def test_button_entity():
    assert button_entity("ok") == "harmony:hub_ok", "suffix appended to the hub entity id"
    assert button_entity("vol_up") == "harmony:hub_vol_up", "suffix appended to the hub entity id"


# --- activity_options: GET /api/activities -> (id->name, id options) ---------


def test_activity_options():
    activities = {
        "activities": [
            {"id": "5", "name": "Listen to Music", "order": 2},
            {"id": "3", "name": "Watch TV", "order": 0},
            {"id": "4", "name": "Watch a Movie", "order": 1},
        ]
    }
    labels, options = activity_options(activities)
    assert labels == {
        POWER_OFF: POWER_OFF_LABEL,
        "3": "Watch TV",
        "4": "Watch a Movie",
        "5": "Listen to Music",
    }, "id -> name"
    assert options == [POWER_OFF, "3", "4", "5"], (
        "the options are ids: PowerOff leads, the activities follow in Display Order"
    )

    # ids are always strings, even when the hub sends ints.
    labels, options = activity_options({"activities": [{"id": 7, "name": "Game"}]})
    assert labels["7"] == "Game" and options == [POWER_OFF, "7"], "ids coerced to str"

    # a nameless activity falls back to its id as the label.
    labels, _ = activity_options({"activities": [{"id": 9}]})
    assert labels["9"] == "9", "id stands in for a missing name"

    assert activity_options(None) == ({POWER_OFF: POWER_OFF_LABEL}, [POWER_OFF]), "missing payload"
    assert activity_options({}) == ({POWER_OFF: POWER_OFF_LABEL}, [POWER_OFF]), (
        "no 'activities' key"
    )


# --- build_button_map: GET /api/rf-mapping candidate resolution --------------
def _cmd(device_id, command):
    return {"action": "device_cmd", "deviceId": device_id, "command": command}


def test_build_button_map():
    rf_activities = {
        "3": {
            "DirectionUp": _cmd("dev-tv", "DirectionUp"),
            "Select": _cmd("dev-avr", "Select"),
            "OK": _cmd("dev-tv", "OK"),
            "VolumeUp": _cmd("dev-avr", "VolumeUp"),
            "Exit": _cmd("dev-tv", "Exit"),
            # not a device_cmd — an activity-start / layer binding is NOT a press.
            "Activity": {"action": "start_activity", "activityId": "4"},
        },
        "-1": {"VolumeMute": _cmd("dev-avr", "Mute")},
    }

    m = build_button_map(rf_activities, "3")
    assert m["up"] == ("dev-tv", "DirectionUp"), "single-candidate key resolves directly"
    assert m["ok"] == ("dev-avr", "Select"), (
        "REMOTE_KEYS['ok'] is ('Select',) — OK is not a candidate"
    )
    assert m["vol_up"] == ("dev-avr", "VolumeUp"), "vol_up maps through"
    # back = ("Back", "Exit"): Back is absent, so the second candidate wins.
    assert m["back"] == ("dev-tv", "Exit"), "first PRESENT candidate in priority order wins"
    assert "down" not in m, "a key the activity does not bind is simply absent from the map"
    assert "mute" not in m, (
        "a binding only in the '-1' entry is not taken when the activity itself matched"
    )

    # activity_id is matched via str(), so an int id finds the string-keyed entry.
    assert build_button_map(rf_activities, 3) == m, "activity_id matched by str()"

    fb = build_button_map(rf_activities, 999)
    assert fb == {"mute": ("dev-avr", "Mute")}, "unknown activity falls back to the '-1' entry"

    assert build_button_map({}, "3") == {}, "no entries at all -> empty map"
    assert build_button_map(None, "3") == {}, "missing rf-mapping -> empty map"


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


async def test_reachability_lands_on_the_hub_device():
    from dida_adapter_harmony.adapter import HUB_ENTITY, HarmonyAdapter

    a = HarmonyAdapter()
    a._bus = cast("Bus", _ReachBus())
    await a._publish_reach(False, "hub disconnected")
    await a._publish_reach(False, "hub disconnected")
    assert _rkeys(a._bus) == [(HUB_ENTITY, False)]


# --- live /ws event ingest ----------------------------------------------------


class _CaptureBus:
    """A bus that keeps every entity, state and reachability event published."""

    def __init__(self) -> None:
        self.states: list[Any] = []
        self.entities: list[Any] = []
        self.reach: list[Any] = []

    async def publish_reachability(self, event) -> None:
        self.reach.append(event)

    async def publish_state(self, update) -> None:
        self.states.append(update)

    async def publish_entity(self, info) -> None:
        self.entities.append(info)


async def test_emit_button_is_a_momentary_event_source():
    from dida_adapter_harmony.adapter import HUB_ENTITY, HarmonyAdapter

    a = HarmonyAdapter()
    a._bus = cast("Bus", _CaptureBus())
    a._name = "Harmony Hub"

    await a._emit_button({"type": "button", "slot": 1, "button": "BigScreen", "action": "press"})
    await a._emit_button({"type": "button", "slot": 1, "button": "BigScreen", "action": "press"})

    eid = f"{HUB_ENTITY}_remote1"
    ents = [e for e in fake(a._bus, _CaptureBus).entities if e.entity_id == eid]
    assert len(ents) == 1, "the remote-slot button entity is announced exactly once"
    assert ents[0].capabilities == ["button"], "it is a BUTTON event source"
    assert ents[0].device == HUB_ENTITY and ents[0].device_type == "button", "grouped under the hub"

    vals = [(s.entity_id, s.capability, s.value) for s in fake(a._bus, _CaptureBus).states]
    assert vals == [(eid, "button", "BigScreen"), (eid, "button", "BigScreen")], (
        "each press fires; a button is a momentary event, never deduped"
    )

    # hold / release carry the phase in the value, and the slot addresses the entity.
    a._bus = cast("Bus", _CaptureBus())
    await a._emit_button({"button": "Gate", "slot": 2, "action": "release"})
    assert fake(a._bus, _CaptureBus).states[-1].value == "Gate:release", (
        "a non-press phase is suffixed onto the value"
    )
    assert fake(a._bus, _CaptureBus).states[-1].entity_id == f"{HUB_ENTITY}_remote2", (
        "the slot addresses the entity"
    )

    # a frame without a button is dropped — no entity, no state.
    a._bus = cast("Bus", _CaptureBus())
    await a._emit_button({"slot": 1, "action": "press"})
    assert fake(a._bus, _CaptureBus).states == [] and fake(a._bus, _CaptureBus).entities == [], (
        "a buttonless frame is ignored"
    )
    a._stop_repeats()


async def test_on_activity_state_publishes_the_activity_id_live():
    from dida_adapter_harmony.adapter import HarmonyAdapter

    a = HarmonyAdapter()
    a._bus = cast("Bus", _CaptureBus())
    a._name = "Harmony Hub"
    a._rf_activities = {}
    await a._on_activity_state({"activity": 3})
    src = [s for s in fake(a._bus, _CaptureBus).states if s.capability == "source"]
    assert src and src[-1].value == "3", (
        "the value is the hub's id, whatever the activity is called"
    )
    await a._on_activity_state({"activity": "-1"})
    src = [s for s in fake(a._bus, _CaptureBus).states if s.capability == "source"]
    assert src[-1].value == POWER_OFF, "-1 is PowerOff"


async def test_catalog_names_the_ids_before_listing_them():
    import json

    from dida_adapter_harmony.adapter import HarmonyAdapter

    a = HarmonyAdapter()
    a._bus = cast("Bus", _CaptureBus())
    a._labels, a._options = activity_options({"activities": [{"id": "4", "name": "SHIELD TV"}]})
    await a._publish_catalog()
    caps = [s.capability for s in fake(a._bus, _CaptureBus).states]
    assert caps == ["source_labels", "source_options"], "a consumer never sees an id it cannot name"
    assert json.loads(fake(a._bus, _CaptureBus).states[0].value) == {
        "-1": "PowerOff",
        "4": "SHIELD TV",
    }
    assert json.loads(fake(a._bus, _CaptureBus).states[1].value) == ["-1", "4"]


class _PostAdapter:
    @staticmethod
    def make():
        from dida_adapter_harmony.adapter import HarmonyAdapter

        class A(HarmonyAdapter):
            def __init__(self) -> None:
                super().__init__()
                self.posts: list[tuple[str, Any]] = []

            @override
            async def _post(self, path, body):
                self.posts.append((path, body))
                return {}

            @override
            async def _sync(self):
                pass

        a = A()
        a._labels, a._options = activity_options({"activities": [{"id": "4", "name": "SHIELD TV"}]})
        return a


async def test_set_source_starts_an_activity_by_id(monkeypatch):
    import asyncio

    import pytest
    from dida_core import CommandRejected

    async def no_wait(_s):
        return None

    monkeypatch.setattr(asyncio, "sleep", no_wait)
    a = _PostAdapter.make()
    await a._set_source("4")
    await a._set_source(POWER_OFF)
    assert a.posts == [("/api/activity", {"activity": "4"}), ("/api/poweroff", {})]
    with pytest.raises(CommandRejected, match="unknown activity id"):
        await a._set_source("SHIELD TV")  # a name is not an id: refused, never guessed
    assert len(a.posts) == 2, "nothing reached the hub for the refused name"


async def test_a_held_key_ticks_until_its_release(monkeypatch):
    import asyncio

    import dida_adapter_harmony.adapter as mod

    monkeypatch.setattr(mod, "HOLD_DELAY_S", 0.03)
    monkeypatch.setattr(mod, "HOLD_INTERVAL_S", 0.02)
    a = mod.HarmonyAdapter()
    a._bus = cast("Bus", _CaptureBus())
    await a._emit_button({"slot": 1, "button": "VolumeUp", "action": "press"})
    await asyncio.sleep(0.11)
    await a._emit_button({"slot": 1, "button": "VolumeUp", "action": "release"})
    await asyncio.sleep(0.06)
    vals = [s.value for s in fake(a._bus, _CaptureBus).states]
    assert vals[0] == "VolumeUp" and vals[-1] == "VolumeUp:release"
    ticks = vals[1:-1]
    assert ticks and set(ticks) == {"VolumeUp:hold"}, (
        "the held key repeats, and nothing after its release"
    )


async def test_a_tap_stays_one_press(monkeypatch):
    import asyncio

    import dida_adapter_harmony.adapter as mod

    monkeypatch.setattr(mod, "HOLD_DELAY_S", 0.05)
    a = mod.HarmonyAdapter()
    a._bus = cast("Bus", _CaptureBus())
    await a._emit_button({"slot": 1, "button": "VolumeUp", "action": "press"})
    await a._emit_button({"slot": 1, "button": "VolumeUp", "action": "release"})
    await asyncio.sleep(0.1)
    assert [s.value for s in fake(a._bus, _CaptureBus).states] == ["VolumeUp", "VolumeUp:release"]


async def test_a_lost_release_stops_at_the_cap_and_hub_holds_are_dropped(monkeypatch):
    import asyncio

    import dida_adapter_harmony.adapter as mod

    monkeypatch.setattr(mod, "HOLD_DELAY_S", 0.0)
    monkeypatch.setattr(mod, "HOLD_INTERVAL_S", 0.01)
    monkeypatch.setattr(mod, "HOLD_MAX_S", 0.05)
    a = mod.HarmonyAdapter()
    a._bus = cast("Bus", _CaptureBus())
    await a._emit_button({"slot": 1, "button": "VolumeUp", "action": "press"})
    await a._emit_button({"slot": 1, "button": "VolumeUp", "action": "hold"})
    await asyncio.sleep(0.15)
    n = len(fake(a._bus, _CaptureBus).states)
    await asyncio.sleep(0.05)
    assert len(fake(a._bus, _CaptureBus).states) == n, "no tick after the cap"
    assert 2 <= n <= 9, "the hub's own hold frame added nothing to our cadence"


async def test_a_new_press_ends_the_previous_keys_repeat(monkeypatch):
    import asyncio

    import dida_adapter_harmony.adapter as mod

    monkeypatch.setattr(mod, "HOLD_DELAY_S", 0.0)
    monkeypatch.setattr(mod, "HOLD_INTERVAL_S", 0.01)
    a = mod.HarmonyAdapter()
    a._bus = cast("Bus", _CaptureBus())
    await a._emit_button({"slot": 1, "button": "VolumeUp", "action": "press"})
    await asyncio.sleep(0.03)
    await a._emit_button({"slot": 1, "button": "VolumeDown", "action": "press"})
    await a._emit_button({"slot": 1, "button": "VolumeDown", "action": "release"})
    mark = len(fake(a._bus, _CaptureBus).states)
    await asyncio.sleep(0.05)
    assert len(fake(a._bus, _CaptureBus).states) == mark, "neither key keeps ticking"
    a._stop_repeats()


def test_note_cfg_version_flags_catalog_dirty():
    from dida_adapter_harmony.adapter import HarmonyAdapter

    a = HarmonyAdapter()
    a._note_cfg_version(7)  # the first value only seeds the baseline
    assert a._cfg_version == 7 and a._catalog_dirty is False, "first version seen does not refresh"
    a._note_cfg_version(7)  # unchanged
    assert a._catalog_dirty is False, "the same version does not refresh"
    a._note_cfg_version(8)  # a bump queues a catalog re-read
    assert a._cfg_version == 8 and a._catalog_dirty is True, "a changed version queues a refresh"
    a._note_cfg_version(None)  # a missing version is ignored
    assert a._cfg_version == 8, "a None version is ignored"
