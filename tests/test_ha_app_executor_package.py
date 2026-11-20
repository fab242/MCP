"""Static checks of the mcp_app_executor app package and its one-shot entry point."""
import io
import json
from pathlib import Path
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from unittest.mock import patch

from tools.ha_app_executor import app
from tools.ha_executor.core import ExecutorError

ROOT = Path(__file__).resolve().parents[1]
PACKAGE = ROOT / "deploy" / "ha-app-executor"
TOKEN = "s" * 40
BRIDGE_TOKEN = "b" * 40


def options(**changes):
    value = {"action": "check", "target": "sdui-ha", "version": "1.0.14", "source_commit": "a" * 40,
             "digest": "sha256:" + "c" * 64, "operation_id": "", "bridge_url": "http://192.0.2.1:8766",
             "bridge_token": BRIDGE_TOKEN}
    value.update(changes)
    return value


class FakeCoordinator:
    calls = []

    def __init__(self, client):
        self.client = client

    def check(self, candidate, archive, pin):
        FakeCoordinator.calls.append(("check", candidate, archive, pin.version))
        return {"result": "DIFFERENT", "installed_version": "1.0.13", "token": TOKEN}

    def install(self, candidate, archive, pin, approved=False):
        FakeCoordinator.calls.append(("install", approved))
        return {"result": "INSTALLED", "operation_id": "d" * 32}

    def rollback(self, operation_id, approved=False):
        FakeCoordinator.calls.append(("rollback", operation_id, approved))
        return {"result": "ROLLED_BACK", "operation_id": operation_id}

    def abandon(self, operation_id, approved=False):
        FakeCoordinator.calls.append(("abandon", operation_id, approved))
        return {"result": "ABANDONED", "operation_id": operation_id}

    def resolve(self, operation_id, approved=False):
        FakeCoordinator.calls.append(("resolve", operation_id, approved))
        return {"result": "INSTALLED", "operation_id": operation_id}

    def status(self):
        return {"result": "IDLE"}


class FakeBridge:
    def __init__(self, url, token):
        assert (url, token) == ("http://192.0.2.1:8766", BRIDGE_TOKEN)

    def candidate(self, project):
        assert project == "sdui-ha"
        return {"candidate": True}

    def artifact(self, project, version):
        assert (project, version) == ("sdui-ha", "1.0.14")
        return b"zip"


class PackageTests(unittest.TestCase):
    def setUp(self):
        network = patch.object(socket.socket, "connect", side_effect=AssertionError("network forbidden"))
        network.start()
        self.addCleanup(network.stop)
        FakeCoordinator.calls = []

    def config(self):
        # The file is a JSON-compatible YAML subset only in parts; read the keys we pin by line.
        return (PACKAGE / "config.yaml").read_text()

    def test_config_least_privilege(self):
        text = self.config()
        for line in ('slug: "mcp_app_executor"', "startup: once", "boot: manual", "init: false",
                     "host_network: false", "hassio_api: true", "hassio_role: manager",
                     "homeassistant_api: false", "auth_api: false", "ingress: false",
                     'bridge_token: "password"',
                     'action: "list(auto|check|install|rollback|abandon|resolve|status)"', 'action: "auto"'):
            self.assertIn(line, text)
        self.assertEqual(re.findall(r"- type: (\S+)", text), ["addons"])
        keys = set(re.findall(r"(?m)^\s*([a-z_]+):", text))
        for forbidden in ("privileged", "full_access", "docker_api", "host_pid", "host_ipc", "devices",
                          "ports", "apparmor", "uart", "usb", "gpio", "kernel_modules", "audio", "video",
                          "watchdog", "ingress_port", "panel_icon"):
            self.assertNotIn(forbidden, keys)

    def test_mount_path_matches_coordinator(self):
        # The SSH app (same "addons" mapping at /addons) shows the live folder as
        # /addons/local/sdui_ha; the coordinator scans the whole mapped tree.
        from tools.ha_app_executor import source_swap
        text = self.config()
        self.assertRegex(text, r"- type: addons\n    read_only: false\n    path: /addons\n")
        self.assertEqual(str(Path(source_swap.ADDONS_LOCAL).parent), "/addons")

    def test_dockerfile_pinned_and_minimal(self):
        text = (PACKAGE / "Dockerfile").read_text()
        self.assertRegex(text, r"FROM python:[0-9.]+-slim-bookworm@sha256:[0-9a-f]{64}\n")
        self.assertEqual(re.findall(r"^COPY (\S+) ", text, re.M), ["tools/ha_executor", "tools/ha_app_executor"])
        self.assertNotRegex(text, r"(?m)^RUN ")
        self.assertIn('CMD ["python", "-m", "tools.ha_app_executor.app"]', text)

    def test_import_closure_is_the_two_copied_packages(self):
        with tempfile.TemporaryDirectory() as directory:
            for name in ("ha_executor", "ha_app_executor"):
                shutil.copytree(ROOT / "tools" / name, Path(directory) / "tools" / name,
                                ignore=shutil.ignore_patterns("__pycache__"))
            completed = subprocess.run([sys.executable, "-S", "-c", "import tools.ha_app_executor.app"],
                                       cwd=directory, capture_output=True, text=True, timeout=60)
            self.assertEqual(completed.returncode, 0, completed.stderr)

    def test_check_and_install_use_bridge_and_pin(self):
        result = app.run(options(), supervisor_token=TOKEN, bridge_factory=FakeBridge,
                         coordinator_factory=FakeCoordinator)
        self.assertEqual(result["result"], "DIFFERENT")
        self.assertEqual(FakeCoordinator.calls[0][:3], ("check", {"candidate": True}, b"zip"))
        app.run(options(action="install"), supervisor_token=TOKEN, bridge_factory=FakeBridge,
                coordinator_factory=FakeCoordinator)
        self.assertEqual(FakeCoordinator.calls[-1], ("install", True))

    def test_rollback_and_abandon_need_operation_id_and_no_bridge(self):
        def no_bridge(*args):
            raise AssertionError("bridge not needed")
        for action in ("rollback", "abandon", "resolve"):
            with self.assertRaisesRegex(ExecutorError, "operation_unknown"):
                app.run(options(action=action), supervisor_token=TOKEN, bridge_factory=no_bridge,
                        coordinator_factory=FakeCoordinator)
            result = app.run(options(action=action, operation_id="e" * 32), supervisor_token=TOKEN,
                             bridge_factory=no_bridge, coordinator_factory=FakeCoordinator)
            self.assertEqual(result["operation_id"], "e" * 32)
            self.assertEqual(FakeCoordinator.calls[-1], (action, "e" * 32, True))

    def test_invalid_pin_rejected_before_bridge(self):
        def no_bridge(*args):
            raise AssertionError("bridge not needed")
        with self.assertRaises(ExecutorError):
            app.run(options(version="latest"), supervisor_token=TOKEN, bridge_factory=no_bridge,
                    coordinator_factory=FakeCoordinator)

    def test_options_strict(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "options.json"
            for bad in (dict(options(), extra="x"), dict(options(), action="delete"),
                        dict(options(), version=1)):
                path.write_text(json.dumps(bad))
                with self.assertRaisesRegex(ExecutorError, "options_invalid"):
                    app.load_options(path)

    def test_main_never_prints_tokens(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "options.json"
            path.write_text(json.dumps(options(bridge_token=BRIDGE_TOKEN)))
            buffer = io.StringIO()
            env = {"EXECUTOR_OPTIONS_FILE": str(path), "SUPERVISOR_TOKEN": TOKEN}
            with patch.dict("os.environ", env), redirect_stdout(buffer), \
                    patch.object(app, "Coordinator", FakeCoordinator), patch.object(app, "BridgeClient", FakeBridge):
                code = app.main()
            line = buffer.getvalue()
            self.assertEqual(code, 0)
            self.assertEqual(json.loads(line)["result"], "DIFFERENT")
            self.assertNotIn(TOKEN, line)
            self.assertNotIn(BRIDGE_TOKEN, line)
            buffer = io.StringIO()
            with patch.dict("os.environ", env), redirect_stdout(buffer), \
                    patch.object(app, "run", side_effect=RuntimeError(TOKEN)):
                self.assertEqual(app.main(), 1)
            self.assertEqual(json.loads(buffer.getvalue())["reason"], "internal_error")
            self.assertNotIn(TOKEN, buffer.getvalue())


if __name__ == "__main__":
    unittest.main()
