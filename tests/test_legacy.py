"""Settings under an earlier name must neither authorize work nor silently disappear."""

import json
import tomllib
from pathlib import Path

import pytest
from typer.testing import CliRunner

from glovesoff import (
    cli,
    config,
    context,
    integrations,
    keychain,
    mcp_server,
    provenance,
    snapshot,
)

OLD = ("xspar", "parallax")


def test_one_product():
    root = Path(__file__).resolve().parents[1]
    package = tomllib.loads((root / "pyproject.toml").read_text())["project"]
    assert package["name"] == "gloves-off"
    assert package["scripts"] == {"gloves-off": "glovesoff.cli:main",
                                  "glovesoff": "glovesoff.cli:main"}
    for name in OLD:
        assert not (root / "src" / name).exists()


@pytest.mark.parametrize("old", OLD)
@pytest.mark.parametrize("new", [{}, {"GLOVESOFF_MCP_ROOTS": "/"}])
def test_old_mcp_allowlist_fails_closed(old, new):
    roots, error = mcp_server._allowed_roots({f"{old.upper()}_MCP_ROOTS": "", **new})
    assert roots == () and "GLOVESOFF_MCP_ROOTS" in error


@pytest.mark.parametrize("old", OLD)
def test_old_overrides_never_leak_or_apply(old):
    with pytest.raises(config.ConfigError, match="GLOVESOFF_") as exc:
        config.env_overrides({f"{old.upper()}_ENDPOINT": "private.invalid"})
    assert "private.invalid" not in str(exc.value)


@pytest.mark.parametrize("old", OLD)
def test_nested_settings_cannot_hide_legacy_project(old, git_repo, monkeypatch):
    nested = git_repo / "nested"
    nested.mkdir()
    (nested / ".glovesoff.toml").touch()
    (git_repo / f".{old}.toml").touch()
    with pytest.raises(config.ConfigError, match=r"\.glovesoff\.toml"):
        config.project_path(nested)
    monkeypatch.chdir(nested)
    result = CliRunner().invoke(cli.app, ["config", "watchdog_seconds", "5", "--project"])
    assert result.exit_code == 2
    assert not (nested / ".glovesoff.toml").read_bytes()


@pytest.mark.parametrize("old", OLD)
def test_old_desktop_entry_even_alongside_new(old, tmp_path):
    path = tmp_path / "config.toml"
    path.write_text(f"[mcp_servers.glovesoff]\n[mcp_servers.{old}]\n")
    with pytest.raises(config.ConfigError, match="integration"):
        integrations._entry("codex", path)


@pytest.mark.parametrize("name", OLD)
def test_previous_settings_dont_start_a_fresh_install(name, tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)
    old = tmp_path / ".config" / name
    old.mkdir(parents=True)
    (old / "config.toml").touch()
    result = CliRunner().invoke(cli.app, ["setup", "--host", "codex", "--offline"])
    assert result.exit_code == 2 and "migrat" in result.output.lower()
    assert not (old.parent / "glovesoff").exists()


def test_saved_keys_are_still_found_after_the_rename(monkeypatch):
    """Both labels address items already in users' Keychains. Renaming either loses keys."""
    seen = []

    def run(command, **_):
        seen.append(command)
        raise OSError

    monkeypatch.setattr(keychain.sys, "platform", "darwin")
    monkeypatch.setattr(keychain.subprocess, "run", run)
    reference = "keychain:xspar.v1." + "0" * 32
    assert keychain.managed(reference) and keychain.managed(keychain.fresh())
    with pytest.raises(config.ConfigError):
        keychain.perform("read", reference, "https://api.example.invalid")
    assert seen[0][-2] == "xspar.v1." + "0" * 32 and seen[0][-1].startswith("XSpar-")


@pytest.mark.parametrize("plan_only", [True, False])
def test_chat_reports_from_before_the_rename_still_verify(plan_only, git_repo, tmp_path):
    run = tmp_path / "result"
    run.mkdir()
    with snapshot.materialize(git_repo, "plan", target=snapshot.OLD_CHAT_FILE,
                              plan_only=plan_only, chat_text="Synthetic proposal") as snap:
        assert snapshot.OLD_CHAT_FILE in snap.files
        (run / "manifest.json").write_text(json.dumps(snap.manifest()))
        (run / "context.md").write_text(
            context.build(snap, target=snapshot.OLD_CHAT_FILE).text)
        provenance.write_record(run, snap.fingerprint, git_repo)
    assert provenance.check(run)[0] == "current"


#: Where an earlier name has to stay, and why.
KEPT = {
    "src/glovesoff/legacy.py": "refuses settings left under an earlier name",
    "src/glovesoff/keychain.py": "locates keys already in the Keychain",
    "src/glovesoff/snapshot.py": "re-reads chat reports recorded before the rename",
    "src/glovesoff/pi_data/package.json": "pinned by the runtime lock digest",
    "src/glovesoff/pi_data/package-lock.json": "pinned by the runtime lock digest",
    "docs/configuration.md": "documents the reserved Keychain service names",
    "tests/test_legacy.py": "",
    "tests/test_interactive_setup.py": "uses a Keychain reference",
    "tests/test_privacy_scan.py": "names historical documents",
    "tests/test_public_beta.py": "names historical commands",
}


@pytest.mark.parametrize("old", OLD)
def test_no_retired_brand_in_current_product(old):
    root = Path(__file__).resolve().parents[1]
    for name in (root / "scripts/public-files.txt").read_text().splitlines():
        assert old not in name.lower()
        path = root / name
        if name in KEPT or path.is_symlink() or name == "CHANGELOG.md":
            continue
        text = path.read_text()
        if name == "docs/install.md":
            text = text.split("### Upgrading a private beta", 1)[0]
        assert old not in text.lower(), name
