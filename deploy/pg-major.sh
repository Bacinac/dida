#!/usr/bin/env bash
# Move the database to a new Postgres MAJOR. Run it from the repo root (or with
# DIDA_REPO set) once the checkout's compose file names the new image and while the
# OLD postgres container is still running:
#
#     ./deploy/pg-major.sh <dump-dir>
#
# `upgrade.sh` calls it after the build and before `up`; on the dev host it runs on
# its own against the dev stack. When the running major already equals the one the
# compose file names it does nothing.
#
# Postgres refuses a data directory written by another major, so the data moves by
# dump and restore: every other service stops (nothing writes past the dump), the
# running server dumps itself, the new image initdb's a fresh directory and the dump
# goes in. The old directory is never written to, which is what makes the way back
# a plain `up` of the previous compose file. Roles are not in a dump; the keys
# service provisions them afterwards, with ownership and the narrow grants, as it
# does on every `up`.
#
# Exits non-zero on any failure after the old server has stopped; the caller then
# brings the previous stack back.
set -euo pipefail

ROOT=${DIDA_REPO:-$(cd "$(dirname "$0")/.." && pwd)}
cd "$ROOT"
DUMP_DIR=${1:?usage: pg-major.sh <dump-dir>}

env_read() { grep -E "^$1=" .env 2>/dev/null | tail -1 | cut -d= -f2- | tr -d '"'; }
PG_USER=$(env_read POSTGRES_USER); PG_USER=${PG_USER:-dida}
PG_DB=$(env_read POSTGRES_DB);     PG_DB=${PG_DB:-dida}

if ! grep -qx postgres < <(docker compose ps --status running --format '{{.Service}}'); then
  echo "FAILED: postgres is not running — cannot read the current major" >&2
  exit 1
fi
CUR=$(docker compose exec -T postgres sh -c 'echo "$PG_MAJOR"')
NEW=$(docker compose run --rm --no-deps -T --entrypoint sh postgres -c 'echo "$PG_MAJOR"')
case "$CUR$NEW" in *[!0-9]*|"") echo "FAILED: cannot read the Postgres majors (running '$CUR', compose '$NEW')" >&2; exit 1 ;; *) ;; esac
if [ "$CUR" -eq "$NEW" ]; then
  echo "postgres stays on $CUR"
  exit 0
fi
if [ "$NEW" -lt "$CUR" ]; then
  echo "FAILED: the compose file names Postgres $NEW, older than the running $CUR" >&2
  exit 1
fi
echo "== moving the database from Postgres $CUR to $NEW =="

# Over TCP, never the socket: during initdb the entrypoint runs a temporary server on
# the socket only, and a restore into it dies when the entrypoint stops it.
psql_tcp() {
  docker compose exec -T postgres sh -c \
    'PGPASSWORD="$POSTGRES_PASSWORD" exec psql -h 127.0.0.1 -U "$POSTGRES_USER" -d "$POSTGRES_DB" -v ON_ERROR_STOP=1 -tA "$@"' \
    psql "$@"
}
# Exact rows of every table, as superuser (row security does not hide any): the
# restore is proven by the same fingerprint on both servers, never by a zero exit.
FINGERPRINT="SELECT string_agg(format('%s=%s', c.relname,
    (xpath('/row/n/text()', query_to_xml(format('SELECT count(*) AS n FROM public.%I', c.relname), false, true, '')))[1]::text),
    ',' ORDER BY c.relname)
  FROM pg_class c WHERE c.relnamespace = 'public'::regnamespace AND c.relkind IN ('r', 'p')"

others=$(docker compose ps --status running --format '{{.Service}}' | grep -vx postgres || true)
if [ -n "$others" ]; then
  echo "stopping every other service: ${others//$'\n'/ }"
  # shellcheck disable=SC2086
  docker compose stop $others
fi

mkdir -p "$DUMP_DIR"
DUMP="$DUMP_DIR/dida-$(date -u +%Y%m%dT%H%M%SZ)-pg$CUR.dump"
docker compose exec -T postgres pg_dump -U "$PG_USER" -d "$PG_DB" -Fc --no-owner --no-acl > "$DUMP" \
  || { echo "FAILED: pg_dump of Postgres $CUR (kept at $DUMP)" >&2; exit 1; }
docker compose exec -T postgres pg_restore -f /dev/null < "$DUMP" >/dev/null 2>&1 \
  || { echo "FAILED: the dump is not a readable archive (kept at $DUMP)" >&2; exit 1; }
before=$(psql_tcp -c "$FINGERPRINT")
case "$before" in *schema_migrations=[1-9]*) ;; *) echo "FAILED: Postgres $CUR shows no applied migrations — refusing to move an empty database" >&2; exit 1 ;; esac
echo "dump OK — $(numfmt --to=iec "$(stat -c %s "$DUMP")") at $DUMP"

docker compose stop postgres
# A directory of this major left by an earlier failed move holds nothing the dump
# does not; it is set aside, never booted.
stale=$(docker compose run --rm --no-deps -T --entrypoint sh postgres -c \
  'if [ -e "$PGDATA" ]; then s="$PGDATA.stale-$(date -u +%Y%m%dT%H%M%SZ)"; mv "$PGDATA" "$s" && echo "$s"; fi')
[ -z "$stale" ] || echo "set aside an earlier Postgres $NEW directory: $stale"

docker compose up -d --no-deps postgres
ready=0
for _ in $(seq 1 90); do
  if [ "$(psql_tcp -c 'SHOW server_version_num' 2>/dev/null | cut -c1-2)" = "$NEW" ]; then ready=1; break; fi
  sleep 2
done
[ "$ready" = 1 ] || { echo "FAILED: Postgres $NEW did not come up" >&2; exit 1; }

docker compose exec -T postgres sh -c \
  'PGPASSWORD="$POSTGRES_PASSWORD" exec pg_restore -h 127.0.0.1 -U "$POSTGRES_USER" -d "$POSTGRES_DB" --no-owner --no-acl --exit-on-error --single-transaction' \
  < "$DUMP" || { echo "FAILED: restore into Postgres $NEW (the dump is at $DUMP)" >&2; exit 1; }
after=$(psql_tcp -c "$FINGERPRINT")
if [ "$after" != "$before" ]; then
  echo "FAILED: Postgres $NEW does not hold the same rows as $CUR" >&2
  diff <(tr , '\n' <<< "$before") <(tr , '\n' <<< "$after") >&2 || true
  exit 1
fi
echo "restore OK — $(tr , '\n' <<< "$after" | wc -l) tables, same rows as Postgres $CUR"

docker compose run --rm --no-deps -T keys
echo "POSTGRES $NEW OK — the Postgres $CUR directory is left as it was"
