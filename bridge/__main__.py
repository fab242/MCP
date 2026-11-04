"""Start only with explicit local policy and protected secret files."""
import os
import sys
from .api import BridgeHTTPServer
from .settings import ConfigurationError, load_settings


def main():
    policy = os.environ.get("BRIDGE_POLICY_FILE")
    if not policy:
        print("BRIDGE_POLICY_FILE is required; service not started", file=sys.stderr)
        return 2
    try:
        server = BridgeHTTPServer(load_settings(policy))
    except (OSError, ValueError, ConfigurationError):
        print("Invalid bridge configuration; service not started", file=sys.stderr)
        return 2
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
