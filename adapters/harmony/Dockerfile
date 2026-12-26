# Harmony adapter: thin layer on dida/base (which already has dida-core).
# hadolint ignore=DL3007
FROM dida/base:latest AS base

WORKDIR /app
COPY adapters/harmony/ ./adapters/harmony/
# The tile a notification on the remote's screen carries (dida_adapter_harmony.notify).
COPY ui/static/icon-192.png ./adapters/harmony/src/dida_adapter_harmony/icon.png
RUN uv pip install --python /opt/venv/bin/python ./adapters/harmony

CMD ["python", "-m", "dida_adapter_harmony"]
