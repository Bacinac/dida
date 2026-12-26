"""Adapter records in the demo: the recording keeps none of the typed values, and
the privacy gate refuses any value the stand-in would not have written."""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

from scripts.demo_records import record_leaks, stand_in_records

ROOT = Path(__file__).resolve().parents[1]

FRIGATE_ITEMS = [
    {"key": "name"},
    {"key": "url", "required": True},
    {"key": "user"},
    {"key": "password", "secret": True},
    {"key": "go2rtc"},
]
ESPHOME_ITEMS = [
    {"key": "name"},
    {"key": "host", "required": True},
    {"key": "noise_psk", "secret": True},
    {"key": "password", "secret": True},
]


def _fixtures(frigate_records: list[Any], esphome_records: list[Any]) -> dict[str, Any]:
    return {
        "/adapters": [
            {
                "adapter": "frigate",
                "fields": [
                    {
                        "key": "sites",
                        "type": "records",
                        "items": FRIGATE_ITEMS,
                        "records": frigate_records,
                    }
                ],
            },
            {
                "adapter": "esphome",
                "fields": [
                    {
                        "key": "config",
                        "type": "records",
                        "items": ESPHOME_ITEMS,
                        "records": esphome_records,
                    }
                ],
            },
        ],
        "/entities": [
            {"entity_id": "esphome:node_a:temp", "adapter": "esphome", "device_key": "node_a"},
            {"entity_id": "frigate:yard", "adapter": "frigate", "device_key": None},
        ],
        "/state": [
            {
                "entity_id": "frigate:yard",
                "capability": "camera",
                "value": json.dumps({"site": "Cabin"}),
            }
        ],
    }


TYPED = _fixtures(
    [
        {
            "key": "lakeside",
            "values": {
                "name": "Lakeside",
                "url": "https://cams.lakeside-home.net:8971",
                "user": "camuser",
                "go2rtc": "http://203.0.113.9:1984",
            },
            "set": ["password"],
        }
    ],
    [{"key": "node_a", "values": {"name": "Node A", "host": "garage.lan"}, "set": ["noise_psk"]}],
)


def _gate(fixtures: dict[str, Any], tmp_path: Path) -> subprocess.CompletedProcess[str]:
    """The gate beside the public example mapping: the real demo/anon.json is gitignored."""
    (tmp_path / "scripts").mkdir()
    (tmp_path / "demo").mkdir()
    for name in ("demo-privacy-gate.py", "demo_records.py"):
        shutil.copy(ROOT / "scripts" / name, tmp_path / "scripts" / name)
    shutil.copy(ROOT / "demo/anon.example.json", tmp_path / "demo/anon.json")
    f = tmp_path / "api-fixtures.json"
    f.write_text(json.dumps(fixtures))
    return subprocess.run(
        [sys.executable, str(tmp_path / "scripts/demo-privacy-gate.py"), str(f)],
        capture_output=True,
        text=True,
        check=False,
    )


def test_the_gate_refuses_typed_record_values(tmp_path):
    r = _gate(TYPED, tmp_path)
    assert r.returncode == 1, r.stdout + r.stderr
    for leak in ("cams.lakeside-home.net", "camuser", "203.0.113.9", "garage.lan"):
        assert leak in r.stderr, leak


def test_stand_ins_keep_nothing_typed_and_pass_the_gate(tmp_path):
    fixtures = json.loads(json.dumps(TYPED))
    assert stand_in_records(fixtures) == 2
    text = json.dumps(fixtures["/adapters"])
    for typed in ("Lakeside", "lakeside-home", "camuser", "203.0.113.9", "garage.lan", "Node A"):
        assert typed not in text, typed
    frigate, esphome = (c["fields"][0]["records"] for c in fixtures["/adapters"])
    assert frigate == [
        {
            "key": "cabin",
            "values": {
                "name": "Cabin",
                "url": "https://frigate-1.example",
                "user": "demo",
                "go2rtc": "https://frigate-1.example",
            },
            "set": ["password"],
        }
    ], "one location per recorded camera site, keyed as the UI keys it"
    assert [r["key"] for r in esphome] == ["node_a"], "one node per recorded device"
    assert record_leaks(fixtures) == set()
    assert _gate(fixtures, tmp_path).returncode == 0


def test_a_house_without_records_still_gets_one_to_draw():
    fixtures = _fixtures([], [])
    fixtures["/entities"], fixtures["/state"] = [], []
    stand_in_records(fixtures)
    assert all(len(c["fields"][0]["records"]) == 1 for c in fixtures["/adapters"])
