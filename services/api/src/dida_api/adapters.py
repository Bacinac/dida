"""Adapter onboarding + configuration routes. Extracted from app.py — this is the
Settings → Adapters domain: list every adapter's config schema + live status,
persist config/secrets (encrypted), network discovery, and the interactive
onboarding flows that can't be driven by plain config edits (ESPHome node
management, Tuya cloud pull, HomeKit pairing).

Bus/DB access goes through `request.app.state.{bus,pool}`; the module-level
helpers take `request` so they reach the same state without importing app.
"""

from __future__ import annotations

import asyncio
import ipaddress
import json
import logging
import os
from typing import Any
from urllib.parse import urlsplit

from dida_core import (
    ADAPTER_CONFIG,
    decrypt_secret,
    encrypt_secret,
    fields_for,
    slug,
    status_subject,
    subnet_hosts,
)
from dida_core.adapter_config import DISCOVERABLE, ConfigField
from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field

from dida_api.auth import AuthUser, require_admin
from dida_api.common import get_setting, vlan_networks
from dida_api.errors import Refusal

log = logging.getLogger("dida.api.adapters")
router = APIRouter(prefix="/adapters", tags=["adapters"])


def _adapter_secret() -> str:
    # Cross-service secret: MUST be the shared DIDA_SECRET_KEY that adapters and
    # medialib decrypt with. Never fall back to the per-instance JWT key
    # (app.state.secret_key) — that silently diverges from what every other
    # container uses and breaks all adapter secrets on the default install.
    secret = os.environ.get("DIDA_SECRET_KEY", "").strip()
    if not secret:
        raise Refusal(500, "secret_key.unset")
    return secret


_SSDP_AUTO = {"denon", "heos", "dlna"}  # self-discover via SSDP — appear with no config


def _adapter_category(adapter: str) -> str:
    if adapter in DISCOVERABLE:
        return "discover"  # scan the network → click to add
    if adapter in _SSDP_AUTO:
        return "auto"  # shows up by itself once running
    return "account"  # needs credentials / manual setup (undiscoverable secret)


async def _adapter_status(app, adapter: str) -> dict[str, Any] | None:
    """Live connection status from an adapter (idle/connecting/ok/error), or None
    if it doesn't report / isn't answering. Fail-loud onboarding feedback. Takes the
    app (not a Request) so the alert evaluator's background loop can reuse it."""
    try:
        resp = await app.state.bus.nc.request(status_subject(adapter), b"", timeout=1.5)
        st = json.loads(resp.data)
        return st if isinstance(st, dict) and st.get("state") else None
    except Exception:
        log.debug("status of %s not answered", adapter, exc_info=True)
        return None


async def _scan_subnets(request: Request) -> list[str]:
    """Subnets discovery scans: DIDA's VLAN-presence subnets (auto-derived from the
    address netmgr obtained on each VLAN) UNION the manual IoT-subnets setting. The
    two COMPOSE — a VLAN foot scans its own segment on-link, and the manual subnets
    add any extra routed subnets DIDA can only reach over L3. A manual subnet already
    covered by a VLAN foot is rejected at write time (see update_settings), so the
    union only ever holds distinct segments."""
    pool = request.app.state.pool
    nets: set[str] = {str(n) for _, n in await vlan_networks(pool)}
    nets.update(
        s.strip()
        for s in (await get_setting(pool, "discovery_subnets") or "").split(",")
        if s.strip()
    )
    # DIDA's own segment. lanprobe reports the address the host actually holds, and
    # scanning "the network I am on" is what a user means by Scan network — without
    # it an installation with no VLAN foot and no manual subnet scanned nothing at
    # all and reported "found none", which reads as "you have nothing".
    try:
        lan = json.loads(await get_setting(pool, "lan_status") or "{}")
        addr = str(lan.get("address", "")).strip()
        if addr:
            nets.add(str(ipaddress.ip_network(f"{addr}/24", strict=False)))
    except ValueError, TypeError, json.JSONDecodeError:
        pass
    scanned = sorted(nets)
    try:
        subnet_hosts(scanned)
    except ValueError as exc:
        raise Refusal(400, "subnet.invalid", detail=str(exc)) from None
    return scanned


def _field_out(f: ConfigField, value: str, configured: bool) -> dict[str, Any]:
    """A field as the form draws it; a `records` field brings the parts of one
    record the same way, so a list of locations is a form like any other."""
    out = {
        "key": f.key,
        "label": f.label,
        "type": f.type,
        "secret": f.secret,
        "placeholder": f.placeholder,
        "help": f.help,
        "options": list(f.options),
        "entity_cap": f.entity_cap,
        "group": f.group,
        "value": value,
        "configured": configured,
        "required": f.required,
    }
    if f.type == "records":
        out["items"] = [_field_out(i, "", False) for i in f.items]
    return out


@router.get("")
async def list_adapter_config(
    request: Request, _admin: AuthUser = Depends(require_admin)
) -> list[dict[str, Any]]:
    """Config schema + current values for every UI-configurable adapter. Secret
    values never leave the server — only a configured/not flag and a plain value
    for non-secret fields."""
    names = sorted(ADAPTER_CONFIG)
    # Query every adapter's live status concurrently (short timeout) so the page
    # shows a fail-loud badge without serialising 18 round-trips.
    statuses = dict(
        zip(
            names,
            await asyncio.gather(*(_adapter_status(request.app, n) for n in names)),
            strict=True,
        )
    )
    # One query for every adapter's stored config (was N+1: a fetch per adapter),
    # grouped by adapter in Python.
    cfg_rows = await request.app.state.pool.fetch(
        "SELECT adapter, key, value FROM adapter_config WHERE adapter = ANY($1)", names
    )
    by_adapter: dict[str, dict[str, str]] = {}
    for r in cfg_rows:
        by_adapter.setdefault(r["adapter"], {})[r["key"]] = r["value"]
    out: list[dict[str, Any]] = []
    for adapter in names:
        db = by_adapter.get(adapter, {})
        fout = []
        for f in fields_for(adapter):
            out_f = _field_out(
                f,
                "" if f.secret or f.type == "records" else (db.get(f.key) or f.default),
                f.key in db,
            )
            if f.type == "records":
                out_f["records"] = [
                    _record_out(adapter, f, d) for d in _records_of(f, db.get(f.key))
                ]
            fout.append(out_f)
        out.append(
            {
                "adapter": adapter,
                "fields": fout,
                "discoverable": adapter in DISCOVERABLE,
                "category": _adapter_category(adapter),
                "status": statuses.get(adapter),
                "label": db.get("_label") or "",  # human-friendly display name (optional)
            }
        )
    return out


# Which adapters this installation actually runs. Each one is a compose profile and
# the runner is the only process that may start or stop them (it holds the Docker
# socket; this api, published through the tunnel, deliberately does not).

_RUNNER_CTL = "dida.runner.ctl"


async def _runner_ctl(
    request: Request, payload: dict[str, Any], timeout_s: float = 20
) -> dict[str, Any]:
    try:
        resp = await request.app.state.bus.nc.request(
            _RUNNER_CTL, json.dumps(payload).encode(), timeout=timeout_s
        )
    except Exception as exc:
        log.warning("runner did not answer: %s", exc)
        raise Refusal(503, "runner.silent") from exc
    result = json.loads(resp.data)
    if result.get("error") and not result.get("profiles"):
        raise Refusal(400, "adapter.refused", detail=result["error"])
    return result


class RuntimeToggle(BaseModel):
    enabled: bool


@router.get("/runtime")
async def adapters_runtime(
    request: Request, _admin: AuthUser = Depends(require_admin)
) -> dict[str, Any]:
    """Per profile: is it enabled, and how many of its containers are up."""
    return await _runner_ctl(request, {"action": "state"})


@router.post("/runtime/{profile}")
async def adapters_runtime_toggle(
    profile: str, body: RuntimeToggle, request: Request, _admin: AuthUser = Depends(require_admin)
) -> dict[str, Any]:
    """Switch a profile on or off. Returns as soon as the runner accepts it — the
    containers come up (or go away) in the background, which is what keeps the
    reply from riding a connection the change itself may cut."""
    action = "enable" if body.enabled else "disable"
    return await _runner_ctl(request, {"action": action, "profile": profile})


@router.get("/discover-all")
async def discover_all(
    request: Request, _admin: AuthUser = Depends(require_admin)
) -> dict[str, Any]:
    """Scan the network across every enabled discoverable adapter at once — the
    first-run flow. Returns found devices grouped by adapter (each pre-fills its
    config) and, per adapter whose scan did not complete, the reason."""
    subnets = await _scan_subnets(request)
    profiles = (await _runner_ctl(request, {"action": "state"})).get("profiles") or {}
    found: dict[str, list[Any]] = {}
    failed: dict[str, str] = {}
    for adapter in sorted(a for a in DISCOVERABLE if (profiles.get(a) or {}).get("enabled")):
        try:
            resp = await request.app.state.bus.nc.request(
                f"dida.discover.{adapter}", json.dumps({"subnets": subnets}).encode(), timeout=20
            )
            reply = json.loads(resp.data)
        except Exception as exc:
            log.warning("discover-all: %s did not answer: %s", adapter, exc, exc_info=True)
            failed[adapter] = str(exc) or type(exc).__name__
            continue
        if reply.get("error"):
            failed[adapter] = str(reply["error"])
        found[adapter] = reply.get("devices") or []
    return {"found": found, "failed": failed, "subnets": subnets}


@router.get("/{adapter}/discover")
async def discover_adapter(
    adapter: str, request: Request, _admin: AuthUser = Depends(require_admin)
) -> dict[str, Any]:
    """Ask the adapter to scan the LAN for its devices (Shelly/Broadlink/…). The
    adapter — which is on the right network — replies with a list of found devices
    describing how a click fills the config form."""
    if adapter not in DISCOVERABLE:
        raise Refusal(404, "adapter.no_scan")
    subnets = await _scan_subnets(request)
    try:
        resp = await request.app.state.bus.nc.request(
            f"dida.discover.{adapter}", json.dumps({"subnets": subnets}).encode(), timeout=20
        )
    except Exception as exc:
        log.warning("adapter %s did not answer the scan: %s", adapter, exc)
        raise Refusal(503, "adapter.silent") from exc
    return json.loads(resp.data)


class AdapterConfigIn(BaseModel):
    values: dict[str, str] = Field(default_factory=dict)


@router.put("/{adapter}/config", status_code=204)
async def put_adapter_config(
    adapter: str, body: AdapterConfigIn, request: Request, _admin: AuthUser = Depends(require_admin)
) -> None:
    """Store config values. Secrets are encrypted; a blank secret field leaves the
    stored value untouched; a blank plain field clears it (falls back to env)."""
    fields = {f.key: f for f in fields_for(adapter)}
    if not fields:
        raise Refusal(404, "adapter.unknown")
    secret = _adapter_secret()
    pool = request.app.state.pool
    upsert = (
        "INSERT INTO adapter_config (adapter, key, value) VALUES ($1, $2, $3) "
        "ON CONFLICT (adapter, key) DO UPDATE SET value = EXCLUDED.value, updated_at = now()"
    )
    for key, raw in body.values.items():
        f = fields.get(key)
        if f is None:
            continue
        if f.type == "records":
            raise Refusal(400, "record.one_by_one")
        val = (raw or "").strip()
        if f.secret:
            if val:
                await pool.execute(upsert, adapter, key, encrypt_secret(secret, val))
        elif val:
            await pool.execute(upsert, adapter, key, val)
        else:
            await pool.execute(
                "DELETE FROM adapter_config WHERE adapter = $1 AND key = $2", adapter, key
            )


class AdapterLabelIn(BaseModel):
    label: str = ""


@router.put("/{adapter}/label", status_code=204)
async def put_adapter_label(
    adapter: str, body: AdapterLabelIn, request: Request, _admin: AuthUser = Depends(require_admin)
) -> None:
    """Human-friendly display name for an adapter, stored under the reserved
    `_label` key (not a ConfigField). Blank clears it (falls back to the name)."""
    if adapter not in ADAPTER_CONFIG:
        raise Refusal(404, "adapter.unknown")
    pool = request.app.state.pool
    label = body.label.strip()
    if label:
        await pool.execute(
            "INSERT INTO adapter_config (adapter, key, value) VALUES ($1, '_label', $2) "
            "ON CONFLICT (adapter, key) DO UPDATE SET value = EXCLUDED.value, updated_at = now()",
            adapter,
            label,
        )
    else:
        await pool.execute(
            "DELETE FROM adapter_config WHERE adapter = $1 AND key = '_label'", adapter
        )


class DiscoveredIn(BaseModel):
    """One found device's apply spec (mirrors DiscoveredDevice on the client)."""

    set: dict[str, str] = Field(default_factory=dict)
    appendCsv: dict[str, str] = Field(default_factory=dict)
    appendJson: dict[str, dict[str, Any]] = Field(default_factory=dict)


@router.post("/{adapter}/discovered")
async def add_discovered(
    adapter: str, body: DiscoveredIn, request: Request, _admin: AuthUser = Depends(require_admin)
) -> dict[str, Any]:
    """Apply one discovered device to an adapter's config — server-side, so it can't
    clobber earlier ones. The client never holds an encrypted field's value (it's
    masked), so it can't safely append to it; the server reads the current value
    (decrypted), appends, and re-saves (re-encrypted). Idempotent per device."""
    fields = {f.key: f for f in fields_for(adapter)}
    if not fields:
        raise Refusal(404, "adapter.unknown")
    secret = _adapter_secret()
    pool = request.app.state.pool
    rows = await pool.fetch("SELECT key, value FROM adapter_config WHERE adapter = $1", adapter)
    stored = {r["key"]: r["value"] for r in rows}

    def current(key: str) -> str:
        f = fields[key]
        if key in stored:
            return decrypt_secret(secret, stored[key]) if f.secret else str(stored[key])
        return f.default

    updates: dict[str, str] = {}
    for key, val in body.set.items():
        if key in fields:
            updates[key] = val
    for key, val in body.appendCsv.items():
        if key not in fields:
            continue
        items = [s.strip() for s in updates.get(key, current(key)).split(",") if s.strip()]
        if val not in items:
            items.append(val)
        updates[key] = ", ".join(items)
    for key, obj in body.appendJson.items():
        if key not in fields:
            continue
        try:
            arr = json.loads(updates.get(key) or current(key) or "[]")
            if not isinstance(arr, list):
                arr = []
        except json.JSONDecodeError, TypeError:
            arr = []
        arr.append(obj)
        updates[key] = json.dumps(arr, indent=2)

    upsert = (
        "INSERT INTO adapter_config (adapter, key, value) VALUES ($1, $2, $3) "
        "ON CONFLICT (adapter, key) DO UPDATE SET value = EXCLUDED.value, updated_at = now()"
    )
    for key, val in updates.items():
        f = fields[key]
        await pool.execute(upsert, adapter, key, encrypt_secret(secret, val) if f.secret else val)
    return {"ok": True}


# --- Records: lists of locations and nodes ----------------------------------
# A `records` field (Frigate and BABA locations, ESPHome nodes) is a list kept
# as one JSON array, encrypted because its parts hold passwords. Its parts are
# the form; these routes key a record, mask its secrets and apply one edit, so
# nobody types JSON and no secret goes back to the browser. A record's KEY is
# the slug of its name, or of its address when it has none: for ESPHome that is
# the adapter's device_key, which lets the page line a node up with its fields.
# Renaming one re-keys it, which is why an edit names the old key.


def _records_field(adapter: str, field: str) -> ConfigField:
    f = next((f for f in fields_for(adapter) if f.key == field), None)
    if f is None or f.type != "records":
        raise Refusal(404, "record.unknown")
    return f


def _record_key(adapter: str, f: ConfigField, d: dict[str, Any]) -> str:
    address = next(i.key for i in f.items if i.required)
    return slug(
        str(d.get("name", "") or d.get(address, "")),
        default="dev" if adapter == "esphome" else "site",
    )


def _records_of(f: ConfigField, stored: str | None) -> list[dict[str, Any]]:
    """The stored list. A record without its address is dropped rather than
    resurfaced as a location pointing nowhere."""
    if not stored:
        return []
    try:
        arr = json.loads(decrypt_secret(_adapter_secret(), stored) if f.secret else stored)
    except json.JSONDecodeError, TypeError, ValueError:
        return []
    address = next(i.key for i in f.items if i.required)
    return (
        [d for d in arr if isinstance(d, dict) and d.get(address)] if isinstance(arr, list) else []
    )


def _record_out(adapter: str, f: ConfigField, d: dict[str, Any]) -> dict[str, Any]:
    """One record for the browser: its plain parts, and of its secrets only
    which ones are set."""
    return {
        "key": _record_key(adapter, f, d),
        "values": {i.key: str(d.get(i.key, "") or "") for i in f.items if not i.secret},
        "set": [i.key for i in f.items if i.secret and d.get(i.key)],
    }


async def _records_raw(request: Request, adapter: str, f: ConfigField) -> list[dict[str, Any]]:
    stored = await request.app.state.pool.fetchval(
        "SELECT value FROM adapter_config WHERE adapter = $1 AND key = $2", adapter, f.key
    )
    return _records_of(f, stored)


async def _save_records(
    request: Request, adapter: str, f: ConfigField, records: list[dict[str, Any]]
) -> None:
    text = json.dumps(records, indent=2)
    await request.app.state.pool.execute(
        "INSERT INTO adapter_config (adapter, key, value) VALUES ($1, $2, $3) "
        "ON CONFLICT (adapter, key) DO UPDATE SET value = EXCLUDED.value, updated_at = now()",
        adapter,
        f.key,
        encrypt_secret(_adapter_secret(), text) if f.secret else text,
    )


def _baba_site(rec: dict[str, Any]) -> None:
    # A password inside the URL is shown back in the form and can become the
    # location's name; it has its own masked field.
    url = urlsplit(rec["nats_url"])
    if url.username is not None:
        raise Refusal(400, "nats.credentials_in_address")
    rec["api_url"] = str(rec.get("api_url", "")).rstrip("/")
    rec["name"] = rec.get("name") or url.hostname or "BABA"


def _frigate_site(rec: dict[str, Any]) -> None:
    # the camera descriptors carry the site's name; a nameless one is its address
    rec["name"] = rec.get("name") or rec["url"]


_RECORD_RULES = {("baba", "sites"): _baba_site, ("frigate", "sites"): _frigate_site}


async def _drop_esphome_node(pool, key: str) -> int:
    # current_state cascades on entity delete
    return int(
        (
            await pool.execute(
                "DELETE FROM entities WHERE adapter = 'esphome' AND device_key = $1", key
            )
        ).split()[-1]
    )


async def _drop_site_cameras(pool, name: str) -> int:
    """Delete the cameras that reported from a removed location, resolved through
    their descriptor's `site` — the only place the location is recorded, since
    entity ids stay flat so that adding a second install migrates nothing.

    A camera descriptor is a JSON document the adapter publishes as a STRING
    value, so `current_state.value` is a jsonb string, not a jsonb object, and
    `value->>'site'` on it is always NULL. That silently matched nothing: removing
    a location left every one of its cameras behind as a ghost tile — the exact
    thing this function exists to prevent. `#>> '{}'` unwraps the string back to
    the document before the field is read."""
    rows = await pool.fetch(
        "SELECT entity_id FROM current_state WHERE capability = 'camera' "
        "AND ((value #>> '{}')::jsonb) ->> 'site' = $1",
        name,
    )
    for r in rows:
        eid = r["entity_id"]
        # the camera device + its zone/scene/person children (`<eid>:…`)
        await pool.execute(
            "DELETE FROM entities WHERE entity_id = $1 OR entity_id LIKE $2", eid, f"{eid}:%"
        )
        await pool.execute(
            "DELETE FROM current_state WHERE entity_id = $1 OR entity_id LIKE $2", eid, f"{eid}:%"
        )
    return len(rows)


async def _record_gone(pool, adapter: str, key: str, rec: dict[str, Any]) -> int:
    """What reported from a record goes with it: a node's fields, a location's
    cameras. Removing a location is the ONLY path that deletes a BABA install's
    entities: the adapter's own roster prune never crosses locations, precisely
    so one house cannot wipe another's."""
    if adapter == "esphome":
        return await _drop_esphome_node(pool, key)
    return await _drop_site_cameras(pool, str(rec.get("name", "") or ""))


class RecordIn(BaseModel):
    """One record's parts. A part left out keeps what is stored; a blank secret
    keeps the stored one too, so an edit never has to know a password."""

    values: dict[str, str] = Field(default_factory=dict)


@router.put("/{adapter}/records/{field}/{key}")
async def save_record(
    adapter: str,
    field: str,
    key: str,
    body: RecordIn,
    request: Request,
    _admin: AuthUser = Depends(require_admin),
) -> dict[str, Any]:
    """Add or edit one record. An unknown key adds a new one; an existing key
    edits it in place, and the adapter picks it up live."""
    f = _records_field(adapter, field)
    records = await _records_raw(request, adapter, f)
    target = next((d for d in records if _record_key(adapter, f, d) == key), None)
    rec = dict(target or {})
    for i in f.items:
        if i.key not in body.values:
            continue
        val = body.values[i.key].strip()
        if val or not i.secret:
            rec[i.key] = val
    if not all(rec.get(i.key) for i in f.items if i.required):
        raise Refusal(400, "record.address_required")
    rule = _RECORD_RULES.get((adapter, field))
    if rule:
        rule(rec)
    if target is None:
        records.append(rec)
    else:
        records[records.index(target)] = rec
    await _save_records(request, adapter, f, records)
    new_key = _record_key(adapter, f, rec)
    # a renamed node re-keys on reconnect; no ghost card may linger under the old one
    if adapter == "esphome" and target is not None and new_key != key:
        await _drop_esphome_node(request.app.state.pool, key)
    return {"key": new_key}


@router.delete("/{adapter}/records/{field}/{key}")
async def remove_record(
    adapter: str, field: str, key: str, request: Request, _admin: AuthUser = Depends(require_admin)
) -> dict[str, Any]:
    """Remove one record and what reported from it, so no ghost tiles linger."""
    f = _records_field(adapter, field)
    records = await _records_raw(request, adapter, f)
    gone = [d for d in records if _record_key(adapter, f, d) == key]
    await _save_records(request, adapter, f, [d for d in records if d not in gone])
    removed = 0
    for rec in gone:
        removed += await _record_gone(request.app.state.pool, adapter, key, rec)
    return {"removed": len(gone), "removed_entities": removed}


async def _esphome_status(request: Request) -> dict[str, Any]:
    """Live per-node liveness from the adapter (connecting/online/offline/error),
    keyed by device_key. Empty if the adapter isn't answering (then the UI shows
    the adapter itself as down rather than guessing per node)."""
    try:
        resp = await request.app.state.bus.nc.request(
            "dida.esphome.ctl", json.dumps({"action": "status"}).encode(), timeout=3
        )
        return json.loads(resp.data).get("nodes", {}) or {}
    except Exception:
        log.debug("esphome node list not answered", exc_info=True)
        return {}


@router.get("/esphome/nodes")
async def esphome_nodes(
    request: Request, _admin: AuthUser = Depends(require_admin)
) -> dict[str, Any]:
    """Each node's live connection by its key, so a node shows WHY it isn't up
    (fail loud, not a silent perpetual 'Connecting…'). The nodes themselves are
    the adapter's `config` records."""
    status = await _esphome_status(request)
    return {
        "nodes": {
            k: {"state": v.get("state"), "code": v.get("code"), "reason": v.get("reason")}
            for k, v in status.items()
            if isinstance(v, dict)
        },
        "adapter_up": bool(status),
    }


async def lift_baba_nats_credentials(pool) -> None:
    """Locations saved before the NATS user and password had fields of their own
    carry them inside `nats_url`, where the editor showed them back in clear. They
    move out once, at boot, byte for byte — nats-py sends the URL's userinfo
    without percent-decoding it, and so must the fields."""
    row = await pool.fetchrow(
        "SELECT value FROM adapter_config WHERE adapter = 'baba' AND key = 'sites'"
    )
    if not row:
        return
    sites = json.loads(decrypt_secret(_adapter_secret(), row["value"]))
    moved: list[str] = []
    for d in sites if isinstance(sites, list) else []:
        if not isinstance(d, dict):
            continue
        u = urlsplit(str(d.get("nats_url", "")))
        if u.username is None:
            continue
        if u.password is None:
            log.warning(
                "baba location %s: a NATS token in the URL has no field to move to — "
                "enter a user and password in Settings → Adapters",
                d.get("name"),
            )
            continue
        d["nats_user"], d["nats_password"] = u.username, u.password
        d["nats_url"] = u._replace(netloc=u.netloc.rpartition("@")[2]).geturl()
        moved.append(str(d.get("name") or u.hostname))
    if moved:
        await pool.execute(
            "UPDATE adapter_config SET value = $1, updated_at = now() WHERE adapter = 'baba' AND key = 'sites'",
            encrypt_secret(_adapter_secret(), json.dumps(sites, indent=2)),
        )
        log.info("baba: NATS credentials moved out of the URL for %s", ", ".join(moved))


async def baba_site_zone_ids(pool) -> None:
    """Locations saved while a site named its zone carry the zone's name; a site
    holds the zone's id. Each name becomes its id once, at boot; a name no zone
    carries is emptied and said in the log."""
    row = await pool.fetchrow(
        "SELECT value FROM adapter_config WHERE adapter = 'baba' AND key = 'sites'"
    )
    if not row:
        return
    sites = json.loads(decrypt_secret(_adapter_secret(), row["value"]))
    named = [
        d
        for d in (sites if isinstance(sites, list) else [])
        if isinstance(d, dict) and d.get("zone") and not str(d["zone"]).isdecimal()
    ]
    if not named:
        return
    ids = {r["name"]: str(r["id"]) for r in await pool.fetch("SELECT id, name FROM zones")}
    for d in named:
        zone = ids.get(str(d["zone"]).strip(), "")
        if zone:
            log.info(
                "baba location %s: zone %s is kept by its id %s", d.get("name"), d["zone"], zone
            )
        else:
            log.warning(
                "baba location %s: no zone is named %s, the location has no zone now",
                d.get("name"),
                d["zone"],
            )
        d["zone"] = zone
    await pool.execute(
        "UPDATE adapter_config SET value = $1, updated_at = now() WHERE adapter = 'baba' AND key = 'sites'",
        encrypt_secret(_adapter_secret(), json.dumps(sites, indent=2)),
    )


# --- Tuya cloud onboarding ----------------------------------------------
# Tuya devices need a per-device local key, only obtainable from the Tuya cloud.
# The user enters their Tuya IoT Platform creds (Settings → Adapters); the adapter
# pulls keys + DP maps and locates each device on the LAN — onboarding is a UI
# flow, not hand key-extraction. Keys stay server-side (adapter → DB, encrypted).
_TUYA_CTL = "dida.tuya.ctl"


async def _tuya_ctl(request: Request, payload: dict[str, Any], wait_s: float) -> dict[str, Any]:
    try:
        resp = await request.app.state.bus.nc.request(
            _TUYA_CTL, json.dumps(payload).encode(), timeout=wait_s
        )
    except Exception as exc:
        log.warning("tuya adapter did not answer: %s", exc)
        raise Refusal(503, "adapter.silent_named", name="Tuya") from exc
    return json.loads(resp.data)


def _tuya_ok(result: dict[str, Any], prefix: str = "Tuya") -> dict[str, Any]:
    if result.get("error"):
        raise Refusal(400, "adapter.refused_named", name=prefix, detail=result["error"])
    return result


@router.get("/tuya/cloud-devices")
async def tuya_cloud_devices(
    request: Request, _admin: AuthUser = Depends(require_admin)
) -> dict[str, Any]:
    """Pull this account's Tuya devices from the cloud + locate them on the LAN.
    Returns a sanitised list (no keys); the adapter caches the full dicts."""
    subnets = await _scan_subnets(request)
    result = await _tuya_ctl(request, {"action": "cloud_devices", "subnets": subnets}, 100)
    if result.get("error") == "no_creds":
        raise Refusal(400, "tuya.credentials_required")
    return _tuya_ok(result, "Tuya cloud")


class TuyaCloudAdd(BaseModel):
    ids: list[str] = Field(default_factory=list)


@router.post("/tuya/cloud-add")
async def tuya_cloud_add(
    body: TuyaCloudAdd, request: Request, _admin: AuthUser = Depends(require_admin)
) -> dict[str, Any]:
    """Persist the chosen fetched devices (by id) to the tuya config; the adapter
    brings them online on its next supervise pass."""
    return _tuya_ok(await _tuya_ctl(request, {"action": "add", "ids": body.ids}, 30))


@router.delete("/tuya/devices/{key}")
async def tuya_remove_device(
    key: str, request: Request, _admin: AuthUser = Depends(require_admin)
) -> dict[str, Any]:
    """Remove one Tuya device (by device_key) from the config + drop its entities."""
    return _tuya_ok(await _tuya_ctl(request, {"action": "remove", "keys": [key]}, 15))


@router.get("/tuya/device-options")
async def tuya_device_options(
    request: Request, _admin: AuthUser = Depends(require_admin)
) -> dict[str, Any]:
    """Per-device options of the local Tuya devices that switch, by device_key."""
    return _tuya_ok(await _tuya_ctl(request, {"action": "options"}, 15))


class TuyaRestore(BaseModel):
    on: bool


@router.put("/tuya/devices/{key}/restore")
async def tuya_set_restore(
    key: str, body: TuyaRestore, request: Request, _admin: AuthUser = Depends(require_admin)
) -> dict[str, Any]:
    """Whether the device gets its pre-outage on/off back when it returns."""
    return _tuya_ok(
        await _tuya_ctl(request, {"action": "set_restore", "key": key, "on": body.on}, 15)
    )


# --- HomeKit pairing (interactive onboarding) ---------------------------
# HomeKit accessories are added by PAIRING (an 8-digit setup code), not by
# editing config — so the API drives the homekit adapter (the HAP controller on
# the LAN) over a NATS request/reply control subject.
_HOMEKIT_CTL = "dida.homekit.ctl"


@router.get("/homekit/discovered")
async def homekit_discovered(
    request: Request, _admin: AuthUser = Depends(require_admin)
) -> dict[str, Any]:
    """Accessories the controller sees on the network, with a `pairable` flag."""
    try:
        resp = await request.app.state.bus.nc.request(
            _HOMEKIT_CTL, json.dumps({"action": "discover"}).encode(), timeout=15
        )
    except Exception as exc:
        log.warning("homekit adapter did not answer: %s", exc)
        raise Refusal(503, "adapter.silent_named", name="HomeKit") from exc
    return json.loads(resp.data)


class HomekitPairIn(BaseModel):
    device_id: str
    pin: str
    name: str = ""


@router.post("/homekit/pair")
async def homekit_pair(
    body: HomekitPairIn, request: Request, _admin: AuthUser = Depends(require_admin)
) -> dict[str, Any]:
    """Pair an accessory by its setup code; the adapter persists it (encrypted)
    and brings it online live."""
    try:
        resp = await request.app.state.bus.nc.request(
            _HOMEKIT_CTL,
            json.dumps(
                {
                    "action": "pair",
                    "device_id": body.device_id,
                    "pin": body.pin,
                    "name": body.name,
                }
            ).encode(),
            timeout=45,
        )
    except Exception as exc:
        log.warning("homekit adapter did not answer: %s", exc)
        raise Refusal(503, "adapter.silent_named", name="HomeKit") from exc
    result = json.loads(resp.data)
    if result.get("error"):
        raise Refusal(400, "adapter.refused", detail=result["error"])
    return result


# --- Android TV connect (ADB / developer mode) -----------------------------
# Android TV boxes (NVIDIA Shield, Google/Sony/Philips TVs) are driven over ADB
# (python-androidtv). Connecting is a one-time key-accept prompt ON the device, so
# the API just asks the adapter (the process on the LAN) to kick a connect; the
# user accepts the "Allow debugging?" dialog on the TV. Same request/reply shape
# as the other adapter control planes.
_ANDROIDTV_CTL = "dida.androidtv.ctl"


async def _androidtv_ctl(
    request: Request, payload: dict[str, Any], timeout_s: float
) -> dict[str, Any]:
    try:
        resp = await request.app.state.bus.nc.request(
            _ANDROIDTV_CTL, json.dumps(payload).encode(), timeout=timeout_s
        )
    except Exception as exc:
        log.warning("androidtv adapter did not answer: %s", exc)
        raise Refusal(503, "adapter.silent_named", name="Android TV") from exc
    result = json.loads(resp.data)
    if result.get("error"):
        raise Refusal(400, "adapter.refused", detail=result["error"])
    return result


@router.get("/androidtv/status")
async def androidtv_status(
    request: Request, _admin: AuthUser = Depends(require_admin)
) -> dict[str, Any]:
    """Whether the box is connected over ADB + the saved host (drives the UI card)."""
    return await _androidtv_ctl(request, {"action": "status"}, 5)


@router.post("/androidtv/connect")
async def androidtv_connect(
    request: Request, _admin: AuthUser = Depends(require_admin)
) -> dict[str, Any]:
    """Kick an immediate ADB (re)connect so the 'Allow debugging?' prompt appears
    on the TV now; the user accepts it there."""
    return await _androidtv_ctl(request, {"action": "connect"}, 10)


# --- Cloudflare tunnel (ingress routes) ---------------------------------
# The cloudflare adapter owns the locally-managed tunnel's config.yml (single
# source of truth). These proxy CRUD over its ingress list through the
# `dida.cloudflare.ctl` control plane. The adapter writes services.conf and waits
# for the host applier to report; a rejected change is rolled back there, so a 200
# here means the ingress really changed. Admin-only — this is the whole homelab.

_CLOUDFLARE_CTL = "dida.cloudflare.ctl"


async def _cloudflare_ctl(
    request: Request, payload: dict[str, Any], timeout_s: float = 35
) -> dict[str, Any]:
    try:
        resp = await request.app.state.bus.nc.request(
            _CLOUDFLARE_CTL, json.dumps(payload).encode(), timeout=timeout_s
        )
    except Exception as exc:
        log.warning("cloudflare adapter did not answer: %s", exc)
        raise Refusal(503, "adapter.silent_named", name="Cloudflare") from exc
    result = json.loads(resp.data)
    if result.get("error"):
        raise Refusal(400, "adapter.refused", detail=result["error"])
    return result


@router.get("/cloudflare/tunnel")
async def cloudflare_tunnel_state(
    request: Request, _admin: AuthUser = Depends(require_admin)
) -> dict[str, Any]:
    """Whether this installation has an ingress, and whether the owner's API
    token is set — what decides if 'create a tunnel' is even offered."""
    return await _cloudflare_ctl(request, {"action": "tunnel_state"}, timeout_s=10)


class TunnelCreateIn(BaseModel):
    name: str


@router.post("/cloudflare/tunnel")
async def cloudflare_tunnel_create(
    body: TunnelCreateIn, request: Request, _admin: AuthUser = Depends(require_admin)
) -> dict[str, Any]:
    """Mint this installation's tunnel on the OWNER's Cloudflare account (their
    token, stored as this adapter's secret) and bring the connectors up."""
    return await _cloudflare_ctl(
        request, {"action": "tunnel_create", "name": body.name.strip()}, timeout_s=60
    )


class CloudflareRoute(BaseModel):
    hostname: str
    service: str
    serve: str = "both"  # both = LAN + WAN | lan = split-DNS only | wan = tunnel only
    opts: list[str] = []  # nochunk — Proxmox' console needs unchunked responses


@router.get("/cloudflare/routes")
async def cloudflare_routes(
    request: Request, _admin: AuthUser = Depends(require_admin)
) -> dict[str, Any]:
    """Every ingress route (hostname → service + flags) from the tunnel config."""
    return await _cloudflare_ctl(request, {"action": "list"}, 10)


@router.post("/cloudflare/routes")
async def cloudflare_add_route(
    body: CloudflareRoute, request: Request, _admin: AuthUser = Depends(require_admin)
) -> dict[str, Any]:
    """Add a route to services.conf; the host applies Caddy, the tunnel, DNS and
    split-DNS, and the reply carries what it did."""
    return await _cloudflare_ctl(request, {"action": "add", **body.model_dump()})


@router.put("/cloudflare/routes/{hostname}")
async def cloudflare_edit_route(
    hostname: str,
    body: CloudflareRoute,
    request: Request,
    _admin: AuthUser = Depends(require_admin),
) -> dict[str, Any]:
    """Edit a route in services.conf; the host re-applies everything downstream."""
    payload = {"action": "edit", **body.model_dump()}
    payload["hostname"] = hostname  # the path is authoritative for which route to edit
    return await _cloudflare_ctl(request, payload)


@router.delete("/cloudflare/routes/{hostname}")
async def cloudflare_remove_route(
    hostname: str, request: Request, _admin: AuthUser = Depends(require_admin)
) -> dict[str, Any]:
    """Remove a route from services.conf. The Caddy vhost and the tunnel rule go with
    it; the DNS record is left, since it is not safe to delete on the strength of one
    absent row."""
    result = await _cloudflare_ctl(request, {"action": "remove", "hostname": hostname})
    # The route's entity mirrors the row that just went away, and the adapter only
    # ever publishes routes that still exist — so without this the entity lingers
    # in the registry forever with nothing left to reconcile it. Deliberately NOT
    # the delete_device path: that writes a removed_devices tombstone, which would
    # make re-adding the same hostname produce a route with no entity.
    #
    # The id comes from the adapter: route entities are keyed by FQDN while this
    # endpoint is given the bare subdomain, and deriving it here would delete nothing.
    eid = result.get("entity_id") or f"cloudflare:{slug(hostname)}"
    pool = request.app.state.pool
    async with pool.acquire() as con, con.transaction():
        await con.execute("DELETE FROM current_state WHERE entity_id = $1", eid)
        await con.execute("DELETE FROM entities WHERE entity_id = $1", eid)
    return result


# --- Zigbee onboarding + mesh diagnostics (over the MQTT adapter's bus) ---------
# The MQTT adapter speaks zigbee2mqtt's bridge API for us, so a device is paired,
# the mesh is mapped, and a node is renamed/removed from DIDA — the z2m console is
# never needed. All admin-only; each maps to one control-channel action.
_MQTT_CTL = "dida.mqtt.ctl"


async def _mqtt_ctl(request: Request, payload: dict[str, Any], timeout_s: float) -> dict[str, Any]:
    try:
        resp = await request.app.state.bus.nc.request(
            _MQTT_CTL, json.dumps(payload).encode(), timeout=timeout_s
        )
    except Exception as exc:
        log.warning("mqtt adapter did not answer: %s", exc)
        raise Refusal(503, "adapter.silent_named", name="MQTT") from exc
    return json.loads(resp.data)


def _raise_on_z2m_error(result: dict[str, Any]) -> dict[str, Any]:
    """A bridge action that z2m refused comes back status=error (+ a reason); a
    transport-level failure came back as our own {error}. Surface both loud."""
    if result.get("error") or result.get("status") == "error":
        if result.get("error"):
            raise Refusal(400, "adapter.refused", detail=result["error"])
        raise Refusal(400, "zigbee.refused")
    return result


class PermitJoinIn(BaseModel):
    on: bool = True
    seconds: int = Field(254, ge=0, le=254)


@router.post("/zigbee/permit-join")
async def zigbee_permit_join(
    body: PermitJoinIn, request: Request, _admin: AuthUser = Depends(require_admin)
) -> dict[str, Any]:
    """Open (or close) the Zigbee pairing window. While it is open, put the new
    device into pairing mode; interview progress arrives on its device timeline."""
    return _raise_on_z2m_error(
        await _mqtt_ctl(
            request, {"action": "permit_join", "on": body.on, "seconds": body.seconds}, 20
        )
    )


class NetworkScanIn(BaseModel):
    routes: bool = False


@router.get("/zigbee/network-map")
async def zigbee_network_map(
    request: Request, _admin: AuthUser = Depends(require_admin)
) -> dict[str, Any]:
    """The last cached mesh map (instant). `scanning` is true while a scan runs;
    `ts_ns` is when the cached map was taken. Kick a fresh scan with POST."""
    return await _mqtt_ctl(request, {"action": "networkmap"}, 5)


@router.post("/zigbee/network-map")
async def zigbee_network_scan(
    body: NetworkScanIn, request: Request, _admin: AuthUser = Depends(require_admin)
) -> dict[str, Any]:
    """Start a mesh scan (slow and disruptive — on demand only) and return at once
    with scanning=true. Poll the GET until `ts_ns` advances."""
    return await _mqtt_ctl(
        request, {"action": "networkmap", "refresh": True, "routes": body.routes}, 5
    )


@router.get("/zigbee/availability")
async def zigbee_availability(
    request: Request, _admin: AuthUser = Depends(require_admin)
) -> dict[str, Any]:
    """Whether zigbee2mqtt's availability feature is on — the signal that turns a
    silent Zigbee device into 'unreachable' in DIDA. null if not yet known."""
    return await _mqtt_ctl(request, {"action": "availability"}, 5)


class AvailabilityIn(BaseModel):
    enabled: bool


@router.post("/zigbee/availability")
async def zigbee_set_availability(
    body: AvailabilityIn, request: Request, _admin: AuthUser = Depends(require_admin)
) -> dict[str, Any]:
    """Turn zigbee2mqtt availability on/off. z2m applies it live (no restart) and
    persists it to its own config — so this is configured from DIDA, not by hand."""
    return _raise_on_z2m_error(
        await _mqtt_ctl(request, {"action": "set_availability", "enabled": body.enabled}, 25)
    )


class RenameIn(BaseModel):
    model_config = {"populate_by_name": True}
    from_: str = Field(alias="from", min_length=1)
    to: str = Field(min_length=1)


@router.post("/zigbee/rename")
async def zigbee_rename(
    body: RenameIn, request: Request, _admin: AuthUser = Depends(require_admin)
) -> dict[str, Any]:
    return _raise_on_z2m_error(
        await _mqtt_ctl(request, {"action": "rename", "from": body.from_, "to": body.to}, 20)
    )


class RemoveIn(BaseModel):
    id: str = Field(min_length=1)
    force: bool = False


@router.post("/zigbee/remove")
async def zigbee_remove(
    body: RemoveIn, request: Request, _admin: AuthUser = Depends(require_admin)
) -> dict[str, Any]:
    """Remove a device from the Zigbee network. `force` deletes it locally even if
    the device can't be reached to leave cleanly (last resort — it may rejoin)."""
    return _raise_on_z2m_error(
        await _mqtt_ctl(request, {"action": "remove", "id": body.id, "force": body.force}, 35)
    )
