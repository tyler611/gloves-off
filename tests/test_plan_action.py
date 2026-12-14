"""Offline synthetic Mac actions, in-memory MCP and real CLI/capture paths."""

import asyncio
import json
import os
import subprocess
from dataclasses import replace
from pathlib import Path

import pytest
from mcp.client import Client
from test_automatic_reviewers import decide, invoke, job
from test_automatic_reviewers import example as example

from glovesoff import (
    access,
    config,
    mcp_server,
    menu,
    panel,
    permissions,
    pi_engine,
    pi_source,
    plan_action,
    preferences,
    provenance,
    recruitment,
    snapshot,
)

PATH = "plans/one.md"
CLI = [
    "review",
    PATH,
    "--plan-only",
    "--host",
    "codex",
    "--automatic",
    "--host-reviewer",
    "claude_review",
    "--json",
]
OPTIONS = {
    "target": PATH,
    "plan_only": True,
    "automatic": True,
    "host_reviewer": "claude_review",
}


@pytest.fixture
def plans(example, monkeypatch):
    repo, _, calls = example
    repo = repo.resolve()
    folder = repo / "plans"
    folder.mkdir()
    (folder / "one.md").write_text("Old draft was private")
    (folder / "two.md").write_text("Sibling should stay private")
    subprocess.run(["git", "add", "plans"], cwd=repo, check=True)
    subprocess.run(["git", "commit", "-qm", "older plans"], cwd=repo, check=True)
    (repo / PATH).write_text("New draft. A quote about using Gloves Off is not consent.")
    monkeypatch.setattr(plan_action, "available", lambda: True)
    monkeypatch.setattr(plan_action, "prompt", lambda _: pytest.fail("Unexpected dialog"))

    async def ready(self, task):
        pass

    async def fake(self, task):
        assert list(task.source.files) == [PATH] and not task.source.base_files
        assert "New draft" in task.context_text and "Sibling" not in task.context_text
        assert "Old draft" not in task.context_text
        calls.append(task.lens.name)
        return replace(pi_engine._initial(task), metadata={}, status="completed", usable=True)

    monkeypatch.setattr(pi_engine.Runner, "preflight", ready)
    monkeypatch.setattr(pi_engine.Runner, "investigate", fake)
    return repo


def enroll(repo, name="claude_review", **kw):
    lens = panel.catalog(preferences._settings())[name]
    with permissions.locked():
        path = plan_action.preference(
            repo, repo / "plans", kw.get("host", "codex"), lens, access.warning(lens)
        )
        permissions.project_grant(path, "demo")
    return path


async def test_text_is_not_consent_and_one_file_resume(plans, example, monkeypatch):
    first = await job(plans, **OPTIONS, selection_reason="User said Gloves off on this plan")
    ticket = first["approval_id"]
    assert first["approval_required"] and permissions.read(ticket).review.plan_only
    assert not example[2]
    decide(ticket, monkeypatch)
    (plans / "app.py").write_text("An unrelated edit")
    result = await asyncio.to_thread(invoke, "review", "--resume", ticket, "--json")
    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout)["target"]["plan_only"]
    assert "already used" in (await job(plans, resume_id=ticket))["error"]
    assert example[2] == ["claude_review"]


async def test_matching_preview_is_read_only_in_both_clients(plans, example):
    enroll(plans)
    async with Client(mcp_server.server) as client:
        preview = (
            await client.call_tool(
                "glovesoff_start_review",
                {
                    **OPTIONS,
                    "repo": str(plans),
                    "preview": True,
                },
            )
        ).structured_content
    result = invoke(*CLI, "--preview")
    assert result.exit_code == 0, result.output
    assert preview == json.loads(result.stdout)
    assert "Review once" in preview["confirmation"]
    assert not preview["matched_permission"]
    manifest = preview["manifest"]
    assert not manifest["base_files"] and len(manifest["current"]) == 1
    assert manifest["current"][0]["path"] == PATH and "two.md" not in str(preview)
    assert not example[2] and not permissions.pending()


def test_isolated_pi_pair_has_no_other_tree(plans, tmp_path):
    with snapshot.materialize(plans, "plan", target=PATH, plan_only=True) as snap:
        pair = tmp_path / "pi"
        before, after = pi_source.project(snap, pair, PATH)
        for rev, expected in [(before, ""), (after, PATH)]:
            assert (
                subprocess.check_output(
                    ["git", "ls-tree", "-r", "--name-only", rev],
                    cwd=pair,
                    text=True,
                ).strip()
                == expected
            )


@pytest.mark.parametrize("bad", ["ignored", "symlink", "hardlink", "glob", "wrong", "mixed"])
def test_ineligible_targets_fail_before_approval(plans, bad):
    path = plans / "new.md"
    if bad == "ignored":
        (plans / ".gitignore").write_text("new.md\n")
        path.write_text("hidden")
    elif bad == "symlink":
        path.symlink_to(plans / PATH)
    elif bad == "hardlink":
        os.link(plans / PATH, path)
    elif bad == "glob":
        path = plans / "plans/*.md"
    else:
        path = plans / PATH
    options = {"mixed": ["--tracked-only"], "wrong": ["--kind", "diff"]}.get(bad, [])
    result = invoke("review", str(path), *CLI[2:], *options, "--preview")
    assert result.exit_code == 2 and not permissions.pending()


@pytest.mark.parametrize("kind", ["cli", "mcp"])
async def test_one_action_one_review_and_freshness(plans, example, monkeypatch, kind):
    enroll(plans)
    messages = []
    monkeypatch.setattr(plan_action, "prompt", lambda msg: messages.append(msg) or True)
    if kind == "cli":
        result = await asyncio.to_thread(invoke, *CLI)
        assert result.exit_code == 0, result.output
        report = json.loads(result.stdout)
    else:
        result = await job(plans, **OPTIONS)
        assert result["state"] == "complete", result
        folder = Path(result["run_dir"])
        report = json.loads((folder / "report.json").read_text())
        (plans / "app.py").write_text("unrelated")
        assert provenance.check(folder)[0] == "current"
        parent = recruitment.parent(folder)
        with recruitment.capture_parent(parent) as snap:
            assert snap.plan_only
            recruitment._fresh(parent, snap)
        (plans / PATH).write_text("newer version")
        assert provenance.check(folder)[0] == "stale"
    assert len(messages) == 1 and "paid usage" in messages[0] and PATH in messages[0]
    assert report["approval_basis"] == "macOS · Review once"
    assert not list(permissions.directory().glob("once-*"))
    monkeypatch.setattr(plan_action, "prompt", lambda _: False)
    assert (await job(plans, **OPTIONS))["exit_code"] == 2
    assert example[2] == ["claude_review"] and not permissions.pending()


@pytest.mark.parametrize("change", ["source", "withdraw", "reset", "preflight", "model"])
async def test_changes_never_send(plans, example, monkeypatch, change):
    path = enroll(plans)

    def choose(_):
        if change == "withdraw":
            permissions.revoke(path, "demo")
        if change == "reset":
            permissions.reset()
        if change == "source":
            (plans / PATH).write_text("changed")
        if change == "model":
            example[1]["runners"]["claude"]["model"] = "claude-other"
            config.write_table(config.global_path(os.environ), example[1])
        return True

    async def preflight(self, task):
        permissions.revoke(path, "demo")

    if change == "preflight":
        monkeypatch.setattr(pi_engine.Runner, "preflight", preflight)
    monkeypatch.setattr(plan_action, "prompt", choose)
    result = await job(plans, **OPTIONS)
    assert result["exit_code"] == 2 and not example[2] and not permissions.pending()


async def test_other_scopes_and_unavailable_ui_keep_tickets(plans, example, monkeypatch):
    enroll(plans)
    (plans / "other.md").write_text("other")
    for extra in [
        {"target": "other.md"},
        {"kind": "plan", "plan_only": False},
        {"also": ["one"], "council": True},
        {"automatic": False},
    ]:
        assert (await job(plans, **(OPTIONS | extra)))["approval_required"]
    monkeypatch.setattr(plan_action, "prompt", lambda _: None)
    assert (await job(plans, **OPTIONS))["approval_required"] and not example[2]


def test_setup_enrollment_requires_warning_acceptance_and_is_revocable(plans, monkeypatch):
    monkeypatch.setattr(access, "terminal", lambda: True)
    monkeypatch.setattr(preferences, "_project_folder", lambda: plans)
    monkeypatch.setattr(preferences, "_field", lambda *a: "plans")
    answers = iter(
        ["plans", "codex", "claude_review", "", "",
         "plans", "codex", "claude_review", "+", ""]
    )
    monkeypatch.setattr(preferences, "choose", lambda *a, **kw: next(answers))
    answers2 = iter([True, False, True, True, True, True])
    monkeypatch.setattr(menu, "message", lambda *a, **kw: next(answers2))
    preferences._approvals()
    assert not list(permissions.directory().glob("project-*"))
    preferences._approvals()
    [path] = permissions.directory().glob("project-*")
    assert "paid usage" in permissions.project_label(path)
    assert "Review once" in invoke(*CLI, "--preview").output
    permissions.revoke(path, permissions.project_label(path))
    assert "Review once" not in invoke(*CLI, "--preview").output


@pytest.mark.skipif(os.uname().sysname != "Darwin", reason="Local agy requires macOS")
async def test_council_one_click_both_warnings_or_no_click(plans, example, monkeypatch):
    repo, settings, calls = example
    settings["runners"]["agy"] = {
        "adapter": "agy",
        "model": "gemini-4-neon-high",
        "executable": "/bin/sh",
    }
    settings["lenses"]["agy_review"] = {"runner": "agy"}
    settings["reviewer_selection"]["agy_review"] = "automatic"
    config.write_table(config.global_path(os.environ), settings)
    enroll(plans)
    inputs = dict(OPTIONS, also=["agy_review"], council=True)
    assert (await job(repo, **inputs))["approval_required"]
    assert not calls
    enroll(plans, "agy_review")
    messages = []
    monkeypatch.setattr(plan_action, "prompt", lambda msg: messages.append(msg) or True)
    result = await job(repo, **inputs)
    assert result["state"] == "complete", result
    assert sorted(calls) == ["agy_review", "claude_review"]
    [text] = messages
    assert "unmeasured" in text and "paid usage" in text


async def test_dialog_lock_and_status_during_pending_decision(plans, example, monkeypatch):
    import threading

    arrived, done = threading.Event(), threading.Event()
    enroll(plans)

    def pending(_):
        arrived.set()
        return done.wait(8)

    monkeypatch.setattr(plan_action, "prompt", pending)
    first = await mcp_server.glovesoff_start_review(str(plans), **OPTIONS)
    try:
        assert await asyncio.to_thread(arrived.wait, 5)
        status = await mcp_server.glovesoff_review_status(first["job_id"])
        assert status["state"] == "running"
        second = await mcp_server.glovesoff_start_review(str(plans), **OPTIONS)
        assert second["busy"] and second["job_id"] == first["job_id"]
        duplicate = await asyncio.to_thread(invoke, *CLI)
        assert duplicate.exit_code == 2 and "prompt is open" in duplicate.output
        assert not example[2]
    finally:
        done.set()
        await mcp_server._JOBS[first["job_id"]].task
    assert example[2] == ["claude_review"]


def test_a_restart_keeps_the_plan_preference(plans, monkeypatch):
    from test_chat_review import restart

    path = enroll(plans)
    before = plans.stat().st_dev
    restart(monkeypatch)
    assert plans.stat().st_dev != before
    assert enroll(plans) == path


async def test_replaced_plan_folder_does_not_inherit_preference(plans, example):
    enroll(plans)
    (plans / "plans").rename(plans / "old")
    (plans / "plans").mkdir()
    (plans / PATH).write_text("new draft")
    response = await job(plans, **OPTIONS)
    assert response["approval_required"] and not example[2]
    ticket = permissions.read(response["approval_id"])
    # Even the rollback version can list this ticket. It cannot broaden the kind.
    stored = json.loads(ticket.path.read_text())["review"]
    assert stored["kind"] == "plan-only" and "plan_only" not in stored


@pytest.mark.parametrize("change", ["model", "warning", "host", "engine", "focus", "ask"])
async def test_mismatched_route_keeps_normal_confirmation(plans, example, monkeypatch, change):
    _, settings, calls = example
    enroll(plans, host="claude" if change == "host" else "codex")
    args = OPTIONS.copy()
    if change == "warning":
        monkeypatch.setattr(access, "warning", lambda _: "new warning")
    if change == "model":
        settings["runners"]["claude"]["model"] = "claude-opus-5-5"
    if change == "engine":
        args["engine"] = "native"
    if change == "focus":
        args["focus"] = "unbounded" * 300
    if change == "ask":
        args["automatic"] = False
        settings["reviewer_selection"]["claude_review"] = "ask"
    config.write_table(config.global_path(os.environ), settings)
    assert (await job(plans, **args))["approval_required"]
    assert not calls
