#!/bin/sh
# The browser pass over the dev UI (container dida-ui, vite dev): findings by route
# in tests/browser/out/findings.<locale>.json.
#
#   sh tests/browser/run.sh [route ...]     LOCALE=hr|en  WIDTH=1440  SHOTS=1
set -eu

here=$(cd "$(dirname "$0")" && pwd)
root=$(cd "$here/../.." && pwd)
image=mcr.microsoft.com/playwright:v1.64.1-noble
version=1.64.1

if [ "$#" -gt 0 ]; then
  routes=$(printf '%s,' "$@")
else
  # Every page the UI has; a route with a parameter has no address of its own.
  routes=$(cd "$root/ui/src/routes" && find . -name '+page.svelte' ! -path '*\[*' \
    | sed -e 's|^\.||' -e 's|/+page\.svelte$||' | sort | tr '\n' ',')
fi

[ -s "$root/.demo-pass" ] || { echo "browser pass: $root/.demo-pass is missing or empty" >&2; exit 1; }

mkdir -p "$here/.deps" "$here/out"
docker run --rm --name dida-browser-pass --network container:dida-ui \
  --user "$(id -u):$(id -g)" -e HOME=/tmp \
  -v "$here:/work" -v "$root/.demo-pass:/pass:ro" \
  -e ROUTES="$routes" -e LOCALE="${LOCALE:-hr}" -e WIDTH="${WIDTH:-1440}" -e SHOTS="${SHOTS:-}" \
  -w /work "$image" sh -c "
    [ -f /work/.deps/node_modules/playwright/package.json ] || npm install --silent --no-save --prefix /work/.deps playwright@$version
    node /work/pass.mjs"
