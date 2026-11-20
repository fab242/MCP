"""Fixed-target Supervisor transport and durable, at-most-once submission journal.

This layer tracks Supervisor jobs. A successful job is not an attestation of the
running image or a completed deployment. Source staging belongs to the caller.
"""
from __future__ import annotations

import http.client
import json
from pathlib import Path
import re
import uuid

from . import core
from .core import ExecutorError, Pin, strict_json
from .state import StateStore

MAX_RESPONSE = 256 * 1024
IDENTIFIER = re.compile(r"[a-zA-Z0-9_-]{1,64}\Z")
# Active target (targets.use() switches these).
TARGET_STATE_DIRECTORY = "/data/sdui-ha-target"
BACKUP_PREFIX = "sdui-ha-"
TERMINAL_PHASES = {"JOB_SUCCEEDED", "JOB_FAILED"}
PHASES = {"INTENT", "UNKNOWN", "PENDING", "JOB_SUCCEEDED", "JOB_FAILED"}


def identifier(value):
    if type(value) is not str or not IDENTIFIER.fullmatch(value):
        raise ExecutorError("supervisor_identifier_invalid")
    return value


class SupervisorClient:
    """No configurable host, redirects, proxy, retries or general request API."""
    def __init__(self, token, *, timeout=30):
        if (type(token) is not str or not re.fullmatch(r"[A-Za-z0-9._~+/=-]{16,4096}", token)
                or type(timeout) is not int or not 1 <= timeout <= 120):
            raise ExecutorError("supervisor_configuration_invalid")
        self._token = token
        self._timeout = timeout

    def _request(self, method, path, body=None):
        connection = http.client.HTTPConnection("supervisor", 80, timeout=self._timeout)
        try:
            payload = None if body is None else json.dumps(body, allow_nan=False).encode()
            connection.request(method, path, body=payload, headers={
                "Authorization": "Bearer " + self._token,
                "Content-Type": "application/json", "Accept": "application/json"})
            response = connection.getresponse()
            data = response.read(MAX_RESPONSE + 1)
            if response.status != 200:
                raise ExecutorError("supervisor_http_error")
            if len(data) > MAX_RESPONSE:
                raise ExecutorError("supervisor_response_too_large")
            document = strict_json(data)
            if (type(document) is not dict or document.get("result") != "ok"
                    or type(document.get("data")) is not dict):
                raise ExecutorError("supervisor_response_invalid")
            return document["data"]
        except (OSError, ValueError, http.client.HTTPException):
            raise ExecutorError("supervisor_unavailable") from None
        finally:
            connection.close()

    def app_info(self):
        data = self._request("GET", "/addons/" + core.SLUG + "/info")
        # Never return options: manager responses can include passwords.
        keys = ("slug", "version", "state", "repository", "build", "auto_update")
        if (data.get("slug") != core.SLUG or data.get("repository") != "local"
                or data.get("state") not in ("started", "stopped", "startup", "error")):
            raise ExecutorError("supervisor_target_invalid")
        return {key: data.get(key) for key in keys}

    def store_info(self):
        data = self._request("GET", "/store/addons/" + core.SLUG)
        if data.get("slug") != core.SLUG or data.get("repository") != "local":
            raise ExecutorError("supervisor_target_invalid")
        return {key: data.get(key) for key in ("slug", "repository", "version_latest", "available")}

    def job(self, job_id):
        return self._request("GET", "/jobs/" + identifier(job_id))

    def job_listed(self, job_id):
        """True while Supervisor still lists the job (or a child job) in /jobs/info.

        Supervisor removes finished jobs, so absence means the job has ended; it does
        not say how. Malformed listings never count as absence.
        """
        identifier(job_id)
        jobs = self._request("GET", "/jobs/info").get("jobs")
        if type(jobs) is not list:
            raise ExecutorError("supervisor_response_invalid")
        queue, count = list(jobs), 0
        while queue:
            item = queue.pop()
            count += 1
            if (count > 1000 or type(item) is not dict or type(item.get("uuid")) is not str
                    or type(item.get("child_jobs")) is not list):
                raise ExecutorError("supervisor_response_invalid")
            if item["uuid"] == job_id:
                return True
            queue.extend(item["child_jobs"])
        return False

    def core_version(self):
        version = self._request("GET", "/core/info").get("version")
        if type(version) is not str:
            raise ExecutorError("supervisor_response_invalid")
        return version

    def store_reload(self):
        # Re-reads every repository's metadata (also other local apps); no job id.
        self._request("POST", "/store/reload")

    def backup_reference(self, job_id):
        """Backup slug named by a finished backup job; never guessed from listings."""
        job = self.job(job_id)
        if job_outcome(job, job_id) != "JOB_SUCCEEDED":
            raise ExecutorError("supervisor_job_invalid")
        return identifier(job.get("reference"))

    def backup_info(self, backup_id):
        data = self._request("GET", "/backups/" + identifier(backup_id) + "/info")
        return {key: data.get(key) for key in ("slug", "addons", "homeassistant", "folders")}

    def _submit(self, action, operation_id, backup_id):
        # Only JournaledSupervisor calls this after persisting INTENT.
        if action == "backup":
            return self._request("POST", "/backups/new/partial", {
                "name": BACKUP_PREFIX + identifier(operation_id), "addons": [core.SLUG],
                "folders": [], "homeassistant": False, "background": True})
        if action == "update":
            return self._request("POST", "/store/addons/" + core.SLUG + "/update", {
                "backup": False, "background": True})
        if action == "restore":
            return self._request("POST", "/backups/" + identifier(backup_id) + "/restore/partial", {
                "addons": [core.SLUG], "folders": [], "homeassistant": False, "background": True})
        raise ExecutorError("supervisor_action_invalid")


class SupervisorJournal(StateStore):
    """One operation in each private directory, persisted across client restarts."""
    @staticmethod
    def validate(value):
        keys = {"schema", "operation_id", "target", "action", "pin", "backup_id", "phase", "job_id"}
        try:
            if (type(value) is not dict or set(value) != keys or type(value["schema"]) is not int
                    or value["schema"] != 1 or value["target"] != core.SLUG
                    or value["action"] not in {"backup", "update", "restore"}
                    or value["phase"] not in PHASES):
                raise ValueError()
            if not re.fullmatch(r"[0-9a-f]{32}", value["operation_id"]):
                raise ValueError()
            Pin(**value["pin"])
            if value["backup_id"] is not None:
                identifier(value["backup_id"])
            if value["action"] in {"update", "restore"} and value["backup_id"] is None:
                raise ValueError()
            if value["job_id"] is not None:
                identifier(value["job_id"])
            if value["phase"] in {"PENDING", "JOB_SUCCEEDED", "JOB_FAILED"} and value["job_id"] is None:
                raise ValueError()
        except (TypeError, ValueError, KeyError, ExecutorError):
            raise ExecutorError("state_invalid") from None


class TargetState(StateStore):
    """Shared by every operation in the single installed executor instance."""
    @staticmethod
    def validate(value):
        if type(value) is dict and not value:
            return
        if (type(value) is not dict or set(value) != {"target", "operation_id", "journal"}
                or value.get("target") != core.SLUG
                or type(value.get("operation_id")) is not str
                or not re.fullmatch(r"[0-9a-f]{32}", value["operation_id"])
                or type(value.get("journal")) is not str
                or not Path(value["journal"]).is_absolute()):
            raise ExecutorError("target_state_invalid")


def job_outcome(job, expected_id):
    """Require complete child jobs too. Malformed trees never indicate success."""
    if type(job) is not dict or job.get("uuid") != expected_id:
        raise ExecutorError("supervisor_job_invalid")
    pending = False
    failed = False
    queue = [job]
    count = 0
    while queue:
        item = queue.pop()
        count += 1
        if (count > 1000 or type(item) is not dict or type(item.get("done")) is not bool
                or type(item.get("errors")) is not list or type(item.get("child_jobs")) is not list):
            raise ExecutorError("supervisor_job_invalid")
        pending = pending or not item["done"]
        failed = failed or bool(item["errors"])
        queue.extend(item["child_jobs"])
    if pending:
        return "PENDING"
    return "JOB_FAILED" if failed else "JOB_SUCCEEDED"


class JournaledSupervisor:
    def __init__(self, client, journal):
        self.client = client
        self.journal = journal
        self.target = TargetState(TARGET_STATE_DIRECTORY)
        if self.target.directory == self.journal.directory:
            raise ExecutorError("target_directory_conflict")

    def status(self):
        state = self.journal.read()
        return self._result(state) if state else {"result": "IDLE"}

    @staticmethod
    def _result(state):
        return {"result": state["phase"], "operation_id": state["operation_id"],
                "action": state["action"], "job_id": state["job_id"]}

    def start(self, action, pin, *, backup_id=None, approved=False):
        from dataclasses import asdict
        if approved is not True:
            raise ExecutorError("approval_required")
        if action not in ("backup", "update", "restore") or type(pin) is not Pin:
            raise ExecutorError("supervisor_action_invalid")
        if action in ("update", "restore"):
            identifier(backup_id)
        elif backup_id is not None:
            raise ExecutorError("supervisor_backup_invalid")
        with self.target.lock(), self.journal.lock():
            state = self.journal.read()
            self._check_binding(state)
            if state:
                if (state["action"] != action or state["pin"] != asdict(pin)
                        or state["backup_id"] != backup_id):
                    raise ExecutorError("operation_conflict")
                return self._reconcile(state)
            info = self.client.app_info()
            if action == "update":
                offered = self.client.store_info()
                if (info["auto_update"] is not False or info["build"] is not True
                        or offered["available"] is not True or offered["version_latest"] != pin.version):
                    raise ExecutorError("supervisor_update_precondition")
            if action in ("update", "restore"):
                backup = self.client.backup_info(backup_id)
                entries = backup.get("addons")
                expected_version = info["version"] if action == "update" else pin.version
                if (backup.get("slug") != backup_id or type(entries) is not list
                        or not any(type(entry) is dict and entry.get("slug") == core.SLUG
                                   and entry.get("version") == expected_version for entry in entries)):
                    raise ExecutorError("supervisor_backup_invalid")
            state = {"schema": 1, "operation_id": uuid.uuid4().hex, "target": core.SLUG,
                     "action": action, "pin": asdict(pin), "backup_id": backup_id,
                     "phase": "INTENT", "job_id": None}
            self.target.write(self._binding(state))
            self.journal.write(state)
            try:
                response = self.client._submit(action, state["operation_id"], backup_id)
                state["job_id"] = identifier(response.get("job_id"))
            except ExecutorError:
                state["phase"] = "UNKNOWN"
                self.journal.write(state)
                return self._result(state)
            state["phase"] = "PENDING"
            self.journal.write(state)
            return self._result(state)

    def resume(self):
        with self.target.lock(), self.journal.lock():
            state = self.journal.read()
            self._check_binding(state)
            if not state:
                return {"result": "IDLE"}
            return self._reconcile(state)

    def settle(self, outcome, *, approved=False):
        """Owner-approved end of an UNKNOWN job that Supervisor no longer lists.

        The caller decides the outcome from independent evidence about the target and
        holds the transaction lock; nothing is submitted. Only a confirmed job id
        (POST answered) can be settled.
        """
        if approved is not True:
            raise ExecutorError("approval_required")
        if outcome not in TERMINAL_PHASES:
            raise ExecutorError("resolve_invalid")
        with self.target.lock(), self.journal.lock():
            state = self.journal.read()
            self._check_binding(state)
            if (not state or state["action"] != "update" or state["phase"] != "UNKNOWN"
                    or state["job_id"] is None):
                raise ExecutorError("resolve_not_applicable")
            state["phase"] = outcome
            self.journal.write(state)
            if self.target.read():
                self.target.write({})
            return self._result(state)

    def _binding(self, state):
        return {"target": core.SLUG, "operation_id": state["operation_id"],
                "journal": str(self.journal.directory)}

    def _check_binding(self, state):
        active = self.target.read()
        if active:
            if not state or active != self._binding(state):
                raise ExecutorError("target_operation_active")
        elif state and state["phase"] not in TERMINAL_PHASES:
            # Old/unbound journals require explicit recovery; never silently adopt.
            raise ExecutorError("target_binding_missing")

    def _reconcile(self, state):
        if state["job_id"] is None:
            # INTENT may mean the POST reached Supervisor before a process crash.
            state["phase"] = "UNKNOWN"
        elif state["phase"] not in ("JOB_SUCCEEDED", "JOB_FAILED"):
            try:
                state["phase"] = job_outcome(self.client.job(state["job_id"]), state["job_id"])
            except ExecutorError:
                # 404 and lost jobs after Supervisor restart are not proof of absence.
                state["phase"] = "UNKNOWN"
        self.journal.write(state)
        if state["phase"] in TERMINAL_PHASES and self.target.read():
            self.target.write({})
        return self._result(state)
