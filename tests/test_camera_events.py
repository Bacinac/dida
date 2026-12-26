"""The event grid asks the archive for one kind of thing, one person and one
window of time, and the archive is asked in its own words.

BABA's visits filter by class (repeated, since a vehicle is five COCO classes),
by identity and by an ISO window; Frigate's events by a comma-separated label
list and an epoch window. The kind → labels table is `dida_core.object_classes`,
the same one the adapters fold a label with.
"""

from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any, ClassVar, cast

import pytest
from dida_api import camera as mod
from dida_core.object_classes import KINDS, object_class
from fastapi import HTTPException

if TYPE_CHECKING:
    from collections.abc import Iterable

    from dida_api.auth import AuthUser
    from starlette.requests import Request

GID = "0b6f3c1e-8a4d-4f5e-9c2b-7d1e2f3a4b5c"
BABA = {
    "stream": "west",
    "baba_id": "cam-uuid",
    "events": "http://b:8080/sightings",
    "auth": "baba",
}
FRIGATE = {"stream": "terrace", "events": "http://nvr.local/api/events"}


class _Client:
    answer: ClassVar[list[Any]] = []
    status = 200
    asked: ClassVar[list[tuple[str, list[Any]]]] = []

    def __init__(self, *a, **kw) -> None:
        pass

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def get(self, url, params=None, headers=None):
        type(self).asked.append((url, list(params or [])))
        return SimpleNamespace(status_code=self.status, json=lambda: self.answer)


@pytest.fixture
def archive(monkeypatch):
    def use(
        desc: dict[str, Any], answer: Iterable[object] = (), status: int = 200
    ) -> type[_Client]:
        client = type("C", (_Client,), {"answer": list(answer), "status": status, "asked": []})

        async def _guard(request, entity_id, user):
            return None

        async def _descriptor(request, entity_id):
            return desc

        async def _headers(desc, url, pool, *, refresh=False):
            return {}

        monkeypatch.setattr(mod, "_guard", _guard)
        monkeypatch.setattr(mod, "_camera_descriptor", _descriptor)
        monkeypatch.setattr(mod, "_auth_headers", _headers)
        monkeypatch.setattr(mod.httpx, "AsyncClient", client)
        return client

    return use


REQ = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(pool=None)))


async def _events(eid: str, **kw):
    args: dict[str, Any] = {
        "kind": "",
        "person": "",
        "since": None,
        "until": None,
        "limit": 60,
    } | kw
    return await mod.camera_events(eid, cast("Request", REQ), cast("AuthUser", object()), **args)


def _values(params: list[Any], key: str) -> list[Any]:
    return [v for k, v in params if k == key]


async def test_a_baba_camera_is_asked_for_the_kinds_classes_one_person_and_a_window(archive):
    client = archive(BABA)
    since = datetime(2026, 12, 17, 23, 0, tzinfo=UTC).timestamp()
    until = datetime(2026, 12, 18, 23, 0, tzinfo=UTC).timestamp()
    await _events("baba:west", kind="vehicle", person=GID, since=since, until=until, limit=40)
    url, params = client.asked[0]
    assert url == "http://b:8080/sightings"
    assert _values(params, "camera_id") == ["cam-uuid"]
    assert sorted(_values(params, "class_name")) == sorted(KINDS["vehicle"])
    assert "car" in _values(params, "class_name") and "bicycle" in _values(params, "class_name")
    assert _values(params, "identity") == [GID]
    assert _values(params, "since") == ["2026-12-17T23:00:00+00:00"]
    assert _values(params, "until") == ["2026-12-18T23:00:00+00:00"]
    assert _values(params, "limit") == [40]


async def test_a_frigate_camera_is_asked_in_its_own_words(archive):
    client = archive(FRIGATE)
    await _events("frigate:terrace", kind="animal", since=100.0, until=200.0)
    url, params = client.asked[0]
    assert url == "http://nvr.local/api/events"
    assert _values(params, "camera") == ["terrace"]
    (labels,) = _values(params, "labels")
    assert set(labels.split(",")) == KINDS["animal"]
    assert _values(params, "after") == [100.0]
    assert _values(params, "before") == [200.0]


async def test_no_kind_asks_for_everything(archive):
    client = archive(BABA)
    await _events("baba:west")
    _, params = client.asked[0]
    assert _values(params, "class_name") == []
    assert _values(params, "identity") == []


async def test_a_visit_becomes_one_tile_with_its_person_its_crop_and_a_playable_clip(archive):
    visit = {
        "id": "sighting:cam:gid:1797576313",
        "class_name": "person",
        "identity": {"name": "Ana", "kind": "person"},
        "started_at": "2026-12-18T09:00:00+00:00",
        "ended_at": "2026-12-18T09:40:00+00:00",
        "thumbnail_path": "thumbnails/9cfc.jpg",
        "recording": {
            "start_at": "2026-12-18T09:00:00+00:00",
            "end_at": "2026-12-18T09:40:00+00:00",
        },
    }
    crop_only = {
        **visit,
        "id": "sighting:2",
        "identity": None,
        "thumbnail_path": "crops/01ef.jpg",
        "recording": None,
    }
    archive(BABA, [visit, crop_only])
    a, b = (await _events("baba:west"))["events"]
    start = datetime(2026, 12, 18, 9, 0, tzinfo=UTC).timestamp()
    assert a["label"] == "person" and a["sub_label"] == "Ana"
    assert a["thumb"] == "9cfc.jpg" and a["has_snapshot"]
    assert a["start_time"] == start
    assert a["clip_start"] == start - 3.0
    assert a["clip_end"] - a["clip_start"] <= mod._CLIP_CAP_S
    assert b["thumb"] == "" and not b["has_snapshot"]
    assert b["sub_label"] is None
    assert not b["has_clip"] and b["clip_start"] is None


async def test_an_archive_that_fails_is_said_to_fail_not_shown_as_empty(archive):
    archive(BABA, status=500)
    with pytest.raises(HTTPException) as e:
        await _events("baba:west")
    assert e.value.status_code == 502


async def test_a_person_is_an_identity_and_only_where_the_archive_has_identities(archive):
    archive(BABA)
    with pytest.raises(HTTPException) as e:
        await _events("baba:west", person="../../users")
    assert e.value.status_code == 400
    archive(FRIGATE)
    with pytest.raises(HTTPException) as e:
        await _events("frigate:terrace", person=GID)
    assert e.value.status_code == 400


def test_a_label_folds_into_its_kind():
    assert object_class("truck") == "vehicle"
    assert object_class("Motorbike") == "vehicle"
    assert object_class("giraffe") == "animal"
    assert object_class("person") == "person"
    assert object_class("umbrella") == "other"
    assert object_class(None) == "other"
