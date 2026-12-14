"""Adversarial discovery; the invoking host session verifies the candidates."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from pathlib import Path

from glovesoff import context, panel, pi_engine, provenance, report, snapshot
from glovesoff import run as run_mod
from glovesoff import target as target_mod
from glovesoff.costs import Ledger, RoleUsage
from glovesoff.findings import Candidate
from glovesoff.registry import Lens


class ReviewError(Exception):
    """A review that cannot start."""


@dataclass(frozen=True)
class ReviewOutcome:
    candidates: tuple[Candidate, ...]
    run_dir: Path
    ledger: Ledger
    exit_code: int = 0
    status: str = "complete"


def _plan_target(repo: Path, requested: Path) -> str:
    """Canonicalize the checkout prefix, preserving every path component inside it."""
    try:
        # A spelling such as /var/... or a user alias may identify this same checkout.
        # Choose the OUTERMOST matching prefix so an in-tree link back to the root
        # cannot masquerade as an external checkout alias and evade link exclusion.
        prefix = next(
            (p for p in reversed((requested, *requested.parents)) if p.resolve() == repo),
            None,
        )
        if prefix is None:
            raise ReviewError("plan target must be source inside the repository")
        parts = requested.relative_to(prefix).parts
        current = repo
        for index, part in enumerate(parts):
            if part == ".git" or (part == ".." and current == repo):
                raise ReviewError("plan target must be source inside the repository")
            current = current.parent if part == ".." else current / part
            if current.is_symlink():
                raise ReviewError(
                    "plan target must not traverse a symlink inside the repository"
                )
            if index < len(parts) - 1 and not current.is_dir():
                raise ReviewError("plan target has a missing or non-directory path component")
        return current.relative_to(repo).as_posix()
    except (OSError, RuntimeError) as exc:
        raise ReviewError("plan target path cannot be resolved") from exc


def prepare(
    repo: Path, target: str | None, kind: str | None, focus: str | None,
    *, chat_text: str | None = None,
) -> tuple[Path, str, str | None, str | None]:
    original = repo.resolve()
    repo = target_mod.repository_root(original, text_only=chat_text is not None)
    if chat_text is not None:
        if target is not None or kind is not None:
            raise ReviewError("Choose either conversation text or a repository target")
        return repo, "plan", snapshot.CHAT_FILE, focus
    if kind == "plan":
        if not target or not target.strip():
            raise ReviewError("plan review requires an explicit repository file target")
        target = _plan_target(repo, original / target)
    elif (not target_mod.revision_intent(target, kind)
          and target is not None and (original / target).exists()):
        located = (original / target).resolve()
        if not located.is_relative_to(repo) or ".git" in located.relative_to(repo).parts:
            raise ReviewError("target must be source inside the repository")
        target = located.relative_to(repo).as_posix()
    resolved = target_mod.classify(target, repo, kind=kind)
    if resolved not in ("diff", "code", "plan", "commit", "range", "pr"):
        raise ReviewError(
            f"target kind {resolved!r} is recognised but not yet supported; "
            "only working-tree diffs, existing code, plans, commits and ranges can be reviewed "
            "in this version"
        )
    if resolved == "diff" and target and target.lower() not in ("diff", "changes", "staged"):
        raise ReviewError("--kind diff does not accept a path; use --focus or --kind code")
    if resolved == "code" and target and not (repo / target).exists():
        raise ReviewError("code target does not exist inside the repository")
    if resolved == "code" and target:
        focus = f"Review existing code at {target}. Trace its relevant callers and tests." + (
            f"\n{focus}" if focus else ""
        )
    return repo, resolved, target, focus


def validate_scope(snap: snapshot.Snapshot) -> None:
    if snap.kind == "code" and snap.review_target:
        path = snap.review_target.rstrip("/")
        if path != "." and not any(
            (name == path or name.startswith(path + "/")) and item.text is not None
            for name, item in snap.files.items()
        ):
            raise ReviewError("selected code is outside the eligible capture")


def needs_paths(lenses: Sequence[Lens]) -> bool:
    """These subscription tools can read a known file, but cannot list or search."""
    return any(lens.transport in ("agy_cli", "muse_cli") for lens in lenses)


def seed_limit(
    snap: snapshot.Snapshot, lenses: Sequence[Lens],
    runners: Mapping[str, run_mod.ReviewerRunner] | None, limits: run_mod.Limits,
) -> int | None:
    """Only Native needs its bounded prompt. Pi gets the plan and filtered Git pair."""
    if limits.context_bytes is not None:
        return limits.context_bytes
    ceilings = []
    for lens in lenses:
        runner = runners.get(lens.name) if runners else None
        if isinstance(runner, pi_engine.Runner) and not runner.fallback(
            run_mod.Investigation(lens, "", 1, 1, source=snap)
        ):
            continue
        if (bound := limits.byte_limit(lens)) is not None:
            ceilings.append(bound)
    return min(ceilings, default=None)


@dataclass(frozen=True)
class Approval:
    basis: str
    recheck: Callable[[], None]


async def review(
    repo: Path,
    *,
    target: str | None = None,
    kind: str | None = None,
    focus: str | None = None,
    settings: Mapping[str, object],
    lens_call: run_mod.CallFn | None = None,
    runners: Mapping[str, run_mod.ReviewerRunner] | None = None,
    run_root: Path | None = None,
    tracked_only: bool = False,
    plan_only: bool = False,
    chat_text: str | None = None,
    with_code: bool = False,
    authorize: Callable[[snapshot.Snapshot], Approval | None] | None = None,
    before_dispatch: Callable[[], None] | None = None,
) -> ReviewOutcome:
    """Persist an unverified handoff. Completion means discovery finished."""
    repo, resolved, target, focus = prepare(repo, target, kind, focus, chat_text=chat_text)
    plan_only = plan_only or (chat_text is not None and not with_code)
    plan = panel.dispatch_plan(settings)
    limits = run_mod.discovery_limits(settings)
    token_cap = run_mod.configured(settings, "lens_token_cap")
    watchdog = run_mod.watchdog_seconds(settings)
    bounds = (limits.requests, limits.tools, limits.tool_bytes, limits.context_bytes,
              token_cap, watchdog)
    if any(value is not None and value <= 0 for value in bounds):
        raise ReviewError("discovery limits must be positive")
    ledger = Ledger()
    capture = snapshot.materialize(repo, resolved, target=target, tracked_only=tracked_only,
                                   plan_only=plan_only, chat_text=chat_text)
    entering = asyncio.create_task(run_mod._joined_thread(capture.__enter__))
    try:
        snap = await asyncio.shield(entering)
    except asyncio.CancelledError:
        try:
            entering.cancel()
            await entering
        finally:
            await run_mod._joined_thread(lambda: capture.__exit__(None, None, None))
        raise
    run_dir: Path | None = None
    try:
        snap = replace(snap, review_target=target, review_focus=focus)
        validate_scope(snap)
        built = context.build(snap, target=target, focus=focus,
                              limited_tools=needs_paths(plan.lenses),
                              byte_ceiling=seed_limit(snap, plan.lenses, runners, limits))
        approval = None
        if authorize is not None:
            if plan_only:
                # A native confirmation must not block status polling on the MCP loop.
                approval = await run_mod._joined_thread(lambda: authorize(snap))
            else:
                approval = authorize(snap)
        # Keep the exact user input for authorization and reporting. Give discovery
        # runners the same formatted brief that accompanies the captured evidence.
        if built.brief:
            snap = replace(snap, review_focus=built.brief)
        for lens in plan.lenses:
            try:
                runner = run_mod.reviewer_for(lens, lens_call, runners)
                await runner.preflight(run_mod.Investigation(
                    lens=lens, context_text=built.text, source=snap,
                    token_cap=token_cap, limits=limits,
                    watchdog_seconds=watchdog,
                ))
            except ValueError as exc:
                raise ReviewError(
                    f"reviewer {lens.name!r} initial request preflight: {exc}"
                ) from exc
        # Vendor preflight can take time. A permission or routing change during
        # preflight must still stop the entire panel before any source is sent.
        if before_dispatch is not None:
            before_dispatch()
        if approval is not None:
            approval.recheck()
        run_dir = run_mod.new_run_dir(run_root)
        run_mod.write_private(run_dir / "context.md", built.text)
        run_mod.write_private(run_dir / "manifest.json", json.dumps(snap.manifest(), indent=2))
        provenance.write_record(run_dir, snap.fingerprint, repo, revision=snap.revision,
                                pull_request=snap.pull_request)
        results = await run_mod.dispatch(
            plan.lenses,
            context_text=built.text,
            call=lens_call,
            runners=runners,
            token_cap=token_cap,
            watchdog_seconds=watchdog,
            trusted_echo=settings.get("trusted_echo") is True,
            source=snap,
            run_dir=run_dir,
            limits=limits,
        )
        for result in results:
            for usage in result.turn_usage or (result.usage,):
                ledger.add(RoleUsage("lens", result.lens, result.model, usage, result.billing))
        candidates = tuple(c for result in results for c in result.candidates)
        run_mod.write_artifacts(run_dir, results, built.text)
        run_mod.write_private(
            run_dir / "ledger.json",
            json.dumps(
                {
                    "metered_total": ledger.metered_total(),
                    "has_unknown": ledger.has_unknown(),
                    "by_role": ledger.by_role(),
                    "subscription_reviewers": ledger.subscription_seats(),
                },
                indent=2,
            ),
        )
        if not any(result.usable for result in results):
            reasons = "; ".join(f"{r.lens}: {r.diagnostic}" for r in results)
            raise run_mod.RunError(
                f"every lens failed, so there is no review: {reasons}", run_dir=run_dir
            )
        raw_ceiling = settings.get("run_dollar_ceiling")
        ceiling = None if raw_ceiling is None else float(str(raw_ceiling))
        payload = report.build(
            candidates,
            results=results,
            ledger=ledger,
            authors=plan.authors,
            omitted=built.omitted,
            ceiling=ceiling,
        )
        payload.update(
            context=context.coverage(built, snap),
            target={"kind": resolved, "path": target, "focus": focus},
            source_access=(results[0].source_access if
                           len({r.source_access for r in results}) == 1 else "mixed"),
            manifest="manifest.json",
            manifest_digest=snap.fingerprint.tracked_digest,
            excluded_source=sum(f.text is None for f in snap.files.values()),
        )
        if resolved == "plan":
            payload["target"]["artifact"] = context.plan_artifact(snap, target)
        if snap.plan_only:
            payload["target"]["plan_only"] = True
        if snap.from_chat:
            payload["target"]["from_chat"] = True
        if approval is not None:
            payload["approval_basis"] = approval.basis
        elif snap.plan_only and authorize is not None:
            payload["approval_basis"] = "one-time local approval"
        if snap.revision:
            payload["target"]["revision"] = snap.revision.metadata()
        if snap.pull_request:
            payload["target"]["pull_request"] = snap.pull_request.metadata()
        run_mod.write_private(
            run_dir / "host-review.json",
            json.dumps(
                {
                    "schema_version": 1,
                    "status": "pending",
                    "freshness": "not_checked",
                    "dispositions": [
                        {
                            "claim_id": c.claim_id,
                            "lens": c.lens,
                            "disposition": "pending",
                            "evidence": [],
                            "counter_evidence": [],
                            "action": "",
                            "uncertainty": "",
                        }
                        for c in candidates
                    ],
                },
                indent=2,
            ),
        )
        run_mod.write_atomic(run_dir / "report.json", report.render_json(payload))
        # The Markdown report is the completion marker, written last.
        run_mod.write_atomic(run_dir / "report.md", report.render_markdown(payload))
    except asyncio.CancelledError as exc:
        if run_dir is not None:
            run_mod.write_private(
                run_dir / "interrupted.json", json.dumps({"status": "interrupted"})
            )
            exc.run_dir = run_dir  # type: ignore[attr-defined]
        raise
    finally:
        await run_mod._joined_thread(lambda: capture.__exit__(None, None, None))
    assert run_dir is not None
    return ReviewOutcome(candidates=candidates, run_dir=run_dir, ledger=ledger,
                         status=payload["outcome"])
