"""Production Muse Code dispatch with a fake CLI install; native isolation tested separately."""

import asyncio
import json
import sys
from pathlib import Path

import pytest
from _provider import provider
from mcp.client import Client
from typer.testing import CliRunner

from glovesoff import (
    cli,
    config,
    doctor,
    independence,
    mcp_server,
    muse_events,
    muse_isolation,
    muse_runner,
    panel,
    process,
    recruitment,
    review,
    run,
    snapshot,
    wiring,
)

FLOOR = muse_isolation.MINIMUM_VERSION
BUILD = f"{FLOOR}-R9131.1"
MODEL = muse_isolation.MEASURED_MODEL

FAKE = r"""
import json,os,sys,time
from pathlib import Path
args=sys.argv[1:]
mode=Path(MODE).read_text()
with open(LOG,'a') as f:
    f.write(json.dumps({'args':args,'cwd':os.getcwd(),'env':sorted(os.environ),
                        'home':os.environ.get('HOME')})+'\n')
if args==['--version']:
    print('Muse Code 1.2.3 (1.2.3-R1)' if mode=='version' else VERSION_LINE);sys.exit()
if args==['usage','--json']:
    assert os.environ['HOME']==OPERATOR_HOME, 'usage runs as the operator'
    assert not any(k.startswith(('META_','MUSE_')) for k in os.environ)
    calls=Path(COUNTER); count=int(calls.read_text() or '0')+1 if calls.exists() else 1
    calls.write_text(str(count))
    if mode=='usage_fail':sys.exit(3)
    none={'schemaVersion':1,'allowance':None,'reason':'no_allowance','hint':None}
    active={'schemaVersion':1,'allowance':{'tier':'muse_code_pro',
        'window':{'usedPercent':10,'resetsAtMs':1},'weekly':{'usedPercent':20,'resetsAtMs':2}},
        'reason':None,'hint':None}
    print(json.dumps(none if mode=='no_allowance' or (mode=='lapse' and count>1) else active))
    sys.exit()
assert args[0]=='exec', args
def value(flag):return args[args.index(flag)+1]
assert value('--provider')=='meta' and '--json' in args
assert value('--contributor-mode')=='off'
restrictions=json.loads(RESTRICTIONS)
assert any(args[i:i+len(restrictions)]==restrictions for i in range(len(args)))
assert not set(args)&set(json.loads(FORBIDDEN)), args
assert not any(k.endswith('API_KEY') or k.startswith(('META_','MUSE_','TBH_'))
               for k in os.environ)
home=Path(os.environ['HOME'])
assert str(home)!=OPERATOR_HOME and os.environ['TMPDIR']==str(home)
config=Path(os.environ['XDG_CONFIG_HOME'])/'muse'
assert (config/'auth.json').is_symlink() and str((config/'auth.json').resolve())==AUTH
assert json.loads((config/'settings.json').read_text())['contributor_mode_enabled'] is False
assert Path('current/app.py').exists() and not Path('.git').exists()
assert not Path('current/.env').exists()
prompt=Path(value('--prompt-file')).read_text()
assert 'Use read_file on files under current/ and base/' in prompt
requested=value('--model')
if mode=='hang':time.sleep(30)
if mode=='noisy':print('x'*300000);sys.exit()
if mode=='mutate':
    Path('current/app.py').chmod(0o600);Path('current/app.py').write_text('changed')
if mode=='auth_mutate':Path(AUTH).write_text('SYNTHETIC-CREDENTIAL-REFRESHED')
finding={'claim':'Subtraction breaks addition','failure_scenario':'add(2,1) returns 1',
         'severity':'HIGH','confidence':'high','anchor':{'kind':'code','file':'app.py','start':1,'end':2}}
final={'findings':[finding]}
if 'not independent discovery' in prompt:
    final={'answer':{'outcome':'unresolved','summary':'Caller unavailable','evidence':[],
        'counter_evidence':['app.py exists'],'uncertainty':'Need caller'}}
S,C='session-1','command-1'
RS={'run_stream':{'kind':'run','id':C}}
def rec(kind,payload,stream='session'):
    return {'schema_version':1,'id':'r','stream':{'kind':stream,'id':S},'sequence':0,
            'recorded_at':0,'record_type':'event','durability':'durable','causation_id':C,
            'payload_type':kind,'payload_schema_version':1,'payload':{'command_id':C,**RS,**payload}}
def task(tid,kind,op,extra=(),end='completed'):
    def ev(phase,**more):
        return rec('task.lifecycle.'+phase,{'kind':'task_lifecycle','task_id':tid,
                   'event':{'kind':phase,'task_id':tid,**more}})
    return [ev('proposed',task_kind=kind),ev('accepted'),
            ev('side_effect_intent',operation=op,parent_task_id=None),ev('started'),
            *extra,ev(end,reason='PRIVATE-REASON')]
reported='muse-spark-1.3' if mode=='swap_model' else requested
read_path={'outside_read':'/etc/hosts','crafted':'current/x`.\n/../../../etc/hosts'}.get(
    mode,'current/app.py')
read_text='Read text file `'+read_path+'`.\n1|def add(a, b):\n2|    return a - b'
rows=[rec('runtime.command.accepted',{'kind':'command_accepted','client_id':None}),
      rec('session.run.linked',{'kind':'session_run_linked'}),
      rec('run.model.configured',{'kind':'run_model_configured','provider_id':'meta',
          'profile_id':'tbh','model_id':reported,'source':'startup'}),
      rec('turn.input.user',{'kind':'turn_input_user','prompt':prompt}),
      rec('run.lifecycle.started',{'kind':'run_started','prompt':prompt}),
      *task('t1','model.meta.response','model.meta.response'),
      *task('t2','tool.read_file','tool:read_file'),
      rec('tool.result',{'kind':'tool_result','call_id':'c0','text':read_text,
          'correlation_facts':{'tool_name':'read_file','outcome':'success'}}),
      *task('t3','model.meta.response','model.meta.response'),
      rec('run.output.delta',{'kind':'run_output_delta','text':'PRIVATE-REASONING'}),
      rec('run.usage',{'kind':'run_usage','models':[{'model':requested,'input_tokens':100,
          'cached_tokens':4,'output_tokens':12,'reasoning_tokens':3,'calls':2}],'calls':2,
          'completed_calls':2,'failed_calls':0,'cancelled_calls':0,
          'children_included':mode=='delegation','allowance':None},'exec.usage'),
      rec('run.terminal.completed',{'kind':'run_terminal','terminal':'completed',
          'text':json.dumps(final),'reason':None})]
if mode=='fenced':rows[-1]['payload']['text']='```json\n'+json.dumps(final)+'\n```'
if mode=='bad':rows[-1]['payload']['text']='invalid final PRIVATE'
if mode=='missing':rows.pop()
if mode=='failed_terminal':
    rows[-1]['payload_type']='run.terminal.failed'
    rows[-1]['payload'].update(terminal='failed',text='',reason='quota exceeded PRIVATE')
if mode=='unknown_event':rows.insert(5,rec('subagent.spawned',{'kind':'x'}))
if mode=='executed_tool':
    rows[6:6]=[*task('t9','tool.bash','tool:bash'),
               rec('tool.result',{'kind':'tool_result','call_id':'c9','text':'PRIVATE-OUTPUT',
                   'correlation_facts':{'tool_name':'bash','outcome':'success'}})]
if mode=='refused_tool':
    proposed=task('t9','tool.web_fetch','tool:web_fetch')[0]
    rejected=rec('task.lifecycle.rejected',{'kind':'task_lifecycle','task_id':'t9',
        'event':{'kind':'rejected','task_id':'t9','reason':'unknown tool',
                 'failure_kind':{'kind':'bad_arguments','bad_args_kind':'unknown_tool'}}})
    rows[6:6]=[proposed,rejected,rec('tool.result',{'kind':'tool_result','call_id':'c9',
        'text':'tool unavailable: unknown tool `web_fetch`. Session tool ids: muse.read_file',
        'correlation_facts':None})]
if mode=='tool_error':
    next(r for r in rows if r['payload_type']=='tool.result')['payload'].update(
        text='tool failed: PRIVATE detail',
        correlation_facts={'tool_name':'read_file','outcome':'failure'})
# The session log the real binary keeps: one committed batch per model response.
calls={'c0':('read_file',{'path':read_path}),'c9':('bash' if mode=='executed_tool'
       else 'web_fetch',{'url':'x'})}
if mode=='text_mismatch':calls['c0']=('read_file',{'path':'base/app.py'})
batches,batch=[],[]
for r in rows:
    if r['payload_type']=='task.lifecycle.proposed' and \
            r['payload']['event']['task_kind']=='model.meta.response' and batch:
        batches.append(batch);batch=[]
    if r['payload_type']=='tool.result':
        name,arguments=calls[r['payload']['call_id']]
        batch.append({'id':'fc','call_id':r['payload']['call_id'],'name':name,
                      'args':json.dumps(arguments)})
if batch:batches.append(batch)
log=Path(os.environ['XDG_DATA_HOME'])/'muse/sessions/2026/11/19'/S/'session.jsonl'
if mode!='no_session_log':
    log.parent.mkdir(parents=True)
    log.write_text(''.join(json.dumps({'payload_type':'runtime.session','payload':{
        'kind':'run','event':{'kind':'assistant_tool_calls_committed','tool_calls':b}}})+'\n'
        for b in batches))
lines=[json.dumps(r) for r in rows]
if mode=='malformed':lines.insert(0,'{not json PRIVATE')
out='\n'.join(lines)+('' if mode=='partial' else '\n')
sys.stdout.write(out)
if mode=='exit':sys.exit(7)
"""


@pytest.fixture
def fake_muse(tmp_path, monkeypatch):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    launcher = bin_dir / "muse"
    launcher.write_text("#!/bin/bash\n# launcher stand-in; Gloves Off never runs it\nexit 99\n")
    launcher.chmod(0o755)
    (bin_dir / ".muse-version").write_text(BUILD + "\n")
    binary = bin_dir / f"muse-bin-{BUILD}"
    log, mode, counter = tmp_path / "calls.jsonl", tmp_path / "mode", tmp_path / "usage-count"
    mode.write_text("ok")
    home = tmp_path / "account"
    auth = home / ".config" / "muse" / "auth.json"
    auth.parent.mkdir(parents=True, mode=0o700)
    auth.write_text("SYNTHETIC-CREDENTIAL")
    auth.chmod(0o600)
    binary.write_text(
        f"#!{sys.executable}\n"
        + f"LOG={str(log)!r}\nMODE={str(mode)!r}\nCOUNTER={str(counter)!r}\n"
        + f"VERSION_LINE={f'Muse Code {FLOOR} ({BUILD})'!r}\n"
        + f"OPERATOR_HOME={str(home)!r}\nAUTH={str(auth.resolve())!r}\n"
        + f"RESTRICTIONS={json.dumps(list(muse_isolation.RESTRICTIONS))!r}\n"
        + f"FORBIDDEN={json.dumps(list(muse_isolation.FORBIDDEN))!r}\n"
        + FAKE
    )
    binary.chmod(0o755)
    original_execute = process.execute
    policies = []

    async def fake_boundary(argv, **kwargs):
        if argv[:2] == ["/usr/bin/sandbox-exec", "-f"]:
            policy = Path(argv[2]).read_text()
            assert "(deny process-exec" in policy and "(deny file-read*" in policy
            policies.append(policy)
            argv = argv[3:]
        else:
            # Only `--version` and the operator's `usage --json` run unsandboxed.
            assert argv[1:] in (["--version"], ["usage", "--json"]), argv
        assert argv[0] == str(binary.resolve()), "the launcher must never run"
        return await original_execute(argv, **kwargs)

    # Only the fake interpreter bypasses native enforcement. The opt-in native controls run
    # the installed binary under sandbox-exec unchanged.
    monkeypatch.setattr(process, "execute", fake_boundary)
    monkeypatch.setattr(muse_isolation, "supported_platform", lambda: True)
    return {"launcher": launcher, "binary": binary, "log": log, "mode": mode,
            "home": home, "auth": auth, "counter": counter, "policies": policies}


def settings(launcher, model=MODEL, effort=None, panel_names=("muse",)):
    runner = {"adapter": "muse", "executable": str(launcher), "model": model}
    if effort:
        runner["effort"] = effort
    return {
        "panel": list(panel_names),
        "runners": {"meta_account": runner},
        "lenses": {"muse": {"runner": "meta_account"}},
    }


def compose(repo, fake, extra=None, **kw):
    return wiring.compose(
        repo,
        flags=settings(fake["launcher"], **kw),
        request=provider([]),
        environ={"HOME": str(fake["home"]), "TMPDIR": str(fake["home"].parent),
                 **(extra or {})},
    )


async def perform(repo, composed, root):
    return await review.review(
        repo, kind="code", settings=composed.settings, runners=composed.runners, run_root=root
    )


def calls(fake):
    if not fake["log"].exists():
        return []
    return [json.loads(line) for line in fake["log"].read_text().splitlines()]


def execs(fake):
    return [c["args"] for c in calls(fake) if c["args"][:1] == ["exec"]]


@pytest.mark.parametrize("mode", ["ok", "fenced", "refused_tool"])
async def test_discovery_recruitment_and_private_retention(git_repo, fake_muse, tmp_path, mode):
    from test_recruitment import question

    fake_muse["mode"].write_text(mode)
    composed = compose(git_repo, fake_muse, effort="high")
    outcome = await perform(git_repo, composed, tmp_path / "runs")
    row = json.loads((outcome.run_dir / "muse-result.json").read_text())
    assert row["status"] == "limited" and row["usable"] and row["candidates"]
    assert row["family"] == "meta" and row["transport"] == "muse_cli"
    assert row["billing"] == "subscription" and row["endpoint"] == ""
    assert row["termination"] == "cli_receipts_unavailable"
    assert row["requests"] is None and row["tool_count"] is None
    assert row["usage"]["completion_tokens"] == 12 and row["usage"]["cost_usd"] is None
    metadata = row["metadata"]
    assert metadata["contributor_mode"] == "off"
    assert metadata["observed_reads"] == ["current/app.py"]
    assert metadata["cli_version"] == FLOOR and metadata["cli_build"] == BUILD
    assert metadata["reasoning_effort"] == "high"
    assert metadata["reasoning_effort_source"] == "configured"
    assert metadata["subscription_check"]["status"] == "allowance_reported"
    assert metadata["launcher_bypassed"] is True
    assert metadata["read_target_source"].startswith("session-log tool-call arguments")
    assert metadata["stream_errors"] == []
    if mode == "refused_tool":
        assert metadata["refused_tools"] == ["web_fetch"]
        assert "refused 1 call(s)" in row["diagnostic"]
    report = (outcome.run_dir / "report.md").read_text()
    assert "Muse Code/Meta" in report and "contributor mode off" in report
    assert f"CLI version: {FLOOR} (measured minimum {FLOOR})" in report
    assert "Reasoning effort: high (configured)." in report
    result = await recruitment.recruit(
        outcome.run_dir, question(lens="muse"), settings=composed.settings,
        runners=composed.runners,
    )
    assert result.response["status"] == "limited" and result.response["usable"]
    assert result.response["answer"]["outcome"] == "unresolved"
    saved = "".join(p.read_text() for p in (tmp_path / "runs").rglob("*") if p.is_file())
    assert "PRIVATE-REASONING" not in saved and "SYNTHETIC-CREDENTIAL" not in saved
    assert all(not Path(c["cwd"]).exists() for c in calls(fake_muse) if c["args"][0] == "exec")
    dispatched = execs(fake_muse)
    assert len(dispatched) == 2
    for args in dispatched:
        assert args[args.index("--contributor-mode") + 1] == "off"
        assert args[args.index("--model") + 1] == MODEL
        assert args[args.index("--reasoning-effort") + 1] == "high"
        assert not set(args) & set(muse_isolation.FORBIDDEN)
    # Preflight plus a pre-dispatch recheck per investigation, none of them a model turn.
    assert int(fake_muse["counter"].read_text()) == 4
    assert all(str(fake_muse["auth"].resolve()) in p for p in fake_muse["policies"])
    assert fake_muse["auth"].read_text() == "SYNTHETIC-CREDENTIAL"


async def test_without_configured_effort_none_is_sent(git_repo, fake_muse, tmp_path):
    outcome = await perform(git_repo, compose(git_repo, fake_muse), tmp_path / "runs")
    row = json.loads((outcome.run_dir / "muse-result.json").read_text())
    assert row["metadata"]["reasoning_effort"] is None
    assert row["metadata"]["reasoning_effort_source"] == "cli_default"
    assert "--reasoning-effort" not in execs(fake_muse)[0]
    assert "Reasoning effort: CLI default" in (outcome.run_dir / "report.md").read_text()


@pytest.mark.parametrize("mode", ["no_allowance", "usage_fail"])
async def test_no_subscription_allowance_refuses_before_dispatch(
    git_repo, fake_muse, tmp_path, mode
):
    fake_muse["mode"].write_text(mode)
    with pytest.raises(review.ReviewError) as raised:
        await perform(git_repo, compose(git_repo, fake_muse), tmp_path / "runs")
    message = str(raised.value)
    assert "pay-as-you-go" in message and "muse login" in message
    if mode == "no_allowance":
        assert "reason: no_allowance" in message
    assert not execs(fake_muse) and not (tmp_path / "runs").exists()


async def test_allowance_lapse_before_followup_fails_without_dispatch(
    git_repo, fake_muse, tmp_path
):
    fake_muse["mode"].write_text("lapse")
    with pytest.raises(run.RunError) as raised:
        await perform(git_repo, compose(git_repo, fake_muse), tmp_path / "runs")
    row = json.loads((raised.value.run_dir / "muse-result.json").read_text())
    assert row["status"] == "failed" and row["metadata"]["failure_stage"] == "subscription"
    assert "reason: no_allowance" in row["diagnostic"]
    assert not execs(fake_muse)


@pytest.mark.parametrize(
    "name", ["META_API_KEY", "META_BASE_URL", "MUSE_CHANNEL", "MUSE_AUTH_PATH",
             "TBH_MINT_BASE_URL", "LLAMA_API_KEY"],
)
async def test_provider_and_credential_overrides_refuse(git_repo, fake_muse, tmp_path, name):
    with pytest.raises(review.ReviewError, match="META_"):
        await perform(git_repo, compose(git_repo, fake_muse, {name: "set"}), tmp_path / "runs")
    assert not calls(fake_muse) and not (tmp_path / "runs").exists()


@pytest.mark.parametrize(
    "mode, error",
    [
        ("unknown_event", "unknown_event"),
        ("executed_tool", "unexpected_tool"),
        ("outside_read", "outside_source_read"),
        ("swap_model", "model_mismatch"),
        ("delegation", "unexpected_delegation"),
        ("failed_terminal", "vendor_error"),
        ("missing", "incomplete_lifecycle"),
        ("malformed", "malformed_event"),
        ("partial", "partial_stream"),
        ("crafted", "unsafe_read_path"),
        ("text_mismatch", "tool_result_mismatch"),
    ],
)
async def test_unmeasured_or_failed_streams_fail_closed(git_repo, fake_muse, tmp_path,
                                                        mode, error):
    fake_muse["mode"].write_text(mode)
    with pytest.raises(run.RunError) as raised:
        await perform(git_repo, compose(git_repo, fake_muse), tmp_path / "runs")
    row = json.loads((raised.value.run_dir / "muse-result.json").read_text())
    assert row["status"] == "failed" and not row["usable"] and not row["candidates"]
    assert error in row["metadata"]["stream_errors"]
    assert row["metadata"]["failure_stage"] == "vendor_stream"
    assert "PRIVATE" not in json.dumps(row)
    if mode == "executed_tool":
        assert row["metadata"]["unexpected"] == ["bash"]
    if mode == "failed_terminal":
        assert "quota" in row["metadata"]["stream_errors"]
    assert not list(tmp_path.glob("glovesoff-muse-*"))


@pytest.mark.parametrize("mode", ["bad", "exit", "mutate", "auth_mutate", "hang", "noisy",
                                  "no_session_log"])
async def test_failures_retained_and_cleaned(git_repo, fake_muse, tmp_path, monkeypatch, mode):
    monkeypatch.setattr(muse_runner, "MAX_OUTPUT", 200_000)
    fake_muse["mode"].write_text(mode)
    composed = compose(git_repo, fake_muse)
    composed.settings["watchdog_seconds"] = 0.5
    with pytest.raises(run.RunError) as raised:
        await perform(git_repo, composed, tmp_path / "runs")
    row = json.loads((raised.value.run_dir / "muse-result.json").read_text())
    assert row["status"] == "failed" and not row["usable"]
    assert "PRIVATE" not in json.dumps(row) and "SYNTHETIC" not in json.dumps(row)
    assert not list(tmp_path.glob("glovesoff-muse-*"))
    expected = {
        "bad": "final_validation", "exit": "vendor_stream", "mutate": "post_call_projection",
        "auth_mutate": "post_call_identity", "hang": "vendor_process",
        "noisy": "vendor_process", "no_session_log": "session_log",
    }
    assert row["metadata"]["failure_stage"] == expected[mode]
    if mode in ("bad", "mutate", "auth_mutate"):
        assert row["usage"]["completion_tokens"] == 12
    causes = {
        "hang": "CLI watchdog fired after 0.5s", "noisy": "CLI output exceeded its byte limit",
        "bad": "JSONDecodeError", "mutate": "ValueError",
        "auth_mutate": "Muse executable, launcher selection or credential changed",
        "no_session_log": "ValueError",
    }
    if mode in causes:
        assert row["diagnostic"] == f"Muse investigation failed at {expected[mode]}: " + (
            causes[mode]
        )


async def test_tool_error_keeps_usable_limited_evidence(git_repo, fake_muse, tmp_path):
    fake_muse["mode"].write_text("tool_error")
    outcome = await perform(git_repo, compose(git_repo, fake_muse), tmp_path / "runs")
    row = json.loads((outcome.run_dir / "muse-result.json").read_text())
    assert row["usable"] and row["status"] == "limited"
    assert row["metadata"]["observed_tool_errors"] == 1
    assert row["metadata"]["observed_reads"] == []
    assert "Observed 1 tool error(s)." in row["diagnostic"]


@pytest.mark.parametrize("fault", ["binary", "selection", "auth_leaf"])
async def test_identity_drift_during_dispatch_discards_final(
    git_repo, fake_muse, tmp_path, monkeypatch, fault
):
    execute = process.execute

    async def drift(argv, **kwargs):
        output = await execute(argv, **kwargs)
        if "exec" in argv:
            if fault == "binary":
                text = fake_muse["binary"].read_text()
                fake_muse["binary"].write_text(text + "\n# replaced\n")
            elif fault == "selection":
                other = fake_muse["binary"].with_name(f"muse-bin-{FLOOR}-R9999")
                other.write_text(fake_muse["binary"].read_text())
                other.chmod(0o755)
                (fake_muse["binary"].parent / ".muse-version").write_text(
                    f"{FLOOR}-R9999\n")
            else:
                fake_muse["auth"].write_text("SYNTHETIC-CREDENTIAL-ROTATED")
        return output

    monkeypatch.setattr(process, "execute", drift)
    with pytest.raises(run.RunError) as raised:
        await perform(git_repo, compose(git_repo, fake_muse), tmp_path / "runs")
    row = json.loads((raised.value.run_dir / "muse-result.json").read_text())
    assert not row["usable"] and not row["candidates"]
    assert row["metadata"]["failure_stage"] == "post_call_identity"
    assert row["usage"]["completion_tokens"] == 12


async def test_binary_replaced_after_preflight_refuses_before_launch(
    git_repo, fake_muse, tmp_path
):
    composed = compose(git_repo, fake_muse)
    with snapshot.materialize(git_repo, "diff") as snap:
        task = run.Investigation(composed.panel[0], "seed", 32000, 30, source=snap)
        runner = composed.runners["muse"]
        await runner.preflight(task)
        fake_muse["binary"].write_text(fake_muse["binary"].read_text() + "\n# replaced\n")
        result = await runner.investigate(task)
    assert result.status == "failed" and result.metadata["failure_stage"] == "pre_call_identity"
    assert "changed" in result.diagnostic
    assert not execs(fake_muse)


def print_version(monkeypatch, output):
    execute = process.execute

    async def substitute(argv, **kwargs):
        return output if argv[-1] == "--version" else await execute(argv, **kwargs)

    monkeypatch.setattr(process, "execute", substitute)


@pytest.mark.parametrize("found", ["1.4.23", "1.4.18", "1.3.99", "0.9.0"])
async def test_version_below_floor_refuses_before_dispatch(
    git_repo, fake_muse, tmp_path, monkeypatch, found
):
    print_version(monkeypatch, process.Output(0, f"Muse Code {found} ({found}-R1)\n".encode(),
                                              b""))
    with pytest.raises(review.ReviewError, match=f"Muse Code {FLOOR} or later") as raised:
        await perform(git_repo, compose(git_repo, fake_muse), tmp_path / "runs")
    assert str(raised.value).endswith(f"found {found}")
    assert not execs(fake_muse) and not (tmp_path / "runs").exists()


async def test_unrecognized_version_refuses_without_quoting_it(
    git_repo, fake_muse, tmp_path, monkeypatch
):
    print_version(monkeypatch, process.Output(0, b"Muse Code PRIVATE-BUILD\n", b""))
    with pytest.raises(review.ReviewError, match="or later is required") as raised:
        await perform(git_repo, compose(git_repo, fake_muse), tmp_path / "runs")
    assert "PRIVATE" not in str(raised.value) and "found" not in str(raised.value)


async def test_newer_version_runs_and_records_what_ran(git_repo, fake_muse, tmp_path,
                                                       monkeypatch):
    print_version(monkeypatch, process.Output(0, b"Muse Code 1.5.0 (1.5.0-R10)\n", b""))
    outcome = await perform(git_repo, compose(git_repo, fake_muse), tmp_path / "runs")
    row = json.loads((outcome.run_dir / "muse-result.json").read_text())
    assert row["metadata"]["cli_version"] == "1.5.0"
    assert row["metadata"]["cli_build"] == "1.5.0-R10"
    assert row["metadata"]["minimum_cli_version"] == FLOOR


async def test_configured_unmeasured_model_is_requested_and_reported(
    git_repo, fake_muse, tmp_path
):
    outcome = await perform(git_repo, compose(git_repo, fake_muse, model="muse-spark-1.3"),
                            tmp_path / "runs")
    row = json.loads((outcome.run_dir / "muse-result.json").read_text())
    assert row["usable"] and row["model"] == "muse-spark-1.3" and row["family"] == "meta"
    assert row["metadata"]["measured_model"] == MODEL
    assert row["metadata"]["reported_models"] == ["muse-spark-1.3"]
    assert execs(fake_muse)[0][execs(fake_muse)[0].index("--model") + 1] == "muse-spark-1.3"
    assert (f"Requested model muse-spark-1.3 is unmeasured; native controls measured {MODEL}."
            in (outcome.run_dir / "report.md").read_text())


def test_config_family_selection_and_effort(git_repo, fake_muse):
    spec = settings(fake_muse["launcher"])
    lens = panel.resolve_panel(spec)[0]
    assert lens.transport == "muse_cli" and lens.family == "meta"
    assert lens.max_turns is None and lens.sight == "captured_repository_muse"
    runner = spec["runners"]["meta_account"]
    for model in ("muse-spark-1.3", "muse-wonder-2.0"):
        config.check_runner_spec("meta_account", {**runner, "model": model})
    for effort in muse_isolation.EFFORTS:
        config.check_runner_spec("meta_account", {**runner, "effort": effort})
    for change, refusal in (
        ({"max_turns": 12}, "max_turns"),
        ({"effort": "ultra"}, "multi-agent workflow"),
        ({"effort": "none"}, "minimal, low"),
        ({"model": "llama-4-maverick"}, "Muse model ID"),
        ({"model": "gpt-6-astra"}, "Muse model ID"),
        ({"model": "--muse-wonder-1.0"}, "Muse model ID"),
        ({"model": "meta/muse-wonder-1.0"}, "Muse model ID"),
        ({"model": "Muse-Wonder-1.0"}, "Muse model ID"),
        ({"model": ""}, "nonempty"),
        ({"executable": "muse"}, "absolute"),
        ({"adapter": "llama"}, "claude, codex, agy or muse"),
    ):
        with pytest.raises(config.ConfigError, match=refusal):
            config.check_runner_spec("meta_account", {**runner, **change})
    # Codex keeps its own effort set and message; other adapters still refuse effort.
    with pytest.raises(config.ConfigError, match="Codex catalog"):
        config.check_runner_spec("c", {"adapter": "codex", "executable": "/x",
                                       "model": "gpt-6-astra", "effort": "ultra"})
    with pytest.raises(config.ConfigError, match="Codex and Muse"):
        config.check_runner_spec("a", {"adapter": "agy", "executable": "/x",
                                       "model": "gemini-4-argon-high", "effort": "high"})


def test_family_exclusion_and_alias(git_repo, fake_muse):
    flags = settings(fake_muse["launcher"], panel_names=("muse", "glm"))
    environ = {"HOME": str(fake_muse["home"]), "TMPDIR": str(fake_muse["home"].parent),
               "TOGETHER_API_KEY": "synthetic"}
    for drop in (["meta"], ["muse"]):
        composed = wiring.compose(git_repo, flags=flags, request=provider([]),
                                  environ=environ, drop_families=drop)
        assert [lens.name for lens in composed.panel] == ["glm"]
        assert "muse" not in composed.runners
    with pytest.raises(independence.IndependenceError, match="no lens"):
        wiring.compose(git_repo, flags=settings(fake_muse["launcher"]), request=provider([]),
                       environ=environ, drop_families=["meta"])


def test_muse_is_an_addition_never_a_host_default(fake_muse):
    spec = settings(fake_muse["launcher"])
    spec["runners"]["codex_account"] = {"adapter": "codex", "executable": "/x/codex",
                                        "model": "gpt-6-astra"}
    spec["lenses"]["codex_review"] = {"runner": "codex_account"}
    selected = panel.for_host(spec, "claude", also=["muse"])
    assert selected["panel"] == ["codex_review", "muse"]
    with pytest.raises(panel.PanelError, match="from another family"):
        panel.for_host({**spec, "host_reviewers": {"claude": "muse"}}, "claude")
    with pytest.raises(panel.PanelError, match="from another family"):
        panel.for_host(spec, "claude", reviewer="muse")


def test_offline_doctor_describes_the_adapter(git_repo, fake_muse):
    route = doctor.describe(compose(git_repo, fake_muse, effort="max"))[
        "configuration"]["routes"][0]
    assert route["transport"] == "muse_cli" and route["family"] == "meta"
    assert route["billing"] == "subscription" and route["contributor_mode"] == "off"
    assert route["minimum_cli_version"] == FLOOR and route["measured_model"] == MODEL
    assert route["reasoning_effort"] == "max" and route["completion_status"] == "limited"
    assert "allowance" in route["subscription_preflight"]
    assert route["live_enforcement"].startswith("unverified")
    assert "tool_use_rounds" in route["unavailable_limits"]
    assert not calls(fake_muse)


@pytest.mark.parametrize("mode, status", [("ok", "limited"), ("no_allowance", "failed")])
async def test_live_doctor(git_repo, fake_muse, tmp_path, mode, status):
    fake_muse["mode"].write_text(mode)
    checked = await doctor.check(compose(git_repo, fake_muse), run_root=tmp_path / "checks")
    assert checked["status"] == status, checked
    if mode == "no_allowance":
        assert "no active subscription allowance" in checked["diagnostic"]
        assert not execs(fake_muse)
    else:
        assert checked["reviewers"][0]["observed_reads"] == ["current/app.py"]


@pytest.fixture
def operator(consenting_operator, git_repo, fake_muse, tmp_path, monkeypatch):
    import tomli_w

    # The CLI reads the operator panel before composing a review.
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    target = tmp_path / "config/glovesoff/config.toml"
    target.parent.mkdir(parents=True)
    target.write_text(tomli_w.dumps(settings(fake_muse["launcher"])))
    composed = compose(git_repo, fake_muse)
    monkeypatch.setattr(wiring, "compose", lambda *a, **kw: composed)
    monkeypatch.setattr(run, "runs_root", lambda: tmp_path / "runs")
    monkeypatch.setattr(run, "_state_root", lambda: tmp_path / "state")
    monkeypatch.chdir(git_repo)
    return git_repo, composed, fake_muse


def test_cli_discovery_doctor_and_recruitment(operator, tmp_path):
    from test_recruitment import question

    runner = CliRunner()
    initial = runner.invoke(cli.app, ["review", "--kind", "code", "--json"])
    assert initial.exit_code == 0, initial.output
    parent = next(run.runs_root().iterdir())
    path = tmp_path / "question.json"
    path.write_text(json.dumps(question(lens="muse")))
    response = runner.invoke(
        cli.app, ["recruit", str(parent), "--request", str(path), "--json"]
    )
    assert response.exit_code == 0, response.output
    assert json.loads(response.stdout)["status"] == "limited"
    offline = runner.invoke(cli.app, ["doctor", "muse", "--offline", "--json"])
    assert offline.exit_code == 0, offline.output
    assert json.loads(offline.stdout)["configuration"]["routes"][0]["transport"] == "muse_cli"
    operator[2]["mode"].write_text("no_allowance")
    live = runner.invoke(cli.app, ["doctor", "muse"])
    assert live.exit_code == 1 and "subscription allowance" in live.output


async def test_mcp_discovery_and_recruitment(operator):
    from test_mcp_server import _finish
    from test_recruitment import question

    repo, _, _ = operator
    async with Client(mcp_server.server) as client:
        start = await client.call_tool("glovesoff_start_review", {"repo": str(repo),
                                                                  "kind": "code"})
        complete = await _finish(client, start.structured_content["job_id"])
        response = await client.call_tool(
            "glovesoff_start_recruitment",
            {"run_dir": complete["run_dir"], "request": question(lens="muse")},
        )
        done = await _finish(client, response.structured_content["job_id"])
        assert done["state"] == "complete", done
        result = json.loads((Path(done["run_dir"]) / "response.json").read_text())
        assert result["status"] == "limited" and result["usable"]


async def test_cancel_retains_terminal_and_removes_private_state(git_repo, fake_muse, tmp_path):
    fake_muse["mode"].write_text("hang")
    task = asyncio.create_task(
        perform(git_repo, compose(git_repo, fake_muse), tmp_path / "runs")
    )
    try:
        for _ in range(200):
            if execs(fake_muse):
                break
            await asyncio.sleep(0.01)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        result = next((tmp_path / "runs").glob("*/muse-result.json"))
        assert json.loads(result.read_text())["status"] == "cancelled"
        assert not list(tmp_path.glob("glovesoff-muse-*"))
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


def test_parser_is_the_production_one():
    assert muse_runner.muse_events is muse_events
