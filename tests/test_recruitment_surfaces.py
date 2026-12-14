"""Drive recruited evidence through the actual CLI and MCP compositions."""

import json

import pytest
from _provider import FINDING, body
from mcp.client import Client
from test_mcp_server import _finish
from test_mcp_server import workspace as workspace
from test_recruitment import ANSWER, question, resolution
from typer.testing import CliRunner

from glovesoff import cli, mcp_server


@pytest.fixture
def surfaces(workspace, monkeypatch):
    seen = []

    async def request(url, payload, headers):
        prompt = payload["messages"][0]["content"]
        seen.append(prompt)
        answer = (
            {"answer": ANSWER}
            if "not independent discovery" in prompt
            else {"findings": [FINDING]}
        )
        return body(payload["model"], json.dumps(answer))

    monkeypatch.setattr(cli, "_request", request)
    monkeypatch.setattr(mcp_server, "_request", request)
    monkeypatch.chdir(workspace)
    return workspace, seen


def test_cli_recruit_resolve_status_and_replay(surfaces, tmp_path):
    runner = CliRunner()
    discovered = runner.invoke(cli.app, ["review", "--json", "--drop-family", "codex"])
    assert discovered.exit_code == 0, discovered.output
    from glovesoff import run

    parent = next(run.runs_root().iterdir())
    cid = json.loads((parent / "report.json").read_text())["findings"][0]["claim_id"]
    path = tmp_path / "question.json"
    path.write_text(json.dumps(question([cid], lens="deepseek")))
    result = runner.invoke(cli.app, ["recruit", str(parent), "--request", str(path), "--json"])
    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout)["answer"] == ANSWER
    seen = len(surfaces[1])
    replay = runner.invoke(cli.app, ["recruit", str(parent), "--request", str(path), "--json"])
    assert replay.exit_code == 0, replay.output
    assert len(surfaces[1]) == seen
    value = resolution([cid])
    value["dispositions"][0]["lens"] = json.loads((parent / "report.json").read_text())[
        "findings"
    ][0]["lens"]
    path.write_text(json.dumps(value))
    resolved = runner.invoke(
        cli.app,
        [
            "resolve-recruitment",
            str(parent),
            "--question",
            "trace-caller",
            "--resolution",
            str(path),
        ],
    )
    assert resolved.exit_code == 0, resolved.output
    state = runner.invoke(cli.app, ["recruitment-status", str(parent)])
    assert state.exit_code == 0, state.output
    assert json.loads(state.stdout)["dispositions"][0]["disposition"] == "verified"


async def test_mcp_recruit_resolution_and_discovery_report_separation(surfaces):
    repo, _ = surfaces
    async with Client(mcp_server.server) as client:
        initial = (
            await client.call_tool("glovesoff_start_review", {"repo": str(repo)})
        ).structured_content
        done = await _finish(client, initial["job_id"])
        parent = done["run_dir"]
        started = (
            await client.call_tool(
                "glovesoff_start_recruitment",
                {
                    "run_dir": parent,
                    "request": question(lens="deepseek"),
                },
            )
        ).structured_content
        assert "job_id" in started, started
        done = await _finish(client, started["job_id"])
        assert done["state"] == "complete", done
        report = (
            await client.call_tool(
                "glovesoff_get_report",
                {
                    "job_id": started["job_id"],
                },
            )
        ).structured_content
        assert "error" in report
        assert "glovesoff_get_recruitment" in report["error"]
        state = (
            await client.call_tool(
                "glovesoff_get_recruitment",
                {
                    "run_dir": parent,
                },
            )
        ).structured_content
        assert state["attempts"][0]["response"]["answer"] == ANSWER
        result = (
            await client.call_tool(
                "glovesoff_resolve_recruitment",
                {
                    "run_dir": parent,
                    "question_id": "trace-caller",
                    "resolution": resolution(),
                },
            )
        ).structured_content
        assert result["resolution"]["outcome"] == "answered"


async def test_mcp_recruitment_respects_doctor_busy_and_store_boundary(surfaces, monkeypatch):
    monkeypatch.setattr(mcp_server, "_checking", True)
    result = await mcp_server.glovesoff_start_recruitment("/unreachable", question())
    assert "running" in result["error"]
    monkeypatch.setattr(mcp_server, "_checking", False)
    result = await mcp_server.glovesoff_get_recruitment(str(surfaces[0]))
    assert "run store" in result["error"]
    assert not surfaces[1]  # no repository export on refusal
