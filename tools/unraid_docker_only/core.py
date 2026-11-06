"""Fail-closed Docker-only GraphQL and independent signed write approvals."""
from __future__ import annotations
import hmac
import json
import re
import sqlite3
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

# Fixed documents against published Unraid API v4.35.1; verify installed 7.3.4.
LIST = 'query { docker { containers { id names state status } } }'
GET = 'query ($id: PrefixedID!) { docker { container(id:$id) { id names state status } } }'
START = 'mutation ($id: PrefixedID!) { docker { start(id:$id) { id names state status } } }'
STOP = 'mutation ($id: PrefixedID!) { docker { stop(id:$id) { id names state status } } }'
DOCUMENTS = {'list': LIST, 'get': GET, 'start': START, 'stop': STOP}
FULL_ID = re.compile(r'(?:docker:)?[0-9a-f]{64}\Z')
NAME = re.compile(r'[a-zA-Z0-9][a-zA-Z0-9_.-]{0,127}\Z')

class Denied(ValueError):
    """Reject without performing a write."""

def allowed_targets(config: dict[str, Any]) -> dict[str, str]:
    if set(config) != {'containers'} or not isinstance(config['containers'], dict):
        raise Denied('Invalid allowlist')
    targets = config['containers']
    if not targets or len(targets) > 32 or len(set(map(str, targets.values()))) != len(targets):
        raise Denied('Invalid target count or duplicates')
    for name, cid in targets.items():
        if not isinstance(name, str) or not NAME.fullmatch(name):
            raise Denied('Invalid name')
        if not isinstance(cid, str) or not FULL_ID.fullmatch(cid):
            raise Denied('Full immutable Docker ID required')
        if name.casefold() in {'unraid-mcp', 'unraid-docker-only', 'tunnel-client'}:
            raise Denied('Management container excluded')
    return dict(targets)

def load_targets(path: Path) -> dict[str, str]:
    return allowed_targets(json.loads(path.read_text(encoding='utf-8')))

def verified(container: Any, name: str, cid: str) -> dict[str, str]:
    if not isinstance(container, dict):
        raise Denied('Container not found')
    observed_id, names = container.get('id'), container.get('names')
    if not isinstance(observed_id, str) or not hmac.compare_digest(observed_id, cid):
        raise Denied('Container identity changed')
    if not isinstance(names, list) or not all(isinstance(n, str) for n in names):
        raise Denied('Invalid names')
    if [n.removeprefix('/') for n in names] != [name]:
        raise Denied('Renamed or aliased container')
    return {'id': observed_id, 'name': name, 'state': str(container.get('state', '')),
            'status': str(container.get('status', ''))}

class UnraidGraphQL:
    """Only fixed operations, verified TLS, bounded response, no arbitrary query."""
    def __init__(self, url: str, api_key: str):
        parsed = urllib.parse.urlsplit(url)
        if (parsed.scheme != 'https' or not parsed.hostname or parsed.username
                or parsed.password or parsed.query or parsed.fragment
                or parsed.path not in ('', '/', '/graphql')):
            raise Denied('Only Unraid HTTPS origin or /graphql supported')
        if not api_key or len(api_key) < 12:
            raise Denied('Missing API key')
        self.url = url.rstrip('/') if parsed.path == '/graphql' else url.rstrip('/') + '/graphql'
        self.api_key = api_key

    def execute(self, kind: str, cid: str | None = None) -> dict[str, Any]:
        if kind not in DOCUMENTS or (kind != 'list' and (not cid or not FULL_ID.fullmatch(cid))):
            raise Denied('Unsupported operation or identifier')
        payload = json.dumps({'query': DOCUMENTS[kind],
            'variables': {} if kind == 'list' else {'id': cid}}).encode()
        request = urllib.request.Request(self.url, payload,
            headers={'Content-Type': 'application/json', 'Accept': 'application/json',
                     'x-api-key': self.api_key}, method='POST')
        try:
            with urllib.request.urlopen(request, timeout=10) as response:
                if response.status != 200:
                    raise Denied('GraphQL transport error')
                body = response.read(256 * 1024 + 1)
        except (urllib.error.URLError, OSError) as exc:
            raise Denied('Unraid API unavailable') from exc
        if len(body) > 256 * 1024:
            raise Denied('Oversized GraphQL response')
        try:
            result = json.loads(body)
        except (UnicodeError, ValueError) as exc:
            raise Denied('Invalid GraphQL payload') from exc
        if not isinstance(result, dict) or result.get('errors') or not isinstance(result.get('data'), dict):
            raise Denied('GraphQL errors')
        return result['data']

class ApprovalStore:
    """MCP process has only Ed25519 PUBLIC key; local operator signs permits."""
    def __init__(self, db_path: Path, public_key: Ed25519PublicKey):
        self.db_path, self.public_key = Path(db_path), public_key
        if not self.db_path.is_absolute() or self.db_path.is_symlink():
            raise Denied('Approval database path invalid')

    def _open(self) -> sqlite3.Connection:
        db = sqlite3.connect(self.db_path, timeout=5, isolation_level=None)
        db.execute('CREATE TABLE IF NOT EXISTS approvals (name TEXT NOT NULL, cid TEXT NOT NULL, action TEXT NOT NULL, issued INTEGER NOT NULL, expires INTEGER NOT NULL, nonce TEXT NOT NULL UNIQUE, signature BLOB NOT NULL, used INTEGER NOT NULL DEFAULT 0)')
        return db

    @staticmethod
    def message(name: str, cid: str, action: str, issued: int, expires: int, nonce: str) -> bytes:
        return json.dumps({'action': action, 'cid': cid, 'expires': expires, 'issued': issued,
                           'name': name, 'nonce': nonce},
                          sort_keys=True, separators=(',', ':')).encode()

    def consume(self, name: str, cid: str, action: str, now: int | None = None) -> bool:
        when = int(time.time()) if now is None else now
        with self._open() as db:
            db.execute('BEGIN IMMEDIATE')
            rows = db.execute('SELECT rowid,issued,expires,nonce,signature FROM approvals WHERE name=? AND cid=? AND action=? AND expires>? AND used=0 ORDER BY rowid LIMIT 32',
                              (name, cid, action, when)).fetchall()
            for rowid, issued, expires, nonce, signature in rows:
                if not isinstance(issued, int) or not isinstance(expires, int) or not (issued <= when < expires <= issued + 120):
                    continue
                if not isinstance(nonce, str) or not re.fullmatch(r'[0-9a-f]{64}', nonce):
                    continue
                try:
                    self.public_key.verify(signature, self.message(name, cid, action, issued, expires, nonce))
                except (InvalidSignature, ValueError, TypeError):
                    continue
                updated = db.execute('UPDATE approvals SET used=1 WHERE rowid=? AND used=0', (rowid,))
                if updated.rowcount == 1:
                    return True
            return False

class DockerOnly:
    def __init__(self, graphql: Any, targets: dict[str, str], approvals: ApprovalStore):
        self.graphql = graphql
        self.targets = allowed_targets({'containers': targets})
        self.approvals = approvals

    def _identity(self, name: str) -> dict[str, str]:
        if name not in self.targets:
            raise Denied('Container not allowed')
        cid = self.targets[name]
        data = self.graphql.execute('get', cid)
        docker = data.get('docker')
        if not isinstance(docker, dict):
            raise Denied('Invalid Docker response')
        return verified(docker.get('container'), name, cid)

    def docker_list_allowed(self) -> list[dict[str, str]]:
        data = self.graphql.execute('list')
        docker = data.get('docker')
        containers = docker.get('containers') if isinstance(docker, dict) else None
        if not isinstance(containers, list):
            raise Denied('Invalid Docker list')
        index = {c.get('id'): c for c in containers if isinstance(c, dict) and isinstance(c.get('id'), str)}
        output = []
        for name, cid in self.targets.items():
            if cid in index:
                output.append(verified(index[cid], name, cid))
        return output

    def docker_get_status(self, name: str) -> dict[str, str]:
        return self._identity(name)

    def _mutate(self, name: str, action: str) -> dict[str, str]:
        current = self._identity(name)
        state = current['state'].lower()
        if action == 'start' and state not in ('exited', 'created', 'stopped'):
            raise Denied('Container not stopped')
        if action == 'stop' and state != 'running':
            raise Denied('Container not running')
        # Burn approval before network I/O. No retry on ambiguous failures.
        if not self.approvals.consume(name, current['id'], action):
            raise Denied('Independent operator approval absent')
        data = self.graphql.execute(action, current['id'])
        docker = data.get('docker')
        if not isinstance(docker, dict):
            raise Denied('Invalid mutation response')
        return verified(docker.get(action), name, current['id'])

    def docker_start_allowed(self, name: str) -> dict[str, str]:
        return self._mutate(name, 'start')

    def docker_stop_allowed(self, name: str) -> dict[str, str]:
        return self._mutate(name, 'stop')
