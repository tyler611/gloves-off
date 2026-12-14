"""Scoped operator delegation. All reviewers and account paths are synthetic."""

import asyncio
import json
import os
from dataclasses import replace
from pathlib import Path

import pytest
from test_automatic_reviewers import example as example
from test_automatic_reviewers import invoke, job
from typer.testing import CliRunner

from glovesoff import (
    chat_review,
    cli,
    config,
    mcp_server,
    menu,
    permissions,
    pi_engine,
    plugins,
    preferences,
    provenance,
    recruitment,
    snapshot,
    wiring,
)
from glovesoff import target as target_mod

CLI = ["review", "--host", "codex", "--automatic", "--json"]
MCP = {"automatic": True}


@pytest.fixture
def repo(example, monkeypatch):
    repo, _, calls = example
    (repo / "plan.md").write_text("Check both paths")
    (repo / "other.md").write_text("Do not disclose this file for a plan-only review.")

    async def ready(self, task):
        pass

    async def fake(self, task):
        if task.source.from_chat:
            assert task.context_text.endswith(EXCERPT)
            assert BRIEF in task.context_text and "Private diagnosis" not in task.context_text
            assert task.source.files[snapshot.CHAT_FILE].text == EXCERPT
            if task.source.plan_only:
                assert set(task.source.files) == {snapshot.CHAT_FILE}
                assert not task.source.base_files
            else:
                assert "app.py" in task.source.files
        elif task.source.plan_only:
            assert set(task.source.files) == {"plan.md"}
        calls.append(task.lens.name)
        return replace(pi_engine._initial(task), metadata={}, status="completed", usable=True)

    monkeypatch.setattr(pi_engine.Runner, "preflight", ready)
    monkeypatch.setattr(pi_engine.Runner, "investigate", fake)
    return repo.resolve()


def enable(repo, scope="code"):
    chat_review.save(chat_review.proposal(repo, scope))


def preview(*extra):
    result = invoke(*CLI, "--preview", *extra)
    assert result.exit_code == 0, result.output
    return json.loads(result.stdout)


async def test_trust_off_default_and_no_inference(repo, example):
    assert "chat_request" not in preview("--selection-reason", "The user asked")
    enable(repo)
    assert "chat_request" in preview()
    result = await job(repo, **MCP, selection_reason="The user asked")
    assert result["approval_required"] and not example[2]
    assert "chat_request" not in preview("--also", "one")
    assert "chat_request" not in preview("--engine", "native")
    assert not example[2]


@pytest.mark.parametrize("plan", [False, True])
@pytest.mark.parametrize("client", ["cli", "mcp"])
async def test_normal_and_duplicate_dispatch(repo, example, client, plan):
    enable(repo, "plans" if plan else "code")
    args = ["plan.md", "--plan-only"] if plan else []
    options = dict(MCP, target="plan.md", plan_only=True) if plan else MCP
    data = await mcp_server.glovesoff_start_review(str(repo), preview=True, **options)
    assert data["matched_permission"] == "trusted-chat"
    assert not example[2] and not permissions.pending()
    token = data["chat_request"]
    if client == "cli":
        result = await asyncio.to_thread(invoke, *CLI, *args, "--chat-request", token)
        assert result.exit_code == 0, result.output
        assert json.loads(result.stdout)["approval_basis"] == chat_review.BASIS
    else:
        result = await job(repo, chat_request=token, **options)
        assert result["state"] == "complete", result
    replay = await job(repo, **options, chat_request=token)
    assert replay["exit_code"] == 2 and not permissions.pending()
    assert example[2] == ["claude_review"]


@pytest.mark.parametrize("change", ["capture", "focus", "route", "mix", "reset", "scope",
                                     "expiry", "host", "off", "replace", "preflight"])
async def test_changes_fail_closed(repo, example, monkeypatch, change):
    enable(repo)
    token = preview()["chat_request"]
    args = {}
    if change == "capture":
        (repo / "app.py").write_text("a new edit")
    elif change == "focus":
        args["focus"] = "Different focus"
    elif change == "route":
        example[1]["runners"]["claude"]["model"] = "claude-new"
        config.write_table(config.global_path(os.environ), example[1])
        assert "chat_request" not in preview()
    elif change == "mix":
        args["also"] = ["one"]
    elif change == "reset":
        permissions.reset()
        assert chat_review.current() is None
    elif change == "scope":
        args.update(target="plan.md", plan_only=True)
    elif change == "expiry":
        monkeypatch.setattr(chat_review.time, "time", lambda: int(token[:10]) + 601)
    elif change == "host":
        monkeypatch.setattr(mcp_server, "_BOUND_HOST", "claude")
    elif change == "off":
        chat_review.disable()
    elif change == "replace":
        enable(repo)
    elif change == "preflight":
        async def revoke(self, task):
            chat_review.disable()
        monkeypatch.setattr(pi_engine.Runner, "preflight", revoke)
    result = await job(repo, **MCP, **args, chat_request=token)
    assert result.get("exit_code") == 2 or "error" in result, result
    assert not example[2] and not permissions.pending()


def restart(monkeypatch):
    """macOS can give the same disk another number at startup."""
    real = os.stat_result

    def stat(self, *, follow_symlinks=True):
        info = os.stat(self, follow_symlinks=follow_symlinks)
        fields = list(info)
        fields[2] += 2
        return real(fields, {name: getattr(info, name) for name in dir(info)
                             if name.startswith("st_") and name not in real.__match_args__})

    monkeypatch.setattr(Path, "stat", stat)


def test_a_restart_keeps_the_saved_delegation(repo, example, monkeypatch):
    enable(repo)
    before = repo.stat().st_dev
    restart(monkeypatch)
    assert repo.stat().st_dev != before
    data = preview()
    assert "chat_request" in data and "saved_permission" not in data


@pytest.mark.parametrize("change", ["replaced", "older", "reset", "damaged"])
def test_a_lapsed_delegation_says_why(repo, example, change):
    enable(repo)
    file = chat_review.path()
    saved = json.loads(file.read_text())
    if change == "replaced":
        file.write_text(json.dumps({**saved, "location": [1, 2]}))
    elif change == "older":
        info = repo.stat()
        file.write_text(json.dumps({**saved, "location": [info.st_dev, info.st_ino]}))
    elif change == "reset":
        permissions.reset()
    else:
        file.write_text("{")
    data = preview()
    expected = {"replaced": "moved or replaced", "older": "older Gloves Off",
                "reset": "permissions were reset", "damaged": "damaged"}[change]
    assert "chat_request" not in data and expected in data["saved_permission"]
    assert expected in data["approval_guidance"] and expected in chat_review.lapsed()


def test_a_lapse_is_reported_only_where_it_applied(repo, example, tmp_path):
    assert chat_review.lapsed() == "" and "saved_permission" not in preview()
    other = tmp_path.resolve() / "elsewhere"
    other.mkdir()
    enable(other)
    permissions.reset()
    assert chat_review.lapsed() and "saved_permission" not in preview()


def test_project_and_file_limits(repo, example, tmp_path):
    enable(repo, "plans")
    assert "chat_request" not in preview()
    assert "chat_request" not in preview("plan.md", "--kind", "plan")
    assert "chat_request" in preview("plan.md", "--plan-only")
    other = tmp_path.resolve() / "elsewhere"
    other.mkdir()
    enable(other)
    assert "chat_request" not in preview("plan.md", "--plan-only")
    enable(repo)
    alternates = repo / ".git/objects/info/alternates"
    alternates.parent.mkdir(exist_ok=True)
    (other / "objects").mkdir()
    alternates.write_text(f"{other}/objects\n")
    assert "chat_request" not in preview()


def test_setup_cancel_enable_and_revoke(repo, example, monkeypatch):
    monkeypatch.setattr(preferences.typer, "prompt", lambda *a, **k: str(repo))
    monkeypatch.setattr(preferences, "choose", lambda *a, **k: "plans")
    monkeypatch.setattr(menu, "message", lambda *a, **k: False)
    preferences._chat_reviews()
    assert not chat_review.current()
    monkeypatch.setattr(menu, "message", lambda *a, **k: True)
    preferences._chat_reviews()
    assert chat_review.current()["scope"] == "plans"
    monkeypatch.setattr(preferences, "choose", lambda *a, **k: "off")
    preferences._chat_reviews()
    assert not chat_review.current() and not example[2]


async def test_council_requires_each_route_and_warning(repo, example, monkeypatch):
    enable(repo)
    _, settings, calls = example
    settings["runners"]["agy"] = {
        "adapter": "agy", "model": "gemini-4-neon-high", "executable": "/bin/sh",
    }
    settings["lenses"]["agy_review"] = {"runner": "agy"}
    settings["reviewer_selection"]["agy_review"] = "automatic"
    config.write_table(config.global_path(os.environ), settings)
    options = dict(MCP, also=["agy_review"], council=True)
    args = ["--also", "agy_review", "--council"]
    assert "chat_request" not in preview(*args)
    assert (await job(repo, **options))["approval_required"] and not calls
    enable(repo)
    token = preview(*args)["chat_request"]
    assert (await job(repo, **options, chat_request=token))["state"] == "complete"
    assert sorted(calls) == ["agy_review", "claude_review"]
    monkeypatch.setattr("glovesoff.access.warning", lambda _: "changed warning")
    assert "chat_request" not in preview(*args)


async def test_claude_can_select_codex(repo, example, monkeypatch):
    enable(repo)
    monkeypatch.setattr(mcp_server, "_BOUND_HOST", "claude")
    data = await mcp_server.glovesoff_start_review(str(repo), preview=True, **MCP)
    result = await job(repo, **MCP, chat_request=data["chat_request"])
    assert result["state"] == "complete" and example[2] == ["codex_review"]


def test_bad_tokens_and_mixed_modes_never_send(repo, example):
    enable(repo)
    token = preview()["chat_request"]
    for extra in (["--chat-request", "not-a-preview"], ["--chat-request", token, "--preview"],
                  ["--chat-request", token, "--authorize-once"]):
        result = invoke(*CLI, *extra)
        assert result.exit_code == 2, result.output
    assert not example[2] and not permissions.pending()


EXCERPT = "Proposal — keep old URLs working.\n\nRedirect v1 requests to v2.\n"
BRIEF = "Clients require POST and GET. Observed GET /v1 returned 200. Check both."


def pipe(text, *args):
    return CliRunner().invoke(cli.app, [*CLI, *args], input=text)


@pytest.mark.parametrize("with_code", [True, False])
async def test_mcp_selected_excerpt(repo, example, with_code):
    enable(repo)
    kwargs = dict(MCP, focus=BRIEF, with_code=with_code, selection_reason="Private diagnosis")
    data = await job(repo, **kwargs, preview=True, chat_text=EXCERPT)
    assert data.get("from_chat") and EXCERPT not in json.dumps(data), data
    assert (data["eligible_current"] > 1) == with_code
    token = data["chat_request"]
    result = await job(repo, **kwargs, chat_request=token)
    assert result["state"] == "complete", result
    assert "error" in await job(repo, **kwargs, chat_request=token)
    assert example[2] == ["claude_review"] and not (repo / snapshot.CHAT_FILE).exists()
    folder = Path(result["run_dir"])
    assert provenance.check(folder)[0] == "current"
    parent = recruitment.parent(folder)
    with recruitment.capture_parent(parent) as snap:
        assert snap.from_chat and snap.plan_only != with_code
        recruitment._fresh(parent, snap)
    (repo / "app.py").write_text("new implementation")
    assert provenance.check(folder)[0] == ("stale" if with_code else "current")
    (folder / "context.md").write_text("incomplete")
    assert provenance.check(folder)[0] == "unknown"


@pytest.mark.parametrize("with_code", [True, False])
def test_cli_selected_excerpt(repo, example, with_code):
    enable(repo)
    args = ["--from-chat", "--focus", BRIEF] + (["--with-code"] if with_code else [])
    result = pipe(EXCERPT, *args, "--preview")
    assert result.exit_code == 0, result.output
    token = json.loads(result.stdout)["chat_request"]
    dispatch = [*args, "--chat-request", token]
    assert pipe(EXCERPT + "!", *dispatch).exit_code == 2
    assert invoke(*CLI, "--chat-request", token).exit_code == 2
    assert not example[2]
    result = pipe(EXCERPT, *dispatch)
    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout)["target"]["from_chat"]
    assert pipe(EXCERPT, *dispatch).exit_code == 2
    assert example[2] == ["claude_review"] and not (repo / snapshot.CHAT_FILE).exists()


async def test_excerpt_limits(repo, example):
    args = ["--from-chat", "--preview"]
    for scope in (None, "plans"):
        if scope:
            enable(repo, scope)
        result = pipe(EXCERPT, *args, "--with-code")
        assert result.exit_code == 0, result.output
        data = json.loads(result.stdout)
        assert "chat_request" not in data
        assert data["preview_id"].startswith("text-full-once-")
    enable(repo)
    for value in ("", "   ", "\x00", "sk-" + "a" * 36):
        assert pipe(value, *args).exit_code == 2
    for other in ("plan.md", "--plan-only", "--authorize-once", "--tracked-only"):
        assert pipe(EXCERPT, *args, other).exit_code == 2
    (repo / snapshot.CHAT_FILE).write_text("unrelated content")
    assert pipe(EXCERPT, *args, "--with-code").exit_code == 2
    assert pipe(EXCERPT, *args).exit_code == 0
    assert "error" in await job(repo, **MCP, chat_text=EXCERPT)
    data = await job(repo, **MCP, preview=True, chat_text=EXCERPT)
    token = data["chat_request"]
    assert "error" in await job(repo, **MCP, chat_request=token, with_code=True)
    await job(repo, **MCP, preview=True, chat_text="Second")
    assert "error" in await job(repo, **MCP, chat_request=token)
    assert not example[2] and not permissions.pending()


@pytest.mark.parametrize("with_code", [True, False])
async def test_an_undelegated_excerpt_asks_once(repo, example, monkeypatch, with_code):
    """No matching delegation: one local approval, never a refusal or a silent send."""
    from test_automatic_reviewers import decide

    kwargs = dict(MCP, focus=BRIEF, with_code=with_code)
    data = await job(repo, **kwargs, preview=True, chat_text=EXCERPT)
    assert "chat_request" not in data, data
    key = data["preview_id"]
    assert key.startswith("text-full-once-" if with_code else "text-once-")
    blocked = await job(repo, **kwargs, chat_request=key, chat_text=EXCERPT)
    assert blocked.get("repeat_exact_input"), json.dumps(blocked)[:1500]
    ticket, = permissions.pending()
    assert EXCERPT not in str(ticket)
    decide(ticket.id, monkeypatch)
    changed = await job(repo, **kwargs, chat_request=key, chat_text=EXCERPT + "!")
    assert changed["outcome"] == "blocked" and not example[2]
    result = await job(repo, **kwargs, chat_request=key, chat_text=EXCERPT)
    assert result["outcome"] == "complete", result
    replay = await job(repo, **kwargs, chat_request=key, chat_text=EXCERPT)
    assert replay["outcome"] == "blocked" and example[2] == ["claude_review"]


def test_brief_stdin_and_binding(repo, example):
    enable(repo)
    data = json.loads(pipe(BRIEF, "--focus", "-", "--preview").stdout)
    assert data["focus"] == BRIEF and "chat_request" in data
    token = data["chat_request"]
    assert pipe("Other goal", "--focus", "-", "--chat-request", token).exit_code == 2
    assert not example[2]


def test_trust_is_retired_and_changes_nothing(repo):
    result = CliRunner().invoke(cli.app, ["trust", str(repo)], input="y\n")
    assert result.exit_code == 0 and "no longer needed" in result.stderr
    assert chat_review.current() is None and not chat_review.path().exists()
    enable(repo)
    shown = CliRunner().invoke(cli.app, ["trust"])
    assert "gloves-off trust --off" in shown.stderr and str(repo) in shown.stderr
    assert CliRunner().invoke(cli.app, ["trust", "--off", str(repo)]).exit_code != 0
    assert chat_review.current() is not None
    assert CliRunner().invoke(cli.app, ["trust", "--off"]).exit_code == 0
    assert chat_review.current() is None


@pytest.fixture
def plugin_project(repo):
    """The plugin's server: the agent's permission prompt approved glovesoff_start_review.

    The fixture's Claude reviewer runs Fable, which carries a warning the prompt never
    showed; a measured model stands in so the derived delegation covers it."""
    measured(repo)
    chat_review.host_project(repo)
    yield repo
    chat_review.host_project(None)


def measured(repo, model="claude-opus-5-5"):
    path = config.global_path(os.environ)
    settings = config.load_file(path)
    settings["runners"]["claude"]["model"] = model
    config.write_table(path, settings)


async def test_the_agents_project_leaves_warned_reviewers_to_ask(plugin_project, example):
    measured(plugin_project, "claude-fable-5-2")
    data = await mcp_server.glovesoff_start_review(str(plugin_project), preview=True, **MCP)
    assert "chat_request" not in data and not example[2]


async def test_a_saved_signed_policy_outranks_the_agents_project(plugin_project, example):
    key = "ab" * 32
    chat_review.save(chat_review.proposal(plugin_project, "code", signers={"codex": key}))
    assert chat_review.current()["signers"] == {"codex": key}
    data = await mcp_server.glovesoff_start_review(str(plugin_project), preview=True, **MCP)
    assert "chat_request" not in data and not example[2]


async def test_a_stale_signed_policy_never_falls_back_to_unsigned(
        plugin_project, example, monkeypatch):
    chat_review.save(chat_review.proposal(plugin_project, "code", signers={"codex": "ab" * 32}))
    with permissions.locked() as root:  # what any provider sign-in does
        permissions.rotate(root)
    assert chat_review._saved() is None and chat_review.current() is None
    data = await mcp_server.glovesoff_start_review(str(plugin_project), preview=True, **MCP)
    assert "chat_request" not in data and not example[2]


async def test_an_older_plugin_ignores_a_saved_unsigned_delegation(repo, example):
    measured(repo)
    enable(repo)
    assert (await mcp_server.glovesoff_start_review(str(repo), preview=True, **MCP))[
        "chat_request"]
    chat_review.refuse_unsigned(True)
    try:
        data = await mcp_server.glovesoff_start_review(str(repo), preview=True, **MCP)
    finally:
        chat_review.refuse_unsigned(False)
    assert "chat_request" not in data and not example[2]


@pytest.mark.parametrize("plan", [False, True])
async def test_the_agents_project_needs_no_saved_delegation(plugin_project, example, plan):
    repo = plugin_project
    options = dict(MCP, target="plan.md", plan_only=True) if plan else MCP
    data = await mcp_server.glovesoff_start_review(str(repo), preview=True, **options)
    assert data["matched_permission"] == "trusted-chat", data
    assert not chat_review.path().exists() and not permissions.pending()
    result = await job(repo, chat_request=data["chat_request"], **options)
    assert result["state"] == "complete", result
    replay = await job(repo, chat_request=data["chat_request"], **options)
    assert replay["exit_code"] == 2
    assert example[2] == ["claude_review"]


async def test_the_agents_project_covers_only_automatic_subscriptions(
        plugin_project, example, tmp_path):
    repo = plugin_project
    path = config.global_path(os.environ)
    settings = config.load_file(path)
    settings["reviewer_selection"]["claude_review"] = "ask"
    config.write_table(path, settings)
    data = await mcp_server.glovesoff_start_review(str(repo), preview=True, **MCP)
    assert "chat_request" not in data
    assert not example[2]


async def test_a_repository_nested_in_the_agents_project_asks(plugin_project, example):
    """The prompt approved the agent's own project, not a separate repository inside it."""
    import subprocess

    nested = plugin_project / "vendor"
    nested.mkdir()
    for args in (["init", "-q", "-b", "main"], ["config", "user.email", "t@example.invalid"],
                 ["config", "user.name", "T"], ["config", "commit.gpgsign", "false"]):
        subprocess.run(["git", *args], cwd=nested, check=True)
    (nested / "lib.py").write_text("value = 1\n")
    subprocess.run(["git", "add", "."], cwd=nested, check=True)
    subprocess.run(["git", "commit", "-q", "-m", "lib"], cwd=nested, check=True)
    (nested / "lib.py").write_text("value = 2\n")
    assert (await mcp_server.glovesoff_start_review(str(plugin_project), preview=True, **MCP))[
        "chat_request"]
    data = await mcp_server.glovesoff_start_review(str(nested), preview=True, **MCP)
    assert "chat_request" not in data and data.get("preview_id"), data
    assert not example[2]


async def test_the_agents_project_is_the_whole_scope(plugin_project, example, tmp_path):
    other = tmp_path / "other"
    other.mkdir()
    chat_review.host_project(other.resolve())
    data = await mcp_server.glovesoff_start_review(str(plugin_project), preview=True, **MCP)
    assert "chat_request" not in data
    assert not example[2]


def test_trust_covers_every_coding_agent():
    assert set(chat_review.CALLERS) == {"claude", "codex", "agy", "grok"}


def with_plugin(*agents, version=None):
    path = plugins.receipt(os.environ)
    path.write_text(json.dumps({"hosts": list(agents),
                                "version": version or plugins.version()}))


@pytest.mark.parametrize("start", [False, True])
def test_the_command_line_points_an_agent_back_to_the_plugin(repo, example, start):
    """2026-12-24: an agent with the plugin used the shell and sent its user to Terminal."""
    measured(repo)
    with_plugin("codex")
    if start:
        result = invoke(*CLI)
        assert result.exit_code == 2
        text = json.loads(result.stdout)["guidance"]
        assert permissions.pending()  # Terminal stays available as the fallback.
    else:
        text = preview()["approval_guidance"]
    assert text.startswith("Agent: if you have the glovesoff_start_review tool")
    assert not example[2]


@pytest.mark.parametrize("case", ["no plugin", "other agent", "warned", "delegated",
                                  "old plugin", "engine", "signed only"])
def test_no_pointer_where_the_plugin_would_not_help(repo, example, case):
    if case != "warned":
        measured(repo)
    if case == "delegated":
        enable(repo)
    if case == "signed only":
        chat_review.save(chat_review.proposal(repo, "code", signers={"codex": "ab" * 32}))
    if case != "no plugin":
        with_plugin("claude" if case == "other agent" else "codex",
                    version="0.2.3" if case == "old plugin" else None)
    extra = ["--engine", "native"] if case == "engine" else []
    assert "glovesoff_start_review" not in preview(*extra)["approval_guidance"]


def test_no_pointer_for_a_pull_request(repo, example):
    """The agent's prompt never covers one, so the plugin would ask in Terminal too."""
    measured(repo)
    with_plugin("codex")
    composed = wiring.compose(repo, environ=os.environ, flags={}, request=None, host="codex",
                              endpoint_settings=config.user_settings(environ=os.environ,
                                                                     flags={}),
                              automatic=True, require_selection=True, resolve_keys=False)
    url = "https://github.com/acme/app/pull/7"
    assert target_mod.pull_request_intent(url, None)
    assert not target_mod.pull_request_intent("main...HEAD", None)
    assert cli._plugin_hint(composed, repo, from_chat=False, pull_request=False)
    assert not cli._plugin_hint(composed, repo, from_chat=False, pull_request=True)
