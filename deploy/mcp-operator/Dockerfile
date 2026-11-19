# mcp-operator (U8a, building block D): Git as control plane for the mcp-* services.
# Same verified base and hash-pinned bridge lock as the release bridge (requests, PyJWT,
# cryptography for the read-only GitHub App token). No git binary, no shell tools needed.
# Runs as root on purpose: it needs the Docker socket (allowlisted containers only) and
# must keep owner/mode of the bridge clients file. See docs/private-delivery/MCP_OPERATOR.md.
ARG VERIFIED_PYTHON_BASE
FROM ${VERIFIED_PYTHON_BASE}
WORKDIR /opt/mcp-operator
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
COPY bridge /opt/mcp-operator/bridge
COPY tools/ha_apps_store.py /opt/mcp-operator/tools/ha_apps_store.py
COPY tools/mcp_operator /opt/mcp-operator/tools/mcp_operator
COPY requirements-bridge.lock /tmp/requirements.lock
RUN python -m pip download --only-binary=:all: --require-hashes \
      --dest /tmp/wheelhouse -r /tmp/requirements.lock \
 && python -m pip install --no-index --find-links=/tmp/wheelhouse \
      --only-binary=:all: --require-hashes -r /tmp/requirements.lock \
 && python -m compileall -q /opt/mcp-operator \
 && rm -rf /tmp/wheelhouse /root/.cache/pip
EXPOSE 8767
CMD ["python", "-m", "tools.mcp_operator"]
