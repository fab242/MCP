# Release bridge image (signed release verification, loopback only). Build check only.
# Hash-pinned bridge lock incl. sigstore; trust root = embedded in the pinned sigstore wheel.
# Read-only rootfs: sigstore --offline copies its embedded trust root into HOME, so HOME
# must be a writable tmpfs path at run time (docker run --tmpfs /tmp:rw,noexec,nosuid,size=300m).
ARG VERIFIED_PYTHON_BASE
FROM ${VERIFIED_PYTHON_BASE}
WORKDIR /opt/release-bridge
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 HOME=/tmp/home XDG_DATA_HOME=/tmp/home/.local/share XDG_CACHE_HOME=/tmp/home/.cache
COPY bridge /opt/release-bridge/bridge
COPY tools/private_release_candidate.py /opt/release-bridge/tools/private_release_candidate.py
# Same image also runs the LAN forwarder (python -m tools.bridge_forwarder), so one
# digest covers both and the operator service can update them together (U8a).
COPY tools/bridge_forwarder /opt/release-bridge/tools/bridge_forwarder
# ... and the Unraid operator service (U8a, D): docker run --user 0 ... python -m tools.mcp_operator
COPY tools/ha_apps_store.py /opt/release-bridge/tools/ha_apps_store.py
COPY tools/mcp_operator /opt/release-bridge/tools/mcp_operator
COPY schemas/release-manifest-v1.schema.json /opt/release-bridge/schemas/release-manifest-v1.schema.json
COPY requirements-bridge.lock /tmp/requirements.lock
RUN python -m pip download --only-binary=:all: --require-hashes \
      --dest /tmp/wheelhouse -r /tmp/requirements.lock \
 && python -m pip install --no-index --find-links=/tmp/wheelhouse \
      --only-binary=:all: --require-hashes -r /tmp/requirements.lock \
 && python -m compileall -q /opt/release-bridge/bridge /opt/release-bridge/tools \
 && rm -rf /tmp/wheelhouse /root/.cache/pip
USER 10001:10001
CMD ["python", "-m", "bridge"]
