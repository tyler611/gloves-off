"""Offline Claude Desktop registration and restart behavior."""

import json
import os

import pytest
from typer.testing import CliRunner

from glovesoff import access, cli, config, desktop, mcp_server, permissions


@pytest.fixture
def local(monkeypatch, tmp_path, git_repo):
    for key in list(os.environ):
        if key.startswith("GLOVESOFF_"):
            monkeypatch.delenv(key)
    for name in ("HOME", "XDG_CONFIG_HOME", "XDG_STATE_HOME"):
        monkeypatch.setenv(name, str(tmp_path / name))
    monkeypatch.chdir(git_repo)
    monkeypatch.setattr(mcp_server, "_JOBS", {})
    monkeypatch.setattr(mcp_server, "_BOUND_HOST", "claude")
    monkeypatch.setattr(mcp_server, "_DESKTOP", "")
    monkeypatch.setattr(access, "terminal", lambda: False)
    config.write_table(
        config.global_path(os.environ),
        {
            "runners": {
                "account": {
                    "adapter": "codex",
                    "model": "gpt-test",
                    "executable": "/usr/bin/false",
                }
            },
            "lenses": {"codex_review": {"runner": "account"}},
            "reviewer_selection": {"codex_review": "automatic"},
        },
    )
    (git_repo / "app.py").write_text("x = 1\n")
    return git_repo


def connect(repo, monkeypatch):
    before = desktop.inspect()
    entry = desktop.registration([repo])
    desktop.save(before, entry)
    monkeypatch.setenv("GLOVESOFF_MCP_ROOTS", str(repo))
    monkeypatch.setattr(mcp_server, "_DESKTOP", entry["args"][-1])
    return entry


def test_owned_only_and_revalidate(local, monkeypatch):
    path = desktop.path()
    path.parent.mkdir(parents=True)
    original = {"theme": "other", "mcpServers": {"other": {"command": "x"}}}
    path.write_text(json.dumps(original))
    entry = connect(local, monkeypatch)
    after = desktop.inspect()
    assert after.entry == entry
    assert json.loads(path.read_bytes())["theme"] == "other"
    path.write_text(path.read_text() + " ")
    with pytest.raises(config.ConfigError):
        desktop.save(after, None)
    desktop.save(desktop.inspect(), None)
    assert json.loads(path.read_bytes()) == original
    original["mcpServers"]["glovesoff"] = {"command": "user"}
    path.write_text(json.dumps(original))
    with pytest.raises(config.ConfigError):
        desktop.inspect()


async def test_names_approval_restart_and_disconnect(local, monkeypatch):
    connect(local, monkeypatch)
    assert (await mcp_server.glovesoff_projects())["projects"] == [local.name]
    choice = await mcp_server.glovesoff_lenses(local.name, choices=True)
    assert choice["choices"][0]["compatible_additions"] == []
    assert "error" in await mcp_server.glovesoff_lenses(local.name, host="codex")
    assert "error" in await mcp_server.glovesoff_lenses("unknown")
    result = await mcp_server.glovesoff_start_review(local.name)
    await mcp_server._JOBS[result["job_id"]].task
    mcp_server._JOBS.clear()
    status = await mcp_server.glovesoff_review_status(result["job_id"])
    assert status["approval_required"] and status["expires_at"]
    assert status["approval_state"] == "pending"
    permissions.reset()
    assert (await mcp_server.glovesoff_review_status(result["job_id"]))[
        "approval_state"
    ] == "revoked"
    desktop.save(desktop.inspect(), None)
    assert "error" in await mcp_server.glovesoff_projects()
    assert "error" in await mcp_server.glovesoff_review_status(result["job_id"])


def test_json_refusal(local, command_on_path):
    args = ["review", "--host", "claude", "--json"]
    cli_runner = CliRunner()
    before = cli_runner.invoke(cli.app, [*args, "--preview"])
    assert "Terminal" in json.loads(before.stdout)["approval_guidance"]
    result = cli_runner.invoke(cli.app, args)
    assert result.exit_code == 2
    data = json.loads(result.stdout)
    assert data["reason"] == "approval_required" and data["expires_at"]
    assert data["action"] == "gloves-off approve " + data["approval_id"]
    assert data["resume"]["resume_id"] == data["approval_id"]
    assert data["dispatched"] is False


async def test_scope_revalidates_and_never_lists_another_project(local, monkeypatch):
    from glovesoff import gitsafe

    with pytest.raises(config.ConfigError):
        desktop.registration([])
    nested = local / "nested"
    nested.mkdir()
    (nested / "app.py").write_text("x = 1")
    gitsafe.init_fixture(nested)
    other = nested / local.name
    other.mkdir()
    (other / "app.py").write_text("x = 1")
    gitsafe.init_fixture(other)
    with pytest.raises(config.ConfigError):
        desktop.registration([local, other])
    entry = connect(local, monkeypatch)
    assert "error" in await mcp_server.glovesoff_lenses(str(nested))
    assert "error" in await mcp_server.glovesoff_lenses(str(local / ".." / local.name))
    assert "error" in await mcp_server.glovesoff_verify(str(local))
    assert "error" in await mcp_server.glovesoff_get_report("../../x")
    assert desktop.status(entry, "chat") == "untested"
    assert "projects" in await mcp_server.glovesoff_projects("chat")
    assert desktop.status(entry, "chat") != "untested"
    assert desktop.status(entry, "cowork") == "untested"
    monkeypatch.delenv(desktop.ROOTS)
    assert "error" in await mcp_server.glovesoff_projects()
    assert "error" in await mcp_server.glovesoff_lenses(local.name)


async def test_completed_status_survives_restart_for_this_registration_only(local, monkeypatch):
    from glovesoff import run

    connect(local, monkeypatch)
    folder = run.runs_root() / "20261216-133839-283355"
    folder.mkdir(parents=True)
    (folder / "report.json").write_text('{"findings":[]}')
    monkeypatch.setattr(run, "is_complete", lambda p: True)
    monkeypatch.setattr(mcp_server.provenance, "read_record", lambda p: {"repo": str(local)})
    job = mcp_server._Job("abcdef123456", local, state="complete", exit_code=0, run_dir=folder)
    mcp_server._persist(job)
    assert (await mcp_server.glovesoff_get_report(job.job_id))["report"] == {"findings": []}
    assert mcp_server._owns_run(folder)
    desktop.save(desktop.inspect(), None)
    connect(local, monkeypatch)
    assert not mcp_server._owns_run(folder)
    assert "error" in await mcp_server.glovesoff_get_report(job.job_id)


async def test_unknown_after_restart_and_expiry(local, monkeypatch):
    from dataclasses import replace

    connect(local, monkeypatch)
    job = mcp_server._Job("abcdef123456", local, state="running")
    mcp_server._persist(job)
    assert (await mcp_server.glovesoff_review_status(job.job_id))["state"] == "unknown"
    result = await mcp_server.glovesoff_start_review(local.name)
    await mcp_server._JOBS[result["job_id"]].task
    ticket = permissions.pending()[0]
    replace(ticket, created=ticket.created - 700).store()
    status = await mcp_server.glovesoff_review_status(result["job_id"])
    assert status["approval_state"] == "expired" and "resume" not in status
    assert not status["approval_required"] and "action" not in status


def test_desktop_cancel_and_skill_refresh(local, monkeypatch):
    from pathlib import Path

    from glovesoff import installer, preferences

    monkeypatch.setattr(preferences.sys, "platform", "darwin")
    choices = iter(["desktop", "connect", "done", ""])
    monkeypatch.setattr(preferences, "choose", lambda *a, **kw: next(choices))
    monkeypatch.setattr(preferences, "_project_folder", lambda: local)
    monkeypatch.setattr(preferences.menu, "message", lambda *a, **kw: False)
    preferences._integrations()
    assert not desktop.path().exists()
    home = Path.home()
    home.mkdir(exist_ok=True)
    executable = home / "claude"
    executable.write_text("exit 1")
    executable.chmod(0o700)
    monkeypatch.setenv("PATH", str(home))
    target = home / ".claude/skills/gloves-off"
    target.mkdir(parents=True)
    source = target / "SKILL.md"
    source.write_text("old")
    path = config.global_path(os.environ)
    installer._record(
        path.with_name("installed-skills.json"), {str(target): installer.tree_hash(target)}
    )
    assert installer.skill_status(target, path) == "Refresh available"
    plan = installer.skill_plan("claude")
    installer.apply(plan)
    assert installer.skill_status(target, path) == "Up to date"
    assert next((path.parent / "backups").glob("glovesoff-*/SKILL.md")).read_text() == "old"
    source.write_text("user")
    with pytest.raises(installer.SetupError):
        installer.skill_plan("claude")
    assert source.read_text() == "user"


def test_project_permission_for_exact_selection(local, monkeypatch):
    import subprocess

    from glovesoff import preferences

    subprocess.run(["git", "add", "app.py"], cwd=local, check=True)
    choices = iter(["claude", "codex_review"])
    monkeypatch.setattr(preferences, "choose", lambda *a, **kw: next(choices))
    monkeypatch.setattr(preferences, "_project_folder", lambda: local)
    monkeypatch.setattr(preferences.menu, "message", lambda *a, **kw: True)
    monkeypatch.setattr(access, "terminal", lambda: True)
    monkeypatch.setattr(access.typer, "confirm", lambda *a, **kw: True)
    preferences._project_permission()
    (grant,) = permissions.directory().glob("project-*")
    assert "codex_review" in permissions.project_label(grant)
    args = [
        "review",
        "--host",
        "claude",
        "--host-reviewer",
        "codex_review",
        "--automatic",
        "--preview",
        "--json",
    ]

    def preview(*extra):
        response = CliRunner().invoke(cli.app, [*args, *extra])
        return json.loads(response.stdout)["approval_guidance"]

    assert "Matching project" in preview("--tracked-only")
    assert "One-time only" in preview()
    permissions.revoke(grant, permissions.project_label(grant))
    assert "Matching project" not in preview("--tracked-only")


async def test_setup_decision_keeps_pending_until_explicit(local, monkeypatch):
    from glovesoff import menu, preferences

    connect(local, monkeypatch)
    result = await mcp_server.glovesoff_start_review(local.name)
    await mcp_server._JOBS[result["job_id"]].task
    (ticket,) = permissions.pending()
    monkeypatch.setattr(access, "terminal", lambda: True)
    pages = iter([ticket.id, "", ticket.id, ""])
    monkeypatch.setattr(preferences, "choose", lambda *a, **kw: next(pages))
    monkeypatch.setattr(menu, "message", lambda *a, **kw: True)
    choices = iter(["hold", "deny"])
    monkeypatch.setattr(menu, "choose", lambda *a, **kw: next(choices))
    preferences._approvals()
    assert permissions.read(ticket.id).state() == "pending"
    preferences._approvals()
    status = await mcp_server.glovesoff_review_status(result["job_id"])
    assert status["approval_state"] == "denied" and "resume" not in status
    assert not status["dispatched"]


def test_approval_commands_work_without_gloves_off_on_path(local, monkeypatch):
    """With only the plugin installed, `gloves-off` is not on PATH: show the uvx form."""
    import shutil
    from importlib import metadata

    real = shutil.which
    monkeypatch.setattr(shutil, "which", lambda name, *a, **k:
                        None if name == "gloves-off" else real(name, *a, **k))
    result = CliRunner().invoke(cli.app, ["review", "--host", "claude", "--json"])
    data = json.loads(result.stdout)
    uvx = f"uvx --from 'gloves-off[mcp]=={metadata.version('gloves-off')}' gloves-off"
    assert data["action"] == f"{uvx} approve " + data["approval_id"]
    assert f"{uvx} setup" in data["guidance"]
