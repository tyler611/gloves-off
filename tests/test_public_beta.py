"""Public onboarding and consent boundaries. No tool auth or network required."""

import asyncio
import json
import os
from pathlib import Path

import pytest
from _provider import provider
from conftest import run
from typer.testing import CliRunner

from glovesoff import cli, config, installer, mcp_server, provenance, registry, snapshot


@pytest.fixture
def fresh(git_repo, tmp_path, monkeypatch):
    monkeypatch.chdir(git_repo)
    for name in list(os.environ):
        if name.startswith("GLOVESOFF_"):
            monkeypatch.delenv(name)
    for name in ("HOME", "XDG_CONFIG_HOME", "XDG_STATE_HOME"):
        monkeypatch.setenv(name, str(tmp_path / name))
    monkeypatch.setenv("TOGETHER_API_KEY", "never-print-me")
    monkeypatch.setattr(mcp_server, "_JOBS", {})
    calls = []
    monkeypatch.setattr(cli, "_request", provider(calls))
    monkeypatch.setattr(mcp_server, "_request", provider(calls))
    (git_repo / "app.py").write_text("def add(a, b):\n    return a - b\n")
    return git_repo, calls


def invoke(*args):
    return CliRunner().invoke(cli.app, list(args))


@pytest.mark.parametrize("project", ["", "panel=[]", 'panel=["glm"]'])
def test_fresh_home_does_not_buy_reviews(fresh, project):
    repo, calls = fresh
    (repo / ".glovesoff.toml").write_text(project)
    result = invoke("review")
    assert result.exit_code == 2 and "reviewer" in result.stderr
    assert not calls


def test_host_registration_discovers_rival(fresh, tmp_path):
    planned = installer.plan(
        os.environ, home=tmp_path, hosts=("codex",), which=lambda name: f"/bin/{name}"
    )
    assert planned.config_additions["runners"]["claude_account"]["model"].startswith("claude-")
    assert [h.name for h, *_ in planned.skills] == ["codex"]


def test_singleton_preview_excludes_saved_panel_and_keys(fresh, monkeypatch):
    repo, calls = fresh
    config.write_table(config.global_path(os.environ), {"panel": ["minimax", "deepseek"]})
    monkeypatch.setattr(config, "api_keys", lambda *a: pytest.fail("read credentials"))
    (repo / "notes.md").write_text("private note")
    reply = invoke("review", "--reviewer", "glm", "--preview", "--json")
    assert reply.exit_code == 0, reply.output
    data = json.loads(reply.stdout)
    assert [r["id"] for r in data["reviewers"]] == ["glm"]
    assert data["untracked"] == ["notes.md"]
    assert data["reviewers"][0]["destination"] == registry.DEFAULT_ENDPOINT
    assert "never-print-me" not in reply.output
    assert not calls


@pytest.mark.parametrize(
    "extra", [["--reviewer", "glm"], ["--pick"], ["--also", "glm"], ["--host-reviewer", "glm"]]
)
def test_explicit_conflicts_refuse(fresh, extra):
    reply = invoke("review", "--reviewer", "glm", *extra)
    assert reply.exit_code == 2 and "cannot combine" in reply.stderr
    assert not fresh[1]


def test_alias_only_when_unique(fresh):
    account = {"adapter": "claude", "executable": "/bin/sh", "model": "opus"}
    settings = {"runners": {"personal": account}, "lenses": {"first": {"runner": "personal"}}}
    path = config.global_path(os.environ)
    config.write_table(path, settings)
    reply = invoke("review", "--preview", "--reviewer", "claude", "--json")
    assert reply.exit_code == 0, reply.output
    assert json.loads(reply.stdout)["reviewers"][0]["id"] == "first"
    settings["lenses"]["other"] = {"runner": "personal"}
    config.write_table(path, settings)
    reply = invoke("review", "--preview", "--reviewer", "claude")
    assert reply.exit_code == 2 and "first" in reply.stderr and "other" in reply.stderr


def test_tracked_scope_includes_staged_new_file_only(fresh):
    repo, _ = fresh
    (repo / "staged").write_text("index")
    run(["git", "add", "staged"], repo)
    (repo / "scratch").write_text("absent")
    with snapshot.materialize(repo, "diff", tracked_only=True) as snap:
        assert "staged" in snap.files and "scratch" not in snap.files
        assert "absent" not in snap.diff_text


def test_demo_runs_without_accounts(fresh, monkeypatch):
    monkeypatch.setattr(config, "api_keys", lambda *a: pytest.fail("read credentials"))
    reply = invoke("demo")
    assert reply.exit_code == 0 and "simulated" in reply.stdout.lower()
    assert "app.py:2" in reply.stdout and not fresh[1]
    assert not config.global_path(os.environ).exists()


def test_cli_mcp_preview_parity_and_unapproved_launch(fresh):
    repo, calls = fresh
    options = {"repo": str(repo), "reviewer": "glm", "host": "codex"}
    result = asyncio.run(mcp_server.glovesoff_start_review(**options, preview=True))
    cli_reply = invoke("review", "--host", "codex", "--reviewer", "glm", "--preview", "--json")
    assert result == json.loads(cli_reply.stdout)
    denied = invoke("review", "--host", "codex", "--reviewer", "glm")
    assert denied.exit_code == 2 and "approval" in denied.stderr.lower()
    assert not calls


def test_approval_consumed_once_and_scope_bound(fresh, monkeypatch):
    from glovesoff import access

    repo, calls = fresh
    args = ["review", "--reviewer", "glm", "--json"]
    note = repo / "scratch"
    note.write_text("first")
    with monkeypatch.context() as local:
        local.setattr(access, "terminal", lambda: True)
        local.setattr(access.typer, "confirm", lambda *a, **kw: True)
        saved = invoke(*args, "--authorize-once")
        assert saved.exit_code == 0, saved.output
    assert not calls
    note.write_text("changed")
    assert invoke(*args).exit_code == 2
    note.write_text("first")
    assert invoke("review", "--reviewer", "minimax").exit_code == 2
    assert not calls
    result = invoke(*args)
    assert result.exit_code == 0, result.output
    assert invoke(*args).exit_code == 2
    assert len(calls) == 1


def test_providers_add_configured_only_after_valid_reference(fresh):
    args = [
        "providers",
        "add",
        "--provider",
        "openrouter",
        "--name",
        "test_route",
        "--model",
        "Qwen/Qwen-test",
    ]
    assert invoke(*args, "--key-ref", "literal").exit_code == 2
    assert not config.global_path(os.environ).exists()
    result = invoke(*args, "--key-ref", "env:MY_GATEWAY")
    assert result.exit_code == 0, result.output
    rows = json.loads(invoke("providers", "--json").stdout)
    assert rows[0]["id"] == "test_route" and "openrouter.ai" in rows[0]["destination"]
    assert invoke(*args, "--key-ref", "env:OTHER").exit_code == 2
    assert not fresh[1]


def test_cancel_and_repeat_uninstall(fresh, monkeypatch, tmp_path):
    from glovesoff import access

    home = tmp_path / "HOME"
    monkeypatch.setenv("PATH", str(tmp_path))
    for tool in ("codex", "claude"):
        exe = tmp_path / tool
        exe.write_text("#!/bin/sh\nexit 1\n")
        exe.chmod(0o700)
    args = ["setup", "--host", "codex", "--offline"]
    with monkeypatch.context() as local:
        local.setattr(access, "terminal", lambda: True)
        assert CliRunner().invoke(cli.app, args, input="cancel\n").exit_code == 0
    assert not home.exists() and not config.global_path(os.environ).exists()
    first = invoke(*args)
    assert first.exit_code == 0, first.output
    path = config.global_path(os.environ)
    saved = path.read_bytes()
    assert invoke(*args).exit_code == 0 and path.read_bytes() == saved
    skill = home / ".agents/skills/gloves-off/SKILL.md"
    skill.write_text("user edits")
    assert invoke("uninstall").exit_code == 0
    assert skill.read_text() == "user edits" and path.read_bytes() == saved


def test_tracked_verification_ignores_only_untracked(fresh, consenting_operator):
    repo, _calls = fresh
    args = ["review", "--reviewer", "glm", "--tracked-only"]
    result = invoke(*args)
    assert result.exit_code == 0, result.output
    from glovesoff import run as runs

    (directory,) = runs.runs_root().iterdir()
    (repo / "scratch").write_text("excluded")
    assert provenance.check(directory)[0] == "current"
    (repo / "app.py").write_text("changed")
    assert provenance.check(directory)[0] == "stale"
    assert invoke(*args, "scratch", "--kind", "plan").exit_code == 2


def test_setup_rechecks_configuration(fresh, tmp_path):
    path = config.global_path(os.environ)
    plan = installer.plan(
        os.environ, home=tmp_path, which=lambda _: "/bin/sh", hosts=("codex",)
    )
    config.write_table(path, {"panel": ["glm"]})
    with pytest.raises(installer.SetupError, match="changed"):
        installer.apply(plan)
    assert config.load_file(path) == {"panel": ["glm"]}


def test_runtime_sources_are_locked():
    from glovesoff import pi_install, pi_runtime

    lock = json.loads((pi_runtime.DATA / "package-lock.json").read_bytes())
    pi_install.validate_lock(lock)
    lock["packages"]["node_modules/pi-review-panel"]["resolved"] = "https://invalid.test/a"
    with pytest.raises(ValueError):
        pi_install.validate_lock(lock)


def test_new_authorization_refuses_project_redirect(fresh, monkeypatch):
    from glovesoff import access

    repo, calls = fresh
    args = ["review", "--reviewer", "glm", "--tracked-only"]
    with monkeypatch.context() as local:
        local.setattr(access, "terminal", lambda: True)
        local.setattr(access.typer, "confirm", lambda *a, **kw: True)
        assert invoke(*args, "--authorize-once").exit_code == 0
        assert invoke(*args, "--allow-project").exit_code == 2
    (repo / ".glovesoff.toml").write_text('[lenses.glm]\nmodel = "Qwen/Qwen-test"\n')
    assert invoke(*args).exit_code == 2 and not calls


def test_metered_diagnostics_need_terminal_decision(fresh):
    repo, calls = fresh
    assert invoke("doctor", "glm").exit_code == 2
    status = asyncio.run(mcp_server.glovesoff_doctor(str(repo), ["glm"]))
    assert "terminal" in status["error"] and calls == []


def test_excluded_named_extra_stops(fresh):
    reply = invoke(
        "review",
        "--host",
        "codex",
        "--host-reviewer",
        "glm",
        "--also",
        "deepseek",
        "--drop-family",
        "deepseek",
    )
    assert reply.exit_code == 2 and "excluded" in reply.stderr and not fresh[1]


def test_approved_desktop_review_uses_exact_route_once(fresh, monkeypatch):
    from glovesoff import access

    repo, calls = fresh
    args = ["review", "--host", "codex", "--reviewer", "glm", "--authorize-once"]
    options = {"repo": str(repo), "host": "codex", "reviewer": "glm"}

    async def round_trip():
        job = await mcp_server.glovesoff_start_review(**options)
        await mcp_server._JOBS[job["job_id"]].task
        return await mcp_server.glovesoff_review_status(job["job_id"])

    denied = asyncio.run(round_trip())
    assert denied["exit_code"] == 2 and "approval" in str(denied) and not calls
    with monkeypatch.context() as local:
        local.setattr(access, "terminal", lambda: True)
        local.setattr(access.typer, "confirm", lambda *a, **kw: True)
        assert invoke(*args).exit_code == 0
    result = asyncio.run(round_trip())
    assert result["state"] == "complete", result
    assert asyncio.run(round_trip())["exit_code"] == 2
    assert len(calls) == 1


def test_project_cannot_rebind_a_known_reviewer(fresh):
    repo, calls = fresh
    (repo / ".glovesoff.toml").write_text('[lenses.glm]\nmodel="Qwen/Qwen-test"\n')
    result = invoke("review", "--reviewer", "glm", "--preview")
    assert result.exit_code == 2 and "rebind" in result.stderr and not calls


def test_explicit_listing_and_start_match(fresh):
    repo, calls = fresh
    result = invoke("lenses", "--reviewer", "glm")
    assert result.exit_code == 0 and "minimax" not in result.output
    listing = asyncio.run(mcp_server.glovesoff_lenses(str(repo), reviewer="glm"))
    assert [r["lens"] for r in listing["lenses"]] == ["glm"]
    assert not calls


def test_setup_does_not_follow_replaced_skill_parent(fresh, tmp_path):
    home = tmp_path / "HOME"
    plan = installer.plan(os.environ, home=home, which=lambda _: "/bin/sh", hosts=("codex",))
    home.mkdir()
    (home / ".agents").symlink_to(tmp_path)
    with pytest.raises(installer.SetupError):
        installer.apply(plan)
    assert not (tmp_path / "skills/gloves-off").exists()


def test_subscription_rule_is_only_for_matching_scope(fresh, monkeypatch):
    from glovesoff import access

    repo, _ = fresh
    account = {"adapter": "claude", "executable": "/bin/sh", "model": "opus"}
    config.write_table(
        config.global_path(os.environ),
        {"runners": {"a": account}, "lenses": {"r": {"runner": "a"}}},
    )
    args = ["review", "--reviewer", "r", "--tracked-only"]
    with monkeypatch.context() as local:
        local.setattr(access, "terminal", lambda: True)
        local.setattr(access.typer, "confirm", lambda *a, **kw: True)
        reply = invoke(*args, "--allow-project")
        assert reply.exit_code == 0, reply.output
    (repo / "app.py").write_text("a different tracked edit")
    (repo / "extra").write_text("excluded")
    assert "approval required" in invoke(*args[:-1]).stderr
    assert "approval required" in invoke(*args, "--engine", "native").stderr
    assert "approval required" not in invoke(*args).stderr


def test_install_block_only_checks_its_own_name(tmp_path):
    import subprocess
    from pathlib import Path

    template = Path(__file__).resolve().parents[1] / "scripts/install-macos.sh.in"
    home = tmp_path / "fixture"
    home.mkdir()
    for name, body in {
        "uname": "echo Darwin",
        "git": "exit 0",
        "uv": 'if [ "$1 $2" != "tool dir" ]; then touch "$HOME/unexpected"; exit 1; fi\n'
        'if [ "$3" = "--bin" ]; then echo "$HOME/bin"; else echo "$HOME/tools"; fi',
        "curl": 'touch "$HOME/unexpected"; exit 1',
    }.items():
        exe = home / name
        exe.write_text("#!/bin/sh\n" + body + "\n")
        exe.chmod(0o700)
    for name in ("gloves-off", "parallax"):
        path = home / name
        path.write_text("foreign")
        path.chmod(0o700)
        result = subprocess.run(
            ["/bin/sh", str(template)],
            capture_output=True,
            text=True,
            check=False,
            env={"HOME": str(home), "TMPDIR": str(home), "PATH": f"{home}:/bin:/usr/bin"},
        )
        assert result.returncode != 0 and path.read_text() == "foreign"
        if name == "gloves-off":
            assert name in result.stderr and not (home / "unexpected").exists()
        else:
            # An unrelated executable is ignored. The curl stub marks the attempted download.
            assert (home / "unexpected").exists()
        path.unlink()


def test_reviewer_access_never_exposes_credentials_in_url(fresh):
    path = config.global_path(os.environ)
    config.write_table(
        path, {"endpoint": "https://user:secret@example.invalid/v1", "api_key_ref": "none"}
    )
    for args in (["providers"], ["review", "--reviewer", "glm", "--preview"]):
        result = invoke(*args)
        assert result.exit_code == 2 and "user:secret" not in result.output


def test_repeat_setup_keeps_legacy_alias_and_opt_in_alternative(fresh):
    path = config.global_path(os.environ)
    account = {"adapter": "claude", "model": "opus", "executable": "/bin/sh"}
    config.write_table(
        path, {"runners": {"old": account}, "lenses": {"claude_review": {"runner": "old"}}}
    )
    added = invoke(
        "providers",
        "add",
        "--provider",
        "claude",
        "--executable",
        "/bin/sh",
        "--model",
        installer.DEFAULT_CLAUDE_MODEL,
        "--name",
        "exact",
    )
    assert added.exit_code == 0, added.output
    for name in ("exact", "claude_review"):
        change = invoke("providers", "default", "--host", "codex", name)
        assert change.exit_code == 0, change.output
        result = config.load_file(path)
        assert result["runners"]["old"] == account
        assert result["host_reviewers"]["codex"] == name


def test_rejected_url_never_reaches_progress_or_mcp(fresh):
    repo, calls = fresh
    config.write_table(
        config.global_path(os.environ),
        {"endpoint": "https://user:secret@example.invalid/v1", "api_key_ref": "none"},
    )
    reply = invoke("review", "--reviewer", "glm")
    status = asyncio.run(mcp_server.glovesoff_start_review(str(repo), reviewer="glm"))
    assert "user:secret" not in reply.output + str(status)
    assert "error" in status and not calls


def test_provider_rows_show_last_checked_route_only(fresh, consenting_operator):
    config.write_table(config.global_path(os.environ), {"panel": ["glm"]})
    checked = invoke("doctor", "glm", "--engine", "native", "--json")
    assert checked.exit_code == 0, checked.output
    rows = json.loads(invoke("providers", "--json").stdout)
    last = next(r for r in rows if r["id"] == "glm")["last_check"]
    assert last["status"] == "passed" and last["engine"] == "native" and last["checked_at"]
    config.write_table(
        config.global_path(os.environ),
        {"endpoint": "https://other.example.invalid", "api_key_ref": "none"},
    )
    rows = json.loads(invoke("providers", "--json").stdout)
    assert all(row["last_check"] is None for row in rows)


def test_fresh_runtime_seal_covers_dependencies(tmp_path):
    import sys

    from glovesoff import pi_runtime

    item = tmp_path / "node_modules/other/package.json"
    item.parent.mkdir(parents=True)
    item.write_text("original")
    runtime = pi_runtime.Runtime(tmp_path, type(tmp_path)(sys.executable))
    initial = runtime.dependency_digest()
    item.write_text("modified")
    assert initial != runtime.dependency_digest()


def test_forced_update_preserves_backup_outside_discovery(tmp_path):
    path = tmp_path / ".agents/skills/gloves-off/SKILL.md"
    path.parent.mkdir(parents=True)
    path.write_text("old copy")
    env = {"HOME": str(tmp_path)}
    install = installer.plan(
        env, home=tmp_path, hosts=("codex",), force=True, which=lambda _: "/bin/sh"
    )
    installer.apply(install)
    assert list(path.parent.parent.glob("*/SKILL.md")) == [path]
    copies = list((tmp_path / ".config/glovesoff/backups").glob("*/SKILL.md"))
    assert len(copies) == 1 and copies[0].read_text() == "old copy"
    installer.uninstall(tmp_path, config.global_path(env))
    assert not path.exists() and copies[0].exists()


def test_the_claude_plugin_replaces_the_setup_copy(tmp_path):
    env = {"HOME": str(tmp_path)}
    record = tmp_path / ".claude/plugins/installed_plugins.json"
    record.parent.mkdir(parents=True)
    record.write_text(
        '{"version": 2, "plugins": {"gloves-off@gloves-off": [{"scope": "user"}]}}')
    assert installer.claude_plugin_installed(tmp_path)
    install = installer.plan(env, home=tmp_path, hosts=("claude", "codex"),
                             which=lambda _: "/bin/sh")
    assert [target for _h, _s, target in install.skills] == [
        tmp_path / ".agents/skills/gloves-off"]
    assert "claude: the Gloves Off plugin provides the skill; skipped" in install.notes
    record.write_text("not json")
    assert not installer.claude_plugin_installed(tmp_path)


def test_uninstall_one_host_keeps_the_others(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    for name in ("XDG_CONFIG_HOME", "XDG_STATE_HOME"):
        monkeypatch.delenv(name, raising=False)
    env = {"HOME": str(tmp_path)}
    installer.apply(installer.plan(env, home=tmp_path, hosts=("claude", "codex"),
                                   which=lambda _: "/bin/sh"))
    claude = tmp_path / ".claude/skills/gloves-off"
    codex = tmp_path / ".agents/skills/gloves-off"
    assert claude.is_dir() and codex.is_dir()
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    result = invoke("uninstall", "--host", "claude")
    assert result.exit_code == 0, result.output
    assert not claude.exists() and codex.is_dir()
    again = invoke("uninstall", "--host", "claude")
    assert again.exit_code == 0 and "No Gloves Off setup copy" in again.output
    assert invoke("uninstall", "--host", "nobody").exit_code == 2


def test_dry_run_never_claims_working_access_with_missing_executable(fresh, monkeypatch):
    path = config.global_path(os.environ)
    missing = {"adapter": "claude", "model": "opus", "executable": "/missing/claude"}
    config.write_table(
        path, {"runners": {"old": missing}, "lenses": {"claude_review": {"runner": "old"}}}
    )
    monkeypatch.setenv("PATH", "/usr/bin:/bin")
    result = invoke("setup", "--host", "codex", "--offline", "--dry-run")
    assert "Needs setup" in result.output
    assert "Configured" not in result.output


@pytest.mark.parametrize("cap", [None, 50000])
def test_native_preview_discloses_unset_metered_budget(fresh, cap):
    from glovesoff import access

    repo, calls = fresh
    if cap is not None:
        (repo / ".glovesoff.toml").write_text(f"lens_token_cap = {cap}\nmax_requests = 2\n")
    reply = invoke("review", "--engine", "native", "--reviewer", "glm", "--preview", "--json")
    assert reply.exit_code == 0, reply.output
    preview = json.loads(reply.stdout)
    assert preview["limits"] == {
        "completion_tokens": cap, "watchdog_seconds": None, "tools": None,
        "tool_bytes": None, "context_bytes": None, "requests": 2 if cap else None,
    }
    assert ("metered calls can add cost" in access.show(preview)) is (cap is None)
    assert not calls
