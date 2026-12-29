"""Unit tests for the system-health alert evaluator (dida_api.alerts).

The evaluator's decision logic — threshold conditions, the buffer-drop edge, the
anti-flap hold, fire→resolve transitions, and the critical-only admin notify — is
driven here against stubbed collaborators (a fake health snapshot, a stub pool/
bus/ClickHouse). No Postgres, no bus: pure logic. Runs in the api image.
"""

import asyncio
import json
import re
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, ClassVar, override

import dida_api.alerts as alerts
from dida_api.alerts import Evaluator, Msg, _disk_free_pct
from dida_core.adapter_config import fields_for

_SQL = "".join(
    Path(f"db/migrations/{m}.sql").read_text()
    for m in (
        "0106_alert_messages_hr",
        "0114_emergency_alerts",
        "0117_installation_behind",
        "0118_harmony_hub_backups",
    )
)
# The words of an adapter's settings that a migration seeds beside an alert's.
_FIELD_WORDS = {w for f in fields_for("harmony") for w in (f.label, f.help) if w}
# The Croatian the migrations seed, as the translations table will hold it.
HR = {
    k.replace("''", "'"): v.replace("''", "'")
    for k, v in re.findall(r"\('((?:[^']|'')*)',\s*'hr',\s*'((?:[^']|'')*)'\)", _SQL)
    if k.replace("''", "'") not in _FIELD_WORDS
}


class StubBus:
    def __init__(self, routes=("notify:admin",)):
        self.commands = []
        self.routes = routes
        self.nc = self

    async def publish_command(self, cmd):
        self.commands.append(cmd)

    async def request(self, subject, data, timeout):
        assert subject == "dida.notify.ctl"
        if self.routes is None:
            raise TimeoutError
        return type("Msg", (), {"data": json.dumps({"routes": list(self.routes)}).encode()})()


class StubCH:
    def __init__(self):
        self.inserts = []

    async def insert(self, table, rows, column_names):
        self.inserts.append((table, rows, column_names))


class StubPool:
    def __init__(
        self,
        breaker=0,
        recipients=("notify:admin",),
        unreachable=(),
        silences=None,
        users=(("admin", None),),
    ):
        self.breaker = breaker
        self.users = list(users)  # [(username, locale)]
        self.recipients = list(recipients)
        # [(device_key, name)] the adapters have declared unreachable.
        self.unreachable = list(unreachable)
        # {(key, scope): until} — None means until the alert resolves.
        self.silences = dict(silences or {})
        # {(key, scope): row}: the alert_active table, as a restarted api finds it.
        self.active = {}
        self.executed = []

    async def fetchval(self, q, *a):
        if "app_settings" in q:
            return json.dumps(self.recipients)
        return self.breaker  # the breaker-count query

    async def fetch(self, q, *a):
        if "alert_silences" in q:
            return [{"key": k, "scope": s, "until": u} for (k, s), u in self.silences.items()]
        if "FROM alert_active" in q:
            return list(self.active.values())
        if "reachable = false" in q:
            return [{"device_key": k, "nm": nm} for k, nm in self.unreachable]
        if "FROM users" in q:
            return [{"username": u, "locale": loc} for u, loc in self.users]
        if "FROM translations" in q:
            lang, keys = a
            return [{"key": k, "value": HR[k]} for k in keys if lang == "hr" and k in HR]
        return []

    async def execute(self, q, *a):
        self.executed.append((q, a))
        if q.startswith("DELETE FROM alert_silences WHERE until IS NOT NULL"):
            now = datetime.now(UTC)
            self.silences = {k: u for k, u in self.silences.items() if u is None or u > now}
        elif q.startswith("DELETE FROM alert_silences"):
            self.silences.pop(tuple(a), None)
        elif q.startswith("INSERT INTO alert_active"):
            key, scope, severity, since, message, params, value = a
            self.active.setdefault(
                (key, scope),
                {
                    "key": key,
                    "scope": scope,
                    "severity": severity,
                    "since": datetime.fromtimestamp(since, UTC),
                    "message": message,
                    "params": params,
                    "value": value,
                },
            )
        elif q.startswith("DELETE FROM alert_active"):
            self.active.pop(tuple(a), None)


class StubState:
    secret_key: str

    def __init__(self, pool, bus, ch):
        self.pool, self.bus, self.ch = pool, bus, ch


class StubApp:
    def __init__(self, pool=None, bus=None, ch=None):
        self.state = StubState(pool or StubPool(), bus or StubBus(), ch)


ALL_RULES = {
    "adapter_offline": {"severity": "critical", "threshold": None, "hold_s": 0},
    "consumer_lag": {"severity": "critical", "threshold": 1000, "hold_s": 0},
    "buffer_drop": {"severity": "critical", "threshold": None, "hold_s": 0},
    "breaker_open": {"severity": "warning", "threshold": None, "hold_s": 0},
    "disk_low": {"severity": "warning", "threshold": 15, "hold_s": 0},
    "device_unreachable": {"severity": "warning", "threshold": None, "hold_s": 0},
}


def _snapshot(backlog=0, dropped=0, adapters=None):
    return {
        "engine": {"backlog": backlog, "history": {"dropped": dropped}},
        "adapters": adapters if adapters is not None else [],
        "adapter_counts": {},
        "db": {"postgres": True, "clickhouse": True},
    }


def _patch_gather(monkeypatch, snap):
    async def fake_gather(app):
        return snap() if callable(snap) else snap

    monkeypatch.setattr(alerts, "_gather", fake_gather)


def test_disk_free_pct():
    pct = _disk_free_pct("/")
    assert pct is not None and 0.0 <= pct <= 100.0, "root fs free% is a sane percentage"
    assert _disk_free_pct("/no/such/path/xyzzy") is None, (
        "an unstat-able path yields None, not a crash"
    )


async def test_conditions_thresholds(monkeypatch):
    # backlog over the 1000 threshold, one adapter offline + one ok, 2 tripped breakers.
    _patch_gather(
        monkeypatch,
        _snapshot(
            backlog=2000,
            dropped=0,
            adapters=[{"name": "mqtt", "state": "offline"}, {"name": "shelly", "state": "ok"}],
        ),
    )
    ev = Evaluator(StubApp(pool=StubPool(breaker=2)))
    conds = {(k, s): (active, val) for k, s, active, val, _ in await ev._conditions(ALL_RULES)}

    assert conds[("consumer_lag", "")][0] is True and conds[("consumer_lag", "")][1] == 2000.0, (
        "backlog>1000 fires"
    )
    assert conds[("adapter_offline", "mqtt")][0] is True, "offline adapter is active"
    assert conds[("adapter_offline", "shelly")][0] is False, "ok adapter is not active"
    assert conds[("breaker_open", "")][0] is True and conds[("breaker_open", "")][1] == 2.0, (
        "2 tripped breakers fire"
    )


async def test_adapter_in_error_fires_like_an_offline_one(monkeypatch):
    # An adapter that answers while its backend is dead (landroid with Worx' MQTT
    # down: status polls, nothing can be commanded) went unnoticed for hours
    # because only "offline" fired. `error` is the same class of failure.
    _patch_gather(
        monkeypatch,
        _snapshot(
            adapters=[
                {
                    "name": "landroid",
                    "state": "error",
                    "detail": "control unavailable — Worx MQTT down 900 s",
                }
            ],
        ),
    )
    ev = Evaluator(StubApp())
    conds = {
        (k, s): (active, msg.render()) for k, s, active, _v, msg in await ev._conditions(ALL_RULES)
    }

    active, msg = conds[("adapter_offline", "landroid")]
    assert active is True, "an erroring adapter fires the alert"
    assert "Worx MQTT down" in msg, "the badge detail rides along so the push says what broke"


async def test_consumer_lag_ignores_silent_engine(monkeypatch):
    # backlog == -1 means the engine didn't answer — that's an out-of-band concern,
    # so a lag alert must NOT fire on a down engine.
    _patch_gather(monkeypatch, _snapshot(backlog=-1))
    ev = Evaluator(StubApp())
    conds = {
        k: active
        for k, s, active, v, m in await ev._conditions({"consumer_lag": ALL_RULES["consumer_lag"]})
    }
    assert conds["consumer_lag"] is False, "silent engine (backlog -1) does not fire a lag alert"


async def test_buffer_drop_is_edge_triggered(monkeypatch):
    rules = {"buffer_drop": ALL_RULES["buffer_drop"]}
    state = {"dropped": 5}
    _patch_gather(monkeypatch, lambda: _snapshot(dropped=state["dropped"]))
    ev = Evaluator(StubApp())

    # First tick only sets the baseline — never fires on startup.
    c1 = {k: active for k, s, active, v, m in await ev._conditions(rules)}
    assert c1["buffer_drop"] is False, "first observation sets the baseline, does not fire"

    # No new drops → still quiet.
    c2 = {k: active for k, s, active, v, m in await ev._conditions(rules)}
    assert c2["buffer_drop"] is False, "no new drops → no alert"

    # The counter grows → a fresh drop happened → fire.
    state["dropped"] = 7
    c3 = {k: active for k, s, active, v, m in await ev._conditions(rules)}
    assert c3["buffer_drop"] is True, "an increased dropped-counter fires the edge"


async def test_buffer_drop_ignores_silent_engine(monkeypatch):
    # Regression: a timed-out dida.engine.stats request (engine=None) must NOT be read
    # as dropped=0 and corrupt the baseline — that fired a false CRITICAL page on the
    # next real tick. Mirrors the silent-engine guard consumer_lag already had.
    rules = {"buffer_drop": ALL_RULES["buffer_drop"]}
    box = {"snap": _snapshot(dropped=10)}
    _patch_gather(monkeypatch, lambda: box["snap"])
    ev = Evaluator(StubApp())

    await ev._conditions(rules)  # baseline established at 10

    box["snap"] = {"engine": None, "adapters": [], "adapter_counts": {}, "db": {}}
    silent = {k: active for k, s, active, v, m in await ev._conditions(rules)}
    assert silent["buffer_drop"] is False, "a silent engine never fires buffer_drop"

    box["snap"] = _snapshot(dropped=10)  # engine returns at the SAME count
    back = {k: active for k, s, active, v, m in await ev._conditions(rules)}
    assert back["buffer_drop"] is False, "baseline survived the silent tick — no false positive"


async def test_fire_notifies_the_recipients_and_records(monkeypatch):
    _patch_gather(monkeypatch, _snapshot(backlog=5000))
    bus, ch = StubBus(), StubCH()
    ev = Evaluator(StubApp(pool=StubPool(recipients=("notify:alex", "notify:ana")), bus=bus, ch=ch))
    rules = {"consumer_lag": ALL_RULES["consumer_lag"]}  # hold_s=0 → fires at once
    monkeypatch.setattr(ev, "_rules", lambda: _async(rules))

    await ev.tick()
    assert ("consumer_lag", "") in ev._active, "the critical condition is now an active alert"
    assert [i[0] for i in ch.inserts] == ["alert_history"], "a fired row was recorded to ClickHouse"
    assert ch.inserts[0][1][0][4] == "fired", "the recorded event is 'fired'"
    assert len(bus.commands) == 2, "both recipients were notified"
    assert {c.entity_id for c in bus.commands} == {"notify:alex", "notify:ana"}, (
        "one notify per recipient"
    )
    assert all(c.capability == "notify" for c in bus.commands), (
        "delivered via the notify capability"
    )


async def test_resolve_when_condition_clears(monkeypatch):
    snap = {"backlog": 5000}
    _patch_gather(monkeypatch, lambda: _snapshot(backlog=snap["backlog"]))
    bus, ch = StubBus(), StubCH()
    ev = Evaluator(StubApp(bus=bus, ch=ch))
    rules = {"consumer_lag": ALL_RULES["consumer_lag"]}

    monkeypatch.setattr(ev, "_rules", lambda: _async(rules))
    await ev.tick()
    assert ("consumer_lag", "") in ev._active, "fired while over threshold"

    snap["backlog"] = 0  # recovered
    await ev.tick()
    assert ("consumer_lag", "") not in ev._active, "cleared once back under threshold"
    events = [i[1][0][4] for i in ch.inserts]
    assert events == ["fired", "resolved"], "recorded fired then resolved"
    assert len(bus.commands) == 2, "notified on fire AND on resolve (critical)"


async def test_a_restarted_api_resumes_its_alerts_instead_of_firing_them_again(monkeypatch):
    snap = {"backlog": 5000}
    _patch_gather(monkeypatch, lambda: _snapshot(backlog=snap["backlog"]))
    pool = StubPool()
    rules = {"consumer_lag": ALL_RULES["consumer_lag"]}

    first = Evaluator(StubApp(pool=pool, bus=StubBus(), ch=StubCH()))
    monkeypatch.setattr(first, "_rules", lambda: _async(rules))
    await first.tick()
    since = first._active[("consumer_lag", "")]["since"]
    assert list(pool.active) == [("consumer_lag", "")], "the fired alert is kept in the database"

    # The api restarts: a new evaluator over the same database, the condition unchanged.
    bus, ch = StubBus(), StubCH()
    second = Evaluator(StubApp(pool=pool, bus=bus, ch=ch))
    monkeypatch.setattr(second, "_rules", lambda: _async(rules))
    await second.tick()
    assert ("consumer_lag", "") in second._active, "the alert is still active after the restart"
    assert abs(second._active[("consumer_lag", "")]["since"] - since) < 0.001, (
        "and keeps when it began"
    )
    assert second._active[("consumer_lag", "")]["msg"].params, "with its words"
    assert ch.inserts == [], "no second `fired` row for the same alert"
    assert bus.commands == [], "and no second push"

    snap["backlog"] = 0
    await second.tick()
    assert [i[1][0][4] for i in ch.inserts] == ["resolved"], "it resolves once, as one alert"
    assert len(bus.commands) == 1, "and says so once"
    assert pool.active == {}, "and leaves the database"


async def test_an_alert_that_ended_while_the_api_was_down_is_resolved_on_start(monkeypatch):
    snap = {"backlog": 5000}
    _patch_gather(monkeypatch, lambda: _snapshot(backlog=snap["backlog"]))
    pool = StubPool()
    rules = {"consumer_lag": ALL_RULES["consumer_lag"]}
    first = Evaluator(StubApp(pool=pool, bus=StubBus(), ch=StubCH()))
    monkeypatch.setattr(first, "_rules", lambda: _async(rules))
    await first.tick()

    snap["backlog"] = 0
    ch = StubCH()
    second = Evaluator(StubApp(pool=pool, bus=StubBus(), ch=ch))
    monkeypatch.setattr(second, "_rules", lambda: _async(rules))
    await second.tick()
    assert [i[1][0][4] for i in ch.inserts] == ["resolved"], "the open alert gets its end"
    assert pool.active == {}


async def test_hold_suppresses_flapping(monkeypatch):
    _patch_gather(monkeypatch, _snapshot(backlog=5000))
    ev = Evaluator(StubApp(bus=StubBus(), ch=StubCH()))
    held = {"consumer_lag": {"severity": "critical", "threshold": 1000, "hold_s": 999}}
    monkeypatch.setattr(ev, "_rules", lambda: _async(held))

    await ev.tick()
    assert ("consumer_lag", "") not in ev._active, "does not fire before the hold elapses"
    assert ("consumer_lag", "") in ev._pending, "but the pending timer is armed"

    # Pretend the condition has held long enough.
    ev._pending[("consumer_lag", "")] = asyncio.get_running_loop().time() - 1000
    await ev.tick()
    assert ("consumer_lag", "") in ev._active, "fires once the hold is satisfied"


async def test_device_unreachable_fires_per_device_from_the_adapter_verdict(monkeypatch):
    """The gap the Cabin incident exposed: a healthy adapter with dead devices
    behind it. One alert per unreachable device, scoped by device_key, driven by
    what the adapter stored (reachable=false) — never by a stale timestamp."""
    _patch_gather(monkeypatch, _snapshot())
    pool = StubPool(unreachable=[("kuhinja", "Kuhinja"), ("192_168_20_35", "Ema room")])
    ev = Evaluator(StubApp(pool=pool))
    conds = {
        (k, s): (active, msg.render())
        for k, s, active, _v, msg in await ev._conditions(
            {"device_unreachable": ALL_RULES["device_unreachable"]}
        )
    }
    assert conds[("device_unreachable", "kuhinja")][0] is True
    assert "Kuhinja" in conds[("device_unreachable", "kuhinja")][1]
    assert ("device_unreachable", "192_168_20_35") in conds


async def test_no_unreachable_devices_fires_nothing(monkeypatch):
    """Every device reachable (the normal house) → not one condition. A rule that
    fired on a quiet house is the false-alarm this whole design avoided."""
    _patch_gather(monkeypatch, _snapshot())
    ev = Evaluator(StubApp(pool=StubPool(unreachable=[])))
    conds = await ev._conditions({"device_unreachable": ALL_RULES["device_unreachable"]})
    assert conds == []


async def test_device_unreachable_recovers(monkeypatch):
    """The device comes back → the condition is gone → the alert resolves. A hold
    from a stale reading would leave it stuck; this reads live device state each
    tick, so recovery clears on its own."""
    _patch_gather(monkeypatch, _snapshot())
    pool = StubPool(unreachable=[("kuhinja", "Kuhinja")])
    ev = Evaluator(StubApp(pool=pool, bus=StubBus(), ch=StubCH()))
    rules = {"device_unreachable": ALL_RULES["device_unreachable"]}
    monkeypatch.setattr(ev, "_rules", lambda: _async(rules))
    await ev.tick()
    assert ("device_unreachable", "kuhinja") in ev._active
    pool.unreachable = []  # recovered
    await ev.tick()
    assert ("device_unreachable", "kuhinja") not in ev._active


async def _async(v):
    return v


async def test_a_deliberately_disabled_adapter_does_not_alarm(monkeypatch):
    """Cabin runs no tuya/unifi/volumio — their runner profiles are switched off, so
    they answer nothing and read 'offline'. That is a choice, not a failure: every
    installation would otherwise scream critical for each adapter it doesn't use."""
    _patch_gather(
        monkeypatch,
        _snapshot(
            adapters=[
                {"name": "tuya", "state": "offline", "enabled": False},
                {"name": "mqtt", "state": "offline", "enabled": True},
            ]
        ),
    )
    ev = Evaluator(StubApp(pool=StubPool()))
    conds = {(k, s): active for k, s, active, _v, _m in await ev._conditions(ALL_RULES)}
    assert conds[("adapter_offline", "tuya")] is False, "switched-off adapter is not broken"
    assert conds[("adapter_offline", "mqtt")] is True, "an enabled offline adapter still fires"


async def test_an_adapter_with_no_enabled_flag_still_alarms(monkeypatch):
    """The runner being silent must not mute the alert — with no profile info the
    snapshot omits/defaults `enabled`, and offline stays loud (fail loud)."""
    _patch_gather(monkeypatch, _snapshot(adapters=[{"name": "mqtt", "state": "offline"}]))
    ev = Evaluator(StubApp(pool=StubPool()))
    conds = {(k, s): active for k, s, active, _v, _m in await ev._conditions(ALL_RULES)}
    assert conds[("adapter_offline", "mqtt")] is True


# --- who an alert reaches, and silencing one ----------------------------------
# 13.09: "homekit down" fired a minute after the living-room sensor dropped off and
# went to the admin role — one desk account with no phone — so it reached nobody for
# 27 hours. Recipients are chosen, a list that reaches no device is itself an alert,
# and one alert can be told to stop repeating without switching its rule off.


LAG = {"consumer_lag": ALL_RULES["consumer_lag"]}
UNROUTED = {"alert_unrouted": {"severity": "critical", "threshold": None, "hold_s": 0}}


async def _unrouted(monkeypatch, recipients, routes):
    _patch_gather(monkeypatch, _snapshot())
    ev = Evaluator(StubApp(pool=StubPool(recipients=recipients), bus=StubBus(routes=routes)))
    [(_key, _scope, active, _v, msg)] = await ev._conditions(UNROUTED)
    return active, msg.render()


async def test_recipients_with_no_device_behind_them_are_an_alert(monkeypatch):
    active, msg = await _unrouted(monkeypatch, ["notify:admin"], ["notify:marko"])
    assert active is True and "admin" in msg


async def test_one_reachable_recipient_is_enough(monkeypatch):
    active, _ = await _unrouted(monkeypatch, ["notify:admin", "notify:marko"], ["notify:marko"])
    assert active is False


async def test_no_recipient_chosen_is_an_alert(monkeypatch):
    active, msg = await _unrouted(monkeypatch, [], ["notify:marko"])
    assert active is True and "no recipient" in msg


async def test_a_silent_notify_adapter_means_nothing_gets_out(monkeypatch):
    active, msg = await _unrouted(monkeypatch, ["notify:marko"], None)
    assert active is True and "not answering" in msg


async def _lagging(monkeypatch, silences):
    box = {"backlog": 5000}
    _patch_gather(monkeypatch, lambda: _snapshot(backlog=box["backlog"]))
    pool, bus, ch = StubPool(silences=silences), StubBus(), StubCH()
    ev = Evaluator(StubApp(pool=pool, bus=bus, ch=ch))
    monkeypatch.setattr(ev, "_rules", lambda: _async(LAG))
    return ev, box, pool, bus, ch


async def test_a_silenced_alert_fires_and_resolves_without_a_push(monkeypatch):
    later = datetime.now(UTC) + timedelta(hours=8)
    ev, box, pool, bus, ch = await _lagging(monkeypatch, {("consumer_lag", ""): later})
    await ev.tick()
    [active] = ev.active_list()
    assert active["silenced"] is True and active["silenced_until"] == later.isoformat()
    box["backlog"] = 0
    await ev.tick()
    assert [i[1][0][4] for i in ch.inserts] == ["fired", "resolved"], "still recorded"
    assert bus.commands == [], "but nobody was pushed"
    assert ("consumer_lag", "") in pool.silences, "a timed silence outlives a flap"


async def test_a_silence_until_resolved_ends_with_the_alert(monkeypatch):
    ev, box, pool, bus, _ = await _lagging(monkeypatch, {("consumer_lag", ""): None})
    await ev.tick()
    box["backlog"] = 0
    await ev.tick()
    assert bus.commands == []
    assert pool.silences == {}, "gone once the alert it was for is gone"
    box["backlog"] = 5000
    await ev.tick()
    assert len(bus.commands) == 1, "the next occurrence pushes again"


async def test_an_expired_silence_on_a_live_alert_says_it_is_still_going(monkeypatch):
    ev, _box, pool, bus, _ = await _lagging(
        monkeypatch, {("consumer_lag", ""): datetime.now(UTC) + timedelta(hours=1)}
    )
    await ev.tick()
    assert bus.commands == []
    pool.silences[("consumer_lag", "")] = datetime.now(UTC) - timedelta(seconds=1)
    await ev.tick()
    assert [c.args["message"] for c in bus.commands] == [
        "⚠️ Još traje: JetStream zaostatak: 5.000 poruka u redu"
    ]
    assert pool.silences == {}
    await ev.tick()
    assert len(bus.commands) == 1, "said once, not every tick"


async def test_an_unsilenced_alert_pushes_as_before(monkeypatch):
    ev, _box, _pool, bus, _ = await _lagging(monkeypatch, {})
    await ev.tick()
    assert len(bus.commands) == 1
    assert ev.active_list()[0]["silenced"] is False


class _LiveBus(StubBus):
    """Answers `dida.alive.<svc>` from `ages` (None = no answer)."""

    def __init__(self, ages):
        super().__init__()
        self.ages = ages

    @override
    async def request(self, subject, data, timeout):
        svc = subject.removeprefix("dida.alive.")
        if svc not in self.ages or self.ages[svc] == "silent":
            raise TimeoutError
        return type(
            "Msg", (), {"data": json.dumps({"service": svc, "loop_age_s": self.ages[svc]}).encode()}
        )()


async def test_a_core_service_that_does_not_answer_or_stands_still_is_down(monkeypatch):
    # Docker leaves an `unhealthy` container running, so nothing but this says it.
    _patch_gather(monkeypatch, _snapshot())
    ev = Evaluator(StubApp(bus=_LiveBus({"engine": 3.0, "automation": 95.0, "journal": "silent"})))
    conds = {
        s: (active, msg.render())
        for k, s, active, _v, msg in await ev._conditions(
            {"service_down": {"severity": "critical", "threshold": None, "hold_s": 0}}
        )
    }
    assert conds["engine"][0] is False, "a fresh marker is a live service"
    assert conds["automation"][0] is True and "95 s" in conds["automation"][1], (
        "a stopped loop is down"
    )
    assert conds["journal"][0] is True and "not answering" in conds["journal"][1], (
        "no answer is down"
    )


async def test_a_service_that_never_marked_itself_healthy_is_down(monkeypatch):
    _patch_gather(monkeypatch, _snapshot())
    ev = Evaluator(StubApp(bus=_LiveBus({"engine": None, "automation": 1.0, "journal": 1.0})))
    conds = {
        s: active
        for k, s, active, _v, _m in await ev._conditions(
            {"service_down": {"severity": "critical", "threshold": None, "hold_s": 0}}
        )
    }
    assert conds == {"engine": True, "automation": False, "journal": False}


class _HousePool(StubPool):
    """current_state as the heating controller and the BABA mirror leave it."""

    def __init__(self, *, heating=None, rooms=(), boiler=None, baba=(), lenses=()):
        super().__init__()
        self.heating = heating
        self.rooms = list(rooms)  # (entity_id, status, name)
        self.boiler = boiler  # None = no row; else (reported, reachable)
        self.baba = list(baba)  # (entity_id, part, state, site, reachable)
        self.lenses = list(lenses)  # (entity_id, on, name)

    @override
    async def fetchval(self, q, *a):
        if "app_settings" in q and a and a[0] == "heating":
            return self.heating
        return await super().fetchval(q, *a)

    @override
    async def fetch(self, q, *a):
        if "heating:room:" in q:
            return [{"entity_id": e, "status": st, "nm": nm} for e, st, nm in self.rooms]
        if "baba:site:" in q:
            return [
                {"entity_id": e, "part": p, "state": st, "site": s, "reachable": r}
                for e, p, st, s, r in self.baba
            ]
        if ":lens" in q:
            return [{"entity_id": e, "on": on, "nm": nm} for e, on, nm in self.lenses]
        return await super().fetch(q, *a)

    async def fetchrow(self, q, *a):
        if self.boiler is None:
            return {"reported": False, "reachable": None}
        return {"reported": self.boiler[0], "reachable": self.boiler[1]}


_HEATING_ON = json.dumps({"enabled": True, "boiler": "shelly:boiler"})
_FAULT_RULE = {"heating_fault": {"severity": "critical", "threshold": None, "hold_s": 900}}


async def _heating(monkeypatch, pool):
    _patch_gather(monkeypatch, _snapshot())
    monkeypatch.setattr(
        alerts,
        "app_setting",
        lambda p, key: _async(pool.heating if key == "heating" else json.dumps(pool.recipients)),
    )
    ev = Evaluator(StubApp(pool=pool))
    return {
        s: (active, msg.render()) for k, s, active, _v, msg in await ev._conditions(_FAULT_RULE)
    }


async def test_a_heated_room_the_controller_cannot_drive_is_a_heating_fault(monkeypatch):
    # 22. 11.: a room in valve_error for days, 120 ERROR lines, no alert.
    conds = await _heating(
        monkeypatch,
        _HousePool(
            heating=_HEATING_ON,
            boiler=(True, True),
            rooms=[
                ("heating:room:3", "valve_error", "Ured"),
                ("heating:room:4", "stale", "Spavaća"),
                ("heating:room:5", "no_sensor", "Kupaonica"),
                ("heating:room:6", "heating", "Dnevni"),
                ("heating:room:7", "window", "Kuhinja"),
            ],
        ),
    )
    assert conds["heating:room:3"][0] and "Ured" in conds["heating:room:3"][1]
    assert conds["heating:room:4"][0] and conds["heating:room:5"][0]
    assert not conds["heating:room:6"][0] and not conds["heating:room:7"][0]
    assert conds["boiler"][0] is False and conds["settings"][0] is False


async def test_a_boiler_that_reports_no_state_is_a_heating_fault(monkeypatch):
    for boiler in (None, (False, True), (True, False)):
        conds = await _heating(monkeypatch, _HousePool(heating=_HEATING_ON, boiler=boiler))
        assert conds["boiler"][0] is True, f"{boiler}: no row, no on_off, or an unreachable relay"


async def test_heating_switched_off_is_never_a_fault(monkeypatch):
    conds = await _heating(
        monkeypatch,
        _HousePool(
            heating=json.dumps({"enabled": False, "boiler": "shelly:boiler"}),
            rooms=[("heating:room:3", "valve_error", "Ured")],
        ),
    )
    assert conds["heating:room:3"][0] is False and conds["boiler"][0] is False, (
        "with the master off nothing is driven, so nothing can be failing"
    )


async def test_heating_settings_that_do_not_decode_are_a_heating_fault(monkeypatch):
    conds = await _heating(monkeypatch, _HousePool(heating="{not json"))
    assert conds["settings"][0] is True, "the controller idles on it: a house without heating"


async def test_baba_safety_nets_and_silence_are_baba_health(monkeypatch):
    _patch_gather(monkeypatch, _snapshot())
    pool = _HousePool(
        baba=[
            ("baba:site:kuca:watchdog", "watchdog", "gave_up", "BABA Kuća", True),
            ("baba:site:kuca:backup", "backup", "ok", "BABA Kuća", True),
            ("baba:site:vikendica:watchdog", "watchdog", "restarting", "BABA Vikendica", True),
            ("baba:site:vikendica:backup", "backup", "overdue", "BABA Vikendica", True),
            ("baba:site:brod:watchdog", "watchdog", "ok", "BABA Brod", False),
            ("baba:site:brod:backup", "backup", "none", "BABA Brod", True),
        ]
    )
    ev = Evaluator(StubApp(pool=pool))
    conds = {
        s: (active, msg.render())
        for k, s, active, _v, msg in await ev._conditions(
            {"baba_health": {"severity": "critical", "threshold": None, "hold_s": 60}}
        )
    }
    assert conds["baba:site:kuca:watchdog"][0] and conds["baba:site:kuca:watchdog"][1].startswith(
        "BABA Kuća:"
    )
    assert not conds["baba:site:kuca:backup"][0]
    assert not conds["baba:site:vikendica:watchdog"][0], "restarting is the watchdog working"
    assert (
        conds["baba:site:vikendica:backup"][0]
        and "overdue" in conds["baba:site:vikendica:backup"][1]
    )
    assert (
        conds["baba:site:brod:watchdog"][0]
        and "does not report" in conds["baba:site:brod:watchdog"][1]
    ), "an install that stopped reporting is BABA's api gone"
    assert not conds["baba:site:brod:backup"][0], "no backup installed is a fact, not a fault"


async def test_a_lens_with_something_on_it_asks_for_cleaning(monkeypatch):
    _patch_gather(monkeypatch, _snapshot())
    pool = _HousePool(lenses=[("baba:cf97:lens", True, "Patio"), ("baba:b0b0:lens", False, "Gate")])
    ev = Evaluator(StubApp(pool=pool))
    conds = {
        s: (active, msg.render())
        for k, s, active, _v, msg in await ev._conditions(
            {"lens_obstructed": {"severity": "critical", "threshold": None, "hold_s": 60}}
        )
    }
    assert conds["baba:cf97:lens"][0] and "Patio" in conds["baba:cf97:lens"][1]
    assert conds["baba:b0b0:lens"][0] is False


async def test_the_emergency_install_raises_that_it_holds_the_house(monkeypatch):
    _patch_gather(monkeypatch, _snapshot())
    rule = {"emergency_holding": {"severity": "critical", "threshold": None, "hold_s": 0}}
    ev = Evaluator(StubApp())
    monkeypatch.delenv("DIDA_EMERGENCY", raising=False)
    assert [a for k, _s, a, _v, _m in await ev._conditions(rule)] == [False], (
        "the house itself is quiet"
    )
    monkeypatch.setenv("DIDA_EMERGENCY", "1")
    assert [a for k, _s, a, _v, _m in await ev._conditions(rule)] == [True], (
        "the emergency install raises it"
    )


async def test_an_emergency_copy_that_stopped_coming_is_raised(monkeypatch, tmp_path):
    import os
    import time

    _patch_gather(monkeypatch, _snapshot())
    monkeypatch.setattr(alerts, "_BACKUP_DIR", str(tmp_path))
    rule = {"emergency_copy_stale": {"severity": "warning", "threshold": 1, "hold_s": 0}}
    ev = Evaluator(StubApp())

    async def active():
        return [a for k, _s, a, _v, _m in await ev._conditions(rule)]

    assert await active() == [False], "a house without an emergency install was never copied"
    marker = tmp_path / "emergency-copied"
    marker.touch()
    assert await active() == [False], "a fresh copy"
    when = time.time() - 2 * 3600
    os.utime(marker, (when, when))
    assert await active() == [True], "two hours without a copy"


class _Versions:
    """httpx.AsyncClient that answers /version per site, or fails for a None one."""

    answers: ClassVar[dict[str, Any]] = {}
    asked: ClassVar[list[Any]] = []

    def __init__(self, **_):
        pass

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_):
        return False

    async def get(self, url):
        import httpx

        _Versions.asked.append(url)
        body = _Versions.answers[url.removesuffix("/version")]
        if body is None:
            raise httpx.ConnectError("refused")
        return httpx.Response(200, json=body, request=httpx.Request("GET", url))


def _behind(monkeypatch, tmp_path, *, own=142, age_h=3.0, emergency=None, peers=None):
    import os
    import time

    rev = tmp_path / "revision.json"
    rev.write_text(json.dumps({"version": f"1.0.{own}", "count": own, "sha": "6b2bc05c"}))
    written = time.time() - age_h * 3600
    os.utime(rev, (written, written))
    monkeypatch.setattr(alerts, "REVISION_FILE", str(rev))
    monkeypatch.setattr(alerts, "_BACKUP_DIR", str(tmp_path))
    monkeypatch.delenv("DIDA_EMERGENCY", raising=False)
    if emergency is not None:
        (tmp_path / "emergency-copied").write_text(f"{emergency} 1.0.{emergency}\n")
    peers = peers or {}
    sites = [{"name": n, "api_url": u, "watch": True} for n, (u, _b) in peers.items()]

    async def config(_pool, adapter, _secret):
        assert adapter == "peer"
        return {"sites": json.dumps(sites)}

    monkeypatch.setattr(alerts, "read_adapter_config", config)
    _Versions.answers = {u: b for u, b in peers.values()}
    _Versions.asked = []
    monkeypatch.setattr(alerts.httpx, "AsyncClient", _Versions)
    _patch_gather(monkeypatch, _snapshot())
    app = StubApp()
    app.state.secret_key = "k"
    return Evaluator(app)


RULE_BEHIND = {"installation_behind": {"severity": "critical", "threshold": 2, "hold_s": 0}}


async def _behind_conds(ev):
    return {s: (a, v, m.render(HR, "hr")) for k, s, a, v, m in await ev._conditions(RULE_BEHIND)}


async def test_an_installation_behind_the_house_is_raised(monkeypatch, tmp_path):
    """22 Dec: the house ran v1.0.142, a peer and the emergency install v1.0.141, and
    nothing said so."""
    ev = _behind(
        monkeypatch,
        tmp_path,
        emergency=141,
        peers={"Cabin": ("https://cabin.example/api", {"version": "1.0.141", "count": 141})},
    )
    conds = await _behind_conds(ev)
    assert conds["emergency"][:2] == (True, 1.0)
    assert conds["Cabin"][0] is True
    assert conds["Cabin"][2] == "Cabin još vrti 1.0.141, a ova kuća već 3 h vrti 1.0.142"


async def test_an_installation_is_not_behind_while_the_release_runs(monkeypatch, tmp_path):
    """The house is released first and the others after it, in the background."""
    ev = _behind(
        monkeypatch,
        tmp_path,
        age_h=0.5,
        emergency=141,
        peers={"Cabin": ("https://cabin.example/api", {"version": "1.0.141", "count": 141})},
    )
    assert {s: a for s, (a, _v, _m) in (await _behind_conds(ev)).items()} == {
        "emergency": False,
        "Cabin": False,
    }


async def test_an_installation_on_the_house_release_or_ahead_is_quiet(monkeypatch, tmp_path):
    ev = _behind(
        monkeypatch,
        tmp_path,
        emergency=142,
        peers={"Kuća": ("https://house.example/api", {"version": "1.0.143", "count": 143})},
    )
    conds = await _behind_conds(ev)
    assert conds["emergency"][0] is False and conds["Kuća"][0] is False
    assert conds["emergency"][2] == "emergency vrti isto izdanje kao ova kuća, 1.0.142"


async def test_a_peer_that_does_not_answer_is_not_called_behind(monkeypatch, tmp_path):
    """Its silence is adapter_offline's to report; a lag guessed from it would be a
    second alert for the same fault."""
    ev = _behind(monkeypatch, tmp_path, peers={"Cabin": ("https://cabin.example/api", None)})
    assert await _behind_conds(ev) == {}


async def test_a_peer_is_asked_once_in_five_minutes(monkeypatch, tmp_path):
    ev = _behind(
        monkeypatch,
        tmp_path,
        peers={"Cabin": ("https://cabin.example/api", {"version": "1.0.141", "count": 141})},
    )
    await _behind_conds(ev)
    await _behind_conds(ev)
    assert _Versions.asked == ["https://cabin.example/api/version"]


async def test_an_install_without_a_release_stamp_says_nothing(monkeypatch, tmp_path):
    ev = _behind(monkeypatch, tmp_path, emergency=141)
    monkeypatch.setattr(alerts, "REVISION_FILE", str(tmp_path / "missing.json"))
    assert await _behind_conds(ev) == {}


def _templates() -> set[str]:
    """Every English template the alert code can say: Msg(...) texts, the fault
    tables, the BABA `why`, and the frames _notify wraps a message in."""
    import ast

    def text(node: ast.expr) -> str:
        assert isinstance(node, ast.Constant) and isinstance(node.value, str), ast.dump(node)
        return node.value

    found: set[str] = set()
    for path in ("services/api/src/dida_api/alerts.py", "services/api/src/dida_api/push.py"):
        for node in ast.walk(ast.parse(Path(path).read_text())):
            if isinstance(node, ast.Call) and getattr(node.func, "id", None) == "Msg" and node.args:
                keys = {id(n.slice) for n in ast.walk(node.args[0]) if isinstance(n, ast.Subscript)}
                found |= {
                    n.value
                    for n in ast.walk(node.args[0])
                    if isinstance(n, ast.Constant)
                    and isinstance(n.value, str)
                    and id(n) not in keys
                }
            elif (
                isinstance(node, ast.Call)
                and getattr(node.func, "attr", None) == "_notify"
                and len(node.args) == 3
            ):
                found.add(text(node.args[2]))
            elif isinstance(node, ast.Assign) and isinstance(node.targets[0], ast.Name):
                name = node.targets[0].id
                if name in ("_HEATING_FAULTS", "_BABA_FAULTS", "_BABA_OK"):
                    table = node.value
                    assert isinstance(table, ast.Dict), ast.dump(table)
                    found |= {text(v) for v in table.values}
                elif (
                    name == "why"
                    and isinstance(node.value, ast.Constant)
                    and isinstance(node.value.value, str)
                ):
                    found.add(node.value.value)
    return found


def test_every_alert_message_has_its_croatian_with_the_same_placeholders():
    templates = _templates()
    assert len(templates) > 30, "the walk found the templates"
    missing = sorted(templates - HR.keys())
    assert not missing, f"no Croatian for: {missing}"
    stale = sorted(HR.keys() - templates)
    assert not stale, f"translated, but the code no longer says it: {stale}"
    for en, hr in HR.items():
        assert set(re.findall(r"\{\w+\}", en)) == set(re.findall(r"\{\w+\}", hr)), en


async def test_each_recipient_gets_the_push_in_their_own_language():
    pool = StubPool(
        recipients=["notify:admin", "notify:marko"], users=[("admin", "en"), ("Marko", None)]
    )
    bus = StubBus()
    ev = Evaluator(StubApp(pool=pool, bus=bus))
    msg = Msg("Device “{name}” is unreachable", {"name": "Kuhinja"})
    await ev._notify("⚠️ ", msg)
    await ev._notify("✅ ", msg, "Resolved: {message}")
    said = [(c.entity_id, c.args["message"]) for c in bus.commands]
    assert said == [
        ("notify:admin", "⚠️ Device “Kuhinja” is unreachable"),
        ("notify:marko", "⚠️ Uređaj „Kuhinja” nedostupan"),
        ("notify:admin", "✅ Resolved: Device “Kuhinja” is unreachable"),
        ("notify:marko", "✅ Riješeno: Uređaj „Kuhinja” nedostupan"),
    ], "a user who never picked a language reads the UI's default, Croatian"


async def test_the_page_gets_the_template_and_its_values(monkeypatch):
    _patch_gather(monkeypatch, _snapshot())
    pool, ch = StubPool(unreachable=[("kuhinja", "Kuhinja")]), StubCH()
    ev = Evaluator(StubApp(pool=pool, ch=ch))
    monkeypatch.setattr(
        ev,
        "_rules",
        lambda: _async({"device_unreachable": {**ALL_RULES["device_unreachable"], "hold_s": 0}}),
    )
    await ev.tick()
    [active] = ev.active_list()
    assert (active["message"], active["params"]) == (
        "Device “{name}” is unreachable",
        {"name": "Kuhinja"},
    )
    [(_table, [row], cols)] = ch.inserts
    record = dict(zip(cols, row, strict=True))
    assert (record["message"], json.loads(record["params"])) == (
        "Device “{name}” is unreachable",
        {"name": "Kuhinja"},
    )


async def test_the_emergency_install_does_not_miss_backups_it_never_keeps(monkeypatch):
    class Pool:
        async def fetch(self, q, *a):
            return [
                {"key": k, "severity": "warning", "threshold": 1, "hold_s": 0}
                for k in ("backup_stale", "emergency_holding")
            ]

    ev = Evaluator(StubApp(pool=Pool()))
    monkeypatch.delenv("DIDA_EMERGENCY", raising=False)
    assert "backup_stale" in await ev._rules(), "the house misses its backups"
    monkeypatch.setenv("DIDA_EMERGENCY", "1")
    assert set(await ev._rules()) == {"emergency_holding"}, "its copy of the house keeps none"


RULE_HUB = {"hub_backup_stale": {"severity": "warning", "threshold": 26, "hold_s": 0}}


class _HubPool(StubPool):
    """adapter_config's harmony host and the age of the newest hub copy in hours."""

    def __init__(self, host="192.0.2.90", hours=None):
        super().__init__()
        self.host, self.hours, self.asked = host, hours, []

    @override
    async def fetchval(self, q, *a):
        self.asked.append(q)
        if "adapter_config" in q and "'harmony'" in q and "'host'" in q:
            return self.host
        if "FROM harmony_hub_backups" in q:
            return self.hours
        return await super().fetchval(q, *a)


async def _hub_conds(monkeypatch, pool, enabled=True):
    _patch_gather(
        monkeypatch, _snapshot(adapters=[{"name": "harmony", "state": "ok", "enabled": enabled}])
    )
    ev = Evaluator(StubApp(pool=pool))
    return [
        (a, m.text, m.params)
        for k, _s, a, _v, m in await ev._conditions(RULE_HUB)
        if k == "hub_backup_stale"
    ]


async def test_a_hub_copy_older_than_the_threshold_is_raised(monkeypatch):
    [(active, text, params)] = await _hub_conds(monkeypatch, _HubPool(hours=30.4))
    assert active and params == {"hours": 30}, "a day and six hours without a copy"
    assert text == "The newest copy of the Harmony hub's setup is {hours} h old"
    [(active, _t, _p)] = await _hub_conds(monkeypatch, _HubPool(hours=3.0))
    assert not active, "a copy of three hours is fine"


async def test_a_hub_never_copied_is_raised(monkeypatch):
    [(active, text, _p)] = await _hub_conds(monkeypatch, _HubPool(hours=None))
    assert active and text == "There is no copy of the Harmony hub's setup"


async def test_no_hub_copy_is_owed_without_a_hub_or_with_the_adapter_off(monkeypatch):
    pool = _HubPool(host="", hours=None)
    [(active, _t, _p)] = await _hub_conds(monkeypatch, pool)
    assert not active, "no hub configured, nothing to copy"
    pool = _HubPool(hours=None)
    [(active, _t, _p)] = await _hub_conds(monkeypatch, pool, enabled=False)
    assert not active and not any("harmony_hub_backups" in q for q in pool.asked), (
        "the adapter is off"
    )
    _patch_gather(monkeypatch, _snapshot(adapters=[]))
    conds = await Evaluator(StubApp(pool=_HubPool(hours=None)))._conditions(RULE_HUB)
    assert [a for k, _s, a, _v, _m in conds if k == "hub_backup_stale"] == [False], (
        "no harmony adapter at all"
    )


async def test_the_emergency_install_owes_no_hub_copy(monkeypatch):
    class Pool:
        async def fetch(self, q, *a):
            return [
                {"key": "hub_backup_stale", "severity": "warning", "threshold": 26, "hold_s": 0}
            ]

    ev = Evaluator(StubApp(pool=Pool()))
    monkeypatch.delenv("DIDA_EMERGENCY", raising=False)
    assert "hub_backup_stale" in await ev._rules()
    monkeypatch.setenv("DIDA_EMERGENCY", "1")
    assert "hub_backup_stale" not in await ev._rules()


def test_the_hub_copy_rule_is_seeded_at_26_hours():
    sql = Path("db/migrations/0118_harmony_hub_backups.sql").read_text()
    assert re.search(r"\('hub_backup_stale', 'warning', 26, 0, true\)", sql)
