"""Compose stock discovery *after* provider selection. Never redispatch a started seat."""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
import tempfile
from collections.abc import Mapping
from contextlib import AsyncExitStack
from dataclasses import dataclass, field, replace
from functools import reduce
from pathlib import Path
from typing import Any

from glovesoff import (
    claude_runner,
    cli_result,
    findings,
    independence,
    pi_runtime,
    pi_source,
    process,
    run,
    secrets,
    transport,
    web,
)
from glovesoff.pi_gateway import Gateway
from glovesoff.pi_gateway import PiLimits as PiLimits
from glovesoff.registry import Lens


def eligible(lens: Lens) -> bool:
    if lens.stance != "adversarial" or lens.effort:
        return False
    if lens.transport == "claude_cli":
        return lens.model.startswith("claude-")
    return lens.transport == "api" and lens.profile in ("generic", "litellm", "openrouter")


def native_reason(lens: Lens, runtime: pi_runtime.Runtime | None, engine: str) -> str:
    if engine == "native":
        return "operator selected Native"
    if not eligible(lens):
        return "provider or settings require Native"
    if runtime is None:
        return "pinned Pi runtime unavailable"
    return ""


def preview(lens: Lens, env: Mapping[str, str]) -> dict[str, str]:
    reason = native_reason(lens, pi_runtime.installed(env), "auto")
    if reason:
        return {"engine": "native", "engine_reason": reason}
    return {"engine": "pi", "engine_reason": "stock Pi, subject to target preflight"}


def _bound_seat(
    record: dict[str, Any], lens: Lens, usages: list[transport.Usage]
) -> dict[str, Any]:
    (row,) = record["seats"]
    if row["model"] != lens.model or not usages:
        raise ValueError("unbound seat")
    return dict(row)


def _candidate(
    task: run.Investigation, row: dict[str, Any], assurance: str
) -> findings.Candidate:
    assert task.source
    name, line = row["file"], row["line"]
    end = row.get("endLine", line)
    if (
        row["severity"] not in ("high", "medium", "low")
        or type(line) is not int
        or type(end) is not int
        or not 1 <= line <= end
        or not all(
            isinstance(row[k], str) and row[k].strip() for k in ("file", "title", "evidence")
        )
    ):
        raise ValueError("invalid Pi finding")
    item = task.source.files.get(name)
    side = "added"
    if not item or item.text is None:
        item = task.source.base_files.get(name)
        side = "deleted"
    if (
        not item
        or item.text is None
        or end > item.text.count("\n") + int(not item.text.endswith("\n"))
        or (task.source.kind == "plan" and side == "deleted")
    ):
        raise ValueError("Pi anchor outside capture")
    anchor = (
        findings.Anchor("code", name, line, end)
        if side == "added"
        else findings.Anchor("diff", name, line, end, side)
    )
    claim = findings.Candidate(
        secrets.redact(row["title"])[0],
        secrets.redact(row["evidence"])[0],
        row["severity"].upper(),
        "unrated",
        anchor,
    )
    lens = task.lens
    return run._stamp(
        claim,
        lens=lens.name,
        stance=lens.stance,
        family=lens.family,
        model=lens.model,
        assurance=assurance,
    )


def _receipts(file: Path, task: run.Investigation) -> tuple[list[transport.Usage], set[str]]:
    usage: list[transport.Usage] = []
    models: set[str] = set()
    if not file.exists():
        return usage, models
    for line in file.read_text().splitlines():
        if line == "start":
            usage.append(transport.Usage())
            continue
        if line.startswith("budget "):
            activity = json.loads(line.removeprefix("budget "))
            run._event(
                task.run_dir,
                task.lens.name,
                {
                    "event": "pi_activity",
                    "turn": len(usage),
                    "reads": int(activity["reads"]),
                    "accepted": bool(activity["accepted"]),
                    "rejected": int(activity["rejected"]),
                },
            )
            continue
        row = json.loads(line)
        models.update(row["observed"] or row["models"])
        tokens = row.get("usage") or {}
        usage[-1] = transport.Usage(tokens.get("input"), tokens.get("output"))
        run._event(
            task.run_dir,
            task.lens.name,
            {"event": "pi_turn", "turn": len(usage), "tokens": tokens},
        )
    return usage, models


async def _read(
    runtime: pi_runtime.Runtime, repo: Path, config: Path, base: str, head: str, note: bytes
) -> dict[str, Any]:
    (folder,) = (repo / ".review-panel/runs").iterdir()
    output = await process.execute(
        [
            str(runtime.node),
            str(pi_runtime.DATA / "evidence.mjs"),
            str(runtime.dist),
            str(repo),
            str(folder),
            str(config),
            base,
            head,
        ],
        cwd=repo,
        environ=pi_source.GIT_ENV,
        stdin=note,
        timeout=15,
        max_output=8_388_608,
    )
    if output.code:
        raise ValueError("unverified Pi evidence")
    record: dict[str, Any] = json.loads(output.stdout)
    return record


@dataclass
class Runner:
    native: run.ReviewerRunner
    runtime: pi_runtime.Runtime | None
    choice: str
    reason: str = ""
    policy: PiLimits = field(default_factory=PiLimits)
    pin_preview: bool = False

    def validate(self, task: run.Investigation) -> None:
        if self.fallback(task):
            self.native.validate(task)
            return
        if any(v <= 0 for v in self.policy.explicit().values()):
            raise ValueError("Explicit Pi limits must be positive")
        if isinstance(self.native, claude_runner.ClaudeRunner):
            self.native.validate_account(task)

    def fallback(self, task: run.Investigation) -> str:
        if self.reason:
            return self.reason
        if (
            task.purpose != "discovery"
            or not task.source
            or task.source.kind not in ("plan", "commit", "range", "pr", "diff")
        ):
            return "target requires Native"
        if not pi_source.compatible(task.source):
            return "capture cannot be represented safely by Pi"
        return ""

    async def preflight(self, task: run.Investigation) -> None:
        if reason := self.fallback(task):
            if self.choice == "pi":
                raise ValueError(reason)
            await self.native.preflight(task)
            return
        self.validate(task)
        if isinstance(self.native, claude_runner.ClaudeRunner):
            await self.native.preflight_account(task)

    async def _native(self, task: run.Investigation, reason: str) -> run.LensResult:
        # A signed Pi preview cannot authorize a different engine after projection fails.
        if self.choice == "pi" or (self.pin_preview and not self.fallback(task)):
            return cli_result.finish(
                task, _initial(task, self.policy),
                termination="pi_unavailable", diagnostic=reason,
            )
        # If projection or binding failed, validate the actual Native prompt before sending.
        if not self.fallback(task):
            if isinstance(self.native, claude_runner.ClaudeRunner):
                # The preview named Pi, which has no web search. Do not add it here.
                self.native.web = False
            self.native.validate(task)
        result = await self.native.investigate(task)
        return replace(
            result, metadata={"web_search": web.UNAVAILABLE, **result.metadata,
                              "engine": "native", "engine_reason": reason}
        )

    async def investigate(self, task: run.Investigation) -> run.LensResult:
        if reason := self.fallback(task):
            return await self._native(task, reason)
        assert self.runtime and task.source
        with tempfile.TemporaryDirectory(prefix="glovesoff-pi-") as directory:
            root = Path(directory).resolve()
            try:
                return await self._run(task, root, self.runtime)
            except asyncio.CancelledError:
                run._event(task.run_dir, task.lens.name, {"event": "cancelled", "engine": "pi"})
                raise
            except Exception as exc:
                return cli_result.finish(
                    task,
                    _initial(task, self.policy),
                    termination="pi_failed",
                    diagnostic=f"Pi failed ({type(exc).__name__})",
                )

    async def _run(
        self, task: run.Investigation, root: Path, runtime: pi_runtime.Runtime
    ) -> run.LensResult:
        source, lens = task.source, task.lens
        assert source
        repo, agent, config = root / "repo", root / "agent", root / "config.json"
        agent.mkdir(mode=0o700)
        try:
            base, head = await process.joined_thread(
                lambda: pi_source.project(source, repo, source.review_target)
            )
        except (OSError, subprocess.SubprocessError, ValueError):
            return await self._native(task, "could not prepare private Pi Git pair")
        note = (
            task.context_text if source.kind == "plan" else source.review_focus or ""
        ).encode()
        env = {
            **pi_source.GIT_ENV,
            "HOME": str(root),
            "TMPDIR": str(root),
            "PI_CODING_AGENT_DIR": str(agent),
            "PI_REVIEW_PANEL_CONFIG": str(config),
        }
        seat: dict[str, Any] = {"id": "reviewer", "model": lens.model}
        command = [
            str(runtime.node),
            str(pi_runtime.DATA / "launch.mjs"),
            str(runtime.dist / "cli/main.js"),
            "review",
            "--base",
            base,
            "--head",
            head,
            "--no-pr-comment",
            "--json",
        ]
        gateway = None
        result = _initial(task, self.policy)
        meta = dict(
            result.metadata,
            synthetic_base=base,
            synthetic_head=head,
            source_digest=source.fingerprint.tracked_digest,
            base_digest=source.fingerprint.untracked_digest,
            original_head=source.head_ref,
            original_base=source.base_ref,
        )
        receipt = root / "receipt"
        async with AsyncExitStack() as stack:
            if isinstance(self.native, claude_runner.ClaudeRunner):
                if not self.native._executable:
                    raise ValueError("subscription not preflighted")
                seat.update(
                    provider="claude-code",
                    extraExtensionPaths=[
                        str(runtime.extension),
                        str(pi_runtime.DATA / "activity.mjs"),
                    ],
                )
                meta["cli_version"] = self.native._version
                env = {
                    **self.native._environment,
                    **env,
                    "HOME": self.native._environment["HOME"],
                    "GLOVESOFF_RECEIPT": str(receipt),
                    "GLOVESOFF_MODEL": lens.model,
                    # The installed Claude bridge uses Number() for the comparison.
                    "GLOVESOFF_MAX_TURNS": str(lens.max_turns or "Infinity"),
                    "PI_CLAUDE_CODE_COMMAND": self.native._executable,
                }
            else:
                assert isinstance(self.native, run.ApiRunner)
                seat.update(provider="glovesoff-gateway")
                gateway = Gateway(task, self.native.call, self.policy)
                try:
                    provider = await stack.enter_async_context(gateway.serve())
                except OSError:
                    return await self._native(task, "local Pi transport unavailable")
                env["GLOVESOFF_LOCAL_KEY"] = gateway.key
                run.write_private(
                    agent / "models.json",
                    json.dumps({"providers": {"glovesoff-gateway": provider}}),
                )
            env["PATH"] = str(runtime.node.parent) + os.pathsep + os.defpath
            run.write_private(
                config,
                json.dumps(
                    {
                        "roster": [seat],
                        "defaults": {
                            "seats": ["reviewer"],
                            "prComment": "ownerApproved",
                        },
                    }
                ),
            )
            run._event(task.run_dir, lens.name, {"event": "pi_launch", **meta})
            code = None
            try:
                output = await process.execute(
                    command,
                    cwd=repo,
                    environ=env,
                    stdin=note,
                    timeout=self.policy.watchdog_seconds,
                    max_output=8388608,
                )
                code = output.code
            except (process.ProcessError, OSError):
                pass
            finally:
                if gateway is None:
                    usages, models = _receipts(receipt, task)
                    meta["observed_models"] = sorted(models)
        if gateway is not None:
            usages = gateway.usage
            models = {gateway.observed} if gateway.observed else set()
            result = replace(
                result,
                assurance=gateway.assurance,
                tool_count=gateway.tools,
                requests=len(usages),
            )
        else:
            result = replace(result, agent_turns=len(usages))
        result = replace(
            result,
            usage=reduce(transport.add_usage, usages) if usages else transport.Usage(),
            turn_usage=tuple(usages),
            metadata=meta,
            reported_model=next(iter(models)) if len(models) == 1 else "",
        )
        issue = gateway.error if gateway else ""
        at_limit = False
        try:
            for model in models:
                independence.assess_identity(
                    lens.model, model, trusted_echo=False, upstream_model=lens.upstream_model
                )
            record = await _read(runtime, repo, config, base, head, note)
            row = _bound_seat(record, lens, usages)
            meta.update(
                pi_run=record["id"],
                pi_status=row["status"],
                pi_seconds=row["seconds"],
                pi_attempts=row.get("attempts"),
                pi_tokens=row.get("tokens"),
            )
            valid = []
            for finding in row["findings"]:
                try:
                    valid.append(_candidate(task, finding, result.assurance))
                except (ValueError, KeyError, TypeError):
                    issue = "invalid Pi finding or anchor"
            if (
                not record["complete"]
                or code != 0
                or row["aborted"]
                or row["status"] != "voted"
            ):
                failure = row.get("failureClass")
                if failure not in ("no-submit", "provider-error", "killed", "channel-error"):
                    failure = None
                if failure:
                    meta["pi_failure"] = failure
                if (
                    not issue
                    and gateway is None
                    and row["status"] == "failed"
                    and failure == "no-submit"
                    and len(usages) == lens.max_turns
                ):
                    at_limit = True
                    issue = (
                        f"No Pi submission after {len(usages)}/{lens.max_turns} Claude calls. "
                        "Narrow the scope or review max_turns before a new attempt."
                    )
                issue = issue or f"incomplete Pi submission ({failure or row['status']})"
            if not models and gateway is None:
                issue = issue or "Claude model receipt unavailable"
        except Exception as exc:
            return cli_result.finish(
                task,
                result,
                termination="pi_unverified",
                diagnostic=issue
                or f"Missing or invalid Pi evidence ({type(exc).__name__}, exit {code})",
            )
        usable = not issue or bool(valid)
        return cli_result.finish(
            task,
            result,
            candidates=tuple(valid),
            usable=usable,
            status=("limited" if usable else "failed") if issue else "completed",
            termination="pi_turn_limit" if at_limit else issue or "pi_signed_submission",
            diagnostic=issue,
        )


def _initial(task: run.Investigation, policy: PiLimits = PiLimits()) -> run.LensResult:
    lens = task.lens
    cli = lens.transport == "claude_cli"
    limits: dict[str, Any] = {"seat_budget": "pi_default", **policy.explicit()}
    if cli:
        limits["claude_turns"] = lens.max_turns
    elif lens.context_window_tokens is not None:
        limits["context_window_tokens"] = lens.context_window_tokens
    return run.LensResult(
        lens.name,
        lens.family,
        lens.stance,
        lens.model,
        "asserted",
        (),
        transport.Usage(),
        "failed",
        requests=None,
        tool_count=None,
        endpoint=lens.endpoint,
        route=lens.route,
        upstream_model=lens.upstream_model,
        transport=lens.transport,
        runner=lens.runner,
        source_access="captured_pi_git_pair",
        billing="subscription" if cli else "metered",
        effective_limits=limits,
        metadata={
            "engine": "pi",
            "engine_reason": f"stock Pi {pi_runtime.VERSION}",
            "read_receipts": "unavailable",
            "web_search": web.UNAVAILABLE,
            "confidence": "not provided by Pi",
        },
    )
