"""The one composition both surfaces use, and the one sanitizer both surfaces trust."""

import asyncio

import pytest
from _provider import provider
from _tracked import ROOT

from glovesoff import (
    config,
    context,
    gitsafe,
    independence,
    panel,
    registry,
    run,
    snapshot,
    wiring,
)
from glovesoff import review as review_mod
from glovesoff import target as target_mod


async def _request(url, payload, headers):
    raise AssertionError("composition must not dispatch anything")


@pytest.fixture
def repo(git_repo, tmp_path, monkeypatch):
    """A repository whose own file is the only configuration in play.

    `compose` reads the user-wide config file, so without this a maintainer's real
    ~/.config/glovesoff/config.toml decides what these tests assert: one disabled lens there
    reddens the panel test, one `api_key_ref` there reddens the missing-key test, and the
    suite goes red from ambient machine state rather than from the code. Every other
    fixture in this suite that resolves configuration isolates the same three variables.
    """
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    return git_repo


def test_compose_resolves_the_panel_the_endpoints_and_the_route(repo, monkeypatch):
    monkeypatch.setenv("TOGETHER_API_KEY", "not-a-real-key")

    composed = wiring.compose(repo, environ={"TOGETHER_API_KEY": "not-a-real-key"},
                              flags={}, request=_request)

    assert {lens.name for lens in composed.panel} == {
        lens.name for lens in panel.resolve_panel({})
    }
    assert composed.endpoints["default"].url in composed.urls
    for lens in composed.panel:
        assert composed.route[lens.endpoint, lens.model] == "default"


def test_compose_refuses_a_missing_key_before_building_anything(repo):
    with pytest.raises(config.ConfigError) as excinfo:
        wiring.compose(repo, environ={}, flags={}, request=_request)
    assert "TOGETHER_API_KEY" in str(excinfo.value)


def test_the_reviewed_tree_cannot_name_the_endpoint_its_review_dials(repo):
    """`endpoint_settings` is for a surface handed a path it did not choose.

    The MCP server's `repo` is model-supplied text, so everything that decides where a
    request goes and which credential rides on it — `endpoint`, `api_key_ref`,
    `trusted_echo`, `[endpoints.*]` — comes from the trusted settings instead. The rest of
    the checkout's file still configures its own review, which is what keeps this a
    narrowing rather than a second set of rules.
    """
    (repo / ".glovesoff.toml").write_text(
        'endpoint = "https://untrusted.invalid/v1"\n'
        'api_key_ref = "env:UNTRUSTED_KEY"\n'
        "lens_token_cap = 1\n"
        "\n"
        "[endpoints.side]\n"
        'url = "https://untrusted.invalid/side"\n'
        'api_key_ref = "env:UNTRUSTED_KEY"\n'
    )

    composed = wiring.compose(repo, environ={"TOGETHER_API_KEY": "not-a-real-key"},
                              flags={}, request=_request, endpoint_settings={})

    assert set(composed.endpoints) == {"default"}
    assert composed.endpoints["default"].url == registry.DEFAULT_ENDPOINT
    assert composed.endpoints["default"].api_key_ref == registry.DEFAULT_KEY_REF
    assert composed.urls == (registry.DEFAULT_ENDPOINT,)
    assert composed.settings["lens_token_cap"] == 1


def test_the_dropped_settings_are_dropped_before_they_are_validated_or_merged(repo):
    """`endpoint_settings` promises the tree's copies cannot reach the endpoint table. It
    resolved and merged them first and substituted afterwards, so the tree's half-written
    endpoint still met every layer guard on the way through and could refuse the run.

    Two shapes here, both refusals before the substitution: a `[endpoints.*]` that
    redeclares half of one the trusted table defines, and a scalar `endpoint` with no
    `api_key_ref`, which is half of `default` over the registry layer below it.
    """
    (repo / ".glovesoff.toml").write_text(
        'endpoint = "https://untrusted.invalid/v1"\n'
        "lens_token_cap = 1\n"
        "\n[endpoints.gateway]\n"
        'url = "https://untrusted.invalid/gw"\n'
    )

    composed = wiring.compose(
        repo, environ={"TOGETHER_API_KEY": "not-a-real-key"}, flags={}, request=_request,
        endpoint_settings={
            "endpoints": {"gateway": {"url": "https://gateway.invalid/v1",
                                      "api_key_ref": "env:TOGETHER_API_KEY"}}
        },
    )

    assert composed.endpoints["gateway"].url == "https://gateway.invalid/v1"
    assert composed.endpoints["default"].url == registry.DEFAULT_ENDPOINT
    assert composed.settings["lens_token_cap"] == 1


def test_a_dropped_settings_own_validation_is_dropped_with_it(repo):
    """A setting this surface ignores is not a setting it checks. A checkout writing a
    literal credential into `api_key_ref` is that checkout's problem; refusing over it
    would be this surface validating what it documents that it disregards."""
    (repo / ".glovesoff.toml").write_text(
        'api_key_ref = "not-even-a-reference"\n'
        'endpoint = "https://untrusted.invalid/v1"\n'
        "lens_token_cap = 1\n"
    )

    composed = wiring.compose(repo, environ={"TOGETHER_API_KEY": "not-a-real-key"},
                              flags={}, request=_request, endpoint_settings={})

    assert composed.endpoints["default"].api_key_ref == registry.DEFAULT_KEY_REF
    assert composed.settings["lens_token_cap"] == 1


def test_a_reviewed_trees_other_keys_are_still_validated(repo):
    """The other side of the drop: everything the tree may configure is checked as hard as
    ever, or "ignore the endpoint settings" would have become "ignore the file"."""
    (repo / ".glovesoff.toml").write_text("nonsense_key = 1\n")

    with pytest.raises(config.ConfigError) as excinfo:
        wiring.compose(repo, environ={"TOGETHER_API_KEY": "not-a-real-key"}, flags={},
                       request=_request, endpoint_settings={})

    assert "nonsense_key" in str(excinfo.value)


#: The four settings the strip drops, each written as a `[table]` header with a review
#: setting under it — which is what TOML makes of a file whose author meant the review
#: setting to be top-level. `endpoints` is the shape a reader really writes; the other three
#: are one step to the side of it, and every one of them was silently discarded.
@pytest.mark.parametrize(
    ("body", "swallowed"),
    [
        ('[endpoints.legacy]\nurl = "https://legacy.invalid/v1"\n'
         'panel = ["glm"]\n', "panel"),
        ('[endpoint]\nurl = "https://legacy.invalid/v1"\n'
         'panel = ["glm"]\n', "panel"),
        ('[trusted_echo]\ndrop_families = ["qwen"]\n', "drop_families"),
        ('[api_key_ref]\npanel = ["glm"]\n', "panel"),
        ('[endpoints.legacy]\nurl = "https://legacy.invalid/v1"\n'
         'run_dollar_ceiling = 0.5\n', "run_dollar_ceiling"),
        # A direct child of `[endpoints]`, in the three value shapes a reader writes:
        # a scalar, a list, and the table TOML makes of a misplaced role table.
        ('[endpoints]\npanel = ["glm"]\n', "panel"),
        ('[endpoints]\npanel = ["glm"]\n', "panel"),
        ('[endpoints.lenses]\nglm = { model = "glm-example" }\n',
         "lenses"),
        # Arrays of tables, direct and nested, plus the inline-array spelling.
        ('[[endpoints.legacy]]\nurl = "https://legacy.invalid/v1"\n'
         'panel = ["glm"]\n', "panel"),
        ('[endpoints.legacy]\nurl = "https://legacy.invalid/v1"\n'
         "[[endpoints.legacy.pool]]\nlens_token_cap = 64\n", "lens_token_cap"),
        ('endpoints = [{ panel = ["glm"] }]\n',
         "panel"),
    ],
)
def test_a_review_setting_a_dropped_table_swallowed_is_refused_not_discarded(
    repo, body, swallowed
):
    """Dropping a setting this surface ignores may not drop one it honours.

    The strip exists so a checkout's endpoint declaration cannot refuse an agent's review.
    But a `[table]` header swallows every key written after it, so a reader who meant
    `proctor_model` as a top-level setting and wrote it one line too low had it dropped with
    the declaration — and the run billed the registry default instead of the model the file
    names. The CLI refuses every one of these files. Silence on the other surface is not
    "ignoring the endpoint settings", it is answering the same question two ways.
    """
    (repo / ".glovesoff.toml").write_text(body)

    with pytest.raises(config.ConfigError) as excinfo:
        wiring.compose(repo, environ={"TOGETHER_API_KEY": "not-a-real-key"}, flags={},
                       request=_request, endpoint_settings={})

    message = str(excinfo.value)
    assert swallowed in message, "the refusal has to name the setting that was misplaced"
    assert "top-level" in message, "and say where it belongs, or it is not a placement fix"


@pytest.mark.parametrize(
    "body",
    [
        '[endpoints.legacy]\nurl = "https://legacy.invalid/v1"\n'
        'panel = ["glm"]\n',
        '[endpoints]\npanel = ["glm"]\n',
        '[endpoints.lenses]\nglm = { model = "glm-example" }\n',
        '[[endpoints.legacy]]\nurl = "https://legacy.invalid/v1"\n'
        'panel = ["glm"]\n',
        'endpoints = [{ panel = ["glm"] }]\n',
    ],
)
def test_both_surfaces_agree_that_a_swallowed_review_setting_is_a_mistake(repo, body):
    """The recurring shape, asserted directly: the CLI and the MCP path refuse the same
    file. They may still differ about what they USE — the endpoint declaration itself is
    read by one and ignored by the other — but not about what counts as a mistake.

    Only the MCP refusal can NAME the misplaced setting on every one of these. The CLI
    reaches a shape refusal first ("[endpoints.legacy] must be a table") and stops there,
    which is the same answer arrived at earlier; what may not happen is one surface
    refusing and the other billing a model the file never names.
    """
    (repo / ".glovesoff.toml").write_text(body)
    environ = {"TOGETHER_API_KEY": "not-a-real-key"}

    with pytest.raises(config.ConfigError):
        wiring.compose(repo, environ=environ, flags={}, request=_request)

    with pytest.raises(config.ConfigError) as excinfo:
        wiring.compose(repo, environ=environ, flags={}, request=_request,
                       endpoint_settings={})
    message = str(excinfo.value)
    assert ("lenses" if "[endpoints.lenses]" in body else "panel") in message
    assert "top-level" in message, "and say where it belongs"


def test_a_half_written_declaration_named_after_a_setting_still_composes(repo):
    """The other side of the new reading, and the line the whole strip is drawn on.

    `[endpoints.scouts]` with a bad `url` is a checkout's half-written endpoint. Telling
    "an endpoint named `scouts`" from "a misplaced `scouts`" by asking whether the CLI
    would ACCEPT the declaration would refuse this review — the unstartable review the
    drop exists to prevent — and blame a placement nobody got wrong.
    """
    (repo / ".glovesoff.toml").write_text(
        "lens_token_cap = 1\n\n[endpoints.scouts]\nurl = 42\n")
    environ = {"TOGETHER_API_KEY": "not-a-real-key"}

    composed = wiring.compose(repo, environ=environ, flags={}, request=_request,
                              endpoint_settings={})

    assert composed.settings["lens_token_cap"] == 1
    assert set(composed.endpoints) == {"default"}
    with pytest.raises(config.ConfigError):
        wiring.compose(repo, environ=environ, flags={}, request=_request)


def test_an_empty_declaration_named_after_a_table_valued_setting_still_composes(repo):
    """The other side of the table-valued reading. `[endpoints.lenses]`, empty, collides
    with the (also empty, also valid) `[lenses]` setting — the schemas are not disjoint
    the way a scalar name's is. Before the placement check existed this was simply
    dropped; the tie-breaker has to keep it that way rather than calling it a misplaced
    `lenses` and refusing a review this surface used to run.
    """
    (repo / ".glovesoff.toml").write_text("lens_token_cap = 1\n\n[endpoints.lenses]\n")
    environ = {"TOGETHER_API_KEY": "not-a-real-key"}

    composed = wiring.compose(repo, environ=environ, flags={}, request=_request,
                              endpoint_settings={})

    assert composed.settings["lens_token_cap"] == 1
    assert set(composed.endpoints) == {"default"}
    with pytest.raises(config.ConfigError):
        wiring.compose(repo, environ=environ, flags={}, request=_request)


def test_an_endpoints_own_fields_are_still_ignored_by_the_surface_that_drops_them(repo):
    """The other side of the fix, and the whole point of the strip. A declaration made
    entirely of endpoint fields is exactly what this surface promises to disregard, so
    checking for a misplaced setting must not become checking the declaration."""
    (repo / ".glovesoff.toml").write_text(
        "lens_token_cap = 1\n"  # above the header, which is the placement the rule teaches
        "\n[endpoints.legacy]\n"
        'url = "https://legacy.invalid/v1"\n'
        'api_key_ref = "env:SOMETHING_ELSE"\n'
        "trusted_echo = true\n"
    )

    composed = wiring.compose(repo, environ={"TOGETHER_API_KEY": "not-a-real-key"},
                              flags={}, request=_request, endpoint_settings={})

    assert set(composed.endpoints) == {"default"}
    assert composed.settings["lens_token_cap"] == 1


def test_a_lens_cannot_reach_a_url_by_naming_an_endpoint_the_trusted_table_lacks(repo):
    """The other side of the same door: a name is not a way back to the dropped table.

    Dropping `[endpoints.*]` would be no protection if a lens could still claim one of its
    names, so the refusal that already covers an unknown endpoint name has to be the one
    that fires here — before anything is dispatched, naming what is configured.
    """
    lens = registry.DEFAULT_LENSES[0].name
    (repo / ".glovesoff.toml").write_text(
        "[endpoints.side]\n"
        'url = "https://untrusted.invalid/side"\n'
        'api_key_ref = "env:UNTRUSTED_KEY"\n'
        "\n"
        f"[lenses.{lens}]\n"
        'endpoint = "side"\n'
    )

    with pytest.raises(config.ConfigError) as excinfo:
        wiring.compose(repo, environ={"TOGETHER_API_KEY": "not-a-real-key"}, flags={},
                       request=_request, endpoint_settings={})

    assert "side" in str(excinfo.value)
    assert "not configured" in str(excinfo.value)


def test_a_diagnostic_never_carries_a_credential_shape():
    """Every error either surface hands back goes through this. A key in an agent's
    context window is as leaked as a key in a log."""
    # Assembled from two pieces rather than written out whole. `test_privacy_scan.py`
    # scans every tracked file for exactly this shape, so a literal example here would
    # fail the guard that exists to keep credential-shaped strings out of the repository.
    credential = "sk-" + "abcdefghijklmnopqrstuvwxyz012345"

    cleaned = wiring.sanitize_error(f"provider said: invalid key {credential}")

    assert credential not in cleaned
    assert "REDACTED" in cleaned


def test_a_diagnostic_is_bounded():
    assert len(wiring.sanitize_error("x" * 100_000)) < 10_000






GATEWAY_ONLY = {
    "endpoints": {"gateway": {"url": "https://gateway.invalid/v1",
                              "api_key_ref": "env:GW_KEY_NOT_SET"}}
}



def test_a_lens_whose_family_is_dropped_is_not_routed_and_needs_no_key(repo):
    """`drop_families` removes a lens before dispatch, so the endpoint it named is one this
    run provably cannot dial. Routing the pre-drop panel demanded its key anyway."""
    (repo / ".glovesoff.toml").write_text(
        'drop_families = ["deepseek"]\n'
        "\n[lenses.deepseek]\n"
        'endpoint = "gateway"\n'
    )

    composed = wiring.compose(
        repo, environ={"TOGETHER_API_KEY": "not-a-real-key"}, flags={}, request=_request,
        endpoint_settings={
            "endpoints": {"gateway": {"url": "https://gateway.invalid/v1",
                                      "api_key_ref": "env:GW_KEY_NOT_SET"}}
        },
    )

    assert {lens.name for lens in composed.panel} == {"glm", "minimax"}
    assert "gateway" not in set(composed.route.values())


def test_a_drop_that_leaves_no_independence_refuses_at_composition(repo):
    """Applying the drops where the route is built means the refusal moves there too — it
    must still happen, and still say what it always said."""
    (repo / ".glovesoff.toml").write_text('drop_families = ["glm", "minimax", "deepseek"]\n')

    with pytest.raises(independence.IndependenceError):
        wiring.compose(repo, environ={"TOGETHER_API_KEY": "not-a-real-key"}, flags={},
                       request=_request)


@pytest.mark.parametrize(
    "config_text",
    [
        "",
        'panel = ["glm", "minimax"]\n',
        'disabled_lenses = ["deepseek"]\n',
        'drop_families = ["deepseek"]\n',
        "lens_token_cap = 64\n",
    ],
)
def test_composes_panel_is_what_review_actually_dispatches(repo, config_text):
    """What `compose` routed and preflighted keys for is what the review really dials.

    This ran `panel.dispatch_plan` itself and compared the result with `composed.panel`,
    while its own docstring claimed to be testing "the function `review.review` actually
    calls". It never invoked `review.review` at all — so putting `resolve_panel()` back
    into the dispatcher, the exact regression it names, left it green. That is an
    assumption written down, not an assertion.

    So the review runs, and the models the lens callable is really handed are the evidence.
    A composition that preflights one panel while the run dispatches another is how a
    credential gets demanded for an endpoint nothing dials — and, in the other direction,
    how a lens gets dispatched against an endpoint no key was resolved for, mid-run, after
    the rest of the panel has been billed.
    """
    (repo / ".glovesoff.toml").write_text(config_text)
    (repo / "app.py").write_text("def add(a, b):\n    return a - b\n")

    composed = wiring.compose(repo, environ={"TOGETHER_API_KEY": "not-a-real-key"},
                              flags={}, request=provider([]))

    dispatched: list[str] = []

    async def watching_lens_call(*, model, messages, token_cap, **options):
        dispatched.append(model)
        return await composed.lens_call(model=model, messages=messages,
                                        token_cap=token_cap, **options)

    asyncio.run(review_mod.review(
        repo, settings=composed.settings, lens_call=watching_lens_call,
    ))

    assert sorted(dispatched) == sorted(lens.model for lens in composed.panel)


def test_wiring_refusals_classifies_preparation_failures():
    """One list, and both surfaces classify every refusal by it (§ compose docstring: "all
    refusals, all before anything is dispatched or billed"). A refusal a future pipeline
    change raises from a module not represented here reaches the top as a bare `Exception`,
    which both surfaces' last-resort arm classifies as exit 1 — a run that happened and was
    billed — when it is actually the opposite: nothing was ever dispatched. Pinned by
    identity rather than by name, so a class renamed, removed, or swapped for a different
    one in the same module fails here rather than leaving the two surfaces silently
    misclassifying it together.
    """
    from glovesoff.permissions import Required
    from glovesoff.pull_requests import Moved

    assert set(wiring.REFUSALS) == {
        review_mod.ReviewError,
        panel.PanelError,
        panel.UnknownReviewer,
        target_mod.TargetError,
        Moved,
        context.ContextError,
        snapshot.SnapshotError,
        independence.IndependenceError,
        config.ConfigError,
        Required,
        gitsafe.GitSafeError,
    }


#: Every exception class this package defines that is deliberately NOT in `REFUSALS`, with
#: the reason it is not. Read as: "something was, or may have been, dispatched and billed
#: by the time this is raised" — or "this never reaches a surface uncaught".
#:
#: The point of writing the NON-refusals down is which way the guard fails. `REFUSALS`
#: pinned by membership only says the listed classes are there; a new pre-dispatch
#: exception class simply never appears in it, and both surfaces then classify it as exit 1
#: — "the panel was billed" — when nothing was dispatched at all. Deriving the population
#: from the source and requiring every member to be classified means a new class reddens
#: this file until someone decides which it is.
NOT_A_REFUSAL = {
    ("hosts", "HostError"): (
        "raised only while panel.for_host resolves the host, which converts it to "
        "PanelError before anything is dispatched; it never reaches a surface"
    ),
    ("process", "ProcessError"): (
        "internal CLI execution error; preflight converts it to ReviewError, "
        "investigation retains it as a failed reviewer result"
    ),
    ("run", "RunError"): "the run happened and produced nothing; the lenses were billed",
    ("ledger_memory", "_Partial"): (
        "internal to replaying the ledger's decisions log: caught there and recorded as a "
        "partly applied entry; it never leaves catch_up"
    ),
    ("ledger", "LedgerError"): (
        "raised only by the local findings ledger, after a review has finished; the review "
        "surfaces turn it into a warning and `gloves-off ledger` commands report it themselves"
    ),
    ("codex_runner", "ExecutableChanged"): (
        "raised inside a Codex investigation and retained there as a failed reviewer "
        "result, like AGY's identity check; it never escapes the runner"
    ),
    ("muse_runner", "IdentityChanged"): (
        "raised inside a Muse investigation and retained there as a failed reviewer result, "
        "like Codex's ExecutableChanged; it never escapes the runner"
    ),
    ("muse_isolation", "SubscriptionRefused"): (
        "a ValueError: review converts it to ReviewError before dispatch, and an "
        "investigation's pre-launch recheck retains it as a failed reviewer result"
    ),
    ("transport", "TransportError"): "raised by a dispatch, so a call was made",
    ("http", "HttpError"): "a request that reached the network",
    ("findings", "FindingsError"): "parsing a dispatched answer",
    ("jail", "JailError"): "a tool call inside a dispatched role loop",
    ("independence", "IdentityError"): "an assessment of a response that was dispatched",
    ("installer", "SetupError"): (
        "`gloves-off setup`, which dispatches nothing and exits 2 on it itself; a review never "
        "raises it"
    ),
    ("provenance", "ProvenanceError"): (
        "`gloves-off verify` and the MCP verify tool, which dispatch nothing and classify it "
        "themselves; a review never raises it"
    ),
}

#: A class whose bases are spelled this way is an exception. Enough for this package, whose
#: exceptions all derive straight from `Exception`, and it is checked against the count
#: below so a spelling this misses cannot silently shrink the population to nothing.
_EXCEPTION_BASES = ("Error", "Exception")


def package_exception_classes():
    """Every exception class defined under `src/glovesoff`, as (module, name) pairs.

    Read from the SOURCE with `ast` rather than by importing: importing the package would
    pull in `mcp_server`, whose dependency is an optional extra, and a guard that cannot run
    without an extra is a guard that gets skipped.
    """
    import ast

    root = ROOT / "src" / "glovesoff"
    found = set()
    for path in sorted(root.glob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if not isinstance(node, ast.ClassDef):
                continue
            for base in node.bases:
                name = base.id if isinstance(base, ast.Name) else getattr(base, "attr", "")
                if name.endswith(_EXCEPTION_BASES):
                    found.add((path.stem, node.name))
                    break
    return found


def test_the_exception_scan_finds_a_real_population():
    """A derivation that finds nothing classifies nothing."""
    found = package_exception_classes()
    assert found, f"the scan collapsed: {sorted(found)}"
    assert ("config", "ConfigError") in found
    assert ("run", "RunError") in found


def test_every_exception_this_package_defines_is_classified_as_refusal_or_not():
    """Derived, not listed. `REFUSALS` pinned by membership answers "are these seven here";
    the question both surfaces actually ask is "is everything that can reach me here" — and
    a new pre-dispatch exception class answered that one wrongly, silently, as exit 1.

    A class added anywhere in this package now fails here until it is either put in
    `REFUSALS` or written into `NOT_A_REFUSAL` with the reason it is not one.
    """
    classified = {(cls.__module__.rsplit(".", 1)[-1], cls.__name__)
                  for cls in wiring.REFUSALS} | set(NOT_A_REFUSAL)

    unclassified = sorted(package_exception_classes() - classified)

    assert not unclassified, (
        "these exception classes are in neither wiring.REFUSALS nor NOT_A_REFUSAL, so both "
        "surfaces would report them as exit 1 — a run that happened and was billed — "
        f"whether or not anything was ever dispatched: {unclassified}"
    )


def test_nothing_is_both_a_refusal_and_not_one():
    """The two sides of the classification cannot overlap, or the guard above is satisfied
    by naming a class twice."""
    refusals = {(cls.__module__.rsplit(".", 1)[-1], cls.__name__) for cls in wiring.REFUSALS}
    assert not refusals & set(NOT_A_REFUSAL)


def test_wiring_refusals_are_distinct_and_never_a_run_error():
    """`run.RunError` says "it happened and billed"; everything in `REFUSALS` says "nothing
    was dispatched". The two must never overlap, or the exit code stops distinguishing a
    panel already paid for from one that never dialled anything."""
    assert len(set(wiring.REFUSALS)) == len(wiring.REFUSALS), "a duplicate entry"
    for cls in wiring.REFUSALS:
        assert issubclass(cls, Exception)
        assert not issubclass(cls, run.RunError), cls
