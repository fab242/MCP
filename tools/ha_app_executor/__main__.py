"""Run one complete synthetic installation in a disposable private directory.

Usage: python -m tools.ha_app_executor --simulate INPUT.json
Input has exactly pin, policy, candidate, archive (local ZIP path).
No production adapter exists. Results always carry simulated=true.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import tempfile

from .core import Executor, ExecutorError, MAX_ARCHIVE_BYTES, Pin, Policy, strict_json
from .simulator import SimulatedSupervisor
from .state import StateStore


def run_input(path):
    with open(path, "rb") as handle:
        data = handle.read(65537)
    if len(data) > 65536:
        raise ExecutorError("options_invalid")
    options = strict_json(data)
    if type(options) is not dict or set(options) != {"pin", "policy", "candidate", "archive"}:
        raise ExecutorError("options_invalid")
    if type(options["archive"]) is not str:
        raise ExecutorError("options_invalid")
    pin, policy = Pin(**options["pin"]), Policy(**options["policy"])
    with open(options["archive"], "rb") as handle:
        archive = handle.read(MAX_ARCHIVE_BYTES + 1)
    with tempfile.TemporaryDirectory(prefix="mcp-app-simulation-") as directory:
        executor = Executor(StateStore(Path(directory).resolve()), SimulatedSupervisor(), policy)
        result = executor.install(options["candidate"], archive, pin, approved=True)
        result["deployment_authorized"] = False
        return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--simulate", required=True, metavar="INPUT.json")
    args = parser.parse_args(argv)
    try:
        result = run_input(args.simulate)
    except ExecutorError as error:
        result = {"result": "FAILED", "reason": error.code, "simulated": True, "deployment_authorized": False}
    except Exception:
        result = {"result": "FAILED", "reason": "input_or_simulation_failed", "simulated": True,
                  "deployment_authorized": False}
    print(json.dumps(result, sort_keys=True))
    return 0 if result["result"] == "INSTALLED" else 1


if __name__ == "__main__":
    raise SystemExit(main())
