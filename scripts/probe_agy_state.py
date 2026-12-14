"""Checkout-only agy state fixture: empty input, inert key, external network denied.

The alternate Gemini provider avoids account startup. No real credentials are read
or linked. Successful initialization is not subscription or tool-boundary evidence.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import stat
import tempfile
import time
from collections.abc import Awaitable, Callable, Mapping
from pathlib import Path
from typing import Any

from glovesoff.process import Output, ProcessError, execute
from scripts import probe_agy_startup as startup

FIXTURE_KEY = "synthetic-inert-offline-fixture"
STATE_PATHS = {
    "project_config": (".gemini/config/projects/default-cli-project.json", False),
    "conversation_directory": (".gemini/antigravity-cli/conversations", True),
    "cache_directory": (".gemini/antigravity-cli/cache", True),
}


def profile(binary: Path, home: Path, root: Path) -> str:
    """No external network or real-home data; normal system/localhost access remains."""
    executable = json.dumps(str(binary))
    text = (
        '(version 1)\n(allow default)\n(deny network*)\n'
        '(allow network-bind network-inbound (local ip "localhost:*"))\n'
        '(allow network-outbound (remote ip "localhost:*"))\n(deny mach-lookup)\n'
    )
    for path in sorted({str(home), str(home.resolve())}):
        text += (
            '(deny file-read* (require-all '
            f'(subpath {json.dumps(path)}) (require-not (literal {executable}))))\n'
        )
    text += f'(deny file-write* (require-not (subpath {json.dumps(str(root))})))\n'
    return text + f'(deny process-exec (require-not (literal {executable})))\n'


def state_present(root: Path, path: Path, directory: bool) -> bool:
    """Check known paths without opening files or following a symlink component."""
    cursor = root
    parts = path.relative_to(root).parts
    for index, part in enumerate(parts):
        cursor /= part
        try:
            mode = cursor.lstat().st_mode
        except FileNotFoundError:
            return False
        expected_directory = index < len(parts) - 1 or directory
        if not (stat.S_ISDIR(mode) if expected_directory else stat.S_ISREG(mode)):
            raise ValueError("invalid_state_path")
    return bool(parts)


async def probe(
    executable: str, environ: Mapping[str, str], *,
    run: Callable[..., Awaitable[Output]] = execute,
) -> dict[str, Any]:
    started = time.monotonic()
    observed = startup.Observation()
    stage, version, code, size = "setup", None, None, None
    unchanged: bool | None = None
    states: dict[str, bool | None] = dict.fromkeys(STATE_PATHS)
    before: bytes | None = None
    if not startup.valid_setup(executable, environ):
        observed.errors.add("invalid_setup")
    elif startup._unexpected_environment(environ):
        observed.errors.add("unexpected_environment")
    else:
        previous_mask = os.umask(0o077)
        try:
            before = startup.executable_digest(executable)
            with tempfile.TemporaryDirectory(
                prefix="codex-task.", dir=environ["TMPDIR"],
            ) as temp:
                root = Path(temp).resolve()
                root.chmod(0o700)
                home, work = root / "synthetic-home", root / "workspace"
                home.mkdir(mode=0o700)
                work.mkdir(mode=0o700)
                settings = home / ".gemini/antigravity-cli/settings.json"
                settings.parent.mkdir(parents=True, mode=0o700)
                settings.write_text('{"modelProvider":"gemini"}\n')
                agent = work / ".agents/agents" / startup.AGENT / "agent.md"
                agent.parent.mkdir(parents=True, mode=0o700)
                agent.write_text(startup.AGENT_TEXT)
                binary = Path(executable).resolve()
                sandbox = root / "offline.sb"
                sandbox.write_text(profile(binary, Path(environ["HOME"]), root))
                # Deliberate fixture-only child environment; parent HOME is untouched.
                child_env = {
                    "HOME": str(home), "TMPDIR": str(root), "PATH": "/usr/bin:/bin",
                    "LANG": "en_US.UTF-8", "GEMINI_API_KEY": FIXTURE_KEY,
                }
                prefix = ["/usr/bin/sandbox-exec", "-f", str(sandbox), str(binary)]
                stage = "version"
                output = await run([*prefix, "--version"], cwd=work, environ=child_env,
                                   stdin=b"", timeout=10, max_output=4096)
                code, size = output.code, len(output.stdout) + len(output.stderr)
                if code:
                    observed.errors.add("version_check_failed")
                elif output.stdout.strip() != startup.VERSION.encode("ascii"):
                    observed.errors.add("unsupported_version")
                else:
                    version, stage = startup.VERSION, "startup"
                    code, size = None, None
                    output = await run([
                        *prefix, "--log-file", str(root / "startup.log"),
                        "--agent", startup.AGENT, "--model", startup.MODEL,
                        "--disable-slash-commands", "--input-format", "stream-json",
                        "--output-format", "stream-json",
                    ], cwd=work, environ=child_env, stdin=b"", timeout=30,
                        max_output=startup.MAX_OUTPUT)
                    code, size = output.code, len(output.stdout) + len(output.stderr)
                    observed.inspect(output, work)
                    for name, (relative, directory) in STATE_PATHS.items():
                        states[name] = state_present(root, home / relative, directory)
                    if not all(states.values()):
                        observed.errors.add("state_incomplete")
        except ProcessError:
            code, size = None, None
            observed.errors.add("probe_execution_failed")
        except ValueError:
            observed.errors.add("invalid_state_path")
        except OSError:
            observed.errors.add("probe_io_failed")
        finally:
            try:
                if before is not None:
                    unchanged = startup.executable_digest(executable) == before
                    if not unchanged:
                        observed.errors.add("executable_changed")
            except OSError:
                observed.errors.add("executable_check_failed")
            finally:
                os.umask(previous_mask)
    matches = None if observed.expected_tools is None else (
        all(observed.expected_tools.values()) and observed.extra_tool_count == 0
    )
    return {
        "schema": 1, "kind": "agy_offline_state",
        "outcome": "probe_error" if observed.errors else "state_observed",
        "adapter_ready": False, "subscription_auth_verified": False,
        "provider_mode": "gemini_fixture", "external_network_allowed": False,
        "localhost_allowed": True, "empty_stdin": True, "real_credentials_used": False,
        "agy_version": version, "requested_model": startup.MODEL,
        "stage": stage, "process_exit": code, "output_bytes": size,
        "elapsed_ms": round((time.monotonic() - started) * 1000),
        "first_event": observed.first_event,
        "signal": -code if code is not None and code < 0 else None,
        "init_seen": observed.init_seen, "terminal_seen": observed.terminal_seen,
        "terminal_status": observed.terminal_status,
        "observed_user_turns": observed.user_turns,
        "reported_total_tokens": observed.reported_tokens,
        "expected_tools": observed.expected_tools,
        "extra_tool_count": observed.extra_tool_count,
        "declared_toolset_matches": matches, "state_paths_present": states,
        "executable_unchanged": unchanged, "errors": sorted(observed.errors),
        "interpretation": (
            "Offline alternate-provider state only; custom-agent application, actual tool "
            "refusals, subscription authentication, input context and billing unverified."
        ),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--executable", required=True)
    args = parser.parse_args()
    try:
        result = asyncio.run(probe(args.executable, dict(os.environ)))
    except KeyboardInterrupt:
        result = {"schema": 1, "kind": "agy_offline_state", "outcome": "probe_error",
                  "adapter_ready": False, "subscription_auth_verified": False,
                  "real_credentials_used": False, "errors": ["cancelled"]}
    print(json.dumps(result, sort_keys=True))
    return 0 if result["outcome"] == "state_observed" else 2


if __name__ == "__main__":
    raise SystemExit(main())
