#!/bin/sh
# The house's side of deploy/emergency/sync.sh: the forced command of the emergency
# install's key in the house's root authorized_keys, so that key can take a copy and
# do nothing else:
#
#   command="/mnt/docker/dida/deploy/emergency/serve.sh",restrict ssh-ed25519 AAAA… dida-emergency
set -eu
cd "$(dirname "$0")/../.."

case "${SSH_ORIGINAL_COMMAND:-}" in
  dump)
    exec docker compose exec -T postgres sh -c 'pg_dump -Fc -U "$POSTGRES_USER" -d "$POSTGRES_DB"' ;;
  zigbee)
    state=$(grep -E '^DIDA_STATE_HOST=' .env | tail -1 | cut -d= -f2- | tr -d '"')
    cd "$state/zigbee2mqtt"
    exec tar -cf - configuration.yaml coordinator_backup.json database.db state.json ;;
  *)
    echo "refused: '${SSH_ORIGINAL_COMMAND:-}' (dump or zigbee only)" >&2
    exit 2 ;;
esac
