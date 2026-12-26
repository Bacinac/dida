"""The Harmony hub's software package, served by DIDA, and its install on the hub.

dida-remote's build writes one signed package (its docs/API.md 2.3): `manifest.json`
(version, platform, size and SHA-256 of every file), `manifest.json.sig` (Ed25519)
and the files. DIDA serves that folder as it is and starts the install with the
hub's `POST /api/update-apply {"source": <package URL>}`; the hub fetches the
package, checks the signature with the key built into its firmware and installs.
After a good install the hub keeps the URL and later fetches the Elite's image from
it, so the URL has to keep answering while that version is served.

The package route is public: the hub fetches without a login, and the signature,
not DIDA, decides what the hub accepts. It serves the version named in the URL
only, and only the files the manifest lists; anything else is 404.

The folder is a read-only mount (`DIDA_HUB_PACKAGE_DIR`): on the dev box it is
dida-remote's build output itself, on an installation what the deploy shipped.
"""

from __future__ import annotations

import asyncio
import ipaddress
import json
import logging
import os
import re
import tarfile
from pathlib import Path
from typing import Any

import httpx
from dida_core import local_ip
from dida_core.jsonshape import is_object
from fastapi import APIRouter, Depends, Request
from fastapi.responses import FileResponse

from dida_api.auth import AuthUser, require_admin
from dida_api.common import get_setting
from dida_api.errors import Refusal
from dida_api.harmony_hub import (
    HubUnavailable,
    _connect,
    _hub_error,
    hub_address,
    hub_call,
    hub_get,
)

log = logging.getLogger("dida.api.hub_package")

router = APIRouter(prefix="/harmony/hub", tags=["harmony"])

PACKAGE_DIR = Path(os.environ.get("DIDA_HUB_PACKAGE_DIR", "/hub-package"))
MANIFEST = "manifest.json"
SIGNATURE = "manifest.json.sig"
HUB_BUNDLE = "hub_ota.tar.gz"
# The path the UI server proxies to this api (`/api` is stripped on the way in).
PUBLIC_PREFIX = "/api/harmony/hub/package"
_VERSION = re.compile(r"^\d+(\.\d+)*$")
_FILE = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9._-]*(/[A-Za-z0-9_][A-Za-z0-9._-]*)*$")
_SHA256 = re.compile(r"^[0-9a-f]{64}$")
_SIG = re.compile(r"^[0-9a-f]{128}$")
# The hub's own rule for `source` (API.md 2.2).
_SOURCE = re.compile(r"^https?://[A-Za-z0-9._/:@~-]{1,247}$")
# What must never ride in a package the house serves to anyone who asks: the
# hub's accounts, a signing or SSH key, a token. Checked on the hub bundle's
# member names; the signature says who built it, not what it carries.
_SECRET_NAME = re.compile(
    r"(^|/)(users\.json|shadow|authorized_keys|id_(rsa|ecdsa|ed25519)[^/]*|[^/]*\.key|[^/]*token[^/]*"
    r"|[^/]*secret[^/]*|[^/]*_key|dropbear_[^/]*host_key[^/]*)$",
    re.IGNORECASE,
)
SOURCE_MAX = 255


class PackageMissing(Exception):
    """No package on this host, or one that is not whole — said out loud."""


def _tuple(version: str) -> tuple[int, ...]:
    return tuple(int(p) for p in version.split("."))


_bundle_checked: dict[tuple[float, int], str | None] = {}


def _bundle_secret(path: Path) -> str | None:
    """The first member of the hub bundle whose name says it carries a secret."""
    st = path.stat()
    key = (st.st_mtime, st.st_size)
    if key not in _bundle_checked:
        try:
            with tarfile.open(path, "r:gz") as tar:
                found = next(
                    (m.name for m in tar.getmembers() if _SECRET_NAME.search(m.name)), None
                )
        except (tarfile.TarError, OSError, EOFError) as exc:
            raise PackageMissing(f"{HUB_BUNDLE} is not a readable archive: {exc}") from exc
        _bundle_checked.clear()
        _bundle_checked[key] = found
    return _bundle_checked[key]


def read_manifest(folder: Path | None = None) -> dict[str, Any]:
    """The package's manifest, checked to be whole: a signature next to it, every
    listed file present at its size, nothing secret in the hub bundle."""
    folder = folder or PACKAGE_DIR
    path = folder / MANIFEST
    if not path.is_file():
        raise PackageMissing(f"no hub package on this host ({folder} has no {MANIFEST})")
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise PackageMissing(f"{MANIFEST} is not readable JSON: {exc}") from exc
    if not isinstance(doc, dict):
        raise PackageMissing(f"{MANIFEST} is not an object")
    version, platform, files = doc.get("version"), doc.get("platform"), doc.get("files")
    if not isinstance(version, str) or not _VERSION.match(version):
        raise PackageMissing(f"{MANIFEST} names no version: {version!r}")
    if not isinstance(platform, str) or not platform:
        raise PackageMissing(f"{MANIFEST} names no platform")
    if not is_object(files) or HUB_BUNDLE not in files:
        raise PackageMissing(f"{MANIFEST} lists no {HUB_BUNDLE}")
    sig = folder / SIGNATURE
    if not sig.is_file() or not _SIG.match(sig.read_text(encoding="utf-8").strip()):
        raise PackageMissing(
            f"{SIGNATURE} is missing or not 128 hex characters: the hub would refuse it"
        )
    for name, meta in files.items():
        if not isinstance(name, str) or not _FILE.match(name) or name in (MANIFEST, SIGNATURE):
            raise PackageMissing(
                f"{MANIFEST} lists a file name that is not a plain relative path: {name!r}"
            )
        if (
            not is_object(meta)
            or not isinstance(meta.get("size"), int)
            or not isinstance(meta.get("sha256"), str)
            or not _SHA256.match(meta["sha256"])
        ):
            raise PackageMissing(f"{MANIFEST} has no size and sha256 for {name}")
        f = folder / name
        if not f.is_file() or f.stat().st_size != meta["size"]:
            raise PackageMissing(
                f"{name} is missing or not the size {MANIFEST} names: the package is not whole"
            )
    secret = _bundle_secret(folder / HUB_BUNDLE)
    if secret:
        raise PackageMissing(
            f"{HUB_BUNDLE} carries {secret}: a package with a secret is never served"
        )
    return {
        "version": version,
        "platform": platform,
        "files": {n: m["size"] for n, m in sorted(files.items())},
    }


@router.get("/package/{version}/{name:path}", include_in_schema=False)
def package_file(version: str, name: str) -> FileResponse:
    """One file of the package, for the hub. No login: the hub has none to give,
    and the signature decides what it installs. Plain `def`: the checks read the
    disk, so FastAPI runs it off the event loop."""
    try:
        manifest = read_manifest()
    except PackageMissing as exc:
        log.error("hub package requested but not served: %s", exc)
        raise Refusal(404, "package.not_found") from exc
    if version != manifest["version"]:
        raise Refusal(404, "package.not_found")
    if name not in manifest["files"] and name not in (MANIFEST, SIGNATURE):
        raise Refusal(404, "package.no_file")
    root = PACKAGE_DIR.resolve()
    path = (PACKAGE_DIR / name).resolve()
    if not path.is_relative_to(root) or not path.is_file():
        raise Refusal(404, "package.no_file")
    media = (
        "application/json"
        if name == MANIFEST
        else ("text/plain" if name == SIGNATURE else "application/octet-stream")
    )
    return FileResponse(path, media_type=media)


async def _own_address(pool, hub_host: str) -> str:
    """DIDA's address as the hub reaches it: the address DIDA holds on the hub's
    own network when there is one, else the declared LAN leg. An IoT VLAN is
    usually not allowed to open connections into the LAN. DIDA's addresses are the
    ones netmgr obtained (`vlan_status`) and the host's own interfaces lanprobe
    reports (`lan_status`), as on a host whose VLAN leg the hypervisor gives it."""
    try:
        hub_ip = ipaddress.ip_address(hub_host)
    except ValueError:
        hub_ip = None
    if hub_ip is not None:
        for addr in await _own_interfaces(pool):
            iface = ipaddress.ip_interface(addr)
            if hub_ip in iface.network:
                return str(iface.ip)
    return await local_ip(pool)


async def _own_interfaces(pool) -> list[str]:
    out: list[str] = []
    for key in ("vlan_status", "lan_status"):
        raw = await get_setting(pool, key) or "{}"
        try:
            status = json.loads(raw)
        except ValueError:
            log.error("%s is not JSON: %r", key, raw[:200])
            continue
        if not isinstance(status, dict):
            continue
        entries = status.get("interfaces") if key == "lan_status" else list(status.values())
        for entry in entries if isinstance(entries, list) else []:
            addr = entry.get("address") if isinstance(entry, dict) else None
            if isinstance(addr, str) and "/" in addr:
                out.append(addr)
    return out


async def package_source(pool, version: str) -> str:
    base = await hub_address(pool)
    host = httpx.URL(base).host
    port = os.environ.get("DIDA_UI_PORT", "").strip() or "5273"
    source = f"http://{await _own_address(pool, host)}:{port}{PUBLIC_PREFIX}/{version}"
    if len(source) > SOURCE_MAX or not _SOURCE.match(source):
        raise Refusal(500, "package.bad_source", source=source)
    return source


def _verdict(package: dict[str, Any] | None, hub: dict[str, Any]) -> str | None:
    """Why the package cannot be applied now (None: it can)."""
    if package is None:
        return "no_package"
    if hub.get("updating"):
        return "updating"
    platform = hub.get("platform")
    if platform != package["platform"]:
        return "other_platform"
    current = str(hub.get("current_version") or "")
    if not _VERSION.match(current):
        return "unknown_version"
    have, offer = _tuple(current), _tuple(package["version"])
    if have[0] != offer[0]:
        return "other_major"
    if offer < have:
        return "older"
    if offer == have and not hub.get("kernel_retry"):
        return "installed"
    return None


async def _update_state(
    request: Request,
) -> tuple[dict[str, Any] | None, str | None, dict[str, Any]]:
    try:
        package, problem = await asyncio.to_thread(read_manifest), None
    except PackageMissing as exc:
        package, problem = None, str(exc)
    async with await _connect(request) as http:
        try:
            hub = await hub_get(http, "/api/update-status")
        except HubUnavailable as exc:
            raise _hub_error(exc) from exc
    if not is_object(hub):
        raise Refusal(502, "hub.no_update_status")
    return package, problem, hub


@router.get("/update")
async def update_status(
    request: Request, _admin: AuthUser = Depends(require_admin)
) -> dict[str, Any]:
    """The package this host serves, the hub's update state (`GET /api/update-status`
    as the hub says it) and whether the package can be applied, with the reason
    when not."""
    package, problem, hub = await _update_state(request)
    return {
        "package": package,
        "package_error": problem,
        "hub": hub,
        "blocked": _verdict(package, hub),
    }


@router.post("/update")
async def update_apply(
    request: Request, admin: AuthUser = Depends(require_admin)
) -> dict[str, Any]:
    """Give the hub the package's URL (`POST /api/update-apply`). The hub fetches,
    checks and installs in the background; the state follows on GET /update."""
    pool = request.app.state.pool
    package, problem, hub = await _update_state(request)
    blocked = _verdict(package, hub)
    if package is None or blocked == "no_package":
        raise Refusal(503, "package.unavailable", detail=problem)
    if blocked:
        raise Refusal(409, "hub.update_blocked", reason=blocked)
    source = await package_source(pool, package["version"])
    async with await _connect(request) as http:
        try:
            resp = await hub_call(http, "/api/update-apply", {"source": source}, wait_s=15.0)
        except HubUnavailable as exc:
            raise _hub_error(exc) from exc
    try:
        data = resp.json()
    except ValueError:
        data = None
    data = data if isinstance(data, dict) else {}
    if resp.status_code == 409:
        raise Refusal(409, "hub.update_busy", status=data.get("status") or "busy")
    if resp.status_code >= 400 or data.get("ok") is False or not data.get("update_run"):
        said = f"{data.get('status') or ''} {data.get('error') or resp.text[:200]}".strip()
        raise Refusal(502, "hub.update_refused", status=resp.status_code, detail=said)
    log.info(
        "harmony: hub update to %s started by %s (run %s, source %s)",
        package["version"],
        admin.username,
        data["update_run"],
        source,
    )
    return {"update_run": data["update_run"], "version": package["version"], "source": source}
