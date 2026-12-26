"""Harmony Hub custom-button webhook — the Elite's on-screen / custom buttons
reach DIDA over HTTP.

The Elite remote sends every key press as RF to the hub; the hub runs the mapped
command and is the thing that blasts the IR — the remote itself never does. A
hard key (volume / d-pad / transport) also surfaces on the hub's `/ws` stream,
which the harmony adapter ingests as a `button` event. An on-screen ("soft")
button, though, runs its command WITHOUT a `/ws` event (hub firmware: a
device-command tap, by design), so a custom action — Big Screen, the gate —
can't be observed passively.

The hub's own HTTP-transport device (HarmonyNG §3.9) closes the gap: a "device"
whose commands are HTTP calls. Map any Elite button to such a command and the
press fires one authenticated POST here instead of (or besides) IR. This endpoint
turns that POST into a momentary `button` event on the bus — one entity per
custom button, grouped under the hub device — and an automation decides what the
press actually does. DIDA never trusts the hub beyond "a known button fired": the
action lives in the automation, on our side, exactly as for a remote key.

Auth is one shared token (`harmony_hook_token`, seeded from
`DIDA_HARMONY_HOOK_TOKEN` or generated on first boot), sent as `X-Harmony-Token`.
The hub is a single caller on the trusted IoT VLAN; the token is machine-to-
machine, baked into the hub device's headers when the device is provisioned. The
endpoint is token-scoped — it cannot log into the UI — and bad attempts are
rate-limited per IP.
"""

from __future__ import annotations

import logging
import os
import secrets
import time
from typing import Any

from dida_core import EntityInfo, StateUpdate, ensure_app_setting, slug
from fastapi import APIRouter, Request
from home_core.rate_limit import TokenBucketLimiter, client_ip
from pydantic import BaseModel, Field

from dida_api.common import get_setting
from dida_api.errors import Refusal
from dida_api.rate_limit import TRUSTED_PROXIES

log = logging.getLogger("dida.api.harmony")

NAMESPACE = "harmony"
HUB_ENTITY = f"{NAMESPACE}:hub"

router = APIRouter(tags=["harmony"])

# A misconfigured or replaying hub must not flood the bus; generous for a remote
# a person presses by hand. Bad-token attempts drain the same bucket per IP.
_LIMITER = TokenBucketLimiter(capacity=10, refill_per_s=10 / 60.0)

# Custom-button entities already announced this process life (lazy, like the
# adapter's remote-slot buttons). Cleared on restart; a re-announce is idempotent.
_announced: set[str] = set()


async def ensure_hook_token(pool) -> None:
    """Seed the Harmony webhook token on first boot — from DIDA_HARMONY_HOOK_TOKEN
    if set, otherwise generated. Idempotent: it never rotates a live token (that
    would silently break the hub device until its headers are re-provisioned)."""
    await ensure_app_setting(
        pool,
        "harmony_hook_token",
        os.environ.get("DIDA_HARMONY_HOOK_TOKEN") or secrets.token_urlsafe(24),
    )


async def _hub_name(pool) -> str:
    """The hub device's registered card name (the user's label, else the
    adapter-detected name), so a custom button groups under it with the same
    header. Falls back before the adapter's first announce (cold start)."""
    name = await pool.fetchval(
        "SELECT coalesce(label, name) FROM devices WHERE device_key = $1", HUB_ENTITY
    )
    return str(name or "Harmony Hub")


class ButtonPress(BaseModel):
    button: str = Field(..., min_length=1, max_length=48)
    action: str = Field("press", min_length=1, max_length=16)


@router.post("/harmony/button")
async def harmony_button(body: ButtonPress, request: Request) -> dict[str, Any]:
    """A custom Elite button fired its HTTP-transport command. Publish it as a
    momentary `button` event; an automation binds the entity to the real action."""
    state = request.app.state
    ip = client_ip(request, TRUSTED_PROXIES)
    token = await get_setting(state.pool, "harmony_hook_token")
    sent = request.headers.get("x-harmony-token") or ""
    if not token or not secrets.compare_digest(sent, token):
        if not _LIMITER.take(ip):
            raise Refusal(429, "rate.limited", headers={"Retry-After": "15"})
        log.warning("harmony: bad hook token from %s", ip)
        raise Refusal(401, "auth.required")

    hub = await _hub_name(state.pool)
    eid = f"{HUB_ENTITY}_{slug(body.button)}"
    name = f"{hub} — {body.button}"
    if eid not in _announced:
        _announced.add(eid)
        await state.bus.publish_entity(
            EntityInfo(
                entity_id=eid,
                adapter=NAMESPACE,
                name=name,
                device_type="button",
                device=HUB_ENTITY,
                device_name=hub,
                capabilities=["button"],
            )
        )
    value = body.button if body.action == "press" else f"{body.button}:{body.action}"
    await state.bus.publish_state(
        StateUpdate(
            entity_id=eid,
            capability="button",
            value=value,
            adapter=NAMESPACE,
            ts_ns=time.time_ns(),
            name=name,
            device=HUB_ENTITY,
            device_name=hub,
        )
    )
    await state.bus.flush()
    log.info("harmony: custom button %r (%s) -> %s [%s]", body.button, body.action, eid, ip)
    return {"ok": True, "entity_id": eid}
