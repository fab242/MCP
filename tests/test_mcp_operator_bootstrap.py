"""One-time switch-over on Unraid (U8b): synthetic Docker, temporary files, no network."""
import copy
import os
import stat
import tempfile
import tomllib
import unittest
from pathlib import Path

from tools.mcp_operator.bootstrap import (BOOTSTRAP_ALLOWED, Bootstrap, BootstrapError, append_jobs,
                                          forwarder_onto_bridge_image, host_path, operator_config)
from tools.mcp_operator.docker import DockerError, check_name

NEW = "ghcr.io/fab242/mcp-release-bridge@sha256:" + "2" * 64
OLD = "ghcr.io/fab242/mcp-release-bridge@sha256:" + "1" * 64
PLANNER_IMG = "ghcr.io/fab242/mcp-update-planner@sha256:" + "3" * 64
BASE_IMG = "python:3.12-slim-bookworm@sha256:" + "9" * 64
POLICY = '[bridge]\napp_id = 5708316\ninstallation_id = 180779341\n\n[projects.Delivery]\nrepository = "fab242/Delivery"\nworkflow = ".github/workflows/release.yml"\nevent = "workflow_dispatch"\nmax_asset_bytes = 400401\n'


class FakeDocker:
    def __init__(self, secure):
        self.containers, self.log, self.n, self.fail_start, self.images = {}, [], 0, set(), {NEW}
        bridge = self.add("mcp-release-bridge", OLD, "mcp-readonly-net", env=[
            "BRIDGE_POLICY_FILE=/run/cfg/bridge-policy.toml", "BRIDGE_CLIENTS_FILE=/run/cfg/clients.json",
            "BRIDGE_GITHUB_APP_PRIVATE_KEY_FILE=/run/cfg/github-app.pem"],
            mounts=[(secure, "/run/cfg")], ports={"8766/tcp": [{"HostIp": "192.0.2.83", "HostPort": "8766"}]})
        self.add("mcp-update-planner", PLANNER_IMG, "container:" + bridge, env=["PLANNER_X=secret-value"])
        self.add("mcp-bridge-forwarder", BASE_IMG, "container:" + bridge, env=["FORWARDER_PROJECTS=Delivery"],
                 mounts=[("/mnt/src", "/app")], workdir="/app", cmd=["python", "-m", "tools.bridge_forwarder"])

    def add(self, name, image, mode, env=(), mounts=(), ports=None, workdir="", cmd=None, running=True):
        self.n += 1
        ident = "id%02d" % self.n
        binds = ["%s:%s:ro" % m for m in mounts]
        self.containers[name] = {
            "Id": ident, "Name": name, "State": {"Running": running},
            "Config": {"Image": image, "Env": list(env), "WorkingDir": workdir, "Cmd": cmd, "Hostname": ident},
            "HostConfig": {"NetworkMode": mode, "Binds": binds or None, "PortBindings": ports or {},
                           "ReadonlyRootfs": True},
            "Mounts": [{"Type": "bind", "Source": s, "Destination": d} for s, d in mounts],
            "NetworkSettings": {"Networks": {} if mode.startswith("container:") else {mode: {"Aliases": ["a"]}}}}
        return ident

    def by_id(self, ident):
        return next(c for c in self.containers.values() if c["Id"] == ident)

    def inspect(self, name):
        check_name(name, BOOTSTRAP_ALLOWED)
        found = self.containers.get(name)
        return copy.deepcopy(found) if found else None

    def image_exists(self, image):
        return image in self.images | {OLD, PLANNER_IMG, BASE_IMG}

    def pull(self, image, auth=None):
        raise AssertionError("bootstrap must not pull")

    def rename(self, ident, new):
        check_name(new, BOOTSTRAP_ALLOWED)
        container = self.by_id(ident)
        del self.containers[container["Name"]]
        container["Name"] = new
        self.containers[new] = container

    def create(self, name, config):
        check_name(name, BOOTSTRAP_ALLOWED)
        self.n += 1
        ident = "id%02d" % self.n
        binds = config["HostConfig"].get("Binds") or []
        self.containers[name] = {
            "Id": ident, "Name": name, "State": {"Running": False}, "Config": copy.deepcopy(config),
            "HostConfig": copy.deepcopy(config["HostConfig"]),
            "Mounts": [{"Type": "bind", "Source": b.split(":")[0], "Destination": b.split(":")[1]} for b in binds]}
        self.log.append(("create", name))
        return ident

    def start(self, ident):
        container = self.by_id(ident)
        container["State"]["Running"] = container["Name"] not in self.fail_start
        self.log.append(("start", container["Name"]))

    def stop(self, ident, seconds=20):
        self.by_id(ident)["State"]["Running"] = False

    def remove(self, ident):
        del self.containers[self.by_id(ident)["Name"]]
        self.log.append(("remove", ident))


class Probe:
    def __init__(self, job=401, mirror=200):
        self.job, self.mirror, self.calls = job, mirror, []

    def __call__(self, url, timeout=5):
        self.calls.append(url)
        return self.job if url.endswith("/job") else self.mirror


class BootstrapTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(os.path.realpath(tmp.name))
        self.secure, self.data = root / "secure", root / "appdata"
        self.secure.mkdir()
        self.data.mkdir()
        for name, content in (("bridge-policy.toml", POLICY), ("clients.json", "[]"), ("github-app.pem", "k")):
            (self.secure / name).write_text(content)
            (self.secure / name).chmod(0o400)
        self.docker = FakeDocker(str(self.secure))
        self.before = {name: c["Id"] for name, c in self.docker.containers.items()}

    def boot(self, probe=None, **kwargs):
        return Bootstrap(self.docker, image=NEW, secure_dir=str(self.secure), data_dir=str(self.data),
                         wait=lambda s: None, probe=probe or Probe(), **kwargs)

    def test_full_switch_over(self):
        probe = Probe()
        result = self.boot(probe).run()
        self.assertEqual("BOOTSTRAPPED", result["result"], result)
        policy = tomllib.loads((self.secure / "bridge-policy.toml").read_text())
        self.assertEqual({"repository": "fab242/MCP", "directory": "ops/jobs"}, policy["jobs"])
        self.assertEqual(0o400, stat.S_IMODE((self.secure / "bridge-policy.toml").stat().st_mode))
        self.assertEqual(1, len(list(self.secure.glob("bridge-policy.toml.bak-u8b-*"))))
        c = self.docker.containers
        bridge = c["mcp-release-bridge"]
        self.assertEqual(NEW, bridge["Config"]["Image"])
        forwarder = c["mcp-bridge-forwarder"]
        self.assertEqual((NEW, ["python", "-m", "tools.bridge_forwarder"], None),
                         (forwarder["Config"]["Image"], forwarder["Config"]["Cmd"], forwarder["HostConfig"]["Binds"]))
        self.assertNotIn("WorkingDir", forwarder["Config"])
        self.assertEqual(["FORWARDER_PROJECTS=Delivery"], forwarder["Config"]["Env"])
        self.assertEqual("container:" + bridge["Id"], forwarder["HostConfig"]["NetworkMode"])
        planner = c["mcp-update-planner"]
        self.assertEqual((PLANNER_IMG, "container:" + bridge["Id"]),
                         (planner["Config"]["Image"], planner["HostConfig"]["NetworkMode"]))
        operator = c["mcp-operator"]
        self.assertTrue(operator["State"]["Running"])
        env = operator["Config"]["Env"]
        self.assertIn("OPERATOR_APP_ID=5708316", env)
        self.assertIn("OPERATOR_CLIENTS_FILE=/secure/clients.json", env)
        self.assertIn("OPERATOR_MIRROR_URL=http://192.0.2.83:8767/ha-apps.git", env)
        self.assertEqual("0:0", operator["Config"]["User"])
        self.assertEqual(["CHOWN", "DAC_OVERRIDE", "FOWNER"], operator["HostConfig"]["CapAdd"])
        for name in ("mcp-release-bridge-prev", "mcp-bridge-forwarder-prev", "mcp-update-planner-prev"):
            self.assertFalse(c[name]["State"]["Running"])
        self.assertEqual(["http://192.0.2.83:8766/v1/projects/Delivery/job",
                          "http://192.0.2.83:8767/ha-apps.git/info/refs"], probe.calls)
        self.assertNotIn("secret-value", str(result))

    def test_policy_with_jobs_is_left_alone_and_conflicting_jobs_refused(self):
        path = self.secure / "bridge-policy.toml"
        path.chmod(0o600)
        path.write_text(POLICY + '\n[jobs]\nrepository = "fab242/MCP"\ndirectory = "ops/jobs"\n')
        self.assertIsNone(append_jobs(path))
        path.write_text(POLICY + '\n[jobs]\nrepository = "fab242/Other"\ndirectory = "ops/jobs"\n')
        with self.assertRaises(BootstrapError):
            append_jobs(path)

    def assert_rolled_back(self, result):
        self.assertEqual("ROLLED_BACK", result["result"], result)
        self.assertEqual(self.before, {name: c["Id"] for name, c in self.docker.containers.items()})
        self.assertEqual(POLICY, (self.secure / "bridge-policy.toml").read_text())
        self.assertNotIn("mcp-operator", self.docker.containers)

    def test_old_forwarder_route_rolls_everything_back(self):
        self.assert_rolled_back(self.boot(Probe(job=404)).run())

    def test_failing_operator_or_mirror_rolls_back(self):
        self.assert_rolled_back(self.boot(Probe(mirror=0), mirror_timeout=10).run())
        self.docker = FakeDocker(str(self.secure))
        self.before = {name: c["Id"] for name, c in self.docker.containers.items()}
        self.docker.fail_start = {"mcp-update-planner"}
        self.assert_rolled_back(self.boot().run())

    def test_preflight_changes_nothing_when_conditions_fail(self):
        self.docker.images = set()
        with self.assertRaisesRegex(BootstrapError, "pull it first"):
            self.boot().run()
        self.docker.images = {NEW}
        self.docker.add("mcp-operator", NEW, "bridge")
        with self.assertRaisesRegex(BootstrapError, "already exists"):
            self.boot().run()
        del self.docker.containers["mcp-operator"]
        self.docker.containers["mcp-update-planner"]["State"]["Running"] = False
        with self.assertRaisesRegex(BootstrapError, "not running"):
            self.boot().run()
        self.assertEqual(POLICY, (self.secure / "bridge-policy.toml").read_text())
        self.assertEqual([], self.docker.log)

    def test_files_outside_the_secret_folder_and_bad_image_are_refused(self):
        self.docker.containers["mcp-release-bridge"]["Mounts"][0]["Source"] = str(self.data)
        with self.assertRaisesRegex(BootstrapError, "outside the secret folder"):
            self.boot().run()
        for image in ("ghcr.io/fab242/mcp-update-planner@sha256:" + "2" * 64, "nextcloud:latest"):
            with self.assertRaises(BootstrapError):
                Bootstrap(self.docker, image=image, secure_dir=str(self.secure), data_dir=str(self.data))

    def test_helpers(self):
        info = {"Mounts": [{"Type": "bind", "Source": "/host/a", "Destination": "/run"},
                           {"Type": "bind", "Source": "/host/b", "Destination": "/run/cfg"}]}
        self.assertEqual("/host/b/x.toml", host_path(info, "/run/cfg/x.toml"))
        with self.assertRaises(BootstrapError):
            host_path(info, "/etc/x")
        config = {"WorkingDir": "/app", "Cmd": ["old"], "HostConfig": {"Binds": ["/src:/app:ro", "/k:/key:ro"]}}
        forwarder_onto_bridge_image(config, {"Config": {"WorkingDir": "/app"}})
        self.assertEqual(["/k:/key:ro"], config["HostConfig"]["Binds"])
        cfg = operator_config(NEW, app_id=1, installation_id=2, secure_dir="/s", data_dir="/d", key_name="k.pem",
                              clients_name="c.json", lan="192.0.2.1", docker_config=None)
        self.assertEqual([{"HostIp": "192.0.2.1", "HostPort": "8767"}], cfg["HostConfig"]["PortBindings"]["8767/tcp"])
        self.assertNotIn("OPERATOR_DOCKER_CONFIG=/docker-config.json", cfg["Env"])
        for name in ("Nextcloud", "claude-code"):
            with self.assertRaises(DockerError):
                check_name(name, BOOTSTRAP_ALLOWED)


if __name__ == "__main__":
    unittest.main()
