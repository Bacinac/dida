"""OPUS · Player, asked over HTTP.

What there is to listen to is not the house's to keep: the records, the songs
and the stations live in OPUS, and so do the bytes. DIDA holds the devices and
the rooms; when somebody in a room asks for music, this module asks the player
what exists and where its bytes are, and the adapters hand that to the device.
Nothing is served from a copy while the player answers — a station list of ours
would be the list still naming a station a month after it was removed over there.

The one copy is the station list as the player last gave it (`radio_stations`),
kept for the emergency install alone: the player is on the machine that fell, a
station's address is the station's own, and the radio must still play.

One credential, the household's service token. In OPUS it is nobody's, so it
reaches only what the house may: the shelf, the queue, the stations, the
television and the wall's photographs. Nothing the browser sends is passed
through as a path.
"""

from __future__ import annotations

import json
import logging
import re
import time
from typing import Any, cast
from urllib.parse import urlsplit

import httpx
from dida_core import app_setting, host_setting, set_app_setting

from dida_api import emergency
from dida_api.common import stored_api_key

log = logging.getLogger("dida.api.opus")

TOKEN_HEADER = "X-OPUS-Token"
_TIMEOUT = 10.0
_STATIONS_TTL = 60.0


class OpusUnavailable(Exception):
    """OPUS is not configured, not reachable, or refused — said out loud, never
    read as an empty shelf."""


class OpusAway(OpusUnavailable):
    """The emergency install holds the house and the player stayed on the machine
    that fell: expected, and not worth a line in the log each time something asks."""


STATIONS_KEY = "radio_stations"
_kept: str | None = None

_client: httpx.AsyncClient | None = None
_client_for: tuple[str, str] | None = None
_stations: tuple[float, list[dict[str, Any]]] = (0.0, [])


async def base(pool) -> str:
    return (await host_setting(pool, "opus_url")).rstrip("/")


async def configured(pool) -> bool:
    return bool(await base(pool)) and bool(await stored_api_key(pool, "opus_token"))


async def house_token(pool) -> str:
    """The household's service token, for a request made on this side only."""
    if emergency.holding():
        raise OpusAway("OPUS is not reachable from the emergency install")
    token = await stored_api_key(pool, "opus_token") or ""
    if not await base(pool) or not token:
        raise OpusUnavailable(
            "OPUS is not configured — set the player's address and token in Settings → Network"
        )
    return token


async def _http(pool) -> httpx.AsyncClient:
    """One connection pool per (address, token), rebuilt when either changes."""
    global _client, _client_for
    token = await house_token(pool)
    url = await base(pool)
    if _client is None or _client_for != (url, token):
        if _client is not None:
            await _client.aclose()
        _client = httpx.AsyncClient(
            base_url=f"{url}/api", headers={TOKEN_HEADER: token}, timeout=_TIMEOUT
        )
        _client_for = (url, token)
    return _client


async def _answered(pool, path: str, params: dict[str, Any]) -> httpx.Response:
    http = await _http(pool)
    try:
        resp = await http.get(path, params=params or None)
    except httpx.HTTPError as exc:
        raise OpusUnavailable(f"OPUS did not answer {path}: {exc}") from exc
    if resp.status_code == 401:
        raise OpusUnavailable("OPUS refused the token — check the token in Settings → Network")
    if resp.status_code == 404:
        raise OpusUnavailable(f"OPUS has no {path}")
    if resp.status_code >= 400:
        raise OpusUnavailable(f"OPUS answered {resp.status_code} for {path}")
    return resp


async def get(pool, path: str, **params) -> dict[str, Any] | list[Any]:
    return (await _answered(pool, path, params)).json()


async def get_object(pool, path: str, **params) -> dict[str, Any]:
    """An answer that is an object, as OPUS gives everywhere but for the artist list."""
    return cast("dict[str, Any]", await get(pool, path, **params))


async def fetch(pool, path: str) -> bytes:
    return (await _answered(pool, path, {})).content


class OpusRefused(Exception):
    """OPUS answered, and the answer was no."""

    def __init__(self, status: int, detail: str) -> None:
        super().__init__(detail)
        self.status = status


async def post(pool, path: str, body: dict[str, Any]) -> dict[str, Any]:
    http = await _http(pool)
    try:
        resp = await http.post(path, json=body)
    except httpx.HTTPError as exc:
        raise OpusUnavailable(f"OPUS did not answer {path}: {exc}") from exc
    if resp.status_code == 401:
        raise OpusUnavailable("OPUS refused the token — check the token in Settings → Network")
    if resp.status_code >= 400:
        try:
            detail = str(resp.json().get("detail") or "")
        except ValueError:
            detail = ""
        raise OpusRefused(
            resp.status_code, detail or f"OPUS answered {resp.status_code} for {path}"
        )
    return resp.json() if resp.content else {}


async def artists(pool) -> list[dict[str, Any]]:
    listed = cast("list[dict[str, Any]]", await get(pool, "/library/music"))
    return [_artist(a) for a in listed]


async def artist(pool, artist_id: int) -> dict[str, Any]:
    return await get_object(pool, f"/library/artist/{artist_id}")


async def release(pool, release_id: int, prefer: str = "stereo") -> dict[str, Any]:
    return await get_object(pool, f"/library/release/{release_id}", prefer=prefer)


async def queue(pool, kind: str, item_id: int, prefer: str = "stereo") -> dict[str, Any]:
    """A record, a song or a station as the devices can be handed it: every row
    with the ticketed address its bytes are fetched from."""
    return await get_object(pool, "/play/queue", kind=kind, id=item_id, prefer=prefer)


async def stations(pool) -> list[dict[str, Any]]:
    """The stations, in the player's order, kept for a minute: the tuner, the
    adapters classifying what a box is playing and the browse page all ask, and
    none of them needs an answer fresher than that."""
    global _stations
    if emergency.holding():
        return await _kept_stations(pool)
    at, kept = _stations
    now = time.monotonic()
    if kept and now - at < _STATIONS_TTL:
        return kept
    try:
        found = await get(pool, "/radio/stations")
    except OpusUnavailable:
        if kept:
            return kept
        raise
    listed = found.get("stations") if isinstance(found, dict) else []
    if listed is None:
        raise OpusUnavailable("OPUS answered /radio/stations without its stations")
    rows = [_station(s) for s in listed]
    _stations = (now, rows)
    await _keep_stations(pool, rows)
    return rows


async def _keep_stations(pool, rows: list[dict[str, Any]]) -> None:
    """Written only when the list changed, so the row's age says when it did."""
    global _kept
    if _kept is None:
        _kept = await app_setting(pool, STATIONS_KEY) or ""
    raw = json.dumps(rows, ensure_ascii=False)
    if rows and raw != _kept:
        await set_app_setting(pool, STATIONS_KEY, raw)
        _kept = raw


async def _kept_stations(pool) -> list[dict[str, Any]]:
    raw = await app_setting(pool, STATIONS_KEY)
    if not raw:
        raise OpusAway("the house kept no station list before it fell")
    return json.loads(raw)


async def station(pool, station_id: int) -> dict[str, Any]:
    """One station of the kept list, as a queue row a device can be handed."""
    found = next((s for s in await _kept_stations(pool) if s["id"] == station_id), None)
    if found is None:
        raise OpusAway(f"station {station_id} is not in the kept list")
    return {"uri": found["url"], "title": found["name"], "art": ""}


def _artist(a: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": a["id"],
        "name": a.get("title") or "",
        "image": a.get("image"),
        "held": a.get("held") or 0,
        "begin_year": a.get("year"),
        "country": a.get("country"),
    }


def _station(s: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": s["id"],
        "name": s.get("title") or "",
        "genre": s.get("subtitle") or "",
        "url": s.get("url") or "",
        "logo": s.get("image"),
    }


_PICTURE = re.compile(r"^/api/pictures/(\d+)$")


def picture(u: str) -> int | None:
    """The OPUS picture an address names, whichever OPUS origin it was written
    for: a list hands out the path, a device what it was given to fetch."""
    found = _PICTURE.match(urlsplit(u).path)
    return int(found.group(1)) if found else None


async def art(pool, picture_id: int, w: int) -> httpx.Response:
    """An OPUS picture by its number, which is all the house can ask for: the
    house is no open proxy."""
    http = await _http(pool)
    try:
        return await http.get(f"/pictures/{picture_id}", params={"w": w})
    except httpx.HTTPError as exc:
        raise OpusUnavailable(f"OPUS did not answer for a picture: {exc}") from exc


async def lyrics(pool, track_id: int) -> dict[str, Any]:
    return await get_object(pool, f"/play/track/{track_id}/lyrics")


async def tv_now(pool) -> dict[str, Any]:
    """What the player says its television is doing, and whether it is open at all."""
    return await get_object(pool, "/tv/now")


async def dac_now(pool) -> dict[str, Any]:
    """What the player's DAC is playing, in the format it was measured and fed."""
    return await get_object(pool, "/dac/now")


async def tv_links(pool) -> list[dict[str, Any]]:
    return (await get_object(pool, "/tv/links")).get("links") or []


async def tv_items(pool, key: str, lang: str) -> list[dict[str, Any]]:
    return (await get_object(pool, f"/tv/items/{key}", lang=lang)).get("items") or []


async def tv_open(pool, body: dict[str, Any]) -> dict[str, Any]:
    return await post(pool, "/tv/open", body)
