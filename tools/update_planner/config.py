"""Strict planner configuration: a fixed project list and fixed internal URLs."""
from __future__ import annotations

import re
import tomllib
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

PROJECT = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}\Z")
CONTAINER = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}\Z")
TARGETS = ("ha_app", "ha_integration", "ha_card", "unraid_container")
MAX_PROJECTS = 64
MAX_FILE = 64 * 1024


class ConfigurationError(ValueError):
    pass


@dataclass(frozen=True)
class ProjectEntry:
    project_id: str
    target: str
    container: str | None = None


def load_projects(path) -> dict:
    """Return {project_id: ProjectEntry}; only [projects.<id>] tables are allowed."""
    try:
        file = Path(path)
        if file.stat().st_size > MAX_FILE:
            raise ConfigurationError("Project list too large")
        data = tomllib.loads(file.read_text(encoding="utf-8"))
    except ConfigurationError:
        raise
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError) as exc:
        raise ConfigurationError("Project list unreadable") from exc
    if set(data) != {"projects"} or not isinstance(data["projects"], dict):
        raise ConfigurationError("Only a [projects] table is allowed")
    section = data["projects"]
    if not 1 <= len(section) <= MAX_PROJECTS:
        raise ConfigurationError("Invalid number of projects")
    result = {}
    for key, val in section.items():
        if not PROJECT.fullmatch(key) or not isinstance(val, dict):
            raise ConfigurationError("Invalid project entry")
        target = val.get("target")
        if target not in TARGETS:
            raise ConfigurationError("Invalid project target")
        if target == "unraid_container":
            if set(val) != {"target", "container"} or not _text(val["container"], CONTAINER):
                raise ConfigurationError("Unraid project needs exactly target and container")
            result[key] = ProjectEntry(key, target, val["container"])
        else:
            if set(val) != {"target"}:
                raise ConfigurationError("Home Assistant project allows only target")
            result[key] = ProjectEntry(key, target)
    return result


def _text(value, pattern) -> bool:
    return type(value) is str and pattern.fullmatch(value) is not None


def validate_internal_url(url, *, path: str) -> str:
    """Plain http to an internal host, no credentials/query, exact fixed path."""
    if type(url) is not str or len(url) > 200:
        raise ConfigurationError("Invalid internal URL")
    parts = urlsplit(url)
    try:
        port = parts.port
    except ValueError as exc:
        raise ConfigurationError("Invalid internal URL") from exc
    if (parts.scheme != "http" or not parts.hostname or parts.username is not None
            or parts.password is not None or parts.query or parts.fragment
            or (port is not None and not 1 <= port <= 65535)
            or parts.path != path):
        raise ConfigurationError("Invalid internal URL")
    return url


def validate_token(token, *, minimum=20) -> str:
    if (type(token) is not str or not minimum <= len(token.encode("utf-8")) <= 512
            or any(c.isspace() for c in token)):
        raise ConfigurationError("Invalid token")
    return token
