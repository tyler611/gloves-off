"""Gemini subscription investigations through the measured Antigravity CLI."""

from __future__ import annotations

import asyncio
import json
import os
import tempfile
from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

from glovesoff import (
    agy_events,
    cli_result,
    cli_source,
    config,
    evidence,
    findings,
    process,
    prompts,
    run,
    web,
)
from glovesoff import agy_isolation as isolation
from glovesoff import secrets as redaction
from glovesoff.registry import Lens
from glovesoff.transport import Usage

ACCESS = "captured_repository_agy"
MAX_OUTPUT = 2_097_152
LIMITATION = (
    "Valid structured final; native completions are observations, not exact read receipts. "
    "Source coverage and complete refusal reporting remain unverified."
)


def effective_limits(task: run.Investigation) -> dict[str, Any]:
    return {
        "watchdog_seconds": task.watchdog_seconds,
        "output_bytes": MAX_OUTPUT,
        "initial_context_bytes": task.limits.byte_limit(),
        "initial_context_scope": "Gloves Off prompt only; excludes vendor-added context",
        "tool_use_rounds": None,
        "tool_use_rounds_enforcement": "unavailable",
        "completion_tokens": None,
        "api_requests": None,
        "tool_calls": None,
        "tool_bytes": None,
        "conversation_context_bytes": None,
    }


def _prompt(task: run.Investigation, web: bool = False) -> str:
    return prompts.build_lens_prompt(
        task.lens.stance, task.context_text, access=ACCESS, purpose=task.purpose, web=web
    )


@dataclass
class AgyRunner:
    lens: Lens
    environ: Mapping[str, str]
    web: bool = False
    _environment: dict[str, str] = field(default_factory=dict, init=False)
    _binary: Path | None = field(default=None, init=False)
    _digest: str = field(default="", init=False)
    _version: str = field(default="", init=False)
    _auth: isolation.AuthMetadata | None = field(default=None, init=False)

    def validate(self, task: run.Investigation) -> None:
        if task.lens != self.lens or task.source is None:
            raise ValueError("AGY requires its configured lens and captured source")
        if self.lens.max_turns is not None:
            raise ValueError("AGY requires no round limit")
        try:
            config.check_runner_spec(
                self.lens.runner,
                {
                    "adapter": "agy",
                    "model": self.lens.model,
                    "executable": self.lens.executable,
                },
            )
        except config.ConfigError as exc:
            raise ValueError(str(exc)) from exc
        if task.watchdog_seconds is not None and task.watchdog_seconds <= 0:
            raise ValueError("AGY requires a positive watchdog")
        limit = task.limits.byte_limit()
        if limit is not None and len(_prompt(task, self.web).encode()) > limit:
            raise ValueError("initial request exceeds the serialized context limit")
        isolation.environment(self.environ)

    async def preflight(self, task: run.Investigation) -> None:
        self.validate(task)
        env = isolation.environment(self.environ)
        binary = Path(self.lens.executable)
        if not binary.is_absolute() or not binary.is_file() or not os.access(binary, os.X_OK):
            raise ValueError("AGY requires an absolute executable file")
        binary = binary.resolve()
        try:
            auth = isolation.auth_metadata(Path(env["HOME"]))
            digest = await run._joined_thread(lambda: process.executable_digest(binary))
            with tempfile.TemporaryDirectory(
                prefix="glovesoff-agy-preflight-", dir=env["TMPDIR"]
            ) as t:
                root = Path(t).resolve()
                _home, work, child_env, prefix = isolation.prepare(
                    root, binary, auth, account_network=False
                )
                output = await process.execute(
                    [*prefix, "--version"],
                    cwd=work,
                    environ=child_env,
                    stdin=b"",
                    timeout=15,
                    max_output=4096,
                )
                version = process.minimum_version(output, isolation.MINIMUM_VERSION, name="AGY")
            if isolation.auth_metadata(Path(env["HOME"])) != auth:
                raise ValueError("AGY OAuth metadata changed during preflight")
        except (OSError, process.ProcessError) as exc:
            raise ValueError(f"AGY local preflight failed: {type(exc).__name__}") from exc
        # The digest recheck around dispatch keeps this the version that actually runs.
        self._binary, self._auth, self._digest, self._environment = binary, auth, digest, env
        self._version = version

    async def _check_identity(self) -> None:
        binary = self._binary
        assert binary is not None
        if (
            isolation.auth_metadata(Path(self._environment["HOME"])) != self._auth
            or await run._joined_thread(lambda: process.executable_digest(binary))
            != self._digest
        ):
            raise ValueError("AGY executable or OAuth metadata changed")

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
            transport="agy_cli",
            runner=lens.runner,
            source_access=ACCESS,
            billing="subscription",
            effective_limits=effective_limits(task),
            metadata={
                "cli_version": self._version,
                "minimum_cli_version": isolation.MINIMUM_VERSION,
                "measured_model": isolation.MEASURED_MODEL,
                "read_receipts": "unavailable",
                "web_search": web.ON if self.web else web.OFF,
                "model_identity": "requested_not_attested",
                "usage_scope": "vendor terminal; helper and cache semantics unverified",
                "vendor_helpers": "Gemini Flash Lite observed in installed mock requests",
                "user_turns_scope": "one supplied user message; not model/tool rounds",
                "auth_preflight": "file or keychain metadata only; vendor checks at dispatch",
            },
        )

        def finish(**changes: Any) -> run.LensResult:
            return cli_result.finish(task, result, **changes)

        if self._binary is None or self._auth is None:
            return finish(
                termination="preflight_missing", diagnostic="AGY runner was not preflighted"
            )
        stage = "validation"
        try:
            self.validate(task)
            binary, auth, env = self._binary, self._auth, self._environment
            stage = "pre_call_identity"
            await self._check_identity()
            stage = "prompt"
            prompt = _prompt(task, self.web)
            if task.run_dir:
                run.write_private(task.run_dir / f"{lens.name}-prompt.md", prompt)
            run._event(
                task.run_dir,
                lens.name,
                {
                    "event": "seed",
                    "artifact": f"{lens.name}-prompt.md",
                    "source_access": ACCESS,
                    "limits": effective_limits(task),
                },
            )
            with tempfile.TemporaryDirectory(
                prefix="glovesoff-agy-source-", dir=env["TMPDIR"]
            ) as t:
                root = Path(t).resolve()
                stage = "projection"
                home, work, child_env, prefix = isolation.prepare(
                    root, binary, auth, web=self.web
                )
                projection = await run._joined_thread(lambda: cli_source._project(task, work))
                await run._joined_thread(lambda: cli_source._index(work, projection))
                if task.run_dir:
                    run.write_private(
                        task.run_dir / f"{lens.name}-source-view.json",
                        json.dumps(projection, indent=2),
                    )
                # AGY 1.2.2 schema mode triggered extra user turns in native controls.
                # Request JSON in the prompt; validate once with the shared host parsers.
                stage = "vendor_process"
                output = await process.execute(
                    [
                        *prefix,
                        "--add-dir",
                        str(work),
                        "--log-file",
                        str(home / "vendor.log"),
                        "--agent",
                        isolation.AGENT,
                        "--model",
                        lens.model,
                        "--disable-slash-commands",
                        "--input-format",
                        "stream-json",
                        "--output-format",
                        "stream-json",
                    ],
                    cwd=work,
                    environ=child_env,
                    stdin=(
                        json.dumps({"event": "user", "message": {"content": prompt}}) + "\n"
                    ).encode(),
                    timeout=task.watchdog_seconds,
                    max_output=MAX_OUTPUT,
                )
                stage = "event_parse"
                observed = agy_events.parse(output.stdout, work, lens.model, web=self.web)
                result = replace(
                    result,
                    usage=observed.usage,
                    metadata={
                        **result.metadata,
                        "exit_code": output.code,
                        "stderr_bytes": len(output.stderr),
                        "stderr_codes": list(
                            agy_events.diagnostic_codes(output.stderr.decode(errors="replace"))
                        ),
                        "observed_reads": list(observed.reads),
                        "observed_web_searches": observed.web_searches,
                        "observed_tool_errors": observed.tool_errors,
                        "observed_tool_steps": observed.tool_steps,
                        "stream_errors": list(observed.errors),
                        "vendor_terminal_status": observed.terminal_status,
                        "observed_error_steps": observed.error_steps,
                        "observed_denied_actions": observed.denied_actions,
                        "unexpected_tools": list(observed.unexpected_tools),
                        "vendor_token_counters": observed.counters,
                    },
                )
                result = replace(result, metadata={
                    **result.metadata,
                    "vendor_log": await run._joined_thread(
                        lambda: agy_events.log_diagnostics(home / "vendor.log")
                    ),
                })
                stage = "post_call_projection"
                await run._joined_thread(lambda: cli_source._check_projection(work, projection))
                stage = "post_call_identity"
                await self._check_identity()
                stage = "cleanup"
            if output.code or observed.errors:
                result = replace(result, metadata={
                    **result.metadata, "failure_stage": "vendor_stream",
                })
                changes: dict[str, Any] = {
                    "termination": "cli_error",
                    "diagnostic": "AGY stream incomplete/failed; derived errors retained.",
                }
            else:
                stage = "final_validation"
                result = replace(
                    result,
                    metadata={
                        **result.metadata,
                        "final_has_fence": observed.final.strip().startswith("```"),
                    },
                )
                clean, _ = redaction.redact(agy_events.final_json(observed.final))
                answer = evidence.parse_answer(clean) if task.purpose == "recruitment" else None
                candidates = [] if answer else findings.parse_candidates(clean)
                changes = {
                    "candidates": tuple(
                        run._stamp(
                            c,
                            lens=lens.name,
                            family=lens.family,
                            stance=lens.stance,
                            model=lens.model,
                            assurance="asserted",
                        )
                        for c in candidates
                    ),
                    "answer": answer,
                    "status": "limited",
                    "usable": True,
                    "termination": "cli_receipts_unavailable",
                    "diagnostic": LIMITATION
                    + (
                        f" Observed {observed.tool_errors} tool error(s)."
                        if observed.tool_errors
                        else ""
                    ),
                }
        except asyncio.CancelledError:
            result = replace(result, metadata={**result.metadata, "failure_stage": stage})
            finish(status="cancelled", termination="cancelled", diagnostic="AGY interrupted")
            raise
        except Exception as exc:
            result = replace(result, metadata={**result.metadata, "failure_stage": stage})
            changes = {
                "status": "failed",
                "usable": False,
                "termination": "cli_failed",
                "diagnostic": (
                    f"AGY investigation failed at {stage}: {process.failure_detail(exc)}"
                ),
            }
        # Persistence failures must escape; never retry a partially saved successful final.
        return finish(**changes)
