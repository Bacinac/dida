"""Admin settings routes — secrets (Fernet in app_settings), TTS
language, and network discovery/VLAN config. Extracted from app.py. Reads/writes
the app_settings key/value store; a secret is never returned, only whether it is set.
"""

from __future__ import annotations

import ipaddress
import json
import logging
import os
import re
import time
from pathlib import Path
from typing import Any

import httpx
from dida_core import clear_app_setting, encrypt_secret, host_setting, set_app_setting, subnet_hosts
from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field

from dida_api.auth import AuthUser, require_admin
from dida_api.common import get_setting, stored_api_key, vlan_networks
from dida_api.errors import Refusal

log = logging.getLogger("dida.api.settings")

router = APIRouter(tags=["settings"])


class SettingsOut(BaseModel):
    owntracks_configured: bool  # payload-encryption key for the OwnTracks receiver
    announce_lang: str  # TTS default language code (e.g. "hr"); editable here
    lan_ip: str  # THIS host's address on the LAN the AV devices are on, e.g. 192.0.2.10
    opus_url: str  # where OPUS · Player answers, as the devices reach it
    opus_configured: bool  # url + token both set (the media page has a shelf)
    radio_player: str  # the player radio:tuner plays the OPUS stations on ("" = none)
    app_url: str  # the origin people open DIDA on (the tunnel), used for links + OAuth
    net_parent: str  # host NIC the VLAN sub-links hang off (netmgr)
    # Where the Zigbee2MQTT console answers, for the link on the Zigbee card. Built
    # from THIS host's LAN address and the port the compose file publishes, because
    # both already exist and a third copy in the frontend is a third thing to be
    # wrong. Empty when the host address is unset — a link nobody can follow is
    # worse than none.
    zigbee_console_url: str
    discovery_subnets: str  # CSV of IoT subnets to scan, e.g. "203.0.113.0/24"
    lan_status: dict[
        str, Any
    ]  # {address, hostname, interfaces: [{iface, address, mac, lan, default_route}]} — lanprobe
    managed_vlans: str  # CSV of VLAN ids DIDA brings up a sub-interface for
    vlan_status: dict[str, Any]  # {vlan_id: {iface, address, mac}} — obtained by netmgr
    vlan_config: dict[str, Any]  # {vlan_id: {mac, hostname}} — user overrides for netmgr


class SettingsIn(BaseModel):
    # Only provided keys are touched; "" clears that key (falls back to env).
    owntracks_secret: str | None = Field(default=None, max_length=200)
    announce_lang: str | None = Field(default=None, max_length=16)
    lan_ip: str | None = Field(default=None, max_length=64)
    opus_url: str | None = Field(default=None, max_length=200)
    opus_token: str | None = Field(default=None, max_length=200)
    radio_player: str | None = Field(default=None, max_length=200)
    app_url: str | None = Field(default=None, max_length=200)
    net_parent: str | None = Field(default=None, max_length=32)
    discovery_subnets: str | None = Field(default=None, max_length=400)
    managed_vlans: str | None = Field(default=None, max_length=200)
    vlan_config: dict[str, Any] | None = None  # {vlan_id: {mac, hostname}}


class SettingsTestIn(BaseModel):
    provider: str  # "opus" | "owntracks"
    api_key: str | None = Field(default=None, max_length=400)
    url: str | None = Field(default=None, max_length=300)  # opus: typed base URL


# Where the Zigbee console's own configuration is mounted, read-only and one file.
Z2M_CONFIG = os.environ.get("DIDA_Z2M_CONFIG", "/z2m/configuration.yaml")
_Z2M_TOKEN = re.compile(r"^\s*auth_token:\s*(\S+)\s*$", re.M)


@router.get("/settings/zigbee-token")
def zigbee_token(_admin: AuthUser = Depends(require_admin)) -> dict[str, Any]:
    """The Zigbee console's auth token, so an admin does not have to go and read a
    file on the host to open a console DIDA just linked them to.

    Deliberately its OWN request rather than a field on /settings: that payload is
    fetched by pages that have no business carrying a secret, and this one is asked
    for only when somebody presses the button. The token stays where it lives — in
    the console's config — and is read from there each time, so rotating it there is
    the whole of rotating it."""
    try:
        text = Path(Z2M_CONFIG).read_text()
    except OSError as exc:
        raise Refusal(404, "zigbee.config_unreadable", detail=str(exc)) from exc
    m = _Z2M_TOKEN.search(text)
    if not m:
        raise Refusal(404, "zigbee.console_open")
    return {"token": m.group(1)}


@router.get("/settings", response_model=SettingsOut)
async def get_settings(request: Request, _admin: AuthUser = Depends(require_admin)) -> SettingsOut:
    pool = request.app.state.pool
    lang = await get_setting(pool, "announce_lang") or "hr"
    subnets = await get_setting(pool, "discovery_subnets") or ""
    # Host values live in the DB and only there — the environment seeded them once,
    # at first boot, and has had no say since.
    lan_ip = await host_setting(pool, "lan_ip")
    opus_url = await host_setting(pool, "opus_url")
    opus_token = await get_setting(pool, "opus_token")
    app_url = await host_setting(pool, "app_url")
    net_parent = await host_setting(pool, "net_parent")
    vlans = await get_setting(pool, "managed_vlans") or ""
    try:
        lstatus = json.loads(await get_setting(pool, "lan_status") or "{}")
    except json.JSONDecodeError, TypeError:
        lstatus = {}
    try:
        vstatus = json.loads(await get_setting(pool, "vlan_status") or "{}")
    except json.JSONDecodeError, TypeError:
        vstatus = {}
    try:
        vconfig = json.loads(await get_setting(pool, "vlan_config") or "{}")
    except json.JSONDecodeError, TypeError:
        vconfig = {}
    # The console lives on the same machine as DIDA, on its own published port; the
    # token stays OUT of the link (the console asks for it once and remembers) —
    # a secret in an address ends up in browser history and in every referrer.
    z2m = f"http://{lan_ip}:{os.environ.get('DIDA_Z2M_PORT', '8092')}" if lan_ip else ""
    return SettingsOut(
        owntracks_configured=bool(await get_setting(pool, "owntracks_secret")),
        announce_lang=lang,
        discovery_subnets=subnets,
        lan_status=lstatus,
        lan_ip=lan_ip,
        opus_url=opus_url,
        opus_configured=bool(opus_url and opus_token),
        radio_player=await get_setting(pool, "radio_player") or "",
        app_url=app_url,
        net_parent=net_parent,
        zigbee_console_url=z2m,
        managed_vlans=vlans,
        vlan_status=vstatus,
        vlan_config=vconfig,
    )


async def _check_opus(url: str, token: str) -> tuple[bool, str]:
    """One call the media page itself makes — proves the address and the token
    together."""
    try:
        async with httpx.AsyncClient(timeout=httpx.Timeout(10.0)) as client:
            r = await client.get(f"{url}/api/radio/stations", headers={"X-OPUS-Token": token})
    except Exception:
        log.debug("settings: OPUS check failed", exc_info=True)
        return False, "OPUS does not answer"
    if r.status_code in (401, 403):
        return False, "OPUS rejected the token"
    if r.status_code >= 400:
        return False, f"HTTP {r.status_code}"
    return True, "OPUS answers"


async def _check_owntracks(pool) -> tuple[bool, str, int | None]:
    """A symmetric payload key has no upstream to ping — the honest end-to-end
    signal is whether location fixes still ARRIVE and decrypt: the freshest
    presence update. A wrong key makes every encrypted frame drop at decrypt
    (logged), so this timestamp going stale is exactly the failure to surface."""
    ts_ns = await pool.fetchval(
        "SELECT max(ts_ns) FROM current_state WHERE entity_id LIKE 'presence:%'"
    )
    if not ts_ns:
        return False, "no location received yet", None
    age_min = int((time.time() - ts_ns / 1e9) / 60)
    return age_min <= 24 * 60, "last location received", age_min


@router.post("/settings/test")
async def test_setting(
    body: SettingsTestIn, request: Request, _admin: AuthUser = Depends(require_admin)
) -> dict[str, Any]:
    """Validate a key WITHOUT storing it. Uses the typed value(s) if given, else
    the stored/env ones. Lets the UI verify before saving — one uniform surface
    for every key on the Settings page."""
    pool = request.app.state.pool
    provider = body.provider
    if provider not in ("opus", "owntracks"):
        raise Refusal(400, "settings.unknown_provider")
    if provider == "owntracks":
        ok, detail, age_min = await _check_owntracks(pool)
        return {"ok": ok, "detail": detail, "age_min": age_min}
    url = (body.url or "").strip().rstrip("/") or await host_setting(pool, "opus_url")
    key = (body.api_key or "").strip() or await stored_api_key(pool, "opus_token")
    if not url:
        return {"ok": False, "detail": "no OPUS address entered"}
    if not key:
        return {"ok": False, "detail": "no OPUS token entered"}
    ok, detail = await _check_opus(url, key)
    return {"ok": ok, "detail": detail}


def _seal(value: str) -> str:
    return encrypt_secret(os.environ.get("DIDA_SECRET_KEY", ""), value)


async def _store(pool, key: str, value: str | None, *, secret: bool = False) -> None:
    """None leaves the setting as it is; an empty value clears it."""
    if value is None:
        return
    value = value.strip()
    if value:
        await set_app_setting(pool, key, _seal(value) if secret else value)
    else:
        await clear_app_setting(pool, key)


def _host_value(key: str, value: str | None) -> str | None:
    """A host value, checked. Cleared by an empty string, which falls back to the
    env seed — so an installation is corrected here instead of by editing .env on
    the box and redeploying (the cutover that lost the media base URL)."""
    if value is None:
        return None
    value = value.strip().rstrip("/") if key.endswith("url") else value.strip()
    if not value:
        return ""
    if key.endswith("url") and not value.startswith(("http://", "https://")):
        raise Refusal(400, "url.bad_scheme", field=key)
    if key == "lan_ip":
        try:
            ipaddress.IPv4Address(value)
        except ValueError:
            raise Refusal(400, "network.lan_ip_invalid") from None
    return value


async def _media_player(pool, player: str | None) -> str | None:
    if not player or not player.strip():
        return player
    player = player.strip()
    if not await pool.fetchval(
        "SELECT 1 FROM current_state WHERE entity_id = $1 AND capability = 'media_transport'",
        player,
    ):
        raise Refusal(400, "player.not_media", entity=player)
    return player


type _Network = ipaddress.IPv4Network | ipaddress.IPv6Network


def _inside(net: _Network, outer: _Network) -> bool:
    if isinstance(net, ipaddress.IPv4Network) and isinstance(outer, ipaddress.IPv4Network):
        return net.subnet_of(outer)
    if isinstance(net, ipaddress.IPv6Network) and isinstance(outer, ipaddress.IPv6Network):
        return net.subnet_of(outer)
    return False


async def _discovery_subnets(pool, subnets: str | None) -> str | None:
    """Extra routed subnets discovery scans over L3, on top of the VLAN-presence
    subnets (they compose — see _scan_subnets). One a VLAN foot already covers is
    refused loudly: the foot supersedes a routed scan of the same range, so storing
    it would be a redundant no-op."""
    if not subnets or not subnets.strip():
        return subnets
    subnets = subnets.strip()
    vlan_nets = await vlan_networks(pool)
    for tok in (s.strip() for s in subnets.split(",") if s.strip()):
        try:
            net = ipaddress.ip_network(tok, strict=False)
        except ValueError:
            raise Refusal(400, "subnet.malformed", subnet=tok) from None
        for vid, vnet in vlan_nets:
            if _inside(net, vnet):
                raise Refusal(400, "subnet.covered_by_vlan", subnet=tok, vlan=str(vid), net=vnet)
    try:
        subnet_hosts(s for s in subnets.split(",") if s.strip())
    except ValueError as exc:
        raise Refusal(400, "subnet.invalid", detail=str(exc)) from None
    return subnets


def _managed_vlans(vlans: str | None) -> str | None:
    """Only digits and commas are stored: netmgr validates the range and only ever
    touches <parent>.<vlan> interfaces."""
    if vlans is None:
        return None
    return ",".join(t.strip() for t in vlans.split(",") if t.strip().isdigit())


def _vlan_config(config: dict[str, Any] | None) -> str | None:
    """Per-VLAN overrides netmgr applies: a fixed MAC (so the router can pin a
    reserved lease) and a DHCP host-name. Only a valid MAC or hostname is kept."""
    if config is None:
        return None
    clean: dict[str, dict[str, Any]] = {}
    for vid, c in config.items():
        if not str(vid).isdigit() or not isinstance(c, dict):
            continue
        mac = re.sub(r"[^0-9a-fA-F:]", "", str(c.get("mac", ""))).lower()
        host = re.sub(r"[^A-Za-z0-9-]", "", str(c.get("hostname", "")))[:63]
        entry: dict[str, str] = {}
        if re.fullmatch(r"([0-9a-f]{2}:){5}[0-9a-f]{2}", mac):
            entry["mac"] = mac
        if host:
            entry["hostname"] = host
        if entry:
            clean[str(vid)] = entry
    return json.dumps(clean) if clean else ""


@router.put("/settings", status_code=204)
async def put_settings(
    body: SettingsIn, request: Request, _admin: AuthUser = Depends(require_admin)
) -> None:
    """Store/clear secret keys. Never logged; never returned by GET."""
    pool = request.app.state.pool
    await _store(pool, "owntracks_secret", body.owntracks_secret, secret=True)
    await _store(pool, "announce_lang", body.announce_lang)
    for key in ("lan_ip", "opus_url", "app_url", "net_parent"):
        await _store(pool, key, _host_value(key, getattr(body, key)))
    await _store(pool, "opus_token", body.opus_token, secret=True)
    await _store(pool, "radio_player", await _media_player(pool, body.radio_player))
    await _store(pool, "discovery_subnets", await _discovery_subnets(pool, body.discovery_subnets))
    await _store(pool, "managed_vlans", _managed_vlans(body.managed_vlans))
    await _store(pool, "vlan_config", _vlan_config(body.vlan_config))
