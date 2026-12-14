"""Offline selection, identity and exact one-time resumption across both transports."""

import asyncio
import json
import os
from pathlib import Path

import pytest
from _provider import provider
from mcp.client import Client
from typer.testing import CliRunner

from glovesoff import access, cli, config, mcp_server, panel, permissions, wiring


def invoke(*args):
    return CliRunner().invoke(cli.app, list(args))


@pytest.fixture
def example(git_repo, tmp_path, monkeypatch):
    monkeypatch.chdir(git_repo)
    for key in list(os.environ):
        if key.startswith("GLOVESOFF_"):
            monkeypatch.delenv(key)
    for key in ("HOME", "XDG_CONFIG_HOME", "XDG_STATE_HOME"):
        monkeypatch.setenv(key, str(tmp_path / key))
    monkeypatch.setenv("TOGETHER_API_KEY", "fixture-credential")
    monkeypatch.setattr(mcp_server, "_BOUND_HOST", "codex")
    monkeypatch.setattr(mcp_server, "_JOBS", {})
    monkeypatch.setattr(access, "terminal", lambda: False)
    calls = []
    for surface in cli, mcp_server:
        monkeypatch.setattr(surface, "_request", provider(calls))
    settings = {
        "runners": {
            "claude": {"adapter": "claude", "model": "claude-fable-5-2",
                       "executable": "/bin/sh"},
            "codex": {"adapter": "codex", "model": "gpt-test", "executable": "/bin/sh"},
            "offline": {"adapter": "claude", "model": "claude-test",
                        "executable": "/missing/claude"},
        },
        "lenses": {
            "claude_review": {"runner": "claude"},
            "codex_review": {"runner": "codex"},
            "offline": {"runner": "offline"},
            "one": {"model": "Qwen/Qwen-test"},
            "two": {"model": "moonshotai/Kimi-test"},
            "three": {"model": "deepseek-ai/DeepSeek-test"},
            "alias": {"route": "gateway"},
        },
        "models": {"gateway": {"model": "custom", "upstream_model": "Qwen-test"}},
        "reviewer_selection": {"one": "automatic", "two": "automatic",
                               "three": "automatic", "alias": "automatic"},
    }
    config.write_table(config.global_path(os.environ), settings)
    (git_repo / "app.py").write_text("def add(a, b):\n    return a - b\n")
    return git_repo, settings, calls


def decide(identifier, monkeypatch):
    # Only the fixture's private synthetic operator can confirm these requests.
    with monkeypatch.context() as local:
        local.setattr(access, "terminal", lambda: True)
        result = CliRunner().invoke(cli.app, ["approve", identifier], input="y\n")
        assert result.exit_code == 0, result.output


def menu(*args):
    result = invoke("lenses", "--host", "codex", "--choices", "--json", *args)
    assert result.exit_code == 0, result.output
    return json.loads(result.stdout)


async def job(repo, **options):
    result = await mcp_server.glovesoff_start_review(str(repo), **options)
    if "job_id" not in result:
        return result
    await mcp_server._JOBS[result["job_id"]].task
    return await mcp_server.glovesoff_review_status(result["job_id"])


async def test_registered_mcp_menu_and_exact_preview_match_cli(example, monkeypatch):
    repo, settings, calls = example
    settings["runners"]["muse"] = {
        "adapter": "muse", "model": "muse-wonder-1.0", "executable": "/bin/sh",
    }
    settings["lenses"]["extra"] = {"runner": "muse"}
    config.write_table(config.global_path(os.environ), settings)
    monkeypatch.setattr(config, "api_keys", lambda *a: pytest.fail("credentials read"))
    async with Client(mcp_server.server) as client:
        got = (await client.call_tool("glovesoff_lenses", {
            "repo": str(repo), "choices": True, "drop_families": ["grok"],
        })).structured_content
        assert got == menu("--drop-family", "grok")
        rows = {row["id"]: row for row in got["choices"]}
        assert set(rows) == {"claude_review", "one", "two", "three", "alias", "offline"}
        assert "extra" in {row["id"] for row in got["additions"]}
        assert got["council_available"] and got["excluded_families"] == ["xai"]
        assert rows["claude_review"]["preferred"] and "paid" in rows["claude_review"]["warning"]
        assert rows["one"]["duplicates"] == ["alias"]
        assert rows["offline"]["unavailable"] and not rows["offline"]["automatic"]
        assert "fixture-credential" not in str(got)
        preview = (await client.call_tool("glovesoff_start_review", {
            "repo": str(repo), "automatic": True, "host_reviewer": "claude_review",
            "also": ["two"], "council": True, "drop_families": ["grok"],
            "selection_reason": "Access and rollback", "preview": True,
        })).structured_content
        result = invoke("review", "--host", "codex", "--host-reviewer", "claude_review",
                        "--also", "two", "--automatic", "--council", "--drop-family", "grok",
                        "--selection-reason", "Access and rollback", "--preview", "--json")
        assert result.exit_code == 0, result.output
        assert preview == json.loads(result.stdout)
        assert preview["confirmation"] == "one-time"
        assert [row["id"] for row in preview["reviewers"]] == ["claude_review", "two"]
        assert [row["billing"] for row in preview["reviewers"]] == [
            "subscription", "metered or unknown",
        ]
    assert not calls and not permissions.pending()


@pytest.mark.parametrize("bad", ["off", "disabled", "rebound", "new", "excluded", "policy"])
async def test_repository_cannot_expand_eligibility(example, bad):
    repo, settings, calls = example
    project = {"host_reviewers": {"codex": "alias"}, "disabled_lenses": [], "drop_families": []}
    name = "one"
    if bad == "off":
        settings["reviewer_selection"][name] = "off"
    if bad == "disabled":
        settings["disabled_lenses"] = [name]
    if bad == "excluded":
        settings["drop_families"] = ["qwen"]
    if bad == "rebound":
        project["lenses"] = {name: {"runner": "claude"}}
    if bad == "new":
        name = "guest"
        project["lenses"] = {name: {"runner": "claude"}}
    if bad == "policy":
        settings["reviewer_selection"][name] = "ask"
        project["reviewer_selection"] = {name: "automatic"}
    config.write_table(config.global_path(os.environ), settings)
    config.write_table(repo / ".glovesoff.toml", project)
    choices = menu()
    assert all(row["id"] != name or not row["automatic"] for row in choices["additions"])
    assert choices["choices"][0]["id"] == "claude_review"
    for options in ({"reviewer": name}, {"also": [name]}, {"host_reviewer": name}):
        result = await job(repo, automatic=True, **options)
        assert "error" in result and "state" not in result
    refused = invoke("review", "--host", "codex", "--automatic", "--reviewer", name)
    assert refused.exit_code == 2 and not calls and not permissions.pending()


async def test_excluded_authors_and_sole_reviewer(example):
    repo, settings, calls = example
    settings["drop_families"] = ["kimi"]
    config.write_table(config.global_path(os.environ), settings)
    (repo / ".glovesoff.toml").write_text('drop_families=["deepseek"]\n')
    choices = menu("--drop-family", "qwen")
    assert choices["excluded_families"] == ["deepseek", "kimi", "qwen"]
    assert not choices["council_available"]
    assert [r["id"] for r in choices["choices"] if r["automatic"]] == ["claude_review"]
    for kwargs in ({}, {"automatic": True}, {"reviewer": "claude_review"}):
        preview = await job(repo, preview=True, drop_families=["qwen"], **kwargs)
        assert [r["id"] for r in preview["reviewers"]] == ["claude_review"]
    result = await job(repo, automatic=True, council=True, drop_families=["qwen"])
    assert "two distinct" in result["error"] and not calls


@pytest.mark.parametrize("extra", ["one", "alias", "offline", "glm", "codex_review"])
async def test_automatic_council_rejects_invalid_extras(example, extra):
    repo, _, calls = example
    result = await job(repo, automatic=True, council=True, host_reviewer="one", also=[extra])
    assert "error" in result and not permissions.pending() and not calls
    denied = invoke("review", "--host", "codex", "--automatic", "--council",
                    "--host-reviewer", "one", "--also", extra, "--preview")
    assert denied.exit_code == 2


async def test_caller_registration_and_legacy_requests(example, monkeypatch):
    repo, _, calls = example
    assert "conflicts" in (await job(repo, host="claude", automatic=True))["error"]
    monkeypatch.setattr(mcp_server, "_BOUND_HOST", None)
    assert "--host" in (await mcp_server.glovesoff_lenses(str(repo), choices=True))["error"]
    assert "--host" in (await job(repo, host="codex", automatic=True))["error"]
    assert "reviewers" in await job(repo, reviewer="one", preview=True)
    assert "reviewers" in await job(repo, host="codex", preview=True)
    assert not calls


def test_bound_stdio_and_unknown_caller(example, monkeypatch):
    started = []
    monkeypatch.setattr(mcp_server.server, "run",
                        lambda: started.append(mcp_server._BOUND_HOST))
    assert invoke("mcp", "--host", "unknown").exit_code == 2
    assert invoke("mcp", "--host", "claude").exit_code == 0
    assert started == ["claude"]


async def test_ask_first_is_a_trusted_confirmation_even_on_explicit_selection(example):
    repo, settings, calls = example
    settings["runners"]["claude"]["model"] = "claude-opus-5-5"
    settings["reviewer_selection"].update(claude_review="ask", one="ask")
    config.write_table(config.global_path(os.environ), settings)
    assert not any(row["automatic"] for row in menu()["choices"]
                   if row["id"] in ("one", "claude_review"))
    for options in ({"reviewer": "claude_review"}, {"host_reviewer": "one"}, {"also": ["one"]}):
        result = await job(repo, tracked_only=True, **options)
        assert result["approval_required"]
        assert "Ask first" in permissions.read(result["approval_id"]).summary
    result = invoke("review", "--host", "codex", "--tracked-only", "--allow-project")
    assert result.exit_code == 2 and "Ask first" in result.output and not calls


@pytest.mark.parametrize("surface", ["cli", "mcp"])
async def test_exact_resume_after_restart_is_one_use(example, monkeypatch, surface):
    repo, _, calls = example
    started = await job(
        repo, kind="code", target="app.py", automatic=True, host_reviewer="two",
        also=["three", "one"], drop_families=["claude"], council=True, engine="native",
        selection_reason="Integrity, isolation and rollback", focus="Check failure paths",
    )
    identifier = started["approval_id"]
    assert "Integrity, isolation and rollback" in permissions.read(identifier).summary
    assert "fixture-credential" not in permissions.read(identifier).path.read_text()
    assert "pending" in (await job(repo, resume_id=identifier))["error"]
    assert not calls
    decide(identifier, monkeypatch)
    mcp_server._JOBS.clear()
    assert "error" in await job(repo, resume_id=identifier, also=["one", "three"])
    assert invoke("review", "--resume", identifier, "--host", "codex").exit_code == 2
    assert not calls
    if surface == "cli":
        reply = await asyncio.to_thread(invoke, "review", "--resume", identifier, "--json")
        assert reply.exit_code == 0, reply.output
        report = json.loads(reply.stdout)
    else:
        result = await job(**started["resume"])
        assert result["state"] == "complete", result
        report = json.loads((Path(result["run_dir"]) / "report.json").read_bytes())
    assert [r["lens"] for r in report["panel"]] == ["two", "three", "one"]
    assert "already used" in (await job(repo, resume_id=identifier))["error"]
    assert len(calls) == 3


@pytest.mark.parametrize("change", ["model", "source", "policy", "endpoint", "expiry", "reset"])
async def test_resume_rechecks_before_credentials(example, monkeypatch, change):
    repo, settings, calls = example
    args = ["review", "--host", "codex", "--automatic", "--host-reviewer", "one",
            "--also", "two", "--council"]
    assert (await asyncio.to_thread(invoke, *args)).exit_code == 2
    ticket, = permissions.pending()
    decide(ticket.id, monkeypatch)
    monkeypatch.setattr(config, "api_keys", lambda *a: pytest.fail("credentials read"))
    if change == "model":
        settings["lenses"]["one"]["model"] = "Qwen-other"
    if change == "source":
        (repo / "app.py").write_text("changed")
    if change == "policy":
        settings["reviewer_selection"]["one"] = "ask"
    if change == "endpoint":
        settings.update(endpoint="https://other.invalid/v1", api_key_ref="none")
    if change == "expiry":
        path = permissions.directory() / ticket.binding
        os.utime(path, (0, 0))
    if change == "reset":
        permissions.reset()
    config.write_table(config.global_path(os.environ), settings)
    result = await job(repo, resume_id=ticket.id)
    assert result.get("error") and not result.get("approval_required")
    assert not calls and not permissions.pending()


def test_project_changes_after_composition(example):
    repo, _, calls = example
    composed = wiring.compose(
        repo, environ=os.environ, request=provider(calls), flags={}, host="codex",
        endpoint_settings=config.user_settings(environ=os.environ, flags={}),
        automatic=True, require_selection=True, resolve_keys=False,
    )
    (repo / ".glovesoff.toml").write_text('disabled_lenses = ["claude_review"]\n')
    with pytest.raises(config.ConfigError, match="settings changed"):
        composed.unlock()
    assert not calls


def test_same_runner_alias_never_counts_as_a_second_reviewer(example):
    _, settings, _ = example
    settings["lenses"]["second"] = {"runner": "claude"}
    with pytest.raises(panel.PanelError, match="duplicate reviewers"):
        panel.select(settings, settings, "codex", ["second"], None, None, ())


async def test_permission_revoked_during_preflight_stops_every_seat(example, monkeypatch):
    repo, _, calls = example
    pending = await job(repo, host_reviewer="one", also=["two"], automatic=True, council=True)
    identifier = pending["approval_id"]
    decide(identifier, monkeypatch)

    async def revoked(self, task):
        permissions.reset()

    monkeypatch.setattr(wiring.run.ApiRunner, "preflight", revoked)
    result = await job(repo, resume_id=identifier)
    assert result["exit_code"] == 2 and "settings changed" in result["error"]
    assert not calls


async def test_consumed_ticket_does_not_reactivate_on_identical_new_grant(example, monkeypatch):
    repo, _, calls = example
    original = await job(repo, reviewer="one", focus="Check fallback")
    previous = original["approval_id"]
    decide(previous, monkeypatch)
    assert (await job(repo, resume_id=previous))["state"] == "complete"
    assert permissions.read(previous).review is None
    second = await job(repo, reviewer="one", focus="Check fallback")
    current = second["approval_id"]
    assert current != previous
    decide(current, monkeypatch)
    assert "already used" in (await job(repo, resume_id=previous))["error"]
    assert len(calls) == 1
    assert (await job(repo, resume_id=current))["state"] == "complete"
    assert len(calls) == 2
