"""Record every API response the real DIDA UI asks for, route by route.

Drives the actual app on the dev instance (which holds the anonymised
production snapshot) and captures each /api GET into a fixture map. The demo
build replays these, so the shipped frontend is the real one — only its
network layer is swapped.
"""

import contextlib
import json
import os
import sys
from pathlib import Path
from typing import Any, cast
from urllib.parse import urlsplit

from playwright.sync_api import Error as PlaywrightError
from playwright.sync_api import sync_playwright

BASE = os.environ.get("DIDA_DEMO_UI", "http://localhost:5173")
USER = os.environ.get("DIDA_DEMO_USER", "admin")
PW = os.environ.get("DIDA_DEMO_PASS", "")
OUT = Path(os.environ.get("DIDA_DEMO_OUT", "/out"))
# Keyed outside the path namespace (every path starts with "/"); demo-net.js
# answers these with their recorded status instead of a 200 it never saw.
ERRORS = "__errors__"

ROUTES = [
    "/floorplan",
    "/cameras",
    "/media",
    "/heating",
    "/automations",
    "/automations/schedules",
    "/history",
    "/panel",
    "/entry",
    "/about",
    "/account",
    "/settings/adapters",
    "/settings/alerts",
    "/settings/areas",
    "/settings/backup",
    "/settings/commands",
    "/settings/contacts",
    "/settings/devices",
    "/settings/floors",
    "/settings/helpers",
    "/settings/keys",
    "/settings/logs",
    "/settings/network",
    "/settings/panel",
    "/settings/retention",
    "/settings/scenes",
    "/settings/system",
    "/settings/translations",
    "/settings/users",
    "/settings/zones",
]


def scrub_cloudflare(fixtures: dict[str, object]) -> int:
    """Drop the tunnel's route entities from the recorded fixtures.

    Each Cloudflare route registers an entity named after its public hostname, so
    the list is the household's whole ingress inventory under one family domain —
    nothing a demo needs, and the privacy gate rightly refuses to publish it. The
    route names also reach the translation catalogue (adapter descriptors), which
    is why this scrubs three surfaces, not just /entities.
    """
    ents = fixtures.get("/entities")
    if not isinstance(ents, list):
        return 0
    rows = cast("list[dict[str, Any]]", ents)
    names = {e.get("name") for e in rows if str(e.get("entity_id", "")).startswith("cloudflare:")}
    if not names:
        return 0
    dropped = 0
    for key, body in list(fixtures.items()):
        if not isinstance(body, list):
            continue
        listed = cast("list[dict[str, Any]]", body)
        path = key.split("?", 1)[0]
        if path in ("/entities", "/state"):
            keep = [r for r in listed if not str(r.get("entity_id", "")).startswith("cloudflare:")]
        elif path == "/translations/keys":
            keep = [r for r in listed if r.get("key") not in names]
        else:
            continue
        dropped += len(body) - len(keep)
        fixtures[key] = keep
    return dropped


def unanswered(
    errors: dict[str, dict[str, Any]], fixtures: dict[str, object]
) -> dict[str, dict[str, Any]]:
    """The error replies to calls that never once answered 200.

    Dropping them left a hole the replay filled with `[]`, a body of the wrong
    shape: the contacts page read `labels` off a list and threw. A call that did
    answer 200 at some point keeps that body (the pre-login 401 of /auth/me).
    A 401 is never replayed: the client reads it as a lost session and the demo,
    whose visitor is always signed in, would send them to the login page."""
    return {k: v for k, v in errors.items() if k not in fixtures and v["status"] != 401}


def visit(page, route: str, seen: list[str], fixtures: dict[str, object]) -> bool:
    """Open one route, twice if it stays silent; True once it has answered."""
    for attempt in (1, 2):
        before = len(seen)
        with contextlib.suppress(Exception):  # a poll-forever page never settles
            page.goto(f"{BASE}{route}", wait_until="networkidle", timeout=25000)
        waited = 0
        while len(seen) == before and waited < 10000:
            page.wait_for_timeout(100)
            waited += 100
        if len(seen) > before:
            page.wait_for_timeout(1200)
            late = f" (first answer after {waited} ms)" if waited > 1200 else ""
            print(f"  {route}: {len(fixtures)} recorded{late}", flush=True)
            return True
        print(f"  {route}: silent, attempt {attempt}/2", flush=True)
    return False


def main() -> int:
    fixtures: dict[str, object] = {}
    errors: dict[str, dict[str, Any]] = {}
    misses: list[str] = []
    seen: list[str] = []  # every answer, error or not, in order — the liveness signal
    gone: set[str] = set()

    with sync_playwright() as p:
        b = p.chromium.launch()
        # Without this the browser answers repeat calls from cache (304, no
        # body) and those endpoints never get recorded — half the app then
        # ships empty.
        ctx = b.new_context(
            viewport={"width": 1440, "height": 900},
            extra_http_headers={"Cache-Control": "no-cache", "Pragma": "no-cache"},
        )
        page = ctx.new_page()

        def on_response(res):
            u = urlsplit(res.url)
            if "/api/" not in u.path or res.request.method != "GET":
                return
            if res.status != 200 and res.status < 400:
                return
            key = u.path.split("/api", 1)[1] + (("?" + u.query) if u.query else "")
            # An error is an answer too: a route whose only call failed is not
            # silent, and the log says which call and how.
            seen.append(key)
            # Only the app's own calls: a camera <img> that 404s is not a body
            # anything reads, and the replay answers snapshots itself.
            if res.status >= 400 and res.request.resource_type in ("fetch", "xhr"):
                try:
                    body = res.json()
                except (ValueError, PlaywrightError):
                    body = None
                if key not in errors:
                    print(f"    {key}: {res.status}", flush=True)
                errors[key] = {"status": res.status, "body": body}
            if res.status >= 400:
                return
            try:
                fixtures[key] = res.json()
            except ValueError:
                misses.append(f"{key} ({res.status})")
            except PlaywrightError:
                # The page moved on before the body was read and the browser let
                # it go. The same call is nearly always answered again on another
                # route; the ones that never are get named below.
                gone.add(key)

        page.on("response", on_response)

        page.goto(f"{BASE}/login", wait_until="networkidle")
        # A vite error overlay intercepts every pointer event; one reload clears a
        # transient HMR error. If it survives the reload, fail with the overlay's
        # own text instead of an opaque click timeout.
        if page.locator("vite-error-overlay").count():
            page.reload(wait_until="networkidle")
            if page.locator("vite-error-overlay").count():
                text = page.locator("vite-error-overlay").inner_text()[:400]
                raise RuntimeError(f"vite error overlay is up: {text}")
        page.fill("#u", USER)
        page.fill("#p", PW)
        page.click('button[type="submit"]')
        page.wait_for_url(lambda u: "/login" not in u, timeout=15000)

        # A route that never loads takes its endpoints with it, and the fixture map
        # says nothing about the hole: a busy box once published 31 of 40 endpoints
        # as if complete, leaving Media, Schedules and Entry blank in the demo. So
        # each route must be seen ANSWERING — at least one recorded response.
        #
        # Deliberately not "did it reach networkidle": the camera pages poll their
        # snapshots forever and never go idle, so they always time out while their
        # endpoints record perfectly well. Silence is the symptom, not the timeout.
        #
        # Networkidle can also come before the page has asked for anything, on a dev
        # server still compiling after its restart, so the wait is for the first answer.
        failed = [r for r in ROUTES if not visit(page, r, seen, fixtures)]

        ctx.close()
        b.close()

    if failed:
        print("REFUSING: routes never settled:", ", ".join(failed), file=sys.stderr)
        return 1

    print("cloudflare rows dropped:", scrub_cloudflare(fixtures))
    failures = unanswered(errors, fixtures)
    fixtures[ERRORS] = failures
    (OUT / "api-fixtures.json").write_text(json.dumps(fixtures))
    print("endpoints:", len(fixtures) - 1)
    print(
        "error answers replayed as recorded:",
        ", ".join(f"{k} ({v['status']})" for k, v in sorted(failures.items())) or "none",
    )
    print("non-JSON responses:", misses[:8] or "none")
    print("bodies dropped before they were read:", sorted(gone - fixtures.keys()) or "none")
    return 0


if __name__ == "__main__":
    sys.exit(main())
