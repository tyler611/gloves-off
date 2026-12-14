"""Host selection through config, composition and both public surfaces; no vendor calls."""

import asyncio
import json
import os
from pathlib import Path

import pytest
import tomli_w
from _provider import provider
from mcp.client import Client
from typer.testing import CliRunner

from glovesoff import cli, config, independence, mcp_server, panel, run, wiring
from glovesoff.transport import Usage


@pytest.fixture
def settings():
    return {
        "panel": ["glm"],
        "runners": {
            "claude_account": {
                "adapter": "claude", "executable": "/unused/claude", "model": "claude-test",
            },
            "codex_account": {
                "adapter": "codex", "executable": "/unused/codex", "model": "gpt-test",
            },
            "codex_astra_account": {
                "adapter": "codex", "executable": "/unused/codex", "model": "gpt-6.2-astra",
                "effort": "high",
            },
        },
        "lenses": {
            "claude_review": {"runner": "claude_account"},
            "codex_review": {"runner": "codex_account"},
            "codex_astra": {"runner": "codex_astra_account"},
            "kimi": {"model": "moonshotai/Kimi-test"},
            "qwen": {"model": "Qwen/Qwen-test"},
        },
    }


@pytest.mark.parametrize(("host", "default"), [("codex", "claude_review"),
                                                ("claude", "codex_review")])
def test_host_replaces_saved_panel_and_adds_once(settings, host, default):
    selected = panel.for_host(settings, host, ["kimi", "qwen", "qwen", default])
    assert selected["panel"] == [default, "kimi", "qwen"]
    assert settings["panel"] == ["glm"]
    assert panel.dispatch_plan(selected).authors == frozenset()
    # Routing host alone does not drop its family when explicitly requested as an extra.
    peer = "codex_review" if host == "codex" else "claude_review"
    assert len(panel.dispatch_plan(panel.for_host(settings, host, [peer])).lenses) == 2


def test_no_host_preserves_saved_panel(settings):
    assert panel.for_host(settings) == settings


def test_overridden_default_and_author_exclusions(settings):
    settings["host_reviewers"] = {"codex": "alternate"}
    settings["lenses"]["alternate"] = {"runner": "claude_account"}
    settings["drop_families"] = ["claude"]
    selected = panel.for_host(settings, "codex", ["kimi", "qwen"])
    plan = panel.dispatch_plan(panel.with_exclusions(selected, ["qwen"]))
    assert [lens.name for lens in plan.lenses] == ["kimi"]
    assert plan.authors == {"anthropic", "qwen"}


@pytest.mark.parametrize(("host", "also", "message"), [
    (None, ["qwen"], "require --host"),
    ("", [], "host must"),
    ("gemini", [], "unknown host 'gemini'"),
    ("codex", ["agy"], "unknown lens 'agy'"),
    ("codex", ["../qwen"], "names must"),
    ("codex", "qwen", "list of reviewer names"),
    ("codex", [5], "list of reviewer names"),
])
def test_invalid_requests_refuse(settings, host, also, message):
    with pytest.raises(panel.PanelError, match=message):
        panel.for_host(settings, host, also)


@pytest.mark.parametrize("default", ["qwen", "codex_review"])
def test_default_must_be_a_rival_subscription_reviewer(settings, default):
    settings["host_reviewers"] = {"codex": default}
    with pytest.raises(panel.PanelError, match="from another family"):
        panel.for_host(settings, "codex")


@pytest.mark.parametrize("name", ["claude_review", "qwen"])
def test_disabled_selected_reviewer_refuses(settings, name):
    settings["disabled_lenses"] = [name]
    with pytest.raises(panel.PanelError, match="disabled"):
        panel.for_host(settings, "codex", ["qwen"])


def test_host_reviewer_replaces_the_default_for_one_invocation(settings):
    settings["host_reviewers"] = {"claude": "codex_review"}
    selected = panel.for_host(settings, "claude", ["kimi", "codex_astra"],
                              reviewer="codex_astra")
    assert selected["panel"] == ["codex_astra", "kimi"]
    assert settings["panel"] == ["glm"]
    assert settings["host_reviewers"] == {"claude": "codex_review"}
    [astra] = [lens for lens in panel.resolve_panel(selected) if lens.name == "codex_astra"]
    assert astra.transport == "codex_cli" and astra.model == "gpt-6.2-astra"
    assert astra.effort == "high"
    assert panel.for_host(settings, "codex", reviewer="claude_review")["panel"] == [
        "claude_review"
    ]


def test_drop_family_codex_excludes_a_second_codex_runner(settings):
    [astra] = panel.resolve_panel({**settings, "panel": ["codex_astra"]})
    assert astra.family == "openai"
    selected = panel.for_host(settings, "claude", ["kimi"], reviewer="codex_astra")
    plan = panel.dispatch_plan(panel.with_exclusions(selected, ["codex"]))
    assert [lens.name for lens in plan.lenses] == ["kimi"]
    alone = panel.for_host(settings, "claude", reviewer="codex_astra")
    with pytest.raises(independence.IndependenceError, match="leaves no lens"):
        panel.dispatch_plan(panel.with_exclusions(alone, ["codex"]))


@pytest.mark.parametrize(("host", "reviewer", "message"), [
    (None, "codex_astra", "requires --host"),
    ("claude", "claude_review", "from another family"),
    ("codex", "codex_astra", "from another family"),
    ("claude", "agy", "unknown lens 'agy'"),
    ("claude", "../codex_astra", "names must"),
    ("claude", "", "names must"),
    ("claude", 5, "reviewer name"),
    ("claude", ["codex_astra"], "reviewer name"),
])
def test_invalid_host_reviewer_refuses(settings, host, reviewer, message):
    with pytest.raises(panel.PanelError, match=message):
        panel.for_host(settings, host, reviewer=reviewer)


def test_disabled_host_reviewer_refuses(settings):
    settings["disabled_lenses"] = ["codex_astra"]
    with pytest.raises(panel.PanelError, match="disabled"):
        panel.for_host(settings, "claude", reviewer="codex_astra")


@pytest.mark.parametrize("text", ['host_reviewer = "codex_astra"\n',
                                  '[host_reviewers]\nclaude_override = "codex_astra"\n'])
def test_host_reviewer_is_not_a_configuration_setting(tmp_path, text):
    path = tmp_path / ".glovesoff.toml"
    path.write_text(text)
    with pytest.raises(config.ConfigError):
        config.load_file(path)
    with pytest.raises(config.ConfigError):
        config.env_overrides({"GLOVESOFF_HOST_REVIEWER": "codex_astra"})


def test_missing_default_refuses_even_with_valid_addition():
    with pytest.raises(panel.PanelError, match="unknown lens 'claude_review'"):
        panel.for_host({}, "codex", ["glm"])


def test_explicit_api_needs_no_default_and_keeps_author_and_host_exclusions():
    settings = {"lenses": {"own": {"model": "openai/gpt-test"},
                           "alias": {"route": "mapped"}},
                "models": {"mapped": {"model": "via-gateway",
                                      "upstream_model": "Qwen/Qwen-test",
                                      "endpoint": "default"}}}
    selected = panel.for_host(settings, "codex", reviewer="alias")
    assert panel.dispatch_plan(selected).lenses[0].family == "qwen"
    with pytest.raises(independence.IndependenceError, match="leaves no lens"):
        panel.dispatch_plan(panel.with_exclusions(selected, ["qwen"]))
    with pytest.raises(panel.PanelError, match="from another family"):
        panel.for_host(settings, "codex", reviewer="own")
    with pytest.raises(panel.PanelError, match="unknown lens"):
        panel.for_host(settings, "codex")


async def test_choices_and_api_only_review_on_both_surfaces(operator, monkeypatch):
    repo, calls, preflights, _ = operator
    monkeypatch.delenv("TOGETHER_API_KEY")
    monkeypatch.setattr(mcp_server, "_BOUND_HOST", "codex")
    (repo / ".glovesoff.toml").write_text('disabled_lenses = ["kimi"]\n')
    flags = ["--host", "codex", "--drop-family", "claude"]
    args = {"repo": str(repo), "host": "codex", "drop_families": ["claude"]}
    local = CliRunner().invoke(cli.app, ["lenses", *flags, "--choices"])
    assert local.exit_code == 0, local.output
    assert "qwen" in local.stdout and "claude_review" not in local.stdout
    assert "kimi" not in local.stdout and "codex_review" not in local.stdout
    async with Client(mcp_server.server) as client:
        menu = (await client.call_tool("glovesoff_lenses", {
            **args, "choices": True,
        })).structured_content
        assert "lenses" not in menu and menu["availability_checked"] is False
        names = {r["lens"] for r in menu["choices"]}
        assert "qwen" in names and names.isdisjoint({"codex_review", "codex_astra",
                                                    "claude_review", "kimi"})
        assert not calls and not preflights
        monkeypatch.setenv("TOGETHER_API_KEY", "synthetic-key")
        result = await asyncio.to_thread(
            CliRunner().invoke, cli.app,
            ["review", "--kind", "code", "--json", *flags, "--host-reviewer", "qwen"],
        )
        assert result.exit_code == 0, result.output
        assert [r["lens"] for r in json.loads(result.stdout)["panel"]] == ["qwen"]
        started = (await client.call_tool("glovesoff_start_review", {
            **args, "kind": "code", "host_reviewer": "qwen",
        })).structured_content
        status = await finish(client, started["job_id"])
        assert status["state"] == "complete", status
        report = json.loads((Path(status["run_dir"]) / "report.json").read_text())
        assert [r["lens"] for r in report["panel"]] == ["qwen"]
        assert len(calls) == 2 and not preflights


@pytest.mark.parametrize("options", [{}, {"host": "codex", "also": ["qwen"]},
                                      {"host": "codex", "host_reviewer": "qwen"}])
async def test_choices_are_separate_from_selection(operator, options):
    repo, calls, preflights, _ = operator
    result = await mcp_server.glovesoff_lenses(str(repo), choices=True, **options)
    assert "error" in result and "lenses" not in result and "choices" not in result
    assert not calls and not preflights


def test_host_config_merges_by_host_and_remains_project_selectable(tmp_path):
    user = tmp_path / "config/glovesoff/config.toml"
    user.parent.mkdir(parents=True)
    user.write_text('[host_reviewers]\ncodex = "user_claude"\nclaude = "user_codex"\n')
    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)
    (repo / ".glovesoff.toml").write_text('[host_reviewers]\ncodex = "project_claude"\n')
    environ = {"HOME": str(tmp_path), "XDG_CONFIG_HOME": str(tmp_path / "config")}
    config.refuse_project_endpoint_settings(repo, environ)
    merged = config.resolve(start=repo, environ=environ, flags={},
                            project_ignores=config.ENDPOINT_SETTING_KEYS)
    assert merged["host_reviewers"] == {"codex": "project_claude", "claude": "user_codex"}


@pytest.mark.parametrize("value", ["x", {"gemini": "qwen"}, {"codex": 5},
                                   {"codex": "../bad"}, {"claude": {"name": "x"}}])
def test_invalid_host_config_refuses(tmp_path, value):
    path = tmp_path / "config.toml"
    path.write_text(tomli_w.dumps({"host_reviewers": value}))
    with pytest.raises(config.ConfigError):
        config.load_file(path)


def test_host_config_refusal_shows_flat_table(tmp_path):
    with pytest.raises(config.ConfigError) as env_error:
        config.env_overrides({"GLOVESOFF_HOST_REVIEWERS": "unused"})
    with pytest.raises(config.ConfigError) as write_error:
        config.write_key(tmp_path / "config.toml", "host_reviewers", "unused", project=True)
    for error in (env_error, write_error):
        text = str(error.value)
        assert '[host_reviewers] with entries such as codex = "claude_review"' in text
        assert "host_reviewers.<name>" not in str(error.value)
    assert not (tmp_path / "config.toml").exists()


@pytest.fixture
def operator(consenting_operator, git_repo, tmp_path, monkeypatch, settings):
    monkeypatch.chdir(git_repo)
    for key in list(os.environ):
        if key.startswith(("GLOVESOFF_", "ANTHROPIC_", "CLAUDE_CODE_")):
            monkeypatch.delenv(key)
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("TOGETHER_API_KEY", "synthetic-key")
    path = tmp_path / "config/glovesoff/config.toml"
    path.parent.mkdir(parents=True)
    path.write_text(tomli_w.dumps(settings))
    calls = []
    preflights = []

    class Subscription:
        def __init__(self, lens, environ, web=False):
            self.lens = lens

        def validate(self, task):
            pass

        async def preflight(self, task):
            preflights.append(task.lens.name)

        async def investigate(self, task):
            calls.append(task.lens.name)
            return run.LensResult(
                lens=self.lens.name, family=self.lens.family, stance="adversarial",
                model=self.lens.model, assurance="asserted", candidates=(), usage=Usage(),
                status="limited", usable=True, transport=self.lens.transport,
                runner=self.lens.runner, billing="subscription",
            )

    monkeypatch.setattr(wiring.claude_runner, "ClaudeRunner", Subscription)
    monkeypatch.setattr(wiring.codex_runner, "CodexRunner", Subscription)
    monkeypatch.setattr(cli, "_request", provider(calls))
    monkeypatch.setattr(mcp_server, "_request", provider(calls))
    monkeypatch.setattr(mcp_server, "_JOBS", {})
    return git_repo, calls, preflights, Subscription


@pytest.mark.parametrize(("host", "default"), [("codex", "claude_review"),
                                                ("claude", "codex_review")])
def test_cli_preview_matches_dispatched_panel(operator, host, default):
    _, calls, preflights, _ = operator
    args = ["--host", host, "--also", "qwen", "--also", "qwen",
            "--drop-family", "kimi"]
    preview = CliRunner().invoke(cli.app, ["lenses", *args])
    assert preview.exit_code == 0, preview.output
    assert default in preview.stdout and "qwen" in preview.stdout
    assert "kimi" not in preview.stdout and "glm" not in preview.stdout
    assert not calls and not preflights
    result = CliRunner().invoke(cli.app, ["review", "--kind", "code", "--json", *args])
    assert result.exit_code == 0, result.output
    report = json.loads(result.stdout)
    assert [row["lens"] for row in report["panel"]] == [default, "qwen"]
    assert preflights == [default] and len(calls) == 2


async def finish(client, job_id):
    async with asyncio.timeout(10):
        while True:
            reply = await client.call_tool("glovesoff_review_status", {"job_id": job_id})
            status = reply.structured_content
            if status["state"] not in {"queued", "pending", "running"}:
                return status
            await asyncio.sleep(0.01)


@pytest.mark.parametrize(("host", "default"), [("codex", "claude_review"),
                                                ("claude", "codex_review")])
async def test_mcp_preview_matches_dispatched_panel(operator, host, default):
    repo, calls, preflights, _ = operator
    args = {"repo": str(repo), "host": host, "also": ["qwen", "qwen"],
            "drop_families": ["kimi"]}
    async with Client(mcp_server.server) as client:
        preview = (await client.call_tool("glovesoff_lenses", args)).structured_content
        assert [row["lens"] for row in preview["lenses"]] == [default, "qwen"]
        assert not calls and not preflights
        started = (await client.call_tool("glovesoff_start_review", {
            **args, "kind": "code",
        })).structured_content
        status = await finish(client, started["job_id"])
        assert status["state"] == "complete", status
        report = json.loads((Path(status["run_dir"]) / "report.json").read_text())
        assert [row["lens"] for row in report["panel"]] == [default, "qwen"]
        assert preflights == [default] and len(calls) == 2


@pytest.mark.parametrize("problem", ["missing", "config", "host", "no_host", "disabled"])
async def test_explicit_selection_refuses_both_surfaces_without_fallback(operator, problem):
    repo, calls, preflights, _ = operator
    args = {"repo": str(repo), "host": "codex", "also": ["qwen"]}
    if problem == "missing":
        args["also"] = ["agy", "qwen"]
    elif problem == "config":
        (repo / ".glovesoff.toml").write_text("broken = true\n")
    elif problem == "host":
        args["host"] = ""
    elif problem == "no_host":
        del args["host"]
    elif problem == "disabled":
        (repo / ".glovesoff.toml").write_text('disabled_lenses = ["qwen"]\n')
    flags = (["--host", args["host"]] if "host" in args else [])
    for name in args["also"]:
        flags.extend(["--also", name])
    for command in (["lenses"], ["review", "--kind", "code"]):
        result = CliRunner().invoke(cli.app, [*command, *flags])
        assert result.exit_code == 2, result.output
        assert "Gloves Off lenses" not in result.stdout
        assert "registry defaults" not in result.output
    async with Client(mcp_server.server) as client:
        for tool in ("glovesoff_lenses", "glovesoff_start_review"):
            result = (await client.call_tool(tool, args)).structured_content
            assert "error" in result and "lenses" not in result and "job_id" not in result
    assert not calls and not preflights


async def test_host_reviewer_previews_and_dispatches_on_both_surfaces(operator):
    repo, _, preflights, _ = operator
    # A reviewed project's own config can neither set nor override the choice.
    (repo / ".glovesoff.toml").write_text('[host_reviewers]\nclaude = "codex_review"\n')
    flags = ["--host", "claude", "--host-reviewer", "codex_astra", "--also", "qwen"]
    preview = CliRunner().invoke(cli.app, ["lenses", *flags])
    assert preview.exit_code == 0, preview.output
    assert "codex_astra" in preview.stdout and "codex_review" not in preview.stdout
    result = await asyncio.to_thread(
        CliRunner().invoke, cli.app, ["review", "--kind", "code", "--json", *flags]
    )
    assert result.exit_code == 0, result.output
    assert [row["lens"] for row in json.loads(result.stdout)["panel"]] == [
        "codex_astra", "qwen"
    ]
    assert preflights == ["codex_astra"]
    args = {"repo": str(repo), "host": "claude", "host_reviewer": "codex_astra",
            "also": ["qwen"]}
    async with Client(mcp_server.server) as client:
        listed = (await client.call_tool("glovesoff_lenses", args)).structured_content
        assert [row["lens"] for row in listed["lenses"]] == ["codex_astra", "qwen"]
        started = (await client.call_tool("glovesoff_start_review", {
            **args, "kind": "code",
        })).structured_content
        status = await finish(client, started["job_id"])
        assert status["state"] == "complete", status
        report = json.loads((Path(status["run_dir"]) / "report.json").read_text())
        assert [row["lens"] for row in report["panel"]] == ["codex_astra", "qwen"]
    assert preflights == ["codex_astra", "codex_astra"]


@pytest.mark.parametrize("problem", ["no_host", "transport", "unknown", "disabled",
                                     "drop_family"])
async def test_host_reviewer_refuses_both_surfaces_before_any_call(operator, problem):
    repo, calls, preflights, _ = operator
    args = {"repo": str(repo), "host": "claude", "host_reviewer": "codex_astra"}
    if problem == "no_host":
        del args["host"]
    elif problem == "transport":
        args["host_reviewer"] = "claude_review"
    elif problem == "unknown":
        args["host_reviewer"] = "codex_missing"
    elif problem == "disabled":
        (repo / ".glovesoff.toml").write_text('disabled_lenses = ["codex_astra"]\n')
    elif problem == "drop_family":
        args["drop_families"] = ["codex"]
    flags = ["--host-reviewer", args["host_reviewer"]]
    if "host" in args:
        flags += ["--host", args["host"]]
    flags += [f"--drop-family={family}" for family in args.get("drop_families", [])]
    for command in (["lenses"], ["review", "--kind", "code"]):
        result = CliRunner().invoke(cli.app, [*command, *flags])
        assert result.exit_code == 2, result.output
        assert "Gloves Off lenses" not in result.stdout
    async with Client(mcp_server.server) as client:
        for tool in ("glovesoff_lenses", "glovesoff_start_review"):
            result = (await client.call_tool(tool, args)).structured_content
            assert "error" in result and "lenses" not in result and "job_id" not in result
    assert not calls and not preflights


async def test_explicit_mcp_preview_refuses_unauthorized_repo(operator, monkeypatch, tmp_path):
    repo, calls, preflights, _ = operator
    monkeypatch.setenv("GLOVESOFF_MCP_ROOTS", str(tmp_path / "other"))
    result = await mcp_server.glovesoff_lenses(str(repo), host="codex")
    assert "error" in result and "lenses" not in result
    assert not calls and not preflights


async def test_failed_preflight_aborts_whole_panel_on_both_surfaces(operator):
    repo, calls, preflights, subscription = operator

    async def unavailable(self, task):
        raise ValueError("unsupported installed CLI version")

    subscription.preflight = unavailable
    result = await asyncio.to_thread(CliRunner().invoke, cli.app, [
        "review", "--kind", "code", "--host", "claude", "--also", "qwen",
    ])
    assert result.exit_code == 2
    assert "unsupported installed CLI version" in " ".join(result.output.split())
    async with Client(mcp_server.server) as client:
        started = (await client.call_tool("glovesoff_start_review", {
            "repo": str(repo), "kind": "code", "host": "claude", "also": ["qwen"],
        })).structured_content
        status = await finish(client, started["job_id"])
        assert status["state"] == "failed"
        assert "unsupported installed CLI version" in str(status)
    assert not calls and not preflights


def test_claude_runner_keeps_the_user_name_for_its_keychain_login():
    from glovesoff import claude_runner

    env = claude_runner.environment(
        {"HOME": "/h", "USER": "someone", "LOGNAME": "someone", "PATH": "/bin",
         "SECRET_TOKEN": "x"})
    assert env["USER"] == "someone" and env["LOGNAME"] == "someone"
    assert "SECRET_TOKEN" not in env


@pytest.mark.parametrize("engine", ["native", "pi", "auto"])
async def test_engine_controls_match_cli_and_mcp_with_exclusions(operator, engine):
    repo, calls, preflights, _ = operator
    flags = ["--host", "codex", "--drop-family", "qwen", "--engine", engine]
    cli_result = await asyncio.to_thread(
        CliRunner().invoke, cli.app, ["review", "--json", "--kind", "code", *flags])
    async with Client(mcp_server.server) as client:
        started = (await client.call_tool("glovesoff_start_review", {
            "repo": str(repo), "kind": "code", "host": "codex",
            "drop_families": ["qwen"], "engine": engine,
        })).structured_content
        if engine == "pi":
            assert "error" in started and cli_result.exit_code == 2
            assert not calls and not preflights
            return
        status = await finish(client, started["job_id"])
        assert status["state"] == "complete" and cli_result.exit_code == 0
        mcp_report = json.loads((Path(status["run_dir"]) / "report.json").read_text())
        for data in (mcp_report, json.loads(cli_result.stdout)):
            row, = data["panel"]
            assert row["lens"] == "claude_review"
            assert row["metadata"]["engine"] == "native"
            assert ("operator" in row["metadata"]["engine_reason"]) == (engine == "native")
        assert calls == ["claude_review", "claude_review"]


async def test_mixed_engines_follow_selected_routes(operator, monkeypatch, tmp_path):
    from glovesoff import pi_runtime

    repo, calls, preflights, _ = operator
    runtime = pi_runtime.Runtime(tmp_path, tmp_path)
    monkeypatch.setattr(pi_runtime, "installed", lambda env: runtime)
    result = await mcp_server.glovesoff_lenses(str(repo), host="claude", also=["qwen"])
    assert [(r["lens"], r["engine"]) for r in result["lenses"]] == [
        ("codex_review", "native"), ("qwen", "pi"),
    ]
    alternate = await mcp_server.glovesoff_lenses(
        str(repo), host="codex", host_reviewer="kimi", drop_families=["codex"])
    assert [(r["lens"], r["engine"]) for r in alternate["lenses"]] == [("kimi", "pi")]
    assert not calls and not preflights
