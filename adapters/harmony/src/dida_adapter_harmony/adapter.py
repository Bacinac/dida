from __future__ import annotations

import asyncio
import base64
import contextlib
import hashlib
import json
import logging
import os
import re
import time
import zlib
from typing import Any

import aiohttp
import httpx
from dida_core import (
    AdapterConfig,
    Bus,
    CapabilityError,
    Command,
    CommandRejected,
    EntityInfo,
    StateUpdate,
    set_reachable,
    validate_command,
)
from dida_core.broker import Broker
from dida_core.capabilities import Value
from dida_core.health import StatusReporter
from dida_core.jsonshape import is_object
from home_core.tasks import spawn

from dida_adapter_harmony import notify as notify_pictures
from dida_adapter_harmony.mapping import (
    HUB_ENTITY,
    NAMESPACE,
    NOTIFY_REASONS,
    NOTIFY_TEXT_MAX,
    NOTIFY_TITLE_MAX,
    POWER_OFF,
    REMOTE_KEYS,
    activity_options,
    build_button_map,
    button_entity,
    fit_folded,
    remote_entity,
    remote_slot,
    screen_slots,
)

log = logging.getLogger("dida.adapter.harmony")

_UNSET = object()  # sentinel: forces a button-map rebuild on the first sync

# Pace of a held remote key (see `_emit_button`). A tap is released well inside
# the delay, so it stays one press.
HOLD_DELAY_S = 0.5
HOLD_INTERVAL_S = 0.2
HOLD_MAX_S = 8.0

# Config files of the hub (API.md 10.10) that the catalog is read from: the
# activities, the button map of the remote slots, and the devices a key routes to.
CATALOG_FILES = frozenset({"activities", "remote_map", "devices"})

# A notification is answered 202 at once; the hub needs about 10 s to reach a
# remote in light standby and about 6 s more for the largest body (API.md 7.7).
NOTIFY_POLL_S = 1.0
NOTIFY_WAIT_S = 30.0
# Only a frame the api minted for a notification is fetched (dida.camera.snap):
# the adapter holds no camera credentials and follows no other URL. The api hands
# out the browser's path (`/api/snap/<name>`, behind the UI's /api proxy); its own
# route, which this adapter reaches directly, is `/snap/<name>`.
SNAP_PATH = re.compile(r"^/api(/snap/[A-Za-z0-9_-]{16,64}\.jpg)$")

# The hub is the only record of its own setup, so a copy of it goes to the api
# (into Postgres, which DIDA's backups carry) once a day and after each change of
# it. Changes come in bursts while somebody edits, so a copy waits until the hub
# has been quiet for a while; a failed copy is tried again after a pause rather
# than on every poll, since the hub runs one export at a time.
BACKUP_EVERY_S = 24 * 3600
BACKUP_SETTLE_S = 120.0
BACKUP_RETRY_S = 600.0
# Uploaded icons (API.md 1.8) are not in the hub's bundle; they are listed and
# served under this path only.
CUSTOM_ICON_PATH = re.compile(r"^/assets/icons/[A-Za-z0-9_.-]{1,63}\.png$")


class HarmonyAdapter:
    """Drives a HarmonyNG hub (`hub_daemon`'s REST API on :8089), modelled as ONE
    `remote` device:

      * a `source` capability whose value is the current activity's hub id and
        whose options are the hub's activity ids, named in `source_labels`
        (set_source starts an activity by id / powers off with "-1") — the single
        real, readable state. A rule keys on the id, so renaming an activity on
        the hub never silently unbinds it;
      * a fixed cluster of momentary `press` buttons (D-pad / transport / volume)
        as sibling entities. Harmony is a blind remote: a key has no readable
        state, so it is write-only. A press is routed, through the RUNNING
        activity's key map (`GET /api/rf-mapping`), to whichever device owns
        that key.

    REST is stateless, so there is no persistent link: every poll reads the
    hub, and a failed read is the reachability verdict. Implements
    `dida_core.Adapter`."""

    # Handed over by the runner before start().
    status: StatusReporter
    broker: Broker

    name = NAMESPACE

    def __init__(self) -> None:
        self._host = ""
        self._port = 8089
        self._token = ""
        self._cfg: AdapterConfig | None = None
        self._bus: Bus | None = None
        self._client: httpx.AsyncClient | None = None
        self._reach: bool | None = None  # last reachability we published (edge-trigger)
        self._name = "Harmony Hub"
        self._labels: dict[str, str] = {}  # activity id -> name, PowerOff first
        self._options: list[str] = []  # activity ids, in the hub's display order
        self._rf_activities: dict[str, Any] = {}  # the rf-mapping `activities` object
        self._buttons: dict[str, tuple[str, str]] = {}  # suffix -> (deviceId, command)
        self._cur_activity_id: object = _UNSET
        self._last: dict[str, Value] = {}
        self._session: aiohttp.ClientSession | None = None
        self._ws_task: asyncio.Task[None] | None = None
        self._cfg_version: object = None  # last hub_config_version seen on /ws
        self._catalog_dirty = False  # a live config change asks the REST loop to re-read
        self._cfg_mtimes: dict[str, object] = {}  # catalog file -> mtime from the last /ws snapshot
        self._btn_announced: set[str] = set()  # remote-slot button entities already declared
        self._repeats: dict[
            int, asyncio.Task[None]
        ] = {}  # remote slot -> the held key's repeat ticks
        self._screens: dict[int, str] = {}  # slot -> product name, remotes with a screen
        self._icon: bytes | None = None  # the notification tile, encoded once
        self._api_url = os.environ.get("DIDA_API_URL", "").rstrip("/")
        self._backup_due: float = 0.0  # monotonic time the next copy of the hub's setup is due

    async def start(self, bus: Bus) -> None:
        self._bus = bus
        self._cfg = AdapterConfig("harmony", self.broker)
        # Supervise: config is re-read EVERY tick so setting the host/port in the
        # UI takes effect without a container restart, and an unconfigured adapter
        # doesn't park itself forever.
        while True:
            try:
                await self._cfg.load()
                host = (self._cfg.get("host") or "").strip()
                port = self._cfg.int("port", 8089)
                token = (self._cfg.get("token") or "").strip()
                if (host, port, token) != (self._host, self._port, self._token):
                    # Target or credential changed (set, edited, or cleared) — drop the old client.
                    await self._close_client()
                    self._host, self._port, self._token = host, port, token
                if not self._host:
                    self.status.idle("no hub configured")
                else:
                    if self._client is None:
                        await self._connect()
                    if self._catalog_dirty:
                        await self._refresh_catalog()
                    await self._sync()
                    self._ensure_ws()
                    await self._maybe_backup()
                    self.status.ok(f"{self._name} · {len(self._options)} activities")
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                why = str(exc) or type(exc).__name__
                self.status.error(why)
                await self._publish_reach(False, why)
                # an unreachable hub (its own restart) needs no stack; anything else does
                log.warning(
                    "harmony: poll failed: %s (reconnecting)",
                    why,
                    exc_info=not isinstance(
                        exc, (httpx.TransportError, aiohttp.ClientConnectionError)
                    ),
                )
                await self._close_client()
            await asyncio.sleep(self._cfg.int("poll_seconds", 15) if self._cfg else 15)

    async def _close_client(self) -> None:
        if self._ws_task is not None:
            self._ws_task.cancel()
            with contextlib.suppress(Exception):
                await asyncio.gather(self._ws_task, return_exceptions=True)
            self._ws_task = None
        if self._session is not None:
            with contextlib.suppress(Exception):
                await self._session.close()
            self._session = None
        if self._client is not None:
            try:
                await self._client.aclose()
            except Exception:
                log.debug("harmony: client close failed", exc_info=True)
        self._client = None
        self._buttons = {}
        self._cur_activity_id = _UNSET
        self._last.clear()
        self._cfg_version = None
        self._catalog_dirty = False
        self._cfg_mtimes = {}
        self._btn_announced.clear()
        self._stop_repeats()

    async def _connect(self) -> None:
        self.status.connecting(f"{self._host}:{self._port}")
        client = httpx.AsyncClient(
            base_url=f"http://{self._host}:{self._port}", timeout=10.0, headers=self._auth_headers()
        )
        # Assign self._client only AFTER the hub answers: a failed probe leaves no
        # half-open client, so we never claim ok() green over a dead hub.
        try:
            acts = await self._get(client, "/api/activities")
            rf = await self._get(client, "/api/rf-mapping?slot=1")
        except Exception:
            await client.aclose()
            raise
        self._client = client
        self._labels, self._options = activity_options(acts)
        self._rf_activities = (rf or {}).get("activities", {}) or {}
        self._name = await self._hub_name(client)
        self._screens = await self._read_screens(client)
        self._cur_activity_id = _UNSET  # first _sync rebuilds the button map
        await self._publish_reach(True)
        await self._announce()
        log.info("harmony adapter up — %s, %d activities", self._name, len(self._options))

    def _auth_headers(self) -> dict[str, str]:
        """The hub's access token (API.md 11.3) on every request, the /ws upgrade
        included. A hub with login off ignores it."""
        return {"Authorization": f"Bearer {self._token}"} if self._token else {}

    async def _hub_name(self, client: httpx.AsyncClient) -> str:
        try:
            st = await self._get(client, "/api/status")
            for k in ("name", "hub_name", "hostname"):
                v = st.get(k)
                if isinstance(v, str) and v.strip():
                    return str(v.strip())
        except Exception:
            log.debug("harmony: hub name read failed", exc_info=True)
        return "Harmony Hub"

    async def _read_screens(self, client: httpx.AsyncClient) -> dict[int, str]:
        """The paired remotes with a screen. RF status comes from `hub_rf`, a
        separate daemon: when it does not answer, the hub itself is still up, so
        the remotes known so far are kept and the failure is logged."""
        try:
            return screen_slots(await self._get(client, "/api/rf/status"))
        except (httpx.HTTPError, ValueError) as exc:
            log.warning("harmony: RF status unreadable, remote screens unchanged: %s", exc)
            return self._screens

    async def _get(self, client: httpx.AsyncClient, path: str) -> dict[str, Any]:
        r = await client.get(path)
        if r.status_code in (401, 403):
            raise PermissionError(
                f"the hub refused {path} (HTTP {r.status_code}): "
                "set the hub's access token on the Harmony adapter"
            )
        r.raise_for_status()
        return r.json()

    async def _post(self, path: str, body: dict[str, Any]) -> dict[str, Any]:
        if self._client is None:
            raise CommandRejected("hub not connected")
        r = await self._client.post(path, json=body)
        r.raise_for_status()
        return r.json()

    async def _publish_reach(self, ok: bool, detail: str = "") -> None:
        """The hub's reachability, published on a CHANGE only."""
        if self._bus is None or self._reach == ok:
            return
        self._reach = ok
        await set_reachable(self._bus, HUB_ENTITY, NAMESPACE, ok, detail="" if ok else detail)

    async def _announce(self) -> None:
        """Declare the hub (source picker) + every remote key (press buttons),
        all grouped under the one hub device card."""
        assert self._bus is not None
        await self._bus.publish_entity(
            EntityInfo(
                entity_id=HUB_ENTITY,
                adapter=NAMESPACE,
                name=self._name,
                device_type="remote",
                device=HUB_ENTITY,
                device_name=self._name,
                capabilities=["source", "source_options", "source_labels"],
            )
        )
        for suffix, (_cands, label) in REMOTE_KEYS.items():
            await self._bus.publish_entity(
                EntityInfo(
                    entity_id=button_entity(suffix),
                    adapter=NAMESPACE,
                    name=f"{self._name} — {label}",
                    device_type="button",
                    device=HUB_ENTITY,
                    device_name=self._name,
                    capabilities=["press"],
                )
            )
        for slot in sorted(self._screens):
            await self._announce_remote(slot)

    def _remote_name(self, slot: int) -> str:
        return f"{self._name} — remote {slot}"

    async def _announce_remote(self, slot: int) -> None:
        """The remote in one slot: its keys are a `button` event source; a remote
        with a screen also reports what became of the last notification."""
        assert self._bus is not None
        eid = remote_entity(slot)
        caps = ["button"]
        if slot in self._screens:
            caps += ["notify_state", "notify_error"]
        self._btn_announced.add(eid)
        await self._bus.publish_entity(
            EntityInfo(
                entity_id=eid,
                adapter=NAMESPACE,
                name=self._remote_name(slot),
                device_type="button",
                device=HUB_ENTITY,
                device_name=self._name,
                capabilities=caps,
            )
        )

    async def _sync(self) -> None:
        """Publish the current activity as `source`; rebuild the key→device map
        when the activity changes (each activity has its own key map)."""
        if self._client is None or self._bus is None:
            return
        cur = await self._get(self._client, "/api/activity")
        act_id = str(cur.get("activity", POWER_OFF))
        if act_id != self._cur_activity_id:
            self._cur_activity_id = act_id
            self._buttons = build_button_map(self._rf_activities, act_id)
        await self._publish_reach(True)
        await self._publish_catalog()
        await self._publish("source", act_id)

    # --- live /ws event ingest -------------------------------------------------
    # The REST poll is the reachability + catalog authority; the hub's /ws stream
    # is a live overlay on top of it: it pushes activity changes the instant they
    # happen (no poll latency), reports the paired remote's PHYSICAL key presses
    # as a `button` event source (so automations can bind a remote key to Big
    # Screen / the gate / anything), and flags a `hub_config_version` bump so the
    # catalog is re-read without waiting for a reconnect. A /ws drop is harmless:
    # the poll keeps running and `_ensure_ws` respawns the consumer.

    def _ensure_ws(self) -> None:
        """Keep exactly one /ws consumer alive; the poll loop calls this every
        tick and a consumer that dropped (hub restart, blip) is respawned."""
        if self._ws_task is not None and not self._ws_task.done():
            return
        self._ws_task = spawn(self._ws_consume(), log=log, name="harmony ws")

    async def _ws_consume(self) -> None:
        """One pass over one /ws connection: the opening snapshot, then live
        `activity_state` / `button` / `rf_status` pushes. Never raises into the
        poll loop — that loop owns reachability."""
        host, port = self._host, self._port
        if not host:
            return
        try:
            if self._session is None:
                self._session = aiohttp.ClientSession()
            async with self._session.ws_connect(
                f"http://{host}:{port}/ws",
                heartbeat=30.0,
                headers=self._auth_headers(),
            ) as ws:
                log.info("harmony: /ws connected")
                async for msg in ws:
                    if msg.type in (aiohttp.WSMsgType.TEXT, aiohttp.WSMsgType.BINARY):
                        try:
                            await self._on_ws(json.loads(msg.data))
                        except Exception:
                            log.debug("harmony: bad /ws frame", exc_info=True)
                    elif msg.type in (aiohttp.WSMsgType.CLOSED, aiohttp.WSMsgType.ERROR):
                        break
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            log.debug("harmony: /ws ended: %s", exc, exc_info=True)
        finally:
            # A release cannot arrive on a dropped stream: a held key stops here.
            self._stop_repeats()

    async def _on_ws(self, frame: object) -> None:
        if not is_object(frame):
            return
        kind = frame.get("type")
        if kind == "snapshot":
            rf = frame.get("rf_status")
            if isinstance(rf, dict):
                self._note_cfg_version(rf.get("hub_config_version"))
            cfg = frame.get("config")
            if isinstance(cfg, dict):
                self._note_cfg_mtimes(cfg.get("files"))
            act = frame.get("activity_state")
            if isinstance(act, dict):
                await self._on_activity_state(act)
        elif kind == "activity_state":
            await self._on_activity_state(frame)
        elif kind == "button":
            await self._emit_button(frame)
        elif kind == "rf_status":
            self._note_cfg_version(frame.get("hub_config_version"))
        elif kind == "config_changed":
            self._note_cfg_files(frame.get("files"))
            self._backup_soon()

    async def _on_activity_state(self, frame: dict[str, Any]) -> None:
        """A live activity change pushed by the hub — publish `source` at once
        instead of waiting for the next poll."""
        if self._bus is None:
            return
        act_id = str(frame.get("activity", POWER_OFF))
        if act_id != self._cur_activity_id:
            self._cur_activity_id = act_id
            self._buttons = build_button_map(self._rf_activities, act_id)
        await self._publish("source", act_id)

    def _note_cfg_version(self, version: object) -> None:
        """Remember the hub's config version; a change queues a catalog re-read
        for the poll loop (the first value seen just seeds the baseline)."""
        if version is None:
            return
        if self._cfg_version is None:
            self._cfg_version = version
            return
        if version != self._cfg_version:
            self._cfg_version = version
            self._catalog_dirty = True
            self._backup_soon()
            log.info("harmony: hub config changed (v=%s) — catalog refresh queued", version)

    def _note_cfg_files(self, files: object) -> None:
        """A config file written on the hub; one the catalog comes from queues a
        re-read. The hub's config version does not move on every such write."""
        changed = CATALOG_FILES.intersection(files) if isinstance(files, list) else set()
        if changed:
            self._catalog_dirty = True
            log.info(
                "harmony: hub config files %s changed — catalog refresh queued",
                ", ".join(sorted(changed)),
            )

    def _note_cfg_mtimes(self, files: object) -> None:
        """The config mtimes a /ws snapshot carries. A snapshot after a /ws drop
        whose catalog files moved means a write happened while nobody listened;
        the first snapshot of a connection only seeds them (connect read it all)."""
        if not isinstance(files, dict):
            return
        mtimes = {k: files.get(k) for k in CATALOG_FILES}
        if self._cfg_mtimes and mtimes != self._cfg_mtimes:
            self._catalog_dirty = True
            self._backup_soon()
            log.info(
                "harmony: hub config files changed while /ws was down — catalog refresh queued"
            )
        self._cfg_mtimes = mtimes

    async def _refresh_catalog(self) -> None:
        """Re-read activities + the key map after a live config change, so the
        picker and press routing follow the hub without a reconnect. The dirty
        flag clears only on a clean re-read."""
        if self._client is None:
            return
        acts = await self._get(self._client, "/api/activities")
        rf = await self._get(self._client, "/api/rf-mapping?slot=1")
        self._labels, self._options = activity_options(acts)
        self._rf_activities = (rf or {}).get("activities", {}) or {}
        self._screens = await self._read_screens(self._client)
        self._cur_activity_id = _UNSET  # force a button-map rebuild on the next _sync
        self._catalog_dirty = False
        await self._announce()
        await self._publish_catalog()
        log.info("harmony: catalog refreshed — %d activities", len(self._options))

    async def _emit_button(self, frame: dict[str, Any]) -> None:
        """A physical key on the paired remote, reported by the hub over /ws.
        Modelled as a momentary `button` event source, one entity per remote
        slot: its value is the key name (`btn`, or `btn:hold`/`btn:release` for
        the non-press phases). Write-nothing — automations react to it. No dedup:
        every press is an event.

        Holding a key is ours to pace: the hub reports only the press and the
        release (v3.1.2 keeps its own hold repeats off the event bus), so from
        HOLD_DELAY_S after the press we tick `btn:hold` every HOLD_INTERVAL_S
        until the release. A rule that steps the Marantz volume on `VolumeUp` and
        on `VolumeUp:hold` then keeps stepping while the key is down. HOLD_MAX_S
        caps it, because a release lost on the radio would otherwise run the
        volume to the top. A hub `hold` frame is dropped, so a firmware that does
        forward its repeats cannot double the cadence."""
        if self._bus is None:
            return
        btn = frame.get("button")
        if not btn:
            return
        slot = frame.get("slot", 1)
        action = frame.get("action", "press")
        if action == "hold":
            return
        eid = remote_entity(slot)
        name = self._remote_name(slot)
        if eid not in self._btn_announced:
            await self._announce_remote(slot)
        self._stop_repeat(slot)
        await self._publish_button(eid, name, str(btn) if action == "press" else f"{btn}:{action}")
        if action == "press":
            self._repeats[slot] = spawn(
                self._repeat_hold(slot, eid, name, str(btn)),
                log=log,
                name=f"harmony hold {btn}",
            )

    async def _repeat_hold(self, slot: int, eid: str, name: str, btn: str) -> None:
        await asyncio.sleep(HOLD_DELAY_S)
        deadline = time.monotonic() + HOLD_MAX_S
        while time.monotonic() < deadline:
            await self._publish_button(eid, name, f"{btn}:hold")
            await asyncio.sleep(HOLD_INTERVAL_S)
        log.warning(
            "harmony: %s on remote %s held past %.0f s without a release — repeat stopped",
            btn,
            slot,
            HOLD_MAX_S,
        )

    def _stop_repeat(self, slot: int) -> None:
        task = self._repeats.pop(slot, None)
        if task is not None:
            task.cancel()

    def _stop_repeats(self) -> None:
        for slot in list(self._repeats):
            self._stop_repeat(slot)

    async def _publish_button(self, eid: str, name: str, value: str) -> None:
        assert self._bus is not None
        await self._bus.publish_state(
            StateUpdate(
                entity_id=eid,
                capability="button",
                value=value,
                adapter=NAMESPACE,
                ts_ns=time.time_ns(),
                name=name,
                device=HUB_ENTITY,
                device_name=self._name,
            )
        )

    async def _publish_catalog(self) -> None:
        """The picker's ids and their names, labels first: a consumer that sees a
        new id already has the name to show for it."""
        await self._publish("source_labels", json.dumps(self._labels, ensure_ascii=False))
        await self._publish("source_options", json.dumps(self._options, ensure_ascii=False))

    async def _publish(self, cap: str, value: Value) -> None:
        if self._last.get(cap) == value:
            return
        self._last[cap] = value
        assert self._bus is not None
        await self._bus.publish_state(
            StateUpdate(
                entity_id=HUB_ENTITY,
                capability=cap,
                value=value,
                adapter=NAMESPACE,
                ts_ns=time.time_ns(),
                name=self._name,
                device=HUB_ENTITY,
                device_name=self._name,
            )
        )

    async def handle_command(self, command: Command) -> None:
        eid = command.entity_id
        slot = remote_slot(eid)
        if slot is not None:
            # A remote takes a notification on its screen and its Home items' states:
            # its keys are events it reports, never commands.
            if command.capability == command.command == "notify":
                await self._notify(slot, command.args)
            elif command.capability == command.command == "house_state":
                await self._house_state(slot, command.args)
            else:
                raise CommandRejected(
                    f"{eid} takes only notify or house_state, not {command.capability}/{command.command}"
                )
            return
        # The activity picker on the hub, or a remote key press on a sibling button entity.
        activity = eid == HUB_ENTITY and command.capability == "source"
        if not activity and not (
            eid.startswith(f"{HUB_ENTITY}_") and command.capability == "press"
        ):
            return
        if self._client is None:
            raise CommandRejected("hub not connected")
        try:
            validate_command(command.capability, command.command)
        except CapabilityError as exc:
            raise CommandRejected(f"bad command: {exc}") from exc
        if not activity:
            await self._press(eid[len(HUB_ENTITY) + 1 :])
        elif command.command == "set_source":
            await self._set_source(str(command.args.get("value")))

    async def _set_source(self, value: str) -> None:
        try:
            if value == POWER_OFF:
                await self._post("/api/poweroff", {})
            elif value in self._labels:
                await self._post("/api/activity", {"activity": value})
            else:
                raise CommandRejected(f"unknown activity id {value!r} (known: {self._labels})")
            await asyncio.sleep(2)
            await self._sync()
        except CommandRejected:
            raise
        except Exception as exc:
            raise CommandRejected(f"set_source failed: {exc}") from exc

    async def _press(self, suffix: str) -> None:
        target = self._buttons.get(suffix)
        if target is None:
            # A key the running activity (or PowerOff) does not bind — a universal
            # remote key that just does nothing here. Not an error.
            log.info("harmony: key %r not bound in the current activity", suffix)
            return
        dev_id, fn = target
        try:
            await self._post("/api/ir-send", {"deviceId": dev_id, "command": fn})
        except Exception as exc:
            raise CommandRejected(f"press {suffix} failed: {exc}") from exc

    # --- notification on a remote's screen (API.md 7.7) ------------------------

    async def _notify(self, slot: int, args: dict[str, Any]) -> None:
        """Send one notification and wait for the remote's verdict. The hub answers
        202 at once and keeps the outcome on GET; a remote in deep standby never
        answers, the hub does not keep it for later, and that ends as `failed`."""
        if self._client is None:
            raise CommandRejected("hub not connected")
        if slot not in self._screens:
            raise CommandRejected(f"remote {slot} has no screen")
        title = str(args.get("title") or "DIDA")
        text = str(args.get("message") or args.get("value") or "")
        body: dict[str, object] = {
            "title": fit_folded(title, NOTIFY_TITLE_MAX),
            "icon": base64.b64encode(await self._notify_icon()).decode(),
        }
        if text:
            body["text"] = fit_folded(text, NOTIFY_TEXT_MAX)
        frame = await self._notify_frame(str(args.get("image") or ""))
        if frame is not None:
            body["frame"] = base64.b64encode(frame).decode()
        path = f"/api/rf/notify?slot={slot}"
        try:
            r = await self._client.post(path, json=body)
        except httpx.HTTPError as exc:
            raise CommandRejected(f"notify to remote {slot} failed: {exc}") from exc
        reply = _json(r)
        if r.status_code in (400, 409):
            raise CommandRejected(
                f"notify to remote {slot}: {reply.get('error') or f'HTTP {r.status_code}'}"
            )
        nid = reply.get("id")
        if r.status_code != 202 or not isinstance(nid, int):
            # Firmware without notifications never answers 202 with an id: ours says
            # 404 "no such route", stock v3.1.2 the RF status with 200 (API.md 7).
            raise CommandRejected(
                f"hub firmware has no notifications (HTTP {r.status_code}, no id)"
            )
        await self._publish_notify(slot, "sending", "")
        state, reason, error = await self._notify_outcome(path, nid)
        if state != "shown":
            await self._publish_notify(slot, state, reason)
            # A remote asleep is where it usually is, not a fault: the verdict says
            # so, and a raise would put command_failed in front of everyone.
            if reason == "asleep":
                log.info("harmony: notification %s not shown, remote %s is asleep", nid, slot)
                return
            raise CommandRejected(f"notify to remote {slot}: {reason} ({error})")
        await self._publish_notify(slot, state, "")
        log.info("harmony: notification %s shown on remote %s", nid, slot)

    async def _house_state(self, slot: int, args: dict[str, Any]) -> None:
        """Whether each Home item of the remote is on, by item key (API.md 7.8)."""
        if self._client is None:
            raise CommandRejected("hub not connected")
        bad = [k for k, v in args.items() if v not in ("on", "off", "unknown")]
        if bad:
            raise CommandRejected(
                f"house_state for remote {slot}: {bad[0]} is not on, off or unknown"
            )
        try:
            r = await self._client.post(f"/api/rf/house-state?slot={slot}", json={"states": args})
        except httpx.HTTPError as exc:
            raise CommandRejected(f"house_state to remote {slot} failed: {exc}") from exc
        if r.status_code != 200:
            raise CommandRejected(
                f"house_state to remote {slot}: {_json(r).get('error') or f'HTTP {r.status_code}'}"
            )

    async def _notify_outcome(self, path: str, nid: int) -> tuple[str, str, str]:
        """The hub's verdict as (state, reason code, sentence). A failed verdict
        whose code DIDA does not know is the hub's fault, never sleep."""
        deadline = time.monotonic() + NOTIFY_WAIT_S
        while time.monotonic() < deadline:
            await asyncio.sleep(NOTIFY_POLL_S)
            if self._client is None:
                return "failed", "hub", "hub disconnected while the notification was sent"
            try:
                cur = await self._get(self._client, path)
            except (httpx.HTTPError, ValueError) as exc:
                log.warning("harmony: notify state unreadable, asking again: %s", exc)
                continue
            if cur.get("id") != nid:
                return "failed", "hub", "the hub lost track of the notification"
            state = cur.get("state")
            if state == "shown":
                return "shown", "", ""
            if state == "failed":
                code = cur.get("code")
                error = str(cur.get("error") or "the remote did not take it")
                if code not in NOTIFY_REASONS:
                    return "failed", "hub", f"unknown code {code!r}: {error}"
                return "failed", str(code), error
        return "failed", "hub", f"no verdict from the hub within {NOTIFY_WAIT_S:.0f} s"

    async def _notify_icon(self) -> bytes:
        if self._icon is None:
            self._icon = await asyncio.to_thread(notify_pictures.icon_png)
        return self._icon

    async def _notify_frame(self, image: str) -> bytes | None:
        """The camera frame the api minted for this notification, fitted to the
        remote. A notification that loses its picture still goes out."""
        if not image:
            return None
        snap = SNAP_PATH.match(image)
        if snap is None or not self._api_url:
            log.warning("harmony: notification frame %r not fetched (api %r)", image, self._api_url)
            return None
        try:
            async with httpx.AsyncClient(timeout=8.0) as api:
                r = await api.get(f"{self._api_url}{snap.group(1)}")
                r.raise_for_status()
            return await asyncio.to_thread(notify_pictures.frame_jpeg, r.content)
        except Exception as exc:
            log.warning("harmony: notification frame dropped: %s", exc, exc_info=True)
            return None

    async def _publish_notify(self, slot: int, state: str, error: str) -> None:
        assert self._bus is not None
        for cap, value in (("notify_state", state), ("notify_error", error)):
            await self._bus.publish_state(
                StateUpdate(
                    entity_id=remote_entity(slot),
                    capability=cap,
                    value=value,
                    adapter=NAMESPACE,
                    ts_ns=time.time_ns(),
                    name=self._remote_name(slot),
                    device=HUB_ENTITY,
                    device_name=self._name,
                )
            )

    # --- a copy of the hub's setup (API.md 9.1) --------------------------------

    def _backup_soon(self) -> None:
        """The hub's setup changed: copy it once the hub has been quiet for
        BACKUP_SETTLE_S, each further change pushing the copy back."""
        self._backup_due = time.monotonic() + BACKUP_SETTLE_S

    async def _maybe_backup(self) -> None:
        if self._client is None or time.monotonic() < self._backup_due:
            return
        try:
            stored = await self._backup()
        except Exception as exc:
            # The api's hub_backup_stale alert is what says it out loud; the copy is
            # tried again after a pause, not on every poll.
            self._backup_due = time.monotonic() + BACKUP_RETRY_S
            log.warning(
                "harmony: copy of the hub's setup failed, retry in %.0f s: %s",
                BACKUP_RETRY_S,
                exc,
                exc_info=not isinstance(exc, httpx.TransportError),
            )
            return
        self._backup_due = time.monotonic() + BACKUP_EVERY_S
        log.info("harmony: copy of the hub's setup taken (%s)", stored)

    async def _backup(self) -> str:
        """Read the hub's bundle and its uploaded icons and hand them to the api,
        which keeps them. The bundle's own CRC is checked, so a body cut short on
        the way is never kept as a copy."""
        assert self._client is not None
        r = await self._client.get("/export/bundle")
        if r.status_code in (401, 403):
            raise PermissionError(f"the hub refused /export/bundle (HTTP {r.status_code})")
        r.raise_for_status()
        body = r.content
        crc = r.headers.get("x-checksum-crc32")
        if crc is None or int(crc, 16) != zlib.crc32(body):
            raise ValueError(f"the bundle's CRC32 {crc!r} does not match its {len(body)} bytes")
        bundle = json.loads(body)
        if not isinstance(bundle, dict) or bundle.get("version") != 1 or "activities" not in bundle:
            raise ValueError("the hub's bundle is not a version 1 bundle with activities")
        icons = await self._custom_icons()
        # Compressed: the request travels as one bus message, and the uploaded icons
        # alone may reach 512 kB (API.md 1.8).
        copy = json.dumps({"bundle": body.decode(), "icons": icons}).encode()
        return str(
            await self.broker.call(
                "harmony_hub_backup",
                copy=base64.b64encode(zlib.compress(copy, 9)).decode(),
                sha256=hashlib.sha256(copy).hexdigest(),
            )
        )

    async def _custom_icons(self) -> dict[str, str]:
        """filename → base64 PNG of each icon uploaded to the hub. One that does
        not come fails the copy: a copy without it would not bring the setup back."""
        assert self._client is not None
        listed: object = await self._get(self._client, "/api/custom-icons")
        if not isinstance(listed, list):
            raise ValueError("the hub's list of uploaded icons is not a list")
        out: dict[str, str] = {}
        for item in listed:
            url = str(item.get("url") or "")
            if not CUSTOM_ICON_PATH.match(url):
                raise ValueError(f"uploaded icon at {url!r} is not under /assets/icons/")
            r = await self._client.get(url)
            r.raise_for_status()
            out[url.rsplit("/", 1)[1]] = base64.b64encode(r.content).decode()
        return out

    async def stop(self) -> None:
        await self._close_client()


def _json(r: httpx.Response) -> dict[str, Any]:
    try:
        out = r.json()
    except ValueError:
        return {}
    return out if isinstance(out, dict) else {}
