"""Fixed app targets of the executor. Changing a target or its policy requires a reviewed PR.

One run serves exactly one target: ``use(name)`` switches the module settings of core,
source_swap, supervisor and coordinator for the duration of the block and restores them
afterwards. Every target keeps its own journal directories, so an open sdui-ha operation
never blocks Spotify Flex and vice versa. sdui-ha keeps the exact paths of 0.1/0.2.
"""
from __future__ import annotations

import contextlib
from dataclasses import dataclass

from tools.ha_executor.core import ExecutorError
from . import coordinator, core, source_swap, supervisor


@dataclass(frozen=True)
class Target:
    project: str
    repository: str
    slug: str
    app_slug: str
    addons_local: str
    live_name: str
    scan_root: str | None
    contract: type
    policy: core.Policy
    ops_directory: str
    target_state_directory: str
    backup_prefix: str
    max_polls: int


TARGETS = {
    "sdui-ha": Target(
        project="sdui-ha", repository="fab242/SDUI", slug="local_sdui_ha", app_slug="sdui_ha",
        addons_local="/addons/local", live_name="sdui_ha", scan_root=None,
        contract=core.SduiContract, policy=coordinator.POLICY,
        ops_directory="/data/ops", target_state_directory="/data/sdui-ha-target",
        backup_prefix="sdui-ha-", max_polls=720),
    # Spotify Flex 1.17.6 on the aarch64 host. The live folder sits directly in the local app
    # tree (/addons/spotify_flex). Build (OwnTone, go-librespot) takes 20-60 min: 120 min polls.
    "ha-spotify-flex-app": Target(
        project="ha-spotify-flex-app", repository="fab242/ha-spotify-flex-app",
        slug="local_spotify_flex", app_slug="spotify_flex",
        addons_local="/addons", live_name="spotify_flex", scan_root="/addons",
        contract=core.SpotifyFlexContract,
        policy=core.Policy(
            architecture="aarch64",
            config_digest="sha256:bde1f149d8f7c09847d6c807be8711fa3563df2e6b48832ce933e4be6c5619e6",
            build_digest="sha256:9a990a327cbeb2f29224757c9e2165e682007aca8fdc1c32cb074fc68665a099",
            dockerfile_digest="sha256:6800e832b6b490427a5cfab73c3464f757309fb42e839fbe9a7e11330d2eb962"),
        ops_directory="/data/ops-ha-spotify-flex-app",
        target_state_directory="/data/ha-spotify-flex-app-target",
        backup_prefix="ha-spotify-flex-app-", max_polls=1440),
}
NAMES = tuple(TARGETS)

_SETTINGS = (
    (core, "PROJECT", "project"), (core, "REPOSITORY", "repository"), (core, "SLUG", "slug"),
    (core, "CONTRACT", "contract"),
    (source_swap, "ADDONS_LOCAL", "addons_local"), (source_swap, "LIVE_NAME", "live_name"),
    (source_swap, "APP_SLUG", "app_slug"), (source_swap, "SCAN_ROOT", "scan_root"),
    (supervisor, "TARGET_STATE_DIRECTORY", "target_state_directory"),
    (supervisor, "BACKUP_PREFIX", "backup_prefix"),
    (coordinator, "OPS_DIRECTORY", "ops_directory"), (coordinator, "POLICY", "policy"),
    (coordinator, "MAX_POLLS", "max_polls"),
)


def get(name: str) -> Target:
    if type(name) is not str or name not in TARGETS:
        raise ExecutorError("target_unknown")
    return TARGETS[name]


@contextlib.contextmanager
def use(name: str):
    target = get(name)
    saved = [(module, attr, getattr(module, attr)) for module, attr, _ in _SETTINGS]
    try:
        for module, attr, field in _SETTINGS:
            setattr(module, attr, getattr(target, field))
        yield target
    finally:
        for module, attr, value in saved:
            setattr(module, attr, value)
