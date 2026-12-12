#!/usr/bin/env bash
# Start DIDA as the standby copy of an installation whose machine is down.
#
#     ./deploy/standby-start.sh
#
# The hypervisor runs this inside the copy right after starting it; nobody runs it
# on the installation's own machine. It writes the standby mark, brings the stack
# up and waits until DIDA has heard its own Zigbee and Matter, which is when
# commands pass. Exit 0 = the house runs from this copy.
#
# The mark lives in /run, a tmpfs: it is not on the disk that is replicated back,
# so after the return the installation boots in full mode with nothing to undo.
# A service that started before the mark existed is told by the api and starts
# again on its own; nothing here restarts or stops a container.
set -euo pipefail

ROOT=${DIDA_REPO:-$(cd "$(dirname "$0")/.." && pwd)}
MARK_DIR=/run/dida
OWNER=1000            # the `dida` user every image runs as (docker/base.Dockerfile)
WAIT_DOCKER_S=${DIDA_STANDBY_WAIT_DOCKER_S:-120}
WAIT_SETTLED_S=${DIDA_STANDBY_WAIT_SETTLED_S:-300}

die() { echo "FAILED: $*" >&2; exit 1; }

cd "$ROOT"
[ -f .env ] || die "no .env in $ROOT — this is not an installed DIDA"
[ "$(stat -f -c %T /run)" = tmpfs ] \
  || die "/run is not a tmpfs — the standby mark would be replicated back with the disk"

# The mark first: whatever starts from here on starts in standby.
mkdir -p "$MARK_DIR"
chown "$OWNER:$OWNER" "$MARK_DIR"
[ -e "$MARK_DIR/standby" ] || date -u +%Y-%m-%dT%H:%M:%SZ > "$MARK_DIR/standby"
echo "== standby mark written ($MARK_DIR/standby) =="

deadline=$(( $(date +%s) + WAIT_DOCKER_S ))
until docker info >/dev/null 2>&1; do
  [ "$(date +%s)" -lt "$deadline" ] || die "docker did not answer within ${WAIT_DOCKER_S}s"
  sleep 2
done

# The copy carries the images and containers of the installation; nothing is
# built or pulled here, and the machine may have no way out to fetch anything.
echo "== bringing the stack up =="
docker compose up -d --no-build --pull never

echo "== waiting for Zigbee and Matter to report (up to ${WAIT_SETTLED_S}s) =="
deadline=$(( $(date +%s) + WAIT_SETTLED_S ))
until [ -e "$MARK_DIR/settled" ]; do
  if [ "$(date +%s)" -ge "$deadline" ]; then
    docker compose ps --format '{{.Service}} {{.Status}}' | grep -v 'healthy' >&2 || true
    die "DIDA did not hear Zigbee and Matter within ${WAIT_SETTLED_S}s — commands stay held (docker logs dida-api | grep standby)"
  fi
  sleep 2
done
echo "== the house runs from standby: commands pass =="
