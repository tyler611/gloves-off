"""Authenticated Claude Code investigations over isolated captured-source projections."""

from __future__ import annotations

import asyncio
import json
import os
import re
import tempfile
from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

from glovesoff import (
    cli_result,
    evidence,
    findings,
    model_updates,
    process,
    prompts,
    run,
    secrets,
    web,
)
from glovesoff.cli_source import _check_projection as _check_projection
from glovesoff.cli_source import _project as _project
from glovesoff.registry import Lens, infer_family
from glovesoff.transport import Usage

ACCESS = "captured_repository_cli"
MAX_OUTPUT = 2_097_152
_FLAGS = (
    "--safe-mode",
    "--restricted",
    "--strict-mcp-config",
    "--mcp-config",
    '{"mcpServers":{}}',
    "--setting-sources",
    "",
)
_ENV = frozenset(
    {
        "HOME",
        # Claude Code finds its claude.ai login in the macOS Keychain by user name; without
        # USER it reports loggedIn: false and the subscription runner refuses to start.
        "USER",
        "LOGNAME",
        "PATH",
        "TMPDIR",
        "LANG",
        "LC_ALL",
        "TERM",
        "CLAUDE_CONFIG_DIR",
        "SSL_CERT_FILE",
        "SSL_CERT_DIR",
    }
)
_OVERRIDES = frozenset(
    {
        "ANTHROPIC_API_KEY",
        "ANTHROPIC_AUTH_TOKEN",
        "ANTHROPIC_BASE_URL",
        "CLAUDE_CODE_OAUTH_TOKEN",
        "CLAUDE_CODE_API_KEY_HELPER_TTL_MS",
    }
)


def environment(environ: Mapping[str, str]) -> dict[str, str]:
    blocked = [
        name
        for name, value in environ.items()
        if value and (name.upper() in _OVERRIDES or name.upper().startswith("CLAUDE_CODE_USE_"))
    ]
    if blocked:
        raise ValueError(
            "subscription runner refuses authentication/provider overrides: "
            + ", ".join(sorted(blocked))
        )
    return {key: value for key, value in environ.items() if key in _ENV}


def _integer(value: Any) -> int | None:
    return (
        value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else None
    )


def effective_limits(task: run.Investigation) -> dict[str, Any]:
    return {
        "watchdog_seconds": task.watchdog_seconds,
        "tool_use_rounds": task.lens.max_turns,
        "tool_use_rounds_enforcement": "vendor_cli" if task.lens.max_turns else "unset",
        "initial_context_bytes": task.limits.byte_limit(),
        "output_bytes": MAX_OUTPUT,
        "completion_tokens": None,
        "api_requests": None,
        "tool_calls": None,
        "tool_bytes": None,
        "conversation_context_bytes": None,
    }


def _prompt(task: run.Investigation, web: bool = False) -> str:
    return prompts.build_lens_prompt(task.lens.stance, task.context_text, access=ACCESS,
                                     purpose=task.purpose, web=web)


def _tools(web: bool) -> str:
    """Search only. WebFetch opens an address the model picks, so it is never offered."""
    return "Read,Glob,Grep" + (",WebSearch" if web else "")


def _searches(data: Mapping[str, Any]) -> int | None:
    """Searches the CLI billed across its models, or None when it did not report them."""
    models = data.get("modelUsage")
    if not isinstance(models, dict) or not models:
        return None
    counts = [_integer(row.get("webSearchRequests")) if isinstance(row, dict) else None
              for row in models.values()]
    return None if None in counts else sum(count for count in counts if count is not None)


@dataclass
class ClaudeRunner:
    lens: Lens
    environ: Mapping[str, str]
    web: bool = False
    _environment: dict[str, str] = field(default_factory=dict, init=False)
    _version: str = field(default="", init=False)
    _executable: str = field(default="", init=False)

    def validate_account(self, task: run.Investigation) -> None:
        if task.lens != self.lens or task.source is None:
            raise ValueError("CLI runner requires its configured lens and captured source")
        if os.name != "posix":
            raise ValueError("CLI runners require POSIX process-group cancellation")
        if task.watchdog_seconds is not None and task.watchdog_seconds <= 0:
            raise ValueError("CLI watchdog must be positive")

    def validate(self, task: run.Investigation) -> None:
        self.validate_account(task)
        limit = task.limits.byte_limit()
        if limit is not None and len(_prompt(task, self.web).encode()) > limit:
            raise ValueError("initial request exceeds the serialized context limit")

    async def preflight(self, task: run.Investigation) -> None:
        self.validate(task)
        await self.preflight_account(task)

    async def preflight_account(self, task: run.Investigation) -> None:
        self.validate_account(task)
        self._environment = environment(self.environ)
        executable = Path(self.lens.executable)
        if (
            not executable.is_absolute()
            or not executable.is_file()
            or not os.access(executable, os.X_OK)
        ):
            raise ValueError("runner executable must be an absolute executable regular file")
        self._executable = str(executable.resolve())
        try:
            with tempfile.TemporaryDirectory(prefix="glovesoff-cli-preflight-") as directory:
                root = Path(directory)
                root.chmod(0o700)
                version = await process.execute(
                    [self._executable, "--version"],
                    cwd=root,
                    environ=self._environment,
                    timeout=15,
                    max_output=65_536,
                )
                match = re.fullmatch(rb"(\d+)\.(\d+)\.(\d+) \(Claude Code\)\s*", version.stdout)
                if version.code or not match or tuple(map(int, match.groups())) < (2, 1, 248):
                    raise ValueError(
                        "Claude Code 2.1.248 or later is required for restricted access"
                    )
                self._version = ".".join(part.decode() for part in match.groups())
                if problem := model_updates.too_old(
                    self.lens.model, tuple(map(int, match.groups()))
                ):
                    raise ValueError(problem)
                auth = await process.execute(
                    [self._executable, *_FLAGS, "auth", "status"],
                    cwd=root,
                    environ=self._environment,
                    timeout=15,
                    max_output=65_536,
                )
                status = json.loads(auth.stdout)
                if (
                    auth.code
                    or not isinstance(status, dict)
                    or status.get("loggedIn") is not True
                    or status.get("authMethod") != "claude.ai"
                ):
                    raise ValueError(
                        "Claude must be logged in through its claude.ai account session"
                    )
        except (process.ProcessError, OSError, UnicodeError, json.JSONDecodeError) as exc:
            raise ValueError(f"subscription preflight failed: {type(exc).__name__}") from exc

    async def investigate(self, task: run.Investigation) -> run.LensResult:
        lens = task.lens
        result = run.LensResult(
            lens=lens.name,
            family=lens.family,
            stance=lens.stance,
            model=lens.model,
            assurance="asserted",
            candidates=(),
            usage=Usage(),
            status="failed",
            purpose=task.purpose,
            requests=None,
            tool_count=None,
            endpoint="",
            transport="claude_cli",
            runner=lens.runner,
            source_access=ACCESS,
            billing="subscription",
            effective_limits=effective_limits(task),
            metadata={
                "cli_version": self._version,
                "read_receipts": "unavailable",
                "web_search": web.ON if self.web else web.OFF,
                "usage_scope": "cli_aggregate",
                "turn_count_scope": "cli_aggregate_not_tool_use_rounds",
                "model_identity": "asserted",
            },
        )

        def finish(**changes: Any) -> run.LensResult:
            return cli_result.finish(task, result, **changes)

        if not self._executable:
            return finish(
                diagnostic="CLI runner was not preflighted", termination="preflight_missing"
            )
        try:
            prompt = _prompt(task, self.web)
            if task.run_dir:
                run.write_private(task.run_dir / f"{lens.name}-prompt.md", prompt)
            run._event(
                task.run_dir,
                lens.name,
                {
                    "event": "seed",
                    "artifact": f"{lens.name}-prompt.md",
                    "source_digest": task.source.fingerprint.tracked_digest
                    if task.source
                    else "",
                    "source_access": ACCESS,
                    "limits": effective_limits(task),
                },
            )
            with tempfile.TemporaryDirectory(prefix="glovesoff-cli-source-") as directory:
                root = Path(directory)
                root.chmod(0o700)
                projection = await run._joined_thread(lambda: _project(task, root))
                if task.run_dir:
                    run.write_private(
                        task.run_dir / f"{lens.name}-source-view.json",
                        json.dumps(projection, indent=2),
                    )
                output = await process.execute(
                    [
                        self._executable,
                        *_FLAGS,
                        "--print",
                        "--permission-mode",
                        "dontAsk",
                        "--tools",
                        _tools(self.web),
                        "--allowedTools",
                        _tools(self.web),
                        "--disallowedTools",
                        "mcp__*",
                        "--no-session-persistence",
                        "--no-chrome",
                        "--output-format",
                        "json",
                        "--model",
                        lens.model,
                        *(["--max-turns", str(lens.max_turns)] if lens.max_turns else []),
                    ],
                    cwd=root,
                    environ=self._environment,
                    stdin=prompt.encode(),
                    timeout=task.watchdog_seconds,
                    max_output=MAX_OUTPUT,
                )
                result = replace(result, metadata={
                    **result.metadata, "exit_code": output.code,
                    "stderr_bytes": len(output.stderr),
                })
                try:
                    data = _envelope(output.stdout)
                except (ValueError, findings.FindingsError) as exc:
                    detail, _ = secrets.redact(output.stderr.decode(errors="replace"))
                    detail = detail.strip()[:1500]
                    raise findings.FindingsError(
                        f"CLI returned no valid result envelope (exit {output.code})"
                        + (f": {detail}" if detail else f": {type(exc).__name__}")
                    ) from exc
                models = data.get("modelUsage", {})
                observed = (
                    sorted(models)
                    if isinstance(models, dict)
                    and all(isinstance(name, str) for name in models)
                    else []
                )
                raw_usage = data.get("usage", {})
                usage = raw_usage if isinstance(raw_usage, dict) else {}
                result = _with_metadata(result, data, observed, usage, output.code)
                await run._joined_thread(lambda: _check_projection(root, projection))
            changes = _final(data, output.code, result, lens)
        except asyncio.CancelledError:
            finish(status="cancelled", termination="cancelled", diagnostic="CLI interrupted")
            raise
        except Exception as exc:
            diagnostic, _ = secrets.redact(str(exc))
            diagnostic = diagnostic[:2000]
            changes = {
                "status": "failed",
                "usable": False,
                "diagnostic": diagnostic,
                "termination": "cli_failed",
            }
        # Artifact failures are fatal. Do not catch one here and retry a partially
        # persisted successful result as though investigation had merely failed.
        return finish(**changes)


def _with_metadata(
    result: run.LensResult,
    data: Mapping[str, Any],
    observed: list[str],
    usage: dict[str, Any],
    exit_code: int,
) -> run.LensResult:
    observed = [secrets.redact(name)[0] for name in observed]
    inputs = [
        _integer(usage.get("input_tokens")),
        _integer(usage.get("cache_read_input_tokens", 0)),
        _integer(usage.get("cache_creation_input_tokens", 0)),
    ]
    return replace(
        result,
        reported_model=observed[0] if len(observed) == 1 else "",
        agent_turns=_integer(data.get("num_turns")),
        usage=Usage(
            prompt_tokens=sum(value for value in inputs if value is not None)
            if all(value is not None for value in inputs)
            else None,
            completion_tokens=_integer(usage.get("output_tokens")),
        ),
        metadata={
            **result.metadata,
            "exit_code": exit_code,
            "result_subtype": secrets.redact(str(data.get("subtype", "unknown")))[0][:200],
            "terminal_reason": secrets.redact(str(data.get("terminal_reason") or ""))[0][:200],
            "stop_reason": secrets.redact(str(data.get("stop_reason") or ""))[0][:200],
            "observed_models": observed,
            **({"observed_web_searches": _searches(data)}
               if result.metadata.get("web_search") == web.ON else {}),
            "permission_denials": len(data.get("permission_denials", []))
            if isinstance(data.get("permission_denials", []), list)
            else None,
        },
    )


def _envelope(raw: bytes) -> dict[str, Any]:
    value = json.loads(raw)
    if not isinstance(value, dict) or value.get("type") != "result":
        raise findings.FindingsError("unexpected CLI result envelope")
    return value


def _final(
    data: dict[str, Any],
    exit_code: int,
    result: run.LensResult,
    lens: Lens,
) -> dict[str, Any]:
    if exit_code or data.get("is_error") is not False or data.get("subtype") != "success":
        return {"diagnostic": "CLI did not complete successfully", "termination": "cli_error"}
    observed = result.metadata.get("observed_models", [])
    if any(infer_family(name) != "anthropic" for name in observed):
        raise findings.FindingsError("CLI reported an unexpected model family")
    if lens.model.startswith("claude-") and lens.model not in observed:
        return {
            "diagnostic": "CLI did not report the requested exact model",
            "termination": "model_mismatch",
        }
    content = data.get("structured_output", data.get("result"))
    text = json.dumps(content) if isinstance(content, dict) else content
    if not isinstance(text, str):
        raise findings.FindingsError("CLI returned no structured final")
    clean, _ = secrets.redact(text)
    answer = evidence.parse_answer(clean) if result.purpose == "recruitment" else None
    parsed = [] if answer else findings.parse_candidates(clean)
    candidates = tuple(
        run._stamp(
            candidate,
            lens=lens.name,
            stance=lens.stance,
            family=lens.family,
            model=lens.model,
            assurance="asserted",
        )
        for candidate in parsed
    )
    denied = data.get("permission_denials", [])
    if not isinstance(denied, list):
        raise findings.FindingsError("invalid CLI permission-denial metadata")
    # num_turns is an aggregate counter; the CLI's max_turns limits tool-use rounds.
    # Use explicit termination metadata instead of comparing different measurements.
    limited = (
        bool(denied)
        or data.get("terminal_reason") not in (None, "completed")
        or data.get("stop_reason") not in (None, "end_turn", "stop_sequence")
    )
    return {
        "candidates": candidates,
        "answer": answer,
        "status": "limited" if limited else "completed",
        "usable": True,
        "termination": "cli_limit_or_refusal" if limited else "structured_final",
        "diagnostic": "CLI reported a limit or tool refusal" if limited else "",
    }
