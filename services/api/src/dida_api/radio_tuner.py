"""Radio tuner — a synthetic controller so automations (a remote's prev/next,
a schedule, …) can cycle the stations on a player.

The stations are OPUS's: the api asks the player for them (cached a minute) and
this only resolves the neighbouring one and pushes a `play_media` command, exactly
like the media page does. On the emergency install the player and its DAC stayed
on the machine that fell, so the tuner plays the kept list on the house's HEOS
player instead. Entity `radio:tuner` has no adapter — the API handles
its commands directly. Target player and current station persist in
`app_settings`, so a restart (and the next prev/next) resume from where the
listener left off.

The same list is answered on the bus (`dida.radio.stations`) for the adapters
that need to know whether a box is playing one of them; they hold no table.
"""

from __future__ import annotations

import json
import logging

from dida_core import CapabilityError, Command, app_setting, prepare_command, set_app_setting
from dida_core.media import STATIONS_SUBJECT

from dida_api import emergency, opus

log = logging.getLogger("dida.api.radio_tuner")

TUNER = "radio:tuner"


async def resolve_target(pool) -> str | None:
    if emergency.holding():
        return await _heos_player(pool)
    return (await app_setting(pool, "radio_player")) or None


async def _heos_player(pool) -> str | None:
    """The house's one HEOS player. With none, or several, there is no saying which
    amplifier was meant, and the tuner refuses instead of picking."""
    players = [
        r["entity_id"]
        for r in await pool.fetch(
            "SELECT entity_id FROM entities WHERE adapter = 'heos' "
            "AND capabilities @> '[\"media_transport\"]'::jsonb ORDER BY entity_id"
        )
    ]
    if len(players) != 1:
        log.error(
            "radio_tuner: the emergency install needs exactly one HEOS player, found %d",
            len(players),
        )
        return None
    return str(players[0])


async def _set_current(pool, station_id: int) -> None:
    await set_app_setting(pool, "radio_current_id", str(station_id))


def _pick_index(stations, command: str, cur_id, station_sel) -> int | None:
    """Which station index to play, or None to do nothing (pause/stop/unknown command).

    An explicit `station_sel` (station name, case-insensitive, or its id) PINS that
    station — so a scene/automation plays a specific one, not just whatever's current
    (falls back to current-or-first if the name/id matches nothing). Otherwise
    next/previous cycle from the current, and play/(re)play stays on current-or-first.
    Assumes a non-empty `stations` list (the caller returns early when there are none)."""
    n = len(stations)
    idx = next((i for i, s in enumerate(stations) if s["id"] == cur_id), -1)
    if station_sel is not None:
        key = str(station_sel).strip().lower()
        return next(
            (
                i
                for i, s in enumerate(stations)
                if str(s["name"]).lower() == key or str(s["id"]) == key
            ),
            max(idx, 0),
        )
    if command == "next":
        return 0 if idx < 0 else (idx + 1) % n
    if command == "previous":
        return n - 1 if idx < 0 else (idx - 1) % n
    if command in ("play", "play_media", "play_index"):
        return max(idx, 0)  # (re)play the current station, or the first
    return None


async def relay_command(pool, bus, cmd: Command, target: str) -> None:
    stations = await opus.stations(pool)
    if not stations:
        raise CapabilityError("OPUS lists no radio stations")
    cur = await app_setting(pool, "radio_current_id")
    try:
        cur_id = int(cur) if cur is not None else None
    except ValueError:
        cur_id = None
    idx = _pick_index(stations, cmd.command, cur_id, cmd.args.get("station"))
    if idx is None:
        return
    st = stations[idx]
    await bus.publish_command(
        await prepare_command(
            pool,
            target,
            "media_transport",
            "play_media",
            {"uri": st["url"], "title": st["name"], "art": st.get("logo") or ""},
            source=cmd.source,
        )
    )
    await _set_current(pool, st["id"])
    log.info("radio_tuner: %s → %r on %s", cmd.command, st["name"], target)


async def start(app) -> None:
    """Subscribe to the bus: handle `radio:tuner` media_transport commands, and
    answer the station list to whoever asks."""
    bus = app.state.bus
    pool = app.state.pool

    async def on_command(cmd: Command) -> None:
        if cmd.entity_id != TUNER:
            return
        target = await resolve_target(pool)
        if target is None:
            log.error(
                "radio_tuner: %s from %s refused — no radio_player is configured",
                cmd.command,
                cmd.source,
            )
            return
        try:
            await relay_command(pool, bus, cmd, target)
        except (opus.OpusUnavailable, CapabilityError) as exc:
            log.error("radio_tuner: %s from %s refused — %s", cmd.command, cmd.source, exc)

    async def on_stations(msg) -> None:
        try:
            rows = await opus.stations(pool)
        except opus.OpusUnavailable as exc:
            log.warning("stations asked on the bus, none to give: %s", exc)
            rows = []
        await msg.respond(json.dumps(rows).encode())

    await bus.subscribe_commands(on_command, TUNER.split(":", 1)[0])
    await bus.nc.subscribe(STATIONS_SUBJECT, cb=on_stations)
    target = await resolve_target(pool)
    if target is None:
        log.warning("radio_tuner ready — no radio_player is configured, %s refuses to play", TUNER)
    else:
        log.info("radio_tuner ready — %s cycles the OPUS stations onto %s", TUNER, target)
