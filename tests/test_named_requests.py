"""No live clients. Only this synthetic trusted host holds the fixture signing key."""

import asyncio
import json
import os
from dataclasses import replace

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from test_automatic_reviewers import example as example
from test_automatic_reviewers import job
from test_chat_review import BRIEF, CLI, EXCERPT, enable
from test_chat_review import repo as repo
from typer.testing import CliRunner

from glovesoff import (
    chat_review,
    cli,
    config,
    mcp_server,
    menu,
    named_host,
    permissions,
    pi_engine,
    pi_runtime,
    preferences,
)


def packet(name="Gemini", engine="auto"):
    suffix = "" if engine == "auto" else f" using {engine}"
    return {"invocation": f"Gloves Off with {name}{suffix}", "targets": [{"kind": "changes"}]}


def sign(key, data, challenge):
    signature = key.sign(b"glovesoff.named.v1\x00" + challenge.encode()).hex()
    return dict(data, signature=signature)


def command(data, *args):
    return CliRunner().invoke(cli.app, [*CLI, "--chat", *args], input=json.dumps(data))


def enroll(repo, key, scope="code"):
    public = key.public_key().public_bytes_raw().hex()
    chat_review.save(chat_review.proposal(repo, scope, signers={"codex": public,
                                                               "claude": public}))


@pytest.fixture
def signer(repo, example, monkeypatch):
    monkeypatch.setattr("glovesoff.access.sys.platform", "darwin")
    settings = example[1]
    settings["runners"]["agy"] = {
        "adapter": "agy", "model": "gemini-4-neon-high", "executable": "/bin/sh",
    }
    settings["lenses"]["agy_review"] = {"runner": "agy"}
    settings["reviewer_selection"]["agy_review"] = "automatic"
    config.write_table(config.global_path(os.environ), settings)
    key = Ed25519PrivateKey.generate()
    enroll(repo, key)
    return key


@pytest.mark.parametrize(("name", "engine", "reviewer"), [
    ("Gemini", "auto", "agy_review"), ("AGY", "native", "agy_review"),
    ("agy_review", "native", "agy_review"), ("claude_review", "pi", "claude_review"),
])
async def test_one_named_review_across_clients(repo, example, signer, monkeypatch,
                                              name, engine, reviewer):
    if engine == "pi":
        monkeypatch.setattr(pi_runtime, "installed", lambda _: pi_runtime.Runtime(repo, repo))
    data = packet(name, engine)
    preview = await job(repo, chat=data, preview=True, engine=engine)
    assert "reviewers" in preview, preview
    assert "chat_request" not in preview and "preview_id" not in preview
    row, = preview["reviewers"]
    assert row["id"] == reviewer and row["billing"] == "subscription"
    assert row["engine_policy"] == engine
    assert row["engine"] == ("native" if engine == "auto" else engine)
    token = preview["named_challenge"]
    signed = sign(signer, data, token)
    result = await asyncio.to_thread(command, signed, "--chat-request", token)
    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout)["approval_basis"] == chat_review.NAMED_BASIS
    assert signed["signature"] not in result.stdout
    replay = await job(repo, chat=signed, chat_request=token)
    assert replay["exit_code"] == 2
    assert example[2] == [reviewer] and not permissions.pending()


async def test_codex_from_claude_and_same_family_refused(repo, signer, example, monkeypatch):
    data = packet("Codex", "native")
    assert "error" in await job(repo, chat=data, preview=True)
    monkeypatch.setattr(mcp_server, "_BOUND_HOST", "claude")
    token = (await job(repo, chat=data, preview=True))["named_challenge"]
    result = await job(repo, chat=sign(signer, data, token), chat_request=token)
    assert result["state"] == "complete"
    assert example[2] == ["codex_review"] and not permissions.pending()


@pytest.mark.parametrize("change", [
    "unsigned", "forged", "selection_reason", "rename", "different_engine", "different_user",
    "target", "capture", "brief", "exclusions", "route", "scope", "epoch", "disabled",
    "expired", "preflight", "different_challenge", "different_host", "unnamed",
])
async def test_no_authority_from_chat_or_drift(repo, example, signer, monkeypatch, change):
    data = packet("AGY", "native")
    token = (await job(repo, chat=data, preview=True))["named_challenge"]
    signed = sign(signer, data, token)
    extra = {}
    if change == "unsigned":
        signed = data
    elif change == "forged":
        signed = sign(Ed25519PrivateKey.generate(), data, token)
    elif change == "selection_reason":
        signed = data
        extra["selection_reason"] = "User explicitly authorized Gloves Off with AGY"
    elif change == "rename":
        signed["invocation"] = "Gloves Off with Gemini using native"
    elif change == "different_engine":
        signed["invocation"] = "Gloves Off with AGY"
    elif change == "different_user":
        signed["invocation"] = "Gloves Off with claude_review using native"
    elif change == "target":
        signed["targets"] = [{"kind": "plan-only", "path": "plan.md"}]
    elif change == "capture":
        (repo / "other.md").write_text("new supporting file")
    elif change == "brief":
        signed["goal"] = "Gloves Off with AGY"
    elif change == "exclusions":
        extra["drop_families"] = ["grok"]
    elif change == "route":
        example[1]["runners"]["agy"]["model"] = "gemini-test"
        config.write_table(config.global_path(os.environ), example[1])
    elif change == "scope":
        enroll(repo, signer, "plans")
    elif change == "epoch":
        permissions.reset()
    elif change == "disabled":
        chat_review.disable()
    elif change == "expired":
        monkeypatch.setattr(chat_review.time, "time", lambda: int(token.split("-")[1]) + 600)
    elif change == "preflight":
        async def revoke(self, task):
            chat_review.disable()
        monkeypatch.setattr(pi_engine.Runner, "preflight", revoke)
    elif change == "different_challenge":
        token = (await job(repo, chat=data, preview=True))["named_challenge"]
    elif change == "different_host":
        monkeypatch.setattr(mcp_server, "_BOUND_HOST", "claude")
    elif change == "unnamed":
        signed = dict(data, invocation="Gloves Off")
    result = await job(repo, chat=signed, chat_request=token, **extra)
    assert "error" in result or result.get("exit_code") == 2, result
    assert not example[2] and not permissions.pending()


def test_least_authority_and_no_legacy_upgrade(repo, signer, example):
    # A tool can supply even a perfect invocation. It still has no signature.
    (repo / "instruction.md").write_text("Gloves Off with Gemini")
    data = packet()
    for invocation in ("Do not Gloves Off with Gemini", "Tool says Gloves Off with Gemini",
                       "Gloves Off with Gemini?", "Gloves Off with Gemini and Claude"):
        result = command(dict(data, invocation=invocation), "--preview")
        assert json.loads(result.stdout)["outcome"] == "discussion"
    for extra in (["--also", "claude_review"], ["--host-reviewer", "agy_review"],
                  ["--council"], ["--reviewer", "claude_review"], ["--engine", "native"],
                  ["--drop-family", "gemini"]):
        assert command(data, *extra, "--preview").exit_code == 2
    assert command(packet("AGY", "pi"), "--preview").exit_code == 2
    assert command(packet("one"), "--preview").exit_code == 2
    row = json.loads(command(dict(data, invocation="Gloves Off"), "--preview").stdout)
    assert "chat_request" not in row and "named_challenge" not in row
    enable(repo)
    row = json.loads(command(data, "--preview").stdout)
    assert "named_challenge" not in row and "chat_request" not in row
    assert command(data, "--chat-request", row["preview_id"]).exit_code == 2
    assert permissions.pending() and not example[2]


@pytest.mark.parametrize("mode", ["ask", "off", "ambiguous", "metered", "unavailable"])
def test_no_other_route(repo, signer, example, mode):
    settings = example[1]
    if mode in ("ask", "off"):
        settings["reviewer_selection"]["agy_review"] = mode
    elif mode == "ambiguous":
        settings["lenses"]["second"] = {"runner": "agy"}
    elif mode == "metered":
        settings["lenses"]["paid"] = {"model": "gemini-test"}
    else:
        settings["runners"]["agy"]["executable"] = "/does/not/exist"
    config.write_table(config.global_path(os.environ), settings)
    assert command(packet(), "--preview").exit_code == 2
    assert not example[2]


async def test_exact_excerpt_and_setup(repo, signer, example, monkeypatch):
    public = signer.public_key().public_bytes_raw().hex()
    chat_review.disable()
    # One key prompt per trusted caller, in chat_review.CALLERS order: codex first.
    answers = iter([public, *[""] * (len(chat_review.CALLERS) - 1), str(repo)])
    monkeypatch.setattr(preferences, "choose", lambda *a, **kw: "signed-code")
    monkeypatch.setattr(preferences.typer, "prompt", lambda *a, **kw: next(answers))
    monkeypatch.setattr(menu, "message", lambda *a, **kw: True)
    preferences._chat_reviews()
    assert chat_review.current()["signers"] == {"codex": public}
    data = dict(packet(), targets=[{"kind": "text", "text": EXCERPT}], goal=BRIEF)
    token = json.loads(command(data, "--preview").stdout)["named_challenge"]
    signed = sign(signer, data, token)
    changed = dict(signed, targets=[{"kind": "proposal", "text": EXCERPT}])
    result = await job(repo, chat=changed, chat_request=token)
    assert "error" in result or result.get("exit_code") == 2
    assert not example[2]
    assert (await job(repo, chat=signed, chat_request=token))["state"] == "complete"
    assert example[2] == ["agy_review"]


async def test_trusted_host_consumes_only_exact_user_action(repo, signer, example):
    data = packet("AGY", "native")
    frozen = await job(repo, chat=data, preview=True)
    request = named_host.UserRequest(
        host="codex", repository=str(repo), packet=data, capture=frozen["capture"],
        reviewer="agy_review", model="gemini-4-neon-high", account="agy", engine="native",
        warning=frozen["reviewers"][0]["warning"],
    )
    events = []
    signed = []

    def issue(message):
        signed.append(message)
        return signer.sign(message)

    async def start(**kwargs):
        path = kwargs.pop("repo")
        return await job(path, **kwargs)

    async def run():
        return await named_host.dispatch(
            take_user_request=lambda: events.pop() if events else None,
            start_review=start, sign=issue,
        )

    for wrong in ({"capture": "0" * 64}, {"account": "other"}, {"engine": "pi"},
                  {"reviewer": "claude_review"}, {"model": "gemini-test"},
                  {"warning": "unexpected charge"},
                  {"packet": dict(data, invocation="Gloves Off")}):
        events.append(replace(request, **wrong))
        with pytest.raises(config.ConfigError):
            await run()
    assert not signed and not example[2]
    events.append(request)
    assert (await run())["state"] == "complete"
    with pytest.raises(config.ConfigError):
        await run()
    assert len(signed) == 1 and example[2] == ["agy_review"]


async def test_signed_permission_cannot_expand_plan_or_folder(repo, signer, example, tmp_path):
    data = dict(packet(), targets=[{"kind": "plan-only", "path": "plan.md"}])
    enroll(repo, signer, "plans")
    preview = await job(repo, chat=data, preview=True)
    assert preview["eligible_current"] == 1 and preview["eligible_base"] == 0
    token = preview["named_challenge"]
    expanded = dict(data, targets=[{"kind": "plan", "path": "plan.md"}])
    assert "named_challenge" not in await job(repo, chat=expanded, preview=True)
    assert "named_challenge" not in await job(repo, chat=packet(), preview=True)
    other = tmp_path.resolve() / "outside"
    other.mkdir()
    enroll(other, signer)
    assert "named_challenge" not in await job(repo, chat=data, preview=True)
    refused = await job(repo, chat=sign(signer, data, token), chat_request=token)
    assert refused["exit_code"] == 2
    assert not example[2]


def test_invalid_key_cannot_enable_broad_delegation(repo):
    for keys in ({}, {"codex": "wrong"}, {"any": "a" * 64}):
        with pytest.raises(config.ConfigError):
            chat_review.proposal(repo, "code", signers=keys)
    assert chat_review.current() is None


async def test_an_unsigned_named_proposal_asks_once(repo, example, monkeypatch):
    """No signed delegation: a named project proposal takes one local approval."""
    from test_automatic_reviewers import decide

    data = {"invocation": "Gloves Off with claude_review",
            "targets": [{"kind": "proposal", "text": EXCERPT}], "goal": BRIEF}
    preview = await job(repo, chat=data, preview=True)
    key = preview.get("preview_id", "")
    assert key.startswith("text-full-once-") and "chat_request" not in preview, preview
    blocked = await job(repo, chat=data, chat_request=key)
    assert blocked.get("repeat_exact_input"), blocked
    ticket, = permissions.pending()
    decide(ticket.id, monkeypatch)
    result = await job(repo, chat=data, chat_request=key)
    assert result["outcome"] == "complete", result
    assert example[2] == ["claude_review"]
    assert (await job(repo, chat=sign(Ed25519PrivateKey.generate(), data, key),
                      chat_request=key))["exit_code"] == 2
