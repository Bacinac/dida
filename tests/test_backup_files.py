"""The backup store: the two places a filename becomes a path, and the clock.

`/system/backup/file/{name}` reads and deletes files by a name taken straight
from the URL. Admin-only, but "admin" here includes an admin session riding a
crafted link — and `os.path.join("/backups", "../../etc/shadow")` is just
`/etc/shadow`, so the name pattern is the whole of the defence. It is tested here
against the names the writer actually produces, so tightening one without the
other shows up as a failure rather than as backups that can no longer be
downloaded.

The scheduler half is about a quieter failure. `_due_slot` runs before anything
is written, on every tick, for both kinds — so one malformed field in the stored
schedule doesn't degrade backups, it stops them, and the only trace is a log line
in a service nobody reads until they need the backup that isn't there. And the
slot is the house's wall clock: the time field in Settings → Backup is read as
local time, so a slot computed in UTC fires an hour late in winter, two in
summer, and moves a weekly job near midnight onto the neighbouring day.
"""

from __future__ import annotations

import os
from datetime import UTC, datetime
from zoneinfo import ZoneInfo

import pytest
from dida_api import backup as mod
from dida_core.need import need

GOOD = "dida-config-20260808-0300.dump"
GOOD_HISTORY = "dida-history-20260808-0300.tar.gz"
ZAGREB = ZoneInfo("Europe/Zagreb")


# --- the name is the whole defence --------------------------------------------


@pytest.mark.parametrize(
    "name",
    [
        "../../../etc/passwd",
        "../.env",
        "/etc/shadow",
        "dida-config-20260808-0300.dump/../../../etc/shadow",
        "dida-config-20260808-0300.dump\n",
        "dida-config-20260808-0300.dump.bak",
        "dida-secrets-20260808-0300.dump",
        "dida-config-2026-08-08-0300.dump",
        "",
        ".",
    ],
)
def test_a_name_that_is_not_exactly_a_backup_is_refused(name):
    assert not mod._NAME_RE.match(name), f"{name!r} would be joined onto the backup dir"


@pytest.mark.parametrize("name", [GOOD, GOOD_HISTORY])
def test_the_names_the_writer_produces_are_accepted(name):
    """A guard nobody can get past is the same as no download feature."""
    assert mod._NAME_RE.match(name)


async def test_what_is_written_is_what_can_be_fetched(monkeypatch, tmp_path):
    """Round-trip: the writer and the reader must agree on the name shape, or the
    backups exist and cannot be downloaded."""
    monkeypatch.setattr(mod, "_BACKUP_DIR", str(tmp_path))

    async def _write(path):
        with open(path, "wb") as f:
            f.write(b"x")

    monkeypatch.setattr(mod, "_pg_dump_to", _write)
    monkeypatch.setattr(mod, "_ch_tar_to", _write)
    for kind in mod._KINDS:
        name = await mod._run_kind(kind, keep=10, now=datetime.now(ZAGREB))
        assert mod._NAME_RE.match(name), f"{kind}: wrote {name!r}, which the reader refuses"


# --- pruning ------------------------------------------------------------------


@pytest.fixture
def store(monkeypatch, tmp_path):
    monkeypatch.setattr(mod, "_BACKUP_DIR", str(tmp_path))
    return tmp_path


def _fill(store, kind, stamps):
    for s in stamps:
        (store / f"dida-{kind}-{s}{mod._SUFFIX[kind]}").write_bytes(b"x")


def test_pruning_keeps_the_newest_and_removes_the_rest(store):
    _fill(store, "config", ["20260801-0300", "20260802-0300", "20260803-0300"])
    mod._prune_kind("config", keep=2)
    assert sorted(p.name for p in store.iterdir()) == [
        "dida-config-20260802-0300.dump",
        "dida-config-20260803-0300.dump",
    ]


def test_pruning_one_kind_leaves_the_other_alone(store):
    """History runs weekly and keeps 3; config runs daily and keeps 14. A prune
    that counted across both would delete config dumps to satisfy the history cap."""
    _fill(store, "config", ["20260801-0300", "20260802-0300", "20260803-0300"])
    _fill(store, "history", ["20260801-0300", "20260802-0300"])
    mod._prune_kind("history", keep=1)
    assert len([p for p in store.iterdir() if p.name.startswith("dida-config-")]) == 3


@pytest.mark.parametrize("keep", [0, -1, -3])
def test_a_non_positive_keep_deletes_nothing(store, keep):
    """`keep` reaches here from a stored setting via `int(job.get("keep", 7) or 7)`.
    Zero is harmless by accident — `files[:-0]` is `files[:0]`, an empty slice — but
    a NEGATIVE value inverts the slice: `files[:-(-1)]` is `files[:1]`, which deletes
    the OLDEST backup on every run and leaves the retention count looking correct.
    The explicit guard is what makes both cases a no-op rather than one of them a
    slow rotation of the archive."""
    _fill(store, "config", ["20260801-0300", "20260802-0300"])
    mod._prune_kind("config", keep=keep)
    assert len(list(store.iterdir())) == 2


def test_pruning_never_touches_a_file_it_did_not_write(store):
    """`_BACKUP_DIR` is a mount an operator can repoint (`DIDA_BACKUP_HOST`) — and
    on this installation it points at an NFS share."""
    _fill(store, "config", ["20260801-0300", "20260802-0300"])
    (store / "notes.txt").write_bytes(b"x")
    (store / "dida-config-manual.dump").write_bytes(b"x")
    mod._prune_kind("config", keep=1)
    assert (store / "notes.txt").exists()
    assert (store / "dida-config-manual.dump").exists()


def test_pruning_an_absent_directory_is_not_an_error(monkeypatch, tmp_path):
    """The mount can be missing on a fresh host; the scheduler tick must survive."""
    monkeypatch.setattr(mod, "_BACKUP_DIR", str(tmp_path / "gone"))
    mod._prune_kind("config", keep=1)


def test_only_well_formed_backups_are_listed(store):
    _fill(store, "config", ["20260801-0300"])
    (store / "notes.txt").write_bytes(b"x")
    (store / "dida-config-nonsense.dump").write_bytes(b"x")
    assert [f["name"] for f in mod._list_files()] == ["dida-config-20260801-0300.dump"]


def test_the_listing_is_newest_first(store):
    _fill(store, "config", ["20260801-0300", "20260803-0300", "20260802-0300"])
    names = [f["name"] for f in mod._list_files()]
    assert names == sorted(names, reverse=True)


# --- the clock ----------------------------------------------------------------


def _at(y, m, d, hh, mm):
    return datetime(y, m, d, hh, mm, tzinfo=UTC)


def test_a_daily_slot_before_the_hour_points_at_yesterday():
    """Otherwise every tick before 03:00 sees a future slot, `last_run` is always
    older, and the backup runs on every tick all night."""
    slot = mod._due_slot({"freq": "daily", "time": "03:00"}, _at(2026, 8, 8, 2, 0))
    assert slot == _at(2026, 8, 7, 3, 0)


def test_a_daily_slot_after_the_hour_points_at_today():
    slot = mod._due_slot({"freq": "daily", "time": "03:00"}, _at(2026, 8, 8, 4, 0))
    assert slot == _at(2026, 8, 8, 3, 0)


def test_a_weekly_slot_is_the_most_recent_matching_day_never_a_future_one():
    # 2026-08-08 is a Saturday (weekday 5).
    now = _at(2026, 8, 8, 4, 0)
    assert mod._due_slot({"freq": "weekly", "weekday": 5, "time": "03:00"}, now) == _at(
        2026, 8, 8, 3, 0
    )
    assert mod._due_slot({"freq": "weekly", "weekday": 0, "time": "03:00"}, now) == _at(
        2026, 8, 3, 3, 0
    )
    assert mod._due_slot({"freq": "weekly", "weekday": 6, "time": "03:00"}, now) == _at(
        2026, 8, 2, 3, 0
    )


def test_a_weekly_slot_later_today_falls_back_a_full_week():
    """Same weekday, but the hour hasn't come round yet."""
    now = _at(2026, 8, 8, 1, 0)
    assert mod._due_slot({"freq": "weekly", "weekday": 5, "time": "03:00"}, now) == _at(
        2026, 8, 1, 3, 0
    )


@pytest.mark.parametrize(
    "job",
    [
        {"time": "not-a-time"},
        {"time": None},
        {"time": "25:00"},
        {"time": "03:99"},
        {"time": "-1:00"},
        {"freq": "weekly", "weekday": "friday"},
        {"freq": "weekly", "weekday": None},
    ],
)
def test_a_malformed_schedule_falls_back_instead_of_stopping_every_backup(job):
    """This runs before anything is written, for BOTH kinds, on every tick. An
    exception here doesn't degrade backups — it ends them, and the only evidence is
    a log line in a service nobody reads until the backup is needed."""
    slot = mod._due_slot(job, _at(2026, 8, 8, 4, 0))
    assert isinstance(slot, datetime)
    assert slot <= _at(2026, 8, 8, 4, 0)


def test_the_fallback_is_the_documented_default_hour():
    assert mod._due_slot({"time": "garbage"}, _at(2026, 8, 8, 4, 0)) == _at(2026, 8, 8, 3, 0)


def test_a_slot_in_the_house_zone_is_that_zone_s_wall_clock():
    """03:00 in Zagreb in December is 02:00 UTC, and in August 01:00 UTC."""
    winter = mod._due_slot(
        {"freq": "daily", "time": "03:00"}, datetime(2026, 12, 22, 3, 5, tzinfo=ZAGREB)
    )
    summer = mod._due_slot(
        {"freq": "daily", "time": "03:00"}, datetime(2026, 8, 8, 3, 5, tzinfo=ZAGREB)
    )
    assert winter.timestamp() == datetime(2026, 12, 22, 2, 0, tzinfo=UTC).timestamp()
    assert summer.timestamp() == datetime(2026, 8, 8, 1, 0, tzinfo=UTC).timestamp()


def test_a_weekly_slot_near_midnight_stays_on_the_house_s_day():
    """Monday 00:30 in Zagreb is Sunday 23:30 UTC; in UTC the slot would be Sunday's."""
    now = datetime(2026, 12, 21, 0, 45, tzinfo=ZAGREB)  # Monday
    slot = mod._due_slot({"freq": "weekly", "weekday": 0, "time": "00:30"}, now)
    assert slot.weekday() == 0
    assert slot.timestamp() == datetime(2026, 12, 20, 23, 30, tzinfo=UTC).timestamp()


def test_the_hour_the_clocks_repeat_fires_its_slot_once():
    """On 2026-10-25 Zagreb runs 02:00–03:00 twice. A 02:30 job that ran in the
    first pass must not be due again in the second."""
    job = {"freq": "daily", "time": "02:30"}
    first = datetime(2026, 10, 25, 2, 40, tzinfo=ZAGREB)
    second = datetime(2026, 10, 25, 2, 40, fold=1, tzinfo=ZAGREB)
    assert second.timestamp() - first.timestamp() == 3600
    ran_at = first.astimezone(UTC)
    assert ran_at >= mod._due_slot(job, second), "the second pass of 02:30 is due again"


class _App:
    class state:
        pool = object()


class _Request:
    app = _App


async def test_the_scheduler_runs_on_the_house_clock(monkeypatch, store):
    """Production's 03:00 job ran at 04:06 local on 2026-12-22. Here the last run is
    04:10 local the day before, and the house clock reads 03:05: the local slot
    (03:00 today) is due, the UTC one (03:00 UTC yesterday) is not, and the file
    carries the local time."""
    sched = {
        "config": {
            "enabled": True,
            "freq": "daily",
            "time": "03:00",
            "weekday": 0,
            "keep": 14,
            "last_run": "2026-12-21T03:10:00+00:00",
        },
        "history": {"enabled": False},
    }
    saved: list[str] = []

    async def _load(_pool):
        return sched

    async def _save(_pool, _key, value):
        saved.append(value)

    async def _now(_pool):
        return datetime(2026, 12, 22, 3, 5, tzinfo=ZAGREB)

    async def _write(path):
        with open(path, "wb") as f:
            f.write(b"x")

    monkeypatch.setattr(mod, "_load_schedule", _load)
    monkeypatch.setattr(mod, "set_app_setting", _save)
    monkeypatch.setattr(mod, "_house_now", _now)
    monkeypatch.setattr(mod, "_pg_dump_to", _write)
    await mod._maybe_run(_App())
    assert [p.name for p in store.iterdir()] == ["dida-config-20261222-0305.dump"]
    assert len(saved) == 1 and sched["config"]["last_run"] == "2026-12-22T03:05:00+01:00"


@pytest.mark.parametrize(
    ("endpoint", "dump", "name"),
    [
        ("download_backup", "_pg_dump_to", "dida-backup-20261222-0305.dump"),
        ("download_history_backup", "_ch_tar_to", "dida-history-20261222-0305.tar.gz"),
    ],
)
async def test_a_downloaded_backup_is_named_by_the_house_clock(monkeypatch, endpoint, dump, name):
    async def _now(_pool):
        return datetime(2026, 12, 22, 3, 5, tzinfo=ZAGREB)

    async def _write(path):
        with open(path, "wb") as f:
            f.write(b"x")

    monkeypatch.setattr(mod, "_house_now", _now)
    monkeypatch.setattr(mod, dump, _write)
    response = await getattr(mod, endpoint)(_Request(), None)
    assert response.headers["content-disposition"] == f'attachment; filename="{name}"'
    await response.background()


async def test_house_now_reads_the_house_zone(monkeypatch):
    async def _tz(_pool):
        return ZoneInfo("America/Lima")

    monkeypatch.setattr(mod, "house_timezone", _tz)
    now = await mod._house_now(object())
    assert now.tzinfo == ZoneInfo("America/Lima")
    assert need(now.utcoffset(), "the UTC offset").total_seconds() == -5 * 3600


# --- the mount ----------------------------------------------------------------


def test_the_backup_directory_is_not_inside_the_state_volume():
    """`/backups` is repointed at off-box NFS on this installation precisely so a
    lost host does not take the backups with it. Nested under /state it would."""
    assert not mod._BACKUP_DIR.startswith("/state")
    assert os.path.isabs(mod._BACKUP_DIR)
