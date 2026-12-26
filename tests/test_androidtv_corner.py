"""The Shield's corner: a camera live or an OPUS film over whatever the box plays.

The box plays what it is handed, so the boundary is what it is handed: the api's
expiring `/api/clip/…` link on the house's address, never a go2rtc or OPUS URL
with a credential in it. The adapter learns that link from the broker and passes
it through; these pin that it passes nothing else, that a corner starts silent,
and what the house reads when the box drops the corner or the screen sleeps.
"""

from __future__ import annotations

import base64
import json
from typing import TYPE_CHECKING, Any, cast

import pytest
from dida_adapter_androidtv import tvapp
from dida_adapter_androidtv.adapter import AndroidTVAdapter
from dida_adapter_androidtv.mapping import CORNER_ENTITY, SCREEN_ENTITY
from dida_core import Command, CommandRejected, db
from dida_core.broker import BrokerError
from dida_core.health import StatusReporter
from doubles import fake

if TYPE_CHECKING:
    from androidtv.androidtv.androidtv_async import AndroidTVAsync
    from dida_core.broker import Broker
    from dida_core.bus import Bus

EID = "androidtv:shield"
CLIP = "/api/clip/eyJhbGciOiJIUzI1NiJ9.eyJzcmMiOiJiYWJhOmdhdGUifQ.c2ln"


def _said(status: dict[str, Any]) -> str:
    return f'Broadcasting: Intent {{ act=x }}\nBroadcast completed: result=1, data="{json.dumps(status)}"'


class _Atv:
    def __init__(self, replies: dict[str, str]) -> None:
        self.replies = replies
        self.orders: list[dict[str, Any]] = []

    async def adb_shell(self, query: str):
        if ".CORNER" in query:
            order = json.loads(base64.urlsafe_b64decode(query.rsplit(" ", 1)[1]))
            self.orders.append(order)
            return self.replies.get(order["op"], "")
        return ""


class _Bus:
    def __init__(self) -> None:
        self.states: list[tuple[str, str, object]] = []

    async def publish_state(self, update) -> None:
        self.states.append((update.entity_id, update.capability, update.value))

    async def publish_entity(self, info) -> None:
        pass


class _Broker:
    def __init__(self, clip: str | Exception = CLIP) -> None:
        self.clip = clip
        self.asked: list[tuple[str, dict[str, Any]]] = []

    async def call(self, op, **kw):
        self.asked.append((op, kw))
        if op == "clip":
            if isinstance(self.clip, Exception):
                raise self.clip
            return self.clip
        assert op == "setting", op
        return {"lan_ip": "192.168.1.100"}.get(kw["key"], "")


@pytest.fixture(autouse=True)
def _fresh_settings():
    db._setting_cache.clear()
    yield
    db._setting_cache.clear()


def _rig(replies=None, *, screen_on=True, broker=None, ready=True):
    a = AndroidTVAdapter()
    a.status = StatusReporter("androidtv")
    a._bus = cast("Bus", _Bus())
    a._entity = EID
    a._name = "Shield"
    a._host = "192.168.1.30"
    a._atv = cast("AndroidTVAsync", _Atv(replies or {}))
    a._connected = True
    a._app_ready = ready
    a._last[(EID, "on_off")] = screen_on
    a.broker = cast("Broker", broker or _Broker())
    return a


def _cmd(capability="corner", command="show", **args) -> Command:
    return Command(
        entity_id=CORNER_ENTITY, capability=capability, command=command, ts_ns=1, args=args
    )


def _corner(a) -> dict[str, object]:
    """The corner's last published value per capability."""
    return {cap: value for eid, cap, value in a._bus.states if eid == CORNER_ENTITY}


PLAYING = _said({"state": "playing", "error": "", "sound": False})


# --- what travels to the box ----------------------------------------------------


def test_an_order_cannot_end_the_shell_word():
    line = tvapp.corner(
        {"op": "play", "url": 'http://h/api/clip/x"; reboot #', "live": True, "sound": False}
    )
    word = line.rsplit(" ", 1)[1]
    assert set(word) <= set("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_=")
    assert ".CORNER -n biz.boskovic.dida.tv/.NotifyReceiver" in line


def test_the_apps_word_is_read_whole_through_its_quotes():
    code, word = tvapp.result(_said({"state": "error", "error": 'ERROR_CODE_IO: "404"'}))
    assert code == tvapp.SHOWN
    assert tvapp.corner_status(word) == {"state": "error", "error": 'ERROR_CODE_IO: "404"'}
    assert tvapp.corner_status("shown") == {} and tvapp.corner_status("[1]") == {}


async def test_the_box_is_handed_the_api_link_and_nothing_else():
    a = _rig({"play": _said({"state": "buffering", "error": ""})})
    await a.handle_command(_cmd(source="baba:gate"))
    assert fake(a.broker, _Broker).asked[0] == ("clip", {"source": "baba:gate"})
    (play,) = fake(a._atv, _Atv).orders
    assert play == {
        "op": "play",
        "url": f"http://192.168.1.100:5273{CLIP}",
        "live": True,
        "sound": False,
    }
    assert _corner(a) == {
        "corner": "baba:gate",
        "corner_state": "starting",
        "corner_error": "",
        "corner_sound": False,
    }


async def test_a_film_is_not_played_as_live():
    a = _rig({"play": PLAYING})
    await a.handle_command(_cmd(source="opus:movie:7"))
    assert fake(a._atv, _Atv).orders[0]["live"] is False


async def test_a_source_the_capability_refuses_never_reaches_the_broker():
    a = _rig()
    with pytest.raises(CommandRejected):
        await a.handle_command(_cmd(source="http://192.0.2.1:1984/api/stream.mp4?src=gate"))
    assert fake(a.broker, _Broker).asked == [] and fake(a._atv, _Atv).orders == []


async def test_a_source_the_api_will_not_link_is_a_source_fault():
    a = _rig(broker=_Broker(BrokerError("baba:gate has no stream")))
    with pytest.raises(CommandRejected, match="no stream"):
        await a.handle_command(_cmd(source="baba:gate"))
    assert fake(a._atv, _Atv).orders == []
    assert _corner(a)["corner_state"] == "failed" and _corner(a)["corner_error"] == "source"


async def test_a_sleeping_screen_gets_no_corner_and_says_so():
    a = _rig(screen_on=False)
    await a.handle_command(_cmd(source="baba:gate"))
    assert fake(a._atv, _Atv).orders == [] and fake(a.broker, _Broker).asked == []
    assert _corner(a)["corner_error"] == "asleep"


async def test_a_corner_the_app_refuses_is_a_remote_fault():
    a = _rig({"play": 'Broadcast completed: result=3, data="bad payload"'})
    with pytest.raises(CommandRejected, match="not taken"):
        await a.handle_command(_cmd(source="baba:gate"))
    assert _corner(a) == {
        "corner": "",
        "corner_state": "failed",
        "corner_error": "remote",
        "corner_sound": False,
    }


async def test_the_screen_entity_does_not_take_a_corner():
    a = _rig({"play": PLAYING})
    with pytest.raises(CommandRejected):
        await a.handle_command(
            Command(
                entity_id=SCREEN_ENTITY,
                capability="corner",
                command="show",
                ts_ns=1,
                args={"source": "baba:gate"},
            )
        )
    assert fake(a._atv, _Atv).orders == []


# --- sound and close ------------------------------------------------------------


async def test_sound_is_asked_for_on_its_own():
    a = _rig({"play": PLAYING, "sound": _said({"state": "playing", "sound": True})})
    await a.handle_command(_cmd(source="baba:gate"))
    await a.handle_command(_cmd("corner_sound", "set_corner_sound", value=True))
    assert fake(a._atv, _Atv).orders[-1] == {"op": "sound", "on": True}
    assert _corner(a)["corner_sound"] is True


async def test_sound_without_a_corner_is_refused():
    a = _rig()
    with pytest.raises(CommandRejected, match="nothing is in the corner"):
        await a.handle_command(_cmd("corner_sound", "set_corner_sound", value=True))
    assert fake(a._atv, _Atv).orders == []


async def test_close_empties_the_corner():
    a = _rig({"play": PLAYING, "close": _said({"state": "idle"})})
    await a.handle_command(_cmd(source="baba:gate"))
    await a.handle_command(_cmd(command="close"))
    assert fake(a._atv, _Atv).orders[-1] == {"op": "close"}
    assert _corner(a)["corner"] == "" and _corner(a)["corner_state"] == "idle"


# --- following what the box says --------------------------------------------------


@pytest.mark.parametrize(
    "status, state, error, source",
    [
        ({"state": "playing"}, "playing", "", "baba:gate"),
        ({"state": "buffering"}, "starting", "", "baba:gate"),
        ({"state": "error", "error": "ERROR_CODE_IO_BAD_HTTP_STATUS: 404"}, "failed", "source", ""),
        ({"state": "ended"}, "idle", "", ""),
        ({"state": "idle"}, "failed", "remote", ""),
    ],
)
async def test_the_corner_follows_the_box(status, state, error, source):
    a = _rig({"play": PLAYING, "status": _said(status)})
    await a.handle_command(_cmd(source="baba:gate"))
    await a._follow_corner()
    assert _corner(a)["corner"] == source
    assert (_corner(a)["corner_state"], _corner(a)["corner_error"]) == (state, error)


async def test_a_box_that_stops_answering_drops_the_corner_loudly():
    a = _rig({"play": PLAYING})
    await a.handle_command(_cmd(source="baba:gate"))
    fake(a._atv, _Atv).replies.pop("play")
    await a._follow_corner()
    assert (_corner(a)["corner_state"], _corner(a)["corner_error"]) == ("failed", "remote")


async def test_a_screen_turned_off_closes_the_corner():
    a = _rig({"play": PLAYING})
    await a.handle_command(_cmd(source="baba:gate"))
    a._last[(EID, "on_off")] = False
    await a._follow_corner()
    assert fake(a._atv, _Atv).orders[-1] == {"op": "close"}
    assert _corner(a)["corner_state"] == "idle"


async def test_a_corner_left_by_an_earlier_run_is_closed():
    a = _rig({"status": _said({"state": "playing"})})
    await a._adopt_corner()
    assert [o["op"] for o in fake(fake(a._atv, _Atv), _Atv).orders] == ["status", "close"]


async def test_an_empty_corner_is_left_alone():
    a = _rig({"status": _said({"state": "idle"})})
    await a._adopt_corner()
    assert [o["op"] for o in fake(a._atv, _Atv).orders] == ["status"]
