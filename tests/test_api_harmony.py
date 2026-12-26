"""Integration tests — the Harmony custom-button webhook (dida_api.harmony) end
to end against a real Postgres: the shared `harmony_hook_token` (X-Harmony-Token,
compared with secrets.compare_digest), a button press announcing one `button`
entity grouped under the hub and publishing a momentary event, the non-press
phase carried in the value, and the auth-reject paths (missing / wrong token).

Like the OwnTracks receiver this endpoint bypasses the login/JWT stack — it is
driven straight off the shared token — so only app.state.pool/.bus need wiring.

And the hub's configuration (dida_api.harmony_hub): live reads in the hub's own
format with credentials hidden, drafts checked against the hub document they were
made on, the diff, and Send in the hub's write order, stopping at a conflict or a
refused write; a Home item's entity and command kept in DIDA (harmony_house), never
sent to the hub. The hub side is an httpx MockTransport answering from excerpts of
the real hub's responses and recording each write.
Runs in the api image; the runner supplies the ephemeral Postgres (tests/run.sh).
"""

import base64
import copy
import json
from typing import Any

import dida_api.app as appmod
import dida_api.harmony as harmony
import dida_api.harmony_hub as harmony_hub
import httpx
from dida_api.harmony_hub import HUB_TOKEN_NAME
from dida_core import apply_migrations, ensure_app_setting, jsonb_init, pg_pool, slug
from dida_core.need import need
from home_core.auth import hash_password
from httpx import ASGITransport, AsyncClient


class StubBus:
    """Records publish_entity / publish_state so the test can assert what a press
    announced and emitted without a real NATS/engine round trip."""

    def __init__(self):
        self.entities = []
        self.states = []

    async def flush(self):
        pass

    async def publish_entity(self, info):
        self.entities.append(info)

    async def publish_state(self, update):
        self.states.append(update)


async def _cleanup(pool):
    await pool.execute("DELETE FROM app_settings WHERE key = 'harmony_hook_token'")


async def test_harmony_custom_button_webhook():
    pool = await pg_pool(min_size=1, max_size=4, init=jsonb_init)
    await apply_migrations(pool, "db/migrations")
    await _cleanup(pool)
    token = "zzhm-test-token-0123456789abcdef"
    await ensure_app_setting(pool, "harmony_hook_token", token)
    harmony._announced.clear()  # module-global; keep the "announced once" assertion deterministic

    bus = StubBus()
    appmod.app.state.pool = pool
    appmod.app.state.secret_key = "harmony-test-secret-0123456789abcdef"
    appmod.app.state.bus = bus

    eid = f"harmony:hub_{slug('BigScreen')}"
    async with AsyncClient(transport=ASGITransport(app=appmod.app), base_url="http://itest") as c:
        # no token header -> 401, nothing published
        r = await c.post("/harmony/button", json={"button": "BigScreen"})
        assert r.status_code == 401, "a missing token is rejected"
        assert bus.states == [] and bus.entities == [], "a rejected press never reaches the bus"

        # wrong token -> 401
        r = await c.post(
            "/harmony/button", json={"button": "BigScreen"}, headers={"X-Harmony-Token": "wrong"}
        )
        assert r.status_code == 401, "a bad token is rejected"
        assert bus.states == [], "nothing published on a bad token"

        # valid token -> accepted, entity announced, button event emitted
        r = await c.post(
            "/harmony/button", json={"button": "BigScreen"}, headers={"X-Harmony-Token": token}
        )
        assert r.status_code == 200, "a valid press is accepted"
        assert r.json()["entity_id"] == eid

        ents = [e for e in bus.entities if e.entity_id == eid]
        assert len(ents) == 1, "the custom button is announced once"
        assert ents[0].capabilities == ["button"], "it is a BUTTON event source"
        assert ents[0].device == "harmony:hub", "grouped under the hub device card"
        assert ents[0].device_name == "Harmony Hub", (
            "falls back before the adapter's first announce"
        )

        assert len(bus.states) == 1
        assert (bus.states[0].entity_id, bus.states[0].capability, bus.states[0].value) == (
            eid,
            "button",
            "BigScreen",
        ), "press fires the key name as a momentary event"

        # a second press fires again but does NOT re-announce the entity
        r = await c.post(
            "/harmony/button", json={"button": "BigScreen"}, headers={"X-Harmony-Token": token}
        )
        assert r.status_code == 200
        assert len([e for e in bus.entities if e.entity_id == eid]) == 1, (
            "no re-announce within a process"
        )
        assert len(bus.states) == 2, "every press is an event — never deduped"

        # a non-press phase is carried in the value
        r = await c.post(
            "/harmony/button",
            json={"button": "BigScreen", "action": "hold"},
            headers={"X-Harmony-Token": token},
        )
        assert r.status_code == 200
        assert bus.states[-1].value == "BigScreen:hold", "the phase is suffixed onto the value"

    await _cleanup(pool)
    await pool.close()


# ---- hub configuration: live reads, drafts, diff, send (dida_api.harmony_hub) ----

# Excerpts of what HarmonyNG v3.1.2 answered on 30.11.2026, shapes unchanged.
_ACTIVITIES: dict[str, Any] = {
    "activities": [
        {
            "id": "4",
            "name": "SHIELD TV",
            "type": "WatchShieldTV",
            "icon": "shield.png",
            "order": 0,
            "deviceIds": ["4", "2", "1", "6"],
            "startSequence": [
                {"type": "Command", "command": "InputDvd", "deviceId": "2", "delay": 1000}
            ],
            "stopSequence": [],
        },
        {
            "id": "8",
            "name": "SAT TV",
            "type": "WatchTV",
            "icon": "D22A587C_small.png",
            "order": 1,
            "deviceIds": ["3", "2"],
            "startSequence": [],
            "stopSequence": [],
        },
    ],
    "currentId": "4",
    "state": 2,
}
_MAPPING: dict[str, Any] = {
    "remote": "Harmony Remote",
    "devices": {"2": {}},
    "activities": {
        "4": {
            "VolumeUp": {
                "type": "command",
                "action": "device_cmd",
                "deviceId": "2",
                "command": "VolumeUp",
            },
            "screen_buttons": [
                {
                    "type": "command",
                    "action": "device_cmd",
                    "deviceId": "6",
                    "command": "BigScreen",
                    "label": "Big Screen",
                    "icon": "projector",
                }
            ],
        },
    },
}
_SCREEN: dict[str, Any] = {
    "slot": 1,
    "brightness": 2,
    "timeout": 10,
    "theme": "colourful",
    "layout": "grid",
    "language": "en",
    "version": 8,
}
_DEVICES: dict[str, Any] = {
    "commandPorts": [],
    "devices": [
        {"id": "1", "name": "Samsung TV", "type": "IR", "commands": [{"name": "InputHdmi2"}]},
        {
            "id": "2",
            "name": "Marantz AV Receiver",
            "type": "IR",
            "commands": [{"name": "VolumeUp"}],
        },
        {"id": "3", "name": "Dream Multimedia DVR", "type": "IR", "commands": []},
        {"id": "4", "name": "NVIDIA Game Console", "type": "BT", "commands": [{"name": "Home"}]},
        {
            "id": "6",
            "name": "DIDA",
            "type": "HTTP",
            "commands": [{"name": "BigScreen"}],
            "httpHeaders": [{"name": "X-Harmony-Token", "value": "hub-secret-token"}],
        },
    ],
}
_PNG = base64.b64encode(b"\x89PNG\r\n\x1a\n" + b"\0" * 64).decode()


class RecordingHub:
    """Answers the hub's read routes from the excerpts above and records every
    write in order; a write it accepts changes what it reads afterwards, as the
    hub's files do."""

    def __init__(self):
        self.activities = copy.deepcopy(_ACTIVITIES)
        self.mapping = copy.deepcopy(_MAPPING)
        self.screen = copy.deepcopy(_SCREEN)
        self.devices = copy.deepcopy(_DEVICES)
        self.icons: list[dict[str, Any]] = []
        self.capture: str | None = None
        self.sync_pending = False
        self.writes: list[tuple[str, str, Any]] = []
        self.refuse: set[str] = set()
        self.version = "3.1.2"
        self.archive: bytes | None = None
        self.archive_reads = 0
        self.icon_files: dict[str, bytes] = {}

    def _read(self, path: str) -> httpx.Response:
        if path.startswith("/assets/icons/"):
            data = self.icon_files.get(path.removeprefix("/assets/icons/"))
            return httpx.Response(200, content=data) if data is not None else httpx.Response(404)
        if path == "/api/icons/archive":
            self.archive_reads += 1
            if self.archive is None:
                return httpx.Response(404, json={"ok": False, "error": "no such route"})
            return httpx.Response(
                200, content=self.archive, headers={"Content-Type": "application/gzip"}
            )
        body = {
            "/api/status": {"ok": True, "version": self.version, "activity": "4"},
            "/api/rf/status": {
                "ok": True,
                "sync_pending": self.sync_pending,
                "ota": {"in_progress": False},
                "slots": [{"slot": 1, "in_sync": not self.sync_pending}],
            },
            "/api/activities": self.activities,
            "/api/rf-mapping": self.mapping,
            "/api/rf/remote-config": self.screen,
            "/api/devices": self.devices,
            "/api/custom-icons": self.icons,
        }.get(path)
        return httpx.Response(200, json=body) if body is not None else httpx.Response(404)

    def __call__(self, request: httpx.Request) -> httpx.Response:
        path, query = request.url.path, request.url.query.decode()
        if request.method == "GET":
            return self._read(path)
        body = json.loads(request.content or b"null")
        self.writes.append((path, query, body))
        if path in self.refuse:
            return httpx.Response(500, json={"ok": False, "error": "flash full"})
        if path == "/api/activity-save":
            acts = self.activities["activities"]
            ids = [a["id"] for a in acts]
            if body["id"] in ids:
                acts[ids.index(body["id"])] = body
            else:
                acts.append(body)
        elif path == "/api/activity-delete":
            self.activities["activities"] = [
                a for a in self.activities["activities"] if a["id"] != body["id"]
            ]
        elif path == "/api/command-save":
            dev = next(d for d in self.devices["devices"] if d["id"] == body["deviceId"])
            dev["commands"] = [c for c in dev["commands"] if c["name"] != body["name"]] + [
                {"name": body["name"], "raw": body["raw"]}
            ]
        elif path == "/api/ir-send":
            return httpx.Response(200, json={"ok": True})
        elif path == "/api/capture":
            if self.capture is None:
                return httpx.Response(408, json={"ok": False, "error": "No IR signal received"})
            return httpx.Response(
                200,
                json={
                    "ok": True,
                    "raw": self.capture,
                    "carrier_hz": 38000,
                    "pulses": 67,
                    "duration_us": 67500,
                    "frames": 1,
                },
            )
        elif path == "/api/rf-mapping-save":
            self.mapping = body
        elif path == "/api/rf/remote-config":
            self.screen = {**body, "version": self.screen["version"] + 1}
        elif path == "/api/custom-icons":
            name = f"{body['type']}_{body['id']}.png"
            self.icons.append({"filename": name, "url": f"/assets/icons/{name}"})
            self.icon_files[name] = base64.b64decode(body["image_base64"])
        elif path == "/api/rf/push-config":
            self.sync_pending = False
            return httpx.Response(200, json={"status": "push_started"})
        if path not in ("/api/rf/push-config", "/api/ir-send", "/api/capture"):
            self.sync_pending = True
        return httpx.Response(200, json={"ok": True})


async def _hub_cleanup(pool):
    await pool.execute("DELETE FROM harmony_drafts")
    await pool.execute("DELETE FROM harmony_house")
    await pool.execute("DELETE FROM entities WHERE entity_id LIKE 'zzhome:%'")
    await pool.execute("DELETE FROM adapter_config WHERE adapter = 'harmony' AND key = 'host'")
    await pool.execute("DELETE FROM users WHERE username = 'hubadmin'")
    await pool.execute("DELETE FROM automations WHERE name LIKE 'zz-hub-%'")


async def test_harmony_hub_reads_drafts_diff_and_send(monkeypatch):
    pool = await pg_pool(min_size=1, max_size=4, init=jsonb_init)
    await apply_migrations(pool, "db/migrations")
    await _hub_cleanup(pool)
    await pool.execute(
        "INSERT INTO users (username, password_hash, role) VALUES ('hubadmin', $1, 'admin')",
        await hash_password("adminpw12"),
    )
    hub = RecordingHub()
    monkeypatch.setattr(
        harmony_hub,
        "client",
        lambda base: httpx.AsyncClient(base_url=base, transport=httpx.MockTransport(hub)),
    )
    appmod.app.state.pool = pool
    appmod.app.state.secret_key = "harmony-hub-test-secret-0123456789abcdef"

    async with AsyncClient(transport=ASGITransport(app=appmod.app), base_url="http://itest") as c:
        assert (await c.get("/harmony/hub/status")).status_code == 401, "admin only"
        assert (
            await c.post("/auth/login", json={"username": "hubadmin", "password": "adminpw12"})
        ).status_code == 200

        r = await c.get("/harmony/hub/status")
        assert r.status_code == 503 and "no hub configured" in r.json()["params"]["detail"], (
            "an unset hub is said, not empty"
        )
        await pool.execute(
            "INSERT INTO adapter_config (adapter, key, value) VALUES ('harmony', 'host', 'hub.test')"
        )

        # Reads: the hub's documents unchanged, the credential hidden.
        st = (await c.get("/harmony/hub/status")).json()
        assert (
            st["hub"]["version"] == "3.1.2"
            and st["rf"]["slots"][0]["in_sync"]
            and st["changes"] == 0
        )
        acts = (await c.get("/harmony/hub/activities")).json()
        assert acts["hub"] == _ACTIVITIES and acts["drafts"] == {} and acts["conflicts"] == []
        devs = (await c.get("/harmony/hub/devices")).json()["hub"]
        header = next(d for d in devs["devices"] if d["id"] == "6")["httpHeaders"][0]
        assert header["name"] == "X-Harmony-Token" and header["value"] != "hub-secret-token"
        assert "hub-secret-token" not in json.dumps(devs), "no header value leaves the api"
        mapping = (await c.get("/harmony/hub/mapping", params={"slot": 1})).json()
        assert mapping["hub"] == _MAPPING and mapping["draft"] is None
        screen = (await c.get("/harmony/hub/screen", params={"slot": 1})).json()
        assert screen["hub"] == _SCREEN
        assert (await c.get("/harmony/hub/mapping", params={"slot": 7})).status_code == 422

        # Drafts: an edit made on an older hub document is refused.
        shield = copy.deepcopy(_ACTIVITIES["activities"][0])
        shield["icon"] = "Satellite Receiver"
        r = await c.put("/harmony/hub/draft/activity/4", json={"etag": "stale", "body": shield})
        assert r.status_code == 409
        r = await c.put(
            "/harmony/hub/draft/activity/4", json={"etag": acts["etags"]["4"], "body": shield}
        )
        assert r.json() == {"kind": "activity", "ref": "4", "changed": True}
        same = copy.deepcopy(_ACTIVITIES["activities"][1])
        r = await c.put(
            "/harmony/hub/draft/activity/8", json={"etag": acts["etags"]["8"], "body": same}
        )
        assert r.json()["changed"] is False, "a draft equal to the hub is no change"
        assert (
            await c.put("/harmony/hub/draft/activity/9", json={"etag": "x", "body": {"id": "9"}})
        ).status_code == 404

        bad = copy.deepcopy(_MAPPING)
        bad["activities"]["4"]["VolumeUp"]["deviceId"] = "77"
        r = await c.put("/harmony/hub/draft/mapping/1", json={"etag": mapping["etag"], "body": bad})
        assert r.status_code == 422 and (r.json()["detail"], r.json()["params"]["id"]) == (
            "hub.device_unknown_at",
            "77",
        ), "a dead key is refused"
        new_map = copy.deepcopy(_MAPPING)
        new_map["activities"]["4"]["screen_buttons"][0]["label"] = "Projektor"
        r = await c.put(
            "/harmony/hub/draft/mapping/1", json={"etag": mapping["etag"], "body": new_map}
        )
        assert r.json()["changed"] is True

        new_screen = {**_SCREEN, "theme": "dark", "version": 99}
        r = await c.put(
            "/harmony/hub/draft/screen/1", json={"etag": screen["etag"], "body": new_screen}
        )
        assert r.json()["changed"] is True
        only_version = {**_SCREEN, "version": 12}
        assert (
            await c.put(
                "/harmony/hub/draft/screen/2", json={"etag": screen["etag"], "body": only_version}
            )
        ).json()["changed"] is False, "the hub's own version stamp is not an edit"

        assert (
            await c.put(
                "/harmony/hub/draft/icon/activity_4.png",
                json={"image_base64": base64.b64encode(b"GIF89a").decode()},
            )
        ).status_code == 422
        assert (
            await c.put("/harmony/hub/draft/icon/../x.png", json={"image_base64": _PNG})
        ).status_code in (404, 422)
        assert (
            await c.put("/harmony/hub/draft/icon/activity_4.png", json={"image_base64": _PNG})
        ).status_code == 200
        icons = (await c.get("/harmony/hub/icons")).json()
        assert icons["drafts"] == ["activity_4.png"] and icons["images"] == {
            "activity_4.png": _PNG
        }, "the preview draws an icon before it is sent"

        # Diff: one item per document, the changed fields named.
        d = (await c.get("/harmony/hub/diff")).json()
        assert d["changes"] == 4 and d["conflicts"] == 0 and d["sync_pending"] is False
        fields = {(i["kind"], i["ref"]): i["fields"] for i in d["items"]}
        assert fields[("activity", "4")] == ["icon"]
        assert fields[("mapping", "1")] == ["activities.4.screen_buttons[0].label"]
        assert fields[("screen", "1")] == ["theme"]
        assert fields[("icon", "activity_4.png")] == ["image"]
        assert (await c.get("/harmony/hub/status")).json()["changes"] == 4
        assert hub.writes == [], "nothing reached the hub before Send"

        # A hub that changed under a draft is a conflict, and Send writes nothing.
        hub.activities["activities"][0]["name"] = "SHIELD"
        assert (await c.get("/harmony/hub/activities")).json()["conflicts"] == ["4"]
        d = (await c.get("/harmony/hub/diff")).json()
        assert [i["status"] for i in d["items"] if i["kind"] == "activity"] == ["conflict"]
        r = await c.post("/harmony/hub/send")
        assert r.status_code == 409 and hub.writes == [], (
            "a conflict stops Send before the first write"
        )
        assert (await c.delete("/harmony/hub/draft/activity/4")).json()["discarded"] is True
        assert (await c.delete("/harmony/hub/draft/activity/4")).status_code == 404
        hub.activities["activities"][0]["name"] = "SHIELD TV"
        acts = (await c.get("/harmony/hub/activities")).json()
        await c.put(
            "/harmony/hub/draft/activity/4", json={"etag": acts["etags"]["4"], "body": shield}
        )

        # A hub refusing half-way: what it accepted leaves the drafts, the rest stays, no push.
        hub.refuse = {"/api/rf-mapping-save"}
        r = await c.post("/harmony/hub/send")
        assert r.status_code == 502 and "flash full" in r.json()["params"]["detail"]
        assert [w[0] for w in hub.writes] == ["/api/activity-save", "/api/rf-mapping-save"]
        left = {
            (row["kind"], row["ref"])
            for row in await pool.fetch("SELECT kind, ref FROM harmony_drafts")
        }
        assert left == {("mapping", "1"), ("screen", "1"), ("icon", "activity_4.png")}

        # Send, in the hub's order, then the push to the remotes.
        hub.refuse, hub.writes = set(), []
        r = await c.post("/harmony/hub/send")
        assert r.status_code == 200 and r.json()["pushed"] is True
        assert [(w[0], w[1]) for w in hub.writes] == [
            ("/api/rf-mapping-save", "slot=1"),
            ("/api/rf/remote-config", "slot=1"),
            ("/api/custom-icons", ""),
            ("/api/activity-save", ""),
            ("/api/rf/push-config", ""),
        ]
        assert hub.writes[0][2] == new_map, "the mapping goes as the hub stores it"
        assert hub.writes[1][2]["theme"] == "dark" and hub.writes[1][2]["slot"] == 1
        assert hub.writes[2][2] == {"type": "activity", "id": "4", "image_base64": _PNG}
        assert hub.activities["activities"][0]["icon"] == "activity_4", (
            "the hub pushes activity_4.png to the remotes only when the activity names it"
        )
        icons = (await c.get("/harmony/hub/icons")).json()
        assert icons["drafts"] == [] and icons["images"] == {"activity_4.png": _PNG}, (
            "the sent icon, read from the hub"
        )
        assert await pool.fetchval("SELECT count(*) FROM harmony_drafts") == 0

        # Nothing to send and the remotes in sync: no write at all.
        hub.writes = []
        assert (await c.post("/harmony/hub/send")).json() == {"sent": [], "pushed": False}
        assert hub.writes == []
        # A push that never reached the remotes is retried alone.
        hub.sync_pending = True
        r = await c.post("/harmony/hub/send")
        assert r.json()["pushed"] is True and [w[0] for w in hub.writes] == ["/api/rf/push-config"]

        assert (await c.delete("/harmony/hub/draft")).json() == {"discarded": 0}

    await _hub_cleanup(pool)
    await pool.close()


async def test_harmony_hub_activity_lifecycle_and_ir(monkeypatch):
    """A new activity carries a temporary ref until Send, which creates it first,
    takes the id it got and moves the drafts naming it (buttons, icon) there; a
    deletion goes last and names the rules still referring to it. Trying a
    command sends it at once; learning one captures a signal into a draft."""
    pool = await pg_pool(min_size=1, max_size=4, init=jsonb_init)
    await apply_migrations(pool, "db/migrations")
    await _hub_cleanup(pool)
    await pool.execute(
        "INSERT INTO users (username, password_hash, role) VALUES ('hubadmin', $1, 'admin')",
        await hash_password("adminpw12"),
    )
    await pool.execute(
        "INSERT INTO adapter_config (adapter, key, value) VALUES ('harmony', 'host', 'hub.test')"
    )
    rule = await pool.fetchval(
        "INSERT INTO automations (name, enabled, definition) VALUES ('zz-hub-sat-off', true, $1) RETURNING id",
        {
            "triggers": [
                {"type": "state", "entity_id": "harmony:hub", "capability": "source", "to": "8"}
            ],
            "actions": [
                {"entity_id": "denon:zz_amp", "capability": "on_off", "command": "turn_off"}
            ],
        },
    )
    script = await pool.fetchval(
        "INSERT INTO automations (name, enabled, definition) VALUES ('zz-hub-tv-script', false, $1) RETURNING id",
        {
            "triggers": [{"entity_id": "opus:zz_tv", "capability": "on_off", "to": True}],
            "script": "def run():\n"
            '    if state("harmony:hub", "source") != "4":\n'
            '        command("harmony:hub", "source", "set_source", "4")\n'
            '    notify("all", "harmony:hub set_source 8")\n',
        },
    )
    typed = await pool.fetchval(
        "INSERT INTO automations (name, enabled, definition) VALUES ('zz-hub-tv-typed', true, $1) RETURNING id",
        {
            "triggers": [{"entity_id": "harmony:hub", "capability": "source", "from": "4"}],
            "conditions": [
                {
                    "kind": "not",
                    "conditions": [
                        {
                            "entity_id": "harmony:hub",
                            "capability": "source",
                            "op": "==",
                            "value": "8",
                        }
                    ],
                }
            ],
            "actions": [
                {
                    "entity_id": "harmony:hub",
                    "capability": "source",
                    "command": "set_source",
                    "args": {"value": "4"},
                }
            ],
        },
    )
    hub = RecordingHub()
    monkeypatch.setattr(
        harmony_hub,
        "client",
        lambda base: httpx.AsyncClient(base_url=base, transport=httpx.MockTransport(hub)),
    )
    appmod.app.state.pool = pool
    appmod.app.state.secret_key = "harmony-hub-test-secret-0123456789abcdef"

    async with AsyncClient(transport=ASGITransport(app=appmod.app), base_url="http://itest") as c:
        assert (
            await c.post("/auth/login", json={"username": "hubadmin", "password": "adminpw12"})
        ).status_code == 200
        acts = (await c.get("/harmony/hub/activities")).json()
        sat_rule = {"id": rule, "name": "zz-hub-sat-off", "enabled": True}
        sat_rules = {
            "triggered": [{**sat_rule, "on": "to"}],
            "requires": [{"id": typed, "name": "zz-hub-tv-typed", "enabled": True, "op": "=="}],
            "starts": [],
        }
        assert acts["rules"]["8"] == sat_rules, (
            "a notify text naming the hub is not a reference; a condition inside a group is"
        )
        assert acts["rules"]["4"] == {
            "triggered": [{"id": typed, "name": "zz-hub-tv-typed", "enabled": True, "on": "from"}],
            "requires": [],
            "starts": [
                {"id": script, "name": "zz-hub-tv-script", "enabled": False},
                {"id": typed, "name": "zz-hub-tv-typed", "enabled": True},
            ],
        }, "a script's set_source counts as a typed one does"

        # A new activity, its buttons and its icon, all under the temporary ref.
        movie = {
            "name": "MOVIE",
            "type": "Custom",
            "icon": "movie",
            "deviceIds": ["2"],
            "startSequence": [],
            "stopSequence": [],
        }
        assert (
            await c.put("/harmony/hub/draft/activity/new-x", json={"body": {**movie, "id": "9"}})
        ).status_code == 422, "the hub gives the id"
        assert (
            await c.put(
                "/harmony/hub/draft/activity/new-x", json={"body": {**movie, "deviceIds": ["77"]}}
            )
        ).status_code == 422
        for bad in (
            {**movie, "deviceIds": [2]},
            {**movie, "startSequence": [{"deviceId": 2, "command": "PowerOn"}]},
        ):
            r = await c.put("/harmony/hub/draft/activity/new-x", json={"body": bad})
            assert r.status_code == 422 and r.json()["detail"] == "hub.device_id_not_string", (
                "the hub refuses a numeric device id with 400 on Send, so the draft must not pass"
            )
        assert (await c.put("/harmony/hub/draft/activity/new-x", json={"body": movie})).json()[
            "changed"
        ] is True
        mapping = (await c.get("/harmony/hub/mapping", params={"slot": 1})).json()
        new_map = copy.deepcopy(_MAPPING)
        new_map["activities"]["new-x"] = {
            "VolumeUp": {
                "type": "command",
                "action": "device_cmd",
                "deviceId": "2",
                "command": "VolumeUp",
            }
        }
        bad_map = copy.deepcopy(new_map)
        bad_map["activities"]["new-x"]["VolumeUp"]["deviceId"] = 2
        r = await c.put(
            "/harmony/hub/draft/mapping/1", json={"etag": mapping["etag"], "body": bad_map}
        )
        assert r.status_code == 422 and r.json()["detail"] == "hub.device_id_not_string", (
            "a mapping goes to the Elite verbatim; the hub refuses a numeric device id"
        )
        assert (
            await c.put(
                "/harmony/hub/draft/mapping/1", json={"etag": mapping["etag"], "body": new_map}
            )
        ).json()["changed"] is True, "a mapping may name a new activity's ref"
        await c.put("/harmony/hub/draft/icon/activity_new-x.png", json={"image_base64": _PNG})

        # Delete SAT TV: the diff names the rule that still refers to it.
        assert (
            await c.put("/harmony/hub/draft/activity-delete/8", json={"etag": "old"})
        ).status_code == 409
        r = await c.put("/harmony/hub/draft/activity-delete/8", json={"etag": acts["etags"]["8"]})
        assert r.json()["rules"] == sat_rules
        d = (await c.get("/harmony/hub/diff")).json()
        by = {(i["kind"], i["ref"]): i for i in d["items"]}
        assert by[("activity", "new-x")]["fields"] == ["new"]
        assert by[("activity_delete", "8")]["rules"]["triggered"][0]["id"] == rule
        assert by[("activity_delete", "8")]["fields"] == ["deleted"]
        assert (await c.get("/harmony/hub/activities")).json()["deleted"] == ["8"]

        # Learn: an IR device only, no signal is said, a signal becomes a draft.
        assert (
            await c.post("/harmony/hub/devices/6/learn", json={"name": "Zoom"})
        ).status_code == 422
        assert (
            await c.post("/harmony/hub/devices/4/learn", json={"name": "Zoom"})
        ).status_code == 422
        hub.devices["devices"].append(
            {"id": "7", "name": "Old TV", "type": "Television", "commands": []}
        )
        r = await c.post("/harmony/hub/devices/7/learn", json={"name": "Zoom", "timeout": 3})
        assert r.status_code == 408, (
            "a device imported from stock firmware keeps its own type and is IR"
        )
        assert (
            await c.post("/harmony/hub/devices/99/learn", json={"name": "Zoom"})
        ).status_code == 404
        r = await c.post("/harmony/hub/devices/2/learn", json={"name": "Zoom", "timeout": 3})
        assert r.status_code == 408 and "No IR signal" in r.json()["params"]["detail"]
        assert ("/api/capture", "", {"timeout": 3}) in hub.writes
        hub.capture = "F9470P0156S00A9"
        r = await c.post("/harmony/hub/devices/2/learn", json={"name": "Zoom"})
        assert r.json()["ref"] == "2:Zoom" and r.json()["capture"]["carrier_hz"] == 38000
        devs = (await c.get("/harmony/hub/devices")).json()
        assert devs["learned"] == [
            {"ref": "2:Zoom", "deviceId": "2", "name": "Zoom", "raw": "F9470P0156S00A9"}
        ]

        # Try: a hub command, a learned one from its code, an unknown one refused.
        hub.writes = []
        assert (
            await c.post("/harmony/hub/devices/2/try", json={"command": "VolumeUp"})
        ).status_code == 200
        assert (
            await c.post("/harmony/hub/devices/2/try", json={"command": "Zoom", "learned": True})
        ).status_code == 200
        assert (
            await c.post("/harmony/hub/devices/2/try", json={"command": "Nope"})
        ).status_code == 404
        assert hub.writes == [
            ("/api/ir-send", "", {"deviceId": "2", "command": "VolumeUp"}),
            ("/api/ir-send", "", {"deviceId": "2", "command": "Zoom", "raw": "F9470P0156S00A9"}),
        ], "try goes straight to the hub, nothing else"

        # Send: create first under a fresh id, the drafts follow it, deletion last.
        hub.writes = []
        r = await c.post("/harmony/hub/send")
        assert r.status_code == 200, r.text
        assert r.json()["sent"][0] == {"kind": "activity", "ref": "new-x", "id": "9"}
        assert [(w[0], w[1]) for w in hub.writes] == [
            ("/api/activity-save", ""),
            ("/api/command-save", ""),
            ("/api/rf-mapping-save", "slot=1"),
            ("/api/custom-icons", ""),
            ("/api/activity-save", ""),
            ("/api/activity-delete", ""),
            ("/api/rf/push-config", ""),
        ]
        assert hub.writes[0][2] == {**movie, "id": "9"}
        assert hub.writes[1][2] == {"deviceId": "2", "name": "Zoom", "raw": "F9470P0156S00A9"}
        assert set(hub.writes[2][2]["activities"]) == {"4", "9"}, (
            "the buttons moved to the hub's id"
        )
        assert hub.writes[3][2]["id"] == "9", "the icon moved to the hub's id"
        assert hub.writes[4][2] == {**movie, "id": "9", "icon": "activity_9"}
        assert hub.writes[5][2] == {"id": "8"}
        assert [a["id"] for a in hub.activities["activities"]] == ["4", "9"]
        assert await pool.fetchval("SELECT count(*) FROM harmony_drafts") == 0

        # A new activity discarded before Send takes its buttons and icon along.
        await c.put("/harmony/hub/draft/activity/new-y", json={"body": movie})
        mapping = (await c.get("/harmony/hub/mapping", params={"slot": 1})).json()
        m2 = copy.deepcopy(mapping["hub"])
        m2["activities"]["new-y"] = {}
        await c.put("/harmony/hub/draft/mapping/1", json={"etag": mapping["etag"], "body": m2})
        await c.put("/harmony/hub/draft/icon/activity_new-y.png", json={"image_base64": _PNG})
        assert (await c.delete("/harmony/hub/draft/activity/new-y")).status_code == 200
        left = await pool.fetch("SELECT kind, ref, body FROM harmony_drafts")
        assert [(r["kind"], r["ref"]) for r in left] == [("mapping", "1")]
        assert "new-y" not in left[0]["body"]["activities"]

    await _hub_cleanup(pool)
    await pool.close()


async def test_harmony_hub_icon_archive(monkeypatch):
    """The screen preview gets the hub's stock icons through the api, kept per
    firmware version and revalidated by etag; a hub without them fails loudly."""
    pool = await pg_pool(min_size=1, max_size=4, init=jsonb_init)
    await apply_migrations(pool, "db/migrations")
    await _hub_cleanup(pool)
    await pool.execute(
        "INSERT INTO users (username, password_hash, role) VALUES ('hubadmin', $1, 'admin')",
        await hash_password("adminpw12"),
    )
    await pool.execute(
        "INSERT INTO adapter_config (adapter, key, value) VALUES ('harmony', 'host', 'hub.test')"
    )
    hub = RecordingHub()
    monkeypatch.setattr(
        harmony_hub,
        "client",
        lambda base: httpx.AsyncClient(base_url=base, transport=httpx.MockTransport(hub)),
    )
    monkeypatch.setattr(harmony_hub, "_archive", harmony_hub._Archive())
    appmod.app.state.pool = pool
    appmod.app.state.secret_key = "harmony-hub-test-secret-0123456789abcdef"

    async with AsyncClient(transport=ASGITransport(app=appmod.app), base_url="http://itest") as c:
        assert (await c.get("/harmony/hub/icons/archive")).status_code == 401, "admin only"
        assert (
            await c.post("/auth/login", json={"username": "hubadmin", "password": "adminpw12"})
        ).status_code == 200

        r = await c.get("/harmony/hub/icons/archive")
        assert r.status_code == 503 and "no icon archive" in r.json()["params"]["detail"], (
            "a hub without the archive fails the preview instead of a preview without icons"
        )

        hub.archive = b"\x1f\x8b" + b"stock icons v1" * 64
        r = await c.get("/harmony/hub/icons/archive")
        assert r.status_code == 200 and r.content == hub.archive
        assert r.headers["content-type"] == "application/gzip"
        tag = r.headers["etag"]
        assert len(tag) > 2
        r = await c.get("/harmony/hub/icons/archive", headers={"If-None-Match": tag})
        assert r.status_code == 304 and r.content == b""
        assert hub.archive_reads == 2, "the same firmware's archive is fetched from the hub once"

        hub.version = "4.0.0"
        hub.archive = b"\x1f\x8b" + b"stock icons v2" * 64
        r = await c.get("/harmony/hub/icons/archive", headers={"If-None-Match": tag})
        assert r.status_code == 200 and r.content == hub.archive and r.headers["etag"] != tag, (
            "new firmware brings its own archive"
        )

    await _hub_cleanup(pool)
    await pool.close()


async def test_harmony_hub_home_items(monkeypatch):
    """A Home item reads with its entity and command, is checked against DIDA's
    switchable entities, and Send gives the hub only its own fields while
    harmony_house takes the rest; an item dropped from the list leaves the table."""
    pool = await pg_pool(min_size=1, max_size=4, init=jsonb_init)
    await apply_migrations(pool, "db/migrations")
    await _hub_cleanup(pool)
    await pool.execute(
        "INSERT INTO users (username, password_hash, role) VALUES ('hubadmin', $1, 'admin')",
        await hash_password("adminpw12"),
    )
    await pool.execute(
        "INSERT INTO adapter_config (adapter, key, value) VALUES ('harmony', 'host', 'hub.test')"
    )
    for eid, caps in (
        ("zzhome:gate", ["on_off"]),
        ("zzhome:lamp", ["on_off", "brightness"]),
        ("zzhome:temp", ["temperature"]),
    ):
        await pool.execute(
            "INSERT INTO entities (entity_id, adapter, capabilities) VALUES ($1, 'zzhome', $2)",
            eid,
            caps,
        )
    hub = RecordingHub()
    monkeypatch.setattr(
        harmony_hub,
        "client",
        lambda base: httpx.AsyncClient(base_url=base, transport=httpx.MockTransport(hub)),
    )
    appmod.app.state.pool = pool
    appmod.app.state.secret_key = "harmony-hub-test-secret-0123456789abcdef"
    gate = {
        "action": "dida_event",
        "item": "gate",
        "label": "Kapija",
        "icon": "gate.png",
        "hold": True,
        "entity": "zzhome:gate",
        "command": "turn_on",
    }
    lamp = {
        "action": "dida_event",
        "item": "lamp",
        "label": "Salon",
        "entity": "zzhome:lamp",
        "command": "toggle",
    }

    async with AsyncClient(transport=ASGITransport(app=appmod.app), base_url="http://itest") as c:
        assert (
            await c.post("/auth/login", json={"username": "hubadmin", "password": "adminpw12"})
        ).status_code == 200
        mapping = (await c.get("/harmony/hub/mapping", params={"slot": 1})).json()

        async def put(house):
            return await c.put(
                "/harmony/hub/draft/mapping/1",
                json={"etag": mapping["etag"], "body": {**_MAPPING, "house": house}},
            )

        for house, named in (
            ([{**lamp, "entity": "zzhome:temp"}], ("hub.entity_not_switchable", "zzhome:temp")),
            ([{**lamp, "entity": "zzhome:none"}], ("hub.entity_not_switchable", "zzhome:none")),
            ([{**lamp, "command": "turn_off"}], ("hub.house_command", None)),
            ([{**lamp, "action": "device_cmd"}], ("hub.house_action", None)),
            ([{**lamp, "item": "toolongkey"}], ("hub.house_item_key", None)),
            ([lamp, {**gate, "item": "lamp"}], ("hub.house_item_twice", "lamp")),
            ([{**lamp, "label": " "}], ("hub.needs_label", None)),
            ([{**lamp, "deviceId": "2"}], ("hub.house_field_unknown", "deviceId")),
            ([{**lamp, "item": f"i{n}"} for n in range(17)], ("hub.house_too_long", 16)),
        ):
            r = await put(house)
            code, value = named
            assert r.status_code == 422 and r.json()["detail"] == code, (named, r.json())
            assert value is None or value in r.json()["params"].values(), (named, r.json())
        assert (await put([gate, lamp])).json()["changed"] is True
        assert (await c.get("/harmony/hub/diff")).json()["items"][0]["fields"] == ["house"]

        assert (await c.post("/harmony/hub/send")).status_code == 200
        sent = next(w[2] for w in hub.writes if w[0] == "/api/rf-mapping-save")
        assert sent["house"] == [
            {
                "action": "dida_event",
                "item": "gate",
                "label": "Kapija",
                "icon": "gate.png",
                "hold": True,
            },
            {"action": "dida_event", "item": "lamp", "label": "Salon"},
        ], "the hub gets only its own fields"
        rows = await pool.fetch(
            "SELECT item, entity_id, command FROM harmony_house WHERE slot = 1 ORDER BY item"
        )
        assert [tuple(r) for r in rows] == [
            ("gate", "zzhome:gate", "turn_on"),
            ("lamp", "zzhome:lamp", "toggle"),
        ]

        mapping = (await c.get("/harmony/hub/mapping", params={"slot": 1})).json()
        assert mapping["hub"]["house"] == [gate, lamp] and mapping["draft"] is None, (
            "the mapping reads with DIDA's fields, and no change is left"
        )
        assert (await c.get("/harmony/hub/diff")).json()["changes"] == 0

        assert (await put([lamp])).json()["changed"] is True
        assert (await c.post("/harmony/hub/send")).status_code == 200
        rows = await pool.fetch("SELECT item FROM harmony_house WHERE slot = 1")
        assert [r["item"] for r in rows] == ["lamp"], (
            "an item the hub no longer has leaves the table"
        )
    await _hub_cleanup(pool)
    await pool.close()


HUB_TOKEN = "pat_3f8a9b0c1d2e3f405162738495a6b7c8"


async def test_the_api_reaches_a_hub_with_login_on_with_the_adapters_token(monkeypatch):
    """With login on the hub answers 401 to whoever brings no token (hub API.md
    11.5); the api's own calls carry the harmony adapter's token as the adapter's do."""
    from dida_core.adapter_config import encrypt_secret

    pool = await pg_pool(min_size=1, max_size=4, init=jsonb_init)
    await apply_migrations(pool, "db/migrations")
    await _hub_cleanup(pool)
    await pool.execute("DELETE FROM adapter_config WHERE adapter = 'harmony' AND key = 'token'")
    await pool.execute(
        "INSERT INTO users (username, password_hash, role) VALUES ('hubadmin', $1, 'admin')",
        await hash_password("adminpw12"),
    )
    await pool.execute(
        "INSERT INTO adapter_config (adapter, key, value) VALUES ('harmony', 'host', 'hub.test')"
    )
    secret = "harmony-hub-token-test-secret-0123456789"
    monkeypatch.setenv("DIDA_SECRET_KEY", secret)
    hub, seen = RecordingHub(), []

    def login(request: httpx.Request) -> httpx.Response:
        seen.append(request.headers.get("authorization"))
        if request.headers.get("authorization") != f"Bearer {HUB_TOKEN}":
            return httpx.Response(401, json={"ok": False, "error": "Unauthorized"})
        return hub(request)

    monkeypatch.setattr(
        harmony_hub,
        "client",
        lambda base: httpx.AsyncClient(base_url=base, transport=httpx.MockTransport(login)),
    )
    appmod.app.state.pool = pool
    appmod.app.state.secret_key = "harmony-hub-test-secret-0123456789abcdef"
    try:
        async with AsyncClient(
            transport=ASGITransport(app=appmod.app), base_url="http://itest"
        ) as c:
            assert (
                await c.post("/auth/login", json={"username": "hubadmin", "password": "adminpw12"})
            ).status_code == 200
            r = await c.get("/harmony/hub/activities")
            assert r.status_code == 503 and "401" in r.json()["params"]["detail"], (
                "no token: the hub's refusal is said"
            )
            assert seen and set(seen) == {None}, "without a token none is sent"
            await pool.execute(
                "INSERT INTO adapter_config (adapter, key, value) VALUES ('harmony', 'token', $1)",
                encrypt_secret(secret, HUB_TOKEN),
            )
            seen.clear()
            r = await c.get("/harmony/hub/activities")
            assert r.status_code == 200, r.text
            assert seen and set(seen) == {f"Bearer {HUB_TOKEN}"}, "every call carries the token"
    finally:
        await pool.execute("DELETE FROM adapter_config WHERE adapter = 'harmony' AND key = 'token'")
        await _hub_cleanup(pool)
        await pool.close()


def _hub_copy(setup: dict[str, Any], stamp: float) -> dict[str, Any]:
    """The broker args the harmony adapter sends: {bundle, icons} as zlib + base64."""
    import hashlib
    import zlib

    plain = json.dumps(
        {
            "bundle": json.dumps({"version": 1, "timestamp": stamp, **setup}),
            "icons": {"activity_12.png": base64.b64encode(b"png").decode()},
        }
    ).encode()
    return {
        "copy": base64.b64encode(zlib.compress(plain)).decode(),
        "sha256": hashlib.sha256(plain).hexdigest(),
    }


async def test_the_broker_keeps_one_encrypted_copy_per_hub_setup(monkeypatch):
    import zlib

    import dida_api.broker as broker
    from dida_core.adapter_config import decrypt_secret

    pool = await pg_pool(min_size=1, max_size=4, init=jsonb_init)
    await apply_migrations(pool, "db/migrations")
    await pool.execute("DELETE FROM harmony_hub_backups")
    secret = "harmony-hub-copy-test-secret-0123456789"
    ctx = broker.Ctx(pool, secret)

    async def keep(args, adapter="harmony"):
        return await broker.answer(ctx, adapter, {"op": "harmony_hub_backup", "args": args})

    try:
        setup = {
            "activities": {"activities": [{"id": "4", "name": "Watch TV"}]},
            "wifi": 'psk="hunter2"',
        }
        first = _hub_copy(setup, 1.0)
        assert await keep(first) == {"result": "new"}
        assert await keep(_hub_copy(setup, 2.0)) == {"result": "same"}, (
            "exported again, the same setup"
        )
        [row] = await pool.fetch("SELECT taken_at, confirmed_at, copy FROM harmony_hub_backups")
        assert row["confirmed_at"] >= row["taken_at"]
        assert "hunter2" not in row["copy"], "the hub's Wi-Fi key is not stored in the clear"
        kept = zlib.decompress(
            base64.b64decode(decrypt_secret(secret, row["copy"], raise_on_error=True))
        )
        assert json.loads(json.loads(kept)["bundle"])["wifi"] == setup["wifi"], (
            "it decrypts to the hub's bundle"
        )

        assert await keep({**first, "sha256": "0" * 64}) == {
            "error": "the hub copy does not match its SHA-256"
        }, "a copy changed on the way is refused"
        assert "not open to frigate" in (await keep(first, adapter="frigate"))["error"]
        assert "no version 1 bundle" in (await keep(_hub_copy({"devices": {}}, 3.0)))["error"]

        monkeypatch.setattr(broker, "HUB_BACKUPS_KEPT", 2)
        for n in range(3):
            assert await keep(_hub_copy({**setup, "devices": {"n": n}}, 10.0 + n)) == {
                "result": "new"
            }
        assert await pool.fetchval("SELECT count(*) FROM harmony_hub_backups") == 2, (
            "the newest setups are kept"
        )
    finally:
        await pool.execute("DELETE FROM harmony_hub_backups")
        await pool.close()


class LoginHub:
    """A hub's login as hub API.md 11 says: off after install (every caller admin),
    an admin account and personal access tokens once on, 401 to a caller without a
    valid token or password. Records icon uploads and imports."""

    def __init__(self, on=False):
        self.on = on
        self.users: dict[str, str] = {"admin": "old-pw"} if on else {}
        self.tokens: dict[str, tuple[str, str]] = {}  # id -> (name, token)
        self.fail_token = False
        self.fail_off = False
        self.icons: list[dict[str, Any]] = []
        self.imports: list[dict[str, Any]] = []
        self.n = 0

    def _basic(self, request) -> str | None:
        h = request.headers.get("authorization", "")
        if not h.startswith("Basic "):
            return None
        user, _, pw = base64.b64decode(h[6:]).decode().partition(":")
        return user if self.users.get(user) == pw else None

    def _allowed(self, request: httpx.Request) -> bool:
        if not self.on:
            return True
        h = str(request.headers.get("authorization", ""))
        return self._basic(request) is not None or (
            h.startswith("Bearer ") and h[7:] in {tok for _n, tok in self.tokens.values()}
        )

    def _auth_action(self, body: dict[str, Any]) -> httpx.Response:
        if body.get("authEnabled") is False and self.fail_off:
            return httpx.Response(500, json={"ok": False, "error": "accounts could not be stored"})
        to_check = None
        if body.get("authUsername"):
            self.users = {body["authUsername"]: body["authPassword"]}
        if body.get("authEnabled") is True and not self.on:
            to_check = {
                "users": [],
                "tokens": [
                    {"id": i, "name": n, "role": "admin"} for i, (n, _t) in self.tokens.items()
                ],
            }
        self.on = body.get("authEnabled", self.on)
        return httpx.Response(200, json={"ok": True, "auth_enabled": self.on, "to_check": to_check})

    def _token_route(self, request: httpx.Request, body: dict[str, Any] | None) -> httpx.Response:
        if request.method == "GET":
            return httpx.Response(
                200,
                json={
                    "ok": True,
                    "tokens": [
                        {"id": i, "name": n, "role": "admin"} for i, (n, _t) in self.tokens.items()
                    ],
                },
            )
        if request.method == "DELETE":
            self.tokens.pop(request.url.params["id"])
            return httpx.Response(200, json={"ok": True})
        if not self.on:
            return httpx.Response(409, json={"ok": False, "error": "authentication is off"})
        if self.fail_token:
            return httpx.Response(500, json={"ok": False, "error": "token file unreadable"})
        self.n += 1
        tid, tok = f"tok_{self.n:08x}", f"pat_{self.n:032x}"
        name = need(body, "the request body")["name"]
        self.tokens[tid] = (name, tok)
        return httpx.Response(
            201, json={"ok": True, "id": tid, "name": name, "role": "admin", "token": tok}
        )

    def _import(self, body: dict[str, Any]) -> httpx.Response:
        self.imports.append(body)
        if "users" in body["payload"]:
            self.on, self.users = True, {"restored": "pw"}
        return httpx.Response(200, json={"ok": True})

    def __call__(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        body: dict[str, Any] | None = json.loads(request.content) if request.content else None
        if not self._allowed(request):
            return httpx.Response(401, json={"ok": False, "error": "Unauthorized"})
        if path == "/api/auth/me":
            return httpx.Response(
                200, json={"ok": True, "auth_enabled": self.on, "authenticated": self.on}
            )
        if path == "/api/activity":
            return httpx.Response(200, json={"activity": "-1"})
        if path == "/api/system-action" and need(body, "the request body").get("action") == "auth":
            return self._auth_action(need(body, "the request body"))
        if path == "/api/auth/tokens":
            return self._token_route(request, body)
        if path == "/api/custom-icons" and request.method == "POST":
            self.icons.append(need(body, "the request body"))
            return httpx.Response(200, json={"ok": True})
        if path == "/import":
            return self._import(need(body, "the request body"))
        return httpx.Response(404)


async def _login_setup(monkeypatch, hub):
    pool = await pg_pool(min_size=1, max_size=4, init=jsonb_init)
    await apply_migrations(pool, "db/migrations")
    await _hub_cleanup(pool)
    await pool.execute("DELETE FROM adapter_config WHERE adapter = 'harmony' AND key = 'token'")
    await pool.execute("DELETE FROM harmony_hub_backups")
    await pool.execute(
        "INSERT INTO users (username, password_hash, role) VALUES ('hubadmin', $1, 'admin')",
        await hash_password("adminpw12"),
    )
    await pool.execute(
        "INSERT INTO adapter_config (adapter, key, value) VALUES ('harmony', 'host', 'hub.test')"
    )
    monkeypatch.setenv("DIDA_SECRET_KEY", "harmony-hub-login-test-secret-0123456789")
    monkeypatch.setattr(
        harmony_hub,
        "client",
        lambda base: httpx.AsyncClient(base_url=base, transport=httpx.MockTransport(hub)),
    )
    appmod.app.state.pool = pool
    appmod.app.state.secret_key = "harmony-hub-test-secret-0123456789abcdef"
    return pool


async def _login_teardown(pool):
    await pool.execute("DELETE FROM adapter_config WHERE adapter = 'harmony' AND key = 'token'")
    await pool.execute("DELETE FROM harmony_hub_backups")
    await _hub_cleanup(pool)
    await pool.close()


async def _stored_token(pool) -> str | None:
    import os

    from dida_core.adapter_config import decrypt_secret

    sealed = await pool.fetchval(
        "SELECT value FROM adapter_config WHERE adapter = 'harmony' AND key = 'token'"
    )
    return (
        None
        if sealed is None
        else decrypt_secret(os.environ["DIDA_SECRET_KEY"], sealed, raise_on_error=True)
    )


async def test_turning_the_hubs_login_on_makes_keeps_and_checks_didas_token(monkeypatch, caplog):
    hub = LoginHub()
    pool = await _login_setup(monkeypatch, hub)
    try:
        async with AsyncClient(
            transport=ASGITransport(app=appmod.app), base_url="http://itest"
        ) as c:
            assert (
                await c.post("/harmony/hub/login", json={"username": "ivo", "password": "x"})
            ).status_code == 401, "admin only"
            assert (
                await c.post("/auth/login", json={"username": "hubadmin", "password": "adminpw12"})
            ).status_code == 200
            assert (await c.get("/harmony/hub/login")).json() == {
                "auth_enabled": False,
                "authenticated": False,
                "token": False,
            }

            hub.tokens["tok_old"] = ("Old script", "pat_" + "a" * 32)
            r = await c.post(
                "/harmony/hub/login", json={"username": "ivo", "password": "s3cret-hub-pw"}
            )
            assert r.status_code == 200, r.text
            assert r.json()["to_check"]["tokens"] == [
                {"id": "tok_old", "name": "Old script", "role": "admin"}
            ], "what the hub lists to check is shown"
            token = await _stored_token(pool)
            assert hub.on and hub.users == {"ivo": "s3cret-hub-pw"}
            assert (
                token
                and token.startswith("pat_")
                and (HUB_TOKEN_NAME, token) in hub.tokens.values()
            )
            assert (await c.get("/harmony/hub/login")).json() == {
                "auth_enabled": True,
                "authenticated": True,
                "token": True,
            }
            assert "s3cret-hub-pw" not in caplog.text, "the password is never logged"

            r = await c.post(
                "/harmony/hub/login", json={"username": "ivo", "password": "s3cret-hub-pw"}
            )
            assert r.status_code == 200 and r.json() == {"to_check": None, "revoked": 1}, (
                "again: the old DIDA token goes"
            )
            assert [n for n, _t in hub.tokens.values()].count(HUB_TOKEN_NAME) == 1
            assert await _stored_token(pool) != token

            r = await c.post("/harmony/hub/login", json={"username": "ivo", "password": "wrong"})
            assert r.status_code == 502 and hub.on, (
                "a wrong password on a hub with login on changes nothing"
            )
    finally:
        await _login_teardown(pool)


async def test_a_token_that_cannot_be_made_turns_the_login_back_off(monkeypatch):
    hub = LoginHub()
    hub.fail_token = True
    pool = await _login_setup(monkeypatch, hub)
    try:
        async with AsyncClient(
            transport=ASGITransport(app=appmod.app), base_url="http://itest"
        ) as c:
            assert (
                await c.post("/auth/login", json={"username": "hubadmin", "password": "adminpw12"})
            ).status_code == 200
            r = await c.post("/harmony/hub/login", json={"username": "ivo", "password": "pw"})
            assert r.status_code == 502 and "login is off again" in r.json()["params"]["detail"], (
                r.text
            )
            assert not hub.on, "DIDA is not locked out of the hub"
            assert await _stored_token(pool) is None

            hub.fail_off = True
            r = await c.post("/harmony/hub/login", json={"username": "ivo", "password": "pw"})
            detail = r.json()["params"]["detail"]
            assert r.status_code == 502 and "login is on and DIDA has no token" in detail, (
                "said out loud"
            )
            assert hub.on and await _stored_token(pool) is None
    finally:
        await _login_teardown(pool)


async def test_a_kept_copy_goes_back_to_the_hub_icons_first_network_kept(monkeypatch):
    import os

    import dida_api.broker as broker

    hub = LoginHub()
    pool = await _login_setup(monkeypatch, hub)
    ctx = broker.Ctx(pool, os.environ["DIDA_SECRET_KEY"])
    setup = {
        "activities": {"activities": [{"id": "4", "name": "Watch TV"}]},
        "wifi": "psk=x",
        "network": "dhcp",
    }
    try:
        assert await broker.answer(
            ctx, "harmony", {"op": "harmony_hub_backup", "args": _hub_copy(setup, 1.0)}
        ) == {"result": "new"}
        async with AsyncClient(
            transport=ASGITransport(app=appmod.app), base_url="http://itest"
        ) as c:
            assert (await c.get("/harmony/hub/copies")).status_code == 401, "admin only"
            assert (
                await c.post("/auth/login", json={"username": "hubadmin", "password": "adminpw12"})
            ).status_code == 200
            [copy_] = (await c.get("/harmony/hub/copies")).json()["copies"]
            assert set(copy_) == {"id", "taken_at", "confirmed_at"}
            assert (await c.post("/harmony/hub/copies/999999/restore")).status_code == 404

            r = await c.post(f"/harmony/hub/copies/{copy_['id']}/restore")
            assert r.status_code == 200, r.text
            assert r.json() == {"icons": 1, "reachable": True, "to_check": None}
            assert hub.icons == [
                {"type": "activity", "id": "12", "image_base64": base64.b64encode(b"png").decode()}
            ]
            [imported] = hub.imports
            assert imported["target"] == "bundle" and "restore_network" not in imported, (
                "the hub's network is kept"
            )
            assert (
                imported["payload"]["activities"] == setup["activities"]
                and imported["payload"]["wifi"] == "psk=x"
            )

            with_users = _hub_copy({**setup, "users": {"users": []}}, 2.0)
            assert (
                await broker.answer(
                    ctx, "harmony", {"op": "harmony_hub_backup", "args": with_users}
                )
            )["result"] == "new"
            newest = (await c.get("/harmony/hub/copies")).json()["copies"][0]
            r = await c.post(f"/harmony/hub/copies/{newest['id']}/restore")
            assert r.status_code == 200 and r.json()["reachable"] is False, (
                "a copy that turns the hub's login on without DIDA's token says DIDA lost the hub"
            )
    finally:
        await _login_teardown(pool)
