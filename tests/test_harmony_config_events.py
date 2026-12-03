"""The hub says its config changed (API.md 10.10 `config_changed`, and the mtimes a
/ws snapshot carries); the adapter re-reads its catalog for the files it is built
from. The hub's config version does not move on every such write, so without this
an activity edited on the hub kept its old name and key map in DIDA until a
reconnect. Frames are dida-remote's recordings (tests/dida_remote_fixtures.py).
"""

from __future__ import annotations

import copy

from dida_adapter_harmony.adapter import HarmonyAdapter
from dida_remote_fixtures import frames, load


async def test_a_recorded_config_change_of_the_devices_queues_a_catalog_refresh():
    a = HarmonyAdapter()
    [frame] = frames("ws_config_changed.ndjson")
    assert frame["type"] == "config_changed" and "devices" in frame["files"]
    await a._on_ws(frame)
    assert a._catalog_dirty


async def test_activities_and_the_button_map_queue_it_too():
    for name in ("activities", "remote_map"):
        a = HarmonyAdapter()
        await a._on_ws({"type": "config_changed", "seq": 1, "ts": 1, "files": [name]})
        assert a._catalog_dirty, name


async def test_a_settings_write_leaves_the_catalog_alone():
    a = HarmonyAdapter()
    await a._on_ws({"type": "config_changed", "seq": 1, "ts": 1, "files": ["settings"]})
    assert not a._catalog_dirty


async def test_the_first_snapshot_only_seeds_the_config_mtimes():
    a = HarmonyAdapter()
    await a._on_ws(load("snapshot.json"))
    assert not a._catalog_dirty
    assert a._cfg_mtimes


async def test_a_snapshot_after_a_drop_with_moved_mtimes_queues_a_refresh():
    a = HarmonyAdapter()
    snap = load("snapshot.json")
    await a._on_ws(snap)
    await a._on_ws(snap)
    assert not a._catalog_dirty, "same mtimes: nothing was written"
    moved = copy.deepcopy(snap)
    moved["config"]["files"]["activities"] += 60
    await a._on_ws(moved)
    assert a._catalog_dirty
