#!/usr/bin/env bash
# Daily demo refresh: pull today's house from production, anonymise it, publish.
#
# Without this the public demo shows the same sensor readings forever. Run from
# cron on the dev host:
#
#   30 4 * * *  /mnt/docker/dida/deploy/demo-daily.sh >> /mnt/docker/dida/state/demo-daily.log 2>&1
#
# Credentials come from files, not from the cron line: ./.demo-pass (dev admin,
# for the recorder) and ./.cf-token (Cloudflare Pages). Both are 0600 and
# gitignored.
#
# Two independent safety nets, both fail CLOSED: refresh-demo-data.py verifies
# the anonymised database, and deploy/demo.sh verifies the recorded fixtures.
# If production ever grows a name or place the rules don't know, nothing ships
# and yesterday's demo stays up — the correct failure.
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"

# A failure here once went unseen for 56 days: the log is read by no one. So every
# run ends with a push to the Uptime Kuma monitor "Dev-DIDA-Demo" on mlaka, `up` or
# `down` with the exit code; a run that never happens at all trips its 30 h window.
# The push URL carries the monitor's token, so it lives in a gitignored file.
KUMA_URL_FILE="${DIDA_DEMO_KUMA_URL_FILE:-$ROOT/.kuma-demo-url}"
report() {
    local rc=$?
    local q="status=up&msg=OK"
    [[ "$rc" == 0 ]] || q="status=down&msg=demo-daily+exit+$rc"
    if [[ -s "$KUMA_URL_FILE" ]]; then
        curl -fsS -m 10 --retry 5 -o /dev/null "$(tr -d ' \t\n\r' < "$KUMA_URL_FILE")?$q" \
            || echo "Uptime Kuma push failed" >&2
    else
        echo "no Uptime Kuma push URL at $KUMA_URL_FILE: this run reports to no one" >&2
    fi
    exit "$rc"
}
trap report EXIT

echo "=== demo refresh $(date -Is) ==="
python3 scripts/refresh-demo-data.py
./deploy/demo.sh
echo "=== done $(date -Is) ==="
