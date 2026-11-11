"""Run once: read the owner's options, act, print one JSON result line, exit.

Options (Home Assistant app options, /data/options.json):
  action         check | install | rollback
  project        key of core.TARGETS
  version, source_commit, digest   the owner's pin (not needed for rollback)
  bridge_url     http://<host>:<port> of the bridge forwarder
  bridge_token   bearer for the bridge (never printed)

Nothing is restarted here; the owner restarts Home Assistant afterwards.
"""
from __future__ import annotations

import json
import os
import sys

from . import core
from .client import BridgeClient
from .core import ExecutorError, Pin

OPTION_KEYS = {"action", "project", "version", "source_commit", "digest",
               "bridge_url", "bridge_token"}


def load_options(path: str) -> dict:
    try:
        with open(path, encoding="utf-8") as handle:
            options = json.loads(handle.read(65536))
    except (OSError, ValueError):
        raise ExecutorError("options_unreadable") from None
    if type(options) is not dict or set(options) != OPTION_KEYS:
        raise ExecutorError("options_invalid")
    if any(type(v) is not str for v in options.values()):
        raise ExecutorError("options_invalid")
    return options


def read_host_version(config_root: str) -> str:
    path = os.path.join(config_root, ".HA_VERSION")
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, encoding="utf-8") as handle:
            return handle.read(64).strip()
    except (OSError, ValueError):
        raise ExecutorError("host_version_invalid") from None


def run(options: dict, config_root: str, *, client_factory=BridgeClient) -> dict:
    action = options["action"]
    if action not in ("check", "install", "rollback"):
        raise ExecutorError("options_invalid")
    if action == "rollback":
        if options["project"] not in core.TARGETS:
            raise ExecutorError("invalid_pin")
        return dict(core.rollback(config_root, options["project"]), restart_required=True)
    pin = Pin(options["project"], options["version"], options["source_commit"], options["digest"])
    client = client_factory(options["bridge_url"], options["bridge_token"])
    core.check_candidate(client.candidate(pin.project_id), pin, read_host_version(config_root))
    files = core.verify_archive(client.artifact(pin.project_id, pin.version), pin)
    if action == "check":
        difference = core.inspect(config_root, pin, files)
        return {"result": "IDENTICAL" if difference["identical"] else "DIFFERENT",
                "changed": difference["changed"], "added": difference["added"],
                "removed": difference["removed"], "files": len(files)}
    outcome = core.install(config_root, pin, files)
    # Always after a change: the candidate's own flag travels unauthenticated over the LAN.
    outcome["restart_required"] = outcome["result"] == "INSTALLED"
    return outcome


def main(argv=None) -> int:
    options_path = os.environ.get("EXECUTOR_OPTIONS_FILE", "/data/options.json")
    config_root = os.environ.get("EXECUTOR_CONFIG_ROOT", "/config")
    base = {"executor_schema": 1}
    try:
        options = load_options(options_path)
        # Echo only values from fixed sets, so a secret typed into the wrong field is never printed.
        if options["action"] in ("check", "install", "rollback"):
            base["action"] = options["action"]
        if options["project"] in core.TARGETS:
            base["project"] = options["project"]
        base.update(run(options, config_root))
        code = 0
    except ExecutorError as exc:
        base.update(result="FAILED", reason=exc.code)
        code = 1
    except Exception:  # noqa: BLE001 - never print internals or the token
        base.update(result="FAILED", reason="internal_error")
        code = 1
    print(json.dumps(base, sort_keys=True), flush=True)
    return code


if __name__ == "__main__":
    sys.exit(main())
