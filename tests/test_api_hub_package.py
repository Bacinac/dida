"""Integration tests — the Harmony hub's software package (dida_api.hub_package).

The package route is public, so its boundary is what it refuses: only the version
the manifest names, only the files the manifest lists (no `../`, no file that lies
in the folder but is not listed, no symlink out of it), and nothing at all from a
package whose hub bundle carries a secret or whose files are not whole.

The install: DIDA gives the hub the package URL (`POST /api/update-apply
{"source"}`, dida-remote docs/API.md 2.2) only when the package is newer on the
same platform and major version, names its own address on the hub's VLAN, and
reports the hub's `GET /api/update-status` as the hub says it. The hub is an
httpx MockTransport; the package a folder built here.
Runs in the api image; the runner supplies the ephemeral Postgres (tests/run.sh).
"""

from __future__ import annotations

import hashlib
import io
import json
import tarfile
from pathlib import Path
from typing import Any

import dida_api.app as appmod
import dida_api.harmony_hub as harmony_hub
import dida_api.hub_package as hub_package
import httpx
import pytest
from dida_core import apply_migrations, jsonb_init, pg_pool
from dida_core.db import set_app_setting
from home_core.auth import hash_password
from httpx import ASGITransport, AsyncClient

VERSION = "4.0.1"
SIG = "ab" * 64


def _tar(members: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        for name, data in members.items():
            info = tarfile.TarInfo(name)
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
    return buf.getvalue()


def build_package(
    root: Path, *, bundle: dict[str, bytes] | None = None, version: str = VERSION
) -> Path:
    folder = root / "ota"
    (folder / "bin" / "arm").mkdir(parents=True)
    files = {
        "hub_ota.tar.gz": _tar(
            bundle
            or {
                "VERSION": f"{version}\n".encode(),
                "bin/hub_util": b"\x7fELF",
                "config/cacert.pem": b"-----BEGIN CERTIFICATE-----",
            }
        ),
        "bin/arm/remote_ui.ota.gz": b"remote image",
    }
    for name, data in files.items():
        (folder / name).write_bytes(data)
    manifest = {
        "version": version,
        "platform": "v4",
        "files": {
            name: {"size": len(data), "sha256": hashlib.sha256(data).hexdigest()}
            for name, data in files.items()
        },
    }
    (folder / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n")
    (folder / "manifest.json.sig").write_text(SIG + "\n")
    (folder / "extra.txt").write_text("in the folder, not in the manifest")
    (root / "secret.txt").write_text("outside the package")
    return folder


class Hub:
    """`GET /api/update-status` from `status`; `POST /api/update-apply` answered
    with `apply` and recorded."""

    def __init__(self):
        self.status: dict[str, Any] = {
            "ok": True,
            "current_version": "4.0.0",
            "version": "4.0.0",
            "platform": "v4",
            "kernel_incomplete": False,
            "kernel_retry": False,
            "updating": False,
            "update_state": "idle",
        }
        self.apply = (
            200,
            {
                "ok": True,
                "status": "applying",
                "update_run": "6f1c2b7e-0d4a",
                "message": "Software update started",
            },
        )
        self.applied: list[dict[str, Any]] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        if request.method == "GET" and request.url.path == "/api/update-status":
            return httpx.Response(200, json=self.status)
        if request.method == "POST" and request.url.path == "/api/update-apply":
            body = json.loads(request.content)
            self.applied.append(body)
            code, answer = self.apply
            return httpx.Response(code, json=answer)
        return httpx.Response(404)


@pytest.fixture
async def pool():
    p = await pg_pool(min_size=1, max_size=4, init=jsonb_init)
    await apply_migrations(p, "db/migrations")
    saved = await p.fetch(
        "SELECT key, value FROM app_settings WHERE key IN ('vlan_status', 'lan_status', 'lan_ip')"
    )
    await p.execute("DELETE FROM adapter_config WHERE adapter = 'harmony' AND key = 'host'")
    await p.execute("DELETE FROM users WHERE username = 'pkgadmin'")
    await p.execute(
        "INSERT INTO users (username, password_hash, role) VALUES ('pkgadmin', $1, 'admin')",
        await hash_password("adminpw12"),
    )
    appmod.app.state.pool = p
    appmod.app.state.secret_key = "hub-package-test-secret-0123456789abcdef"
    yield p
    await p.execute("DELETE FROM adapter_config WHERE adapter = 'harmony' AND key = 'host'")
    await p.execute("DELETE FROM users WHERE username = 'pkgadmin'")
    await p.execute("DELETE FROM app_settings WHERE key IN ('vlan_status', 'lan_status', 'lan_ip')")
    for row in saved:
        await p.execute(
            "INSERT INTO app_settings (key, value) VALUES ($1, $2)", row["key"], row["value"]
        )
    await p.close()


async def _setting(pool, key: str, value: str) -> None:
    await set_app_setting(pool, key, value)


def _client() -> AsyncClient:
    return AsyncClient(transport=ASGITransport(app=appmod.app), base_url="http://itest")


async def test_package_serves_only_the_manifest_files_of_its_version(pool, tmp_path, monkeypatch):
    folder = build_package(tmp_path)
    (folder / "kernel6").mkdir()
    (folder / "kernel6" / "escape").symlink_to(tmp_path / "secret.txt")
    monkeypatch.setattr(hub_package, "PACKAGE_DIR", folder)
    base = f"/harmony/hub/package/{VERSION}"
    async with _client() as c:
        # No login: the hub has none to give.
        r = await c.get(f"{base}/manifest.json")
        assert r.status_code == 200 and r.json()["version"] == VERSION
        assert (await c.get(f"{base}/manifest.json.sig")).text.strip() == SIG
        r = await c.get(f"{base}/bin/arm/remote_ui.ota.gz")
        assert r.status_code == 200 and r.content == b"remote image"
        assert (await c.get(f"{base}/hub_ota.tar.gz")).content == (
            folder / "hub_ota.tar.gz"
        ).read_bytes()

        # The boundary: only the version the manifest names, only its files.
        assert (await c.get("/harmony/hub/package/4.0.0/manifest.json")).status_code == 404
        assert (await c.get(f"{base}/extra.txt")).status_code == 404, "in the folder but not listed"
        assert (await c.get(f"{base}/kernel6/escape")).status_code == 404, (
            "a symlink out is not listed"
        )
        for path in (
            f"{base}/../secret.txt",
            f"{base}/%2e%2e/secret.txt",
            f"{base}/..%2fsecret.txt",
            f"{base}/bin/../../secret.txt",
            f"{base}/%2Fetc%2Fpasswd",
            f"{base}//etc/passwd",
        ):
            r = await c.get(path, follow_redirects=True)
            assert r.status_code == 404 and b"outside the package" not in r.content, path


async def test_a_listed_symlink_out_of_the_folder_is_refused(pool, tmp_path, monkeypatch):
    folder = build_package(tmp_path)
    escape = folder / "bin" / "arm" / "remote_ui.ota.gz"
    escape.unlink()
    (tmp_path / "secret.txt").write_bytes(b"remote image")  # same size as the listed file
    escape.symlink_to(tmp_path / "secret.txt")
    monkeypatch.setattr(hub_package, "PACKAGE_DIR", folder)
    async with _client() as c:
        r = await c.get(f"/harmony/hub/package/{VERSION}/bin/arm/remote_ui.ota.gz")
        assert r.status_code == 404, "the resolved path must stay inside the package folder"


async def test_a_package_carrying_a_secret_or_not_whole_is_never_served(
    pool, tmp_path, monkeypatch
):
    for bundle in (
        {"VERSION": b"4.0.1\n", "config/users.json": b"{}"},
        {"VERSION": b"4.0.1\n", "keys/ota_signing.key": b"00" * 32},
        {"VERSION": b"4.0.1\n", "config/harmony_hook_token": b"t"},
    ):
        root = tmp_path / str(len(list(tmp_path.iterdir())))
        root.mkdir()
        monkeypatch.setattr(hub_package, "PACKAGE_DIR", build_package(root, bundle=bundle))
        async with _client() as c:
            r = await c.get(f"/harmony/hub/package/{VERSION}/manifest.json")
            assert r.status_code == 404, f"a bundle with {list(bundle)[1]} is not served"
        with pytest.raises(hub_package.PackageMissing, match="carries"):
            hub_package.read_manifest()

    root = tmp_path / "short"
    root.mkdir()
    folder = build_package(root)
    (folder / "bin" / "arm" / "remote_ui.ota.gz").write_bytes(b"cut")
    with pytest.raises(hub_package.PackageMissing, match="not whole"):
        hub_package.read_manifest(folder)
    (folder / "bin" / "arm" / "remote_ui.ota.gz").write_bytes(b"remote image")
    (folder / "manifest.json.sig").unlink()
    with pytest.raises(hub_package.PackageMissing, match="sig"):
        hub_package.read_manifest(folder)
    with pytest.raises(hub_package.PackageMissing, match="no hub package"):
        hub_package.read_manifest(tmp_path / "nothing")


async def test_update_gives_the_hub_the_url_on_its_vlan_and_follows_its_state(
    pool, tmp_path, monkeypatch
):
    monkeypatch.setattr(hub_package, "PACKAGE_DIR", build_package(tmp_path))
    monkeypatch.setenv("DIDA_UI_PORT", "5273")
    hub = Hub()
    monkeypatch.setattr(
        harmony_hub,
        "client",
        lambda base: httpx.AsyncClient(base_url=base, transport=httpx.MockTransport(hub)),
    )
    async with _client() as c:
        assert (await c.get("/harmony/hub/update")).status_code == 401, "admin only"
        assert (await c.post("/harmony/hub/update")).status_code == 401, "admin only"
        assert (
            await c.post("/auth/login", json={"username": "pkgadmin", "password": "adminpw12"})
        ).status_code == 200
        r = await c.get("/harmony/hub/update")
        assert r.status_code == 503 and "no hub configured" in r.json()["params"]["detail"]

        await pool.execute(
            "INSERT INTO adapter_config (adapter, key, value) VALUES ('harmony', 'host', '192.168.20.90')"
        )
        await _setting(pool, "lan_ip", "192.168.1.100")
        await _setting(
            pool,
            "vlan_status",
            json.dumps({"20": {"iface": "eth0", "address": "192.168.20.11/24"}}),
        )
        st = (await c.get("/harmony/hub/update")).json()
        assert st["package"]["version"] == VERSION and st["package"]["platform"] == "v4"
        assert st["hub"] == hub.status and st["blocked"] is None and st["package_error"] is None

        r = await c.post("/harmony/hub/update")
        assert r.status_code == 200, r.text
        source = f"http://192.168.20.11:5273/api/harmony/hub/package/{VERSION}"
        assert hub.applied == [{"source": source}], (
            "exactly the field the hub takes, on the hub's VLAN"
        )
        assert r.json() == {"update_run": "6f1c2b7e-0d4a", "version": VERSION, "source": source}

        # A VLAN leg the hypervisor gives the host is found among lanprobe's interfaces.
        await _setting(pool, "vlan_status", "{}")
        await _setting(
            pool,
            "lan_status",
            json.dumps(
                {
                    "address": "192.168.1.100",
                    "interfaces": [
                        {"iface": "eth1", "address": "192.168.1.100/24", "lan": True},
                        {"iface": "eth0", "address": "192.168.20.11/24", "lan": False},
                    ],
                }
            ),
        )
        assert (await c.post("/harmony/hub/update")).json()["source"] == source

        # A hub on no VLAN of ours is given the declared LAN leg.
        await pool.execute(
            "UPDATE adapter_config SET value = 'hub.test' WHERE adapter = 'harmony' AND key = 'host'"
        )
        assert (await c.post("/harmony/hub/update")).json()[
            "source"
        ] == f"http://192.168.1.100:5273/api/harmony/hub/package/{VERSION}"

        # The hub's refusals are said, not swallowed.
        hub.apply = (
            409,
            {"ok": False, "status": "activity_switch", "error": "An activity switch is running"},
        )
        r = await c.post("/harmony/hub/update")
        assert r.status_code == 409 and r.json() == {
            "detail": "hub.update_busy",
            "params": {"status": "activity_switch"},
        }
        hub.apply = (400, {"ok": False, "status": "bad_source", "error": "bad source"})
        r = await c.post("/harmony/hub/update")
        assert r.status_code == 502 and "bad_source" in r.json()["params"]["detail"]
        hub.apply = (500, {"ok": False, "status": "no_updater", "error": "no update.sh"})
        assert (await c.post("/harmony/hub/update")).status_code == 502

        # What DIDA decides before it asks the hub.
        sent = len(hub.applied)
        for status, verdict in (
            ({"updating": True, "update_state": "running"}, "updating"),
            ({"current_version": "4.0.1"}, "installed"),
            ({"current_version": "4.1.0"}, "older"),
            ({"current_version": "3.1.2"}, "other_major"),
            (
                {"platform": None},
                "other_platform",
            ),  # stock HarmonyNG: no platform, deploy_hub.py installs
            ({"current_version": None}, "unknown_version"),
        ):
            hub.status = {**Hub().status, **status}
            assert (await c.get("/harmony/hub/update")).json()["blocked"] == verdict
            r = await c.post("/harmony/hub/update")
            assert r.status_code == 409 and r.json() == {
                "detail": "hub.update_blocked",
                "params": {"reason": verdict},
            }
        assert len(hub.applied) == sent, "a blocked update never reaches the hub"
        hub.status = {**Hub().status, "current_version": VERSION, "kernel_retry": True}
        assert (await c.get("/harmony/hub/update")).json()["blocked"] is None, (
            "the same version again on kernel_retry"
        )

        # No package on this host: said, and nothing sent.
        monkeypatch.setattr(hub_package, "PACKAGE_DIR", tmp_path / "none")
        st = (await c.get("/harmony/hub/update")).json()
        assert (
            st["package"] is None
            and st["blocked"] == "no_package"
            and "no hub package" in st["package_error"]
        )
        r = await c.post("/harmony/hub/update")
        assert r.status_code == 503 and len(hub.applied) == sent
