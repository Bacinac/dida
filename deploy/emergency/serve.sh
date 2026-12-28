#!/bin/sh
# The house's side of deploy/emergency/sync.sh: the forced command of the emergency
# install's key in the house's root authorized_keys, so that key can take a copy,
# read which adapters the house runs, say it has restored a copy and with which
# release, and do nothing else:
#
#   command="/mnt/docker/dida/deploy/emergency/serve.sh",restrict ssh-ed25519 AAAA… dida-emergency
set -eu
cd "$(dirname "$0")/../.."
env_read() { grep -E "^$1=" .env | tail -1 | cut -d= -f2- | tr -d '"'; }

case "${SSH_ORIGINAL_COMMAND:-}" in
  dump)
    exec docker compose exec -T postgres sh -c 'pg_dump -Fc -U "$POSTGRES_USER" -d "$POSTGRES_DB"' ;;
  state)
    # z2m's own files, every adapter's state directory (govee, broadlink, ...) and
    # the floor plan images, which the database names but does not hold.
    cd "$(env_read DIDA_STATE_HOST)"
    set -- zigbee2mqtt/configuration.yaml zigbee2mqtt/coordinator_backup.json \
      zigbee2mqtt/database.db zigbee2mqtt/state.json
    for dir in adapter-*/ api/floorplan/; do [ -d "$dir" ] && set -- "$@" "$dir"; done
    exec tar -cf - "$@" ;;
  profiles)
    env_read COMPOSE_PROFILES ;;
  copied\ *)
    # Read by the api as /backups/emergency-copied: its age by emergency_copy_stale,
    # the release it names (`copied <count> <version>`) by installation_behind.
    release="${SSH_ORIGINAL_COMMAND#copied }"
    printf '%s\n' "$release" | grep -qxE '[0-9]+ [0-9]+(\.[0-9]+)+' || { echo "refused: release '$release'" >&2; exit 2; }
    printf '%s\n' "$release" > "$(env_read DIDA_BACKUP_HOST)/emergency-copied" ;;
  *)
    echo "refused: '${SSH_ORIGINAL_COMMAND:-}' (dump, state, profiles or copied <count> <version> only)" >&2
    exit 2 ;;
esac
