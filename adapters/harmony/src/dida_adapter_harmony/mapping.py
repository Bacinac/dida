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


# The hub's remote slots (the CC2544 pipe table, API.md 7.1). A paired remote is
# the sibling entity `remote_entity(slot)`: its physical keys are a `button` event
# source, and a remote with a screen also takes `notify`. dida_core.identity lets
# the notify adapter command exactly these entities, so the two must not drift.
REMOTE_SLOTS = range(1, 7)


def remote_entity(slot: int) -> str:
    """Entity id of the remote in one hub slot (1 -> harmony:hub_remote1)."""
    return f"{HUB_ENTITY}_remote{slot}"


def remote_slot(entity_id: str) -> int | None:
    """The slot a remote entity id names, None for every other entity."""
    for slot in REMOTE_SLOTS:
        if entity_id == remote_entity(slot):
            return slot
    return None


def screen_slots(rf_status: dict) -> dict[int, str]:
    """slot -> product name for each paired remote with a screen, from
    `GET /api/rf/status`. A Companion or Smart Control has no screen and takes
    no notification (the hub answers 400 for its slot)."""
    out: dict[int, str] = {}
    for s in (rf_status or {}).get("slots", []) or []:
        slot = s.get("slot")
        if s.get("active") and s.get("has_screen") and slot in REMOTE_SLOTS:
            out[slot] = str(s.get("model_name") or f"Remote {slot}")
    return out


# Why a notification did not reach a remote's screen, as the codes `notify_error`
# carries. The hub words its verdict in a sentence (rf_notify.c) and cannot tell a
# remote asleep from one out of range: neither answers. A powered remote never
# suspends (REMOTE.md, "Sleep Behavior"), so silence from one on its cradle is
# range; on battery, deep standby is the expected state.
NOTIFY_REASONS = ("asleep", "out_of_range", "busy", "remote", "hub")


def notify_reason(error: str, charging: bool) -> str:
    if error.startswith("the remote did not answer"):
        return "out_of_range" if charging else "asleep"
    if error == "the remote is updating or syncing its config":
        return "busy"
    return "remote" if error.startswith("the remote") else "hub"


def slot_charging(rf_status: dict, slot: int) -> bool:
    """Whether the remote in `slot` last reported itself powered (`GET /api/rf/status`)."""
    for s in (rf_status or {}).get("slots", []) or []:
        if s.get("slot") == slot:
            return (s.get("battery") or {}).get("charging") is True
    return False


# Notification limits of `POST /api/rf/notify` (API.md 7.7). The hub folds title
# and text to ASCII and counts the folded text; a body over a limit is refused
# whole, so a long alert is cut here instead of being lost.
NOTIFY_TITLE_MAX = 47
NOTIFY_TEXT_MAX = 159
NOTIFY_ICON_MAX = 8192
NOTIFY_FRAME_MAX = 36864
NOTIFY_FRAME_SIZE = (240, 320)
NOTIFY_ICON_SIZE = 40
# Characters the hub's fold widens or drops; every other one stays one character
# (a letter loses its diacritic, an emoji becomes "?").
_FOLD_WIDTH = {"đ": 2, "Đ": 2, "ß": 2, "€": 3, "…": 3, "°": 0}


def folded_len(text: str) -> int:
    return sum(_FOLD_WIDTH.get(c, 1) for c in text)


def fit_folded(text: str, limit: int) -> str:
    """`text` cut so that the hub's folded form stays within `limit`, ending in
    "..." when anything was cut."""
    if folded_len(text) <= limit:
        return text
    out, used = [], 3
    for c in text:
        w = _FOLD_WIDTH.get(c, 1)
        if used + w > limit:
            break
        out.append(c)
        used += w
    return "".join(out).rstrip() + "..."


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
