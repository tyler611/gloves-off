import os
import subprocess
from pathlib import Path

import pytest


def run(args: list[str], cwd: Path) -> str:
    """Run a git command in `cwd`, raising with its stderr on failure."""
    result = subprocess.run(args, cwd=cwd, capture_output=True, text=True, check=False)
    if result.returncode != 0:
        raise AssertionError(f"{' '.join(args)} failed: {result.stderr}")
    return result.stdout


@pytest.fixture
def git_repo(tmp_path: Path) -> Path:
    """A real git repository with one commit, isolated from the user's git config."""
    repo = tmp_path / "repo"
    repo.mkdir()
    run(["git", "init", "-q", "-b", "main"], repo)
    run(["git", "config", "user.email", "test@example.invalid"], repo)
    run(["git", "config", "user.name", "Test"], repo)
    run(["git", "config", "commit.gpgsign", "false"], repo)
    (repo / "app.py").write_text("def add(a, b):\n    return a + b\n")
    run(["git", "add", "."], repo)
    run(["git", "commit", "-q", "-m", "initial"], repo)
    return repo


@pytest.fixture(autouse=True)
def isolate_home(monkeypatch, tmp_path_factory):
    """Settings the operator has under this or an earlier name must not reach a test."""
    monkeypatch.setenv("HOME", str(tmp_path_factory.mktemp("home")))


@pytest.fixture
def command_on_path(monkeypatch, tmp_path_factory):
    """Approval hints name the short command only where it is installed."""
    folder = tmp_path_factory.mktemp("bin")
    command = folder / "gloves-off"
    command.write_text("#!/bin/sh\nexit 1\n")
    command.chmod(0o755)
    monkeypatch.setenv("PATH", f"{folder}{os.pathsep}{os.environ['PATH']}")


@pytest.fixture(autouse=True)
def isolate_pi_runtime(monkeypatch, tmp_path):
    """Offline tests must never discover an operator's installed live reviewer."""
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "user-data"))


@pytest.fixture(autouse=True)
def reviewer_platform_is_macos(monkeypatch):
    """Subscription reviewer CLIs are macOS-only, so `panel.unavailable` and
    `access.route` refuse them elsewhere. The offline suite drives fake CLIs and must give
    the same result on the Linux CI runners; `test_cli_reviewers_require_macos` checks the
    gate itself. Only these two availability checks see macOS: the runners' own sandbox
    checks still read the real platform."""
    import sys

    from glovesoff import access, panel

    class MacOS:
        platform = "darwin"

        def __getattr__(self, name):
            return getattr(sys, name)

    macos = MacOS()
    monkeypatch.setattr(panel, "sys", macos)
    monkeypatch.setattr(access, "sys", macos)


@pytest.fixture(autouse=True)
def no_real_agent_config(monkeypatch, tmp_path):
    """The suite must never touch the operator's own coding agents. Installing the plugin
    runs each agent's CLI, and refreshing it runs the real `glovesoff` on PATH, so both are
    refused here; tests that exercise them pass their own fakes."""
    from glovesoff import plugins, software

    def refuse(*args, **kwargs):
        raise AssertionError("a test reached a real agent or gloves-off command")

    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "user-config"))
    monkeypatch.setattr(plugins, "_run", refuse)
    monkeypatch.setattr(software, "refresh_plugins", lambda: None)


@pytest.fixture(autouse=True)
def no_real_mac_dialog(monkeypatch):
    """The suite must never open a real confirmation on a developer's Mac. Tests that
    exercise a dialog replace these two themselves."""
    from glovesoff import plan_action

    def refuse(*args, **kwargs):
        raise AssertionError("a test reached the real Mac dialog")

    monkeypatch.setattr(plan_action, "available", lambda: False)
    monkeypatch.setattr(plan_action, "prompt", refuse)


@pytest.fixture
def consenting_operator(monkeypatch):
    """Exercise the full transport after an explicit local decision on the fake accounts."""
    from glovesoff import access

    monkeypatch.setattr(access, "confirm", lambda *args, **kwargs: None)
    monkeypatch.setattr(access, "terminal", lambda: True)
    monkeypatch.setattr(access.typer, "confirm", lambda *args, **kwargs: True)
