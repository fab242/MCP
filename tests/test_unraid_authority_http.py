"""Real loopback HTTP: signed operator permit -> authority -> external ledger -> fake Unraid.

No actual Docker, Unraid, OpenAI, remote network or production key used.
"""
from __future__ import annotations
import http.client
import json
import os
import tempfile
import threading
import time
import unittest
from http.server import HTTPServer
from pathlib import Path
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from tools.unraid_docker_only.authority import make_handler
from tools.unraid_docker_only.core import Denied
from tools.unraid_docker_only.external_anchor import ExternalLedger
from tools.unraid_docker_only.operator import sign_permit
from tools.unraid_docker_only.operator_channel import OperatorInbox
from tools.unraid_docker_only.secure import AuthorizedWriter, Permit

RID = 'e'*32
NONCE = 'f'*64
CID = 'docker:' + 'a'*64
BEARER = b'q'*40

class FakeUnraid:
    def __init__(self):
        self.state = 'exited'
        self.mutations = 0
    def execute(self, action, cid):
        if cid != CID:
            raise Denied('Unexpected Docker ID')
        if action == 'start':
            self.state = 'running'
            self.mutations += 1
        elif action == 'stop':
            self.state = 'exited'
            self.mutations += 1
        elif action != 'get':
            raise Denied('No other GraphQL operation')
        item = {'id': CID, 'names': ['/sandbox'],
                'state': self.state, 'status': 'offline'}
        return {'docker': {('container' if action == 'get' else action): item}}

class FullAuthorityHttpTests(unittest.TestCase):
    def test_signed_single_use_end_to_end_loopback_http(self):
        with tempfile.TemporaryDirectory() as base:
            root = Path(base)
            inbox_path = root / 'operator'
            inbox_path.mkdir(mode=0o700)
            db = root / 'external.db'
            ExternalLedger.initialize_new(db)
            ledger = ExternalLedger(db, 'authorized-unit')
            signer = Ed25519PrivateKey.generate()
            now = int(time.time())
            fake = FakeUnraid()
            writer = AuthorizedWriter(authority_id='authorized-unit',
                targets={'sandbox': CID}, public_key=signer.public_key(),
                anchor=ledger, graphql=fake, clock=lambda: now)
            httpd = HTTPServer(('127.0.0.1', 0),
                make_handler(writer, BEARER, OperatorInbox(inbox_path)))
            task = threading.Thread(target=httpd.serve_forever, daemon=True)
            task.start()
            try:
                def request(token='Bearer ' + BEARER.decode(), action='start'):
                    connection = http.client.HTTPConnection('127.0.0.1',
                        httpd.server_port, timeout=3)
                    body = json.dumps({'name':'sandbox','action':action,
                                       'request_id':RID}).encode()
                    connection.request('POST','/execute',body,
                        headers={'Authorization':token,'Content-Type':'application/json'})
                    response = connection.getresponse()
                    status, output = response.status, response.read()
                    connection.close()
                    return status, output

                self.assertEqual(request()[0], 403)  # no operator permit
                self.assertEqual(fake.mutations, 0)
                self.assertEqual(request(token='Bearer invalid')[0], 401)
                permit = Permit('authorized-unit', RID, 'sandbox', CID, 'start',
                    now - 1, now + 60, NONCE)
                file = inbox_path / (RID + '.json')
                file.write_bytes(sign_permit(permit, signer, now))
                os.chmod(file, 0o600)
                self.assertEqual(request()[0], 200)
                self.assertEqual(fake.mutations, 1)
                fake.state = 'exited'
                self.assertEqual(request()[0], 403)  # previously consumed
                self.assertEqual(fake.mutations, 1)
                self.assertEqual(request(action='stop')[0], 403)
            finally:
                httpd.shutdown()
                httpd.server_close()
                task.join(timeout=3)

if __name__ == '__main__':
    unittest.main()
