# Update planner image (read-only planning MCP). Build check only; never published from here.
# Hash-pinned MCP SDK lock; no unpinned resolution, no bridge code.
ARG VERIFIED_PYTHON_BASE
FROM ${VERIFIED_PYTHON_BASE}
WORKDIR /opt/update-planner
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
COPY tools/update_planner /opt/update-planner/tools/update_planner
COPY tools/private_update_preflight.py tools/private_release_candidate.py /opt/update-planner/tools/
COPY deploy/unraid-mcp/requirements.docker-only.lock /tmp/requirements.lock
RUN python -m pip download --only-binary=:all: --require-hashes \
      --dest /tmp/wheelhouse -r /tmp/requirements.lock \
 && python -m pip install --no-index --find-links=/tmp/wheelhouse \
      --only-binary=:all: --require-hashes -r /tmp/requirements.lock \
 && python -m compileall -q /opt/update-planner/tools \
 && rm -rf /tmp/wheelhouse /root/.cache/pip
USER 10001:10001
CMD ["python", "-m", "tools.update_planner.server"]
