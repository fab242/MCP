"""Offline static review of the planner and bridge Dockerfiles; no Docker, no network."""
from __future__ import annotations

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BASE = "python:3.12-slim-bookworm@sha256:935c3c5b12357a7e10caa9c1e6ca5692344d97cf229832ef584be2cec9fc03df"

SPECS = {
    "deploy/update-planner/Dockerfile": {
        "lock": "deploy/unraid-mcp/requirements.docker-only.lock",
        "copies": {
            "tools/update_planner",
            "tools/private_update_preflight.py tools/private_release_candidate.py",
            "deploy/unraid-mcp/requirements.docker-only.lock",
        },
        "cmd": '["python", "-m", "tools.update_planner.server"]',
        "env": set(),
    },
    "deploy/release-bridge/Dockerfile": {
        "lock": "requirements-bridge.lock",
        "copies": {
            "bridge",
            "tools/private_release_candidate.py",
            "tools/bridge_forwarder",
            "tools/ha_apps_store.py",
            "tools/mcp_operator",
            "schemas/release-manifest-v1.schema.json",
            "requirements-bridge.lock",
        },
        "cmd": '["python", "-m", "bridge"]',
        "env": {"HOME=/tmp/home"},
    },
}
FORBIDDEN = re.compile(r"(^|\s)(ADD|EXPOSE|VOLUME)\s|curl|wget|--no-verify|--trusted-host|"
                       r"--index-url|--extra-index-url|--no-deps|git\+|token|secret|password",
                       re.IGNORECASE)


class DockerfileError(ValueError):
    pass


def review(path: str, text: str) -> None:
    spec = SPECS[path]
    lines = [l.rstrip() for l in text.splitlines()]
    code = [l for l in lines if l and not l.lstrip().startswith("#")]
    joined = "\n".join(code)
    if FORBIDDEN.search(joined):
        raise DockerfileError("Forbidden instruction or keyword")
    if code[0] != "ARG VERIFIED_PYTHON_BASE" or code[1] != "FROM ${VERIFIED_PYTHON_BASE}":
        raise DockerfileError("Base must come only from the pinned build argument")
    if sum(1 for l in code if l.startswith("FROM ")) != 1:
        raise DockerfileError("Single stage required")
    copies = set()
    for l in code:
        if l.startswith("COPY "):
            parts = l.split()[1:]
            if any(p.startswith("--") for p in parts):
                raise DockerfileError("COPY flags not allowed")
            if len(parts) < 2 or parts[-1].startswith("/tmp/") is False and "/opt/" not in parts[-1]:
                raise DockerfileError("Unexpected COPY destination")
            copies.add(" ".join(parts[:-1]))
    if copies != spec["copies"]:
        raise DockerfileError("COPY set differs from reviewed list")
    if "--no-index" not in joined or joined.count("-r /tmp/requirements.lock") != 2:
        raise DockerfileError("Hash-pinned offline install required")
    if joined.count("--require-hashes") != 2 or joined.count("--only-binary=:all:") != 2:
        raise DockerfileError("Both download and install must be hash-pinned and binary-only")
    if "COPY " + spec["lock"] + " /tmp/requirements.lock" not in joined:
        raise DockerfileError("Wrong lock file for this image")
    if "USER 10001:10001" not in code or code[-2] != "USER 10001:10001":
        raise DockerfileError("Must run as 10001:10001 before CMD")
    if code[-1] != "CMD " + spec["cmd"]:
        raise DockerfileError("Unexpected command")
    envs = " ".join(l for l in code if l.startswith("ENV ")).split()
    for item in spec["env"]:
        if item not in envs:
            raise DockerfileError("Missing required ENV " + item)


def main() -> int:
    for path in SPECS:
        review(path, (ROOT / path).read_text(encoding="utf-8"))
    print("Planner and bridge Dockerfiles match the reviewed static contract")
    return 0


if __name__ == "__main__":
    sys.exit(main())
