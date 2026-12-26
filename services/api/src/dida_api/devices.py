"""Device-level routes — list, label/room edit, uniform remove, and restore.
Extracted from app.py. A device is one physical thing grouping several entities;
remove blocks the key on the engine (so a still-polling adapter can't re-create
it), then deletes its state/entities/row. Restore lifts that block — the adapter
brings the device back on its own.
"""

from __future__ import annotations

from typing import Any

import msgspec
from dida_core.db import DELETE_DEVICE_ENTITIES
from dida_core.events import DeviceRestored
from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel

from dida_api.auth import AuthUser, current_user, require_admin
from dida_api.common import DEVICE_TYPES
from dida_api.errors import Refusal
from dida_api.visibility import hidden_for

router = APIRouter(tags=["devices"])


class DevicePatch(BaseModel):
    name: str | None = None  # friendly label (empty clears → auto name shows)
    area_id: int | None = None  # room for the whole device (null clears)
    device_type: str | None = None  # canonical DIDA type for the whole device (all its gangs)


@router.get("/devices")
async def devices_list(
    request: Request, user: AuthUser = Depends(current_user)
) -> list[dict[str, Any]]:
    """Physical-device metadata for the caller's visible entities."""
    pool = request.app.state.pool
    rows = await pool.fetch(
        "SELECT device_key, adapter, name, label, site FROM devices ORDER BY device_key"
    )
    if user.role == "admin":
        return [dict(r) for r in rows]
    hidden = await hidden_for(pool, user)
    keys = {
        r["device_key"]
        for r in await pool.fetch("SELECT entity_id, device_key FROM entities")
        if r["entity_id"] not in hidden
    }
    return [dict(r) for r in rows if r["device_key"] in keys]


@router.patch("/devices/{key}")
async def patch_device(
    key: str, body: DevicePatch, request: Request, _admin: AuthUser = Depends(require_admin)
) -> dict[str, Any]:
    """Device-level edits. `name` sets the LABEL (one devices row, entities' own
    names untouched). `area_id` sets the ROOM for the whole device (all its
    entities). Only fields present in the request are applied."""
    pool = request.app.state.pool
    fields = body.model_dump(exclude_unset=True)
    if "name" in fields:
        label = (body.name or "").strip() or None
        # Grouped devices already have a `devices` row (engine creates it). Ungrouped
        # ones — a single-entity cast/dlna/ha device where the entity IS the device —
        # don't, so UPSERT keyed by the node key (= the entity_id the UI groups on).
        # adapter is NOT NULL, so learn it from the entity/device the key names.
        adapter = await pool.fetchval(
            "SELECT adapter FROM entities WHERE device_key = $1 OR entity_id = $1 LIMIT 1", key
        )
        if adapter is None:
            raise Refusal(404, "device.not_found")
        await pool.execute(
            "INSERT INTO devices (device_key, adapter, label) VALUES ($1, $2, $3) "
            "ON CONFLICT (device_key) DO UPDATE SET label = EXCLUDED.label",
            key,
            adapter,
            label,
        )
    if "area_id" in fields:
        # Match grouped (device_key) AND ungrouped (entity_id == key) entities.
        await pool.execute(
            "UPDATE entities SET area_id = $1 WHERE device_key = $2 OR entity_id = $2",
            body.area_id,
            key,
        )
    if "device_type" in fields:
        dt = body.device_type
        if dt not in DEVICE_TYPES:
            raise Refusal(400, "device.invalid_type")
        # Set DIDA's canonical type across the whole device (all its gangs).
        await pool.execute(
            "UPDATE entities SET device_type = $1 WHERE device_key = $2 OR entity_id = $2",
            dt,
            key,
        )
    return {"ok": True}


@router.get("/devices/removed")
async def removed_devices(
    request: Request, _admin: AuthUser = Depends(require_admin)
) -> list[dict[str, Any]]:
    """Devices someone removed, newest first. Without this the block list is
    invisible: a device that refuses to come back looks like a broken adapter."""
    rows = await request.app.state.pool.fetch(
        "SELECT key, adapter, name, removed_at FROM removed_devices ORDER BY removed_at DESC"
    )
    return [dict(r) for r in rows]


@router.delete("/devices/removed/{key}", status_code=204)
async def restore_device(
    key: str, request: Request, _admin: AuthUser = Depends(require_admin)
) -> None:
    """Lift the block on a removed device. Nothing is re-created here — the
    engine lifts its block and asks the device's adapter to announce it again. A
    device whose adapter is gone (uninstalled, unconfigured, unplugged) simply
    never returns.

    The engine keeps the block in memory, so the row alone is not enough: tell it
    too, or the restore quietly does nothing until the next engine restart."""
    row = await request.app.state.pool.fetchrow(
        "DELETE FROM removed_devices WHERE key = $1 RETURNING adapter", key
    )
    if row is None:
        raise Refusal(404, "device.not_removed")
    await request.app.state.bus.nc.publish(
        "dida.engine.restore", msgspec.msgpack.encode(DeviceRestored(key, row["adapter"]))
    )


@router.delete("/devices/{key}", status_code=204)
async def delete_device(
    key: str, request: Request, _admin: AuthUser = Depends(require_admin)
) -> None:
    """Remove a device from every adapter, uniformly. `key` is the device_key of a
    grouped device, or the entity_id of an ungrouped one. The engine blocks the key
    so a still-polling adapter can't re-create it (durable); its entities, state and
    friendly-name row are deleted so it disappears from the UI immediately."""
    pool = request.app.state.pool
    adapter = await pool.fetchval(
        "SELECT adapter FROM entities WHERE device_key = $1 OR entity_id = $1 LIMIT 1", key
    )
    name = await pool.fetchval(
        "SELECT COALESCE("
        " (SELECT COALESCE(label, name) FROM devices WHERE device_key = $1),"
        " (SELECT name FROM entities WHERE device_key = $1 OR entity_id = $1"
        "  ORDER BY entity_id = $1 DESC, entity_id LIMIT 1))",
        key,
    )
    await pool.execute(
        "INSERT INTO removed_devices (key, adapter, name) VALUES ($1, $2, $3) "
        "ON CONFLICT (key) DO UPDATE SET adapter = EXCLUDED.adapter, name = EXCLUDED.name, removed_at = now()",
        key,
        adapter,
        name,
    )
    # Tell the engine to start dropping this key BEFORE we delete, so an in-flight
    # re-publish can't resurrect the rows we're about to remove.
    await request.app.state.bus.nc.publish("dida.engine.forget", key.encode())
    async with pool.acquire() as conn, conn.transaction():
        await conn.execute(DELETE_DEVICE_ENTITIES, key)
        await conn.execute("DELETE FROM devices WHERE device_key = $1", key)
