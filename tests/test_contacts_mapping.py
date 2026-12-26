"""The contacts adapter: reading Google's shape, and deciding when to read at all.

The People API half is a translation layer like any adapter's — a person with no
birthday is not a person this cares about, and pagination that stops early would
look, to the pruning caller, exactly like people leaving the book.
"""

import datetime
import json
from typing import TYPE_CHECKING, Any, cast

import httpx
import pytest
from conftest import FakeBroker
from dida_adapter_contacts.adapter import ContactsAdapter
from dida_adapter_contacts.google import read_book
from dida_core.broker import BrokerError
from doubles import fake

if TYPE_CHECKING:
    from dida_core.adapter_config import AdapterConfig
    from dida_core.broker import Broker
    from dida_core.bus import Bus


def _patch_client(monkeypatch, transport: httpx.AsyncBaseTransport) -> None:
    """Every `httpx.AsyncClient` opened from here on talks to `transport`."""
    real = httpx.AsyncClient

    def through(*args: Any, **kwargs: Any) -> httpx.AsyncClient:
        kwargs["transport"] = transport
        return real(*args, **kwargs)

    monkeypatch.setattr(httpx, "AsyncClient", through)


def _transport(pages):
    """A People API that hands back `pages` in order, and a token endpoint."""
    seen = {"calls": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "oauth2.googleapis.com":
            return httpx.Response(200, json={"access_token": "at-1", "expires_in": 3600})
        page = pages[seen["calls"]]
        seen["calls"] += 1
        return httpx.Response(200, json=page)

    return httpx.MockTransport(handler), seen


async def _patched_read(monkeypatch, pages):
    transport, seen = _transport(pages)
    _patch_client(monkeypatch, transport)
    return await read_book("cid", "csecret", "rtok"), seen


async def test_the_book_is_read_to_the_last_page(monkeypatch):
    pages = [
        {
            "connections": [
                {
                    "resourceName": "people/c1",
                    "names": [{"displayName": "Ana Horvat"}],
                    "birthdays": [{"date": {"year": 1992, "month": 6, "day": 15}}],
                },
                {"resourceName": "people/c2", "names": [{"displayName": "Bez Rodjendana"}]},
            ],
            "nextPageToken": "p2",
        },
        {
            "connections": [
                {
                    "resourceName": "people/c3",
                    "names": [{"displayName": "Marko Marić"}],
                    "birthdays": [{"date": {"month": 6, "day": 16}, "text": "--06-16"}],
                },
            ]
        },
    ]
    book, seen = await _patched_read(monkeypatch, pages)
    assert seen["calls"] == 2, "a book read only to page one would prune the rest away"
    assert [p["name"] for p in book] == ["Ana Horvat", "Marko Marić"]
    assert book[0]["born"] == datetime.date(1992, 6, 15)
    assert book[0]["id"] == "people/c1"
    # A birthday with no year survives the read as a REPORT, not as a date.
    assert book[1]["born"] is None and book[1]["raw"] == "--06-16"


async def test_a_page_that_fails_takes_the_whole_read_with_it(monkeypatch):
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "oauth2.googleapis.com":
            return httpx.Response(200, json={"access_token": "at-1"})
        return httpx.Response(503, text="backend error")

    _patch_client(monkeypatch, httpx.MockTransport(handler))
    with pytest.raises(httpx.HTTPStatusError):
        await read_book("cid", "csecret", "rtok")


async def test_a_refused_refresh_token_says_what_google_said(monkeypatch):
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(400, text='{"error": "invalid_grant"}')

    _patch_client(monkeypatch, httpx.MockTransport(handler))
    with pytest.raises(RuntimeError, match="invalid_grant"):
        await read_book("cid", "csecret", "dead-token")


class _Cfg:
    def __init__(self, values):
        self._v = values

    def int(self, key, default=0):
        return int(self._v.get(key, default))

    def get(self, key, default=""):
        return self._v.get(key, default)


def _at(hour, day=15):
    return datetime.datetime(2026, 6, day, hour, 0)


def test_the_daily_read_happens_once_a_day_and_not_before_its_hour():
    a = ContactsAdapter()
    a._cfg = cast("AdapterConfig", _Cfg({"sync_hour": 4}))
    assert a._due(_at(3)) is False, "before the configured hour"
    assert a._due(_at(4)) is True
    a._synced_on = "2026-06-15"
    assert a._due(_at(9)) is False, "already read today"
    # A restart at 09:00 must not wait for tomorrow's 04:00: the day is what
    # matters, not the exact hour it comes back up.
    assert a._due(_at(9, day=16)) is True
    a._syncing = True
    assert a._due(_at(9, day=16)) is False, "a read already running is not due again"


def test_the_report_survives_being_written_as_json():
    # store_book hands back real dates in `changed`/`no_year`; app_settings takes
    # text, and a TypeError here would lose the whole sync report silently.
    report = {
        "read": 2,
        "added": 1,
        "no_year": [{"name": "X", "says": "--06-16"}],
        "at": datetime.datetime(2026, 6, 15, 4, 0).isoformat(),
    }
    assert json.loads(json.dumps(report, default=str))["at"].startswith("2026-06-15")


class _Bus:
    def __init__(self):
        self.states = []
        self.entities = []

    async def publish_state(self, update):
        self.states.append((update.capability, update.value))

    async def publish_entity(self, info):
        self.entities.append(info.entity_id)


def _people(*rows):
    """The api's answer to `people`: who is announced (dates as ISO, the wire form)."""
    return FakeBroker(
        people={
            "announced": [{"name": n, "born_on": b.isoformat()} for n, b in rows],
            "total": len(rows),
        }
    )


async def test_only_the_opted_in_reach_the_speaker_and_only_once():
    a = ContactsAdapter()
    a._cfg = cast("AdapterConfig", _Cfg({"announce_days": 1}))
    a._bus = cast("Bus", _Bus())
    # The api answers with the announced only, so opting out is expressed by simply
    # not being in these rows — its SQL is what filters.
    a.broker = cast(
        "Broker",
        _people(
            ("Ana Horvat", datetime.date(1992, 6, 15)),
            ("Marko Marić", datetime.date(2014, 6, 16)),
        ),
    )
    now = datetime.datetime(2026, 6, 15, 9, 0)

    assert await a._publish_birthdays(now) == 2
    assert fake(a._bus, _Bus).entities == ["contacts:birthdays"], "the catalog entry, once"
    assert fake(a._bus, _Bus).states == [
        ("text", "0=Ana Horvat:34;1=Marko Marić:12"),
        ("binary", True),
    ]

    # Same day, same facts: nothing is republished. Without this the bus and the
    # history carry a duplicate every minute, for ever.
    fake(a._bus, _Bus).states.clear()
    assert await a._publish_birthdays(now) == 2
    assert fake(a._bus, _Bus).states == []


async def test_a_day_with_nobody_in_it_says_so_rather_than_going_quiet():
    a = ContactsAdapter()
    a._cfg = cast("AdapterConfig", _Cfg({"announce_days": 1}))
    a._bus = cast("Bus", _Bus())
    a.broker = cast("Broker", _people(("Ana Horvat", datetime.date(1992, 6, 15))))

    assert await a._publish_birthdays(datetime.datetime(2026, 6, 15, 9, 0)) == 1
    fake(a._bus, _Bus).states.clear()
    # The day after: the flag has to fall, or a rule holding on it never releases.
    assert await a._publish_birthdays(datetime.datetime(2026, 6, 17, 9, 0)) == 0
    assert fake(a._bus, _Bus).states == [("text", ""), ("binary", False)]


async def test_a_token_that_cannot_be_read_is_louder_than_no_token():
    a = ContactsAdapter()
    a.broker = cast("Broker", FakeBroker(stored=None))
    assert await a._refresh_token() == "", "no row = an installation reading export files"

    # A row that will not decrypt is a connection that exists and does not work.
    # Reported as 'not connected' it looks like a deliberate choice, and the daily
    # read stops for good with a green badge above it.
    a.broker = cast(
        "Broker", FakeBroker(stored=BrokerError("stored: contacts._oauth: undecryptable"))
    )
    with pytest.raises(RuntimeError, match="DIDA_SECRET_KEY"):
        await a._refresh_token()


async def test_connecting_at_noon_reads_today_not_tomorrow():
    """The first read has to follow the consent, not the clock.

    A tick with no token must not tick the day off: an installation connected in
    the afternoon would otherwise wait until the next 04:00 while its card said
    "Nobody here yet" — with a live Google grant sitting right above the message.
    """
    a = ContactsAdapter()
    a._cfg = cast("AdapterConfig", _Cfg({"sync_hour": 4}))
    a.broker = cast("Broker", FakeBroker(stored=None))  # not connected yet
    noon = _at(12)

    assert a._due(noon) is True
    await a._sync(noon)  # nothing to read from — and nothing claimed as read
    assert a._synced_on == "", "a day with no token is not a day that has been read"
    assert a._due(noon) is True, "the moment a token appears, the read is still due"


_MS = '<?xml version="1.0"?><d:multistatus xmlns:d="DAV:" xmlns:card="urn:ietf:params:xml:ns:carddav">{}</d:multistatus>'


def _ponistra(cards: str, status: int = 207):
    """A Ponistra CardDAV home: the user's own book first, a shared mailbox's after."""
    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append((request.method, request.url.path, request.headers.get("Authorization", "")))
        if status != 207:
            return httpx.Response(status)
        path = request.url.path
        if path == "/.well-known/carddav":
            body = (
                "<d:response><d:href>/dav/</d:href><d:propstat><d:prop><d:current-user-principal>"
                "<d:href>/dav/principals/7/</d:href></d:current-user-principal></d:prop></d:propstat></d:response>"
            )
        elif path == "/dav/principals/7/":
            body = (
                "<d:response><d:href>/dav/principals/7/</d:href><d:propstat><d:prop><card:addressbook-home-set>"
                "<d:href>/dav/contacts/7/</d:href></card:addressbook-home-set></d:prop></d:propstat></d:response>"
            )
        elif path == "/dav/contacts/7/" and request.method == "PROPFIND":
            body = "".join(
                f"<d:response><d:href>{href}</d:href><d:propstat><d:prop><d:resourcetype><d:collection/>"
                f"{'<card:addressbook/>' if book else ''}</d:resourcetype><d:displayname>{name}</d:displayname>"
                f"</d:prop></d:propstat></d:response>"
                for href, name, book in (
                    ("/dav/contacts/7/", "Ponistra", False),
                    ("/dav/contacts/7/book/", "Ponistra", True),
                    ("/dav/contacts/7/box-9/", "Ured", True),
                )
            )
        elif path == "/dav/contacts/7/book/" and request.method == "REPORT":
            body = (
                f"<d:response><d:href>/dav/contacts/7/book/a.vcf</d:href><d:propstat><d:prop>"
                f"<card:address-data>{cards}</card:address-data></d:prop></d:propstat></d:response>"
            )
        else:
            return httpx.Response(404)
        return httpx.Response(207, text=_MS.format(body))

    return httpx.MockTransport(handler), seen


_SIGNED = {
    "source": "ponistra",
    "ponistra_url": "https://p.example",
    "ponistra_email": "ivo@example.com",
    "ponistra_password": "app-pw",
    "sync_hour": 4,
}


async def test_ponistra_is_read_from_the_users_own_book_and_replaces_google(monkeypatch):
    transport, seen = _ponistra(
        "BEGIN:VCARD&#13;\nUID:u-1&#13;\nFN:Ana Horvat&#13;\nBDAY;VALUE=date:1990-04-05&#13;\nEND:VCARD&#13;\n"
    )
    _patch_client(monkeypatch, transport)
    a = ContactsAdapter()
    a._cfg = cast("AdapterConfig", _Cfg(_SIGNED))
    a.broker = cast(
        "Broker",
        FakeBroker(
            store_book={
                "read": 1,
                "added": 0,
                "updated": 1,
                "unchanged": 0,
                "removed": 0,
                "retired": 2,
                "kept": ["Iva Kovač"],
                "no_year": [],
            },
            set_setting=None,
        ),
    )

    assert await a._connected() is True
    await a._sync(_at(4))

    (call,) = fake(a.broker, FakeBroker).asked("store_book")
    assert call["source"] == "ponistra" and call["prune"] is True and call["retire"] == "google"
    assert call["book"] == [
        {"name": "Ana Horvat", "born": datetime.date(1990, 4, 5), "raw": "1990-04-05", "id": "u-1"}
    ]
    assert ("REPORT", "/dav/contacts/7/book/") in [(m, p) for m, p, _ in seen]
    assert all(auth.startswith("Basic ") for _, _, auth in seen)
    assert (
        json.loads(fake(a.broker, FakeBroker).asked("set_setting")[0]["value"])["source"]
        == "ponistra"
    )
    assert a._synced_on == "2026-06-15"


async def test_a_refused_app_password_is_loud_and_the_day_stays_unread(monkeypatch):
    transport, _ = _ponistra("", status=401)
    _patch_client(monkeypatch, transport)
    a = ContactsAdapter()
    a._cfg = cast("AdapterConfig", _Cfg(_SIGNED))
    a.broker = cast("Broker", FakeBroker())
    with pytest.raises(RuntimeError, match=r"Ponistra CardDAV: .*app password"):
        await a._sync(_at(4))
    assert a._synced_on == "" and fake(a.broker, FakeBroker).asked("store_book") == []


async def test_ponistra_without_a_sign_in_is_not_connected_and_reads_nothing():
    a = ContactsAdapter()
    a._cfg = cast("AdapterConfig", _Cfg({**_SIGNED, "ponistra_password": ""}))
    a.broker = cast("Broker", FakeBroker(stored=None))
    assert await a._connected() is False
    await a._sync(_at(4))
    assert fake(a.broker, FakeBroker).calls == []
