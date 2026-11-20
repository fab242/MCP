"""LAN forwarder in front of the loopback bridge: two routes, allowlisted projects, GET only."""
import threading
import unittest
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from tools.bridge_forwarder import __main__ as forwarder

TOKEN = "Bearer " + "t" * 40


class Upstream:
    def __init__(self, test, routes):
        outer = self
        self.seen = []

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                return

            def do_GET(self):
                outer.seen.append((self.path, dict(self.headers)))
                status, kind, body, extra = routes(self.path)
                self.send_response(status)
                self.send_header("Content-Type", kind)
                self.send_header("Content-Length", str(len(body)))
                for key, value in extra.items():
                    self.send_header(key, value)
                self.end_headers()
                self.wfile.write(body)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        test.addCleanup(self.server.server_close)
        test.addCleanup(self.server.shutdown)
        self.port = self.server.server_address[1]


def default_routes(path):
    if path.endswith("/candidate"):
        return 200, "application/json", b'{"candidate":{}}', {}
    return 200, "application/octet-stream", b"ZIPBYTES", {}


class ForwarderTests(unittest.TestCase):
    def start(self, routes=default_routes, projects=frozenset({"Delivery"})):
        self.upstream = Upstream(self, routes)
        config = {"projects": projects, "listen_port": 0, "bridge_port": self.upstream.port}
        self.log = []
        server = forwarder.build_server(config, host="127.0.0.1", log=self.log.append)
        server.daemon_threads = True
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        self.base = "http://127.0.0.1:%d" % server.server_address[1]

    def call(self, path, *, method="GET", authorization=TOKEN, headers=None):
        request = urllib.request.Request(self.base + path, method=method, headers=headers or {})
        if authorization:
            request.add_header("Authorization", authorization)
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        try:
            with opener.open(request, timeout=10) as response:
                return response.status, response.read(), dict(response.headers)
        except urllib.error.HTTPError as exc:
            return exc.code, exc.read(), dict(exc.headers)

    def test_forwards_the_two_routes_with_the_bearer_only(self):
        self.start()
        status, body, headers = self.call("/v1/projects/Delivery/candidate",
                                          headers={"Cookie": "a=b", "X-Forwarded-For": "1.2.3.4"})
        self.assertEqual((status, body), (200, b'{"candidate":{}}'))
        self.assertEqual(headers["Cache-Control"], "no-store")
        status, body, headers = self.call("/v1/projects/Delivery/releases/0.13.3/artifact")
        self.assertEqual((status, body, headers["Content-Type"]),
                         (200, b"ZIPBYTES", "application/octet-stream"))
        self.assertEqual(len(self.upstream.seen), 2)
        for _path, raw in self.upstream.seen:
            sent = {k.lower(): v for k, v in raw.items()}
            self.assertEqual(sent["authorization"], TOKEN)
            self.assertLessEqual(set(sent), {"authorization", "host", "user-agent",
                                             "accept-encoding", "connection"})

    def test_forwards_the_job_route_as_json_and_passes_conflicts_through(self):
        def routes(path):
            if path.endswith("/job"):
                return 200, "application/json", b'{"job":{}}', {}
            return default_routes(path)
        self.start(routes)
        status, body, headers = self.call("/v1/projects/Delivery/job")
        self.assertEqual((status, body, headers["Content-Type"]), (200, b'{"job":{}}', "application/json"))
        self.assertEqual(self.call("/v1/projects/Other/job")[0], 404)

    def test_job_route_rejects_binary_and_maps_409(self):
        self.start(lambda path: (200, "application/octet-stream", b"x", {}))
        self.assertEqual(self.call("/v1/projects/Delivery/job")[0], 502)
        self.start(lambda path: (409, "application/json", b'{"error":"job_invalid"}', {}))
        self.assertEqual(self.call("/v1/projects/Delivery/job")[0], 409)

    def test_connection_cap_drops_excess_clients_and_recovers(self):
        import socket
        self.start()
        port = int(self.base.rsplit(":", 1)[1])
        idle = [socket.create_connection(("127.0.0.1", port)) for _ in range(forwarder.MAX_CONNECTIONS)]
        try:
            import time
            time.sleep(0.3)
            extra = socket.create_connection(("127.0.0.1", port))
            extra.settimeout(5)
            extra.sendall(b"GET /v1/projects/Delivery/candidate HTTP/1.0\r\nAuthorization: " +
                          TOKEN.encode() + b"\r\n\r\n")
            try:
                answer = extra.recv(100)
            except ConnectionError:
                answer = b""
            self.assertEqual(answer, b"")
            extra.close()
        finally:
            for connection in idle:
                connection.close()
        import time
        time.sleep(0.5)
        self.assertEqual(self.call("/v1/projects/Delivery/candidate")[0], 200)

    def test_everything_else_never_reaches_the_bridge(self):
        self.start()
        for path in ("/v1/projects/Delivery/releases", "/v1/health", "/",
                     "/v1/projects/Other/candidate", "/v1/projects/Delivery/candidate?x=1",
                     "/v1/projects/Delivery/candidate/", "/v1/projects/Delivery/releases/../artifact",
                     "/v1/projects/Delivery/releases/0.13.3/artifact/x", "/v2/projects/Delivery/candidate",
                     "/v1/projects/Delivery/releases/0.13.3%2f/artifact", "/" + "a" * 400):
            self.assertEqual(self.call(path)[0], 404, path)
        for bad in (None, "Basic abc", "Bearer short", "Bearer " + "t" * 40 + " x", "bearer " + "t" * 40):
            self.assertEqual(self.call("/v1/projects/Delivery/candidate", authorization=bad)[0], 401, bad)
        for method in ("POST", "PUT", "DELETE", "PATCH", "HEAD", "OPTIONS", "TRACE"):
            status, body, headers = self.call("/v1/projects/Delivery/candidate", method=method)
            self.assertEqual((status, headers["Cache-Control"]), (405, "no-store"), method)
            if method == "HEAD":
                self.assertEqual(body, b"")
        status, body, headers = self.call("/v1/projects/Delivery/candidate", method="BREW")
        self.assertEqual((status, body, headers["Cache-Control"]),
                         (400, b'{"error":"bad_request"}', "no-store"))
        self.assertEqual(self.upstream.seen, [])
        self.assertFalse(any("ttt" in line for line in self.log))

    def test_upstream_errors_redirects_and_wrong_types_are_contained(self):
        answers = {
            "/v1/projects/Delivery/candidate": (403, "application/json", b'{"secret":"x"}', {}),
            "/v1/projects/Delivery/releases/0.0.1/artifact": (302, "text/plain", b"", {"Location": "http://127.0.0.1:1/"}),
            "/v1/projects/Delivery/releases/0.0.2/artifact": (500, "text/plain", b"trace", {}),
            "/v1/projects/Delivery/releases/0.0.3/artifact": (200, "text/html", b"<html>", {}),
        }
        self.start(lambda path: answers[path])
        status, body, _ = self.call("/v1/projects/Delivery/candidate")
        self.assertEqual((status, body), (403, b'{"error":"upstream_refused"}'))
        for version in ("0.0.1", "0.0.2", "0.0.3"):
            status, body, _ = self.call("/v1/projects/Delivery/releases/%s/artifact" % version)
            self.assertEqual(status, 502, version)
            self.assertNotIn(b"trace", body)

    def test_configuration(self):
        self.assertEqual(forwarder.load_config({"FORWARDER_PROJECTS": "Delivery"}),
                         {"projects": frozenset({"Delivery"}), "listen_port": 8766, "bridge_port": 8765})
        for env in ({}, {"FORWARDER_PROJECTS": ""}, {"FORWARDER_PROJECTS": "a/b"},
                    {"FORWARDER_PROJECTS": "Delivery", "FORWARDER_LISTEN_PORT": "80"},
                    {"FORWARDER_PROJECTS": "Delivery", "FORWARDER_LISTEN_PORT": "x"},
                    {"FORWARDER_PROJECTS": "Delivery", "FORWARDER_LISTEN_PORT": "8765"}):
            with self.assertRaises(forwarder.ConfigError):
                forwarder.load_config(env)


if __name__ == "__main__":
    unittest.main()
