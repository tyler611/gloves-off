"""Production AGY dispatch with fake CLI processes; native isolation tested separately."""

import asyncio
import json
import re
import sys
from pathlib import Path

import pytest
from _provider import provider
from mcp.client import Client
from typer.testing import CliRunner

from glovesoff import (
    agy_events,
    agy_isolation,
    cli,
    config,
    doctor,
    mcp_server,
    panel,
    process,
    recruitment,
    review,
    run,
    wiring,
)


@pytest.fixture
def fake_agy(tmp_path, monkeypatch):
    executable = tmp_path / "fake-agy"
    log = tmp_path / "calls.jsonl"
    mode = tmp_path / "mode"
    mode.write_text("ok")
    auth_home = tmp_path / "account"
    auth_path = auth_home / agy_isolation.AUTH_RELATIVE
    auth_path.parent.mkdir(parents=True, mode=0o700)
    auth_path.write_text("SYNTHETIC-CREDENTIAL")
    auth_path.chmod(0o600)
    executable.write_text(
        f"#!{sys.executable}\n"
        + f"LOG={str(log)!r}\nMODE={str(mode)!r}\n"
        + f"VERSION={agy_isolation.MINIMUM_VERSION!r}\n"
        + """
import json,os,sys,time
from pathlib import Path
args=sys.argv[1:]
mode=Path(MODE).read_text()
with open(LOG,'a') as f:
    f.write(json.dumps({'args':args,'cwd':os.getcwd(),'env':sorted(os.environ)})+'\\n')
if args==['--version']:
    print('1.2.3' if mode=='version' else VERSION);sys.exit()
assert args[args.index('--add-dir')+1] == os.getcwd()
assert args[args.index('--agent')+1] == 'glovesoff-reviewer'
requested=args[args.index('--model')+1]
assert '--disable-slash-commands' in args
assert '--print' not in args and '--dangerously-skip-permissions' not in args
assert not any(k.endswith('API_KEY') for k in os.environ)
message=json.loads(sys.stdin.read())
assert message['event']=='user'
prompt=message['message']['content']
assert 'Use read_file with absolute paths' in prompt
assert not Path('.git').exists() and Path('current/app.py').exists()
assert not Path('current/.env').exists()
home=Path(os.environ['HOME'])
settings=json.loads((home/'.gemini/antigravity-cli/settings.json').read_text())
assert settings['useG1Credits'] is False
assert settings['agentMode'] == ''  # Default mode, not 1.5.7+ headless Auto.
assert 'command(*)' in settings['permissions']['deny']
assert '--json-schema' not in args  # No vendor schema-repair turns.
if mode=='hang':time.sleep(30)
if mode=='noisy':print('x'*3000000);sys.exit()
if mode=='mutate':
    Path('current/app.py').chmod(0o600);Path('current/app.py').write_text('changed')
if mode=='auth_mutate':
    (home/'.gemini/antigravity-cli/antigravity-oauth-token').write_text('changed')
finding={'claim':'Subtraction breaks addition','failure_scenario':'add(2,1) returns 1',
         'severity':'HIGH','confidence':'high','anchor':{'kind':'code','file':'app.py','start':1,'end':2}}
final={'findings':[finding]}
if 'not independent discovery' in prompt:
    final={'answer':{'outcome':'unresolved','summary':'Caller unavailable','evidence':[],
        'counter_evidence':['app.py exists'],'uncertainty':'Need caller'}}
    assert 'Return ONLY this JSON object' in prompt
reported='gemini-substituted' if mode=='swap_model' else requested
rows=[{'event':'init','conversation_id':'fixture','init':{'cwd':os.getcwd(),
       'model':reported,'agent':'glovesoff-reviewer','permission_mode':'request-review',
       'tools':['read_file','run_command']}},
      {'event':'step_update','step_update':{'conversation_id':'fixture','step_index':0,
       'state':'DONE','step_type':'user_input'}},
      {'event':'step_update','step_update':{'conversation_id':'fixture','step_index':1,
       'state':'DONE','step_type':'agent_response','text_delta':'PRIVATE-REASONING'}},
      {'event':'step_update','step_update':{'conversation_id':'fixture','step_index':2,
       'state':'DONE','step_type':'tool','tool_name':'read_file','tool_info':{'name':'read_file',
       'parameters':{'Path':str(Path('current/app.py').resolve())},
       'output':'2 lines, 31 bytes'}}},
      {'event':'result','result':{'conversation_id':'fixture','status':'SUCCESS',
       'response':json.dumps(final),'num_turns':1,'usage':{'input_tokens':100,'output_tokens':12,
       'thinking_tokens':3,'cache_read_tokens':0,'total_tokens':112}}}]
if mode=='expired':
    rows[-1]['result'].update(status='ERROR',error='PRIVATE-AUTH-ERROR',response='')
if mode=='bad':rows[-1]['result']['response']='invalid final'
if mode=='missing':rows.pop()
if mode=='denied':rows[-2]['step_update']['tool_info']['error']={'message':'PRIVATE-ERROR'}
if mode=='retired_tool':
    rows[-2]['step_update']['tool_name']='view_file'
    rows[-2]['step_update']['tool_info']['name']='view_file'
if mode=='headless_denial':
    rows[-2]['step_update']['tool_info']={'name':'read_file','parameters':{'Path':'/private/x'}}
    rows[-1]['result'].update(response='',denied_actions=[{'action':'read_file'}])
if mode=='fenced':rows[-1]['result']['response']='```json\\n'+json.dumps(final)+'\\n```'
for row in rows:print(json.dumps(row))
if mode=='exit':sys.exit(7)
"""
    )
    executable.chmod(0o700)
    original_execute = process.execute

    async def fake_boundary(argv, **kwargs):
        assert argv[:2] == ["/usr/bin/sandbox-exec", "-f"]
        policy = Path(argv[2]).read_text()
        assert "(deny process-exec" in policy and "(deny file-read*" in policy
        return await original_execute(argv[3:], **kwargs)

    # Only the fake interpreter bypasses native enforcement. Real binary tests use
    # sandbox-exec unchanged and external network denied.
    monkeypatch.setattr(process, "execute", fake_boundary)
    monkeypatch.setattr(agy_isolation, "supported_platform", lambda: True)
    return executable, log, mode, auth_home


def settings(executable, model=agy_isolation.MEASURED_MODEL):
    return {
        "panel": ["agy"],
        "runners": {
            "account": {
                "adapter": "agy",
                "executable": str(executable),
                "model": model,
            }
        },
        "lenses": {"agy": {"runner": "account"}},
    }


def compose(repo, fixture, extra=None, model=agy_isolation.MEASURED_MODEL):
    executable, _, _, home = fixture
    return wiring.compose(
        repo,
        flags=settings(executable, model),
        request=provider([]),
        environ={"HOME": str(home), "TMPDIR": str(home.parent), **(extra or {})},
    )


async def perform(repo, composed, root):
    return await review.review(
        repo, kind="code", settings=composed.settings, runners=composed.runners, run_root=root
    )


@pytest.mark.parametrize("mode", ["ok", "fenced"])
async def test_discovery_recruitment_and_private_retention(git_repo, fake_agy, tmp_path, mode):
    from test_recruitment import question

    fake_agy[2].write_text(mode)
    composed = compose(git_repo, fake_agy)
    outcome = await perform(git_repo, composed, tmp_path / "runs")
    row = json.loads((outcome.run_dir / "agy-result.json").read_text())
    assert row["status"] == "limited" and row["usable"]
    assert row["family"] == "gemini" and row["transport"] == "agy_cli"
    assert row["endpoint"] == ""
    assert row["requests"] is None and row["tool_count"] is None
    assert row["usage"]["cost_usd"] is None
    assert row["metadata"]["observed_reads"] == ["current/app.py"]
    result = await recruitment.recruit(
        outcome.run_dir,
        question(lens="agy"),
        settings=composed.settings,
        runners=composed.runners,
    )
    assert result.response["status"] == "limited" and result.response["usable"]
    assert result.response["answer"]["outcome"] == "unresolved"
    saved = "".join(p.read_text() for p in (tmp_path / "runs").rglob("*") if p.is_file())
    assert "PRIVATE-REASONING" not in saved and "SYNTHETIC-CREDENTIAL" not in saved
    calls = [json.loads(line) for line in fake_agy[1].read_text().splitlines()]
    assert all(not Path(call["cwd"]).exists() for call in calls)


@pytest.mark.parametrize(
    "mode", ["expired", "bad", "missing", "exit", "mutate", "auth_mutate", "hang", "noisy"]
)
async def test_failures_retained_and_cleaned(git_repo, fake_agy, tmp_path, mode):
    fake_agy[2].write_text(mode)
    composed = compose(git_repo, fake_agy)
    # Only the hang case measures the watchdog. Give the other fake processes
    # time to start and actually reach the failure their assertions exercise.
    composed.settings["watchdog_seconds"] = 0.2 if mode == "hang" else 15
    with pytest.raises(run.RunError) as raised:
        await perform(git_repo, composed, tmp_path / "runs")
    result = json.loads((raised.value.run_dir / "agy-result.json").read_text())
    assert result["status"] == "failed" and not result["usable"]
    assert not result["candidates"] and "PRIVATE" not in json.dumps(result)
    assert not list(tmp_path.glob("glovesoff-agy-*"))
    expected = {
        "expired": "vendor_stream", "bad": "final_validation", "missing": "vendor_stream",
        "exit": "vendor_stream", "mutate": "post_call_projection",
        "auth_mutate": "post_call_identity", "hang": "vendor_process",
        "noisy": "vendor_process",
    }
    assert result["metadata"]["failure_stage"] == expected[mode]
    if mode in ("mutate", "auth_mutate", "bad"):
        assert result["usage"]["completion_tokens"] == 12
    # Gloves Off-authored process bounds keep their cause; other exceptions only a type.
    causes = {
        "hang": "CLI watchdog fired after 0.2s", "noisy": "CLI output exceeded its byte limit",
        "bad": "JSONDecodeError", "mutate": "ValueError", "auth_mutate": "ValueError",
    }
    if mode in causes:
        assert result["diagnostic"] == (
            f"AGY investigation failed at {expected[mode]}: {causes[mode]}"
        )


async def test_unexpected_exception_text_is_not_retained(
    git_repo, fake_agy, tmp_path, monkeypatch,
):
    def fail(*args, **kwargs):
        raise RuntimeError("PRIVATE-VENDOR-OUTPUT")

    monkeypatch.setattr(agy_events, "parse", fail)
    with pytest.raises(run.RunError) as raised:
        await perform(git_repo, compose(git_repo, fake_agy), tmp_path / "runs")
    result = json.loads((raised.value.run_dir / "agy-result.json").read_text())
    assert result["diagnostic"] == "AGY investigation failed at event_parse: RuntimeError"
    assert "PRIVATE" not in json.dumps(result)


@pytest.mark.parametrize("parent", ["home", "credential_parent"])
async def test_unrelated_directory_activity_keeps_valid_final(git_repo, fake_agy, tmp_path,
                                                              monkeypatch, parent):
    execute = process.execute
    auth = fake_agy[3] / agy_isolation.AUTH_RELATIVE
    before = auth.stat()

    async def churn(argv, **kwargs):
        result = await execute(argv, **kwargs)
        if argv[-1] != "--version":
            directory = fake_agy[3] if parent == "home" else auth.parent
            (directory / "unrelated-entry").write_text("unrelated activity")
        return result

    monkeypatch.setattr(process, "execute", churn)
    outcome = await perform(git_repo, compose(git_repo, fake_agy), tmp_path / "runs")
    row = json.loads((outcome.run_dir / "agy-result.json").read_text())
    assert auth.stat() == before
    assert row["status"] == "limited" and row["usable"] and row["candidates"]
    assert row["usage"]["completion_tokens"] == 12
    assert "failure_stage" not in row["metadata"]


@pytest.mark.parametrize("fault", ["replace_leaf", "replace_ancestor", "unsafe_ancestor",
                                  "symlink_ancestor", "executable", "same_size_leaf"])
async def test_real_identity_drift_still_discards_final_and_retains_usage(
    git_repo, fake_agy, tmp_path, monkeypatch, fault,
):
    execute = process.execute
    auth = fake_agy[3] / agy_isolation.AUTH_RELATIVE

    async def drift(argv, **kwargs):
        result = await execute(argv, **kwargs)
        if argv[-1] != "--version":
            if fault == "replace_leaf":
                auth.rename(auth.with_name("old-token"))
                auth.write_text("SYNTHETIC-CREDENTIAL")
                auth.chmod(0o600)
            elif fault in ("replace_ancestor", "symlink_ancestor"):
                parent = auth.parent
                moved = parent.with_name("old-parent")
                parent.rename(moved)
                if fault == "symlink_ancestor":
                    parent.symlink_to(moved, target_is_directory=True)
                else:
                    parent.mkdir(mode=0o700)
                    (moved / auth.name).rename(auth)
            elif fault == "unsafe_ancestor":
                auth.parent.chmod(0o777)
            elif fault == "executable":
                fake_agy[0].write_text("changed executable")
            else:
                auth.write_text("X" * auth.stat().st_size)
        return result

    monkeypatch.setattr(process, "execute", drift)
    with pytest.raises(run.RunError) as raised:
        await perform(git_repo, compose(git_repo, fake_agy), tmp_path / "runs")
    row = json.loads((raised.value.run_dir / "agy-result.json").read_text())
    assert not row["usable"] and not row["candidates"]
    assert row["metadata"]["failure_stage"] == "post_call_identity"
    assert row["usage"]["completion_tokens"] == 12


async def test_tool_error_keeps_usable_limited_evidence(git_repo, fake_agy, tmp_path):
    fake_agy[2].write_text("denied")
    result = await perform(git_repo, compose(git_repo, fake_agy), tmp_path / "runs")
    row = json.loads((result.run_dir / "agy-result.json").read_text())
    assert row["usable"] and row["status"] == "limited"
    assert row["metadata"]["observed_tool_errors"] == 1
    assert row["metadata"]["observed_reads"] == []
    assert row["metadata"]["observed_denied_actions"] == 0
    assert row["metadata"]["unexpected_tools"] == []


async def test_retired_tool_fails_and_is_named(git_repo, fake_agy, tmp_path):
    # The 2026-11-17 failure: a tool step outside the measured set fails the run. The
    # bounded tool identifier is now retained so the vendor change can be identified.
    fake_agy[2].write_text("retired_tool")
    with pytest.raises(run.RunError) as raised:
        await perform(git_repo, compose(git_repo, fake_agy), tmp_path / "runs")
    row = json.loads((raised.value.run_dir / "agy-result.json").read_text())
    assert not row["usable"] and row["metadata"]["failure_stage"] == "vendor_stream"
    assert row["metadata"]["stream_errors"] == ["unexpected_tool"]
    assert row["metadata"]["unexpected_tools"] == ["view_file"]


async def test_headless_denial_fails_and_is_counted(git_repo, fake_agy, tmp_path):
    fake_agy[2].write_text("headless_denial")
    with pytest.raises(run.RunError) as raised:
        await perform(git_repo, compose(git_repo, fake_agy), tmp_path / "runs")
    row = json.loads((raised.value.run_dir / "agy-result.json").read_text())
    assert not row["usable"] and row["metadata"]["observed_denied_actions"] == 1
    assert {"missing_final", "outside_source_read"} <= set(row["metadata"]["stream_errors"])


@pytest.mark.parametrize("mode", ["ok", "mutate"])
async def test_safe_log_diagnostics_survive_cleanup_and_later_failure(
    git_repo, fake_agy, tmp_path, monkeypatch, mode,
):
    execute = process.execute
    fake_agy[2].write_text(mode)
    log_paths = []

    async def with_log(argv, **kwargs):
        output = await execute(argv, **kwargs)
        if argv[-1] != "--version":
            log = Path(kwargs["environ"]["HOME"]) / "vendor.log"
            log.write_text("E0914 13:50:34.123456 1 api.go:1] Error 429, Message: "
                           "quota PRIVATE-VENDOR-DETAIL\n")
            log_paths.append(log)
        return output

    monkeypatch.setattr(process, "execute", with_log)
    if mode == "mutate":
        with pytest.raises(run.RunError) as raised:
            await perform(git_repo, compose(git_repo, fake_agy), tmp_path / "runs")
        root = raised.value.run_dir
    else:
        root = (await perform(git_repo, compose(git_repo, fake_agy), tmp_path / "runs")).run_dir
    row = json.loads((root / "agy-result.json").read_text())
    assert row["metadata"]["vendor_log"]["http_statuses"] == [429]
    assert row["metadata"]["vendor_log"]["codes"] == ["quota"]
    assert row["metadata"]["vendor_terminal_status"] == "SUCCESS"
    assert row["metadata"]["observed_error_steps"] == 0
    assert row["usage"]["completion_tokens"] == 12
    assert row["usable"] == (mode == "ok")
    assert log_paths and all(not path.exists() for path in log_paths)
    assert "PRIVATE-VENDOR-DETAIL" not in json.dumps(row)


@pytest.mark.parametrize("fault", ["version", "auth_missing", "auth_mode", "override"])
async def test_preflight_refuses_before_dispatch(git_repo, fake_agy, tmp_path, fault):
    extra = {}
    if fault == "version":
        fake_agy[2].write_text(fault)
    elif fault == "auth_missing":
        (fake_agy[3] / agy_isolation.AUTH_RELATIVE).unlink()
    elif fault == "auth_mode":
        (fake_agy[3] / agy_isolation.AUTH_RELATIVE).chmod(0o644)
    else:
        extra = {"GEMINI_API_KEY": "unexpected"}
    with pytest.raises(review.ReviewError):
        await perform(git_repo, compose(git_repo, fake_agy, extra), tmp_path / "runs")
    assert not (tmp_path / "runs").exists()
    if fake_agy[1].exists():
        assert len(fake_agy[1].read_text().splitlines()) == 1


def print_version(monkeypatch, output):
    """Replace only the `--version` reply; every other call still reaches the fake CLI."""
    execute = process.execute

    async def substitute(argv, **kwargs):
        return output if argv[-1] == "--version" else await execute(argv, **kwargs)

    monkeypatch.setattr(process, "execute", substitute)


FLOOR = agy_isolation.MINIMUM_VERSION
REFUSAL = re.escape(f"AGY {FLOOR} or later is required")


# 1.5.9 sorts after 1.5.12 as text; only an integer comparison refuses it.
@pytest.mark.parametrize(
    "found", ["1.5.11", "1.5.9", "1.5.10", "1.4.99", "1.2.11", "1.2.3", "0.9.0"]
)
async def test_version_below_minimum_refuses_before_dispatch(
    git_repo, fake_agy, tmp_path, monkeypatch, found
):
    print_version(monkeypatch, process.Output(0, f"{found}\n".encode(), b""))
    with pytest.raises(review.ReviewError, match=REFUSAL) as raised:
        await perform(git_repo, compose(git_repo, fake_agy), tmp_path / "runs")
    assert str(raised.value).endswith(f"found {found}")
    assert not fake_agy[1].exists() and not (tmp_path / "runs").exists()


@pytest.mark.parametrize(
    "output",
    [
        process.Output(0, b"1.5.13-beta.1\n", b""),
        process.Output(0, b"1.5.13 PRIVATE-BUILD\n", b""),
        process.Output(0, b"agy PRIVATE 1.5.13\n", b""),
        process.Output(0, b" 1.5.13\n", b""),
        process.Output(0, b"1.2\n", b""),
        process.Output(0, b"1.05.13\n", b""),
        process.Output(0, b"", b""),
        process.Output(2, b"1.5.13\n", b""),
    ],
)
async def test_unrecognized_version_refuses_without_quoting_it(
    git_repo, fake_agy, tmp_path, monkeypatch, output
):
    print_version(monkeypatch, output)
    with pytest.raises(review.ReviewError, match=REFUSAL) as raised:
        await perform(git_repo, compose(git_repo, fake_agy), tmp_path / "runs")
    assert "PRIVATE" not in str(raised.value) and "found" not in str(raised.value)
    assert not fake_agy[1].exists() and not (tmp_path / "runs").exists()


# 1.10.0 sorts before 1.5.12 as text; only an integer comparison accepts it.
@pytest.mark.parametrize(
    "stdout, observed",
    [
        (f"{FLOOR}\n".encode(), FLOOR),
        (FLOOR.encode(), FLOOR),
        (b"1.5.13\n", "1.5.13"),
        (b"1.6.0\n", "1.6.0"),
        (b"1.10.0\n", "1.10.0"),
        (b"2.0.0\n", "2.0.0"),
    ],
)
async def test_minimum_and_newer_versions_run_and_record_the_observed_version(
    git_repo, fake_agy, tmp_path, monkeypatch, stdout, observed
):
    from test_recruitment import question

    print_version(monkeypatch, process.Output(0, stdout, b""))
    composed = compose(git_repo, fake_agy)
    outcome = await perform(git_repo, composed, tmp_path / "runs")
    result = json.loads((outcome.run_dir / "agy-result.json").read_text())
    report = json.loads((outcome.run_dir / "report.json").read_text())
    assert result["status"] == "limited" and result["usable"]
    for metadata in (result["metadata"], report["panel"][0]["metadata"]):
        assert metadata["cli_version"] == observed
        assert metadata.get("minimum_cli_version") == FLOOR
    assert f"CLI version: {observed} (measured minimum {FLOOR})" in (
        outcome.run_dir / "report.md"
    ).read_text()
    followup = await recruitment.recruit(
        outcome.run_dir,
        question(lens="agy"),
        settings=composed.settings,
        runners=composed.runners,
    )
    assert followup.response["reviewer"]["metadata"]["cli_version"] == observed


async def test_doctor_reports_minimum_and_observed_versions(
    git_repo, fake_agy, tmp_path, monkeypatch
):
    print_version(monkeypatch, process.Output(0, b"1.6.0\n", b""))
    checked = await doctor.check(compose(git_repo, fake_agy), run_root=tmp_path / "checks")
    assert checked["status"] == "limited", checked
    assert checked["reviewers"][0]["metadata"]["cli_version"] == "1.6.0"
    descriptor = checked["configuration"]["routes"][0]
    assert descriptor.get("minimum_cli_version") == FLOOR
    assert "supported_cli_version" not in descriptor


def test_config_limits_selection_and_doctor(git_repo, fake_agy):
    spec = settings(fake_agy[0])
    lens = panel.resolve_panel(spec)[0]
    assert lens.max_turns is None and lens.sight == "captured_repository_agy"
    # Any explicit Gemini ID is the operator's choice; other families and flag-shaped,
    # empty or padded values still refuse, as does a round limit.
    for model in ("gemini-latest", "gemini-3.5-flash", "gemini-3.1-pro-high"):
        config.check_runner_spec("account", {**spec["runners"]["account"], "model": model})
    for change, refusal in (
        ({"max_turns": 12}, "max_turns"),
        ({"model": "claude-fable-5-1"}, "Gemini"),
        ({"model": "gpt-6-astra"}, "Gemini"),
        ({"model": "--gemini-3.5-flash"}, "Gemini"),
        ({"model": "google/gemini-3.5-flash"}, "Gemini"),
        ({"model": "gemini 3.5"}, "Gemini"),
        ({"model": ""}, "nonempty"),
        ({"model": " gemini-3.5-flash"}, "unpadded"),
    ):
        with pytest.raises(config.ConfigError, match=refusal):
            config.check_runner_spec("account", {**spec["runners"]["account"], **change})
    description = doctor.describe(compose(git_repo, fake_agy))
    route = description["configuration"]["routes"][0]
    assert route["completion_status"] == "limited"
    assert route["model"] == agy_isolation.MEASURED_MODEL
    assert route["measured_model"] == agy_isolation.MEASURED_MODEL
    other = doctor.describe(compose(git_repo, fake_agy, model="gemini-3.5-flash"))
    assert other["configuration"]["routes"][0]["model"] == "gemini-3.5-flash"
    assert other["configuration"]["routes"][0]["measured_model"] == (
        agy_isolation.MEASURED_MODEL
    )


UNMEASURED = "gemini-3.5-flash"


async def test_configured_unmeasured_model_is_requested_and_checked(
    git_repo, fake_agy, tmp_path
):
    from test_recruitment import question

    composed = compose(git_repo, fake_agy, model=UNMEASURED)
    outcome = await perform(git_repo, composed, tmp_path / "runs")
    row = json.loads((outcome.run_dir / "agy-result.json").read_text())
    assert row["status"] == "limited" and row["usable"] and row["candidates"]
    assert row["model"] == UNMEASURED and row["family"] == "gemini"
    assert row["metadata"]["measured_model"] == agy_isolation.MEASURED_MODEL
    assert row["metadata"]["stream_errors"] == []
    assert (
        f"Requested model {UNMEASURED} is unmeasured; native controls measured "
        f"{agy_isolation.MEASURED_MODEL}."
    ) in (outcome.run_dir / "report.md").read_text()
    followup = await recruitment.recruit(
        outcome.run_dir,
        question(lens="agy"),
        settings=composed.settings,
        runners=composed.runners,
    )
    assert followup.response["status"] == "limited" and followup.response["usable"]
    dispatched = [
        json.loads(line)["args"] for line in fake_agy[1].read_text().splitlines()
    ]
    dispatched = [args for args in dispatched if "--model" in args]
    assert len(dispatched) == 2
    assert all(args[args.index("--model") + 1] == UNMEASURED for args in dispatched)


async def test_measured_model_report_has_no_unmeasured_line(git_repo, fake_agy, tmp_path):
    outcome = await perform(git_repo, compose(git_repo, fake_agy), tmp_path / "runs")
    assert "unmeasured" not in (outcome.run_dir / "report.md").read_text()


@pytest.mark.parametrize("model", [agy_isolation.MEASURED_MODEL, UNMEASURED])
async def test_cli_reporting_another_model_fails_closed(git_repo, fake_agy, tmp_path, model):
    fake_agy[2].write_text("swap_model")
    with pytest.raises(run.RunError) as raised:
        await perform(git_repo, compose(git_repo, fake_agy, model=model), tmp_path / "runs")
    row = json.loads((raised.value.run_dir / "agy-result.json").read_text())
    assert row["status"] == "failed" and not row["usable"] and not row["candidates"]
    assert "init_mismatch" in row["metadata"]["stream_errors"]
    assert row["metadata"]["failure_stage"] == "vendor_stream"
    assert row["model"] == model


@pytest.fixture
def operator(consenting_operator, git_repo, fake_agy, tmp_path, monkeypatch):
    import tomli_w

    # The CLI reads the operator panel before composing a review.
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    target = tmp_path / "config/glovesoff/config.toml"
    target.parent.mkdir(parents=True)
    target.write_text(tomli_w.dumps(settings(fake_agy[0])))
    composed = compose(git_repo, fake_agy)
    monkeypatch.setattr(wiring, "compose", lambda *a, **kw: composed)
    monkeypatch.setattr(run, "runs_root", lambda: tmp_path / "runs")
    monkeypatch.setattr(run, "_state_root", lambda: tmp_path / "state")
    monkeypatch.chdir(git_repo)
    return git_repo, composed


def test_cli_discovery_doctor_and_recruitment(operator, tmp_path):
    from test_recruitment import question

    runner = CliRunner()
    initial = runner.invoke(cli.app, ["review", "--kind", "code", "--json"])
    assert initial.exit_code == 0, initial.output
    parent = next(run.runs_root().iterdir())
    path = tmp_path / "question.json"
    path.write_text(json.dumps(question(lens="agy")))
    response = runner.invoke(
        cli.app, ["recruit", str(parent), "--request", str(path), "--json"]
    )
    assert response.exit_code == 0, response.output
    assert json.loads(response.stdout)["status"] == "limited"
    checked = runner.invoke(cli.app, ["doctor", "agy", "--json"])
    assert checked.exit_code == 0, checked.output
    assert json.loads(checked.stdout)["status"] == "limited"


async def test_mcp_discovery_and_recruitment(operator):
    from test_mcp_server import _finish
    from test_recruitment import question

    repo, _ = operator
    async with Client(mcp_server.server) as client:
        start = await client.call_tool(
            "glovesoff_start_review", {"repo": str(repo), "kind": "code"}
        )
        complete = await _finish(client, start.structured_content["job_id"])
        parent = complete["run_dir"]
        response = await client.call_tool(
            "glovesoff_start_recruitment", {"run_dir": parent, "request": question(lens="agy")}
        )
        done = await _finish(client, response.structured_content["job_id"])
        assert done["state"] == "complete", done
        result = json.loads((Path(done["run_dir"]) / "response.json").read_text())
        assert result["status"] == "limited" and result["usable"]


async def test_cancel_retains_terminal_and_removes_private_state(git_repo, fake_agy, tmp_path):
    fake_agy[2].write_text("hang")
    task = asyncio.create_task(
        perform(git_repo, compose(git_repo, fake_agy), tmp_path / "runs")
    )
    try:
        for _ in range(100):
            if fake_agy[1].exists() and len(fake_agy[1].read_text().splitlines()) >= 2:
                break
            await asyncio.sleep(0.01)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        result = next((tmp_path / "runs").glob("*/agy-result.json"))
        assert json.loads(result.read_text())["status"] == "cancelled"
        assert not list(tmp_path.glob("glovesoff-agy-*"))
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
