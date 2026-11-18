"""Run once inside the Home Assistant app ``mcp_app_executor`` and exit.

Options (/data/options.json, set by the owner in the app's configuration tab):
  action          check | install | rollback | abandon | resolve | status
  version, source_commit, digest   the owner's pin (check/install); the pin is the approval
  operation_id    the transaction to roll back, abandon or resolve (rollback/abandon/resolve)
  bridge_url      http://<host>:<port> of the bridge forwarder (check/install)
  bridge_token    bearer for the bridge, never printed

Options stay set after a run. Replays are harmless by design: install refuses
once the pinned version is installed, a finished rollback/abandon does nothing.
The Supervisor token comes from the app environment (SUPERVISOR_TOKEN) and is
never printed or written. One JSON line is printed; values echoed back come only
from fixed sets or validated identifiers.
"""
from __future__ import annotations

import json
import os
import re
import sys

from tools.ha_executor.client import BridgeClient
from tools.ha_executor.core import ExecutorError
from .coordinator import Coordinator
from .core import PROJECT, Pin
from .supervisor import SupervisorClient

ACTIONS = ("check", "install", "rollback", "abandon", "resolve", "status")
OPTION_KEYS = {"action", "version", "source_commit", "digest", "operation_id", "bridge_url", "bridge_token"}
OPERATION = re.compile(r"[0-9a-f]{32}\Z")


def load_options(path):
    try:
        with open(path, encoding="utf-8") as handle:
            options = json.loads(handle.read(65536))
    except (OSError, ValueError):
        raise ExecutorError("options_unreadable") from None
    if (type(options) is not dict or set(options) != OPTION_KEYS
            or any(type(value) is not str for value in options.values())
            or options["action"] not in ACTIONS):
        raise ExecutorError("options_invalid")
    return options


def run(options, *, supervisor_token, bridge_factory=None, coordinator_factory=None):
    bridge_factory = bridge_factory or BridgeClient
    coordinator_factory = coordinator_factory or Coordinator
    coordinator = coordinator_factory(SupervisorClient(supervisor_token, timeout=60))
    action = options["action"]
    if action == "status":
        return coordinator.status()
    if action in ("rollback", "abandon", "resolve"):
        if not OPERATION.fullmatch(options["operation_id"]):
            raise ExecutorError("operation_unknown")
        # Setting the action and operation id in the options is the owner's approval.
        if action == "rollback":
            return coordinator.rollback(options["operation_id"], approved=True)
        if action == "resolve":
            return coordinator.resolve(options["operation_id"], approved=True)
        return coordinator.abandon(options["operation_id"], approved=True)
    pin = Pin(options["version"], options["source_commit"], options["digest"])
    bridge = bridge_factory(options["bridge_url"], options["bridge_token"])
    candidate = bridge.candidate(PROJECT)
    archive = bridge.artifact(PROJECT, pin.version)
    if action == "check":
        return coordinator.check(candidate, archive, pin)
    return coordinator.install(candidate, archive, pin, approved=True)


_ECHO = {"result", "reason", "phase", "operation_id", "backup_id", "previous_version",
         "restored_version", "installed_version", "state", "slug_folders", "active_operation",
         "stopped", "active"}


def main():
    output = {"executor_schema": 1}
    try:
        options = load_options(os.environ.get("EXECUTOR_OPTIONS_FILE", "/data/options.json"))
        output["action"] = options["action"]
        result = run(options, supervisor_token=os.environ.get("SUPERVISOR_TOKEN", ""))
        output.update({key: value for key, value in result.items() if key in _ECHO})
        result = output.get("result")
        if result in ("IDENTICAL", "DIFFERENT", "INSTALLED", "ROLLED_BACK", "ABANDONED", "IDLE"):
            code = 0
        elif result in ("PENDING", "UNKNOWN"):
            code = 2   # unresolved: rerun later, nothing is resubmitted
        else:
            code = 1   # STOPPED, JOB_FAILED, VERIFY_FAILED and anything else

    except ExecutorError as exc:
        output.update(result="FAILED", reason=exc.code)
        code = 1
    except Exception:  # noqa: BLE001 - never print internals or tokens
        output.update(result="FAILED", reason="internal_error")
        code = 1
    print(json.dumps(output, sort_keys=True), flush=True)
    return code


if __name__ == "__main__":
    sys.exit(main())
