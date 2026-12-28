"""The emergency install takes the house over only when the house is really gone.

Two DIDAs driving one house is the failure this guards against: both z2m talking to
the one coordinator breaks the Zigbee network, and both rule engines fire on every
event. So the takeover is a conjunction, and each of its parts is checked here by
flipping it alone: the coordinator's socket is free, the house answers on none of
its addresses, this host still reaches its witnesses, and no maintenance hold.
"""

from __future__ import annotations

import pathlib
import re
import subprocess
import time

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[1]
WATCH = ROOT / "deploy" / "emergency" / "watch.sh"
PROD = ROOT / "deploy" / "prod.sh"
UPGRADE = ROOT / "deploy" / "upgrade.sh"
COMPOSE = ROOT / "docker-compose.yml"


def _function(source: str, name: str) -> str:
    match = re.search(rf"(?m)^{name}\(\) \{{.*\}}$", source) or re.search(
        rf"(?ms)^{name}\(\) \{{.*?^\}}\n", source
    )
    assert match is not None, name
    return match.group(0)


HEALTHY = {"socket": 0, "house": False, "witness": True, "coordinator": True, "held": False}


def _house_gone(tmp_path, **world) -> bool:
    w = {**HEALTHY, **world}
    state_host = tmp_path / "state"
    (state_host / "zigbee2mqtt").mkdir(parents=True)
    (state_host / "zigbee2mqtt" / "configuration.yaml").write_text(
        "serial:\n  port: tcp://192.168.20.19:6638\n  adapter: zstack\n"
    )
    hold = tmp_path / "hold"
    hold.mkdir()
    if w["held"]:
        (hold / "maintenance-until").write_text(str(int(time.time()) + 600))
    bin_ = tmp_path / "bin"
    bin_.mkdir()
    (bin_ / "curl").write_text(f"""#!/bin/sh
for a; do url=$a; done
case "$url" in
  */api/healthz) [ {int(w["house"])} = 1 ] ;;
  http://192.168.20.19/ha_sensors) [ {int(w["coordinator"])} = 1 ] && echo '{{"Sensors":{{"esp32_temp":"60","socket_uptime":{w["socket"]},"ram_usage":124}}}}' ;;
  http://192.168.20.19/ha_info) [ {int(w["coordinator"])} = 1 ] ;;
  *) exit 7 ;;
esac
""")
    (bin_ / "timeout").write_text(f"#!/bin/sh\n[ {int(w['witness'])} = 1 ]\n")
    for f in bin_.iterdir():
        f.chmod(0o755)
    source = WATCH.read_text()
    body = "\n".join(
        _function(source, n)
        for n in (
            "coordinator",
            "socket_free",
            "house_answers",
            "witnesses_answer",
            "held",
            "house_gone",
        )
    )
    script = f"""set -uo pipefail
PATH="{bin_}:$PATH"
STATE="{hold}"
STATE_HOST="{state_host}"
HOUSE="192.168.1.100:5273 192.168.20.11:5273"
WITNESSES="192.168.1.1:53 192.168.20.1:53"
{body}
house_gone
"""
    run = subprocess.run(["bash", "-c", script], capture_output=True, text=True, timeout=20)
    return run.returncode == 0


def test_the_house_gone_with_every_condition_is_taken_over(tmp_path):
    assert _house_gone(tmp_path)


@pytest.mark.parametrize(
    "flip",
    [
        {"socket": 4970},  # the house's z2m is on the coordinator
        {"house": True},  # the house answers on an address
        {"witness": False},  # this host is the one cut off
        {"coordinator": False},  # the coordinator does not answer at all
        {"held": True},  # the house is being deployed or restarted
    ],
)
def test_any_one_condition_missing_keeps_the_emergency_install_still(tmp_path, flip):
    assert not _house_gone(tmp_path, **flip)


def test_an_expired_hold_no_longer_holds(tmp_path):
    (tmp_path / "x").mkdir()
    script = (
        _function(WATCH.read_text(), "held") + f'\nSTATE="{tmp_path / "x"}"\n'
        f'echo {int(time.time()) - 5} > "$STATE/maintenance-until"\nheld'
    )
    assert subprocess.run(["bash", "-c", script]).returncode != 0


def test_one_bad_reading_decides_nothing():
    loop = WATCH.read_text().split('answered_since=""\nwhile true; do', 1)[1]
    assert re.search(r"for _ in 1 2 3; do\s+house_gone \|\| \{ gone=0; break; \}", loop)


def test_a_house_whose_deploy_failed_does_not_pass_its_release_on_to_the_emergency_install(
    tmp_path,
):
    source = PROD.read_text()
    tail = source[
        source.index('house="$(inventory_rows') : source.index(
            "if (( ${#background[@]} && ! DRY_RUN ))"
        )
    ]
    helpers = "\n".join(
        _function(source, n) for n in ("inventory_rows", "emergency_rows", "is_emergency")
    )
    inv = tmp_path / "hosts.conf"
    inv.write_text("home root@h /p apk\ncabin b /p -\nspare root@s /p emergency\n")
    script = f"""set -euo pipefail
INVENTORY="{inv}"
DRY_RUN=0
foreground=(home); background=(cabin spare)
emergency_hold() {{ echo "HOLD $1" >&2; }}
deploy_one() {{ return $HOUSE_FAILS; }}
{helpers}
{tail}
echo "BACKGROUND ${{background[*]}}"
"""
    failed = subprocess.run(
        ["bash", "-c", script],
        capture_output=True,
        text=True,
        env={"HOUSE_FAILS": "1", "PATH": "/usr/bin:/bin"},
    )
    assert "BACKGROUND cabin" in failed.stdout and "spare" not in failed.stdout, failed.stderr
    fine = subprocess.run(
        ["bash", "-c", script],
        capture_output=True,
        text=True,
        env={"HOUSE_FAILS": "0", "PATH": "/usr/bin:/bin"},
    )
    assert "BACKGROUND cabin spare" in fine.stdout, fine.stderr
    # Held before the house is touched, released after it, failed or not.
    for run in (failed, fine):
        holds = [ln for ln in run.stderr.splitlines() if ln.startswith("HOLD")]
        assert len(holds) == 2 and holds[0] != "HOLD clear" and holds[1] == "HOLD clear", run.stderr


def test_a_standing_by_install_only_builds():
    source = UPGRADE.read_text()
    assert re.search(
        r'\[ "\$\(env_read DIDA_EMERGENCY\)" = 1 \] && \[ ! -e /run/dida-emergency/active \] '
        r"&& STANDING_BY=1",
        source,
    ), "standing by is an emergency install that holds nothing"

    def code(start, end):
        part = source[source.index(start) : source.index(end, source.index(start))]
        return "\n".join(ln for ln in part.splitlines() if not ln.lstrip().startswith("#"))

    build = code("# ── 7a.", "# ── 7. start and wait")
    assert 'if [ -n "$STANDING_BY" ]' in build and "exit 0" in build
    assert "./deploy/emergency/pull.sh || exit 1" in build, (
        "a takeover does not wait on the registry"
    )
    pull = (ROOT / "deploy" / "emergency" / "pull.sh").read_text()
    assert "docker compose config --images | grep -v '^dida/'" in pull, (
        "our own images are never asked of a registry"
    )
    assert (
        "docker compose up -d postgres" in build and re.search(r"up -d(?! postgres)", build) is None
    )

    # Nothing runs there, so there is no snapshot to demand and a failed release
    # must not start what never ran.
    snap = code("ROLLBACK_MAP=$(mktemp)", "git reset --hard origin/main")
    assert re.search(
        r'if \[ -n "\$STANDING_BY" \]; then\n\s*echo [^\n]*\nelse\n[^\n]*\n\s*snapshot_images', snap
    )
    fn = source[source.index("roll_back() {") :]
    back = fn[
        fn.index('if [ -n "${STANDING_BY:-}" ]') : fn.index(
            'echo "== rolling back to the previous images =="'
        )
    ]
    assert "exit 1" in back
    assert re.search(r"up -d(?! postgres)", back) is None


def test_nothing_comes_back_by_itself_on_an_emergency_install():
    """Docker restarts containers at boot by their policy; on a standing-by install
    that would start its rules and its z2m beside the house's. Every policy goes
    through DIDA_RESTART, which that install sets to "no"."""
    policies = re.findall(r"(?m)^\s+restart:\s*(.+)$", COMPOSE.read_text())
    assert policies
    loose = [p for p in policies if "${DIDA_RESTART:-" not in p and p.strip() != '"no"']
    assert loose == []


def _serve(tmp_path, command: str) -> subprocess.CompletedProcess[str]:
    """deploy/emergency/serve.sh in a stand-in checkout whose .env points the backups
    at tmp_path/backups."""
    home = tmp_path / "house"
    (home / "deploy" / "emergency").mkdir(parents=True)
    script = home / "deploy" / "emergency" / "serve.sh"
    script.write_text((ROOT / "deploy" / "emergency" / "serve.sh").read_text())
    (tmp_path / "backups").mkdir()
    (home / ".env").write_text(f'DIDA_BACKUP_HOST="{tmp_path / "backups"}"\n')
    return subprocess.run(
        ["sh", str(script)],
        env={"SSH_ORIGINAL_COMMAND": command, "PATH": "/usr/bin:/bin"},
        capture_output=True,
        text=True,
    )


def test_a_restored_copy_is_marked_where_the_house_api_reads_it(tmp_path):
    """The house's emergency_copy_stale alert reads /backups/emergency-copied; the
    emergency install's key may set that mark and nothing else beside the copy."""
    assert _serve(tmp_path, "copied 142 1.0.142").returncode == 0
    marker = tmp_path / "backups" / "emergency-copied"
    assert marker.exists() and time.time() - marker.stat().st_mtime < 60
    assert marker.read_text() == "142 1.0.142\n", "installation_behind reads the release it names"
    alerts = (ROOT / "services" / "api" / "src" / "dida_api" / "alerts.py").read_text()
    assert 'os.path.join(_BACKUP_DIR, "emergency-copied")' in alerts, "the api reads the same mark"


def test_the_emergency_key_can_do_nothing_else(tmp_path):
    done = _serve(tmp_path, "sh -c id")
    assert done.returncode == 2 and "refused" in done.stderr


@pytest.mark.parametrize(
    "command", ["copied", "copied 142", "copied 142 1.0.142; id", "copied x 1.0.142"]
)
def test_a_copy_mark_names_a_release_and_nothing_else(tmp_path, command):
    done = _serve(tmp_path, command)
    assert done.returncode == 2 and "refused" in done.stderr
    assert not (tmp_path / "backups" / "emergency-copied").exists()


def test_the_copy_reports_the_release_it_would_take_the_house_over_with():
    sync = (ROOT / "deploy" / "emergency" / "sync.sh").read_text()
    assert 'dida-house "copied $release"' in sync and 'release="$count $version"' in sync


# --- holding the house: the stack is kept whole and its verdict written -----


def _holding(tmp_path, compose_states: list[str], up_fails: int = 0, rounds: int = 1):
    """keep_whole() of watch.sh against a stand-in `docker`. `compose_states` is what
    `compose ps` shows before the first `up` and after each one (the last repeats);
    the first `up_fails` calls of `up` fail."""
    bin_ = tmp_path / "bin"
    bin_.mkdir()
    states = tmp_path / "states"
    states.mkdir()
    for i, rows in enumerate(compose_states):
        (states / str(i)).write_text(rows)
    (tmp_path / "ups").write_text("0")
    (bin_ / "docker").write_text(f"""#!/bin/bash
ups=$(cat {tmp_path}/ups)
case "$*" in
  "compose config --services") printf 'keys\napi\nengine\nadapter-notify\n' ;;
  "compose ps -a --format"*)
    f={states}/$ups; [ -e "$f" ] || f=$(ls {states} | sort -n | tail -1 | sed 's|^|{states}/|')
    cat "$f" ;;
  "compose up -d --remove-orphans")
    echo $((ups + 1)) > {tmp_path}/ups
    [ "$ups" -ge {up_fails} ] ;;
  *) exit 99 ;;
esac
""")
    (bin_ / "docker").chmod(0o755)
    (bin_ / "flock").write_text("#!/bin/sh\n")
    (bin_ / "flock").chmod(0o755)
    source = WATCH.read_text()
    body = "\n".join(
        _function(source, n) for n in ("say", "stack_down", "write_verdict", "keep_whole")
    )
    script = f"""set -uo pipefail
PATH="{bin_}:$PATH"
RUN="{tmp_path}"
VERDICT="{tmp_path}/emergency-takeover.json"
RETRY_AFTER=0
last_up=0
{body}
for _ in $(seq {rounds}); do keep_whole; done
"""
    run = subprocess.run(["bash", "-c", script], capture_output=True, text=True, timeout=20)
    assert run.returncode == 0, run.stderr
    import json

    return (
        json.loads((tmp_path / "emergency-takeover.json").read_text()),
        int((tmp_path / "ups").read_text()),
        run.stdout,
    )


WHOLE = (
    "keys|exited|0|\napi|running|0|healthy\nengine|running|0|healthy\nadapter-notify|running|0|\n"
)


def test_a_whole_stack_is_left_alone(tmp_path):
    verdict, ups, _ = _holding(tmp_path, [WHOLE], rounds=3)
    assert verdict["whole"] is True and verdict["down"] == [] and ups == 0


def test_a_failed_takeover_is_tried_again_until_the_stack_is_whole(tmp_path):
    """22 Dec: one `compose up` that failed left the house without a DIDA and nobody
    told. Now each round starts again what does not run, until all of it does."""
    half = "keys|exited|0|\napi|running|0|healthy\n"
    verdict, ups, out = _holding(tmp_path, [half, half, half, WHOLE], up_fails=2, rounds=4)
    assert ups == 3, "tried again after each failure, and no more once whole"
    assert verdict == {"whole": True, "down": [], "at": verdict["at"]}
    assert (
        "down while holding the house: engine adapter-notify" in out
        and "the whole stack runs" in out
    )


@pytest.mark.parametrize(
    "rows,down",
    [
        (
            "keys|exited|0|\napi|running|0|healthy\nengine|exited|1|\nadapter-notify|running|0|\n",
            ["engine"],
        ),
        (
            "keys|exited|0|\napi|running|0|healthy\nengine|running|0|unhealthy\nadapter-notify|running|0|\n",
            ["engine"],
        ),
        (
            "keys|exited|0|\napi|running|0|healthy\nengine|created|0|\nadapter-notify|running|0|\n",
            ["engine"],
        ),
        ("keys|exited|0|\napi|running|0|healthy\nengine|running|0|starting\n", ["adapter-notify"]),
        (
            "keys|exited|1|\napi|running|0|healthy\nengine|running|0|\nadapter-notify|running|0|\n",
            ["keys"],
        ),
    ],
)
def test_what_does_not_run_is_named_down(tmp_path, rows, down):
    verdict, _, _ = _holding(tmp_path, [rows], up_fails=99)
    assert verdict["whole"] is False and verdict["down"] == down


def test_the_hold_keeps_the_stack_whole_every_round_and_hands_back_clean():
    source = WATCH.read_text()
    loop = source.split('answered_since=""\nwhile true; do', 1)[1]
    assert re.search(r"else\n\s+keep_whole\n\s+if house_answers", loop)
    assert 'rm -f "$RUN/active" "$VERDICT"' in _function(source, "hand_back")
    assert 'VERDICT="$(need DIDA_BACKUP_HOST)/emergency-takeover.json"' in source


def _healthz(monkeypatch, tmp_path, verdict: str | None, *, emergency: bool = True, age: float = 0):
    import asyncio
    import os

    from dida_api import app as api_app
    from dida_api import emergency as em

    path = tmp_path / "emergency-takeover.json"
    if verdict is not None:
        path.write_text(verdict.replace("AT", str(int(time.time() - age))))
    monkeypatch.setattr(em, "VERDICT", str(path))
    if emergency:
        monkeypatch.setenv("DIDA_EMERGENCY", "1")
    else:
        monkeypatch.delenv("DIDA_EMERGENCY", raising=False)
    assert os.path.basename(em.VERDICT) == "emergency-takeover.json"
    return asyncio.run(api_app.healthz())


def test_the_house_healthz_keeps_its_shape(monkeypatch, tmp_path):
    """Caddy, deploy/upgrade.sh and the peer watch read it as it is."""
    assert _healthz(
        monkeypatch, tmp_path, '{"whole": false, "down": ["engine"], "at": AT}', emergency=False
    ) == {"ok": True}


def test_the_emergency_healthz_says_how_whole_the_takeover_is(monkeypatch, tmp_path):
    whole = _healthz(monkeypatch, tmp_path, '{"whole": true, "down": [], "at": AT}')
    assert whole == {"ok": True, "emergency": {"whole": True, "down": []}}
    half = _healthz(monkeypatch, tmp_path, '{"whole": false, "down": ["engine"], "at": AT}')
    assert half == {"ok": True, "emergency": {"whole": False, "down": ["engine"]}}, (
        "ok: Caddy keeps it"
    )


def test_a_watcher_that_stopped_is_a_takeover_not_whole(monkeypatch, tmp_path):
    """Nothing starts a dead service again once watch.sh stops, so its silence is
    itself a part down."""
    gone = _healthz(monkeypatch, tmp_path, None)
    assert gone == {"ok": True, "emergency": {"whole": False, "down": ["emergency-watch"]}}
    stale = _healthz(monkeypatch, tmp_path, '{"whole": true, "down": [], "at": AT}', age=300)
    assert stale == {"ok": True, "emergency": {"whole": False, "down": ["emergency-watch"]}}


def test_the_api_reads_the_verdict_where_the_watcher_writes_it():
    api = COMPOSE.read_text().split("\n  api:\n", 1)[1].split("\n  ui:\n", 1)[0]
    assert "${DIDA_BACKUP_HOST}:/backups" in api
    from dida_api import emergency as em

    assert em.VERDICT == "/backups/emergency-takeover.json"


def test_the_api_of_the_emergency_install_knows_it_is_one():
    """emergency.holding() reads DIDA_EMERGENCY from the api's environment; without
    it in compose the radio and the emergency_holding alert never see it."""
    api = COMPOSE.read_text().split("\n  api:\n", 1)[1].split("\n  ui:\n", 1)[0]
    assert "DIDA_EMERGENCY: ${DIDA_EMERGENCY:-}" in api


def _z2m_start(tmp_path, readings: list[str]) -> subprocess.CompletedProcess[str]:
    """docker/z2m-wait-coordinator.sh against a coordinator whose /ha_sensors gives
    `readings` in turn (the last repeats); docker-entrypoint.sh only says it ran."""
    bin_ = tmp_path / "bin"
    bin_.mkdir()
    (tmp_path / "configuration.yaml").write_text("serial:\n  port: tcp://192.0.2.19:6638\n")
    for i, r in enumerate(readings):
        (tmp_path / f"reading{i}").write_text(r)
    (bin_ / "wget").write_text(f"""#!/bin/sh
case "$*" in
  *ha_info*) exit 0 ;;
  *ha_sensors*)
    n=$(cat {tmp_path}/n 2>/dev/null || echo 0)
    f={tmp_path}/reading$n; [ -e "$f" ] || f={tmp_path}/reading{len(readings) - 1}
    echo $((n + 1)) > {tmp_path}/n
    cat "$f" ;;
esac
""")
    (bin_ / "docker-entrypoint.sh").write_text('#!/bin/sh\necho "STARTED $*"\n')
    (bin_ / "sleep").write_text("#!/bin/sh\n")
    for f in bin_.iterdir():
        f.chmod(0o755)
    script = tmp_path / "wait.sh"
    script.write_text(
        (ROOT / "docker" / "z2m-wait-coordinator.sh")
        .read_text()
        .replace("/app/data/configuration.yaml", str(tmp_path / "configuration.yaml"))
    )
    return subprocess.run(
        ["sh", str(script), "/sbin/tini", "--", "node", "index.js"],
        env={"PATH": f"{bin_}:/usr/bin:/bin"},
        capture_output=True,
        text=True,
        timeout=20,
    )


def test_z2m_waits_while_another_z2m_holds_the_coordinator(tmp_path):
    held, free = '{"socket_uptime":4120}', '{"socket_uptime":0}'
    run = _z2m_start(tmp_path, [held, held, held, free])
    assert run.returncode == 0 and run.stdout.strip().endswith(
        "STARTED /sbin/tini -- node index.js"
    ), run
    assert (tmp_path / "n").read_text().strip() == "4", "it asked until the socket was free"
    assert run.stdout.count("waiting for it to let go") == 1, "one line while it waits"


def test_z2m_refuses_a_coordinator_that_no_longer_says_who_holds_it(tmp_path):
    run = _z2m_start(tmp_path, ['{"model":"SLZB-06"}'])
    assert run.returncode == 1 and "STARTED" not in run.stdout and "FATAL" in run.stderr


def test_z2m_starts_through_the_wait():
    z2m = COMPOSE.read_text().split("\n  zigbee2mqtt:\n", 1)[1].split("\n\n  #", 1)[0]
    assert 'entrypoint: ["/bin/sh", "/dida/z2m-wait-coordinator.sh"]' in z2m
    assert 'command: ["/sbin/tini", "--", "node", "index.js"]' in z2m
    assert "./docker/z2m-wait-coordinator.sh:/dida/z2m-wait-coordinator.sh:ro" in z2m


def test_a_host_without_curl_is_refused_loudly(tmp_path):
    """Every check of the watch reads over curl; without it the house could never
    count as gone, and the emergency install would stand by in silence forever."""
    bin_ = tmp_path / "bin"
    bin_.mkdir()
    for tool in ("dirname", "flock", "timeout"):
        (bin_ / tool).symlink_to(
            subprocess.run(
                ["sh", "-c", f"command -v {tool}"], capture_output=True, text=True
            ).stdout.strip()
        )
    run = subprocess.run(
        ["/bin/bash", str(WATCH)], env={"PATH": str(bin_)}, capture_output=True, text=True
    )
    assert run.returncode == 1 and "FATAL: curl is missing" in run.stderr, run


def test_the_copy_makes_the_house_roles_before_it_restores():
    """The house's dump names dida_app and the other roles as owners; on an install
    that has never started its stack they exist only once keys has run (13 Dec: the
    first copy stopped at `role "dida_app" does not exist`)."""
    code = "\n".join(
        ln
        for ln in (ROOT / "deploy" / "emergency" / "sync.sh").read_text().splitlines()
        if not ln.lstrip().startswith("#")
    )
    keys = code.index("docker compose run --rm --no-deps keys")
    assert '|| fail "the database roles could not be made"' in code[keys : keys + 120]
    assert keys < code.index("-d dida_sync'"), "roles before the restore"


def _zigbee_usb(tmp_path: pathlib.Path, env: str) -> tuple[subprocess.CompletedProcess[str], str]:
    f = tmp_path / ".env"
    f.write_text(env)
    run = subprocess.run(
        ["bash", str(ROOT / "deploy" / "zigbee-usb.sh"), str(f)], capture_output=True, text=True
    )
    return run, f.read_text()


USB_FILES = "COMPOSE_FILE=docker-compose.yml:docker-compose.zigbee-usb.yml"


def test_a_usb_stick_brings_its_device_mapping_and_a_network_coordinator_none(tmp_path):
    """No device mapping can be made in an unprivileged LXC guest, not even
    /dev/null (13 Dec: the emergency install's z2m failed on it), so it lives in an
    override file that only a USB stick brings."""
    run, env = _zigbee_usb(tmp_path, "DIDA_ZIGBEE_DEVICE=/dev/serial/by-id/usb-stick\n")
    assert run.returncode == 0 and env.count(USB_FILES) == 1
    run, env = _zigbee_usb(tmp_path, env)
    assert run.returncode == 0 and env.count(USB_FILES) == 1, "idempotent"
    run, env = _zigbee_usb(tmp_path, "DIDA_ZIGBEE_DEVICE=\n" + USB_FILES + "\n")
    assert run.returncode == 0 and "COMPOSE_FILE" not in env, "a network coordinator drops it"
    run, env = _zigbee_usb(tmp_path, "DIDA_ZIGBEE_DEVICE=\n")
    assert run.returncode == 0 and "COMPOSE_FILE" not in env


def test_a_compose_file_list_of_someone_else_is_not_overwritten(tmp_path):
    run, env = _zigbee_usb(tmp_path, "DIDA_ZIGBEE_DEVICE=/dev/ttyACM0\nCOMPOSE_FILE=mine.yml\n")
    assert run.returncode == 1 and "FATAL" in run.stderr and "COMPOSE_FILE=mine.yml" in env


def test_only_the_usb_override_maps_a_device():
    z2m = COMPOSE.read_text().split("\n  zigbee2mqtt:\n", 1)[1].split("\n\n  #", 1)[0]
    assert "devices:" not in z2m and "/dev/zigbee" not in z2m.replace("# ", "")
    usb = (ROOT / "docker-compose.zigbee-usb.yml").read_text()
    assert "${DIDA_ZIGBEE_DEVICE:?" in usb and ":/dev/zigbee" in usb
    for script in ("install.sh", "deploy/upgrade.sh"):
        assert "./deploy/zigbee-usb.sh" in (ROOT / script).read_text(), script


def test_the_house_hands_out_its_adapters_and_their_state(tmp_path):
    home = tmp_path / "house"
    (home / "deploy" / "emergency").mkdir(parents=True)
    script = home / "deploy" / "emergency" / "serve.sh"
    script.write_text((ROOT / "deploy" / "emergency" / "serve.sh").read_text())
    state = tmp_path / "state"
    (state / "zigbee2mqtt").mkdir(parents=True)
    for f in ("configuration.yaml", "coordinator_backup.json", "database.db", "state.json"):
        (state / "zigbee2mqtt" / f).write_text(f)
    (state / "zigbee2mqtt" / "log").mkdir()
    (state / "adapter-govee").mkdir()
    (state / "adapter-govee" / "token").write_text("t")
    (state / "api" / "floorplan").mkdir(parents=True)
    (state / "api" / "floorplan" / "ground.png").write_text("png")
    (state / "api" / "secret-key").write_text("k")
    (state / "ingress").mkdir()
    (home / ".env").write_text(f'DIDA_STATE_HOST="{state}"\nCOMPOSE_PROFILES=mqtt,homekit,matter\n')

    def serve(command):
        return subprocess.run(
            ["sh", str(script)],
            env={"SSH_ORIGINAL_COMMAND": command, "PATH": "/usr/bin:/bin"},
            capture_output=True,
        )

    assert serve("profiles").stdout.decode().strip() == "mqtt,homekit,matter"
    out = serve("state")
    assert out.returncode == 0, out.stderr
    names = (
        subprocess.run(["tar", "-tf", "-"], input=out.stdout, capture_output=True)
        .stdout.decode()
        .split()
    )
    assert "zigbee2mqtt/database.db" in names and "adapter-govee/token" in names
    # 28 Dec: the copied database named ground.png, the file had stayed on the house,
    # and the emergency install drew a broken image under every marker.
    assert "api/floorplan/ground.png" in names, "the floor plan images the database names"
    assert not any(n.startswith(("ingress", "zigbee2mqtt/log")) for n in names), (
        "only z2m's four files, adapters and floor plans"
    )
    assert not any(n.startswith("api/") and "floorplan" not in n for n in names), (
        "nothing else of the api's state, its key least of all"
    )


def test_a_house_without_floor_plans_still_hands_out_its_state(tmp_path):
    home = tmp_path / "house"
    (home / "deploy" / "emergency").mkdir(parents=True)
    script = home / "deploy" / "emergency" / "serve.sh"
    script.write_text((ROOT / "deploy" / "emergency" / "serve.sh").read_text())
    state = tmp_path / "state"
    (state / "zigbee2mqtt").mkdir(parents=True)
    for f in ("configuration.yaml", "coordinator_backup.json", "database.db", "state.json"):
        (state / "zigbee2mqtt" / f).write_text(f)
    (home / ".env").write_text(f'DIDA_STATE_HOST="{state}"\n')
    out = subprocess.run(
        ["sh", str(script)],
        env={"SSH_ORIGINAL_COMMAND": "state", "PATH": "/usr/bin:/bin"},
        capture_output=True,
    )
    assert out.returncode == 0, out.stderr
    names = subprocess.run(["tar", "-tf", "-"], input=out.stdout, capture_output=True).stdout
    assert b"zigbee2mqtt/database.db" in names


def test_the_copy_puts_the_floor_plans_where_the_api_reads_them():
    """The api serves a floor's image from <state>/api/floorplan (dida_api.floors._DIR
    under its /state mount); a floor the house has dropped leaves no image behind."""
    code = (ROOT / "deploy" / "emergency" / "sync.sh").read_text()
    drop = code.index('rm -rf "${STATE_HOST:?}/api/floorplan"')
    put = code.index('cp -a "$tmp/state/api/floorplan" "$STATE_HOST/api/floorplan"')
    assert drop < put < code.index('touch "$STATE/synced"'), "installed before the copy counts"
    floors = (ROOT / "services" / "api" / "src" / "dida_api" / "floors.py").read_text()
    assert '_DIR = Path("/state/floorplan")' in floors, "where the api reads them"
    compose = (ROOT / "docker-compose.yml").read_text()
    assert "${DIDA_STATE_HOST}/api:/state" in compose, "the api's state mount"


def test_the_emergency_install_runs_the_house_adapters_but_those_that_must_exist_once():
    code = (ROOT / "deploy" / "emergency" / "sync.sh").read_text()
    assert "dida-house profiles" in code
    assert "grep -vxE 'matter|frigate|cloudflare|cloudflare-tunnel'" in code
    line = next(ln for ln in code.splitlines() if "grep -vxE" in ln)
    house = "androidtv,cloudflare,frigate,homekit,matter,mqtt,zigbee"
    got = subprocess.run(
        ["bash", "-c", line.strip() + '\necho "$profiles"'],
        env={"house_profiles": house, "PATH": "/usr/bin:/bin"},
        capture_output=True,
        text=True,
    )
    assert got.stdout.strip() == "androidtv,homekit,mqtt,zigbee", got
    assert (
        "./deploy/emergency/pull.sh"
        in code.split("COMPOSE_PROFILES=$profiles", 1)[1].split("\nfi\n", 1)[0]
    )
