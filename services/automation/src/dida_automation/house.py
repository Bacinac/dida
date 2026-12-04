"""The Home screen of the Harmony Elite: a press of a Home item does its action here.

The hub reports a press as the remote entity's button event `house:<key>` (the
harmony adapter only publishes it, it commands nothing outside its namespace);
`harmony_house` says which entity gets which on_off command for that key. A
release (`house:<key>:release`) and a held key's repeats do nothing, and neither
does a press replayed from the stream after it went stale.
"""

from __future__ import annotations

import logging
import re

import asyncpg
from dida_core import CapabilityError, Command, StateUpdate, prepare_command

log = logging.getLogger("dida.automation.house")

_REMOTE = re.compile(r"^harmony:hub_remote([1-6])$")
_PRESS = re.compile(r"^house:([A-Za-z0-9_-]{1,8})$")


class HouseButtons:
    def __init__(self, bus, pool: asyncpg.Pool, note_command) -> None:
        self._bus = bus
        self._pool = pool
        self._note_command = note_command
        self._items: dict[tuple[int, str], tuple[str, str]] = {}

    async def refresh(self) -> None:
        rows = await self._pool.fetch("SELECT slot, item, entity_id, command FROM harmony_house")
        self._items = {(r["slot"], r["item"]): (r["entity_id"], r["command"]) for r in rows}

    def press(self, update: StateUpdate) -> tuple[int, str] | None:
        """The slot and key of a Home press, None for any other event."""
        if update.capability != "button" or not isinstance(update.value, str):
            return None
        remote, press = _REMOTE.match(update.entity_id), _PRESS.match(update.value)
        return (int(remote.group(1)), press.group(1)) if remote and press else None

    async def on_press(self, slot: int, key: str, fresh: bool) -> None:
        target = self._items.get((slot, key))
        if target is None:
            log.warning("Home item %s on remote %d has no action in DIDA", key, slot)
            return
        if not fresh:
            log.info("Home item %s on remote %d: a stale press, not done", key, slot)
            return
        entity_id, command = target
        source = f"harmony-home:{slot}:{key}"
        try:
            cmd: Command = await prepare_command(self._pool, entity_id, "on_off", command, source=source)
        except CapabilityError as exc:
            log.warning("Home item %s on remote %d: %s %s refused: %s", key, slot, command, entity_id, exc)
            return
        self._note_command(cmd, by_hand=True)
        await self._bus.publish_command(cmd)
        log.info("Home item %s on remote %d: %s %s", key, slot, command, entity_id)
