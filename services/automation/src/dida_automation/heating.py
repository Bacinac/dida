"""The heating controller: rooms → TRV setpoints, rooms → boiler.

It runs inside the automation service because it is the same kind of thing — a
derivation over state that acts — and because a control loop needs what that
service already has: the live snapshot, the bus, and a tick. It is deliberately
NOT expressible as a rule: hysteresis latches and anti-cycling timers are state
over time, and a Starlark script (no I/O, no timers, no memory) structurally
cannot hold them.

What it does every tick:

  1. read the state of everything the config references (one query, with the
     timestamps — freshness is part of the decision, not a detail),
  2. per room: resolve the target, decide whether it calls for heat,
  3. write each valve's setpoint (only on a real change, then VERIFY the valve
     took it — a TRV that never echoes its setpoint is broken, and saying so is
     the whole point of an integration you can trust),
  4. one boiler decision for the house, with anti-cycling on both edges,
  5. publish what it decided as `heating:*` state, which is what the UI reads.

Publishing is how the decisions leave this process: no surface re-derives them,
and the whole thing lands in history for free — a season of target-vs-actual per
room is exactly what you need to tune a house.
"""

from __future__ import annotations

import json
import logging
import time
from collections.abc import Callable
from datetime import datetime
from typing import Any, cast
from zoneinfo import ZoneInfo

import asyncpg
from dida_core import AdapterConfig, Bus, StateUpdate, app_setting, prepare_command
from dida_core.capabilities import Value
from dida_core.heating import (
    OFF,
    PRESENCE_CAPS,
    VACANT,
    HeatingSettings,
    RoomEntities,
    RoomHeating,
    boiler_decision,
    boiler_demand,
    demands_heat,
    derive_rooms,
    detect_window,
    frost_for,
    house_away,
    next_step,
    preheat_minutes,
    profile_setpoint,
    room_vacant,
    target_for,
    validate_room,
    validate_settings,
)

log = logging.getLogger("dida.automation.heating")

SETTINGS_KEY = "heating"
# How long a valve gets to echo what we wrote before we call it broken. Long on
# purpose: a battery TRV reports on its own schedule, not ours.
VERIFY_S = 900.0
# An unechoed write is sent again after this. Commands are fire-and-forget, so one
# published while the valve's adapter restarts — every deploy — is simply gone, and
# the same command twice costs the valve nothing.
RESEND_S = 120.0
# TRVs step in halves; anything finer would write forever without converging.
STEP = 0.5
# A valve driven by the room's thermometer is only opened or shut, by a setpoint its
# own thermometer on the radiator cannot reach either way. Shut is a real setpoint,
# not a hold, so a shut valve still opens by itself to guard against frost.
OPEN_SETPOINT, SHUT_SETPOINT = 28.0, 10.0
# A head that opens its valve to a set percentage while it heats is held fully open:
# an open room gets the whole radiator.
HEATING_VALVE_POSITION = 100.0
# The room's reading fed to a head that regulates on an external one: resent once it
# moves this far, and this often regardless. A TRV-ZBT falls back to its own
# thermometer two hours after the last reading it took, and an unchanged reading
# restarts that clock, so the refresh leaves three lost writes of margin.
FEED_DELTA, FEED_S = 0.2, 1800.0
# A valve's own facets the controller reads. Window detection is `window_detection`
# on a Tuya head and `open_window` on a Sonoff one.
WINDOW_DETECTION = ("window_detection", "open_window")
VALVE_FACETS = (
    "window_open",
    "preset",
    "system_mode",
    *WINDOW_DETECTION,
    "min_temperature",
    "max_temperature",
    "heating_valve_position",
    "smart_temperature_control",
    "temperature_sensor_select",
    "external_temperature_input",
    "fault_status",
)

# Room status, published as the room entity's `text`. One vocabulary, English like
# every other adapter descriptor — the UI translates it.
ST_OFF = "off"  # heating disabled, house-wide or for this room
ST_SUMMER = "summer"  # outdoor temperature above the cutoff
ST_WINDOW = "window"  # a window is open here
ST_STALE = "stale"  # no fresh room reading — refusing to heat blind
ST_NO_SENSOR = "no_sensor"
ST_VALVE_ERROR = "valve_error"  # a valve won't take a setting, or reports a fault of its own
ST_HEATING = "heating"
# calls for heat, but the boiler is not running (resting, no quorum, or not its call)
ST_WAITING = "waiting"
ST_PREHEAT = "preheat"  # climbing early so it ARRIVES at the scheduled temperature
ST_VACANT = "vacant"  # nobody has been in it, so comfort is running as eco
ST_IDLE = "idle"
# Statuses that hold the room at a real target, as opposed to parking it at frost.
REGULATING = frozenset({ST_HEATING, ST_PREHEAT, ST_VACANT, ST_IDLE})


class Room:
    """One room's live view: its config, what it resolved to, and why.

    `sensors`/`valves` are what the room actually contains (its assigned entities),
    overridden by the config only where the config says so."""

    __slots__ = (
        "area_id",
        "cfg",
        "contacts",
        "demand",
        "name",
        "presence",
        "profile",
        "sensors",
        "status",
        "target",
        "temperature",
        "valves",
    )

    def __init__(self, area_id: int, name: str, cfg: RoomHeating, contains: RoomEntities) -> None:
        self.area_id = area_id
        self.name = name
        self.cfg = cfg
        self.valves = cfg.valves or list(contains.valves)
        self.sensors = [cfg.sensor] if cfg.sensor else list(contains.sensors)
        self.contacts = list(contains.contacts)
        self.presence = list(contains.presence) if cfg.eco_when_empty else []
        self.temperature: float | None = None
        self.target: float | None = None
        self.profile = ""
        self.demand = False
        self.status = ST_IDLE


class HeatingController:
    def __init__(
        self, bus: Bus, pool: asyncpg.Pool, unreachable: Callable[[], frozenset[str]]
    ) -> None:
        self._bus = bus
        self._pool = pool
        # The automation engine's view of which entities sit on an unreachable device.
        # A window contact that dropped off while "open" would otherwise hold its room
        # at frost for as long as it stays gone, and a boiler relay would be cycled on
        # a state nobody is reporting.
        self._unreachable = unreachable
        self._boiler_unknown_logged = False
        self._settings = HeatingSettings()
        self._rooms: list[Room] = []
        self._tz = ZoneInfo("Europe/Zagreb")
        self._astro_cfg = AdapterConfig("astro", pool)
        # Per valve setting (its entity id): what we last wrote and when (monotonic),
        # and when it was last sent — a resend keeps the write's own clock, which is
        # what the did-it-take verification runs on.
        self._written: dict[str, tuple[object, float]] = {}
        self._sent: dict[str, float] = {}
        # Valves seen reporting a position above 0. Some heads report 0 % whatever
        # the valve does, so only one that has been seen open can vouch for being
        # shut. In memory only: after a restart the stop waits until heads prove
        # themselves again, which is the safe side — the check only ever stops.
        self._seen_open: set[str] = set()
        # Valve settings already reported as not echoed — logged once, not every
        # tick, so a dead TRV doesn't drown the log.
        self._valve_errors: set[str] = set()
        self._faults: dict[str, str] = {}  # per valve: the fault it reports, logged once
        self._boiler_on: bool | None = None
        self._boiler_since = 0.0  # epoch seconds of the last boiler transition
        self._master_off_logged = False  # logged the "off while running" warning once
        self._published: dict[tuple[str, str], object] = {}
        # Per room: the recent temperature trace our own window detection reads, and
        # when it decided a window was open. In memory only — after a restart the
        # trace refills within the measuring window, and until it has, no detection
        # is better than one made up from two samples.
        self._trace: dict[int, list[tuple[float, float]]] = {}
        self._window_since: dict[int, float] = {}
        # Per room: whether it was calling for heat last tick. The demand hysteresis
        # is a LATCH (keep calling until a deadband above target), so it must persist
        # across ticks — and `Room` objects are rebuilt on every reload(), which runs
        # before every tick, so it cannot live on the Room. Keyed by area_id, like
        # the trace above. A restart starts from the demand last published: inside
        # the band an empty latch reads "not calling", so every deploy would stop a
        # room mid-climb and the boiler with it.
        self._demand: dict[int, bool] = {}
        # Last config error logged per room (and "" for the house), so a config that
        # stays broken says so ONCE instead of every reload — the reason the same
        # guard exists for automation rules.
        self._invalid_logged: dict[int | str, str] = {}

    async def reload(self) -> None:
        """Re-read the config. Invalid rows are skipped LOUDLY: a house whose config
        stopped decoding must not silently fall back to heating nothing."""
        raw = await app_setting(self._pool, SETTINGS_KEY)
        try:
            self._settings = validate_settings(_json(raw)) if raw else HeatingSettings()
            self._invalid_logged.pop("", None)
        except Exception as exc:
            log.debug("heating settings invalid", exc_info=True)
            self._log_invalid("", f"heating settings invalid ({exc}) — controller idle until fixed")
            self._settings = HeatingSettings()
        # A room with a thermostatic valve in it IS a heated room — no separate act of
        # adding it. Its config is an overlay on that, and a room that never got one
        # runs the defaults rather than being left out in the cold.
        contains, _orphans = await derive_rooms(self._pool)
        rows = await self._pool.fetch(
            "SELECT id, name, kind, heating_config FROM areas ORDER BY id"
        )
        rooms: list[Room] = []
        for r in rows:
            here = contains.get(r["id"], RoomEntities([], [], [], []))
            raw = r["heating_config"]
            if raw is None and not here.valves:
                continue
            try:
                cfg = validate_room(raw) if raw is not None else RoomHeating()
            except Exception as exc:
                log.debug("heating config of room %s invalid", r["id"], exc_info=True)
                self._log_invalid(r["id"], f"room {r['id']} heating config invalid: {exc}")
                continue
            self._invalid_logged.pop(r["id"], None)
            room = Room(r["id"], r["name"] or r["kind"] or f"area {r['id']}", cfg, here)
            if room.valves:
                rooms.append(room)
        self._rooms = rooms
        try:
            await self._astro_cfg.load()
            name = self._astro_cfg.get("tz", "") or "Europe/Zagreb"
            self._tz = ZoneInfo(name)
        except Exception as exc:
            log.warning(
                "heating: could not resolve timezone (%s); keeping %s", exc, self._tz, exc_info=True
            )

    def _log_invalid(self, key: int | str, message: str) -> None:
        if self._invalid_logged.get(key) != message:
            self._invalid_logged[key] = message
            log.error("%s", message)

    async def tick(self, now: float | None = None) -> None:
        """One control pass. Raises nothing the caller must handle — a failure here
        is logged and the boiler simply keeps its last state (the safe default: a
        thermostat contact that stops changing is a house that keeps its heat).

        `now` exists so a test can put the house at half five in the morning; the
        service never passes it."""
        state = await self._read_state()
        now = time.time() if now is None else now
        local = datetime.fromtimestamp(now, self._tz)
        helper = self._settings.away_helper
        away = helper != "" and house_away(
            state.readings(helper, ("boolean",)), now, self._settings
        )
        outdoor = self._outdoor(state)
        summer = outdoor is not None and outdoor > self._settings.summer_cutoff
        frost = frost_for(self._settings, outdoor)

        for room in self._rooms:
            self._resolve(
                room, state, local, away=away, summer=summer, frost=frost, outdoor=outdoor, now=now
            )
        for room in self._rooms:
            await self._drive_valves(room, state)
            self._seen_open.update(
                v
                for v in room.valves
                if isinstance(p := state.value(v, "open_close"), int | float) and p > 0
            )

        is_on = (
            state.value(self._settings.boiler, "on_off") is True if self._settings.boiler else False
        )
        want = boiler_demand(
            sum(1 for r in self._rooms if r.demand and r.cfg.can_call_boiler),
            is_on,
            self._settings,
        )
        await self._drive_boiler(want, state, now)
        # "Heating" is a claim about hot water reaching the radiator, so it is read off
        # the relay, not off the call — the next tick catches up with a start.
        for room in self._rooms:
            if room.status == ST_HEATING and not is_on:
                room.status = ST_WAITING
        await self._publish(state)

    # --- decisions -------------------------------------------------------------

    def _outdoor(self, state: _State) -> float | None:
        """The weather, or None when no sensor is configured or it has gone quiet.
        Every use of it treats None as "carry on heating": a missing summer cutoff
        makes the house too warm in June, a false one leaves it cold in January."""
        if not self._settings.outdoor:
            return None
        # Freshness matters here as much as for a room: a sensor wedged at 20 °C in
        # October would make every tick think it's summer and park the whole house
        # at frost all winter, with the status giving no hint the input is dead. A
        # stale reading is treated as no reading — which falls back to "carry on
        # heating", the safe winter default.
        val = state.value(
            self._settings.outdoor, "temperature", max_age=self._settings.stale_after_s
        )
        return float(val) if isinstance(val, int | float) else None

    def _track(self, room: Room, now: float) -> None:
        """Keep each room's recent temperature trace, trimmed to the measuring window.
        Sampled at the tick, so the trace is as dense as the control loop itself."""
        if room.temperature is None:
            return
        trace = self._trace.setdefault(room.area_id, [])
        trace.append((now, room.temperature))
        cutoff = now - self._settings.window_minutes * 60
        self._trace[room.area_id] = [s for s in trace if s[0] >= cutoff]

    def _resolve(
        self,
        room: Room,
        state: _State,
        local: datetime,
        *,
        away: bool,
        summer: bool,
        frost: float,
        outdoor: float | None,
        now: float,
    ) -> None:
        """Resolve one room, then carry its demand latch forward. The latch read/write
        is wrapped here (not inside `_decide`) so it survives every early-return branch
        AND the per-tick reload() that rebuilds the Room."""
        self._decide(
            room, state, local, away=away, summer=summer, frost=frost, outdoor=outdoor, now=now
        )
        self._demand[room.area_id] = room.demand

    def _decide(
        self,
        room: Room,
        state: _State,
        local: datetime,
        *,
        away: bool,
        summer: bool,
        frost: float,
        outdoor: float | None,
        now: float,
    ) -> None:
        cfg = room.cfg
        was_demanding = self._demand.get(room.area_id)
        if was_demanding is None:
            was_demanding = state.value(f"heating:room:{room.area_id}", "binary") is True
        room.temperature = self._room_temperature(room, state)
        self._track(room, now)  # the trace our own window detection reads, kept current
        vacant = self._vacant(room, state, now)
        room.target, room.profile = target_for(
            cfg,
            self._settings,
            local.weekday(),
            local.hour * 60 + local.minute,
            away=away,
            vacant=vacant,
            now=now,
        )
        if not self._settings.enabled:
            # Master off: hands off. The resolved target is still published (it is
            # what the room WOULD run at), but nothing is written anywhere.
            room.status, room.demand = ST_OFF, False
            return
        if not cfg.enabled:
            # A room switched off still gets the frost setpoint — an unheated room
            # with water in the radiator is a burst pipe waiting for January.
            room.status, room.demand = ST_OFF, False
            room.target = frost
            return
        if cfg.window_pause and self._window_open(room, state, now):
            room.status, room.demand = ST_WINDOW, False
            room.target = frost
            return
        if summer:
            # Out of season the valves are parked at frost too, so a TRV isn't left
            # holding a summer setpoint it will chase (and flatten its battery on).
            room.status, room.demand = ST_SUMMER, False
            room.target = frost
            return
        if room.profile == OFF:
            # The schedule (or the house mode) says heating stands down now. Unlike
            # the master switch this still WRITES — the freeze guard is the point.
            room.status, room.demand = ST_OFF, False
            return
        if room.temperature is None:
            # No reading at all vs a reading that stopped coming: different faults,
            # different fixes, so they get different statuses.
            room.status = ST_STALE if self._has_stale_source(room, state) else ST_NO_SENSOR
            room.demand = False
            return
        early = self._preheat(room, local, outdoor, now, away=away, vacant=vacant)
        if early is not None and early > room.target:
            room.target = early
            room.demand = demands_heat(was_demanding, room.temperature, room.target, self._settings)
            room.status = ST_PREHEAT if room.demand else ST_IDLE
            return
        room.demand = demands_heat(was_demanding, room.temperature, room.target, self._settings)
        room.status = (
            ST_HEATING if room.demand else ST_VACANT if room.profile == VACANT else ST_IDLE
        )

    def _vacant(self, room: Room, state: _State, now: float) -> bool:
        """Nobody in the room for the configured hold, by every presence sensor in
        it. A sensor that never reported counts as one that cannot vouch for the room."""
        readings: list[tuple[object, float]] = []
        for eid in room.presence:
            readings.extend(state.readings(eid, PRESENCE_CAPS) or [(None, 0.0)])
        return room_vacant(readings, now, self._settings)

    def _preheat(
        self,
        room: Room,
        local: datetime,
        outdoor: float | None,
        now: float,
        *,
        away: bool,
        vacant: bool,
    ) -> float | None:
        """The setpoint of the NEXT scheduled step, if the room has to start climbing
        now to reach it on time. A schedule that says 21 at 06:30 means the room is
        warm at half six, not that the boiler lights then — which is the whole
        difference between a schedule and a promise.

        Only for a house running its schedule: a pinned mode, an empty house or a
        manual override are all statements about NOW, and starting early would
        override the person who just made them."""
        settings = self._settings
        if away or not settings.preheat or settings.mode != "auto" or room.temperature is None:
            # An away house is heated to its away setpoint on purpose — don't climb
            # toward comfort for a room no one is in.
            return None
        if room.cfg.override_target is not None and (room.cfg.override_until or 0) > now:
            return None
        step = next_step(
            room.cfg.schedule or settings.schedule, local.weekday(), local.hour * 60 + local.minute
        )
        if step is None or step[0] == OFF:
            return None
        upcoming, _ = profile_setpoint(room.cfg, settings, step[0], vacant=vacant)
        if upcoming <= room.temperature:
            return None
        return (
            upcoming
            if step[1] <= preheat_minutes(room.temperature, upcoming, outdoor, settings)
            else None
        )

    def _room_temperature(self, room: Room, state: _State) -> float | None:
        """The room's temperature: the mean of its thermometers — the ones assigned to
        it, exactly the set its floor-plan label averages. A room with no thermometer
        of its own falls back to its valves' internal readings, which are biased by the
        radiator but better than nothing. Stale readings are not used at all; heating
        on a number from two days ago is worse than not heating."""
        own = self._mean_temperature(room.sensors, state)
        return own if own is not None else self._mean_temperature(room.valves, state)

    def _mean_temperature(self, sources: list[str], state: _State) -> float | None:
        vals = [
            state.value(s, "temperature", max_age=self._settings.stale_after_s) for s in sources
        ]
        nums = [float(v) for v in vals if isinstance(v, int | float)]
        return sum(nums) / len(nums) if nums else None

    def _has_stale_source(self, room: Room, state: _State) -> bool:
        """True when the room HAS a temperature source that has simply gone quiet
        (as opposed to never having had one at all)."""
        return any(
            state.value(s, "temperature") is not None or state.unreachable(s)
            for s in room.sensors + room.valves
        )

    def _window_open(self, room: Room, state: _State, now: float) -> bool:
        """Open on any of three witnesses, best first: a contact sensor in the room,
        our own reading of its temperature trace, or the valve's built-in flag.

        A contact knows an open window that isn't cold yet. Our own detection watches
        the room's real thermometer, which is better placed than the one inside a TRV
        pressed against a radiator — which is why we do it ourselves rather than take
        the valve's word for it."""
        if any(state.value(c, "contact") is True for c in room.contacts):
            return True
        if self._settings.window_detect and room.sensors:
            since = self._window_since.get(room.area_id)
            is_open = detect_window(self._trace.get(room.area_id, []), since, now, self._settings)
            if is_open and since is None:
                self._window_since[room.area_id] = now
                log.info("heating: %s — window detected (temperature falling)", room.name)
            elif not is_open and since is not None:
                self._window_since.pop(room.area_id, None)
                # Start the trace over. The samples that triggered THIS pause are
                # still in it — the room's pre-drop high is the newest thing above
                # a still-cold reading — so leaving them means the very next tick
                # sees that same drop again and opens a fresh pause. That defeats
                # the max_pause cap entirely: a room losing heat faster than it
                # recovers (a cold snap, exactly what the cap exists for) would
                # never actually be heated. Only a drop measured wholly AFTER this
                # pause is a new window.
                self._trace.pop(room.area_id, None)
                log.info("heating: %s — window pause ended", room.name)
            return is_open
        return any(state.value(f"{v}:window_open", "binary") is True for v in room.valves)

    # --- actuation -------------------------------------------------------------

    async def _drive_valves(self, room: Room, state: _State) -> None:
        if room.target is None:
            return
        target = round(room.target / STEP) * STEP
        if not self._settings.enabled:
            # Hands off — but a head left open or shut by a controller that stopped
            # deciding is a radiator nobody regulates, so it gets the room's target.
            for valve in room.valves:
                if state.value(valve, "target_temperature") in self._drive_setpoints(valve, state):
                    await self._converge(
                        room,
                        valve,
                        "target_temperature",
                        "set_temperature",
                        self._clamp(valve, target, state),
                        state,
                    )
            return
        # The room's own thermometer decides and the valve only opens and shuts: the
        # valve's thermometer sits on the radiator and reads degrees off the room.
        # Without a thermometer of the room's own, or parked at frost, the valve
        # regulates by itself on the room's target.
        drive = (
            room.status in REGULATING and self._mean_temperature(room.sensors, state) is not None
        )
        for valve in room.valves:
            want = (OPEN_SETPOINT if room.demand else SHUT_SETPOINT) if drive else target
            await self._converge(
                room,
                valve,
                "target_temperature",
                "set_temperature",
                self._clamp(valve, want, state),
                state,
            )
            await self._hold_manual(valve, state, room)
            await self._hold_valve_limits(valve, state, room)
            await self._feed_temperature(valve, state, room)
            await self._sync_window_detection(valve, state, room)
            self._check_fault(valve, state, room)

    async def _converge(
        self, room: Room, entity_id: str, capability: str, command: str, want: object, state: _State
    ) -> None:
        """Bring one valve setting to `want` and see that it took: written on a change,
        sent again every RESEND_S while unechoed, and once VERIFY_S has passed reported
        as a faulty valve (once) and retried at that slower pace from then on, or as
        soon as the valve is heard from again."""
        reported = state.value(entity_id, capability)
        written, since = self._written.get(entity_id, (None, 0.0))
        now = time.monotonic()
        if _echoes(reported, want):
            self._valve_errors.discard(entity_id)
            return
        if entity_id in self._valve_errors:
            room.status = ST_VALVE_ERROR
        if written == want and now - since < VERIFY_S:
            if now - self._sent.get(entity_id, 0.0) >= self._resend_after(
                entity_id, capability, state, now
            ):
                await self._send(room, entity_id, capability, command, want)
            return
        if written == want:
            room.status = ST_VALVE_ERROR
            if entity_id not in self._valve_errors:
                self._valve_errors.add(entity_id)
                log.error(
                    "heating: %s did not take %s (reports %r) — check battery/pairing",
                    entity_id,
                    want,
                    reported,
                )
        else:
            log.info("heating: %s → %s (%s, %s)", entity_id, want, room.name, room.profile)
        self._written[entity_id] = (want, now)
        await self._send(room, entity_id, capability, command, want)

    def _resend_after(self, entity_id: str, capability: str, state: _State, now: float) -> float:
        """A faulty valve is retried slowly while it stays silent. One that has reported
        since our last write is awake, or freshly paired and on its factory settings."""
        if entity_id not in self._valve_errors:
            return RESEND_S
        heard = state.age(entity_id, capability) < now - self._sent.get(entity_id, 0.0)
        return RESEND_S if heard else VERIFY_S

    async def _send(
        self, room: Room, entity_id: str, capability: str, command: str, want: object
    ) -> None:
        self._sent[entity_id] = time.monotonic()
        await self._command(
            entity_id,
            capability,
            command,
            {"value": want} if command.startswith("set_") else {},
            room,
        )

    def _drive_setpoints(self, valve: str, state: _State) -> tuple[float, float]:
        return self._clamp(valve, OPEN_SETPOINT, state), self._clamp(valve, SHUT_SETPOINT, state)

    def _clamp(self, valve: str, target: float, state: _State) -> float:
        """Respect the valve's own limits — writing 21 °C to a TRV capped at 20
        would leave us waiting forever for an echo that can never come."""
        lo = state.value(f"{valve}:min_temperature", "number")
        hi = state.value(f"{valve}:max_temperature", "number")
        if isinstance(lo, int | float):
            target = max(target, float(lo))
        if isinstance(hi, int | float):
            target = min(target, float(hi))
        return target

    async def _hold_manual(self, valve: str, state: _State, room: Room) -> None:
        """A TRV carries its own weekly programme. Left in a scheduled preset it will
        overwrite our setpoint at its next internal step — two controllers, one valve,
        and the house drifts. Manual is what makes DIDA the only writer. A head without
        presets runs its programme as system mode `auto`, and `heat` is its manual."""
        if not self._settings.force_manual:
            return
        preset = state.value(f"{valve}:preset", "enum")
        if isinstance(preset, str) and preset:
            if preset != "manual":
                options = state.value(f"{valve}:preset", "enum_options")
                if isinstance(options, str) and "manual" not in options:
                    return
                log.info("heating: %s preset %r → manual", valve, preset)
                await self._command(
                    f"{valve}:preset", "enum", "set_option", {"value": "manual"}, room
                )
            return
        mode = f"{valve}:system_mode"
        if isinstance(state.value(mode, "enum"), str) and "heat" in (
            _options(state, mode, "enum") or ()
        ):
            await self._converge(room, mode, "enum", "set_option", "heat", state)

    async def _hold_valve_limits(self, valve: str, state: _State, room: Room) -> None:
        """A head that opens its valve only part-way while heating, or modulates it by
        a PID of its own, is a second controller between our "open" and the radiator.
        Held fully open, PID off — the PID ignores the opening limit altogether."""
        position = f"{valve}:heating_valve_position"
        if _options(state, position, "number") is not None:
            await self._converge(
                room, position, "number", "set_value", HEATING_VALVE_POSITION, state
            )
        smart = f"{valve}:smart_temperature_control"
        if isinstance(state.value(smart, "boolean"), bool):
            await self._converge(room, smart, "boolean", "turn_off", False, state)

    async def _feed_temperature(self, valve: str, state: _State, room: Room) -> None:
        """A head that takes an external reading is given the room's: its own
        thermometer sits on the radiator, so an open valve would throttle itself long
        before the room is warm, and a head regulating by itself (parked at frost,
        or with DIDA gone) would do so on the radiator. Without a fresh room reading
        it is switched back to its own."""
        select, feed = f"{valve}:temperature_sensor_select", f"{valve}:external_temperature_input"
        limits = _options(state, feed, "number")
        if not isinstance(limits, dict):
            return
        offered = _options(state, select, "enum")
        if offered is None:
            return
        temperature = self._mean_temperature(room.sensors, state)
        if temperature is not None:
            want = round(
                min(
                    max(temperature, limits.get("min", temperature)), limits.get("max", temperature)
                ),
                1,
            )
            await self._feed(room, feed, want, state)
        source = "remote_temperature" if temperature is not None else "local_temperature"
        if source not in offered:
            room.status = ST_VALVE_ERROR
            if select not in self._valve_errors:
                self._valve_errors.add(select)
                log.error("heating: %s offers no %r — unknown sensor vocabulary", select, source)
            return
        await self._converge(room, select, "enum", "set_option", source, state)

    async def _feed(self, room: Room, feed: str, want: float, state: _State) -> None:
        """`_converge` for a target that moves with the room: a head that stops taking
        the reading never echoes one, so every write would count as the room having
        moved. Unechoed since the first write it missed, it is resent every RESEND_S,
        and after VERIFY_S reported once as a faulty valve and retried as `_converge` does."""
        fed = state.value(feed, "number")
        now = time.monotonic()
        since_sent = now - self._sent.get(feed, 0.0)
        if isinstance(fed, int | float) and round(abs(float(fed) - want), 1) < FEED_DELTA:
            self._written.pop(feed, None)
            self._valve_errors.discard(feed)
            if since_sent >= FEED_S:
                await self._send(room, feed, "number", "set_value", want)
            return
        missed = feed in self._written
        if missed and now - self._written[feed][1] >= VERIFY_S and feed not in self._valve_errors:
            self._valve_errors.add(feed)
            log.error(
                "heating: %s did not take %s (reports %r) — check battery/pairing", feed, want, fed
            )
        if feed in self._valve_errors:
            room.status = ST_VALVE_ERROR
        if since_sent >= self._resend_after(feed, "number", state, now):
            if not missed:
                self._written[feed] = (want, now)
            await self._send(room, feed, "number", "set_value", want)

    def _check_fault(self, valve: str, state: _State, room: Room) -> None:
        fault = state.value(f"{valve}:fault_status", "text")
        if not isinstance(fault, str) or fault in ("", "none"):
            self._faults.pop(valve, None)
            return
        room.status = ST_VALVE_ERROR
        if self._faults.get(valve) != fault:
            self._faults[valve] = fault
            log.error("heating: %s reports a fault: %s", valve, fault)

    async def _sync_window_detection(self, valve: str, state: _State, room: Room) -> None:
        """A TRV's own window detection is what makes the room's window-pause mean
        anything when the room has no contact sensor — and it ships switched OFF, so
        the setting would otherwise be a switch wired to nothing. Held in step with
        the room's choice, in both directions."""
        # Only when nothing better is watching: with a contact sensor, or with our own
        # detection running off a real room thermometer, the valve deciding for itself
        # is a second controller closing the radiator behind our back.
        own_detection = self._settings.window_detect and bool(room.sensors)
        want = room.cfg.window_pause and not room.contacts and not own_detection
        for field in WINDOW_DETECTION:
            current = state.value(f"{valve}:{field}", "boolean")
            if isinstance(current, bool) and current is not want:
                log.info(
                    "heating: %s window detection → %s (%s)",
                    valve,
                    "on" if want else "off",
                    room.name,
                )
                await self._command(
                    f"{valve}:{field}", "boolean", "turn_on" if want else "turn_off", {}, room
                )

    async def _drive_boiler(self, want: bool, state: _State, now: float) -> None:
        settings = self._settings
        if not settings.boiler:
            return
        reported = state.value(settings.boiler, "on_off")
        if reported is None:
            # Neither a start nor a stop can be judged against a relay that is not
            # reporting, and the anti-cycling clock would restart on a guess.
            if not self._boiler_unknown_logged:
                self._boiler_unknown_logged = True
                log.error(
                    "heating: boiler %s state unknown — no boiler decision until it reports",
                    settings.boiler,
                )
            self._boiler_on = None
            return
        self._boiler_unknown_logged = False
        is_on = reported is True
        if self._boiler_on != is_on:
            # Transitions are tracked HERE, not from current_state.updated_at: that
            # column bumps on every report, so an unchanged re-announce would keep
            # resetting the anti-cycling clock and defeat it entirely. The first
            # observation after a restart is dated far enough back to be free to act
            # — a deploy should not hold the boiler hostage for ten minutes. Tracked
            # before the master gate too: a boiler idle for months must not owe a
            # minimum rest the moment the master switch goes on.
            back = max(settings.min_on_s, settings.min_off_s) if self._boiler_on is None else 0
            self._boiler_on = is_on
            self._boiler_since = now - back
        if not settings.enabled or not self._rooms:
            # Master off is "hands off" for the setpoints, but the boiler is the one
            # thing that must be actively driven off: returning early here leaves a
            # firing burner closed indefinitely while the UI shows every room off.
            # Command it off (and keep doing so until it reports off — a single
            # best-effort attempt that the boiler ignores would be silent), logging
            # the warning once.
            if is_on:
                if not self._master_off_logged:
                    self._master_off_logged = True
                    log.warning("heating: boiler running without enabled rooms — turning it off")
                await self._command(settings.boiler, "on_off", "turn_off", {}, None)
            else:
                self._master_off_logged = False
            return
        self._master_off_logged = False
        if want and is_on and settings.require_open_valve and self._all_valves_shut(state):
            # Every valve confirmed shut while the boiler runs = pumping against a
            # closed circuit. Only ever a reason to STOP: an unknown position, or one
            # from a head never seen open, counts as open, so this can never block a
            # legitimate start.
            log.warning("heating: every valve is shut — stopping the boiler despite demand")
            want = False
        decision = boiler_decision(want, is_on, now - self._boiler_since, settings)
        if decision is None:
            return
        log.info(
            "heating: boiler %s (%d room(s) calling)",
            "on" if decision else "off",
            sum(1 for r in self._rooms if r.demand),
        )
        await self._command(
            settings.boiler, "on_off", "turn_on" if decision else "turn_off", {}, None
        )

    def _all_valves_shut(self, state: _State) -> bool:
        valves = [v for room in self._rooms if room.cfg.enabled for v in room.valves]
        return bool(valves) and all(
            v in self._seen_open
            and isinstance(p := state.value(v, "open_close"), int | float)
            and p <= 0
            for v in valves
        )

    async def _command(
        self, entity_id: str, capability: str, command: str, args: dict[str, Any], room: Room | None
    ) -> None:
        source = f"heating:{room.name}" if room is not None else "heating"
        await self._bus.publish_command(
            await prepare_command(self._pool, entity_id, capability, command, args, source=source)
        )

    # --- publishing ------------------------------------------------------------

    async def _publish(self, state: _State) -> None:
        for room in self._rooms:
            eid = f"heating:room:{room.area_id}"
            await self._emit(eid, "text", room.status, room.name)
            await self._emit(eid, "binary", room.demand, room.name)
            if room.temperature is not None:
                await self._emit(eid, "temperature", round(room.temperature, 1), room.name)
            if room.target is not None:
                await self._emit(eid, "target_temperature", room.target, room.name)
        calling = sum(1 for r in self._rooms if r.demand)
        await self._emit("heating:system", "number", float(calling), "Heating")
        await self._emit(
            "heating:system",
            "text",
            "off" if not self._settings.enabled else self._settings.mode,
            "Heating",
        )
        boiler = state.value(self._settings.boiler, "on_off") if self._settings.boiler else None
        if boiler is not None:
            await self._emit("heating:system", "binary", boiler is True, "Heating")

    async def _emit(self, entity_id: str, capability: str, value: Value, name: str) -> None:
        """Publish a decision, deduped: unchanged values would otherwise re-enter the
        history firehose every tick and bury the transitions that matter."""
        key = (entity_id, capability)
        if self._published.get(key) == value:
            return
        self._published[key] = value
        await self._bus.publish_state(
            StateUpdate(
                entity_id=entity_id,
                capability=capability,
                value=value,
                adapter="heating",
                ts_ns=time.time_ns(),
                name=f"Heating {name}" if entity_id != "heating:system" else "Heating",
                device="heating",
            )
        )

    # --- state -----------------------------------------------------------------

    async def _read_state(self) -> _State:
        """Every value the config references, with its age. One query — the set is
        tens of rows, and reading it fresh (rather than from the engine's cache) is
        what makes freshness a first-class input."""
        ids: set[str] = set()
        for room in self._rooms:
            ids.add(f"heating:room:{room.area_id}")
            ids.update(room.sensors)
            ids.update(room.contacts)
            ids.update(room.presence)
            for valve in room.valves:
                ids.add(valve)
                ids.update(f"{valve}:{field}" for field in VALVE_FACETS)
        for eid in (self._settings.boiler, self._settings.outdoor, self._settings.away_helper):
            if eid:
                ids.add(eid)
        rows = await self._pool.fetch(
            "SELECT entity_id, capability, value, updated_at, changed_at FROM current_state"
            " WHERE entity_id = ANY($1)",
            list(ids),
        )
        return _State(rows, self._unreachable())


class _State:
    """A read-only snapshot with timestamps, keyed (entity_id, capability). An entity
    on an unreachable device reads as absent, however recent its last report."""

    __slots__ = ("_at", "_changed", "_down", "_val")

    def __init__(self, rows, unreachable: frozenset[str]) -> None:
        self._down = unreachable
        self._val: dict[tuple[str, str], object] = {}
        self._at: dict[tuple[str, str], float] = {}
        self._changed: dict[tuple[str, str], float] = {}
        for r in rows:
            key = (r["entity_id"], r["capability"])
            self._val[key] = r["value"]
            self._at[key] = r["updated_at"].timestamp()
            self._changed[key] = r["changed_at"].timestamp()

    def value(
        self, entity_id: str, capability: str = "", *, max_age: float | None = None
    ) -> object:
        """A value, or None when absent — or, with `max_age`, when it is too old to
        act on. A blank capability means "whatever single capability this entity has",
        which is how a helper (`boolean`) or a plain sensor is read without the caller
        having to know its capability name."""
        if entity_id in self._down:
            return None
        if not capability:
            hit = [(k, v) for k, v in self._val.items() if k[0] == entity_id]
            if len(hit) != 1:
                return None
            (key, val) = hit[0]
        else:
            key = (entity_id, capability)
            val = self._val.get(key)
            if val is None:
                return None
        if max_age is not None and time.time() - self._at.get(key, 0.0) > max_age:
            return None
        return val

    def age(self, entity_id: str, capability: str) -> float:
        """Seconds since it was last reported, changed or not; infinite when it is
        absent or its device unreachable."""
        at = None if entity_id in self._down else self._at.get((entity_id, capability))
        return float("inf") if at is None else time.time() - at

    def readings(self, entity_id: str, capabilities) -> list[tuple[object, float]]:
        """(value, when it last changed) for each of these capabilities the entity
        reports — the value None when its device is unreachable. Since a value last
        CHANGED, not last reported: a sensor repeating "nobody" has been empty since
        the first time it said so."""
        return [
            (None if entity_id in self._down else self._val[key], self._changed[key])
            for cap in capabilities
            if (key := (entity_id, cap)) in self._val
        ]

    def unreachable(self, entity_id: str) -> bool:
        return entity_id in self._down


def _echoes(reported: object, want: object) -> bool:
    if isinstance(want, float):
        return isinstance(reported, int | float) and abs(float(reported) - want) < STEP / 2
    return reported == want


def _options(state: _State, entity_id: str, capability: str) -> dict[str, Any] | list[Any] | None:
    """A facet's published limits — the `number_options` dict or `enum_options` list —
    or None when the device does not expose that facet at all."""
    raw = state.value(entity_id, f"{capability}_options")
    try:
        found = json.loads(raw) if isinstance(raw, str) else None
    except ValueError:
        return None
    return cast("dict[str, Any] | list[Any] | None", found)


def _json(raw: str) -> object:
    return json.loads(raw)
