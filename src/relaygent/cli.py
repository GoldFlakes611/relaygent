"""Human CLI: init, doctor and MCP stdio serve."""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import shutil
import sys

from . import __version__
from .config import ConfigError, load, write_default
from .manager import Manager, ManagerError
from .permissions import trusted_summary


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="relaygent")
    parser.add_argument("--version", action="version", version=__version__)
    commands = parser.add_subparsers(dest="command")
    commands.add_parser("serve", help="run the MCP stdio server (default)")
    commands.add_parser("init", help="write the default configuration")
    commands.add_parser("doctor", help="check configuration, launchers and paths")
    return parser


def _doctor() -> int:
    settings = load()
    report = {
        "version": __version__,
        "home": str(settings.home),
        "config": str(settings.config_path),
        "database": str(settings.db_path),
        "default_model": settings.default_model,
        "default_workspace": str(settings.default_workspace),
        "max_concurrent": settings.max_concurrent,
        "auto_approve": settings.auto_approve,
        "trusted": trusted_summary(settings),
        "models": {},
    }
    ok = True
    for name, argv in settings.models.items():
        executable = shutil.which(argv[0]) if not os.path.isabs(argv[0]) else argv[0]
        usable = bool(executable and os.access(executable, os.X_OK))
        ok = ok and usable
        report["models"][name] = {
            "launcher": argv[0],
            "resolved": executable,
            "executable": usable,
        }
    print(json.dumps(report, indent=2))
    return 0 if ok else 1


async def _serve() -> None:
    settings = load()
    manager = Manager(settings)
    from .server import build_server

    server = build_server(manager, settings)
    try:
        await server.run_stdio_async()
    finally:
        await manager.shutdown()


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    command = args.command or "serve"
    try:
        if command == "init":
            path = write_default()
            print(json.dumps({"config": str(path)}))
            return 0
        if command == "doctor":
            return _doctor()
        asyncio.run(_serve())
        return 0
    except ConfigError as error:
        print(json.dumps({"error": "config_error", "message": str(error)}), file=sys.stderr)
        return 1
    except ManagerError as error:
        print(json.dumps({"error": "manager_error", "message": str(error)}), file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
