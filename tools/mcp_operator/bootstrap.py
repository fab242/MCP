"""One-time switch-over on Unraid (U8b): ``python -m tools.mcp_operator bootstrap``.

Run once by the owner as a throw-away container from the NEW bridge image, with the
Docker socket, the bridge secret folder and the operator data folder mounted at
their host paths. It replaces the long manual block:

1. Preflight (nothing changed yet): bridge, forwarder and planner exist and run,
   ``mcp-operator`` does not exist, the new image is present locally, file paths
   of the bridge are derived from its own mounts and lie in the secret folder.
2. Policy: append ``[jobs]`` (repository fab242/MCP, directory ops/jobs) if missing;
   backup next to it, owner and mode kept.
3. Bridge: recreated with the new image, configuration otherwise 1:1.
   Forwarder: recreated from the bridge image (no source bind, the image's own
   working folder, ``python -m tools.bridge_forwarder``), same hardening and env,
   in the new bridge's network namespace. Planner: recreated against the new bridge.
4. Check: the forwarder answers the new ``job`` route with 401 without a token.
5. ``mcp-operator``: created and started from the same image (root for the Docker
   socket and the client file, minimal capabilities, read-only root file system);
   check that the mirror answers.
6. Any failure: everything back to the state before (old containers under their
   names, old policy). On success the old containers stay stopped as ``*-prev``.

Prints one JSON line without secrets.
"""
from __future__ import annotations

import json
import os
import re
import time
import tomllib
import urllib.error
import urllib.request
from pathlib import Path

from .docker import ALLOWED, DockerError
from .state import BRIDGE, Applier, StateError

OPERATOR = "mcp-operator"
FORWARDER = "mcp-bridge-forwarder"
PLANNER = "mcp-update-planner"
BOOTSTRAP_ALLOWED = ALLOWED | {OPERATOR}
_IMAGE = re.compile(r"ghcr\.io/fab242/mcp-release-bridge@sha256:[0-9a-f]{64}\Z")
JOBS_SECTION = '\n# U8a: owner-approved executor jobs from Git (merge = approval)\n[jobs]\nrepository = "fab242/MCP"\ndirectory = "ops/jobs"\n'
MIRROR_PORT = 8767
FORWARDER_PORT = "8766/tcp"


class BootstrapError(RuntimeError):
    pass


def host_path(info: dict, container_path: str) -> str:
    """Translate a path inside a container into its host path via the container's mounts."""
    best = None
    for mount in info.get("Mounts") or []:
        destination = mount.get("Destination", "")
        if mount.get("Type") == "bind" and (container_path == destination
                                            or container_path.startswith(destination.rstrip("/") + "/")):
            if best is None or len(destination) > len(best["Destination"]):
                best = mount
    if best is None:
        raise BootstrapError("no bind mount for " + container_path)
    rest = container_path[len(best["Destination"]):].lstrip("/")
    return os.path.join(best["Source"], rest) if rest else best["Source"]


def env_of(info: dict) -> dict:
    result = {}
    for item in info["Config"].get("Env") or []:
        key, _sep, value = item.partition("=")
        result[key] = value
    return result


def lan_address(bridge: dict) -> str:
    bindings = (bridge["HostConfig"].get("PortBindings") or {}).get(FORWARDER_PORT) or []
    for binding in bindings:
        ip = binding.get("HostIp", "")
        if re.fullmatch(r"(?:[0-9]{1,3}\.){3}[0-9]{1,3}", ip) and ip != "0.0.0.0":
            return ip
    raise BootstrapError("bridge publishes the forwarder port on no fixed LAN address")


def append_jobs(policy: Path) -> bytes | None:
    """Return the previous bytes if the file was changed, None if [jobs] already existed."""
    before = policy.read_bytes()
    data = tomllib.loads(before.decode("utf-8"))
    if "jobs" in data:
        if data["jobs"] != {"repository": "fab242/MCP", "directory": "ops/jobs"}:
            raise BootstrapError("policy has a different [jobs] section")
        return None
    after = before.rstrip(b"\n") + b"\n" + JOBS_SECTION.encode()
    tomllib.loads(after.decode("utf-8"))
    info = policy.stat()
    stamp = time.strftime("%Y%m%d%H%M%S", time.gmtime())
    for target, content in ((policy.with_name(policy.name + ".bak-u8b-" + stamp), before),
                            (policy.with_name("." + policy.name + ".new"), after)):
        fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, "wb") as handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        try:
            os.chown(target, info.st_uid, info.st_gid)
        except PermissionError:
            pass
        os.chmod(target, info.st_mode & 0o777)
    os.replace(policy.with_name("." + policy.name + ".new"), policy)
    return before


def restore_policy(policy: Path, before: bytes) -> None:
    info = policy.stat()
    temporary = policy.with_name("." + policy.name + ".restore")
    fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "wb") as handle:
        handle.write(before)
    try:
        os.chown(temporary, info.st_uid, info.st_gid)
    except PermissionError:
        pass
    os.chmod(temporary, info.st_mode & 0o777)
    os.replace(temporary, policy)


def forwarder_onto_bridge_image(config: dict, old: dict) -> None:
    """Drop the source bind and working folder of the old forwarder; run the module from the image."""
    workdir = old["Config"].get("WorkingDir") or ""
    config.pop("WorkingDir", None)
    config["Entrypoint"] = None
    config["Cmd"] = ["python", "-m", "tools.bridge_forwarder"]
    host = config["HostConfig"]
    if workdir:
        host["Binds"] = [b for b in host.get("Binds") or [] if b.split(":")[1:2] != [workdir]] or None
        host["Mounts"] = [m for m in host.get("Mounts") or [] if m.get("Target") != workdir] or None


def operator_config(image: str, *, app_id: int, installation_id: int, secure_dir: str, data_dir: str,
                    key_name: str, clients_name: str, lan: str, docker_config: str | None) -> dict:
    binds = ["/var/run/docker.sock:/var/run/docker.sock", secure_dir + ":/secure:rw", data_dir + ":/data:rw"]
    env = ["OPERATOR_APP_ID=%d" % app_id, "OPERATOR_INSTALLATION_ID=%d" % installation_id,
           "OPERATOR_APP_KEY_FILE=/secure/" + key_name, "OPERATOR_CLIENTS_FILE=/secure/" + clients_name,
           "OPERATOR_DATA_DIR=/data", "OPERATOR_LISTEN_PORT=%d" % MIRROR_PORT,
           "OPERATOR_MIRROR_URL=http://%s:%d/ha-apps.git" % (lan, MIRROR_PORT),
           "OPERATOR_BRIDGE_URL=http://%s:8766" % lan, "PYTHONDONTWRITEBYTECODE=1"]
    if docker_config:
        binds.append(docker_config + ":/docker-config.json:ro")
        env.append("OPERATOR_DOCKER_CONFIG=/docker-config.json")
    return {
        "Image": image, "User": "0:0", "Cmd": ["python", "-m", "tools.mcp_operator"], "Env": env,
        "ExposedPorts": {"%d/tcp" % MIRROR_PORT: {}},
        "Labels": {"net.fab242.mcp": "operator"},
        "HostConfig": {
            "Binds": binds, "ReadonlyRootfs": True, "Tmpfs": {"/tmp": "rw,noexec,nosuid,size=64m"},
            "CapDrop": ["ALL"], "CapAdd": ["CHOWN", "DAC_OVERRIDE", "FOWNER"],
            "SecurityOpt": ["no-new-privileges"], "PidsLimit": 64, "Memory": 256 * 1024 * 1024,
            "RestartPolicy": {"Name": "no"}, "Init": True,
            "PortBindings": {"%d/tcp" % MIRROR_PORT: [{"HostIp": lan, "HostPort": str(MIRROR_PORT)}]},
        },
    }


def http_status(url: str, timeout=5) -> int:
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(urllib.request.Request(url, method="GET"), timeout=timeout) as response:
            return response.status
    except urllib.error.HTTPError as exc:
        return exc.code
    except (urllib.error.URLError, OSError, ValueError):
        return 0


class Bootstrap:
    def __init__(self, docker, *, image, secure_dir, data_dir, docker_config=None,
                 wait=time.sleep, probe=http_status, settle_seconds=5, mirror_timeout=120):
        if not _IMAGE.fullmatch(image or ""):
            raise BootstrapError("image must be ghcr.io/fab242/mcp-release-bridge@sha256:<digest>")
        self.docker, self.image = docker, image
        self.secure_dir, self.data_dir = os.path.realpath(secure_dir), os.path.realpath(data_dir)
        self.docker_config = docker_config if docker_config and os.path.isfile(docker_config) else None
        self.wait, self.probe, self.mirror_timeout = wait, probe, mirror_timeout
        self.applier = Applier(docker, None, wait=wait, settle_seconds=settle_seconds)

    def _secure(self, path: str) -> Path:
        real = os.path.realpath(path)
        if os.path.dirname(real) != self.secure_dir or not os.path.isfile(real):
            raise BootstrapError("bridge file outside the secret folder: " + os.path.basename(path))
        return Path(real)

    def preflight(self) -> dict:
        found = {}
        for name in (BRIDGE, FORWARDER, PLANNER):
            info = self.docker.inspect(name)
            if info is None or not info["State"]["Running"]:
                raise BootstrapError("not running: " + name)
            found[name] = info
        if self.docker.inspect(OPERATOR) is not None:
            raise BootstrapError("mcp-operator already exists")
        if not self.docker.image_exists(self.image):
            raise BootstrapError("image not present locally; pull it first")
        bridge = found[BRIDGE]
        env = env_of(bridge)
        try:
            files = {key: self._secure(host_path(bridge, env[key]))
                     for key in ("BRIDGE_POLICY_FILE", "BRIDGE_GITHUB_APP_PRIVATE_KEY_FILE", "BRIDGE_CLIENTS_FILE")}
        except KeyError:
            raise BootstrapError("bridge environment incomplete") from None
        policy = tomllib.loads(files["BRIDGE_POLICY_FILE"].read_text(encoding="utf-8"))
        core = policy.get("bridge", {})
        if type(core.get("app_id")) is not int or type(core.get("installation_id")) is not int:
            raise BootstrapError("policy without app_id/installation_id")
        for name in (FORWARDER, PLANNER):
            if found[name]["HostConfig"].get("NetworkMode") != "container:" + bridge["Id"]:
                raise BootstrapError(name + " is not in the bridge network namespace")
        if not os.path.isdir(self.data_dir):
            raise BootstrapError("operator data folder missing")
        return {"files": files, "app_id": core["app_id"], "installation_id": core["installation_id"],
                "lan": lan_address(bridge)}

    def run(self) -> dict:
        plan = self.preflight()
        policy = plan["files"]["BRIDGE_POLICY_FILE"]
        undo, policy_before = [], None
        try:
            policy_before = append_jobs(policy)
            if policy_before is not None:
                undo.append(("policy",))
            _old, bridge_id = self.applier._replace(BRIDGE, self.image, undo)
            self.applier._replace(FORWARDER, self.image, undo, "container:" + bridge_id,
                                  adjust=forwarder_onto_bridge_image)
            planner = self.docker.inspect(PLANNER)
            self.applier._replace(PLANNER, planner["Config"]["Image"], undo, "container:" + bridge_id)
            lan = plan["lan"]
            if self.probe("http://%s:8766/v1/projects/Delivery/job" % lan) != 401:
                raise BootstrapError("forwarder does not answer the job route")
            config = operator_config(
                self.image, app_id=plan["app_id"], installation_id=plan["installation_id"],
                secure_dir=self.secure_dir, data_dir=self.data_dir,
                key_name=plan["files"]["BRIDGE_GITHUB_APP_PRIVATE_KEY_FILE"].name,
                clients_name=plan["files"]["BRIDGE_CLIENTS_FILE"].name, lan=lan,
                docker_config=self.docker_config)
            operator_id = self.docker.create(OPERATOR, config)
            undo.append(("remove", operator_id))
            self.docker.start(operator_id)
            deadline = 0
            while self.probe("http://%s:%d/ha-apps.git/info/refs" % (lan, MIRROR_PORT)) != 200:
                if deadline >= self.mirror_timeout:
                    raise BootstrapError("mirror did not come up")
                self.wait(5)
                deadline += 5
        except (BootstrapError, StateError, DockerError, OSError, ValueError, KeyError, TypeError) as exc:
            self.applier._undo([step for step in undo if step[0] != "policy"])
            if policy_before is not None:
                try:
                    restore_policy(policy, policy_before)
                except OSError:
                    pass
            return {"result": "ROLLED_BACK", "reason": str(exc)[:200],
                    "undone": [step[0] for step in undo]}
        return {"result": "BOOTSTRAPPED", "image": self.image, "policy_changed": policy_before is not None,
                "mirror_url": "http://%s:%d/ha-apps.git" % (plan["lan"], MIRROR_PORT),
                "previous_containers": [BRIDGE + "-prev", FORWARDER + "-prev", PLANNER + "-prev"]}


def main(argv) -> int:
    import argparse
    from .docker import DockerClient

    parser = argparse.ArgumentParser(prog="python -m tools.mcp_operator bootstrap")
    parser.add_argument("--image", required=True)
    parser.add_argument("--secure-dir", default="/mnt/disk1/secure/mcp-release-bridge")
    parser.add_argument("--data-dir", default="/mnt/user/appdata/mcp-operator")
    parser.add_argument("--docker-config", default="/root/.docker/config.json")
    args = parser.parse_args(argv)
    try:
        result = Bootstrap(DockerClient(allowed=BOOTSTRAP_ALLOWED), image=args.image,
                           secure_dir=args.secure_dir, data_dir=args.data_dir,
                           docker_config=args.docker_config).run()
    except (BootstrapError, DockerError, OSError, ValueError) as exc:
        result = {"result": "NOT_STARTED", "reason": str(exc)[:200]}
    print(json.dumps(result, sort_keys=True), flush=True)
    return 0 if result["result"] == "BOOTSTRAPPED" else 1
