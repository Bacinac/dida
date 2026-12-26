"""Samsung appliances over their own OCF interface — what the adapter reads from a
washer and what it is willing to send it.

The fixture is a real washer's `/device/0` collection at rest (controller
DA_WM_TP2_20_COMMON), with everything that identifies the unit left out. Two things
in it would mislead if read naively: instantaneous power is the board's fixed "no
reading" literal, and the countdown at rest is the last programme's length.

A command the appliance would silently ignore is refused before it is sent, and one
it acknowledges without acting on is reported as failed. A certificate the
appliance denies must stop the adapter loudly, never read as an appliance with no
state.
"""

from __future__ import annotations

import asyncio
import copy
import json
import pathlib
from typing import TYPE_CHECKING, Any, cast

import cbor2
import msgspec
import pytest
from dida_adapter_samsung import adapter, credential
from dida_adapter_samsung.adapter import CertificateRefused, Link, SamsungAdapter, _hosts
from dida_adapter_samsung.mapping import (
    DELAY_END,
    DELAY_START,
    Refused,
    delay_for,
    delay_left,
    delay_write,
    entity_id,
    flatten,
    has_delay,
    kind,
    programme,
    readings,
    remote_control,
    seconds,
    setting_write,
    settings,
    title,
    took,
    write_for,
)
from dida_core import Command, CommandRejected, StateUpdate
from dida_core.health import StatusReporter
from doubles import fake

if TYPE_CHECKING:
    from dida_core.adapter_config import AdapterConfig
    from dida_core.broker import Broker
    from dida_core.bus import Bus
    from smartthings_local.protocol.dtls_session import DtlsCoapSession

WASHER = flatten(
    json.loads(
        (pathlib.Path(__file__).parent / "fixtures" / "samsung_washer_device0.json").read_text()
    )
)
DEVICE_ID = "00000000-0000-4000-8000-000000000001"
STATE = "/operational/state/vs/0"


def _washer(**changes) -> dict[str, Any]:
    res = copy.deepcopy(WASHER)
    for href, fields in changes.items():
        res[
            {
                "state": STATE,
                "remote": "/remotectrl/0",
                "setinfo": "/wm/setinfo/vs/0",
                "energy": "/energy/consumption/vs/0",
            }[href]
        ].update(fields)
    return res


def _values(res) -> dict[str, Any]:
    return {r.cap: r.value for r in readings(res)}


RUNNING = {
    "x.com.samsung.da.state": "Run",
    "x.com.samsung.da.progress": "Rinse",
    "x.com.samsung.da.remainingTime": "00:41:30",
}

# --- reading ---------------------------------------------------------------------


def test_a_washer_at_rest():
    assert _values(WASHER) == {
        "on_off": False,
        "enum": "stop",
        "enum_options": '["run", "pause", "stop"]',
        "text": "",
        "remaining": 0,
        "energy": 1369.3,
    }


def test_every_reading_survives_the_wire():
    for r in readings(_washer(state=RUNNING)):
        sent = StateUpdate(
            entity_id="samsung:x",
            capability=r.cap,
            value=r.value,
            adapter="samsung",
            ts_ns=1,
            unit=r.unit,
        )
        assert msgspec.json.decode(msgspec.json.encode(sent), type=StateUpdate) == sent, r.cap


def test_the_boards_fixed_power_literal_is_not_a_reading():
    assert WASHER["/energy/consumption/vs/0"]["x.com.samsung.da.instantaneousPower"] == "-500"
    assert "power" not in _values(WASHER)
    assert _values(_washer(energy={"x.com.samsung.da.instantaneousPower": "93"}))["power"] == 93.0


def test_a_running_cycle_reports_its_phase_and_time_left():
    values = _values(_washer(state=RUNNING))
    assert (values["enum"], values["text"], values["remaining"]) == ("run", "Rinse", 41 * 60 + 30)


def test_a_paused_cycle_keeps_no_countdown():
    values = _values(_washer(state={**RUNNING, "x.com.samsung.da.state": "Pause"}))
    assert (values["enum"], values["text"], values["remaining"]) == ("pause", "", 0)


def test_energy_is_reported_in_kwh_whatever_unit_the_board_uses():
    assert (
        _values(
            _washer(
                energy={
                    "x.com.samsung.da.cumulativePower": "12.5",
                    "x.com.samsung.da.cumulativeUnit": "kWh",
                }
            )
        )["energy"]
        == 12.5
    )


def test_identity_comes_from_the_ocf_device_description():
    assert kind(["oic.wk.d", "oic.d.washer"]) == "washer"
    assert title("washer") == "Washer"
    assert kind(["oic.wk.d"]) == "appliance"
    assert entity_id(DEVICE_ID) == f"samsung:{DEVICE_ID}"


def test_seconds_reads_only_a_clock():
    assert seconds("02:44:00") == 9840
    assert seconds("soon") == 0


def test_anything_but_a_collection_is_not_an_appliance_with_no_state():
    for answer in (None, {}, [], [{}], {"error": "unauthorized"}):
        with pytest.raises(ValueError):
            flatten(answer)


# --- writing ---------------------------------------------------------------------


def test_the_cycle_is_not_commanded_while_smart_control_is_off():
    assert remote_control(WASHER) is False
    with pytest.raises(Refused, match="Smart Control"):
        write_for("enum", "set_option", {"value": "run"}, WASHER)


def test_the_cycle_is_commanded_once_smart_control_is_on():
    res = _washer(remote={"value": True})
    write = write_for("enum", "set_option", {"value": "run"}, res)
    assert write.path == ("operational", "state", "vs", "0")
    assert write.body == {"x.com.samsung.da.state": "Run"}
    assert write_for("enum", "set_option", {"value": "stop"}, res).body == {
        "x.com.samsung.da.state": "Ready"
    }
    with pytest.raises(Refused):
        write_for("enum", "set_option", {"value": "spin"}, res)


def test_power_is_not_commanded_on_a_model_that_ignores_it():
    with pytest.raises(Refused, match="power"):
        write_for("on_off", "turn_on", {}, WASHER)


def test_power_is_commanded_where_the_model_takes_it():
    res = _washer(setinfo={"x.com.samsung.da.isModelSettingPowerOnOff": "true"})
    assert write_for("on_off", "toggle", {}, res).body == {"value": True}
    del res["/power/0"]
    assert write_for("on_off", "turn_off", {}, res).body == {"x.com.samsung.da.power": "Off"}


def test_a_write_has_taken_only_when_the_appliance_reads_back_changed():
    write = write_for("enum", "set_option", {"value": "run"}, _washer(remote={"value": True}))
    assert took(write, {"x.com.samsung.da.state": "Run"})
    assert took(write, {"x.com.samsung.da.state": "Running"})
    assert not took(write, {"x.com.samsung.da.state": "Ready"})
    assert not took(write, None)


def test_a_washer_reports_its_cycle_settings_with_what_each_takes():
    found = {s.key: s for s in settings(WASHER)}
    assert found["temperature"].value == "40"
    assert found["temperature"].options == ("None", "Cold", "20", "30", "40", "60", "90")
    assert found["spin"].value == "1400"
    assert found["rinse"].options == ("0", "1", "2", "3", "4", "5")
    assert found["rinse"].name == "Rinse cycles"


def test_a_setting_is_written_only_with_a_value_the_appliance_lists_and_smart_control_on():
    with pytest.raises(Refused, match="Smart Control"):
        setting_write("temperature", "set_option", {"value": "30"}, WASHER)
    res = _washer(remote={"value": True})
    write = setting_write("temperature", "set_option", {"value": "30"}, res)
    assert write.path == ("washer", "vs", "0")
    assert write.body == {"x.com.samsung.da.waterTemperature": "30"}
    assert took(write, {"x.com.samsung.da.waterTemperature": "30"})
    assert not took(write, {"x.com.samsung.da.waterTemperature": "40"})
    with pytest.raises(Refused, match="takes"):
        setting_write("temperature", "set_option", {"value": "50"}, res)
    with pytest.raises(Refused, match="no drying"):
        setting_write("drying", "set_option", {"value": "1"}, res)


def test_a_delay_is_reckoned_from_the_clock_time_of_the_start_or_of_the_end():
    now, lasts = 14 * 3600 + 30 * 60, programme(WASHER)
    assert lasts == 2 * 3600 + 44 * 60
    # end at 20:00 → 5 h 30 min from now; start at 20:00 → that plus the programme
    assert delay_for(DELAY_END, 20 * 60, now, lasts) == 5 * 3600 + 30 * 60
    assert delay_for(DELAY_START, 20 * 60, now, lasts) == 5 * 3600 + 30 * 60 + lasts
    # a time already past today is tomorrow's
    assert delay_for(DELAY_END, 6 * 60, now, lasts) == 15 * 3600 + 30 * 60
    with pytest.raises(Refused, match="lasts longer"):
        delay_for(DELAY_END, 16 * 60, now, lasts)
    with pytest.raises(Refused, match="takes"):
        delay_for("soon", 16 * 60, now, lasts)


def test_a_delay_is_written_only_at_rest_with_smart_control_on_and_has_taken_while_it_counts_down():
    assert has_delay(WASHER) and delay_left(WASHER) == 0
    with pytest.raises(Refused, match="Smart Control"):
        delay_write(5 * 3600, WASHER)
    with pytest.raises(Refused, match="before the cycle starts"):
        delay_write(
            5 * 3600, _washer(remote={"value": True}, state={"x.com.samsung.da.state": "Run"})
        )
    res = _washer(remote={"value": True})
    write = delay_write(5 * 3600 + 29 * 60 + 10, res)
    assert write.path == ("operational", "state", "vs", "0")
    assert write.body == {"x.com.samsung.da.delayEndTime": "05:30:00"}
    assert took(write, {"x.com.samsung.da.delayEndTime": "05:30:00"})
    assert took(write, {"x.com.samsung.da.delayEndTime": "05:29:00"})
    assert not took(write, {"x.com.samsung.da.delayEndTime": "00:00:00"})
    assert not took(write, {"x.com.samsung.da.delayEndTime": "06:00:00"})
    assert not took(write, {})
    off = delay_write(
        0, _washer(remote={"value": True}, state={"x.com.samsung.da.delayEndTime": "05:00:00"})
    )
    assert off.body == {"x.com.samsung.da.delayEndTime": "00:00:00"}
    assert took(off, {"x.com.samsung.da.delayEndTime": "00:00:00"})
    assert not took(off, {"x.com.samsung.da.delayEndTime": "05:00:00"})


# --- the certificate -------------------------------------------------------------


def test_the_minted_certificate_carries_the_identity_the_appliance_authorises():
    from cryptography import x509

    cert_pem, key_pem = credential.mint()
    subject = x509.load_pem_x509_certificate(cert_pem.encode()).subject.rfc4514_string()
    assert f"uuid:{credential.SERVICE_UUID}" in subject
    assert "PRIVATE KEY" in key_pem and len(key_pem) > 1000


class _Session:
    def __init__(self, code: int, payload: bytes = b"") -> None:
        self.answer = (code, payload)

    def get(self, path):
        return self.answer

    def post(self, path, body):
        return self.answer


def test_a_denied_certificate_is_raised_not_read_as_empty():
    link = Link("192.0.2.25", "cert", "key", lambda *a: None)
    link._session = cast("DtlsCoapSession", _Session(129))
    with pytest.raises(CertificateRefused):
        link.read(("device", "0"))
    with pytest.raises(CertificateRefused):
        link.write(("power", "0"), {"value": True})
    link._session = cast("DtlsCoapSession", _Session(69, cbor2.dumps({"value": True})))
    assert link.read(("power", "0")) == {"value": True}
    link._session = cast("DtlsCoapSession", _Session(132))
    with pytest.raises(RuntimeError):
        link.read(("device", "0"))


# --- lifecycle -------------------------------------------------------------------


def test_addresses_are_one_per_line():
    assert _hosts("192.0.2.25\n\n 192.0.2.26 \n192.0.2.25") == ["192.0.2.25", "192.0.2.26"]
    assert _hosts("") == []


class _Cfg:
    def get(self, key, default=""):
        return {"hosts": "192.0.2.25"}.get(key, default)

    def int(self, key, default=0):
        return default


class _Bus:
    def __init__(self) -> None:
        self.states: dict[str, object] = {}
        self.entities: list[Any] = []
        self.reach: list[Any] = []
        self.journal: list[Any] = []

    async def publish_journal(self, event) -> None:
        self.journal.append(event)

    async def publish_state(self, update) -> None:
        # The appliance's own readings by capability, a setting's as `<setting>/<capability>`.
        setting = update.entity_id.partition(":")[2].partition(":")[2]
        self.states[f"{setting}/{update.capability}" if setting else update.capability] = (
            update.value
        )

    async def publish_entity(self, info) -> None:
        self.entities.append(info)

    async def publish_reachability(self, event) -> None:
        self.reach.append(event)


class _Broker:
    def __init__(self) -> None:
        self.kept: dict[str, str] = {}

    async def call(self, op, **args):
        if op == "store":
            self.kept[args["key"]] = args["value"]
            return None
        return self.kept.get(args["key"])


class _Link:
    """An appliance that answers like the captured washer."""

    refuse = False
    ignore_writes = False

    def __init__(self, host, cert, key, on_push) -> None:
        self.res = _washer(remote={"value": True})
        self.written: list[Any] = []

    def open(self) -> None:
        pass

    def read(self, path):
        if path == ("oic", "d"):
            return {"di": DEVICE_ID, "rt": ["oic.wk.d", "oic.d.washer"]}
        if path == ("oic", "sec", "acl"):
            if self.refuse:
                raise CertificateRefused("192.0.2.25")
            return {}
        if path == ("device", "0"):
            return [{}] + [{"href": h, "rep": r} for h, r in self.res.items()]
        return self.res["/" + "/".join(path)]

    def write(self, path, body) -> None:
        self.written.append((path, body))
        if not self.ignore_writes:
            self.res["/" + "/".join(path)].update(body)

    def observe(self, paths) -> None:
        pass

    def close(self) -> None:
        pass


def _wire(appliance: adapter.Appliance) -> _Link:
    """The double standing in for the appliance's link."""
    return fake(appliance.link, _Link)


@pytest.fixture
def rig(monkeypatch):
    monkeypatch.setattr(adapter, "Link", _Link)
    monkeypatch.setattr(adapter, "_RETRY_FIRST", 0.01)
    monkeypatch.setattr(adapter, "_READ_BACK", (0, 0))
    monkeypatch.setattr(_Link, "refuse", False)
    monkeypatch.setattr(_Link, "ignore_writes", False)
    a = SamsungAdapter()
    a.status = StatusReporter("samsung")
    a.broker = cast("Broker", _Broker())
    a._bus = cast("Bus", _Bus())
    a._cfg = cast("AdapterConfig", _Cfg())
    return a


def _command(appliance, cap: str, command: str, args: dict[str, Any]) -> Command:
    return Command(entity_id=appliance.entity, capability=cap, command=command, args=args, ts_ns=1)


async def _served(a: SamsungAdapter, until) -> adapter.Appliance:
    await a._reconcile()
    appliance = a._appliances["192.0.2.25"]
    for _ in range(200):
        if until(appliance):
            break
        await asyncio.sleep(0.01)
    assert until(appliance)
    return appliance


async def test_a_connected_washer_is_announced_and_its_state_published(rig):
    washer = await _served(rig, lambda a: a.reachable)
    assert rig._bus.entities[0].entity_id == f"samsung:{DEVICE_ID}"
    assert rig._bus.entities[0].name == "Washer"
    assert rig._bus.states["enum"] == "stop"
    assert rig._bus.reach[-1].reachable is True
    assert json.loads(rig.broker.kept["_devices"]) == {
        "192.0.2.25": {"di": DEVICE_ID, "kind": "washer"}
    }
    await rig._drop(washer)


async def test_washer_records_the_full_selection_even_without_smart_control(rig):
    a = adapter.Appliance("192.0.2.25")
    a.entity = entity_id(DEVICE_ID)
    a.kind = "washer"
    a.res = _washer()
    await rig._record_selection(a)
    assert not rig._bus.journal
    a.res["/power/0"]["value"] = True
    await rig._record_selection(a)
    (first,) = rig._bus.journal
    assert first.kind == "washer_programme" and first.entity_id == a.entity
    assert json.loads(first.data) == {
        "course": "Table_02_Course_1C",
        "table": "Table_02",
        "state": "stop",
        "temperature": "40",
        "spin": "1400",
        "rinse": "2",
        "smart_control": False,
        "remaining_seconds": 9840,
        "delay_seconds": 0,
        "detergentLevel": "0",
        "softenerLevel": "0",
    }
    course = "/st/washercourse/vs/0"
    changed = {"x.com.samsung.da.st.washerMode": "Table_02_Course_02"}
    rig._take_push(a, course, cbor2.dumps(changed))
    assert a.wake.is_set() and len(rig._bus.journal) == 1
    a.res[course].update(changed)
    await rig._record_selection(a)
    a.res[STATE].update(RUNNING)
    await rig._record_selection(a)
    a.res[STATE]["x.com.samsung.da.remainingTime"] = "00:40:30"
    await rig._record_selection(a)
    assert [
        (json.loads(e.data)["course"], json.loads(e.data)["state"]) for e in rig._bus.journal
    ] == [
        ("Table_02_Course_1C", "stop"),
        ("Table_02_Course_02", "stop"),
        ("Table_02_Course_02", "run"),
    ]


async def test_a_refused_certificate_is_an_error_and_publishes_nothing(rig, monkeypatch):
    monkeypatch.setattr(_Link, "refuse", True)
    washer = await _served(rig, lambda a: a.error)
    assert "certificate" in washer.error
    assert rig._bus.states == {} and rig._bus.entities == []
    rig._report()
    assert rig.status._state == "error"
    await rig._drop(washer)


async def test_an_appliance_that_stops_answering_becomes_unreachable(rig, monkeypatch):
    washer = await _served(rig, lambda a: a.reachable)

    def gone(self, path):
        raise TimeoutError("no answer")

    monkeypatch.setattr(_Link, "read", gone)
    washer.wake.set()
    await _served(rig, lambda a: a.reachable is False)
    assert rig._bus.reach[-1].reachable is False
    await rig._drop(washer)


async def test_a_command_is_sent_and_read_back(rig):
    washer = await _served(rig, lambda a: a.reachable)
    await rig.handle_command(_command(washer, "enum", "set_option", {"value": "run"}))
    assert _wire(washer).written == [
        (("operational", "state", "vs", "0"), {"x.com.samsung.da.state": "Run"})
    ]
    assert rig._bus.states["enum"] == "run"
    await rig._drop(washer)


async def test_a_setting_is_its_own_entity_and_is_set_through_it(rig):
    washer = await _served(rig, lambda a: a.reachable)
    spin = next(e for e in rig._bus.entities if e.entity_id == f"samsung:{DEVICE_ID}:spin")
    assert spin.name == "Washer Spin"
    assert spin.device == f"samsung:{DEVICE_ID}"
    assert rig._bus.states["spin/enum"] == "1400"
    assert json.loads(rig._bus.states["spin/enum_options"])[-1] == "1400"
    await rig.handle_command(
        Command(
            entity_id=spin.entity_id,
            capability="enum",
            command="set_option",
            args={"value": "800"},
            ts_ns=1,
        )
    )
    assert _wire(washer).written == [(("washer", "vs", "0"), {"x.com.samsung.da.spinLevel": "800"})]
    assert rig._bus.states["spin/enum"] == "800"
    assert rig._bus.states["enum"] == "stop"
    await rig._drop(washer)


async def test_a_setting_offers_only_its_own_value_while_smart_control_is_off(rig):
    washer = await _served(rig, lambda a: a.reachable)
    _wire(washer).res["/remotectrl/0"]["value"] = False
    washer.wake.set()
    for _ in range(200):
        if rig._bus.states["spin/enum_options"] == '["1400"]':
            break
        await asyncio.sleep(0.01)
    assert rig._bus.states["spin/enum_options"] == '["1400"]'
    await rig._drop(washer)


async def test_a_command_the_appliance_ignores_is_reported_failed(rig, monkeypatch):
    monkeypatch.setattr(_Link, "ignore_writes", True)
    washer = await _served(rig, lambda a: a.reachable)
    with pytest.raises(CommandRejected, match="did not act"):
        await rig.handle_command(_command(washer, "enum", "set_option", {"value": "run"}))
    assert rig._bus.states["enum"] == "stop"
    await rig._drop(washer)


async def test_a_command_the_model_cannot_take_never_leaves(rig):
    washer = await _served(rig, lambda a: a.reachable)
    with pytest.raises(CommandRejected, match="power"):
        await rig.handle_command(_command(washer, "on_off", "turn_on", {}))
    assert _wire(washer).written == []
    await rig._drop(washer)


def _setting(washer, key: str, cap: str, command: str, value) -> Command:
    return Command(
        entity_id=f"{washer.entity}:{key}",
        capability=cap,
        command=command,
        args={"value": value},
        ts_ns=1,
    )


async def test_finish_at_chosen_before_its_time_waits_for_the_time_and_then_is_sent(
    rig, monkeypatch
):
    # 01:11, a programme of 2 h 44 min: the time offered is the earliest end, never one
    # reckoned hours before (12.12.: an hour-old 03:40 refused "finish at" outright).
    monkeypatch.setattr(SamsungAdapter, "_now", lambda self: 1 * 3600 + 11 * 60)
    washer = await _served(rig, lambda a: a.reachable)
    assert rig._bus.states["delay/enum"] == "off"
    assert rig._bus.states["delay_at/time"] == 3 * 60 + 55
    await rig.handle_command(_setting(washer, "delay", "enum", "set_option", "finish at"))
    assert _wire(washer).written == []  # no time chosen yet: nothing leaves
    assert rig._bus.states["delay/enum"] == "finish at"
    await rig.handle_command(_setting(washer, "delay_at", "time", "set_time", 10 * 60))
    path, body = _wire(washer).written[-1]
    assert path == ("operational", "state", "vs", "0")
    assert body == {"x.com.samsung.da.delayEndTime": "08:49:00"}  # 01:11 → 10:00
    assert rig._bus.states["delay/enum"] == "finish at"
    assert rig._bus.states["delay_at/time"] == 10 * 60
    await rig._drop(washer)


async def test_a_time_chosen_first_is_sent_when_finish_at_is_chosen(rig, monkeypatch):
    monkeypatch.setattr(SamsungAdapter, "_now", lambda self: 1 * 3600 + 11 * 60)
    washer = await _served(rig, lambda a: a.reachable)
    await rig.handle_command(_setting(washer, "delay_at", "time", "set_time", 10 * 60))
    assert _wire(washer).written == []  # off: the time is only kept
    assert rig._bus.states["delay_at/time"] == 10 * 60
    await rig.handle_command(_setting(washer, "delay", "enum", "set_option", "finish at"))
    assert _wire(washer).written[-1][1] == {"x.com.samsung.da.delayEndTime": "08:49:00"}
    await rig._drop(washer)
