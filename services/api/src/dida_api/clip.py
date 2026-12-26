"""A stream a screen in the house fetches by itself: a camera live, or an OPUS film.

The box that plays it (the Shield's DIDA TV app) holds no DIDA session, and must
never hold a camera's or OPUS's credential. So the api signs a link that names one
source and expires, and the bytes come through here, fetched with credentials that
stay on this side. The link is the capability, like a notification's frame
(`camera.mint_snapshot`), but it carries a stream, so it lives shorter: a camera
link only opens a stream within minutes of being minted (the stream it opened runs
on), a film's stays good for an evening because the player asks again on a seek or
a dropped connection.

Signed, not stored: a link survives an api restart, and a forged or altered one is
refused before anything upstream is asked.
"""

from __future__ import annotations

import hmac
import logging
import re
import time

import httpx
import jwt
from dida_core.need import need
from fastapi import APIRouter, Request
from fastapi.responses import Response, StreamingResponse

from dida_api import camera, opus
from dida_api.auth import AuthUser, can_see_page
from dida_api.errors import Refusal
from dida_api.visibility import can_view_entity

log = logging.getLogger("dida.api.clip")
router = APIRouter(tags=["clip"])

AUDIENCE = "dida.clip"
LIVE_TTL_S = 15 * 60
FILM_TTL_S = 6 * 3600
_FILM = re.compile(r"^opus:(movie|episode):([1-9][0-9]{0,9})$")
_CAMERA = re.compile(r"^(baba|frigate):[A-Za-z0-9_.-]{1,120}$")
_TOKEN = re.compile(r"^[A-Za-z0-9_.-]{20,1024}$")
# What a corner on a television is handed: a picture no larger than the corner
# needs, in the codec every box decodes beside the programme it plays over.
_FILM_ASK = {
    "can_decode": 0,
    "native": 1,
    "max_width": 1280,
    "max_height": 720,
    "channels": 2,
    "accepts": "aac",
}


class ClipRefused(Exception):
    """The source is not something a screen can be handed."""


def _key(secret: str) -> bytes:
    return hmac.digest(secret.encode(), b"dida:clip:v1", "sha256")


def is_film(source: str) -> bool:
    return bool(_FILM.match(source or ""))


def is_camera(source: str) -> bool:
    return bool(_CAMERA.match(source or ""))


async def mint(pool, secret: str, source: str) -> str:
    """The path a screen fetches `source` from. Raises ClipRefused for a source
    that is neither a camera with a stream nor an OPUS film, or when OPUS is not
    set up: a corner that cannot play says so, it does not start empty."""
    if is_film(source):
        if not await opus.configured(pool):
            raise ClipRefused("OPUS is not configured")
        ttl = FILM_TTL_S
    elif is_camera(source):
        desc = await camera._load_descriptor(pool, source)
        if not desc or not camera._upstream(desc, "mp4"):
            raise ClipRefused(f"{source} has no stream")
        ttl = LIVE_TTL_S
    else:
        raise ClipRefused(f"{source!r} is neither a camera nor a film")
    token = jwt.encode(
        {"aud": AUDIENCE, "src": source, "exp": int(time.time()) + ttl},
        _key(secret),
        algorithm="HS256",
    )
    return f"/api/clip/{token}"


def source_of(secret: str, token: str) -> str | None:
    """The source a link was signed for, or None when it is not ours, altered,
    expired, or names something no link may carry."""
    if not _TOKEN.match(token or ""):
        return None
    try:
        claims = jwt.decode(
            token,
            _key(secret),
            algorithms=["HS256"],
            audience=AUDIENCE,
            options={"require": ["exp", "aud"]},
        )
    except jwt.InvalidTokenError:
        return None
    source = claims.get("src")
    return source if isinstance(source, str) and (is_film(source) or is_camera(source)) else None


async def require_viewable(pool, user: AuthUser, source: str) -> None:
    """A person may put in a corner only what they may watch themselves: a camera
    only with the cameras page and that camera in their view."""
    if is_camera(source) and not (
        can_see_page(user, "cameras") and await can_view_entity(pool, user, source)
    ):
        raise Refusal(404, "camera.not_found")


@router.get("/clip/{token}")
@router.head("/clip/{token}")
async def serve_clip(token: str, request: Request) -> Response:
    """Deliberately unauthenticated: the signed link is the capability."""
    source = source_of(request.app.state.secret_key, token)
    if source is None:
        raise Refusal(404, "camera.not_found")
    pool = request.app.state.pool
    if is_film(source):
        kind, item_id = need(_FILM.match(source), "the film link").groups()
        return await _film(pool, kind, int(item_id), request)
    desc = await camera._load_descriptor(pool, source)
    url = camera._upstream(desc, "mp4") if desc else None
    if not desc or not url:
        raise Refusal(404, "camera.no_stream")
    if request.method == "HEAD":
        return Response(
            status_code=200, media_type="video/mp4", headers={"cache-control": "no-store"}
        )
    return await camera.stream_mp4(pool, desc, url)


async def _film(pool, kind: str, item_id: int, request: Request) -> Response:
    try:
        base = await opus.base(pool)
        token = await opus.house_token(pool)
    except opus.OpusUnavailable as exc:
        raise Refusal(503, "opus.unavailable", detail=str(exc)) from exc
    headers = {opus.TOKEN_HEADER: token}
    if request.headers.get("range"):
        headers["range"] = request.headers["range"]
    client = httpx.AsyncClient(timeout=httpx.Timeout(None, connect=8.0))
    try:
        upstream = await client.send(
            client.build_request(
                request.method,
                f"{base}/api/play/{kind}/{item_id}/stream",
                params=_FILM_ASK,
                headers=headers,
            ),
            stream=True,
        )
    except httpx.HTTPError:
        log.warning("clip: OPUS did not answer for %s %s", kind, item_id, exc_info=True)
        await client.aclose()
        raise Refusal(502, "camera.source_unavailable") from None
    if upstream.status_code >= 400:
        log.warning("clip: OPUS answered %s for %s %s", upstream.status_code, kind, item_id)
        await upstream.aclose()
        await client.aclose()
        raise Refusal(404, "camera.no_stream")
    passthrough = {
        k: v
        for k, v in upstream.headers.items()
        if k.lower() in ("content-type", "content-length", "content-range", "accept-ranges")
    }
    passthrough["cache-control"] = "no-store"

    async def body():
        try:
            async for chunk in upstream.aiter_bytes(65536):
                yield chunk
        finally:
            await upstream.aclose()
            await client.aclose()

    return StreamingResponse(body(), status_code=upstream.status_code, headers=passthrough)
