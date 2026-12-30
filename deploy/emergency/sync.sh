#!/usr/bin/env bash
# Copies the house onto the emergency install, one way only: the whole Postgres
# database (configuration, users, rules; 21 MB in December 2026), z2m's own files,
# the adapters' state and the floor plan images. History stays behind. Runs from dida-emergency-sync.timer while the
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
LAN_IP="$(env_read DIDA_LAN_IP)"
[[ "$LAN_IP" =~ ^[0-9]+(\.[0-9]+){3}$ ]] || { echo "FATAL: DIDA_LAN_IP in $ROOT/.env is not an address: '$LAN_IP'" >&2; exit 1; }

exec 9>"$RUN/lock"; flock 9
[ -e "$RUN/active" ] && { echo "holding the house: no copy"; exit 0; }

tmp="$(mktemp -d)"
trap 'rm -rf "$tmp"' EXIT

# A copy that stopped coming is the house's emergency_copy_stale alert: the house
# hears of every restored copy (`copied`) and raises it when they stop.
fail() { echo "SYNC FAILED: $*" >&2; exit 1; }

ssh -o BatchMode=yes -o ConnectTimeout=15 dida-house dump > "$tmp/dida.dump" || fail "the database copy did not come"
# Read every block, not just the table of contents: a dump cut off half way still
# lists (see deploy/upgrade.sh, step 1).
docker compose exec -T postgres pg_restore -f /dev/null < "$tmp/dida.dump" >/dev/null 2>&1 \
  || fail "the database copy is not a whole dump"
ssh -o BatchMode=yes -o ConnectTimeout=15 dida-house state > "$tmp/state.tar" || fail "the state copy did not come"
mkdir "$tmp/state" && tar -C "$tmp/state" -xf "$tmp/state.tar" && [ -s "$tmp/state/zigbee2mqtt/database.db" ] \
  || fail "the state copy is not whole"
# The house's rules count on every adapter the house runs (13 Dec: without homekit
# the living room read as empty and the amplifier went off), so this install runs
# the same ones, but for those that must exist once: matter (Google would see the
# house twice), frigate (the cameras, beyond this install) and cloudflare (the
# address is Ponistra OS's), and for dlna, whose SSDP answers (UDP) this guest's
# firewall drops, so here it could only raise adapter_offline.
house_profiles="$(ssh -o BatchMode=yes -o ConnectTimeout=15 dida-house profiles)" || fail "the house's adapters did not come"
[ -n "$house_profiles" ] || fail "the house names no adapters"
profiles="$(tr ',' '\n' <<< "$house_profiles" | grep -vxE 'matter|frigate|cloudflare|cloudflare-tunnel|dlna' | paste -sd, -)"

# Restore beside the live database and swap names, so a restore that breaks half way
# leaves the previous copy in place. Nothing but this script is connected while the
# install stands by.
# The dump names the house's roles as owners and grantees; keys creates them from
# DIDA_SECRET_KEY, the house's own, and changes nothing when they exist.
docker compose run --rm --no-deps keys >/dev/null 2>&1 || fail "the database roles could not be made"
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
  [ -e "$tmp/state/zigbee2mqtt/$f" ] && install -m 0644 "$tmp/state/zigbee2mqtt/$f" "$STATE_HOST/zigbee2mqtt/$f"
done
for dir in "$tmp"/state/adapter-*/; do
  [ -d "$dir" ] || continue
  name="$(basename "$dir")"
  rm -rf "${STATE_HOST:?}/$name" && cp -a "$dir" "$STATE_HOST/$name"
done
# The floor plan images: the copied database names them (floors.img_path) and the
# api reads them from its state directory. A house without any leaves none here.
rm -rf "${STATE_HOST:?}/api/floorplan"
if [ -d "$tmp/state/api/floorplan" ]; then
  mkdir -p "$STATE_HOST/api" && cp -a "$tmp/state/api/floorplan" "$STATE_HOST/api/floorplan"
fi

if [ "$(env_read COMPOSE_PROFILES)" != "$profiles" ]; then
  sed -i '/^COMPOSE_PROFILES=/d' .env && echo "COMPOSE_PROFILES=$profiles" >> .env
  echo "adapters now as the house's: $profiles"
  ./deploy/emergency/pull.sh || fail "the images of the house's adapters did not pull"
fi

touch "$STATE/synced"
# The release this install would take the house over with, for the house's
# installation_behind alert: what deploy/upgrade.sh stamped once its build succeeded.
count="$(sed -n 's/.*"count": *\([0-9]*\).*/\1/p' revision.json 2>/dev/null)"
version="$(sed -n 's/.*"version": *"\([0-9.]*\)".*/\1/p' revision.json 2>/dev/null)"
[ -n "$count" ] && [ -n "$version" ] || fail "revision.json names no release"
release="$count $version"
ssh -o BatchMode=yes -o ConnectTimeout=15 dida-house "copied $release" || fail "the house did not hear of the copy"
echo "copied the house at $(TZ=Europe/Zagreb date '+%F %T')"
