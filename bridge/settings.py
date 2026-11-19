"""Strict allowlist configuration; credentials never belong in the policy file."""
from __future__ import annotations
import os
import re
import stat
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

REPO = re.compile(r"^[A-Za-z0-9-]+/[A-Za-z0-9][A-Za-z0-9._-]*$")
WORKFLOW = re.compile(r"^\.github/workflows/[A-Za-z0-9_-]+\.ya?ml$")
PROJECT = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")


class ConfigurationError(ValueError):
    pass


@dataclass(frozen=True)
class ProjectPolicy:
    project_id: str
    repository: str
    workflow: str
    event: str
    max_asset_bytes: int


@dataclass(frozen=True)
class Settings:
    app_id: int
    installation_id: int
    private_key_file: Path
    clients_file: Path
    cache_dir: Path
    projects: dict[str, ProjectPolicy]
    bind_host: str = "127.0.0.1"
    bind_port: int = 8765
    # Operator pins: an owner-approved candidate per project. Never derived from
    # a release; empty means "no candidate approved for planning".
    candidates: dict = field(default_factory=dict)
    # Optional Git control plane (U8a): repository and directory holding
    # owner-approved executor jobs. None disables the job route.
    jobs: "JobsPolicy | None" = None


@dataclass(frozen=True)
class JobsPolicy:
    repository: str
    directory: str


def protected_file(path: Path) -> bytes:
    path = Path(path)
    st = path.lstat()
    if not stat.S_ISREG(st.st_mode) or (st.st_mode & 0o077):
        raise ConfigurationError("Secret must be a regular file readable only by its owner")
    return path.read_bytes()


_PIN_KEYS = frozenset(("version", "source_commit", "target", "digest", "artifact_name"))


def _load_candidates(section, projects):
    """Build exact CandidatePolicy pins; the repository always comes from [projects].

    A pin is the owner's approval of one concrete candidate. It must never be
    derived from the release it is checked against, so it is only ever read from
    this operator-controlled file.
    """
    from tools.private_release_candidate import CandidatePolicy, CandidateRejected

    if not isinstance(section, dict):
        raise ConfigurationError("Invalid [candidates] section")
    pins = {}
    for key, val in section.items():
        if key not in projects or not isinstance(val, dict) or set(val) != _PIN_KEYS:
            raise ConfigurationError("Invalid candidate pin")
        try:
            pins[key] = CandidatePolicy(
                project_id=key, repository=projects[key].repository,
                source_commit=val["source_commit"], version=val["version"],
                target=val["target"], digest=val["digest"],
                artifact_name=val["artifact_name"])
        except CandidateRejected as exc:
            raise ConfigurationError("Invalid candidate pin") from exc
    return pins


_JOB_DIR = re.compile(r"^[A-Za-z0-9_-]+(?:/[A-Za-z0-9_-]+){0,3}$")


def _load_jobs(section):
    if section is None:
        return None
    if (not isinstance(section, dict) or set(section) != {"repository", "directory"}
            or not isinstance(section["repository"], str) or not REPO.fullmatch(section["repository"])
            or not isinstance(section["directory"], str) or not _JOB_DIR.fullmatch(section["directory"])):
        raise ConfigurationError("Invalid [jobs] section")
    return JobsPolicy(section["repository"], section["directory"])


def load_settings(path: str | Path, environ=None) -> Settings:
    env = os.environ if environ is None else environ
    data = tomllib.loads(Path(path).read_text(encoding="utf-8"))
    if not {"bridge", "projects"} <= set(data) or set(data) - {"bridge", "projects", "candidates", "jobs"}:
        raise ConfigurationError("Only [bridge], [projects] and optional [candidates]/[jobs] are allowed")
    core = data["bridge"]
    if set(core) - {"app_id", "installation_id", "bind_port", "cache_dir"}:
        raise ConfigurationError("Unknown bridge option")
    if not isinstance(core.get("app_id"), int) or isinstance(core["app_id"], bool) or core["app_id"] < 1:
        raise ConfigurationError("Invalid app_id")
    if not isinstance(core.get("installation_id"), int) or isinstance(core["installation_id"], bool) or core["installation_id"] < 1:
        raise ConfigurationError("Invalid installation_id")
    port = core.get("bind_port", 8765)
    if not isinstance(port, int) or isinstance(port, bool) or not 1024 <= port <= 65535:
        raise ConfigurationError("Invalid bind_port")
    projects = {}
    if not isinstance(data["projects"], dict) or not data["projects"]:
        raise ConfigurationError("At least one project policy is required")
    for key, val in data["projects"].items():
        if not PROJECT.fullmatch(key) or not isinstance(val, dict) or set(val) != {"repository", "workflow", "event", "max_asset_bytes"}:
            raise ConfigurationError("Invalid project policy")
        if not REPO.fullmatch(val["repository"]) or not WORKFLOW.fullmatch(val["workflow"]):
            raise ConfigurationError("Invalid repository or signing workflow")
        if val["event"] not in ("push", "release", "workflow_dispatch"):
            raise ConfigurationError("Only explicitly configured GitHub signer events are supported")
        limit = val["max_asset_bytes"]
        if not isinstance(limit, int) or isinstance(limit, bool) or not 1 <= limit <= 64 * 1024 * 1024:
            raise ConfigurationError("Asset must be limited to <=64 MiB")
        projects[key] = ProjectPolicy(key, val["repository"], val["workflow"], val["event"], limit)
    candidates = _load_candidates(data.get("candidates", {}), projects)
    jobs = _load_jobs(data.get("jobs"))
    for name in ("BRIDGE_GITHUB_APP_PRIVATE_KEY_FILE", "BRIDGE_CLIENTS_FILE"):
        if not env.get(name):
            raise ConfigurationError(name + " is required; no credentials in policy")
    key_path, clients_path = Path(env["BRIDGE_GITHUB_APP_PRIVATE_KEY_FILE"]), Path(env["BRIDGE_CLIENTS_FILE"])
    protected_file(key_path)
    protected_file(clients_path)
    return Settings(
        app_id=core["app_id"], installation_id=core["installation_id"],
        private_key_file=key_path, clients_file=clients_path,
        cache_dir=Path(core.get("cache_dir", "./.bridge-cache")),
        projects=projects, bind_port=port, candidates=candidates, jobs=jobs,
    )
