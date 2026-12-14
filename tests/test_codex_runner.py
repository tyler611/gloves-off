"""Production Codex runner through real fake-CLI processes; no vendor calls."""

import asyncio
import json
import os
import re
import stat
import subprocess
import sys
from pathlib import Path

import pytest
from _provider import provider
from mcp.client import Client
from typer.testing import CliRunner

from glovesoff import (
    cli,
    codex_events,
    codex_runner,
    config,
    doctor,
    mcp_server,
    panel,
    process,
    provenance,
    recruitment,
    review,
    run,
    wiring,
)


@pytest.fixture
def fake_codex(tmp_path, monkeypatch):
    # Platform support is simulated only for fake-process tests, never inferred for Linux.
    monkeypatch.setattr(codex_runner.sys, "platform", "darwin")
    executable = tmp_path / "fake-codex"
    log = tmp_path / "invocations.jsonl"
    executable.write_text(
        f"#!{sys.executable}\n"
        + f"LOG = {str(log)!r}\nVERSION = {codex_runner.MINIMUM_VERSION!r}\n"
        + """
import json, os, sys, time
from pathlib import Path
args = sys.argv[1:]
staged = Path("models.json")
with open(LOG, "a") as f:
    f.write(json.dumps({"args": args, "cwd": os.getcwd(), "env": sorted(os.environ),
        "catalog": [m["slug"] for m in json.loads(staged.read_text())["models"]]
        if staged.exists() else None}) + "\\n")
levels = [{"effort": x, "description": "PRIVATE-CATALOG-" + x} for x in
          ["low", "medium", "high", "xhigh", "max", "ultra"]]
if args == ["--version"]:
    print("codex-cli " + VERSION)
elif args == ["login", "status"]:
    print("Logged in using ChatGPT", file=sys.stderr)
elif args == ["debug", "models", "--bundled"]:
    models = [{"slug": "gpt-" + x, "default_reasoning_level": "low",
               "supported_reasoning_levels": levels} for x in
        ["test", "bad", "timeout", "noisy", "mutate", "exit", "hang", "no-match", "swap"]]
    models.append({"slug": "gpt-narrow", "default_reasoning_level": "medium",
                   "supported_reasoning_levels": levels[:2]})
    models.append({"slug": "gpt-bare", "default_reasoning_level": "PRIVATE-CATALOG"})
    print(json.dumps({"models": models}))
elif args[:2] == ["debug", "models"]:
    # The vendor-refreshed catalog: models absent from the bundled one, plus a gpt-test
    # entry that disagrees with the bundled one so a wrong preference would show.
    assert args[2:] == ["-c", 'model_provider="openai"'], args
    print("PRIVATE-REFRESH-WARNING", file=sys.stderr)
    print(json.dumps({"models": [
        {"slug": "gpt-test", "default_reasoning_level": "max",
         "supported_reasoning_levels": levels[:1]},
        {"slug": "gpt-refreshed", "default_reasoning_level": "medium",
         "supported_reasoning_levels": levels},
        {"slug": "gpt-refreshed-narrow", "default_reasoning_level": "low",
         "supported_reasoning_levels": levels[:2]},
    ]}))
else:
    assert args[0] == "exec" and args[-1] == "-"
    assert all(x in args for x in ["--ignore-user-config", "--ignore-rules", "--strict-config",
                                  "--ephemeral", "--skip-git-repo-check", "--output-schema"])
    assert "--enable" not in args and "--max-turns" not in args
    assert 'model_provider="openai"' in args and 'approval_policy="never"' in args
    prompt = sys.stdin.read()
    model = args[args.index("--model") + 1]
    staged_slugs = [m["slug"] for m in json.loads(staged.read_text())["models"]]
    assert staged_slugs.count(model) == 1, "the staged catalog must carry the model"
    assert Path("current/app.py").exists() and not Path(".git").exists()
    assert not Path("current/.env").exists() and not Path("current/link.py").exists()
    assert "read-only commands" in prompt and "Read, Glob and Grep" not in prompt
    schema = json.loads(Path("result-schema.json").read_text())
    assert schema["additionalProperties"] is False
    if model in ("gpt-timeout", "gpt-hang"):
        time.sleep(30)
    if model == "gpt-noisy":
        print("x" * 3000000); sys.exit()
    if model == "gpt-mutate":
        Path("current/app.py").chmod(0o600)
        Path("current/app.py").write_text("changed")
    finding = {"claim": "Subtraction breaks addition", "failure_scenario": "add(2,1) returns 1",
               "severity": "HIGH", "confidence": "high",
               "anchor": {"kind": "code", "file": "app.py", "start": 1, "end": 2}}
    final = {"findings": [finding]}
    if "not independent discovery" in prompt:
        final = {"answer": {"outcome": "unresolved", "summary": "Caller not supplied",
            "evidence": [], "counter_evidence": ["app.py exists"],
            "uncertainty": "Need caller"}}
        assert "answer" in schema["properties"]
    rows = [{"type": "thread.started", "thread_id": "private-thread"},
            {"type": "turn.started"},
            {"type": "item.completed", "item": {"id": "r", "type": "reasoning",
                                                "text": "PRIVATE-REASONING"}},
            {"type": "item.completed", "item": {"id": "f", "type": "agent_message",
                                                "text": json.dumps(final)}},
            {"type": "turn.completed", "usage": {"input_tokens": 100,
                "cached_input_tokens": 80, "output_tokens": 12}}]
    if model == "gpt-bad": rows.insert(2, {"type": "error", "message": "PRIVATE-ERROR"})
    if model == "gpt-no-match":
        rows.insert(2, {"type": "item.completed", "item": {"id": "search",
            "type": "command_execution", "status": "failed", "exit_code": 1,
            "command": "rg PRIVATE-NO-MATCH current/", "aggregated_output": ""}})
    for row in rows: print(json.dumps(row))
    if model == "gpt-swap":  # A still-working program replaces this file before exit.
        Path(sys.argv[0]).write_text(Path(sys.argv[0]).read_text() + "\\n# replaced\\n")
    if model == "gpt-exit": sys.exit(7)
"""
    )
    executable.chmod(0o700)
    return executable, log


def settings(executable, *, model="gpt-test", mixed=False, effort=None):
    runner = {"adapter": "codex", "executable": str(executable), "model": model}
    return {
        "panel": ["subscription", "qwen"] if mixed else ["subscription"],
        "runners": {"account": runner if effort is None else {**runner, "effort": effort}},
        "lenses": {"subscription": {"runner": "account"}, "qwen": {"model": "Qwen-test"}},
    }


def compose(repo, executable, *, model="gpt-test", mixed=False, extra=None, effort=None):
    return wiring.compose(
        repo,
        environ={
            "HOME": str(repo.parent),
            "TMPDIR": str(repo.parent),
            "PATH": os.environ["PATH"],
            "TOGETHER_API_KEY": "not-a-real-key",
            **(extra or {}),
        },
        flags=settings(executable, model=model, mixed=mixed, effort=effort),
        request=provider([]),
    )


async def perform(repo, composed, root, **kwargs):
    return await review.review(
        repo,
        kind="code",
        settings=composed.settings,
        runners=composed.runners,
        run_root=root,
        **kwargs,
    )


def calls(log):
    return [json.loads(line) for line in log.read_text().splitlines()]


def test_config_has_no_fabricated_round_limit(fake_codex):
    executable, _ = fake_codex
    spec = settings(executable)["runners"]["account"]
    lens = panel.resolve_panel(settings(executable))[0]
    assert lens.family == "openai" and lens.transport == "codex_cli" and lens.max_turns is None
    for value in (0, 12, None, False):
        with pytest.raises(config.ConfigError, match="unavailable"):
            config.check_runner_spec("account", {**spec, "max_turns": value})
    for model in ("claude-test", "--gpt-test", "other/gpt-test", "gpt test"):
        with pytest.raises(config.ConfigError, match="OpenAI"):
            config.check_runner_spec("account", {**spec, "model": model})


def test_effort_is_codex_only_and_never_delegating(fake_codex):
    executable, _ = fake_codex
    spec = settings(executable)["runners"]["account"]
    for effort in ("low", "medium", "high", "xhigh", "max"):
        config.check_runner_spec("account", {**spec, "effort": effort})
    assert panel.resolve_panel(settings(executable, effort="xhigh"))[0].effort == "xhigh"
    assert panel.resolve_panel(settings(executable))[0].effort is None
    # The catalog describes ultra as "Maximum reasoning with automatic task delegation".
    with pytest.raises(config.ConfigError, match="delegation"):
        config.check_runner_spec("account", {**spec, "effort": "ultra"})
    for value in ("minimal", "none", "HIGH", " high", "", "extreme", 3, True, None, ["high"]):
        with pytest.raises(config.ConfigError, match=r"\.effort must be low, medium"):
            config.check_runner_spec("account", {**spec, "effort": value})
    for other in (
        {"adapter": "claude", "executable": "/unused/claude", "model": "claude-test"},
        {"adapter": "agy", "executable": "/unused/agy", "model": "gemini-3.1-pro-high"},
    ):
        config.check_runner_spec("account", other)
        with pytest.raises(config.ConfigError, match=r"\[runners\.account\]\.effort .*Codex"):
            config.check_runner_spec("account", {**other, "effort": "high"})


def test_command_turns_off_codex_analytics(tmp_path):
    # `--ignore-user-config` drops an operator's own opt-out, so the command carries it.
    args = codex_runner.command("/codex", "gpt-test", tmp_path)
    assert "--ignore-user-config" in args
    assert args[args.index("analytics.enabled=false") - 1] == "-c"


def exec_args(log):
    return [call["args"] for call in calls(log) if "exec" in call["args"]]


@pytest.mark.parametrize("effort", ["low", "high", "max"])
async def test_configured_effort_reaches_the_command_and_the_record(
    git_repo, fake_codex, tmp_path, effort
):
    executable, log = fake_codex
    composed = compose(git_repo, executable, effort=effort)
    outcome = await perform(git_repo, composed, tmp_path / "runs")
    result = json.loads((outcome.run_dir / "subscription-result.json").read_text())
    report = json.loads((outcome.run_dir / "report.json").read_text())
    assert result["status"] == "limited" and result["usable"]
    for metadata in (result["metadata"], report["panel"][0]["metadata"]):
        assert metadata["reasoning_effort"] == effort
        assert metadata["reasoning_effort_source"] == "configured"
    assert f"Reasoning effort: {effort} (configured)." in (
        outcome.run_dir / "report.md"
    ).read_text()
    [args] = exec_args(log)
    setting = f'model_reasoning_effort="{effort}"'
    assert args.count(setting) == 1 and args[args.index(setting) - 1] == "-c"
    assert [arg for arg in args if "reasoning" in arg] == [setting]


@pytest.mark.parametrize(
    "model, recorded, shown",
    [
        ("gpt-test", "low", "low (catalog default)"),
        ("gpt-narrow", "medium", "medium (catalog default)"),
        ("gpt-bare", None, "unknown (not configured; no recognized catalog default)"),
    ],
)
async def test_unset_effort_sends_no_override_and_records_the_catalog_default(
    git_repo, fake_codex, tmp_path, model, recorded, shown
):
    executable, log = fake_codex
    outcome = await perform(git_repo, compose(git_repo, executable, model=model),
                            tmp_path / "runs")
    result = json.loads((outcome.run_dir / "subscription-result.json").read_text())
    assert result["status"] == "limited" and result["usable"]
    assert result["metadata"]["reasoning_effort"] == recorded
    assert result["metadata"]["reasoning_effort_source"] == "catalog_default"
    assert f"Reasoning effort: {shown}." in (outcome.run_dir / "report.md").read_text()
    [args] = exec_args(log)
    assert not [arg for arg in args if "reasoning" in arg]
    saved = "".join(p.read_text() for p in outcome.run_dir.iterdir())
    assert "PRIVATE-CATALOG" not in saved


@pytest.mark.parametrize(
    "model, effort", [("gpt-narrow", "high"), ("gpt-narrow", "max"), ("gpt-bare", "low")]
)
async def test_effort_the_catalog_model_lacks_refuses_before_dispatch(
    git_repo, fake_codex, tmp_path, model, effort
):
    executable, log = fake_codex
    composed = compose(git_repo, executable, model=model, effort=effort)
    with pytest.raises(review.ReviewError, match="reasoning effort") as raised:
        await perform(git_repo, composed, tmp_path / "runs")
    assert "PRIVATE" not in str(raised.value) and effort not in str(raised.value)
    assert not exec_args(log) and not (tmp_path / "runs").exists()


async def test_catalog_supported_effort_runs_on_a_narrow_model(git_repo, fake_codex, tmp_path):
    executable, log = fake_codex
    composed = compose(git_repo, executable, model="gpt-narrow", effort="medium")
    outcome = await perform(git_repo, composed, tmp_path / "runs")
    result = json.loads((outcome.run_dir / "subscription-result.json").read_text())
    assert result["usable"] and result["metadata"]["reasoning_effort"] == "medium"
    assert 'model_reasoning_effort="medium"' in exec_args(log)[0]


def catalog_calls(log):
    return [call for call in calls(log) if call["args"][:2] == ["debug", "models"]]


async def test_bundled_model_never_consults_the_refreshed_catalog(
    git_repo, fake_codex, tmp_path
):
    executable, log = fake_codex
    outcome = await perform(git_repo, compose(git_repo, executable, effort="high"),
                            tmp_path / "runs")
    result = json.loads((outcome.run_dir / "subscription-result.json").read_text())
    report = json.loads((outcome.run_dir / "report.json").read_text())
    for metadata in (result["metadata"], report["panel"][0]["metadata"]):
        assert metadata["model_catalog_source"] == "bundled"
        assert metadata["reasoning_effort"] == "high"
    assert "Model catalog: bundled." in (outcome.run_dir / "report.md").read_text()
    assert [call["args"] for call in catalog_calls(log)] == [["debug", "models", "--bundled"]]
    [dispatched] = [call for call in calls(log) if "exec" in call["args"]]
    assert "gpt-narrow" in dispatched["catalog"]
    assert "gpt-refreshed" not in dispatched["catalog"]


@pytest.mark.parametrize(
    "effort, recorded, source, shown",
    [
        (None, "medium", "catalog_default", "medium (catalog default)"),
        ("xhigh", "xhigh", "configured", "xhigh (configured)"),
    ],
)
async def test_model_only_in_the_refreshed_catalog_runs_with_that_catalog(
    git_repo, fake_codex, tmp_path, effort, recorded, source, shown
):
    executable, log = fake_codex
    composed = compose(git_repo, executable, model="gpt-refreshed", effort=effort)
    outcome = await perform(git_repo, composed, tmp_path / "runs")
    result = json.loads((outcome.run_dir / "subscription-result.json").read_text())
    report = json.loads((outcome.run_dir / "report.json").read_text())
    assert result["status"] == "limited" and result["usable"] and result["candidates"]
    for metadata in (result["metadata"], report["panel"][0]["metadata"]):
        assert metadata["model_catalog_source"] == "refreshed"
        assert metadata["reasoning_effort"] == recorded
        assert metadata["reasoning_effort_source"] == source
    assert f"Reasoning effort: {shown}. Model catalog: refreshed." in (
        outcome.run_dir / "report.md"
    ).read_text()
    bundled, refreshed = catalog_calls(log)
    assert bundled["args"] == ["debug", "models", "--bundled"]
    # The refresh pins the built-in provider and runs under the same allowlisted
    # environment and private directory as every other preflight call.
    assert refreshed["args"] == ["debug", "models", "-c", 'model_provider="openai"']
    assert refreshed["env"] == bundled["env"] and refreshed["cwd"] == bundled["cwd"]
    assert "TOGETHER_API_KEY" not in refreshed["env"]
    assert not Path(refreshed["cwd"]).exists()
    [dispatched] = [call for call in calls(log) if "exec" in call["args"]]
    assert dispatched["catalog"] == ["gpt-test", "gpt-refreshed", "gpt-refreshed-narrow"]
    saved = "".join(p.read_text() for p in outcome.run_dir.iterdir())
    assert "PRIVATE-" not in saved


async def test_refreshed_entry_is_effort_checked_and_ultra_still_refuses(
    git_repo, fake_codex, tmp_path
):
    executable, log = fake_codex
    composed = compose(git_repo, executable, model="gpt-refreshed-narrow", effort="high")
    with pytest.raises(review.ReviewError, match="reasoning effort") as raised:
        await perform(git_repo, composed, tmp_path / "runs")
    assert "refreshed catalog" in str(raised.value) and "PRIVATE" not in str(raised.value)
    assert len(catalog_calls(log)) == 2 and not exec_args(log)
    assert not (tmp_path / "runs").exists()
    with pytest.raises(panel.PanelError, match="delegation"):
        compose(git_repo, executable, model="gpt-refreshed", effort="ultra")


async def test_model_absent_from_both_catalogs_refuses(git_repo, fake_codex, tmp_path):
    executable, log = fake_codex
    composed = compose(git_repo, executable, model="gpt-nowhere")
    with pytest.raises(review.ReviewError, match="absent from the bundled and refreshed"):
        await perform(git_repo, composed, tmp_path / "runs")
    assert len(catalog_calls(log)) == 2 and not exec_args(log)


REFRESHED = json.dumps({"models": [{"slug": "gpt-refreshed",
                                    "supported_reasoning_levels": [{"effort": "low"}]}]})


@pytest.mark.parametrize(
    "output",
    [
        process.Output(1, REFRESHED.encode(), b""),
        process.Output(0, b"PRIVATE not json", b""),
        process.Output(0, REFRESHED.encode()[:-3], b""),
        process.Output(0, b"[]", b""),
        process.Output(0, b'{"models": {"gpt-refreshed": {}}}', b""),
        process.Output(0, b'{"models": ["gpt-refreshed"]}', b""),
        process.Output(0, json.dumps({"models": [{"slug": "gpt-refreshed"}] * 2}).encode(),
                       b""),
        process.ProcessError("CLI output exceeded its byte limit"),
        process.ProcessError("CLI watchdog fired after 30.0s"),
    ],
)
async def test_refreshed_catalog_fails_closed(
    git_repo, fake_codex, tmp_path, monkeypatch, output
):
    executable, log = fake_codex
    execute = process.execute
    bounds = []

    async def substitute(argv, **kwargs):
        if argv[1:3] == ["debug", "models"] and "--bundled" not in argv:
            bounds.append((kwargs["timeout"], kwargs["max_output"]))
            if isinstance(output, Exception):
                raise output
            return output
        return await execute(argv, **kwargs)

    monkeypatch.setattr(process, "execute", substitute)
    composed = compose(git_repo, executable, model="gpt-refreshed")
    with pytest.raises(review.ReviewError) as raised:
        await perform(git_repo, composed, tmp_path / "runs")
    assert "PRIVATE" not in str(raised.value)
    assert bounds == [(codex_runner.CATALOG_TIMEOUT, codex_runner.CATALOG_BYTES)]
    assert not exec_args(log) and not (tmp_path / "runs").exists()


async def test_unsuccessful_bundled_catalog_never_falls_back(
    git_repo, fake_codex, tmp_path, monkeypatch
):
    executable, log = fake_codex
    execute = process.execute

    async def substitute(argv, **kwargs):
        if argv[1:] == ["debug", "models", "--bundled"]:
            return process.Output(1, b'{"models": []}', b"")
        return await execute(argv, **kwargs)

    monkeypatch.setattr(process, "execute", substitute)
    with pytest.raises(review.ReviewError, match="bundled catalog"):
        await perform(git_repo, compose(git_repo, executable, model="gpt-refreshed"),
                      tmp_path / "runs")
    assert not catalog_calls(log) and not exec_args(log)


async def test_doctor_records_the_catalog_that_supplied_the_model(
    git_repo, fake_codex, tmp_path
):
    from test_gateways import native_request

    executable, _ = fake_codex
    checked = await doctor.check(
        wiring.compose(
            git_repo,
            environ={"HOME": str(tmp_path), "TMPDIR": str(tmp_path)},
            flags=settings(executable, model="gpt-refreshed"),
            request=native_request(),
        ),
        run_root=tmp_path / "checks",
    )
    assert checked["status"] == "limited"
    assert checked["reviewers"][0]["metadata"]["model_catalog_source"] == "refreshed"


async def test_recruitment_and_doctor_carry_the_configured_effort(
    git_repo, fake_codex, tmp_path
):
    from test_gateways import native_request
    from test_recruitment import question

    executable, log = fake_codex
    composed = compose(git_repo, executable, effort="xhigh")
    discovery = await perform(git_repo, composed, tmp_path / "runs")
    result = await recruitment.recruit(
        discovery.run_dir,
        question(lens="subscription"),
        settings=composed.settings,
        runners=composed.runners,
    )
    assert result.response["reviewer"]["metadata"]["reasoning_effort"] == "xhigh"
    assert len(exec_args(log)) == 2
    assert all('model_reasoning_effort="xhigh"' in args for args in exec_args(log))
    checked = await doctor.check(
        wiring.compose(
            git_repo,
            environ={"HOME": str(tmp_path), "TMPDIR": str(tmp_path)},
            flags=settings(executable, effort="xhigh"),
            request=native_request(),
        ),
        run_root=tmp_path / "checks",
    )
    assert checked["status"] == "limited"
    assert checked["reviewers"][0]["metadata"]["reasoning_effort"] == "xhigh"
    descriptor = checked["configuration"]["routes"][0]
    assert descriptor["reasoning_effort"] == "xhigh"
    assert descriptor["reasoning_effort_source"] == "configured"
    unset = doctor.describe(compose(git_repo, executable))["configuration"]["routes"][0]
    assert unset["reasoning_effort"] is None
    assert unset["reasoning_effort_source"] == "catalog_default"


@pytest.mark.parametrize("model", ["gpt-test", "gpt-no-match"])
async def test_mixed_capture_provenance_and_limited_result(
    git_repo, fake_codex, tmp_path, model,
):
    executable, log = fake_codex
    (git_repo / "app.py").write_text("def add(a, b):\n    return a - b\n")
    (git_repo / ".env").write_text("synthetic hidden")
    (git_repo / "link.py").symlink_to(git_repo / "app.py")
    (git_repo / "token.py").write_text('token = "' + "sk-" + "a" * 40 + '"\n')
    composed = compose(git_repo, executable, model=model, mixed=True)
    subprocess.run(["git", "add", "token.py"], cwd=git_repo, check=True)
    subprocess.run(["git", "commit", "-qm", "unchanged source"], cwd=git_repo, check=True)
    outcome = await perform(git_repo, composed, tmp_path / "runs")
    report = json.loads((outcome.run_dir / "report.json").read_text())
    row = report["panel"][0]
    assert row["status"] == "limited" and row["source_access"] == "captured_repository_codex"
    assert row["requests"] is None and row["tool_count"] is None
    assert row["metadata"]["permission_denials"] is None and row["reported_model"] == ""
    assert row["effective_limits"]["tool_use_rounds"] is None
    assert report["source_access"] == "mixed" and report["cost"]["subscription_seats"] == 1
    result = json.loads((outcome.run_dir / "subscription-result.json").read_text())
    assert result["usable"] and result["usage"]["prompt_tokens"] == 100
    assert result["usage"]["cost_usd"] is None
    assert result["candidates"][0]["family"] == "openai"
    exits = [1] if model == "gpt-no-match" else []
    assert result["metadata"]["observed_failed_command_exit_codes"] == exits
    assert row["metadata"]["observed_failed_command_exit_codes"] == exits
    assert result["metadata"]["stream_errors"] == []
    assert ("1 nonzero or failed command outcome" in result["diagnostic"]) == bool(exits)
    projection = json.loads((outcome.run_dir / "subscription-source-view.json").read_text())
    token = next(row for row in projection["files"] if row["path"] == "token.py")
    assert token["redactions"] and token["digest"] != token["source_digest"]
    assert provenance.check(outcome.run_dir)[0] == "current"
    for path in outcome.run_dir.iterdir():
        assert stat.S_IMODE(path.stat().st_mode) == 0o600
        assert "PRIVATE-" not in path.read_text() and "private-thread" not in path.read_text()
    assert "always limited" in (outcome.run_dir / "report.md").read_text()
    assert all(not Path(call["cwd"]).exists() for call in calls(log))
    assert all("TOGETHER_API_KEY" not in call["env"] for call in calls(log))


@pytest.mark.parametrize("model", ["gpt-test", "gpt-no-match"])
async def test_recruitment_accepts_limited_answer(git_repo, fake_codex, tmp_path, model):
    from test_recruitment import question

    executable, _ = fake_codex
    composed = compose(git_repo, executable, model=model)
    discovery = await perform(git_repo, composed, tmp_path / "runs")
    result = await recruitment.recruit(
        discovery.run_dir,
        question(lens="subscription"),
        settings=composed.settings,
        runners=composed.runners,
    )
    assert result.response["status"] == "limited" and result.response["usable"]
    assert result.response["answer"]["outcome"] == "unresolved"
    assert result.response["reviewer"]["effective_limits"]["tool_use_rounds"] is None
    assert result.response["cost"]["subscription_cost"] == "unknown"
    retained = json.loads((result.run_dir / "subscription-result.json").read_text())
    assert retained["metadata"]["observed_failed_command_exit_codes"] == (
        [1] if model == "gpt-no-match" else []
    )


@pytest.mark.parametrize(
    "model", ["gpt-bad", "gpt-exit", "gpt-mutate", "gpt-timeout", "gpt-noisy"]
)
async def test_failed_run_retains_artifacts_and_cleans_capture(
    git_repo, fake_codex, tmp_path, model
):
    executable, log = fake_codex
    composed = compose(git_repo, executable, model=model)
    composed.settings["watchdog_seconds"] = 1
    with pytest.raises(run.RunError) as raised:
        await perform(git_repo, composed, tmp_path / "runs")
    folder = raised.value.run_dir
    result = json.loads((folder / "subscription-result.json").read_text())
    assert result["status"] == "failed" and not result["usable"] and not result["candidates"]
    assert not (folder / "report.md").exists()
    assert result["usage"]["prompt_tokens"] == (
        None if model in ("gpt-timeout", "gpt-noisy") else 100
    )
    assert all(not Path(call["cwd"]).exists() for call in calls(log))
    # Gloves Off-authored process bounds keep their cause; other exceptions only a type.
    causes = {
        "gpt-timeout": "CLI watchdog fired after 1.0s",
        "gpt-noisy": "CLI output exceeded its byte limit", "gpt-mutate": "ValueError",
    }
    if model in causes:
        assert result["diagnostic"] == f"Codex investigation failed: {causes[model]}"


async def test_unexpected_exception_text_is_not_retained(
    git_repo, fake_codex, tmp_path, monkeypatch,
):
    def fail(*args, **kwargs):
        raise RuntimeError("PRIVATE-VENDOR-OUTPUT")

    monkeypatch.setattr(codex_events, "parse", fail)
    with pytest.raises(run.RunError) as raised:
        await perform(git_repo, compose(git_repo, fake_codex[0]), tmp_path / "runs")
    result = json.loads((raised.value.run_dir / "subscription-result.json").read_text())
    assert result["diagnostic"] == "Codex investigation failed: RuntimeError"
    assert "PRIVATE" not in json.dumps(result)


@pytest.mark.parametrize("fault", ["unchanged", "before_dispatch", "during_run"])
async def test_executable_replacement_after_preflight_discards_the_run(
    git_repo, fake_codex, tmp_path, monkeypatch, fault
):
    executable, log = fake_codex
    execute = process.execute

    async def replace_after_preflight(argv, **kwargs):
        output = await execute(argv, **kwargs)
        if fault == "before_dispatch" and argv[1:] == ["debug", "models", "--bundled"]:
            # The replacement still works: only the recheck can stop its dispatch.
            executable.write_text(executable.read_text() + "\n# replaced\n")
        return output

    monkeypatch.setattr(process, "execute", replace_after_preflight)
    model = "gpt-swap" if fault == "during_run" else "gpt-test"
    composed = compose(git_repo, executable, model=model)
    if fault == "unchanged":
        outcome = await perform(git_repo, composed, tmp_path / "runs")
        result = json.loads((outcome.run_dir / "subscription-result.json").read_text())
        assert result["status"] == "limited" and result["usable"] and result["candidates"]
        return
    with pytest.raises(run.RunError) as raised:
        await perform(git_repo, composed, tmp_path / "runs")
    result = json.loads((raised.value.run_dir / "subscription-result.json").read_text())
    assert result["status"] == "failed" and not result["usable"] and not result["candidates"]
    dispatched = any("exec" in call["args"] for call in calls(log))
    if fault == "before_dispatch":
        assert not dispatched and result["usage"]["prompt_tokens"] is None
        assert result["diagnostic"] == (
            "Codex investigation failed: executable changed after preflight"
        )
    else:
        # Parsed usage survives; the vendor ran, but under a different program's identity.
        assert dispatched and result["usage"]["prompt_tokens"] == 100
        assert result["diagnostic"] == (
            "Codex investigation failed: executable changed during run"
        )
    assert all(not Path(call["cwd"]).exists() for call in calls(log))


@pytest.mark.parametrize(
    "key", ["OPENAI_API_KEY", "OPENAI_BASE_URL", "CODEX_API_KEY", "CODEX_MODEL"]
)
async def test_auth_overrides_refuse_before_dispatch(git_repo, fake_codex, tmp_path, key):
    executable, log = fake_codex
    with pytest.raises(review.ReviewError, match="overrides"):
        await perform(
            git_repo, compose(git_repo, executable, extra={key: "PRIVATE"}), tmp_path / "runs"
        )
    assert not log.exists() and not (tmp_path / "runs").exists()


def test_exclusions_precede_vendor_and_api_key_lookup(git_repo, fake_codex):
    executable, log = fake_codex
    cfg = settings(executable, mixed=True)
    cfg["drop_families"] = ["openai"]
    result = wiring.compose(
        git_repo,
        environ={"TOGETHER_API_KEY": "not-a-real-key"},
        flags=cfg,
        request=provider([]),
    )
    assert list(result.runners) == ["qwen"] and not log.exists()


async def test_doctor_reduces_mixed_panels_as_limited(git_repo, fake_codex, tmp_path):
    from test_gateways import native_request

    executable, _ = fake_codex
    composed = wiring.compose(
        git_repo,
        environ={
            "HOME": str(tmp_path),
            "TMPDIR": str(tmp_path),
            "TOGETHER_API_KEY": "not-a-real-key",
        },
        flags=settings(executable, mixed=True),
        request=native_request(),
    )
    checked = await doctor.check(composed, run_root=tmp_path / "checks")
    assert checked["status"] == "limited"
    assert checked["reviewers"][0]["structured_completion"] is True
    assert checked["reviewers"][0]["native_read"] is None
    descriptor = checked["configuration"]["routes"][0]
    assert descriptor["max_turns"] is None and descriptor["supported_platform"] == "macOS"


@pytest.fixture
def operator(consenting_operator, git_repo, fake_codex, tmp_path, monkeypatch):
    import tomli_w

    executable, log = fake_codex
    monkeypatch.chdir(git_repo)
    for key in list(os.environ):
        if key.startswith(("GLOVESOFF_", "OPENAI_", "CODEX_", "AZURE_OPENAI_")):
            monkeypatch.delenv(key)
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("TMPDIR", str(tmp_path))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    path = tmp_path / "config/glovesoff/config.toml"
    path.parent.mkdir(parents=True)
    path.write_text(tomli_w.dumps(settings(executable)))
    monkeypatch.setattr(cli, "_request", provider([]))
    monkeypatch.setattr(mcp_server, "_request", provider([]))
    monkeypatch.setattr(mcp_server, "_JOBS", {})
    return git_repo, log


def test_cli_surface_uses_operator_runner(operator):
    repo, log = operator
    result = CliRunner().invoke(cli.app, ["review", "--kind", "code", "--json"])
    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout)["panel"][0]["status"] == "limited"
    assert "subscription CLI account" in result.stderr
    log.unlink()
    (repo / ".glovesoff.toml").write_text('[runners.account]\nexecutable = "/bin/echo"\n')
    refused = CliRunner().invoke(cli.app, ["review", "--kind", "code", "--json"])
    assert refused.exit_code == 2 and not log.exists()


@pytest.mark.parametrize("effort, refusal", [("ultra", "delegation"), ("minimal", "effort")])
async def test_cli_and_mcp_refuse_the_same_effort_before_dispatch(operator, tmp_path, effort,
                                                                 refusal):
    import tomli_w

    repo, log = operator
    path = tmp_path / "config/glovesoff/config.toml"
    runner = {"adapter": "codex", "executable": "/unused/codex", "model": "gpt-test"}
    path.write_text(tomli_w.dumps({
        "panel": ["subscription"], "lenses": {"subscription": {"runner": "account"}},
        "runners": {"account": {**runner, "effort": effort}},
    }))
    refused = CliRunner().invoke(cli.app, ["review", "--kind", "code", "--json"])
    assert refused.exit_code == 2 and refusal in " ".join(refused.output.split())
    async with Client(mcp_server.server) as client:
        got = (await client.call_tool(
            "glovesoff_start_review", {"repo": str(repo), "kind": "code"}
        )).structured_content
    assert "job_id" not in got and refusal in got["error"]
    assert not log.exists()


async def test_mcp_surface_uses_same_composition_and_ignores_project_runner(operator):
    repo, _ = operator
    (repo / ".glovesoff.toml").write_text('[runners.account]\nexecutable = "/bin/echo"\n')
    async with Client(mcp_server.server) as client:
        started = await client.call_tool(
            "glovesoff_start_review", {"repo": str(repo), "kind": "code"}
        )
        data = started.structured_content
        assert data["endpoints"] == [] and data["destinations"] == ["subscription CLI account"]
        async with asyncio.timeout(10):
            while True:
                status = await client.call_tool(
                    "glovesoff_review_status", {"job_id": data["job_id"]}
                )
                if status.structured_content["state"] not in {"pending", "queued", "running"}:
                    break
                await asyncio.sleep(0.01)
        assert status.structured_content["state"] == "complete", status.structured_content
        folder = Path(status.structured_content["run_dir"])
        report = json.loads((folder / "report.json").read_text())
        assert report["panel"][0]["transport"] == "codex_cli"
        assert report["panel"][0]["status"] == "limited"


@pytest.mark.parametrize(
    "stage, output",
    [
        ("version", process.Output(0, b"codex-cli 0.159.0\n", b"")),
        ("auth", process.Output(0, b"API key private", b"")),
        ("catalog", process.Output(0, b'{"models": []}', b"")),
    ],
)
async def test_preflight_fails_closed(
    git_repo, fake_codex, tmp_path, monkeypatch, stage, output
):
    executable, log = fake_codex
    execute = process.execute

    async def substitute(argv, **kwargs):
        selected = {"version": "--version", "auth": "login", "catalog": "debug"}[stage]
        return output if selected in argv else await execute(argv, **kwargs)

    monkeypatch.setattr(process, "execute", substitute)
    with pytest.raises(review.ReviewError):
        await perform(git_repo, compose(git_repo, executable), tmp_path / "runs")
    assert not log.exists() or not any("exec" in call["args"] for call in calls(log))


def print_version(monkeypatch, output):
    """Replace only the `--version` reply; every other call still reaches the fake CLI."""
    execute = process.execute

    async def substitute(argv, **kwargs):
        return output if argv[1:] == ["--version"] else await execute(argv, **kwargs)

    monkeypatch.setattr(process, "execute", substitute)


FLOOR = codex_runner.MINIMUM_VERSION
REFUSAL = re.escape(f"Codex {FLOOR} or later is required")


# 0.99.9 sorts after 0.159.1 as text; only an integer comparison refuses it.
@pytest.mark.parametrize("found", ["0.159.0", "0.99.9", "0.9.200", "0.0.0"])
async def test_version_below_minimum_refuses_before_dispatch(
    git_repo, fake_codex, tmp_path, monkeypatch, found
):
    executable, log = fake_codex
    print_version(monkeypatch, process.Output(0, f"codex-cli {found}\n".encode(), b""))
    with pytest.raises(review.ReviewError, match=REFUSAL) as raised:
        await perform(git_repo, compose(git_repo, executable), tmp_path / "runs")
    assert str(raised.value).endswith(f"found {found}")
    assert not log.exists() and not (tmp_path / "runs").exists()


@pytest.mark.parametrize(
    "output",
    [
        process.Output(0, b"codex-cli 0.160.0-alpha.2\n", b""),
        process.Output(0, b"codex-cli 0.160.0 PRIVATE-BUILD\n", b""),
        process.Output(0, b"PRIVATE codex-cli 0.160.0\n", b""),
        process.Output(0, b"0.160.0\n", b""),
        process.Output(0, b"codex-cli 0.160\n", b""),
        process.Output(0, b"codex-cli 0.0160.0\n", b""),
        process.Output(0, b"codex-cli 0.160.0\n\n", b""),
        process.Output(0, b"", b""),
        process.Output(1, b"codex-cli 0.160.0\n", b""),
    ],
)
async def test_unrecognized_version_refuses_without_quoting_it(
    git_repo, fake_codex, tmp_path, monkeypatch, output
):
    executable, log = fake_codex
    print_version(monkeypatch, output)
    with pytest.raises(review.ReviewError, match=REFUSAL) as raised:
        await perform(git_repo, compose(git_repo, executable), tmp_path / "runs")
    assert "PRIVATE" not in str(raised.value) and "found" not in str(raised.value)
    assert not log.exists() and not (tmp_path / "runs").exists()


# 0.1000.0 sorts before 0.159.1 as text; only an integer comparison accepts it.
@pytest.mark.parametrize(
    "stdout, observed",
    [
        (f"codex-cli {FLOOR}\n".encode(), FLOOR),
        (f"codex-cli {FLOOR}".encode(), FLOOR),
        (b"codex-cli 0.159.2\n", "0.159.2"),
        (b"codex-cli 0.160.0\n", "0.160.0"),
        (b"codex-cli 0.1000.0\n", "0.1000.0"),
        (b"codex-cli 1.0.0\n", "1.0.0"),
    ],
)
async def test_minimum_and_newer_versions_run_and_record_the_observed_version(
    git_repo, fake_codex, tmp_path, monkeypatch, stdout, observed
):
    executable, log = fake_codex
    print_version(monkeypatch, process.Output(0, stdout, b""))
    outcome = await perform(git_repo, compose(git_repo, executable), tmp_path / "runs")
    result = json.loads((outcome.run_dir / "subscription-result.json").read_text())
    report = json.loads((outcome.run_dir / "report.json").read_text())
    assert result["status"] == "limited" and result["usable"]
    for metadata in (result["metadata"], report["panel"][0]["metadata"]):
        assert metadata["cli_version"] == observed
        assert metadata.get("minimum_cli_version") == FLOOR
    assert f"CLI version: {observed} (measured minimum {FLOOR})" in (
        outcome.run_dir / "report.md"
    ).read_text()
    assert any("exec" in call["args"] for call in calls(log))


async def test_recruitment_and_doctor_record_the_observed_version(
    git_repo, fake_codex, tmp_path, monkeypatch
):
    from test_gateways import native_request
    from test_recruitment import question

    executable, _ = fake_codex
    print_version(monkeypatch, process.Output(0, b"codex-cli 0.160.2\n", b""))
    composed = compose(git_repo, executable)
    discovery = await perform(git_repo, composed, tmp_path / "runs")
    result = await recruitment.recruit(
        discovery.run_dir,
        question(lens="subscription"),
        settings=composed.settings,
        runners=composed.runners,
    )
    assert result.response["reviewer"]["metadata"]["cli_version"] == "0.160.2"
    composed = wiring.compose(
        git_repo,
        environ={"HOME": str(tmp_path), "TMPDIR": str(tmp_path)},
        flags=settings(executable),
        request=native_request(),
    )
    checked = await doctor.check(composed, run_root=tmp_path / "checks")
    assert checked["status"] == "limited"
    assert checked["reviewers"][0]["metadata"]["cli_version"] == "0.160.2"
    descriptor = checked["configuration"]["routes"][0]
    assert descriptor.get("minimum_cli_version") == FLOOR
    assert "supported_cli_version" not in descriptor


async def test_cancel_retains_result_and_joins_before_cleanup(git_repo, fake_codex, tmp_path):
    executable, log = fake_codex
    task = asyncio.create_task(
        perform(git_repo, compose(git_repo, executable, model="gpt-hang"), tmp_path / "runs")
    )
    try:
        async with asyncio.timeout(8):
            while not log.exists() or not any("exec" in call["args"] for call in calls(log)):
                await asyncio.sleep(0.01)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        path = next((tmp_path / "runs").glob("*/subscription-result.json"))
        assert json.loads(path.read_text())["status"] == "cancelled"
        assert all(not Path(call["cwd"]).exists() for call in calls(log))
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


@pytest.mark.parametrize("kind,target", [("plan", "plan.md"), ("commit", "HEAD")])
async def test_plan_and_revision_projection_bind_selected_capture(
    git_repo,
    fake_codex,
    tmp_path,
    kind,
    target,
):
    executable, _ = fake_codex
    (git_repo / "plan.md").write_text("# Arithmetic plan\nKeep addition correct.\n")
    composed = compose(git_repo, executable)
    outcome = await review.review(
        git_repo,
        kind=kind,
        target=target,
        settings=composed.settings,
        runners=composed.runners,
        run_root=tmp_path / "runs",
    )
    projection = json.loads((outcome.run_dir / "subscription-source-view.json").read_text())
    report = json.loads((outcome.run_dir / "report.json").read_text())
    assert report["target"]["kind"] == kind
    if kind == "commit":
        assert projection["revision"]["head"] == report["target"]["revision"]["head"]
    else:
        prompt = (outcome.run_dir / "subscription-prompt.md").read_text()
        assert "# Arithmetic plan\nKeep addition correct." in prompt
        record = next(row for row in projection["files"] if row["path"] == "plan.md")
        assert record["source_digest"] == report["target"]["artifact"]["digest"]


async def test_recruitment_reserves_vendor_failure_but_not_oversized_prompt(
    git_repo,
    fake_codex,
    tmp_path,
):
    from test_recruitment import SETTINGS, question, responder

    initial = await review.review(
        git_repo,
        kind="code",
        settings=SETTINGS,
        lens_call=responder({"findings": []}, []),
        run_root=tmp_path / "runs",
    )
    executable, log = fake_codex
    composed = compose(git_repo, executable)
    with pytest.raises(review.ReviewError, match="context"):
        await recruitment.recruit(
            initial.run_dir,
            question(lens="subscription"),
            settings={**composed.settings, "max_context_bytes": 1},
            runners=composed.runners,
        )
    assert not log.exists() and recruitment.status(initial.run_dir)["state"] == "not_started"
    missing = compose(git_repo, tmp_path / "missing-codex")
    with pytest.raises(run.RunError):
        await recruitment.recruit(
            initial.run_dir,
            question(lens="subscription"),
            settings=missing.settings,
            runners=missing.runners,
        )
    state = recruitment.status(initial.run_dir)
    assert state["remaining"] == 1 and state["attempts"][0]["response"]["status"] == "failed"


def test_cli_recruitment_and_doctor_preserve_limited_status(operator, tmp_path):
    from test_recruitment import question

    runner = CliRunner()
    initial = runner.invoke(cli.app, ["review", "--kind", "code", "--json"])
    assert initial.exit_code == 0, initial.output
    parent = next(run.runs_root().iterdir())
    path = tmp_path / "question.json"
    path.write_text(json.dumps(question(lens="subscription")))
    response = runner.invoke(
        cli.app, ["recruit", str(parent), "--request", str(path), "--json"]
    )
    assert response.exit_code == 0, response.output
    assert json.loads(response.stdout)["status"] == "limited"
    check = runner.invoke(cli.app, ["doctor", "subscription", "--json"])
    assert check.exit_code == 0 and json.loads(check.stdout)["status"] == "limited"


async def test_mcp_recruitment_preserves_limited_answer(operator):
    from test_mcp_server import _finish
    from test_recruitment import question

    repo, _ = operator
    async with Client(mcp_server.server) as client:
        started = await client.call_tool(
            "glovesoff_start_review", {"repo": str(repo), "kind": "code"}
        )
        done = await _finish(client, started.structured_content["job_id"])
        request = await client.call_tool(
            "glovesoff_start_recruitment",
            {
                "run_dir": done["run_dir"],
                "request": question(lens="subscription"),
            },
        )
        completed = await _finish(client, request.structured_content["job_id"])
        assert completed["state"] == "complete", completed
        response = json.loads((Path(completed["run_dir"]) / "response.json").read_text())
        assert response["status"] == "limited" and response["answer"]["outcome"] == "unresolved"


async def test_unsupported_platform_is_pure_refusal(
    git_repo, fake_codex, tmp_path, monkeypatch
):
    executable, log = fake_codex
    monkeypatch.setattr(codex_runner.sys, "platform", "linux")
    with pytest.raises(review.ReviewError, match="macOS"):
        await perform(git_repo, compose(git_repo, executable), tmp_path / "runs")
    assert not log.exists()


def test_host_runtime_environment_is_stripped_without_credential_overrides(tmp_path):
    env = {
        "HOME": str(tmp_path),
        "TMPDIR": str(tmp_path),
        "CODEX_THREAD_ID": "private",
        "CODEX_APP_RUNTIME_CLI_PATH": "private",
        "CODEX_INTERNAL_ORIGINATOR_OVERRIDE": "private",
        "CODEX_MCP_PARENT_BINDING": "private",
        "CODEX_TOOL_CALL_ID": "private",
        "CODEX_SANDBOX": "seatbelt",
        "CODEX_VERSION": "0.155.1",
        "TOGETHER_API_KEY": "private",
    }
    assert codex_runner.environment(env) == {"HOME": str(tmp_path), "TMPDIR": str(tmp_path)}


COMPANION = {
    # Claude Code's Codex companion plugin sets these in every session it runs in.
    "CODEX_COMPANION_SESSION_ID": "private-companion-session",
    "CODEX_COMPANION_TRANSCRIPT_PATH": "/private/companion/transcript.jsonl",
}


def test_companion_session_metadata_is_accepted_as_host_runtime(tmp_path):
    env = {"HOME": str(tmp_path), "TMPDIR": str(tmp_path), **COMPANION}
    assert codex_runner.environment(env) == {"HOME": str(tmp_path), "TMPDIR": str(tmp_path)}


# Only the exact-case `CODEX_COMPANION_` namespace is plugin metadata; lookalikes, other
# CODEX_* names and provider or credential settings still refuse.
@pytest.mark.parametrize(
    "name",
    [
        "CODEX_COMPANION",
        "CODEX_COMPANIONX",
        "CODEX_COMPANIONX_SESSION_ID",
        "CODEX_COMPANION-SESSION_ID",
        "codex_companion_session_id",
        "Codex_Companion_Session_Id",
        "CODEX_API_KEY",
        "CODEX_BASE_URL",
        "CODEX_MODEL",
        "codex_thread_id",
        "OPENAI_API_KEY",
        "openai_base_url",
        "AZURE_OPENAI_API_KEY",
        "CHATGPT_BASE_URL",
        "chatgpt_base_url",
    ],
)
def test_overrides_and_companion_lookalikes_still_refuse(tmp_path, name):
    env = {"HOME": str(tmp_path), "TMPDIR": str(tmp_path), **COMPANION, name: "PRIVATE"}
    with pytest.raises(ValueError, match="overrides") as raised:
        codex_runner.environment(env)
    assert "PRIVATE" not in str(raised.value)


async def test_host_runtime_metadata_never_reaches_the_codex_process(
    git_repo, fake_codex, tmp_path
):
    executable, log = fake_codex
    host = {**COMPANION, "CODEX_THREAD_ID": "private-thread", "CODEX_VERSION": "0.155.1"}
    outcome = await perform(
        git_repo, compose(git_repo, executable, extra=host), tmp_path / "runs"
    )
    result = json.loads((outcome.run_dir / "subscription-result.json").read_text())
    assert result["status"] == "limited" and result["usable"]
    invocations = calls(log)
    assert any("exec" in call["args"] for call in invocations)
    for call in invocations:
        assert not set(host) & set(call["env"])
        assert not [name for name in call["env"] if name.upper().startswith("CODEX_")]
