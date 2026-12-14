"""Clean-install smoke test: start the plugin's MCP server command and talk to it.

Usage: python scripts/smoke_install.py COMMAND [ARG ...]

Runs from a fresh machine's point of view: the command is what a coding agent launches
(for CI, `uvx --from WHEEL[mcp] gloves-off mcp ...`). It initializes the server, checks that
every tool the plugin pre-approves is served, and that starting a review is offered but
never pre-approved, and that with no reviewer set up the first call says to run
`gloves-off setup`. Uses only the standard library, so it needs nothing installed.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from typing import Any

EXPECTED = {"glovesoff_projects", "glovesoff_start_review", "glovesoff_review_status",
            "glovesoff_get_report", "glovesoff_verify", "glovesoff_lenses", "glovesoff_doctor",
            "glovesoff_setup_status", "glovesoff_connect_reviewer"}


def main(argv: list[str]) -> int:
    if not argv:
        print(__doc__, file=sys.stderr)
        return 2
    server = subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
    assert server.stdin is not None and server.stdout is not None

    def send(message: dict[str, Any]) -> None:
        assert server.stdin is not None
        server.stdin.write(json.dumps({"jsonrpc": "2.0", **message}) + "\n")
        server.stdin.flush()

    def answer(identifier: int) -> dict[str, Any]:
        assert server.stdout is not None
        for line in server.stdout:
            message = json.loads(line)
            if message.get("id") == identifier:
                if "error" in message:
                    raise SystemExit(f"server error: {message['error']}")
                return dict(message["result"])
        raise SystemExit("the server exited before answering")

    try:
        send({"id": 1, "method": "initialize", "params": {
            "protocolVersion": "2025-06-18", "capabilities": {},
            "clientInfo": {"name": "glovesoff-smoke", "version": "0"}}})
        info = answer(1)["serverInfo"]
        send({"method": "notifications/initialized"})
        send({"id": 2, "method": "tools/list"})
        tools = {tool["name"]: tool for tool in answer(2)["tools"]}
        # A fresh install has no reviewer: the first call must say how to set one up.
        send({"id": 3, "method": "tools/call", "params": {
            "name": "glovesoff_lenses", "arguments": {"repo": os.getcwd(), "host": "claude"}}})
        first = answer(3).get("structuredContent") or {}
        send({"id": 4, "method": "tools/call", "params": {
            "name": "glovesoff_setup_status", "arguments": {}}})
        setup = answer(4).get("structuredContent") or {}
    finally:
        server.stdin.close()
        server.wait(timeout=30)
    missing = EXPECTED - tools.keys()
    if missing:
        raise SystemExit(f"missing tools: {sorted(missing)}")
    start = tools["glovesoff_start_review"].get("annotations") or {}
    if start.get("readOnlyHint"):
        raise SystemExit("glovesoff_start_review must not be marked read-only")
    if "gloves-off setup" not in str(first.get("error", "")):
        raise SystemExit(f"a fresh install should be told to run gloves-off setup: {first}")
    if setup.get("ready") is not False or not setup.get("steps"):
        raise SystemExit(f"a fresh install should list its setup steps: {setup}")
    print(f"{info['name']}: {len(tools)} tools; fresh install points to gloves-off setup")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
