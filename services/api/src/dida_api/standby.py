"""Standby, as the api keeps it: the one reader of the mark (dida_core.standby).

While the house runs from its copy the api does three things. It tells every
adapter the mode — on request through the broker, and on `dida.standby` every
few seconds, so one that started before the mark was written starts again. It
holds every command until the copy's own Zigbee and Matter have reported: until
then the machine it replaces may still be running behind a cut network. And it
tells the household once.

Which adapters lost their backend with the other machine is the installation's
own fact (`standby_offline`): theirs stand aside instead of dialling a host that
is not there.
"""

from __future__ import annotations

import asyncio
import json
import logging

from dida_core import app_setting, prepare_command, set_app_setting, standby
from dida_core.identity import ADAPTERS
from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field

from dida_api.auth import AuthUser, current_user, require_admin

log = logging.getLogger("dida.api.standby")

router = APIRouter(prefix="/standby", tags=["standby"])

OFFLINE_KEY = "standby_offline"
POLL_S = 5.0
#: What must report before a command leaves, by the runner profile that carries it.
REPORTERS = ("zigbee", "matter")

NOTICE = "The house is running from the standby machine"
NOTICE_WITHOUT = "The house is running from the standby machine. Unavailable: {names}"


async def offline(pool) -> list[str]:
    """The adapters whose backend stays on the machine this copy replaces."""
    raw = await app_setting(pool, OFFLINE_KEY)
    return sorted(str(a) for a in json.loads(raw)) if raw else []


async def absent(pool) -> list[str]:
    """The adapters standing aside right now: none outside standby."""
    return await offline(pool) if standby.active() else []


async def told(pool, adapter: str) -> dict:
    """What an adapter is told when it asks (broker op `standby`)."""
    active = standby.active()
    return {"active": active, "settled": active and standby.settled(),
            "offline": active and adapter in await offline(pool)}


async def _zigbee_reported(app) -> bool:
    """zigbee2mqtt answers a health check only while it runs, and it runs only once
    its coordinator has answered. A retained `bridge/state` proves nothing here: the
    broker's store came over with the disk and still says what was true before."""
    try:
        resp = await app.state.bus.nc.request("dida.mqtt.ctl", b'{"action": "health"}', timeout=8)
        return json.loads(resp.data).get("healthy") is True
    except Exception:
        log.debug("standby: zigbee has not reported", exc_info=True)
        return False


async def _matter_reported(app) -> bool:
    from dida_api.adapters import _adapter_status

    return ((await _adapter_status(app, "matter-bridge")) or {}).get("state") == "ok"


_PROBES = {"zigbee": _zigbee_reported, "matter": _matter_reported}


async def _awaited(app) -> list[str]:
    """The reporters this installation runs. A profile the runner does not name
    counts as running: a silent runner must not open the gate."""
    from dida_api.system import _enabled_by

    enabled = await _enabled_by(app)
    return [r for r in REPORTERS if enabled.get(r, True)]


async def _settle(app) -> bool:
    missing = [r for r in await _awaited(app) if not await _PROBES[r](app)]
    if missing:
        log.info("standby: commands held — waiting for %s", ", ".join(missing))
        return False
    standby.mark_settled()
    log.warning("standby: Zigbee and Matter have reported — commands pass")
    return True


async def _notify(app) -> None:
    """One sentence to the people alerts go to, each in their language."""
    from dida_api.alerts import Msg, alert_recipients, say, target_locales

    pool = app.state.pool
    names = await offline(pool)
    msg = Msg(NOTICE_WITHOUT, {"names": ", ".join(names)}) if names else Msg(NOTICE)
    locales = await target_locales(pool)
    for target in await alert_recipients(pool):
        [text] = await say(pool, locales.get(target, "en"), msg)
        await app.state.bus.publish_command(await prepare_command(
            pool, target, "notify", "notify", {"title": "DIDA", "message": text},
            source="system:standby"))


async def tick(app) -> None:
    if not standby.active():
        return
    settled = standby.settled() or await _settle(app)
    await app.state.bus.publish_raw(
        standby.STATE_SUBJECT, json.dumps({"active": True, "settled": settled}).encode())
    # After settling: the notify adapter holds its commands like every other.
    if settled and not standby.notified():
        await _notify(app)
        standby.mark_notified()
        log.warning("standby: the household was told the house runs from standby")


async def loop(app) -> None:
    if standby.active():
        log.warning("standby: this installation runs from its copy — %s stand aside",
                    ", ".join(await offline(app.state.pool)) or "no adapters")
    while True:
        try:
            await tick(app)
        except Exception:
            log.exception("standby tick failed")
        await asyncio.sleep(POLL_S)


class StandbyOut(BaseModel):
    active: bool
    settled: bool
    offline: list[str]
    adapters: list[str]


class StandbyIn(BaseModel):
    offline: list[str] = Field(max_length=100)


@router.get("")
async def get_standby(request: Request, _user: AuthUser = Depends(current_user)) -> StandbyOut:
    active = standby.active()
    return StandbyOut(active=active, settled=active and standby.settled(),
                      offline=await offline(request.app.state.pool),
                      adapters=sorted(ADAPTERS))


@router.put("", status_code=204)
async def put_standby(body: StandbyIn, request: Request,
                      _admin: AuthUser = Depends(require_admin)) -> None:
    unknown = sorted(set(body.offline) - ADAPTERS)
    if unknown:
        raise HTTPException(400, f"unknown adapter: {', '.join(unknown)}")
    await set_app_setting(request.app.state.pool, OFFLINE_KEY,
                          json.dumps(sorted(set(body.offline))))
