from __future__ import annotations

from typing import Any

from dida_core import prepare_command

from dida_api import clip, opus, radio_tuner
from dida_api.auth import AuthUser
from dida_api.errors import Refusal
from dida_api.permissions import require_control
from dida_api.visibility import can_view_entity


async def require_visible_control(pool, user: AuthUser, entity_id: str, capability: str) -> None:
    if not await can_view_entity(pool, user, entity_id):
        raise Refusal(404, "entity.not_found")
    await require_control(pool, user, entity_id, capability)


async def dispatch_command(
    pool,
    bus,
    user: AuthUser | None,
    entity_id: str,
    capability: str,
    command: str,
    args: dict[str, Any] | None,
    *,
    source: str,
) -> None:
    if user is not None:
        await require_visible_control(pool, user, entity_id, capability)
        if capability == "corner" and command == "show":
            await clip.require_viewable(pool, user, str((args or {}).get("source") or ""))
    target = None
    if entity_id == radio_tuner.TUNER:
        target = await radio_tuner.resolve_target(pool)
        if target is None:
            raise Refusal(409, "radio.no_player")
        if user is not None:
            await require_visible_control(pool, user, target, "media_transport")
    cmd = await prepare_command(pool, entity_id, capability, command, args, source=source)
    if target is not None:
        try:
            await radio_tuner.relay_command(pool, bus, cmd, target)
        except opus.OpusUnavailable as exc:
            raise Refusal(503, "opus.unavailable", detail=str(exc)) from exc
    else:
        await bus.publish_command(cmd)
