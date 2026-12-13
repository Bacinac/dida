#!/usr/bin/env bash
# Pulls every image the emergency install runs but does not build, so a takeover
# never waits on a registry. Our own dida/* images are built by a release, some by
# a service other than the one that runs them, so only the others are pulled.
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/../.."
for image in $(docker compose config --images | grep -v '^dida/' | sort -u); do
  docker pull -q "$image" >/dev/null || { echo "FAILED: $image, which a takeover needs, did not pull" >&2; exit 1; }
done
