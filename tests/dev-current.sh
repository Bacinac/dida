#!/usr/bin/env sh
# The dev stack runs the code this gate passes.
#
# The suites import our packages from the working tree, so they go green whatever
# the containers run: on 22. 11. 2026 dev still ran engine, journal and most
# adapters from images of 17. 10. while three releases went out as "checked on
# dev", because the gate baked new images and nothing ever started them. So every
# image is baked here (cached; a no-op costs seconds), and every RUNNING service
# whose container differs from its image or compose definition is recreated and
# must come up healthy. Only running ones: a service stopped on this box is stopped
# on purpose (the dev Harmony adapter must not command the house's hub), and a bare
# `up -d` would start every profile in COMPOSE_PROFILES.
set -eu
ROOT="$(cd "$(dirname "$0")/.." && pwd -P)"
cd "$ROOT"

# Parallel sessions push from the same box; two `up`s recreating one container race
# on its name.
exec 9>"$(git rev-parse --git-common-dir)/dida-dev-current.lock"
flock 9

# Base first and on its own: every service image is FROM dida/base (core lives in
# it), and one parallel bake would build them on the base it found at the start.
echo "== images: bake base, then every service on it =="
docker compose --profile bases build base \
  || { echo "FAILED: dida/base build failed" >&2; exit 1; }
docker compose --profile "*" build \
  || { echo "FAILED: service image build failed" >&2; exit 1; }

echo "== dev stack runs the baked images =="
# Created counts as meant to run: it is what an interrupted recreate leaves, and
# skipping it once left 35 services down after a failed gate.
wanted() { docker compose ps -q --status running --status created; }
ids=$(wanted)
if [ -z "$ids" ]; then
  echo "  no running dida stack on this host"
  exit 0
fi
stack_dir=$(docker inspect -f '{{index .Config.Labels "com.docker.compose.project.working_dir"}}' "$(echo "$ids" | head -1)")
if [ "$(cd "$stack_dir" && pwd -P)" != "$ROOT" ]; then
  echo "  the running stack belongs to $stack_dir, not this checkout — left as it is"
  exit 0
fi

# Compose labels a container with the platform manifest it was created from; the
# container's own .Image is, under the containerd image store, sometimes the index
# and sometimes the config digest, so it cannot be compared with the tag.
local_services() {
  wanted | xargs docker inspect -f '{{index .Config.Labels "com.docker.compose.service"}} {{.Config.Image}} {{index .Config.Labels "com.docker.compose.image"}}' \
    | awk '$2 ~ /^dida\//'
}
PLATFORM=$(docker version -f '{{.Server.Os}}/{{.Server.Arch}}')

services=$(local_services | awk '{print $1}' | sort -u | tr '\n' ' ')
# The lock covers gates only; a session's own `up -d <svc>` can still recreate the
# same container at the same moment. Compose then leaves never-started containers
# renamed `<id>_dida-<svc>` behind, and every later `up` trips over their names
# (measured: seven core services left down), so those go before the one retry.
up() { echo "$services" | xargs docker compose up -d --no-build --no-deps --wait --wait-timeout 240; }
leftovers() {
  docker ps -a --filter "label=com.docker.compose.project=dida" --filter status=created --format '{{.ID}} {{.Names}}' \
    | awk '$2 ~ /^[0-9a-f]{12}_/ {print $1}'
}
retry() {
  echo "  up failed once — clearing interrupted recreates and retrying"
  stray=$(leftovers)
  [ -z "$stray" ] || echo "$stray" | xargs docker rm >/dev/null
  up
}
up || retry \
  || { echo "FAILED: the dev stack did not come up healthy on the baked images" >&2; exit 1; }

local_services | {
  stale=""
  while read -r svc image created_from; do
    [ "$created_from" = "$(docker image inspect --platform "$PLATFORM" -f '{{.Descriptor.Digest}}' "$image")" ] \
      || stale="$stale $svc"
  done
  [ -z "$stale" ] || { echo "FAILED: still on an older image than the baked one:$stale" >&2; exit 1; }
}

# The dev UI serves the bind-mounted source on the node_modules baked into its
# image next to the lockfile it was built from: that lockfile has to be this one,
# and the tree has to be what it pins.
ui=$(docker compose ps -q --status running ui)
if [ -n "$ui" ]; then
  docker exec "$ui" cat /app/package-lock.json | cmp -s - ui/package-lock.json \
    || { echo "FAILED: dida-ui was built from another package-lock.json than ui/package-lock.json" >&2; exit 1; }
  docker exec -i "$ui" node - /app < tests/npm-tree.mjs \
    || { echo "FAILED: dida-ui runs a node_modules tree other than its package-lock.json pins" >&2; exit 1; }
fi
echo "  $(echo "$services" | wc -w) services on the baked images"
