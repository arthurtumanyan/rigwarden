"""Command line: run the server over stdio, or print a profile digest for pinning."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from .config import ConfigError, load_config
from .licence import ProfileError, file_sha256
from .server import Station, build_server
from .wsjtx import WsjtxListener


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="rigwarden")
    sub = parser.add_subparsers(dest="command", required=True)
    run = sub.add_parser("serve", help="run the MCP server over stdio")
    run.add_argument("config", type=Path)
    digest = sub.add_parser("profile-digest", help="print the SHA-256 of a licence profile")
    digest.add_argument("profile", type=Path)
    args = parser.parse_args(argv)

    if args.command == "profile-digest":
        print(file_sha256(args.profile))
        return 0
    try:
        config = load_config(args.config)
    except (ConfigError, ProfileError) as exc:
        print(f"rigwarden: {exc}", file=sys.stderr)
        return 2
    listener = WsjtxListener(config.wsjtx_host, config.wsjtx_port)
    listener.start()
    try:
        build_server(Station(config, listener)).run("stdio")
    finally:
        listener.stop()
    return 0


if __name__ == "__main__":
    sys.exit(main())
