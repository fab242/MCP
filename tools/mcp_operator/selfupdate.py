"""Replace the running ``mcp-operator`` with a new image (U8c).

``python -m tools.mcp_operator replace-self --image ghcr.io/fab242/mcp-release-bridge@sha256:…``

Started either by the operator itself as the one-shot helper ``mcp-operator-update``
(after an approved ``ops/unraid/state.json`` named a new operator image), or once by
hand. Recreates ``mcp-operator`` with its own previous configuration – only the image
changes – keeps the old one stopped as ``mcp-operator-prev`` and rolls back if the new
one does not run. Touches no other container. Prints one JSON line.
"""
from __future__ import annotations

import argparse
import json
import re
import time

from .docker import SELF, DockerClient, DockerError
from .state import Applier, StateError

_IMAGE = re.compile(r"ghcr\.io/fab242/mcp-release-bridge@sha256:[0-9a-f]{64}\Z")


def replace_self(docker, image: str, *, wait=time.sleep, grace_seconds=15, settle_seconds=10) -> dict:
    if not _IMAGE.fullmatch(image or ""):
        return {"result": "NOT_STARTED", "reason": "image must be ghcr.io/fab242/mcp-release-bridge@sha256:<digest>"}
    current = docker.inspect(SELF)
    if current is None:
        return {"result": "NOT_STARTED", "reason": "mcp-operator does not exist"}
    if current["Config"]["Image"] == image:
        return {"result": "UNCHANGED", "image": image}
    wait(grace_seconds)  # let the running operator record its apply before it is stopped
    applier = Applier(docker, None, wait=wait, settle_seconds=settle_seconds)
    undo = []
    try:
        applier._replace(SELF, image, undo)
    except (StateError, DockerError, OSError, KeyError, TypeError) as exc:
        applier._undo(undo)
        return {"result": "ROLLED_BACK", "reason": str(exc)[:200]}
    return {"result": "REPLACED", "image": image, "previous": SELF + "-prev"}


def main(argv) -> int:
    parser = argparse.ArgumentParser(prog="python -m tools.mcp_operator replace-self")
    parser.add_argument("--image", required=True)
    parser.add_argument("--now", action="store_true", help="skip the grace period (manual start)")
    args = parser.parse_args(argv)
    try:
        result = replace_self(DockerClient(allowed=frozenset({SELF})), args.image,
                              grace_seconds=0 if args.now else 15)
    except (DockerError, OSError) as exc:
        result = {"result": "NOT_STARTED", "reason": str(exc)[:200]}
    print(json.dumps(result, sort_keys=True), flush=True)
    return 0 if result["result"] in ("REPLACED", "UNCHANGED") else 1
