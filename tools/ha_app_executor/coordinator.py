"""Durable install/rollback transaction for the active app target (targets.py; default local_sdui_ha).

The coordinator binds one owner pin, the verified package, the app backup, the
previous source folder and the Supervisor jobs to one operation identifier.
Every step is journaled before it acts. Unclear Supervisor jobs stop the run
(``PENDING``/``UNKNOWN``); nothing is resubmitted or rolled back automatically. An
UNKNOWN update the Supervisor no longer lists can be ended by the owner with
``resolve`` (target evidence decides success or failure).
Candidate and pin must come from the signature-verifying release bridge and the
owner's approval; this module performs no signature check itself.
"""
from __future__ import annotations

from dataclasses import asdict
from pathlib import Path
import re
import time
import uuid

from tools.ha_executor.core import ExecutorError
from .core import DIGEST, Pin, Policy, VERSION, check_candidate, verify_archive
from .source_swap import (
    SourceSwap, SwapJournal, archive_tree, files_digest, live_relative, slug_folders,
    tar_digest, tar_files, tree_digest,
)
from . import source_swap
from .state import StateStore
from .supervisor import TERMINAL_PHASES, JournaledSupervisor, SupervisorJournal, identifier

# Active target (targets.use() switches OPS_DIRECTORY, POLICY and MAX_POLLS).
OPS_DIRECTORY = "/data/ops"
MAX_POLLS = 720  # 5 s each: 60 minutes, the rest via resolve
START_POLLS = 60  # 5 s each: wait up to 5 minutes for "started" after a vanished update job
# Owner-side policy for sdui-ha 1.0.15 on the aarch64 host (Dockerfile pinnt die Basisimages selbst, siehe SDUI#18). Changing it requires a reviewed PR.
POLICY = Policy(
    architecture="aarch64",
    config_digest="sha256:4497ab68417037ac96c2dda5d5a9780e84e78e32fb9be28c490a552f6eb8b06b",
    build_digest="sha256:fc334dbb6ebd8176ec99aa1100264571c9bd7695a13e1bd0ad494bd30868f169",
    dockerfile_digest="sha256:ef433bbfa3237a406f0ef83c3997bd5c5a8c50e7b63ef03813c2b9afba2fea1c",
)
INSTALL_PHASES = ("PREPARED", "BACKED_UP", "SOURCE_SAVED", "SWAPPED", "RELOADED", "UPDATED", "INSTALLED")
ROLLBACK_PHASES = (None, "STARTED", "SOURCE_RESTORED", "RELOADED", "RESTORED", "ROLLED_BACK")
OPERATION = re.compile(r"[0-9a-f]{32}\Z")


class TransactionJournal(StateStore):
    @staticmethod
    def validate(value):
        keys = {"schema", "operation_id", "pin", "previous_version", "previous_tree",
                "package_tree", "backup_job", "backup_id", "phase", "stopped", "rollback"}
        try:
            if type(value) is not dict or set(value) != keys or value["schema"] != 1:
                raise ValueError()
            if not OPERATION.fullmatch(value["operation_id"]):
                raise ValueError()
            Pin(**value["pin"])
            if not VERSION.fullmatch(value["previous_version"]):
                raise ValueError()
            for key in ("previous_tree", "package_tree"):
                if not DIGEST.fullmatch(value[key]):
                    raise ValueError()
            for key in ("backup_job", "backup_id"):
                if value[key] is not None:
                    identifier(value[key])
            if value["phase"] not in INSTALL_PHASES or value["rollback"] not in ROLLBACK_PHASES:
                raise ValueError()
            if INSTALL_PHASES.index(value["phase"]) >= 1 and value["backup_id"] is None:
                raise ValueError()
            if value["stopped"] is not None and (type(value["stopped"]) is not str
                                                 or not re.fullmatch(r"[a-z_]{1,64}", value["stopped"])):
                raise ValueError()
        except (TypeError, ValueError, KeyError, ExecutorError):
            raise ExecutorError("state_invalid") from None


class ActiveOperation(StateStore):
    @staticmethod
    def validate(value):
        if type(value) is dict and not value:
            return
        if (type(value) is not dict or set(value) != {"operation_id"}
                or type(value["operation_id"]) is not str or not OPERATION.fullmatch(value["operation_id"])):
            raise ExecutorError("state_invalid")


def _private_directory(path):
    path = Path(path)
    try:
        path.mkdir(mode=0o700)
    except FileExistsError:
        pass
    return path


class Coordinator:
    def __init__(self, client, *, wait=time.sleep, poll_seconds=5, max_polls=None):
        self.client = client
        self.wait = wait
        self.poll_seconds = poll_seconds
        self.max_polls = MAX_POLLS if max_polls is None else max_polls
        from . import supervisor
        _private_directory(supervisor.TARGET_STATE_DIRECTORY)
        self.ops = _private_directory(OPS_DIRECTORY)
        self.active = ActiveOperation(_private_directory(self.ops / "active"))

    # -- read-only -----------------------------------------------------------------
    def check(self, candidate, archive, pin):
        files = self._verify(candidate, archive, pin)
        info = self.client.app_info()
        folders = slug_folders()
        live_tree = tree_digest(Path(source_swap.ADDONS_LOCAL) / source_swap.LIVE_NAME)
        identical = (info["version"] == pin.version and folders == [live_relative()]
                     and live_tree == files_digest(files))
        return {"result": "IDENTICAL" if identical else "DIFFERENT",
                "installed_version": info["version"], "state": info["state"],
                "slug_folders": len(folders), "active_operation": self.active.read().get("operation_id")}

    # -- install ---------------------------------------------------------------------
    def install(self, candidate, archive, pin, *, approved=False):
        if approved is not True:
            raise ExecutorError("approval_required")
        files = self._verify(candidate, archive, pin)
        with self.active.lock():
            active = self.active.read()
            if active:
                journal = self._journal(active["operation_id"])
                with journal.lock():
                    state = journal.read()
                if state["pin"] != asdict(pin) or state["rollback"] is not None:
                    raise ExecutorError("operation_active")
            else:
                state, journal = self._prepare(pin, files)
                self.active.write({"operation_id": state["operation_id"]})
            with journal.lock():
                state = journal.read()
                result = self._advance_install(journal, state, pin, files)
                if result["result"] == "INSTALLED":
                    self.active.write({})
                return result

    def _verify(self, candidate, archive, pin):
        if type(pin) is not Pin:
            raise ExecutorError("invalid_pin")
        check_candidate(candidate, pin, self.client.core_version())
        return verify_archive(archive, pin, POLICY)

    def _journal(self, operation_id):
        if type(operation_id) is not str or not OPERATION.fullmatch(operation_id):
            raise ExecutorError("operation_unknown")
        directory = self.ops / operation_id
        if not directory.is_dir():
            raise ExecutorError("operation_unknown")
        return TransactionJournal(directory / "tx")

    def _prepare(self, pin, files):
        info = self.client.app_info()
        offered = self.client.store_info()
        if (info["build"] is not True or info["auto_update"] is not False or info["state"] != "started"
                or not VERSION.fullmatch(str(info["version"])) or info["version"] == pin.version
                or offered["version_latest"] != info["version"]):
            raise ExecutorError("install_precondition")
        if slug_folders() != [live_relative()]:
            raise ExecutorError("slug_ambiguous")
        live = Path(source_swap.ADDONS_LOCAL) / source_swap.LIVE_NAME
        operation_id = uuid.uuid4().hex
        directory = _private_directory(self.ops / operation_id)
        for name in ("tx", "backup", "update", "restore", "swap", "swap-back"):
            _private_directory(directory / name)
        state = {"schema": 1, "operation_id": operation_id, "pin": asdict(pin),
                 "previous_version": info["version"], "previous_tree": tree_digest(live),
                 "package_tree": files_digest(files), "backup_job": None, "backup_id": None,
                 "phase": "PREPARED", "stopped": None, "rollback": None}
        journal = TransactionJournal(directory / "tx")
        with journal.lock():
            journal.write(state)
        return state, journal

    def _job(self, directory, action, pin, backup_id):
        engine = JournaledSupervisor(self.client, SupervisorJournal(directory))
        result = engine.start(action, pin, backup_id=backup_id, approved=True)
        polls = 0
        while result["result"] == "PENDING" and polls < self.max_polls:
            self.wait(self.poll_seconds)
            polls += 1
            result = engine.resume()
        return result

    def _update_evidence(self, state, info):
        """Target evidence for an update job Supervisor no longer reports.

        JOB_SUCCEEDED: pinned version, started and live folder equal to the package.
        JOB_FAILED: still the previous version. None: anything else.
        """
        live = Path(source_swap.ADDONS_LOCAL) / source_swap.LIVE_NAME
        if (info["version"] == state["pin"]["version"] and info["state"] == "started"
                and tree_digest(live) == state["package_tree"]):
            return "JOB_SUCCEEDED"
        if info["version"] == state["previous_version"]:
            return "JOB_FAILED"
        return None

    def _settle_vanished_update(self, directory, state, job):
        """Complete an install whose finished update job Supervisor already dropped.

        The install itself is owner-approved. Only unambiguous success is settled here:
        confirmed job id, no longer listed, app started on the pinned version with the
        live folder equal to the package. Anything else (including the previous version)
        stays UNKNOWN for the owner's ``resolve``. Nothing is submitted to Supervisor.
        """
        if job["job_id"] is None or self.client.job_listed(job["job_id"]):
            return job
        info = self.client.app_info()
        polls = 0
        while info["state"] != "started" and polls < START_POLLS:
            self.wait(self.poll_seconds)
            polls += 1
            info = self.client.app_info()
        if self._update_evidence(state, info) != "JOB_SUCCEEDED" or self.client.job_listed(job["job_id"]):
            return job
        engine = JournaledSupervisor(self.client, SupervisorJournal(directory / "update"))
        return engine.settle("JOB_SUCCEEDED", approved=True)

    def _stop(self, journal, state, reason, result="STOPPED"):
        state["stopped"] = reason
        journal.write(state)
        return {"result": result, "operation_id": state["operation_id"], "reason": reason,
                "phase": state["phase"]}

    def _advance_install(self, journal, state, pin, files):
        directory = self.ops / state["operation_id"]
        live = Path(source_swap.ADDONS_LOCAL) / source_swap.LIVE_NAME
        if state["phase"] == "PREPARED":
            job = self._job(directory / "backup", "backup", pin, None)
            if job["result"] != "JOB_SUCCEEDED":
                return self._stop(journal, state, "backup_" + job["result"].lower(), job["result"])
            state["backup_job"] = job["job_id"]
            state["backup_id"] = self.client.backup_reference(job["job_id"])
            backup = self.client.backup_info(state["backup_id"])
            entries = backup.get("addons")
            if (backup.get("slug") != state["backup_id"] or type(entries) is not list
                    or not any(type(e) is dict and e.get("slug") == self.client_slug()
                               and e.get("version") == state["previous_version"] for e in entries)):
                raise ExecutorError("supervisor_backup_invalid")
            state["phase"], state["stopped"] = "BACKED_UP", None
            journal.write(state)
        if state["phase"] == "BACKED_UP":
            if tree_digest(live) != state["previous_tree"]:
                return self._stop(journal, state, "source_changed")
            archive_tree(live, directory / "prev-src.tar")
            if tar_digest(directory / "prev-src.tar") != state["previous_tree"]:
                raise ExecutorError("source_archive_mismatch")
            state["phase"], state["stopped"] = "SOURCE_SAVED", None
            journal.write(state)
        if state["phase"] == "SOURCE_SAVED":
            if files_digest(files) != state["package_tree"]:
                raise ExecutorError("operation_conflict")
            if tar_digest(directory / "prev-src.tar") != state["previous_tree"]:
                raise ExecutorError("source_archive_mismatch")
            SourceSwap(SwapJournal(directory / "swap")).run(
                "install", state["operation_id"], state["package_tree"], files,
                retire_expected=state["previous_tree"])
            state["phase"], state["stopped"] = "SWAPPED", None
            journal.write(state)
        if state["phase"] == "SWAPPED":
            self.client.store_reload()
            offered = self.client.store_info()
            if offered["available"] is not True or offered["version_latest"] != pin.version:
                return self._stop(journal, state, "offered_version_mismatch")
            state["phase"], state["stopped"] = "RELOADED", None
            journal.write(state)
        if state["phase"] == "RELOADED":
            job = self._job(directory / "update", "update", pin, state["backup_id"])
            if job["result"] == "UNKNOWN":
                job = self._settle_vanished_update(directory, state, job)
            if job["result"] != "JOB_SUCCEEDED":
                return self._stop(journal, state, "update_" + job["result"].lower(), job["result"])
            state["phase"], state["stopped"] = "UPDATED", None
            journal.write(state)
        if state["phase"] == "UPDATED":
            info = self.client.app_info()
            if (info["version"] != pin.version or info["state"] != "started"
                    or tree_digest(live) != state["package_tree"]):
                return self._stop(journal, state, "verify_failed", "VERIFY_FAILED")
            state["phase"], state["stopped"] = "INSTALLED", None
            journal.write(state)
        return {"result": state["phase"], "operation_id": state["operation_id"],
                "backup_id": state["backup_id"], "previous_version": state["previous_version"]}

    @staticmethod
    def client_slug():
        from .core import SLUG
        return SLUG

    # -- rollback --------------------------------------------------------------------
    def rollback(self, operation_id, *, approved=False):
        if approved is not True:
            raise ExecutorError("approval_required")
        journal = self._journal(operation_id)
        with self.active.lock():
            active = self.active.read()
            if active and active["operation_id"] != operation_id:
                raise ExecutorError("operation_active")
            with journal.lock():
                state = journal.read()
                if INSTALL_PHASES.index(state["phase"]) < INSTALL_PHASES.index("SWAPPED"):
                    raise ExecutorError("nothing_to_roll_back")
                if state["rollback"] is None:
                    self._rollback_preconditions(state)
                if not active:
                    self.active.write({"operation_id": operation_id})
                result = self._advance_rollback(journal, state)
                if result["result"] == "ROLLED_BACK":
                    self.active.write({})
                return result

    # -- resolve ---------------------------------------------------------------------
    def resolve(self, operation_id, *, approved=False):
        """Owner-approved end of an update job that Supervisor no longer reports.

        Supervisor drops finished jobs, so a fast update can stop as UNKNOWN although
        it ran. Applies only to an install stopped at RELOADED with ``update_unknown``
        whose update job id was confirmed and is no longer listed. Evidence about the
        target decides: pinned version, started, live folder equal to the package ->
        JOB_SUCCEEDED (then the normal verification continues to INSTALLED); still the
        previous version -> JOB_FAILED (rollback becomes possible). Anything else
        changes nothing. Nothing is submitted to Supervisor.
        """
        if approved is not True:
            raise ExecutorError("approval_required")
        journal = self._journal(operation_id)
        directory = self.ops / operation_id
        with self.active.lock():
            if self.active.read().get("operation_id") != operation_id:
                raise ExecutorError("operation_not_active")
            with journal.lock():
                state = journal.read()
                if (state["rollback"] is not None or state["phase"] != "RELOADED"
                        or state["stopped"] != "update_unknown"):
                    raise ExecutorError("resolve_not_applicable")
                engine = JournaledSupervisor(self.client, SupervisorJournal(directory / "update"))
                job = engine.resume()
                if job["result"] == "PENDING":
                    raise ExecutorError("update_running")
                if job["result"] == "UNKNOWN":
                    if job["job_id"] is None:
                        raise ExecutorError("resolve_job_unconfirmed")
                    if self.client.job_listed(job["job_id"]):
                        raise ExecutorError("update_running")
                    outcome = self._update_evidence(state, self.client.app_info())
                    if outcome is None:
                        raise ExecutorError("resolve_refused")
                    engine.settle(outcome, approved=True)
                elif job["result"] not in TERMINAL_PHASES:
                    raise ExecutorError("resolve_not_applicable")
                # The update journal is terminal now; continue without new submissions.
                result = self._advance_install(journal, state, Pin(**state["pin"]), None)
                if result["result"] == "INSTALLED":
                    self.active.write({})
                return result

    def _job_state(self, directory):
        """Empty (never submitted), terminal, or resolved read-only via resume()."""
        from . import supervisor
        journal = SupervisorJournal(directory)
        target = supervisor.TargetState(supervisor.TARGET_STATE_DIRECTORY)
        with target.lock(), journal.lock():
            current = journal.read()
            bound = target.read()
            names_it = bool(bound) and bound.get("journal") == str(journal.directory)
            if not current:
                if names_it:
                    # Binding persisted, INTENT never persisted: the POST cannot have been sent.
                    target.write({})
                return "EMPTY"
            if current["phase"] in TERMINAL_PHASES and not names_it:
                return current["phase"]
        # Unfinished job, or a finished one whose binding release was interrupted.
        return JournaledSupervisor(self.client, journal).resume()["result"]

    def _rollback_preconditions(self, state):
        """Checked before anything changes; refuses rather than swapping under a running job."""
        directory = self.ops / state["operation_id"]
        live = Path(source_swap.ADDONS_LOCAL) / source_swap.LIVE_NAME
        if self._job_state(directory / "update") not in ("EMPTY", "JOB_SUCCEEDED", "JOB_FAILED"):
            raise ExecutorError("update_unresolved")
        if tree_digest(live) != state["package_tree"]:
            raise ExecutorError("operation_superseded")
        if state["phase"] in ("UPDATED", "INSTALLED") and self.client.app_info()["version"] != state["pin"]["version"]:
            raise ExecutorError("operation_superseded")

    def abandon(self, operation_id, *, approved=False):
        """Release an operation that stopped before its sources were changed."""
        if approved is not True:
            raise ExecutorError("approval_required")
        journal = self._journal(operation_id)
        directory = self.ops / operation_id
        with self.active.lock():
            if self.active.read().get("operation_id") != operation_id:
                raise ExecutorError("operation_not_active")
            with journal.lock():
                state = journal.read()
                if (state["rollback"] is not None
                        or INSTALL_PHASES.index(state["phase"]) >= INSTALL_PHASES.index("SWAPPED")):
                    raise ExecutorError("abandon_not_allowed")
                if self._job_state(directory / "backup") not in ("EMPTY", "JOB_SUCCEEDED", "JOB_FAILED"):
                    raise ExecutorError("backup_unresolved")
                swap = SwapJournal(directory / "swap")
                with swap.lock():
                    if swap.read():
                        raise ExecutorError("swap_unresolved")
                state["stopped"] = "abandoned"
                journal.write(state)
                self.active.write({})
        return {"result": "ABANDONED", "operation_id": operation_id, "phase": state["phase"]}

    def _advance_rollback(self, journal, state):
        directory = self.ops / state["operation_id"]
        live = Path(source_swap.ADDONS_LOCAL) / source_swap.LIVE_NAME
        # The restore journal binds to this transaction; only the version field is
        # semantically checked (backup must contain the previous version). Commit and
        # digest identify the transaction's package, not the provenance of 1.0.13.
        previous = Pin(state["previous_version"], state["pin"]["source_commit"], state["pin"]["digest"])
        if state["rollback"] is None:
            state["rollback"] = "STARTED"
            journal.write(state)
        if state["rollback"] == "STARTED":
            files = tar_files(directory / "prev-src.tar")
            if files_digest(files) != state["previous_tree"]:
                raise ExecutorError("source_archive_mismatch")
            SourceSwap(SwapJournal(directory / "swap-back")).run(
                "restore", state["operation_id"], state["previous_tree"], files,
                retire_expected=state["package_tree"])
            state["rollback"], state["stopped"] = "SOURCE_RESTORED", None
            journal.write(state)
        if state["rollback"] == "SOURCE_RESTORED":
            self.client.store_reload()
            offered = self.client.store_info()
            if offered["available"] is not True or offered["version_latest"] != state["previous_version"]:
                return self._stop(journal, state, "offered_version_mismatch")
            state["rollback"], state["stopped"] = "RELOADED", None
            journal.write(state)
        if state["rollback"] == "RELOADED" and self._job_state(directory / "update") == "EMPTY":
            # No update was ever submitted: the app still runs the previous version and
            # its data; a partial restore would only discard data written since the backup.
            state["rollback"] = "RESTORED"
            journal.write(state)
        if state["rollback"] == "RELOADED":
            job = self._job(directory / "restore", "restore", previous, state["backup_id"])
            if job["result"] != "JOB_SUCCEEDED":
                return self._stop(journal, state, "restore_" + job["result"].lower(), job["result"])
            state["rollback"], state["stopped"] = "RESTORED", None
            journal.write(state)
        if state["rollback"] == "RESTORED":
            info = self.client.app_info()
            if (info["version"] != state["previous_version"] or info["state"] != "started"
                    or tree_digest(live) != state["previous_tree"]):
                return self._stop(journal, state, "verify_failed", "VERIFY_FAILED")
            state["rollback"], state["stopped"] = "ROLLED_BACK", None
            journal.write(state)
        return {"result": state["rollback"], "operation_id": state["operation_id"],
                "restored_version": state["previous_version"], "backup_id": state["backup_id"]}

    def status(self, operation_id=None):
        active = self.active.read()
        operation_id = operation_id or active.get("operation_id")
        if not operation_id:
            return {"result": "IDLE"}
        journal = self._journal(operation_id)
        with journal.lock():
            state = journal.read()
        result = "ABANDONED" if state["stopped"] == "abandoned" else (state["rollback"] or state["phase"])
        return {"result": result, "operation_id": operation_id,
                "stopped": state["stopped"], "active": active.get("operation_id") == operation_id}
