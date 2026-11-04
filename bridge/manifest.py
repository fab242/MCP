"""Strict Release Contract v1 parser; schema validity is not authentication."""
from __future__ import annotations
import json
from pathlib import Path
from jsonschema import Draft202012Validator

SCHEMA_PATH = Path(__file__).resolve().parents[1] / "schemas" / "release-manifest-v1.schema.json"
_MAX_MANIFEST = 1024 * 1024


class InvalidManifest(ValueError):
    pass


def _deduplicate(pairs):
    data = {}
    for key, value in pairs:
        if key in data:
            raise InvalidManifest("Duplicate JSON key")
        data[key] = value
    return data


def parse_manifest(payload: bytes) -> dict:
    if not isinstance(payload, bytes) or len(payload) > _MAX_MANIFEST:
        raise InvalidManifest("Manifest exceeds size limit")
    try:
        document = json.loads(payload.decode("utf-8"), object_pairs_hook=_deduplicate)
        schema = json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))
    except (UnicodeError, json.JSONDecodeError, OSError) as exc:
        raise InvalidManifest("Invalid manifest format") from exc
    errors = list(Draft202012Validator(schema).iter_errors(document))
    if errors:
        raise InvalidManifest("Manifest fails Release Contract v1")
    return document


def candidate_bundle_name(payload: bytes) -> str:
    """Untrusted hint used only to select a release asset, never to authorize."""
    if len(payload) > _MAX_MANIFEST:
        raise InvalidManifest("Manifest exceeds size limit")
    try:
        document = json.loads(payload.decode("utf-8"), object_pairs_hook=_deduplicate)
        name = document["signature"]["artifact"]
    except (KeyError, TypeError, UnicodeError, ValueError) as exc:
        raise InvalidManifest("Invalid signature reference") from exc
    if not isinstance(name, str) or not (1 <= len(name) <= 180):
        raise InvalidManifest("Invalid signature filename")
    import re
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", name):
        raise InvalidManifest("Invalid signature filename")
    return name
