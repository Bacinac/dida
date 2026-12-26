# Samsung appliances adapter: thin layer on dida/base (smartthings-local for CoAP over DTLS).
# hadolint ignore=DL3007
FROM dida/base:latest AS base

WORKDIR /app
COPY adapters/samsung/ ./adapters/samsung/
RUN uv pip install --python /opt/venv/bin/python ./adapters/samsung

CMD ["python", "-m", "dida_adapter_samsung"]
