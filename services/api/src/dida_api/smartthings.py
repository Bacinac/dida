"""SmartThings OAuth handshake (adapter-level, one house account).

SmartThings killed long-lived Personal Access Tokens (new PATs expire in 24h),
so the durable path is a self-registered OAuth client whose refresh token rolls
on every use. This module owns the one-time authorization_code exchange (through
`adapter_oauth`); the `smartthings` adapter owns the ongoing rolling refresh.
"""

from __future__ import annotations

import json
import time
from typing import Any

from fastapi import APIRouter, Depends, Request
from fastapi.responses import RedirectResponse

from dida_api.adapter_oauth import client_config, client_ready, consent_url, finish_consent, forget
from dida_api.auth import AuthUser, require_admin
from dida_api.errors import Refusal

router = APIRouter(prefix="/smartthings", tags=["smartthings"])

_AUTHORIZE = "https://api.smartthings.com/oauth/authorize"
_TOKEN = "https://auth-global.api.smartthings.com/oauth/token"
# Read + control devices; locations for enumeration. Must match the scopes
# whitelisted on the OAuth app.
_SCOPES = "r:devices:* x:devices:* r:locations:*"


@router.get("/status")
async def status(request: Request, _admin: AuthUser = Depends(require_admin)) -> dict[str, Any]:
    _, cfg = await client_config(request, "smartthings")
    return {"configured": client_ready(cfg), "connected": cfg["connected"]}


@router.get("/locations")
async def locations(request: Request, _admin: AuthUser = Depends(require_admin)) -> dict[str, Any]:
    """The account's SmartThings locations [{id, name}], published to app_settings by
    the adapter on connect. Feeds the home-location picker in the ST card."""
    raw = await request.app.state.pool.fetchval(
        "SELECT value FROM app_settings WHERE key = 'smartthings_locations'"
    )
    try:
        items = json.loads(raw) if raw else []
    except ValueError, TypeError:
        items = []
    return {"locations": items}


@router.get("/login")
async def login(request: Request, _admin: AuthUser = Depends(require_admin)) -> dict[str, Any]:
    return await consent_url(
        request,
        _admin,
        "smartthings",
        authorize=_AUTHORIZE,
        scope=_SCOPES,
        not_ready=Refusal(503, "oauth.client_redirect_required"),
    )


@router.get("/callback")
async def callback(
    request: Request, code: str | None = None, state: str | None = None, error: str | None = None
) -> RedirectResponse:
    # Without the refresh token the connection dies in 24 h with no way back —
    # the same end state as never connecting, reached a day later and silently.
    return await finish_consent(
        request,
        "smartthings",
        code=code,
        state=state,
        error=error,
        token_url=_TOKEN,
        client_auth="basic",
        required=("access_token", "refresh_token"),
        missing="token",
        keep=lambda tok: {
            "access_token": tok["access_token"],
            "refresh_token": tok["refresh_token"],
            "expires_at": time.time() + int(tok.get("expires_in", 86400)) - 60,
        },
    )


@router.post("/disconnect")
async def disconnect(request: Request, _admin: AuthUser = Depends(require_admin)) -> dict[str, Any]:
    return await forget(request, "smartthings")
