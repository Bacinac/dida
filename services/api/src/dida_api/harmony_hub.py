"""The Harmony hub's configuration, read live and edited in DIDA.

The hub (HarmonyNG `hub_daemon`, REST on :8089) is the record of what the Elite
shows: activities, the button mapping and screen settings of each remote slot,
the IR/BT/HTTP devices it drives and their commands, custom icons. This module
reads those documents live and returns them in the hub's own format, untouched,
so a preview can render exactly what the remote will show. The one exception is
the devices' HTTP header values, which are credentials and never leave the api.

An edit does not go to the hub. It is kept as a draft (`harmony_drafts`), one row
per hub document, together with the hub document it was made on: an activity
edited, created (a `new-…` ref until Send) or marked for deletion, a learned IR
command, a slot's mapping or screen settings, a custom icon. The difference
between drafts and the hub is what Send would change.

A Home item (the mapping's "house" list) is known to the hub by its key, label,
icon and hold; what it does (`entity`, `command`) is DIDA's own and lives in
`harmony_house`. A mapping read here carries both, a mapping written to the hub
only the hub's fields, and Send writes the table with it. Send writes the drafts in
the hub's order and only on an explicit request: new activities first (each gets
its hub id, and the drafts naming its temporary ref are rewritten to it),
activity edits, learned commands, mappings, screen settings, icons, deletions
last, then the push to the remotes. A hub document that changed after the edit
was made is a conflict, and Send refuses to overwrite it.

Two actions are not drafts, because they are what a person does at the hub:
trying a command sends it at once, and learning one captures the next IR signal
the hub hears (the result is a draft until Send).

The hub's address is the harmony adapter's own `host`/`port` — one place, read
here as the adapter reads it.
"""
from __future__ import annotations

import base64
import binascii
import hashlib
import json
import logging
import re

import httpx
from dida_core import entity_references, starlark_calls
from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from pydantic import BaseModel, Field

from dida_api.auth import AuthUser, require_admin

log = logging.getLogger("dida.api.harmony_hub")

router = APIRouter(prefix="/harmony/hub", tags=["harmony"])

_TIMEOUT = 10.0
SLOTS = range(1, 7)
KINDS = ("activity", "activity_delete", "command", "mapping", "screen", "icon")
HUB_ENTITY = "harmony:hub"
# Fields the hub rewrites on its own; they are not the user's to diff.
_SCREEN_VOLATILE = ("version", "slot")
ICON_MAX_BYTES = 16 * 1024
_PNG_MAGIC = b"\x89PNG\r\n\x1a\n"
_NEW_REF = re.compile(r"^new-[a-z0-9]{1,16}$")
_ICON_NAME = re.compile(r"^(activity|device|custom)_[A-Za-z0-9_-]{1,48}\.png$")
# The hub sends IR for every device type but these; a device imported from stock
# firmware keeps its own type ("Television", "Amplifier").
_NOT_IR = frozenset({"BT", "HTTP", "TCP", "Combined"})
_COMMAND_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 _+.-]{0,63}$")
_REDACTED = "••••"
# A Home item on the Elite: the hub's fields, and what DIDA does on its press
HOUSE_MAX = 16
HOUSE_COMMANDS = ("turn_on", "toggle")
_HOUSE_HUB_FIELDS = frozenset({"action", "item", "label", "icon", "hold"})
_HOUSE_DIDA_FIELDS = frozenset({"entity", "command"})
_HOUSE_KEY = re.compile(r"^[A-Za-z0-9_-]{1,8}$")
CAPTURE_MAX_S = 30


class HubUnavailable(Exception):
    """The hub is not configured, not reachable, or refused — said out loud."""


class HubRejected(Exception):
    """The hub answered a write with an error."""


# ---- hub client ------------------------------------------------------------

async def hub_address(pool) -> str:
    rows = await pool.fetch(
        "SELECT key, value FROM adapter_config WHERE adapter = 'harmony' AND key IN ('host', 'port')"
    )
    cfg = {r["key"]: (r["value"] or "").strip() for r in rows}
    host = cfg.get("host", "")
    if not host:
        raise HubUnavailable("no hub configured: set the hub's address on the Harmony adapter")
    return f"http://{host}:{cfg.get('port') or '8089'}"


def client(base_url: str) -> httpx.AsyncClient:
    return httpx.AsyncClient(base_url=base_url, timeout=_TIMEOUT)


async def _connect(request: Request) -> httpx.AsyncClient:
    try:
        return client(await hub_address(request.app.state.pool))
    except HubUnavailable as exc:
        raise HTTPException(503, str(exc)) from exc


async def hub_get(http: httpx.AsyncClient, path: str, **params) -> object:
    try:
        resp = await http.get(path, params=params or None)
    except httpx.HTTPError as exc:
        raise HubUnavailable(f"hub did not answer {path}: {exc}") from exc
    if resp.status_code >= 400:
        raise HubUnavailable(f"hub answered {resp.status_code} for {path}")
    try:
        return resp.json()
    except ValueError as exc:
        raise HubUnavailable(f"hub sent no JSON for {path}") from exc


async def hub_bytes(http: httpx.AsyncClient, path: str) -> bytes:
    try:
        resp = await http.get(path)
    except httpx.HTTPError as exc:
        raise HubUnavailable(f"hub did not answer {path}: {exc}") from exc
    if resp.status_code >= 400:
        raise HubUnavailable(f"hub answered {resp.status_code} for {path}")
    return resp.content


async def hub_call(http: httpx.AsyncClient, path: str, body: object, wait_s: float = _TIMEOUT,
                   **params) -> httpx.Response:
    try:
        return await http.post(path, params=params or None, json=body, timeout=wait_s)
    except httpx.HTTPError as exc:
        raise HubUnavailable(f"hub did not answer {path}: {exc}") from exc


def _answer(resp: httpx.Response) -> object:
    try:
        return resp.json()
    except ValueError:
        return None


async def hub_post(http: httpx.AsyncClient, path: str, body: object, **params) -> object:
    resp = await hub_call(http, path, body, **params)
    data = _answer(resp)
    if resp.status_code >= 400 or (isinstance(data, dict) and data.get("ok") is False):
        detail = data.get("error") if isinstance(data, dict) else None
        raise HubRejected(f"hub refused {path}: {resp.status_code} {detail or resp.text[:200]}")
    return data


def _slot(slot: int) -> int:
    if slot not in SLOTS:
        raise HTTPException(422, f"slot must be {SLOTS.start}–{SLOTS.stop - 1}")
    return slot


def _hub_error(exc: Exception) -> HTTPException:
    return HTTPException(502 if isinstance(exc, HubRejected) else 503, str(exc))


# ---- documents, etags, diff ------------------------------------------------

def _canon(doc: object) -> str:
    return json.dumps(doc, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def normalize(kind: str, doc: object) -> object:
    """The part of a hub document that is the user's: the screen settings lose the
    fields the hub stamps on its own."""
    if kind == "screen" and isinstance(doc, dict):
        return {k: v for k, v in doc.items() if k not in _SCREEN_VOLATILE}
    return doc


def etag(kind: str, doc: object) -> str:
    return hashlib.sha256(_canon(normalize(kind, doc)).encode()).hexdigest()[:16]


def changed_paths(old: object, new: object, prefix: str = "") -> list[str]:
    """Dotted paths where `new` differs from `old` (`screen_buttons[2].label`)."""
    if isinstance(old, dict) and isinstance(new, dict):
        out: list[str] = []
        for key in sorted(set(old) | set(new), key=str):
            path = f"{prefix}.{key}" if prefix else str(key)
            if key not in old or key not in new:
                out.append(path)
            else:
                out.extend(changed_paths(old[key], new[key], path))
        return out
    if isinstance(old, list) and isinstance(new, list) and len(old) == len(new):
        out = []
        for i, (a, b) in enumerate(zip(old, new, strict=True)):
            out.extend(changed_paths(a, b, f"{prefix}[{i}]"))
        return out
    return [] if _canon(old) == _canon(new) else [prefix or "."]


def redact_devices(doc: dict) -> dict:
    """The hub's device list with every HTTP header value hidden: a header is how
    the hub authenticates to a service (DIDA's own webhook token among them)."""
    out = json.loads(json.dumps(doc))
    for dev in out.get("devices") or []:
        for header in dev.get("httpHeaders") or []:
            if isinstance(header, dict) and "value" in header:
                header["value"] = _REDACTED
    return out


def _activity(doc: object, aid: str) -> dict | None:
    for act in (doc or {}).get("activities") or []:
        if str(act.get("id")) == aid:
            return act
    return None


def _device(doc: object, did: str) -> dict | None:
    for dev in (doc or {}).get("devices") or []:
        if str(dev.get("id")) == did:
            return dev
    return None


def _command(device: dict | None, name: str) -> dict | None:
    for cmd in (device or {}).get("commands") or []:
        if cmd.get("name") == name:
            return cmd
    return None


def _with_house(doc: object, rows: dict[str, dict]) -> object:
    """The hub's mapping with each Home item's entity and command from DIDA."""
    house = doc.get("house") if isinstance(doc, dict) else None
    if not isinstance(house, list):
        return doc
    return {**doc, "house": [{**it, **rows.get(it.get("item"), {})} if isinstance(it, dict) else it
                             for it in house]}


def _hub_mapping(body: dict) -> dict:
    """What the hub stores of a mapping: Home items without DIDA's fields."""
    house = body.get("house")
    if not isinstance(house, list):
        return body
    return {**body, "house": [{k: v for k, v in it.items() if k in _HOUSE_HUB_FIELDS} for it in house]}


class HubView:
    """The hub's documents read at most once per request."""

    def __init__(self, http: httpx.AsyncClient, pool):
        self.http = http
        self.pool = pool
        self._cache: dict[tuple, object] = {}

    async def get(self, path: str, **params) -> object:
        key = (path, tuple(sorted(params.items())))
        if key not in self._cache:
            self._cache[key] = await hub_get(self.http, path, **params)
        return self._cache[key]

    def forget(self) -> None:
        self._cache.clear()

    async def activities(self) -> dict:
        return await self.get("/api/activities")

    async def devices(self) -> dict:
        return await self.get("/api/devices")

    async def mapping(self, slot: int) -> dict:
        key = ("house", slot)
        if key not in self._cache:
            rows = await self.pool.fetch("SELECT item, entity_id, command FROM harmony_house WHERE slot = $1", slot)
            self._cache[key] = _with_house(await self.get("/api/rf-mapping", slot=slot),
                                           {r["item"]: {"entity": r["entity_id"], "command": r["command"]} for r in rows})
        return self._cache[key]

    async def screen(self, slot: int) -> dict:
        return await self.get("/api/rf/remote-config", slot=slot)

    async def rf(self) -> dict:
        return await self.get("/api/rf/status")

    async def current(self, kind: str, ref: str) -> object:
        """The hub's document a draft row stands against (None: the hub has none)."""
        if kind in ("activity", "activity_delete"):
            return None if _NEW_REF.match(ref) else _activity(await self.activities(), ref)
        if kind == "mapping":
            return await self.mapping(int(ref))
        if kind == "screen":
            return await self.screen(int(ref))
        if kind == "command":
            did, _, name = ref.partition(":")
            return _command(_device(await self.devices(), did), name)
        return None


async def drafts(pool, kind: str | None = None) -> list[dict]:
    rows = await pool.fetch(
        "SELECT kind, ref, body, base, updated_at FROM harmony_drafts "
        "WHERE $1::text IS NULL OR kind = $1 ORDER BY kind, ref",
        kind,
    )
    return [dict(r) for r in rows]


def _conflict(row: dict, current: object) -> bool:
    """Has the hub moved since the draft was made? A created activity, a learned
    command and an icon have nothing on the hub to have moved."""
    if row["kind"] in ("icon", "command") or _NEW_REF.match(row["ref"]):
        return False
    kind = "activity" if row["kind"] == "activity_delete" else row["kind"]
    return row["base"] is None or current is None or etag(kind, row["base"]) != etag(kind, current)


def _label(row: dict) -> str:
    body, kind = row["body"], row["kind"]
    if kind in ("activity", "activity_delete"):
        return str(body.get("name") or row["ref"])
    if kind in ("mapping", "screen"):
        return f"slot {row['ref']}"
    if kind == "command":
        return str(body.get("name") or row["ref"])
    return row["ref"]


def _fields(row: dict, current: object) -> list[str]:
    kind = row["kind"]
    if kind == "icon":
        return ["image"]
    if kind == "activity_delete":
        return ["deleted"]
    if kind == "command":
        return ["raw"] if current is not None else ["new"]
    if kind == "activity" and current is None:
        return ["new"]
    return changed_paths(normalize(kind, current), normalize(kind, row["body"]))


def _set_sources(node: object, found: list[str]) -> None:
    """Activity ids a typed action switches the hub to (`set_source`), at any depth."""
    if isinstance(node, dict):
        if node.get("entity_id") == HUB_ENTITY and node.get("command") == "set_source":
            value = (node.get("args") or {}).get("value")
            if value is not None:
                found.append(str(value))
        for v in node.values():
            _set_sources(v, found)
    elif isinstance(node, list):
        for v in node:
            _set_sources(v, found)


def _source_conditions(conditions: object, found: list[tuple[str, str]]) -> None:
    """Activity ids a rule's conditions compare the hub's source against
    (`(id, op)`), through and/or/not groups."""
    for cond in conditions if isinstance(conditions, list) else []:
        if not isinstance(cond, dict):
            continue
        if cond.get("entity_id") == HUB_ENTITY and cond.get("capability", "source") == "source":
            value = cond.get("value")
            for v in value if isinstance(value, list) else [value]:
                if v is not None:
                    found.append((str(v), cond.get("op") or "=="))
        _source_conditions(cond.get("conditions"), found)


def rule_activity_refs(
    definition: dict,
) -> tuple[list[tuple[str, str]], list[tuple[str, str]], list[str]]:
    """How one rule refers to hub activities: the transitions that trigger it
    (`(id, "to"|"from")`), the conditions on the hub's current activity
    (`(id, op)`), and the activities it switches on, from typed actions and from
    `command("harmony:hub", "source", "set_source", "<id>")` in its script."""
    triggered = []
    for trig in definition.get("triggers") or []:
        if trig.get("entity_id") == HUB_ENTITY and trig.get("capability", "source") == "source":
            triggered += [(str(trig[side]), side) for side in ("to", "from") if trig.get(side) is not None]
    requires: list[tuple[str, str]] = []
    _source_conditions(definition.get("conditions"), requires)
    starts: list[str] = []
    _set_sources(definition.get("actions"), starts)
    for func, eid, args in starlark_calls(definition.get("script") or ""):
        if func == "command" and eid == HUB_ENTITY and len(args) >= 3 and args[1] == "set_source":
            starts.append(args[2])
    return triggered, requires, starts


async def rules_for(pool, aids: list[str]) -> dict[str, dict[str, list[dict]]]:
    """Per activity id, the DIDA rules triggered by switching to it or away from
    it (`triggered`, with `on`: "to"|"from"), the rules whose conditions compare
    the hub's current activity with it (`requires`, with `op`), and the rules that
    switch it on (`starts`). The rules are those whose references name the hub —
    the same reading of a stored rule the orphan check uses."""
    out = {aid: {"triggered": [], "requires": [], "starts": []} for aid in aids}
    if not aids:
        return out
    rows = await pool.fetch(
        "SELECT id, name, enabled, definition FROM automations "
        "WHERE strpos(definition::text, $1) > 0 ORDER BY id",
        HUB_ENTITY,
    )
    for r in rows:
        if HUB_ENTITY not in entity_references(r["definition"]):
            continue
        rule = {"id": r["id"], "name": r["name"], "enabled": r["enabled"]}
        triggered, requires, starts = rule_activity_refs(r["definition"])
        for aid, side in triggered:
            if aid in out:
                out[aid]["triggered"].append({**rule, "on": side})
        for aid, op in dict.fromkeys(requires):
            if aid in out:
                out[aid]["requires"].append({**rule, "op": op})
        for aid in dict.fromkeys(starts):
            if aid in out:
                out[aid]["starts"].append(rule)
    return out


async def diff(pool, hub: HubView) -> dict:
    """Every draft against the hub as it is now."""
    rows = await drafts(pool)
    gone = [r["ref"] for r in rows if r["kind"] == "activity_delete"]
    rules = await rules_for(pool, gone)
    items = []
    for row in rows:
        current = await hub.current(row["kind"], row["ref"])
        item = {
            "kind": row["kind"], "ref": row["ref"], "label": _label(row),
            "status": "conflict" if _conflict(row, current) else "changed",
            "fields": _fields(row, current), "updated_at": row["updated_at"].isoformat(),
        }
        if row["kind"] == "activity_delete":
            item["rules"] = rules[row["ref"]]
        items.append(item)
    return {
        "changes": len(items),
        "conflicts": sum(1 for i in items if i["status"] == "conflict"),
        "sync_pending": bool((await hub.rf()).get("sync_pending")),
        "items": items,
    }


# ---- validation ------------------------------------------------------------

def _check_actions(buttons: dict, where: str, device_ids: set[str]) -> None:
    for key, action in buttons.items():
        if key == "screen_buttons":
            if not isinstance(action, list):
                raise HTTPException(422, f"{where}.screen_buttons must be a list")
            for i, item in enumerate(action):
                _check_action(item, f"{where}.screen_buttons[{i}]", device_ids)
                if not isinstance(item.get("label"), str) or not item["label"].strip():
                    raise HTTPException(422, f"{where}.screen_buttons[{i}] needs a label")
        else:
            _check_action(action, f"{where}.{key}", device_ids)


def _check_action(action: object, where: str, device_ids: set[str]) -> None:
    if not isinstance(action, dict):
        raise HTTPException(422, f"{where} must be an object")
    if action.get("action") == "device_cmd":
        if not isinstance(action.get("deviceId"), str):
            raise HTTPException(422, f"{where}: a device id is a string, not {action.get('deviceId')!r}")
        if action["deviceId"] not in device_ids:
            raise HTTPException(422, f"{where}: the hub has no device {action.get('deviceId')!r}")
        if not isinstance(action.get("command"), str) or not action["command"]:
            raise HTTPException(422, f"{where}: a device command needs its command")


def _check_activity(body: dict, ref: str, device_ids: set[str]) -> None:
    if _NEW_REF.match(ref):
        if body.get("id") not in (None, ref):
            raise HTTPException(422, "a new activity gets its id from the hub; leave it out")
    elif str(body.get("id")) != ref:
        raise HTTPException(422, "the activity's id must match the path")
    if not isinstance(body.get("name"), str) or not body["name"].strip():
        raise HTTPException(422, "an activity needs a name")
    for did in body.get("deviceIds") or []:
        if not isinstance(did, str):
            raise HTTPException(422, f"deviceIds: a device id is a string, not {did!r}")
        if did not in device_ids:
            raise HTTPException(422, f"deviceIds: the hub has no device {did!r}")
    for seq in ("startSequence", "stopSequence"):
        steps = body.get(seq, [])
        if not isinstance(steps, list) or not all(isinstance(s, dict) for s in steps):
            raise HTTPException(422, f"{seq} must be a list of steps")
        for i, step in enumerate(steps):
            if "deviceId" not in step:
                continue
            if not isinstance(step["deviceId"], str):
                raise HTTPException(422, f"{seq}[{i}]: a device id is a string, not {step['deviceId']!r}")
            if step["deviceId"] not in device_ids:
                raise HTTPException(422, f"{seq}[{i}]: the hub has no device {step['deviceId']!r}")


async def _check_house(pool, house: object) -> None:
    if house is None:
        return
    if not isinstance(house, list):
        raise HTTPException(422, "house must be a list")
    if len(house) > HOUSE_MAX:
        raise HTTPException(422, f"house: at most {HOUSE_MAX} items")
    switchable = {r["entity_id"] for r in await pool.fetch(
        "SELECT entity_id FROM entities WHERE capabilities ? 'on_off'")}
    seen: set[str] = set()
    for i, it in enumerate(house):
        where = f"house[{i}]"
        if not isinstance(it, dict):
            raise HTTPException(422, f"{where} must be an object")
        extra = sorted(set(it) - _HOUSE_HUB_FIELDS - _HOUSE_DIDA_FIELDS)
        if extra:
            raise HTTPException(422, f"{where}: {extra[0]} is not a field of a Home item")
        if it.get("action") != "dida_event":
            raise HTTPException(422, f"{where}: action must be dida_event")
        key = it.get("item")
        if not isinstance(key, str) or not _HOUSE_KEY.match(key):
            raise HTTPException(422, f"{where}: item must be 1 to 8 letters, digits, - or _")
        if key in seen:
            raise HTTPException(422, f"{where}: item {key} is used twice")
        seen.add(key)
        if not isinstance(it.get("label"), str) or not it["label"].strip():
            raise HTTPException(422, f"{where} needs a label")
        if "icon" in it and not isinstance(it["icon"], str):
            raise HTTPException(422, f"{where}: icon must be a string")
        if "hold" in it and not isinstance(it["hold"], bool):
            raise HTTPException(422, f"{where}: hold must be true or false")
        if it.get("entity") not in switchable:
            raise HTTPException(422, f"{where}: DIDA has no switchable entity {it.get('entity')!r}")
        if it.get("command") not in HOUSE_COMMANDS:
            raise HTTPException(422, f"{where}: command must be turn_on or toggle")


async def validate(pool, hub: HubView, kind: str, ref: str, body: dict) -> None:
    """A draft the hub would store as-is must name what the hub has (or what a
    draft creates): a mapping is written to the Elite verbatim, so a dangling
    device id becomes a dead key."""
    if kind == "screen":
        return
    devs = {str(d.get("id")) for d in (await hub.devices()).get("devices") or []}
    if kind == "activity":
        _check_activity(body, ref, devs)
        return
    acts = {str(a.get("id")) for a in (await hub.activities()).get("activities") or []}
    acts |= {r["ref"] for r in await drafts(pool, "activity") if _NEW_REF.match(r["ref"])}
    for section, known in (("activities", acts), ("devices", devs)):
        part = body.get(section)
        if not isinstance(part, dict):
            raise HTTPException(422, f"a mapping needs an object '{section}'")
        for key, buttons in part.items():
            if key not in known:
                raise HTTPException(422, f"{section}.{key}: the hub has no such id")
            if not isinstance(buttons, dict):
                raise HTTPException(422, f"{section}.{key} must be an object")
            _check_actions(buttons, f"{section}.{key}", devs)
    await _check_house(pool, body.get("house"))


# ---- send ------------------------------------------------------------------

def _step(row: dict) -> int:
    kind = row["kind"]
    if kind == "activity":
        return 0 if _NEW_REF.match(row["ref"]) else 1
    return {"command": 2, "mapping": 3, "screen": 4, "icon": 5, "activity_delete": 6}[kind]


def _icon_post(ref: str, body: dict) -> dict:
    kind, _, rest = ref.partition("_")
    return {"type": kind, "id": rest[:-4], "image_base64": body["image_base64"]}


async def _point_activity_at_icon(http: httpx.AsyncClient, ref: str) -> None:
    """The hub pushes an uploaded activity icon to the remotes only when the
    activity's icon names its file (rf_config_push.c looks up icon, name, then
    <id>.png): activity_8.png reaches the Elite once activity 8 says "activity_8"."""
    kind, _, rest = ref.partition("_")
    if kind != "activity":
        return
    act = _activity(await hub_get(http, "/api/activities"), rest[:-4])
    if act is None:
        raise HubRejected(f"the hub has no activity for icon {ref}")
    if act.get("icon") != ref[:-4]:
        await hub_post(http, "/api/activity-save", {**act, "icon": ref[:-4]})


def _next_activity_id(acts: dict) -> str:
    ids = [int(a["id"]) for a in acts.get("activities") or [] if str(a.get("id", "")).isdigit()]
    return str(max(ids, default=0) + 1)


async def _adopt_id(pool, tmp: str, aid: str) -> None:
    """A created activity's drafts follow it from its temporary ref to its hub id."""
    async with pool.acquire() as conn, conn.transaction():
        await conn.execute("DELETE FROM harmony_drafts WHERE kind = 'activity' AND ref = $1", tmp)
        for row in await conn.fetch("SELECT ref, body FROM harmony_drafts WHERE kind = 'mapping'"):
            body = row["body"]
            if tmp in (body.get("activities") or {}):
                body["activities"][aid] = body["activities"].pop(tmp)
                await conn.execute(
                    "UPDATE harmony_drafts SET body = $2 WHERE kind = 'mapping' AND ref = $1", row["ref"], body
                )
        await conn.execute(
            "UPDATE harmony_drafts SET ref = $2 WHERE kind = 'icon' AND ref = $1",
            f"activity_{tmp}.png", f"activity_{aid}.png",
        )


async def _forget_new(pool, tmp: str) -> None:
    """A new activity discarded before Send takes its buttons and icon with it."""
    async with pool.acquire() as conn, conn.transaction():
        for row in await conn.fetch("SELECT ref, body FROM harmony_drafts WHERE kind = 'mapping'"):
            body = row["body"]
            if tmp in (body.get("activities") or {}):
                del body["activities"][tmp]
                await conn.execute(
                    "UPDATE harmony_drafts SET body = $2 WHERE kind = 'mapping' AND ref = $1", row["ref"], body
                )
        await conn.execute("DELETE FROM harmony_drafts WHERE kind = 'icon' AND ref = $1", f"activity_{tmp}.png")


async def _write_mapping(pool, http: httpx.AsyncClient, slot: int, body: dict) -> None:
    """The Home items' meaning goes in before the hub gets their keys and the items
    the hub no longer has leave after, so a press never finds its key unknown."""
    house = [it for it in body.get("house") or [] if isinstance(it, dict)]
    async with pool.acquire() as conn, conn.transaction():
        for it in house:
            await conn.execute(
                "INSERT INTO harmony_house (slot, item, entity_id, command) VALUES ($1, $2, $3, $4) "
                "ON CONFLICT (slot, item) DO UPDATE SET entity_id = EXCLUDED.entity_id, command = EXCLUDED.command",
                slot, it["item"], it["entity"], it["command"],
            )
    await hub_post(http, "/api/rf-mapping-save", _hub_mapping(body), slot=slot)
    await pool.execute("DELETE FROM harmony_house WHERE slot = $1 AND NOT (item = ANY($2::text[]))",
                       slot, [it["item"] for it in house])


async def _write(pool, http: httpx.AsyncClient, row: dict) -> None:
    kind, ref, body = row["kind"], row["ref"], row["body"]
    if kind == "activity":
        await hub_post(http, "/api/activity-save", body)
    elif kind == "command":
        await hub_post(http, "/api/command-save", body)
    elif kind == "mapping":
        await _write_mapping(pool, http, int(ref), body)
    elif kind == "screen":
        await hub_post(http, "/api/rf/remote-config", {**body, "slot": int(ref)}, slot=int(ref))
    elif kind == "icon":
        await hub_post(http, "/api/custom-icons", _icon_post(ref, body))
        await _point_activity_at_icon(http, ref)
    else:
        await hub_post(http, "/api/activity-delete", {"id": ref})


async def send(pool, http: httpx.AsyncClient) -> dict:
    """Write every draft to the hub in the hub's order, then push to the remotes.
    A draft leaves the table as soon as the hub has accepted it, so a failure
    half-way leaves exactly the unsent ones. With no drafts but a hub still
    waiting to sync (a push that failed earlier), only the push runs."""
    hub = HubView(http, pool)
    rows = await drafts(pool)
    for row in rows:
        if _conflict(row, await hub.current(row["kind"], row["ref"])):
            raise HTTPException(409, f"{row['kind']} {_label(row)} changed on the hub since it was edited")
    rf = await hub.rf()
    if not rows and not rf.get("sync_pending"):
        return {"sent": [], "pushed": False}
    if (rf.get("ota") or {}).get("in_progress"):
        raise HTTPException(409, "the hub is updating a remote; send again when it has finished")
    sent = []
    for row in sorted((r for r in rows if _step(r) == 0), key=lambda r: r["ref"]):
        aid = _next_activity_id(await hub.activities())
        await hub_post(http, "/api/activity-save", {**row["body"], "id": aid})
        hub.forget()
        if _activity(await hub.activities(), aid) is None:
            raise HTTPException(502, f"the hub did not create activity {_label(row)}")
        await _adopt_id(pool, row["ref"], aid)
        sent.append({"kind": "activity", "ref": row["ref"], "id": aid})
        log.info("harmony: created activity %s as %s on the hub", row["ref"], aid)
    for row in sorted(await drafts(pool), key=lambda r: (_step(r), r["ref"])):
        await _write(pool, http, row)
        await pool.execute("DELETE FROM harmony_drafts WHERE kind = $1 AND ref = $2", row["kind"], row["ref"])
        sent.append({"kind": row["kind"], "ref": row["ref"]})
        log.info("harmony: sent %s %s to the hub", row["kind"], row["ref"])
    result = await hub_post(http, "/api/rf/push-config", {})
    log.info("harmony: push to the remotes started (%d documents)", len(sent))
    return {"sent": sent, "pushed": True, "push": result}


# The stock icon tree changes only with the hub's firmware, so it is kept per hub
# and firmware version: a page load costs the hub one /api/status, not 2 MB.
_archive: dict[str, object] = {}


async def icon_archive(http: httpx.AsyncClient) -> tuple[str, bytes]:
    status = await hub_get(http, "/api/status")
    version = status.get("version") if isinstance(status, dict) else None
    key = f"{http.base_url}|{version}"
    if not version or _archive.get("key") != key:
        try:
            resp = await http.get("/api/icons/archive", timeout=60.0)
        except httpx.HTTPError as exc:
            raise HubUnavailable(f"hub did not answer /api/icons/archive: {exc}") from exc
        if resp.status_code != 200 or resp.content[:2] != b"\x1f\x8b":
            raise HubUnavailable(f"hub sent no icon archive ({resp.status_code} for /api/icons/archive)")
        tag = '"' + hashlib.sha256(resp.content).hexdigest()[:32] + '"'
        _archive.clear()
        _archive.update(key=key, etag=tag, body=resp.content)
    return _archive["etag"], _archive["body"]


# ---- routes: reads ---------------------------------------------------------

async def _view(request: Request, read):
    async with await _connect(request) as http:
        try:
            return await read(HubView(http, request.app.state.pool))
        except HubUnavailable as exc:
            raise _hub_error(exc) from exc


@router.get("/status")
async def hub_status(request: Request, _admin: AuthUser = Depends(require_admin)) -> dict:
    """The hub (`/api/status`) and its remotes (`/api/rf/status`), as the hub says,
    plus how many drafts wait to be sent."""
    async def read(hub: HubView):
        return await hub.get("/api/status"), await hub.rf()
    status, rf = await _view(request, read)
    count = await request.app.state.pool.fetchval("SELECT count(*) FROM harmony_drafts")
    return {"hub": status, "rf": rf, "changes": count}


@router.get("/activities")
async def hub_activities(request: Request, _admin: AuthUser = Depends(require_admin)) -> dict:
    """The hub's activities, the drafts over them (edits and new ones by ref),
    those marked for deletion, and the DIDA rules naming each activity."""
    pool = request.app.state.pool
    hub = await _view(request, lambda h: h.activities())
    current = {str(a.get("id")): a for a in hub.get("activities") or []}
    edits = await drafts(pool, "activity")
    deletes = await drafts(pool, "activity_delete")
    return {
        "hub": hub,
        "etags": {aid: etag("activity", act) for aid, act in current.items()},
        "drafts": {r["ref"]: r["body"] for r in edits},
        "deleted": [r["ref"] for r in deletes],
        "conflicts": [r["ref"] for r in edits + deletes if _conflict(r, current.get(r["ref"]))],
        "rules": await rules_for(pool, list(current)),
    }


async def _slot_document(request: Request, kind: str, slot: int) -> dict:
    _slot(slot)
    hub = await _view(request, lambda h: h.mapping(slot) if kind == "mapping" else h.screen(slot))
    row = await request.app.state.pool.fetchrow(
        "SELECT body, base FROM harmony_drafts WHERE kind = $1 AND ref = $2", kind, str(slot)
    )
    return {
        "slot": slot,
        "hub": hub,
        "etag": etag(kind, hub),
        "draft": row["body"] if row else None,
        "conflict": bool(row) and _conflict({"kind": kind, "ref": str(slot), **dict(row)}, hub),
    }


@router.get("/mapping")
async def hub_mapping(request: Request, slot: int = Query(1), _admin: AuthUser = Depends(require_admin)) -> dict:
    """A slot's buttons per activity and device (`/api/rf-mapping`)."""
    return await _slot_document(request, "mapping", slot)


@router.get("/screen")
async def hub_screen(request: Request, slot: int = Query(1), _admin: AuthUser = Depends(require_admin)) -> dict:
    """A slot's screen settings (`/api/rf/remote-config`)."""
    return await _slot_document(request, "screen", slot)


@router.get("/devices")
async def hub_devices(request: Request, _admin: AuthUser = Depends(require_admin)) -> dict:
    """The devices the hub drives (IR, BT, HTTP) with their commands, and the
    learned commands waiting to be sent."""
    hub = await _view(request, lambda h: h.devices())
    rows = await drafts(request.app.state.pool, "command")
    return {"hub": redact_devices(hub),
            "learned": [{"ref": r["ref"], **r["body"]} for r in rows]}


@router.get("/icons/archive")
async def hub_icon_archive(request: Request, _admin: AuthUser = Depends(require_admin)) -> Response:
    """The hub's stock icons (tar.gz) for the screen preview: the browser does not
    reach the hub itself."""
    tag, body = await _view(request, lambda h: icon_archive(h.http))
    if request.headers.get("if-none-match") == tag:
        return Response(status_code=304, headers={"ETag": tag})
    return Response(body, media_type="application/gzip", headers={"ETag": tag, "Cache-Control": "private, no-cache"})


@router.get("/icons")
async def hub_icons(request: Request, _admin: AuthUser = Depends(require_admin)) -> dict:
    """Custom icons on the hub, and those waiting to be sent, with the images the
    screen preview draws (base64 by file name; a draft replaces the hub's file)."""
    async def read(hub: HubView):
        listed = await hub.get("/api/custom-icons")
        images = {i["filename"]: base64.b64encode(await hub_bytes(hub.http, i["url"])).decode() for i in listed or []}
        return listed, images
    hub, images = await _view(request, read)
    rows = await drafts(request.app.state.pool, "icon")
    images.update({r["ref"]: r["body"]["image_base64"] for r in rows})
    return {"hub": hub, "drafts": [r["ref"] for r in rows], "images": images}


@router.get("/diff")
async def hub_diff(request: Request, _admin: AuthUser = Depends(require_admin)) -> dict:
    """What Send would change, per document, with the changed fields; a deletion
    names the rules that still refer to the activity."""
    return await _view(request, lambda h: diff(request.app.state.pool, h))


# ---- routes: drafts --------------------------------------------------------

class DraftIn(BaseModel):
    etag: str | None = Field(None, max_length=64)
    body: dict | None = None


class IconIn(BaseModel):
    image_base64: str = Field(..., min_length=1, max_length=ICON_MAX_BYTES * 2)


async def _store_draft(pool, kind: str, ref: str, body: dict, base: object, user: AuthUser) -> None:
    await pool.execute(
        "INSERT INTO harmony_drafts (kind, ref, body, base, updated_by) VALUES ($1, $2, $3, $4, $5) "
        "ON CONFLICT (kind, ref) DO UPDATE SET body = EXCLUDED.body, base = EXCLUDED.base, "
        "updated_at = now(), updated_by = EXCLUDED.updated_by",
        kind, ref, body, base, user.id,
    )


async def _put(request: Request, user: AuthUser, kind: str, ref: str, draft: DraftIn) -> dict:
    """Keep an edited hub document. `etag` is the one the edit was made on; a hub
    that has moved since is refused, so nobody edits over a change unseen. A
    draft equal to the hub is no change and leaves the table. A new activity
    (`new-…`) has nothing on the hub to stand against."""
    pool = request.app.state.pool
    if draft.body is None:
        raise HTTPException(422, "body is required")
    new = kind == "activity" and bool(_NEW_REF.match(ref))

    async def check(hub: HubView):
        current = None if new else await hub.current(kind, ref)
        if not new:
            if current is None:
                raise HTTPException(404, f"the hub has no {kind} {ref}")
            if etag(kind, current) != draft.etag:
                raise HTTPException(409, f"the hub's {kind} {ref} changed since it was loaded")
        await validate(pool, hub, kind, ref, draft.body)
        return current

    current = await _view(request, check)
    if not new and not changed_paths(normalize(kind, current), normalize(kind, draft.body)):
        await pool.execute("DELETE FROM harmony_drafts WHERE kind = $1 AND ref = $2", kind, ref)
        return {"kind": kind, "ref": ref, "changed": False}
    await _store_draft(pool, kind, ref, draft.body, current, user)
    return {"kind": kind, "ref": ref, "changed": True}


@router.put("/draft/activity/{ref}")
async def put_activity(ref: str, draft: DraftIn, request: Request,
                       user: AuthUser = Depends(require_admin)) -> dict:
    """An activity edited (`ref` = its hub id) or created (`ref` = `new-<a–z0–9>`)."""
    return await _put(request, user, "activity", ref, draft)


@router.put("/draft/activity-delete/{aid}")
async def put_activity_delete(aid: str, draft: DraftIn, request: Request,
                              user: AuthUser = Depends(require_admin)) -> dict:
    """Mark a hub activity for deletion; Send deletes it last. A new one that was
    never sent is simply discarded."""
    pool = request.app.state.pool
    if _NEW_REF.match(aid):
        raise HTTPException(422, "a new activity is discarded, not deleted: DELETE /draft/activity/" + aid)

    async def check(hub: HubView):
        current = await hub.current("activity", aid)
        if current is None:
            raise HTTPException(404, f"the hub has no activity {aid}")
        if etag("activity", current) != draft.etag:
            raise HTTPException(409, f"the hub's activity {aid} changed since it was loaded")
        return current

    current = await _view(request, check)
    await pool.execute("DELETE FROM harmony_drafts WHERE kind = 'activity' AND ref = $1", aid)
    await _store_draft(pool, "activity_delete", aid, {"id": aid, "name": current.get("name")}, current, user)
    return {"kind": "activity_delete", "ref": aid, "changed": True,
            "rules": (await rules_for(pool, [aid]))[aid]}


@router.put("/draft/mapping/{slot}")
async def put_mapping(slot: int, draft: DraftIn, request: Request,
                      user: AuthUser = Depends(require_admin)) -> dict:
    return await _put(request, user, "mapping", str(_slot(slot)), draft)


@router.put("/draft/screen/{slot}")
async def put_screen(slot: int, draft: DraftIn, request: Request,
                     user: AuthUser = Depends(require_admin)) -> dict:
    return await _put(request, user, "screen", str(_slot(slot)), draft)


@router.put("/draft/icon/{name}")
async def put_icon(name: str, icon: IconIn, request: Request,
                   user: AuthUser = Depends(require_admin)) -> dict:
    """A custom icon: a PNG of at most 16 KB (what the Elite takes over RF), named
    `activity_<id>.png`, `device_<id>.png` or `custom_<name>.png` as the hub
    files it; a new activity's icon uses its `new-…` ref as the id."""
    if not _ICON_NAME.match(name):
        raise HTTPException(422, "icon name must be activity_<id>.png, device_<id>.png or custom_<name>.png")
    try:
        png = base64.b64decode(icon.image_base64, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise HTTPException(422, "image_base64 is not base64") from exc
    if not png.startswith(_PNG_MAGIC):
        raise HTTPException(422, "the Elite shows PNG only")
    if len(png) > ICON_MAX_BYTES:
        raise HTTPException(422, f"icon is {len(png)} bytes; the Elite takes at most {ICON_MAX_BYTES}")
    await _store_draft(request.app.state.pool, "icon", name, {"image_base64": icon.image_base64}, None, user)
    return {"kind": "icon", "ref": name, "changed": True}


@router.delete("/draft/{kind}/{ref}")
async def discard_draft(kind: str, ref: str, request: Request,
                        _admin: AuthUser = Depends(require_admin)) -> dict:
    kind = kind.replace("-", "_")
    if kind not in KINDS:
        raise HTTPException(404, "unknown draft kind")
    pool = request.app.state.pool
    gone = await pool.fetchval(
        "DELETE FROM harmony_drafts WHERE kind = $1 AND ref = $2 RETURNING ref", kind, ref
    )
    if gone is None:
        raise HTTPException(404, "no such draft")
    if kind == "activity" and _NEW_REF.match(ref):
        await _forget_new(pool, ref)
    return {"kind": kind, "ref": ref, "discarded": True}


@router.delete("/draft")
async def discard_all(request: Request, _admin: AuthUser = Depends(require_admin)) -> dict:
    n = await request.app.state.pool.fetchval(
        "WITH d AS (DELETE FROM harmony_drafts RETURNING 1) SELECT count(*) FROM d"
    )
    return {"discarded": n}


# ---- routes: actions at the hub --------------------------------------------

class TryIn(BaseModel):
    command: str = Field(..., min_length=1, max_length=64)
    learned: bool = False


class LearnIn(BaseModel):
    name: str = Field(..., min_length=1, max_length=64)
    timeout: int = Field(10, ge=1, le=CAPTURE_MAX_S)


@router.post("/devices/{did}/try")
async def try_command(did: str, body: TryIn, request: Request,
                      admin: AuthUser = Depends(require_admin)) -> dict:
    """Send one command of a device now, as a press of the remote would. A
    learned command not yet sent is played from its captured code."""
    pool = request.app.state.pool
    payload: dict = {"deviceId": did, "command": body.command}
    if body.learned:
        row = await pool.fetchrow(
            "SELECT body FROM harmony_drafts WHERE kind = 'command' AND ref = $1", f"{did}:{body.command}"
        )
        if row is None:
            raise HTTPException(404, f"no learned command {body.command!r} for device {did}")
        payload["raw"] = row["body"]["raw"]

    async def act(hub: HubView):
        device = _device(await hub.devices(), did)
        if device is None:
            raise HTTPException(404, f"the hub has no device {did}")
        if not body.learned and _command(device, body.command) is None:
            raise HTTPException(404, f"{device.get('name')} has no command {body.command!r}")
        return await hub_post(hub.http, "/api/ir-send", payload)

    try:
        result = await _view(request, act)
    except HubRejected as exc:
        raise _hub_error(exc) from exc
    log.info("harmony: %s tried %s on device %s", admin.username, body.command, did)
    return {"ok": True, "hub": result}


@router.post("/devices/{did}/learn")
async def learn_command(did: str, body: LearnIn, request: Request,
                        user: AuthUser = Depends(require_admin)) -> dict:
    """Capture the next IR signal the hub hears (point the original remote at it
    and press) as a command of an IR device. The capture is a draft until Send."""
    if not _COMMAND_NAME.match(body.name):
        raise HTTPException(422, "a command name is letters, digits, space and _ + . -")
    pool = request.app.state.pool

    async def capture(hub: HubView):
        device = _device(await hub.devices(), did)
        if device is None:
            raise HTTPException(404, f"the hub has no device {did}")
        if device.get("type") in _NOT_IR:
            raise HTTPException(422, f"{device.get('name')} is not an IR device")
        resp = await hub_call(hub.http, "/api/capture", {"timeout": body.timeout}, wait_s=body.timeout + 5)
        data = _answer(resp)
        detail = (data or {}).get("error") if isinstance(data, dict) else None
        if resp.status_code in (408, 409):
            raise HTTPException(resp.status_code, detail or "no IR signal received")
        if resp.status_code >= 400 or not isinstance(data, dict) or not data.get("raw"):
            raise HTTPException(502, f"hub capture failed: {resp.status_code} {detail or resp.text[:200]}")
        return data

    data = await _view(request, capture)
    ref = f"{did}:{body.name}"
    await _store_draft(pool, "command", ref, {"deviceId": did, "name": body.name, "raw": data["raw"]}, None, user)
    return {
        "kind": "command", "ref": ref, "changed": True,
        "capture": {k: data.get(k) for k in ("carrier_hz", "pulses", "duration_us", "frames")},
    }


@router.post("/send")
async def hub_send(request: Request, admin: AuthUser = Depends(require_admin)) -> dict:
    """Send the drafts to the hub and push them to the remotes. Only ever on the
    user's request; nothing in DIDA calls this by itself."""
    async with await _connect(request) as http:
        try:
            result = await send(request.app.state.pool, http)
        except (HubUnavailable, HubRejected) as exc:
            raise _hub_error(exc) from exc
    log.info("harmony: send by %s: %s", admin.username, result.get("sent"))
    return result
