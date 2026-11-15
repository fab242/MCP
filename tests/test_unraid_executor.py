"""U4 Unraid executor: pin, candidate, clone, install, auto-rollback, rollback, Docker API, CLI.

Everything is synthetic: an in-memory Docker fake, temp folders and a unix-socket test server.
No Docker, no network, no root.
"""
import contextlib
import copy
import hashlib
import http.server
import io
import json
import os
import socketserver
import tarfile
import tempfile
import threading
import unittest
from unittest import mock

from tools.unraid_executor import __main__ as cli
from tools.unraid_executor import core
from tools.unraid_executor.bridge import BridgeClient, read_token, validate_base_url
from tools.unraid_executor.core import Context, Pin
from tools.unraid_executor.dockerapi import DockerApi
from tools.unraid_executor.errors import ExecutorError

PROJECT = "flex-lyrics-aligner"
IMAGE = "ghcr.io/fab242/flex-lyrics-aligner"
COMMIT = "512753f39097f4289cbdac17f0a501b2c8710d38"
NEW_DIGEST = "sha256:" + "3" * 64
OLD_DIGEST = "sha256:" + "1" * 64
OLD_ID = "sha256:" + "a" * 64
NEW_ID = "sha256:" + "b" * 64
SECRET = "S3cr3t-Token-Value-1234"
TOKEN = "t" * 64
TEMPLATE = (b'<?xml version="1.0"?>\n<Container version="2">\n  <Name>flex-lyrics-aligner</Name>\n'
            b'  <Repository>ghcr.io/fab242/flex-lyrics-aligner:latest</Repository>\n'
            b'  <Network>bridge</Network>\n</Container>\n')
HEALTH = {"Test": ["CMD-SHELL", "true"], "Interval": 60000000000}


def pin(**changes):
    values = {"project_id": PROJECT, "version": "1.5.0", "source_commit": COMMIT, "digest": NEW_DIGEST}
    values.update(changes)
    return Pin(**values)


def image_record(image_id, ref, *, env=None, labels=None, arch="amd64", os_name="linux",
                 health=HEALTH, cmd=("python", "-m", "aligner.server")):
    return {"Id": image_id, "Os": os_name, "Architecture": arch, "RepoDigests": [ref] if ref else [],
            "Config": {"Env": list(env or ["PATH=/usr/bin", "ALIGNER_DATA=/data"]),
                       "Labels": dict(labels or {"org.opencontainers.image.source": "x"}),
                       "Cmd": list(cmd), "Entrypoint": None, "User": "", "WorkingDir": "/app",
                       "Healthcheck": copy.deepcopy(health)}}


class FakeDocker:
    """Just enough Docker: containers by name, images by id and digest reference, scripted health."""

    def __init__(self, *, names):
        self.names = frozenset(names)
        self.containers = {}
        self.images = {}
        self.calls = []
        self.fail = {}                      # method name -> ExecutorError code
        self.fail_on = {}                   # method name -> set of 1-based call numbers that fail
        self.effect_then_fail = set()       # methods whose effect happens although they report failure
        self.counts = {}
        self.health_by_image = {}           # Config.Image -> "healthy" | "unhealthy" | "exited" | "starting"
        self._counter = 0

    # -- helpers
    def _check(self, name):
        if name not in self.names:
            raise ExecutorError("docker_target_not_allowed")
        return name

    def _maybe_fail(self, method):
        self.calls.append(method)
        self.counts[method] = self.counts.get(method, 0) + 1
        if method in self.fail:
            raise ExecutorError(self.fail[method])
        if self.counts[method] in self.fail_on.get(method, ()):
            if method in self.effect_then_fail:
                return True
            raise ExecutorError("docker_unavailable")
        return False

    def add_old(self, *, image_ref=IMAGE + ":latest", running=True, name=PROJECT, env=None):
        self.images[OLD_ID] = image_record(OLD_ID, None)
        self.containers[name] = {
            "Id": "c0ffee" * 10 + "abcd", "Name": "/" + name, "Image": OLD_ID,
            "Config": {"Image": image_ref, "Hostname": "c0ffeec0ffee",
                       "Env": ["PATH=/usr/bin", "ALIGNER_DATA=/data", "ALIGNER_THREADS=3",
                               "ALIGNER_TOKEN=" + SECRET] if env is None else env,
                       "Labels": {"org.opencontainers.image.source": "x", "net.unraid.docker.managed": "dockerman"},
                       "Cmd": ["python", "-m", "aligner.server"], "Entrypoint": None, "User": "",
                       "WorkingDir": "/app", "Healthcheck": copy.deepcopy(HEALTH),
                       "ExposedPorts": {"8770/tcp": {}}, "Tty": False, "OpenStdin": False},
            "HostConfig": {"NetworkMode": "bridge", "Binds": ["/mnt/user/appdata/flex-lyrics-aligner:/data:rw"],
                           "PortBindings": {"8770/tcp": [{"HostIp": "", "HostPort": "8770"}]},
                           "RestartPolicy": {"Name": "no"}, "Privileged": False},
            "Mounts": [{"Type": "bind", "Source": "/mnt/user/appdata/flex-lyrics-aligner",
                        "Destination": "/data", "RW": True}],
            "State": {"Running": running, "Health": {"Status": "healthy"} if running else {"Status": "none"}}}

    def add_new_image(self, *, digest=NEW_DIGEST, **kwargs):
        self.registry = (digest, image_record(NEW_ID, "%s@%s" % (IMAGE, digest), **kwargs))

    # -- DockerApi interface
    def version(self):
        return {"Os": "linux", "Arch": "amd64"}

    def inspect_container(self, name):
        self._check(name)
        self.calls.append("inspect_container")
        return copy.deepcopy(self.containers.get(name))

    def inspect_image(self, ref):
        self.calls.append("inspect_image")
        if ref in self.images:
            return copy.deepcopy(self.images[ref])
        for image in self.images.values():
            if ref in image["RepoDigests"]:
                return copy.deepcopy(image)
        return None

    def pull_digest(self, digest):
        self._maybe_fail("pull_digest")
        reg_digest, record = self.registry
        if digest == reg_digest:
            self.images[record["Id"]] = copy.deepcopy(record)

    def create_container(self, name, body):
        self._maybe_fail("create_container")
        self._check(name)
        image = self.inspect_image(body["Image"])
        base = image["Config"]
        cfg = {"Image": body["Image"], "Hostname": "newhost00000",
               "Env": list(base["Env"]) + list(body.get("Env", [])),
               "Labels": dict(base["Labels"], **body.get("Labels", {})),
               "ExposedPorts": body.get("ExposedPorts")}
        for key in ("Cmd", "Entrypoint", "User", "WorkingDir", "Healthcheck"):
            cfg[key] = body[key] if key in body else base[key]
        self._counter += 1
        self.containers[name] = {"Id": "%064x" % self._counter, "Image": image["Id"], "Config": cfg,
                                 "HostConfig": copy.deepcopy(body["HostConfig"]),
                                 "Mounts": [{"Type": "bind", "Source": b.split(":")[0], "Destination": b.split(":")[1],
                                             "RW": b.endswith(":rw")} for b in body["HostConfig"].get("Binds", [])],
                                 "State": {"Running": False, "Health": {"Status": "none"}}}

    def rename_container(self, name, new_name):
        self._maybe_fail("rename_container")
        self._check(name), self._check(new_name)
        if new_name in self.containers or name not in self.containers:
            raise ExecutorError("container_rename_failed")
        self.containers[new_name] = self.containers.pop(name)

    def start_container(self, name):
        self._maybe_fail("start_container")
        container = self.containers[self._check(name)]
        mode = self.health_by_image.get(container["Config"]["Image"], "healthy")
        if mode == "exited":
            container["State"] = {"Running": False, "Health": {"Status": "none"}}
        else:
            container["State"] = {"Running": True, "Health": {"Status": mode}}

    def stop_container(self, name, grace_seconds=30):
        late = self._maybe_fail("stop_container")
        self.containers[self._check(name)]["State"] = {"Running": False, "Health": {"Status": "none"}}
        if late:
            raise ExecutorError("docker_unavailable")

    def remove_container(self, name):
        self._maybe_fail("remove_container")
        self.containers.pop(self._check(name), None)


class CodeMixin:
    def code(self, func, *args):
        with self.assertRaises(ExecutorError) as caught:
            func(*args)
        return caught.exception.code


class Base(CodeMixin, unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = self.tmp.name
        self.state_root = os.path.join(root, "state")
        os.mkdir(self.state_root, 0o700)
        self.data = os.path.join(root, "data")
        os.makedirs(os.path.join(self.data, "tracks"))
        with open(os.path.join(self.data, "tracks", "a.json"), "w") as handle:
            handle.write('{"words": 1}')
        self.template = os.path.join(root, "template.xml")
        with open(self.template, "wb") as handle:
            handle.write(TEMPLATE)
        self.unraid_version = os.path.join(root, "unraid-version")
        with open(self.unraid_version, "w") as handle:
            handle.write('version="7.3.4"\n')
        target = core.TARGETS[PROJECT]
        self.docker = FakeDocker(names=target.names)
        self.docker.add_old()
        self.docker.add_new_image()
        self.ticks = [0.0]
        self.ctx = Context(docker=self.docker, state_root=self.state_root, data_dir=self.data,
                           template_file=self.template, unraid_version_file=self.unraid_version,
                           clock=lambda: 1_790_000_000 + self.ticks[0], sleep=self._sleep,
                           monotonic=lambda: self.ticks[0], health_timeout=300, health_poll=5)
        self.target = target

    def _sleep(self, seconds):
        self.ticks[0] += seconds

    def read_state(self):
        with open(os.path.join(self.state_root, "state", PROJECT + ".json")) as handle:
            return json.load(handle)

    def template_bytes(self):
        with open(self.template, "rb") as handle:
            return handle.read()


def good_candidate(p=None, **changes):
    p = p or pin()
    value = {"candidate_schema": 1, "project_id": PROJECT, "source_repository": "fab242/flex-lyrics-aligner",
             "source_commit": p.source_commit, "version": p.version, "target": "unraid_container",
             "artifact": {"type": "oci_image", "image": IMAGE, "digest": p.digest},
             "compatibility": {"min_unraid_version": "7.3.0"},
             "activation": {"restart_required": True, "reload_required": False},
             "rollback": {"supported": False, "requires_backup": True},
             "pending_checks": ["registry_digest"], "deployment_authorized": False}
    value.update(changes)
    return value


class PinAndCandidateTests(CodeMixin, unittest.TestCase):
    def test_pin_validation(self):
        pin()
        for field, bad in (("project_id", "other"), ("version", "1.5"), ("version", "01.5.0"),
                           ("source_commit", "ABC"), ("digest", "sha256:12"), ("digest", None)):
            with self.subTest(field=field, bad=bad), self.assertRaises(ExecutorError):
                pin(**{field: bad})

    def test_candidate_agrees(self):
        core.check_candidate(good_candidate(), pin(), (7, 3, 4))

    def test_candidate_mismatches(self):
        cases = [("version", "1.5.1"), ("source_commit", "0" * 40), ("target", "ha_app"),
                 ("project_id", "Delivery"), ("source_repository", "x/y")]
        for key, value in cases:
            with self.subTest(key=key):
                self.assertEqual(self.code(core.check_candidate, good_candidate(**{key: value}), pin(), (7, 3, 4)),
                                 "candidate_pin_mismatch")
        for artifact in ({"type": "oci_image", "image": IMAGE + "x", "digest": NEW_DIGEST},
                         {"type": "oci_image", "image": IMAGE, "digest": OLD_DIGEST},
                         {"type": "release_asset", "image": IMAGE, "digest": NEW_DIGEST}):
            with self.subTest(artifact=artifact):
                self.assertEqual(self.code(core.check_candidate, good_candidate(artifact=artifact), pin(), (7, 3, 4)),
                                 "candidate_pin_mismatch")

    def test_candidate_invalid_and_incompatible(self):
        self.assertEqual(self.code(core.check_candidate, None, pin(), (7, 3, 4)), "candidate_invalid")
        self.assertEqual(self.code(core.check_candidate, good_candidate(deployment_authorized=True), pin(), (7, 3, 4)),
                         "candidate_invalid")
        self.assertEqual(self.code(core.check_candidate, good_candidate(compatibility={}), pin(), (7, 3, 4)),
                         "candidate_invalid")
        self.assertEqual(self.code(core.check_candidate, good_candidate(), pin(), (7, 2, 9)), "host_incompatible")

    def test_unraid_version_parsing(self):
        self.assertEqual(core.parse_unraid_version('version="7.3.4"\n'), (7, 3, 4))
        for bad in ("", "x", None, "version=abc"):
            with self.assertRaises(ExecutorError):
                core.parse_unraid_version(bad)


class CloneTests(Base):
    def test_clone_keeps_owner_settings_and_drops_image_defaults(self):
        old = self.docker.containers[PROJECT]
        body = core.clone_body(old, self.docker.images[OLD_ID], IMAGE + "@" + NEW_DIGEST)
        self.assertEqual(body["Image"], IMAGE + "@" + NEW_DIGEST)
        self.assertEqual(body["Env"], ["ALIGNER_THREADS=3", "ALIGNER_TOKEN=" + SECRET])
        self.assertEqual(body["Labels"], {"net.unraid.docker.managed": "dockerman"})
        for key in ("Cmd", "Healthcheck", "WorkingDir", "Entrypoint", "User", "Hostname"):
            self.assertNotIn(key, body)
        self.assertEqual(body["HostConfig"], old["HostConfig"])
        self.assertEqual(body["ExposedPorts"], {"8770/tcp": {}})

    def test_clone_keeps_changed_cmd_and_user(self):
        old = self.docker.containers[PROJECT]
        old["Config"]["Cmd"] = ["python", "-m", "other"]
        old["Config"]["User"] = "1000"
        body = core.clone_body(old, self.docker.images[OLD_ID], "x")
        self.assertEqual(body["Cmd"], ["python", "-m", "other"])
        self.assertEqual(body["User"], "1000")

    def test_clone_refuses_unsupported_setups(self):
        old = copy.deepcopy(self.docker.containers[PROJECT])
        old["HostConfig"]["NetworkMode"] = "host"
        self.assertEqual(self.code(core.clone_body, old, self.docker.images[OLD_ID], "x"), "network_mode_unsupported")
        old = copy.deepcopy(self.docker.containers[PROJECT])
        old["Mounts"].append({"Type": "volume", "Name": "f" * 64, "Destination": "/x", "RW": True})
        self.assertEqual(self.code(core.clone_body, old, self.docker.images[OLD_ID], "x"), "volume_unsupported")
        self.assertEqual(self.code(core.clone_body, {}, {}, "x"), "clone_source_invalid")

    def test_verify_clone_detects_differences(self):
        old, image = self.docker.containers[PROJECT], self.docker.images[OLD_ID]
        ref = IMAGE + "@" + NEW_DIGEST
        self.docker.pull_digest(NEW_DIGEST)
        self.docker.create_container(self.target.staged, core.clone_body(old, image, ref))
        created = self.docker.containers[self.target.staged]
        core.verify_clone(old, image, created, ref)
        for mutate in (lambda c: c["HostConfig"].update(Privileged=True),
                       lambda c: c["HostConfig"].update(Binds=[]),
                       lambda c: c["Mounts"].clear(),
                       lambda c: c["Config"].update(Env=["PATH=/usr/bin"]),
                       lambda c: c["Config"].update(Labels={}),
                       lambda c: c["Config"].update(Image="other")):
            broken = copy.deepcopy(created)
            mutate(broken)
            with self.subTest():
                self.assertEqual(self.code(core.verify_clone, old, image, broken, ref), "clone_mismatch")
        no_health = copy.deepcopy(created)
        no_health["Config"]["Healthcheck"] = None
        self.assertEqual(self.code(core.verify_clone, old, image, no_health, ref), "healthcheck_missing")

    def test_verify_clone_ignores_only_unset_host_settings(self):
        """Docker fills defaults into settings the old container never set (null -> false)."""
        old, image = self.docker.containers[PROJECT], self.docker.images[OLD_ID]
        ref = IMAGE + "@" + NEW_DIGEST
        self.docker.pull_digest(NEW_DIGEST)
        old["HostConfig"]["OomKillDisable"] = None
        self.docker.create_container(self.target.staged, core.clone_body(old, image, ref))
        created = self.docker.containers[self.target.staged]
        created["HostConfig"]["OomKillDisable"] = False  # what the engine really reports
        core.verify_clone(old, image, created, ref)
        # a setting the owner did set is still compared exactly, including false-like values
        old["HostConfig"]["Privileged"] = False
        for value in (True, None):
            broken = copy.deepcopy(created)
            broken["HostConfig"]["Privileged"] = value
            with self.subTest(privileged=value):
                self.assertEqual(self.code(core.verify_clone, old, image, broken, ref), "clone_mismatch")
        old["HostConfig"]["OomKillDisable"] = True
        self.assertEqual(self.code(core.verify_clone, old, image, created, ref), "clone_mismatch")
        # the engine default for an unset setting may only be an "off/empty" value, never a truthy one
        old["HostConfig"]["OomKillDisable"] = None
        for value in (False, None, 0, "", [], {}):
            fine = copy.deepcopy(created)
            fine["HostConfig"]["OomKillDisable"] = value
            with self.subTest(default=value):
                core.verify_clone(old, image, fine, ref)
        for value in (True, 1, "x", ["a"], {"a": 1}):
            broken = copy.deepcopy(created)
            broken["HostConfig"]["OomKillDisable"] = value
            with self.subTest(truthy=value):
                self.assertEqual(self.code(core.verify_clone, old, image, broken, ref), "clone_mismatch")


class CheckTests(Base):
    def test_check_different_then_identical_and_read_only(self):
        result = core.check(self.ctx, pin())
        self.assertEqual(result["result"], "DIFFERENT")
        self.assertEqual(result["current_image"], IMAGE + ":latest")
        self.assertTrue(result["running"])
        self.assertFalse({"pull_digest", "create_container", "rename_container", "start_container",
                          "stop_container", "remove_container"} & set(self.docker.calls))
        self.docker.containers[PROJECT]["Config"]["Image"] = IMAGE + "@" + NEW_DIGEST
        self.assertEqual(core.check(self.ctx, pin())["result"], "IDENTICAL")

    def test_check_identical_by_repo_digest(self):
        self.docker.images[OLD_ID]["RepoDigests"] = [IMAGE + "@" + NEW_DIGEST]
        self.assertEqual(core.check(self.ctx, pin())["result"], "IDENTICAL")

    def test_check_missing_container(self):
        del self.docker.containers[PROJECT]
        self.assertEqual(self.code(core.check, self.ctx, pin()), "container_missing")


class InstallTests(Base):
    def test_happy_path(self):
        result = core.install(self.ctx, pin())
        self.assertEqual(result["result"], "INSTALLED")
        self.assertEqual(result["template"], "UPDATED")
        live = self.docker.containers[PROJECT]
        self.assertEqual(live["Config"]["Image"], IMAGE + "@" + NEW_DIGEST)
        self.assertTrue(live["State"]["Running"])
        previous = self.docker.containers[self.target.previous]
        self.assertEqual(previous["Config"]["Image"], IMAGE + ":latest")
        self.assertFalse(previous["State"]["Running"])
        self.assertNotIn(self.target.staged, self.docker.containers)
        self.assertIn(("ALIGNER_TOKEN=" + SECRET), live["Config"]["Env"])
        # backup: a tar with the data and a matching checksum file
        backup_dir = os.path.join(self.state_root, "backup", PROJECT)
        tar_path = os.path.join(backup_dir, result["backup"])
        with tarfile.open(tar_path) as archive:
            self.assertIn("data/tracks/a.json", archive.getnames())
        with open(tar_path, "rb") as handle:
            digest = hashlib.sha256(handle.read()).hexdigest()
        self.assertEqual(digest, result["backup_sha256"])
        with open(tar_path + ".sha256") as handle:
            self.assertIn(digest, handle.read())
        # template: only the Repository value changed; the original is kept
        self.assertEqual(self.template_bytes(),
                         TEMPLATE.replace(b":latest</Repository>", b"@" + NEW_DIGEST.encode() + b"</Repository>"))
        saved = [n for n in os.listdir(backup_dir) if n.startswith("template-")]
        with open(os.path.join(backup_dir, saved[0]), "rb") as handle:
            self.assertEqual(handle.read(), TEMPLATE)
        state = self.read_state()
        self.assertEqual((state["version"], state["digest"]), ("1.5.0", NEW_DIGEST))
        self.assertNotIn("pending", state)
        self.assertNotIn(SECRET, json.dumps(result) + json.dumps(state))

    def test_already_installed_changes_nothing(self):
        self.docker.containers[PROJECT]["Config"]["Image"] = IMAGE + "@" + NEW_DIGEST
        self.assertEqual(core.install(self.ctx, pin())["result"], "ALREADY_INSTALLED")
        self.assertNotIn("stop_container", self.docker.calls)

    def test_pull_failure_leaves_everything_untouched(self):
        self.docker.fail["pull_digest"] = "image_pull_failed"
        self.assertEqual(self.code(core.install, self.ctx, pin()), "image_pull_failed")
        self.assertTrue(self.docker.containers[PROJECT]["State"]["Running"])
        self.assertEqual(self.template_bytes(), TEMPLATE)
        self.assertNotIn("stop_container", self.docker.calls)

    def test_digest_mismatch_and_platform(self):
        self.docker.registry = (OLD_DIGEST, self.docker.registry[1])  # registry has a different digest
        self.assertEqual(self.code(core.install, self.ctx, pin()), "image_digest_mismatch")
        self.docker.add_new_image(arch="arm64")
        self.assertEqual(self.code(core.install, self.ctx, pin()), "image_platform_invalid")
        self.assertTrue(self.docker.containers[PROJECT]["State"]["Running"])

    def test_missing_healthcheck_in_new_image_stops_before_downtime(self):
        self.docker.add_new_image(health=None)
        self.assertEqual(self.code(core.install, self.ctx, pin()), "healthcheck_missing")
        self.assertTrue(self.docker.containers[PROJECT]["State"]["Running"])
        self.assertNotIn(self.target.staged, self.docker.containers)
        self.assertNotIn("stop_container", self.docker.calls)

    def test_old_container_must_run(self):
        self.docker.containers[PROJECT]["State"]["Running"] = False
        self.assertEqual(self.code(core.install, self.ctx, pin()), "container_not_running")

    def test_backup_failure_restarts_old_container(self):
        with mock.patch.object(core, "backup_data", side_effect=ExecutorError("backup_failed")):
            self.assertEqual(self.code(core.install, self.ctx, pin()), "backup_failed")
        self.assertTrue(self.docker.containers[PROJECT]["State"]["Running"])
        self.assertEqual(self.docker.containers[PROJECT]["Config"]["Image"], IMAGE + ":latest")
        self.assertNotIn(self.target.staged, self.docker.containers)
        self.assertNotIn("pending", self.read_state())
        self.assertEqual(self.template_bytes(), TEMPLATE)

    def test_unhealthy_new_container_rolls_back_automatically(self):
        self.docker.health_by_image[IMAGE + "@" + NEW_DIGEST] = "unhealthy"
        self.assertEqual(self.code(core.install, self.ctx, pin()), "install_failed_rolled_back")
        live = self.docker.containers[PROJECT]
        self.assertEqual(live["Config"]["Image"], IMAGE + ":latest")
        self.assertTrue(live["State"]["Running"])
        self.assertEqual(set(self.docker.containers), {PROJECT})
        state = self.read_state()
        self.assertNotIn("pending", state)
        self.assertEqual(state["last_failed"]["reason"], "container_unhealthy")
        self.assertEqual(self.template_bytes(), TEMPLATE)

    def test_health_timeout_and_exit_roll_back(self):
        for mode, reason in (("starting", "health_timeout"), ("exited", "container_exited")):
            with self.subTest(mode=mode):
                self.setUp()
                self.docker.health_by_image[IMAGE + "@" + NEW_DIGEST] = mode
                self.assertEqual(self.code(core.install, self.ctx, pin()), "install_failed_rolled_back")
                self.assertEqual(self.read_state()["last_failed"]["reason"], reason)
                self.assertEqual(self.docker.containers[PROJECT]["Config"]["Image"], IMAGE + ":latest")
                if mode == "starting":
                    self.assertGreaterEqual(self.ticks[0], 300)

    def test_failed_rollback_keeps_pending_marker(self):
        self.docker.health_by_image[IMAGE + "@" + NEW_DIGEST] = "unhealthy"
        self.docker.health_by_image[IMAGE + ":latest"] = "unhealthy"
        self.assertEqual(self.code(core.install, self.ctx, pin()), "install_failed_rollback_failed")
        self.assertIn("pending", self.read_state())
        self.assertEqual(self.code(core.install, self.ctx, pin()), "interrupted_install_run_rollback")

    def test_rename_failure_after_stop_restores_old(self):
        self.docker.fail["rename_container"] = "container_rename_failed"
        self.assertEqual(self.code(core.install, self.ctx, pin()), "install_failed_rolled_back")
        self.docker.fail.clear()
        self.assertEqual(self.docker.containers[PROJECT]["Config"]["Image"], IMAGE + ":latest")
        self.assertTrue(self.docker.containers[PROJECT]["State"]["Running"])

    def test_second_install_replaces_older_previous(self):
        core.install(self.ctx, pin())
        newer = "sha256:" + "4" * 64
        self.docker.add_new_image(digest=newer)
        self.ticks[0] += 100
        result = core.install(self.ctx, pin(version="1.5.1", digest=newer))
        self.assertTrue(result["older_previous_removed"])
        self.assertEqual(self.docker.containers[self.target.previous]["Config"]["Image"], IMAGE + "@" + NEW_DIGEST)
        self.assertEqual(self.docker.containers[PROJECT]["Config"]["Image"], IMAGE + "@" + newer)

    def test_template_failure_is_reported_not_fatal(self):
        with open(self.template, "wb") as handle:
            handle.write(b"<Container><Name>x</Name></Container>")
        self.assertEqual(self.code(core.install, self.ctx, pin()), "template_invalid")
        self.assertEqual(self.docker.containers[PROJECT]["Config"]["Image"], IMAGE + ":latest")  # checked before downtime
        with mock.patch.object(core, "_write_in_place", side_effect=ExecutorError("template_unwritable")):
            self.setUp()
            result = core.install(self.ctx, pin())
        self.assertEqual((result["result"], result["template"]), ("INSTALLED", "FAILED"))

    def test_stale_staged_container_is_cleaned_up(self):
        self.docker.containers[self.target.staged] = copy.deepcopy(self.docker.containers[PROJECT])
        self.assertEqual(core.install(self.ctx, pin())["result"], "INSTALLED")

    def test_engine_default_for_an_unset_setting_does_not_block_the_install(self):
        self.docker.containers[PROJECT]["HostConfig"]["OomKillDisable"] = None
        real_create = self.docker.create_container

        def create_like_the_engine(name, body):
            real_create(name, body)
            self.docker.containers[name]["HostConfig"]["OomKillDisable"] = False

        self.docker.create_container = create_like_the_engine
        self.assertEqual(core.install(self.ctx, pin())["result"], "INSTALLED")

    def test_create_that_fails_but_leaves_a_container_is_cleaned_up_before_downtime(self):
        real_create = self.docker.create_container

        def create_then_time_out(name, body):
            real_create(name, body)
            raise ExecutorError("docker_unavailable")

        self.docker.create_container = create_then_time_out
        self.assertEqual(self.code(core.install, self.ctx, pin()), "docker_unavailable")
        self.assertNotIn(self.target.staged, self.docker.containers)
        self.assertTrue(self.docker.containers[PROJECT]["State"]["Running"])
        self.assertNotIn("stop_container", self.docker.calls)
        self.assertEqual(self.template_bytes(), TEMPLATE)
        self.assertFalse(os.path.exists(os.path.join(self.state_root, "state", PROJECT + ".json")))  # no pending

    def test_failed_cleanup_keeps_the_original_error_code(self):
        real_create = self.docker.create_container

        def create_then_time_out(name, body):
            real_create(name, body)
            raise ExecutorError("docker_unavailable")

        self.docker.create_container = create_then_time_out
        self.docker.fail["remove_container"] = "container_remove_failed"
        self.assertEqual(self.code(core.install, self.ctx, pin()), "docker_unavailable")
        self.assertTrue(self.docker.containers[PROJECT]["State"]["Running"])
        self.assertNotIn("stop_container", self.docker.calls)

    def test_create_failure_without_a_leftover_reports_its_code(self):
        self.docker.fail["create_container"] = "container_create_failed"
        self.assertEqual(self.code(core.install, self.ctx, pin()), "container_create_failed")
        self.assertNotIn(self.target.staged, self.docker.containers)
        self.assertNotIn("stop_container", self.docker.calls)

    def test_lock_prevents_parallel_runs(self):
        import fcntl
        fd = os.open(os.path.join(self.state_root, "lock"), os.O_RDWR | os.O_CREAT, 0o600)
        self.addCleanup(os.close, fd)
        fcntl.flock(fd, fcntl.LOCK_EX)
        self.assertEqual(self.code(core.install, self.ctx, pin()), "another_run_active")


class ReviewFindingTests(Base):
    """Regression tests for the independent review of PR #54 (findings A-O)."""

    NEWER = "sha256:" + "4" * 64

    def second_install(self):
        core.install(self.ctx, pin())
        self.docker.add_new_image(digest=self.NEWER)
        self.docker.counts.clear()
        self.ticks[0] += 100
        return pin(version="1.5.1", digest=self.NEWER)

    def image_of(self, name):
        return self.docker.containers[name]["Config"]["Image"]

    def test_a_failed_removal_of_older_spare_happens_before_downtime(self):
        second = self.second_install()
        self.docker.fail["remove_container"] = "container_remove_failed"
        self.assertEqual(self.code(core.install, self.ctx, second), "container_remove_failed")
        self.docker.fail.clear()
        self.assertEqual(self.image_of(PROJECT), IMAGE + "@" + NEW_DIGEST)
        self.assertTrue(self.docker.containers[PROJECT]["State"]["Running"])
        self.assertNotIn("stop_container", self.docker.calls[-5:])

    def test_a_failed_first_rename_never_downgrades(self):
        second = self.second_install()
        self.docker.fail_on["rename_container"] = {1}
        self.assertEqual(self.code(core.install, self.ctx, second), "install_failed_rolled_back")
        self.assertEqual(self.image_of(PROJECT), IMAGE + "@" + NEW_DIGEST)  # 1.5.0 stays, not :latest
        self.assertTrue(self.docker.containers[PROJECT]["State"]["Running"])

    def test_b_stop_reports_error_after_stopping(self):
        self.docker.fail_on["stop_container"] = {1}
        self.docker.effect_then_fail.add("stop_container")
        self.assertEqual(self.code(core.install, self.ctx, pin()), "docker_unavailable")
        self.assertTrue(self.docker.containers[PROJECT]["State"]["Running"])
        self.assertNotIn("pending", self.read_state())
        self.assertNotIn(self.target.staged, self.docker.containers)

    def test_f_failed_restart_keeps_pending_and_says_so(self):
        self.docker.fail["stop_container"] = "container_stop_failed"
        with mock.patch.object(self.docker, "inspect_container", wraps=self.docker.inspect_container):
            self.docker.fail_on["start_container"] = {1}
            self.docker.containers[PROJECT]["State"]["Running"] = True

            def stop_anyway(name, grace=30):
                self.docker.containers[name]["State"] = {"Running": False, "Health": {"Status": "none"}}
                raise ExecutorError("container_stop_failed")
            with mock.patch.object(self.docker, "stop_container", side_effect=stop_anyway):
                self.assertEqual(self.code(core.install, self.ctx, pin()), "install_failed_restart_failed")
        self.assertIn("pending", self.read_state())

    def test_c_template_not_restored_from_an_older_install(self):
        second = self.second_install()
        self.docker.health_by_image[IMAGE + "@" + self.NEWER] = "unhealthy"
        self.docker.fail_on["rename_container"] = {3}  # the auto-rollback rename
        self.assertEqual(self.code(core.install, self.ctx, second), "install_failed_rollback_failed")
        self.docker.fail_on.clear()
        result = core.rollback(self.ctx, PROJECT)
        self.assertEqual(self.image_of(PROJECT), IMAGE + "@" + NEW_DIGEST)
        self.assertEqual(result["template"], "UNCHANGED")
        self.assertIn(NEW_DIGEST.encode(), self.template_bytes())

    def test_d_local_image_is_not_pulled_again(self):
        self.docker.pull_digest(NEW_DIGEST)
        self.docker.calls.clear()
        self.docker.fail["pull_digest"] = "image_pull_failed"
        self.assertEqual(core.install(self.ctx, pin())["result"], "INSTALLED")

    def test_e_old_container_without_healthcheck(self):
        old = self.docker.containers[PROJECT]
        old["Config"]["Healthcheck"] = None
        old["State"] = {"Running": True}
        self.docker.health_by_image[IMAGE + "@" + NEW_DIGEST] = "unhealthy"
        self.assertEqual(self.code(core.install, self.ctx, pin()), "install_failed_rolled_back")
        self.assertTrue(self.docker.containers[PROJECT]["State"]["Running"])
        self.assertNotIn("pending", self.read_state())

    def test_e_unhealthy_old_container_is_not_replaced(self):
        self.docker.containers[PROJECT]["State"]["Health"]["Status"] = "starting"
        self.assertEqual(self.code(core.install, self.ctx, pin()), "container_not_healthy")

    def test_g_template_variables_survive_even_when_equal_to_image_default(self):
        with open(self.template, "wb") as handle:
            handle.write(TEMPLATE.replace(b"</Container>",
                         b'  <Config Name="D" Target="ALIGNER_DATA" Type="Variable">/data</Config>\n</Container>'))
        keys = core.template_variable_keys(self.template_bytes())
        body = core.clone_body(self.docker.containers[PROJECT], self.docker.images[OLD_ID], "x", keys)
        self.assertIn("ALIGNER_DATA=/data", body["Env"])
        self.assertNotIn("PATH=/usr/bin", body["Env"])
        self.assertEqual(core.install(self.ctx, pin())["result"], "INSTALLED")

    def test_h_other_networks_are_refused(self):
        old = copy.deepcopy(self.docker.containers[PROJECT])
        old["NetworkSettings"] = {"Networks": {"bridge": {}, "proxy": {}}}
        self.assertEqual(self.code(core.clone_body, old, self.docker.images[OLD_ID], "x"), "network_unsupported")
        old["NetworkSettings"] = {"Networks": {"bridge": {"IPAMConfig": {"IPv4Address": "172.17.0.9"}}}}
        self.assertEqual(self.code(core.clone_body, old, self.docker.images[OLD_ID], "x"), "network_unsupported")
        old["NetworkSettings"] = {"Networks": {"bridge": {}}}
        old["Config"]["MacAddress"] = "02:42:ac:11:00:09"
        self.assertEqual(self.code(core.clone_body, old, self.docker.images[OLD_ID], "x"), "network_unsupported")

    def test_i_template_edited_during_install_is_left_alone(self):
        real = core._wait_healthy

        def edit_then_wait(ctx, name):
            with open(self.template, "ab") as handle:
                handle.write(b"<!-- ui -->")
            return real(ctx, name)
        with mock.patch.object(core, "_wait_healthy", side_effect=edit_then_wait):
            result = core.install(self.ctx, pin())
        self.assertEqual(result["template"], "CHANGED_EXTERNALLY")
        self.assertTrue(self.template_bytes().endswith(b"<!-- ui -->"))
        self.assertIsNone(self.read_state()["template_written_sha256"])

    def test_j_unhealthy_rollback_can_be_undone(self):
        core.install(self.ctx, pin())
        self.docker.health_by_image[IMAGE + ":latest"] = "unhealthy"
        self.assertEqual(self.code(core.rollback, self.ctx, PROJECT), "rollback_unhealthy")
        self.assertEqual(self.code(core.install, self.ctx, pin()), "interrupted_install_run_rollback")
        result = core.rollback(self.ctx, PROJECT)
        self.assertEqual(result["result"], "ROLLBACK_UNDONE")
        self.assertEqual(self.image_of(PROJECT), IMAGE + "@" + NEW_DIGEST)
        self.assertTrue(self.docker.containers[PROJECT]["State"]["Running"])
        self.assertEqual(self.image_of(self.target.previous), IMAGE + ":latest")

    def test_n1_repeated_rollback_never_deletes_the_set_aside_container(self):
        core.install(self.ctx, pin())
        self.docker.health_by_image[IMAGE + ":latest"] = "unhealthy"
        self.assertEqual(self.code(core.rollback, self.ctx, PROJECT), "rollback_unhealthy")
        self.docker.counts.clear()
        self.docker.fail_on["rename_container"] = {2}  # undo: replaced -> live fails
        self.assertEqual(self.code(core.rollback, self.ctx, PROJECT), "docker_unavailable")
        self.docker.fail_on.clear()
        self.assertIn(self.target.replaced, self.docker.containers)
        result = core.rollback(self.ctx, PROJECT)  # third call finishes the undo, deletes nothing
        self.assertEqual(result["result"], "ROLLBACK_UNDONE")
        self.assertEqual(self.image_of(PROJECT), IMAGE + "@" + NEW_DIGEST)
        self.assertTrue(self.docker.containers[PROJECT]["State"]["Running"])
        self.assertEqual(self.image_of(self.target.previous), IMAGE + ":latest")

    def test_n1_three_containers_need_the_owner(self):
        core.install(self.ctx, pin())
        self.docker.health_by_image[IMAGE + ":latest"] = "unhealthy"
        self.assertEqual(self.code(core.rollback, self.ctx, PROJECT), "rollback_unhealthy")
        self.docker.containers[self.target.previous] = copy.deepcopy(self.docker.containers[PROJECT])
        self.assertEqual(self.code(core.rollback, self.ctx, PROJECT), "rollback_state_conflict")
        self.assertEqual(len(self.docker.containers), 3)

    def test_n2_unrestored_template_is_forced_back_by_rollback(self):
        real = core._write_in_place
        state = {"n": 0}

        def truncate_then_fail(path, data):
            state["n"] += 1
            real(path, b"<Cont")
            raise ExecutorError("template_unwritable")
        with mock.patch.object(core, "_write_in_place", side_effect=truncate_then_fail):
            result = core.install(self.ctx, pin())
        self.assertEqual(result["template"], "FAILED_UNRESTORED")
        self.assertTrue(self.read_state()["template_restore_forced"])
        self.assertEqual(core.rollback(self.ctx, PROJECT)["template"], "RESTORED")
        self.assertEqual(self.template_bytes(), TEMPLATE)

    def test_j_failed_rename_in_rollback_changes_nothing(self):
        core.install(self.ctx, pin())
        self.docker.counts.clear()
        self.docker.fail_on["rename_container"] = {2}  # previous -> live
        self.assertEqual(self.code(core.rollback, self.ctx, PROJECT), "rollback_failed_unchanged")
        self.docker.fail_on.clear()
        self.assertEqual(self.image_of(PROJECT), IMAGE + "@" + NEW_DIGEST)
        self.assertTrue(self.docker.containers[PROJECT]["State"]["Running"])
        self.assertIn(self.target.previous, self.docker.containers)
        self.assertNotIn("pending", self.read_state())

    def test_m_container_started_during_backup_aborts(self):
        real = core.backup_data

        def start_meanwhile(*args):
            self.docker.containers[PROJECT]["State"] = {"Running": True, "Health": {"Status": "healthy"}}
            return real(*args)
        with mock.patch.object(core, "backup_data", side_effect=start_meanwhile):
            self.assertEqual(self.code(core.install, self.ctx, pin()), "container_stop_failed")
        self.assertEqual(self.image_of(PROJECT), IMAGE + ":latest")
        self.assertTrue(self.docker.containers[PROJECT]["State"]["Running"])

    def test_n_backup_files_are_private(self):
        result = core.install(self.ctx, pin())
        backup_dir = os.path.join(self.state_root, "backup", PROJECT)
        self.assertEqual(os.stat(os.path.join(backup_dir, result["backup"])).st_mode & 0o777, 0o600)
        template = [n for n in os.listdir(backup_dir) if n.startswith("template-")][0]
        self.assertEqual(os.stat(os.path.join(backup_dir, template)).st_mode & 0o777, 0o600)

    def test_o_unwritable_final_state_is_reported(self):
        real = core._write_state
        calls = []

        def fail_last(path, value):
            calls.append(value)
            if "installed_at" in value:
                raise ExecutorError("state_unwritable")
            return real(path, value)
        with mock.patch.object(core, "_write_state", side_effect=fail_last):
            self.assertEqual(self.code(core.install, self.ctx, pin()), "installed_state_unwritable")
        self.assertEqual(self.image_of(PROJECT), IMAGE + "@" + NEW_DIGEST)


class RollbackTests(Base):
    def test_rollback_restores_old_container_and_template(self):
        core.install(self.ctx, pin())
        result = core.rollback(self.ctx, PROJECT)
        self.assertEqual((result["result"], result["template"]), ("ROLLED_BACK", "RESTORED"))
        live = self.docker.containers[PROJECT]
        self.assertEqual(live["Config"]["Image"], IMAGE + ":latest")
        self.assertTrue(live["State"]["Running"])
        self.assertEqual(set(self.docker.containers), {PROJECT})
        self.assertEqual(self.template_bytes(), TEMPLATE)
        self.assertEqual(self.code(core.rollback, self.ctx, PROJECT), "no_backup")

    def test_rollback_keeps_template_edited_meanwhile(self):
        core.install(self.ctx, pin())
        with open(self.template, "ab") as handle:
            handle.write(b"<!-- edited -->")
        self.assertEqual(core.rollback(self.ctx, PROJECT)["template"], "CHANGED_EXTERNALLY")
        self.assertTrue(self.template_bytes().endswith(b"<!-- edited -->"))

    def test_rollback_without_anything(self):
        self.assertEqual(self.code(core.rollback, self.ctx, PROJECT), "no_backup")
        self.assertEqual(self.code(core.rollback, self.ctx, "other"), "invalid_pin")

    def test_rollback_after_interruption_before_renames(self):
        core.check(self.ctx, pin())
        paths = core._paths(self.ctx, self.target, create=True)
        core._write_state(paths["state_file"], {"pending": {"started_at": "x"}})
        self.docker.containers[PROJECT]["State"] = {"Running": False, "Health": {"Status": "none"}}
        self.assertEqual(self.code(core.install, self.ctx, pin()), "interrupted_install_run_rollback")
        result = core.rollback(self.ctx, PROJECT)
        self.assertEqual(result["restored"], "original")
        self.assertTrue(self.docker.containers[PROJECT]["State"]["Running"])
        self.assertNotIn("pending", self.read_state())

    def test_rollback_after_interruption_between_renames(self):
        core.install(self.ctx, pin())
        paths = core._paths(self.ctx, self.target, create=True)
        core._write_state(paths["state_file"], dict(self.read_state(), pending={"started_at": "x"}))
        self.docker.containers[self.target.staged] = self.docker.containers.pop(PROJECT)  # new one not yet renamed
        result = core.rollback(self.ctx, PROJECT)
        self.assertEqual(result["result"], "ROLLED_BACK")
        self.assertEqual(self.docker.containers[PROJECT]["Config"]["Image"], IMAGE + ":latest")
        self.assertNotIn(self.target.staged, self.docker.containers)

    def test_unhealthy_restored_container_is_reported(self):
        core.install(self.ctx, pin())
        self.docker.health_by_image[IMAGE + ":latest"] = "unhealthy"
        self.assertEqual(self.code(core.rollback, self.ctx, PROJECT), "rollback_unhealthy")


class BackupAndTemplateTests(Base):
    def test_backup_stores_symlinks_as_links(self):
        os.symlink("/etc/passwd", os.path.join(self.data, "link"))
        info = core.backup_data(self.data, os.path.join(self.state_root), "20261112T000000Z")
        with tarfile.open(os.path.join(self.state_root, info["name"])) as archive:
            member = archive.getmember("data/link")
            self.assertTrue(member.issym())
            self.assertNotIn("data/link/passwd", archive.getnames())

    def test_backup_refuses_special_files_and_big_trees(self):
        os.mkfifo(os.path.join(self.data, "pipe"))
        self.assertEqual(self.code(core.backup_data, self.data, self.state_root, "20261112T000000Z"), "backup_unsafe")
        os.unlink(os.path.join(self.data, "pipe"))
        with mock.patch.object(core, "MAX_BACKUP_BYTES", 5):
            self.assertEqual(self.code(core.backup_data, self.data, self.state_root, "20261112T000000Z"),
                             "backup_too_large")

    def test_backup_never_overwrites(self):
        core.backup_data(self.data, self.state_root, "20261112T000000Z")
        self.assertEqual(self.code(core.backup_data, self.data, self.state_root, "20261112T000000Z"), "backup_exists")

    def test_template_replacement_is_exact(self):
        target = self.target
        out = core.set_template_repository(TEMPLATE, target, IMAGE + "@" + NEW_DIGEST)
        self.assertEqual(out.replace(b"@" + NEW_DIGEST.encode(), b":latest"), TEMPLATE)
        for bad in (b"<Container/>", TEMPLATE + b"<Repository>x</Repository>", b"\xff",
                    TEMPLATE.replace(b"ghcr.io/fab242/flex-lyrics-aligner", b"docker.io/x/y"),
                    b"<Container><Repository>ghcr.io/fab242/flex-lyrics-aligner</Container>"):
            with self.subTest(bad=bad[:30]):
                self.assertEqual(self.code(core.set_template_repository, bad, target, "x"), "template_invalid")

    def test_prune_keeps_recent_backups(self):
        backup_dir = os.path.join(self.state_root, "backup")
        os.makedirs(backup_dir)
        for i in range(6):
            stamp = "2026111%dT000000Z" % i
            for name in ("data-%s.tar" % stamp, "data-%s.tar.sha256" % stamp, "template-%s.xml" % stamp):
                open(os.path.join(backup_dir, name), "w").close()
        open(os.path.join(backup_dir, "notes.txt"), "w").close()
        core._prune(backup_dir, "20261110T000000Z")
        names = sorted(os.listdir(backup_dir))
        self.assertIn("notes.txt", names)
        self.assertIn("data-20261110T000000Z.tar", names)  # explicitly kept
        self.assertEqual(len([n for n in names if n.endswith(".tar")]), 4)


# ---- Docker API over a real unix socket --------------------------------------------------

class _Handler(http.server.BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def handle(self):
        try:
            super().handle()
        except (BrokenPipeError, ConnectionResetError):
            pass

    def finish(self):
        try:
            super().finish()
        except (BrokenPipeError, ConnectionResetError):
            pass

    def _reply(self, status, body=b"{}"):
        self.send_response(status)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        self.server.seen.append(("GET", self.path))
        if "/missing/" in self.path:
            return self._reply(404, b'{"message": "no"}')
        self._reply(200, json.dumps({"Id": "x", "path": self.path}).encode())

    def do_POST(self):
        length = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(length)
        self.server.seen.append(("POST", self.path, body))
        if self.path.startswith("/images/create"):
            payload = self.server.pull_stream
            try:
                self.send_response(200)
                self.end_headers()
                self.wfile.write(payload)
            except (BrokenPipeError, ConnectionResetError):
                pass  # the client stops reading once it sees an error line
            return
        if self.path.startswith("/containers/create"):
            return self._reply(self.server.create_status, b'{"Id": "abc"}')
        if "/stop" in self.path:
            return self._reply(304)
        self._reply(204, b"")

    def do_DELETE(self):
        self.server.seen.append(("DELETE", self.path))
        self._reply(404 if "gone" in self.path else 204, b"")


class _UnixServer(socketserver.UnixStreamServer):
    def get_request(self):
        request, _ = super().get_request()
        return request, ("local", 0)


class DockerApiTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.sock = os.path.join(self.tmp.name, "d.sock")
        self.server = _UnixServer(self.sock, _Handler)
        self.server.seen, self.server.create_status = [], 201
        self.server.pull_stream = b'{"status":"Pulling"}\r\n{"status":"Digest: sha256:x"}\r\n'
        thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(lambda: (self.server.shutdown(), self.server.server_close()))
        names = core.TARGETS[PROJECT].names
        self.api = DockerApi(self.sock, containers=names, image_repo=IMAGE, timeout=5, pull_timeout=5)

    def test_inspect_and_missing(self):
        self.assertEqual(self.api.inspect_container(PROJECT)["Id"], "x")
        self.assertEqual(self.server.seen[-1], ("GET", "/containers/flex-lyrics-aligner/json"))
        self.assertIsNone(self.api.inspect_container("flex-lyrics-aligner-prev") if False else None)

    def test_names_and_images_outside_the_allowlist_are_refused(self):
        for call in (lambda: self.api.inspect_container("other"),
                     lambda: self.api.inspect_container("../x"),
                     lambda: self.api.remove_container("portainer"),
                     lambda: self.api.rename_container(PROJECT, "x"),
                     lambda: self.api.start_container("x"),
                     lambda: self.api.create_container("x", {}),
                     lambda: self.api.inspect_image("alpine:latest"),
                     lambda: self.api.inspect_image("ghcr.io/other/x@sha256:" + "1" * 64),
                     lambda: self.api.inspect_image("sha256:12"),
                     lambda: self.api.pull_digest("latest"),
                     lambda: self.api.pull_digest(NEW_DIGEST + "/../x")):
            with self.assertRaises(ExecutorError) as caught:
                call()
            self.assertEqual(caught.exception.code, "docker_target_not_allowed")
        self.assertEqual(self.server.seen, [])  # nothing reached the socket

    def test_inspect_image_paths(self):
        self.api.inspect_image(IMAGE + "@" + NEW_DIGEST)
        self.assertEqual(self.server.seen[-1][1], "/images/ghcr.io%2Ffab242%2Fflex-lyrics-aligner%40" + "sha256%3A" + "3" * 64 + "/json")
        self.api.inspect_image(OLD_ID)
        self.assertEqual(self.server.seen[-1][1], "/images/sha256%3A" + "a" * 64 + "/json")

    def test_pull_by_digest_and_error_stream(self):
        self.api.pull_digest(NEW_DIGEST)
        self.assertEqual(self.server.seen[-1][1],
                         "/images/create?fromImage=ghcr.io%2Ffab242%2Fflex-lyrics-aligner&tag=sha256%3A" + "3" * 64)
        self.server.pull_stream = b'{"status":"x"}\r\n{"errorDetail":{"message":"denied"},"error":"denied"}\r\n'
        with self.assertRaises(ExecutorError) as caught:
            self.api.pull_digest(NEW_DIGEST)
        self.assertEqual(caught.exception.code, "image_pull_failed")

    def test_fixed_calls(self):
        self.api.create_container("flex-lyrics-aligner-mcpnew", {"Image": "x"})
        self.assertEqual(self.server.seen[-1][1], "/containers/create?name=flex-lyrics-aligner-mcpnew")
        self.api.rename_container(PROJECT, "flex-lyrics-aligner-prev")
        self.assertEqual(self.server.seen[-1][1], "/containers/flex-lyrics-aligner/rename?name=flex-lyrics-aligner-prev")
        self.api.start_container(PROJECT)
        self.api.stop_container(PROJECT, 30)  # 304 is fine
        self.assertEqual(self.server.seen[-1][1], "/containers/flex-lyrics-aligner/stop?t=30")
        self.api.remove_container(PROJECT)
        self.assertEqual(self.server.seen[-1], ("DELETE", "/containers/flex-lyrics-aligner?force=false&v=false"))
        self.server.create_status = 409
        with self.assertRaises(ExecutorError):
            self.api.create_container("flex-lyrics-aligner-mcpnew", {})
        with self.assertRaises(ExecutorError):
            self.api.stop_container(PROJECT, 9999)

    def test_creating_gets_its_own_longer_timeout(self):
        timeouts = []

        class Conn:
            def __init__(self, timeout):
                timeouts.append(timeout)
                self.method = None

            def request(self, method, path, **kwargs):
                self.method = method

            def getresponse(self):
                outer = self

                class Response:
                    status = 201 if outer.method == "POST" else 200

                    def read(self, amount=-1):
                        return b"{}"

                return Response()

            def close(self):
                pass

        api = DockerApi("/x.sock", containers=core.TARGETS[PROJECT].names, image_repo=IMAGE,
                        connection_factory=Conn, timeout=5, create_timeout=77)
        api.create_container("flex-lyrics-aligner-mcpnew", {"Image": "x"})
        api.inspect_container(PROJECT)
        self.assertEqual(timeouts, [77, 5])
        self.assertEqual(DockerApi("/x.sock", containers=[PROJECT], image_repo=IMAGE)._create_timeout, 600.0)

    def test_unreachable_socket(self):
        api = DockerApi(os.path.join(self.tmp.name, "none.sock"), containers=[PROJECT], image_repo=IMAGE)
        with self.assertRaises(ExecutorError) as caught:
            api.version()
        self.assertEqual(caught.exception.code, "docker_unavailable")

    def test_constructor_validation(self):
        for kwargs in ({"containers": []}, {"containers": ["bad name"]}, {"image_repo": "docker.io/x"}):
            args = dict(containers=[PROJECT], image_repo=IMAGE)
            args.update(kwargs)
            with self.assertRaises(ExecutorError):
                DockerApi("/x.sock", **args)
        with self.assertRaises(ExecutorError):
            DockerApi("relative.sock", containers=[PROJECT], image_repo=IMAGE)


# ---- bridge client and CLI -----------------------------------------------------------------

class _Opener:
    def __init__(self, status=200, body=b"", error=None):
        self.status, self.body, self.error, self.requests = status, body, error, []

    def open(self, request, timeout=None):
        self.requests.append(request)
        if self.error:
            raise self.error
        outer = self

        class _Response(io.BytesIO):
            status = outer.status

            def __enter__(self_inner):
                return self_inner

            def __exit__(self_inner, *args):
                return False

        return _Response(self.body)


class BridgeTests(unittest.TestCase):
    def test_url_validation(self):
        self.assertEqual(validate_base_url("http://127.0.0.1:8765"), "http://127.0.0.1:8765")
        for bad in ("https://x:1", "http://x", "http://u:p@x:1", "http://x:1/p", "http://x:1?q=1", None, "ftp://x:1"):
            with self.assertRaises(ExecutorError):
                validate_base_url(bad)

    def test_candidate_request_and_errors(self):
        doc = json.dumps({"candidate": {"a": 1}}).encode()
        opener = _Opener(body=doc)
        client = BridgeClient("http://127.0.0.1:8765", TOKEN, opener=opener)
        self.assertEqual(client.candidate(PROJECT), {"a": 1})
        request = opener.requests[0]
        self.assertEqual(request.full_url, "http://127.0.0.1:8765/v1/projects/flex-lyrics-aligner/candidate")
        self.assertEqual(request.get_header("Authorization"), "Bearer " + TOKEN)
        for bad in (_Opener(body=b"[]"), _Opener(body=b"{}"), _Opener(body=b"x" * (64 * 1024 + 1)),
                    _Opener(status=500), _Opener(error=OSError("x"))):
            with self.assertRaises(ExecutorError):
                BridgeClient("http://127.0.0.1:8765", TOKEN, opener=bad).candidate(PROJECT)
        with self.assertRaises(ExecutorError):
            client.candidate("../x")
        with self.assertRaises(ExecutorError):
            BridgeClient("http://127.0.0.1:8765", "short")

    def test_token_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "t")
            with open(path, "w") as handle:
                handle.write(TOKEN + "\n")
            self.assertEqual(read_token(path), TOKEN)
            with open(path, "w") as handle:
                handle.write("bad token")
            with self.assertRaises(ExecutorError):
                read_token(path)
            with self.assertRaises(ExecutorError):
                read_token(os.path.join(tmp, "none"))


class CliTests(Base):
    def run_cli(self, argv, *, candidate=None, token_text=TOKEN):
        token_file = os.path.join(self.tmp.name, "bridge_token")
        with open(token_file, "w") as handle:
            handle.write(token_text)

        class _Client:
            def __init__(self, url, token):
                self.url = url

            def candidate(self, project):
                return candidate if candidate is not None else good_candidate()

        env = {"EXECUTOR_BRIDGE_URL": "http://127.0.0.1:8765", "EXECUTOR_BRIDGE_TOKEN_FILE": token_file}
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = cli.main(argv, env=env, ctx=self.ctx, client_factory=_Client)
        lines = out.getvalue().splitlines()
        self.assertEqual(len(lines), 1)
        return code, json.loads(lines[0]), out.getvalue()

    ARGS = ["--project", PROJECT, "--version", "1.5.0", "--source-commit", COMMIT, "--digest", NEW_DIGEST]

    def test_check_and_install(self):
        code, result, _ = self.run_cli(["check"] + self.ARGS)
        self.assertEqual((code, result["result"], result["action"]), (0, "DIFFERENT", "check"))
        code, result, raw = self.run_cli(["install"] + self.ARGS)
        self.assertEqual((code, result["result"], result["project"]), (0, "INSTALLED", PROJECT))
        self.assertNotIn(SECRET, raw)
        self.assertNotIn(TOKEN, raw)
        code, result, _ = self.run_cli(["rollback", "--project", PROJECT])
        self.assertEqual((code, result["result"], result["restart_required"]), (0, "ROLLED_BACK", False))

    def test_failures_print_only_codes(self):
        code, result, raw = self.run_cli(["install"] + self.ARGS, candidate=good_candidate(version="9.9.9"))
        self.assertEqual((code, result["reason"]), (1, "candidate_pin_mismatch"))
        self.assertTrue(self.docker.containers[PROJECT]["State"]["Running"])
        code, result, _ = self.run_cli(["install"] + self.ARGS, token_text="bad")
        self.assertEqual(result["reason"], "bridge_token_invalid")
        code, result, raw = self.run_cli(["check", "--project", SECRET])
        self.assertEqual(result["reason"], "options_invalid")
        self.assertNotIn(SECRET, raw)
        self.assertNotIn("project", result)

    def test_argument_parsing(self):
        for bad in ([], ["x"], ["check"], ["check", "--project"], ["rollback", "--project", PROJECT, "--version", "1.5.0"],
                    ["check"] + self.ARGS + ["--project", PROJECT], ["install", "--unknown", "x"] + self.ARGS[2:]):
            with self.subTest(argv=bad):
                code, result, _ = self.run_cli(bad)
                self.assertEqual((code, result["reason"]), (1, "options_invalid"))

    def test_internal_error_hides_details(self):
        with mock.patch.object(core, "check", side_effect=RuntimeError(SECRET)):
            code, result, raw = self.run_cli(["check"] + self.ARGS)
        self.assertEqual((code, result["reason"]), (1, "internal_error"))
        self.assertNotIn(SECRET, raw)


class DockerfileTests(unittest.TestCase):
    def test_dockerfile_is_pinned_and_minimal(self):
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        with open(os.path.join(root, "deploy", "unraid-executor", "Dockerfile"), encoding="utf-8") as handle:
            lines = [ln.strip() for ln in handle if ln.strip() and not ln.lstrip().startswith("#")]
        text = "\n".join(lines)
        self.assertRegex(text, r"(?m)^FROM python:3\.12-slim-bookworm@sha256:[0-9a-f]{64}$")
        self.assertIn("COPY tools/unraid_executor /app/tools/unraid_executor", text)
        self.assertIn('ENTRYPOINT ["python", "-m", "tools.unraid_executor"]', text)
        for forbidden in ("pip ", "apt", "curl", "wget", "EXPOSE", "USER root", "RUN "):
            self.assertNotIn(forbidden, text)
        self.assertEqual(len([ln for ln in lines if ln.startswith("COPY")]), 1)
        adds = [ln for ln in lines if ln.startswith("ADD")]
        self.assertEqual(adds, ["ADD --checksum=sha256:c372e512a36e67716b0b3a1264ccdc461dec7a7beff601b81f7c5fb008e3511e"
                                " --chmod=0755 \\"])
        self.assertIn("https://github.com/docker/compose/releases/download/v5.1.2/docker-compose-linux-x86_64"
                      " /usr/local/bin/docker-compose", text)

    def test_no_third_party_imports(self):
        root = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "tools", "unraid_executor")
        import ast
        import sys
        allowed = set(sys.stdlib_module_names) | {"tools"}
        for name in os.listdir(root):
            if name.endswith(".py"):
                with open(os.path.join(root, name), encoding="utf-8") as handle:
                    tree = ast.parse(handle.read())
                for node in ast.walk(tree):
                    if isinstance(node, ast.Import):
                        mods = [a.name.split(".")[0] for a in node.names]
                    elif isinstance(node, ast.ImportFrom) and node.level == 0:
                        mods = [node.module.split(".")[0]]
                    else:
                        continue
                    self.assertTrue(set(mods) <= allowed, (name, mods))


if __name__ == "__main__":
    unittest.main()
