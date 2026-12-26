"""The Shield's screen as a notification target, through the DIDA TV app.

The app opens no port; the adapter reaches it with an ordered broadcast over the
ADB link it already holds, and the app's result code is the only evidence of
what happened. So these pin what the adapter DECIDES from that evidence: `shown`
only on the app's own word, the screen's expected absence told apart from a
fault, and a box without the app never announced as a screen.

The boundary that keeps other apps on the box from drawing text over the picture
is the receiver's permission, which only the ADB shell and the system hold. It
is read out of the manifest here, and the check is proven against a manifest
that lacks it.
"""

from __future__ import annotations

import base64
import json
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

import pytest
from adb_shell.exceptions import TcpTimeoutException
from dida_adapter_androidtv import tvapp
from dida_adapter_androidtv.adapter import AndroidTVAdapter
from dida_adapter_androidtv.mapping import SCREEN_ENTITY
from dida_core import Command, CommandRejected
from dida_core.health import StatusReporter
from doubles import fake

if TYPE_CHECKING:
    from androidtv.androidtv.androidtv_async import AndroidTVAsync
    from dida_core.broker import Broker
    from dida_core.bus import Bus

ANDROID = "{http://schemas.android.com/apk/res/android}"
MANIFEST = Path(__file__).resolve().parent.parent / "android/tv/src/main/AndroidManifest.xml"
EID = "androidtv:shield"


class _Atv:
    def __init__(self, shell=None, fail=None) -> None:
        self._shell = shell or {}
        self._fail = fail
        self.queries: list[str] = []
        self.pushed: list[tuple[str, str]] = []

    async def adb_shell(self, query: str):
        self.queries.append(query)
        if self._fail and self._fail in query:
            raise TcpTimeoutException("no answer")
        for frag, reply in self._shell.items():
            if frag in query:
                return reply
        return ""

    async def adb_push(self, local: str, device: str) -> None:
        self.pushed.append((local, device))


class _Bus:
    def __init__(self) -> None:
        self.states: list[tuple[str, object]] = []
        self.entities: list[Any] = []

    async def publish_state(self, update) -> None:
        self.states.append((update.capability, update.value))

    async def publish_entity(self, info) -> None:
        self.entities.append(info)


class _Broker:
    def __init__(self, settings) -> None:
        self._settings = settings

    async def call(self, op, **kw):
        assert op == "setting", op
        return self._settings.get(kw["key"], "")


def _rig(shell=None, fail=None, ready=True, screen_on=True):
    a = AndroidTVAdapter()
    a.status = StatusReporter("androidtv")
    a._bus = cast("Bus", _Bus())
    a._entity = EID
    a._name = "Shield"
    a._host = "192.168.1.30"
    a._atv = cast("AndroidTVAsync", _Atv(shell, fail))
    a._connected = True
    a._app_ready = ready
    a._last[(EID, "on_off")] = screen_on
    return a


def _cmd(**args) -> Command:
    return Command(
        entity_id=SCREEN_ENTITY, capability="notify", command="notify", ts_ns=1, args=args
    )


def _payload(query: str) -> dict[str, Any]:
    word = query.rsplit(" ", 1)[1]
    return json.loads(base64.urlsafe_b64decode(word))


def _sent(a) -> str:
    return next(q for q in a._atv.queries if "am broadcast" in q)


SHOWN = 'Broadcasting: Intent { act=x }\nBroadcast completed: result=1, data="shown"'


@pytest.fixture(autouse=True)
def _no_settle(monkeypatch):
    monkeypatch.setattr(tvapp, "SETTLE_S", 0)


# --- what travels to the app ----------------------------------------------------


def test_a_message_cannot_end_the_shell_word():
    """The text is whatever an automation wrote. It reaches `sh` on the box."""
    line = tvapp.broadcast('gotova"; reboot #', "Perilica $(id)")
    word = line.rsplit(" ", 1)[1]
    assert set(word) <= set("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_=")
    assert _payload(line) == {
        "message": 'gotova"; reboot #',
        "title": "Perilica $(id)",
        "seconds": 10,
    }


def test_the_broadcast_reaches_a_package_nobody_ever_opened():
    assert "--include-stopped-packages" in tvapp.broadcast("x")
    assert f"-n {tvapp.PACKAGE}/.NotifyReceiver" in tvapp.broadcast("x")


def test_no_receiver_reached_reads_as_result_zero():
    assert tvapp.result("Broadcasting: Intent { act=x }\nBroadcast completed: result=0") == (0, "")
    assert tvapp.result(SHOWN) == (1, "shown")
    assert tvapp.result("Error: unknown") == (0, "Error: unknown")


# --- what the adapter decides ---------------------------------------------------


async def test_shown_only_on_the_apps_own_word():
    a = _rig(shell={"am broadcast": SHOWN, "pidof": "4242"})
    await a.handle_command(_cmd(message="Perilica je gotova", title="DIDA"))
    assert fake(a._bus, _Bus).states == [
        ("notify_state", "sending"),
        ("notify_error", ""),
        ("notify_state", "shown"),
    ]
    sent = _payload(_sent(a))
    assert sent["message"] == "Perilica je gotova" and sent["title"] == "DIDA"


async def test_a_card_whose_app_was_reaped_is_not_shown():
    """The app said shown and the box killed it half a second later, card and all:
    three notifications reported as shown that nobody saw (2026-12-14)."""
    a = _rig(shell={"am broadcast": SHOWN})
    with pytest.raises(CommandRejected, match="stopped right after drawing"):
        await a.handle_command(_cmd(message="x"))
    assert fake(a._bus, _Bus).states[-2:] == [
        ("notify_state", "failed"),
        ("notify_error", "remote"),
    ]


async def test_an_app_that_may_not_draw_is_a_fault_not_a_delivery():
    a = _rig(
        shell={
            "am broadcast": 'Broadcast completed: result=2, data="overlay permission not granted"'
        }
    )
    with pytest.raises(CommandRejected, match=r"not shown \(2: overlay permission"):
        await a.handle_command(_cmd(message="x"))
    assert fake(a._bus, _Bus).states[-2:] == [
        ("notify_state", "failed"),
        ("notify_error", "remote"),
    ]


async def test_a_broadcast_nobody_received_is_not_shown():
    a = _rig(shell={"am broadcast": "Broadcast completed: result=0"})
    with pytest.raises(CommandRejected, match="not shown"):
        await a.handle_command(_cmd(message="x"))
    assert ("notify_state", "shown") not in fake(a._bus, _Bus).states


async def test_a_screen_that_is_off_is_asleep_not_a_fault_and_gets_no_broadcast():
    """A rejected command becomes command_failed in the journal and a red toast."""
    a = _rig(shell={"am broadcast": SHOWN, "pidof": "4242"}, screen_on=False)
    await a.handle_command(_cmd(message="x"))
    assert fake(a._bus, _Bus).states[-2:] == [
        ("notify_state", "failed"),
        ("notify_error", "asleep"),
    ]
    assert not any("am broadcast" in q for q in fake(a._atv, _Atv).queries)


async def test_a_link_lost_mid_send_does_not_stay_on_sending():
    a = _rig(fail="am broadcast")
    with pytest.raises(CommandRejected, match="reconnecting"):
        await a.handle_command(_cmd(message="x"))
    assert fake(a._bus, _Bus).states[-2:] == [
        ("notify_state", "failed"),
        ("notify_error", "remote"),
    ]


async def test_a_box_without_the_app_refuses_instead_of_pretending():
    a = _rig(ready=False)
    with pytest.raises(CommandRejected, match="DIDA TV app is not on Shield"):
        await a.handle_command(_cmd(message="x"))
    assert fake(a._bus, _Bus).states == []


async def test_the_picture_is_fetched_from_the_lan_leg():
    a = _rig(shell={"am broadcast": SHOWN, "pidof": "4242"})
    a.broker = cast("Broker", _Broker({"lan_ip": "192.168.1.100"}))
    await a.handle_command(_cmd(message="Kapija", image="/api/snap/abc.jpg"))
    assert _payload(_sent(a))["image"] == "http://192.168.1.100:5273/api/snap/abc.jpg"


async def test_a_link_that_is_not_a_snapshot_never_reaches_the_box():
    a = _rig(shell={"am broadcast": SHOWN, "pidof": "4242"})
    a.broker = cast("Broker", _Broker({"lan_ip": "192.168.1.100"}))
    await a.handle_command(_cmd(message="Kapija", image="http://elsewhere/x.jpg"))
    assert "image" not in _payload(_sent(a))


# --- install -------------------------------------------------------------------


@pytest.fixture
def artifact(tmp_path, monkeypatch):
    apk, meta = tmp_path / "dida-tv.apk", tmp_path / "tv.json"
    apk.write_bytes(b"apk")
    meta.write_text(json.dumps({"versionCode": 10100131}))
    monkeypatch.setattr(tvapp, "APK", apk)
    monkeypatch.setattr(tvapp, "META", meta)
    return apk


async def test_a_missing_app_is_installed_and_allowed_to_draw(artifact):
    a = _rig(shell={"pm install": "Success\n"}, ready=False)
    assert await a._ensure_app() is True
    assert fake(a._atv, _Atv).pushed == [(str(artifact), tvapp.DEVICE_APK)]
    assert fake(a._atv, _Atv).queries[-1] == tvapp.ALLOW_OVERLAY


async def test_a_current_app_is_not_reinstalled(artifact):
    a = _rig(
        shell={"dumpsys package": "    versionCode=10100131 minSdk=26 targetSdk=36"}, ready=False
    )
    assert await a._ensure_app() is True
    assert fake(fake(a._atv, _Atv), _Atv).pushed == []
    assert not any("pm install" in q for q in fake(a._atv, _Atv).queries)


async def test_an_older_app_is_updated(artifact):
    a = _rig(
        shell={"dumpsys package": "versionCode=10100099 minSdk=26", "pm install": "Success"},
        ready=False,
    )
    assert await a._ensure_app() is True
    assert len(fake(a._atv, _Atv).pushed) == 1


async def test_a_release_of_the_app_alone_reaches_a_box_already_connected(artifact):
    """Only the artifact changed, so nothing restarted the adapter: the box was
    left on the old app, which is how a fix failed to arrive (2026-12-14)."""
    a = _rig(shell={"dumpsys package": "versionCode=10100131 minSdk=26", "pm install": "Success"})
    await a._ensure_app()
    assert fake(a._atv, _Atv).pushed == []
    await a._follow_app()
    assert fake(a._atv, _Atv).pushed == []
    artifact.with_name("tv.json").write_text(json.dumps({"versionCode": 10100140}))
    await a._follow_app()
    assert len(fake(a._atv, _Atv).pushed) == 1
    await a._follow_app()
    assert len(fake(a._atv, _Atv).pushed) == 1


async def test_a_refused_install_leaves_the_box_without_a_screen(artifact):
    a = _rig(shell={"pm install": "Failure [INSTALL_FAILED_UPDATE_INCOMPATIBLE]"}, ready=False)
    assert await a._ensure_app() is False
    assert tvapp.ALLOW_OVERLAY not in fake(a._atv, _Atv).queries


async def test_no_artifact_and_no_app_means_no_screen(tmp_path, monkeypatch):
    monkeypatch.setattr(tvapp, "APK", tmp_path / "none.apk")
    a = _rig(ready=False)
    assert await a._ensure_app() is False


async def test_only_a_box_with_the_app_is_announced_as_a_screen():
    a = _rig(ready=False)
    await a._announce()
    assert SCREEN_ENTITY not in [e.entity_id for e in fake(a._bus, _Bus).entities]
    a = _rig(ready=True)
    await a._announce()
    screen = next(e for e in fake(a._bus, _Bus).entities if e.entity_id == SCREEN_ENTITY)
    assert screen.capabilities == ["notify_state", "notify_error"]
    # The box itself is no notify target: notify's login may command only the screen.
    box = next(e for e in fake(a._bus, _Bus).entities if e.entity_id == EID)
    assert "notify_state" not in box.capabilities


def test_the_screen_is_the_entity_notify_is_let_to_command():
    from dida_core import identity

    assert SCREEN_ENTITY in identity.COMMAND_ENTITIES["notify"]
    assert EID not in identity.COMMAND_ENTITIES["notify"]


async def test_the_screen_takes_nothing_but_a_notification():
    a = _rig()
    with pytest.raises(CommandRejected, match="takes only notify"):
        await a.handle_command(
            Command(
                entity_id=SCREEN_ENTITY, capability="on_off", command="turn_off", ts_ns=1, args={}
            )
        )
    assert fake(a._atv, _Atv).queries == []


# --- the boundary --------------------------------------------------------------


def _open_receivers(manifest: str) -> list[str]:
    """Exported receivers any app on the box could send to."""
    root = ET.fromstring(manifest)
    return [
        r.get(f"{ANDROID}name", "")
        for r in root.iter("receiver")
        if r.get(f"{ANDROID}exported") == "true"
        and r.get(f"{ANDROID}permission") != "android.permission.DUMP"
    ]


def test_only_the_adb_shell_can_put_text_on_the_screen():
    manifest = MANIFEST.read_text(encoding="utf-8")
    assert ".NotifyReceiver" in manifest
    assert _open_receivers(manifest) == []
    root = ET.fromstring(manifest)
    assert {p.get(f"{ANDROID}name") for p in root.iter("uses-permission")} == {
        "android.permission.SYSTEM_ALERT_WINDOW",
        "android.permission.INTERNET",
        "android.permission.FOREGROUND_SERVICE",
        "android.permission.FOREGROUND_SERVICE_SPECIAL_USE",
    }
    assert not list(root.iter("activity"))
    assert [s.get(f"{ANDROID}exported") for s in root.iter("service")] == ["false"]


def test_the_boundary_check_fires_on_an_open_receiver():
    opened = MANIFEST.read_text(encoding="utf-8").replace(
        'android:permission="android.permission.DUMP"', ""
    )
    assert _open_receivers(opened) == [".NotifyReceiver"]
