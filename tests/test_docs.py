"""The README's configuration claims, pinned to the code that makes them true.

The README is the one document a user reads before anything else, and the settings it names
are the ones they will type. When a configuration key is renamed, this fails rather than
leaving the instructions quietly wrong — the same law as the registry's single-source test,
applied to the settings rather than to the lenses.
"""

import re
from collections.abc import Mapping
from pathlib import Path
from typing import NamedTuple

import pytest

from glovesoff import config, independence, panel, registry

ROOT = Path(__file__).resolve().parents[1]
README = ROOT / "README.md"

#: The settings that decide where a run's requests go and what its answers are allowed to
#: claim. A user cannot point this tool at their own endpoint without all three.
TRANSPORT_SETTINGS = ("endpoint", "api_key_ref", "trusted_echo")

def readme() -> str:
    text = README.read_text(encoding="utf-8")
    assert "(docs/configuration.md)" in text
    return text + "\n" + (ROOT / "docs/configuration.md").read_text(encoding="utf-8")


def _section(text: str, heading: str, *, stop_at_subsections: bool = False) -> str:
    """The body of one README section: from `heading` up to the next heading at or above
    its own level in the document, never further.

    A guard whose section runs into whatever follows is satisfiable by prose that was never
    part of the feature it claims to isolate — `text.split(heading, 1)[-1]` alone runs to
    the end of the file, so gutting the section's actual body leaves every assertion still
    green as long as the words it checks for appear somewhere later in the README.
    `stop_at_subsections` is for a heading that is itself a subsection (`###`): its siblings
    are `###` too, so the cut has to be the nearer of the next `##` or `###`, not only `##`.
    """
    parts = text.split(heading, 1)
    assert len(parts) == 2, f"the README has no {heading!r} section"
    body = parts[1]
    markers = ["\n## "]
    if stop_at_subsections:
        markers.append("\n### ")
    cut = min((body.index(marker) for marker in markers if marker in body), default=len(body))
    return body[:cut]


def configuration_section() -> str:
    """The part of the README a user reads before pointing this at their own endpoint."""
    return _section(readme(), "## Configuration")


@pytest.mark.parametrize("key", TRANSPORT_SETTINGS)
def test_the_readme_documents_every_transport_setting(key):
    assert key in config.KNOWN_KEYS, f"{key!r} is no longer a configuration key"
    assert key in readme(), f"the README does not document {key!r}"








def test_the_readme_says_a_stale_run_must_not_be_acted_on():
    """`gloves-off verify` reports staleness; it does not rewrite the run's artifacts, which
    are the record of what that run saw. So the reader is left holding a `report.md` full
    of grades that no longer describe the tree, and the README has to say so."""
    text = readme()
    assert "report.md" in text
    assert "re-run the review" in text


def test_the_readme_pins_the_shipped_endpoint_and_key_ref():
    """Two documents, one decision (§22c): once the registry owns the endpoint and the key
    reference, the README's Configuration example may not drift from it."""
    assert registry.DEFAULT_ENDPOINT in readme()
    assert registry.DEFAULT_KEY_REF in readme()


SPEC = ROOT / "docs" / "superpowers" / "specs" / "2026-08-28-glovesoff-design.md"
CHANGELOG = ROOT / "CHANGELOG.md"


def test_the_readme_says_which_settings_a_repository_may_not_choose():
    """The one breaking change of this wave, and the only migration it asks for.

    Derived from `ENDPOINT_SETTING_KEYS` rather than listed, so a fifth setting joining that
    boundary fails here instead of leaving a user to find the refusal on their next run.
    """
    section = configuration_section()
    for key in sorted(config.ENDPOINT_SETTING_KEYS):
        assert key in section, f"the README does not name {key!r} as yours to decide"
    assert "XDG_CONFIG_HOME" in section, "the refusal names a destination the README omits"
    assert "GLOVESOFF_API_KEY_REF" in section, "the other destination is the environment"


def test_the_changelog_records_the_endpoint_settings_as_breaking():
    text = CHANGELOG.read_text(encoding="utf-8")
    assert "**Breaking.**" in text
    assert ".glovesoff.toml" in text


def test_the_readme_documents_the_endpoints_table():
    """`endpoints` is a configuration key like any other, and the one a user reaches for
    the moment their panel and their graders live in different places."""
    assert "endpoints" in config.KNOWN_KEYS
    assert "[endpoints." in configuration_section()


def endpoints_section() -> str:
    """The subsection this feature adds, isolated so its guards cannot be satisfied by
    prose that was already in the file. `endpoint`, `gateway` and `--trusted-echo` all
    appeared in the README before named endpoints existed, so a guard over the whole
    Configuration section would have been green for the wrong reason."""
    return _section(readme(), "### More than one endpoint", stop_at_subsections=True)




def test_the_readme_says_the_trust_flag_moves_only_the_default_endpoint():
    body = endpoints_section()
    assert "Trust does not travel." in body
    assert "--trusted-echo" in body


def test_the_spec_records_the_endpoints_decision():
    if SPEC.is_file():
        text = SPEC.read_text(encoding="utf-8")
        assert "## 22d." in text
    else:
        text = configuration_section()
        assert "### More than one endpoint" in text
    assert "[endpoints." in text


def test_the_changelog_records_the_endpoints_table():
    assert "[endpoints." in CHANGELOG.read_text(encoding="utf-8")


def test_the_readme_tells_an_agent_how_to_drive_it():
    """Two agent-facing surfaces exist; a reader who cannot find either has neither.

    Bounded at the next `##` heading rather than running to end of file: unbounded, this
    passed on a mention of `gloves-off mcp` or `skills/gloves-off` anywhere below the
    heading — in the Vocabulary, in Design philosophy, in the License — even with this
    section's own body gutted.
    """
    assert "## Using it from an agent" in readme()
    section = _section(readme(), "## Using it from an agent")
    assert "gloves-off mcp" in section
    assert "skills/gloves-off" in section


#: A fence's info string may carry this word — ```toml partial — to opt out of parsing: a
#: worked example that is deliberately incomplete (missing a key a reader is expected to
#: supply) would otherwise have to be silently exempted by name, which is exactly the kind
#: of guard-that-cannot-fail this file exists to refuse.
#:
#: The opt-out is itself guarded, below, by requiring that a marked fence really would fail
#: — a *semantic* sentinel rather than the reader's word for it. Without that, `partial` is
#: a way to exempt any example at all from being run, which is the same guard-that-cannot-
#: fail wearing the opt-out's clothes.
PARTIAL_MARKER = "partial"

#: (info string, body) for every TOML fence, in document order. Nothing else in this
#: project parses the TOML embedded in its own documentation, which is precisely how a
#: table header placed before the role settings that must precede it survived a
#: documentation task, an external review and a fix round: nobody ran the example, they
#: only read it.
#:
#: Case-insensitive, and both fence characters CommonMark allows. Spelled ```` ```toml ````
#: only, this matched neither ```` ```TOML ```` nor a `~~~toml` fence — both of which
#: render identically on GitHub, so a broken example inside one would be read by every user
#: and by nothing else. `^` anchors the opening fence to a line, and the backreference makes
#: the closing delimiter the same one that opened it.
_TOML_FENCE = re.compile(
    r"^(?P<fence>```|~~~)[ \t]*toml[ \t]*(?P<info>[^\n]*)\n(?P<body>.*?)\n(?P=fence)",
    re.DOTALL | re.MULTILINE | re.IGNORECASE,
)


def toml_fences(text: str) -> list[tuple[str, str]]:
    return [(m.group("info"), m.group("body")) for m in _TOML_FENCE.finditer(text)]


def is_partial(info: str) -> bool:
    return info.strip().lower() == PARTIAL_MARKER


#: Everything a fence can be refused by once it is run the whole way. `dispatch_plan` and
#: `model_route` raise more than `ConfigError` does, and the `partial` opt-out below has to
#: recognise every refusal or a fence that legitimately earns its marker fails the guard.
FENCE_REFUSALS = (config.ConfigError, panel.PanelError, independence.IndependenceError)

#: A fence carrying one of these BEGINS a configuration; a fence carrying neither EXTENDS
#: the one before it. That is how the README reads and how a reader's file ends up: the
#: lens snippet declares no endpoints table of its own, and its `endpoint = "gateway"` only
#: means anything against the multi-endpoint example above it. Checked in isolation, that
#: name is never resolved against a table at all — which is exactly how a `gatway` typo on
#: it, and on every role of the example above it, stayed green.
BEGINS_A_CONFIGURATION = frozenset({"endpoint", "endpoints"})


class CheckedFence(NamedTuple):
    """One fence, and what it resolved to once run as a reader's configuration."""

    #: What this fence itself declares — the test for "which example is this".
    own: dict
    #: What it was checked as: itself, over the configuration it extends.
    settings: dict
    plan: panel.Plan
    route: Mapping[tuple[str, str], str]


def resolve_fence(body: str, path: Path, context: Mapping | None = None) -> CheckedFence:
    """One fence, run the whole way a reader's own file is run.

    Parsed, validated, its endpoints resolved, its dispatch plan built, and every model it
    can dispatch ROUTED to one of those endpoints. Construction alone is not the check the
    examples need: `load_file` accepts any non-empty endpoint NAME, and `config.endpoints`
    only builds the table, so `endpoint = "gatway"` on a role survived both and the fence
    stayed green while a reader copying it met a preflight refusal. `model_route` is the
    step that resolves a name against the table, so it is the step the guard has to run.

    `context` is the configuration this fence extends when it declares no destination of
    its own — the lens snippet, whose endpoint name lives in the example above it.
    """
    path.write_text(body + "\n", encoding="utf-8")
    own = config.load_file(path)  # tomllib.load, then the project's own validator
    settings = dict(own) if BEGINS_A_CONFIGURATION & set(own) else {**(context or {}), **own}
    # `load_file` alone would accept `[endpoints.gateway]` with no `api_key_ref` — legal in
    # one file, refused the moment anything resolves it — so the guard runs the step a
    # reader copying the example would hit.
    config.endpoints(settings)
    plan = panel.dispatch_plan(settings)
    route = config.model_route(settings, plan.lenses)
    return CheckedFence(own=own, settings=settings, plan=plan, route=route)


def checked_fences(text: str, tmp_path: Path) -> list[CheckedFence]:
    """Every fence in `text`, checked by the rule this file applies, or an AssertionError.

    A helper rather than a loop inside the README test, so the rule itself is testable: the
    `partial` opt-out is enforced here, and the test below proves it fires by handing this
    a document that abuses the marker.

    Fences are checked in document order, each one carrying forward the configuration built
    so far, because that is the order a reader reads them in and the order their file is
    assembled in.
    """
    out: list[CheckedFence] = []
    context: dict = {}
    for index, (info, body) in enumerate(toml_fences(text)):
        path = tmp_path / f"fence_{index}.toml"
        if is_partial(info):
            # The opt-out has to be EARNED. A fence that resolves cleanly does not need it,
            # and letting one keep the marker turns `partial` into "skip this example",
            # which is how a guard stops being able to fail.
            try:
                resolve_fence(body, path, context)
            except FENCE_REFUSALS:
                continue
            raise AssertionError(
                f"fence {index} is marked {PARTIAL_MARKER!r} but resolves cleanly, so the "
                "marker exempts it from this guard for nothing. Remove the marker."
            )
        checked = resolve_fence(body, path, context)
        out.append(checked)
        context = checked.settings
    return out


def test_every_readme_toml_fence_parses_validates_and_routes(tmp_path):
    """Every fenced TOML example, run the whole way a reader's own file is run.

    Reading the README does not catch a table header written before the role settings that
    must precede it — `endpoints.gateway.proctor_model` reads exactly like prose unless
    something actually parses it. Nor does parsing catch an endpoint NAME that resolves
    against nothing: `endpoint = "gatway"` is a perfectly good string, and this guard was
    green on it until it started routing. The mutation checks that prove it (see the
    report) reintroduce both.
    """
    fences = toml_fences(readme())
    assert len(fences) >= 4, f"the README's worked TOML examples went missing: {fences}"

    saw_default_pair = False
    saw_named_endpoint = False
    saw_lens_on_a_named_endpoint = False
    for checked in checked_fences(readme(), tmp_path):
        own, settings, route = checked.own, checked.settings, checked.route

        if set(own) == {"endpoint", "api_key_ref"}:
            # The Quickstart pair: the prose says these are the shipped defaults.
            assert own["endpoint"] == registry.DEFAULT_ENDPOINT
            assert own["api_key_ref"] == registry.DEFAULT_KEY_REF
            saw_default_pair = True

        if "endpoints" in own:
            # The "more than one endpoint" example: the prose says every grading role can
            # be routed to a second, named endpoint declared in the same file. Asserted
            # through the ROUTE, not through `role_target` alone — `role_target` reads the
            # name a role was given back out, which a typo satisfies just as well as the
            # real name does. The route is where the name meets the table.
            resolved = config.endpoints(settings)
            assert set(resolved) >= {registry.DEFAULT_ENDPOINT_NAME, *own["endpoints"]}
            saw_named_endpoint = True

        for name, spec in (own.get("lenses") or {}).items():
            if "endpoint" not in spec:
                continue
            # The lens snippet, resolved against the example it follows rather than
            # against nothing. Its endpoint name is the one thing the snippet is FOR.
            lens = next(one for one in checked.plan.lenses if one.name == name)
            assert route[lens.endpoint, lens.model] == spec["endpoint"]
            assert spec["endpoint"] != registry.DEFAULT_ENDPOINT_NAME, (
                "a snippet demonstrating a lens on a named endpoint has to name one"
            )
            saw_lens_on_a_named_endpoint = True

    assert saw_default_pair, (
        "no fence shows the bare endpoint/api_key_ref pair the Quickstart names"
    )
    assert saw_named_endpoint, "no fence demonstrates a role routed to a second, named endpoint"
    assert saw_lens_on_a_named_endpoint, (
        "no fence demonstrates a lens routed to a second, named endpoint — the snippet whose "
        "endpoint name was never resolved against anything is the one this guard exists for"
    )


@pytest.mark.parametrize("fence", ["```", "~~~"])
@pytest.mark.parametrize("word", ["toml", "TOML", "Toml"])
def test_the_fence_parser_finds_every_spelling_a_renderer_accepts(fence, word):
    """A spelling this misses is an example nobody runs. GitHub renders all six alike."""
    sample = f"prose\n\n{fence}{word}\nlens_token_cap = 1\n{fence}\n"
    assert toml_fences(sample) == [("", "lens_token_cap = 1")]


def test_a_fence_marked_partial_is_not_parsed(tmp_path):
    """The opt-out itself, proven rather than assumed: a marked fence carrying TOML that
    would fail to parse must still be skipped, not silently let through by accident."""
    sample = (
        "prose\n\n"
        "```toml partial\n"
        "endpoint = \n"  # deliberately invalid; would raise if this fence were parsed
        "```\n\n"
        "more prose\n\n"
        "```toml\n"
        "lens_token_cap = 1\n"
        "```\n"
    )
    fences = toml_fences(sample)
    assert len(fences) == 2
    assert is_partial(fences[0][0])

    parsed = checked_fences(sample, tmp_path)
    assert [checked.own for checked in parsed] == [{"lens_token_cap": 1}], (
        "the partial fence must be skipped, and the other one still checked"
    )


def test_the_partial_marker_cannot_exempt_a_fence_that_does_not_need_it(tmp_path):
    """`partial` was accepted on any fence at all, so marking a perfectly valid example
    `partial` removed it from the guard with no signal — a general-purpose escape hatch out
    of the one test that runs the documentation. The marker now has to be earned."""
    sample = "prose\n\n```toml partial\nlens_token_cap = 1\n```\n"

    with pytest.raises(AssertionError, match=PARTIAL_MARKER):
        checked_fences(sample, tmp_path)


def test_a_partial_fence_earns_its_marker_by_failing_at_any_step(tmp_path):
    """The opt-out has to recognise a refusal from the steps the guard grew, not only from
    the parser. `dispatch_plan` raises `PanelError`, so a fence marked `partial` because a
    reader must supply a real panel would have been reported as exempting itself for
    nothing — the marker made unusable by the check that was meant to police it."""
    sample = 'prose\n\n```toml partial\ndisabled_lenses = ["glm", "minimax", "deepseek"]\n```\n'

    assert checked_fences(sample, tmp_path) == [], "the marker was earned at the plan step"


def test_a_fence_that_names_no_destination_resolves_against_the_one_before_it(tmp_path):
    """The rule the lens snippet depends on, proven on a document this file controls."""
    sample = (
        "prose\n\n```toml\n"
        'endpoint = "https://first.invalid/v1"\napi_key_ref = "env:FIRST_KEY"\n\n'
        '[endpoints.gateway]\nurl = "https://gw.invalid/v1"\napi_key_ref = "env:GW_KEY"\n'
        "```\n\nmore prose\n\n```toml\n"
        '[lenses.glm]\nendpoint = "gateway"\nmodel = "glm-on-the-gateway"\n'
        "```\n"
    )

    first, second = checked_fences(sample, tmp_path)

    assert set(first.own) == {"endpoint", "api_key_ref", "endpoints"}
    assert "endpoints" not in second.own, "the snippet declares no endpoint table of its own"
    assert second.route["gateway", "glm-on-the-gateway"] == "gateway", (
        "the snippet's endpoint name has to resolve against the example above it"
    )


def test_a_fence_that_names_a_destination_does_not_inherit_the_previous_one(tmp_path):
    """The other half, and the one that keeps "extends" from becoming "accumulates". A new
    worked example is a new configuration: if it inherited the last one's endpoint table, a
    name it never declares would resolve anyway and the guard would pass on a fence no
    reader could copy."""
    sample = (
        "prose\n\n```toml\n"
        'endpoint = "https://first.invalid/v1"\napi_key_ref = "env:FIRST_KEY"\n\n'
        '[endpoints.gateway]\nurl = "https://gw.invalid/v1"\napi_key_ref = "env:GW_KEY"\n'
        "```\n\nmore prose\n\n```toml\n"
        'endpoint = "https://second.invalid/v1"\napi_key_ref = "env:SECOND_KEY"\n\n'
        '[lenses.glm]\nendpoint = "gateway"\nmodel = "glm-on-the-gateway"\n'
        "```\n"
    )

    with pytest.raises(config.ConfigError, match="gateway"):
        checked_fences(sample, tmp_path)
