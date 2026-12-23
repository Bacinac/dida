# Runner of the pre-push gate on the gate host (scripts/pre-push-tests.sh). The
# gate's images write into the mounted tree as uid 1000, so the tree there belongs
# to uid 1000 and the gate runs as that uid, whatever the ssh user's uid is.
FROM debian:trixie-slim
RUN apt-get update && apt-get install -y --no-install-recommends git ca-certificates \
  && rm -rf /var/lib/apt/lists/*
COPY --from=docker:29-cli /usr/local/bin/docker /usr/local/bin/docker
COPY --from=docker:29-cli /usr/local/libexec/docker/cli-plugins /usr/local/libexec/docker/cli-plugins
RUN useradd -u 1000 -m gate
USER gate
