"""Dispatching the panel and recording what happened.

A lens that cannot run writes a diagnostic result and never fails the run — one dead provider
must not cost the other opinions. A run where EVERY lens failed does fail, loudly: an empty
review that reads like a clean one is the worst output this tool could produce.
"""

from __future__ import annotations

import asyncio
import json
import os
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import asdict, dataclass, field, replace
from datetime import UTC, datetime
from functools import partial
from pathlib import Path
from typing import Any, Protocol

from glovesoff import (
    evidence,
    findings,
    independence,
    input_budget,
    process,
    prompts,
    providers,
    secrets,
    submission,
    tools,
)
from glovesoff.findings import Candidate
from glovesoff.registry import Lens
from glovesoff.snapshot import Snapshot
from glovesoff.transport import RawResponse, TransportError, Usage, add_usage

CallFn = Callable[..., Awaitable[RawResponse]]


class RunError(Exception):
    """A run that produced no review at all, with its retained evidence location."""

    def __init__(self, message: str, *, run_dir: Path | None = None):
        super().__init__(message)
        self.run_dir = run_dir


@dataclass(frozen=True)
class LensResult:
    lens: str
    family: str
    stance: str
    model: str
    assurance: str
    candidates: tuple[Candidate, ...]
    usage: Usage
    status: str
    diagnostic: str = ""
    turn_usage: tuple[Usage, ...] = ()
    requests: int | None = 0
    tool_count: int | None = 0
    termination: str = ""
    usable: bool = False
    endpoint: str = "default"
    route: str = ""
    upstream_model: str = ""
    reported_model: str = ""
    transport: str = "api"
    runner: str = ""
    source_access: str = "captured_repository_tools"
    billing: str = "metered"
    agent_turns: int | None = None
    effective_limits: Mapping[str, Any] = field(default_factory=dict)
    metadata: Mapping[str, Any] = field(default_factory=dict)
    answer: evidence.EvidenceAnswer | None = None
    purpose: str = "discovery"


def _stamp(
    candidate: Candidate, *, lens: str, stance: str, family: str, model: str, assurance: str
) -> Candidate:
    """Attach provenance the model never supplies itself.

    Lens, stance, model and assurance are all orchestrator metadata by design (§9a): a label
    a model could assert about itself would be a laundering path. Preserve that metadata
    for the host without allowing reviewer output to invent its own provenance.
    """
    stamped = replace(
        candidate, lens=lens, stance=stance, family=family, model=model, assurance=assurance
    )
    return replace(stamped, claim_id=findings.claim_id_for(stamped))


@dataclass(frozen=True)
class Limits:
    requests: int | None = None
    tools: int | None = None
    tool_bytes: int | None = None
    context_bytes: int | None = None

    def byte_limit(self, lens: Lens | None = None) -> int | None:
        return input_budget.byte_limit(
            self.context_bytes, lens.context_window_tokens if lens else None
        )


def configured(settings: Mapping[str, object], name: str) -> int | None:
    return int(str(settings[name])) if name in settings else None


def watchdog_seconds(settings: Mapping[str, object]) -> float | None:
    value = settings.get("watchdog_seconds")
    return float(str(value)) if value is not None else None


def discovery_limits(settings: Mapping[str, object]) -> Limits:
    """Only operator settings impose investigation budgets."""
    return Limits(
        requests=configured(settings, "max_requests"),
        tools=configured(settings, "max_tool_calls"),
        tool_bytes=configured(settings, "max_tool_bytes"),
        context_bytes=configured(settings, "max_context_bytes"),
    )


@dataclass(frozen=True)
class Investigation:
    """The source-bound task every reviewer runner receives."""

    lens: Lens
    context_text: str
    token_cap: int | None
    watchdog_seconds: float | None
    trusted_echo: bool = False
    source: Snapshot | None = None
    run_dir: Path | None = None
    limits: Limits = Limits()
    purpose: str = "discovery"


class ReviewerRunner(Protocol):
    def validate(self, task: Investigation) -> None:
        """Pure local validation: no subprocess, network, auth or artifact side effects."""
        ...

    async def preflight(self, task: Investigation) -> None: ...

    async def investigate(self, task: Investigation) -> LensResult: ...


@dataclass(frozen=True)
class ApiRunner:
    call: CallFn

    def validate(self, task: Investigation) -> None:
        payload = prepare_request(
            task.lens.model,
            [{"role": "user", "content": prompts.build_lens_prompt(
                task.lens.stance, task.context_text, purpose=task.purpose)}],
            remaining=task.token_cap, token_cap=task.token_cap,
            with_tools=task.source is not None, finalizing=task.limits.requests == 1,
            discovery=task.purpose == "discovery",
            context_bytes=task.limits.byte_limit(task.lens), profile=task.lens.profile,
            context_window_tokens=task.lens.context_window_tokens,
            request_options=task.lens.options, max_output_tokens=task.lens.max_output_tokens,
        )
        if (
            task.source is not None and task.source.kind in ("plan", "commit", "range", "pr")
            and payload.get("tool_choice") != "auto"
        ):
            raise ValueError(
                f"{task.source.kind} review requires initial source tools; "
                "increase the context or "
                "investigation budget to fit tools and a final response"
            )

    async def preflight(self, task: Investigation) -> None:
        self.validate(task)

    async def investigate(self, task: Investigation) -> LensResult:
        result = await _one(
            task.lens, context_text=task.context_text, call=self.call,
            token_cap=task.token_cap, watchdog_seconds=task.watchdog_seconds,
            trusted_echo=task.trusted_echo, source=task.source, run_dir=task.run_dir,
            limits=task.limits, purpose=task.purpose,
        )
        return replace(result, source_access=(
            "captured_repository_tools" if task.source else "supplied_context"
        ), effective_limits={
            **asdict(task.limits), "completion_tokens": task.token_cap,
            "context_bytes": task.limits.byte_limit(task.lens),
            "context_window_tokens": task.lens.context_window_tokens,
            "input_token_accounting": input_budget.METHOD if
                task.lens.context_window_tokens is not None else "serialized_bytes_only",
            "context_framing_tokens": input_budget.FRAMING_TOKENS if
                task.lens.context_window_tokens is not None else None,
            "max_output_tokens": task.lens.max_output_tokens,
            "final_output_reserve": final_output_reserve(task.token_cap,
                                                         task.lens.max_output_tokens),
            "watchdog_seconds": task.watchdog_seconds,
        })


def reviewer_for(
    lens: Lens, call: CallFn | None, runners: Mapping[str, ReviewerRunner] | None,
) -> ReviewerRunner:
    if runners is not None:
        if lens.name not in runners:
            raise ValueError(f"reviewer {lens.name!r} has no composed runner")
        return runners[lens.name]
    if lens.transport != "api" or call is None:
        raise ValueError(f"reviewer {lens.name!r} requires its configured runner")
    return ApiRunner(call)


_LAST_READ_MESSAGE = {
    "role": "user",
    "content": "This is the last turn with tools. Submit the requested JSON now if you "
    "can. Otherwise make only essential reads now. The next response must be the final JSON.",
}

_FINAL_MESSAGE = {
    "role": "user",
    "content": "Investigation budget reached. Tool use is disabled. Return only the "
    "requested JSON object using existing evidence. Do not emit tool calls or XML.",
}


_CORRECTION_MESSAGE = {
    "role": "user",
    "content": "Your submission failed format validation. Tools are disabled. From the "
    "evidence already gathered, return one valid findings JSON object. Preserve supported "
    "findings, check required fields and anchors, and do not include prose or markup.",
}


def request_bytes(payload: dict[str, Any]) -> int:
    """Count the serialized request, including escaped source and continuation fields."""
    return len(json.dumps(payload, ensure_ascii=True).encode())


def final_output_reserve(token_cap: int | None, max_output_tokens: int | None) -> int:
    """Reserve part of an explicit aggregate budget for a final answer."""
    if token_cap is None:
        return 0
    reserve = max(1, token_cap // 4)
    return min(max_output_tokens, reserve) if max_output_tokens is not None else reserve


def _output_limit(remaining: int | None, maximum: int | None) -> dict[str, int]:
    """Omit max_tokens entirely when the provider owns the reply size."""
    caps = [value for value in (remaining, maximum) if value is not None]
    return {"max_tokens": min(caps)} if caps else {}


def prepare_request(
    model: str,
    messages: list[dict[str, Any]],
    *,
    remaining: int | None,
    token_cap: int | None,
    with_tools: bool,
    finalizing: bool,
    context_bytes: int | None,
    profile: str = "generic",
    request_options: Mapping[str, Any] | None = None,
    max_output_tokens: int | None = None,
    context_window_tokens: int | None = None,
    input_counter: input_budget.Counter | None = None,
    discovery: bool = True,
    correction: bool = False,
) -> dict[str, Any]:
    """Shared preflight/dispatch sizing; context pressure can force a bounded final."""
    reserve = final_output_reserve(token_cap, max_output_tokens)
    final_message = _CORRECTION_MESSAGE if correction else _FINAL_MESSAGE
    finalizing = (finalizing or not with_tools
                  or (remaining is not None and remaining <= reserve))
    while True:
        payload: dict[str, Any] = {
            "model": model,
            "messages": [*messages, final_message.copy()]
            if finalizing and with_tools
            else list(messages),
            **_output_limit(
                remaining if finalizing or remaining is None else remaining - reserve,
                max_output_tokens,
            ),
        }
        if with_tools:
            payload["tool_choice"] = "none" if finalizing else "auto"
            # Some compatible endpoints still emit calls when disabled definitions are
            # advertised. Withhold them in the final; prior tool evidence stays intact.
            if not finalizing:
                payload["tools"] = (
                    [*tools.DEFINITIONS, submission.DEFINITION]
                    if discovery else tools.DEFINITIONS
                )
        payload = providers.shape_request(payload, profile=profile, options=request_options)
        if input_budget.room(
            payload, byte_limit=context_bytes, window_tokens=context_window_tokens,
            counter=input_counter or input_budget.Counter(),
        ) >= (0 if finalizing else 1024):
            return payload
        if finalizing:
            raise ValueError("input context limit; finalization cannot fit")
        finalizing = True


async def _joined_thread(fn: Callable[[], Any]) -> Any:
    """Join local reads and cancel remote commands before capture removal."""
    return await process.joined_thread(fn)


def _event(run_dir: Path | None, lens: str, event: dict[str, Any]) -> None:
    if run_dir is None:
        return
    encoded, _ = secrets.redact(json.dumps(event, ensure_ascii=True, sort_keys=True))
    fd = os.open(
        run_dir / f"{lens}-events.jsonl", os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600
    )
    with os.fdopen(fd, "a", encoding="utf-8") as out:
        os.fchmod(out.fileno(), 0o600)
        out.write(encoded + "\n")
        out.flush()


async def _one(
    lens: Lens,
    *,
    context_text: str,
    call: CallFn,
    token_cap: int | None,
    watchdog_seconds: float | None,
    trusted_echo: bool,
    source: Snapshot | None = None,
    run_dir: Path | None = None,
    limits: Limits = Limits(),
    purpose: str = "discovery",
) -> LensResult:
    family = lens.family
    messages: list[dict[str, Any]] = [
        {"role": "user", "content": prompts.build_lens_prompt(
            lens.stance, context_text, purpose=purpose)}
    ]
    ctx = (
        tools.ToolContext(
            source.root, None, source.base_ref, source.head_ref, source.files, source.base_files
        )
        if source
        else None
    )
    usages: list[Usage] = []
    assurance = "attested"
    count, tool_count, supplied, remaining, sequence = 0, 0, 0, token_cap, 0
    limited = ""
    observed_model: str | None = None
    input_counter = input_budget.Counter()
    context_bytes = limits.byte_limit(lens)

    def context_room(payload: dict[str, Any]) -> float:
        return input_budget.room(
            payload, byte_limit=context_bytes, window_tokens=lens.context_window_tokens,
            counter=input_counter,
        )

    def emit(kind: str, **data: Any) -> None:
        nonlocal sequence
        sequence += 1
        _event(run_dir, lens.name, {"id": f"{lens.name}:{sequence}", "event": kind, **data})

    def finish(
        status: str, reason: str, candidates: tuple[Candidate, ...] = (), usable: bool = False,
        answer: evidence.EvidenceAnswer | None = None,
    ) -> LensResult:
        total = usages[0] if usages else Usage()
        for usage in usages[1:]:
            total = add_usage(total, usage)
        result = LensResult(
            lens.name,
            family,
            lens.stance,
            lens.model,
            assurance if assurance != "attested" else "asserted",
            candidates,
            total,
            status,
            reason,
            tuple(usages),
            count,
            tool_count,
            reason or "structured_final",
            usable,
            lens.endpoint,
            lens.route,
            lens.upstream_model,
            observed_model or "",
            answer=answer,
            purpose=purpose,
        )
        emit(
            "terminal",
            status=status,
            reason=result.termination,
            usable=usable,
            requests=count,
            tools=tool_count,
        )
        return result

    async def conversation() -> LensResult:
        nonlocal count, tool_count, supplied, remaining, assurance, limited, observed_model
        emit(
            "seed",
            bytes=len(context_text.encode()),
            source_digest=(source.fingerprint.tracked_digest if source else ""),
            artifact="context.md",
        )
        correction = False
        while True:
            if (remaining is not None and remaining <= 0) or (
                limits.requests is not None and count >= limits.requests
            ):
                return finish("failed", "completion/request budget exhausted without a final")
            forced = bool(limited) or (
                limits.requests is not None and count == limits.requests - 1
            )
            try:
                payload = prepare_request(
                    lens.model,
                    messages,
                    remaining=remaining,
                    token_cap=token_cap,
                    with_tools=ctx is not None,
                    finalizing=forced or correction,
                    correction=correction,
                    discovery=purpose == "discovery",
                    context_bytes=context_bytes,
                    context_window_tokens=lens.context_window_tokens,
                    input_counter=input_counter,
                    profile=lens.profile,
                    request_options=lens.options,
                    max_output_tokens=lens.max_output_tokens,
                )
            except ValueError as exc:
                return finish("failed", str(exc))
            finalizing = payload.get("tool_choice") != "auto"
            # Give the reviewer a chance to finish while it can still gather evidence.
            # Never turn a viable read into an early forced final to fit this notice.
            last_read_notice = False
            if not finalizing and limits.requests is not None and count == limits.requests - 2:
                notice = _LAST_READ_MESSAGE.copy()
                warned = {**payload, "messages": [*payload["messages"], notice]}
                if context_room(warned) >= 1024:
                    messages.append(notice)
                    payload = warned
                    last_read_notice = True
            if finalizing and ctx is not None and not correction:
                reserve = final_output_reserve(token_cap, lens.max_output_tokens)
                limited = limited or (
                    "discovery budget reached"
                    if forced or (remaining is not None and remaining <= reserve)
                    else "context budget reached"
                )
            cap = payload.get("max_tokens", payload.get("max_completion_tokens"))
            options = {k: payload[k] for k in ("tools", "tool_choice") if k in payload}
            size = request_bytes(payload)
            count += 1
            if remaining is not None:
                assert cap is not None
                remaining -= cap
            emit(
                "request_start",
                request=count,
                max_tokens=cap,
                context_bytes=size,
                estimated_input_tokens=input_counter.estimate(payload) if
                    lens.context_window_tokens is not None else None,
                tools_enabled=ctx is not None and not finalizing,
                last_read_notice=last_read_notice,
                format_correction=correction,
            )
            try:
                response = await call(
                    model=lens.model, messages=payload["messages"], token_cap=cap,
                    endpoint=lens.endpoint, request_options=lens.options, **options
                )
            except TransportError as exc:
                usages.append(exc.usage)
                emit(
                    "response",
                    request=count,
                    usage=asdict(exc.usage),
                    status="failed",
                    diagnostic=str(exc),
                    response_diagnostics=exc.diagnostics,
                )
                return finish("failed", str(exc))
            usages.append(response.usage)
            input_counter.observe(payload, response.usage.prompt_tokens)
            emit(
                "response",
                request=count,
                usage=asdict(response.usage),
                reported_model=response.reported_model,
                finish_reason=response.finish_reason,
                response_diagnostics=dict(response.diagnostics),
            )
            used = response.usage.completion_tokens
            if remaining is not None and used is not None:
                assert cap is not None
                remaining += cap - used
            trusted = trusted_echo if response.trusted_echo is None else response.trusted_echo
            try:
                current_assurance = independence.assess_identity(
                    lens.model, response.reported_model, trusted_echo=trusted,
                    upstream_model=lens.upstream_model,
                )
                if observed_model is not None and observed_model != response.reported_model:
                    return finish("failed", "reported identity changed during the conversation")
                observed_model = response.reported_model
                if assurance == "attested" or current_assurance == "asserted":
                    assurance = current_assurance
            except independence.IdentityError as exc:
                return finish("failed", str(exc))
            if response.finish_reason not in (None, "stop", "eos", "tool_calls", "length"):
                return finish("failed", "provider did not produce a complete response")
            if response.finish_reason == "tool_calls" and not response.tool_calls:
                return finish("failed", "provider declared tool calls without a tool envelope")
            if response.finish_reason == "length":
                if finalizing:
                    return finish(
                        "failed", "provider truncated the response (finish_reason=length)"
                    )
                # The reserve exists to guarantee one final. Drop the incomplete turn and
                # its calls unrun; its usage stays counted and the next request is forced.
                limited = "response truncated before final"
                continue
            calls = response.tool_calls
            if calls and (ctx is None or finalizing):
                return finish("failed", "provider requested tools when disabled")
            submitting = any(tc.name == submission.NAME for tc in calls)
            if submitting and (len(calls) != 1 or purpose != "discovery"):
                return finish("failed", "submission must be the sole discovery call")
            if calls and not submitting:
                assert ctx is not None
                assistant = response.assistant_message or {
                    "role": "assistant",
                    "content": response.text or None,
                    "tool_calls": [
                        {
                            "id": t.id,
                            "type": "function",
                            "function": {"name": t.name, "arguments": t.arguments},
                        }
                        for t in response.tool_calls
                    ],
                }
                messages.append(assistant)
                # Reserve ALL matching replies plus the finalization framing before
                # supplying any evidence. A provider's own continuation may be too big
                # even with empty replies; retain that paid failure without more reads.
                replies = [
                    {"role": "tool", "tool_call_id": tc.id, "content": ""}
                    for tc in response.tool_calls
                ]
                messages.extend(replies)
                final_payload = providers.shape_request({
                    "model": lens.model,
                    "messages": [*messages, _FINAL_MESSAGE.copy()],
                    **_output_limit(
                        max(1, remaining) if remaining is not None else None,
                        lens.max_output_tokens,
                    ),
                    "tool_choice": "none",
                }, profile=lens.profile, options=lens.options)
                room = context_room(final_payload)
                if room < 0:
                    return finish("failed", "input context limit; finalization cannot fit")
                refusal = "context budget exhausted"
                reserve_bytes = int(min(room, len(refusal) * len(replies)))
                reserved_text = refusal[:reserve_bytes // len(replies)]
                for reply in replies:
                    reply["content"] = reserved_text
                context_exhausted = False
                for tc, reply in zip(response.tool_calls, replies, strict=True):
                    tool_count += 1
                    try:
                        raw = json.loads(tc.arguments)
                        args = (
                            tools.coerce_arguments(raw)
                            if isinstance(raw, dict)
                            else "arguments must be a JSON object"
                        )
                    except (ValueError, TypeError):
                        args = "arguments are not valid JSON"
                    if context_exhausted:
                        result = tools.ToolResult(reserved_text, False)
                    elif (limits.tools is not None and tool_count > limits.tools) or (
                        limits.tool_bytes is not None and supplied >= limits.tool_bytes
                    ):
                        result = tools.ToolResult("tool budget exhausted", False)
                        limited = "tool budget reached"
                    elif isinstance(args, str):
                        result = tools.ToolResult(args, False)
                    else:
                        result = await _joined_thread(
                            partial(tools.run_tool, ctx, tc.name, args)
                        )
                    if (limits.tool_bytes is not None
                            and supplied + len(result.text.encode()) > limits.tool_bytes):
                        result = tools.ToolResult("tool byte budget exhausted", False)
                        limited = "tool byte budget reached"
                    reply["content"] = result.text
                    if context_room(final_payload) < 0:
                        # Replace the entire result: receipts must never credit source
                        # that was read locally but could not be supplied to the model.
                        result = tools.ToolResult(reserved_text, False)
                        context_exhausted = True
                        limited = "context budget reached"
                    if (limits.tool_bytes is not None
                            and len(result.text.encode()) > limits.tool_bytes - supplied):
                        allowance = max(0, limits.tool_bytes - supplied)
                        # Even refusal text belongs to the cumulative returned-byte bound.
                        result = replace(
                            result,
                            text=result.text.encode()[:allowance].decode(
                                "utf-8", errors="ignore"
                            ),
                            truncated=True,
                        )
                    if context_exhausted and len(result.text) < len(refusal):
                        result = replace(result, truncated=True)
                    reply["content"] = result.text
                    supplied += len(result.text.encode())
                    emit(
                        "tool",
                        request=count,
                        call_id=tc.id,
                        tool=tc.name,
                        arguments=args,
                        **asdict(result),
                    )
                if limits.tools is not None and tool_count >= limits.tools:
                    limited = "tool budget reached"
                continue
            # Some gateways serialize an attempted call as plain DSML with finish=stop.
            # Never execute it or accept a fenced example inside it as the final report.
            if not submitting and "<\uff5cDSML\uff5c" in response.text:
                emit("final_text", text=response.text)
                return finish("failed", "provider emitted a tool request instead of final JSON")
            report_text = calls[0].arguments if submitting else response.text
            channel = submission.NAME if submitting else "text"
            try:
                if purpose == "recruitment":
                    answer = evidence.parse_answer(response.text)
                    emit("final_text", text=response.text)
                    return finish("limited" if limited else "completed", limited,
                                  usable=True, answer=answer)
                parsed = findings.parse_candidates(report_text, allow_fence=not submitting)
            except findings.FindingsError as exc:
                # Never execute serialized calls or replay arbitrary invalid content.
                # Reuse only the accepted conversation prefix and the remaining budget.
                if (purpose == "discovery" and ctx is not None and not finalizing
                        and (remaining is None or remaining > 0)
                        and (limits.requests is None or count < limits.requests)
                        and used is not None):
                    emit("submission_rejected", channel=channel, request=count, reason=str(exc))
                    correction = True
                    continue
                emit("final_text", text=report_text, channel=channel)
                return finish("failed", f"unparseable response: {exc}")
            stamped = tuple(
                _stamp(
                    c,
                    lens=lens.name,
                    stance=lens.stance,
                    family=family,
                    model=lens.model,
                    assurance=assurance,
                )
                for c in parsed
            )
            emit("final_text", text=report_text, channel=channel, corrected=correction)
            return finish("limited" if limited else "completed", limited, stamped, usable=True)

    try:
        return await asyncio.wait_for(conversation(), timeout=watchdog_seconds)
    except TimeoutError:
        # A started request with no reply has unknown usage, even after earlier metered turns.
        if len(usages) < count:
            usages.append(Usage())
            emit("response", request=count, usage=asdict(Usage()), status="timeout")
        return finish("failed", f"watchdog fired after {watchdog_seconds}s")
    except asyncio.CancelledError:
        if len(usages) < count:
            emit("response", request=count, usage=asdict(Usage()), status="cancelled")
        emit("terminal", status="cancelled", requests=count, tools=tool_count)
        raise
    except Exception as exc:
        if len(usages) < count:
            usages.append(Usage())
        return finish("failed", f"discovery failed: {type(exc).__name__}")


async def dispatch(
    lenses: Sequence[Lens],
    *,
    context_text: str,
    call: CallFn | None = None,
    runners: Mapping[str, ReviewerRunner] | None = None,
    token_cap: int | None,
    watchdog_seconds: float | None,
    trusted_echo: bool = False,
    source: Snapshot | None = None,
    run_dir: Path | None = None,
    limits: Limits = Limits(),
    purpose: str = "discovery",
) -> tuple[LensResult, ...]:
    """Independent conversations; return failures so the caller can persist before refusing."""
    selected = [(lens, reviewer_for(lens, call, runners)) for lens in lenses]
    tasks = [
        asyncio.create_task(
            runner.investigate(Investigation(
                lens=lens,
                context_text=context_text,
                token_cap=token_cap,
                watchdog_seconds=watchdog_seconds,
                trusted_echo=trusted_echo,
                source=source,
                run_dir=run_dir,
                limits=limits,
                purpose=purpose,
            ))
        )
        for lens, runner in selected
    ]
    try:
        return tuple(await asyncio.gather(*tasks))
    finally:
        for task in tasks:
            if not task.done():
                task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


def is_complete(run_dir: Path) -> bool:
    """Whether a run finished discovery and wrote its report.

    The lens artifacts are written as soon as the lenses are billed, so that a failure later
    in the pipeline does not discard findings the user already paid for. That means a run
    directory now EXISTS for runs that never finished, and the fingerprint in it is perfectly
    valid — so a provenance check alone would call an abandoned run "current". The report is
    what a completed run produces, and its absence is what distinguishes the two.
    """
    return (run_dir / "report.md").exists()


def _state_root() -> Path:
    value = os.environ.get("XDG_STATE_HOME")
    usable = bool(value) and Path(value or "").is_absolute()
    root = Path(value or "") if usable else Path.home() / ".local" / "state"
    return root / "glovesoff"


def runs_root() -> Path:
    """Where run directories are created, without creating one.

    The CLI names this directory when a run is interrupted: it has no run directory to
    point at — `review` owns that path and never returned — but a reader still needs to be
    told where the incomplete artifacts are.
    """
    return _state_root() / "runs"


def new_run_dir(root: Path | None = None) -> Path:
    """Create a private directory for this run's artifacts."""
    base = root if root is not None else runs_root()
    base.mkdir(parents=True, exist_ok=True)
    made = base / datetime.now(UTC).strftime("%Y%m%d-%H%M%S-%f")
    made.mkdir(mode=0o700)
    made.chmod(0o700)
    return made


def write_private(path: Path, text: str) -> None:
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as out:
        os.fchmod(out.fileno(), 0o600)
        out.write(text)


def write_artifacts(run_dir: Path, results: Sequence[LensResult], context_text: str) -> None:
    """Record the context byte-for-byte and a summary of every lens."""
    write_private(run_dir / "context.md", context_text)
    summary = {
        "lenses": [
            {
                "lens": r.lens,
                "family": r.family,
                "stance": r.stance,
                "model": r.model,
                "endpoint": r.endpoint,
                "route": r.route,
                "upstream_model": r.upstream_model,
                "reported_model": r.reported_model,
                "transport": r.transport,
                "runner": r.runner,
                "source_access": r.source_access,
                "billing": r.billing,
                "agent_turns": r.agent_turns,
                "effective_limits": dict(r.effective_limits),
                "metadata": dict(r.metadata),
                "assurance": r.assurance,
                "status": r.status,
                "diagnostic": r.diagnostic,
                "candidate_count": len(r.candidates),
                "usage": asdict(r.usage),
                "turn_usage": [asdict(u) for u in r.turn_usage],
                "requests": r.requests,
                "tool_count": r.tool_count,
                "termination": r.termination,
                "evidence": f"{r.lens}-events.jsonl",
                **({"purpose": r.purpose, "answer": asdict(r.answer) if r.answer else None}
                   if r.purpose != "discovery" else {}),
            }
            for r in results
        ]
    }
    write_private(run_dir / "run.json", json.dumps(summary, indent=2, sort_keys=True))
    for result in results:
        write_private(
            run_dir / f"{result.lens}-findings.json",
            json.dumps([asdict(c) for c in result.candidates], indent=2, sort_keys=True),
        )


def write_atomic(path: Path, text: str) -> None:
    """Publish completion artifacts only after a complete private write."""
    partial = path.with_name(path.name + ".partial")
    try:
        write_private(partial, text)
        partial.replace(path)
    finally:
        partial.unlink(missing_ok=True)
