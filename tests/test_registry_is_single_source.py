"""Guards that the registry is the only place a lens list lives (§5).

Design documents under docs/superpowers/ are excluded: they argue ABOUT the registry,
quoting its contents to explain a decision or write a test, and are dated records of
reasoning rather than a live surface that renders a lens list to users. The rule this
enforces is that no *product* surface hand-maintains the list.

The files searched are the tracked set, by way of `_tracked.tracked_files`, not a walk of
the working tree: a surface that could drift is one a push publishes, and an ignored
scratch file — a journal, a local note — must never gate the build.
"""

import re
from pathlib import Path

from _tracked import ROOT, tracked_files

from glovesoff import config, panel, registry

ALLOWED = {
    ROOT / "src" / "glovesoff" / "registry.py",
    ROOT / "examples" / "glovesoff.toml",
}

EXCLUDED_PREFIXES = ("docs/superpowers/",)

SECRET_SHAPES = (
    r"sk-[A-Za-z0-9]{16,}",
    r"AIza[A-Za-z0-9_\-]{16,}",
    r"-----BEGIN [A-Z ]*PRIVATE KEY-----",
)

EXAMPLE = ROOT / "examples" / "glovesoff.toml"


def searched_files() -> list[Path]:
    """The published surfaces that could hand-maintain a lens list: docs and modules."""
    found = []
    for path in tracked_files():
        name = path.relative_to(ROOT).as_posix()
        if name.startswith(EXCLUDED_PREFIXES):
            continue
        is_doc = path.suffix == ".md" and (name.startswith("docs/") or "/" not in name)
        is_module = path.suffix == ".py" and name.startswith("src/")
        if is_doc or is_module:
            found.append(path)
    return found


def test_the_guard_searches_a_real_file_set():
    """A guard that searches nothing is green for the wrong reason."""
    searched = searched_files()
    assert len(searched) >= 3, f"only {len(searched)} files searched"
    assert any(p.name == "README.md" for p in searched)
    assert any(p.suffix == ".py" for p in searched)


def test_no_document_or_module_hardcodes_the_full_lens_list():
    names = {lens.name for lens in registry.DEFAULT_LENSES}
    offenders = []
    for path in searched_files():
        if path in ALLOWED:
            continue
        text = path.read_text(encoding="utf-8", errors="replace")
        if all(name in text for name in names):
            offenders.append(str(path.relative_to(ROOT)))
    assert not offenders, (
        "these files contain the complete lens list and will drift; "
        f"render from the registry instead: {offenders}"
    )


def test_every_family_in_the_default_panel_has_a_pattern():
    pattern_families = {fam for fam, _ in registry.FAMILY_PATTERNS}
    for lens in registry.DEFAULT_LENSES:
        assert lens.family in pattern_families


def routed(settings) -> dict:
    """The step that resolves an endpoint NAME against the endpoint table.

    Parsing accepts any non-empty name and `config.endpoints` only builds the table, so
    `endpoint = "gatway"` survives both and the file looks fine right up to the preflight
    refusal a reader meets. The README's own fence guard runs this for the same reason;
    the shipped example is the other document a reader copies, and it was checked one step
    short of the same line.
    """
    plan = panel.dispatch_plan(settings)
    return dict(config.model_route(settings, plan.lenses))


def test_the_example_config_parses_and_routes():
    data = config.load_file(EXAMPLE)
    assert data != {}
    route = routed(data)
    assert set(route.values()) == {registry.DEFAULT_ENDPOINT_NAME}, (
        "the shipped example declares one endpoint, so everything it dispatches dials it"
    )


#: Every line the example asks a reader to uncomment, marked this way rather than left to a
#: prose "Uncomment to ..." with no fixed boundary — the identical defect the external
#: review caught in the README was `proctor_model` written after the `[endpoints.gateway]`
#: table header it was meant to precede, which reads exactly like valid TOML to a human and
#: is silently a different setting to a parser.
_UNCOMMENT_MARKER = re.compile(r"^# uncomment: (.*)$", re.MULTILINE)

def example_uncommented() -> str:
    """The example exactly as its own prose instructs a reader to edit it: the shipped
    `proctor_model` line replaced, and every `# uncomment: ` marker uncommented in place."""
    text = EXAMPLE.read_text(encoding="utf-8")
    assert _UNCOMMENT_MARKER.search(text), "the example's uncomment markers went missing"
    return _UNCOMMENT_MARKER.sub(r"\1", text)


def test_the_example_configs_uncomment_block_parses_and_validates(tmp_path):
    """The file with its documented edit actually applied — parsed, not read.

    This is the guard that would have caught the example carrying the same ordering defect
    the README's own copy had: a `proctor_model` written after the `[endpoints.gateway]`
    table header it must precede reads as prose but resolves as
    `endpoints.gateway.proctor_model` to anything that actually parses it.
    """
    uncommented = example_uncommented()
    path = tmp_path / "uncommented.toml"
    path.write_text(uncommented, encoding="utf-8")
    data = config.load_file(path)

    resolved = config.endpoints(data)
    assert set(resolved) == {registry.DEFAULT_ENDPOINT_NAME, "gateway"}
    # Every line of the uncomment block, resolved. Two of the four were unasserted, so
    # deleting or misspelling their `# uncomment: ` marker left this green — a guard over
    # an opt-in block that does not check what the block opts you into. `trusted_echo` is
    # the one that matters most: unasserted, the example could stop granting the gateway
    # the trust its own prose says it grants and nothing would notice.
    assert resolved["gateway"].url == "https://gateway.example.com/v1"
    assert resolved["gateway"].api_key_ref == "env:MY_GATEWAY_KEY"
    assert resolved["gateway"].trusted_echo is True

    route = routed(data)
    glm = registry.default_lenses()["glm"]
    assert route["gateway", glm.model] == "gateway"
    for lens in registry.DEFAULT_LENSES:
        if lens.name != "glm":
            assert route[lens.endpoint, lens.model] == registry.DEFAULT_ENDPOINT_NAME
    assert data["lens_token_cap"] == 32000


def test_the_example_config_contains_no_credentials():
    text = EXAMPLE.read_text()
    for shape in SECRET_SHAPES:
        assert not re.search(shape, text), f"example config matches secret shape {shape}"


def test_the_example_references_keys_by_environment_indirection():
    assert "env:" in EXAMPLE.read_text()


def test_the_example_config_uses_the_registry_defaults():
    """Two documents, one decision. A model slug is only meaningful against the endpoint
    that resolves it, so the example may not drift from the registry."""
    example = config.load_file(EXAMPLE)
    assert example["endpoint"] == registry.DEFAULT_ENDPOINT
    assert example["api_key_ref"] == registry.DEFAULT_KEY_REF


def test_the_examples_lens_override_names_the_shipped_model():
    """The override demonstrates the syntax; it must not demonstrate a stale slug."""
    example = config.load_file(EXAMPLE)
    shipped = registry.default_lenses()
    for name, spec in example.get("lenses", {}).items():
        assert name in shipped, f"the example overrides unknown lens {name!r}"
        assert spec["model"] == shipped[name].model
