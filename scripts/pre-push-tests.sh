#!/usr/bin/env sh
# Local CI gate — invoked by scripts/git-hooks/pre-push. Blocks the push (non-zero
# exit) on any failure. Replaces the GitHub Actions workflow: same checks, no external
# dependency.
#
# The suite (tests/run.sh) runs on the gate host, which has the capacity dev lacks:
# the working tree as git would ship it, uncommitted changes, .git and the submodules
# included, replaces the tree there whole, the two file lists must match, and the
# gate runs from the runner image of tests/gate/Dockerfile. Meanwhile this box runs
# the two stages that look at dev itself (tests/dev-current.sh, tests/dev-schema.sh);
# on the gate host both skip themselves. An unreachable gate host blocks the push:
# nothing falls back to running the suite here. Escape hatches:
#   DIDA_SKIP_TESTS=1 git push      # skip this gate once
#   git push --no-verify            # skip ALL pre-push hooks
set -eu
ROOT="$(git rev-parse --show-toplevel)"
cd "$ROOT"
GATE_HOST=sx50
# The gate host keeps the same paths: run.sh reads dida-remote from ../dida-remote.
GATE_TREE=/mnt/docker/dida
GATE_REMOTE=/mnt/docker/dida-remote
DIDA_REMOTE="${DIDA_REMOTE_REPO:-$ROOT/../dida-remote}"

# Fresh clone / non-dev machine: nothing built to test against → skip, don't block.
if ! docker image inspect dida/base:latest >/dev/null 2>&1; then
  echo "pre-push: dida images not built locally — skipping test gate"
  exit 0
fi
[ -d "$ROOT/.git" ] || { echo "✗ pre-push: $ROOT/.git is not a directory (worktree?) — push from the main checkout" >&2; exit 1; }

echo "── pre-push: gate on $GATE_HOST ──"
SSH="ssh -o BatchMode=yes -o ConnectTimeout=10 -o ServerAliveInterval=30"
$SSH -n "$GATE_HOST" true || { echo "✗ pre-push: $GATE_HOST is unreachable — push blocked (DIDA_SKIP_TESTS=1 skips the gate once)" >&2; exit 1; }
RUNNER="docker run --rm -i -v $GATE_TREE:$GATE_TREE -v $GATE_REMOTE:$GATE_REMOTE -w $GATE_TREE dida-gate:local"
$SSH "$GATE_HOST" "docker build -q -t dida-gate:local - >/dev/null" < "$ROOT/tests/gate/Dockerfile" \
  || { echo "✗ pre-push: building the gate runner on $GATE_HOST failed" >&2; exit 1; }

# The flock on the gate host serialises pushes: they share one tree and one set of
# image tags there.
LOCK="exec 9>/tmp/dida-gate.lock; flock 9"
want=$(git -C "$DIDA_REMOTE" rev-parse -q --verify origin/main 2>/dev/null || true)
have=$($SSH -n "$GATE_HOST" "$RUNNER git -C $GATE_REMOTE rev-parse -q --verify origin/main" 2>/dev/null || true)
if [ -n "$want" ] && [ "$want" != "$have" ]; then
  echo "  dida-remote origin/main → $GATE_HOST"
  tar -C "$DIDA_REMOTE" -cf - .git \
    | $SSH "$GATE_HOST" "$LOCK; $RUNNER sh -c 'cd $GATE_REMOTE && rm -rf .git && tar -x'" \
    || { echo "✗ pre-push: sending dida-remote to $GATE_HOST failed" >&2; exit 1; }
fi

TMP=$(mktemp -d)
trap 'rm -rf "$TMP"' EXIT
git ls-files -z --cached --others --exclude-standard > "$TMP/files"
FP=$({ git rev-parse HEAD; cat "$TMP/files"; } | sha256sum | cut -d' ' -f1)

# Runs on the gate host under the lock: drop what the last tree shipped (a file
# deleted here would otherwise stay there), unpack this one, prove the file lists
# equal, then run the gate and stream its log. A dropped ssh ends `docker logs` and
# the EXIT trap stops the run.
REMOTE=$(cat <<SCRIPT
set -eu
$LOCK
if [ -n "\$(docker ps -q --filter name=^dida-gate-run\$)" ]; then
  echo "✗ dida-gate-run already runs on $GATE_HOST outside this hook" >&2; exit 1
fi
docker rm dida-gate-run >/dev/null 2>&1 || true
$RUNNER sh -c 'git ls-files -z --cached --others --exclude-standard 2>/dev/null | xargs -0 -r rm -rf --; rm -rf .git; tar -xp'
got=\$($RUNNER sh -c '{ git rev-parse HEAD; git ls-files -z --cached --others --exclude-standard; } | sha256sum | cut -d" " -f1')
[ "\$got" = "\$1" ] || { echo "✗ the tree on $GATE_HOST lists other files than the pushed one" >&2; exit 1; }
docker run -d --name dida-gate-run --init --group-add "\$(stat -c %g /var/run/docker.sock)" \
  -v /var/run/docker.sock:/var/run/docker.sock -v $GATE_TREE:$GATE_TREE -v $GATE_REMOTE:$GATE_REMOTE:ro \
  -w $GATE_TREE dida-gate:local sh tests/run.sh >/dev/null
trap 'docker stop -t 30 dida-gate-run >/dev/null 2>&1' EXIT
docker logs -f dida-gate-run 2>&1
trap - EXIT
exit "\$(docker wait dida-gate-run)"
SCRIPT
)
B64=$(printf '%s\n' "$REMOTE" | base64 -w0)
printf '.git\0' >> "$TMP/files"

( if tar -C "$ROOT" --null --ignore-failed-read -T "$TMP/files" -cf - 2>/dev/null \
    | $SSH "$GATE_HOST" "sh -c \"\$(echo $B64 | base64 -d)\" gate $FP"
  then echo 0 > "$TMP/rc"; else echo $? > "$TMP/rc"; fi ) 2>&1 | sed -u "s/^/[$GATE_HOST] /" &

dev=0
{ sh tests/dev-current.sh && sh tests/dev-schema.sh; } || dev=$?
wait
gate=$(cat "$TMP/rc" 2>/dev/null || echo 1)
[ "$dev" = 0 ] || echo "✗ pre-push: the dev stages failed" >&2
[ "$gate" = 0 ] || echo "✗ pre-push: the gate on $GATE_HOST failed (exit $gate)" >&2
[ "$dev" = 0 ] && [ "$gate" = 0 ] || exit 1
echo "✓ pre-push checks passed"
