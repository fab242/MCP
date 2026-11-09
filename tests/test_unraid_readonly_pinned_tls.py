"""Offline tests for pinning Unraid's own certificate in the read-only reader.

Real TLS handshakes run only over loopback (127.0.0.1) against throwaway
certificates generated in memory; no Unraid, network or real credential.
"""
from __future__ import annotations

import datetime
import json
import os
import ssl
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from unittest import mock

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

from tools.unraid_readonly import graphql
from tools.unraid_readonly.graphql import Reader, Unavailable, tls_context

API_KEY = "read-only-key-123456"
ROOT = Path(__file__).resolve().parents[1]


def make_cert(common_name: str):
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, common_name)])
    now = datetime.datetime.now(datetime.timezone.utc)
    cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name)
            .public_key(key.public_key()).serial_number(x509.random_serial_number())
            .not_valid_before(now - datetime.timedelta(days=1))
            .not_valid_after(now + datetime.timedelta(days=30))
            .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
            .add_extension(x509.SubjectAlternativeName([x509.DNSName(common_name)]), critical=False)
            .sign(key, hashes.SHA256()))
    cert_pem = cert.public_bytes(serialization.Encoding.PEM)
    key_pem = key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                serialization.NoEncryption())
    return cert_pem, key_pem


class Handler(BaseHTTPRequestHandler):
    def do_POST(self):
        self.rfile.read(int(self.headers.get("Content-Length", "0")))
        assert self.headers["x-api-key"] == API_KEY
        body = json.dumps({"data": {"vars": {"version": "7.3.4"}}}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


class PinnedTlsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        base = Path(cls.tmp.name)
        # The server certificate deliberately names "unraid.local" while the
        # client connects to 127.0.0.1: the pin, not the hostname, is trusted.
        cert_pem, key_pem = make_cert("unraid.local")
        other_pem, _ = make_cert("unraid.local")
        cls.pinned = base / "unraid-cert.pem"
        cls.pinned.write_bytes(cert_pem)
        cls.other = base / "other-cert.pem"
        cls.other.write_bytes(other_pem)
        (base / "server.pem").write_bytes(cert_pem + key_pem)
        cls.bundle = base / "bundle.pem"
        cls.bundle.write_bytes(cert_pem + key_pem)
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(str(base / "server.pem"))
        cls.server = HTTPServer(("127.0.0.1", 0), Handler)
        cls.server.socket = context.wrap_socket(cls.server.socket, server_side=True)
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()
        cls.url = "https://127.0.0.1:%d/graphql" % cls.server.server_address[1]

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.tmp.cleanup()

    def test_pinned_certificate_is_accepted_without_hostname_match(self):
        reader = Reader(self.url, API_KEY, ca_file=str(self.pinned))
        self.assertEqual(reader.execute("version"), {"vars": {"version": "7.3.4"}})

    def test_other_certificate_and_default_public_cas_are_rejected(self):
        for kwargs in ({"ca_file": str(self.other)}, {}):
            with self.subTest(kwargs=list(kwargs)):
                with self.assertRaises(Unavailable):
                    Reader(self.url, API_KEY, **kwargs).execute("version")

    def test_pinned_context_does_not_load_system_cas(self):
        context = tls_context(str(self.pinned))
        self.assertEqual(context.cert_store_stats()["x509"], 1)
        self.assertEqual(context.verify_mode, ssl.CERT_REQUIRED)
        self.assertGreaterEqual(context.minimum_version, ssl.TLSVersion.TLSv1_2)

    def test_invalid_pin_files_are_refused_with_fixed_message(self):
        base = Path(self.tmp.name)
        empty = base / "empty.pem"
        empty.write_bytes(b"")
        junk = base / "junk.pem"
        junk.write_bytes(b"not a certificate\n")
        badpem = base / "bad.pem"
        badpem.write_bytes(b"-----BEGIN CERTIFICATE-----\nAAAA\n-----END CERTIFICATE-----\n")
        large = base / "large.pem"
        large.write_bytes(self.pinned.read_bytes() + b"#" * graphql.MAX_CA_FILE)
        nonascii = base / "nonascii.pem"
        nonascii.write_bytes(self.pinned.read_bytes() + "é".encode())
        link = base / "link.pem"
        link.symlink_to(self.pinned)
        cases = [str(self.bundle), str(empty), str(junk), str(badpem), str(large),
                 str(nonascii), str(link), str(base), str(base / "missing.pem"),
                 "relative/unraid-cert.pem", ""]
        for path in cases:
            with self.subTest(path=os.path.basename(path) or path):
                with self.assertRaises(Unavailable) as ctx:
                    tls_context(path)
                self.assertEqual(str(ctx.exception), "Pinned Unraid certificate file is invalid")
                self.assertIsNone(ctx.exception.__cause__)
        with self.assertRaises(Unavailable):
            Reader(self.url, API_KEY, ca_file=str(self.bundle))

    def test_without_pin_the_default_public_context_is_used(self):
        with mock.patch.object(graphql.ssl, "create_default_context",
                               wraps=ssl.create_default_context) as default:
            Reader("https://unraid.example/graphql", API_KEY)
        default.assert_called_once_with()


class ComposePinTests(unittest.TestCase):
    def test_compose_mounts_only_the_public_certificate_read_only(self):
        text = (ROOT / "deploy/unraid-mcp/compose.readonly.yaml").read_text()
        self.assertEqual(text.count("    volumes:"), 1)
        self.assertEqual(text.count("      - type: bind"), 1)
        self.assertIn("        target: /run/unraid-ca/unraid-cert.pem\n        read_only: true", text)
        self.assertIn("UNRAID_CA_CERT_PATH: /run/unraid-ca/unraid-cert.pem", text)
        self.assertIn("UNRAID_CA_CERT_FILE:?", text)
        config = "\n".join(line for line in text.splitlines()
                           if not line.lstrip().startswith("#"))
        for denied in ("/var/run/docker.sock", "appdata", "/mnt/user", "/boot"):
            self.assertNotIn(denied, config)


if __name__ == "__main__":
    unittest.main()
