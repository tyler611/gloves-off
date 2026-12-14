"""Resolve the rival reviewers shared by CLI and MCP."""

from __future__ import annotations

import os
import sys
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from glovesoff import config, hosts, independence, providers
from glovesoff.registry import (
    UNPROVABLE,
    Lens,
    default_lenses,
    infer_family,
)


class PanelError(Exception):
    """A panel this tool refuses to run."""


class UnknownReviewer(PanelError):
    """No defined reviewer matches a name, or none is available to choose automatically."""


@dataclass(frozen=True)
class Plan:
    lenses: tuple[Lens, ...]
    authors: frozenset[str]


def for_host(
    settings: Mapping[str, Any], host: str | None = None, also: Sequence[str] = (),
    reviewer: str | None = None,
) -> dict[str, Any]:
    """Select a host's registered rival plus exact additions, before author exclusions.

    Host identity is routing context, not an authorship claim. No host/additions leaves
    the saved panel intact; an explicit host replaces it for this invocation only.
    `reviewer` is the invoker's per-run replacement for the host's default rival. It comes
    only from a flag or tool argument and wins over `[host_reviewers]`. A sighted
    API route needs this explicit choice. Saved defaults keep their CLI restriction.
    """
    if not isinstance(also, list | tuple) or not all(isinstance(name, str) for name in also):
        raise PanelError("also must be a list of reviewer names")
    if reviewer is not None and not isinstance(reviewer, str):
        raise PanelError("host reviewer must be one reviewer name")
    if host is None:
        if also:
            raise PanelError("additional reviewers require --host")
        if reviewer is not None:
            raise PanelError("a host reviewer requires --host")
        return dict(settings)
    if not isinstance(host, str) or not host:
        raise PanelError("host must name a registered host")
    try:
        if "host_reviewers" in settings:
            config.check_host_reviewers(settings["host_reviewers"])
        chosen_host = hosts.get(settings, host)
        for name in also:
            config.check_name(name)
        if reviewer is not None:
            config.check_name(reviewer)
    except (config.ConfigError, hosts.HostError) as exc:
        raise PanelError(str(exc)) from exc
    default = reviewer if reviewer is not None else chosen_host.reviewer
    selected = {**settings, "panel": list(dict.fromkeys([default, *also]))}
    lenses = resolve_panel(selected)
    first = lenses[0]
    if not _rival(first, chosen_host, explicit=reviewer is not None):
        required = "CLI or sighted API reviewer" if reviewer is not None else "CLI reviewer"
        remedy = (
            "Choose a rival CLI or sighted API reviewer with --host-reviewer."
            if reviewer is not None
            else f"Set [host_reviewers].{host} (or [hosts.{host}].reviewer) to a "
            "registered rival runner."
        )
        raise PanelError(
            f"host {host!r} ({chosen_host.family}) requires a {required} "
            f"from another family; {default!r} uses "
            f"{first.transport} ({first.family}). {remedy}"
        )
    return selected


def _rival(lens: Lens, host: hosts.Host, *, explicit: bool) -> bool:
    if lens.family in (host.family, UNPROVABLE):
        return False
    return lens.transport in hosts.RIVAL_TRANSPORTS or (
        explicit and lens.transport == "api" and lens.sight == "sighted"
    )


def preview(
    settings: Mapping[str, Any], host: str | None, also: Sequence[str],
    reviewer: str | None, exclusions: Sequence[str], *, choices: bool,
    only: str | None = None, operator: Mapping[str, Any] | None = None,
) -> tuple[Lens, ...]:
    """Share CLI and MCP selection. The choices menu is never a dispatch plan."""
    if choices and only is not None:
        raise PanelError("cannot combine --reviewer with --choices")
    if not choices:
        if host is not None or only is not None:
            return dispatch_plan(select(settings, operator or {}, host, also, reviewer,
                                        only, exclusions)).lenses
        selected = for_host(settings, host, also, reviewer)
        return dispatch_plan(with_exclusions(selected, exclusions)).lenses
    if also or reviewer is not None:
        raise PanelError("--choices requires --host without --also or --host-reviewer")
    return choices_for(settings, operator if operator is not None else settings,
                       host, exclusions).primary


def resolve_panel(settings: Mapping[str, Any]) -> tuple[Lens, ...]:
    lenses = _apply_overrides(dict(default_lenses()), settings)
    disabled = set(settings.get("disabled_lenses") or [])
    disabled.update(name for name, mode in settings.get("reviewer_selection", {}).items()
                    if mode == "off")
    disabled |= {name for name, lens in lenses.items() if not lens.enabled}
    requested = settings.get("panel")
    chosen = (
        _requested(lenses, list(dict.fromkeys(requested)), disabled) if requested
        else [lens for name, lens in lenses.items() if name not in disabled]
    )
    if not chosen:
        raise PanelError("every lens is disabled; there is nothing to review with")
    for lens in chosen:
        if lens.family == UNPROVABLE:
            raise PanelError(
                f"lens {lens.name!r} resolves to model {lens.model!r}, whose family is "
                "UNPROVABLE; name a model with a known family"
            )
    return tuple(chosen)


def _apply_overrides(
    lenses: dict[str, Lens], settings: Mapping[str, Any]
) -> dict[str, Lens]:
    overrides = settings.get("lenses") or {}
    if not isinstance(overrides, Mapping):
        raise PanelError("'lenses' must be a table of per-lens settings")
    for name, spec in overrides.items():
        try:
            config._check_lens(Path("configuration"), name, spec)
        except config.ConfigError as exc:
            raise PanelError(str(exc)) from exc
        if not isinstance(spec, Mapping):
            raise PanelError(f"lens {name!r} settings must be a table")
        if name not in lenses:
            if not spec.get("model") and not spec.get("route") and not spec.get("runner"):
                raise PanelError(f"new lens {name!r} needs a model or route or runner")
            lenses[name] = Lens(name, "api", "", "sighted", "adversarial")
        if "route" in spec and ("model" in spec or "endpoint" in spec):
            raise PanelError(f"lens {name!r}: route cannot be combined with model/endpoint")
        changes: dict[str, Any] = {}
        for field_name in ("model", "endpoint"):
            if spec.get(field_name) is not None:
                changes[field_name] = str(spec[field_name])
        if spec.get("enabled") is not None:
            changes["enabled"] = bool(spec["enabled"])
        if changes:
            lenses[name] = replace(lenses[name], **changes)
        if "runner" in spec:
            runner_name = spec["runner"]
            runner_spec = (settings.get("runners") or {}).get(runner_name)
            if runner_spec is None:
                raise PanelError(f"lens {name!r} names unconfigured runner {runner_name!r}")
            try:
                config.check_runner_spec(runner_name, runner_spec)
            except config.ConfigError as exc:
                raise PanelError(str(exc)) from exc
            adapter = runner_spec["adapter"]
            access = {"claude": "captured_repository_cli", "codex": "captured_repository_codex",
                      "agy": "captured_repository_agy",
                      "muse": "captured_repository_muse"}[adapter]
            lenses[name] = replace(
                lenses[name], transport=f"{adapter}_cli",
                runner=runner_name,
                model=runner_spec["model"], executable=runner_spec["executable"],
                max_turns=runner_spec.get("max_turns") if adapter == "claude" else None,
                effort=runner_spec.get("effort"),
                sight=access,
                endpoint="", route="", upstream_model="", options={},
            )
        if "route" in spec:
            route_name = spec["route"]
            model_spec = (settings.get("models") or {}).get(route_name)
            if model_spec is None:
                raise PanelError(f"lens {name!r} names unconfigured model route {route_name!r}")
            try:
                config.check_model_spec(route_name, model_spec)
            except config.ConfigError as exc:
                raise PanelError(str(exc)) from exc
            model = model_spec["model"]
            upstream = model_spec.get("upstream_model", "")
            if upstream and infer_family(model) not in (UNPROVABLE, infer_family(upstream)):
                raise PanelError(f"model route {route_name!r} contradicts its upstream family")
            lenses[name] = replace(
                lenses[name], route=route_name, model=model, upstream_model=upstream,
                endpoint=model_spec.get("endpoint", "default"),
                max_output_tokens=model_spec.get("max_output_tokens"),
                context_window_tokens=model_spec.get("context_window_tokens"),
                options=dict(model_spec.get("options", {})),
            )
    endpoints = config.endpoints(settings)
    for name, lens in lenses.items():
        if lens.transport != "api":
            continue
        endpoint = endpoints.get(lens.endpoint)
        if endpoint:
            try:
                providers.validate_options(lens.options, endpoint.profile)
            except ValueError as exc:
                raise PanelError(f"lens {name!r}: {exc}") from exc
            lenses[name] = replace(lens, profile=endpoint.profile)
    return lenses


def _requested(
    lenses: dict[str, Lens], names: list[str], disabled: set[str]
) -> list[Lens]:
    for name in names:
        if name not in lenses:
            raise UnknownReviewer(
                f"unknown lens {name!r}; known: {', '.join(sorted(lenses))}")
        if name in disabled:
            raise PanelError(
                f"lens {name!r} was requested explicitly but is disabled; "
                "re-enable it or drop it from the panel"
            )
    return [lenses[name] for name in names]



def with_exclusions(
    settings: Mapping[str, Any], extra: Sequence[str] = (),
) -> dict[str, Any]:
    configured = settings.get("drop_families") or []
    if not isinstance(configured, list | tuple) or not all(
        isinstance(value, str) for value in configured
    ):
        raise PanelError("drop_families must be a list of family names")
    return {
        **settings,
        "drop_families": sorted(independence.normalize_families([*configured, *extra])),
    }


def dispatch_plan(settings: Mapping[str, Any]) -> Plan:
    prepared = with_exclusions(settings)
    authors = frozenset(prepared["drop_families"])
    return Plan(lenses=independence.apply_drops(resolve_panel(prepared), authors),
                authors=authors)


def catalog(settings: Mapping[str, Any]) -> dict[str, Lens]:
    """Effective local definitions, including unavailable and disabled entries."""
    return _apply_overrides(dict(default_lenses()), settings)


def _independent(lens: Lens, host: hosts.Host | None) -> bool:
    if host:
        return _rival(lens, host, explicit=True)
    return lens.transport in hosts.RIVAL_TRANSPORTS or (
        lens.transport == "api" and lens.sight == "sighted" and lens.family != UNPROVABLE
    )


MODES = {"automatic": "Automatic", "ask": "Ask first", "off": "Off"}


def mode(settings: Mapping[str, Any], lens: Lens) -> str:
    if not lens.enabled or lens.name in settings.get("disabled_lenses", ()):
        return "off"
    # Preserve legacy subscriptions and their existing grants. Provider additions
    # explicitly write ask, including subscriptions. Presets never auto-enrol.
    default = "ask" if lens.transport == "api" else "automatic"
    return str(settings.get("reviewer_selection", {}).get(lens.name, default))


#: What a fresh install says instead of a reviewer name it has never heard of.
NOT_SET_UP = ("No reviewer is set up yet. Ask your coding agent to set up Gloves Off, or run "
              "`gloves-off setup` in a terminal to connect one (with only the plugin "
              "installed: `uvx --from 'gloves-off[mcp]' gloves-off setup`), then ask again.")


def set_up(*layers: Mapping[str, Any]) -> bool:
    """Whether any of these settings registers a reviewer or names a panel."""
    return any(layer.get("lenses") or layer.get("panel") for layer in layers)


def explain(exc: Exception, *layers: Mapping[str, Any]) -> str:
    """A reviewer error, or the setup instruction when no reviewer was ever registered.

    A fresh install has only the API presets, so a host's default reviewer is unknown and
    the raw error names a reviewer the user never chose. Only that case is rewritten: a
    named preset that is excluded or unusable keeps its own reason.
    """
    if isinstance(exc, UnknownReviewer) and not set_up(*layers):
        return NOT_SET_UP
    return str(exc)


def configured(settings: Mapping[str, Any], lens: Lens) -> bool:
    return lens.name in settings.get("lenses", {}) or lens.name in settings.get("panel", ())


def unavailable(lens: Lens) -> str:
    if lens.transport == "api":
        return ""
    if lens.transport != "claude_cli" and sys.platform != "darwin":
        return "requires macOS"
    if not Path(lens.executable).is_file() or not os.access(lens.executable, os.X_OK):
        return "CLI missing or not executable"
    return ""


def _trusted_settings(
    settings: Mapping[str, Any], operator: Mapping[str, Any],
) -> dict[str, Any]:
    """Projects can narrow eligibility. Always take preferences from the operator."""
    result = dict(settings)
    for key in (*config.ENDPOINT_SETTING_KEYS, "host_reviewers"):
        if key in operator:
            result[key] = operator[key]
        else:
            result.pop(key, None)
    for key in ("drop_families", "disabled_lenses"):
        if key in operator:
            result[key] = list(dict.fromkeys([*operator[key], *settings.get(key, ())]))
    return result


def identity(lens: Lens) -> str:
    """A gateway alias or a second account cannot provide a second model."""
    return independence.canonical(lens.upstream_model or lens.model)


def duplicates(left: Lens, right: Lens, settings: Mapping[str, Any]) -> bool:
    if identity(left) == identity(right):
        return True
    # A floating Claude product alias can resolve to its pinned counterpart.
    for alias, peer in ((left, right), (right, left)):
        if (alias.transport == "claude_cli"
                and alias.model in ("opus", "sonnet", "haiku", "fable")
                and identity(peer).startswith(f"claude-{alias.model}-")):
            return True
    if left.transport == right.transport == "api" and left.model == right.model:
        endpoints = config.endpoints(settings)
        return (endpoints[left.endpoint].url.rstrip("/")
                == endpoints[right.endpoint].url.rstrip("/"))
    return False


@dataclass(frozen=True)
class Choices:
    host: hosts.Host
    primary: tuple[Lens, ...]
    additions: tuple[Lens, ...]
    authors: frozenset[str]


def choices_for(
    settings: Mapping[str, Any], operator: Mapping[str, Any],
    host: str | None, exclusions: Sequence[str],
) -> Choices:
    """Local choices, including restricted reviewers for explicitly named requests."""
    if not host:
        raise PanelError("--choices requires --host")
    try:
        caller = hosts.get(operator, host)
    except hosts.HostError as exc:
        raise PanelError(str(exc)) from exc
    merged = with_exclusions(_trusted_settings(settings, operator), exclusions)
    authors = frozenset(merged["drop_families"])
    effective = catalog(merged)
    eligible = []
    for lens in catalog(operator).values():
        if (not configured(operator, lens)
                or lens.family in (*authors, UNPROVABLE, caller.family)
                or mode(merged, lens) == "off" or effective.get(lens.name) != lens):
            continue
        if lens.transport == "api":
            if lens.endpoint not in config.endpoints(operator):
                continue
            config.model_route(operator, [lens])
        eligible.append(lens)
    eligible.sort(key=lambda item: item.name != caller.reviewer)
    return Choices(caller, tuple(lens for lens in eligible if _independent(lens, caller)),
                   tuple(eligible), authors)


def validate_identities(
    operator: Mapping[str, Any], lenses: Sequence[Lens],
    *, automatic: bool = False, host: hosts.Host | None = None,
) -> None:
    trusted = catalog(operator)
    for lens in lenses:
        if lens.name not in trusted:
            raise PanelError(f"Reviewer {lens.name!r} must be defined in user settings")
        if mode(operator, trusted[lens.name]) == "off":
            raise PanelError(f"Reviewer {lens.name!r} is disabled in user settings")
        if trusted[lens.name] != lens:
            raise PanelError(f"project cannot rebind explicit reviewer {lens.name!r}. "
                             "Choose a distinct operator-defined ID")
        if automatic:
            if not host or lens.family == host.family:
                raise PanelError("Automatic reviewers must be independent of the caller")
            if not configured(operator, lens) or mode(operator, lens) != "automatic":
                raise PanelError(f"{lens.name} is outside Automatic. Check gloves-off setup.")
            if reason := unavailable(lens):
                raise PanelError(f"{lens.name} unavailable · {reason}")


def _automatic(
    settings: Mapping[str, Any], operator: Mapping[str, Any], host: str,
    exclusions: Sequence[str], primary: str | None, also: Sequence[str], council: bool,
) -> tuple[str, Sequence[str]]:
    """Honor named seats. Otherwise prefer the host default and independent families."""
    options = choices_for(settings, operator, host, exclusions)

    def eligible(item: Lens) -> bool:
        return mode(operator, item) == "automatic" and not unavailable(item)

    # Prefer the operator's primary, then subscriptions before metered routes.
    if primary is None:
        preferred = sorted(options.primary, key=lambda item: (
            item.name != options.host.reviewer, item.transport == "api"))
        first = next((item for item in preferred if eligible(item)), None)
        if first is None:
            raise UnknownReviewer("No independent Automatic primary available for this host")
        primary = first.name
    if council and not also:
        lead = next((item for item in options.primary if item.name == primary), None)
        if lead:
            seats = sorted(options.additions, key=lambda item: item.transport == "api")
            second = next((item for item in seats
                           if eligible(item) and item.family != lead.family
                           and not duplicates(lead, item, operator)), None)
            if second:
                also = [second.name]
    return primary, also


def select(
    settings: Mapping[str, Any], operator: Mapping[str, Any], host: str | None,
    also: Sequence[str], host_reviewer: str | None, reviewer: str | None,
    exclusions: Sequence[str], *, automatic: bool = False, council: bool = False,
) -> dict[str, Any]:
    """Resolve a user-facing request. A registry or project panel is never a default."""
    if (automatic or council) and not host:
        raise PanelError("Automatic selection and councils require --host")
    if automatic and host and reviewer is None:
        host_reviewer, also = _automatic(settings, operator, host, exclusions,
                                         host_reviewer, also, council)
    settings = _trusted_settings(settings, operator)
    if reviewer is not None and (host_reviewer is not None or also):
        raise PanelError("cannot combine --reviewer with --also or --host-reviewer")
    try:
        chosen = hosts.get(settings, host) if host else None
    except hosts.HostError as exc:
        raise PanelError(str(exc)) from exc
    merged = with_exclusions(settings, exclusions)
    excluded = merged["drop_families"]
    if reviewer is not None:
        candidates = catalog(operator)
        if reviewer not in candidates:
            labels = [
                lens.name for lens in candidates.values()
                if reviewer and reviewer.casefold() in (
                    lens.transport.removesuffix("_cli") if lens.transport != "api" else "",
                    lens.family, lens.model.casefold(), lens.model.split("/")[-1].casefold(),
                )
                and lens.family not in excluded and _independent(lens, chosen)
                and mode(merged, lens) != "off"
                and (lens.transport != "api" or lens.endpoint in config.endpoints(merged))
            ]
            if len(labels) != 1:
                names = ", ".join(sorted(labels or candidates))
                raise UnknownReviewer(
                    f"unknown or ambiguous reviewer. Choose one ID from {names}")
            reviewer = labels[0]
        if host is None:
            merged["panel"] = [reviewer]
        else:
            merged = for_host(merged, host, reviewer=reviewer)
    else:
        if host is None and not also and host_reviewer is None:
            if not operator.get("panel"):
                raise PanelError("Choose a reviewer with --reviewer ID or --host HOST. "
                                 "Run gloves-off providers to see choices.")
            merged["panel"] = operator["panel"]
        merged = for_host(merged, host, also, host_reviewer)
    effective = dispatch_plan(merged).lenses
    surviving = {lens.name for lens in effective}
    explicit = {v for v in (reviewer, host_reviewer, *also) if v is not None}
    validate_identities(operator, effective, automatic=automatic, host=chosen)
    for index, lens in enumerate(effective):
        if council and chosen and lens.family == chosen.family:
            raise PanelError("Council reviewers must be independent of the caller")
        for earlier in effective[:index]:
            if duplicates(earlier, lens, merged):
                raise PanelError(f"{earlier.name} and {lens.name} are duplicate reviewers. "
                                 "Choose distinct models.")
    if council and len(effective) < 2:
        raise PanelError("Council requested. Need two distinct eligible reviewers. "
                         "Check choices before dispatch.")
    if explicit - surviving:
        raise PanelError("explicit reviewer excluded by author family: "
                         + ", ".join(sorted(explicit - surviving)))
    if not _independent(effective[0], chosen):
        raise PanelError("no independent primary reviewer survives. Muse is addition-only")
    return merged
