# Built by .github/workflows/image.yml, which first copies parameters.py from custom_components/centrometal_local.
FROM python:3.14-alpine@sha256:fc403c2c50f4565c87acd31ec1c134cd3bbd7819a35f3018307515d7ed1f6c86
WORKDIR /app
COPY commands.py gateway.py parameters.py portal.py protocol.py session.py store.py /app/
LABEL org.opencontainers.image.title="Centrometal Local MQTT Protocol" \
      org.opencontainers.image.source="https://github.com/Internetrevizor/centrometal-local-mqtt" \
      org.opencontainers.image.licenses="Apache-2.0"
CMD ["python3", "-u", "/app/gateway.py", "--config", "/data/options.json"]
