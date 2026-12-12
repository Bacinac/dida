"""The bus logins the keys service writes: one per identity, each narrowed to its own name.

The server enforces what dida_core.identity says, so a loosened table is a loosened
house even with every test of the server green. These pin the table itself; the
gate's bus boundary suite tries it against the real server.
"""

from __future__ import annotations

import json

import pytest
from dida_core import identity
from dida_core.crypto import adapter_key, bus_password
from dida_core.events import CORE

ROOT = "test-root-key-for-the-bus-logins"
CORE_TOKENS = {"automation", "camera", "cfg", "command", "discover", "engine", "entity",
               "events", "heartbeat", "journal", "logs", "radio", "reachability", "runner",
               "state", "status", "vacuum"}


def _users() -> dict[str, dict]:
    conf = identity.nats_users(ROOT)
    assert conf.startswith("authorization ")
    return {u["user"]: u for u in json.loads(conf.removeprefix("authorization "))["users"]}


def test_every_identity_has_its_own_password():
    names = identity.BUS_CLIENTS | {CORE}
    assert len({bus_password(ROOT, n) for n in names}) == len(names)
    assert bus_password(ROOT, "mqtt") == bus_password(ROOT, "mqtt"), \
        "deterministic: rerunning the keys service on every `up` changes no login"
    assert bus_password(ROOT, "mqtt") != adapter_key(ROOT, "mqtt").rstrip("=")
    with pytest.raises(ValueError):
        bus_password("", "mqtt")


def test_the_server_list_is_core_plus_every_bus_client():
    users = _users()
    assert set(users) == identity.BUS_CLIENTS | {CORE}
    assert all(u["password"] == bus_password(ROOT, n) for n, u in users.items())
    assert users[CORE]["permissions"] == {"publish": {"allow": [">"]}, "subscribe": {"allow": [">"]}}


def test_no_client_is_named_like_a_core_subject():
    """`dida.<name>.ctl` and `dida.discover.<name>` are granted by name: an adapter
    called `runner` would hear the runner's control channel."""
    assert not (identity.BUS_CLIENTS | {CORE}) & CORE_TOKENS


def test_a_client_publishes_under_its_own_name_only():
    for name in identity.BUS_CLIENTS:
        allowed = identity.permissions(name)["publish"]["allow"]
        own = [s for s in allowed if s.split(".")[1] in
               {"state", "entity", "reachability", "heartbeat", "journal", "logs", "cfg"}]
        assert all(s.split(".")[2] == name for s in own), f"{name} speaks in another's name: {own}"
        commands = {s.split(".")[2] for s in allowed
                    if s.startswith("dida.command.") and s.endswith(".>")}
        assert commands == set(identity.COMMANDS.get(name, ())), f"{name} commands {commands}"
        devices = {s.split(".", 3)[3] for s in allowed
                   if s.startswith("dida.command.") and not s.endswith(".>")}
        assert devices == set(identity.COMMAND_ENTITIES.get(name, ())), f"{name} commands {devices}"
        assert not any(s in (">", "dida.>") for s in allowed)


def test_a_client_hears_only_what_is_addressed_to_it():
    for name in identity.BUS_CLIENTS:
        perms = identity.permissions(name)
        heard = set(perms["subscribe"]["allow"]) - set(identity.HEARS.get(name, ()))
        assert heard == {f"dida.command.{name}.>", f"dida.status.{name}", f"dida.discover.{name}",
                         f"dida.{name}.ctl", f"_INBOX.{name}.>", f"dida.reannounce.{name}",
                         "dida.standby"}
        assert perms["allow_responses"] is True


def test_only_core_tells_the_standby_mode():
    """`dida.standby` opens the command gate of a standby copy (`settled`): a client
    that could publish it could open the gate for every adapter."""
    for name in identity.BUS_CLIENTS:
        allowed = identity.permissions(name)["publish"]["allow"]
        assert not any(_covers(pattern, "dida.standby") for pattern in allowed), name


def _covers(pattern: str, subject: str) -> bool:
    want, have = pattern.split("."), subject.split(".")
    for i, token in enumerate(want):
        if token == ">":
            return i < len(have)
        if i >= len(have) or token not in ("*", have[i]):
            return False
    return len(want) == len(have)


def test_only_broker_clients_reach_the_broker():
    assert "dida.cfg.netmgr" not in identity.permissions("netmgr")["publish"]["allow"]
    assert "dida.cfg.mqtt" in identity.permissions("mqtt")["publish"]["allow"]


def test_the_keys_service_writes_every_login(tmp_path, monkeypatch):
    monkeypatch.setattr(identity.os, "chown", lambda p, u, g: None)
    identity.write_keys(ROOT, tmp_path)
    for name in identity.BUS_CLIENTS | {CORE}:
        path = tmp_path / name / "nats"
        assert path.read_text() == bus_password(ROOT, name)
        assert path.stat().st_mode & 0o777 == 0o400
    assert (tmp_path / "nats-server" / "users.conf").read_text() == identity.nats_users(ROOT)


def test_only_core_answers_or_asks_a_services_liveness():
    """`dida.alive.<service>` is how the api learns a core service stopped. An
    adapter that could answer it would vouch for a dead engine; one that could ask
    it would learn nothing it needs."""
    from dida_core.liveness import LIVENESS_SERVICES, liveness_subject

    def reaches(allowed, subject):
        for pattern in allowed:
            p, s = pattern.split("."), subject.split(".")
            if p[-1] == ">" and len(s) >= len(p) - 1 and all(a in ("*", b) for a, b in zip(p[:-1], s, strict=False)):
                return True
            if len(p) == len(s) and all(a in ("*", b) for a, b in zip(p, s, strict=True)):
                return True
        return False

    for name in identity.BUS_CLIENTS:
        perms = identity.permissions(name)
        for svc in LIVENESS_SERVICES:
            subject = liveness_subject(svc)
            assert not reaches(perms["publish"]["allow"], subject), f"{name} may ask {subject}"
            assert not reaches(perms["subscribe"]["allow"], subject), f"{name} may answer {subject}"


def test_no_stream_swallows_a_liveness_request():
    """A JetStream stream answers whatever lands on its subjects with a PubAck. On
    `dida.journal.alive` the journal stream did exactly that: the api read the
    PubAck as the journal's reply and the request was stored as a journal event."""
    from dida_core.bus import _STREAMS
    from dida_core.liveness import LIVENESS_SERVICES, liveness_subject

    for svc in LIVENESS_SERVICES:
        subject = liveness_subject(svc)
        for stream, subjects in _STREAMS:
            for pattern in subjects:
                head = pattern.removesuffix(".>")
                assert not (subject == pattern or (pattern.endswith(".>") and subject.startswith(head + "."))), \
                    f"{subject} lands in stream {stream} ({pattern})"


def test_notify_commands_the_remote_screens_and_nothing_else_of_the_hub():
    """notify delivers to a Harmony remote's screen; the same login must not start
    an activity on the hub or press its keys. That the six ids are the harmony
    adapter's own remote entities is pinned in tests/test_harmony_notify.py."""
    allowed = set(identity.permissions("notify")["publish"]["allow"])
    commands = {s for s in allowed if s.startswith("dida.command.")}
    assert commands == {f"dida.command.harmony.harmony:hub_remote{n}" for n in range(1, 7)}
    assert "dida.command.harmony.>" not in allowed
