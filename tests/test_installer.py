"""`gloves-off setup`: installs the skill per host, registers reviewers, clobbers nothing."""

import tomllib
from pathlib import Path

import pytest

from glovesoff import config, installer


def _env(tmp_path: Path) -> dict[str, str]:
    return {"HOME": str(tmp_path), "XDG_CONFIG_HOME": str(tmp_path / ".config")}


def _which(found: dict[str, str]):
    return lambda name: found.get(name)


@pytest.fixture
def bins(tmp_path: Path) -> dict[str, str]:
    out = {}
    for name in ("claude", "codex"):
        path = tmp_path / "bin" / name
        path.parent.mkdir(exist_ok=True)
        path.write_text("#!/bin/sh\n")
        out[name] = str(path)
    return out


def test_fresh_setup_installs_skills_and_registers_both_reviewers(tmp_path, bins):
    planned = installer.plan(_env(tmp_path), home=tmp_path, which=_which(bins),
                             codex_model="gpt-6.2-sol")
    installer.apply(planned)

    source = installer.bundled_skill()
    for folder in (".claude/skills/gloves-off", ".agents/skills/gloves-off"):
        installed = tmp_path / folder / "SKILL.md"
        assert installed.read_bytes() == (source / "SKILL.md").read_bytes()
    written = tomllib.loads((tmp_path / ".config/glovesoff/config.toml").read_text())
    assert written["runners"]["claude_account"]["model"] == installer.DEFAULT_CLAUDE_MODEL
    assert written["runners"]["codex_account"]["model"] == "gpt-6.2-sol"
    assert written["lenses"] == {"claude_review": {"runner": "claude_account"},
                                 "codex_review": {"runner": "codex_account"}}


def test_second_run_changes_nothing(tmp_path, bins):
    env = _env(tmp_path)
    installer.apply(installer.plan(env, home=tmp_path, which=_which(bins),
                                   codex_model="gpt-6.2-sol"))
    again = installer.plan(env, home=tmp_path, which=_which(bins), codex_model="gpt-6.2-sol")
    assert again.lines() == []


def test_a_changed_skill_is_kept_unless_forced(tmp_path, bins):
    target = tmp_path / ".claude/skills/gloves-off"
    target.mkdir(parents=True)
    (target / "SKILL.md").write_text("my edits\n")
    planned = installer.plan(_env(tmp_path), home=tmp_path, which=_which(bins),
                             hosts=("claude",))
    assert planned.skills == []
    assert any("--force" in note for note in planned.notes)
    forced = installer.plan(_env(tmp_path), home=tmp_path, which=_which(bins),
                            hosts=("claude",), force=True)
    assert len(forced.skills) == 1


def test_existing_reviewer_config_is_never_replaced(tmp_path, bins):
    env = _env(tmp_path)
    path = config.global_path(env)
    path.parent.mkdir(parents=True)
    path.write_text('[runners.claude_account]\nadapter = "claude"\n'
                    f'executable = "{bins["claude"]}"\nmodel = "fable"\n')
    planned = installer.plan(env, home=tmp_path, which=_which(bins), hosts=("claude",))
    assert planned.config_additions == {}


def test_codex_without_a_model_is_skipped_with_a_note(tmp_path, bins):
    planned = installer.plan(_env(tmp_path), home=tmp_path, which=_which(bins),
                             hosts=("codex",))
    assert set(planned.config_additions["runners"]) == {"claude_account"}
    assert any("--codex-model" in note for note in planned.notes)


def test_codex_model_is_read_from_the_codex_config(tmp_path, bins):
    (tmp_path / ".codex").mkdir()
    (tmp_path / ".codex/config.toml").write_text('model = "gpt-6.2-astra"\n')
    planned = installer.plan(_env(tmp_path), home=tmp_path, which=_which(bins),
                             hosts=("codex",))
    assert planned.config_additions["runners"]["codex_account"]["model"] == "gpt-6.2-astra"


def test_missing_cli_is_skipped(tmp_path):
    planned = installer.plan(_env(tmp_path), home=tmp_path, which=_which({}))
    assert planned.lines() == []
    # claude, codex, agy and grok are all built in; each missing CLI gets one note.
    assert len(planned.notes) == 4


def test_unknown_host_refuses(tmp_path, bins):
    with pytest.raises(installer.SetupError):
        installer.plan(_env(tmp_path), home=tmp_path, which=_which(bins), hosts=("gemini",))


def test_a_linked_skill_is_left_alone(tmp_path, bins):
    target = tmp_path / ".claude/skills/gloves-off"
    target.parent.mkdir(parents=True)
    target.symlink_to(installer.bundled_skill())
    planned = installer.plan(_env(tmp_path), home=tmp_path, which=_which(bins),
                             hosts=("claude",))
    assert planned.skills == []


def test_a_linked_cli_is_registered_by_its_launcher_path(tmp_path, bins):
    """An upgrade that repoints the launcher link must not strand the saved runner."""
    launcher = tmp_path / "bin" / "claude-link"
    launcher.symlink_to(bins["claude"])
    planned = installer.plan(_env(tmp_path), home=tmp_path,
                             which=_which({"claude": str(launcher)}), hosts=("claude",))
    spec = planned.config_additions["runners"]["claude_account"]
    assert spec["executable"] == str(launcher)


def test_a_copy_that_appears_after_planning_is_not_replaced(tmp_path):
    env = {"HOME": str(tmp_path), "XDG_CONFIG_HOME": str(tmp_path / ".config")}
    launcher = tmp_path / "grok"
    launcher.write_text("#!/bin/sh\n")
    planned = installer.plan(env, home=tmp_path, which={"grok": str(launcher)}.get,
                             hosts=("grok",))
    target = tmp_path / ".agents/skills/gloves-off"
    assert [t for _h, _s, t in planned.skills] == [target]
    target.mkdir(parents=True)
    (target / "SKILL.md").write_text("customised\n")
    installer.apply(planned)
    assert (target / "SKILL.md").read_text() == "customised\n"
    assert any("appeared after planning" in note for note in planned.notes)
