# One-shot HA update executor. Standard library only: no pip, no network at build time
# beyond the digest-pinned base image. Build context is the assembled app folder
# (this file, config.yaml and tools/ha_executor copied from one reviewed commit).
FROM python:3.12-slim-bookworm@sha256:935c3c5b12357a7e10caa9c1e6ca5692344d97cf229832ef584be2cec9fc03df
ARG BUILD_VERSION=0.1.0
LABEL io.hass.version="${BUILD_VERSION}" io.hass.type="app" io.hass.arch="aarch64|amd64"
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 EXECUTOR_CONFIG_ROOT=/config EXECUTOR_OPTIONS_FILE=/data/options.json
WORKDIR /app
COPY tools/ha_executor /app/tools/ha_executor
CMD ["python", "-m", "tools.ha_executor"]
