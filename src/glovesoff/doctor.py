"""Explicit, source-free capability checks through the production conversation path."""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import tempfile
from collections.abc import Sequence
from dataclasses import asdict, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from glovesoff import (
    check_history,
    config,
    gitsafe,
    input_budget,
    panel,
    permissions,
    pi_engine,
    review,
    run,
    transport,
    wiring,
)
from glovesoff.registry import Lens
from glovesoff.transport import Endpoint


def route_digest(lens: Lens, endpoint: Endpoint | None) -> str:
    data: list[Any] = [asdict(lens), asdict(endpoint) if endpoint else None]
    if (version := permissions.epoch()) != "initial":
        data.append(version)
    return hashlib.sha256(json.dumps(data, sort_keys=True).encode()).hexdigest()


def describe(composed: wiring.Composed) -> dict[str, Any]:
    """Bind the check to settings, without recording any credential or its reference."""
    routes: list[dict[str, Any]] = []
    for lens in composed.panel:
        if lens.transport in wiring.SUBSCRIPTION_TRANSPORTS:
            routes.append({
                "lens": lens.name, "runner": lens.runner, "transport": lens.transport,
                "model": lens.model, "family": lens.family, "billing": "subscription",
                "source_access": lens.sight, "read_receipts": "unavailable",
                "executable_path_digest": hashlib.sha256(lens.executable.encode()).hexdigest(),
                "max_turns": lens.max_turns,
                "unavailable_limits": ["completion_tokens", "api_requests", "tool_calls",
                                       "tool_bytes", "conversation_context_bytes"],
            })
            if lens.transport == "codex_cli":
                from glovesoff import codex_runner

                routes[-1].update(
                    supported_platform="macOS",
                    minimum_cli_version=codex_runner.MINIMUM_VERSION,
                    reasoning_effort=lens.effort,
                    reasoning_effort_source="configured" if lens.effort else "catalog_default",
                    operator_context=codex_runner.INPUT_SCOPE,
                    model_identity="requested_not_attested",
                    tool_refusal_receipts="unavailable",
                    completion_status="limited", initial_context_scope="Gloves Off prompt only",
                )
                routes[-1]["unavailable_limits"].append("tool_use_rounds")
            if lens.transport == "agy_cli":
                from glovesoff import agy_isolation

                routes[-1].update(
                    supported_platform="macOS",
                    minimum_cli_version=agy_isolation.MINIMUM_VERSION,
                    measured_model=agy_isolation.MEASURED_MODEL,
                    model_identity="requested_not_attested", completion_status="limited",
                    vendor_helpers="Gemini Flash Lite observed; helper usage inclusion unknown",
                    auth_preflight="OAuth metadata only; eligibility checked at dispatch",
                )
                routes[-1]["unavailable_limits"].append("tool_use_rounds")
            if lens.transport == "muse_cli":
                from glovesoff import muse_isolation

                routes[-1].update(
                    supported_platform="macOS",
                    minimum_cli_version=muse_isolation.MINIMUM_VERSION,
                    measured_model=muse_isolation.MEASURED_MODEL,
                    reasoning_effort=lens.effort,
                    reasoning_effort_source="configured" if lens.effort else "cli_default",
                    contributor_mode="off",
                    subscription_preflight="`muse usage --json` must report an allowance",
                    model_identity="requested_not_attested", completion_status="limited",
                    live_enforcement="unverified; offline controls only",
                )
                routes[-1]["unavailable_limits"].append("tool_use_rounds")
            continue
        endpoint = composed.endpoints[lens.endpoint]
        routes.append({
            "lens": lens.name, "route": lens.route, "endpoint": endpoint.name,
            "url": endpoint.url, "protocol": endpoint.protocol, "profile": endpoint.profile,
            "model": lens.model, "upstream_model": lens.upstream_model,
            "family": lens.family, "trusted_echo": endpoint.trusted_echo,
            "options": dict(lens.options), "max_output_tokens": lens.max_output_tokens,
            "context_window_tokens": lens.context_window_tokens,
            "max_context_bytes": input_budget.byte_limit(
                composed.settings.get("max_context_bytes"), lens.context_window_tokens
            ),
            "input_token_accounting": input_budget.METHOD if
                lens.context_window_tokens is not None else "serialized_bytes_only",
            "context_framing_tokens": input_budget.FRAMING_TOKENS if
                lens.context_window_tokens is not None else None,
            "final_output_reserve": run.final_output_reserve(
                composed.settings.get("lens_token_cap"), lens.max_output_tokens
            ),
            "credential_ref_digest": hashlib.sha256(endpoint.api_key_ref.encode()).hexdigest(),
        })
    discovery = run.discovery_limits(composed.settings)
    limits = {key: composed.settings.get(key, default) for key, default in {
        "lens_token_cap": None, "max_requests": discovery.requests,
        "max_tool_calls": discovery.tools,
        "max_tool_bytes": None, "max_context_bytes": None, "watchdog_seconds": None,
    }.items()}
    descriptor = {"routes": routes, "limits": limits}
    return {
        "schema_version": 1, "kind": "synthetic_capability_check",
        "configuration": descriptor,
        "configuration_digest": hashlib.sha256(
            json.dumps(descriptor, sort_keys=True).encode()
        ).hexdigest(),
        "status": "untested", "checked_at": None,
        "scope": "API: native read, continuation and structured final. "
                 "CLI: structured final only; Codex, AGY and Muse always limited because "
                 "complete tool-refusal receipts are unavailable. Not review quality.",
    }


def _fixture(root: Path) -> None:
    root.chmod(0o700)
    (root / "app.py").write_text("def add(a, b):\n    return a + b\n")
    gitsafe.init_fixture(root)


def _engine(item: wiring.Composed, lens: Lens, diff: bool) -> str:
    runner = item.runners[lens.name]
    return ("pi" if diff and isinstance(runner, pi_engine.Runner)
            and not runner.reason else "native")


def _software(item: wiring.Composed, lens: Lens, engine: str) -> str:
    runner = item.runners[lens.name]
    runtime = runner.runtime if isinstance(runner, pi_engine.Runner) else None
    return check_history.software(lens, engine, runtime)


def _bind(item: wiring.Composed) -> wiring.Composed:
    lens, = item.panel
    engine = _engine(item, lens, True)
    stamp = _software(item, lens, engine)

    def guard() -> None:
        item.ensure_current()
        if stamp != _software(item, lens, engine) or panel.unavailable(lens):
            raise config.ConfigError("Reviewer software changed. Confirm a fresh test.")

    return replace(item, ensure_current=guard)


def prepare(
    names: Sequence[str], request: transport.RequestFn, *, engine: str,
) -> tuple[wiring.Composed, ...]:
    """Freeze only the named operator routes before showing the usage prompt."""
    if not names or len(set(names)) != len(names):
        raise config.ConfigError("Select one or more distinct saved reviewer IDs")
    settings = config.user_settings(environ=os.environ, flags={})
    items = tuple(_bind(wiring.compose(
        config.global_path(os.environ).parent, environ=os.environ, flags={"panel": [name]},
        request=request, endpoint_settings=settings, resolve_keys=False,
        diagnostic=True, engine=engine,
    )) for name in names)
    for item in items:
        item.ensure_current()
    return items


def _scope(item: wiring.Composed, lens: Lens, diff: bool) -> str:
    runner = item.runners[lens.name]
    if (lens.transport == "api" and isinstance(runner, pi_engine.Runner)
            and runner.choice == "auto" and runner.reason):
        # Automatic tests use the strongest observable fixture on a Native API.
        return "read"
    if diff:
        return "diff"
    return "read" if lens.transport == "api" else "final"


def preview(items: Sequence[wiring.Composed], *, diff: bool) -> list[str]:
    from glovesoff import access

    lines = ["Synthetic code only. Uses account quota or API spend."]
    for item in items:
        lens, = item.panel
        engine = _engine(item, lens, diff)
        route = access.route(lens, item.endpoints, "" if engine == "pi" else "Native")
        lines.extend([
            f"{lens.name} · {lens.model} · {route['engine']} · {route['billing']}",
            f"Via {', '.join(item.destinations)}",
            check_history.SCOPES[_scope(item, lens, diff)],
        ])
        if route["upstream"] != lens.model:
            lines.append(f"Upstream · {route['upstream']}")
        if panel.mode(item.settings, lens) == "ask":
            lines.append("Ask first · this test only")
        if lens.transport in ("codex_cli", "muse_cli", "agy_cli"):
            lines.append("Limited result · exact reads and refusals unknown")
        if route["warning"]:
            lines.append(route["warning"])
        if "catalog" in item.updates.values():
            lines.append("Check model catalog after confirmation")
    return lines


_RECOVERY = "Check sign-in, quota, model and route before retrying."


def _assess(review_dir: Path, row: dict[str, Any], diff: bool) -> dict[str, Any]:
    # A runner's free-form error may quote private account or provider text.
    # Capability summaries are also rendered by setup and the JSON CLI.
    row = dict(row, diagnostic="" if row["status"] in ("completed", "limited") else _RECOVERY)
    if row.get("transport") in ("codex_cli", "agy_cli", "muse_cli"):
        final = (row["status"] == "limited"
                 and row["termination"] == "cli_receipts_unavailable")
        return {
            **row, "structured_completion": final, "native_read": None,
            "read_receipts": "unavailable", "tool_refusal_receipts": "unavailable",
            "status": "limited" if final else "failed",
            "discovery_status": row["status"],
            "scope": "Vendor final; exact reads and clean completion unverified",
            "observed_reads": row.get("metadata", {}).get("observed_reads", []),
        }
    if diff or row.get("transport") == "claude_cli":
        return {
            **row, "structured_completion": row["status"] == "completed",
            "native_read": None, "read_receipts": "unavailable",
            "status": "passed" if row["status"] == "completed" else "failed",
            "discovery_status": row["status"],
            "scope": check_history.SCOPES["diff" if diff else "final"],
        }
    events = [json.loads(line) for line in
              (review_dir / row["evidence"]).read_text().splitlines()]
    reads = [event for event in events if
             event.get("event") == "tool" and event.get("tool") == "read_file"
             and event.get("ok") and event.get("path") == "app.py"
             and event.get("digest")]
    lines = {line for event in reads for start, end in event.get("ranges", [])
             for line in range(start, end + 1)}
    read = {1, 2} <= lines and any("return a + b" in event.get("text", "") for event in reads)
    passed = row["status"] == "completed" and row["requests"] >= 2 and read
    return {
        **row, "status": "passed" if passed else "failed", "discovery_status": row["status"],
        "structured_completion": row["status"] == "completed",
        "successful_fixture_read": bool(read), "scope": check_history.SCOPES["read"],
        "diagnostic": row["diagnostic"] or ("" if passed else
            "native read/continuation/finalization was not established"),
    }


async def _attempt(
    item: wiring.Composed, lens: Lens, evidence: Path, *, diff: bool,
) -> dict[str, Any]:
    if item.diagnostic:
        item.ensure_current()
        item.refresh()
        item.ensure_current()
        item.unlock()
    with tempfile.TemporaryDirectory(prefix="glovesoff-doctor-") as directory:
        repo = Path(directory)
        await run._joined_thread(lambda: _fixture(repo))
        if diff:
            (repo / "app.py").write_text("def add(a, b):\n    return a - b\n")
        try:
            outcome = await review.review(
                repo, kind="diff" if diff else "code",
                settings=dict(item.settings, panel=[lens.name]),
                lens_call=item.lens_call, run_root=evidence, runners=item.runners,
                authorize=(lambda _: item.ensure_current()) if item.diagnostic else None,
                before_dispatch=item.ensure_current if item.diagnostic else None,
                focus="Check the arithmetic change." if diff else
                "This is a synthetic compatibility check. You MUST read app.py "
                "using your available read tools on current/app.py for CLI, "
                "then return a valid structured final. Its contents "
                "are available through source tools. Do not invent a finding.",
            )
            review_dir = outcome.run_dir
        except run.RunError as exc:
            if exc.run_dir is None:
                raise
            review_dir = exc.run_dir
        row, = json.loads((review_dir / "run.json").read_text())["lenses"]
        if row["lens"] != lens.name:
            raise config.ConfigError("Unexpected diagnostic reviewer")
        checked = _assess(review_dir, row, diff)
        checked["review_artifacts"] = str(review_dir)
        return checked


async def check(
    composed: wiring.Composed, *, run_root: Path | None = None, diff: bool = False,
    additional: Sequence[wiring.Composed] = (),
) -> dict[str, Any]:
    """One private record for the approved batch, persisted after each isolated attempt."""
    items = [(item, lens) for item in (composed, *additional) for lens in item.panel]
    evidence = run.new_run_dir(run_root or run._state_root() / "checks")
    result = describe(composed)
    if additional:
        descriptor = result["configuration"]
        for item in additional:
            descriptor["routes"].extend(describe(item)["configuration"]["routes"])
        result["configuration_digest"] = hashlib.sha256(
            json.dumps(descriptor, sort_keys=True).encode()
        ).hexdigest()
    result["identities"] = {
        lens.name: route_digest(lens, item.endpoints.get(lens.endpoint))
        for item, lens in items
    }
    rows: list[dict[str, Any]] = []
    for item, lens in items:
        engine = _engine(item, lens, diff)
        rows.append({
            "lens": lens.name, "model": lens.model, "runner": lens.runner,
            "endpoint": lens.endpoint, "engine": engine, "status": "pending",
            "software": _software(item, lens, engine), "test": _scope(item, lens, diff),
            "scope": check_history.SCOPES[_scope(item, lens, diff)],
        })
    if diff:
        result["scope"] = (
            "Synthetic diff. Checks structured completion and actual engine only."
            if all(r["test"] == "diff" for r in rows)
            else "Synthetic fixtures. Scope is recorded per reviewer."
        )
    result.update(status="incomplete", checked_at=datetime.now(UTC).isoformat(),
                  artifacts=str(evidence), reviewers=rows)

    def persist() -> None:
        config.atomic_write(evidence / "capability.json", json.dumps(result, indent=2).encode())

    persist()
    try:
        for (item, lens), row in zip(items, rows, strict=True):
            row.update(status="running", checked_at=datetime.now(UTC).isoformat())
            persist()
            try:
                native_stamp = _software(item, lens, "native")
                checked = await _attempt(item, lens, evidence, diff=row["test"] == "diff")
                row.update(checked)
                actual = checked.get("metadata", {}).get("engine", row["engine"])
                if actual != row["engine"]:
                    row.update(engine=actual,
                               software=native_stamp if actual == "native" else "")
                if len(items) == 1:
                    result["review_artifacts"] = row["review_artifacts"]
            except Exception as exc:
                message = _RECOVERY
                if (lens.transport == "muse_cli"
                        and "no active subscription allowance" in str(exc)):
                    message = ("Muse reports no active subscription allowance. "
                               "Check your plan before retrying.")
                row.update(status="failed", diagnostic=message)
                if len(items) == 1:
                    result["diagnostic"] = row["diagnostic"]
            persist()
            if item.diagnostic:
                try:
                    item.ensure_current()
                except wiring.REFUSALS:
                    result["diagnostic"] = "Settings changed. Confirm a new test."
                    break
        result["status"] = (
            "failed" if any(r["status"] not in ("passed", "limited") for r in rows)
            else "limited" if any(r["status"] == "limited" for r in rows) else "passed"
        )
    except (asyncio.CancelledError, KeyboardInterrupt):
        result["diagnostic"] = "Capability check interrupted. Completed checks were saved."
        raise
    finally:
        for row in rows:
            if row["status"] == "running":
                row.update(status="interrupted", diagnostic="Interrupted during test")
            elif row["status"] == "pending":
                row.update(status="skipped", diagnostic="Batch stopped before this test")
        persist()
    return result
