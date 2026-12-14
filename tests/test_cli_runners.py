"""Exercise real CLI processes and production mixed-panel composition without network."""

import asyncio
import json
import os
import signal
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
    config,
    costs,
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
from glovesoff.transport import Usage


@pytest.fixture
def fake_cli(tmp_path):
    executable = tmp_path / "fake-claude"
    log = tmp_path / "invocations.jsonl"
    executable.write_text(
        f"#!{sys.executable}\n"
        + """
import json, os, sys, time
from pathlib import Path
args = sys.argv[1:]
"""
        + f"log = Path({str(log)!r})\n"
        + """
with log.open("a") as file:
    record = {"args": args, "cwd": os.getcwd(), "env": sorted(os.environ)}
    file.write(json.dumps(record) + "\\n")
if args == ["--version"]:
    print("2.1.265 (Claude Code)")
elif args[-2:] == ["auth", "status"]:
    print(json.dumps({"loggedIn": True, "authMethod": "claude.ai", "email": "private-account"}))
else:
    prompt = sys.stdin.read()
    assert "--restricted" in args and "--safe-mode" in args
    assert args[args.index("--permission-mode") + 1] == "dontAsk"
    assert args[args.index("--tools") + 1] == "Read,Glob,Grep" + (
        "" if "GLOVESOFF_WEB_SEARCH=false" in prompt else ",WebSearch")
    assert args[args.index("--allowedTools") + 1] == args[args.index("--tools") + 1]
    assert "WebFetch" not in " ".join(args)
    if "claude-explicit-limit" in args:
        assert args[args.index("--max-turns") + 1] == "17"
    else:
        assert "--max-turns" not in args
    assert "--max-budget-usd" not in args and "--dangerously-skip-permissions" not in args
    assert "list_files" not in prompt and "read_base_file" not in prompt
    assert Path("current/app.py").exists() and Path("base/app.py").exists()
    assert not Path("current/.env").exists()
    assert not Path("current/link.py").exists()
    assert not Path("current/ignored.py").exists()
    assert not Path(".git").exists() and not Path("current/.git").exists()
    model = args[args.index("--model") + 1]
    if model == "claude-startup-error":
        sys.stderr.write("Error: session expired; credential sk-" + "a" * 40 + "\\n")
        sys.exit(7)
    if model == "claude-timeout":
        time.sleep(60)
    if model == "claude-noisy":
        sys.stdout.write("x" * 3000000)
        sys.exit(0)
    if model == "claude-malformed":
        print("not a result")
        sys.exit(0)
    if model == "claude-redaction":
        text = Path("current/token.py").read_text()
        assert "sk-" not in text
    if model == "claude-mutate":
        Path("current/app.py").chmod(0o600)
        Path("current/app.py").write_text("modified evidence")
    finding = {"claim": "Subtraction breaks addition",
               "failure_scenario": "add(2, 1) returns 1",
               "severity": "HIGH", "confidence": "high",
               "anchor": {"kind": "code", "file": "app.py", "start": 1, "end": 2}}
    result = {"type": "result", "subtype": "success", "is_error": False,
              "result": json.dumps({"findings": [finding]}), "num_turns": 2,
              "usage": {"input_tokens": 42, "output_tokens": 19},
              "modelUsage": {model: {}}, "total_cost_usd": 99.0,
              "thinking": "PRIVATE-REASONING-NOT-RETAINED"}
    if "not independent discovery" in prompt:
        result["result"] = json.dumps({"answer": {
            "outcome": "unresolved", "summary": "No deployment caller is supplied.",
            "evidence": [], "counter_evidence": ["app.py is available"],
            "uncertainty": "Need the actual deployment caller to test the host rejection."}})
    if model == "claude-multi":
        result["modelUsage"]["claude-haiku-test"] = {}
    if model == "claude-substituted":
        result["modelUsage"] = {"claude-other": {}}
    if model == "claude-aggregate":
        result.update(num_turns=36, terminal_reason="completed", stop_reason="end_turn")
    if model == "claude-terminal-limit":
        result.update(terminal_reason="max_turns", num_turns=2)
    if model == "claude-error":
        result.update(is_error=True, subtype="error_max_turns")
    if model == "claude-denied":
        result["permission_denials"] = [{"tool_name": "Read",
                                        "tool_input": {"path": "outside"}}]
    print(json.dumps(result))
"""
    )
    executable.chmod(0o700)
    return executable, log


def settings(executable, *, model="claude-test", mixed=False):
    return {
        "panel": ["subscription", "qwen"] if mixed else ["subscription"],
        "runners": {
            "account": {"adapter": "claude", "executable": str(executable), "model": model}
        },
        "lenses": {"subscription": {"runner": "account"}, "qwen": {"model": "Qwen-test"}},
    }


def compose(repo, executable, *, model="claude-test", mixed=False, extra=None):
    return wiring.compose(
        repo,
        environ={
            "HOME": str(repo.parent / "home"),
            "PATH": os.environ["PATH"],
            "TOGETHER_API_KEY": "not-a-real-key",
            **(extra or {}),
        },
        flags=settings(executable, model=model, mixed=mixed),
        request=provider([]),
    )


async def perform(repo, composed, root):
    return await review.review(
        repo, kind="code", settings=composed.settings, runners=composed.runners, run_root=root
    )


@pytest.mark.parametrize("model, expected", [
    ("claude-test", "completed"), ("claude-denied", "limited"),
])
async def test_subscription_recruited_answer_uses_same_restricted_runner(
    git_repo, tmp_path, fake_cli, model, expected,
):
    from test_recruitment import question

    executable, _ = fake_cli
    composed = compose(git_repo, executable, model=model)
    discovery = await perform(git_repo, composed, tmp_path / "runs")
    result = await recruitment.recruit(
        discovery.run_dir, question(lens="subscription"),
        settings=composed.settings, runners=composed.runners,
    )
    assert result.response["status"] == expected
    assert result.response["answer"]["outcome"] == "unresolved"
    assert result.response["reviewer"]["source_access"] == "captured_repository_cli"
    assert result.response["reviewer"]["requests"] is None
    assert result.response["cost"]["subscription_cost"] == "unknown"
    assert result.response["cost"]["metered_total"] is None
    assert result.response["cost"]["subscription_reviewers"] == 1
    assert (result.run_dir / "subscription-source-view.json").exists()
    prompt = (result.run_dir / "subscription-prompt.md").read_text()
    assert "not independent discovery" in prompt
    assert "Read, Glob and Grep" in prompt


async def test_cli_local_size_check_precedes_reservation_but_vendor_preflight_is_retained(
    git_repo, tmp_path, fake_cli,
):
    from test_recruitment import SETTINGS, question, responder

    initial = await review.review(git_repo, kind="code", settings=SETTINGS,
                                  lens_call=responder({"findings": []}, []),
                                  run_root=tmp_path / "runs")
    executable, log = fake_cli
    composed = compose(git_repo, executable)
    with pytest.raises(review.ReviewError, match="context"):
        await recruitment.recruit(
            initial.run_dir, question(lens="subscription"),
            settings={**composed.settings, "max_context_bytes": 1}, runners=composed.runners,
        )
    assert not log.exists()  # not even --version or auth status
    assert recruitment.status(initial.run_dir)["state"] == "not_started"
    missing = compose(git_repo, tmp_path / "unavailable-cli")
    with pytest.raises(run.RunError):
        await recruitment.recruit(initial.run_dir, question(lens="subscription"),
                                  settings=missing.settings, runners=missing.runners)
    state = recruitment.status(initial.run_dir)
    assert state["remaining"] == 1
    assert state["attempts"][0]["response"]["status"] == "failed"


async def test_explicit_claude_turn_limit_survives(git_repo, fake_cli, tmp_path):
    executable, log = fake_cli
    flags = settings(executable, model="claude-explicit-limit")
    flags["runners"]["account"]["max_turns"] = 17
    composed = wiring.compose(
        git_repo, environ={"HOME": str(tmp_path), "PATH": os.environ["PATH"]},
        flags=flags, request=provider([]),
    )
    await perform(git_repo, composed, tmp_path / "runs")
    calls = [json.loads(line)["args"] for line in log.read_text().splitlines()]
    assert any("--max-turns" in args for args in calls)


def test_runner_configuration_switches_modes_without_stale_fields(fake_cli):
    executable, _ = fake_cli
    original = settings(executable)
    merged = config._merge([original, {"lenses": {"subscription": {"model": "Qwen-next"}}}])
    lens = panel.dispatch_plan(merged).lenses[0]
    assert lens.transport == "api" and not lens.runner and lens.model == "Qwen-next"
    switched = config._merge([merged, {"lenses": {"subscription": {"runner": "account"}}}])
    lens = panel.dispatch_plan(switched).lenses[0]
    assert lens.transport == "claude_cli" and lens.family == "anthropic"


def test_cli_panel_needs_no_api_key_and_dropped_cli_never_launches(git_repo, fake_cli):
    executable, log = fake_cli
    value = settings(executable)
    composed = wiring.compose(git_repo, environ={}, flags=value, request=provider([]))
    assert composed.panel[0].max_turns is None
    assert composed.route == {} and composed.urls == ()
    assert not log.exists()
    assert doctor.describe(composed)["configuration"]["routes"][0]["billing"] == "subscription"
    mixed = settings(executable, mixed=True)
    mixed["drop_families"] = ["claude"]
    selected = wiring.compose(
        git_repo,
        environ={"TOGETHER_API_KEY": "not-a-real-key"},
        flags=mixed,
        request=provider([]),
    )
    assert list(selected.runners) == ["qwen"] and not log.exists()


def test_ignored_runner_names_and_swallowed_settings(tmp_path, fake_cli):
    executable, _ = fake_cli
    path = tmp_path / ".glovesoff.toml"
    import tomli_w

    path.write_text(
        tomli_w.dumps({"runners": {"panel": settings(executable)["runners"]["account"]}})
    )
    assert config.load_file(path, ignore=config.ENDPOINT_SETTING_KEYS) == {}
    path.write_text('[runners.foo]\npanel = ["qwen"]\n')
    with pytest.raises(config.ConfigError, match="ABOVE"):
        config.load_file(path, ignore=config.ENDPOINT_SETTING_KEYS)


async def test_mixed_run_preserves_capture_cost_and_cli_result(git_repo, fake_cli, tmp_path):
    executable, log = fake_cli
    (git_repo / "app.py").write_text("def add(a, b):\n    return a - b\n")
    (git_repo / ".env").write_text("secret fixture")
    (git_repo / "link.py").symlink_to(git_repo / "app.py")
    (git_repo / ".gitignore").write_text("ignored.py\n")
    (git_repo / "ignored.py").write_text("unavailable")
    composed = compose(git_repo, executable, mixed=True)
    outcome = await perform(git_repo, composed, tmp_path / "runs")
    report = json.loads((outcome.run_dir / "report.json").read_text())
    assert report["schema_version"] == 4 and report["source_access"] == "mixed"
    row = report["panel"][0]
    assert row["requests"] is None and row["tool_count"] is None and row["agent_turns"] == 2
    assert row["status"] == "completed" and row["billing"] == "subscription"
    assert report["cost"]["subscription_seats"] == 1
    assert outcome.ledger.metered_total() != 99
    assert (outcome.run_dir / "subscription-result.json").exists()
    assert provenance.check(outcome.run_dir)[0] == "current"
    for path in outcome.run_dir.iterdir():
        assert stat.S_IMODE(path.stat().st_mode) == 0o600
        assert "PRIVATE-REASONING" not in path.read_text()
        assert "private-account" not in path.read_text()
    calls = [json.loads(line) for line in log.read_text().splitlines()]
    for call in calls:
        assert "TOGETHER_API_KEY" not in call["env"]
        assert not Path(call["cwd"]).exists()
    (git_repo / "app.py").write_text("changed")
    assert provenance.check(outcome.run_dir)[0] == "stale"


@pytest.mark.parametrize(
    "model",
    ["claude-error", "claude-malformed", "claude-noisy", "claude-timeout", "claude-mutate"],
)
async def test_cli_failure_retains_incomplete_artifacts(git_repo, fake_cli, tmp_path, model):
    executable, log = fake_cli
    composed = compose(git_repo, executable, model=model)
    if model == "claude-timeout":
        composed.settings["watchdog_seconds"] = 1
    with pytest.raises(run.RunError) as raised:
        await perform(git_repo, composed, tmp_path / "runs")
    folder = raised.value.run_dir
    assert folder and (folder / "subscription-result.json").exists()
    assert not (folder / "report.md").exists()
    assert json.loads((folder / "run.json").read_text())["lenses"][0]["status"] == "failed"
    if model == "claude-mutate":
        row = json.loads((folder / "subscription-result.json").read_text())
        assert row["usage"]["prompt_tokens"] == 42
        assert row["candidates"] == []
    assert all(
        not Path(json.loads(line)["cwd"]).exists() for line in log.read_text().splitlines()
    )


async def test_unexpected_cli_error_does_not_cancel_api_peer(
    git_repo, fake_cli, tmp_path, monkeypatch
):
    executable, _ = fake_cli
    execute = process.execute

    async def unexpected(args, **kwargs):
        if "--print" in args:
            raise RuntimeError("unexpected CLI runtime failure")
        return await execute(args, **kwargs)

    monkeypatch.setattr(process, "execute", unexpected)
    outcome = await perform(
        git_repo, compose(git_repo, executable, mixed=True), tmp_path / "runs"
    )
    rows = json.loads((outcome.run_dir / "report.json").read_text())["panel"]
    assert [row["status"] for row in rows] == ["failed", "completed"]
    assert rows[0]["diagnostic"] == "unexpected CLI runtime failure"


async def test_cli_permissions_are_limited_not_clean(git_repo, fake_cli, tmp_path):
    executable, _ = fake_cli
    outcome = await perform(
        git_repo, compose(git_repo, executable, model="claude-denied"), tmp_path / "runs"
    )
    row = json.loads((outcome.run_dir / "report.json").read_text())["panel"][0]
    assert row["status"] == "limited" and row["metadata"]["permission_denials"] == 1


async def test_exact_model_accepts_reported_secondary_models(git_repo, fake_cli, tmp_path):
    executable, _ = fake_cli
    outcome = await perform(
        git_repo, compose(git_repo, executable, model="claude-multi"), tmp_path / "runs"
    )
    row = json.loads((outcome.run_dir / "report.json").read_text())["panel"][0]
    assert len(outcome.candidates) == 1
    assert row["metadata"]["observed_models"] == ["claude-haiku-test", "claude-multi"]
    assert row["assurance"] == "asserted" and row["reported_model"] == ""


async def test_exact_model_still_refuses_a_missing_requested_model(
    git_repo, fake_cli, tmp_path
):
    executable, _ = fake_cli
    with pytest.raises(run.RunError) as raised:
        await perform(
            git_repo, compose(git_repo, executable, model="claude-substituted"),
            tmp_path / "runs",
        )
    row = json.loads((raised.value.run_dir / "subscription-result.json").read_text())
    assert row["termination"] == "model_mismatch" and row["candidates"] == []


async def test_startup_failure_retains_exit_and_redacted_diagnostic(
    git_repo, fake_cli, tmp_path
):
    executable, _ = fake_cli
    with pytest.raises(run.RunError) as raised:
        await perform(
            git_repo, compose(git_repo, executable, model="claude-startup-error"),
            tmp_path / "runs",
        )
    row = json.loads((raised.value.run_dir / "subscription-result.json").read_text())
    assert row["metadata"]["exit_code"] == 7
    assert "session expired" in row["diagnostic"]
    assert "sk-" + "a" * 40 not in json.dumps(row)
    assert "REDACTED" in row["diagnostic"]


@pytest.mark.parametrize("model,status", [
    ("claude-aggregate", "completed"), ("claude-terminal-limit", "limited")
])
async def test_terminal_status_is_not_inferred_from_aggregate_count(
    git_repo, fake_cli, tmp_path, model, status
):
    executable, _ = fake_cli
    outcome = await perform(
        git_repo, compose(git_repo, executable, model=model), tmp_path / "runs"
    )
    row = json.loads((outcome.run_dir / "report.json").read_text())["panel"][0]
    assert row["status"] == status


async def test_cli_redacts_source_projection(git_repo, fake_cli, tmp_path):
    executable, _ = fake_cli
    token = "sk-" + "a" * 40
    (git_repo / "token.py").write_text(f'token = "{token}"\n')
    subprocess.run(["git", "add", "token.py"], cwd=git_repo, check=True)
    subprocess.run(
        ["git", "commit", "-qm", "unchanged source fixture"], cwd=git_repo, check=True
    )
    outcome = await perform(
        git_repo, compose(git_repo, executable, model="claude-redaction"), tmp_path / "runs"
    )
    projection = json.loads((outcome.run_dir / "subscription-source-view.json").read_text())
    row = next(row for row in projection["files"] if row["path"] == "token.py")
    assert row["redactions"] > 0 and row["digest"] != row["source_digest"]


async def test_subscription_override_refuses_before_any_reviewer(git_repo, fake_cli, tmp_path):
    executable, log = fake_cli
    composed = compose(git_repo, executable, mixed=True, extra={"ANTHROPIC_API_KEY": "private"})
    with pytest.raises(review.ReviewError, match="overrides"):
        await perform(git_repo, composed, tmp_path / "runs")
    assert not log.exists() and not (tmp_path / "runs").exists()


def test_config_write_refuses_symlink_without_modifying_target(tmp_path):
    target = tmp_path / "global.toml"
    target.write_text('panel = ["qwen"]\n')
    link = tmp_path / ".glovesoff.toml"
    link.symlink_to(target)
    with pytest.raises(config.ConfigError, match="symlink"):
        config.write_key(link, "lens_token_cap", "123", project=True)
    assert target.read_text() == 'panel = ["qwen"]\n'


def test_subscription_unknown_cost_cannot_certify_ceiling():
    ledger = costs.Ledger()
    ledger.add(costs.RoleUsage("lens", "subscription", "claude-test", Usage(), "subscription"))
    assert ledger.metered_total() is None and ledger.over_ceiling(5) is None


async def test_process_drains_stderr_while_writing_large_input(tmp_path):
    output = await process.execute(
        [
            sys.executable,
            "-c",
            "import sys; sys.stderr.write('e'*100000); data=sys.stdin.read(); print(len(data))",
        ],
        cwd=tmp_path,
        environ={},
        stdin=b"x" * 200_000,
        timeout=5,
    )
    assert output.stdout.strip() == b"200000" and len(output.stderr) == 100_000


async def test_cli_doctor_is_explicit_about_unobservable_reads(git_repo, fake_cli, tmp_path):
    executable, _ = fake_cli
    checked = await doctor.check(compose(git_repo, executable), run_root=tmp_path / "checks")
    assert checked["status"] == "passed"
    # The test established completion through the real runner; opaque tool use is not attested.
    assert "CLI" in checked["scope"]
    assert checked["reviewers"][0]["native_read"] is None


@pytest.fixture
def operator(consenting_operator, git_repo, fake_cli, tmp_path, monkeypatch):
    import tomli_w

    executable, log = fake_cli
    monkeypatch.chdir(git_repo)
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    for key in list(os.environ):
        if (
            key.startswith(("GLOVESOFF_", "ANTHROPIC_", "CLAUDE_CODE_"))
            or key == "TOGETHER_API_KEY"
        ):
            monkeypatch.delenv(key)
    target = tmp_path / "config/glovesoff/config.toml"
    target.parent.mkdir(parents=True)
    target.write_text(tomli_w.dumps(settings(executable)))
    monkeypatch.setattr(cli, "_request", provider([]))
    monkeypatch.setattr(mcp_server, "_request", provider([]))
    monkeypatch.setattr(mcp_server, "_JOBS", {})
    return git_repo, log


def test_cli_surface_runs_subscription_without_api_credentials(operator):
    _, _log = operator
    result = CliRunner().invoke(cli.app, ["review", "--kind", "code", "--json"])
    assert result.exit_code == 0, result.output
    data = json.loads(result.stdout)
    assert data["panel"][0]["transport"] == "claude_cli"
    assert data["cost"]["subscription_cost"] == "unknown"
    assert "subscription CLI account" in result.stderr


@pytest.mark.parametrize("offline", [True, False])
def test_text_doctor_supports_subscription_runner(operator, offline):
    args = ["doctor", "subscription"] + (["--offline"] if offline else [])
    result = CliRunner().invoke(cli.app, args)
    assert result.exit_code == 0, (result.output, result.exception)
    assert "claude-test" in result.output and "account" in result.output
    assert "untested" in result.output if offline else "passed" in result.output


async def test_mcp_surface_runs_same_subscription_panel(operator):
    repo, _log = operator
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
        assert report["panel"][0]["billing"] == "subscription"


def test_project_cannot_replace_operator_runner(operator):
    repo, log = operator
    (repo / ".glovesoff.toml").write_text('[runners.account]\nexecutable = "/bin/echo"\n')
    result = CliRunner().invoke(cli.app, ["review", "--kind", "code", "--json"])
    assert result.exit_code == 2 and not log.exists()


async def test_completed_cli_survives_sibling_cancellation(git_repo, fake_cli, tmp_path):
    executable, _log = fake_cli

    async def wait_forever(*args, **kwargs):
        await asyncio.Future()

    composed = wiring.compose(
        git_repo,
        environ={"TOGETHER_API_KEY": "not-a-real-key"},
        flags=settings(executable, mixed=True),
        request=wait_forever,
    )
    task = asyncio.create_task(perform(git_repo, composed, tmp_path / "runs"))
    try:
        async with asyncio.timeout(8):
            while not list((tmp_path / "runs").glob("*/subscription-result.json")):
                await asyncio.sleep(0.01)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        artifact = next((tmp_path / "runs").glob("*/subscription-result.json"))
        assert json.loads(artifact.read_text())["candidates"][0]["claim_id"]
        assert not (artifact.parent / "report.md").exists()
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


@pytest.mark.parametrize("cancel", [True, False])
async def test_process_terminates_descendants_holding_pipes(tmp_path, cancel):
    pid_file = tmp_path / "child.pid"
    script = (
        "import os,signal,time\nfrom pathlib import Path\npid=os.fork()\n"
        "signal.signal(signal.SIGTERM,signal.SIG_IGN)\n"
        f"marker=Path({str(pid_file)!r})\n"
        "if pid == 0:\n"
        "    while True:\n"
        "        with marker.open('a') as output: output.write('alive\\n')\n"
        "        time.sleep(0.01)\n"
        "else: time.sleep(60)\n"
    )
    task = asyncio.create_task(
        process.execute(
            [sys.executable, "-c", script],
            cwd=tmp_path,
            environ={},
            timeout=0.5,
        )
    )
    try:
        async with asyncio.timeout(5):
            while not pid_file.exists():
                await asyncio.sleep(0.01)
            if cancel:
                task.cancel()
            with pytest.raises(asyncio.CancelledError if cancel else process.ProcessError):
                await task
        size = pid_file.stat().st_size
        await asyncio.sleep(0.05)
        assert pid_file.stat().st_size == size, "descendant survived process-group cleanup"
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


async def test_repeated_cancellation_during_spawn_still_reaps_process(tmp_path, monkeypatch):
    started = asyncio.Event()
    release = asyncio.Event()
    loop = asyncio.get_running_loop()
    spawn = loop.subprocess_exec
    marker = tmp_path / "heartbeat"

    async def delayed_spawn(*args, **kwargs):
        child = await spawn(*args, **kwargs)
        started.set()
        await release.wait()
        return child

    monkeypatch.setattr(loop, "subprocess_exec", delayed_spawn)
    script = (
        "import time\nfrom pathlib import Path\n"
        f"marker=Path({str(marker)!r})\n"
        "while True:\n"
        "    with marker.open('a') as output: output.write('alive\\n')\n"
        "    time.sleep(0.01)\n"
    )
    task = asyncio.create_task(
        process.execute([sys.executable, "-c", script], cwd=tmp_path, environ={})
    )
    try:
        async with asyncio.timeout(5):
            await started.wait()
            while not marker.exists():
                await asyncio.sleep(0.01)
            task.cancel()
            await asyncio.sleep(0)
            task.cancel()
            await asyncio.sleep(0)
            release.set()
            with pytest.raises(asyncio.CancelledError):
                await task
        size = marker.stat().st_size
        await asyncio.sleep(0.05)
        assert marker.stat().st_size == size, "spawn cancellation leaked the process"
    finally:
        release.set()
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


@pytest.mark.parametrize("cancel", [False, True])
async def test_detached_pipe_holder_cannot_block_process_cleanup(tmp_path, cancel):
    marker = tmp_path / "detached.pid"
    script = (
        "import os,time\nfrom pathlib import Path\npid=os.fork()\n"
        "if pid == 0:\n"
        "    os.setsid()\n"
        f"    Path({str(marker)!r}).write_text(str(os.getpid()))\n"
        "time.sleep(60)\n"
    )
    task = asyncio.create_task(
        process.execute([sys.executable, "-c", script], cwd=tmp_path,
                        environ={}, timeout=0.3)
    )
    try:
        async with asyncio.timeout(5):
            while not marker.exists():
                await asyncio.sleep(0.01)
        if cancel:
            task.cancel()
        done, _ = await asyncio.wait({task}, timeout=1.5)
        assert done, "detached pipe holder kept process cleanup pending"
        with pytest.raises(asyncio.CancelledError if cancel else process.ProcessError):
            await task
    finally:
        # The runner promises process-group termination, not an OS sandbox. This
        # deliberately escaped child belongs to the test and must always be removed.
        if marker.exists():
            os.kill(int(marker.read_text()), signal.SIGKILL)
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


def test_a_model_the_installed_claude_code_lacks_is_refused_before_sending(
        fake_cli, monkeypatch):
    executable, log = fake_cli
    from glovesoff import claude_runner
    from glovesoff.registry import Lens

    lens = Lens("r", "claude_cli", "claude-opus-5-6", "full", "adversarial",
                executable=str(executable))
    selected = claude_runner.ClaudeRunner(lens, {"HOME": str(executable.parent)})
    monkeypatch.setattr(selected, "validate_account", lambda task: None)
    with pytest.raises(ValueError, match=r"2\.1\.354.*2\.1\.265.*claude update"):
        asyncio.run(selected.preflight_account(None))
    calls = [json.loads(line)["args"] for line in log.read_text().splitlines()]
    assert calls == [["--version"]]
