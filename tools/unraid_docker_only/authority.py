"""Private Docker writer service: the MCP process has NO write key or permit DB.

Production access remains blocked until runtime/security/Unraid API verification.
"""
from __future__ import annotations

import hmac
import json
import os
import sqlite3
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from .core import ApprovalStore, Denied, UnraidGraphQL, allowed_targets, verified

MAX_BODY = 4096


class Authority:
    def __init__(self, graphql, targets, store: ApprovalStore, inbox: Path):
        self.graphql = graphql
        self.targets = allowed_targets({'containers': targets})
        self.store = store
        self.inbox = Path(inbox)
        if not self.inbox.is_absolute() or self.inbox.is_symlink() or not self.inbox.is_dir():
            raise Denied('Approval inbox must be an existing private directory')
        self.lock = threading.Lock()

    def _import_permits(self):
        # Read-only inbox belongs to the operator; the MCP worker has NO mount.
        paths = sorted(self.inbox.glob('*.json'))
        if len(paths) > 64:
            raise Denied('Too many pending permits')
        for path in paths:
            if path.is_symlink() or path.stat().st_size > MAX_BODY:
                raise Denied('Invalid permit file')
            try:
                item = json.loads(path.read_text(encoding='utf-8'))
                if set(item) != {'name', 'cid', 'action', 'issued', 'expires', 'nonce', 'signature'}:
                    raise Denied('Unexpected permit keys')
                name, cid, action = item['name'], item['cid'], item['action']
                if name not in self.targets or cid != self.targets[name] or action not in ('start', 'stop'):
                    continue
                if type(item['issued']) is not int or type(item['expires']) is not int:
                    raise Denied('Invalid permit dates')
                nonce = item['nonce']
                if not isinstance(nonce, str) or len(nonce) != 64 or not all(ch in '0123456789abcdef' for ch in nonce):
                    raise Denied('Invalid nonce')
                sig = bytes.fromhex(item['signature'])
                self.store.public_key.verify(sig, self.store.message(
                    name, cid, action, item['issued'], item['expires'], nonce))
                if not (item['issued'] <= time.time() < item['expires'] <= item['issued'] + 120):
                    continue
                with self.store._open() as db:
                    db.execute('INSERT OR IGNORE INTO approvals(name,cid,action,issued,expires,nonce,signature) VALUES(?,?,?,?,?,?,?)',
                        (name, cid, action, item['issued'], item['expires'], nonce, sig))
            except (KeyError, ValueError, TypeError, UnicodeError) as exc:
                raise Denied('Invalid permit file') from exc
            except Exception as exc:
                raise Denied('Permit signature or store invalid') from exc

    def execute(self, name: str, action: str):
        if type(name) is not str or type(action) is not str or name not in self.targets or action not in ('start', 'stop'):
            raise Denied('Operation not allowed')
        # Serialized across threads, and DB holds persistent replay state.
        with self.lock:
            cid = self.targets[name]
            data = self.graphql.execute('get', cid)
            docker = data.get('docker')
            current = verified(docker.get('container') if isinstance(docker, dict) else None, name, cid)
            if (action == 'start' and current['state'].lower() not in ('exited', 'created', 'stopped')) or (
                action == 'stop' and current['state'].lower() != 'running'):
                raise Denied('Container state incompatible')
            self._import_permits()
            # Durable and atomic consumption BEFORE making a write.
            if not self.store.consume(name, cid, action):
                raise Denied('Independent operator permit missing or spent')
            try:
                outcome = self.graphql.execute(action, cid)
            except Exception as exc:
                raise Denied('Mutation result unknown; never auto-retry') from exc
            docker = outcome.get('docker')
            return verified(docker.get(action) if isinstance(docker, dict) else None, name, cid)


def make_handler(authority: Authority, bearer: str):
    if len(bearer.encode()) < 32:
        raise Denied('Authority token too short')
    encoded = ('Bearer ' + bearer).encode()
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, fmt, *args):
            pass  # Never log authorization headers or sensitive data.
        def do_GET(self):
            self.send_error(405)
        def do_POST(self):
            raw_token = self.headers.get('Authorization', '').encode()
            if not hmac.compare_digest(raw_token, encoded):
                self.send_error(401)
                return
            if self.path != '/execute' or self.headers.get('Content-Type') != 'application/json':
                self.send_error(404)
                return
            length = self.headers.get('Content-Length', '')
            if not length.isdecimal() or not (1 <= int(length) <= MAX_BODY):
                self.send_error(413)
                return
            try:
                payload = json.loads(self.rfile.read(int(length)))
                if not isinstance(payload, dict) or set(payload) != {'name', 'action'}:
                    raise Denied('Invalid payload')
                result = authority.execute(payload['name'], payload['action'])
                data = json.dumps(result).encode()
                self.send_response(200)
                self.send_header('Content-Type', 'application/json')
                self.send_header('Content-Length', str(len(data)))
                self.end_headers()
                self.wfile.write(data)
            except Exception:
                self.send_error(403)
    return Handler


def main():
    from .core import load_targets
    key = serialization.load_pem_public_key(Path(os.environ['AUTHORITY_PUBLIC_KEY']).read_bytes())
    if not isinstance(key, Ed25519PublicKey):
        raise Denied('Invalid signing public key')
    executor = Authority(UnraidGraphQL(os.environ['UNRAID_URL'], os.environ['UNRAID_WRITE_API_KEY']),
        load_targets(Path(os.environ['AUTHORITY_ALLOWLIST'])),
        ApprovalStore(Path(os.environ['AUTHORITY_DB']), key),
        Path(os.environ['AUTHORITY_APPROVAL_INBOX']))
    server = ThreadingHTTPServer(('0.0.0.0', 3900),
                                 make_handler(executor, os.environ['AUTHORITY_INTERNAL_TOKEN']))
    server.serve_forever()

if __name__ == '__main__':
    main()
