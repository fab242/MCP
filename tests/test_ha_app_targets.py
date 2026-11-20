"""App executor targets (U8e): sdui-ha unchanged, Spotify Flex with its own contract,
policy, live folder, journals and Supervisor slug. No network."""
import io
import json
from pathlib import Path
import socket
import tempfile
import unittest
import zipfile
from unittest.mock import patch

from tools.ha_app_executor import coordinator, core, source_swap, supervisor, targets
from tools.ha_app_executor.coordinator import Coordinator
from tools.ha_app_executor.core import ExecutorError, Pin, Policy, digest, normalized_config_digest, verify_archive
from tools.ha_app_executor.source_swap import slug_folders, live_relative, tree_digest
from tools.ha_app_executor.supervisor import SupervisorClient

FIXTURE = Path(__file__).resolve().parent / "fixtures" / "spotify_flex_1_17_6"
DEEP = "rootfs/etc/s6-overlay/s6-rc.d/user/contents.d/svc-avahi"
SPOTIFY = targets.TARGETS["ha-spotify-flex-app"]


def spotify_files(version="1.17.6"):
    config = json.loads((FIXTURE / "config.yaml").read_text())
    config["version"] = version
    return {
        "config.yaml": json.dumps(config, indent=2).encode(),
        "build.yaml": (FIXTURE / "build.yaml").read_bytes(),
        "Dockerfile": (FIXTURE / "Dockerfile").read_bytes(),
        "DOCS.md": b"docs\n",
        "icon.png": b"\x89PNG\r\n\x1a\n" + bytes(range(256)),
        "eq/flexeq.c": b"int main(void){return 0;}\n",
        "rootfs/etc/s6-overlay/s6-rc.d/init-flex/up-script": b"#!/bin/sh\n",
        "rootfs/etc/s6-overlay/s6-rc.d/init-flex/type": b"oneshot\n",
        DEEP: b"",
        "rootfs/opt/flex/flex/server.py": b"VALUE = 1\n",
        "rootfs/opt/flex/integration/spotify_flex_app/translations/de.json": b"{}\n",
        "translations/de.yaml": b"configuration: {}\n",
    }


def spotify_package(files=None, version="1.17.6", extra=()):
    files = spotify_files(version) if files is None else files
    stream = io.BytesIO()
    with zipfile.ZipFile(stream, "w") as archive:
        for name, value in list(files.items()) + list(extra):
            archive.writestr(name, value)
    data = stream.getvalue()
    pin = Pin(version, "c" * 40, digest(data))
    candidate = {"candidate_schema": 1, "project_id": "ha-spotify-flex-app",
                 "source_repository": "fab242/ha-spotify-flex-app", "target": "ha_app",
                 "version": version, "source_commit": pin.source_commit, "deployment_authorized": False,
                 "artifact": {"type": "release_asset", "digest": pin.digest},
                 "compatibility": {"min_ha_version": "2026.11.0"}}
    return candidate, data, pin


class TargetSwitchTests(unittest.TestCase):
    def test_defaults_are_sdui_and_use_restores_them(self):
        before = (core.PROJECT, core.SLUG, core.CONTRACT, source_swap.ADDONS_LOCAL, source_swap.LIVE_NAME,
                  source_swap.SCAN_ROOT, supervisor.TARGET_STATE_DIRECTORY, supervisor.BACKUP_PREFIX,
                  coordinator.OPS_DIRECTORY, coordinator.POLICY, coordinator.MAX_POLLS)
        self.assertEqual(before[:2], ("sdui-ha", "local_sdui_ha"))
        sdui = targets.TARGETS["sdui-ha"]
        self.assertEqual((sdui.ops_directory, sdui.target_state_directory, sdui.addons_local, sdui.policy),
                         ("/data/ops", "/data/sdui-ha-target", "/addons/local", coordinator.POLICY))
        with targets.use("ha-spotify-flex-app"):
            self.assertEqual((core.PROJECT, core.REPOSITORY, core.SLUG, source_swap.LIVE_NAME,
                              source_swap.ADDONS_LOCAL, source_swap.SCAN_ROOT, coordinator.MAX_POLLS),
                             ("ha-spotify-flex-app", "fab242/ha-spotify-flex-app", "local_spotify_flex",
                              "spotify_flex", "/addons", "/addons", 1440))
            self.assertNotEqual(coordinator.OPS_DIRECTORY, "/data/ops")
            self.assertNotEqual(supervisor.TARGET_STATE_DIRECTORY, "/data/sdui-ha-target")
        with self.assertRaises(RuntimeError), targets.use("ha-spotify-flex-app"):
            raise RuntimeError()
        after = (core.PROJECT, core.SLUG, core.CONTRACT, source_swap.ADDONS_LOCAL, source_swap.LIVE_NAME,
                 source_swap.SCAN_ROOT, supervisor.TARGET_STATE_DIRECTORY, supervisor.BACKUP_PREFIX,
                 coordinator.OPS_DIRECTORY, coordinator.POLICY, coordinator.MAX_POLLS)
        self.assertEqual(before, after)
        for bad in ("Delivery", "", None):
            with self.assertRaisesRegex(ExecutorError, "target_unknown"), targets.use(bad):
                pass

    def test_policy_pins_exactly_the_reviewed_1_17_6_files(self):
        config = json.loads((FIXTURE / "config.yaml").read_text())
        self.assertEqual(SPOTIFY.policy, Policy(
            "aarch64", normalized_config_digest(config), digest((FIXTURE / "build.yaml").read_bytes()),
            digest((FIXTURE / "Dockerfile").read_bytes())))
        self.assertEqual(config["version"], "1.17.6")


class ManualTargetTests(unittest.TestCase):
    def test_manual_check_uses_the_selected_target(self):
        from tools.ha_app_executor import app
        seen = []

        class Bridge:
            def __init__(self, url, token):
                pass

            def candidate(self, project):
                seen.append(("candidate", project, core.SLUG))
                return {}

            def artifact(self, project, version):
                seen.append(("artifact", project, version))
                return b""

        class Coord:
            def __init__(self, client):
                seen.append(("coordinator", coordinator.OPS_DIRECTORY))

            def check(self, candidate, archive, pin):
                return {"result": "DIFFERENT"}
        options = {"action": "check", "target": "ha-spotify-flex-app", "version": "1.17.6",
                   "source_commit": "a" * 40, "digest": "sha256:" + "c" * 64, "operation_id": "",
                   "bridge_url": "http://192.0.2.1:8766", "bridge_token": "b" * 40}
        result = app.run(options, supervisor_token="s" * 40, bridge_factory=Bridge, coordinator_factory=Coord)
        self.assertEqual(result["result"], "DIFFERENT")
        self.assertEqual(seen, [("coordinator", "/data/ops-ha-spotify-flex-app"),
                                ("candidate", "ha-spotify-flex-app", "local_spotify_flex"),
                                ("artifact", "ha-spotify-flex-app", "1.17.6")])
        self.assertEqual(core.PROJECT, "sdui-ha")


class SpotifyContractTests(unittest.TestCase):
    def verify(self, candidate_data_pin):
        _candidate, data, pin = candidate_data_pin
        with targets.use("ha-spotify-flex-app"):
            return verify_archive(data, pin, SPOTIFY.policy)

    def test_whole_app_folder_is_accepted(self):
        files = self.verify(spotify_package())
        self.assertEqual(files[DEEP], b"")
        self.assertIn("icon.png", files)
        # the same archive is no sdui-ha package
        _c, data, pin = spotify_package()
        with self.assertRaises(ExecutorError):
            verify_archive(data, pin, SPOTIFY.policy)

    def test_new_version_with_same_root_files_passes(self):
        self.verify(spotify_package(version="1.17.7"))

    def test_unsafe_or_foreign_entries_are_refused(self):
        for name in ("a/b/c/d/e/f/g/h/i.txt", "rootfs/__pycache__/x.pyc", "config.yaml.bak", "../x",
                     "rootfs/a b", "/abs"):
            with self.subTest(name), self.assertRaises(ExecutorError):
                self.verify(spotify_package(extra=[(name, b"x")]))

    def test_missing_required_file_is_refused(self):
        for name in core.SpotifyFlexContract.required:
            files = spotify_files()
            del files[name]
            with self.subTest(name), self.assertRaises(ExecutorError):
                self.verify(spotify_package(files))

    def test_config_build_and_dockerfile_are_pinned(self):
        base = json.loads(spotify_files()["config.yaml"])
        for label, change in {
            "slug": {"slug": "sdui_ha"}, "ports": {"ports": {"8099/tcp": 1}},
            "host_network": {"host_network": False}, "ingress_port": {"ingress_port": 1},
            "option change (policy)": {"options": dict(base["options"], zeroconf=True)},
            "map change (policy)": {"map": [{"type": "share", "read_only": False}]},
            "arch": {"arch": ["amd64"]},
        }.items():
            files = spotify_files()
            files["config.yaml"] = json.dumps(dict(base, **change)).encode()
            with self.subTest(label), self.assertRaises(ExecutorError):
                self.verify(spotify_package(files))
        for name, value in (("build.yaml", b'{"build_from": {"aarch64": "ghcr.io/x/y:1", "amd64": "ghcr.io/x/y:1"}}'),
                            ("Dockerfile", spotify_files()["Dockerfile"] + b"\n# drift\n")):
            files = spotify_files()
            files[name] = value
            with self.subTest(name), self.assertRaises(ExecutorError):
                self.verify(spotify_package(files))


class SpotifyCoordinatorTests(unittest.TestCase):
    """Live folder directly in /addons (no 'local' subfolder), own journals and slug."""

    def setUp(self):
        from tests import test_ha_app_coordinator as harness
        network = patch.object(socket.socket, "connect", side_effect=AssertionError("network forbidden"))
        network.start()
        self.addCleanup(network.stop)
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.addons = self.root / "addons"
        self.live = self.addons / "spotify_flex"
        self.live.mkdir(parents=True)
        (self.live / "config.yaml").write_text('name: Spotify Flex\nversion: "1.17.4"\nslug: spotify_flex\n')
        (self.live / "rootfs").mkdir()
        (self.live / "rootfs" / "old.py").write_text("# old\n")
        (self.addons / "local" / "sdui_ha").mkdir(parents=True)
        (self.addons / "local" / "sdui_ha" / "config.yaml").write_text('{"slug": "sdui_ha"}')
        (self.root / "data").mkdir(mode=0o700)
        self.server = harness.FakeSupervisor(self.live)
        self.server.version = self.server.offered = "1.17.4"
        self.candidate, self.archive, self.pin = spotify_package()
        context = targets.use("ha-spotify-flex-app")
        context.__enter__()
        self.addCleanup(context.__exit__, None, None, None)
        for name, value in (("tools.ha_app_executor.supervisor.http.client.HTTPConnection", self.server.connect),
                            ("tools.ha_app_executor.supervisor.TARGET_STATE_DIRECTORY", str(self.root / "data" / "spotify-target")),
                            ("tools.ha_app_executor.coordinator.OPS_DIRECTORY", str(self.root / "data" / "ops-spotify")),
                            ("tools.ha_app_executor.source_swap.ADDONS_LOCAL", str(self.addons)),
                            ("tools.ha_app_executor.source_swap.SCAN_ROOT", str(self.addons)),
                            ("tests.test_ha_app_coordinator.SLUG", "local_spotify_flex")):
            patcher = patch(name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.old_tree = tree_digest(self.live)

    def coordinator(self):
        return Coordinator(SupervisorClient("t" * 32), wait=lambda seconds: None)

    def test_layout_and_slug_search(self):
        self.assertEqual(slug_folders(), ["spotify_flex"])
        self.assertEqual(live_relative(), "spotify_flex")
        twin = self.addons / "local" / ".spotify_flex-copy"
        twin.mkdir()
        (twin / "config.json").write_text('{"slug": "spotify_flex"}')
        self.assertEqual(slug_folders(), ["local/.spotify_flex-copy", "spotify_flex"])
        with self.assertRaisesRegex(ExecutorError, "slug_ambiguous"):
            self.coordinator().install(self.candidate, self.archive, self.pin, approved=True)
        self.assertEqual(self.server.posts, [])

    def test_install_and_rollback_round_trip(self):
        self.assertEqual(self.coordinator().check(self.candidate, self.archive, self.pin)["result"], "DIFFERENT")
        result = self.coordinator().install(self.candidate, self.archive, self.pin, approved=True)
        self.assertEqual(result["result"], "INSTALLED")
        self.assertEqual(self.server.version, "1.17.6")
        self.assertEqual(self.server.posts, ["backup", "reload", "update"])
        self.assertEqual(sorted(p.name for p in self.addons.iterdir()), ["local", "spotify_flex"])
        self.assertEqual((self.live / DEEP).read_bytes(), b"")
        self.assertEqual(self.coordinator().check(self.candidate, self.archive, self.pin)["result"], "IDENTICAL")
        self.assertTrue((self.root / "data" / "ops-spotify" / result["operation_id"] / "prev-src.tar").is_file())
        self.assertFalse((self.root / "data" / "ops").exists())  # sdui-ha journals untouched
        back = self.coordinator().rollback(result["operation_id"], approved=True)
        self.assertEqual(back["result"], "ROLLED_BACK")
        self.assertEqual((self.server.version, tree_digest(self.live)), ("1.17.4", self.old_tree))
        self.assertEqual(sorted(p.name for p in self.addons.iterdir()), ["local", "spotify_flex"])

    def test_backup_is_named_after_the_target(self):
        names = []
        original = SupervisorClient._request

        def spy(client, method, path, body=None):
            if path == "/backups/new/partial":
                names.append((body["name"].split("-")[:-1], body["addons"]))
            return original(client, method, path, body)
        with patch.object(SupervisorClient, "_request", spy):
            self.coordinator().install(self.candidate, self.archive, self.pin, approved=True)
        self.assertEqual(names, [(["ha", "spotify", "flex", "app"], ["local_spotify_flex"])])


if __name__ == "__main__":
    unittest.main()
