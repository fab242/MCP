"""Run once inside the Home Assistant app ``mcp_app_executor`` and exit.

Options (/data/options.json, set by the owner in the app's configuration tab):
  action          auto (default) | check | install | rollback | abandon | resolve | status
                  auto: for every target (targets.py) fetch the owner-approved job from the
                  bridge (ops/jobs/<project>.json in fab242/MCP, U8a) and act on it; projects
                  the bridge does not allow for this client are skipped; nothing has to be typed in
  target          sdui-ha (default) | ha-spotify-flex-app: the target of a manual action
  version, source_commit, digest   the owner's pin (check/install); the pin is the approval
  operation_id    the transaction to roll back, abandon or resolve (rollback/abandon/resolve)
  bridge_url      http://<host>:<port> of the bridge forwarder (check/install)
  bridge_token    bearer for the bridge, never printed; empty = use the executor's own
                  token from /data (created once), of which only the SHA-256 is printed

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
from tools.ha_executor.jobs import READ_ONLY_ACTIONS, JobLedger, self_token, validate_job
from . import core, targets
from .coordinator import Coordinator
from .core import Pin
from .supervisor import SupervisorClient

ACTIONS = ("auto", "check", "install", "rollback", "abandon", "resolve", "status")
JOB_ACTIONS = ("check", "install", "rollback", "abandon", "resolve", "status")
DATA_DIR = "/data"
OPTION_KEYS = {"action", "target", "version", "source_commit", "digest", "operation_id", "bridge_url", "bridge_token"}
OPERATION = re.compile(r"[0-9a-f]{32}\Z")


def load_options(path):
    try:
        with open(path, encoding="utf-8") as handle:
            options = json.loads(handle.read(65536))
    except (OSError, ValueError):
        raise ExecutorError("options_unreadable") from None
    if (type(options) is not dict or set(options) != OPTION_KEYS
            or any(type(value) is not str for value in options.values())
            or options["action"] not in ACTIONS or options["target"] not in targets.NAMES):
        raise ExecutorError("options_invalid")
    return options


def bridge_credentials(options, data_dir):
    """The owner's token if one is set, otherwise the executor's own (only its hash is shown)."""
    if options["bridge_token"]:
        return options["bridge_token"], {}
    token, fingerprint = self_token(data_dir)
    return token, {"bridge_client_sha256": fingerprint}


def run_auto(options, coordinator_factory, client, bridge_factory, data_dir):
    """Every target in a fixed order; one result entry per target that has a job."""
    token, extra = bridge_credentials(options, data_dir)
    jobs, refused = [], 0
    try:
        bridge = bridge_factory(options["bridge_url"], token)
    except ExecutorError as exc:
        return dict(extra, result="FAILED", reason=exc.code, jobs=[])
    for name in targets.NAMES:
        with targets.use(name):
            entry = {"project": name}
            try:
                found = bridge.job(core.PROJECT)
                if found is None:
                    continue
                entry.update(_run_job(found, coordinator_factory(client), bridge, data_dir))
            except ExecutorError as exc:
                if exc.code == "bridge_forbidden":
                    refused += 1  # this client is not allowed for that project
                    continue
                entry.update(result="FAILED", reason=exc.code)
            jobs.append(entry)
    results = [entry.get("result") for entry in jobs]
    if not jobs and refused == len(targets.NAMES):
        # Keep the fingerprint in the output: a not-yet-registered client is refused by
        # the bridge, and the owner needs exactly this hash to register it.
        return dict(extra, result="FAILED", reason="bridge_forbidden", jobs=[])
    if any(r in _FAILED for r in results):
        overall = "FAILED"
    elif any(r in ("PENDING", "UNKNOWN") for r in results):
        overall = "PENDING"
    else:
        overall = "AUTO_DONE" if jobs else "NO_JOB"
    return dict(extra, result=overall, jobs=jobs)


_FAILED = {"FAILED", "STOPPED", "JOB_FAILED", "VERIFY_FAILED"}


def _run_job(found, coordinator, bridge, data_dir):
    job = validate_job(found[0], core.PROJECT, JOB_ACTIONS)
    extra = {"job_id": job["job_id"]}
    ledger = JobLedger(data_dir)
    if job["action"] not in READ_ONLY_ACTIONS and ledger.done(job["job_id"]):
        return dict(extra, result="ALREADY_DONE")
    action = job["action"]
    if action == "status":
        result = coordinator.status()
    elif action in ("rollback", "abandon", "resolve"):
        if not OPERATION.fullmatch(job["operation_id"]):
            raise ExecutorError("operation_unknown")
        # The merged job file is the owner's approval of exactly this operation.
        result = getattr(coordinator, action)(job["operation_id"], approved=True)
    else:
        pin = Pin(job["version"], job["source_commit"], job["digest"])
        candidate = found[1]
        if type(candidate) is not dict:
            raise ExecutorError("candidate_invalid")
        archive = bridge.artifact(core.PROJECT, pin.version)
        if action == "check":
            result = coordinator.check(candidate, archive, pin)
        else:
            # install resumes an active transaction with the same pin (long app builds:
            # a PENDING run is simply started again; nothing is resubmitted).
            result = coordinator.install(candidate, archive, pin, approved=True)
    if action not in READ_ONLY_ACTIONS and result.get("result") not in ("PENDING", "UNKNOWN"):
        ledger.record(job["job_id"])
    return dict(result, **extra, job_action=action)


def run(options, *, supervisor_token, bridge_factory=None, coordinator_factory=None, data_dir=None):
    bridge_factory = bridge_factory or BridgeClient
    coordinator_factory = coordinator_factory or Coordinator
    client = SupervisorClient(supervisor_token, timeout=60)
    data_dir = data_dir or os.environ.get("EXECUTOR_DATA_DIR", DATA_DIR)
    if options["action"] == "auto":
        return run_auto(options, coordinator_factory, client, bridge_factory, data_dir)
    with targets.use(options["target"]):
        return _run_manual(options, coordinator_factory(client), bridge_factory, data_dir)


def _run_manual(options, coordinator, bridge_factory, data_dir):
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
    token, _extra = bridge_credentials(options, data_dir)
    bridge = bridge_factory(options["bridge_url"], token)
    candidate = bridge.candidate(core.PROJECT)
    archive = bridge.artifact(core.PROJECT, pin.version)
    if action == "check":
        return coordinator.check(candidate, archive, pin)
    return coordinator.install(candidate, archive, pin, approved=True)


_ECHO = {"result", "reason", "phase", "operation_id", "backup_id", "previous_version",
         "restored_version", "installed_version", "state", "slug_folders", "active_operation",
         "stopped", "active", "job_id", "job_action", "bridge_client_sha256"}
_JOB_ECHO = (_ECHO - {"bridge_client_sha256"}) | {"project"}


def main():
    output = {"executor_schema": 1}
    try:
        options = load_options(os.environ.get("EXECUTOR_OPTIONS_FILE", "/data/options.json"))
        output["action"] = options["action"]
        result = run(options, supervisor_token=os.environ.get("SUPERVISOR_TOKEN", ""))
        output.update({key: value for key, value in result.items() if key in _ECHO})
        if type(result.get("jobs")) is list:
            output["jobs"] = [{key: value for key, value in entry.items() if key in _JOB_ECHO}
                              for entry in result["jobs"]]
        result = output.get("result")
        if result in ("IDENTICAL", "DIFFERENT", "INSTALLED", "ROLLED_BACK", "ABANDONED", "IDLE",
                      "NO_JOB", "ALREADY_DONE", "ALREADY_INSTALLED", "AUTO_DONE"):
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
