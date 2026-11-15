"""Run once: parse the owner's arguments, act, print one JSON result line, exit.

  python -m tools.unraid_executor check|install \
      --project P --version X.Y.Z --source-commit <40 hex> --digest sha256:<64 hex>
  python -m tools.unraid_executor rollback --project P

The pin is typed by the owner on the terminal that starts this container; it is the approval.
check/install also need EXECUTOR_BRIDGE_URL (http://host:port) and the bridge bearer in a
read-only mounted file (EXECUTOR_BRIDGE_TOKEN_FILE). Nothing is printed except fixed codes.
"""
from __future__ import annotations

import json
import os
import sys

from . import compose, core
from .bridge import BridgeClient, read_token
from .dockerapi import DockerApi
from .errors import ExecutorError

ACTIONS = ("check", "install", "rollback")
_OPTIONS = {"--project": "project", "--version": "version",
            "--source-commit": "source_commit", "--digest": "digest"}


def parse_args(argv) -> tuple:
    if not argv or argv[0] not in ACTIONS or len(argv) % 2 != 1:
        raise ExecutorError("options_invalid")
    values = {}
    for flag, value in zip(argv[1::2], argv[2::2]):
        key = _OPTIONS.get(flag)
        if key is None or key in values or type(value) is not str:
            raise ExecutorError("options_invalid")
        values[key] = value
    needed = {"project"} if argv[0] == "rollback" else set(_OPTIONS.values())
    if set(values) != needed:
        raise ExecutorError("options_invalid")
    return argv[0], values


def build_context(env=os.environ) -> core.Context:
    return core.Context(
        docker=None, state_root=env.get("EXECUTOR_STATE_ROOT", "/state"),
        data_dir=env.get("EXECUTOR_DATA_DIR", "/target/data"),
        template_file=env.get("EXECUTOR_TEMPLATE_FILE", "/target/template.xml"),
        unraid_version_file=env.get("EXECUTOR_UNRAID_VERSION_FILE", "/target/unraid-version"))


def run(action: str, values: dict, ctx: core.Context, *, env=os.environ, client_factory=BridgeClient) -> dict:
    project = values["project"]
    if project not in core.TARGETS:
        raise ExecutorError("invalid_pin")
    target = core.TARGETS[project]
    socket_path = env.get("EXECUTOR_DOCKER_SOCKET", "/var/run/docker.sock")
    if ctx.docker is None:
        execs = compose.exec_table(target) if target.deploy == "compose" else None
        ctx.docker = DockerApi(socket_path, containers=target.names, image_repo=target.image, execs=execs)
    if target.deploy == "compose" and ctx.compose is None:
        ctx.compose = compose.subprocess_runner(
            env.get("EXECUTOR_COMPOSE_BIN", "/usr/local/bin/docker-compose"), socket_path)
    if action == "rollback":
        return dict(core.rollback(ctx, project), restart_required=False)
    pin = core.Pin(project, values["version"], values["source_commit"], values["digest"])
    token = read_token(env.get("EXECUTOR_BRIDGE_TOKEN_FILE", "/run/secrets/bridge_token"))
    client = client_factory(env.get("EXECUTOR_BRIDGE_URL", ""), token)
    core.check_candidate(client.candidate(project), pin, core.read_unraid_version(ctx.unraid_version_file))
    if action == "check":
        return core.check(ctx, pin)
    return core.install(ctx, pin)


def main(argv=None, *, env=os.environ, ctx=None, client_factory=BridgeClient) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    base = {"executor_schema": 1}
    try:
        action, values = parse_args(argv)
        base["action"] = action
        if values["project"] in core.TARGETS:  # echo only values from fixed sets
            base["project"] = values["project"]
        base.update(run(action, values, ctx or build_context(env), env=env, client_factory=client_factory))
        code = 0
    except ExecutorError as exc:
        base.update(result="FAILED", reason=exc.code)
        code = 1
    except Exception:  # noqa: BLE001 - never print internals
        base.update(result="FAILED", reason="internal_error")
        code = 1
    print(json.dumps(base, sort_keys=True), flush=True)
    return code


if __name__ == "__main__":
    sys.exit(main())
