from __future__ import annotations

import argparse

from hardware_tools.benchd.cli import add_benchd_mcp_subparser, add_benchd_subparser


def _run(argv: list[str], *, mode: str) -> int:
    parser = argparse.ArgumentParser(description="benchd service wrapper")
    subparsers = parser.add_subparsers(dest="tool")
    add_benchd_subparser(subparsers)
    add_benchd_mcp_subparser(subparsers)

    if mode == "benchd":
        args = parser.parse_args(["benchd", *argv])
    else:
        args = parser.parse_args(["benchd-mcp", *argv])

    handler = getattr(args, "handler", None)
    if handler is None:
        parser.print_help()
        return 1
    return int(handler(args))


def main_benchd() -> int:
    import sys

    return _run(sys.argv[1:], mode="benchd")


def main_benchd_mcp() -> int:
    import sys

    return _run(sys.argv[1:], mode="benchd-mcp")
