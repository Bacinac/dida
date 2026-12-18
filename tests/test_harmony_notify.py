"""A notification on the screen of a Harmony remote (hub API.md 7.7).

The hub answers 202 at once and keeps the outcome on GET; a remote in deep
standby never answers and the notification ends `failed`. What is pinned here is
that DIDA sends only the fields the hub knows, within its limits, waits for the
verdict, publishes it on the remote, and refuses loudly whatever did not reach
the screen, a hub firmware without notifications included. The hub is a mock.
"""

from __future__ import annotations

import io
import json

import httpx
import pytest
from dida_adapter_harmony import adapter as harmony
from dida_adapter_harmony.adapter import HarmonyAdapter
from dida_adapter_harmony.mapping import (
    NOTIFY_FRAME_MAX,
    NOTIFY_FRAME_SIZE,
    NOTIFY_ICON_MAX,
    NOTIFY_TEXT_MAX,
    NOTIFY_TITLE_MAX,
    fit_folded,
    folded_len,
    remote_entity,
    remote_slot,
    screen_slots,
)
from dida_adapter_harmony.notify import frame_jpeg, icon_png
from dida_core import Command, CommandRejected
from PIL import Image

HUB_FIELDS = {"title", "text", "icon", "frame", "duration"}


class _Bus:
    def __init__(self):
        self.states = []

    async def publish_state(self, update):
        self.states.append((update.entity_id, update.capability, update.value))


def _png(size, color=(200, 30, 30)) -> bytes:
    out = io.BytesIO()
    Image.new("RGB", size, color).save(out, "PNG")
    return out.getvalue()


def _noise_png(size) -> bytes:
    import random

    rnd = random.Random(7)
    img = Image.new("RGB", size)
    img.putdata([(rnd.randrange(256), rnd.randrange(256), rnd.randrange(256))
                 for _ in range(size[0] * size[1])])
    out = io.BytesIO()
    img.save(out, "PNG")
    return out.getvalue()


def _adapter(hub, monkeypatch) -> HarmonyAdapter:
    """An adapter connected to the mock `hub(request) -> httpx.Response`, with a
    screen on slot 1."""
    monkeypatch.setattr(harmony, "NOTIFY_POLL_S", 0)
    a = HarmonyAdapter()
    a._client = httpx.AsyncClient(base_url="http://hub:8089", transport=httpx.MockTransport(hub))
    a._bus = _Bus()
    a._screens = {1: "Harmony Elite"}
    a._icon = b"icon-bytes"
    return a


def _cmd(slot=1, capability="notify", command="notify", **args) -> Command:
    return Command(entity_id=remote_entity(slot), capability=capability, command=command,
                   ts_ns=1, args=args)


class _Hub:
    """POST answers `post`; each GET of the notification answers the next of
    `states`, a GET of RF status answers `status`."""

    def __init__(self, post, states=(), status=None):
        self.post = post
        self.states = list(states)
        self.status = status
        self.bodies = []
        self.paths = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.paths.append((request.method, str(request.url.path), str(request.url.query, "ascii")))
        if request.method == "POST":
            self.bodies.append(json.loads(request.content))
            return self.post
        if request.url.path == "/api/rf/status":
            return httpx.Response(200, json=self.status) if self.status else httpx.Response(502)
        return httpx.Response(200, json=self.states.pop(0))


def _accepted(nid=7):
    return httpx.Response(202, json={"ok": True, "slot": 1, "id": nid, "status": "sending"})


async def test_a_shown_notification_sends_only_hub_fields_and_publishes_the_verdict(monkeypatch):
    hub = _Hub(_accepted(), [{"ok": True, "slot": 1, "id": 7, "state": "sending"},
                             {"ok": True, "slot": 1, "id": 7, "state": "shown"}])
    a = _adapter(hub, monkeypatch)
    await a.handle_command(_cmd(message="Netko je na ulazu", title="Zvono"))
    [body] = hub.bodies
    assert set(body) <= HUB_FIELDS, "an unknown field is a 400 on the hub"
    assert body["title"] == "Zvono" and body["text"] == "Netko je na ulazu"
    assert body["icon"] == "aWNvbi1ieXRlcw=="
    assert hub.paths[0] == ("POST", "/api/rf/notify", "slot=1")
    assert hub.paths[-1] == ("GET", "/api/rf/notify", "slot=1")
    eid = remote_entity(1)
    assert a._bus.states == [(eid, "notify_state", "sending"), (eid, "notify_error", ""),
                             (eid, "notify_state", "shown"), (eid, "notify_error", "")]


# The hub's own sentence for a remote that never acked the first frame (rf_notify.c).
NO_ANSWER = "the remote did not answer (asleep, out of range, or without notifications)"


def _failed(error):
    return [{"ok": True, "slot": 1, "id": 7, "state": "failed", "error": error}]


def _rf_status(charging):
    return {"ok": True, "slots": [{"slot": 1, "active": True, "has_screen": True,
                                   "battery": {"percent": 80, "charging": charging}}]}


async def _failure(monkeypatch, error, status):
    a = _adapter(_Hub(_accepted(), _failed(error), status), monkeypatch)
    with pytest.raises(CommandRejected, match="notify to remote 1") as rejected:
        await a.handle_command(_cmd(message="Alarm"))
    return _verdict(a), str(rejected.value)


def _verdict(a):
    eid = remote_entity(1)
    assert a._bus.states[-2][:2] == (eid, "notify_state") and a._bus.states[-2][2] == "failed"
    assert a._bus.states[-1][:2] == (eid, "notify_error")
    return a._bus.states[-1][2]


async def test_a_silent_remote_on_battery_is_asleep_not_a_fault(monkeypatch):
    """A rejected command becomes command_failed in the journal and a red toast."""
    a = _adapter(_Hub(_accepted(), _failed(NO_ANSWER), _rf_status(charging=False)), monkeypatch)
    await a.handle_command(_cmd(message="Alarm"))
    assert _verdict(a) == "asleep"


async def test_a_silent_remote_on_its_cradle_is_out_of_range(monkeypatch):
    """A powered remote never suspends, so its silence is not sleep."""
    reason, _ = await _failure(monkeypatch, NO_ANSWER, _rf_status(charging=True))
    assert reason == "out_of_range"


async def test_a_silent_remote_is_taken_as_on_battery_when_rf_status_is_unreadable(monkeypatch):
    a = _adapter(_Hub(_accepted(), _failed(NO_ANSWER), None), monkeypatch)
    await a.handle_command(_cmd(message="Alarm"))
    assert _verdict(a) == "asleep"


@pytest.mark.parametrize(("error", "code"), [
    ("the remote is updating or syncing its config", "busy"),
    ("the remote refused it as malformed", "remote"),
    ("the remote could not store it", "remote"),
    ("the remote stopped taking the body", "remote"),
    ("the remote did not confirm the notification", "remote"),
    ("worker not started", "hub"),
    ("out of memory", "hub"),
])
async def test_a_fault_is_never_reported_as_sleep(monkeypatch, error, code):
    reason, _ = await _failure(monkeypatch, error, _rf_status(charging=False))
    assert reason == code


def test_every_reason_code_passes_the_core_and_a_sentence_does_not():
    from dida_adapter_harmony.mapping import NOTIFY_REASONS
    from dida_core.capabilities import CapabilityError, validate_state

    for code in ("", *NOTIFY_REASONS):
        validate_state("notify_error", code)
    with pytest.raises(CapabilityError):
        validate_state("notify_error", NO_ANSWER)


async def test_a_hub_firmware_without_notifications_is_refused_loudly(monkeypatch):
    """Stock firmware answers an /api/rf/ path it does not know with the RF status."""
    hub = _Hub(httpx.Response(200, json={"ok": True, "slots": []}))
    a = _adapter(hub, monkeypatch)
    with pytest.raises(CommandRejected, match="no notifications"):
        await a.handle_command(_cmd(message="Alarm"))
    assert a._bus.states == []


async def test_a_busy_hub_is_refused_with_its_reason(monkeypatch):
    hub = _Hub(httpx.Response(409, json={"ok": False, "error": "RF OTA in progress"}))
    a = _adapter(hub, monkeypatch)
    with pytest.raises(CommandRejected, match="RF OTA in progress"):
        await a.handle_command(_cmd(message="Alarm"))


async def test_a_notification_the_hub_forgets_is_failed(monkeypatch):
    hub = _Hub(_accepted(7), [{"ok": True, "slot": 1, "id": 8, "state": "shown"}])
    a = _adapter(hub, monkeypatch)
    with pytest.raises(CommandRejected, match="lost track"):
        await a.handle_command(_cmd(message="Alarm"))


async def test_no_verdict_in_time_is_failed(monkeypatch):
    hub = _Hub(_accepted(), [{"ok": True, "slot": 1, "id": 7, "state": "sending"}] * 50)
    a = _adapter(hub, monkeypatch)
    monkeypatch.setattr(harmony, "NOTIFY_WAIT_S", 0.05)
    monkeypatch.setattr(harmony, "NOTIFY_POLL_S", 0.01)
    with pytest.raises(CommandRejected, match="no verdict"):
        await a.handle_command(_cmd(message="Alarm"))
    assert a._bus.states[-2][2] == "failed"


async def test_a_remote_takes_nothing_but_a_notification_or_its_home_states(monkeypatch):
    hub = _Hub(_accepted())
    a = _adapter(hub, monkeypatch)
    with pytest.raises(CommandRejected, match="takes only notify or house_state"):
        await a.handle_command(_cmd(capability="press", command="press"))
    assert hub.paths == []


async def test_a_remote_without_a_screen_is_refused(monkeypatch):
    hub = _Hub(_accepted())
    a = _adapter(hub, monkeypatch)
    with pytest.raises(CommandRejected, match="no screen"):
        await a.handle_command(_cmd(slot=2, message="Alarm"))
    assert hub.paths == []


async def test_only_a_frame_the_api_minted_is_fetched(monkeypatch):
    a = _adapter(_Hub(_accepted()), monkeypatch)
    a._api_url = "http://api:8090"
    assert await a._notify_frame("http://evil.example/x.jpg") is None
    assert await a._notify_frame("/api/camera/x/snapshot") is None


async def test_a_long_alert_is_cut_to_the_hub_limits(monkeypatch):
    hub = _Hub(_accepted(), [{"ok": True, "slot": 1, "id": 7, "state": "shown"}])
    a = _adapter(hub, monkeypatch)
    await a.handle_command(_cmd(message="đ" * 200, title="Naslov " * 20))
    body = hub.bodies[0]
    assert folded_len(body["text"]) <= NOTIFY_TEXT_MAX
    assert folded_len(body["title"]) <= NOTIFY_TITLE_MAX
    assert body["text"].endswith("...")


def test_folded_length_counts_what_the_hub_widens():
    assert folded_len("čćšž") == 4
    assert folded_len("đ€…°") == 2 + 3 + 3 + 0
    assert fit_folded("kratko", 47) == "kratko"
    cut = fit_folded("€" * 30, 47)
    assert folded_len(cut) <= 47 and cut.endswith("...")


def test_screens_are_the_active_remotes_with_a_screen():
    rf = {"slots": [
        {"slot": 1, "active": True, "has_screen": True, "model_name": "Harmony Elite"},
        {"slot": 2, "active": True, "has_screen": False, "model_name": "Harmony Companion"},
        {"slot": 3, "active": False, "has_screen": True, "model_name": None},
        {"slot": 4, "active": True, "has_screen": True, "model_name": None},
    ]}
    assert screen_slots(rf) == {1: "Harmony Elite", 4: "Remote 4"}
    assert screen_slots({}) == {}


def test_remote_entities_round_trip_and_nothing_else_is_a_remote():
    assert remote_slot(remote_entity(3)) == 3
    assert remote_slot("harmony:hub") is None
    assert remote_slot("harmony:hub_ok") is None
    assert remote_slot("harmony:hub_remote7") is None


def test_a_camera_frame_is_fitted_under_the_hub_limit():
    big = _noise_png((1080, 1440))
    assert len(big) > NOTIFY_FRAME_MAX
    out = frame_jpeg(big)
    assert 0 < len(out) <= NOTIFY_FRAME_MAX
    with Image.open(io.BytesIO(out)) as img:
        assert img.format == "JPEG"
        assert img.width <= NOTIFY_FRAME_SIZE[0] and img.height <= NOTIFY_FRAME_SIZE[1]


def test_the_icon_is_the_remotes_size_and_under_its_limit(tmp_path):
    src = tmp_path / "icon.png"
    src.write_bytes(_png((192, 192)))
    out = icon_png(src)
    assert 0 < len(out) <= NOTIFY_ICON_MAX
    with Image.open(io.BytesIO(out)) as img:
        assert img.size == (40, 40)


def test_notify_may_command_exactly_the_harmony_remotes():
    """The bus grant (dida_core.identity) names the remote entities by hand; it must
    stay the adapter's own ids, and never reach the hub or its keys."""
    from dida_adapter_harmony.mapping import HUB_ENTITY, REMOTE_KEYS, REMOTE_SLOTS, button_entity
    from dida_core.identity import COMMAND_ENTITIES

    granted = {e for e in COMMAND_ENTITIES["notify"] if e.startswith("harmony:")}
    assert granted == {remote_entity(n) for n in REMOTE_SLOTS}
    assert HUB_ENTITY not in granted
    assert not granted & {button_entity(k) for k in REMOTE_KEYS}


async def test_home_states_go_to_the_remotes_slot(monkeypatch):
    hub = _Hub(httpx.Response(200, json={"ok": True, "slot": 2, "states": {}}))
    a = _adapter(hub, monkeypatch)
    await a.handle_command(_cmd(2, "house_state", "house_state", gate="on", lamp="unknown"))
    assert hub.paths == [("POST", "/api/rf/house-state", "slot=2")]
    assert hub.bodies == [{"states": {"gate": "on", "lamp": "unknown"}}]


async def test_home_states_refused_by_the_hub_or_malformed_are_rejected(monkeypatch):
    hub = _Hub(httpx.Response(404, json={"ok": False, "error": "no such route"}))
    a = _adapter(hub, monkeypatch)
    with pytest.raises(CommandRejected, match="no such route"):
        await a.handle_command(_cmd(1, "house_state", "house_state", gate="on"))
    with pytest.raises(CommandRejected, match="not on, off or unknown"):
        await a.handle_command(_cmd(1, "house_state", "house_state", gate="open"))
    assert len(hub.paths) == 1
