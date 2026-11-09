"""CLI: ``serve`` runs the gateway; ``hash-passphrase`` prints an env line for the approver passphrase."""
from __future__ import annotations

import argparse
import getpass
import os
import sys

from .core import MIN_PASSPHRASE_CHARS, ConfigError, Gateway, hash_passphrase, load_config
from .server import build_server


def _hash_passphrase(append_to: str | None) -> int:
    first = getpass.getpass("Neue Freigabe-Passphrase (mind. %d Zeichen): " % MIN_PASSPHRASE_CHARS)
    second = getpass.getpass("Passphrase wiederholen: ")
    if first != second:
        print("FEHLER: Eingaben stimmen nicht überein", file=sys.stderr)
        return 2
    try:
        line = hash_passphrase(first)
    except ConfigError as exc:
        print("FEHLER: %s" % exc, file=sys.stderr)
        return 2
    entry = "OAUTH_ADMIN_PASSPHRASE_SCRYPT=" + line
    if append_to:
        fd = os.open(append_to, os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, "a", encoding="utf-8") as handle:
            handle.write(entry + "\n")
        print("Passphrase-Hash angehängt an %s" % append_to)
    else:
        print(entry)
    return 0


def _serve() -> int:
    try:
        config = load_config()
    except ConfigError as exc:
        print("CONFIG_ERROR: %s" % exc, file=sys.stderr)
        return 2
    os.umask(0o077)
    gateway = Gateway(config)
    server = build_server(gateway, config.listen_host, config.listen_port)
    print("mcp-oauth-gateway listening on %s:%d for %s" % (
        config.listen_host, config.listen_port, config.public_base), file=sys.stderr, flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="python -m tools.mcp_oauth_gateway")
    parser.add_argument("command", choices=("serve", "hash-passphrase"))
    parser.add_argument("--append-to", help="hash-passphrase: append the env line to this file (0600)")
    args = parser.parse_args(argv)
    return _serve() if args.command == "serve" else _hash_passphrase(args.append_to)


if __name__ == "__main__":
    sys.exit(main())
