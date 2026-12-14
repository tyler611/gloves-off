"""Opt-in ChatGPT subscription investigations under a measured Codex CLI boundary."""

from __future__ import annotations

import asyncio
import json
import os
import sys
import tempfile
from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

from glovesoff import (
    cli_result,
    cli_source,
    codex_events,
    config,
    evidence,
    findings,
    process,
    prompts,
    run,
    web,
)
from glovesoff import secrets as redaction
from glovesoff.registry import Lens
from glovesoff.transport import Usage

ACCESS = "captured_repository_codex"
# Latest release whose installed native controls passed. Newer releases run unmeasured;
# raise this after those controls pass on one (docs/reviewer-runners.md).
MINIMUM_VERSION = "0.159.1"
MAX_OUTPUT = 2_097_152
_ENV = frozenset({"HOME", "CODEX_HOME", "PATH", "TMPDIR", "LANG", "LC_ALL"})
_HOST_RUNTIME = frozenset(
    {
        # Desktop launcher metadata. It is discarded, never passed to a child.
        "CODEX_APPLY_PATCH_PRESERVE_LINE_ENDINGS",
        "CODEX_APP_RUNTIME_CLI_PATH",
        "CODEX_APP_RUNTIME_GIT_PATH",
        "CODEX_APP_TOOLS_PIPE_PATH",
        "CODEX_INTERNAL_ORIGINATOR_OVERRIDE",
        "CODEX_MCP_NODE_PATH",
        "CODEX_MCP_PARENT_BINDING",
        "CODEX_MCP_PARENT_PID",
        "CODEX_SAGE_BACKFILL_TRACKER_TAB_REUSE",
        "CODEX_TASK_WORKSPACE_VERIFYING_IDENTITY",
        "CODEX_TECTONIC_PATH",
        "CODEX_TOOL_CALL_ID",
        "CODEX_CI",
        "CODEX_PERMISSION_PROFILE",
        "CODEX_SANDBOX",
        "CODEX_SANDBOX_NETWORK_DISABLED",
        "CODEX_SESSION_ID",
        "CODEX_THREAD_ID",
        "CODEX_VERSION",
    }
)
# Session metadata from Claude Code's Codex companion plugin, not provider or credential
# settings. Exact case with the trailing underscore; like _HOST_RUNTIME, never forwarded.
_HOST_RUNTIME_PREFIX = "CODEX_COMPANION_"
_DISABLED = (
    "apps",
    "plugins",
    "remote_plugin",
    "hooks",
    "memories",
    "multi_agent",
    "goals",
    "browser_use",
    "browser_use_external",
    "computer_use",
    "image_generation",
    "shell_snapshot",
    "skill_mcp_dependency_install",
    "skill_search",
    "tool_suggest",
    "workspace_dependencies",
    "in_app_browser",
    "view_image",
    "unbounded_connection_retries",
)
INPUT_SCOPE = "vendor-managed global operator guidance and skill descriptions may be included"
LIMITATION = (
    "Structured final received; native read and refusal receipts are unavailable. "
    "Source inspection and clean investigation completion are unverified."
)


def _host_runtime(name: str) -> bool:
    return name in _HOST_RUNTIME or name.startswith(_HOST_RUNTIME_PREFIX)


def environment(environ: Mapping[str, str]) -> dict[str, str]:
    if any(
        value
        and (
            name.upper().startswith(("OPENAI_", "AZURE_OPENAI_"))
            or (
                name.upper().startswith("CODEX_")
                and name != "CODEX_HOME"
                and not _host_runtime(name)
            )
            or name.upper() == "CHATGPT_BASE_URL"
        )
        for name, value in environ.items()
    ):
        raise ValueError("Codex subscription runner refuses authentication/provider overrides")
    for name in ("HOME", "TMPDIR", "CODEX_HOME"):
        value = environ.get(name)
        if name == "CODEX_HOME" and not value:
            continue
        if (
            not value
            or not Path(value).is_absolute()
            or not Path(value).is_dir()
            or any(char in value for char in "\x00\n\r")
        ):
            raise ValueError(f"Codex runner requires existing absolute {name}")
    return {name: value for name, value in environ.items() if name in _ENV}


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


def command(
    executable: str, model: str, root: Path, effort: str | None = None, *,
    web: bool = False,
) -> list[str]:
    """Fixed vendor controls; the reviewed project cannot supply flags or settings."""
    profile = (
        '{filesystem={":root"="deny",":minimal"="read",'
        + json.dumps(str(root))
        + '="read"},network={enabled=false}}'
    )
    settings = (
        'model_provider="openai"',
        'approval_policy="never"',
        "project_doc_max_bytes=0",
        # `cached` answers from OpenAI's own index and never fetches a page live, so source
        # cannot make a reviewer contact an address of its choosing. Commands stay offline.
        'web_search="cached"' if web else 'web_search="disabled"',
        "agents.enabled=false",
        # Codex sends usage metrics to OpenAI by default, and `--ignore-user-config` would
        # drop an operator's own opt-out.
        "analytics.enabled=false",
        "allow_login_shell=false",
        "include_environment_context=false",
        'default_permissions="glovesoff_capture"',
        "permissions.glovesoff_capture=" + profile,
        "model_catalog_json=" + json.dumps(str(root / "models.json")),
        # Operator-validated effort only; without one the catalog default applies.
        *(() if effort is None else ("model_reasoning_effort=" + json.dumps(effort),)),
    )
    args = [
        executable,
        "exec",
        "--ignore-user-config",
        "--ignore-rules",
        "--strict-config",
        "--ephemeral",
        "--skip-git-repo-check",
        "--json",
        "--color",
        "never",
        "--model",
        model,
        "--output-schema",
        str(root / "result-schema.json"),
    ]
    for setting in settings:
        args.extend(("-c", setting))
    for feature in _DISABLED:
        args.extend(("--disable", feature))
    return [*args, "-"]


# A catalog default is recorded only as one of these names, never as other vendor text.
_LEVELS = ("none", "minimal", "low", "medium", "high", "xhigh", "max", "ultra")


def _reasoning(
    entry: Mapping[str, Any], configured: str | None, source: str
) -> tuple[str | None, str]:
    """The effort a run requests and its source; refuse one the catalog model lacks."""
    if configured is None:
        default = entry.get("default_reasoning_level")
        return (default if isinstance(default, str) and default in _LEVELS else None,
                "catalog_default")
    levels = entry.get("supported_reasoning_levels")
    if not isinstance(levels, list) or not any(
        isinstance(level, dict) and level.get("effort") == configured for level in levels
    ):
        raise ValueError(
            f"configured Codex reasoning effort is absent from the {source} catalog"
        )
    return configured, "configured"


# CATALOG_BYTES bounds both catalog reads. The refreshed read may reach the vendor, so it
# gets more time than the bundled read's 15 seconds. Any failure or malformed reply refuses.
CATALOG_TIMEOUT = 30
CATALOG_BYTES = 4_194_304
# The refresh cannot ignore user config, so the provider is pinned as it is for `exec`.
REFRESH = ("debug", "models", "-c", 'model_provider="openai"')


def _catalog(output: process.Output) -> dict[str, Any] | None:
    """A catalog with a model list, or None when the command or its JSON is unusable."""
    if output.code:
        return None
    data = json.loads(output.stdout)
    usable = isinstance(data, dict) and isinstance(data.get("models"), list)
    return data if usable else None


def _entry(data: Mapping[str, Any] | None, model: str) -> dict[str, Any] | None:
    """The model's single entry; refuse an ambiguous catalog rather than pick one."""
    found = [
        item for item in (data or {}).get("models", ())
        if isinstance(item, dict) and item.get("slug") == model
    ]
    if len(found) > 1:
        raise ValueError("requested Codex model appears more than once in its catalog")
    return found[0] if found else None


def _prompt(task: run.Investigation, web: bool = False) -> str:
    return prompts.build_lens_prompt(
        task.lens.stance, task.context_text, access=ACCESS, purpose=task.purpose, web=web
    )


class ExecutableChanged(Exception):
    """The preflighted executable's bytes changed. Messages are fixed text from this module."""


@dataclass
class CodexRunner:
    lens: Lens
    environ: Mapping[str, str]
    web: bool = False
    _environment: dict[str, str] = field(default_factory=dict, init=False)
    _executable: str = field(default="", init=False)
    _catalog: str = field(default="", init=False)
    _version: str = field(default="", init=False)
    _digest: str = field(default="", init=False)
    _effort: tuple[str | None, str | None] = field(default=(None, None), init=False)
    _catalog_source: str | None = field(default=None, init=False)

    def validate(self, task: run.Investigation) -> None:
        if task.lens != self.lens or task.source is None:
            raise ValueError("Codex runner requires its configured lens and captured source")
        if sys.platform != "darwin":
            raise ValueError("Codex captured-source runner currently supports macOS only")
        if task.lens.transport != "codex_cli" or task.lens.max_turns is not None:
            raise ValueError("Codex runner requires codex_cli transport and no max_turns")
        config.check_runner_spec(
            task.lens.runner,
            {
                "adapter": "codex",
                "model": task.lens.model,
                "executable": task.lens.executable,
                **({} if task.lens.effort is None else {"effort": task.lens.effort}),
            },
        )
        if task.watchdog_seconds is not None and task.watchdog_seconds <= 0:
            raise ValueError("Codex watchdog must be positive")
        limit = task.limits.byte_limit()
        if limit is not None and len(_prompt(task, self.web).encode()) > limit:
            raise ValueError("initial request exceeds the serialized context limit")

    async def preflight(self, task: run.Investigation) -> None:
        self._executable, self._catalog, self._environment = "", "", {}
        self._version, self._digest, self._effort = "", "", (None, None)
        self._catalog_source = None
        self.validate(task)
        env = environment(self.environ)
        executable = Path(self.lens.executable)
        if not executable.is_file() or not os.access(executable, os.X_OK):
            raise ValueError("runner executable must be an absolute executable regular file")
        resolved = str(executable.resolve())
        try:
            # Hash before `--version`, so every later check binds the program that reported it.
            digest = await run._joined_thread(
                lambda: process.executable_digest(Path(resolved))
            )
            with tempfile.TemporaryDirectory(
                prefix="glovesoff-codex-preflight-", dir=env["TMPDIR"]
            ) as directory:
                root = Path(directory)
                root.chmod(0o700)
                version = await process.execute(
                    [resolved, "--version"],
                    cwd=root,
                    environ=env,
                    timeout=15,
                    max_output=65_536,
                )
                observed = process.minimum_version(
                    version, MINIMUM_VERSION, name="Codex", prefix=b"codex-cli "
                )
                auth = await process.execute(
                    [resolved, "login", "status"],
                    cwd=root,
                    environ=env,
                    timeout=15,
                    max_output=65_536,
                )
                if auth.code or b"Logged in using ChatGPT" not in auth.stdout + auth.stderr:
                    raise ValueError(
                        "Codex must be logged in using its ChatGPT account session"
                    )
                bundled = await process.execute(
                    [resolved, "debug", "models", "--bundled"],
                    cwd=root,
                    environ=env,
                    timeout=15,
                    max_output=CATALOG_BYTES,
                )
                data = _catalog(bundled)
                entry = _entry(data, self.lens.model)
                catalog_source = "bundled"
                if entry is None:
                    if data is None:
                        raise ValueError(
                            "requested Codex model is absent from the bundled catalog"
                        )
                    # Only a model the binary does not ship asks the vendor's catalog. Same
                    # executable, environment allowlist and private directory; no
                    # credential is copied and the account session stays the vendor's.
                    refreshed = await process.execute(
                        [resolved, *REFRESH],
                        cwd=root,
                        environ=env,
                        timeout=CATALOG_TIMEOUT,
                        max_output=CATALOG_BYTES,
                    )
                    data = _catalog(refreshed)
                    entry = _entry(data, self.lens.model)
                    catalog_source = "refreshed"
                    if entry is None:
                        raise ValueError(
                            "requested Codex model is absent from the bundled and "
                            "refreshed catalogs"
                        )
                effort, source = _reasoning(entry, self.lens.effort, catalog_source)
                # The child gets the catalog that supplied the model, which contains it.
                saved_catalog = json.dumps(data)
        except (
            process.ProcessError,
            OSError,
            json.JSONDecodeError,
            UnicodeError,
            RecursionError,
        ) as exc:
            # Auth and vendor diagnostics may contain account data: retain no raw text.
            raise ValueError(
                f"Codex subscription preflight failed: {type(exc).__name__}"
            ) from exc
        self._executable, self._catalog, self._environment = resolved, saved_catalog, env
        self._version, self._digest, self._effort = observed, digest, (effort, source)
        self._catalog_source = catalog_source

    async def _check_executable(self, message: str) -> None:
        executable = Path(self._executable)
        digest = await run._joined_thread(lambda: process.executable_digest(executable))
        if digest != self._digest:
            raise ExecutableChanged(message)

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
            requests=None,
            tool_count=None,
            endpoint="",
            transport="codex_cli",
            runner=lens.runner,
            source_access=ACCESS,
            billing="subscription",
            purpose=task.purpose,
            effective_limits=effective_limits(task),
            metadata={
                "cli_version": self._version,
                "minimum_cli_version": MINIMUM_VERSION,
                # Requested, like the model; the vendor does not attest what it applied.
                "reasoning_effort": self._effort[0],
                "reasoning_effort_source": self._effort[1],
                # Which Codex catalog supplied the model entry: bundled or refreshed.
                "model_catalog_source": self._catalog_source,
                "read_receipts": "unavailable",
                "web_search": web.ON if self.web else web.OFF,
                "permission_denials": None,
                "tool_refusal_receipts": "unavailable",
                "usage_scope": "cli_turn_aggregate",
                "model_identity": "requested_not_attested",
                "operator_context": INPUT_SCOPE,
                "completion_scope": "vendor_terminal_only",
                "final_selection": "last_completed_agent_message_before_terminal",
            },
        )

        def finish(**changes: Any) -> run.LensResult:
            return cli_result.finish(task, result, **changes)

        if not self._executable:
            return finish(
                diagnostic="Codex runner was not preflighted", termination="preflight_missing"
            )
        try:
            self.validate(task)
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
                    "operator_context": INPUT_SCOPE,
                },
            )
            with tempfile.TemporaryDirectory(
                prefix="glovesoff-codex-source-", dir=self._environment["TMPDIR"]
            ) as directory:
                root = Path(directory)
                root.chmod(0o700)
                projection = await run._joined_thread(lambda: cli_source._project(task, root))
                if task.run_dir:
                    run.write_private(
                        task.run_dir / f"{lens.name}-source-view.json",
                        json.dumps(projection, indent=2),
                    )
                run.write_private(root / "models.json", self._catalog)
                run.write_private(
                    root / "result-schema.json", json.dumps(codex_events.schema(task.purpose))
                )
                await self._check_executable("executable changed after preflight")
                output = await process.execute(
                    command(self._executable, lens.model, root, lens.effort, web=self.web),
                    cwd=root,
                    environ=self._environment,
                    stdin=prompt.encode(),
                    timeout=task.watchdog_seconds,
                    max_output=MAX_OUTPUT,
                )
                observed = codex_events.parse(output.stdout, web=self.web)
                result = replace(
                    result,
                    usage=observed.usage,
                    metadata={
                        **result.metadata,
                        "exit_code": output.code,
                        "stderr_bytes": len(output.stderr),
                        "observed_completed_commands": observed.observed_commands,
                        "observed_failed_command_exit_codes": list(
                            observed.failed_command_exit_codes
                        ),
                        "observed_web_searches": observed.web_searches,
                        "observed_completed_turns": observed.completed_turns,
                        "observed_agent_messages": observed.agent_messages,
                        "stream_errors": list(observed.errors),
                        "unknown_stream_items": list(observed.unknown_items),
                    },
                )
                await run._joined_thread(lambda: cli_source._check_projection(root, projection))
                # Parsed usage above survives; the recorded cli_version must be what ran.
                await self._check_executable("executable changed during run")
            if output.code or not observed.valid:
                changes: dict[str, Any] = {
                    "termination": "cli_error",
                    "diagnostic": "Codex returned an unsuccessful or incomplete event stream; "
                    "see exit code and derived stream errors.",
                }
            else:
                clean, _ = redaction.redact(observed.final)
                answer = evidence.parse_answer(clean) if task.purpose == "recruitment" else None
                candidates = [] if answer else findings.parse_candidates(clean)
                changes = {
                    "candidates": tuple(
                        run._stamp(
                            candidate,
                            lens=lens.name,
                            stance=lens.stance,
                            family=lens.family,
                            model=lens.model,
                            assurance="asserted",
                        )
                        for candidate in candidates
                    ),
                    "answer": answer,
                    "status": "limited",
                    "usable": True,
                    "termination": "cli_receipts_unavailable",
                    "diagnostic": LIMITATION + (
                        f" Observed {len(observed.failed_command_exit_codes)} nonzero or failed"
                        " command outcome(s); exit codes retained in metadata."
                        if observed.failed_command_exit_codes else ""
                    ),
                }
        except asyncio.CancelledError:
            finish(status="cancelled", termination="cancelled", diagnostic="Codex interrupted")
            raise
        except Exception as exc:
            # No raw vendor text, command text, model reasoning or inherited policy.
            fixed = isinstance(exc, ExecutableChanged)
            detail = str(exc) if fixed else process.failure_detail(exc)
            changes = {
                "status": "failed",
                "usable": False,
                "termination": "cli_failed",
                "diagnostic": f"Codex investigation failed: {detail}",
            }
        # Persistence errors are fatal; never retry a partially persisted successful final.
        return finish(**changes)
