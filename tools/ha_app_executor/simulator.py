"""Synthetic Supervisor double. No HTTP, subprocesses, app files or credentials."""
from __future__ import annotations

from copy import deepcopy
import uuid
from tools.ha_executor.core import ExecutorError


class SimulatedSupervisor:
    def __init__(self, *, version="1.0.13", digest="sha256:" + "0" * 64):
        self.identity = uuid.uuid4().hex
        self.host_version = "2026.11.1"
        self.current = {"version": version, "digest": digest, "healthy": True}
        self.jobs = {}
        self.backups = {}
        self.calls = []
        self.pending_step = None
        self.failing_step = None
        self.crash_after = None
        self.unhealthy_update = False
        self.source_digest = digest

    def info(self):
        return deepcopy(self.current)

    def lookup(self, key):
        return self.jobs.get(key, {}).get("outcome", "absent")

    def backup_id(self, key):
        if self.lookup(key) != "success" or key not in self.backups:
            raise ExecutorError("backup_unverified")
        return key.split(":")[0]

    def submit(self, key, step, pin, backup_id):
        if key in self.jobs:
            raise ExecutorError("duplicate_submission")
        if step not in ("backup", "stage", "update", "verify", "restore"):
            raise ExecutorError("supervisor_action_invalid")
        self.calls.append(step)
        self.jobs[key] = {"outcome": "pending", "step": step, "pin": deepcopy(pin), "backup_id": backup_id}
        if step != self.pending_step:
            self.complete(key)
        if step == self.crash_after:
            raise TimeoutError("simulated response loss")

    def complete(self, key):
        job = self.jobs[key]
        if job["outcome"] != "pending":
            raise ExecutorError("job_not_pending")
        step = job["step"]
        if step == self.failing_step:
            job["outcome"] = "failed"
            return
        if step == "backup":
            self.backups[key] = {"current": self.info(), "source_digest": self.source_digest}
        elif step == "stage":
            self.source_digest = job["pin"]["digest"]
        elif step == "update":
            self.current = {"version": job["pin"]["version"], "digest": job["pin"]["digest"],
                            "healthy": not self.unhealthy_update}
        elif step == "restore":
            backup = self.backups.get(str(job["backup_id"]) + ":backup")
            if backup is None:
                job["outcome"] = "failed"
                return
            self.current = deepcopy(backup["current"])
            self.source_digest = backup["source_digest"]
        job["outcome"] = "success"
