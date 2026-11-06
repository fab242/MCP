"""Reference consume service to run on an INDEPENDENT trusted host.

Not part of the Unraid Compose stack. The service must be provisioned
separately with an independently administered persistent disk, backups and
HTTPS-terminating trusted reverse proxy. Unraid host/backup restore must NOT
be able to modify this ledger. Compromise of this remote host is out of scope.
This module never issues an approval and contains no Docker/Unraid credentials.
"""
from __future__ import annotations
import hmac
import json
import os
import re
import sqlite3
import stat
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from .core import Denied

SCHEMA = """CREATE TABLE consume_events(
    authority_id TEXT NOT NULL,
    request_id TEXT NOT NULL,
    nonce TEXT NOT NULL,
    consumed_at INTEGER NOT NULL DEFAULT (strftime('%s','now')),
    PRIMARY KEY(authority_id,request_id),
    UNIQUE(authority_id,nonce)
) WITHOUT ROWID"""
AUTH_ID = re.compile(r'[a-zA-Z0-9][a-zA-Z0-9_.-]{0,127}\Z')
REQUEST_ID = re.compile(r'[0-9a-f]{32}\Z')
NONCE = re.compile(r'[0-9a-f]{64}\Z')

class ExternalLedger:
    def __init__(self, path: Path, allowed_authority: str):
        self.path = Path(path)
        if (not self.path.is_absolute() or self.path.is_symlink() or
                not self.path.is_file() or self.path.stat().st_mode & 0o022):
            raise Denied('Existing protected, independent ledger required')
        if not isinstance(allowed_authority, str) or not AUTH_ID.fullmatch(allowed_authority):
            raise Denied('Invalid fixed authority identity')
        self.authority = allowed_authority
        # Fail closed on missing schema: never recreate a missing DB after restore.
        with sqlite3.connect(self.path) as db:
            db.execute('PRAGMA query_only=ON')
            tables = db.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
            if tables != [('consume_events',)]:
                raise Denied('Missing or unexpected ledger schema')

    @staticmethod
    def initialize_new(path: Path) -> None:
        """Administrative one-time provisioning API; NEVER invoked at runtime."""
        path = Path(path)
        if not path.is_absolute() or path.exists() or path.is_symlink():
            raise Denied('Refuse to overwrite or silently restore a consume ledger')
        # O_EXCL avoids replacing a path following a race/symlink.
        fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        os.close(fd)
        try:
            with sqlite3.connect(path) as db:
                db.execute('PRAGMA journal_mode=DELETE')
                db.execute('PRAGMA synchronous=FULL')
                db.execute(SCHEMA)
                db.commit()
        except Exception:
            path.unlink(missing_ok=True)
            raise

    def consume_if_unused(self, authority_id: str, request_id: str, nonce: str) -> bool:
        if (authority_id != self.authority or
                type(request_id) is not str or not REQUEST_ID.fullmatch(request_id)
                or type(nonce) is not str or not NONCE.fullmatch(nonce)):
            raise Denied('Malformed or cross-tenant consume request')
        try:
            with sqlite3.connect(self.path, timeout=5, isolation_level=None) as db:
                db.execute('PRAGMA journal_mode=DELETE')
                db.execute('PRAGMA synchronous=FULL')
                db.execute('BEGIN IMMEDIATE')
                try:
                    db.execute(
                        'INSERT INTO consume_events(authority_id,request_id,nonce) VALUES(?,?,?)',
                        (authority_id, request_id, nonce))
                    db.execute('COMMIT')
                    return True
                except sqlite3.IntegrityError:
                    db.execute('ROLLBACK')
                    return False
        except sqlite3.DatabaseError as exc:
            raise Denied('External ledger inaccessible or invalid') from exc


def make_handler(ledger: ExternalLedger, token: bytes):
    if type(token) is not bytes or len(token) < 32:
        raise Denied('Dedicated external anchor bearer required')
    expected = b'Bearer ' + token
    class Handler(BaseHTTPRequestHandler):
        protocol_version = 'HTTP/1.0'
        def setup(self):
            super().setup()
            self.connection.settimeout(3)
        def log_message(self, format, *args):
            pass
        def reply(self, status: int, body: bytes = b'{}'):
            self.send_response(status)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Cache-Control', 'no-store')
            self.send_header('Content-Length', str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        def do_GET(self):
            self.reply(405)
        def do_POST(self):
            authorization = self.headers.get('Authorization','').encode('utf-8','replace')[:1024]
            if not hmac.compare_digest(authorization, expected):
                return self.reply(401)
            if self.path != '/v1/consume' or self.headers.get('Content-Type') != 'application/json':
                return self.reply(404)
            length = self.headers.get('Content-Length','')
            if not length.isdecimal() or not 1 <= int(length) <= 256:
                return self.reply(413)
            try:
                request = json.loads(self.rfile.read(int(length)))
                if not isinstance(request, dict) or set(request) != {'authority_id','request_id','nonce'}:
                    raise Denied('Malformed consume request')
                recorded = ledger.consume_if_unused(
                    request['authority_id'], request['request_id'], request['nonce'])
                return self.reply(200 if recorded else 409, b'{"consumed":true}' if recorded else b'{}')
            except Exception:
                return self.reply(403)
    return Handler

def main():
    """Only local loopback, behind an independently configured HTTPS proxy.

    No automatic setup, key generation or public network listener is provided.
    """
    if os.environ.get('EXTERNAL_ANCHOR_OPERATOR_ACK') != 'independent-host-reviewed':
        raise Denied('Remote host isolation and approval unverified')
    ledger = ExternalLedger(Path(os.environ['EXTERNAL_LEDGER_DB']),
                            os.environ['EXTERNAL_ALLOWED_AUTHORITY_ID'])
    bearer = os.environ['EXTERNAL_ANCHOR_TOKEN'].encode()
    server = HTTPServer(('127.0.0.1', 3901), make_handler(ledger, bearer))
    server.serve_forever()

if __name__ == '__main__':
    main()
