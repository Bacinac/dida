#!/usr/bin/env bash
# Copies the house onto the emergency install, one way only: the whole Postgres
# database (configuration, users, rules; 21 MB in December 2026) and z2m's own
# files. History stays behind. Runs from dida-emergency-sync.timer while the
# install stands by; never while it holds the house, since it would then overwrite
# what the house is running on.
#
# The house hands the copy out through deploy/emergency/serve.sh, the forced command
# of this install's key there; `ssh dida-house` is that key's alias in root's
# ~/.ssh/config.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
cd "$ROOT"
RUN=/run/dida-emergency
STATE=/var/lib/dida-emergency
mkdir -p "$RUN" "$STATE"

env_read() { grep -E "^$1=" .env 2>/dev/null | tail -1 | cut -d= -f2- | tr -d '"'; }
[ "$(env_read DIDA_EMERGENCY)" = 1 ] || { echo "FATAL: $ROOT is not an emergency install (DIDA_EMERGENCY=1)" >&2; exit 1; }
STATE_HOST="$(env_read DIDA_STATE_HOST)"
PG_DB="$(env_read POSTGRES_DB)"; PG_DB="${PG_DB:-dida}"
NTFY="$(env_read DIDA_EMERGENCY_NTFY)"
LAN_IP="$(env_read DIDA_LAN_IP)"
[[ "$LAN_IP" =~ ^[0-9]+(\.[0-9]+){3}$ ]] || { echo "FATAL: DIDA_LAN_IP in $ROOT/.env is not an address: '$LAN_IP'" >&2; exit 1; }

exec 9>"$RUN/lock"; flock 9
[ -e "$RUN/active" ] && { echo "holding the house: no copy"; exit 0; }

tmp="$(mktemp -d)"
trap 'rm -rf "$tmp"' EXIT

fail() {
  echo "SYNC FAILED: $*" >&2
  # Loud once per outage: a copy that stopped coming makes a takeover run on an old
  # house. The notice repeats only after a copy has come through again.
  last="$(stat -c %Y "$STATE/synced" 2>/dev/null || echo 0)"
  if [ $(( $(date +%s) - last )) -gt 3600 ] && [ ! -e "$STATE/sync-alerted" ]; then
    curl -fsS -m 10 -H "Title: DIDA" -d "Hitna DIDA ne dobiva kopiju kuće više od sat vremena: $*" "$NTFY" >/dev/null \
      && touch "$STATE/sync-alerted"
  fi
  exit 1
}

ssh -o BatchMode=yes -o ConnectTimeout=15 dida-house dump > "$tmp/dida.dump" || fail "the database copy did not come"
# Read every block, not just the table of contents: a dump cut off half way still
# lists (see deploy/upgrade.sh, step 1).
docker compose exec -T postgres pg_restore -f /dev/null < "$tmp/dida.dump" >/dev/null 2>&1 \
  || fail "the database copy is not a whole dump"
ssh -o BatchMode=yes -o ConnectTimeout=15 dida-house zigbee > "$tmp/z2m.tar" || fail "the z2m copy did not come"
mkdir "$tmp/z2m" && tar -C "$tmp/z2m" -xf "$tmp/z2m.tar" && [ -s "$tmp/z2m/database.db" ] \
  || fail "the z2m copy is not whole"

# Restore beside the live database and swap names, so a restore that breaks half way
# leaves the previous copy in place. Nothing but this script is connected while the
# install stands by.
psql_su() { printf '%s\n' "$1" | docker compose exec -T postgres sh -c 'psql -v ON_ERROR_STOP=1 -qAt -U "$POSTGRES_USER" -d postgres' >/dev/null; }
psql_su 'DROP DATABASE IF EXISTS dida_sync'
psql_su 'CREATE DATABASE dida_sync'
docker compose exec -T postgres sh -c 'pg_restore --exit-on-error -U "$POSTGRES_USER" -d dida_sync' < "$tmp/dida.dump" \
  || fail "the database copy did not restore"
# The one row of the copy that names the house's own machine: the LAN address the
# AV adapters bind SSDP to (dida_core.discovery.local_ip).
printf "UPDATE app_settings SET value = '%s' WHERE key = 'lan_ip';\n" "$LAN_IP" \
  | docker compose exec -T postgres sh -c 'psql -v ON_ERROR_STOP=1 -qAt -U "$POSTGRES_USER" -d dida_sync' >/dev/null \
  || fail "the copy's lan_ip could not be set to $LAN_IP"
psql_su 'DROP DATABASE IF EXISTS dida_prev'
psql_su "ALTER DATABASE \"$PG_DB\" RENAME TO dida_prev"
psql_su "ALTER DATABASE dida_sync RENAME TO \"$PG_DB\""
psql_su 'DROP DATABASE dida_prev'

install -d "$STATE_HOST/zigbee2mqtt"
for f in configuration.yaml coordinator_backup.json database.db state.json; do
  [ -e "$tmp/z2m/$f" ] && install -m 0644 "$tmp/z2m/$f" "$STATE_HOST/zigbee2mqtt/$f"
done

touch "$STATE/synced"
rm -f "$STATE/sync-alerted"
echo "copied the house at $(TZ=Europe/Zagreb date '+%F %T')"
