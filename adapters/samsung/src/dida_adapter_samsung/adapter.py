"""Samsung appliances adapter — washers, dryers and their kin over the appliance's
own OCF interface, no SmartThings cloud in the path.

Each appliance holds one CoAP-over-DTLS session: the adapter finds the secure port
the appliance advertises in its public directory, authenticates with a certificate
it minted itself (`credential`), reads the `/device/0` collection every poll and
takes the appliance's own pushes in between. A write is read back, because an
appliance answers "changed" to a command it then ignores.
Implements `dida_core.Adapter`.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import threading
import time
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

import cbor2
from dida_core import (
    AdapterConfig,
    Bus,
    Command,
    CommandRejected,
    EntityInfo,
    StateUpdate,
    emit_journal,
    forget_reachable,
    set_reachable,
)
from dida_core.broker import Broker
from dida_core.capabilities import Value
from dida_core.health import StatusReporter
from dida_core.need import need
from home_core.tasks import spawn

from dida_adapter_samsung import credential
from dida_adapter_samsung.mapping import (
    DELAY_END,
    DELAY_MODES,
    DELAY_NOW,
    DELAY_OFF,
    DELAY_START,
    NAMESPACE,
    OBSERVE_PATHS,
    SEED_PATH,
    WASHER_PATHS,
    Refused,
    Write,
    delay_for,
    delay_left,
    delay_write,
    device_type,
    entity_id,
    flatten,
    has_delay,
    kind,
    machine_state,
    programme,
    readings,
    remote_control,
    setting_write,
    settings,
    title,
    took,
    washer_selection,
    write_for,
)

log = logging.getLogger("dida.adapter.samsung")

_CONTENT = 69  # CoAP 2.05
_UNAUTHORIZED = 129  # CoAP 4.01
_FALLBACK_PORTS = (5684, *range(49152, 49161))
_HANDSHAKE_TIMEOUT = 12.0
_RETRY_FIRST = 5.0
_RETRY_MAX = 60.0
# One lost poll on Wi-Fi is not an appliance that has gone: unreachable is said
# only after a run of failed sessions.
_MISSES_BEFORE_UNREACHABLE = 3
# The appliance applies a write a moment after acknowledging it.
_READ_BACK = (0.5, 1.0, 2.0)


class CertificateRefused(Exception):
    """The appliance completed the session and then denied the certificate's identity."""


def _hosts(raw: str) -> list[str]:
    out: list[str] = []
    for line in raw.replace(",", "\n").splitlines():
        host = line.strip()
        if host and host not in out:
            out.append(host)
    return out


class Link:
    """One appliance's session. Blocking; the adapter calls it from worker threads."""

    def __init__(self, host: str, cert_pem: str, key_pem: str, on_push) -> None:
        self._host = host
        self._cert = cert_pem
        self._key = key_pem
        self._on_push = on_push
        self._session = None
        self._guard = threading.Lock()

    def _port(self) -> int:
        from smartthings_local.protocol.dtls_probe import probe_dtls_ports
        from smartthings_local.protocol.ocf_discovery import discover_ocf_secure_ports

        advertised = tuple(discover_ocf_secure_ports(self._host).ports)
        probe = probe_dtls_ports(self._host, advertised or _FALLBACK_PORTS)
        if probe.selected_port is None:
            raise ConnectionError(f"{self._host} answers on no secure port ({probe.outcome})")
        return probe.selected_port

    def open(self) -> None:
        from smartthings_local.protocol.auth import CertificateAuth
        from smartthings_local.protocol.dtls_session import DtlsCoapSession

        session = DtlsCoapSession(
            self._host,
            self._port(),
            auth=CertificateAuth.from_memory(self._cert, self._key),
            on_notification=self._on_push,
        )
        session.connect(timeout=_HANDSHAKE_TIMEOUT)
        session.start_reader()
        self._session = session

    def _live(self) -> Any:  # smartthings_local ships no types
        if self._session is None:
            raise ConnectionError(f"no session with {self._host}")
        return self._session

    def read(self, path: tuple[str, ...]):
        with self._guard:
            code, payload = self._live().get(list(path))
        if int(code) == _UNAUTHORIZED:
            raise CertificateRefused(self._host)
        if int(code) != _CONTENT:
            raise RuntimeError(f"/{'/'.join(path)} answered CoAP code {int(code)}")
        return cbor2.loads(payload) if payload else None

    def write(self, path: tuple[str, ...], body: dict[str, Any]) -> None:
        with self._guard:
            code, _ = self._live().post(list(path), cbor2.dumps(body))
        if int(code) == _UNAUTHORIZED:
            raise CertificateRefused(self._host)
        if int(code) >> 5 != 2:
            raise RuntimeError(f"/{'/'.join(path)} refused the write with CoAP code {int(code)}")

    def observe(self, paths) -> None:
        with self._guard:
            for path in paths:
                self._live().subscribe(list(path))

    def close(self) -> None:
        session, self._session = self._session, None
        if session is not None:
            with contextlib.suppress(Exception):
                session.close()


class Appliance:
    def __init__(self, host: str) -> None:
        self.host = host
        self.link: Link | None = None
        self.task: asyncio.Task[None] | None = None
        self.res: dict[str, dict[str, Any]] = {}
        self.device_id = ""
        self.kind = ""
        self.entity = ""
        self.name = ""
        self.announced: tuple[Any, ...] | None = None
        self.state: dict[str, Value] = {}
        self.settings: set[str] = set()
        self.selection: dict[str, Any] | None = None
        # The delay as a person set it; the appliance itself holds only a countdown.
        self.delay_mode = DELAY_OFF
        self.delay_at: int | None = None
        # Whether a person chose that time. Until one does, it is the earliest end
        # and follows the clock, so it is never a stale time from hours ago.
        self.delay_set = False
        self.reachable: bool | None = None
        self.misses = 0
        self.error = ""
        self.wake = asyncio.Event()


class SamsungAdapter:
    # Handed over by the runner before start().
    status: StatusReporter
    broker: Broker | None

    name = NAMESPACE

    def __init__(self) -> None:
        self._bus: Bus | None = None
        self.broker = None
        self._cfg: AdapterConfig | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._tz = ZoneInfo("UTC")  # the house's, read at start
        self._cert = ""
        self._key = ""
        self._known: dict[str, dict[str, Any]] = {}  # host → {"di", "kind"}, kept across restarts
        self._appliances: dict[str, Appliance] = {}

    # --- persisted, adapter-managed ----------------------------------------

    async def _load_credential(self) -> None:
        raw = await need(self.broker, "the broker").call("stored", key="_credential")
        blob = json.loads(raw) if raw else {}
        if blob.get("cert") and blob.get("key"):
            self._cert, self._key = blob["cert"], blob["key"]
            return
        self._cert, self._key = await asyncio.to_thread(credential.mint)
        await need(self.broker, "the broker").call(
            "store", key="_credential", value=json.dumps({"cert": self._cert, "key": self._key})
        )
        log.info("samsung: minted the client certificate")

    async def _load_known(self) -> None:
        raw = await need(self.broker, "the broker").call("stored", key="_devices")
        blob = json.loads(raw) if raw else {}
        self._known = blob if isinstance(blob, dict) else {}

    async def _remember(self, a: Appliance) -> None:
        entry = {"di": a.device_id, "kind": a.kind}
        if self._known.get(a.host) != entry:
            self._known[a.host] = entry
            await need(self.broker, "the broker").call(
                "store", key="_devices", value=json.dumps(self._known)
            )
            log.info("samsung: %s is %s %s", a.host, a.kind, a.device_id)

    # --- lifecycle ---------------------------------------------------------

    async def start(self, bus: Bus) -> None:
        self._bus = bus
        self._loop = asyncio.get_running_loop()
        self._cfg = AdapterConfig(NAMESPACE, self.broker)
        await self._cfg.load()
        await self._load_credential()
        await self._load_known()
        self._tz = ZoneInfo((await need(self.broker, "the broker").call("house"))["tz"])
        spawn(self._cfg.poll_loop(), log=log, name="samsung config poll")
        while True:
            await self._reconcile()
            self._report()
            await asyncio.sleep(2)

    async def _reconcile(self) -> None:
        assert self._cfg is not None
        wanted = _hosts(self._cfg.get("hosts"))
        for host in [h for h in self._appliances if h not in wanted]:
            await self._drop(self._appliances.pop(host))
        for host in wanted:
            if host not in self._appliances:
                a = Appliance(host)
                self._identify(a, self._known.get(host) or {})
                self._appliances[host] = a
                a.task = spawn(self._serve(a), log=log, name=f"samsung {host}")

    async def _drop(self, a: Appliance) -> None:
        if a.task is not None:
            a.task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await a.task
        if a.entity:
            forget_reachable(a.entity, NAMESPACE)

    def _report(self) -> None:
        if not self._appliances:
            self.status.idle("no appliance address — Settings → Adapters")
            return
        failed = [f"{a.name or a.host}: {a.error}" for a in self._appliances.values() if a.error]
        if failed:
            self.status.error("; ".join(failed))
            return
        waiting = [a.host for a in self._appliances.values() if not a.reachable]
        if waiting:
            self.status.connecting(f"connecting to {', '.join(waiting)}")
            return
        self.status.ok(
            " · ".join(
                f"{a.name} {a.state.get('enum') or ('on' if a.state.get('on_off') else 'off')}"
                for a in self._appliances.values()
            )
        )

    @staticmethod
    def _identify(a: Appliance, known: dict[str, Any]) -> None:
        if known.get("di"):
            a.device_id = str(known["di"])
            a.kind = str(known.get("kind") or "appliance")
            a.entity = entity_id(a.device_id)
            a.name = title(a.kind)

    # --- one appliance -----------------------------------------------------

    async def _serve(self, a: Appliance) -> None:
        assert self._cfg is not None
        retry = _RETRY_FIRST
        while True:
            a.link = Link(
                a.host,
                self._cert,
                self._key,
                lambda href, payload, a=a: self._pushed(a, href, payload),
            )
            try:
                await asyncio.to_thread(a.link.open)
                described = await asyncio.to_thread(a.link.read, ("oic", "d"))
                # A session completes for any certificate; only an authorised read says
                # this one is accepted.
                await asyncio.to_thread(a.link.read, ("oic", "sec", "acl"))
                if not isinstance(described, dict) or not described.get("di"):
                    raise RuntimeError("the appliance names no device id")
                self._identify(a, {"di": described["di"], "kind": kind(described.get("rt"))})
                await self._remember(a)
                await asyncio.to_thread(a.link.observe, OBSERVE_PATHS)
                if a.kind == "washer":
                    await asyncio.to_thread(a.link.observe, WASHER_PATHS)
                retry = _RETRY_FIRST
                while True:
                    a.res = flatten(await asyncio.to_thread(a.link.read, SEED_PATH))
                    await self._record_selection(a)
                    await self._project(a)
                    await self._reach(a, True)
                    a.misses, a.error = 0, ""
                    with contextlib.suppress(TimeoutError):
                        await asyncio.wait_for(
                            a.wake.wait(), timeout=max(2, self._cfg.int("poll_seconds", 15))
                        )
                    a.wake.clear()
            except asyncio.CancelledError:
                await asyncio.to_thread(a.link.close)
                raise
            except CertificateRefused:
                a.error = "the appliance refused DIDA's certificate"
                log.error(
                    "samsung: %s refused the certificate — this firmware needs another credential",
                    a.host,
                )
            except Exception as exc:
                a.error = str(exc) or type(exc).__name__
                log.warning(
                    "samsung: %s session lost: %s",
                    a.host,
                    exc,
                    exc_info=log.isEnabledFor(logging.DEBUG),
                )
            await asyncio.to_thread(a.link.close)
            a.misses += 1
            if a.misses >= _MISSES_BEFORE_UNREACHABLE:
                a.error = a.error or "not answering"
                await self._reach(a, False, a.error)
            await asyncio.sleep(retry)
            retry = min(_RETRY_MAX, retry * 2)

    async def _reach(self, a: Appliance, ok: bool, detail: str = "") -> None:
        if not a.entity or a.reachable == ok:
            return
        a.reachable = ok
        await set_reachable(self._bus, a.entity, NAMESPACE, ok, detail=detail)

    def _pushed(self, a: Appliance, href: str, payload: bytes) -> None:
        # Reader thread: hand the push to the loop and return at once.
        if self._loop is not None:
            self._loop.call_soon_threadsafe(self._take_push, a, href, payload)

    def _take_push(self, a: Appliance, href: str, payload: bytes) -> None:
        try:
            rep = cbor2.loads(payload) if payload else None
        except (cbor2.CBORDecodeError, ValueError) as exc:
            log.warning("samsung: %s pushed an unreadable %s: %s", a.host, href, exc)
            return
        if not isinstance(rep, dict) or not a.res:
            return
        path = tuple(href.strip("/").split("/"))
        if a.kind == "washer" and path in WASHER_PATHS:
            a.wake.set()
            return
        if a.kind == "washer" and path in (
            ("operational", "state", "vs", "0"),
            ("power", "vs", "0"),
        ):
            a.wake.set()
        a.res["/" + href.strip("/")] = rep
        spawn(self._project(a), log=log, name=f"samsung push {a.host}")

    async def _record_selection(self, a: Appliance) -> None:
        # A push covers just one resource. Pair the course and settings only from a full read.
        selected = washer_selection(a.res)
        if selected == a.selection:
            return
        a.selection = selected
        if selected is not None:
            await emit_journal(
                self._bus,
                "washer_programme",
                entity_id=a.entity,
                device_key=a.entity,
                source=f"adapter:{NAMESPACE}",
                message=selected["course"] or "",
                data={
                    **selected,
                    "remaining_seconds": programme(a.res),
                    "delay_seconds": delay_left(a.res),
                    "smart_control": remote_control(a.res),
                },
            )

    async def _project(self, a: Appliance) -> None:
        assert self._bus is not None
        found = readings(a.res)
        caps = [r.cap for r in found]
        sig = (tuple(caps), a.name)
        if a.announced != sig:
            await self._bus.publish_entity(
                EntityInfo(
                    entity_id=a.entity,
                    adapter=NAMESPACE,
                    capabilities=caps,
                    name=a.name,
                    device=a.entity,
                    device_name=a.name,
                    device_type=device_type(set(caps)),
                    native_key=a.device_id,
                )
            )
            a.announced = sig
        # No per-reading category or diagnostic flag: the engine stamps the ENTITY with
        # each update's flags, and all of an appliance's readings share one entity, so a
        # diagnostic energy reading would hide the whole appliance from the plan.
        for r in found:
            if a.state.get(r.cap) == r.value:
                continue
            a.state[r.cap] = r.value
            await self._bus.publish_state(
                StateUpdate(
                    entity_id=a.entity,
                    capability=r.cap,
                    value=r.value,
                    adapter=NAMESPACE,
                    ts_ns=time.time_ns(),
                    unit=r.unit,
                    name=a.name,
                    device=a.entity,
                    device_name=a.name,
                )
            )
        for s in settings(a.res):
            entity = f"{a.entity}:{s.key}"
            name = f"{a.name} {s.name}"
            if entity not in a.settings:
                await self._bus.publish_entity(
                    EntityInfo(
                        entity_id=entity,
                        adapter=NAMESPACE,
                        capabilities=["enum", "enum_options"],
                        name=name,
                        device=a.entity,
                        device_name=a.name,
                    )
                )
                a.settings.add(entity)
            # With Smart Control off the appliance takes no setting, so it offers none
            # but the one it holds: the selector shows the value and has nothing to pick.
            options = s.options if remote_control(a.res) else (s.value,)
            for cap, value in (("enum_options", json.dumps(list(options))), ("enum", s.value)):
                if a.state.get(f"{s.key}/{cap}") == value:
                    continue
                a.state[f"{s.key}/{cap}"] = value
                await self._bus.publish_state(
                    StateUpdate(
                        entity_id=entity,
                        capability=cap,
                        value=value,
                        adapter=NAMESPACE,
                        ts_ns=time.time_ns(),
                        name=name,
                        device=a.entity,
                        device_name=a.name,
                    )
                )

        if has_delay(a.res):
            await self._project_delay(a)

    def _now(self) -> int:
        """The second of the house's day."""
        now = datetime.now(self._tz)
        return now.hour * 3600 + now.minute * 60 + now.second

    async def _project_delay(self, a: Appliance) -> None:
        assert self._bus is not None
        left = delay_left(a.res)
        running = machine_state(a.res) == "run"
        if left == 0:
            if a.delay_mode in (DELAY_START, DELAY_END) and a.delay_set:
                # A delay that was sent has run out, or was cleared at the appliance.
                a.delay_mode, a.delay_set = (DELAY_NOW if running else DELAY_OFF), False
            elif a.delay_mode in (DELAY_OFF, DELAY_NOW):
                a.delay_mode = DELAY_NOW if running else DELAY_OFF
        elif a.delay_mode in (DELAY_OFF, DELAY_NOW):
            # Set at the appliance, or before this process started: all the board
            # says is when the cycle ends.
            a.delay_mode = DELAY_END
            a.delay_at = ((self._now() + left) // 60) % 1440
            a.delay_set = True
        if a.delay_at is None or not a.delay_set:
            a.delay_at = (-(-(self._now() + programme(a.res)) // 60)) % 1440
        idle = remote_control(a.res) and machine_state(a.res) == "stop"
        options = DELAY_MODES if idle else (a.delay_mode,)
        for key, label, caps, values in (
            (
                "delay",
                "Start",
                ["enum", "enum_options"],
                (("enum_options", json.dumps(list(options))), ("enum", a.delay_mode)),
            ),
            ("delay_at", "Time", ["time"], (("time", a.delay_at),)),
        ):
            entity = f"{a.entity}:{key}"
            name = f"{a.name} {label}"
            if entity not in a.settings:
                await self._bus.publish_entity(
                    EntityInfo(
                        entity_id=entity,
                        adapter=NAMESPACE,
                        capabilities=caps,
                        name=name,
                        device=a.entity,
                        device_name=a.name,
                    )
                )
                a.settings.add(entity)
            for cap, value in values:
                if a.state.get(f"{key}/{cap}") == value:
                    continue
                a.state[f"{key}/{cap}"] = value
                await self._bus.publish_state(
                    StateUpdate(
                        entity_id=entity,
                        capability=cap,
                        value=value,
                        adapter=NAMESPACE,
                        ts_ns=time.time_ns(),
                        name=name,
                        device=a.entity,
                        device_name=a.name,
                    )
                )

    # --- commands ----------------------------------------------------------

    def _delay_command(
        self, a: Appliance, setting: str, command: Command, args: dict[str, Any]
    ) -> tuple[Write | None, str, int, bool]:
        """What a command on when the programme starts, or on its time, means: the
        write, if the appliance is to hear of it, and the choice and time to keep
        once it took. A clock choice made before its time waits for the time: only
        a time a person set is sent."""
        mode, at, chosen = a.delay_mode, a.delay_at, a.delay_set
        if setting == "delay":
            if command.command != "set_option" or args.get("value") not in DELAY_MODES:
                raise Refused(f"the delay takes {', '.join(DELAY_MODES)}")
            mode = str(args["value"])
        else:
            value = args.get("value")
            if command.command != "set_time" or not isinstance(value, int) or not 0 <= value < 1440:
                raise Refused("the delay time is a minute of the day")
            at, chosen = value, True
        if at is None:
            raise Refused("this appliance has no delay")
        if mode == DELAY_NOW:
            if setting != "delay":
                return None, a.delay_mode, at, chosen  # a time alone starts nothing
            if delay_left(a.res):
                raise Refused("a delay is set: turn it off first")
            return write_for("enum", "set_option", {"value": "run"}, a.res), DELAY_NOW, at, chosen
        if mode == DELAY_OFF:
            if setting == "delay":
                chosen = False  # the time follows the clock again
            # Nothing to clear is nothing to send: the time is only kept for later.
            write = delay_write(0, a.res) if delay_left(a.res) or setting == "delay" else None
        elif not chosen:
            write = None
        else:
            write = delay_write(delay_for(mode, at, self._now(), programme(a.res)), a.res)
        return write, mode, at, chosen

    async def handle_command(self, command: Command) -> None:
        owner, _, setting = command.entity_id.partition(":")[2].partition(":")
        a = next((x for x in self._appliances.values() if x.entity == entity_id(owner)), None)
        if a is None or a.link is None or not a.res:
            raise CommandRejected(f"{command.entity_id} is not connected")
        args = dict(command.args or {})
        kept: tuple[str, int, bool] | None = None
        try:
            if setting in ("delay", "delay_at"):
                write, mode, at, chosen = self._delay_command(a, setting, command, args)
                kept = (mode, at, chosen)
            elif setting:
                write = setting_write(setting, command.command, args, a.res)
            else:
                write = write_for(command.capability, command.command, args, a.res)
        except Refused as exc:
            raise CommandRejected(str(exc)) from exc
        if write is not None:
            try:
                await asyncio.to_thread(a.link.write, write.path, write.body)
                rep = await self._read_back(a, write)
            except CommandRejected:
                raise
            except Exception as exc:
                raise CommandRejected(f"{command.command} failed: {exc}") from exc
            a.res[write.href] = rep
        if kept is not None:
            a.delay_mode, a.delay_at, a.delay_set = kept
        log.info(
            "samsung: %s %s sent to %s (%s)",
            command.capability,
            command.command,
            a.name,
            command.source or "?",
        )
        await self._project(a)
        a.wake.set()

    @staticmethod
    async def _read_back(a: Appliance, write: Write) -> dict[str, Any]:
        rep = None
        for delay in _READ_BACK:
            await asyncio.sleep(delay)
            rep = await asyncio.to_thread(need(a.link, "the link").read, write.path)
            if isinstance(rep, dict) and took(write, rep):
                return rep
        raise CommandRejected("the appliance acknowledged the command and did not act on it")

    async def stop(self) -> None:
        for a in self._appliances.values():
            if a.task is not None:
                a.task.cancel()
            if a.link is not None:
                await asyncio.to_thread(a.link.close)
