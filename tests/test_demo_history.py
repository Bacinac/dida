from __future__ import annotations

import ast
import contextlib
import fcntl
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import uuid4

import clickhouse_connect
import pytest
from dida_core import apply_ch_migrations, ch_client, pg_pool
from dida_core.day_rollup import apply_house_day
from dida_core.need import need

from scripts.demo_history import TABLES, HistoryRollbackError, replace_history


@pytest.fixture
async def history():
    schema = await ch_client()
    await apply_ch_migrations(schema, "/w/ch/migrations")
    await apply_house_day(schema, "Europe/Zagreb")
    await schema.close()
    client = clickhouse_connect.get_client(
        host=os.environ.get("CLICKHOUSE_HOST", "clickhouse"),
        port=int(os.environ.get("CLICKHOUSE_PORT", "8123")),
        username=os.environ.get("CLICKHOUSE_USER", "dida"),
        password=os.environ["CLICKHOUSE_PASSWORD"],
        database=os.environ.get("CLICKHOUSE_DB", "dida"),
    )
    for table in TABLES:
        client.command(f"TRUNCATE TABLE {table}")
    client.command("DROP TABLE IF EXISTS demo_source_raw SYNC")
    client.command("DROP TABLE IF EXISTS demo_source_hour SYNC")
    client.command("CREATE TABLE demo_source_raw AS state_history")
    client.command("CREATE TABLE demo_source_hour AS state_history_1h")
    cutoff = datetime.now(UTC).replace(minute=0, second=0, microsecond=0)
    client.insert(
        "demo_source_raw",
        [
            [cutoff - timedelta(days=7), "meter:old", "energy", "demo", 5.0, None],
            [cutoff - timedelta(days=2, minutes=40), "meter:one", "energy", "demo", 10.0, None],
            [cutoff - timedelta(days=2, minutes=20), "meter:one", "energy", "demo", 30.0, None],
            [cutoff - timedelta(days=1), "meter:one", "power", "demo", 200.0, None],
        ],
        column_names=["ts", "entity_id", "capability", "adapter", "value_num", "value_str"],
    )
    client.command(
        "INSERT INTO demo_source_hour SELECT toStartOfHour(ts) AS bucket, entity_id, capability, "
        "avgState(assumeNotNull(value_num)), minState(assumeNotNull(value_num)), maxState(assumeNotNull(value_num)), "
        "argMinState(assumeNotNull(value_num), ts), argMaxState(assumeNotNull(value_num), ts), countState() "
        "FROM demo_source_raw GROUP BY entity_id, capability, bucket"
    )
    # Every test seeds the same block. The rollups keep a deduplication window, and
    # from ClickHouse 26.3 a block one of them has seen drops the whole insert,
    # state_history included, whatever insert_deduplicate says; a token of its own
    # makes each seed a new insert.
    client.insert(
        "state_history",
        [
            [cutoff - timedelta(days=100), "obsolete", "energy", "demo", 1000.0, None],
            [cutoff - timedelta(days=100), "thermometer", "temperature", "demo", 22.0, None],
        ],
        column_names=["ts", "entity_id", "capability", "adapter", "value_num", "value_str"],
        settings={"insert_deduplication_token": uuid4().hex},
    )
    yield client, cutoff
    client.close()


def snapshots(client, cutoff, block_size=1):
    stamp = int(cutoff.timestamp())
    return (
        client.raw_query(
            "SELECT * FROM demo_source_hour FORMAT Native", settings={"max_block_size": block_size}
        ),
        client.raw_query(
            f"SELECT * FROM demo_source_raw WHERE ts >= toDateTime({stamp}) - INTERVAL 3 DAY FORMAT Native",  # noqa: S608
            settings={"max_block_size": block_size},
        ),
    )


def query(client):
    return lambda sql: client.raw_query(sql, fmt="TSVRaw").decode()


def insert(client):
    return lambda table, data: client.raw_insert(
        table,
        insert_block=data,
        fmt="Native",
        settings={"min_insert_block_size_rows": 1, "min_insert_block_size_bytes": 0},
    )


def pause(events):
    @contextmanager
    def paused():
        events.append("stop")
        try:
            yield
        finally:
            events.append("start")

    return paused


def contents(client):
    result = [
        client.query(
            "SELECT ts, entity_id, capability, value_num FROM state_history "
            "ORDER BY entity_id, capability, ts"
        ).result_rows
    ]
    for table in TABLES[1:]:
        result.append(
            client.query(
                f"SELECT bucket, entity_id, capability, countMerge(cnt), avgMerge(avg_v), minMerge(min_v), "  # noqa: S608
                f"maxMerge(max_v), argMinMerge(first_v), argMaxMerge(last_v) FROM {table} "
                "GROUP BY bucket, entity_id, capability ORDER BY entity_id, capability, bucket"
            ).result_rows
        )
    return result


def energy_counts(client):
    return (
        [
            client.query(
                "SELECT count() FROM state_history WHERE capability IN ('energy','power')"
            ).first_row[0]
        ]
        + [
            client.query(
                f"SELECT countMerge(cnt) FROM {table} WHERE capability IN ('energy','power')"  # noqa: S608
            ).first_row[0]
            for table in TABLES[1:]
        ]
    )


def test_repeated_snapshot_replaces_all_three_tiers_and_preserves_other_capabilities(history):
    client, cutoff = history
    events = []
    args = snapshots(client, cutoff)
    replace_history(query(client), insert(client), *args, pause(events))
    first = contents(client)
    assert energy_counts(client) == [3, 4, 4]
    assert all(any(row[1] == "thermometer" for row in rows) for rows in first)
    assert all(not any(row[1] == "obsolete" for row in rows) for rows in first)
    replace_history(
        query(client), insert(client), *snapshots(client, cutoff, block_size=3), pause(events)
    )
    assert contents(client) == first
    assert events == ["stop", "start", "stop", "start"]
    assert client.query(
        "SELECT count() FROM system.tables WHERE database='dida' AND name LIKE 'demo_refresh_%'"
    ).first_row == (0,)


def test_partition_replacement_preserves_view_bindings_and_future_live_rollups(history):
    client, cutoff = history
    identity = client.query(
        "SELECT name, uuid FROM system.tables WHERE database='dida' "
        "AND name IN ('state_history','state_history_1h','state_history_1d') ORDER BY name"
    ).result_rows
    replace_history(query(client), insert(client), *snapshots(client, cutoff), pause([]))
    assert (
        client.query(
            "SELECT name, uuid FROM system.tables WHERE database='dida' "
            "AND name IN ('state_history','state_history_1h','state_history_1d') ORDER BY name"
        ).result_rows
        == identity
    )
    client.insert(
        "state_history",
        [[cutoff, "meter:one", "energy", "live", 50.0, None]],
        column_names=["ts", "entity_id", "capability", "adapter", "value_num", "value_str"],
    )
    assert energy_counts(client) == [4, 5, 5]


def test_an_empty_source_clears_energy_without_discarding_other_capabilities(history):
    client, _ = history
    replace_history(query(client), insert(client), b"", b"", pause([]))
    assert energy_counts(client) == [0, 0, 0]
    assert all(len(rows) == 1 and rows[0][1] == "thermometer" for rows in contents(client))


def test_failed_import_leaves_the_previous_history_and_writer_untouched(history):
    client, cutoff = history
    previous = contents(client)
    events = []

    def fail_raw(table, data):
        if table.endswith("_state_history"):
            raise RuntimeError("broken native import")
        insert(client)(table, data)

    with pytest.raises(RuntimeError, match="broken native"):
        replace_history(query(client), fail_raw, *snapshots(client, cutoff), pause(events))
    assert contents(client) == previous
    assert events == []
    assert client.query(
        "SELECT count() FROM system.tables WHERE database='dida' AND name LIKE 'demo_refresh_%'"
    ).first_row == (0,)


def test_a_cutover_error_resumes_the_writer_and_cleans_staging(history):
    client, cutoff = history
    events = []
    previous = contents(client)
    failed = False

    def fail_cutover(sql):
        nonlocal failed
        if "ALTER TABLE dida.state_history_1h REPLACE PARTITION" in sql and not failed:
            failed = True
            raise RuntimeError("cutover failed")
        return query(client)(sql)

    with pytest.raises(RuntimeError, match="cutover failed"):
        replace_history(fail_cutover, insert(client), *snapshots(client, cutoff), pause(events))
    assert events == ["stop", "start"]
    assert contents(client) == previous
    assert client.query(
        "SELECT count() FROM system.tables WHERE database='dida' AND name LIKE 'demo_refresh_%'"
    ).first_row == (0,)


def test_copy_history_exports_a_bounded_snapshot_and_is_stable_across_native_block_shapes(
    history, tmp_path
):
    client, cutoff = history
    exports = []
    events = []
    block_size = 1

    def export(sql):
        exports.append(sql)
        if sql.startswith("SELECT toUnixTimestamp"):
            return str(int(cutoff.timestamp())).encode()
        sql = sql.replace("dida.state_history_1h", "dida.demo_source_hour")
        sql = sql.replace("dida.state_history", "dida.demo_source_raw")
        return client.raw_query(sql, settings={"max_block_size": block_size})

    source = ast.parse((Path(__file__).parents[1] / "scripts/refresh-demo-data.py").read_text())
    function = next(
        node
        for node in source.body
        if isinstance(node, ast.FunctionDef) and node.name == "copy_history"
    )
    (tmp_path / "scripts").mkdir()
    (tmp_path / "scripts/refresh-demo-data.py").touch()
    namespace: dict[str, Any] = {
        "Path": Path,
        "fcntl": fcntl,
        "__file__": str(tmp_path / "scripts/refresh-demo-data.py"),
        "_prod_history": export,
        "_dev_history": query(client),
        "_insert_history": insert(client),
        "_pause_history_writer": pause(events),
        "replace_history": replace_history,
        "dev_psql": lambda sql: None,
    }
    exec(compile(ast.Module(body=[function], type_ignores=[]), "copy_history", "exec"), namespace)
    namespace["copy_history"]()
    first = contents(client)
    block_size = 3
    namespace["copy_history"]()
    assert contents(client) == first
    assert energy_counts(client) == [3, 4, 4]
    assert events == ["stop", "start", "stop", "start"]
    assert sum("INTERVAL 8 DAY" in sql for sql in exports) == 2
    assert sum("INTERVAL 3 DAY" in sql for sql in exports) == 2
    assert sum(f"< toDateTime({int(cutoff.timestamp())})" in sql for sql in exports) == 4


def test_failed_rollback_keeps_recovery_partitions_and_blocks_another_refresh(history):
    client, cutoff = history

    def fail_all_replacements(sql):
        if "REPLACE PARTITION" in sql:
            raise RuntimeError("storage unavailable")
        return query(client)(sql)

    try:
        with pytest.raises(HistoryRollbackError, match="recovery tables must be retained"):
            replace_history(
                fail_all_replacements, insert(client), *snapshots(client, cutoff), pause([])
            )
        assert client.query(
            "SELECT count() FROM system.tables WHERE database='dida' AND name LIKE 'demo_refresh_%_previous'"
        ).first_row == (3,)
        with pytest.raises(HistoryRollbackError, match="Unresolved"):
            replace_history(query(client), insert(client), *snapshots(client, cutoff), pause([]))
    finally:
        names = client.query(
            "SELECT name FROM system.tables WHERE database='dida' AND name LIKE 'demo_refresh_%'"
        ).result_rows
        for (name,) in names:
            client.command(f"DROP TABLE {name} SYNC")


def test_real_writer_pause_does_not_restart_an_engine_whose_history_rollback_failed():
    commands = []

    def command(args):
        commands.append(args)
        return "true" if args[1] == "inspect" else ""

    source = ast.parse((Path(__file__).parents[1] / "scripts/refresh-demo-data.py").read_text())
    function = next(
        node
        for node in source.body
        if isinstance(node, ast.FunctionDef) and node.name == "_pause_history_writer"
    )
    namespace: dict[str, Any] = {
        "contextlib": contextlib,
        "sh": command,
        "HistoryRollbackError": HistoryRollbackError,
    }
    exec(compile(ast.Module(body=[function], type_ignores=[]), "pause_writer", "exec"), namespace)
    with pytest.raises(HistoryRollbackError), namespace["_pause_history_writer"]():
        raise HistoryRollbackError("recovery required")
    assert [args[1] for args in commands] == ["inspect", "stop"]


def test_demo_drops_named_live_logs_alerts_and_commands_from_the_final_recording():
    source = ast.parse((Path(__file__).parents[1] / "scripts/refresh-demo-data.py").read_text())
    functions: list[ast.stmt] = [
        node
        for node in source.body
        if isinstance(node, ast.FunctionDef) and node.name in {"camel", "_drop_named_events"}
    ]
    namespace: dict[str, Any] = {
        "json": json,
        "re": re,
        "PEOPLE_CHILD": ["demochild"],
        "PEOPLE_ADULT": ["demoadult"],
    }
    exec(compile(ast.Module(body=functions, type_ignores=[]), "demo_events", "exec"), namespace)
    fixtures = {
        "/logs?hours=6&limit=500": {
            "logs": [
                {"message": "Demochild device unavailable"},
                {"message": "adapter failed", "exc": "THDemoadultRoom"},
                {"message": "adapter ready"},
            ],
            "next": 42,
        },
        "/system/alerts?history=1": {
            "active": [{"entity_id": "light_Demochild"}],
            "history": [{"title": "Connection restored"}],
        },
        "/logs/services": ["engine", "journal"],
        "/history/commands?hours=24&limit=500": {
            "commands": [{"args": '{"text":"Demochild"}'}, {"command": "stop"}],
        },
        "/account": {"name": "Demoadult"},
    }
    assert namespace["_drop_named_events"](fixtures) == 4
    assert fixtures["/history/commands?hours=24&limit=500"] == {"commands": [{"command": "stop"}]}
    assert fixtures["/logs?hours=6&limit=500"] == {
        "logs": [{"message": "adapter ready"}],
        "next": 42,
    }
    assert fixtures["/system/alerts?history=1"] == {
        "active": [],
        "history": [{"title": "Connection restored"}],
    }
    assert fixtures["/logs/services"] == ["engine", "journal"]
    assert fixtures["/account"] == {"name": "Demoadult"}
    assert namespace["_drop_named_events"](fixtures) == 0


def _scrub_module(tmp_path: Path, monkeypatch):
    """refresh-demo-data.py loaded over the public example mapping, with the privacy gate
    beside it, so the test runs the real passes without the gitignored real one."""
    repo = Path(__file__).parents[1]
    (tmp_path / "scripts").mkdir()
    (tmp_path / "demo").mkdir()
    for name in (
        "refresh-demo-data.py",
        "demo-privacy-gate.py",
        "demo_history.py",
        "demo_records.py",
        "history_partitions.py",
    ):
        shutil.copy(repo / "scripts" / name, tmp_path / "scripts" / name)
    shutil.copy(repo / "demo/anon.example.json", tmp_path / "demo/anon.json")
    monkeypatch.syspath_prepend(str(tmp_path / "scripts"))
    spec = need(
        importlib.util.spec_from_file_location(
            "refresh_demo_data", tmp_path / "scripts/refresh-demo-data.py"
        ),
        "the module spec",
    )
    module = importlib.util.module_from_spec(spec)
    need(spec.loader, "the loader").exec_module(module)
    return module


def test_demo_moves_zones_before_person_names_can_collide(tmp_path, monkeypatch):
    scrub = _scrub_module(tmp_path, monkeypatch)
    calls = []
    monkeypatch.setattr(sys, "argv", ["refresh-demo-data.py"])
    monkeypatch.setattr(scrub, "copy_tables", lambda work: calls.append("copy"))
    monkeypatch.setattr(scrub, "move_the_world", lambda: calls.append("move"))
    monkeypatch.setattr(scrub, "anonymise", lambda: calls.append("names"))
    for step in ("copy_settings", "rename_place_words", "scrub_identifiers", "copy_history"):
        monkeypatch.setattr(scrub, step, lambda: None)
    monkeypatch.setattr(scrub, "verify", lambda: 0)
    assert scrub.main() == 0
    assert calls == ["copy", "move", "names"]
    calls.clear()
    monkeypatch.setattr(sys, "argv", ["refresh-demo-data.py", "--anonymise-only"])
    assert scrub.main() == 0
    assert calls == ["names"]


async def test_demo_scrub_keeps_config_addresses_real_and_the_recording_clean(
    tmp_path, monkeypatch
):
    scrub = _scrub_module(tmp_path, monkeypatch)
    own, device, node = "192.168.1.210", "192.168.1.8", "192.168.1.50"
    camera, mac = "0c1f8a52-3b7e-4d21-9a40-5e6f7a8b9c0d", "a4:cf:12:34:56:78"
    stand_in = {own: "192.0.2.14", device: "192.0.2.77", node: "192.0.2.50"}
    scrub._A["ip_map"] = dict(stand_in)
    mapping = {
        **stand_in,
        node.replace(".", "_"): stand_in[node].replace(".", "_"),
        camera: scrub.fake_uuid(camera),
        mac: scrub.fake_mac(mac),
    }
    monkeypatch.setattr(scrub, "cascaded_columns", set)
    monkeypatch.setattr(
        scrub,
        "unique_text_columns",
        lambda: [
            ("app_settings", "key", []),
            ("adapter_config", "key", ["adapter"]),
            ("current_state", "entity_id", []),
        ],
    )
    monkeypatch.setattr(
        scrub,
        "text_columns",
        lambda: [
            ("app_settings", "key", False),
            ("app_settings", "value", False),
            ("adapter_config", "adapter", False),
            ("adapter_config", "key", False),
            ("adapter_config", "value", False),
            ("current_state", "entity_id", False),
            ("current_state", "value", True),
        ],
    )
    pool = await pg_pool()
    try:
        async with pool.acquire() as conn:
            await conn.execute(
                "CREATE TEMP TABLE app_settings (key text PRIMARY KEY, value text NOT NULL);"
                "CREATE TEMP TABLE adapter_config (adapter text, key text, value text NOT NULL, PRIMARY KEY (adapter, key));"
                "CREATE TEMP TABLE current_state (entity_id text PRIMARY KEY, value jsonb NOT NULL)"
            )
            await conn.executemany(
                "INSERT INTO app_settings VALUES ($1, $2)",
                [
                    ("lan_ip", own),
                    ("opus_url", f"http://{own}:8098"),
                    ("camera_order", json.dumps([f"baba:{camera}:lens"])),
                ],
            )
            await conn.executemany(
                "INSERT INTO adapter_config VALUES ($1, $2, $3)",
                [
                    ("harmony", "host", device),
                    ("esphome", "nodes", f"esphome:{node.replace('.', '_')}"),
                    ("shelly", "bridge_mac", mac),
                ],
            )
            await conn.execute(
                "INSERT INTO current_state VALUES ($1, $2)",
                f"esphome:{node.replace('.', '_')}",
                json.dumps({"ip": node, "mac": mac}),
            )
            await conn.execute("\n".join(scrub._rewrite_statements(mapping)))
            settings = dict(await conn.fetch("SELECT key, value FROM app_settings"))
            config = {
                f"{a}/{k}": v
                for a, k, v in await conn.fetch("SELECT adapter, key, value FROM adapter_config")
            }
            state = dict(await conn.fetch("SELECT entity_id, value::text FROM current_state"))
    finally:
        await pool.close()

    # the install's own addresses and its devices' addresses stay where the install uses them
    assert settings["lan_ip"] == own and settings["opus_url"] == f"http://{own}:8098"
    assert (
        config["harmony/host"] == device
        and config["esphome/nodes"] == f"esphome:{node.replace('.', '_')}"
    )
    # identifiers neither the fixture scrub nor the gate rewrites are still scrubbed in them
    assert (
        camera not in settings["camera_order"]
        and scrub.fake_uuid(camera) in settings["camera_order"]
    )
    assert config["shelly/bridge_mac"] == scrub.fake_mac(mac) != mac
    # every other table is scrubbed as before
    assert list(state) == [f"esphome:{stand_in[node].replace('.', '_')}"]
    assert node not in next(iter(state.values())) and mac not in next(iter(state.values()))

    recording = tmp_path / "fixtures.json"
    adapters: dict[str, list[dict[str, Any]]] = {}
    for name, value in config.items():
        adapter, key = name.split("/", 1)
        adapters.setdefault(adapter, []).append({"key": key, "type": "text", "value": value})
    listing = [{"adapter": a, "fields": f} for a, f in adapters.items()]
    recording.write_text(json.dumps({"/settings": settings, "/adapters": listing, "/state": state}))
    gate = [sys.executable, str(tmp_path / "scripts/demo-privacy-gate.py"), str(recording)]
    raw = subprocess.run(gate, capture_output=True, text=True)
    assert raw.returncode == 1 and "Traceback" not in raw.stderr, (
        "the gate must refuse the raw recording"
    )
    scrub.scrub_fixtures(recording)
    published = recording.read_text()
    assert subprocess.run(gate, capture_output=True, text=True).returncode == 0
    assert not {own, device, node, node.replace(".", "_")} & set(
        re.findall(r"[0-9]+[._][0-9]+[._][0-9]+[._][0-9]+", published)
    )
    assert stand_in[own] in published and stand_in[device] in published


async def test_demo_leaves_no_contact_in_what_a_speaker_said_last(tmp_path, monkeypatch):
    """The house says a birthday aloud and the speaker keeps the sentence as its state:
    a name from the address book, which no list of the demo's knows."""
    scrub = _scrub_module(tmp_path, monkeypatch)
    sentence = "Birthday! Jane Doe turns 34 today."
    passes: list[str] = []
    monkeypatch.setattr(scrub, "text_columns", lambda: [("current_state", "value", True)])
    monkeypatch.setattr(scrub, "dev_psql", lambda sql: passes.append(sql) or "")
    scrub.anonymise()
    pool = await pg_pool()
    try:
        async with pool.acquire() as conn:
            await conn.execute(
                "CREATE TEMP TABLE app_settings (key text PRIMARY KEY, value text NOT NULL);"
                "CREATE TEMP TABLE adapter_config (adapter text, key text, value text NOT NULL, PRIMARY KEY (adapter, key));"
                "CREATE TEMP TABLE entities (entity_id text PRIMARY KEY, device_key text);"
                "CREATE TEMP TABLE devices (device_key text PRIMARY KEY);"
                "CREATE TEMP TABLE current_state (entity_id text, capability text, value jsonb NOT NULL, "
                "PRIMARY KEY (entity_id, capability))"
            )
            await conn.executemany(
                "INSERT INTO current_state VALUES ($1, $2, $3)",
                [
                    ("announce:kitchen", "announce", json.dumps(sentence)),
                    ("announce:hall", "announce", json.dumps("")),
                    ("contacts:book", "birthdays", json.dumps("0=Jane Doe:34;1=John Roe:12")),
                    ("cast:kitchen", "media_title", json.dumps(sentence)),
                ],
            )
            for sql in passes:
                await conn.execute(sql)
            state = {
                (e, c): json.loads(v)
                for e, c, v in await conn.fetch(
                    "SELECT entity_id, capability, value::text FROM current_state"
                )
            }
    finally:
        await pool.close()

    assert state[("announce:kitchen", "announce")] == "" == state[("announce:hall", "announce")]
    assert state[("contacts:book", "birthdays")] == "0=Guest:34;1=Guest:12"
    # only a speaker's own text is a rule's sentence; the same words anywhere else stay
    assert state[("cast:kitchen", "media_title")] == sentence


def test_demo_scrub_stands_in_a_place_named_by_a_live_alert(tmp_path, monkeypatch):
    """A peer installation is named after where it stands, and an alert about it is
    written after the database pass: it reached the recording under its real name and
    the gate refused the whole publish."""
    scrub = _scrub_module(tmp_path, monkeypatch)
    place, stand_in = next(iter(scrub._A["place_words"].items()))
    name, shown = place.capitalize(), stand_in.capitalize()
    message = f"{name} still runs 1.0.141 while this house has run 1.0.142 for 3 h"
    alert = {
        "key": "installation_behind",
        "scope": name,
        "message": message,
        "params": json.dumps({"name": name}),
    }
    recording = tmp_path / "fixtures.json"
    recording.write_text(
        json.dumps(
            {
                "/system/alerts": {"active": [alert], "history": [alert]},
                "/history/commands?hours=24&limit=500": [
                    {"args": {"text": message}, "by": {name: "alert"}}
                ],
                "/logs?hours=6&limit=500": {
                    "logs": [{"message": f"alert fired\n{place}: one release behind"}]
                },
            }
        )
    )
    gate = [sys.executable, str(tmp_path / "scripts/demo-privacy-gate.py"), str(recording)]
    raw = subprocess.run(gate, capture_output=True, text=True)
    assert raw.returncode == 1 and place in raw.stderr, "the gate must refuse the raw recording"
    scrub.scrub_fixtures(recording)
    assert subprocess.run(gate, capture_output=True, text=True).returncode == 0
    published = json.loads(recording.read_text())
    assert set(published) == {
        "/system/alerts",
        "/history/commands?hours=24&limit=500",
        "/logs?hours=6&limit=500",
    }
    fired = published["/system/alerts"]["active"][0]
    assert fired["scope"] == shown and fired["message"].startswith(f"{shown} still runs 1.0.141")
    assert json.loads(fired["params"]) == {"name": shown}
    assert published["/history/commands?hours=24&limit=500"] == [
        {"args": {"text": message.replace(name, shown)}, "by": {shown: "alert"}}
    ]
    assert published["/logs?hours=6&limit=500"]["logs"] == [
        {"message": f"alert fired\n{stand_in}: one release behind"}
    ]
    # a longer word that only contains the place is another word
    forms = [(re.compile(pattern), new) for pattern, new in scrub._place_word_forms()]
    assert (
        scrub._stand_in_place_words(f"{place}s and {name}n", forms, [0]) == f"{place}s and {name}n"
    )
