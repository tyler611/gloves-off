"""Local previews and operator decisions. No provider credential or network needed."""

from __future__ import annotations

import hashlib
import json
import re
import sys
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import asdict, replace
from pathlib import Path
from typing import Any

import typer

from glovesoff import (
    chat_review,
    config,
    context,
    panel,
    permissions,
    pi_engine,
    pi_runtime,
    plan_action,
    private,
    registry,
    review,
    run,
    snapshot,
    web,
    wiring,
)
from glovesoff.registry import Lens
from glovesoff.transport import Endpoint

_ONCE = re.compile(r"text-(?:full-)?once-[0-9a-f]+")


def digest(data: object) -> str:
    return hashlib.sha256(json.dumps(data, sort_keys=True).encode()).hexdigest()


def warning(lens: Lens) -> str:
    if lens.transport == "claude_cli" and (
        lens.model == "fable" or lens.model.startswith("claude-fable-")
    ):
        return "Fable may use paid usage credits depending on plan and remaining quota"
    if lens.transport in ("agy_cli", "muse_cli"):
        from glovesoff import agy_isolation, muse_isolation

        adapter = agy_isolation if lens.transport == "agy_cli" else muse_isolation
        if lens.model != adapter.MEASURED_MODEL:
            return "Isolation controls unmeasured on this model"
    return ""


def route(lens: Lens, endpoints: Mapping[str, Endpoint], reason: str) -> dict[str, Any]:
    api = lens.transport == "api"
    service = lens.transport.removesuffix("_cli")
    endpoint = endpoints.get(lens.endpoint) if api else None
    supported = service not in {"codex", "agy", "muse"} or sys.platform == "darwin"
    return {
        "id": lens.name,
        "provider": (
            "Together"
            if endpoint and endpoint.url == registry.DEFAULT_ENDPOINT
            else endpoint.profile
            if endpoint
            else service
        ),
        "model": lens.model,
        "family": lens.family,
        "destination": config.destination(endpoint)
        if endpoint
        else lens.runner or "unconfigured",
        "upstream": lens.upstream_model or ("unknown" if api else lens.model),
        "account": "API" if api else lens.runner,
        "billing": "metered or unknown" if api else "subscription",
        "warning": warning(lens),
        "platform": "macOS" if service in {"codex", "agy", "muse"} else "POSIX",
        "supported": supported,
        "engine": "native" if reason else "pi",
        "reason": reason or "stock Pi",
        **({"claude_turns": lens.max_turns} if not reason and service == "claude" else {}),
    }


def reviewer_choices(
    settings: Mapping[str, Any], operator: Mapping[str, Any],
    host: str | None, exclusions: Sequence[str], environ: Mapping[str, str],
) -> dict[str, Any]:
    """Return the same credential-free menu to the skill and standalone MCP."""
    if not panel.set_up(operator, settings):
        raise panel.UnknownReviewer(panel.NOT_SET_UP)
    choices = panel.choices_for(settings, operator, host, exclusions)
    runtime = (pi_runtime.installed(environ)
               if any(pi_engine.eligible(lens) for lens in choices.additions) else None)
    endpoints = config.endpoints(operator)
    rows = []
    for lens in choices.additions:
        reason = pi_engine.native_reason(lens, runtime, "auto")
        row = route(lens, endpoints, reason)
        unavailable = panel.unavailable(lens)
        mode = panel.mode(operator, lens)
        row.update(
            lens=lens.name, transport=lens.transport, runner=lens.runner,
            web_search=web.state(operator, lens.transport, row["engine"]),
            sight=lens.sight, stance=lens.stance, enabled=lens.enabled,
            endpoint=lens.endpoint, route=lens.route, upstream_model=lens.upstream_model,
            engine_reason=reason or "stock Pi, subject to target preflight",
            selection=mode, preferred=lens.name == choices.host.reviewer,
            access="unchecked", unavailable=unavailable,
            automatic=mode == "automatic" and not unavailable,
            duplicates=[peer.name for peer in choices.additions
                        if peer != lens and panel.duplicates(lens, peer, operator)],
        )
        rows.append(row)
    primary = [row for row in rows if row["id"] in {item.name for item in choices.primary}]
    for primary_row in primary:
        primary_row["compatible_additions"] = [
            extra["id"] for extra in rows if extra["id"] != primary_row["id"]
            and extra["id"] not in primary_row["duplicates"] and not extra["unavailable"]
        ]
    return {
        "host": choices.host.name, "family": choices.host.family, "choices": primary,
        "additions": rows, "excluded_families": sorted(choices.authors),
        "availability_checked": False,
        "council_available": any(
            first["automatic"] and extra["automatic"] and first["id"] != extra["id"]
            and extra["id"] not in first["duplicates"]
            for first in primary for extra in rows
        ),
    }


def describe(
    repo: Path,
    composed: wiring.Composed,
    snap: snapshot.Snapshot,
    *,
    purpose: str = "discovery",
) -> dict[str, Any]:
    rows = []
    for lens in composed.panel:
        runner = composed.runners[lens.name]
        assert isinstance(runner, pi_engine.Runner)
        reason = runner.fallback(
            run.Investigation(lens, "", 1, 1, source=snap, purpose=purpose)
        )
        if reason and runner.choice == "pi":
            raise config.ConfigError(f"{lens.name}: {reason}")
        row = route(lens, composed.endpoints, reason)
        if not row["supported"]:
            raise config.ConfigError(f"{lens.name} requires {row['platform']}")
        if not reason:
            row["pi_limits"] = runner.policy.explicit()
            row["seat_budget"] = "pi_default"
            if lens.context_window_tokens is not None:
                row["context_window_tokens"] = lens.context_window_tokens
        row["selection"] = panel.mode(composed.settings, lens)
        row["engine_policy"] = runner.choice
        row["web_search"] = web.state(composed.settings, lens.transport, row["engine"])
        row["updates"] = composed.updates.get(lens.name, "pin")
        rows.append(row)
    files = {n for n, f in snap.files.items() if f.text is not None}
    base = {n for n, f in snap.base_files.items() if f.text is not None}
    excluded = Counter(f.reason for f in snap.files.values() if f.text is None)
    changed = [
        n
        for n in (files | base) - snap.untracked
        if snap.files.get(n) != snap.base_files.get(n)
    ]
    plan = panel.dispatch_plan(composed.settings)
    return {
        **({"plan_only": True} if snap.plan_only else {}),
        **({"artifact": context.plan_artifact(snap, snap.review_target)}
           if snap.plan_only or snap.from_chat else {}),
        **({"from_chat": True} if snap.from_chat else {}),
        **({"private_folder": True} if snap.from_chat and private.load(repo).whole else {}),
        **({"standalone": True} if snap.policy == snapshot.TEXT_POLICY else {}),
        "reviewers": rows,
        "selection_reason": composed.selection.selection_reason if composed.selection else "",
        "confirmation": (
            "one-time" if any(r["selection"] == "ask" or r["warning"]
                              or r["billing"] != "subscription" for r in rows)
            or snap.kind != "diff" or not snap.policy.endswith(":tracked-only")
            or purpose != "discovery" else "matching project permission or one-time"
        ),
        "revision": snap.revision.metadata() if snap.revision else None,
        "pull_request": snap.pull_request.metadata() if snap.pull_request else None,
        "repository": str(repo.resolve()),
        "repository_id": snap.fingerprint.repo_key,
        "purpose": purpose,
        "excluded_families": sorted(plan.authors),
        "authorship": ("operator exclusions only" if plan.authors else "unknown"),
        "dropped": sorted(
            set(composed.settings.get("panel", ())) - {lens.name for lens in composed.panel}
        ),
        "target": snap.review_target,
        "kind": snap.kind,
        "focus": snap.review_focus,
        "head": snap.head_ref,
        "base": snap.base_ref,
        "capture": digest(asdict(snap.fingerprint)),
        "tracked_only": snap.policy.endswith(":tracked-only"),
        "eligible_current": len(files),
        "eligible_base": len(base),
        "tracked_changes": len(changed),
        "untracked": sorted(snap.untracked & files),
        "excluded": dict(excluded),
        "excluded_base": dict(
            Counter(f.reason for f in snap.base_files.values() if f.text is None)
        ),
        "scope": ("Selected excerpt and all eligible project files, including supporting code."
                  if snap.from_chat and not snap.plan_only else
                  "Only the selected excerpt and any focus. No repository files or history."
                  if snap.from_chat else
                  "Only the named plan. No supporting files or repository history."
                  if snap.plan_only else
                  "All eligible current and base files can be read, including "
                  "supporting files."),
        "limits": ({**asdict(run.discovery_limits(composed.settings)),
                     "completion_tokens": composed.settings.get("lens_token_cap"),
                     "watchdog_seconds": composed.settings.get("watchdog_seconds")}
                   if any(r["engine"] == "native" for r in rows) else {}),
        "approval": "required before dispatch",
    }


def preview(
    repo: Path,
    composed: wiring.Composed,
    target: str | None,
    kind: str | None,
    focus: str | None,
    tracked_only: bool,
    *,
    manifest: bool = False, plan_only: bool = False,
    save: str = "", chat_text: str | None = None, with_code: bool = False,
) -> dict[str, Any]:
    repo, resolved, target, focus = review.prepare(
        repo, target, kind, focus, chat_text=chat_text
    )
    plan_only = plan_only or (chat_text is not None and not with_code)
    with snapshot.materialize(repo, resolved, target=target, tracked_only=tracked_only,
                              plan_only=plan_only, chat_text=chat_text) as snap:
        snap = replace(snap, review_target=target, review_focus=focus)
        review.validate_scope(snap)
        limits = run.discovery_limits(composed.settings)
        built = context.build(
            snap,
            target=target,
            focus=focus,
            limited_tools=review.needs_paths(composed.panel),
            byte_ceiling=review.seed_limit(snap, composed.panel, composed.runners, limits),
        )
        data = describe(repo, composed, snap)
        if chat_text is not None and save:
            raise config.ConfigError("A selected excerpt requires a trusted chat preview")
        if save:
            confirm(composed, data, interactive=True, save=save)
            data["approval"] = "saved " + save
        else:
            standalone = data.get("standalone")
            chat = chat_review.preview(composed, data)
            eligible = _project_eligible(data)
            data["project_eligible"] = eligible
            match = ""
            if ((chat_text is None or (standalone and not chat))
                    and permissions.directory().exists()):
                if eligible and permissions.valid(_receipt(composed, data, True), True):
                    match = "project"
                elif permissions.valid(_receipt(composed, data, False), False):
                    match = "one-time"
            data["matched_permission"] = match or None
            data["approval_guidance"] = (
                f"Matching {match} permission found. Gloves Off checks again at dispatch."
                if match
                else "Before dispatch, confirm locally. Agents wait for you to run "
                f"{permissions.command('approve <ID>')} in Terminal or use "
                f"{permissions.command('setup')} → Permissions & approvals "
                "within 10 minutes."
                + (" Eligible for a tracked project rule." if eligible else " One-time only.")
            )
            if ((not chat or (match and not composed.named)) and not standalone
                    and chat_text is None and composed.selection
                    and composed.selection.automatic):
                # Bind the original preview before adding display-only UI hints.
                data["preview_id"] = _receipt(composed, data, False).name
            if chat_text is not None and not chat:
                # A selected excerpt is never saved in a ticket, so approval binds its
                # exact bytes and the caller repeats them once afterwards.
                data["preview_id"] = _text_once(composed, data)
                data["approval_guidance"] = (
                    "Repeat the exact text with this preview_id as chat_request. "
                    "Selected text without a matching chat delegation requires one local "
                    "confirmation. After approval, resubmit the same input and preview_id "
                    "once. No text is saved in a ticket."
                    + (" This folder is marked private, so every review from it asks."
                       if data.get("private_folder") else "")
                )
            elif composed.named and chat:
                data.update(
                    named_challenge=chat, confirmation="Signed user request required",
                    named_packet_sha256=composed.named.packet_digest,
                    approval_guidance="Only a trusted host can sign this exact preview. "
                    "Repeat the packet with its signature and the challenge as chat_request.",
                )
            elif not match and chat:
                data.update(
                    confirmation=chat_review.BASIS, approval="delegated to caller",
                    chat_request=chat, matched_permission="trusted-chat",
                    approval_guidance="Only for a direct user request, dispatch this exact "
                    f"preview once with --chat-request {chat} within ten minutes. "
                    "The agent determines user intent. No Gloves Off confirmation."
                    + (" Repeat structured chat unchanged. For raw text, repeat --from-chat "
                       "on the CLI or omit the cached MCP chat_text."
                       if chat_text is not None else ""),
                )
            elif not match and plan_action.match(composed, data):
                data.update(
                    confirmation="macOS · Review once", approval="local click required",
                    approval_guidance="Start this request to open the Mac confirmation. "
                    "Only Review once sends it. If unavailable use the returned local ticket.",
                )
            if (not chat and not match and composed.selection
                    and composed.selection.automatic
                    and (lapse := chat_review.lapsed(repo.resolve()))):
                data["saved_permission"] = f"No longer valid: {lapse}"
                data["approval_guidance"] += (
                    f" Your saved chat permission no longer applies: {lapse}. Save it again in "
                    f"{permissions.command('setup')} → Permissions & approvals."
                )
        data["context"] = context.coverage(built, snap)
        if manifest or plan_only:
            data["manifest"] = snap.manifest()
        return data


def terminal() -> bool:
    return sys.stdin.isatty() and sys.stderr.isatty()


def show(data: dict[str, Any]) -> str:
    lines = [
        f"{row['id']} · {row['model']} via {row['destination']} · {row['billing']} · "
        f"{row['engine']} ({row['reason']}) · {row['engine_policy']}"
        f" · upstream {row['upstream']}"
        + (
            f" · {row['claude_turns']} Claude calls max"
            if row.get("claude_turns") is not None
            else " · no Gloves Off call cap · time and provider limits apply"
            if "claude_turns" in row else ""
        )
        + (" · Pi controls timing" if row.get("seat_budget") == "pi_default" else "")
        + (" · explicit " + ", ".join(f"{k}={v}" for k, v in row["pi_limits"].items())
           if row.get("pi_limits") else "")
        + (" · no total Gloves Off token cap · metered calls can add cost"
           if row.get("account") == "API" and (
               "completion_tokens" not in row.get("pi_limits", {}) if row["engine"] == "pi"
               else data["limits"].get("completion_tokens") is None
           ) else "")
        + (f" · {web.label(row['web_search'])}" if row.get("web_search") else "")
        + (" · Ask first (confirm once)" if row.get("selection") == "ask" else "")
        + (f" · {row['warning']}" if row.get("warning") else "")
        + (" · check provider catalog after consent" if row.get("updates") == "catalog" else "")
        for row in data["reviewers"]
    ]
    if data.get("selection_reason"):
        lines.append(f"Agent's reason  {data['selection_reason']}")
    if data.get("confirmation"):
        lines.append(f"Approval  ·  {data['confirmation']}")
    lines += [
        f"{data['purpose']} · {data['repository']} · {data['kind']} {data['target'] or ''}",
        f"Base {data['base']} · head {data['head']} · authorship {data['authorship']}",
        f"{data['tracked_changes']} tracked changes · {data['eligible_current']} current "
        f"and {data['eligible_base']} base files · tracked only {data['tracked_only']}",
        "Untracked " + json.dumps(data["untracked"]),
        f"Excluded {data['excluded']} · base {data['excluded_base']}"
        f" · dropped {data['dropped']}",
        f"Excluded families {data['excluded_families']} · focus {data['focus']!r}",
        data["scope"],
        (f"Plan SHA-256 {data['artifact']['digest']}" if data.get("artifact") else
         "Use --manifest for the local file list or --tracked-only to narrow."),
        *([f"Native seed omissions {len(info['omitted_from_native_seed'])} · "
           f"{info['unlisted_paths']} paths outside guide. See --json for details."]
          if (info := data.get("context")) else []),
        *([data["approval_guidance"]] if data.get("approval_guidance") else []),
    ]
    return "\n".join(
        "".join(c if c.isprintable() else ascii(c) for c in line) for line in lines
    )


def _receipt(composed: wiring.Composed, data: dict[str, Any], recurring: bool) -> Path:
    composed.ensure_current()
    repo = Path(data["repository"])
    root = permissions.directory()
    if root.is_symlink() or (
        not data.get("standalone") and root.resolve().is_relative_to(repo)
    ):
        raise config.ConfigError("approval storage must be outside the reviewed repository")
    scope = dict(data)
    # Display-only additions must preserve existing receipts. The bound settings
    # already include selection policy. Reasons can change between tracked diffs.
    scope.pop("confirmation", None)
    scope.pop("approval_guidance", None)
    scope.pop("project_eligible", None)
    scope.pop("matched_permission", None)
    scope["reviewers"] = [
        # Search adds a use the earlier approval never covered, so only `search` is bound.
        {key: value for key, value in row.items() if key != "selection"
         and (key != "web_search" or value == web.ON)}
        for row in data["reviewers"]
    ]
    if recurring or not scope.get("selection_reason"):
        scope.pop("selection_reason", None)
    if recurring:
        for key in (
            "head",
            "base",
            "capture",
            "tracked_changes",
            "eligible_current",
            "eligible_base",
            "excluded",
            "excluded_base",
        ):
            scope.pop(key)
    binding = digest(
        [
            2,
            permissions.epoch(),
            scope,
            composed.settings,
            [asdict(lens) for lens in composed.panel],
            [asdict(composed.endpoints[k]) for k in sorted(set(composed.route.values()))],
        ]
    )
    return root / (("project-" if recurring else "once-") + binding)


def _text_once(composed: wiring.Composed, data: dict[str, Any]) -> str:
    prefix = "text-" if data.get("plan_only") else "text-full-"
    return prefix + _receipt(composed, data, False).name


def _allowed(path: Path, recurring: bool) -> bool:
    if not permissions.valid(path, recurring):
        return False
    if not recurring:
        permissions.consume(path)
    return True


def _project_eligible(data: dict[str, Any]) -> bool:
    return bool(
        data["tracked_only"]
        and data["kind"] == "diff"
        and data["purpose"] == "discovery"
        and not data["untracked"]
        and all(r["billing"] == "subscription" and r.get("selection") != "ask"
                for r in data["reviewers"])
        and not any(r.get("warning") for r in data["reviewers"])
    )


def confirm(
    composed: wiring.Composed, data: dict[str, Any], *, interactive: bool, save: str = "",
    request: permissions.ReviewRequest | None = None,
) -> review.Approval | None:
    """A host can act only within a separately saved delegation or local decision."""
    recurring = _project_eligible(data)
    if composed.named and composed.named.signature and (
        save or composed.resume_id or not composed.chat_request or data.get("standalone")
        or composed.chat_request.startswith("once-")
        or _ONCE.fullmatch(composed.chat_request)
    ):
        raise config.ConfigError("Signed requests require the exact named challenge")
    if data.get("from_chat") and not composed.chat_request and data["purpose"] == "discovery":
        raise config.ConfigError("A selected excerpt requires a trusted chat preview")
    if (data.get("standalone") and data["purpose"] == "discovery"
            and (_ONCE.fullmatch(composed.chat_request)
                 or not composed.chat_request.startswith("text-"))):
        if (save or composed.resume_id
                or composed.chat_request != _text_once(composed, data)):
            raise config.ConfigError("Repeat the exact standalone preview before review")
        request = None
    elif (data.get("from_chat") and data["purpose"] == "discovery"
          and _ONCE.fullmatch(composed.chat_request)):
        if (save or composed.resume_id
                or composed.chat_request != _text_once(composed, data)):
            raise config.ConfigError("Repeat the exact selected text and preview before review")
        request = None
    elif composed.chat_request.startswith("once-"):
        if (save or composed.resume_id or data.get("from_chat")
                or composed.chat_request != _receipt(composed, data, False).name):
            raise config.ConfigError("Preview changed. Check the exact capture again.")
        # This is only a digest. Normal local permission checks below still apply.
    elif composed.chat_request:
        if save or composed.resume_id:
            raise config.ConfigError("Use the chat preview only for the matching dispatch")
        return chat_review.authorize(composed, data)
    if save == "project" and not recurring:
        if any(r.get("selection") == "ask" for r in data["reviewers"]):
            raise config.ConfigError("Ask first reviewers require one-time approval")
        if any(r.get("warning") for r in data["reviewers"]):
            raise config.ConfigError("Fable and unmeasured models require one-time approval")
        raise config.ConfigError("Project rules require --tracked-only subscription diffs")
    once = _receipt(composed, data, False)
    if identifier := composed.resume_id:
        with permissions.locked():
            saved = permissions.resume(identifier, Path(data["repository"]))
            if (saved != request or once.name != permissions.read(identifier).binding
                    or once != _receipt(composed, data, False) or not _allowed(once, False)):
                raise config.ConfigError("Approved review changed. Request a fresh preview.")
        return None
    if not save and once.parent.exists():
        with permissions.locked():
            if once != _receipt(composed, data, False):
                raise config.ConfigError("Permissions changed. Preview again")
            if _allowed(once, False) or (
                recurring and _allowed(_receipt(composed, data, True), True)
            ):
                return None
    if not save and (action := plan_action.match(composed, data)):
        approval = plan_action.request_once(action, composed, data)
        if approval is not None:
            return approval
    if not interactive or not terminal():
        if data["purpose"] == "recruitment":
            raise config.ConfigError(
                "Local approval required. In your terminal run gloves-off recruit RUN_DIR "
                "--request QUESTION.json --authorize-once with the same request and exclusions"
            )
        with permissions.locked():
            if once != _receipt(composed, data, False):
                raise config.ConfigError("Permissions changed. Preview again")
            display = ({**data, "focus": "(bound to preview)"}
                       if data.get("standalone") or data.get("from_chat") else data)
            ticket = permissions.request(once.name, show(display), request)
        raise permissions.Required(ticket, repeat_input=request is None)
    typer.echo(show(data), err=True)
    message = {
        "once": "Allow one identical request within ten minutes",
        "project": ("Allow future matching tracked diffs and eligible tracked supporting files "
                    "here. Repeated reviews use subscription quota"),
        "": "Send this capture once and use these accounts",
    }[save]
    if not typer.confirm(message, default=False, err=True):
        raise config.ConfigError("Cancelled before dispatch")
    if once != _receipt(composed, data, False):
        raise config.ConfigError("Permissions changed. Preview again")
    if save:
        with permissions.locked():
            if once != _receipt(composed, data, False):
                raise config.ConfigError("Permissions changed. Preview again")
            if save == "project":
                reviewers = ", ".join(f"{r['id']} ({r['model']})" for r in data["reviewers"])
                permissions.project_grant(
                    _receipt(composed, data, True),
                    f"{data['repository']} · {reviewers} · tracked and supporting files",
                )
            else:
                permissions.grant(once)
    return None


def authorize(
    repo: Path,
    composed: wiring.Composed,
    snap: snapshot.Snapshot,
    *,
    interactive: bool,
    question: Mapping[str, Any] | None = None,
    focus: str | None = None,
) -> review.Approval | None:
    data = describe(repo, composed, snap, purpose="recruitment" if question else "discovery")
    if question:
        data["focus"] = json.dumps(question, sort_keys=True)
    request = None
    if composed.selection and not question:
        request = replace(composed.selection, target=snap.review_target, kind=snap.kind,
                          focus=focus, tracked_only=data["tracked_only"],
                          plan_only=snap.plan_only)
    decision = confirm(composed, data, interactive=interactive, request=request)
    if question is None:
        composed.refresh()
    composed.unlock()
    return decision
