"""U7j-3 Compose targets: file swap, preflight, backups, install, automatic way back, rollback, exec.

Everything is synthetic: an in-memory Docker fake, a fake Compose runner, temp folders.
No Docker, no Compose, no network, no root.
"""
import contextlib
import copy
import dataclasses
import io
import json
import os
import tempfile
import unittest
from unittest import mock

from tools.unraid_executor import __main__ as cli
from tools.unraid_executor import compose, core
from tools.unraid_executor.core import Context, Pin
from tools.unraid_executor.dockerapi import DockerApi
from tools.unraid_executor.errors import ExecutorError

PROJECT = "haushaltsplan-dashboard"
IMAGE = "ghcr.io/fab242/haushaltsplan-dashboard"
COMMIT = "fb39e0f02a10bf9940e204066248a0b6cc488b67"
OLD_DIGEST = "sha256:" + "1" * 64
NEW_DIGEST = "sha256:" + "3" * 64
OLD_REF = "%s@%s" % (IMAGE, OLD_DIGEST)
NEW_REF = "%s@%s" % (IMAGE, NEW_DIGEST)
OLD_ID = "sha256:" + "a" * 64
NEW_ID = "sha256:" + "b" * 64
SECRET = "S3cr3t-Value-Never-Printed"
COMPOSE = (
    "services:\n"
    "  haushaltsplan-dashboard:\n"
    "    image: %s\n"
    "    container_name: haushaltsplan-dashboard\n"
    "    restart: unless-stopped  # keep\n"
    "    user: \"99:100\"\n"
    "    ports:\n"
    "      - \"7777:7777\"\n"
    "    volumes:\n"
    "      - ./data:/app/data\n"
    "      - ./config:/app/config\n"
    "      - ./secrets:/run/haushaltsplan-secrets\n")
REAL_TARGET = core.TARGETS[PROJECT]
ICON = "services:\n  haushaltsplan-dashboard:\n    labels:\n      net.unraid.docker.icon: x\n"


def image_record(image_id, ref):
    return {"Id": image_id, "Os": "linux", "Architecture": "amd64", "RepoDigests": [ref], "Config": {}}


class FakeDocker:
    def __init__(self, compose_dir):
        self.dir = compose_dir
        self.images = {OLD_ID: image_record(OLD_ID, OLD_REF)}
        self.versions = {OLD_ID: "1.4.21", NEW_ID: "1.4.22"}
        self.health_by_id = {OLD_ID: "healthy", NEW_ID: "healthy"}
        self.status_by_id = {OLD_ID: "ok", NEW_ID: "ok"}
        self.schema = 12
        self.schema_after_new = None
        self.dump = b"PGDMP" + b"\x01" * 4000
        self.calls = []
        main = os.path.join(compose_dir, "docker-compose.yml")
        icon = os.path.join(compose_dir, "docker-compose.icon.yml")
        self.containers = {
            PROJECT: {
                "Id": "c" * 64, "Image": OLD_ID,
                "Config": {"Image": OLD_REF, "Labels": {
                    "com.docker.compose.project": PROJECT, "com.docker.compose.service": PROJECT,
                    "com.docker.compose.project.working_dir": compose_dir,
                    "com.docker.compose.project.config_files": main + "," + icon},
                    "Healthcheck": {"Test": ["CMD-SHELL", "wget -qO- http://127.0.0.1:7777/api/health"]}},
                "State": {"Running": True, "Health": {"Status": "healthy"}}},
            "postgresql16": {"Id": "d" * 64, "Image": "sha256:" + "e" * 64, "Config": {},
                             "State": {"Running": True}},
        }

    def add_new_image(self):
        self.images[NEW_ID] = image_record(NEW_ID, NEW_REF)

    def inspect_container(self, name):
        if name not in (PROJECT, "postgresql16"):
            raise ExecutorError("docker_target_not_allowed")
        return copy.deepcopy(self.containers.get(name))

    def inspect_image(self, ref):
        if ref in self.images:
            return copy.deepcopy(self.images[ref])
        for image in self.images.values():
            if ref in image["RepoDigests"]:
                return copy.deepcopy(image)
        return None

    def exec_output(self, name, key, limit):
        self.calls.append(("exec", name, key))
        if (name, key) == (PROJECT, "health"):
            image_id = self.containers[PROJECT]["Image"]
            return json.dumps({"status": self.status_by_id[image_id], "version": self.versions[image_id],
                               "storage": "postgresql", "schemaVersion": self.schema,
                               "ollama": {"baseUrl": "http://" + SECRET}}).encode()
        if (name, key) == ("postgresql16", "schema"):
            return b"%d\n" % self.schema
        raise ExecutorError("docker_target_not_allowed")

    def exec_to_file(self, name, key, handle, limit):
        self.calls.append(("exec", name, key))
        if (name, key) != ("postgresql16", "dump"):
            raise ExecutorError("docker_target_not_allowed")
        handle.write(self.dump)
        return len(self.dump)


class FakeCompose:
    """Plays Compose: `up` reads the main file and recreates the container from its image line."""

    def __init__(self, docker):
        self.docker = docker
        self.calls = []
        self.config_rc = 0
        self.up_rc = 0

    def __call__(self, args):
        self.calls.append(list(args))
        if args[-2:] == ["config", "-q"]:
            return self.config_rc
        if "up" in args:
            if self.up_rc:
                return self.up_rc
            main = args[args.index("-f") + 1]
            with open(main, "rb") as handle:
                ref = compose.image_reference(handle.read(), core.TARGETS[PROJECT])
            image = self.docker.inspect_image(ref)
            if image is None:
                return 1
            container = self.docker.containers[PROJECT]
            container["Image"], container["Config"]["Image"] = image["Id"], ref
            container["Id"] = "f" * 64
            container["State"] = {"Running": True,
                                  "Health": {"Status": self.docker.health_by_id[image["Id"]]}}
            if image["Id"] == NEW_ID and self.docker.schema_after_new is not None:
                self.docker.schema = self.docker.schema_after_new
            return 0
        return 2


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = tmp.name
        self.compose_dir = os.path.join(root, "appdata", PROJECT)
        os.makedirs(self.compose_dir)
        for sub in ("data", "config", "secrets"):
            os.makedirs(os.path.join(self.compose_dir, sub))
            with open(os.path.join(self.compose_dir, sub, "f.txt"), "w") as handle:
                handle.write("x")
        self.main = os.path.join(self.compose_dir, "docker-compose.yml")
        self.write_compose(COMPOSE % OLD_REF)
        with open(os.path.join(self.compose_dir, "docker-compose.icon.yml"), "w") as handle:
            handle.write(ICON)
        self.state_root = os.path.join(root, "state")
        os.mkdir(self.state_root, 0o700)
        target = dataclasses.replace(core.TARGETS[PROJECT], compose_dir=self.compose_dir)
        patcher = mock.patch.dict(core.TARGETS, {PROJECT: target})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.target = target
        self.docker = FakeDocker(self.compose_dir)
        self.docker.add_new_image()
        self.compose = FakeCompose(self.docker)
        self.clock = [1_800_000_000.0]
        self.ctx = Context(docker=self.docker, state_root=self.state_root, data_dir="", template_file="",
                           unraid_version_file="", clock=lambda: self.clock[0], sleep=lambda s: None,
                           monotonic=self.tick, health_timeout=30, health_poll=5, compose=self.compose)

    def tick(self):
        self.clock[0] += 1
        return self.clock[0]

    def write_compose(self, text):
        with open(self.main, "w") as handle:
            handle.write(text)

    def read_compose(self):
        with open(self.main) as handle:
            return handle.read()

    def pin(self, **changes):
        values = {"project_id": PROJECT, "version": "1.4.22", "source_commit": COMMIT, "digest": NEW_DIGEST}
        values.update(changes)
        return Pin(**values)

    def code(self, fn, *args):
        with self.assertRaises(ExecutorError) as caught:
            fn(*args)
        return caught.exception.code

    def state(self):
        with open(os.path.join(self.state_root, "state", PROJECT + ".json")) as handle:
            return json.load(handle)

    def backups(self):
        return sorted(os.listdir(os.path.join(self.state_root, "backup", PROJECT)))

    def ups(self):
        return [c for c in self.compose.calls if "up" in c]


class TargetTests(Base):
    def test_real_table_uses_the_unraid_folder(self):
        self.assertEqual(REAL_TARGET.compose_dir, "/mnt/user/appdata/haushaltsplan-dashboard")
        self.assertEqual(REAL_TARGET.db_container, "postgresql16")

    def test_compose_target_is_fixed(self):
        target = core.TARGETS[PROJECT]
        self.assertEqual((target.kind, target.deploy, target.image), ("unraid_container", "compose", IMAGE))
        self.assertEqual(target.names, frozenset({PROJECT, "postgresql16"}))
        self.assertEqual(target.compose_files, ("docker-compose.yml", "docker-compose.icon.yml"))

    def test_exec_table_is_fixed_and_hides_role(self):
        table = compose.exec_table(self.target)
        self.assertEqual(set(table), {PROJECT, "postgresql16"})
        self.assertEqual(table[PROJECT]["health"], ("wget", "-qO-", "http://127.0.0.1:7777/api/health"))
        self.assertEqual(set(table["postgresql16"]), {"dump", "schema"})
        self.assertIn('"$POSTGRES_USER"', table["postgresql16"]["dump"][2])
        self.assertIn("haushaltsplan", table["postgresql16"]["dump"][2])


class FileTests(Base):
    def test_image_reference_and_swap_keep_other_bytes(self):
        content = (COMPOSE % OLD_REF).encode()
        self.assertEqual(compose.image_reference(content, self.target), OLD_REF)
        updated = compose.swap_image(content, self.target, NEW_REF)
        self.assertEqual(updated, (COMPOSE % NEW_REF).encode())

    def test_quoted_value_keeps_quotes(self):
        content = (COMPOSE % ('"%s"' % OLD_REF)).encode()
        self.assertEqual(compose.swap_image(content, self.target, NEW_REF), (COMPOSE % ('"%s"' % NEW_REF)).encode())

    def test_unexpected_forms_are_refused(self):
        cases = {
            "build": COMPOSE.replace("    image: %s\n", "    build:\n      context: .\n"),
            "build and image": COMPOSE.replace("container_name", "build: .\n    container_name") % OLD_REF,
            "two images": (COMPOSE % OLD_REF) + "  other:\n    image: %s\n" % OLD_REF,
            "tag": COMPOSE % (IMAGE + ":latest"),
            "foreign repo": COMPOSE % ("ghcr.io/evil/x@" + OLD_DIGEST),
            "short digest": COMPOSE % (IMAGE + "@sha256:abc"),
            "comment after": (COMPOSE % OLD_REF).replace(OLD_REF, OLD_REF + " # x"),
        }
        for name, text in cases.items():
            with self.subTest(name):
                self.assertEqual(self.code(compose.image_reference, text.encode(), self.target), "compose_unexpected")

    def test_compose_files_from_labels(self):
        files = compose.compose_files(self.docker.containers[PROJECT], self.target)
        self.assertEqual(files, [self.main, os.path.join(self.compose_dir, "docker-compose.icon.yml")])
        bad = {"wrong project": ("com.docker.compose.project", "other"),
               "wrong dir": ("com.docker.compose.project.working_dir", "/tmp"),
               "foreign file": ("com.docker.compose.project.config_files", self.main + ",/etc/passwd"),
               "main not first": ("com.docker.compose.project.config_files",
                                  os.path.join(self.compose_dir, "docker-compose.icon.yml") + "," + self.main),
               "duplicate": ("com.docker.compose.project.config_files", self.main + "," + self.main)}
        for name, (key, value) in bad.items():
            with self.subTest(name):
                container = copy.deepcopy(self.docker.containers[PROJECT])
                container["Config"]["Labels"][key] = value
                self.assertEqual(self.code(compose.compose_files, container, self.target),
                                 "compose_labels_unexpected")

    def test_symlinked_compose_file_refused(self):
        os.rename(self.main, self.main + ".real")
        os.symlink(self.main + ".real", self.main)
        self.assertEqual(self.code(compose.read_file, self.main), "compose_unreadable")


class InstallTests(Base):
    def test_install_success(self):
        result = core.install(self.ctx, self.pin())
        self.assertEqual(result["result"], "INSTALLED")
        self.assertEqual((result["schema_before"], result["schema_after"], result["previous_version"]),
                         (12, 12, "1.4.21"))
        self.assertEqual(self.read_compose(), COMPOSE % NEW_REF)
        up = self.ups()[0]
        for part in ("--no-build", "never", "--no-deps"):
            self.assertIn(part, up)
        self.assertEqual(up[:4], ["-p", PROJECT, "--project-directory", self.compose_dir])
        self.assertEqual(up.count("-f"), 2)
        names = self.backups()
        self.assertEqual(len([n for n in names if n.startswith("db-")]), 2)
        self.assertEqual(len([n for n in names if n.startswith("files-")]), 2)
        self.assertEqual(len([n for n in names if n.startswith("compose-")]), 1)
        self.assertFalse([n for n in names if n.startswith("probe-") or n.endswith(".tmp")])
        state = self.state()
        self.assertNotIn("pending", state)
        self.assertEqual((state["previous_reference"], state["digest"]), (OLD_REF, NEW_DIGEST))
        with open(os.path.join(self.state_root, "backup", PROJECT, state["compose_backup"])) as handle:
            self.assertEqual(handle.read(), COMPOSE % OLD_REF)
        for name in names:
            mode = os.stat(os.path.join(self.state_root, "backup", PROJECT, name)).st_mode & 0o777
            self.assertEqual(mode, 0o600, name)

    def test_probe_runs_before_downtime(self):
        core.install(self.ctx, self.pin())
        kinds = ["config" if c[-2:] == ["config", "-q"] else "up" for c in self.compose.calls]
        self.assertEqual(kinds, ["config", "up"])
        probe = self.compose.calls[0]
        self.assertTrue(probe[probe.index("-f") + 1].endswith(".yml"))
        self.assertNotEqual(probe[probe.index("-f") + 1], self.main)

    def test_already_installed(self):
        self.write_compose(COMPOSE % NEW_REF)
        container = self.docker.containers[PROJECT]
        container["Image"], container["Config"]["Image"] = NEW_ID, NEW_REF
        self.assertEqual(core.install(self.ctx, self.pin())["result"], "ALREADY_INSTALLED")
        self.assertEqual(self.compose.calls, [])

    def assert_untouched(self):
        self.assertEqual(self.read_compose(), COMPOSE % OLD_REF)
        self.assertEqual(self.ups(), [])
        self.assertFalse(os.path.exists(os.path.join(self.state_root, "state", PROJECT + ".json")))

    def test_refusals_without_any_change(self):
        cases = {
            "image_not_local": lambda: self.docker.images.pop(NEW_ID),
            "compose_unexpected": lambda: self.write_compose(
                COMPOSE.replace("    image: %s\n", "    build: .\n    image: %s\n") % OLD_REF),
            "compose_drift": lambda: self.docker.containers[PROJECT]["Config"].__setitem__("Image", NEW_REF),
            "container_not_healthy": lambda: self.docker.containers[PROJECT]["State"]["Health"].__setitem__(
                "Status", "starting"),
            "container_missing": lambda: self.docker.containers.pop(PROJECT),
            "compose_labels_unexpected": lambda: self.docker.containers[PROJECT]["Config"]["Labels"].__setitem__(
                "com.docker.compose.service", "x"),
            "compose_config_invalid": lambda: setattr(self.compose, "config_rc", 1),
            "db_backup_invalid": lambda: setattr(self.docker, "dump", b"NOTPG" + b"x" * 5000),
        }
        for code, prepare in cases.items():
            with self.subTest(code):
                self.setUp()
                prepare()
                self.assertEqual(self.code(core.install, self.ctx, self.pin()), code)
                if code != "compose_unexpected":
                    self.assert_untouched()

    def test_new_image_unhealthy_rolls_back(self):
        self.docker.health_by_id[NEW_ID] = "unhealthy"
        self.assertEqual(self.code(core.install, self.ctx, self.pin()), "install_failed_rolled_back")
        self.assertEqual(self.read_compose(), COMPOSE % OLD_REF)
        self.assertEqual(self.docker.containers[PROJECT]["Image"], OLD_ID)
        self.assertEqual(len(self.ups()), 2)
        state = self.state()
        self.assertNotIn("pending", state)
        self.assertEqual(state["last_failed"]["reason"], "container_unhealthy")

    def test_version_mismatch_rolls_back(self):
        self.docker.versions[NEW_ID] = "1.4.99"
        self.assertEqual(self.code(core.install, self.ctx, self.pin()), "install_failed_rolled_back")
        self.assertEqual(self.state()["last_failed"]["reason"], "version_mismatch")

    def test_health_not_ok_times_out_and_rolls_back(self):
        self.docker.status_by_id[NEW_ID] = "error"
        self.assertEqual(self.code(core.install, self.ctx, self.pin()), "install_failed_rolled_back")
        self.assertEqual(self.state()["last_failed"]["reason"], "health_not_ok")

    def test_compose_up_failure_rolls_back(self):
        calls = {"n": 0}
        real = self.compose.__call__

        def flaky(args):
            if "up" in args:
                calls["n"] += 1
                if calls["n"] == 1:
                    return 1
            return real(args)
        self.ctx.compose = flaky
        self.assertEqual(self.code(core.install, self.ctx, self.pin()), "install_failed_rolled_back")
        self.assertEqual(self.read_compose(), COMPOSE % OLD_REF)

    def test_schema_migrated_never_rolls_back_automatically(self):
        self.docker.health_by_id[NEW_ID] = "unhealthy"
        self.docker.schema_after_new = 13
        self.assertEqual(self.code(core.install, self.ctx, self.pin()), "install_failed_schema_migrated")
        self.assertEqual(self.read_compose(), COMPOSE % NEW_REF)  # left as is: the owner decides
        self.assertEqual(len(self.ups()), 1)
        state = self.state()
        self.assertIn("pending", state)
        self.assertEqual(state["last_failed"]["schema_now"], 13)
        self.assertEqual(self.code(core.install, self.ctx, self.pin()), "interrupted_install_run_rollback")
        self.assertEqual(self.code(core.rollback, self.ctx, PROJECT), "rollback_requires_db_restore")
        self.docker.schema = 12  # the owner restored the dump
        result = core.rollback(self.ctx, PROJECT)
        self.assertEqual((result["result"], result["restored_version"]), ("ROLLED_BACK", "1.4.21"))
        self.assertEqual(self.read_compose(), COMPOSE % OLD_REF)
        self.assertNotIn("pending", self.state())

    def test_schema_unknown_after_failure_stops(self):
        self.docker.health_by_id[NEW_ID] = "unhealthy"
        real = self.docker.exec_output
        state = {"fail": False}

        def exec_output(name, key, limit):
            if key == "schema" and state["fail"]:
                raise ExecutorError("exec_failed")
            return real(name, key, limit)
        self.docker.exec_output = exec_output
        real_up = self.compose.__call__

        def up(args):
            rc = real_up(args)
            if "up" in args:
                state["fail"] = True
            return rc
        self.ctx.compose = up
        self.assertEqual(self.code(core.install, self.ctx, self.pin()), "install_failed_schema_unknown")
        self.assertIn("pending", self.state())

    def test_schema_decrease_is_a_failure(self):
        self.docker.schema_after_new = 11
        self.assertEqual(self.code(core.install, self.ctx, self.pin()), "install_failed_rolled_back")
        self.assertEqual(self.state()["last_failed"]["reason"], "schema_decreased")

    def test_backups_pruned_to_three(self):
        for step in range(4):
            self.setUp() if step == 0 else None
            self.write_compose(COMPOSE % OLD_REF)
            container = self.docker.containers[PROJECT]
            container["Image"], container["Config"]["Image"] = OLD_ID, OLD_REF
            container["State"] = {"Running": True, "Health": {"Status": "healthy"}}
            self.clock[0] += 3600
            core.install(self.ctx, self.pin())
        names = self.backups()
        self.assertEqual(len([n for n in names if n.endswith(".dump")]), 3)
        self.assertEqual(len([n for n in names if n.startswith("compose-")]), 3)


class RollbackTests(Base):
    def test_rollback_after_install(self):
        core.install(self.ctx, self.pin())
        result = core.rollback(self.ctx, PROJECT)
        self.assertEqual(result["result"], "ROLLED_BACK")
        self.assertEqual(self.read_compose(), COMPOSE % OLD_REF)
        self.assertEqual(self.docker.containers[PROJECT]["Image"], OLD_ID)
        self.assertEqual(self.state()["restored_reference"], OLD_REF)
        self.assertEqual(self.code(core.rollback, self.ctx, PROJECT), "no_backup")

    def test_rollback_refuses_changed_file(self):
        core.install(self.ctx, self.pin())
        self.write_compose((COMPOSE % NEW_REF) + "# edited by the owner\n")
        self.assertEqual(self.code(core.rollback, self.ctx, PROJECT), "compose_changed_externally")

    def test_rollback_needs_previous_image(self):
        core.install(self.ctx, self.pin())
        self.docker.images.pop(OLD_ID)
        self.assertEqual(self.code(core.rollback, self.ctx, PROJECT), "image_not_local")

    def test_rollback_refuses_tampered_backup(self):
        core.install(self.ctx, self.pin())
        name = self.state()["compose_backup"]
        with open(os.path.join(self.state_root, "backup", PROJECT, name), "a") as handle:
            handle.write("# x\n")
        self.assertEqual(self.code(core.rollback, self.ctx, PROJECT), "backup_invalid")

    def test_rollback_without_state(self):
        self.assertEqual(self.code(core.rollback, self.ctx, PROJECT), "no_backup")

    def test_rollback_unhealthy(self):
        core.install(self.ctx, self.pin())
        self.docker.health_by_id[OLD_ID] = "unhealthy"
        self.assertEqual(self.code(core.rollback, self.ctx, PROJECT), "rollback_unhealthy")


class CheckTests(Base):
    def test_check_is_read_only(self):
        result = core.check(self.ctx, self.pin())
        self.assertEqual((result["result"], result["current_version"], result["schema"], result["image_local"]),
                         ("DIFFERENT", "1.4.21", 12, True))
        self.assertEqual(self.compose.calls, [])
        self.assertFalse(os.path.exists(os.path.join(self.state_root, "state")))
        self.docker.images.pop(NEW_ID)
        self.assertFalse(core.check(self.ctx, self.pin())["image_local"])


class CliTests(Base):
    ARGS = ["--project", PROJECT, "--version", "1.4.22", "--source-commit", COMMIT, "--digest", NEW_DIGEST]

    def run_cli(self, argv):
        candidate = {"candidate_schema": 1, "project_id": PROJECT, "source_repository": "fab242/haushaltsplan-dashboard",
                     "source_commit": COMMIT, "version": "1.4.22", "target": "unraid_container",
                     "deployment_authorized": False, "compatibility": {"min_unraid_version": "7.3.0"},
                     "artifact": {"type": "oci_image", "image": IMAGE, "digest": NEW_DIGEST}}

        class Client:
            def __init__(self, url, token):
                pass

            def candidate(self, project):
                return candidate
        tmp = tempfile.mkdtemp()
        token = os.path.join(tmp, "t")
        version = os.path.join(tmp, "v")
        with open(token, "w") as handle:
            handle.write("t" * 64)
        with open(version, "w") as handle:
            handle.write('version="7.3.0"\n')
        self.ctx.unraid_version_file = version
        env = {"EXECUTOR_BRIDGE_TOKEN_FILE": token, "EXECUTOR_BRIDGE_URL": "http://127.0.0.1:8765"}
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = cli.main(argv, env=env, ctx=self.ctx, client_factory=Client)
        return code, json.loads(out.getvalue()), out.getvalue()

    def test_install_via_cli_prints_no_values(self):
        code, result, raw = self.run_cli(["install"] + self.ARGS)
        self.assertEqual((code, result["result"]), (0, "INSTALLED"))
        for forbidden in (SECRET, self.compose_dir, self.state_root, "POSTGRES"):
            self.assertNotIn(forbidden, raw)

    def test_check_and_rollback_via_cli(self):
        code, result, _ = self.run_cli(["check"] + self.ARGS)
        self.assertEqual((code, result["result"]), (0, "DIFFERENT"))
        self.run_cli(["install"] + self.ARGS)
        code, result, _ = self.run_cli(["rollback", "--project", PROJECT])
        self.assertEqual((code, result["result"]), (0, "ROLLED_BACK"))


class _FakeResponse:
    def __init__(self, status, payload):
        self.status = status
        self._data = io.BytesIO(payload)

    def read(self, n=-1):
        return self._data.read(n)


class _FakeConnection:
    def __init__(self, script):
        self.script = script

    def request(self, method, path, body=None, headers=None):
        self.key = (method, path.split("?")[0])
        self.body = body

    def getresponse(self):
        status, payload = self.script[self.key]
        return _FakeResponse(status, payload)

    def close(self):
        pass


def frame(stream, data):
    return bytes([stream, 0, 0, 0]) + len(data).to_bytes(4, "big") + data


class ExecApiTests(unittest.TestCase):
    EXEC_ID = "9" * 64

    def api(self, stream, *, exit_code=0, running=False):
        script = {("POST", "/containers/%s/exec" % PROJECT): (201, json.dumps({"Id": self.EXEC_ID}).encode()),
                  ("POST", "/exec/%s/start" % self.EXEC_ID): (200, stream),
                  ("GET", "/exec/%s/json" % self.EXEC_ID): (200, json.dumps(
                      {"Running": running, "ExitCode": exit_code}).encode())}
        self.connections = []

        def factory(timeout):
            conn = _FakeConnection(script)
            self.connections.append(conn)
            return conn
        return DockerApi("/var/run/docker.sock", containers={PROJECT, "postgresql16"}, image_repo=IMAGE,
                         connection_factory=factory,
                         execs={PROJECT: {"health": ("wget", "-qO-", "http://127.0.0.1:7777/api/health")}})

    def test_demux_keeps_stdout_drops_stderr(self):
        api = self.api(frame(1, b'{"status":') + frame(2, b"warn " + SECRET.encode()) + frame(1, b'"ok"}'))
        self.assertEqual(api.exec_output(PROJECT, "health", 1024), b'{"status":"ok"}')
        body = json.loads(self.connections[0].body)
        self.assertEqual(body["Cmd"], ["wget", "-qO-", "http://127.0.0.1:7777/api/health"])
        self.assertFalse(body["Tty"])

    def test_frames_split_across_reads(self):
        data = frame(1, b"x" * 70000) + frame(1, b"y")
        api = self.api(data)
        self.assertEqual(len(api.exec_output(PROJECT, "health", 100000)), 70001)

    def test_limits_exit_code_and_truncation(self):
        self.assertEqual(self.code(self.api(frame(1, b"x" * 20)).exec_output, PROJECT, "health", 10),
                         "exec_output_too_large")
        self.assertEqual(self.code(self.api(frame(1, b"x"), exit_code=1).exec_output, PROJECT, "health", 10),
                         "exec_failed")
        self.assertEqual(self.code(self.api(frame(1, b"x"), running=True).exec_output, PROJECT, "health", 10),
                         "exec_failed")
        self.assertEqual(self.code(self.api(frame(1, b"xyz")[:-1]).exec_output, PROJECT, "health", 10),
                         "exec_stream_invalid")
        self.assertEqual(self.code(self.api(b"\x05\x00\x00\x00\x00\x00\x00\x01x").exec_output,
                                   PROJECT, "health", 10), "exec_stream_invalid")

    def test_only_fixed_commands(self):
        api = self.api(b"")
        self.assertEqual(self.code(api.exec_output, PROJECT, "shell", 10), "docker_target_not_allowed")
        self.assertEqual(self.code(api.exec_output, "postgresql16", "dump", 10), "docker_target_not_allowed")
        self.assertEqual(self.code(api.exec_output, "other", "health", 10), "docker_target_not_allowed")

    def test_exec_table_validated(self):
        for execs in ({"other": {"x": ("ls",)}}, {PROJECT: {"x": ["ls"]}}, {PROJECT: {"x": ()}},
                      {PROJECT: {"x": ("ls", 1)}}):
            with self.subTest(execs):
                self.assertEqual(self.code(DockerApi, "/var/run/docker.sock", containers={PROJECT},
                                           image_repo=IMAGE, execs=execs), "docker_config_invalid")

    def test_to_file(self):
        api = self.api(frame(1, b"PGDMP") + frame(1, b"rest"))
        sink = io.BytesIO()
        self.assertEqual(api.exec_to_file(PROJECT, "health", sink, 100), 9)
        self.assertEqual(sink.getvalue(), b"PGDMPrest")

    def code(self, fn, *args, **kwargs):
        with self.assertRaises(ExecutorError) as caught:
            fn(*args, **kwargs)
        return caught.exception.code


class RunnerTests(unittest.TestCase):
    def test_runner_uses_clean_env_and_no_shell(self):
        runner = compose.subprocess_runner("/usr/local/bin/docker-compose", "/var/run/docker.sock")
        with mock.patch.object(compose.subprocess, "run") as run:
            run.return_value = mock.Mock(returncode=0)
            self.assertEqual(runner(["config", "-q"]), 0)
        args, kwargs = run.call_args
        self.assertEqual(args[0], ["/usr/local/bin/docker-compose", "config", "-q"])
        self.assertEqual(kwargs["env"]["DOCKER_HOST"], "unix:///var/run/docker.sock")
        self.assertNotIn("shell", kwargs)
        self.assertEqual(set(kwargs["env"]), {"DOCKER_HOST", "PATH", "HOME"})

    def test_runner_errors(self):
        runner = compose.subprocess_runner("/usr/local/bin/docker-compose", "/var/run/docker.sock")
        with mock.patch.object(compose.subprocess, "run",
                               side_effect=compose.subprocess.TimeoutExpired("x", 1)):
            with self.assertRaises(ExecutorError) as caught:
                runner(["up"])
        self.assertEqual(caught.exception.code, "compose_timeout")
        with self.assertRaises(ExecutorError):
            compose.subprocess_runner("docker-compose", "/var/run/docker.sock")


if __name__ == "__main__":
    unittest.main()
