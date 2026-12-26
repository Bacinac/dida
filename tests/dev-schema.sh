#!/usr/bin/env sh
# The live dev database against the schema the migrations build. The demo refresh
# once ran DDL on dev and dropped ON UPDATE CASCADE from a foreign key; nothing
# compared the two, so dev ran on a schema no migration describes. A host without
# the dev stack has no live database to compare.
set -eu
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
echo "== schema drift (live dev database vs migrations) =="
if ! docker inspect dida-postgres >/dev/null 2>&1; then
  echo "  no live dev database on this host"
  exit 0
fi
DRIFT=$(mktemp -d)
NET="dida-schema-net-$$"; PGC="dida-schema-pg-$$"
cleanup() {
  docker rm -f "$PGC" >/dev/null 2>&1 || true
  docker network rm "$NET" >/dev/null 2>&1 || true
  rm -rf "$DRIFT"
}
trap cleanup EXIT
trap 'cleanup; exit 143' INT TERM HUP

find "$ROOT/db/migrations" -maxdepth 1 -name '*.sql' -printf '%f\n' | sort > "$DRIFT/repo"
docker exec dida-postgres psql -U dida -d dida -tAc 'SELECT version FROM schema_migrations' | sort > "$DRIFT/live"
unapplied=$(comm -23 "$DRIFT/repo" "$DRIFT/live" | tr '\n' ' ')
if [ -n "$unapplied" ]; then
  echo "FAILED: the dev database has not applied ${unapplied}— restart the api, then push" >&2
  exit 1
fi

docker network create "$NET" >/dev/null
docker run -d --name "$PGC" --network "$NET" \
  -e POSTGRES_USER=dida -e POSTGRES_PASSWORD=test -e POSTGRES_DB=dida \
  pgvector/pgvector:pg19 >/dev/null
# `pg_isready` answers during initdb, before the database exists; ask for it instead.
ready=0
for _ in $(seq 1 60); do
  if docker exec "$PGC" psql -h 127.0.0.1 -U dida -d dida -tAc 'SELECT 1' >/dev/null 2>&1; then ready=1; break; fi
  sleep 0.4
done
[ "$ready" = 1 ] || { echo "  FAILED: ephemeral postgres never became ready" >&2; exit 1; }
docker run --rm --pull=never --network "$NET" \
  -e POSTGRES_HOST="$PGC" -e POSTGRES_PORT=5432 -e POSTGRES_USER=dida -e POSTGRES_PASSWORD=test -e POSTGRES_DB=dida \
  -v "$ROOT:/w:ro" -w /w -e PYTHONPATH=/w/core/src:/w/services/api/src \
  --entrypoint python dida/api:latest tests/apply_migrations.py
schema() {
  docker exec "$1" pg_dump -U dida -d dida --schema-only --no-owner --no-privileges > "$2.raw"
  grep -vE '^(--|SET |SELECT pg_catalog\.set_config|\\(un)?restrict )' "$2.raw" | sed '/^$/d' > "$2"
}
schema "$PGC" "$DRIFT/migrations"
schema dida-postgres "$DRIFT/dev"
if ! diff "$DRIFT/migrations" "$DRIFT/dev" >&2; then
  echo "FAILED: the dev database differs from what the migrations build (< migrations, > dev)" >&2
  exit 1
fi
echo "  dev database matches the migrations"
