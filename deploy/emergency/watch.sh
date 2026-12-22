#!/usr/bin/env bash
# The emergency install's watch: takes the house over when it is gone and hands it
# back when it returns. Runs on the emergency install's host as a systemd service
# (dida-emergency-watch.service), from the repo root of that install.
#
# It takes over at once when ALL of these hold, each seen three times a couple of
# seconds apart so one lost packet decides nothing:
#   1. the Zigbee coordinator answers and says nobody is on its socket;
#   2. the house's DIDA answers on none of its addresses;
#   3. this host still reaches every witness (the routers of its networks), so it
#      is not the one cut off;
#   4. no maintenance hold: deploy/prod.sh and a planned restart of the house write
#      /var/lib/dida-emergency/maintenance-until (epoch seconds) before they start.
# While it holds the house it keeps every service of the stack running: DIDA_RESTART
# is `no` here, so it is this loop that starts again whatever did not come up or died,
# and it writes its verdict (whole, or which services are down) where the api reads it
# for /healthz. The house's other installation watches that /healthz through the
# house's public address, so a takeover that failed or stands half done is reported
# by a stack that is not this one.
# It hands back once the house has answered for HANDBACK_AFTER seconds straight.
#
# Nothing it does goes back to the house: what happens here is dropped on handback,
# and deploy/emergency/sync.sh overwrites it with the house's copy again.
set -uo pipefail

for tool in curl flock timeout; do
  command -v "$tool" >/dev/null || { echo "FATAL: $tool is missing on this host; without it no check can pass" >&2; exit 1; }
done

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
cd "$ROOT" || exit 1
RUN=/run/dida-emergency
STATE=/var/lib/dida-emergency
mkdir -p "$RUN" "$STATE"

env_read() { grep -E "^$1=" .env 2>/dev/null | tail -1 | cut -d= -f2- | tr -d '"'; }
need() { local v; v="$(env_read "$1")"; [ -n "$v" ] || { echo "FATAL: $1 is not set in $ROOT/.env" >&2; exit 1; }; printf '%s' "$v"; }

[ "$(env_read DIDA_EMERGENCY)" = 1 ] || { echo "FATAL: $ROOT is not an emergency install (DIDA_EMERGENCY=1)" >&2; exit 1; }
HOUSE="$(need DIDA_EMERGENCY_HOUSE)"            # house addresses, e.g. "192.0.2.10:5273 198.51.100.10:5273"
WITNESSES="$(need DIDA_EMERGENCY_WITNESSES)"    # host:port that must answer, e.g. "192.0.2.1:53 198.51.100.1:53"
STATE_HOST="$(need DIDA_STATE_HOST)"
VERDICT="$(need DIDA_BACKUP_HOST)/emergency-takeover.json"
HANDBACK_AFTER=60
RETRY_AFTER=30

say() { echo "$(TZ=Europe/Zagreb date '+%F %T') $*"; }

coordinator() {
  # The serial port of the copied z2m configuration: tcp://<ip>:<port>.
  sed -n 's/^ *port: *tcp:\/\/\([^:]*\):.*/\1/p' "$STATE_HOST/zigbee2mqtt/configuration.yaml" 2>/dev/null | head -1
}

# SLZB-OS reports how long its socket has had a client; with nobody on it the
# field is 0. A coordinator that does not answer is never "free".
socket_free() {
  local ip body up
  ip="$(coordinator)"; [ -n "$ip" ] || return 1
  body="$(curl -fs -m 3 "http://$ip/ha_sensors")" || return 1
  up="$(printf '%s' "$body" | sed -n 's/.*"socket_uptime":\([0-9]*\).*/\1/p')"
  [ "$up" = 0 ]
}

house_answers() {
  local a
  for a in $HOUSE; do
    curl -fs -m 3 -o /dev/null "http://$a/api/healthz" && return 0
  done
  return 1
}

witnesses_answer() {
  local w
  for w in $WITNESSES; do
    timeout 3 bash -c "</dev/tcp/${w%:*}/${w##*:}" 2>/dev/null || return 1
  done
  [ -n "$(coordinator)" ] && curl -fs -m 3 -o /dev/null "http://$(coordinator)/ha_info"
}

held() {
  local until
  until="$(cat "$STATE/maintenance-until" 2>/dev/null)" || return 1
  [ -n "$until" ] && [ "$until" -gt "$(date +%s)" ]
}

house_gone() {
  ! held && witnesses_answer && ! house_answers && socket_free
}

services_but_postgres() { docker compose config --services | grep -vx postgres; }

stand_by() {
  # shellcheck disable=SC2046
  docker compose stop $(services_but_postgres) >/dev/null 2>&1
  docker compose up -d postgres >/dev/null
}

take_over() {
  exec 9>"$RUN/lock"; flock 9
  touch "$RUN/active"
  say "taking the house over"
  docker compose up -d --remove-orphans || say "FAILED to bring the whole stack up; retrying every ${RETRY_AFTER} s"
  last_up="$(date +%s)"
  flock -u 9
}

# The services that should run and do not: no container, never started, exited with
# an error, or running unhealthy. A one-shot (keys) that exited 0 is done, not down.
stack_down() {
  local want ps svc state code health
  want="$(docker compose config --services)" || { echo compose; return; }
  ps="$(docker compose ps -a --format '{{.Service}}|{{.State}}|{{.ExitCode}}|{{.Health}}')" || { echo compose; return; }
  for svc in $want; do
    IFS='|' read -r _ state code health <<< "$(grep -m1 "^$svc|" <<< "$ps")"
    case "$state" in
      running) [ "$health" = unhealthy ] && echo "$svc" ;;
      exited) [ "$code" = 0 ] || echo "$svc" ;;
      *) echo "$svc" ;;
    esac
  done
}

write_verdict() {
  local down="$1" list
  list="$(printf '%s\n' "$down" | sed '/^$/d; s/.*/"&"/' | paste -sd, -)"
  printf '{"whole": %s, "down": [%s], "at": %s}\n' \
    "$([ -z "$down" ] && echo true || echo false)" "$list" "$(date +%s)" > "$VERDICT.tmp" \
    && mv -f "$VERDICT.tmp" "$VERDICT"
}

# Run on every round while holding: starts again what is not running (every
# RETRY_AFTER seconds, so a compose that keeps failing is not hammered) and tells
# the api what stands.
keep_whole() {
  local down
  down="$(stack_down)"
  if [ "$down" != "${last_down-}" ]; then
    if [ -n "$down" ]; then say "down while holding the house: $(paste -sd' ' <<< "$down")"
    else say "the whole stack runs"; fi
    last_down="$down"
  fi
  write_verdict "$down"
  if [ -n "$down" ] && [ $(( $(date +%s) - ${last_up:-0} )) -ge "$RETRY_AFTER" ]; then
    exec 9>"$RUN/lock"; flock 9
    docker compose up -d --remove-orphans >/dev/null 2>&1 || say "FAILED again to bring the stack up"
    last_up="$(date +%s)"
    flock -u 9
  fi
}

hand_back() {
  exec 9>"$RUN/lock"; flock 9
  say "the house answers again; handing back"
  stand_by
  rm -f "$RUN/active" "$VERDICT"
  last_down=""
  flock -u 9
}

# A fresh boot of this host is not a takeover: Docker brings back nothing here
# (DIDA_RESTART=no), and whatever ran before the boot is put to rest first.
if [ ! -e "$RUN/active" ]; then
  stand_by
  rm -f "$VERDICT"
  say "standing by for the house ($HOUSE)"
fi

answered_since=""
while true; do
  if [ ! -e "$RUN/active" ]; then
    gone=1
    for _ in 1 2 3; do
      house_gone || { gone=0; break; }
      sleep 2
    done
    [ "$gone" = 1 ] && take_over
  else
    keep_whole
    if house_answers; then
      answered_since="${answered_since:-$(date +%s)}"
      [ $(( $(date +%s) - answered_since )) -ge "$HANDBACK_AFTER" ] && { hand_back; answered_since=""; }
    else
      answered_since=""
    fi
  fi
  sleep 5
done
