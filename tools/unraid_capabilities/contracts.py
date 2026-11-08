"""Static future capability planning only; not imported by any live MCP server.

This validator is strictly data-only and intentionally cannot enable a module.
It neither provides a dispatcher nor exposes new MCP tools.
"""
from __future__ import annotations

import json
from pathlib import Path


CATALOG = Path(__file__).resolve().parents[2] / "deploy" / "unraid-mcp" / "future-capabilities.json"
EXPECTED = frozenset({
    "docker_lifecycle", "backup_read_status", "backup_management",
    "system_settings", "storage_management", "share_management",
    "user_management",
})


class InvalidCapabilityContract(ValueError):
    pass


def validate_contract(data: object) -> tuple[str, ...]:
    if not isinstance(data, dict) or data.get("schema_version") != 1:
        raise InvalidCapabilityContract("Unsupported capability schema")
    if data.get("deployment_status") != "not_deployed":
        raise InvalidCapabilityContract("Capability contract must be source-only")
    modules = data.get("future_modules")
    if not isinstance(modules, list) or len(modules) != len(EXPECTED):
        raise InvalidCapabilityContract("Future modules must be explicit and complete")
    found: set[str] = set()
    for module in modules:
        if not isinstance(module, dict):
            raise InvalidCapabilityContract("Invalid module entry")
        mid = module.get("id")
        if not isinstance(mid, str) or mid not in EXPECTED or mid in found:
            raise InvalidCapabilityContract("Unknown or duplicate future module")
        found.add(mid)
        if (module.get("default_state") != "disabled" or
                module.get("registration") != "none" or
                module.get("credential_scope") != "none"):
            raise InvalidCapabilityContract("Future module must be completely inert")
        if (not isinstance(module.get("operations"), list)
                or not module["operations"]
                or any(not isinstance(v, str) or not v for v in module["operations"])):
            raise InvalidCapabilityContract("Invalid declarative operations")
        if not module.get("proposed_control"):
            raise InvalidCapabilityContract("Missing proposed security control")
    invariants = data.get("invariants")
    if not isinstance(invariants, dict) or not invariants or any(v is not True for v in invariants.values()):
        raise InvalidCapabilityContract("Mandatory safeguards must not be disabled")
    return tuple(sorted(found))


def review_catalog(path: Path = CATALOG) -> tuple[str, ...]:
    if path.is_symlink() or not path.is_file():
        raise InvalidCapabilityContract("Missing static capability file")
    return validate_contract(json.loads(path.read_text(encoding="utf-8")))
