"""Pinned app-package validation and a restartable, simulation-only workflow."""
from __future__ import annotations

import hashlib
import io
import json
import math
import re
import stat
import zipfile
from dataclasses import asdict, dataclass

from tools.ha_executor.core import ExecutorError, MAX_ARCHIVE_BYTES, MAX_FILE_BYTES, MAX_FILES, MAX_TOTAL_BYTES
from .state import StateStore

PROJECT = "sdui-ha"
REPOSITORY = "fab242/SDUI"
SLUG = "local_sdui_ha"
VERSION = re.compile(r"(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)\Z")
COMMIT = re.compile(r"[0-9a-f]{40}\Z")
DIGEST = re.compile(r"sha256:[0-9a-f]{64}\Z")
ARCHITECTURES = {"amd64", "aarch64"}
STEPS = ("backup", "stage", "update", "verify")
# Explicit package contract for this pilot. Schema/option changes require review.
CONFIG_KEYS = {"name", "slug", "version", "description", "url", "arch", "startup", "boot",
               "init", "hassio_api", "homeassistant_api", "ports", "options", "schema"}


def digest(data: bytes) -> str:
    return "sha256:" + hashlib.sha256(data).hexdigest()


def _pairs(items):
    result = {}
    for key, value in items:
        if key in result:
            raise ValueError("duplicate key")
        result[key] = value
    return result


def _finite_float(value):
    result = float(value)
    if not math.isfinite(result):
        raise ValueError("non-finite number")
    return result


def _reject_constant(value):
    raise ValueError("non-finite constant")


def strict_json(data: bytes):
    try:
        return json.loads(data.decode("utf-8"), object_pairs_hook=_pairs,
                          parse_float=_finite_float, parse_constant=_reject_constant)
    except (ValueError, UnicodeError, RecursionError):
        raise ExecutorError("document_invalid") from None


@dataclass(frozen=True)
class Pin:
    version: str
    source_commit: str
    digest: str

    def __post_init__(self):
        for value, pattern in ((self.version, VERSION), (self.source_commit, COMMIT), (self.digest, DIGEST)):
            if type(value) is not str or not pattern.fullmatch(value):
                raise ExecutorError("invalid_pin")


@dataclass(frozen=True)
class Policy:
    """Trusted owner-side policy, never constructed from candidate/archive metadata.

    The normalized config hash excludes only version. It pins options, schema,
    permissions and architecture. Build and Dockerfile are pinned byte-for-byte.
    """
    architecture: str
    config_digest: str
    build_digest: str
    dockerfile_digest: str

    def __post_init__(self):
        if type(self.architecture) is not str or self.architecture not in ARCHITECTURES:
            raise ExecutorError("architecture_invalid")
        for value in (self.config_digest, self.build_digest, self.dockerfile_digest):
            if type(value) is not str or not DIGEST.fullmatch(value):
                raise ExecutorError("policy_invalid")


def normalized_config_digest(config: dict) -> str:
    normalized = dict(config)
    normalized.pop("version", None)
    return digest(json.dumps(normalized, sort_keys=True, separators=(",", ":"),
                             ensure_ascii=True).encode())


def check_candidate(candidate: dict, pin: Pin, host_version: str) -> None:
    expected = {"project_id": PROJECT, "source_repository": REPOSITORY,
                "target": "ha_app", "version": pin.version, "source_commit": pin.source_commit}
    if (type(candidate) is not dict or type(candidate.get("candidate_schema")) is not int
            or candidate["candidate_schema"] != 1 or candidate.get("deployment_authorized") is not False):
        raise ExecutorError("candidate_invalid")
    if any(candidate.get(key) != value for key, value in expected.items()):
        raise ExecutorError("candidate_pin_mismatch")
    artifact = candidate.get("artifact")
    if (type(artifact) is not dict or artifact.get("type") != "release_asset"
            or artifact.get("digest") != pin.digest):
        raise ExecutorError("candidate_pin_mismatch")
    compatibility = candidate.get("compatibility")
    minimum = compatibility.get("min_ha_version") if type(compatibility) is dict else None
    if (type(minimum) is not str or not VERSION.fullmatch(minimum)
            or type(host_version) is not str or not VERSION.fullmatch(host_version)):
        raise ExecutorError("host_version_invalid")
    if tuple(map(int, host_version.split("."))) < tuple(map(int, minimum.split("."))):
        raise ExecutorError("host_incompatible")


def _allowed_file(name: str) -> bool:
    if len(name) > 200 or name != name.strip():
        return False
    parts = name.split("/")
    if len(parts) > 6 or any(not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,99}", p)
                             or p in (".", "..", "__pycache__") for p in parts):
        return False
    return (name in {"config.yaml", "build.yaml", "Dockerfile", "bootstrap.py"}
            or (name.startswith("app/") and name.endswith(".py")))


def verify_archive(data: bytes, pin: Pin, policy: Policy) -> dict:
    """Validate in memory. YAML files use strict JSON (a YAML subset) in this contract."""
    if type(data) is not bytes or not 0 < len(data) <= MAX_ARCHIVE_BYTES:
        raise ExecutorError("archive_size_invalid")
    if digest(data) != pin.digest:
        raise ExecutorError("archive_digest_mismatch")
    files, seen, total = {}, set(), 0
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            entries = archive.infolist()
            if not 0 < len(entries) <= MAX_FILES:
                raise ExecutorError("archive_entry_count")
            for entry in entries:
                mode = stat.S_IFMT(entry.external_attr >> 16)
                if (entry.orig_filename != entry.filename or not _allowed_file(entry.filename)
                        or entry.is_dir() or mode not in (0, stat.S_IFREG)
                        or entry.flag_bits & 1
                        or entry.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED)):
                    raise ExecutorError("archive_entry_unsafe")
                folded = entry.filename.casefold()
                if folded in seen:
                    raise ExecutorError("archive_entry_duplicate")
                seen.add(folded)
                total += entry.file_size
                if entry.file_size > MAX_FILE_BYTES or total > MAX_TOTAL_BYTES:
                    raise ExecutorError("archive_too_large")
                with archive.open(entry) as handle:
                    content = handle.read(MAX_FILE_BYTES + 1)
                if len(content) != entry.file_size:
                    raise ExecutorError("archive_size_invalid")
                files[entry.filename] = content
    except (zipfile.BadZipFile, OSError, ValueError, RuntimeError, NotImplementedError, EOFError):
        raise ExecutorError("archive_unreadable") from None
    for name in seen:
        if any("/".join(name.split("/")[:i]) in seen for i in range(1, len(name.split("/")))):
            raise ExecutorError("archive_entry_unsafe")
    required = {"config.yaml", "build.yaml", "Dockerfile", "bootstrap.py", "app/__init__.py", "app/main.py"}
    if not required <= files.keys():
        raise ExecutorError("archive_incomplete")
    config = strict_json(files["config.yaml"])
    build = strict_json(files["build.yaml"])
    if (type(config) is not dict or set(config) != CONFIG_KEYS
            or config["slug"] != "sdui_ha" or config["version"] != pin.version
            or type(config["arch"]) is not list or policy.architecture not in config["arch"]
            or any(type(a) is not str or a not in ARCHITECTURES for a in config["arch"])
            or config["hassio_api"] is not True or config["homeassistant_api"] is not True
            or config["init"] is not False or config["startup"] != "services"
            or config["boot"] != "auto" or config["ports"] != {"8099/tcp": 8109}
            or type(config["options"]) is not dict or type(config["schema"]) is not dict):
        raise ExecutorError("app_config_invalid")
    if normalized_config_digest(config) != policy.config_digest:
        raise ExecutorError("app_policy_mismatch")
    if type(build) is not dict or set(build) != {"build_from"} or type(build["build_from"]) is not dict:
        raise ExecutorError("build_invalid")
    bases = build["build_from"]
    if set(bases) != set(config["arch"]) or any(
            type(value) is not str or not re.fullmatch(r"ghcr\.io/[a-z0-9_./-]+@sha256:[0-9a-f]{64}", value)
            for value in bases.values()):
        raise ExecutorError("build_unpinned")
    if digest(files["build.yaml"]) != policy.build_digest or digest(files["Dockerfile"]) != policy.dockerfile_digest:
        raise ExecutorError("build_policy_mismatch")
    return files


class Executor:
    """Offline engine. Only the bundled simulator is accepted in this iteration."""
    def __init__(self, store: StateStore, supervisor, policy: Policy):
        from .simulator import SimulatedSupervisor
        if type(supervisor) is not SimulatedSupervisor:
            raise ExecutorError("production_transport_unavailable")
        self.store, self.supervisor, self.policy = store, supervisor, policy

    def check(self, candidate, archive, pin):
        check_candidate(candidate, pin, self.supervisor.host_version)
        verify_archive(archive, pin, self.policy)
        info = self.supervisor.info()
        identical = (info["version"] == pin.version and info["digest"] == pin.digest
                     and info["healthy"] is True)
        return {"result": "IDENTICAL" if identical else "DIFFERENT", "simulated": True}

    def status(self):
        state = self.store.read()
        return {"result": state.get("phase", "IDLE"), "simulated": True,
                "operation_id": state.get("operation_id"), "step": state.get("step")}

    def install(self, candidate, archive, pin, *, approved=False):
        if approved is not True:
            raise ExecutorError("approval_required")
        self.check(candidate, archive, pin)
        with self.store.lock():
            state = self.store.read()
            if state:
                if state["simulator_id"] != self.supervisor.identity:
                    raise ExecutorError("simulation_backend_changed")
                if state["pin"] != asdict(pin) or state["policy"] != asdict(self.policy):
                    raise ExecutorError("operation_conflict")
                if state["phase"] == "INSTALLED":
                    if self.check(candidate, archive, pin)["result"] != "IDENTICAL":
                        raise ExecutorError("installed_state_drift")
                    return {"result": "ALREADY_INSTALLED", "simulated": True}
                if state["phase"] in ("FAILED", "ROLLED_BACK") or state["step"] == "restore":
                    raise ExecutorError("recovery_required")
            else:
                import uuid
                state = {"schema": 1, "operation_id": uuid.uuid4().hex, "simulator_id": self.supervisor.identity,
                         "pin": asdict(pin),
                         "policy": asdict(self.policy), "previous": self.supervisor.info(),
                         "phase": "PREPARED", "step": "backup", "backup_id": None}
                self.store.write(state)
            for step in STEPS[STEPS.index(state["step"]):]:
                result = self._step(state, step)
                if result != "success":
                    return {"result": result, "step": step, "simulated": True}
            state["phase"] = "INSTALLED"
            self.store.write(state)
            return {"result": "INSTALLED", "simulated": True}

    def _step(self, state, step):
        key = state["operation_id"] + ":" + step
        state.update(phase="INTENT", step=step)
        self.store.write(state)
        # Reconcile by stable operation key before submitting. Unknown is never absence.
        outcome = self.supervisor.lookup(key)
        if outcome == "absent":
            self.supervisor.submit(key, step, state["pin"], state["backup_id"])
            outcome = self.supervisor.lookup(key)
        if outcome in ("pending", "unknown"):
            return "PENDING"
        if outcome == "failed":
            state["phase"] = "FAILED"
            self.store.write(state)
            return "FAILED"
        if outcome != "success":
            raise ExecutorError("supervisor_response_invalid")
        if step == "backup":
            state["backup_id"] = self.supervisor.backup_id(key)
        if step == "verify" and self.supervisor.info() != {
                "version": state["pin"]["version"], "digest": state["pin"]["digest"], "healthy": True}:
            state["phase"] = "FAILED"
            self.store.write(state)
            return "FAILED"
        if step == "restore" and self.supervisor.info() != state["previous"]:
            state["phase"] = "FAILED"
            self.store.write(state)
            return "FAILED"
        state["phase"] = "CONFIRMED"
        self.store.write(state)
        return "success"

    def rollback(self, operation_id, *, approved=False):
        if approved is not True:
            raise ExecutorError("rollback_approval_required")
        with self.store.lock():
            state = self.store.read()
            if (not state or operation_id != state["operation_id"] or not state["backup_id"]
                    or state["simulator_id"] != self.supervisor.identity):
                raise ExecutorError("rollback_target_invalid")
            if state["phase"] == "ROLLED_BACK":
                if self.supervisor.info() != state["previous"]:
                    raise ExecutorError("rolled_back_state_drift")
                return {"result": "ALREADY_ROLLED_BACK", "simulated": True}
            # Never race an unresolved update or other outstanding side effect.
            if state["step"] != "restore" and self.supervisor.lookup(
                    operation_id + ":" + state["step"]) in ("pending", "unknown"):
                raise ExecutorError("operation_pending")
            outcome = self._step(state, "restore")
            if outcome == "success":
                state["phase"] = "ROLLED_BACK"
                self.store.write(state)
                outcome = "ROLLED_BACK"
            return {"result": outcome, "simulated": True}
