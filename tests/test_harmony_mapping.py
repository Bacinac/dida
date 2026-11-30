"""Regression tests for the Harmony hub <-> canonical mapping (HarmonyNG REST).

Run inside the harmony adapter image (dida_adapter_harmony installed):
    docker run --rm -v /mnt/docker/dida:/w -w /w --entrypoint sh dida/adapter-harmony:latest \
      -c "python -m pytest tests/test_harmony_mapping.py"

Covers activity_options (the `GET /api/activities` parse: Display-Order sorting,
PowerOff-leads-the-list, the name/id maps) and build_button_map (the per-activity
`GET /api/rf-mapping` resolution: REMOTE_KEYS priority candidates, the "-1" then
"default" fallback the hub itself applies, str(activity_id) matching, and that
only plain device_cmd bindings count).
"""
from dida_adapter_harmony.mapping import (
    POWER_OFF,
    activity_options,
    build_button_map,
    button_entity,
)


# --- button_entity -----------------------------------------------------------
def test_button_entity():
    assert button_entity("ok") == "harmony:hub_ok", "suffix appended to the hub entity id"
    assert button_entity("vol_up") == "harmony:hub_vol_up", "suffix appended to the hub entity id"


# --- activity_options: GET /api/activities -> (name->id, id->name, options) --
def test_activity_options():
    activities = {
        "activities": [
            {"id": "5", "name": "Listen to Music", "order": 2},
            {"id": "3", "name": "Watch TV", "order": 0},
            {"id": "4", "name": "Watch a Movie", "order": 1},
        ]
    }
    by_name, id_to_name, options = activity_options(activities)
    assert by_name == {"Watch TV": "3", "Watch a Movie": "4", "Listen to Music": "5"}, "name -> id"
    assert id_to_name == {"3": "Watch TV", "4": "Watch a Movie", "5": "Listen to Music"}, "id -> name"
    assert options == [POWER_OFF, "Watch TV", "Watch a Movie", "Listen to Music"], (
        "PowerOff leads, the activities follow in Display Order (`order`, lowest first)"
    )

    # ids and names are always strings, even when the hub sends ints.
    by_name, id_to_name, _ = activity_options({"activities": [{"id": 7, "name": "Game"}]})
    assert by_name == {"Game": "7"} and id_to_name == {"7": "Game"}, "ids coerced to str"

    # a nameless activity falls back to its id as the label.
    _, _, options = activity_options({"activities": [{"id": 9}]})
    assert options == [POWER_OFF, "9"], "id stands in for a missing name"

    assert activity_options(None) == ({}, {}, [POWER_OFF]), "missing payload -> just PowerOff"
    assert activity_options({}) == ({}, {}, [POWER_OFF]), "no 'activities' key -> just PowerOff"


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
        "default": {"Menu": _cmd("dev-tv", "Menu")},
    }

    m = build_button_map(rf_activities, "3")
    assert m["up"] == ("dev-tv", "DirectionUp"), "single-candidate key resolves directly"
    assert m["ok"] == ("dev-avr", "Select"), "REMOTE_KEYS['ok'] is ('Select',) — OK is not a candidate"
    assert m["vol_up"] == ("dev-avr", "VolumeUp"), "vol_up maps through"
    # back = ("Back", "Exit"): Back is absent, so the second candidate wins.
    assert m["back"] == ("dev-tv", "Exit"), "first PRESENT candidate in priority order wins"
    assert "down" not in m, "a key the activity does not bind is simply absent from the map"
    assert "mute" not in m, "a binding only in the '-1' entry is not taken when the activity itself matched"

    # activity_id is matched via str(), so an int id finds the string-keyed entry.
    assert build_button_map(rf_activities, 3) == m, "activity_id matched by str()"

    # unknown activity -> hub falls back to '-1', then 'default'.
    fb = build_button_map(rf_activities, 999)
    assert fb == {"mute": ("dev-avr", "Mute")}, "unknown activity falls back to the '-1' entry"

    # no '-1' entry either -> 'default'.
    assert build_button_map({"default": {"Menu": _cmd("dev-tv", "Menu")}}, 999) == {
        "menu": ("dev-tv", "Menu")
    }, "with no activity and no '-1', the 'default' entry applies"

    assert build_button_map({}, "3") == {}, "no entries at all -> empty map"
    assert build_button_map(None, "3") == {}, "missing rf-mapping -> empty map"


# --- reachability: the verdict from the source, edge-triggered --------------------


class _ReachBus:
    def __init__(self) -> None:
        self.reach: list = []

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
    a._bus = _ReachBus()
    await a._publish_reach(False, "hub disconnected")
    await a._publish_reach(False, "hub disconnected")
    assert _rkeys(a._bus) == [(HUB_ENTITY, False)]


# --- live /ws event ingest ----------------------------------------------------


class _CaptureBus:
    """A bus that keeps every entity, state and reachability event published."""

    def __init__(self) -> None:
        self.states: list = []
        self.entities: list = []
        self.reach: list = []

    async def publish_reachability(self, event) -> None:
        self.reach.append(event)

    async def publish_state(self, update) -> None:
        self.states.append(update)

    async def publish_entity(self, info) -> None:
        self.entities.append(info)


async def test_emit_button_is_a_momentary_event_source():
    from dida_adapter_harmony.adapter import HUB_ENTITY, HarmonyAdapter

    a = HarmonyAdapter()
    a._bus = _CaptureBus()
    a._name = "Harmony Hub"

    await a._emit_button({"type": "button", "slot": 1, "button": "BigScreen", "action": "press"})
    await a._emit_button({"type": "button", "slot": 1, "button": "BigScreen", "action": "press"})

    eid = f"{HUB_ENTITY}_remote1"
    ents = [e for e in a._bus.entities if e.entity_id == eid]
    assert len(ents) == 1, "the remote-slot button entity is announced exactly once"
    assert ents[0].capabilities == ["button"], "it is a BUTTON event source"
    assert ents[0].device == HUB_ENTITY and ents[0].device_type == "button", "grouped under the hub"

    vals = [(s.entity_id, s.capability, s.value) for s in a._bus.states]
    assert vals == [(eid, "button", "BigScreen"), (eid, "button", "BigScreen")], (
        "each press fires; a button is a momentary event, never deduped"
    )

    # hold / release carry the phase in the value, and the slot addresses the entity.
    a._bus = _CaptureBus()
    await a._emit_button({"button": "Gate", "slot": 2, "action": "hold"})
    assert a._bus.states[-1].value == "Gate:hold", "a non-press phase is suffixed onto the value"
    assert a._bus.states[-1].entity_id == f"{HUB_ENTITY}_remote2", "the slot addresses the entity"

    # a frame without a button is dropped — no entity, no state.
    a._bus = _CaptureBus()
    await a._emit_button({"slot": 1, "action": "press"})
    assert a._bus.states == [] and a._bus.entities == [], "a buttonless frame is ignored"


async def test_on_activity_state_publishes_source_live():
    from dida_adapter_harmony.adapter import HarmonyAdapter

    a = HarmonyAdapter()
    a._bus = _CaptureBus()
    a._name = "Harmony Hub"
    a._id_to_name = {"3": "Watch TV"}
    a._rf_activities = {}

    await a._on_activity_state({"activity": "3"})
    src = [s for s in a._bus.states if s.capability == "source"]
    assert src and src[-1].value == "Watch TV", "a live activity id resolves through the poll's name map"

    await a._on_activity_state({"activity": "-1"})
    src = [s for s in a._bus.states if s.capability == "source"]
    assert src[-1].value == POWER_OFF, "-1 is PowerOff"


def test_note_cfg_version_flags_catalog_dirty():
    from dida_adapter_harmony.adapter import HarmonyAdapter

    a = HarmonyAdapter()
    a._note_cfg_version(7)      # the first value only seeds the baseline
    assert a._cfg_version == 7 and a._catalog_dirty is False, "first version seen does not refresh"
    a._note_cfg_version(7)      # unchanged
    assert a._catalog_dirty is False, "the same version does not refresh"
    a._note_cfg_version(8)      # a bump queues a catalog re-read
    assert a._cfg_version == 8 and a._catalog_dirty is True, "a changed version queues a refresh"
    a._note_cfg_version(None)   # a missing version is ignored
    assert a._cfg_version == 8, "a None version is ignored"
