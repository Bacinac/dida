"""Geofence-zone routes (list for any user; create/edit/delete admin-only) —
extracted from app.py. Zones are geofences the presence layer resolves GPS
reports against; exactly one may be flagged `is_home`.
"""

from __future__ import annotations

from typing import Annotated, Any

import asyncpg
from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field, StringConstraints

from dida_api.auth import AuthUser, current_user, require_admin
from dida_api.errors import Refusal

router = APIRouter(tags=["zones"])

_ZONE_COLS = "id, name, latitude, longitude, radius_m, is_home"

# Stripped before it is measured: a name of spaces is no name.
ZoneName = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=64)]


class ZoneIn(BaseModel):
    name: ZoneName
    latitude: float = Field(..., ge=-90, le=90)
    longitude: float = Field(..., ge=-180, le=180)
    radius_m: float = Field(default=100, gt=0, le=1_000_000)
    is_home: bool = False


class ZonePatch(BaseModel):
    name: ZoneName | None = None
    latitude: float | None = Field(default=None, ge=-90, le=90)
    longitude: float | None = Field(default=None, ge=-180, le=180)
    radius_m: float | None = Field(default=None, gt=0, le=1_000_000)
    is_home: bool | None = None


@router.get("/zones")
async def list_zones(
    request: Request, _user: AuthUser = Depends(current_user)
) -> list[dict[str, Any]]:
    rows = await request.app.state.pool.fetch(
        f"SELECT {_ZONE_COLS} FROM zones ORDER BY is_home DESC, name"  # noqa: S608
    )
    return [dict(r) for r in rows]


@router.post("/zones", status_code=201)
async def create_zone(
    body: ZoneIn, request: Request, _admin: AuthUser = Depends(require_admin)
) -> dict[str, Any]:
    try:
        async with request.app.state.pool.acquire() as conn, conn.transaction():
            if body.is_home:
                await conn.execute("UPDATE zones SET is_home = false WHERE is_home")
            row = await conn.fetchrow(
                f"INSERT INTO zones (name, latitude, longitude, radius_m, is_home) "  # noqa: S608
                f"VALUES ($1, $2, $3, $4, $5) RETURNING {_ZONE_COLS}",
                body.name,
                body.latitude,
                body.longitude,
                body.radius_m,
                body.is_home,
            )
    except asyncpg.UniqueViolationError as exc:
        raise Refusal(409, "zone.name_taken", name=body.name) from exc
    return dict(row)


@router.patch("/zones/{zone_id}")
async def patch_zone(
    zone_id: int, body: ZonePatch, request: Request, _admin: AuthUser = Depends(require_admin)
) -> dict[str, Any]:
    """Rename, move, resize, or (re)assign the home flag of a zone."""
    fields = body.model_dump(exclude_unset=True)
    if not fields:
        raise Refusal(400, "nothing_to_update")
    try:
        async with request.app.state.pool.acquire() as conn, conn.transaction():
            if fields.get("is_home"):
                await conn.execute(
                    "UPDATE zones SET is_home = false WHERE is_home AND id <> $1", zone_id
                )
            sets = ", ".join(f"{k} = ${i + 2}" for i, k in enumerate(fields))
            row = await conn.fetchrow(
                f"UPDATE zones SET {sets} WHERE id = $1 RETURNING {_ZONE_COLS}",  # noqa: S608
                zone_id,
                *fields.values(),
            )
    except asyncpg.UniqueViolationError as exc:
        raise Refusal(409, "zone.name_taken", name=fields.get("name", "")) from exc
    if row is None:
        raise Refusal(404, "zone.not_found")
    return dict(row)


@router.delete("/zones/{zone_id}", status_code=204)
async def delete_zone(
    zone_id: int, request: Request, _admin: AuthUser = Depends(require_admin)
) -> None:
    await request.app.state.pool.execute("DELETE FROM zones WHERE id = $1", zone_id)
