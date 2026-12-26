"""The DIDA TV app (android/tv): the box's own screen as a notification target.

The app draws a card over whatever is playing. It listens on no port: the adapter
reaches it only through the ADB link it already holds, with an ordered broadcast
whose result code says what the app did. Everything here is the wording of that
exchange; the adapter decides what to do with the answers.
"""

from __future__ import annotations

import base64
import json
import re
from pathlib import Path
from typing import Any

PACKAGE = "biz.boskovic.dida.tv"
# android/dist, the same artifact directory the api serves the phone app from.
APK = Path("/apk/dida-tv.apk")
META = Path("/apk/tv.json")
DEVICE_APK = "/data/local/tmp/dida-tv.apk"

VERSION_QUERY = f"dumpsys package {PACKAGE} | grep -m1 versionCode="
INSTALL = f"pm install -r {DEVICE_APK}; rm -f {DEVICE_APK}"
# Drawing over other apps is an appop the user would otherwise grant in Settings.
ALLOW_OVERLAY = f"appops set {PACKAGE} SYSTEM_ALERT_WINDOW allow"

# NotifyReceiver's result codes. 0 is `am broadcast` with no receiver reached.
SHOWN = 1
# The app answers the moment the card is drawn. A box that then reaps the process
# takes the card with it (it did, within a second, before the app held a
# foreground service), so the card counts as shown only if the app outlives this.
ALIVE_QUERY = f"pidof {PACKAGE}"
SETTLE_S = 1.5
SECONDS = 10

_VERSION = re.compile(r"versionCode=(\d+)")
_RESULT = re.compile(r'Broadcast completed: result=(-?\d+)(?:, data="(.*)")?')


def artifact_version() -> int | None:
    """The versionCode of the built app, or None where this install has none."""
    if not APK.is_file() or not META.is_file():
        return None
    return int(json.loads(META.read_text(encoding="utf-8"))["versionCode"])


def installed_version(dumpsys: str) -> int | None:
    match = _VERSION.search(dumpsys or "")
    return int(match.group(1)) if match else None


def broadcast(message: str, title: str = "", image: str | None = None) -> str:
    """The shell line that hands one notification to the app. The payload travels
    as URL-safe base64, so no character of a message can end the shell word."""
    body: dict[str, object] = {"message": message, "seconds": SECONDS}
    if title:
        body["title"] = title
    if image:
        body["image"] = image
    payload = base64.urlsafe_b64encode(json.dumps(body, ensure_ascii=False).encode()).decode()
    # A package nobody opened since install or a force-stop is "stopped", and a
    # broadcast skips it unless told otherwise; this app has no screen to open.
    return (
        f"am broadcast --include-stopped-packages -a {PACKAGE}.NOTIFY "
        f"-n {PACKAGE}/.NotifyReceiver --es payload {payload}"
    )


def corner(order: dict[str, object]) -> str:
    """The shell line that hands the corner player one order: play, sound, close
    or status. Its answer carries the corner's state as JSON (`corner_status`)."""
    payload = base64.urlsafe_b64encode(json.dumps(order).encode()).decode()
    return (
        f"am broadcast --include-stopped-packages -a {PACKAGE}.CORNER "
        f"-n {PACKAGE}/.NotifyReceiver --es payload {payload}"
    )


# What the app's player says, as the corner_state the house reads.
CORNER_STATES = {"buffering": "starting", "playing": "playing"}


def corner_status(word: str) -> dict[str, Any]:
    """The app's word on its corner, {} when it said something that is not one."""
    try:
        said = json.loads(word or "")
    except ValueError:
        return {}
    return said if isinstance(said, dict) else {}


def result(output: str) -> tuple[int, str]:
    """(result code, the app's word) out of `am broadcast`'s report."""
    match = _RESULT.search(output or "")
    if not match:
        return 0, (output or "").strip()[-160:]
    return int(match.group(1)), str(match.group(2) or "")
