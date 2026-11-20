"""OAuth 2.1 logic for the single-user MCP gateway (stdlib only, no network I/O).

Security model:
* Exactly one human approver, authenticated by a long passphrase (scrypt).
* Redirects only to the fixed claude.ai callback; PKCE S256 is mandatory.
* Dynamic client registration is stateless (HMAC-signed client_id) and grants
  nothing by itself: every authorization still needs the passphrase.
* Access tokens are short-lived HMAC-signed blobs bound to the MCP resource.
* Refresh tokens are opaque, stored only as SHA-256 hashes, rotated on use;
  reuse of a rotated token revokes the whole token family.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import html
import json
import os
import re
import secrets
import sqlite3
import threading
import time
from dataclasses import dataclass
from typing import Callable
from urllib.parse import urlencode, urlsplit

CLAUDE_REDIRECT_URI = "https://claude.ai/api/mcp/auth_callback"
ALLOWED_REDIRECT_URIS = (CLAUDE_REDIRECT_URI,)
OPENCODE_REDIRECT_PATH = "/callback"
SCOPE = "mcp:read"
ACCESS_TTL = 3600
CODE_TTL = 60
REFRESH_TTL = 30 * 86400
MAX_FAILURES = 5
LOCKOUT_SECONDS = 900
MAX_PENDING_CODES = 64
MAX_REFRESH_ROWS = 512
MIN_PASSPHRASE_CHARS = 16
UPSTREAM_URL = "http://unraid-readonly-mcp:3000/mcp"
UPSTREAM_HOST = "unraid-readonly-mcp:3000"
# Second protected resource (U2c): the read-only update planner. Fixed constants,
# never configurable; the resource is enabled only when PLANNER_MCP_TOKEN is set.
MCP_PATH = "/mcp"
PLANNER_PATH = "/planner/mcp"
PLANNER_UPSTREAM_URL = "http://mcp-update-planner:3000/mcp"
PLANNER_UPSTREAM_HOST = "mcp-update-planner:3000"
_KEY_DOMAIN = b"mcp-oauth-gateway/v1/"
_B64URL = re.compile(r"[A-Za-z0-9_-]+\Z")
_PKCE_CHALLENGE = re.compile(r"[A-Za-z0-9_-]{43,128}\Z")
_PKCE_VERIFIER = re.compile(r"[A-Za-z0-9._~-]{43,128}\Z")
_HOST = re.compile(r"[a-z0-9]([a-z0-9.-]{0,251}[a-z0-9])?\Z")


class ConfigError(Exception):
    """Gateway configuration is unsafe or incomplete."""


class OAuthError(Exception):
    """RFC 6749 style error with a fixed code; never echoes secrets."""

    def __init__(self, error: str, description: str = "", status: int = 400):
        super().__init__(error)
        self.error = error
        self.description = description
        self.status = status

    def body(self) -> dict:
        out = {"error": self.error}
        if self.description:
            out["error_description"] = self.description
        return out


class AuthorizeError(Exception):
    """Authorization request error.

    ``redirect`` is set only once client_id and redirect_uri were verified, so
    an error is never sent to an unverified redirect target.
    """

    def __init__(self, error: str, description: str, redirect: str | None = None):
        super().__init__(error)
        self.error = error
        self.description = description
        self.redirect = redirect


def b64e(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def b64d(text: str) -> bytes:
    if not isinstance(text, str) or not text or not _B64URL.fullmatch(text):
        raise ValueError("not base64url")
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


# --- passphrase ---------------------------------------------------------

def _scrypt(passphrase: str, salt: bytes, log_n: int, r: int, p: int) -> bytes:
    n = 1 << log_n
    return hashlib.scrypt(passphrase.encode("utf-8"), salt=salt, n=n, r=r, p=p,
                          maxmem=256 * r * n + 1024 * 1024, dklen=32)


def hash_passphrase(passphrase: str, *, log_n: int = 15, salt: bytes | None = None) -> str:
    if not isinstance(passphrase, str) or len(passphrase) < MIN_PASSPHRASE_CHARS:
        raise ConfigError("passphrase must have at least %d characters" % MIN_PASSPHRASE_CHARS)
    salt = salt if salt is not None else secrets.token_bytes(16)
    digest = _scrypt(passphrase, salt, log_n, 8, 1)
    return "scrypt:%d:8:1:%s:%s" % (log_n, b64e(salt), b64e(digest))


def parse_passphrase_hash(stored: str):
    parts = stored.split(":") if isinstance(stored, str) else []
    if len(parts) != 6 or parts[0] != "scrypt":
        raise ConfigError("invalid passphrase hash")
    try:
        log_n, r, p = int(parts[1]), int(parts[2]), int(parts[3])
        salt, digest = b64d(parts[4]), b64d(parts[5])
    except ValueError:
        raise ConfigError("invalid passphrase hash") from None
    if not (14 <= log_n <= 20 and r == 8 and p == 1 and len(salt) >= 16 and len(digest) == 32):
        raise ConfigError("invalid passphrase hash parameters")
    return log_n, r, p, salt, digest


def verify_passphrase(stored: str, candidate: str) -> bool:
    log_n, r, p, salt, digest = parse_passphrase_hash(stored)
    if not isinstance(candidate, str) or not candidate or len(candidate) > 1024:
        return False
    return hmac.compare_digest(_scrypt(candidate, salt, log_n, r, p), digest)


# --- configuration --------------------------------------------------------

@dataclass(frozen=True)
class Config:
    public_base: str
    signing_key: bytes
    passphrase_hash: str
    state_db: str
    upstream_token: str
    listen_host: str = "127.0.0.1"
    listen_port: int = 8080
    planner_token: str = ""
    opencode_redirect_uri: str = ""

    @property
    def allowed_redirect_uris(self) -> tuple:
        """Fixed claude.ai callback plus the optional OpenCode loopback callback."""
        if self.opencode_redirect_uri:
            return (CLAUDE_REDIRECT_URI, self.opencode_redirect_uri)
        return (CLAUDE_REDIRECT_URI,)

    @property
    def resource(self) -> str:
        return self.public_base + MCP_PATH

    @property
    def planner_resource(self) -> str:
        return self.public_base + PLANNER_PATH

    @property
    def planner_enabled(self) -> bool:
        return bool(self.planner_token)

    @property
    def resources(self) -> tuple:
        """Resource URLs this gateway serves; a token is valid for exactly one."""
        return (self.resource, self.planner_resource) if self.planner_enabled else (self.resource,)

    @property
    def public_host(self) -> str:
        return urlsplit(self.public_base).hostname


def _public_base(value: str) -> str:
    if not isinstance(value, str) or len(value) > 256:
        raise ConfigError("OAUTH_PUBLIC_BASE_URL invalid")
    parts = urlsplit(value)
    host = parts.hostname or ""
    if (parts.scheme != "https" or parts.path not in ("",) or parts.query or parts.fragment
            or parts.username or parts.password or parts.port is not None
            or not _HOST.fullmatch(host) or parts.netloc != host):
        raise ConfigError("OAUTH_PUBLIC_BASE_URL must be https://<lowercase-host> without path or port")
    return "https://" + host


def _opencode_redirect(value: str) -> str:
    """Exactly one loopback callback for OpenCode, never a wildcard."""
    if not isinstance(value, str) or len(value) > 256:
        raise ConfigError("OAUTH_OPENCODE_REDIRECT_URI invalid")
    parts = urlsplit(value)
    host = parts.hostname or ""
    if (parts.scheme != "http" or host not in ("127.0.0.1", "localhost")
            or parts.path != OPENCODE_REDIRECT_PATH or parts.query or parts.fragment
            or parts.username or parts.password or parts.port is None
            or not 1024 <= parts.port <= 65535
            or parts.netloc != host + ":" + str(parts.port)):
        raise ConfigError("OAUTH_OPENCODE_REDIRECT_URI must be "
                          "http://127.0.0.1:<port>/callback or http://localhost:<port>/callback")
    return value


def load_config(env=None) -> Config:
    env = os.environ if env is None else env
    try:
        key = bytes.fromhex(env.get("OAUTH_SIGNING_KEY", ""))
    except ValueError:
        raise ConfigError("OAUTH_SIGNING_KEY must be hex") from None
    if len(key) < 32:
        raise ConfigError("OAUTH_SIGNING_KEY must have at least 32 bytes")
    stored = env.get("OAUTH_ADMIN_PASSPHRASE_SCRYPT", "")
    parse_passphrase_hash(stored)
    token = env.get("UNRAID_READONLY_MCP_TOKEN", "")
    if len(token.encode("utf-8")) < 32 or any(c in token for c in "\r\n "):
        raise ConfigError("UNRAID_READONLY_MCP_TOKEN must have at least 32 bytes")
    state_db = env.get("OAUTH_STATE_DB", "")
    if not state_db.startswith("/") or "\x00" in state_db:
        raise ConfigError("OAUTH_STATE_DB must be an absolute path")
    host = env.get("OAUTH_LISTEN_HOST", "127.0.0.1")
    if host not in ("127.0.0.1", "0.0.0.0"):
        raise ConfigError("OAUTH_LISTEN_HOST must be 127.0.0.1 or 0.0.0.0")
    try:
        port = int(env.get("OAUTH_LISTEN_PORT", "8080"))
    except ValueError:
        raise ConfigError("OAUTH_LISTEN_PORT invalid") from None
    if not 1024 <= port <= 65535:
        raise ConfigError("OAUTH_LISTEN_PORT must be 1024-65535")
    planner_token = env.get("PLANNER_MCP_TOKEN", "")
    if planner_token:
        if (len(planner_token.encode("utf-8")) < 32 or " " in planner_token
                or not planner_token.isascii() or not planner_token.isprintable()
                or hmac.compare_digest(planner_token.encode("utf-8"), token.encode("utf-8"))):
            raise ConfigError("PLANNER_MCP_TOKEN must have at least 32 bytes and differ from the unraid token")
    opencode_redirect = env.get("OAUTH_OPENCODE_REDIRECT_URI", "")
    if opencode_redirect:
        opencode_redirect = _opencode_redirect(opencode_redirect)
    return Config(_public_base(env.get("OAUTH_PUBLIC_BASE_URL", "")), key, stored,
                  state_db, token, host, port, planner_token, opencode_redirect)


# --- refresh token store ------------------------------------------------------

class RefreshStore:
    """SQLite store of SHA-256 refresh-token hashes with rotation and reuse detection."""

    def __init__(self, path: str):
        self._lock = threading.Lock()
        self._db = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
        self._db.execute("PRAGMA journal_mode=DELETE")
        self._db.execute(
            "CREATE TABLE IF NOT EXISTS refresh (hash TEXT PRIMARY KEY, family TEXT NOT NULL,"
            " client_hash TEXT NOT NULL, scope TEXT NOT NULL, resource TEXT NOT NULL,"
            " expires INTEGER NOT NULL, used INTEGER NOT NULL DEFAULT 0)")

    @staticmethod
    def _h(value: str) -> str:
        return hashlib.sha256(value.encode("utf-8")).hexdigest()

    def issue(self, family: str, client_id: str, scope: str, resource: str, now: int) -> str:
        token = "r1." + b64e(secrets.token_bytes(32))
        with self._lock:
            self._db.execute("DELETE FROM refresh WHERE expires <= ?", (now,))
            count = self._db.execute("SELECT COUNT(*) FROM refresh").fetchone()[0]
            if count >= MAX_REFRESH_ROWS:
                self._db.execute("DELETE FROM refresh WHERE hash IN (SELECT hash FROM refresh"
                                 " ORDER BY expires LIMIT ?)", (count - MAX_REFRESH_ROWS + 1,))
            self._db.execute("INSERT INTO refresh VALUES (?,?,?,?,?,?,0)",
                             (self._h(token), family, self._h(client_id), scope, resource,
                              now + REFRESH_TTL))
        return token

    def rotate(self, token: str, client_id: str, now: int):
        if not isinstance(token, str) or not token.startswith("r1.") or len(token) > 128:
            raise OAuthError("invalid_grant", "unknown refresh token")
        with self._lock:
            row = self._db.execute("SELECT family, client_hash, scope, resource, expires, used"
                                   " FROM refresh WHERE hash = ?", (self._h(token),)).fetchone()
            if row is None:
                raise OAuthError("invalid_grant", "unknown refresh token")
            family, client_hash, scope, resource, expires, used = row
            if used:
                self._db.execute("DELETE FROM refresh WHERE family = ?", (family,))
                raise OAuthError("invalid_grant", "refresh token reuse; grant revoked")
            if expires <= now or not hmac.compare_digest(client_hash, self._h(client_id)):
                raise OAuthError("invalid_grant", "refresh token expired or not issued to client")
            self._db.execute("UPDATE refresh SET used = 1 WHERE hash = ?", (self._h(token),))
        return family, scope, resource

    def family_size(self, family: str) -> int:
        with self._lock:
            return self._db.execute("SELECT COUNT(*) FROM refresh WHERE family = ?",
                                    (family,)).fetchone()[0]


# --- gateway logic ----------------------------------------------------------

@dataclass(frozen=True)
class AuthRequest:
    client_id: str
    redirect_uri: str
    code_challenge: str
    scope: str
    resource: str
    state: str | None


class Gateway:
    def __init__(self, config: Config, *, now: Callable[[], float] = time.time,
                 store: RefreshStore | None = None):
        self.config = config
        self._now = now
        self._store = store if store is not None else RefreshStore(config.state_db)
        self._codes: dict[str, dict] = {}
        self._lock = threading.Lock()
        self._failures = 0
        self._locked_until = 0.0

    # signing ---------------------------------------------------------------
    def _key(self, kind: str) -> bytes:
        return hmac.new(self.config.signing_key, _KEY_DOMAIN + kind.encode(), hashlib.sha256).digest()

    def _sign(self, kind: str, payload: dict) -> str:
        body = b64e(json.dumps(payload, sort_keys=True, separators=(",", ":")).encode())
        mac = hmac.new(self._key(kind), (kind + "." + body).encode(), hashlib.sha256).digest()
        return "%s.%s.%s" % (kind, body, b64e(mac))

    def _verify(self, kind: str, token) -> dict | None:
        if not isinstance(token, str) or len(token) > 2048:
            return None
        parts = token.split(".")
        if len(parts) != 3 or parts[0] != kind:
            return None
        try:
            mac = b64d(parts[2])
        except ValueError:
            return None
        expected = hmac.new(self._key(kind), (kind + "." + parts[1]).encode(), hashlib.sha256).digest()
        if not hmac.compare_digest(mac, expected):
            return None
        try:
            payload = json.loads(b64d(parts[1]))
        except (ValueError, UnicodeDecodeError):
            return None
        return payload if isinstance(payload, dict) else None

    def _t(self) -> int:
        return int(self._now())

    # metadata --------------------------------------------------------------
    @property
    def resource_metadata_url(self) -> str:
        return self.config.public_base + "/.well-known/oauth-protected-resource"

    def _resource(self, resource: str | None) -> str:
        resource = self.config.resource if resource is None else resource
        if resource not in self.config.resources:
            raise ValueError("unknown resource")
        return resource

    def metadata_url_for(self, resource: str | None = None) -> str:
        resource = self._resource(resource)
        suffix = "" if resource == self.config.resource else PLANNER_PATH
        return self.config.public_base + "/.well-known/oauth-protected-resource" + suffix

    def protected_resource_metadata(self, resource: str | None = None) -> dict:
        return {"resource": self._resource(resource),
                "authorization_servers": [self.config.public_base],
                "bearer_methods_supported": ["header"],
                "scopes_supported": [SCOPE]}

    def authorization_server_metadata(self) -> dict:
        base = self.config.public_base
        return {"issuer": base,
                "authorization_endpoint": base + "/authorize",
                "token_endpoint": base + "/token",
                "registration_endpoint": base + "/register",
                "response_types_supported": ["code"],
                "grant_types_supported": ["authorization_code", "refresh_token"],
                "code_challenge_methods_supported": ["S256"],
                "token_endpoint_auth_methods_supported": ["none"],
                "scopes_supported": [SCOPE],
                "authorization_response_iss_parameter_supported": True}

    def www_authenticate(self, error: str | None = None, resource: str | None = None) -> str:
        value = 'Bearer resource_metadata="%s", scope="%s"' % (self.metadata_url_for(resource), SCOPE)
        if error:
            value += ', error="%s"' % error
        return value

    # registration ---------------------------------------------------------
    def register(self, body: bytes) -> dict:
        try:
            meta = json.loads(body.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            raise OAuthError("invalid_client_metadata", "body must be JSON") from None
        if not isinstance(meta, dict):
            raise OAuthError("invalid_client_metadata", "body must be a JSON object")
        uris = meta.get("redirect_uris")
        if (not isinstance(uris, list) or not uris or len(uris) > 4
                or not all(isinstance(u, str) for u in uris)):
            raise OAuthError("invalid_redirect_uri", "redirect_uris required")
        if any(u not in self.config.allowed_redirect_uris for u in uris):
            raise OAuthError("invalid_redirect_uri", "redirect_uri not allowed")
        method = meta.get("token_endpoint_auth_method", "none")
        if method != "none":
            raise OAuthError("invalid_client_metadata", "only public clients (none) are supported")
        for field, allowed in (("grant_types", {"authorization_code", "refresh_token"}),
                               ("response_types", {"code"})):
            value = meta.get(field)
            if value is not None and (not isinstance(value, list) or not set(value) <= allowed):
                raise OAuthError("invalid_client_metadata", "unsupported " + field)
        now = self._t()
        uris = sorted(set(uris))
        client_id = self._sign("c", {"r": uris, "iat": now, "n": b64e(secrets.token_bytes(9))})
        out = {"client_id": client_id, "client_id_issued_at": now, "redirect_uris": uris,
               "grant_types": ["authorization_code", "refresh_token"],
               "response_types": ["code"], "token_endpoint_auth_method": "none"}
        name = meta.get("client_name")
        if isinstance(name, str) and name:
            out["client_name"] = name[:64]
        return out

    def _client(self, client_id) -> dict | None:
        payload = self._verify("c", client_id)
        if payload is None or not isinstance(payload.get("r"), list):
            return None
        return payload

    # authorization --------------------------------------------------------
    def validate_authorize(self, params: dict) -> AuthRequest:
        client = self._client(params.get("client_id"))
        if client is None:
            raise AuthorizeError("invalid_client", "Unbekannter Client.")
        redirect = params.get("redirect_uri")
        if redirect not in client["r"] or redirect not in self.config.allowed_redirect_uris:
            raise AuthorizeError("invalid_request", "Unzulässige Redirect-URI.")
        state = params.get("state")
        if state is not None and (not isinstance(state, str) or len(state) > 512):
            raise AuthorizeError("invalid_request", "state too long")

        def fail(error, description):
            return AuthorizeError(error, description, self._error_redirect(redirect, error, state))

        if params.get("response_type") != "code":
            raise fail("unsupported_response_type", "response_type must be code")
        if params.get("code_challenge_method") != "S256":
            raise fail("invalid_request", "PKCE S256 required")
        challenge = params.get("code_challenge")
        if not isinstance(challenge, str) or not _PKCE_CHALLENGE.fullmatch(challenge):
            raise fail("invalid_request", "code_challenge invalid")
        scope = params.get("scope") or SCOPE
        if not set(scope.split()) <= {SCOPE}:
            raise fail("invalid_scope", "only %s is available" % SCOPE)
        resource = params.get("resource") or self.config.resource
        if resource not in self.config.resources:
            raise fail("invalid_target", "unknown resource")
        return AuthRequest(params["client_id"], redirect, challenge, SCOPE, resource, state)

    def _error_redirect(self, redirect: str, error: str, state: str | None) -> str:
        query = {"error": error, "iss": self.config.public_base}
        if state is not None:
            query["state"] = state
        return redirect + "?" + urlencode(query)

    def locked(self) -> bool:
        with self._lock:
            return self._now() < self._locked_until

    def approve(self, params: dict, passphrase: str) -> str:
        """Validate the request and passphrase; return the redirect URL with a code."""
        request = self.validate_authorize(params)
        with self._lock:
            if self._now() < self._locked_until:
                raise AuthorizeError("temporarily_unavailable",
                                     "Zu viele Fehlversuche. Bitte später erneut versuchen.")
        ok = verify_passphrase(self.config.passphrase_hash, passphrase)
        with self._lock:
            if not ok:
                self._failures += 1
                if self._failures >= MAX_FAILURES:
                    self._failures = 0
                    self._locked_until = self._now() + LOCKOUT_SECONDS
                raise AuthorizeError("access_denied", "Passphrase falsch.")
            self._failures = 0
            now = self._now()
            for key in [k for k, v in self._codes.items() if v["exp"] <= now]:
                del self._codes[key]
            if len(self._codes) >= MAX_PENDING_CODES:
                raise AuthorizeError("temporarily_unavailable", "Zu viele offene Anfragen.")
            code = b64e(secrets.token_bytes(32))
            self._codes[hashlib.sha256(code.encode()).hexdigest()] = {
                "client_id": request.client_id, "redirect_uri": request.redirect_uri,
                "challenge": request.code_challenge, "scope": request.scope,
                "resource": request.resource, "exp": now + CODE_TTL}
        query = {"code": code, "iss": self.config.public_base}
        if request.state is not None:
            query["state"] = request.state
        return request.redirect_uri + "?" + urlencode(query)

    def consent_page(self, request: AuthRequest, params: dict, error: str | None = None) -> str:
        hidden = "".join(
            '<input type="hidden" name="%s" value="%s">' % (html.escape(k), html.escape(v))
            for k, v in sorted(params.items())
            if k in ("client_id", "redirect_uri", "response_type", "code_challenge",
                     "code_challenge_method", "scope", "resource", "state") and isinstance(v, str))
        target = html.escape(urlsplit(request.redirect_uri).hostname or "")
        what = ("den Update-Planer (Release- und Versionsdaten)"
                if request.resource == self.config.planner_resource and self.config.planner_enabled
                else "den Unraid-MCP (Version, Container- und Netzwerkliste)")
        message = '<p class="err">%s</p>' % html.escape(error) if error else ""
        return ("<!DOCTYPE html><html lang=\"de\"><head><meta charset=\"utf-8\">"
                "<meta name=\"viewport\" content=\"width=device-width, initial-scale=1\">"
                "<title>Unraid read-only MCP freigeben</title><style>"
                "body{font-family:system-ui,sans-serif;max-width:28rem;margin:3rem auto;padding:0 1rem}"
                "input[type=password]{width:100%%;padding:.6rem;font-size:1rem;box-sizing:border-box}"
                "button{margin-top:1rem;padding:.6rem 1.2rem;font-size:1rem}.err{color:#b00020}"
                "</style></head><body><h1>Zugriff freigeben</h1>"
                "<p><strong>%s</strong> möchte <strong>nur lesend</strong> auf %s "
                "zugreifen.</p>%s"
                "<form method=\"post\" action=\"/authorize\">%s"
                "<label for=\"p\">Freigabe-Passphrase</label>"
                "<input id=\"p\" type=\"password\" name=\"passphrase\" autocomplete=\"current-password\" required autofocus>"
                "<button type=\"submit\">Freigeben</button></form></body></html>"
                % (target, what, message, hidden))

    # token ----------------------------------------------------------------
    def token(self, form: dict) -> dict:
        grant = form.get("grant_type")
        client_id = form.get("client_id")
        if self._client(client_id) is None:
            raise OAuthError("invalid_client", "unknown client", status=401)
        now = self._t()
        if grant == "authorization_code":
            code, verifier = form.get("code"), form.get("code_verifier")
            if not isinstance(code, str) or not isinstance(verifier, str) or len(code) > 128:
                raise OAuthError("invalid_request", "code and code_verifier required")
            with self._lock:
                record = self._codes.pop(hashlib.sha256(code.encode()).hexdigest(), None)
            if record is None or record["exp"] <= now:
                raise OAuthError("invalid_grant", "code invalid, used or expired")
            if record["client_id"] != client_id or record["redirect_uri"] != form.get("redirect_uri"):
                raise OAuthError("invalid_grant", "code not issued to this client/redirect")
            if not _PKCE_VERIFIER.fullmatch(verifier) or not hmac.compare_digest(
                    b64e(hashlib.sha256(verifier.encode("ascii")).digest()), record["challenge"]):
                raise OAuthError("invalid_grant", "PKCE verification failed")
            resource = form.get("resource") or record["resource"]
            if resource != record["resource"]:
                raise OAuthError("invalid_target", "resource mismatch")
            family = b64e(secrets.token_bytes(12))
            return self._issue(family, client_id, record["scope"], resource, now)
        if grant == "refresh_token":
            family, scope, resource = self._store.rotate(form.get("refresh_token"), client_id, now)
            if resource not in self.config.resources:
                raise OAuthError("invalid_target", "unknown resource")
            requested_resource = form.get("resource")
            if requested_resource and requested_resource != resource:
                raise OAuthError("invalid_target", "resource mismatch")
            requested = form.get("scope")
            if requested and not set(requested.split()) <= set(scope.split()):
                raise OAuthError("invalid_scope", "scope exceeds grant")
            return self._issue(family, client_id, scope, resource, now)
        raise OAuthError("unsupported_grant_type", "authorization_code or refresh_token only")

    def _issue(self, family: str, client_id: str, scope: str, resource: str, now: int) -> dict:
        access = self._sign("a", {"aud": resource, "scope": scope, "iat": now,
                                  "exp": now + ACCESS_TTL, "fam": family,
                                  "jti": b64e(secrets.token_bytes(9))})
        refresh = self._store.issue(family, client_id, scope, resource, now)
        return {"access_token": access, "token_type": "Bearer", "expires_in": ACCESS_TTL,
                "refresh_token": refresh, "scope": scope}

    def upstream_token_for(self, resource: str) -> str:
        """Upstream bearer of exactly this resource; never the other one's."""
        if resource == self.config.resource:
            return self.config.upstream_token
        if resource == self.config.planner_resource and self.config.planner_enabled:
            return self.config.planner_token
        raise ValueError("unknown resource")

    # resource access ------------------------------------------------------
    def check_access(self, authorization, resource: str | None = None) -> str | None:
        """Return None if authorized, else an RFC 6750 error code ('' = no token).

        A token is valid only for the resource it was issued for (``aud``).
        """
        resource = self.config.resource if resource is None else resource
        if resource not in self.config.resources:
            return "invalid_token"
        if not isinstance(authorization, str) or not authorization.startswith("Bearer "):
            return ""
        payload = self._verify("a", authorization[7:].strip())
        if payload is None:
            return "invalid_token"
        exp = payload.get("exp")
        if not isinstance(exp, int) or exp <= self._t():
            return "invalid_token"
        if payload.get("aud") != resource or SCOPE not in str(payload.get("scope")).split():
            return "invalid_token"
        return None
