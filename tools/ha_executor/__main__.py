"""Run once: read the owner's options, act, print one JSON result line, exit.

Options (Home Assistant app options, /data/options.json):
  action         auto (default) | check | install | rollback
                 auto: for every project in core.TARGETS fetch the owner-approved job
                 from the bridge (ops/jobs/<project>.json in fab242/MCP, U8a) and act
                 on it; projects without a job (or not allowed for this client) are skipped
  project        key of core.TARGETS (ignored in auto mode)
  version, source_commit, digest   the owner's pin (not needed for rollback)
  bridge_url     http://<host>:<port> of the bridge forwarder
  bridge_token   bearer for the bridge (never printed); empty = the executor's own
                 token from /data (created once), of which only the SHA-256 is printed

Nothing is restarted here; the owner restarts Home Assistant afterwards.
"""
from __future__ import annotations

import json
import os
import sys

from . import core
from .client import BridgeClient
from .core import ExecutorError, Pin
from .jobs import READ_ONLY_ACTIONS, JobLedger, self_token, validate_job

DATA_DIR = "/data"
JOB_ACTIONS = ("check", "install", "rollback")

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


def bridge_credentials(options: dict, data_dir: str):
    if options["bridge_token"]:
        return options["bridge_token"], {}
    token, fingerprint = self_token(data_dir)
    return token, {"bridge_client_sha256": fingerprint}


def run_job(job: dict, candidate, client, config_root: str) -> dict:
    project = job["project_id"]
    if job["action"] == "rollback":
        return dict(core.rollback(config_root, project), restart_required=True)
    pin = Pin(project, job["version"], job["source_commit"], job["digest"])
    if type(candidate) is not dict:
        raise ExecutorError("candidate_invalid")
    core.check_candidate(candidate, pin, read_host_version(config_root))
    files = core.verify_archive(client.artifact(project, pin.version), pin)
    if job["action"] == "check":
        difference = core.inspect(config_root, pin, files)
        return {"result": "IDENTICAL" if difference["identical"] else "DIFFERENT", "files": len(files)}
    outcome = core.install(config_root, pin, files)
    outcome["restart_required"] = outcome["result"] == "INSTALLED"
    return outcome


_JOB_ECHO = ("result", "reason", "restart_required", "files")


def run_auto(options: dict, config_root: str, data_dir: str, *, client_factory=BridgeClient) -> dict:
    token, extra = bridge_credentials(options, data_dir)
    client = client_factory(options["bridge_url"], token)
    ledger = JobLedger(data_dir)
    jobs = []
    for project in sorted(core.TARGETS):
        entry = {"project": project}
        try:
            found = client.job(project)
            if found is None:
                continue
            job = validate_job(found[0], project, JOB_ACTIONS)
            entry.update(job_id=job["job_id"], job_action=job["action"])
            if job["action"] not in READ_ONLY_ACTIONS and ledger.done(job["job_id"]):
                entry["result"] = "ALREADY_DONE"
            else:
                outcome = run_job(job, found[1], client, config_root)
                entry.update({key: outcome[key] for key in _JOB_ECHO if key in outcome})
                if job["action"] not in READ_ONLY_ACTIONS:
                    ledger.record(job["job_id"])
        except ExecutorError as exc:
            if exc.code == "bridge_forbidden":
                continue  # this client is not allowed to see that project
            entry.update(result="FAILED", reason=exc.code)
        jobs.append(entry)
    failed = any(entry.get("result") == "FAILED" for entry in jobs)
    return dict(extra, result="FAILED" if failed else ("AUTO_DONE" if jobs else "NO_JOB"), jobs=jobs)


def run(options: dict, config_root: str, *, client_factory=BridgeClient, data_dir=None) -> dict:
    action = options["action"]
    data_dir = data_dir or os.environ.get("EXECUTOR_DATA_DIR", DATA_DIR)
    if action == "auto":
        return run_auto(options, config_root, data_dir, client_factory=client_factory)
    if action not in ("check", "install", "rollback"):
        raise ExecutorError("options_invalid")
    if action == "rollback":
        if options["project"] not in core.TARGETS:
            raise ExecutorError("invalid_pin")
        return dict(core.rollback(config_root, options["project"]), restart_required=True)
    pin = Pin(options["project"], options["version"], options["source_commit"], options["digest"])
    token, _extra = bridge_credentials(options, data_dir)
    client = client_factory(options["bridge_url"], token)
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
        if options["action"] in ("auto", "check", "install", "rollback"):
            base["action"] = options["action"]
        if options["project"] in core.TARGETS:
            base["project"] = options["project"]
        base.update(run(options, config_root))
        code = 1 if base.get("result") == "FAILED" else 0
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
