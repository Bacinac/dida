#!/bin/sh
# The house's side of deploy/emergency/sync.sh: the forced command of the emergency
# install's key in the house's root authorized_keys, so that key can take a copy,
# read which adapters the house runs, say it has restored a copy, and do nothing else:
#
#   command="/mnt/docker/dida/deploy/emergency/serve.sh",restrict ssh-ed25519 AAAA… dida-emergency
set -eu
cd "$(dirname "$0")/../.."
env_read() { grep -E "^$1=" .env | tail -1 | cut -d= -f2- | tr -d '"'; }

case "${SSH_ORIGINAL_COMMAND:-}" in
  dump)
    exec docker compose exec -T postgres sh -c 'pg_dump -Fc -U "$POSTGRES_USER" -d "$POSTGRES_DB"' ;;
  state)
    # z2m's own files and every adapter's state directory (govee, broadlink, ...).
    cd "$(env_read DIDA_STATE_HOST)"
    exec tar -cf - zigbee2mqtt/configuration.yaml zigbee2mqtt/coordinator_backup.json \
      zigbee2mqtt/database.db zigbee2mqtt/state.json $(ls -d adapter-*/ 2>/dev/null) ;;
  profiles)
    env_read COMPOSE_PROFILES ;;
  copied)
    # Read by the api's emergency_copy_stale alert as /backups/emergency-copied.
    touch "$(env_read DIDA_BACKUP_HOST)/emergency-copied" ;;
  *)
    echo "refused: '${SSH_ORIGINAL_COMMAND:-}' (dump, state, profiles or copied only)" >&2
    exit 2 ;;
esac
