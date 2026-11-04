"""Constant-time bearer comparison with per-project allowlists."""
import hashlib
import hmac
import json
import re
from .settings import ConfigurationError, protected_file

_HEX = re.compile(r"^[a-f0-9]{64}$")


class ClientAuthorizer:
    def __init__(self, clients):
        if not isinstance(clients, list) or not clients:
            raise ConfigurationError("Client permission list required")
        self.entries = []
        seen = set()
        for item in clients:
            if not isinstance(item, dict) or set(item) != {"sha256", "projects"}:
                raise ConfigurationError("Invalid client entry")
            digest, projects = item["sha256"], item["projects"]
            if not isinstance(digest, str) or not _HEX.fullmatch(digest) or digest in seen:
                raise ConfigurationError("Invalid/duplicate client digest")
            if not isinstance(projects, list) or not projects or any(not isinstance(x, str) for x in projects):
                raise ConfigurationError("Invalid client project ACL")
            seen.add(digest)
            self.entries.append((digest, frozenset(projects)))

    @classmethod
    def from_file(cls, path):
        return cls(json.loads(protected_file(path).decode("utf-8")))

    def allowed(self, authorization, project):
        if not isinstance(authorization, str) or not authorization.startswith("Bearer "):
            return False
        token = authorization[7:]
        if not 20 <= len(token) <= 512 or any(c.isspace() for c in token):
            return False
        digest = hashlib.sha256(token.encode("utf-8")).hexdigest()
        authorized = False
        for expected, projects in self.entries:
            match = hmac.compare_digest(digest, expected)
            if match and project in projects:
                authorized = True
        return authorized
