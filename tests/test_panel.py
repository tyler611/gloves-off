import pytest

from glovesoff import panel, registry


def test_the_default_panel_is_the_registry_default():
    resolved = panel.resolve_panel({})
    assert {lens.name for lens in resolved} == set(registry.default_lenses())


def test_a_model_override_changes_the_derived_family():
    resolved = panel.resolve_panel(
        {"lenses": {"glm": {"model": "anthropic/claude-sonnet-5"}}}
    )
    glm = next(lens for lens in resolved if lens.name == "glm")
    assert glm.model == "anthropic/claude-sonnet-5"
    assert glm.family == "anthropic"


def test_an_override_to_an_unprovable_model_refuses():
    with pytest.raises(panel.PanelError) as excinfo:
        panel.resolve_panel({"lenses": {"glm": {"model": "mystery-9"}}})
    assert "glm" in str(excinfo.value)
    assert "UNPROVABLE" in str(excinfo.value)


def test_a_disabled_lens_is_dropped():
    resolved = panel.resolve_panel({"disabled_lenses": ["glm"]})
    assert "glm" not in {lens.name for lens in resolved}


def test_a_lens_disabled_in_its_own_table_is_dropped():
    """Validating `enabled` and then ignoring it would be a silent misconfiguration."""
    resolved = panel.resolve_panel({"lenses": {"glm": {"enabled": False}}})
    assert "glm" not in {lens.name for lens in resolved}


def test_explicitly_requesting_a_disabled_lens_refuses():
    with pytest.raises(panel.PanelError) as excinfo:
        panel.resolve_panel({"panel": ["glm"], "disabled_lenses": ["glm"]})
    assert "glm" in str(excinfo.value)


def test_requesting_an_unknown_lens_refuses_and_lists_the_known_ones():
    with pytest.raises(panel.PanelError) as excinfo:
        panel.resolve_panel({"panel": ["gmm"]})
    assert "gmm" in str(excinfo.value)
    assert "glm" in str(excinfo.value)


def test_one_rival_is_a_valid_panel():
    assert [one.name for one in panel.resolve_panel({"panel": ["glm"]})] == ["glm"]


def test_disabling_everything_refuses():
    with pytest.raises(panel.PanelError):
        panel.resolve_panel({"disabled_lenses": ["glm", "minimax", "deepseek"]})


def test_every_lens_uses_the_adversarial_stance():
    assert all(one.stance == "adversarial" for one in panel.resolve_panel({}))


def test_a_lens_defaults_to_the_default_endpoint():
    resolved = panel.resolve_panel({})
    assert all(lens.endpoint == "default" for lens in resolved)


def test_a_lens_endpoint_override_is_applied():
    resolved = panel.resolve_panel({"lenses": {"glm": {"endpoint": "gateway"}}})
    glm = next(lens for lens in resolved if lens.name == "glm")
    assert glm.endpoint == "gateway"
    # The override moves where the lens is dialled, never which family it counts as.
    assert glm.family == "glm"


@pytest.mark.parametrize(
    ("platform", "expected"), [("linux", "requires macOS"), ("darwin", "")],
)
def test_cli_reviewers_require_macos(monkeypatch, tmp_path, platform, expected):
    """The suite runs as macOS (see conftest); this pins the gate on other platforms."""
    from types import SimpleNamespace

    monkeypatch.setattr(panel, "sys", SimpleNamespace(platform=platform))
    executable = tmp_path / "codex"
    executable.write_text("#!/bin/sh\n")
    executable.chmod(0o755)
    lens = registry.Lens(name="codex_review", transport="codex_cli", model="m",
                         sight="sighted", stance="adversarial", executable=str(executable))
    assert panel.unavailable(lens) == expected
    api = registry.Lens(name="api", transport="api", model="m", sight="sighted",
                        stance="adversarial")
    assert panel.unavailable(api) == ""


def test_a_fresh_install_is_told_to_run_setup():
    """With no reviewer registered, a host's default reviewer is a name the user never
    chose; the error says how to set one up instead."""
    unknown = panel.UnknownReviewer("unknown lens 'codex_review'; known: deepseek")
    assert panel.explain(unknown, {}) == panel.NOT_SET_UP
    assert "gloves-off setup" in panel.NOT_SET_UP
    assert panel.explain(unknown, {"lenses": {"claude_review": {}}}) == str(unknown)
    assert panel.explain(unknown, {"panel": ["deepseek"]}) == str(unknown)
    assert panel.explain(ValueError("other"), {}) == "other"
    # A named preset that is excluded keeps its own reason.
    assert panel.explain(panel.PanelError("excluded"), {}) == "excluded"
