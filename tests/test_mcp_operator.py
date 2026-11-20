"""mcp-operator (U8a, building block D): synthetic, no Docker, no GitHub, loopback only."""
import copy
import io
import json
import os
import shutil
import stat
import subprocess
import tarfile
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from pathlib import Path

from tools.mcp_operator import __main__ as operator_main
from tools.mcp_operator.docker import OPERATOR_ALLOWED, DockerError, check_name
from tools.mcp_operator.gitmirror import BareRepo, MirrorError
from tools.mcp_operator.server import build_server
from tools.mcp_operator.snapshot import SnapshotError, download_tarball, extract
from tools.mcp_operator.state import Applier, ClientsFile, StateError, merge_clients, validate_state

ROOT = Path(__file__).resolve().parents[1]
HEX = "a" * 64
IMG = "ghcr.io/fab242/mcp-release-bridge@sha256:" + "1" * 64
IMG2 = "ghcr.io/fab242/mcp-release-bridge@sha256:" + "2" * 64


def tmpdir(test):
    directory = tempfile.TemporaryDirectory()
    test.addCleanup(directory.cleanup)
    return Path(os.path.realpath(directory.name))


class MirrorTests(unittest.TestCase):
    def test_publish_is_idempotent_and_chains_commits(self):
        repo = BareRepo(tmpdir(self) / "r.git")
        first, changed = repo.publish({"a/b.txt": b"1", "c": b"2"}, "one", clock=lambda: 1)
        self.assertTrue(changed)
        self.assertEqual((first, False), repo.publish({"c": b"2", "a/b.txt": b"1"}, "again", clock=lambda: 2))
        second, changed = repo.publish({"a/b.txt": b"3", "c": b"2"}, "two", clock=lambda: 3)
        self.assertTrue(changed)
        self.assertEqual(second, repo.head())
        self.assertIn(second, (repo.path / "info/refs").read_text())

    def test_invalid_paths_are_refused(self):
        repo = BareRepo(tmpdir(self) / "r.git")
        for files in ({"../x": b""}, {".git/config": b""}, {"a": b"", "a/b": b""}, {"a b": b""}):
            with self.assertRaises(MirrorError, msg=files):
                repo.publish(files, "x")

    @unittest.skipUnless(shutil.which("git"), "git not installed")
    def test_real_git_clone_over_the_read_only_server(self):
        root = tmpdir(self)
        repo = BareRepo(root / "ha-apps.git")
        files = {"repository.yaml": b"name: x\n", "app/config.yaml": b"version: 1\n", "app/tools/m.py": b"x=1\n"}
        repo.publish(files, "one")
        (root / "status.json").write_text('{"result":"OK"}')
        server = build_server(root / "ha-apps.git", root / "status.json", "127.0.0.1", 0)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        url = "http://127.0.0.1:%d/ha-apps.git" % server.server_address[1]
        clone = root / "clone"
        env = dict(os.environ, GIT_TERMINAL_PROMPT="0", http_proxy="", https_proxy="", HTTP_PROXY="", HTTPS_PROXY="",
                   no_proxy="*", NO_PROXY="*")
        subprocess.run(["git", "clone", "-q", url, str(clone)], check=True, env=env, timeout=60)
        self.assertEqual(b"x=1\n", (clone / "app/tools/m.py").read_bytes())
        repo.publish(dict(files, **{"app/config.yaml": b"version: 2\n"}), "two")
        subprocess.run(["git", "-C", str(clone), "pull", "-q", "--ff-only"], check=True, env=env, timeout=60)
        self.assertEqual(b"version: 2\n", (clone / "app/config.yaml").read_bytes())


class SmartHttpTests(unittest.TestCase):
    @unittest.skipUnless(shutil.which("git"), "git not installed")
    def test_shallow_clone_and_update_like_home_assistant(self):
        root = tmpdir(self)
        repo = BareRepo(root / "ha-apps.git")
        repo.publish({"repository.yaml": b"name: x\n", "a/config.yaml": b"version: 1\n"}, "one")
        (root / "status.json").write_text("{}")
        server = build_server(root / "ha-apps.git", root / "status.json", "127.0.0.1", 0)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        url = "http://127.0.0.1:%d/ha-apps.git" % server.server_address[1]
        env = dict(os.environ, GIT_TERMINAL_PROMPT="0", http_proxy="", https_proxy="", HTTP_PROXY="",
                   HTTPS_PROXY="", no_proxy="*", NO_PROXY="*")
        clone = root / "clone"
        # exactly the Supervisor's command line
        subprocess.run(["git", "clone", "-v", "--recursive", "--depth=1", "--shallow-submodules", "--", url,
                        str(clone)], check=True, env=env, timeout=60, capture_output=True)
        self.assertEqual(b"version: 1\n", (clone / "a/config.yaml").read_bytes())
        repo.publish({"repository.yaml": b"name: x\n", "a/config.yaml": b"version: 2\n"}, "two")
        subprocess.run(["git", "-C", str(clone), "fetch", "--depth=1", "origin"], check=True, env=env,
                       timeout=60, capture_output=True)
        subprocess.run(["git", "-C", str(clone), "reset", "--hard", "origin/main"], check=True, env=env,
                       timeout=60, capture_output=True)
        self.assertEqual(b"version: 2\n", (clone / "a/config.yaml").read_bytes())

    def test_upload_pack_refuses_anything_but_current_main(self):
        from tools.mcp_operator.server import pkt, upload_pack, FLUSH
        root = tmpdir(self)
        head, _ = BareRepo(root / "r.git").publish({"f": b"1"}, "m")
        with self.assertRaises(MirrorError):
            upload_pack(root / "r.git", pkt("want %s\n" % ("a" * 40)) + FLUSH + pkt("done\n"))
        with self.assertRaises(MirrorError):
            upload_pack(root / "r.git", pkt("want %s\n" % head) + pkt("deepen-since 1\n") + FLUSH)
        answer = upload_pack(root / "r.git", pkt("want %s multi_ack\n" % head) + pkt("deepen 1\n") + FLUSH)
        self.assertEqual(pkt("shallow %s\n" % head) + FLUSH, answer)
        full = upload_pack(root / "r.git", pkt("want %s\n" % head) + FLUSH + pkt("done\n"))
        self.assertIn(b"PACK", full)


class ServerTests(unittest.TestCase):
    def setUp(self):
        root = tmpdir(self)
        BareRepo(root / "ha-apps.git").publish({"f": b"1"}, "m")
        (root / "status.json").write_text('{"result":"OK"}')
        (root / "secret").write_text("nope")
        self.server = build_server(root / "ha-apps.git", root / "status.json", "127.0.0.1", 0)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.base = "http://127.0.0.1:%d" % self.server.server_address[1]

    def get(self, path, method="GET"):
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        try:
            with opener.open(urllib.request.Request(self.base + path, method=method), timeout=10) as response:
                return response.status, response.read()
        except urllib.error.HTTPError as exc:
            return exc.code, exc.read()

    def test_only_mirror_paths_and_status(self):
        self.assertEqual(200, self.get("/ha-apps.git/HEAD")[0])
        self.assertEqual(200, self.get("/ha-apps.git/info/refs?service=git-upload-pack")[0])
        self.assertEqual((200, b'{"result":"OK"}'), self.get("/status"))
        for path in ("/secret", "/ha-apps.git/config", "/ha-apps.git/../secret", "/ha-apps.git/objects/zz/x",
                     "/ha-apps.git/info/refs?service=git-receive-pack"):
            self.assertEqual(404, self.get(path)[0], path)
        self.assertEqual(404, self.get("/ha-apps.git/git-receive-pack", "POST")[0])
        self.assertEqual(405, self.get("/ha-apps.git/HEAD", "PUT")[0])


def tarball(members, top="fab242-MCP-abc"):
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as archive:
        directory = tarfile.TarInfo(top)
        directory.type = tarfile.DIRTYPE
        archive.addfile(directory)
        for name, value in members:
            info = tarfile.TarInfo(top + "/" + name if not name.startswith("/") else name)
            if isinstance(value, tuple):
                info.type, info.linkname = value
                archive.addfile(info)
            else:
                info.size = len(value)
                archive.addfile(info, io.BytesIO(value))
    return buffer.getvalue()


class SnapshotTests(unittest.TestCase):
    def test_extracts_only_allowed_regular_files(self):
        data = tarball([("tools/ha_executor/core.py", b"x"), ("README.md", b"ignored"),
                        ("ops/unraid/state.json", b"{}"), ("bridge/api.py", b"ignored")])
        self.assertEqual({"tools/ha_executor/core.py": b"x", "ops/unraid/state.json": b"{}"}, extract(data))

    def test_links_and_traversal_are_refused(self):
        for members in ([("tools/ha_executor/x.py", (tarfile.SYMTYPE, "/etc/passwd"))],
                        [("tools/ha_executor/../../x", b"")], [("/abs/x", b"")]):
            with self.assertRaises(SnapshotError, msg=members):
                extract(tarball(members))
        with self.assertRaises(SnapshotError):
            extract(b"not a tarball")

    def test_download_follows_only_codeload_without_credentials(self):
        class Response:
            def __init__(self, status, headers=None, body=b""):
                self.status_code, self.headers, self.body = status, headers or {}, body

            def iter_content(self, size):
                yield self.body

            def close(self):
                pass

        class Session:
            def __init__(self, location):
                self.location, self.calls = location, []

            def get(self, url, **kwargs):
                self.calls.append((url, kwargs.get("headers")))
                if url.startswith("https://api.github.com"):
                    return Response(302, {"Location": self.location})
                return Response(200, body=b"TAR")

        class GitHub:
            def token(self, repository):
                return "install-token"

        session = Session("https://codeload.github.com/fab242/MCP/legacy.tar.gz/" + "b" * 40)
        self.assertEqual(b"TAR", download_tarball(GitHub(), session, "fab242/MCP", "b" * 40))
        self.assertIn("install-token", session.calls[0][1]["Authorization"])
        self.assertIsNone(session.calls[1][1])
        for location in ("http://codeload.github.com/x", "https://evil.example/x", "https://u:p@codeload.github.com/x"):
            with self.assertRaises(SnapshotError, msg=location):
                download_tarball(GitHub(), Session(location), "fab242/MCP", "b" * 40)
        with self.assertRaises(SnapshotError):
            download_tarball(GitHub(), session, "fab242/MCP", "main")


def state(**changes):
    doc = {"state_schema": 1, "apply_id": "2026-11-20-a", "clients_add": [], "clients_remove": [],
           "containers": {}, "restart": []}
    doc.update(changes)
    return doc


class StateValidationTests(unittest.TestCase):
    def test_valid_and_invalid_documents(self):
        validate_state(state(clients_add=[{"sha256": HEX, "projects": ["sdui-ha"]}], containers={"mcp-release-bridge": IMG}))
        bad = [dict(state(), extra=1), state(state_schema=2), state(apply_id="x"),
               state(containers={"Nextcloud": IMG}), state(containers={"mcp-release-bridge": "nextcloud:latest"}),
               state(containers={"mcp-release-bridge": "ghcr.io/other/x@sha256:" + "1" * 64}),
               state(restart=["Nextcloud"]), state(clients_add=[{"sha256": "x", "projects": ["a"]}]),
               state(clients_add=[{"sha256": HEX, "projects": []}]),
               state(clients_add=[{"sha256": HEX, "projects": ["a"]}], clients_remove=[HEX])]
        for doc in bad:
            with self.assertRaises(StateError, msg=doc):
                validate_state(doc)

    def test_clients_merge_is_additive(self):
        current = [{"sha256": "b" * 64, "projects": ["Delivery"]}, {"sha256": HEX, "projects": ["x"]}]
        merged = merge_clients(current, state(clients_add=[{"sha256": HEX, "projects": ["sdui-ha"]}]))
        self.assertEqual([{"sha256": "b" * 64, "projects": ["Delivery"]}, {"sha256": HEX, "projects": ["sdui-ha"]}], merged)
        self.assertEqual([current[1]], merge_clients(current, state(clients_remove=["b" * 64])))
        with self.assertRaises(StateError):
            merge_clients([current[0]], state(clients_remove=["b" * 64]))

    def test_docker_allowlist(self):
        self.assertEqual("mcp-release-bridge-prev", check_name("mcp-release-bridge-prev"))
        for name in ("Nextcloud", "mcp-oauth-gateway", "claude-code", "x-prev"):
            with self.assertRaises(DockerError):
                check_name(name)


class FakeDocker:
    def __init__(self):
        self.containers, self.log, self.counter, self.fail_start = {}, [], 0, set()
        self.add("mcp-release-bridge", IMG, "bridge")
        bridge_id = self.containers["mcp-release-bridge"]["Id"]
        self.add("mcp-update-planner", "ghcr.io/fab242/mcp-update-planner@sha256:" + "3" * 64, "container:" + bridge_id)
        self.add("mcp-bridge-forwarder", IMG, "container:" + bridge_id)

    def add(self, name, image, mode):
        self.counter += 1
        ident = "id%02d" % self.counter
        self.containers[name] = {"Id": ident, "Name": name, "State": {"Running": True}, "Config": {"Image": image, "Env": ["A=1"]},
                                 "HostConfig": {"NetworkMode": mode, "Binds": ["x:/y:ro"]},
                                 "NetworkSettings": {"Networks": {mode: {}} if not mode.startswith("container:") else {}}}
        return ident

    def by_id(self, ident):
        return next(c for c in self.containers.values() if c["Id"] == ident)

    def inspect(self, name):
        check_name(name, OPERATOR_ALLOWED)
        found = self.containers.get(name)
        return copy.deepcopy(found) if found else None

    def image_exists(self, image):
        return True

    def pull(self, image, auth=None):
        self.log.append(("pull", image))

    def rename(self, ident, new):
        check_name(new, OPERATOR_ALLOWED)
        container = self.by_id(ident)
        del self.containers[container["Name"]]
        container["Name"] = new
        self.containers[new] = container
        self.log.append(("rename", ident, new))

    def create(self, name, config):
        check_name(name, OPERATOR_ALLOWED)
        ident = self.add(name, config["Image"], config["HostConfig"]["NetworkMode"])
        self.containers[name]["Config"]["Cmd"] = config.get("Cmd")
        self.containers[name]["State"]["Running"] = False
        self.containers[name]["Config"]["Env"] = config.get("Env", [])
        self.log.append(("create", name, config["Image"], config["HostConfig"]["NetworkMode"]))
        return ident

    def start(self, ident):
        container = self.by_id(ident)
        container["State"]["Running"] = container["Name"] not in self.fail_start
        self.log.append(("start", ident))

    def stop(self, ident, seconds=20):
        self.by_id(ident)["State"]["Running"] = False
        self.log.append(("stop", ident))

    def restart(self, ident, seconds=20):
        self.log.append(("restart", self.by_id(ident)["Name"]))

    def remove(self, ident):
        container = self.by_id(ident)
        del self.containers[container["Name"]]
        self.log.append(("remove", ident))


class ApplierTests(unittest.TestCase):
    def setUp(self):
        root = tmpdir(self)
        self.clients_path = root / "clients.json"
        self.original = json.dumps([{"sha256": "b" * 64, "projects": ["Delivery"]}]).encode()
        self.clients_path.write_bytes(self.original)
        self.clients_path.chmod(0o400)
        self.docker = FakeDocker()
        self.applier = Applier(self.docker, ClientsFile(self.clients_path, root / "backups"), wait=lambda s: None)
        self.backups = root / "backups"

    def test_client_change_rewrites_file_and_restarts_bridge_then_dependents(self):
        result = self.applier.apply(state(clients_add=[{"sha256": HEX, "projects": ["sdui-ha"]}]))
        self.assertEqual("APPLIED", result["result"])
        entries = json.loads(self.clients_path.read_text())
        self.assertEqual({"b" * 64, HEX}, {e["sha256"] for e in entries})
        self.assertEqual(0o400, stat.S_IMODE(self.clients_path.stat().st_mode))
        self.assertEqual(self.original, (self.backups / "clients-2026-11-20-a.json").read_bytes())
        restarts = [entry[1] for entry in self.docker.log if entry[0] == "restart"]
        self.assertEqual(["mcp-release-bridge", "mcp-bridge-forwarder", "mcp-update-planner"], restarts)

    def test_new_bridge_image_recreates_bridge_and_namespace_dependents(self):
        result = self.applier.apply(state(containers={"mcp-release-bridge": IMG2}))
        self.assertEqual("APPLIED", result["result"], result)
        bridge = self.docker.containers["mcp-release-bridge"]
        self.assertEqual(IMG2, bridge["Config"]["Image"])
        for name in ("mcp-update-planner", "mcp-bridge-forwarder"):
            self.assertEqual("container:" + bridge["Id"], self.docker.containers[name]["HostConfig"]["NetworkMode"])
            self.assertTrue(self.docker.containers[name]["State"]["Running"])
            self.assertEqual(["A=1"], self.docker.containers[name]["Config"]["Env"])
        self.assertEqual(self.original, self.clients_path.read_bytes())

    def test_forwarder_switching_to_bridge_image_with_new_bridge(self):
        result = self.applier.apply(state(containers={"mcp-release-bridge": IMG2, "mcp-bridge-forwarder": IMG2}))
        self.assertEqual("APPLIED", result["result"], result)
        bridge = self.docker.containers["mcp-release-bridge"]
        forwarder = self.docker.containers["mcp-bridge-forwarder"]
        self.assertEqual((IMG2, "container:" + bridge["Id"]), (forwarder["Config"]["Image"], forwarder["HostConfig"]["NetworkMode"]))

    def test_failed_start_rolls_everything_back(self):
        self.docker.fail_start = {"mcp-release-bridge"}
        before = {name: c["Id"] for name, c in self.docker.containers.items()}
        result = self.applier.apply(state(clients_add=[{"sha256": HEX, "projects": ["x"]}],
                                          containers={"mcp-release-bridge": IMG2}))
        self.assertEqual("FAILED", result["result"])
        self.assertEqual(self.original, self.clients_path.read_bytes())
        self.assertEqual(before, {name: c["Id"] for name, c in self.docker.containers.items()})
        self.assertTrue(self.docker.containers["mcp-release-bridge"]["State"]["Running"] is False
                        or self.docker.containers["mcp-release-bridge"]["Id"] == before["mcp-release-bridge"])
        self.assertIn(("start", before["mcp-release-bridge"]), self.docker.log)
        self.assertNotIn("mcp-release-bridge-prev", self.docker.containers)

    def test_unchanged_state_touches_nothing(self):
        self.assertEqual("APPLIED", self.applier.apply(state(containers={"mcp-release-bridge": IMG}))["result"])
        self.assertEqual([], [e for e in self.docker.log if e[0] != "restart"])
        self.assertEqual([], self.docker.log)


class SelfUpdateTests(unittest.TestCase):
    def setUp(self):
        root = tmpdir(self)
        path = root / "clients.json"
        path.write_text("[]")
        self.docker = FakeDocker()
        self.docker.add("mcp-operator", IMG, "bridge")
        self.applier = Applier(self.docker, ClientsFile(path, root / "b"), wait=lambda s: None)

    def test_state_may_name_a_new_operator_image_and_hands_over_to_the_helper(self):
        result = self.applier.apply(state(containers={"mcp-operator": IMG2}))
        self.assertEqual(("APPLIED", "HANDED_OVER"), (result["result"], result["self_update"]))
        helper = self.docker.containers["mcp-operator-update"]
        self.assertEqual(IMG2, helper["Config"]["Image"])
        self.assertEqual(["python", "-m", "tools.mcp_operator", "replace-self", "--image", IMG2], helper["Config"]["Cmd"])
        self.assertEqual(IMG, self.docker.containers["mcp-operator"]["Config"]["Image"])  # the helper does the swap
        self.assertEqual("UNCHANGED", self.applier.apply(state(apply_id="2026-11-20-b",
                                                                containers={"mcp-operator": IMG}))["self_update"])

    def test_operator_image_must_be_the_bridge_image(self):
        with self.assertRaises(StateError):
            validate_state(state(containers={"mcp-operator": "ghcr.io/fab242/mcp-update-planner@sha256:" + "4" * 64}))

    def test_replace_self_swaps_and_rolls_back(self):
        from tools.mcp_operator.selfupdate import replace_self
        result = replace_self(self.docker, IMG2, wait=lambda s: None)
        self.assertEqual("REPLACED", result["result"])
        self.assertEqual(IMG2, self.docker.containers["mcp-operator"]["Config"]["Image"])
        self.assertFalse(self.docker.containers["mcp-operator-prev"]["State"]["Running"])
        self.assertEqual("UNCHANGED", replace_self(self.docker, IMG2, wait=lambda s: None)["result"])
        docker = FakeDocker()
        docker.add("mcp-operator", IMG, "bridge")
        before = docker.containers["mcp-operator"]["Id"]
        docker.fail_start = {"mcp-operator"}
        self.assertEqual("ROLLED_BACK", replace_self(docker, IMG2, wait=lambda s: None)["result"])
        self.assertEqual(before, docker.containers["mcp-operator"]["Id"])
        self.assertEqual("NOT_STARTED", replace_self(docker, "nextcloud:latest", wait=lambda s: None)["result"])


class OperatorCycleTests(unittest.TestCase):
    def test_cycle_publishes_mirror_and_applies_state_once(self):
        members = []
        for package in ("deploy/ha-executor", "deploy/ha-app-executor", "tools/ha_executor", "tools/ha_app_executor"):
            for path in sorted((ROOT / package).iterdir()):
                if path.is_file() and (path.suffix == ".py" or path.name in ("config.yaml", "Dockerfile")):
                    members.append((package + "/" + path.name, path.read_bytes()))
        members.append(("ops/unraid/state.json", json.dumps(state()).encode()))
        data = tarball(members)

        class GitHub:
            def get_json(self, repository, path):
                assert path == "/repos/fab242/MCP/commits/main"
                return {"sha": "c" * 40}

        calls = []

        class Applied:
            def apply(self, doc):
                calls.append(doc["apply_id"])
                return {"result": "APPLIED", "apply_id": doc["apply_id"], "changed": [], "restarted": []}

        root = tmpdir(self)
        op = operator_main.Operator(github=GitHub(), session=None, repository="fab242/MCP", data_dir=root,
                                    mirror_url="http://192.0.2.10:8767/ha-apps.git", bridge_url="", applier=Applied())
        original = operator_main.download_tarball
        operator_main.download_tarball = lambda *args: data
        try:
            first = op.cycle()
            second = op.cycle()
        finally:
            operator_main.download_tarball = original
        self.assertEqual(("OK", "c" * 40), (first["result"], first["mcp_commit"]))
        self.assertEqual(first["mirror_commit"], second["mirror_commit"])
        self.assertEqual(["2026-11-20-a"], calls)
        self.assertTrue((root / "ha-apps.git/refs/heads/main").is_file())
        self.assertNotIn("token", (root / "status.json").read_text().lower())

    def test_registry_auth_and_strict_state(self):
        root = tmpdir(self)
        (root / "c.json").write_text(json.dumps({"auths": {"ghcr.io": {"auth": "dXNlcjp0b2tlbg=="}}}))
        self.assertEqual("dXNlcjp0b2tlbg==", operator_main.registry_auth(root / "c.json"))
        self.assertIsNone(operator_main.registry_auth(root / "missing.json"))
        with self.assertRaises(StateError):
            operator_main.strict_state(b'{"a":1,"a":2}')


if __name__ == "__main__":
    unittest.main()
