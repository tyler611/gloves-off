"""Meta Muse Code subscription investigations; reviews only, never builds."""

from __future__ import annotations

import asyncio
import json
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
    muse_events,
    process,
    prompts,
    run,
)
from glovesoff import muse_isolation as isolation
from glovesoff import secrets as redaction
from glovesoff.registry import Lens
from glovesoff.transport import Usage

ACCESS = "captured_repository_muse"
# The stream echoes the prompt twice and each file read twice; the cap stays fixed.
MAX_OUTPUT = 8_388_608
USAGE_TIMEOUT = 30
INPUT_SCOPE = (
    "vendor base instructions, bundled skill summaries and memory guidance are added by the "
    "CLI; no operator settings, rules, skills, MCP servers or memories are loaded"
)
LIMITATION = (
    "Valid structured final; Muse tool results are observations, not exact read receipts. "
    "Source coverage, complete refusal reporting and live meta-provider enforcement "
    "remain unverified."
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


def _prompt(task: run.Investigation) -> str:
    return prompts.build_lens_prompt(
        task.lens.stance, task.context_text, access=ACCESS, purpose=task.purpose
    )


class IdentityChanged(Exception):
    """The executable, its launcher selection or the credential changed. Fixed text only."""


@dataclass
class MuseRunner:
    lens: Lens
    environ: Mapping[str, str]
    _environment: dict[str, str] = field(default_factory=dict, init=False)
    _executable: isolation.Executable | None = field(default=None, init=False)
    _digest: str = field(default="", init=False)
    _version: tuple[str, str] = field(default=("", ""), init=False)
    _subscription: dict[str, Any] = field(default_factory=dict, init=False)

    def validate(self, task: run.Investigation) -> None:
        if task.lens != self.lens or task.source is None:
            raise ValueError("Muse requires its configured lens and captured source")
        if self.lens.transport != "muse_cli" or self.lens.max_turns is not None:
            raise ValueError("Muse requires muse_cli transport and no round limit")
        try:
            config.check_runner_spec(
                self.lens.runner,
                {
                    "adapter": "muse",
                    "model": self.lens.model,
                    "executable": self.lens.executable,
                    **({} if self.lens.effort is None else {"effort": self.lens.effort}),
                },
            )
        except config.ConfigError as exc:
            raise ValueError(str(exc)) from exc
        if task.watchdog_seconds is not None and task.watchdog_seconds <= 0:
            raise ValueError("Muse requires a positive watchdog")
        limit = task.limits.byte_limit()
        if limit is not None and len(_prompt(task).encode()) > limit:
            raise ValueError("initial request exceeds the serialized context limit")
        isolation.environment(self.environ)

    async def _check_subscription(self, binary: Path, env: Mapping[str, str]) -> dict[str, Any]:
        """`muse usage --json` as the operator: no model turn, credential never read here."""
        with tempfile.TemporaryDirectory(
                prefix="glovesoff-muse-usage-", dir=env["TMPDIR"]) as t:
            output = await process.execute(
                [str(binary), "usage", "--json"],
                cwd=Path(t),
                environ=isolation.operator_environment(env),
                timeout=USAGE_TIMEOUT,
                max_output=65_536,
            )
        return isolation.subscription(output)

    async def preflight(self, task: run.Investigation) -> None:
        self._executable, self._digest, self._version = None, "", ("", "")
        self._environment, self._subscription = {}, {}
        self.validate(task)
        env = isolation.environment(self.environ)
        try:
            executable = isolation.resolve(self.lens.executable)
            # Hash before `--version`, so every later check binds the program that reported it.
            digest = await run._joined_thread(
                lambda: process.executable_digest(executable.binary)
            )
            with tempfile.TemporaryDirectory(
                prefix="glovesoff-muse-preflight-", dir=env["TMPDIR"]
            ) as t:
                output = await process.execute(
                    [str(executable.binary), "--version"],
                    cwd=Path(t),
                    environ={"HOME": t, "TMPDIR": t, "PATH": "/usr/bin:/bin",
                             "LANG": "en_US.UTF-8"},
                    timeout=15,
                    max_output=4096,
                )
            version = isolation.version(output)
            isolation.auth_metadata(isolation.config_dir(env))
            subscription = await self._check_subscription(executable.binary, env)
        except (OSError, process.ProcessError) as exc:
            raise ValueError(f"Muse local preflight failed: {type(exc).__name__}") from exc
        self._executable, self._digest, self._version = executable, digest, version
        self._environment, self._subscription = env, subscription

    async def _check_identity(self, auth: isolation.AuthMetadata | None = None) -> None:
        executable = self._executable
        assert executable is not None
        try:
            current = isolation.resolve(self.lens.executable)
            digest = await run._joined_thread(
                lambda: process.executable_digest(executable.binary)
            )
            same_auth = auth is None or isolation.auth_metadata(
                isolation.config_dir(self._environment)
            ) == auth
        except (OSError, ValueError) as exc:
            raise IdentityChanged("Muse executable, launcher selection or credential changed") \
                from exc
        if current != executable or digest != self._digest or not same_auth:
            raise IdentityChanged("Muse executable, launcher selection or credential changed")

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
            transport="muse_cli",
            runner=lens.runner,
            source_access=ACCESS,
            billing="subscription",
            effective_limits=effective_limits(task),
            metadata={
                "cli_version": self._version[0],
                "cli_build": self._version[1],
                "minimum_cli_version": isolation.MINIMUM_VERSION,
                "measured_model": isolation.MEASURED_MODEL,
                # Requested, like the model; the vendor does not attest what it applied.
                "reasoning_effort": lens.effort,
                "reasoning_effort_source": "configured" if lens.effort else "cli_default",
                "contributor_mode": "off",
                "subscription_check": dict(self._subscription),
                "read_receipts": "unavailable",
                "model_identity": "requested_not_attested",
                "usage_scope": "vendor run.usage aggregate, labelled with the configured model",
                "operator_context": INPUT_SCOPE,
                "live_enforcement": "unverified; offline controls only",
                "launcher_bypassed": bool(self._executable and self._executable.launcher),
                "read_target_source": "session-log tool-call arguments, matched by call",
                "session_log": "private root only; deleted with it",
            },
        )

        def finish(**changes: Any) -> run.LensResult:
            return cli_result.finish(task, result, **changes)

        if self._executable is None:
            return finish(
                termination="preflight_missing", diagnostic="Muse runner was not preflighted"
            )
        stage = "validation"
        try:
            self.validate(task)
            executable, env = self._executable, self._environment
            stage = "pre_call_identity"
            await self._check_identity()
            # Checked again immediately before each dispatch: the allowance can lapse
            # between preflight and a later follow-up. Refusal leaves nothing dispatched.
            stage = "subscription"
            subscription = await self._check_subscription(executable.binary, env)
            result = replace(
                result, metadata={**result.metadata, "subscription_check": subscription}
            )
            # After the check: the vendor may refresh the credential while answering it.
            auth = isolation.auth_metadata(isolation.config_dir(env))
            stage = "prompt"
            prompt = _prompt(task)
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
                    "operator_context": INPUT_SCOPE,
                },
            )
            with tempfile.TemporaryDirectory(
                prefix="glovesoff-muse-source-", dir=env["TMPDIR"]
            ) as t:
                root = Path(t).resolve()
                stage = "projection"
                home, work, child_env, prefix = isolation.prepare(root, executable.binary, auth)
                prompt_file = home / "prompt.md"
                run.write_private(prompt_file, prompt)
                projection = await run._joined_thread(lambda: cli_source._project(task, work))
                await run._joined_thread(lambda: cli_source._index(work, projection))
                if task.run_dir:
                    run.write_private(
                        task.run_dir / f"{lens.name}-source-view.json",
                        json.dumps(projection, indent=2),
                    )
                stage = "pre_launch_identity"
                await self._check_identity(auth)
                stage = "vendor_process"
                output = await process.execute(
                    isolation.command(prefix, lens.model, lens.effort, prompt_file),
                    cwd=work,
                    environ=child_env,
                    stdin=b"",
                    timeout=task.watchdog_seconds,
                    max_output=MAX_OUTPUT,
                )
                stage = "session_log"
                batches, log_errors = muse_events.session_calls(
                    await run._joined_thread(lambda: isolation.session_log(home))
                )
                stage = "event_parse"
                observed = muse_events.parse(output.stdout, work, lens.model, prompt, batches)
                if log_errors:
                    observed = replace(observed, final="", errors=tuple(
                        sorted({*observed.errors, *log_errors})
                    ))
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
                        "observed_tool_calls": observed.tool_calls,
                        "observed_tool_errors": observed.tool_errors,
                        "refused_tools": list(observed.refused_tools),
                        "refused_tool_calls": observed.refused_tool_calls,
                        "unexpected": list(observed.unexpected),
                        "stream_errors": list(observed.errors),
                        "vendor_terminal_status": observed.terminal_status,
                        "model_attempt_failures": observed.model_attempt_failures,
                        "run_allowance": observed.run_allowance,
                        "reported_models": list(observed.reported_models),
                        "vendor_token_counters": observed.counters,
                    },
                )
                stage = "post_call_projection"
                await run._joined_thread(lambda: cli_source._check_projection(work, projection))
                stage = "post_call_identity"
                await self._check_identity(auth)
                stage = "cleanup"
            if output.code or observed.errors:
                result = replace(result, metadata={
                    **result.metadata, "failure_stage": "vendor_stream",
                })
                changes: dict[str, Any] = {
                    "termination": "cli_error",
                    "diagnostic": "Muse stream incomplete/failed; derived errors retained.",
                }
            else:
                stage = "final_validation"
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
                    )
                    + (
                        f" The vendor refused {observed.refused_tool_calls} call(s) to "
                        "undeclared tools."
                        if observed.refused_tool_calls
                        else ""
                    ),
                }
        except asyncio.CancelledError:
            result = replace(result, metadata={**result.metadata, "failure_stage": stage})
            finish(status="cancelled", termination="cancelled", diagnostic="Muse interrupted")
            raise
        except Exception as exc:
            result = replace(result, metadata={**result.metadata, "failure_stage": stage})
            fixed = isinstance(exc, IdentityChanged | isolation.SubscriptionRefused)
            detail = str(exc) if fixed else process.failure_detail(exc)
            changes = {
                "status": "failed",
                "usable": False,
                "termination": "cli_failed",
                "diagnostic": f"Muse investigation failed at {stage}: {detail}",
            }
        # Persistence failures must escape; never retry a partially saved successful final.
        return finish(**changes)
