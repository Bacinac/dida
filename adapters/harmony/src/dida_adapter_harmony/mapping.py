"""Harmony ↔ canonical-capability translation (HarmonyNG REST API).

The hub runs HarmonyNG (`hub_daemon`) and is modelled as ONE `remote` device: a
`source` picker (the activities — the only real, readable state; its value is the
hub's activity id, its name only a label in `source_labels`) plus a fixed
cluster of momentary `press` buttons (D-pad / transport / volume) exposed as
sibling entities. Harmony has no global key map, only a per-activity one
(`GET /api/rf-mapping`): a press is routed, through the running activity's key
map, to whichever device owns that key.

Keeps the protocol-specific bits (entity ids, the canonical key set, the
activity and key-map parsing) out of the adapter's control flow.
"""

from __future__ import annotations

NAMESPACE = "harmony"
HUB_ENTITY = f"{NAMESPACE}:hub"
# The hub's own id for "no activity" (`GET /api/activity` reports it as -1).
POWER_OFF = "-1"
POWER_OFF_LABEL = "PowerOff"

# Canonical remote key set — suffix -> (candidate HarmonyNG remote button names in
# priority order, label). The button entity id is HUB_ENTITY + "_" + suffix; the
# UI's Remote widget lays them out spatially. The names are the remote button
# names of the per-activity map (GET /api/rf-mapping): the FIRST candidate the
# running activity binds is used. A key the activity does not bind is a no-op
# there. Numbers / channel keys are deliberately omitted — with activity-based
# control you pick an activity then navigate.
REMOTE_KEYS: dict[str, tuple[tuple[str, ...], str]] = {
    "up":        (("DirectionUp",), "Up"),
    "down":      (("DirectionDown",), "Down"),
    "left":      (("DirectionLeft",), "Left"),
    "right":     (("DirectionRight",), "Right"),
    "ok":        (("Select",), "Select"),
    "back":      (("Back", "Exit"), "Back"),
    "menu":      (("Menu",), "Menu"),
    "play":      (("Play",), "Play"),
    "pause":     (("Pause",), "Pause"),
    "stop":      (("Stop",), "Stop"),
    "skip_back": (("Rewind",), "Rewind"),
    "skip_fwd":  (("FastForward",), "Fast forward"),
    "vol_down":  (("VolumeDown",), "Volume down"),
    "vol_up":    (("VolumeUp",), "Volume up"),
    "mute":      (("VolumeMute",), "Mute"),
}


def button_entity(suffix: str) -> str:
    """Sibling entity id for one remote key (e.g. 'ok' -> harmony:hub_ok)."""
    return f"{HUB_ENTITY}_{suffix}"


def activity_options(activities: dict) -> tuple[dict[str, str], list[str]]:
    """Parse `GET /api/activities`.

    Returns (id -> name, ordered source options). The options are activity ids, a
    rule's stable handle: renaming an activity changes only its label. PowerOff
    ("-1") is the "off" state and leads the list; the activities follow in
    Display Order (`order`, lowest first)."""
    acts = (activities or {}).get("activities", []) or []
    ordered = sorted(acts, key=lambda a: (a.get("order", 99), str(a.get("id"))))
    labels: dict[str, str] = {POWER_OFF: POWER_OFF_LABEL}
    for a in ordered:
        aid = str(a.get("id"))
        labels[aid] = a.get("name") or aid
    return labels, list(labels)


def build_button_map(rf_activities: dict, activity_id: object) -> dict[str, tuple[str, str]]:
    """suffix -> (deviceId, device command) for the running activity, from the
    per-activity map of `GET /api/rf-mapping` (its `activities` object).

    Falls back to the map's "-1" then "default" entry, exactly as the hub does
    for a key the activity leaves unmapped. A key absent from all of them is not
    in the result (its press is a no-op). Only plain `device_cmd` bindings are
    taken — layer toggles and activity-start keys are not remote presses."""
    entry = (
        (rf_activities or {}).get(str(activity_id))
        or (rf_activities or {}).get("-1")
        or (rf_activities or {}).get("default")
        or {}
    )
    out: dict[str, tuple[str, str]] = {}
    for suffix, (candidates, _label) in REMOTE_KEYS.items():
        for cand in candidates:
            b = entry.get(cand)
            if (
                isinstance(b, dict)
                and b.get("action") == "device_cmd"
                and b.get("deviceId")
                and b.get("command")
            ):
                out[suffix] = (str(b["deviceId"]), str(b["command"]))
                break
    return out
