"""The records of an adapter (Frigate and BABA locations, ESPHome nodes) in the demo.

A record's non-secret parts are an address, a user and a name typed by hand, so
no pattern list can tell a private one from a harmless one. The recording
therefore keeps none of them: `stand_in_records` rebuilds every records field of
`/adapters` from the already anonymised devices, and `record_leaks` lets through
only what that rebuild writes.
"""

from __future__ import annotations

import json
import re
from typing import Any
from urllib.parse import urlsplit

DEMO_USER = "demo"
_ADDRESS = re.compile(r"(?:^|_)(?:url|host|go2rtc)$")
_USER = re.compile(r"(?:^|_)user$")


def site_key(name: str) -> str:
    """The UI's siteKey: the record key a camera's `site` label points at."""
    return re.sub(r"[^a-z0-9_-]+", "_", name.strip().lower()).strip("_")


def _address(item: str, adapter: str, n: int) -> str:
    host = f"{adapter}-{n}.example"
    if item == "host":
        return host
    if item == "nats_url":
        return f"nats://{host}:4222"
    return f"https://{host}"


def _record(field: dict[str, Any], key: str, name: str, adapter: str, n: int) -> dict[str, Any]:
    values: dict[str, str] = {}
    for item in field.get("items") or []:
        k = item["key"]
        if item.get("secret"):
            continue
        values[k] = (
            name
            if k == "name"
            else _address(k, adapter, n)
            if _ADDRESS.search(k)
            else DEMO_USER
            if _USER.search(k)
            else ""
        )
    return {
        "key": key,
        "values": values,
        "set": [i["key"] for i in field.get("items") or [] if i.get("secret")],
    }


def _camera_sites(fixtures: dict[str, Any], adapter: str) -> list[str]:
    sites: set[str] = set()
    for row in fixtures.get("/state") or []:
        if (
            not str(row.get("entity_id", "")).startswith(f"{adapter}:")
            or row.get("capability") != "camera"
        ):
            continue
        try:
            site = json.loads(row.get("value") or "{}").get("site")
        except (TypeError, ValueError):
            continue
        if site:
            sites.add(site)
    return sorted(sites)


def _nodes(fixtures: dict[str, Any], adapter: str) -> list[str]:
    return sorted(
        {
            e.get("device_key") or e["entity_id"]
            for e in fixtures.get("/entities") or []
            if e.get("adapter") == adapter
        }
    )


def stand_in_records(fixtures: dict[str, Any]) -> int:
    """Replace every recorded record with a stand-in; at least one per field, so
    the demo draws the records UI even when the recorded house has none."""
    made = 0
    for cfg in fixtures.get("/adapters") or []:
        adapter = cfg.get("adapter", "")
        for field in cfg.get("fields") or []:
            if field.get("type") != "records":
                continue
            if any(i.get("key") == "host" for i in field.get("items") or []):
                keys = _nodes(fixtures, adapter) or ["node"]
                field["records"] = [
                    _record(field, k, "", adapter, n) for n, k in enumerate(keys, 1)
                ]
            else:
                names = _camera_sites(fixtures, adapter) or ["Home"]
                field["records"] = [
                    _record(field, site_key(s), s, adapter, n) for n, s in enumerate(names, 1)
                ]
            made += len(field["records"])
    return made


def _stand_in_address(value: str) -> bool:
    host = urlsplit(value).hostname if "://" in value else value
    return bool(host) and host.endswith(".example")


def record_leaks(fixtures: dict[str, Any]) -> set[str]:
    """Every record value `stand_in_records` would not have written. A name is
    left to the gate's person and place patterns, like every other name."""
    found: set[str] = set()
    for cfg in fixtures.get("/adapters") or []:
        for field in cfg.get("fields") or []:
            if field.get("type") != "records":
                continue
            for rec in field.get("records") or []:
                for k, v in (rec.get("values") or {}).items():
                    if not v or k == "name":
                        continue
                    if _ADDRESS.search(k) and _stand_in_address(v):
                        continue
                    if _USER.search(k) and v == DEMO_USER:
                        continue
                    found.add(f"{cfg.get('adapter')}.{field.get('key')}.{k}={v}")
    return found
