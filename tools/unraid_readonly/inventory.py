"""Small, output-restricted read-only inventory facade."""
from __future__ import annotations

import re
from datetime import datetime, timezone
from .graphql import Unavailable

# Unraid 7.x returns "<64-hex server id>:<64-hex Docker id>" (129 chars);
# a bare 64-hex Docker id is also accepted. Nothing else.
_UNRAID_ID = re.compile(r"[0-9a-f]{64}(?::[0-9a-f]{64})?\Z")


def _result(status: str, data=None, reason: str | None = None) -> dict:
    return {
        "status": status,
        "observed_at": datetime.now(timezone.utc).isoformat(),
        "source": "unraid-graphql" if status == "ok" else "unavailable",
        "data": data,
        "reason": reason,
    }


def _safe_text(value, *, limit=128) -> str:
    if not isinstance(value, str) or len(value) > limit:
        raise Unavailable("Unexpected Unraid metadata")
    return value


def _safe_id(value) -> str:
    if not isinstance(value, str) or not _UNRAID_ID.fullmatch(value):
        raise Unavailable("Unexpected Unraid metadata")
    return value


class Inventory:
    def __init__(self, reader):
        self.reader = reader

    def _execute(self, op: str):
        try:
            return self.reader.execute(op)
        except Unavailable:
            raise
        except Exception as exc:
            raise Unavailable("Unraid inventory unavailable") from exc

    def version(self):
        data = self._execute("version")
        root = data.get("vars")
        if not isinstance(root, dict):
            raise Unavailable("Version query not supported by installed API")
        version = root.get("version")
        if not isinstance(version, str) or not version or len(version) > 64:
            raise Unavailable("Version missing")
        return _result("ok", {"unraid_version": version, "api_version": None})

    def containers(self):
        data = self._execute("containers")
        root = data.get("docker")
        records = root.get("containers") if isinstance(root, dict) else None
        if not isinstance(records, list) or len(records) > 512:
            raise Unavailable("Container list unsupported or too large")
        out = []
        for item in records:
            if not isinstance(item, dict) or not isinstance(item.get("names"), list):
                raise Unavailable("Invalid container record")
            names = item["names"]
            if len(names) > 4 or not all(isinstance(n, str) for n in names):
                raise Unavailable("Invalid container names")
            out.append({
                "id": _safe_id(item.get("id")),
                "names": [_safe_text(n) for n in names],
                "state": _safe_text(item.get("state")),
                "status": _safe_text(item.get("status")),
            })
        return _result("ok", out)

    def networks(self):
        data = self._execute("networks")
        root = data.get("docker")
        records = root.get("networks") if isinstance(root, dict) else None
        if not isinstance(records, list) or len(records) > 256:
            raise Unavailable("Networks unsupported by installed API")
        out = []
        for item in records:
            if not isinstance(item, dict):
                raise Unavailable("Invalid network record")
            out.append({"id": _safe_id(item.get("id")),
                        **{key: _safe_text(item.get(key)) for key in ("name", "driver", "scope")}})
        return _result("ok", out)

    def backups(self):
        # No Unraid GraphQL backup source has been proved. Never infer success.
        return _result("unsupported", reason="No independently verified backup metadata source")
