#!/bin/sh
# The house's side of deploy/emergency/sync.sh: the forced command of the emergency
# install's key in the house's root authorized_keys, so that key can take a copy,
# say it has restored one, and do nothing else:
#
#   command="/mnt/docker/dida/deploy/emergency/serve.sh",restrict ssh-ed25519 AAAA… dida-emergency
set -eu
cd "$(dirname "$0")/../.."
env_read() { grep -E "^$1=" .env | tail -1 | cut -d= -f2- | tr -d '"'; }

case "${SSH_ORIGINAL_COMMAND:-}" in
  dump)
    exec docker compose exec -T postgres sh -c 'pg_dump -Fc -U "$POSTGRES_USER" -d "$POSTGRES_DB"' ;;
  zigbee)
    cd "$(env_read DIDA_STATE_HOST)/zigbee2mqtt"
    exec tar -cf - configuration.yaml coordinator_backup.json database.db state.json ;;
  copied)
    # Read by the api's emergency_copy_stale alert as /backups/emergency-copied.
    touch "$(env_read DIDA_BACKUP_HOST)/emergency-copied" ;;
  *)
    echo "refused: '${SSH_ORIGINAL_COMMAND:-}' (dump, zigbee or copied only)" >&2
    exit 2 ;;
esac
