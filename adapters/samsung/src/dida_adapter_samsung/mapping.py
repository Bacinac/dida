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
from dataclasses import dataclass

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

_F_POWER = "x.com.samsung.da.power"
_F_STATE = "x.com.samsung.da.state"

# The same three words the SmartThings cloud reports, so a rule written against
# one reads the other.
_MACHINE = {"ready": "stop", "end": "stop", "run": "run", "running": "run", "pause": "pause", "paused": "pause"}
_MACHINE_OPTIONS = ("run", "pause", "stop")
_NATIVE_STATE = {"run": "Run", "pause": "Pause", "stop": "Ready"}
# What the appliance reports once each write has taken.
_SETTLED = {"Run": ("run", "running"), "Pause": ("pause", "paused"), "Ready": ("ready", "end")}

# Laundry and dishwasher boards report this literal as instantaneous power whether
# off, idle or running; it is not a reading.
_DEAD_POWER = "-500"


class Refused(ValueError):
    """A command the appliance would not take, said before anything is sent."""


@dataclass(frozen=True)
class Reading:
    cap: str
    value: object
    unit: str | None = None
    category: str | None = None
    diagnostic: bool = False


@dataclass(frozen=True)
class Write:
    path: tuple[str, ...]
    body: dict
    href: str
    field: str
    settled: tuple[object, ...]  # values of `field` that mean the write took


def entity_id(device_id: str) -> str:
    return f"{NAMESPACE}:{device_id}"


def kind(resource_types) -> str:
    """`oic.d.washer` → `washer`; an appliance that names no device type is `appliance`."""
    for rt in resource_types or ():
        if isinstance(rt, str) and rt.startswith("oic.d."):
            return rt.removeprefix("oic.d.")
    return "appliance"


def title(kind_: str) -> str:
    return kind_.replace("_", " ").replace(".", " ").strip().capitalize() or "Appliance"


def flatten(collection) -> dict[str, dict]:
    """The `/device/0` collection as `{href: rep}`. Raises on anything else, so a
    refusal or a truncated answer is never read as an appliance with no state."""
    if not isinstance(collection, list):
        raise ValueError(f"/device/0 is not a collection: {type(collection).__name__}")
    out: dict[str, dict] = {}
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


def power_writable(res: dict[str, dict]) -> bool:
    """Whether the model takes power on/off over the network at all."""
    return _true((res.get(_SETINFO) or {}).get("x.com.samsung.da.isModelSettingPowerOnOff"))


def remote_control(res: dict[str, dict]) -> bool:
    """Smart Control as the appliance reports it; an appliance that has no such
    resource is not gated by one."""
    twin = res.get(_REMOTE)
    if twin is not None and "value" in twin:
        return bool(twin["value"])
    rep = res.get(_REMOTE_VS)
    if rep is not None:
        return _true(rep.get("x.com.samsung.da.remoteControlEnabled"))
    return True


def _on(res: dict[str, dict]) -> bool | None:
    twin = res.get(_POWER)
    if twin is not None and "value" in twin:
        return bool(twin["value"])
    rep = res.get(_POWER_VS)
    if rep is not None and _F_POWER in rep:
        return rep[_F_POWER] == "On"
    return None


def _num(value) -> float | None:
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def seconds(hms) -> int:
    """`HH:MM:SS` → seconds; anything else is no time left."""
    try:
        h, m, s = (int(part) for part in str(hms).split(":"))
    except ValueError:
        return 0
    return max(0, h * 3600 + m * 60 + s)


def machine_state(res: dict[str, dict]) -> str | None:
    raw = (res.get(_STATE_VS) or {}).get(_F_STATE)
    if raw is None:
        return None
    return _MACHINE.get(str(raw).lower(), str(raw).lower())


def readings(res: dict[str, dict]) -> list[Reading]:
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
        out.append(Reading("enum_options", json.dumps(options), category="config"))
        # The phase and the countdown mean something only during a cycle: at rest
        # the board parks the last programme's length there.
        phase = rep.get("x.com.samsung.da.progress")
        out.append(Reading("text", str(phase) if running and phase not in (None, "None") else "", category="config"))
        out.append(Reading("remaining", seconds(rep.get("x.com.samsung.da.remainingTime")) if running else 0))

    energy = res.get(_ENERGY_VS) or {}
    raw_power = energy.get("x.com.samsung.da.instantaneousPower")
    power = None if str(raw_power) == _DEAD_POWER else _num(raw_power)
    if power is not None and power >= 0:
        if str(energy.get("x.com.samsung.da.instantaneousPowerUnit", "")).upper() == "KW":
            power *= 1000
        out.append(Reading("power", power, "W", category="diagnostic", diagnostic=True))
    total = _num(energy.get("x.com.samsung.da.cumulativePower"))
    if total is not None and total >= 0:
        if str(energy.get("x.com.samsung.da.cumulativeUnit", "")).upper() != "KWH":
            total /= 1000
        out.append(Reading("energy", round(total, 3), "kWh", category="diagnostic", diagnostic=True))
    return out


def device_type(caps: set[str]) -> str | None:
    if "on_off" in caps:
        return "switch"
    if caps & {"power", "energy", "text"}:
        return "sensor"
    return None


def write_for(cap: str, command: str, args: dict | None, res: dict[str, dict]) -> Write:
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
        return Write(("operational", "state", "vs", "0"), {_F_STATE: native}, _STATE_VS, _F_STATE, _SETTLED[native])
    raise Refused(f"{cap} has no {command} here")


def took(write: Write, rep: dict | None) -> bool:
    """Whether the appliance, read back, holds what `write` asked for."""
    value = (rep or {}).get(write.field)
    if isinstance(value, str):
        return value.lower() in {str(v).lower() for v in write.settled}
    return value in write.settled
