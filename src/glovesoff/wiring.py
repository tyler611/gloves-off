"""Composing one run's callables from a repository's configuration.

Every surface performs the same six steps before a review can start — resolve the settings,
resolve the dispatch plan, resolve the endpoints, route every model to one of them, resolve
each used endpoint's key, and build the discovery callable. They live
here rather than in `cli.py` so the CLI and the MCP server cannot drift: a second copy of
this sequence is a second set of refusal rules, and the copy that is not exercised by the
CLI's tests is the one that will be wrong.

Nothing here opens a socket. The request function is a parameter, exactly as it is
everywhere else in this package, so both surfaces stay testable without a network (§17).
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from glovesoff import (
    agy_runner,
    claude_runner,
    codex_runner,
    config,
    context,
    conversation,
    gitsafe,
    independence,
    model_updates,
    muse_runner,
    panel,
    permissions,
    pi_engine,
    pi_runtime,
    pull_requests,
    run,
    secrets,
    snapshot,
    transport,
    web,
)
from glovesoff import review as review_mod
from glovesoff import target as target_mod
from glovesoff.registry import Lens

#: Transports that run an operator's authenticated subscription CLI.
SUBSCRIPTION_TRANSPORTS = ("claude_cli", "codex_cli", "agy_cli", "muse_cli")

#: How much of any diagnostic a surface hands back. A provider's own text arrives already
#: bounded and redacted from `http.sanitize`; this bounds everything else, so no single
#: failure can fill a terminal or a model's context window.
_MAX_ERROR = 4000

#: Everything the pipeline raises to say "this run must not happen", as distinct from
#: `run.RunError`, which says "it happened and produced nothing". Here rather than on a
#: surface because both surfaces classify the same failures and a second copy of this list
#: is a second answer to "was anything billed" — the one question an agent cannot afford to
#: get wrong, since re-running a review that already dispatched pays for it twice.
REFUSALS: tuple[type[Exception], ...] = (
    review_mod.ReviewError,
    panel.PanelError,
    panel.UnknownReviewer,
    target_mod.TargetError,
    pull_requests.Moved,
    context.ContextError,
    snapshot.SnapshotError,
    independence.IndependenceError,
    config.ConfigError,
    permissions.Required,
    # Raised while locating or reading the reviewed repository — establishing what to review,
    # before any lens is dispatched — so it is a refusal and nothing has been billed.
    gitsafe.GitSafeError,
)


@dataclass(frozen=True)
class Composed:
    """Everything a review needs, resolved and ready to dispatch."""

    settings: dict[str, Any]
    panel: tuple[Lens, ...]
    endpoints: Mapping[str, transport.Endpoint]
    route: Mapping[tuple[str, str], str]
    lens_call: Callable[..., Awaitable[transport.RawResponse]]
    runners: Mapping[str, run.ReviewerRunner]

    unlock: Callable[[], None]
    ensure_current: Callable[[], None]
    refresh: Callable[[], None]
    updates: Mapping[str, str]
    selection: permissions.ReviewRequest | None = None
    resume_id: str = ""
    diagnostic: bool = False
    chat_request: str = ""
    named: conversation.Named | None = None

    @property
    def urls(self) -> tuple[str, ...]:
        """The distinct endpoint URLs this run will dial, for a progress line."""
        return tuple(sorted({self.endpoints[name].url for name in set(self.route.values())}))

    @property
    def destinations(self) -> tuple[str, ...]:
        return (*self.urls, *(f"subscription CLI {lens.runner}" for lens in self.panel
                              if lens.transport in SUBSCRIPTION_TRANSPORTS))


def compose(
    repo: Path,
    *,
    environ: Mapping[str, str],
    flags: Mapping[str, Any],
    request: transport.RequestFn,
    endpoint_settings: Mapping[str, Any] | None = None,
    drop_families: Sequence[str] = (),
    host: str | None = None,
    also: Sequence[str] = (),
    host_reviewer: str | None = None,
    resolve_keys: bool = True,
    reviewer: str | None = None,
    require_selection: bool = False,
    diagnostic: bool = False,
    engine: str = "auto",
    automatic: bool = False,
    council: bool = False,
    selection_reason: str = "",
    resume_id: str = "",
    chat_request: str = "",
    named: conversation.Named | None = None,
) -> Composed:
    """Resolve a repository's configuration into the callables a review dispatches through.

    Six steps in a fixed order — settings, plan, endpoints, route, keys, factories — and
    every one of them can refuse before anything is dispatched or billed. The order is the
    refusal order a user meets: a broken config is reported before a broken panel, and a
    missing key last, because a key is the only one of the six they can fix without
    reading the file.

    The second step is `panel.dispatch_plan`, not `panel.resolve_panel`: what this routes
    and preflights keys for has to be what the review will actually dispatch, or the
    preflight refuses a run over an endpoint no surviving lens could ever dial.
    `review.review` resolves the same plan from the same settings.

    `endpoint_settings` is for a surface whose `repo` is not a directory it can vouch for.
    Both of them are. The MCP server's `repo` is an argument a model wrote; the CLI's is the
    directory a human is standing in, which is also the checkout under review — and
    reviewing a checkout nobody vouches for is what this tool is for. A tree that could
    declare `endpoint`, `api_key_ref` or `[endpoints.*]` would be choosing the URL this
    process posts the diff to and, because `api_key_ref` names an environment variable,
    which of the operator's secrets travels with it. So both surfaces pass their own:
    `config.user_settings` for the CLI, `_server_settings` for the MCP server. When it is
    given, the endpoint-defining settings come from it and every other setting still comes
    from the repository. User-facing discovery also checks each reviewer identity.

    Raises `config.ConfigError`, `panel.PanelError` or `independence.IndependenceError` —
    all refusals, all before anything is dispatched or billed.
    """
    # Dropped on the way IN, not out of the result. The layer guards — the split-endpoint
    # rule, the `env:` rule, the trust reset — run during the merge, so a tree's
    # half-written `[endpoints.gateway]` or its scalar `endpoint` met all of them and could
    # refuse the run before the substitution below ever replaced it. That made this surface
    # validate the very settings it documents that it ignores, and let a checkout hand an
    # agent an unstartable review over a file the operator never read. Everything else in
    # that file is validated and merged exactly as before.
    if engine not in ("auto", "native", "pi"):
        raise config.ConfigError("engine must be auto, pi or native")
    if named:
        if (not require_selection or not automatic or not endpoint_settings or diagnostic
                or resume_id or also or host_reviewer is not None or council
                or reviewer is not None or flags.get("trusted_echo") is not None):
            raise config.ConfigError("Use the named chat request alone for one reviewer")
        if engine not in ("auto", named.engine):
            raise config.ConfigError("The forced engine must match the explicit chat request")
        engine = named.engine
        reviewer = named.reviewer(endpoint_settings)
        if named.signature and not chat_request:
            raise config.ConfigError("Only sign an existing named preview")
    if len(selection_reason) > 300 or (selection_reason and not selection_reason.isprintable()):
        raise config.ConfigError("Use a single line of up to 300 characters for the reason")
    generation = permissions.epoch() if require_selection or diagnostic else None
    check_project = not diagnostic and (
        require_selection or (endpoint_settings is not None and flags.get("panel"))
    )
    def preferences() -> model_updates.Policy:
        return model_updates.active(config.load_file(config.global_path(environ)), environ)

    policies = preferences()
    ignores = frozenset() if endpoint_settings is None else config.ENDPOINT_SETTING_KEYS
    if diagnostic:
        # Explicit test arguments cannot register a built-in preset by becoming the panel.
        # Synthetic checks never inherit a repository's models, limits or permission layer.
        if endpoint_settings is None or resolve_keys or len(flags.get("panel", ())) != 1:
            raise config.ConfigError("Test one saved reviewer at a time before unlocking")
        name = flags["panel"][0]
        candidate = panel.catalog(endpoint_settings).get(name)
        if candidate is None or not panel.configured(endpoint_settings, candidate):
            raise config.ConfigError(f"{name} is not registered. Add a reviewer in setup.")
        panel.validate_identities(endpoint_settings, (candidate,))
        if reason := panel.unavailable(candidate):
            raise config.ConfigError(f"{name} unavailable · {reason}")
        settings = dict(endpoint_settings, panel=[name])
    else:
        settings = config.resolve(start=repo, environ=environ, flags=flags,
                                  project_ignores=ignores)
    original = settings
    if endpoint_settings is not None:
        # Kept as defence in depth. The drop above is what makes the guarantee hold; this
        # is what makes it hold even if a future layer reintroduces one of these keys.
        settings = {
            **{k: v for k, v in settings.items()
               if k not in config.ENDPOINT_SETTING_KEYS},
            **{k: v for k, v in endpoint_settings.items()
               if k in config.ENDPOINT_SETTING_KEYS},
        }
    given = settings
    try:
        if require_selection or reviewer is not None:
            settings = panel.select(settings, endpoint_settings or {}, host, also,
                                    host_reviewer, reviewer, drop_families,
                                    automatic=automatic, council=council)
        else:
            settings = panel.for_host(settings, host, also, host_reviewer)
            settings = panel.with_exclusions(settings, drop_families)
        plan = panel.dispatch_plan(settings)
    except panel.UnknownReviewer as exc:
        operator = (endpoint_settings if endpoint_settings is not None
                    else config.user_settings(environ=environ, flags={}))
        if not panel.set_up(operator, given, flags):
            raise panel.UnknownReviewer(panel.NOT_SET_UP) from exc
        raise
    if diagnostic and [item.name for item in plan.lenses] != flags["panel"]:
        raise config.ConfigError("This reviewer is excluded from diagnostics")
    if endpoint_settings is not None and not require_selection and flags.get("panel"):
        # Synthetic diagnostics and follow-ups use an exact lens instead of a host.
        panel.validate_identities(endpoint_settings, plan.lenses)
    endpoints = config.endpoints(settings)
    route = config.model_route(settings, plan.lenses)
    for name in set(route.values()):
        config.destination(endpoints[name])
    api_keys: dict[str, str] = {}

    def ensure_current() -> None:
        if preferences() != policies:
            raise config.ConfigError("Model preferences changed. Request a fresh preview.")
        if check_project and config.resolve(
            start=repo, environ=environ, flags=flags, project_ignores=ignores,
        ) != original:
            raise config.ConfigError("Review settings changed. Request a fresh preview.")
        if generation is None:
            return
        if generation != permissions.epoch() or (
            endpoint_settings is not None
            and config.user_settings(environ=environ, flags={} if diagnostic else flags)
            != endpoint_settings
        ):
            raise config.ConfigError("Account settings changed. Request a fresh preview.")

    def refresh() -> None:
        ensure_current()
        model_updates.refresh(environ, plan.lenses, endpoints, policies)
        ensure_current()

    def unlock() -> None:
        ensure_current()
        api_keys.update(config.api_keys(endpoints, route, environ))
        ensure_current()

    if resolve_keys:
        unlock()
    async def checked_request(
        url: str, payload: dict[str, Any], headers: dict[str, str],
    ) -> dict[str, Any]:
        ensure_current()
        return await request(url, payload, headers)

    lens_call = transport.lens_call(endpoints=endpoints, route=route,
                                   api_keys=api_keys,
                                   request=checked_request if diagnostic else request)
    runners: dict[str, run.ReviewerRunner] = {}
    for lens in plan.lenses:
        if lens.transport == "api":
            runners[lens.name] = run.ApiRunner(lens_call)
        elif lens.transport == "claude_cli":
            runners[lens.name] = claude_runner.ClaudeRunner(
                lens, dict(environ), web=web.enabled(settings))
        elif lens.transport == "codex_cli":
            runners[lens.name] = codex_runner.CodexRunner(
                lens, dict(environ), web=web.enabled(settings))
        elif lens.transport == "agy_cli":
            runners[lens.name] = agy_runner.AgyRunner(
                lens, dict(environ), web=web.enabled(settings))
        elif lens.transport == "muse_cli":
            runners[lens.name] = muse_runner.MuseRunner(lens, dict(environ))
        else:
            raise config.ConfigError(f"unsupported reviewer transport {lens.transport!r}")

    uses_pi = engine != "native" and any(pi_engine.eligible(lens) for lens in plan.lenses)
    runtime = pi_runtime.installed(environ) if uses_pi else None
    for lens in plan.lenses:
        reason = pi_engine.native_reason(lens, runtime, engine)
        if reason and engine == "pi":
            raise config.ConfigError(f"{lens.name}: {reason}")
        runners[lens.name] = pi_engine.Runner(
            runners[lens.name], runtime, engine, reason,
            policy=pi_engine.PiLimits.resolve(settings, lens),
            pin_preview=named is not None,
        )

    return Composed(
        settings=settings,
        panel=plan.lenses,
        endpoints=endpoints,
        route=route,
        lens_call=lens_call,
        runners=runners, unlock=unlock, ensure_current=ensure_current,
        refresh=refresh,
        selection=permissions.ReviewRequest(
            str(repo.resolve()), host, list(also), host_reviewer, reviewer,
            list(drop_families), engine, automatic, council, flags.get("trusted_echo"),
            selection_reason,
        ) if require_selection else None,
        resume_id=resume_id, diagnostic=diagnostic, chat_request=chat_request, named=named,
        updates={lens.name: policies[model_updates.key(lens)]["mode"] for lens in plan.lenses
                 if model_updates.key(lens) in policies},
    )


def sanitize_error(text: str) -> str:
    """A bounded, credential-free rendering of any diagnostic a surface hands back.

    The same `secrets.redact` shapes `http.sanitize` layers its exact-credential cut onto,
    applied one layer out so a diagnostic that never passed through the HTTP client is
    covered too. A key in a model's context window is as leaked as a key in a log, and the
    MCP surface hands its errors straight to a model.
    """
    cleaned, _ = secrets.redact(text)
    return cleaned[:_MAX_ERROR]
