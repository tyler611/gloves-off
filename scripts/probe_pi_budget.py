"""Exercise installed stock Pi and the pinned bridge with a local scripted CLI.

Nothing here invokes the real Claude executable, resolves credentials or sends code.
Run outside CI with the supported Node runtime and a private TMPDIR.
"""

import asyncio
import json
import os
import sys
import tempfile
from dataclasses import replace
from pathlib import Path

from glovesoff import (
    claude_runner,
    context,
    gitsafe,
    pi_engine,
    pi_runtime,
    run,
    snapshot,
    transport,
)
from glovesoff.registry import Lens

STUB = r"""
import json, sys
from pathlib import Path

def send(**data):
    print(json.dumps(data), flush=True)

if "auth" in sys.argv or "status" in sys.argv:
    send(loggedIn=True,subscriptionType="fixture")
    sys.exit(0)
if "--version" in sys.argv:
    print("2.1.346 (Claude Code)")
    sys.exit(0)
log=Path(__file__).with_suffix(".log")
for line in sys.stdin:
    f=json.loads(line)
    if f.get("type")=="assistant":
        continue
    if f.get("shouldQuery") is False:
        send(type="result",num_turns=0,is_error=False,subtype="success")
        continue
    n=1+len(log.read_text().splitlines()) if log.exists() else 1
    body=json.dumps(f)
    phase="read"
    if any(marker in body for marker in ("Gloves Off allows ", "Gloves Off submission window",
                                         "Gloves Off repair.", "no Gloves Off call cap")):
        raise RuntimeError("Unexpected Gloves Off steering")
    if scenario=="nudge" and n==2:
        phase="prose"
    elif "Submitted 1 finding" in body:
        phase="done"
    elif n in {"uncapped":(15,), "normal":(10,), "reject":(4,6),
               "early":(2,), "small":(3,), "nudge":(4,)}.get(scenario,()):
        phase="submit"
    with log.open("a") as file:
        file.write(json.dumps([n,phase])+"\n")
    if phase in ("done","prose"):
        parts=[dict(type="text",text="Done.")]
    else:
        name,args="read",dict(path="app.py")
        if phase=="submit" and scenario!="stubborn":
            name="submit_findings"
            if scenario=="reject" and n==4:
                args=dict(findings=[{"title":"missing required fields"}])
            else:
                args=dict(findings=[dict(file="plan.md",line=2,severity="low",
                    title="Example regression",evidence="One plus one becomes one.")])
        parts=[dict(type="tool_use",id="tool_"+str(n),name="mcp__pi__"+name,input=args)]
    usage=dict(input_tokens=5,output_tokens=20,cache_read_input_tokens=0,cache_creation_input_tokens=0)
    send(type="assistant",message=dict(role="assistant",model="claude-fable-5-2",id="msg_"+str(n),
        content=parts,usage=usage,
        stop_reason="end_turn" if phase in ("done","prose") else "tool_use"))
    send(type="stream_event",event=dict(type="message_stop"))
    send(type="result",subtype="success",num_turns=1,is_error=False,usage=usage,
         user_message_uuids=[f["uuid"]])
"""


async def check_api(root: Path, runtime: pi_runtime.Runtime, scenario: str) -> None:
    """Exercise the real Pi SDK and loopback channel. Never open an external connection."""
    lens = Lens("test", "api", "deepseek-v4.1-flash", "full", "adversarial")
    caps = []

    async def fake(**request):
        caps.append(request["token_cap"])
        n = len(caps)
        if scenario == "api-credit" or (scenario == "api-retry" and n == 2):
            status = 402 if scenario == "api-credit" else 503
            raise transport.TransportError(
                f"fixture HTTP {status}", status_code=status,
                usage=transport.Usage(10, 0, 0, 0.125),
            )
        if scenario == "api-retry" and n > 2:
            n -= 1
        usage = transport.Usage(100, 2500)
        if n >= 16:
            return transport.RawResponse("Done.", lens.model, usage, finish_reason="stop")
        name, args = "read", {"path": "app.py"}
        if n == 15:
            name = "submit_findings"
            args = {"findings": [{"file":"plan.md","line":2,"severity":"low",
                     "title":"Example regression","evidence":"One plus one becomes one."}]}
        call = transport.ToolCall(f"tool_{n}", name, json.dumps(args))
        message = {"role":"assistant","content":"","tool_calls":[
            {"type":"function","id":call.id,"function":{"name":name,"arguments":call.arguments}}
        ]}
        return transport.RawResponse("", lens.model, usage, tool_calls=(call,),
                                     finish_reason="tool_calls", assistant_message=message)

    runner = pi_engine.Runner(run.ApiRunner(fake), runtime, "pi")
    with snapshot.materialize(root / "repo", "plan", target="plan.md") as source:
        source = replace(source, review_target="plan.md")
        scope = context.build(source, target="plan.md")
        task = run.Investigation(lens, scope.text, 32000, 900, source=source, run_dir=root)
        result = await asyncio.wait_for(runner.investigate(task), 60)
    print(scenario, len(caps), "calls", result.status, result.diagnostic, flush=True)
    if scenario == "api-credit":
        assert result.status == "failed" and not result.usable and "402" in result.diagnostic
        assert result.requests == len(caps) == 1 and result.usage.cost_usd == 0.125
        return
    assert result.status == "completed" and len(result.candidates) == 1
    assert result.requests == len(caps) == (17 if scenario == "api-retry" else 16)
    if scenario == "api-retry":
        assert result.metadata["pi_attempts"] == 1 and not result.diagnostic
        assert len(result.turn_usage) == 17 and result.turn_usage[1].cost_usd == 0.125
    assert result.usage.completion_tokens == 40000


async def check(root: Path, runtime: pi_runtime.Runtime, scenario: str) -> None:
    repo = root / "repo"
    repo.mkdir()
    (repo / "app.py").write_text("def add(a, b): return a + b\n")
    gitsafe.init_fixture(repo)
    (repo / "plan.md").write_text("# Test\nSubtract one from all results.\n")
    if scenario in ("api", "api-retry", "api-credit"):
        await check_api(root, runtime, scenario)
        return
    stub = root / "fake-claude"
    stub.write_text(f"#!{sys.executable} -I\nscenario={scenario!r}\n" + STUB)
    stub.chmod(0o700)
    lens = Lens("test", "claude_cli", "claude-fable-5-2", "full", "adversarial")
    if scenario == "stubborn":
        lens = replace(lens, max_turns=12)
    if scenario == "small":
        lens = replace(lens, max_turns=4)
    native = claude_runner.ClaudeRunner(lens, {})
    native._executable = str(stub)
    native._environment = {"HOME": str(root)}
    runner = pi_engine.Runner(native, runtime, "pi")
    with snapshot.materialize(repo, "plan", target="plan.md") as source:
        source = replace(source, review_target="plan.md")
        scope = context.build(source, target="plan.md")
        task = run.Investigation(lens, scope.text, 32768, 60, source=source, run_dir=root)
        result = await asyncio.wait_for(runner.investigate(task), 60)
    log = stub.with_suffix(".log")
    turns = [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []
    print(scenario, len(turns), "calls", result.status, result.diagnostic, flush=True)
    assert result.agent_turns == len(turns)
    assert lens.max_turns is None or len(turns) <= lens.max_turns
    assert result.usage.completion_tokens == 20 * len(turns)
    start = {"uncapped":15, "early":2, "small":3, "nudge":4, "reject":6}.get(scenario,10)
    if scenario!="stubborn":
        assert turns[start - 1] == [start, "submit"]
    if scenario in ("reject","nudge"):
        assert turns[start - 2][1]=="read"
    events = [json.loads(row) for row in (root / "test-events.jsonl").read_text().splitlines()]
    activity = [event for event in events if event["event"] == "pi_activity"]
    assert sum(row["reads"] for row in activity) == sum(t[1]=="read" for t in turns), activity
    assert sum(row["rejected"] for row in activity) == (scenario == "reject")
    assert sum(row["accepted"] for row in activity) == (scenario != "stubborn")
    if scenario == "nudge":
        assert result.metadata["pi_attempts"] == 2
    if scenario == "stubborn":
        assert len(turns) == 12 and result.status == "failed" and not result.usable
        assert "12/12" in result.diagnostic
    else:
        assert result.status == "completed" and len(result.candidates) == 1
        assert turns[-1] == [start + 1, "done"]
        assert result.effective_limits["seat_budget"]=="pi_default"


if __name__ == "__main__":
    runtime = pi_runtime.installed(os.environ)
    assert runtime is not None
    for scenario in sys.argv[1:] or [
        "api", "api-retry", "api-credit", "uncapped", "normal", "reject", "stubborn",
        "small", "early", "nudge"
    ]:
        with tempfile.TemporaryDirectory(prefix="glovesoff-test-") as work:
            asyncio.run(check(Path(work).resolve(), runtime, scenario))
