"""Local-only integration and negative tests for independent operator / anchor.

HTTP connections are restricted to loopback in this test; no Unraid or external
service is reached. The remote anchor's HTTPS client uses mocked transport.
"""
from __future__ import annotations
import http.client
import json
import os
import stat
import tempfile
import threading
import unittest
from http.server import HTTPServer
from pathlib import Path
from urllib.error import HTTPError
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives import serialization
from tools.unraid_docker_only.operator_cli import issue as issue_operator_permit

from tools.unraid_docker_only.core import Denied
from tools.unraid_docker_only.operator import sign_permit
from tools.unraid_docker_only.secure import Permit
from tools.unraid_docker_only.operator_channel import OperatorInbox
from tools.unraid_docker_only.external_anchor import ExternalLedger, make_handler
from tools.unraid_docker_only.remote_anchor import RemoteConsumeAnchor

RID = 'b' * 32
NONCE = 'c' * 64
TOKEN = b'a' * 40
CID = 'docker:' + 'd' * 64

class OfflineOperatorAndAnchorTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.dbfile = self.root / 'remote-ledger.db'
        ExternalLedger.initialize_new(self.dbfile)
        self.ledger = ExternalLedger(self.dbfile, 'authorized-site')
        self.signer = Ed25519PrivateKey.generate()
        self.inbox = self.root / 'operator'
        self.inbox.mkdir(mode=0o700)

    def write_permit(self, request_id=RID):
        permit = Permit('authorized-site', request_id, 'sandbox', CID,
                        'start', 100, 160, NONCE)
        body = sign_permit(permit, self.signer, 110)
        path = self.inbox / (request_id + '.json')
        path.write_bytes(body)
        os.chmod(path, 0o600)
        return path, body

    def test_operator_issuer_uses_existing_key_and_never_overwrites_permit(self):
        keyfile = self.root / 'operator-private.pem'
        keyfile.write_bytes(self.signer.private_bytes(
            serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption()))
        os.chmod(keyfile, 0o600)
        allowlist = self.root / 'allowlist.json'
        allowlist.write_text(json.dumps({'containers': {'sandbox': CID}}))
        generated = issue_operator_permit(
            signing_key=keyfile, output_dir=self.inbox, allowlist=allowlist,
            authority_id='authorized-site', request_id=RID, name='sandbox',
            action='start', now=100)
        self.assertEqual(stat.S_IMODE(generated.stat().st_mode), 0o600)
        original = generated.read_bytes()
        self.assertEqual(OperatorInbox(self.inbox).get_signed_permit(RID), original)
        with self.assertRaises(FileExistsError):
            issue_operator_permit(
                signing_key=keyfile, output_dir=self.inbox, allowlist=allowlist,
                authority_id='authorized-site', request_id=RID, name='sandbox',
                action='start', now=100)
        self.assertEqual(generated.read_bytes(), original)

    def test_operator_issuer_denies_loose_key_permissions(self):
        keyfile = self.root / 'unprotected-key.pem'
        keyfile.write_bytes(self.signer.private_bytes(
            serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption()))
        os.chmod(keyfile, 0o644)
        allowlist = self.root / 'allowlist.json'
        allowlist.write_text(json.dumps({'containers': {'sandbox': CID}}))
        with self.assertRaises(Denied):
            issue_operator_permit(signing_key=keyfile, output_dir=self.inbox,
                allowlist=allowlist, authority_id='authorized-site',
                request_id=RID, name='sandbox', action='start', now=100)

    def test_operator_inbox_returns_exact_signed_envelope(self):
        path, body = self.write_permit()
        reader = OperatorInbox(self.inbox)
        self.assertEqual(reader.get_signed_permit(RID), body)

    def test_operator_inbox_rejects_traversal(self):
        self.write_permit()
        with self.assertRaises(Denied):
            OperatorInbox(self.inbox).get_signed_permit('../x')

    def test_operator_inbox_rejects_missing_permit(self):
        with self.assertRaises(Denied):
            OperatorInbox(self.inbox).get_signed_permit(RID)

    def test_operator_inbox_rejects_symlink(self):
        self.write_permit()
        link = self.inbox / ('e'*32 + '.json')
        link.symlink_to(self.inbox / (RID+'.json'))
        with self.assertRaises(Denied):
            OperatorInbox(self.inbox).get_signed_permit('e'*32)

    def test_operator_inbox_rejects_world_writable_file(self):
        path, _ = self.write_permit()
        os.chmod(path, 0o666)
        with self.assertRaises(Denied):
            OperatorInbox(self.inbox).get_signed_permit(RID)

    def test_operator_inbox_rejects_world_writable_directory(self):
        os.chmod(self.inbox, 0o777)
        with self.assertRaises(Denied):
            OperatorInbox(self.inbox)

    def test_external_ledger_replay_and_restart(self):
        self.assertTrue(self.ledger.consume_if_unused('authorized-site', RID, NONCE))
        restarted = ExternalLedger(self.dbfile, 'authorized-site')
        self.assertFalse(restarted.consume_if_unused('authorized-site', RID, NONCE))
        self.assertFalse(restarted.consume_if_unused('authorized-site', 'f'*32, NONCE))

    def test_external_ledger_concurrent_single_winner(self):
        outcomes = []
        threads = [threading.Thread(target=lambda: outcomes.append(
            self.ledger.consume_if_unused('authorized-site', RID, NONCE))) for _ in range(8)]
        for t in threads: t.start()
        for t in threads: t.join()
        self.assertEqual(outcomes.count(True), 1)
        self.assertEqual(outcomes.count(False), 7)

    def test_external_ledger_rejects_wrong_tenant(self):
        with self.assertRaises(Denied):
            self.ledger.consume_if_unused('other-site', RID, NONCE)

    def test_external_ledger_refuses_missing_db_or_recreate(self):
        missing = self.root / 'missing.db'
        with self.assertRaises(Denied):
            ExternalLedger(missing, 'authorized-site')
        with self.assertRaises(Denied):
            ExternalLedger.initialize_new(self.dbfile)

    def test_external_ledger_refuses_invalid_existing_schema(self):
        import sqlite3
        with sqlite3.connect(self.dbfile) as db:
            db.execute('DROP TABLE consume_events')
        with self.assertRaises(Denied):
            ExternalLedger(self.dbfile, 'authorized-site')

    def test_external_http_atomic_consume_and_replay(self):
        handler = make_handler(self.ledger, TOKEN)
        httpd = HTTPServer(('127.0.0.1', 0), handler)
        worker = threading.Thread(target=httpd.serve_forever, daemon=True)
        worker.start()
        try:
            def send(token):
                conn = http.client.HTTPConnection('127.0.0.1', httpd.server_port, timeout=2)
                body = json.dumps({'authority_id':'authorized-site',
                    'request_id':RID,'nonce':NONCE}).encode()
                conn.request('POST','/v1/consume',body,headers={
                    'Authorization':token,'Content-Type':'application/json'})
                response = conn.getresponse()
                result = response.status
                response.read()
                conn.close()
                return result
            self.assertEqual(send('Bearer wrong'), 401)
            self.assertEqual(send('Bearer ' + TOKEN.decode()), 200)
            self.assertEqual(send('Bearer ' + TOKEN.decode()), 409)
        finally:
            httpd.shutdown()
            httpd.server_close()
            worker.join(timeout=3)

    def test_remote_anchor_refuses_local_urls(self):
        for url in ('http://remote.example/v1/consume',
                    'https://localhost/v1/consume',
                    'https://docker-authority/v1/consume',
                    'https://remote.example/other'):
            with self.subTest(url=url), self.assertRaises(Denied):
                RemoteConsumeAnchor(url, 't'*40)

    def test_remote_anchor_confirms_only_explicit_success(self):
        class FakeResponse:
            status = 200
            def __enter__(self): return self
            def __exit__(self, *args): return False
            def read(self, n): return b'{"consumed":true}'
        class FakeOpener:
            def open(self, req, timeout):
                assert req.get_method() == 'POST'
                assert timeout == 5
                return FakeResponse()
        client = RemoteConsumeAnchor('https://trusted.example/v1/consume',
                                     't'*40, opener=FakeOpener())
        self.assertTrue(client.consume_if_unused('authorized-site', RID, NONCE))

    def test_remote_anchor_rejects_redirect(self):
        class FakeOpener:
            def open(self, req, timeout):
                raise HTTPError(req.full_url,302,'Redirect',{},None)
        client = RemoteConsumeAnchor('https://trusted.example/v1/consume',
                                     't'*40, opener=FakeOpener())
        with self.assertRaises(Denied):
            client.consume_if_unused('authorized-site', RID, NONCE)

if __name__ == '__main__':
    unittest.main()
