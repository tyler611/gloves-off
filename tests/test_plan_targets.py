"""Plan identity, complete evidence and follow-ups through real captures and surfaces."""

import hashlib
import json
import subprocess

import pytest
from mcp.client import Client
from test_cli_runners import compose
from test_cli_runners import fake_cli as fake_cli
from test_mcp_server import _finish
from test_recruitment import ANSWER, SETTINGS, hashes, question, resolution, responder
from test_recruitment_surfaces import surfaces as surfaces
from test_recruitment_surfaces import workspace as workspace
from typer.testing import CliRunner

from glovesoff import (
    cli,
    context,
    mcp_server,
    panel,
    prompts,
    provenance,
    recruitment,
    review,
    run,
    snapshot,
    tools,
)

PLAN = "# Arithmetic migration\n\n## Step 1\nReplace addition with subtraction in app.py.\n"
FINDING = {
    "claim": "Step 1 breaks addition",
    "failure_scenario": "Implementing Step 1 makes add(2, 1) return 1 instead of 3.",
    "severity": "HIGH", "confidence": "high",
    "anchor": {"kind": "plan", "plan_section": "Step 1"},
}


async def discover(repo, root, seen, **kwargs):
    return await review.review(
        repo, target="plan.md", kind="plan", settings=SETTINGS,
        lens_call=responder({"findings": [FINDING]}, seen), run_root=root, **kwargs,
    )


@pytest.mark.parametrize("committed", [False, True])
async def test_plan_is_supplied_whole_and_bound_even_without_a_diff(
    git_repo, tmp_path, committed,
):
    plan = PLAN + "Supporting explanation.\n" * 2000 + "END OF COMPLETE PLAN\n"
    (git_repo / "plan.md").write_text(plan)
    if committed:
        subprocess.run(["git", "add", "plan.md"], cwd=git_repo, check=True)
        subprocess.run(["git", "commit", "-qm", "plan"], cwd=git_repo, check=True)
    seen = []
    result = await discover(git_repo, tmp_path / "runs", seen)
    assert len(seen) == 1 and plan in seen[0]
    assert "## Changes" not in seen[0]
    payload = json.loads((result.run_dir / "report.json").read_text())
    assert payload["target"]["artifact"] == {
        "path": "plan.md", "digest": hashlib.sha256(plan.encode()).hexdigest(),
        "size": len(plan.encode()), "mode": "100644",
    }
    assert payload["target"]["kind"] == "plan" and payload["omitted"] == []
    markdown = (result.run_dir / "report.md").read_text()
    assert "plan.md" in markdown and "Step 1" in markdown
    assert provenance.check(result.run_dir)[0] == "current"
    (git_repo / "plan.md").write_text(plan + "Revised requirement.\n")
    assert provenance.check(result.run_dir)[0] == "stale"


def test_plan_context_and_native_reads_use_capture_after_live_file_changes(git_repo):
    (git_repo / "plan.md").write_text(PLAN)
    with snapshot.materialize(git_repo, "plan") as snap:
        (git_repo / "plan.md").write_text("Different proposal\n")
        built = context.build(snap, target="plan.md")
        receipt = tools.read_file(tools.ToolContext(
            snap.root, None, snap.base_ref, snap.head_ref, snap.files, snap.base_files,
        ), "plan.md")
        assert PLAN in built.text and "Different proposal" not in built.text
        assert receipt.ok and "Step 1" in receipt.text
        assert receipt.digest == hashlib.sha256(PLAN.encode()).hexdigest()


@pytest.mark.parametrize("shape", [
    "missing", "empty", "directory", "symlink", "ancestor_symlink", "ignored",
    "credential", "binary", "oversized", "secret", "over_context",
])
async def test_unusable_plan_refuses_before_any_vendor_preflight(
    git_repo, tmp_path, fake_cli, monkeypatch, shape,
):
    executable, log = fake_cli
    composed = compose(git_repo, executable)
    target = "plan.md"
    plan = git_repo / target
    plan.write_text(PLAN)
    if shape == "missing":
        plan.unlink()
    elif shape == "empty":
        plan.write_text(" \n")
    elif shape == "directory":
        plan.unlink()
        plan.mkdir()
    elif shape == "symlink":
        plan.unlink()
        plan.symlink_to(git_repo / "app.py")
    elif shape == "ancestor_symlink":
        (git_repo / "alias").symlink_to(git_repo, target_is_directory=True)
        target = "alias/plan.md"
    elif shape == "ignored":
        (git_repo / ".gitignore").write_text("plan.md\n")
    elif shape == "credential":
        target = ".env"
        (git_repo / target).write_text(PLAN)
    elif shape == "binary":
        plan.write_bytes(b"\x00proposal")
    elif shape == "oversized":
        monkeypatch.setattr(snapshot, "MAX_FILE_BYTES", 20)
    elif shape == "secret":
        plan.write_text(PLAN + "sk-" + "a" * 40)
    elif shape == "over_context":
        composed.settings["max_context_bytes"] = 262144
        plan.write_text(PLAN * 5000)
    with pytest.raises((context.ContextError, review.ReviewError)):
        await review.review(
            git_repo, target=target, kind="plan", settings=composed.settings,
            runners=composed.runners, run_root=tmp_path / "runs",
        )
    assert not log.exists() and not (tmp_path / "runs").exists()


@pytest.mark.parametrize("target", [None, "", "../outside.md", ".git/config"])
async def test_plan_requires_an_explicit_repository_source_file(git_repo, tmp_path, target):
    seen = []
    with pytest.raises((review.ReviewError, context.ContextError)):
        await review.review(
            git_repo, target=target, kind="plan", settings=SETTINGS,
            lens_call=responder({"findings": []}, seen), run_root=tmp_path / "runs",
        )
    assert not seen


async def test_nested_invocation_normalizes_plan_path(git_repo, tmp_path):
    folder = git_repo / "docs"
    folder.mkdir()
    (folder / "plan.md").write_text(PLAN)
    result = await discover(folder, tmp_path / "runs", [])
    payload = json.loads((result.run_dir / "report.json").read_text())
    assert payload["target"]["path"] == "docs/plan.md"


async def test_missing_nested_plan_never_falls_back_to_root(git_repo, tmp_path):
    (git_repo / "plan.md").write_text(PLAN)
    nested = git_repo / "nested"
    nested.mkdir()
    seen = []
    with pytest.raises(context.ContextError, match="unavailable"):
        await discover(nested, tmp_path / "runs", seen)
    assert not seen


async def test_plan_accepts_repository_prefix_alias_but_not_in_tree_links(git_repo, tmp_path):
    (git_repo / "plan.md").write_text(PLAN)
    alias = tmp_path / "repo-alias"
    alias.symlink_to(git_repo, target_is_directory=True)
    result = await review.review(
        git_repo, target=str(alias / "plan.md"), kind="plan", settings=SETTINGS,
        lens_call=responder({"findings": [FINDING]}, []), run_root=tmp_path / "runs",
    )
    assert json.loads((result.run_dir / "report.json").read_text())["target"]["path"] == (
        "plan.md"
    )


async def test_plan_rejects_symlink_before_dotdot_can_erase_it(git_repo, tmp_path):
    (git_repo / "plan.md").write_text(PLAN)
    (git_repo / "inner" / "child").mkdir(parents=True)
    (git_repo / "inner" / "plan.md").write_text("# Different plan\n")
    (git_repo / "alias").symlink_to("inner/child")
    seen = []
    with pytest.raises(review.ReviewError, match="symlink"):
        await review.review(
            git_repo, target="alias/../plan.md", kind="plan", settings=SETTINGS,
            lens_call=responder({"findings": []}, seen), run_root=tmp_path / "runs",
        )
    assert not seen


async def test_plan_parent_relative_path_keeps_its_meaning(git_repo, tmp_path):
    (git_repo / "plan.md").write_text(PLAN)
    (git_repo / "nested").mkdir()
    result = await review.review(
        git_repo / "nested", target="../plan.md", kind="plan", settings=SETTINGS,
        lens_call=responder({"findings": []}, []), run_root=tmp_path / "runs",
    )
    assert json.loads((result.run_dir / "report.json").read_text())["target"]["path"] == (
        "plan.md"
    )


async def test_api_plan_refuses_instead_of_dropping_initial_tools(git_repo, tmp_path):
    (git_repo / "plan.md").write_text(PLAN)
    lens = panel.dispatch_plan(SETTINGS).lenses[0]
    with snapshot.materialize(git_repo, "plan") as snap:
        built = context.build(snap, target="plan.md")
        payload = run.prepare_request(
            lens.model,
            [{"role": "user", "content": prompts.build_lens_prompt(lens.stance, built.text)}],
            remaining=None, token_cap=None, with_tools=True, finalizing=False,
            context_bytes=262144, profile=lens.profile, request_options=lens.options,
            max_output_tokens=lens.max_output_tokens,
        )
    cap = run.request_bytes(payload) + 1023  # One byte short of the initial tool margin.
    assert built.byte_count < cap
    seen = []
    with pytest.raises(review.ReviewError, match=r"plan.*tools"):
        await review.review(
            git_repo, target="plan.md", kind="plan",
            settings={**SETTINGS, "max_context_bytes": cap},
            lens_call=responder({"findings": []}, seen), run_root=tmp_path / "runs",
        )
    assert not seen and not (tmp_path / "runs").exists()


async def test_api_plan_recruitment_requires_tools_before_reserving(git_repo, tmp_path):
    (git_repo / "plan.md").write_text(PLAN)
    result = await discover(git_repo, tmp_path / "runs", [])
    seen = []
    with pytest.raises(review.ReviewError, match=r"plan.*tools"):
        await recruitment.recruit(
            result.run_dir, question(), settings={**SETTINGS, "max_requests": 1},
            lens_call=responder({"answer": ANSWER}, seen),
        )
    assert not seen
    assert not (result.run_dir / "recruitment" / "session.json").exists()
    assert not (result.run_dir / "recruitment" / "trace-caller").exists()


@pytest.mark.parametrize("changed_file", ["app.py", "plan.md"])
async def test_plan_recruitment_preserves_original_and_refuses_changed_source(
    git_repo, tmp_path, changed_file,
):
    (git_repo / "plan.md").write_text(PLAN)
    result = await discover(git_repo, tmp_path / "runs", [])
    original = hashes(result.run_dir)
    seen = []
    recruited = await recruitment.recruit(
        result.run_dir, question(), settings=SETTINGS,
        lens_call=responder({"answer": ANSWER}, seen),
    )
    assert PLAN in seen[0] and recruited.response["answer"] == ANSWER
    recruitment.resolve(result.run_dir, "trace-caller", resolution())
    assert hashes(result.run_dir) == original
    (git_repo / changed_file).write_text("changed reviewed source\n")
    assert provenance.check(result.run_dir)[0] == "stale"
    with pytest.raises(review.ReviewError, match="stale"):
        recruitment.resolve(result.run_dir, "trace-caller", resolution(revision=2))
    with pytest.raises(review.ReviewError, match="stale"):
        await recruitment.recruit(
            result.run_dir, question(question_id="next"), settings=SETTINGS,
            lens_call=responder({"answer": ANSWER}, seen),
        )
    assert len(seen) == 1


@pytest.mark.parametrize("damage", ["absent", "digest", "path", "manifest"])
async def test_recruitment_refuses_invalid_plan_binding(git_repo, tmp_path, damage):
    (git_repo / "plan.md").write_text(PLAN)
    result = await discover(git_repo, tmp_path / "runs", [])
    report_file = result.run_dir / "report.json"
    payload = json.loads(report_file.read_text())
    if damage == "absent":
        del payload["target"]["artifact"]
    elif damage == "digest":
        payload["target"]["artifact"]["digest"] = "0" * 64
    elif damage == "path":
        payload["target"]["path"] = "app.py"
    else:
        manifest_file = result.run_dir / "manifest.json"
        manifest = json.loads(manifest_file.read_text())
        manifest["current"] = []
        manifest_file.write_text(json.dumps(manifest))
    report_file.write_text(json.dumps(payload))
    with pytest.raises(review.ReviewError, match="plan"):
        recruitment.parent(result.run_dir)


async def test_plan_followup_context_overflow_does_not_reserve_slot(git_repo, tmp_path):
    (git_repo / "plan.md").write_text(PLAN * 500)
    result = await discover(git_repo, tmp_path / "runs", [])
    seen = []
    with pytest.raises((review.ReviewError, context.ContextError)):
        await recruitment.recruit(
            result.run_dir, question(), settings={**SETTINGS, "max_context_bytes": 2000},
            lens_call=responder({"answer": ANSWER}, seen),
        )
    assert not seen
    assert not (result.run_dir / "recruitment" / "session.json").exists()
    assert not (result.run_dir / "recruitment" / "trace-caller").exists()


def test_cli_plan_uses_production_composition(surfaces):
    repo, seen = surfaces
    (repo / "plan.md").write_text(PLAN)
    result = CliRunner().invoke(cli.app, ["review", "plan.md", "--kind", "plan", "--json"])
    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout)["target"]["artifact"]["path"] == "plan.md"
    assert seen and all(PLAN in prompt for prompt in seen)


async def test_mcp_plan_and_followup_use_production_composition(surfaces):
    repo, seen = surfaces
    (repo / "plan.md").write_text(PLAN)
    async with Client(mcp_server.server) as client:
        started = (await client.call_tool("glovesoff_start_review", {
            "repo": str(repo), "target": "plan.md", "kind": "plan",
        })).structured_content
        done = await _finish(client, started["job_id"])
        assert done["state"] == "complete", done
        followup = (await client.call_tool("glovesoff_start_recruitment", {
            "run_dir": done["run_dir"], "request": question(lens="deepseek"),
        })).structured_content
        done = await _finish(client, followup["job_id"])
        assert done["state"] == "complete", done
    assert seen and all(PLAN in prompt for prompt in seen)


async def test_subscription_plan_and_followup_preserve_full_prompt(
    git_repo, tmp_path, fake_cli,
):
    executable, _ = fake_cli
    composed = compose(git_repo, executable)
    (git_repo / "plan.md").write_text(PLAN)
    result = await review.review(
        git_repo, target="plan.md", kind="plan", settings=composed.settings,
        runners=composed.runners, run_root=tmp_path / "runs",
    )
    assert PLAN in (result.run_dir / "subscription-prompt.md").read_text()
    followup = await recruitment.recruit(
        result.run_dir, question(lens="subscription"), settings=composed.settings,
        runners=composed.runners,
    )
    assert PLAN in (followup.run_dir / "subscription-prompt.md").read_text()
