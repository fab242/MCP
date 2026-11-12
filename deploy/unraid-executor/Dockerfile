# One-shot Unraid update executor. Standard library only: no pip, no network at build time
# beyond the digest-pinned base image. Build context is the repository root of one reviewed
# commit; only tools/unraid_executor is copied. Started by the owner with `docker run --rm`
# (see docs/private-delivery/UNRAID_EXECUTOR.md); it has no port and no daemon.
FROM python:3.12-slim-bookworm@sha256:935c3c5b12357a7e10caa9c1e6ca5692344d97cf229832ef584be2cec9fc03df
LABEL org.opencontainers.image.title="mcp-unraid-executor" \
      org.opencontainers.image.description="One-shot, owner-pinned Unraid container update executor"
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 \
    EXECUTOR_STATE_ROOT=/state EXECUTOR_DATA_DIR=/target/data \
    EXECUTOR_TEMPLATE_FILE=/target/template.xml EXECUTOR_UNRAID_VERSION_FILE=/target/unraid-version \
    EXECUTOR_BRIDGE_TOKEN_FILE=/run/secrets/bridge_token EXECUTOR_DOCKER_SOCKET=/var/run/docker.sock
WORKDIR /app
COPY tools/unraid_executor /app/tools/unraid_executor
ENTRYPOINT ["python", "-m", "tools.unraid_executor"]
