from __future__ import annotations

import asyncio
import json
import logging
import time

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

from dida_adapter_harmony.mapping import (
    HUB_ENTITY,
    NAMESPACE,
    POWER_OFF,
    REMOTE_KEYS,
    activity_options,
    build_button_map,
    button_entity,
)

log = logging.getLogger("dida.adapter.harmony")

_UNSET = object()  # sentinel: forces a button-map rebuild on the first sync


class HarmonyAdapter:
    """Drives a HarmonyNG hub (`hub_daemon`'s REST API on :8089), modelled as ONE
    `remote` device:

      * a `source` capability whose value is the current activity and whose
        options are the hub's activities (set_source starts an activity / powers
        off) — the single real, readable state;
      * a fixed cluster of momentary `press` buttons (D-pad / transport / volume)
        as sibling entities. Harmony is a blind remote: a key has no readable
        state, so it is write-only. A press is routed, through the RUNNING
        activity's key map (`GET /api/rf-mapping`), to whichever device owns
        that key.

    REST is stateless, so there is no persistent link: every poll reads the
    hub, and a failed read is the reachability verdict. Implements
    `dida_core.Adapter`."""

    name = NAMESPACE

    def __init__(self) -> None:
        self._host = ""
        self._port = 8089
        self._cfg: AdapterConfig | None = None
        self._bus: Bus | None = None
        self._client: httpx.AsyncClient | None = None
        self._reach: bool | None = None  # last reachability we published (edge-trigger)
        self._name = "Harmony Hub"
        self._by_name: dict[str, str] = {}      # activity name -> id
        self._id_to_name: dict[str, str] = {}   # activity id -> name
        self._options: list[str] = []
        self._rf_activities: dict = {}          # the rf-mapping `activities` object
        self._buttons: dict[str, tuple[str, str]] = {}  # suffix -> (deviceId, command)
        self._cur_activity_id: object = _UNSET
        self._last: dict[str, object] = {}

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
                if host != self._host or port != self._port:
                    # Target changed (set, edited, or cleared) — drop the old client.
                    await self._close_client()
                    self._host, self._port = host, port
                if not self._host:
                    self.status.idle("no hub configured")
                else:
                    if self._client is None:
                        await self._connect()
                    await self._sync()
                    self.status.ok(f"{self._name} · {len(self._options)} activities")
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                self.status.error(str(exc) or "poll failed")
                await self._publish_reach(False, str(exc) or "poll failed")
                log.warning("harmony: poll failed: %s (reconnecting)", exc, exc_info=True)
                await self._close_client()
            await asyncio.sleep(self._cfg.int("poll_seconds", 15) if self._cfg else 15)

    async def _close_client(self) -> None:
        if self._client is not None:
            try:
                await self._client.aclose()
            except Exception:
                log.debug("harmony: client close failed", exc_info=True)
        self._client = None
        self._buttons = {}
        self._cur_activity_id = _UNSET
        self._last.clear()

    async def _connect(self) -> None:
        self.status.connecting(f"{self._host}:{self._port}")
        client = httpx.AsyncClient(base_url=f"http://{self._host}:{self._port}", timeout=10.0)
        # Assign self._client only AFTER the hub answers: a failed probe leaves no
        # half-open client, so we never claim ok() green over a dead hub.
        try:
            acts = await self._get(client, "/api/activities")
            rf = await self._get(client, "/api/rf-mapping?slot=1")
        except Exception:
            await client.aclose()
            raise
        self._client = client
        self._by_name, self._id_to_name, self._options = activity_options(acts)
        self._rf_activities = (rf or {}).get("activities", {}) or {}
        self._name = await self._hub_name(client)
        self._cur_activity_id = _UNSET  # first _sync rebuilds the button map
        await self._publish_reach(True)
        await self._announce()
        log.info("harmony adapter up — %s, %d activities", self._name, len(self._options))

    async def _hub_name(self, client: httpx.AsyncClient) -> str:
        try:
            st = await self._get(client, "/api/status")
            for k in ("name", "hub_name", "hostname"):
                v = st.get(k)
                if isinstance(v, str) and v.strip():
                    return v.strip()
        except Exception:
            log.debug("harmony: hub name read failed", exc_info=True)
        return "Harmony Hub"

    async def _get(self, client: httpx.AsyncClient, path: str) -> dict:
        r = await client.get(path)
        r.raise_for_status()
        return r.json()

    async def _post(self, path: str, body: dict) -> dict:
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
        await self._bus.publish_entity(EntityInfo(
            entity_id=HUB_ENTITY, adapter=NAMESPACE, name=self._name, device_type="remote",
            device=HUB_ENTITY, device_name=self._name, capabilities=["source", "source_options"],
        ))
        for suffix, (_cands, label) in REMOTE_KEYS.items():
            await self._bus.publish_entity(EntityInfo(
                entity_id=button_entity(suffix), adapter=NAMESPACE,
                name=f"{self._name} — {label}", device_type="button",
                device=HUB_ENTITY, device_name=self._name, capabilities=["press"],
            ))

    async def _sync(self) -> None:
        """Publish the current activity as `source`; rebuild the key→device map
        when the activity changes (each activity has its own key map)."""
        if self._client is None or self._bus is None:
            return
        cur = await self._get(self._client, "/api/activity")
        act_id = str(cur.get("activity", "-1"))
        label = POWER_OFF if act_id == "-1" else self._id_to_name.get(act_id, act_id)
        if act_id != self._cur_activity_id:
            self._cur_activity_id = act_id
            self._buttons = build_button_map(self._rf_activities, act_id)
        await self._publish_reach(True)
        await self._publish("source", label)
        await self._publish("source_options", json.dumps(self._options, ensure_ascii=False))

    async def _publish(self, cap: str, value: object) -> None:
        if self._last.get(cap) == value:
            return
        self._last[cap] = value
        assert self._bus is not None
        await self._bus.publish_state(StateUpdate(
            entity_id=HUB_ENTITY, capability=cap, value=value,  # type: ignore[arg-type]
            adapter=NAMESPACE, ts_ns=time.time_ns(), name=self._name,
            device=HUB_ENTITY, device_name=self._name,
        ))

    async def handle_command(self, command: Command) -> None:
        eid = command.entity_id
        # The activity picker on the hub, or a remote key press on a sibling button entity.
        activity = eid == HUB_ENTITY and command.capability == "source"
        if not activity and not (eid.startswith(f"{HUB_ENTITY}_") and command.capability == "press"):
            return
        if self._client is None:
            raise CommandRejected("hub not connected")
        try:
            validate_command(command.capability, command.command)
        except CapabilityError as exc:
            raise CommandRejected(f"bad command: {exc}") from exc
        if not activity:
            await self._press(eid[len(HUB_ENTITY) + 1:])
        elif command.command == "set_source":
            await self._set_source(str(command.args.get("value")))

    async def _set_source(self, value: str) -> None:
        try:
            if value == POWER_OFF:
                await self._post("/api/poweroff", {})
            else:
                act_id = self._by_name.get(value)
                if act_id is None:
                    raise CommandRejected(f"unknown activity {value!r}")
                await self._post("/api/activity", {"activity": act_id})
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

    async def stop(self) -> None:
        await self._close_client()
