"""The OAuth authorization-code handshake of a house-wide integration.

One account for the whole home, so its token lives in the adapter-managed `_oauth`
row of `adapter_config`, encrypted with the shared DIDA_SECRET_KEY the adapter
reads — not in the per-user tokens table of the music services. Only client_id,
client_secret and redirect_uri are typed by a person; the token is minted here.
"""

from __future__ import annotations

import json
import logging
import os
import urllib.parse
from collections.abc import Callable, Sequence
from typing import Any, Literal
from urllib.parse import urlsplit

import httpx
from dida_core import decrypt_secret, encrypt_secret, host_setting
from fastapi import Request
from fastapi.responses import RedirectResponse

from dida_api.auth import AuthUser
from dida_api.errors import Refusal
from dida_api.oauth import consume_state, issue_state

log = logging.getLogger("dida.api.adapter_oauth")


def secret_key() -> str:
    secret = os.environ.get("DIDA_SECRET_KEY", "").strip()
    if not secret:
        raise Refusal(500, "secret_key.unset")
    return secret


async def client_config(request: Request, adapter: str) -> tuple[dict[str, Any], dict[str, Any]]:
    """The adapter's raw config rows and the client the handshake needs, plus
    whether a token is already stored."""
    rows = await request.app.state.pool.fetch(
        "SELECT key, value FROM adapter_config WHERE adapter = $1", adapter
    )
    d = {r["key"]: r["value"] for r in rows}
    client_secret = (
        decrypt_secret(secret_key(), d["client_secret"], adapter=adapter, key="client_secret")
        if d.get("client_secret")
        else ""
    )
    # Defaults to the installation's public address (Settings → Network), so the
    # address is registered once at the provider and never typed twice here.
    redirect_uri = (d.get("redirect_uri") or "").strip()
    if not redirect_uri:
        base = (await host_setting(request.app.state.pool, "app_url")).rstrip("/")
        redirect_uri = f"{base}/api/{adapter}/callback" if base else ""
    return d, {
        "client_id": (d.get("client_id") or "").strip(),
        "client_secret": client_secret,
        "redirect_uri": redirect_uri,
        "connected": "_oauth" in d,
    }


def client_ready(cfg: dict[str, Any]) -> bool:
    return bool(cfg["client_id"] and cfg["client_secret"] and cfg["redirect_uri"])


async def consent_url(
    request: Request,
    user: AuthUser,
    adapter: str,
    *,
    authorize: str,
    scope: str,
    not_ready: Refusal,
    extra: dict[str, str] | None = None,
) -> dict[str, Any]:
    _, cfg = await client_config(request, adapter)
    if not client_ready(cfg):
        raise not_ready
    state = await issue_state(request, user, adapter)
    params = {
        "client_id": cfg["client_id"],
        "response_type": "code",
        "redirect_uri": cfg["redirect_uri"],
        "scope": scope,
        "state": state,
        **(extra or {}),
    }
    return {"url": f"{authorize}?{urllib.parse.urlencode(params)}"}


async def _app_origin(pool, redirect_uri: str) -> str:
    """The origin the browser is on (the redirect_uri's scheme and host, i.e. the
    tunnel), or the installation's app URL when the error comes before config."""
    p = urlsplit(redirect_uri)
    if p.scheme and p.netloc:
        return f"{p.scheme}://{p.netloc}"
    return (await host_setting(pool, "app_url")).rstrip("/")


async def finish_consent(
    request: Request,
    adapter: str,
    *,
    code: str | None,
    state: str | None,
    error: str | None,
    token_url: str,
    client_auth: Literal["body", "basic"],
    required: Sequence[str],
    missing: str,
    keep: Callable[[dict[str, Any]], dict[str, Any]],
) -> RedirectResponse:
    """Exchanges the code and stores `keep(token response)` as the `_oauth` row,
    refusing a response that lacks any of `required` with the reason `missing`."""
    _, cfg = await client_config(request, adapter)
    origin = await _app_origin(request.app.state.pool, cfg["redirect_uri"])

    def back(result: str, reason: str = "") -> RedirectResponse:
        q = f"{adapter}={result}" + (f"&reason={urllib.parse.quote(reason)}" if reason else "")
        return RedirectResponse(f"{origin}/settings/adapters?{q}")

    if error:
        return back("error", error)
    if not client_ready(cfg) or not code or not state:
        return back("error", "config")
    if not await consume_state(request, adapter, state):
        return back("error", "state")

    data = {
        "grant_type": "authorization_code",
        "code": code,
        "redirect_uri": cfg["redirect_uri"],
        "client_id": cfg["client_id"],
    }
    auth = httpx.USE_CLIENT_DEFAULT
    if client_auth == "basic":
        auth = (cfg["client_id"], cfg["client_secret"])
    else:
        data["client_secret"] = cfg["client_secret"]
    async with httpx.AsyncClient(timeout=20) as cx:
        r = await cx.post(token_url, data=data, auth=auth)
    if r.status_code != 200:
        log.warning("%s code exchange failed: %s %s", adapter, r.status_code, r.text[:200])
        return back("error", "token")
    tok = r.json()
    if not all(tok.get(k) for k in required):
        log.warning("%s token response lacks %s: %s", adapter, list(required), sorted(tok))
        return back("error", missing)
    await request.app.state.pool.execute(
        "INSERT INTO adapter_config (adapter, key, value) VALUES ($1, '_oauth', $2) "
        "ON CONFLICT (adapter, key) DO UPDATE SET value = EXCLUDED.value",
        adapter,
        encrypt_secret(secret_key(), json.dumps(keep(tok))),
    )
    log.info("%s: connected — token stored", adapter)
    return back("connected")


async def forget(request: Request, adapter: str) -> dict[str, Any]:
    await request.app.state.pool.execute(
        "DELETE FROM adapter_config WHERE adapter = $1 AND key = '_oauth'", adapter
    )
    return {"ok": True}
