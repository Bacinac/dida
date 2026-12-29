#!/usr/bin/env sh
# The `postgres` service of docker-compose.yml must survive an orphan that exits
# non-zero. A `docker exec` shell that leaves a child behind hands that child to
# PID 1; a postmaster in that seat takes its non-zero exit for a crashed backend,
# terminates every connection and runs crash recovery. This starts the service as
# the compose file defines it, waits for its own healthcheck, releases such an
# orphan and requires the server to have noticed nothing.
set -eu
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
PROJECT="dida-test-pgorphan-$$"
FILE="${1:-$ROOT/docker-compose.yml}"
# The file's required variables belong to other services; compose still reads them.
export POSTGRES_PASSWORD=test DIDA_STATE_HOST=/nonexistent \
  DIDA_DOCKER_GID=0 DIDA_LAN_IP=198.51.100.100 DIDA_SECRET_KEY=test
dc() { docker compose -p "$PROJECT" --project-directory "$ROOT" -f "$FILE" -f "$ROOT/tests/pg-orphan.compose.yml" "$@" 2>/dev/null; }
trap 'dc down -v --remove-orphans >/dev/null || true' EXIT
dc up -d --no-deps postgres >/dev/null
cid=$(dc ps -q postgres)
[ -n "$cid" ] || { echo "  FAILED: the postgres service did not start" >&2; exit 1; }
healthy=0
for _ in $(seq 1 90); do
  [ "$(docker inspect -f '{{.State.Health.Status}}' "$cid")" = healthy ] && { healthy=1; break; }
  sleep 1
done
[ "$healthy" = 1 ] || { echo "  FAILED: the postgres service never turned healthy by its own healthcheck" >&2; exit 1; }
docker exec "$cid" sh -c '(sh -c "sleep 2; exit 2" &); exit 0'
sleep 6
if docker logs "$cid" 2>&1 | grep -q 'terminating any other active server processes'; then
  echo "  FAILED: an orphan exiting non-zero made the postmaster drop every connection (init: true missing?)" >&2
  exit 1
fi
docker exec "$cid" psql -U dida -d dida -tAc 'SELECT 1' >/dev/null \
  || { echo "  FAILED: postgres does not answer after the orphan" >&2; exit 1; }
echo "  postgres ignores an orphan's exit code"
