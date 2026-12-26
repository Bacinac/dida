"""Samsung appliance OCF resources ↔ canonical capabilities.

Pure functions only, so what the adapter reads from an appliance and what it is
willing to write are testable against a capture, without an appliance on the
network.

An appliance keeps its state in the `/device/0` collection: one member per
resource, each a `{href, rep}` pair. Samsung's own `/<x>/vs/0` resources carry the
live strings and are the ones that push; some have an OCF-standard `/<x>/0` twin.
"""

from __future__ import annotations

import json
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any

from dida_core.capabilities import Value

NAMESPACE = "samsung"

SEED_PATH = ("device", "0")
# Only the `/vs/0` resources push; a `/<x>/0` twin accepts the registration and
# never sends.
OBSERVE_PATHS: tuple[tuple[str, ...], ...] = (
    ("operational", "state", "vs", "0"),
    ("power", "vs", "0"),
    ("remotectrl", "vs", "0"),
    ("energy", "consumption", "vs", "0"),
)

_POWER = "/power/0"
_POWER_VS = "/power/vs/0"
_STATE_VS = "/operational/state/vs/0"
_REMOTE = "/remotectrl/0"
_REMOTE_VS = "/remotectrl/vs/0"
_ENERGY_VS = "/energy/consumption/vs/0"
_SETINFO = "/wm/setinfo/vs/0"
_WASHER_VS = "/washer/vs/0"
_COURSE = "/st/washercourse/vs/0"
WASHER_PATHS = (("washer", "vs", "0"), ("st", "washercourse", "vs", "0"))

_F_POWER = "x.com.samsung.da.power"
_F_STATE = "x.com.samsung.da.state"
_F_DELAY = "x.com.samsung.da.delayEndTime"

# The same three words the SmartThings cloud reports, so a rule written against
# one reads the other.
_MACHINE = {
    "ready": "stop",
    "end": "stop",
    "run": "run",
    "running": "run",
    "pause": "pause",
    "paused": "pause",
}
_MACHINE_OPTIONS = ("run", "pause", "stop")
_NATIVE_STATE = {"run": "Run", "pause": "Pause", "stop": "Ready"}
# What the appliance reports once each write has taken.
_SETTLED = {"Run": ("run", "running"), "Pause": ("pause", "paused"), "Ready": ("ready", "end")}

# Laundry and dishwasher boards report this literal as instantaneous power whether
# off, idle or running; it is not a reading.
_DEAD_POWER = "-500"


# A washer's cycle settings: key → (name, field, the field listing what it takes).
# Each is an entity of its own beside the appliance, since one entity holds one enum.
_SETTINGS = {
    "temperature": (
        "Water temperature",
        "x.com.samsung.da.waterTemperature",
        "x.com.samsung.da.supportedWaterTemperature",
    ),
    "spin": ("Spin", "x.com.samsung.da.spinLevel", "x.com.samsung.da.supportedSpinLevel"),
    "rinse": (
        "Rinse cycles",
        "x.com.samsung.da.rinseCycles",
        "x.com.samsung.da.supportedRinseCycles",
    ),
}


# Delay End: the board holds the time from now at which the cycle is to finish and
# counts it down. A person thinks of when the programme starts: not at all, now, at
# a clock time, or so that it is finished by one.
DELAY_OFF, DELAY_NOW, DELAY_START, DELAY_END = "off", "start now", "start at", "finish at"
DELAY_MODES = (DELAY_OFF, DELAY_NOW, DELAY_START, DELAY_END)
_DAY = 86400


class Refused(ValueError):
    """A command the appliance would not take, said before anything is sent."""


@dataclass(frozen=True)
class Reading:
    cap: str
    value: Value
    unit: str | None = None


@dataclass(frozen=True)
class Setting:
    key: str
    name: str
    value: str
    options: tuple[str, ...]


@dataclass(frozen=True)
class Write:
    path: tuple[str, ...]
    body: dict[str, Any]
    href: str
    field: str
    settled: tuple[object, ...]  # values of `field` that mean the write took
    within: tuple[int, int] | None = None  # or the span of seconds a `HH:MM:SS` field must read


def entity_id(device_id: str) -> str:
    return f"{NAMESPACE}:{device_id}"


def kind(resource_types: Iterable[object] | None) -> str:
    """`oic.d.washer` → `washer`; an appliance that names no device type is `appliance`."""
    for rt in resource_types or ():
        if isinstance(rt, str) and rt.startswith("oic.d."):
            return rt.removeprefix("oic.d.")
    return "appliance"


def title(kind_: str) -> str:
    return kind_.replace("_", " ").replace(".", " ").strip().capitalize() or "Appliance"


def flatten(collection) -> dict[str, dict[str, Any]]:
    """The `/device/0` collection as `{href: rep}`. Raises on anything else, so a
    refusal or a truncated answer is never read as an appliance with no state."""
    if not isinstance(collection, list):
        raise ValueError(f"/device/0 is not a collection: {type(collection).__name__}")
    out: dict[str, dict[str, Any]] = {}
    for member in collection:
        if not isinstance(member, dict):
            continue
        href = member.get("href")
        rep = member.get("rep")
        if isinstance(href, str) and isinstance(rep, dict):
            out[href] = rep
    if not out:
        raise ValueError("/device/0 holds no resources")
    return out


def _true(value) -> bool:
    return str(value).lower() == "true"


def power_writable(res: dict[str, dict[str, Any]]) -> bool:
    """Whether the model takes power on/off over the network at all."""
    return _true((res.get(_SETINFO) or {}).get("x.com.samsung.da.isModelSettingPowerOnOff"))


def remote_control(res: dict[str, dict[str, Any]]) -> bool:
    """Smart Control as the appliance reports it; an appliance that has no such
    resource is not gated by one."""
    twin = res.get(_REMOTE)
    if twin is not None and "value" in twin:
        return bool(twin["value"])
    rep = res.get(_REMOTE_VS)
    if rep is not None:
        return _true(rep.get("x.com.samsung.da.remoteControlEnabled"))
    return True


def _on(res: dict[str, dict[str, Any]]) -> bool | None:
    twin = res.get(_POWER)
    if twin is not None and "value" in twin:
        return bool(twin["value"])
    rep = res.get(_POWER_VS)
    if rep is not None and _F_POWER in rep:
        return bool(rep[_F_POWER] == "On")
    return None


def _num(value) -> float | None:
    try:
        return float(value)
    except TypeError, ValueError:
        return None


def seconds(hms) -> int:
    """`HH:MM:SS` → seconds; anything else is no time left."""
    try:
        h, m, s = (int(part) for part in str(hms).split(":"))
    except ValueError:
        return 0
    return max(0, h * 3600 + m * 60 + s)


def machine_state(res: dict[str, dict[str, Any]]) -> str | None:
    raw = (res.get(_STATE_VS) or {}).get(_F_STATE)
    if raw is None:
        return None
    return _MACHINE.get(str(raw).lower(), str(raw).lower())


def readings(res: dict[str, dict[str, Any]]) -> list[Reading]:
    out: list[Reading] = []
    on = _on(res)
    if on is not None:
        out.append(Reading("on_off", on))

    state = machine_state(res)
    if state is not None:
        rep = res[_STATE_VS]
        running = state == "run"
        options = list(_MACHINE_OPTIONS) + ([state] if state not in _MACHINE_OPTIONS else [])
        out.append(Reading("enum", state))
        out.append(Reading("enum_options", json.dumps(options)))
        # The phase and the countdown mean something only during a cycle: at rest
        # the board parks the last programme's length there.
        phase = rep.get("x.com.samsung.da.progress")
        out.append(Reading("text", str(phase) if running and phase not in (None, "None") else ""))
        out.append(
            Reading(
                "remaining", seconds(rep.get("x.com.samsung.da.remainingTime")) if running else 0
            )
        )

    energy = res.get(_ENERGY_VS) or {}
    raw_power = energy.get("x.com.samsung.da.instantaneousPower")
    power = None if str(raw_power) == _DEAD_POWER else _num(raw_power)
    if power is not None and power >= 0:
        if str(energy.get("x.com.samsung.da.instantaneousPowerUnit", "")).upper() == "KW":
            power *= 1000
        out.append(Reading("power", power, "W"))
    total = _num(energy.get("x.com.samsung.da.cumulativePower"))
    if total is not None and total >= 0:
        if str(energy.get("x.com.samsung.da.cumulativeUnit", "")).upper() != "KWH":
            total /= 1000
        out.append(Reading("energy", round(total, 3), "kWh"))
    return out


def settings(res: dict[str, dict[str, Any]]) -> list[Setting]:
    """The cycle settings the appliance reports together with what each takes."""
    rep = res.get(_WASHER_VS) or {}
    out: list[Setting] = []
    for key, (name, field, supported) in _SETTINGS.items():
        options = rep.get(supported)
        if field in rep and isinstance(options, list) and options:
            out.append(Setting(key, name, str(rep[field]), tuple(str(o) for o in options)))
    return out


def washer_selection(res: dict[str, dict[str, Any]]) -> dict[str, Any] | None:
    if _WASHER_VS not in res or _on(res) is False:
        return None
    course = res.get(_COURSE, {})
    washer = res[_WASHER_VS]
    return {
        "course": course.get("x.com.samsung.da.st.washerMode"),
        "table": course.get("x.com.samsung.da.st.courseTable"),
        "state": machine_state(res),
        **{key: washer.get(field) for key, (_, field, _) in _SETTINGS.items()},
        **{
            key: washer[f"x.com.samsung.da.{key}"]
            for key in (
                "detergentLevel",
                "softenerLevel",
                "eco",
                "bubbleSoak",
                "intensive",
                "preWash",
                "superSpeed",
            )
            if f"x.com.samsung.da.{key}" in washer
        },
    }


def has_delay(res: dict[str, dict[str, Any]]) -> bool:
    return _F_DELAY in (res.get(_STATE_VS) or {})


def delay_left(res: dict[str, dict[str, Any]]) -> int:
    """Seconds until the delayed cycle is to finish; 0 with no delay set."""
    return seconds((res.get(_STATE_VS) or {}).get(_F_DELAY))


def programme(res: dict[str, dict[str, Any]]) -> int:
    """How long the selected programme lasts: at rest the board holds its length
    in the countdown field."""
    return seconds((res.get(_STATE_VS) or {}).get("x.com.samsung.da.remainingTime"))


def delay_for(mode: str, at: int, now: int, lasts: int) -> int:
    """The delay, in seconds from `now` (second of the day) to the cycle's end, that
    starts or ends a programme of `lasts` seconds at minute-of-day `at`."""
    gap = (at * 60 - now) % _DAY
    if mode == DELAY_START:
        return gap + lasts
    if mode == DELAY_END:
        if gap < lasts:
            raise Refused("the programme lasts longer than that")
        return gap
    raise Refused(f"the delay takes {', '.join(DELAY_MODES)}")


def delay_write(left: int, res: dict[str, dict[str, Any]]) -> Write:
    """The write that sets the delay to `left` seconds, 0 clearing it."""
    if not has_delay(res):
        raise Refused("this appliance has no delay")
    if not remote_control(res):
        raise Refused("Smart Control is off on the appliance")
    if machine_state(res) != "stop":
        raise Refused("the delay is set before the cycle starts")
    minutes = -(-left // 60)
    body = {_F_DELAY: f"{minutes // 60:02d}:{minutes % 60:02d}:00"}
    span = (0, 0) if minutes == 0 else (max(1, minutes * 60 - 120), minutes * 60)
    return Write(("operational", "state", "vs", "0"), body, _STATE_VS, _F_DELAY, (), span)


def setting_write(
    key: str, command: str, args: dict[str, Any] | None, res: dict[str, dict[str, Any]]
) -> Write:
    """The write that sets one cycle setting. Raises `Refused` like `write_for`."""
    found = next((s for s in settings(res) if s.key == key), None)
    if found is None:
        raise Refused(f"this appliance has no {key} setting")
    if command != "set_option":
        raise Refused(f"{key} has no {command}")
    value = str((args or {}).get("value"))
    if value not in found.options:
        raise Refused(f"{key} takes {', '.join(found.options)}")
    if not remote_control(res):
        raise Refused("Smart Control is off on the appliance")
    field = _SETTINGS[key][1]
    return Write(("washer", "vs", "0"), {field: value}, _WASHER_VS, field, (value,))


def device_type(caps: set[str]) -> str | None:
    if "on_off" in caps:
        return "switch"
    if caps & {"power", "energy", "text"}:
        return "sensor"
    return None


def write_for(
    cap: str, command: str, args: dict[str, Any] | None, res: dict[str, dict[str, Any]]
) -> Write:
    """The one write `command` means on this appliance. Raises `Refused` for a
    command it would ignore without saying so."""
    if cap == "on_off":
        if command == "toggle":
            command = "turn_off" if _on(res) else "turn_on"
        if command not in ("turn_on", "turn_off"):
            raise Refused(f"on_off has no {command}")
        if not power_writable(res):
            raise Refused("this model does not take power on or off over the network")
        want = command == "turn_on"
        if _POWER in res:
            return Write(("power", "0"), {"value": want}, _POWER, "value", (want,))
        native = "On" if want else "Off"
        return Write(("power", "vs", "0"), {_F_POWER: native}, _POWER_VS, _F_POWER, (native,))
    if cap == "enum" and command == "set_option":
        if _STATE_VS not in res:
            raise Refused("this appliance reports no cycle state")
        native = _NATIVE_STATE.get(str((args or {}).get("value")))
        if native is None:
            raise Refused(f"the cycle takes {', '.join(_MACHINE_OPTIONS)}")
        if not remote_control(res):
            raise Refused("Smart Control is off on the appliance")
        return Write(
            ("operational", "state", "vs", "0"),
            {_F_STATE: native},
            _STATE_VS,
            _F_STATE,
            _SETTLED[native],
        )
    raise Refused(f"{cap} has no {command} here")


def took(write: Write, rep: dict[str, Any] | None) -> bool:
    """Whether the appliance, read back, holds what `write` asked for."""
    value = (rep or {}).get(write.field)
    if write.within is not None:
        return value is not None and write.within[0] <= seconds(value) <= write.within[1]
    if isinstance(value, str):
        return value.lower() in {str(v).lower() for v in write.settled}
    return value in write.settled
