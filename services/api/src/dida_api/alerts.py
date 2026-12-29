"""System-health alerting — the rule-driven layer on top of the metrics surface.

An in-process evaluator (spawned in the API lifespan) polls the same health
snapshot `/system/stats` exposes — engine backlog, history buffer drops, adapter
offline count — plus two the API reads directly (automations auto-disabled by
their failure breaker, in Postgres; state-disk free space, via statvfs), evaluates
the seeded threshold rules with a per-rule anti-flap hold, and on a rule crossing
into alarm:

  - records a `fired` row in ClickHouse alert_history,
  - notifies the chosen recipients (critical severity only) unless that alert is
    silenced,
  - holds the alert active (in memory) so /system/alerts shows it live.

When the condition clears it records `resolved` and notifies again. Rules are
seeded (migration 0028) and tunable by an admin via /system/alert-rules;
recipients live in app_settings `alert_recipients` (/system/alert-recipients),
silences in `alert_silences` (/system/alerts/silence).

Deliberately NOT device automations: system health is not a device capability, so
routing it through the canonical entity model would pollute the capability
vocabulary and clutter the device pickers. This is a purpose-built ops watchdog
that reuses the one notify delivery path (bus → notify adapter → Web Push). Core
services are watched here too: engine, automation and journal each answer
`dida.alive.<service>` with the age of their own health marker (service_down),
because docker leaves an `unhealthy` container running and nothing else would say
so. The one thing this process cannot report is its own death, nor a dead bus or
Postgres under it — that stays with a watcher outside the box polling /healthz.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import time
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

import asyncpg
import httpx
from dida_core import app_setting, prepare_command, set_app_setting, slug
from dida_core.adapter_config import read_adapter_config
from dida_core.heating import validate_settings
from dida_core.liveness import LIVENESS_SERVICES, STALE_AFTER_S, liveness_subject
from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field

from dida_api import emergency
from dida_api.auth import AuthUser, current_user, require_admin
from dida_api.backup import _BACKUP_DIR
from dida_api.errors import Refusal
from dida_api.heating import SETTINGS_KEY as HEATING_KEY
from dida_api.system import _gather

log = logging.getLogger("dida.api.alerts")

router = APIRouter(tags=["alerts"])

POLL_S = 30  # evaluation cadence; hold_s thresholds are wall-clock, independent of this
STATE_PATH = os.environ.get("DIDA_STATE_PATH", "/state")  # its filesystem = the pg/ch/nats disk

_ROW = ["ts", "key", "scope", "severity", "event", "message", "params", "value"]
RECIPIENTS_KEY = "alert_recipients"
NOTIFY_CTL = "dida.notify.ctl"
DEFAULT_LOCALE = "hr"  # the UI's default too, for a user who never picked one


@dataclass(frozen=True)
class Msg:
    """An alert's words as data: an English template (the key in `translations`)
    and the values for its `{name}` placeholders. The page and the push each say
    it in their reader's language; the log and alert_history keep the template."""

    text: str
    params: dict[str, Any] = field(default_factory=dict)

    def render(self, catalog: dict[str, str] | None = None, lang: str = "en") -> str:
        out = (catalog or {}).get(self.text, self.text)
        for name, value in self.params.items():
            out = out.replace("{" + name + "}", _fmt(value, lang))
        return out


def _fmt(value, lang: str) -> str:
    if isinstance(value, bool) or not isinstance(value, int):
        return str(value)
    return f"{value:,}".replace(",", "." if lang == "hr" else ",")


async def catalog(pool, lang: str, keys: list[str]) -> dict[str, str]:
    if lang == "en" or not keys:
        return {}
    rows = await pool.fetch(
        "SELECT key, value FROM translations WHERE lang = $1 AND key = ANY($2::text[])", lang, keys
    )
    return {r["key"]: r["value"] for r in rows}


async def say(pool, lang: str, *msgs: Msg) -> list[str]:
    """Each message in `lang`, through the `translations` table."""
    words = await catalog(pool, lang, [m.text for m in msgs])
    return [m.render(words, lang) for m in msgs]


async def target_locales(pool) -> dict[str, str]:
    """notify target → the language of the user behind it."""
    rows = await pool.fetch("SELECT username, locale FROM users")
    return {f"notify:{slug(r['username'])}": r["locale"] or DEFAULT_LOCALE for r in rows}


async def alert_recipients(pool) -> list[str]:
    raw = await app_setting(pool, RECIPIENTS_KEY)
    return [str(r) for r in json.loads(raw)] if raw else []


async def notify_routes(app) -> list[str] | None:
    """The notify targets that can actually reach a device right now, or None when
    the notify adapter does not answer."""
    try:
        resp = await app.state.bus.nc.request(NOTIFY_CTL, b'{"action": "routes"}', timeout=3)
        return [str(r) for r in json.loads(resp.data)["routes"]]
    except Exception:
        log.debug("notify routes not answered", exc_info=True)
        return None


def _newest_backup_age_h() -> float | None:
    """Hours since the newest backup was written, or None when there is not one.

    Read from the directory rather than from the scheduler's own record: a job
    that believes it ran and a file that exists are different claims, and it was
    the second one that stopped being true."""
    newest = 0.0
    try:
        with os.scandir(_BACKUP_DIR) as entries:
            for entry in entries:
                if entry.is_file() and (
                    entry.name.endswith(".dump") or entry.name.endswith(".tar.gz")
                ):
                    newest = max(newest, entry.stat().st_mtime)
    except OSError:
        return None
    if not newest:
        return None
    return max(0.0, (time.time() - newest) / 3600.0)


def _emergency_copy_age_h() -> float | None:
    """Hours since the emergency install last restored its copy of the house, which
    deploy/emergency/serve.sh marks beside the backups; None on a house that has no
    emergency install, which has never been copied."""
    try:
        return max(
            0.0,
            (time.time() - os.stat(os.path.join(_BACKUP_DIR, "emergency-copied")).st_mtime)
            / 3600.0,
        )
    except FileNotFoundError:
        return None


def _emergency_conditions(
    rules: dict[str, dict[str, Any]],
) -> list[tuple[str, str, bool, float, Msg]]:
    out: list[tuple[str, str, bool, float, Msg]] = []
    if "emergency_holding" in rules:
        holding = emergency.holding()
        out.append(
            (
                "emergency_holding",
                "",
                holding,
                1.0 if holding else 0.0,
                Msg("The emergency install is running the house")
                if holding
                else Msg("The house runs on its own installation"),
            )
        )
    if "emergency_copy_stale" in rules:
        hours = _emergency_copy_age_h()
        thr = rules["emergency_copy_stale"]["threshold"] or 1
        out.append(
            (
                "emergency_copy_stale",
                "",
                hours is not None and hours > thr,
                float(hours if hours is not None else -1),
                Msg(
                    "The emergency install last copied the house {hours} h ago",
                    {"hours": round(hours or 0)},
                ),
            )
        )
    return out


REVISION_FILE = os.environ.get("DIDA_REVISION_FILE", "/app/revision.json")
#: Seconds a peer's answer to /version is kept, so a check every POLL_S does not
#: ask the other house every half minute.
PEER_VERSION_TTL_S = 300


def _own_release() -> tuple[int, str, float] | None:
    """This install's release (count, version) and hours since it was stamped, or
    None when it has none (a checkout the hooks never stamped). deploy/upgrade.sh
    writes revision.json once the build succeeded, just before the stack comes up."""
    try:
        with open(REVISION_FILE, encoding="utf-8") as fh:
            rev = json.load(fh)
        age_h = max(0.0, (time.time() - os.stat(REVISION_FILE).st_mtime) / 3600.0)
        return int(rev["count"]), str(rev["version"]), age_h
    except OSError, ValueError, KeyError, TypeError:
        return None


def _emergency_release() -> tuple[int, str] | None:
    """The release the emergency install runs, as its last copy reported it
    (deploy/emergency/sync.sh → serve.sh `copied <count> <version>`)."""
    try:
        with open(os.path.join(_BACKUP_DIR, "emergency-copied"), encoding="utf-8") as fh:
            count, version = fh.read().split()
        return int(count), version
    except OSError, ValueError:
        return None


def _disk_free_pct(path: str) -> float | None:
    """Percent of the filesystem at `path` that is free, or None if it can't be
    stat'd. In the API container /state is a subdir of DIDA_STATE_HOST, the one
    tier that also backs postgres/clickhouse/nats — so this tracks the disk that
    actually fills."""
    try:
        st = os.statvfs(path)
    except OSError:
        return None
    if st.f_blocks == 0:
        return None
    return 100.0 * st.f_bavail / st.f_blocks


# Room statuses that mean the controller cannot do its job there (heating.py's
# vocabulary), each with what to tell the person who has to go and look.
_HEATING_FAULTS = {
    "valve_error": "Heating, {room}: the valve head does not take its setpoint or reports a fault",
    "stale": "Heating, {room}: no fresh temperature reading, the room is not heated",
    "no_sensor": "Heating, {room}: no temperature sensor, the room is not heated",
}

_HEATING_ROOMS_SQL = (
    "SELECT cs.entity_id, cs.value #>> '{}' AS status, "
    "COALESCE(a.name, a.kind, cs.entity_id) AS nm "
    "FROM current_state cs "
    "LEFT JOIN areas a ON cs.entity_id = 'heating:room:' || a.id "
    "WHERE cs.entity_id LIKE 'heating:room:%' AND cs.capability = 'text' "
    "ORDER BY cs.entity_id"
)

# The boiler is judged the way the controller judges it: no on_off row, or a row
# on a device its adapter has declared unreachable, is a state nobody knows.
_BOILER_SQL = (
    "SELECT EXISTS (SELECT 1 FROM current_state WHERE entity_id = $1 AND capability = 'on_off') "
    "AS reported, d.reachable "
    "FROM (SELECT $1::text AS eid) q "
    "LEFT JOIN entities e ON e.entity_id = q.eid "
    "LEFT JOIN devices d ON d.device_key = e.device_key"
)

# What the BABA mirror publishes per install (adapters/baba): `watchdog` and
# `backup` text entities under the install's device, which goes unreachable when
# the install stops sending its health snapshot.
_BABA_FAULTS = {
    ("watchdog", "gave_up"): "{site}: the watchdog gave up on a service that does not recover",
    ("watchdog", "stale"): "{site}: the service watchdog is not running",
    ("backup", "failed"): "{site}: the backup failed",
    ("backup", "overdue"): "{site}: the backup is overdue",
}
_BABA_OK = {
    "watchdog": "{site}: the service watchdog is fine",
    "backup": "{site}: the backup is fine",
}

_BABA_HEALTH_SQL = (
    "SELECT cs.entity_id, cs.value #>> '{}' AS state, "
    "split_part(cs.entity_id, ':', 4) AS part, "
    "COALESCE(d.label, d.name, 'BABA ' || split_part(cs.entity_id, ':', 3)) AS site, d.reachable "
    "FROM current_state cs "
    "JOIN entities e ON e.entity_id = cs.entity_id "
    "LEFT JOIN devices d ON d.device_key = e.device_key "
    "WHERE cs.entity_id LIKE 'baba:site:%' AND cs.capability = 'text' "
    "AND split_part(cs.entity_id, ':', 4) IN ('watchdog', 'backup') "
    "ORDER BY cs.entity_id"
)

# A lens BABA's tracker has seen something hanging on. An unreachable camera is
# not judged: its last value is nobody's truth, and device_unreachable says that.
_LENS_SQL = (
    "SELECT cs.entity_id, (cs.value = 'true'::jsonb AND d.reachable IS NOT FALSE) AS on, "
    "COALESCE(cam.label, cam.name, d.label, d.name, e.device_key) AS nm "
    "FROM current_state cs "
    "JOIN entities e ON e.entity_id = cs.entity_id "
    "LEFT JOIN entities cam ON cam.entity_id = e.device_key "
    "LEFT JOIN devices d ON d.device_key = e.device_key "
    "WHERE cs.entity_id LIKE 'baba:%:lens' AND cs.capability = 'binary' "
    "ORDER BY cs.entity_id"
)


def _adapter_msg(name: str, state: str | None, broken: bool, detail: str) -> Msg:
    if not broken:
        return Msg("Adapter “{name}” is fine", {"name": name})
    if state == "offline":
        return Msg("Adapter “{name}” is not answering", {"name": name})
    if detail:
        return Msg("Adapter “{name}” has failed — {detail}", {"name": name, "detail": detail})
    return Msg("Adapter “{name}” has failed", {"name": name})


class Evaluator:
    """Holds the anti-flap hold timers, the active-alert set, and the buffer-drop
    edge baseline across ticks. One instance per API process, on app.state. The
    active set is mirrored in `alert_active`, so a restarted api resumes the alerts
    it had instead of firing them again."""

    def __init__(self, app) -> None:
        self.app = app
        self._pending: dict[
            tuple[str, str], float
        ] = {}  # (key, scope) -> first monotonic time seen active
        self._active: dict[
            tuple[str, str], dict[str, Any]
        ] = {}  # (key, scope) -> live alert record
        self._restored = False  # the active set was read back from alert_active
        self._last_dropped: int | None = None  # baseline for the buffer_drop edge
        self._silences: dict[
            tuple[str, str], datetime | None
        ] = {}  # (key, scope) -> until (None = until resolved)
        self._peer_versions: dict[
            str, tuple[float, tuple[int, str] | None]
        ] = {}  # api_url -> (asked at, release)

    async def _rules(self) -> dict[str, dict[str, Any]]:
        rows = await self.app.state.pool.fetch(
            "SELECT key, severity, threshold, hold_s FROM alert_rules WHERE enabled"
        )
        rules = {r["key"]: dict(r) for r in rows}
        if emergency.holding():
            # Its database is the house's copy and the house keeps the backups.
            rules.pop("backup_stale", None)
            rules.pop("hub_backup_stale", None)
        return rules

    async def _conditions(
        self, rules: dict[str, dict[str, Any]]
    ) -> list[tuple[str, str, bool, float, Msg]]:
        """Evaluate every enabled rule against a fresh health snapshot. Returns one
        (key, scope, active, value, message) per evaluable (rule, scope) pair."""
        out: list[tuple[str, str, bool, float, Msg]] = []
        health = await _gather(self.app)
        eng = health.get("engine") or {}

        if "consumer_lag" in rules:
            backlog = eng.get("backlog", -1)
            thr = rules["consumer_lag"]["threshold"] or 1000
            # backlog == -1 → engine silent: that is service_down's alert, and a lag
            # alert on top of it would page twice for one fault.
            active = backlog >= 0 and backlog > thr
            out.append(
                (
                    "consumer_lag",
                    "",
                    active,
                    float(max(backlog, 0)),
                    Msg("JetStream backlog: {n} messages queued", {"n": max(int(backlog), 0)}),
                )
            )

        if "buffer_drop" in rules:
            hist = eng.get("history")
            if hist is None:
                # Engine silent this tick (the dida.engine.stats request timed out) —
                # `dropped` is unknowable, so a timed-out poll must NOT corrupt the
                # baseline or page. Same silent-engine guard consumer_lag has (a real
                # false-critical bug lived here without it). Report inactive, hold the
                # baseline so the next real reading compares against the true prior count.
                out.append(
                    (
                        "buffer_drop",
                        "",
                        False,
                        float(self._last_dropped or 0),
                        Msg("The history buffer is fine"),
                    )
                )
            else:
                dropped = int(hist.get("dropped", 0))
                # First observation just sets the baseline — never fire on startup.
                active = False if self._last_dropped is None else dropped > self._last_dropped
                self._last_dropped = dropped
                out.append(
                    (
                        "buffer_drop",
                        "",
                        active,
                        float(dropped),
                        Msg(
                            "The history buffer is dropping records ({n} in total) — ClickHouse is "
                            "unreachable or full",
                            {"n": dropped},
                        ),
                    )
                )

        if "adapter_offline" in rules:
            # `error` counts as much as `offline`: an adapter that answers while
            # its backend is dead is the worse failure of the two, because the
            # process looks alive and nothing it was asked to do gets done.
            for a in health.get("adapters", []):
                state = a.get("state")
                # An adapter switched off on purpose (runner profile disabled) is
                # not broken — without this, every installation screams critical
                # for each adapter it simply doesn't use. Emitted with broken=False
                # (not skipped) so a prior alert resolves the moment it's disabled.
                broken = state in ("offline", "error") and a.get("enabled", True)
                msg = _adapter_msg(a["name"], state, broken, a.get("detail") or "")
                out.append(("adapter_offline", a["name"], broken, 1.0 if broken else 0.0, msg))

        if "breaker_open" in rules:
            n = int(
                await self.app.state.pool.fetchval(
                    "SELECT count(*) FROM automations WHERE enabled = false AND last_error IS NOT NULL"
                )
            )
            out.append(
                (
                    "breaker_open",
                    "",
                    n > 0,
                    float(n),
                    Msg("Automations stopped by the breaker after repeated errors: {n}", {"n": n}),
                )
            )

        if "device_unreachable" in rules:
            out += await self._device_unreachable()

        if "backup_stale" in rules:
            # The one failure that stays invisible until the day it matters. A
            # reboot raced the NAS coming up, the mount timed out, `nofail` let the
            # machine carry on, and for 23 hours nothing left this box — with only
            # a log line every ten minutes to say so. Age of the newest backup is
            # the one measure that catches every way this breaks: an unmounted
            # share, a permission, a broken pg_dump, a scheduler that stopped.
            hours = _newest_backup_age_h()
            thr = rules["backup_stale"]["threshold"] or 36
            active = hours is None or hours > thr
            out.append(
                (
                    "backup_stale",
                    "",
                    active,
                    float(hours if hours is not None else -1),
                    Msg("There is no backup")
                    if hours is None
                    else Msg("The newest backup is {hours} h old", {"hours": round(hours)}),
                )
            )

        out += await self._hub_backup_stale(rules, health.get("adapters", []))

        out += _emergency_conditions(rules)

        if "disk_low" in rules:
            free = _disk_free_pct(STATE_PATH)
            thr = rules["disk_low"]["threshold"] or 15
            active = free is not None and free < thr
            out.append(
                (
                    "disk_low",
                    "",
                    active,
                    float(free if free is not None else 0.0),
                    Msg("Low space on the state disk: {pct}% free", {"pct": round(free)})
                    if free is not None
                    else Msg("The state disk is unavailable"),
                )
            )

        if "alert_unrouted" in rules:
            out.append(await self._alert_unrouted())

        if "service_down" in rules:
            out += await self._service_down()
        out += await self._installation_behind(rules)
        if "heating_fault" in rules:
            out += await self._heating_fault()
        if "baba_health" in rules:
            out += await self._baba_health()
        if "lens_obstructed" in rules:
            out += await self._lens_obstructed()

        return out

    async def _hub_backup_stale(
        self, rules: dict[str, dict[str, Any]], adapters: list[dict[str, Any]]
    ) -> list[tuple[str, str, bool, float, Msg]]:
        """The Harmony hub is the only record of its setup; the harmony adapter
        hands a copy of it to the api once a day and after each change. Its age
        catches every way that stops: a hub refusing the export, a token gone, an
        api refusing the copy. Only while the adapter runs and has a hub: switched
        off, nothing is owed (and an alert raised before resolves)."""
        rule = rules.get("hub_backup_stale")
        if rule is None:
            return []
        on = any(a.get("name") == "harmony" and a.get("enabled", True) for a in adapters)
        pool = self.app.state.pool
        host = (
            await pool.fetchval(
                "SELECT value FROM adapter_config WHERE adapter = 'harmony' AND key = 'host'"
            )
            if on
            else None
        )
        if not (host or "").strip():
            return [
                (
                    "hub_backup_stale",
                    "",
                    False,
                    0.0,
                    Msg("There is no copy of the Harmony hub's setup"),
                )
            ]
        hours = await pool.fetchval(
            "SELECT EXTRACT(EPOCH FROM (now() - max(confirmed_at))) / 3600 FROM harmony_hub_backups"
        )
        thr = rule["threshold"] or 26
        if hours is None:
            return [
                (
                    "hub_backup_stale",
                    "",
                    True,
                    -1.0,
                    Msg("There is no copy of the Harmony hub's setup"),
                )
            ]
        hours = float(hours)
        return [
            (
                "hub_backup_stale",
                "",
                hours > thr,
                hours,
                Msg(
                    "The newest copy of the Harmony hub's setup is {hours} h old",
                    {"hours": round(hours)},
                ),
            )
        ]

    async def _device_unreachable(self) -> list[tuple[str, str, bool, float, Msg]]:
        """One alert per device the adapter has declared unreachable. Scoped by
        device_key so several down devices are several alerts, each clearing on its
        own recovery. The verdict comes from the adapter (esphome connection, z2m
        availability, …), never from a stale timestamp — a switch quiet for hours is
        not unreachable, and this must not say so."""
        return [
            (
                "device_unreachable",
                d["device_key"],
                True,
                1.0,
                Msg("Device “{name}” is unreachable", {"name": d["nm"]}),
            )
            for d in await self.app.state.pool.fetch(
                "SELECT device_key, COALESCE(label, name, device_key) AS nm "
                "FROM devices WHERE reachable = false ORDER BY device_key"
            )
        ]

    async def _alert_unrouted(self) -> tuple[str, str, bool, float, Msg]:
        wanted = await alert_recipients(self.app.state.pool)
        routes = await notify_routes(self.app)
        reached = [r for r in wanted if routes is not None and r in routes]
        if routes is None:
            msg = Msg("The notify adapter is not answering — critical alerts cannot go out")
        elif not wanted:
            msg = Msg("Critical alerts have no recipient chosen")
        elif reached:
            msg = Msg("Critical alerts reach their recipients")
        else:
            names = ", ".join(w.split(":", 1)[-1] for w in wanted)
            msg = Msg(
                "No recipient of critical alerts has a device for notifications ({names})",
                {"names": names},
            )
        return ("alert_unrouted", "", not reached, float(len(reached)), msg)

    async def _lens_obstructed(self) -> list[tuple[str, str, bool, float, Msg]]:
        return [
            (
                "lens_obstructed",
                r["entity_id"],
                r["on"],
                1.0 if r["on"] else 0.0,
                Msg(
                    "Something is hanging on the lens of camera “{name}” — it needs cleaning"
                    if r["on"]
                    else "The lens of camera “{name}” is clean",
                    {"name": r["nm"]},
                ),
            )
            for r in await self.app.state.pool.fetch(_LENS_SQL)
        ]

    async def _service_down(self) -> list[tuple[str, str, bool, float, Msg]]:
        """One condition per core service: down when it does not answer, or answers
        with a marker older than the compose healthcheck allows (a main loop that
        stopped, or an engine that withholds its own health)."""
        nc = self.app.state.bus.nc

        async def ask(svc: str) -> float | None:
            try:
                resp = await nc.request(liveness_subject(svc), b"", timeout=2)
                age = json.loads(resp.data).get("loop_age_s")
                return float(age) if age is not None else float("inf")
            except Exception:
                log.debug("liveness of %s not answered", svc, exc_info=True)
                return None

        ages = await asyncio.gather(*(ask(s) for s in LIVENESS_SERVICES))
        out = []
        for svc, age in zip(LIVENESS_SERVICES, ages, strict=True):
            if age is None:
                out.append(
                    (
                        "service_down",
                        svc,
                        True,
                        -1.0,
                        Msg("Service “{name}” is not answering", {"name": svc}),
                    )
                )
            elif age == float("inf"):
                out.append(
                    (
                        "service_down",
                        svc,
                        True,
                        -1.0,
                        Msg(
                            "Service “{name}” is not working — its main loop never reported running",
                            {"name": svc},
                        ),
                    )
                )
            elif age > STALE_AFTER_S:
                out.append(
                    (
                        "service_down",
                        svc,
                        True,
                        age,
                        Msg(
                            "Service “{name}” is not working — its main loop has stood still for {s} s",
                            {"name": svc, "s": round(age)},
                        ),
                    )
                )
            else:
                out.append(
                    (
                        "service_down",
                        svc,
                        False,
                        age,
                        Msg("Service “{name}” is running", {"name": svc}),
                    )
                )
        return out

    async def _heating_fault(self) -> list[tuple[str, str, bool, float, Msg]]:
        """A heated room the controller cannot drive, and a boiler it cannot judge.
        The controller says so once in its log and in the room's status; this is
        what makes it reach a person. Read only while heating is commissioned: with
        the master off nothing is driven, so nothing can be failing."""
        pool = self.app.state.pool
        raw = await app_setting(pool, HEATING_KEY)
        out: list[tuple[str, str, bool, float, Msg]] = []
        try:
            settings = validate_settings(json.loads(raw)) if raw else None
            broken = False
        except Exception:
            log.debug("stored heating settings invalid", exc_info=True)
            settings, broken = None, True
        # The controller idles on a config it cannot decode, so a broken one is a
        # house without heating — the fault, not a reason to judge nothing.
        out.append(
            (
                "heating_fault",
                "settings",
                broken,
                1.0 if broken else 0.0,
                Msg(
                    "Heating: the stored settings are invalid, the controller is not heating"
                    if broken
                    else "Heating: the settings are fine"
                ),
            )
        )
        enabled = settings is not None and settings.enabled
        for r in await pool.fetch(_HEATING_ROOMS_SQL):
            status = r["status"]
            why = _HEATING_FAULTS.get(status) if enabled else None
            out.append(
                (
                    "heating_fault",
                    r["entity_id"],
                    why is not None,
                    1.0 if why else 0.0,
                    Msg(why or "Heating, {room}: fine", {"room": r["nm"]}),
                )
            )
        if settings is not None and settings.boiler:
            row = await pool.fetchrow(_BOILER_SQL, settings.boiler)
            known = row is not None and row["reported"] and row["reachable"] is not False
            out.append(
                (
                    "heating_fault",
                    "boiler",
                    enabled and not known,
                    0.0 if known else 1.0,
                    Msg(
                        "Heating: the boiler does not report its state — no decision on firing it"
                        if not known
                        else "Heating: the boiler reports its state"
                    ),
                )
            )
        return out

    async def _peer_releases(self) -> dict[str, tuple[int, str]]:
        """Each DIDA location of the peer adapter (mirrored or watched) → the release
        its /version names. A location that does not answer is left out: that is
        adapter_offline's to say, and a guess here would be a second alert for it."""
        try:
            cfg = await read_adapter_config(self.app.state.pool, "peer", self.app.state.secret_key)
            sites = json.loads(cfg.get("sites") or "[]")
        except Exception:
            log.debug("peer locations not read", exc_info=True)
            return {}
        out: dict[str, tuple[int, str]] = {}
        now = time.monotonic()
        for site in sites if isinstance(sites, list) else []:
            if not isinstance(site, dict):
                continue
            name = str(site.get("name", "")).strip()
            url = str(site.get("api_url", "")).strip().rstrip("/")
            if not name or not url:
                continue
            at, release = self._peer_versions.get(url, (None, None))
            if at is None or now - at > PEER_VERSION_TTL_S:
                release = None
                try:
                    async with httpx.AsyncClient(timeout=10, follow_redirects=False) as client:
                        body = (await client.get(f"{url}/version")).raise_for_status().json()
                    release = (int(body["count"]), str(body["version"]))
                except Exception:
                    log.debug("peer %s: /version not answered", name, exc_info=True)
                self._peer_versions[url] = (now, release)
            if release is not None:
                out[name] = release
        return out

    async def _installation_behind(
        self, rules: dict[str, dict[str, Any]]
    ) -> list[tuple[str, str, bool, float, Msg]]:
        """Each other installation this house knows (its emergency install, its peer
        locations) that runs an older release than this house, once this house's own
        has run longer than a release of all of them takes. An installation ahead of
        this one is not behind; this one is, and says so where it runs."""
        own = _own_release() if "installation_behind" in rules else None
        if own is None:
            return []
        hours = rules["installation_behind"]["threshold"] or 2
        count, version, age_h = own
        others = await self._peer_releases()
        theirs = _emergency_release()
        if theirs is not None and not emergency.holding():
            others["emergency"] = theirs
        out = []
        for name, (their_count, their_version) in sorted(others.items()):
            behind = their_count < count
            out.append(
                (
                    "installation_behind",
                    name,
                    behind and age_h > hours,
                    float(max(0, count - their_count)),
                    Msg(
                        "{name} still runs {theirs} while this house has run {ours} for {hours} h",
                        {
                            "name": name,
                            "theirs": their_version,
                            "ours": version,
                            "hours": round(age_h),
                        },
                    )
                    if behind
                    else Msg(
                        "{name} runs this house's release {ours}",
                        {"name": name, "ours": their_version},
                    ),
                )
            )
        return out

    async def _baba_health(self) -> list[tuple[str, str, bool, float, Msg]]:
        """Each BABA install's own safety nets, as its mirror reports them: the
        container watchdog, the DR backup, and whether the install reports at all."""
        out: list[tuple[str, str, bool, float, Msg]] = []
        for r in await self.app.state.pool.fetch(_BABA_HEALTH_SQL):
            part, state, site = r["part"], r["state"], r["site"]
            if r["reachable"] is False:
                why = "{site}: BABA does not report its state — its api is down or the link does not get through"
            else:
                why = _BABA_FAULTS.get((part, state))
            out.append(
                (
                    "baba_health",
                    r["entity_id"],
                    why is not None,
                    1.0 if why else 0.0,
                    Msg(why or _BABA_OK[part], {"site": site}),
                )
            )
        return out

    async def _load_silences(self) -> None:
        pool = self.app.state.pool
        rows = await pool.fetch("SELECT key, scope, until FROM alert_silences")
        now = datetime.now(UTC)
        expired = {
            (r["key"], r["scope"]) for r in rows if r["until"] is not None and r["until"] <= now
        }
        if expired:
            await pool.execute(
                "DELETE FROM alert_silences WHERE until IS NOT NULL AND until <= now()"
            )
        self._silences = {
            (r["key"], r["scope"]): r["until"]
            for r in rows
            if (r["key"], r["scope"]) not in expired
        }
        for k in expired:
            rec = self._active.get(k)
            if rec is not None and rec["severity"] == "critical":
                await self._notify("⚠️ ", rec["msg"], "Still ongoing: {message}")

    def silence(self, k: tuple[str, str], until: datetime | None) -> None:
        self._silences[k] = until

    def unsilence(self, k: tuple[str, str]) -> None:
        self._silences.pop(k, None)

    async def _restore(self) -> None:
        rows = await self.app.state.pool.fetch(
            "SELECT key, scope, severity, since, message, params, value FROM alert_active"
        )
        for r in rows:
            params = r["params"]
            self._active[(r["key"], r["scope"])] = {
                "key": r["key"],
                "scope": r["scope"],
                "severity": r["severity"],
                "msg": Msg(r["message"], json.loads(params) if isinstance(params, str) else params),
                "value": r["value"],
                "since": r["since"].timestamp(),
            }
        self._restored = True

    async def tick(self) -> None:
        if not self._restored:
            await self._restore()
        await self._load_silences()
        rules = await self._rules()
        conditions = await self._conditions(rules)
        now = asyncio.get_running_loop().time()
        seen: set[tuple[str, str]] = set()

        for key, scope, active, value, msg in conditions:
            k = (key, scope)
            seen.add(k)
            if active:
                self._pending.setdefault(k, now)
                if now - self._pending[k] >= rules[key]["hold_s"] and k not in self._active:
                    await self._fire(key, scope, rules[key]["severity"], value, msg)
                elif k in self._active:
                    self._active[k]["msg"] = msg  # refresh live text/value while it stays active
                    self._active[k]["value"] = value
            else:
                self._pending.pop(k, None)
                if k in self._active:
                    await self._resolve(k, msg)

        # A rule that became disabled, or a scope (adapter) that vanished from the
        # snapshot, leaves a stale active alert with no condition to clear it — resolve it.
        for k in list(self._active):
            if k not in seen:
                await self._resolve(k, Msg("The condition is no longer present"))

        # Same for armed-but-not-yet-fired hold timers: a scope that vanished before
        # its hold elapsed would otherwise leak a _pending entry forever.
        for k in list(self._pending):
            if k not in seen:
                self._pending.pop(k, None)

    async def _fire(self, key: str, scope: str, severity: str, value: float, msg: Msg) -> None:
        since = time.time()
        # The row first: a write that fails leaves the alert unfired, and the next
        # tick fires it whole.
        await self.app.state.pool.execute(
            "INSERT INTO alert_active (key, scope, severity, since, message, params, value) "
            "VALUES ($1, $2, $3, to_timestamp($4), $5, $6::text::jsonb, $7) "
            "ON CONFLICT (key, scope) DO NOTHING",
            key,
            scope,
            severity,
            since,
            msg.text,
            json.dumps(msg.params, ensure_ascii=False),
            float(value),
        )
        self._active[(key, scope)] = {
            "key": key,
            "scope": scope,
            "severity": severity,
            "msg": msg,
            "value": value,
            "since": since,
        }
        log.warning(
            "ALERT fired %s%s [%s]: %s", key, f"/{scope}" if scope else "", severity, msg.render()
        )
        await self._record(key, scope, severity, "fired", msg, value)
        if severity == "critical" and (key, scope) not in self._silences:
            await self._notify("⚠️ ", msg)

    async def _resolve(self, k: tuple[str, str], msg: Msg) -> None:
        if k not in self._active:
            return
        await self.app.state.pool.execute(
            "DELETE FROM alert_active WHERE key = $1 AND scope = $2", *k
        )
        rec = self._active.pop(k)
        self._pending.pop(k, None)
        log.info("ALERT resolved %s%s", k[0], f"/{k[1]}" if k[1] else "")
        await self._record(k[0], k[1], rec["severity"], "resolved", msg, rec.get("value", 0.0))
        if k in self._silences:
            if self._silences[k] is None:
                self._silences.pop(k)
                await self.app.state.pool.execute(
                    "DELETE FROM alert_silences WHERE key = $1 AND scope = $2 AND until IS NULL", *k
                )
        elif rec["severity"] == "critical":
            await self._notify("✅ ", msg, "Resolved: {message}")

    async def _record(
        self, key: str, scope: str, severity: str, event: str, msg: Msg, value: float
    ) -> None:
        ch = getattr(self.app.state, "ch", None)
        if ch is None:
            return  # best-effort audit; a down ClickHouse is itself the buffer_drop alert
        try:
            await ch.insert(
                "alert_history",
                [
                    [
                        datetime.now(UTC),
                        key,
                        scope,
                        severity,
                        event,
                        msg.text,
                        json.dumps(msg.params, ensure_ascii=False)[:2000],
                        float(value),
                    ]
                ],
                column_names=_ROW,
            )
        except Exception:
            log.warning("alert_history insert failed", exc_info=True)

    async def _notify(self, mark: str, msg: Msg, frame: str | None = None) -> None:
        """The chosen recipients, via the one notify path (bus → notify adapter),
        each in their own language. `frame` wraps the alert's words ("Resolved: …")."""
        pool = self.app.state.pool
        try:
            locales = await target_locales(pool)
            said: dict[str, str] = {}
            for target in await alert_recipients(pool):
                lang = locales.get(target, DEFAULT_LOCALE)
                if lang not in said:
                    [text] = await say(pool, lang, msg)
                    if frame is not None:
                        [text] = await say(pool, lang, Msg(frame, {"message": text}))
                    said[lang] = mark + text
                await self.app.state.bus.publish_command(
                    await prepare_command(
                        pool,
                        target,
                        "notify",
                        "notify",
                        {"title": "DIDA", "message": said[lang]},
                        source="system:alerts",
                    )
                )
        except Exception:
            log.warning("alert notify failed", exc_info=True)

    def active_list(self) -> list[dict[str, Any]]:
        out = []
        for k, rec in self._active.items():
            silenced = k in self._silences
            until = self._silences.get(k)
            rec = {**rec}
            msg = rec.pop("msg")
            out.append(
                {
                    **rec,
                    "message": msg.text,
                    "params": msg.params,
                    "silenced": silenced,
                    "silenced_until": until.isoformat() if until is not None else None,
                }
            )
        return sorted(out, key=lambda a: (a["severity"] != "critical", a["since"]))


async def alert_loop(app) -> None:
    """The background evaluator — spawned in the API lifespan, cancelled at teardown."""
    ev = Evaluator(app)
    app.state.alert_evaluator = ev
    while True:
        try:
            await ev.tick()
        except Exception:
            log.exception("alert evaluation tick failed")
        await asyncio.sleep(POLL_S)


# ── HTTP surface ─────────────────────────────────────────────────────────────


def _params(raw) -> dict[str, Any]:
    try:
        out = json.loads(raw or "{}")
    except ValueError:
        return {}
    return out if isinstance(out, dict) else {}


def _utc_iso(value):
    """ClickHouse hands back a NAIVE datetime that is UTC. Shipped as it comes, the
    browser reads it as local time and the page dates every alert two hours early in
    summer — an ops log that disagrees with the clock on the wall is worse than none.
    Every other ClickHouse endpoint here ships epoch millis and never has the
    question; this one is a string, so it has to say which zone it is in."""
    return (value.replace(tzinfo=UTC) if value.tzinfo is None else value).isoformat()


@router.get("/system/alerts")
async def list_alerts(request: Request, _user: AuthUser = Depends(current_user)) -> dict[str, Any]:
    """Currently-firing alerts (live, from the evaluator) + the recent history
    (ClickHouse). Any signed-in user — read-only ops data, same as /system/stats."""
    ev = getattr(request.app.state, "alert_evaluator", None)
    active = ev.active_list() if ev is not None else []
    history: list[dict[str, Any]] = []
    ch = getattr(request.app.state, "ch", None)
    if ch is not None:
        try:
            res = await ch.query(
                "SELECT ts, key, scope, severity, event, message, params, value "
                "FROM alert_history ORDER BY ts DESC LIMIT 100"
            )
            cols = res.column_names
            history = [
                {
                    c: (_utc_iso(v) if hasattr(v, "isoformat") else v)
                    for c, v in zip(cols, row, strict=True)
                }
                for row in res.result_rows
            ]
            for h in history:
                h["params"] = _params(h.get("params"))
        except Exception:
            log.warning("alert_history query failed", exc_info=True)
    return {"active": active, "history": history}


@router.get("/system/alert-rules")
async def list_alert_rules(
    request: Request, _admin: AuthUser = Depends(require_admin)
) -> list[dict[str, Any]]:
    """Every alert rule + its current tuning (admin — these gate the ops watchdog)."""
    rows = await request.app.state.pool.fetch(
        "SELECT key, severity, threshold, hold_s, enabled FROM alert_rules ORDER BY key"
    )
    return [dict(r) for r in rows]


class AlertRulePatch(BaseModel):
    threshold: float | None = Field(default=None, ge=0)
    hold_s: int | None = Field(default=None, ge=0, le=86400)
    enabled: bool | None = None


@router.put("/system/alert-rules/{key}", status_code=204)
async def update_alert_rule(
    key: str, body: AlertRulePatch, request: Request, _admin: AuthUser = Depends(require_admin)
) -> None:
    """Tune a rule's threshold / hold / enabled. Only the fields sent are changed;
    the rule set itself is fixed (seeded), so there's no create/delete."""
    sets: list[str] = []
    args: list[Any] = []
    data = body.model_dump(exclude_unset=True)
    for col in ("threshold", "hold_s", "enabled"):
        if col in data:
            args.append(data[col])
            sets.append(f"{col} = ${len(args)}")
    if not sets:
        raise Refusal(400, "nothing_to_update")
    args.append(key)
    updated = await request.app.state.pool.fetchval(
        f"UPDATE alert_rules SET {', '.join(sets)}, updated_at = now() WHERE key = ${len(args)} RETURNING key",  # noqa: S608
        *args,
    )
    if updated is None:
        raise Refusal(404, "alert_rule.unknown", key=key)


class SilenceIn(BaseModel):
    key: str = Field(..., min_length=1, max_length=100)
    scope: str = Field("", max_length=300)
    hours: float | None = Field(None, gt=0, le=24 * 30)


@router.post("/system/alerts/silence", status_code=204)
async def silence_alert(
    body: SilenceIn, request: Request, admin: AuthUser = Depends(require_admin)
) -> None:
    """Stop one alert (rule + scope) from notifying for `hours`, or until it resolves
    when `hours` is omitted. The alert itself stays visible and recorded."""
    until = datetime.now(UTC) + timedelta(hours=body.hours) if body.hours is not None else None
    try:
        await request.app.state.pool.execute(
            "INSERT INTO alert_silences (key, scope, until, created_by) VALUES ($1, $2, $3, $4) "
            "ON CONFLICT (key, scope) DO UPDATE SET until = EXCLUDED.until, "
            "created_by = EXCLUDED.created_by, created_at = now()",
            body.key,
            body.scope,
            until,
            admin.username,
        )
    except asyncpg.ForeignKeyViolationError:
        raise Refusal(404, "alert_rule.unknown", key=body.key) from None
    ev = getattr(request.app.state, "alert_evaluator", None)
    if ev is not None:
        ev.silence((body.key, body.scope), until)


@router.delete("/system/alerts/silence", status_code=204)
async def unsilence_alert(
    request: Request, key: str, scope: str = "", _admin: AuthUser = Depends(require_admin)
) -> None:
    await request.app.state.pool.execute(
        "DELETE FROM alert_silences WHERE key = $1 AND scope = $2", key, scope
    )
    ev = getattr(request.app.state, "alert_evaluator", None)
    if ev is not None:
        ev.unsilence((key, scope))


@router.get("/system/alert-recipients")
async def get_alert_recipients(
    request: Request, _admin: AuthUser = Depends(require_admin)
) -> dict[str, Any]:
    """Who critical alerts go to, every target that could be chosen, and which of
    those can reach a device right now (None when the notify adapter is silent)."""
    pool = request.app.state.pool
    targets = await pool.fetch(
        "SELECT entity_id, COALESCE(label, name, entity_id) AS name FROM entities "
        "WHERE adapter = 'notify' AND entity_id <> 'notify:all' ORDER BY entity_id"
    )
    return {
        "recipients": await alert_recipients(pool),
        "targets": [dict(t) for t in targets],
        "routes": await notify_routes(request.app),
    }


class RecipientsIn(BaseModel):
    recipients: list[str] = Field(..., max_length=50)


@router.put("/system/alert-recipients", status_code=204)
async def put_alert_recipients(
    body: RecipientsIn, request: Request, _admin: AuthUser = Depends(require_admin)
) -> None:
    pool = request.app.state.pool
    known = {
        r["entity_id"]
        for r in await pool.fetch(
            "SELECT entity_id FROM entities WHERE adapter = 'notify' AND entity_id <> 'notify:all'"
        )
    }
    unknown = sorted(set(body.recipients) - known)
    if unknown:
        raise Refusal(400, "notify.unknown_targets", targets=", ".join(unknown))
    await set_app_setting(pool, RECIPIENTS_KEY, json.dumps(sorted(set(body.recipients))))
