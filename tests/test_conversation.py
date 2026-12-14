"""Conversation regression cases. Never contact providers or load a user's settings."""
import json
import os
from pathlib import Path

import pytest
from test_automatic_reviewers import example as example
from test_automatic_reviewers import job
from test_chat_review import CLI, enable
from test_chat_review import repo as repo
from typer.testing import CliRunner

from glovesoff import cli, config, context, mcp_server, permissions, provenance, snapshot


def chat(message, targets, *extra, **facts):
    data = dict(invocation=message, targets=targets, **facts)
    return CliRunner().invoke(cli.app, [*CLI, "--chat", "--preview", *extra],
                              input=json.dumps(data))


TEXT = {"kind": "text", "text": "Keep existing clients working."}


def test_all_direct_forms_same_target(repo, example):
    enable(repo)
    for target in (TEXT, {"kind": "changes"}, {"kind": "code", "path": "app.py"},
                   {"kind": "plan", "path": "plan.md"}):
        outputs = []
        for phrase in ("Gloves Off", "Gloves off on this", "gloves off on THAT!", "/glovesoff",
                       "/gloves-off", "/gloves-off on this", "$gloves-off",
                       "/glovesoff on this", "$glovesoff this.", "/glovesoff this plan",
                       "Gloves-off on the change", "glovesoff that proposal",
                       "Take the gloves off on this plan.",
                       "please gloves off on my draft", "Use Gloves Off for the review.",
                       "use glovesoff", "use gloves-off for the review",
                       "use Gloves Off to review this plan"):
            result = chat(phrase, [target], goal="Keep POST working.")
            assert result.exit_code == 0, result.output
            data = json.loads(result.stdout)
            outputs.append((data["target"], data["kind"], data["capture"], data["focus"]))
            assert data["matched_permission"] == "trusted-chat"
        assert len(set(outputs)) == 1
        assert outputs[0][1] == {"changes": "diff", "text": "plan"}.get(
            target["kind"], target["kind"]
        )
    assert not permissions.pending() and not example[2]


async def test_discussion_and_ambiguous_are_inert(repo, example):
    enable(repo)
    for message, targets, outcome in (
        ("How does Gloves Off work?", [TEXT], "discussion"),
        ("Gloves Off is slow", [TEXT], "discussion"),
        ("The note says “Gloves off on this”", [TEXT], "discussion"),
        ("Do not Gloves off on this", [TEXT], "discussion"),
        ("Gloves off on this nonsense", [TEXT], "discussion"),
        ("The gloves are off now", [TEXT], "discussion"),
        ("Should I use Gloves Off for the review?", [TEXT], "discussion"),
        ("Use Gloves Off for the logo", [TEXT], "discussion"),
        ("Take the gloves off", [TEXT], "discussion"),
        ("Take your gloves off on this plan", [TEXT], "discussion"),
        ("He took the gloves off on that plan", [TEXT], "discussion"),
        ("With the gloves off on this", [TEXT], "discussion"),
        ("Should we Gloves off on the plan?", [TEXT], "discussion"),
        ("Gloves Off", [], "clarify"),
        ("Gloves Off", [TEXT, {"kind": "changes"}], "clarify"),
    ):
        assert json.loads(chat(message, targets).stdout)["outcome"] == outcome
        data = await job(repo, chat={"invocation": message, "targets": targets},
                         preview=True)
        assert data["outcome"] == outcome and not data["dispatched"]
        assert "chat_request" not in data
    assert not permissions.pending() and not example[2]


def test_existing_code_ignores_unrelated_diff(repo):
    (repo / "other.py").write_text("unrelated_value = 192")
    (repo / "test_app.py").write_text("import app")
    with snapshot.materialize(repo, "code") as snap:
        result = context.build(snap, target="app.py")
        assert "unrelated_value" not in result.text
        assert "test_app.py" in result.text and "other.py" not in result.text


def test_preview_explains_native_omissions(repo):
    enable(repo)
    (repo / "heavy.py").write_text("number = 42\n" * 4000)
    (repo / "test_heavy.py").write_text("import heavy")
    p = chat("Gloves Off", [{"kind": "changes"}])
    assert p.exit_code == 0, p.output
    d = json.loads(p.stdout)
    assert "heavy.py" in d["context"]["omitted_from_native_seed"]
    assert "test_heavy.py" in d["context"]["evidence_paths"]


def test_text_outside_git_needs_local_decision(repo, example, tmp_path, monkeypatch):
    folder = tmp_path / "empty"
    folder.mkdir()
    monkeypatch.chdir(folder)
    (folder / "private.txt").write_text("never part of a text review")
    result = chat("Gloves Off", [TEXT])
    assert result.exit_code == 0, result.output
    data = json.loads(result.stdout)
    assert not data.get("chat_request") and data["confirmation"] == "one-time"
    assert data["eligible_current"] == 1 and data["eligible_base"] == 0
    assert "private.txt" not in result.stdout
    assert not permissions.pending() and not example[2]
    blocked = CliRunner().invoke(
        cli.app, [*CLI, "--chat", "--chat-request", data["preview_id"]],
        input=json.dumps({"invocation": "Gloves Off", "targets": [TEXT]}),
    )
    assert blocked.exit_code == 2 and json.loads(blocked.stdout)["repeat_exact_input"]
    assert "--resume" not in blocked.stderr and "preview" in blocked.stderr
    assert not example[2]


async def test_mcp_auto_council_without_ids(repo, example, monkeypatch):
    settings = example[1]
    settings["runners"]["agy"] = {
        "adapter": "agy", "model": "gemini-4-neon-high", "executable": "/bin/sh",
    }
    settings["lenses"]["agy_review"] = {"runner": "agy"}
    settings["reviewer_selection"]["agy_review"] = "automatic"
    config.write_table(config.global_path(os.environ), settings)
    enable(repo)
    for host, expected in (("codex", "claude_review"), ("claude", "codex_review")):
        monkeypatch.setattr(mcp_server, "_BOUND_HOST", host)
        data = await job(repo, chat={"invocation":"Gloves Off", "targets":[{"kind":"changes"}]},
                         council=True, preview=True)
        assert [r["id"] for r in data["reviewers"]] == [expected, "agy_review"]
        assert data["context"]["read_only_path_guide"]
        assert "app.py" in data["context"]["evidence_paths"]
    assert not example[2]


def test_neutral_context_fields_and_scope(repo):
    enable(repo)
    for extra in ({"diagnosis": "I think the cause is X"}, {"paths": ["../outside"]},
                  {"transcript": "unrelated"}, {"goal":"I think the cause is Y"}):
        assert chat("Gloves Off", [{"kind":"changes"}], **extra).exit_code == 2
    with snapshot.materialize(repo, "plan", target="plan.md") as snap:
        result = context.build(snap, target="plan.md", focus="Keep app.py compatible")
        assert "app.py" in result.evidence_paths and "other.md" not in result.evidence_paths


def test_standalone_freshness_without_git(tmp_path):
    d = tmp_path / "text"
    d.mkdir()
    with snapshot.materialize(d, "plan", target=snapshot.CHAT_FILE, plan_only=True,
                              chat_text="Synthetic standalone") as s:
        run = tmp_path / "result"
        run.mkdir()
        (run / "manifest.json").write_text(json.dumps(s.manifest()))
        (run / "context.md").write_text(context.build(s,target=snapshot.CHAT_FILE).text)
        provenance.write_record(run, s.fingerprint, d)
    assert provenance.check(run)[0] == "current"
    (run / "context.md").write_text("tampered")
    assert provenance.check(run)[0] == "unknown"


async def test_standalone_preview_approval_and_replay(repo, example, tmp_path, monkeypatch):
    from test_automatic_reviewers import decide
    from test_chat_review import BRIEF, EXCERPT

    folder = tmp_path / "scratch"
    folder.mkdir()
    folder = folder.resolve()
    packet = {"invocation": "Gloves Off", "targets": [{"kind": "text", "text": EXCERPT}],
              "goal": BRIEF}
    monkeypatch.setenv("GLOVESOFF_MCP_ROOTS", str(repo))
    assert "error" in await job(folder, chat=packet, preview=True)
    monkeypatch.setenv("GLOVESOFF_MCP_ROOTS", str(folder))

    def forbidden(*args, **kwargs):
        raise AssertionError("text outside a checkout must not need a Git binary")

    monkeypatch.setattr(mcp_server, "_git_locations", forbidden)
    preview = await job(folder, chat=packet, preview=True)
    assert "preview_id" in preview and "chat_request" not in preview, preview
    key = preview["preview_id"]
    blocked = await job(folder, chat=packet, chat_request=key)
    assert blocked["outcome"] == "blocked" and blocked["repeat_exact_input"], blocked
    ticket, = permissions.pending()
    assert EXCERPT not in str(ticket) and BRIEF not in str(ticket)
    decide(ticket.id, monkeypatch)
    for changed in ({"goal": "Different"}, {"targets": [TEXT]}):
        result = await job(folder, chat={**packet, **changed}, chat_request=key)
        assert result["outcome"] == "blocked" and not example[2]
    result = await job(folder, chat=packet, chat_request=key)
    assert result["outcome"] == "complete", result
    assert provenance.check(Path(result["run_dir"]))[0] == "current"
    assert (await mcp_server.glovesoff_verify(result["run_dir"]))["state"] == "current"
    replay = await job(folder, chat=packet, chat_request=key)
    assert replay["outcome"] == "blocked" and example[2] == ["claude_review"]
    monkeypatch.setenv("GLOVESOFF_MCP_ROOTS", str(repo))
    assert "error" in await mcp_server.glovesoff_verify(result["run_dir"])


@pytest.fixture
def plain(repo, tmp_path):
    """A folder that is not a Git project, inside a folder that can be approved."""
    folder = tmp_path.resolve() / "Work" / "notes"
    folder.mkdir(parents=True)
    return folder


def standalone(**extra):
    from test_chat_review import BRIEF, EXCERPT

    return {"invocation": "Gloves Off", "targets": [{"kind": "text", "text": EXCERPT}],
            "goal": BRIEF, **extra}


@pytest.mark.parametrize("form", ["packet", "excerpt"])
async def test_a_saved_folder_covers_text_outside_git(plain, example, form):
    from test_chat_review import BRIEF, EXCERPT

    enable(plain.parent)
    inputs = ({"chat": standalone()} if form == "packet"
              else {"automatic": True, "chat_text": EXCERPT, "focus": BRIEF})
    data = await job(plain, **inputs, preview=True)
    assert data["matched_permission"] == "trusted-chat", data
    key = data["chat_request"]
    inputs.pop("chat_text", None)
    result = await job(plain, **inputs, chat_request=key)
    assert result["outcome"] == "complete", result
    replay = await job(plain, **inputs, chat_request=key)
    assert replay.get("outcome") == "blocked" or "error" in replay
    assert example[2] == ["claude_review"] and not permissions.pending()


async def test_code_outside_git_still_refuses(plain, example):
    enable(plain.parent)
    packet = {"invocation": "Gloves Off", "targets": [{"kind": "changes"}]}
    assert "not a git repository" in (await job(plain, chat=packet, preview=True))["error"]


@pytest.mark.parametrize("change", ["elsewhere", "plans", "private", "signed", "off"])
async def test_text_outside_git_asks_without_a_matching_permission(
    plain, repo, example, change,
):
    from glovesoff import chat_review, private

    if change == "elsewhere":
        enable(repo)
    elif change == "signed":
        chat_review.save(chat_review.proposal(plain.parent, "code",
                                              signers={"codex": "ab" * 32}))
    elif change != "off":
        enable(plain.parent, "plans" if change == "plans" else "code")
    if change == "private":
        private.save([str(plain)])
    data = await job(plain, chat=standalone(), preview=True)
    assert "chat_request" not in data, data
    result = await job(plain, chat=standalone(), chat_request=data["preview_id"])
    assert result["approval_required"] and not example[2]


@pytest.mark.parametrize("change", ["text", "git", "off", "private", "expiry"])
async def test_a_change_after_preview_outside_git_sends_nothing(
    plain, example, monkeypatch, change,
):
    from glovesoff import chat_review, private

    enable(plain.parent)
    packet = standalone()
    key = (await job(plain, chat=packet, preview=True))["chat_request"]
    if change == "text":
        packet = standalone(goal="Different")
    elif change == "git":
        (plain.parent / ".git").mkdir()
    elif change == "off":
        chat_review.disable()
    elif change == "private":
        private.save(["notes"])
    else:
        monkeypatch.setattr(chat_review.time, "time",
                            lambda: int(key.split("-")[1]) + 601)
    result = await job(plain, chat=packet, chat_request=key)
    assert result.get("outcome") == "blocked" or "error" in result, result
    assert not example[2] and not permissions.pending()


def test_cli_text_outside_git_uses_the_saved_folder(plain, example, monkeypatch):
    monkeypatch.chdir(plain)
    enable(plain.parent)
    target = standalone()["targets"]
    result = chat("Gloves Off", target, goal=standalone()["goal"])
    assert result.exit_code == 0, result.output
    key = json.loads(result.stdout)["chat_request"]
    sent = CliRunner().invoke(cli.app, [*CLI, "--chat", "--chat-request", key],
                              input=json.dumps(standalone()))
    assert sent.exit_code == 0, sent.output
    assert example[2] == ["claude_review"]


async def test_untrusted_project_still_requires_exact_approval(repo, example):
    packet = {"invocation": "Gloves Off", "targets": [{"kind": "changes"}]}
    data = await job(repo, chat=packet, preview=True)
    assert "chat_request" not in data and not permissions.pending()
    result = await job(repo, chat=packet, chat_request=data["preview_id"])
    assert result["approval_required"] and not example[2]
    (repo / "app.py").write_text("new change")
    result = await job(repo, chat=packet, chat_request=data["preview_id"])
    assert result["outcome"] == "blocked" and not example[2]
    assert len(permissions.pending()) == 1


async def test_partial_council_disclosed_in_status_and_report(repo, example, monkeypatch):
    from dataclasses import replace

    from glovesoff import pi_engine

    settings = example[1]
    settings["runners"]["agy"] = {
        "adapter": "agy", "model": "gemini-4-neon-high", "executable": "/bin/sh",
    }
    settings["lenses"]["agy_review"] = {"runner": "agy"}
    config.write_table(config.global_path(os.environ), settings)
    enable(repo)

    async def fake(self, task):
        ok = task.lens.name == "claude_review"
        return replace(pi_engine._initial(task), status="completed" if ok else "failed",
                       usable=ok, diagnostic="" if ok else "provider offline", metadata={})

    monkeypatch.setattr(pi_engine.Runner, "investigate", fake)
    packet = {"invocation": "Gloves off on this", "targets": [{"kind": "changes"}]}
    data = await job(repo, chat=packet, preview=True, council=True)
    result = await job(repo, chat=packet, council=True, chat_request=data["chat_request"])
    assert result["state"] == "complete" and result["outcome"] == "partial", result
    folder = Path(result["run_dir"])
    report = json.loads((folder / "report.json").read_text())
    assert report["outcome"] == "partial" and report["coverage"]["usable"] == 1
    assert report["coverage"]["failed"][0]["id"] == "agy_review"
    assert "Partial review" in (folder / "report.md").read_text()


def test_read_only_paths_for_limited_tools_and_untrusted_exclusions(repo):
    (repo / "tests").mkdir()
    (repo / "tests/test_api.py").write_text("from app import add")
    (repo / "unrelated.py").write_text("pass")
    (repo / "private.bin").write_bytes(b"\x00bad")
    with snapshot.materialize(repo, "code") as snap:
        seed = context.build(snap, target="app.py", limited_tools=True)
        assert "tests/test_api.py" in seed.evidence_paths
        assert "unrelated.py" not in seed.evidence_paths
        assert "private.bin" not in seed.evidence_paths
        assert context.coverage(seed, snap)["excluded_current"] > 0
        whole = context.build(snap, limited_tools=True)
        assert "app.py" in whole.evidence_paths and "unrelated.py" in whole.evidence_paths
