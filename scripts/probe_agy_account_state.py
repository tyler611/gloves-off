"""Checkout-only empty startup with isolated state and a read-only OAuth reference.

No credential contents are opened by this module. An account-connected invocation
requires explicit approval; default execution denies external network.
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import stat
import tempfile
import time
from collections.abc import Awaitable, Callable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from glovesoff.process import Output, ProcessError, execute
from scripts import probe_agy_startup as startup
from scripts import probe_agy_state as state

AUTH_RELATIVE = Path(".gemini/antigravity-cli/antigravity-oauth-token")
MAX_AUTH_LOG_BYTES = 524_288


def auth_log_signals(raw: bytes) -> list[str]:
    """Fixed vendor-log observations, never arbitrary log values or auth proof."""
    markers = {
        "keyring_file_fallback": (
            b"Failed to load stored token from keyring, falling back to file:"),
        "file_storage_selected": b"Using file-based token storage because",
        "stored_token_load_failed": b"keyringAuth: failed to load stored token:",
        "stored_token_parse_failed": b"failed to unmarshal token:",
        "stored_token_loaded": b"keyringAuth: loaded token, expiry=",
        "token_refresh_network_failed": b"token refresh failed due to network error:",
        "token_validation_network_failed": (
            b"keyringAuth: token validation failed due to network error"),
        "stored_token_invalid": b"keyringAuth: saved token invalid:",
        "user_info_failed": b"keyringAuth: failed to fetch user info:",
        "local_auth_accepted": b"ChainedAuth: authenticated via keyring",
    }
    signals = {name for name, marker in markers.items() if marker in raw}
    for line in raw.splitlines():
        if markers["stored_token_loaded"] in line:
            match = re.search(rb" expired=(true|false)(?:\s|$)", line)
            if match:
                signals.add("stored_token_expired" if match[1] == b"true"
                            else "stored_token_unexpired")
    return sorted(signals)


@contextmanager
def capture_auth_log(path: Path, diagnostics: dict[str, Any] | None) -> Iterator[None]:
    """Retain a fresh descriptor before launch; classify it before fixture cleanup."""
    if diagnostics is None:
        yield
        return
    capture: dict[str, Any] = {"status": "unavailable", "signals": []}
    diagnostics["auth_log"] = capture
    flags = os.O_RDWR | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW
    with os.fdopen(os.open(path, flags, 0o600), "rb") as handle:
        try:
            yield
        finally:
            try:
                original, named = os.fstat(handle.fileno()), path.lstat()
                if (not stat.S_ISREG(original.st_mode) or not stat.S_ISREG(named.st_mode)
                        or original.st_uid != os.getuid()
                        or stat.S_IMODE(original.st_mode) != 0o600
                        or original.st_nlink != 1 or named.st_nlink != 1
                        or (original.st_dev, original.st_ino) != (named.st_dev, named.st_ino)):
                    capture["status"] = "replaced"
                else:
                    handle.seek(0)
                    raw = handle.read(MAX_AUTH_LOG_BYTES + 1)
                    truncated = len(raw) > MAX_AUTH_LOG_BYTES
                    if truncated:
                        # A cut-off line cannot establish a complete marker/value.
                        prefix = raw[:MAX_AUTH_LOG_BYTES]
                        raw = prefix.rsplit(b"\n", 1)[0] if b"\n" in prefix else b""
                    capture.update(status="truncated" if truncated else "complete",
                                   signals=auth_log_signals(raw))
            except (OSError, ValueError):
                capture.update(status="unavailable", signals=[])


@dataclass(frozen=True)
class AuthMetadata:
    path: Path
    home_paths: tuple[str, ...]
    entries: tuple[tuple[int, ...], ...]


def auth_metadata(home: Path) -> AuthMetadata:
    """lstat only: bind the regular private cache and its owned real ancestors."""
    cursor = home
    entries = []
    parts = AUTH_RELATIVE.parts
    for index in range(len(parts) + 1):
        if index:
            cursor /= parts[index - 1]
        info = cursor.lstat()
        leaf = index == len(parts)
        if (info.st_uid != os.getuid()
                or not (stat.S_ISREG(info.st_mode) if leaf else stat.S_ISDIR(info.st_mode))
                or stat.S_IMODE(info.st_mode) & (0o077 if leaf else 0o022)
                or (leaf and not 0 < info.st_size <= 65_536)):
            raise ValueError("invalid_auth_metadata")
        entries.append((info.st_dev, info.st_ino, info.st_mode, info.st_uid,
                        info.st_size, info.st_mtime_ns, info.st_ctime_ns))
    return AuthMetadata(cursor.resolve(), tuple(sorted({str(home), str(home.resolve())})),
                        tuple(entries))


def profile(binary: Path, auth: AuthMetadata, root: Path, link: Path, work: Path,
            account_network: bool = False) -> str:
    """Experimental startup boundary, not a complete captured-source jail."""
    executable, cache = json.dumps(str(binary)), json.dumps(str(auth.path))
    text = '(version 1)\n(allow default)\n(deny mach-lookup)\n'
    if account_network:
        # Go uses macOS trust evaluation for TLS. Its daemon may fetch certificate
        # data, so this exception belongs only in the network-enabled account mode.
        text += '(allow mach-lookup (global-name "com.apple.trustd.agent"))\n'
    else:
        text += ('(deny network*)\n'
                 '(allow network-bind network-inbound (local ip "localhost:*"))\n'
                 '(allow network-outbound (remote ip "localhost:*"))\n')
    for home in auth.home_paths:
        text += (f'(deny file-read* (require-all (subpath {json.dumps(home)}) '
                 f'(require-not (literal {executable})) '
                 f'(require-not (literal {cache}))))\n')
    # Apple's SSL policy creation inspects the executable's parent directory.
    # Metadata on this literal does not permit listing or reading sibling files.
    text += f'(allow file-read-metadata (literal {json.dumps(str(binary.parent))}))\n'
    text += f'(deny file-write* (require-not (subpath {json.dumps(str(root))})))\n'
    text += f'(deny file-write* (subpath {json.dumps(str(work))}))\n'
    # Literal entry protection prevents moving/replacing ancestors while permitting
    # child state creation. Do not use subpath denies for these directory entries.
    protected = {root, link, auth.path}
    cursor = root
    for part in link.parent.relative_to(root).parts:
        cursor /= part
        protected.add(cursor)
    for path in sorted(protected):
        text += f'(deny file-write* (literal {json.dumps(str(path))}))\n'
    return text + f'(deny process-exec (require-not (literal {executable})))\n'


async def probe(
    executable: str, environ: Mapping[str, str], *, account_network: bool = False,
    run: Callable[..., Awaitable[Output]] = execute,
    diagnostics: dict[str, Any] | None = None,
    audit: dict[str, Any] | None = None,
) -> dict[str, Any]:
    started = time.monotonic()
    observed = startup.Observation()
    stage, version, code, size = "setup", None, None, None
    binary_same: bool | None = None
    auth_same: bool | None = None
    before: bytes | None = None
    auth: AuthMetadata | None = None
    reference_created = False
    states: dict[str, bool | None] = dict.fromkeys(state.STATE_PATHS)
    result: dict[str, Any] = {}
    try:
        if not startup.valid_setup(executable, environ):
            observed.errors.add("invalid_setup")
        elif startup._unexpected_environment(environ):
            observed.errors.add("unexpected_environment")
        else:
            real_home = Path(environ["HOME"])
            previous_mask = os.umask(0o077)
            try:
                auth = auth_metadata(real_home)
                before = startup.executable_digest(executable)
                with tempfile.TemporaryDirectory(prefix="codex-task.",
                                                 dir=environ["TMPDIR"]) as temp:
                    root = Path(temp).resolve()
                    root.chmod(0o700)
                    home, work = root / "isolated-home", root / "workspace"
                    home.mkdir(mode=0o700)
                    work.mkdir(mode=0o700)
                    link = home / AUTH_RELATIVE
                    link.parent.mkdir(parents=True, mode=0o700)
                    (link.parent / "settings.json").write_text("{}\n")
                    link.symlink_to(auth.path)
                    reference_created = True
                    agent = work / ".agents/agents" / startup.AGENT / "agent.md"
                    agent.parent.mkdir(parents=True, mode=0o700)
                    agent.write_text(startup.AGENT_TEXT)
                    binary = Path(executable).resolve()
                    sandbox = root / "startup.sb"
                    sandbox.write_text(profile(binary, auth, root, link, work, account_network))
                    child_env = {"HOME": str(home), "TMPDIR": str(root),
                                 "PATH": "/usr/bin:/bin", "LANG": "en_US.UTF-8"}
                    if diagnostics is not None:
                        def record_error(text: str) -> None:
                            if "terminal_error" not in diagnostics:
                                diagnostics["terminal_error"] = startup.diagnostic_text(
                                    text, real_home, root,
                                )
                        observed.error_sink = record_error
                    prefix = ["/usr/bin/sandbox-exec", "-f", str(sandbox), str(binary)]
                    stage = "version"
                    output = await run([*prefix, "--version"], cwd=work, environ=child_env,
                                       stdin=b"", timeout=10, max_output=4096)
                    code, size = output.code, len(output.stdout) + len(output.stderr)
                    if code:
                        observed.errors.add("version_check_failed")
                    elif output.stdout.strip() != startup.VERSION.encode("ascii"):
                        observed.errors.add("unsupported_version")
                    elif (auth_metadata(real_home) != auth
                          or startup.executable_digest(executable) != before):
                        observed.errors.add("pre_start_drift")
                    else:
                        version, stage, code, size = startup.VERSION, "startup", None, None
                        with capture_auth_log(root / "startup.log", diagnostics):
                            output = await run([
                                *prefix, "--log-file", str(root / "startup.log"),
                                "--agent", startup.AGENT, "--model", startup.MODEL,
                                "--disable-slash-commands", "--input-format", "stream-json",
                                "--output-format", "stream-json",
                            ], cwd=work, environ=child_env, stdin=b"", timeout=40,
                                max_output=startup.MAX_OUTPUT)
                        code, size = output.code, len(output.stdout) + len(output.stderr)
                        observed.inspect(output, work)
                        for name, (relative, directory) in state.STATE_PATHS.items():
                            states[name] = state.state_present(root, home / relative, directory)
                        if not all(states.values()):
                            observed.errors.add("state_incomplete")
                    if diagnostics is not None:
                        diagnostics["stderr_head"] = startup.diagnostic_text(
                            output.stderr.decode(errors="replace"), real_home, root,
                        )
            finally:
                try:
                    if auth is not None:
                        try:
                            auth_same = auth_metadata(real_home) == auth
                            if not auth_same:
                                observed.errors.add("auth_metadata_changed")
                        except (OSError, ValueError):
                            observed.errors.add("auth_metadata_check_failed")
                    if before is not None:
                        try:
                            binary_same = startup.executable_digest(executable) == before
                            if not binary_same:
                                observed.errors.add("executable_changed")
                        except OSError:
                            observed.errors.add("executable_check_failed")
                finally:
                    os.umask(previous_mask)
    except asyncio.CancelledError:
        observed.errors.add("cancelled")
        raise
    except ProcessError:
        code, size = None, None
        observed.errors.add("probe_execution_failed")
    except ValueError as exc:
        observed.errors.add("invalid_auth_metadata" if str(exc) == "invalid_auth_metadata"
                            else "invalid_state_path")
    except OSError:
        observed.errors.add("probe_io_failed")
    except BaseException:
        observed.errors.add("unexpected_failure")
        raise
    finally:
        matches = None if observed.expected_tools is None else (
            all(observed.expected_tools.values()) and observed.extra_tool_count == 0
        )
        result.update({
            "schema": 1, "kind": "agy_account_state",
            "outcome": "probe_error" if observed.errors else "account_state_observed",
            "adapter_ready": False, "billing_verified": False, "model_review_verified": False,
            "external_network_allowed": account_network, "localhost_allowed": True,
            "isolated_state": True, "empty_stdin": True,
            "existing_auth_read_access": reference_created, "credential_copy_created": False,
            "agy_version": version, "requested_model": startup.MODEL,
            "stage": stage, "process_exit": code, "output_bytes": size,
            "elapsed_ms": round((time.monotonic() - started) * 1000),
            "signal": -code if code is not None and code < 0 else None,
            "first_event": observed.first_event, "init_seen": observed.init_seen,
            "terminal_seen": observed.terminal_seen,
            "terminal_status": observed.terminal_status,
            "observed_user_turns": observed.user_turns,
            "reported_total_tokens": observed.reported_tokens,
            "expected_tools": observed.expected_tools,
            "extra_tool_count": observed.extra_tool_count,
            "declared_toolset_matches": matches, "state_paths_present": states,
            "executable_unchanged": binary_same, "auth_metadata_unchanged": auth_same,
            "errors": sorted(observed.errors),
            "interpretation": (
                "Empty account startup only; auth metadata equality is not byte equality. "
                "Custom-agent application, subscription billing and review capability "
                "unverified."
            ),
        })
        if audit is not None:
            audit.update(result)
    return result
