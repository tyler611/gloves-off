"""The same captured revision reaches API/CLI discovery and recruited investigations."""

import json

import pytest
from mcp.client import Client
from test_cli_runners import compose
from test_cli_runners import fake_cli as fake_cli
from test_mcp_server import _finish
from test_recruitment import question, resolution
from test_recruitment_surfaces import surfaces as surfaces
from test_recruitment_surfaces import workspace as workspace
from test_revision_targets import commit
from typer.testing import CliRunner

from glovesoff import cli, mcp_server, provenance, recruitment, review


def test_cli_range_uses_production_composition(surfaces):
    repo, seen = surfaces
    head = commit(repo, "def add(a, b):\n    return a - b\n")
    result = CliRunner().invoke(cli.app, ["review", "HEAD^..HEAD", "--json"])
    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout)["target"]["revision"]["head"] == head
    assert seen and all(head in prompt for prompt in seen)


async def test_mcp_revision_path_collision_followup_and_resolution(surfaces, tmp_path):
    repo, seen = surfaces
    head = commit(repo, "def add(a, b):\n    return a - b\n")
    (repo / head).symlink_to(tmp_path)
    async with Client(mcp_server.server) as client:
        started = (
            await client.call_tool(
                "glovesoff_start_review",
                {
                    "repo": str(repo),
                    "target": head,
                    "kind": "commit",
                },
            )
        ).structured_content
        assert "job_id" in started, started
        done = await _finish(client, started["job_id"])
        assert done["state"] == "complete", done
        parent = done["run_dir"]
        commit(repo, "unrelated checkout\n")
        followup = (
            await client.call_tool(
                "glovesoff_start_recruitment",
                {
                    "run_dir": parent,
                    "request": question(lens="deepseek"),
                },
            )
        ).structured_content
        done = await _finish(client, followup["job_id"])
        assert done["state"] == "complete", done
        resolved = (
            await client.call_tool(
                "glovesoff_resolve_recruitment",
                {
                    "run_dir": parent,
                    "question_id": "trace-caller",
                    "resolution": resolution(),
                },
            )
        ).structured_content
        assert resolved["resolution"]["outcome"] == "answered"
    assert all(head in prompt and "unrelated checkout" not in prompt for prompt in seen)


async def test_subscription_revision_and_followup_keep_projection_identity(
    git_repo,
    tmp_path,
    fake_cli,
):
    executable, _ = fake_cli
    composed = compose(git_repo, executable)
    head = commit(git_repo, "def add(a, b):\n    return a - b\n")
    result = await review.review(
        git_repo,
        target=head,
        kind="commit",
        settings=composed.settings,
        runners=composed.runners,
        run_root=tmp_path / "runs",
    )
    commit(git_repo, "different checkout\n")
    followup = await recruitment.recruit(
        result.run_dir,
        question(lens="subscription"),
        settings=composed.settings,
        runners=composed.runners,
    )
    for directory in (result.run_dir, followup.run_dir):
        projection = json.loads((directory / "subscription-source-view.json").read_text())
        assert projection["head"] == head
        assert projection["revision"]["head"] == head
        assert projection["base"] != head
        assert head in (directory / "subscription-prompt.md").read_text()
        assert provenance.check(directory)[0] == "current"


async def test_api_reads_selected_versions_and_retains_receipts(git_repo, tmp_path):
    from test_recruitment import SETTINGS

    from glovesoff.transport import RawResponse, ToolCall, Usage

    head = commit(git_repo, "def add(a, b):\n    return a - b\n")
    (git_repo / "app.py").write_text("wrong live source\n")
    count = 0

    async def call(model, messages, **kwargs):
        nonlocal count
        count += 1
        if count == 1:
            return RawResponse(
                "",
                model,
                Usage(20, 10),
                tool_calls=(
                    ToolCall("current", "read_file", '{"path":"app.py"}'),
                    ToolCall("base", "git_show", '{"path":"app.py"}'),
                    ToolCall("head", "git_show", json.dumps({"path": f"{head}:app.py"})),
                ),
            )
        replies = {m["tool_call_id"]: m["content"] for m in messages if m["role"] == "tool"}
        assert "a - b" in replies["current"] and "a - b" in replies["head"]
        assert "a + b" in replies["base"]
        assert "wrong live source" not in str(replies)
        return RawResponse('{"findings": []}', model, Usage(30, 10))

    result = await review.review(
        git_repo,
        target=head,
        kind="commit",
        settings=SETTINGS,
        lens_call=call,
        run_root=tmp_path / "runs",
    )
    assert count == 2
    events = (result.run_dir / "qwen-events.jsonl").read_text()
    assert '"version": "base"' in events and '"version": "current"' in events


async def test_mcp_verify_authorizes_alternate_stores_before_freshness(
    surfaces, tmp_path, monkeypatch
):
    from pathlib import Path

    repo, _ = surfaces
    monkeypatch.setenv("GLOVESOFF_MCP_ROOTS", str(repo))
    async with Client(mcp_server.server) as client:
        started = (
            await client.call_tool("glovesoff_start_review", {"repo": str(repo)})
        ).structured_content
        done = await _finish(client, started["job_id"])
        assert done["state"] == "complete", done
        objects = repo / ".git/objects"
        external = tmp_path / "outside-objects"
        objects.rename(external)
        (objects / "info").mkdir(parents=True)
        (objects / "info/alternates").write_text(str(external) + "\n")
        # Outside objects really are needed and readable; local CLI source binding still
        # matches. MCP must refuse before it asks that same freshness question.
        assert provenance.check(Path(done["run_dir"]))[0] == "current"
        verified = (
            await client.call_tool(
                "glovesoff_verify",
                {
                    "run_dir": done["run_dir"],
                },
            )
        ).structured_content
        assert "error" in verified and "outside" in verified["error"], verified
        monkeypatch.setenv("GLOVESOFF_MCP_ROOTS", str(tmp_path))
        permitted = (
            await client.call_tool(
                "glovesoff_verify",
                {
                    "run_dir": done["run_dir"],
                },
            )
        ).structured_content
        assert permitted["state"] == "current", permitted


def collision_commit(repo, names):
    import subprocess

    from tests.conftest import run

    for i, name in enumerate(names):
        blob = subprocess.run(
            ["git", "hash-object", "-w", "--stdin"],
            cwd=repo,
            input=f"distinct content {i}\n",
            text=True,
            capture_output=True,
            check=True,
        ).stdout.strip()
        run(["git", "update-index", "--add", "--cacheinfo", "100644", blob, name], repo)
    tree = run(["git", "write-tree"], repo).strip()
    return run(["git", "commit-tree", tree, "-p", "HEAD", "-m", "case paths"], repo).strip()




@pytest.mark.parametrize(
    "names", [("README", "readme"), ("Dir/one", "dir/two"), ("File", "file/child")]
)
@pytest.mark.parametrize("version", ["current", "base"])
async def test_case_collisions_refuse_before_cli_preflight(
    git_repo,
    tmp_path,
    fake_cli,
    names,
    version,
):
    from glovesoff import snapshot

    probe = tmp_path / "CaseProbe"
    probe.write_text("probe")
    insensitive = (tmp_path / "caseprobe").exists()
    probe.unlink()
    revision = collision_commit(git_repo, names)
    executable, log = fake_cli
    composed = compose(git_repo, executable)
    target = revision if version == "current" else f"{revision}..HEAD"
    kind = "commit" if version == "current" else "range"
    if insensitive:
        with pytest.raises(snapshot.SnapshotError, match=r"collid|represent"):
            await review.review(
                git_repo,
                target=target,
                kind=kind,
                settings=composed.settings,
                runners=composed.runners,
                run_root=tmp_path / "runs",
            )
        assert not log.exists(), "unrepresentable source must refuse before vendor preflight"
    else:
        result = await review.review(
            git_repo,
            target=target,
            kind=kind,
            settings=composed.settings,
            runners=composed.runners,
            run_root=tmp_path / "runs",
        )
        projection = json.loads((result.run_dir / "subscription-source-view.json").read_text())
        assert set(names) <= {
            row["path"] for row in projection["files"] if row["version"] == version
        }


async def test_repeated_unicode_directory_is_representable(git_repo, tmp_path, fake_cli):
    names = ("Café/one", "Café/two")
    revision = collision_commit(git_repo, names)
    executable, _ = fake_cli
    composed = compose(git_repo, executable)
    result = await review.review(
        git_repo, target=revision, kind="commit", settings=composed.settings,
        runners=composed.runners, run_root=tmp_path / "runs",
    )
    projection = json.loads((result.run_dir / "subscription-source-view.json").read_text())
    assert set(names) <= {row["path"] for row in projection["files"]}
