"""Checkout-only agy startup observation; empty stdin, no model investigation.

The default process sandbox denies external network. --allow-account-network
permits vendor startup/account traffic and requires separate operator authorization.
Neither mode establishes source isolation or a usable reviewer.
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import math
import os
import platform
import re
import stat
import tempfile
import time
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, TextIO

from glovesoff import secrets
from glovesoff.process import Output, ProcessError, execute

# Exact historical pin: these probes recorded AGY 1.2.2 startup/account behavior. Production
# runners gate on agy_isolation.MINIMUM_VERSION instead.
VERSION = "1.2.2"
MODEL = "gemini-3.1-pro-high"
AGENT = "glovesoff-probe"
TOOLS = ("view_file", "grep_search", "find_by_name")
COUNTERS = ("input_tokens", "output_tokens", "thinking_tokens", "cache_read_tokens",
            "total_tokens")
ENV_KEYS = frozenset({"HOME", "PATH", "TMPDIR", "LANG", "LC_ALL"})
MAX_OUTPUT = 262_144
MAX_DIAGNOSTIC_BYTES = 2048
AGENT_TEXT = """---
name: glovesoff-probe
description: Synthetic startup inventory only.
tools: [view_file, grep_search, find_by_name]
mainAgent: true
subagent: false
model: inherit
commandExecutionPolicy: "off"
mcpServers: []
skills: []
plugins: []
---
No user turn is supplied.
"""


def _unique(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate_key")
        result[key] = value
    return result


def _nonfinite(_: str) -> None:
    raise ValueError("nonfinite_number")


def _finite_float(text: str) -> float:
    value = float(text)
    if not math.isfinite(value):
        raise ValueError("nonfinite_number")
    return value


@dataclass
class Observation:
    errors: set[str] = field(default_factory=set)
    init_seen: bool = False
    terminal_seen: bool = False
    expected_tools: dict[str, bool] | None = None
    extra_tool_count: int | None = None
    user_turns: int | None = None
    reported_tokens: int | None = None
    first_event: str | None = None
    terminal_status: str | None = None
    error_sink: Callable[[str], None] | None = field(default=None, repr=False)

    def inspect(self, output: Output, root: Path) -> None:
        if output.code:
            self.errors.add("nonzero_exit")
        if len(output.stdout) + len(output.stderr) > MAX_OUTPUT:
            self.errors.add("output_limit")
            return
        try:
            for line in output.stdout.decode("utf-8").splitlines():
                if not line.strip():
                    continue
                obj = json.loads(line, object_pairs_hook=_unique, parse_constant=_nonfinite,
                                 parse_float=_finite_float)
                if not isinstance(obj, dict):
                    self.errors.add("invalid_stream")
                    break
                event = obj.get("event")
                if self.first_event is None:
                    self.first_event = event if event in (
                        "init", "result", "step_update",
                    ) else "unknown"
                if event == "init":
                    if self.init_seen or self.terminal_seen:
                        self.errors.add("invalid_event_order")
                    self.init_seen = True
                    self._init(obj.get("init"), root)
                elif event == "result":
                    if self.terminal_seen:
                        self.errors.add("duplicate_terminal")
                    self.terminal_seen = True
                    self._terminal(obj.get("result"))
                else:
                    # Empty input cannot legitimately cause tools, responses or user steps.
                    self.errors.add("unexpected_activity")
        except (ValueError, UnicodeError, RecursionError):
            self.errors.add("invalid_stream")
        if not self.init_seen:
            self.errors.add("init_unavailable")

    def _init(self, value: Any, root: Path) -> None:
        if not isinstance(value, dict):
            self.errors.add("invalid_init")
            return
        if (value.get("cwd") != str(root) or value.get("model") != MODEL
                or value.get("agent") != AGENT
                or value.get("permission_mode") != "request-review"):
            self.errors.add("init_configuration_mismatch")
        tools = value.get("tools")
        if (not isinstance(tools, list)
                or any(not isinstance(tool, str) or not tool for tool in tools)
                or len(tools) != len(set(tools))):
            self.errors.add("invalid_tool_list")
            return
        self.expected_tools = {tool: tool in tools for tool in TOOLS}
        self.extra_tool_count = len(set(tools) - set(TOOLS))

    def _terminal(self, value: Any) -> None:
        if not isinstance(value, dict):
            self.errors.add("invalid_terminal")
            return
        error = value.get("error")
        status = value.get("status")
        self.terminal_status = status if status in (
            "SUCCESS", "ERROR", "CANCELLED", "TIMEOUT",
        ) else "unknown"
        if self.error_sink is not None and isinstance(error, str) and error:
            self.error_sink(error)
        if value.get("status") != "SUCCESS" or error not in (None, ""):
            self.errors.add("terminal_error")
            if isinstance(error, str) and error.startswith("Eligibility check failed:"):
                self.errors.add("eligibility_failed")
        if value.get("response") != "" or "structured_output" in value:
            self.errors.add("unexpected_response")
        turns = value.get("num_turns")
        if type(turns) is not int or turns != 0:
            self.errors.add("unexpected_user_turns")
        else:
            self.user_turns = 0
        usage = value.get("usage")
        if (not isinstance(usage, dict)
                or any(type(usage.get(key)) is not int or usage[key] != 0 for key in COUNTERS)):
            self.errors.add("unexpected_usage")
        else:
            self.reported_tokens = 0


def _unexpected_environment(environ: Mapping[str, str]) -> bool:
    return any(value and (
        key.startswith(("AGY_", "ANTIGRAVITY_", "GEMINI_", "GOOGLE_", "CLOUDSDK_",
                        "CASCADE_"))
        or key in {"CLOUD_CODE_URL", "GCP_PROJECT", "GCLOUD_PROJECT"}
    ) for key, value in environ.items())


def valid_setup(executable: str, environ: Mapping[str, str]) -> bool:
    try:
        home, temp = Path(environ["HOME"]), Path(environ["TMPDIR"])
        return bool(
            platform.system() == "Darwin" and os.name == "posix"
            and Path("/usr/bin/sandbox-exec").is_file()
            and Path(executable).is_absolute() and Path(executable).is_file()
            and os.access(executable, os.X_OK)
            and home.is_absolute() and home.is_dir()
            and temp.is_absolute() and temp.is_dir() and temp.stat().st_uid == os.getuid()
            and temp.resolve() not in {Path("/private/tmp"), Path("/private/var/tmp"),
                                       Path("/tmp"), Path("/var/tmp"), Path("/")}
            and all(not any(c in text for c in "\x00\n\r")
                    for text in (executable, str(home), str(temp)))
        )
    except (KeyError, ValueError, OSError):
        return False


def profile(executable: str, home: Path, account_network: bool) -> str:
    """Experimental startup restrictions, explicitly not a captured-source jail."""
    blocked = [home / ".gemini/config", home / ".gemini/antigravity",
               home / ".gemini/GEMINI.md", home / ".agents"]
    blocked.extend(home / ".gemini/antigravity-cli" / name for name in (
        "settings.json", "skills", "knowledge", "brain", "history.jsonl", "implicit",
    ))
    # Match resolved paths too: SBPL observes filesystem paths after symlink traversal.
    paths = sorted({str(path) for path in blocked} | {str(path.resolve()) for path in blocked})
    binary = json.dumps(executable)
    text = "(version 1)\n(allow default)\n"
    if not account_network:
        text += '(deny network-outbound)\n(allow network-outbound (remote ip "localhost:*"))\n'
    text += f"(deny process-exec (require-not (literal {binary})))\n"
    text += f"(deny file-write* (literal {binary}))\n"
    for path in paths:
        text += f"(deny file-read-data file-write* (subpath {json.dumps(path)}))\n"
    return text


def settings_digest(home: Path) -> bytes | None:
    """Hash only the settings file; never open credentials or emit settings data."""
    path = home / ".gemini/antigravity-cli/settings.json"
    try:
        info = path.lstat()
    except FileNotFoundError:
        return None
    if not stat.S_ISREG(info.st_mode) or info.st_size > 65_536:
        raise ValueError("unsupported_settings_file")
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").digest()


def executable_digest(executable: str) -> bytes:
    with Path(executable).open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").digest()


def diagnostic_text(text: str, home: Path, root: Path) -> str:
    """Best-effort redaction for opt-in LOCAL diagnostics, never public proof of privacy.

    Redact before capping so a credential crossing the cap cannot leave a prefix.
    Only terminal error text and stderr enter this function, never arbitrary stdout.
    """
    text = re.sub(r"\x1b\[[0-?]*[ -/]*[@-~]", "", text)
    text = re.sub(r"[\x00-\x08\x0b-\x1f\x7f]", "", text)
    text = re.sub(
        r"(?s)-----BEGIN [A-Z ]*PRIVATE KEY-----.*?(?:-----END [A-Z ]*PRIVATE KEY-----|$)",
        "[REDACTED:private-key]", text,
    )
    lines = []
    for line in text.splitlines():
        if re.search(
            r"(?i)(?:authorization|cookie|password|secret|(?:access|refresh|id)[_-]?token"
            r"|api[_-]?key)\s*[\"']?\s*[:=]|BEGIN .*PRIVATE KEY"
            r"|<skills_instructions>|# (?:AGENTS|CLAUDE)\.md|\"(?:content|messages)\"\s*:",
            line,
        ):
            lines.append("[REDACTED:context-line]")
        else:
            lines.append(line)
    text, _ = secrets.redact("\n".join(lines))
    text = re.sub(r"(?i)\bBearer\s+\S+", "[REDACTED:bearer]", text)
    text = re.sub(r"\beyJ[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\b",
                  "[REDACTED:jwt]", text)
    text = re.sub(r"\bya29\.[A-Za-z0-9._-]+", "[REDACTED:oauth]", text)
    paths = [
        (home / ".gemini/antigravity-cli/brain", "[conversation-state]"),
        (home / ".gemini/antigravity-cli/settings.json", "[settings]"),
        (home / ".gemini/antigravity-cli/antigravity-oauth-token", "[auth-file]"),
        (home / ".gemini/config", "[global-config]"),
        (root / ".agents", "[agent-definition]"), (root, "[workspace]"), (home, "[home]"),
    ]
    for path, replacement in paths:
        for spelling in sorted({str(path), str(path.resolve())}, key=len, reverse=True):
            text = text.replace(spelling, replacement)
    text = re.sub(r"https?://[^\s<>\"']+", "[url]", text)
    text = re.sub(r"[A-Za-z0-9_.+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}", "[email]", text)
    text = re.sub(r"(?:[A-Za-z]:\\|/)[^\s<>\"']+", "[path]", text)
    return text.encode("utf-8")[:MAX_DIAGNOSTIC_BYTES].decode("utf-8", errors="ignore")


def diagnostic_file(path: Path) -> TextIO:
    """Reserve a new private file BEFORE launch; never overwrite or follow a leaf symlink."""
    if not path.is_absolute():
        raise ValueError("diagnostics path must be absolute")
    parent = path.parent.stat()
    if parent.st_uid != os.getuid() or stat.S_IMODE(parent.st_mode) != 0o700:
        raise ValueError("diagnostics parent must be an owned mode-0700 directory")
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    return os.fdopen(fd, "w", encoding="utf-8")


async def probe(
    executable: str, environ: Mapping[str, str], *, account_network: bool = False,
    run: Callable[..., Awaitable[Output]] = execute,
    diagnostics: dict[str, Any] | None = None,
) -> dict[str, Any]:
    started = time.monotonic()
    stage = "setup"
    observed = Observation()
    version = None
    code = None
    output_bytes = None
    settings_unchanged = None
    executable_unchanged = None
    if not valid_setup(executable, environ):
        observed.errors.add("invalid_setup")
    elif _unexpected_environment(environ):
        observed.errors.add("unexpected_environment")
    else:
        safe_env = {key: value for key, value in environ.items() if key in ENV_KEYS}
        home = Path(environ["HOME"])
        previous_mask = os.umask(0o077)
        checked_settings = False
        checked_executable = False
        try:
            before = settings_digest(home)
            checked_settings = True
            binary_before = executable_digest(executable)
            checked_executable = True
            with tempfile.TemporaryDirectory(
                prefix="codex-task.", dir=environ["TMPDIR"],
            ) as temp:
                root = Path(temp).resolve()
                root.chmod(0o700)
                agent = root / ".agents/agents" / AGENT / "agent.md"
                agent.parent.mkdir(parents=True, mode=0o700)
                agent.write_text(AGENT_TEXT)
                sandbox = root / "startup.sb"
                binary = str(Path(executable).resolve())
                sandbox.write_text(profile(binary, home, account_network))
                if diagnostics is not None:
                    def record_error(text: str) -> None:
                        if "terminal_error" not in diagnostics:
                            diagnostics["terminal_error"] = diagnostic_text(text, home, root)

                    observed.error_sink = record_error
                prefix = ["/usr/bin/sandbox-exec", "-f", str(sandbox), binary]
                stage = "version"
                output = await run([*prefix, "--version"], cwd=root, environ=safe_env,
                                   stdin=b"", timeout=10, max_output=4096)
                if output.code:
                    code = output.code
                    output_bytes = len(output.stdout) + len(output.stderr)
                    observed.errors.add("version_check_failed")
                    if diagnostics is not None:
                        diagnostics["stderr_head"] = diagnostic_text(
                            output.stderr.decode(errors="replace"), home, root,
                        )
                elif output.stdout.strip() != VERSION.encode("ascii"):
                    observed.errors.add("unsupported_version")
                else:
                    version = VERSION
                    stage = "startup"
                    output = await run([
                        *prefix, "--log-file", str(root / "startup.log"),
                        "--agent", AGENT, "--model", MODEL, "--disable-slash-commands",
                        "--input-format", "stream-json", "--output-format", "stream-json",
                    ], cwd=root, environ=safe_env, stdin=b"", timeout=40, max_output=MAX_OUTPUT)
                    code = output.code
                    output_bytes = len(output.stdout) + len(output.stderr)
                    if diagnostics is not None:
                        diagnostics["stderr_head"] = diagnostic_text(
                            output.stderr.decode(errors="replace"), home, root,
                        )
                    observed.inspect(output, root)
        except ProcessError as exc:
            message = str(exc)
            if message.startswith("CLI watchdog fired"):
                observed.errors.add("watchdog")
            elif message == "CLI output exceeded its byte limit":
                observed.errors.add("output_limit")
            elif message.startswith("could not start CLI:"):
                observed.errors.add("spawn_failed")
            else:
                observed.errors.add("probe_execution_failed")
        except (OSError, ValueError, RecursionError):
            observed.errors.add("probe_execution_failed")
        finally:
            try:
                if checked_settings:
                    settings_unchanged = settings_digest(home) == before
                    if not settings_unchanged:
                        observed.errors.add("settings_changed")
            except (OSError, ValueError):
                observed.errors.add("settings_check_failed")
            finally:
                try:
                    if checked_executable:
                        executable_unchanged = executable_digest(executable) == binary_before
                        if not executable_unchanged:
                            observed.errors.add("executable_changed")
                except OSError:
                    observed.errors.add("executable_check_failed")
                finally:
                    os.umask(previous_mask)
    return {
        "schema": 1, "outcome": "probe_error" if observed.errors else "startup_observed",
        "adapter_ready": False, "agy_version": version, "requested_model": MODEL,
        "account_network_allowed": account_network, "empty_stdin": True,
        "process_exit": code, "output_bytes": output_bytes,
        "stage": stage, "elapsed_ms": round((time.monotonic() - started) * 1000),
        "signal": -code if code is not None and code < 0 else None,
        "first_event": observed.first_event, "terminal_status": observed.terminal_status,
        "init_seen": observed.init_seen, "terminal_seen": observed.terminal_seen,
        "expected_tools": observed.expected_tools,
        "extra_tool_count": observed.extra_tool_count,
        "observed_user_turns": observed.user_turns,
        "reported_total_tokens": observed.reported_tokens,
        "settings_unchanged": settings_unchanged, "errors": sorted(observed.errors),
        "executable_unchanged": executable_unchanged,
        "interpretation": (
            "Startup metadata only; tool access, input context and billing unverified."
        ),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--executable", required=True)
    parser.add_argument("--allow-account-network", action="store_true",
                        help="Permit vendor account traffic; requires explicit authorization.")
    parser.add_argument("--diagnostics-file", type=Path,
                        help="New private file; bounded, redacted diagnostics for local use.")
    args = parser.parse_args()
    details: dict[str, Any] | None = {} if args.diagnostics_file else None
    destination = None
    try:
        if args.diagnostics_file:
            destination = diagnostic_file(args.diagnostics_file)
        result = asyncio.run(probe(
            args.executable, dict(os.environ), account_network=args.allow_account_network,
            diagnostics=details,
        ))
    except KeyboardInterrupt:
        result = {"schema": 1, "outcome": "probe_error", "adapter_ready": False,
                  "errors": ["cancelled"]}
    except (OSError, ValueError):
        result = {"schema": 1, "outcome": "probe_error", "adapter_ready": False,
                  "errors": ["diagnostics_unavailable"]}
    try:
        if destination is not None:
            json.dump({"summary": result, "diagnostics": details}, destination, indent=2)
            destination.write("\n")
            destination.flush()
    except OSError:
        result["outcome"] = "probe_error"
        result["errors"].append("diagnostics_write_failed")
    finally:
        if destination is not None:
            try:
                destination.close()
            except OSError:
                result["outcome"] = "probe_error"
                if "diagnostics_write_failed" not in result["errors"]:
                    result["errors"].append("diagnostics_write_failed")
    print(json.dumps(result, sort_keys=True))
    return 0 if result["outcome"] == "startup_observed" else 2


if __name__ == "__main__":
    raise SystemExit(main())
