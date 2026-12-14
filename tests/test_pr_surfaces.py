"""PR discovery and recruitment use the same binding across CLI, MCP and runners."""

import asyncio
import json

import pytest
from mcp.client import Client
from test_cli_runners import compose
from test_cli_runners import fake_cli as fake_cli
from test_mcp_server import _finish
from test_pr_targets import URL
from test_pr_targets import remote_pr as remote_pr
from test_recruitment import SETTINGS, question, resolution
from test_recruitment_surfaces import surfaces as surfaces
from test_recruitment_surfaces import workspace as workspace
from typer.testing import CliRunner

from glovesoff import cli, mcp_server, provenance, recruitment, review
from glovesoff.transport import RawResponse, ToolCall, Usage


def test_cli_pr_uses_production_composition(remote_pr, surfaces):
    _, state, _, _, _ = remote_pr
    result = CliRunner().invoke(cli.app, ["review", URL, "--json"])
    assert result.exit_code == 0, result.output
    pr = json.loads(result.stdout)["target"]["pull_request"]
    assert pr["head"] == state["pull"]["head"] and pr["requested"] == URL
    assert surfaces[1] and all(URL in text for text in surfaces[1])


async def test_mcp_pr_verification_followup_and_resolution(remote_pr, surfaces):
    repo, seen = surfaces
    _, state, state_path, downloads, _ = remote_pr
    async with Client(mcp_server.server) as client:
        started = (await client.call_tool("glovesoff_start_review", {
            "repo": str(repo), "target": URL,
        })).structured_content
        assert "job_id" in started, started
        done = await _finish(client, started["job_id"])
        assert done["state"] == "complete", done
        directory = done["run_dir"]
        verified = (await client.call_tool("glovesoff_verify", {
            "run_dir": directory,
        })).structured_content
        assert verified["state"] == "current", verified
        followup = (await client.call_tool("glovesoff_start_recruitment", {
            "run_dir": directory, "request": question(lens="deepseek"),
        })).structured_content
        done = await _finish(client, followup["job_id"])
        assert done["state"] == "complete", done
        resolved = (await client.call_tool("glovesoff_resolve_recruitment", {
            "run_dir": directory, "question_id": "trace-caller", "resolution": resolution(),
        })).structured_content
        assert resolved["resolution"]["outcome"] == "answered", resolved
        count = len(downloads)
        state["pull"]["head"] = "f" * 40  # unavailable new source still proves movement
        state_path.write_text(json.dumps(state))
        verified = (await client.call_tool("glovesoff_verify", {
            "run_dir": directory,
        })).structured_content
        assert verified["state"] == "stale", verified
        assert len(downloads) == count
    assert len(seen) >= 2 and all(URL in text for text in seen)


async def test_subscription_pr_and_followup_keep_identity(remote_pr, tmp_path, fake_cli):
    repo, state, _, _, _ = remote_pr
    composed = compose(repo, fake_cli[0])
    result = await review.review(repo, target=URL, settings=composed.settings,
                                 runners=composed.runners, run_root=tmp_path / "runs")
    initial = {p.name: p.read_bytes() for p in result.run_dir.iterdir() if p.is_file()}
    followup = await recruitment.recruit(result.run_dir, question(lens="subscription"),
                                         settings=composed.settings, runners=composed.runners)
    for directory in (result.run_dir, followup.run_dir):
        projection = json.loads((directory / "subscription-source-view.json").read_text())
        assert projection["head"] == state["pull"]["head"]
        assert projection["base"] == state["compare"]["base"]
        assert projection["pull_request"]["requested"] == URL
        assert await asyncio.to_thread(provenance.check, directory) == (
            "current", "selected PR source is unchanged on GitHub; this does not establish "
            "correctness or applicability to the working tree",
        )
    assert all((result.run_dir / name).read_bytes() == data for name, data in initial.items())


async def test_api_pr_reads_exact_versions_and_receipts(remote_pr, tmp_path):
    repo, state, _, _, _ = remote_pr
    count = 0
    head = state["pull"]["head"]

    async def call(model, messages, **kwargs):
        nonlocal count
        count += 1
        if count == 1:
            return RawResponse("", model, Usage(20, 10), tool_calls=(
                ToolCall("current", "read_file", '{"path":"app.py"}'),
                ToolCall("base", "git_show", '{"path":"app.py"}'),
                ToolCall("head", "git_show", json.dumps({"path": f"{head}:app.py"})),
            ))
        replies = {m["tool_call_id"]: m["content"] for m in messages if m["role"] == "tool"}
        assert "a - b" in replies["current"] and "a - b" in replies["head"]
        assert "a + b" in replies["base"] and "wrong live source" not in str(replies)
        return RawResponse('{"findings": []}', model, Usage(30, 10))

    result = await review.review(repo, target=URL, settings=SETTINGS,
                                 lens_call=call, run_root=tmp_path / "runs")
    assert count == 2
    events = (result.run_dir / "qwen-events.jsonl").read_text()
    assert '"version": "base"' in events and '"version": "current"' in events
    assert URL in (result.run_dir / "report.md").read_text()


@pytest.mark.parametrize("artifact", ["report.json", "manifest.json", "provenance.json"])
async def test_recruitment_refuses_divergent_pr_artifact(remote_pr, tmp_path, artifact):
    repo, _, _, _, _ = remote_pr

    async def call(model, messages, **kwargs):
        return RawResponse('{"findings": []}', model, Usage(30, 10))

    outcome = await review.review(repo, target=URL, settings=SETTINGS,
                                  lens_call=call, run_root=tmp_path / "runs")
    path = outcome.run_dir / artifact
    record = json.loads(path.read_text())
    value = record["target"] if artifact == "report.json" else record
    value["pull_request"]["base_ref"] = "wrong"
    path.write_text(json.dumps(record))
    with pytest.raises(review.ReviewError, match="PR binding"):
        recruitment.parent(outcome.run_dir)


async def test_mcp_root_refusal_precedes_pr_network(remote_pr, surfaces, monkeypatch):
    repo, _ = surfaces
    _, _, _, downloads, log = remote_pr
    monkeypatch.setenv("GLOVESOFF_MCP_ROOTS", str(repo / "not-allowed"))
    result = await mcp_server.glovesoff_start_review(str(repo), target=URL)
    assert "error" in result
    assert not downloads and not log.exists()


async def test_pr_failure_and_no_changes_precede_reviewer(remote_pr, tmp_path):
    repo, state, state_path, _, _ = remote_pr
    state["pull"]["head"] = state["compare"]["base"]
    state_path.write_text(json.dumps(state))
    count = 0

    async def call(*args, **kwargs):
        nonlocal count
        count += 1
        raise AssertionError("must not dispatch")

    from glovesoff.context import ContextError

    with pytest.raises(ContextError, match="no changes"):
        await review.review(repo, target=URL, settings=SETTINGS,
                            lens_call=call, run_root=tmp_path / "runs")
    assert not count and not (tmp_path / "runs").exists()


async def test_pr_requires_initial_source_tools(remote_pr, tmp_path):
    repo, _, _, _, _ = remote_pr

    async def call(*args, **kwargs):
        raise AssertionError("must not dispatch")

    with pytest.raises(review.ReviewError, match="initial source tools"):
        await review.review(repo, target=URL, settings={**SETTINGS, "max_requests": 1},
                            lens_call=call, run_root=tmp_path / "runs")
    assert not (tmp_path / "runs").exists()


async def test_cancelled_pr_preparation_reaps_gh(remote_pr, tmp_path):
    repo, _, _, _, log = remote_pr
    # Replace the fake gh with a hanging metadata process; production capture cancellation
    # must reach the inner process loop rather than wait for the 30-second timeout.
    from glovesoff import pull_requests

    executable = pull_requests.executable(repo)
    executable.write_text(executable.read_text().split("if state.get('fail')")[0]
                          + "import time\ntime.sleep(30)\n")
    task = asyncio.create_task(review.review(repo, target=URL, settings=SETTINGS,
                                             run_root=tmp_path / "runs"))
    try:
        async with asyncio.timeout(5):
            while not log.exists():
                await asyncio.sleep(.02)
        calls = json.loads(log.read_text().splitlines()[0])
        assert "api" in calls
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(task, 3)
        assert not (tmp_path / "runs").exists()
        assert len(log.read_text().splitlines()) == 1
    finally:
        if not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
