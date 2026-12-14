"""Readiness and diagnostic regressions. All transports and operator state are fixtures."""

import asyncio
import json
import os
from io import StringIO

import pytest
from rich.console import Console
from test_gateways import native_request, settings
from typer.testing import CliRunner

from glovesoff import (
    access,
    check_history,
    cli,
    config,
    doctor,
    menu,
    onboarding,
    panel,
    permissions,
    preferences,
    run,
)


@pytest.fixture
def saved(monkeypatch, git_repo, tmp_path):
    for k in list(os.environ):
        if k.startswith("GLOVESOFF_"):
            monkeypatch.delenv(k)
    monkeypatch.chdir(git_repo)
    for key in ("HOME", "XDG_CONFIG_HOME", "XDG_STATE_HOME"):
        monkeypatch.setenv(key, str(tmp_path / key))
    data = settings()
    data["models"]["other"] = {**data["models"]["fast"], "model": "qwen-other"}
    data["lenses"].update(second={"route": "other"}, third={"route": "fast"})
    data["reviewer_selection"] = {"qwen": "automatic", "second": "ask"}
    config.write_table(config.global_path(os.environ), data)
    return git_repo, data


def record():
    path, = (run._state_root() / "checks").glob("*/capability.json")
    return json.loads(path.read_text())


def provider():
    return next(r for r in onboarding.rows(preferences._settings()) if r["id"] == "qwen")


def test_live_selection_requires_registration_and_ignores_checkout(saved, monkeypatch):
    repo, data = saved
    (repo / ".glovesoff.toml").write_text('panel=["glm"]\nlens_token_cap=100\n')
    data["reviewer_selection"]["third"] = "off"
    config.write_table(config.global_path(os.environ), data)
    monkeypatch.setattr(config, "api_keys", lambda *args: pytest.fail("read credentials"))
    for names in (["glm"], ["third"], ["qwen", "qwen"], []):
        with pytest.raises((config.ConfigError, panel.PanelError)):
            doctor.prepare(names, native_request(), engine="native")
    items = doctor.prepare(["qwen", "second"], native_request(), engine="native")
    assert items[0].settings.get("lens_token_cap") != 100
    text = " ".join(doctor.preview(items, diff=False))
    assert "Ask first" in text and "localhost" in text and "qwen-other" in text
    assert not (run._state_root() / "checks").exists()


def test_cli_cancel_does_not_test_or_unlock(saved, monkeypatch):
    monkeypatch.setattr(access, "terminal", lambda: True)
    monkeypatch.setattr(config, "api_keys", lambda *args: pytest.fail("read credentials"))
    result = CliRunner().invoke(cli.app, ["doctor", "qwen", "second"], input="n\n")
    assert result.exit_code == 2 and "Ask first" in result.output
    assert not (run._state_root() / "checks").exists()


async def test_changed_permission_after_preflight_blocks_remaining_checks(saved, monkeypatch):
    seen = []
    items = doctor.prepare(["qwen", "second"], native_request(seen=seen), engine="native")
    runner = items[0].runners["qwen"]

    async def revoke(task):
        monkeypatch.setattr(permissions, "epoch", lambda: "revoked")

    monkeypatch.setattr(runner, "preflight", revoke)
    result = await doctor.check(items[0], additional=items[1:])
    assert result["status"] == "failed" and not seen
    assert [r["status"] for r in record()["reviewers"]] == ["failed", "skipped"]


async def test_disconnected_reviewer_does_not_abort_next_test(saved, monkeypatch):
    seen = []
    items = doctor.prepare(["qwen", "second"], native_request(seen=seen), engine="native")

    async def disconnected(task):
        raise ValueError("fixture provider text with private account details")

    monkeypatch.setattr(items[0].runners["qwen"], "preflight", disconnected)
    result = await doctor.check(items[0], additional=items[1:])
    assert result["status"] == "failed"
    assert [r["status"] for r in record()["reviewers"]] == ["failed", "passed"]
    assert {payload["model"] for _, payload, _ in seen} == {"qwen-other"}
    assert "private account details" not in json.dumps(record())
    assert "sign-in" in result["reviewers"][0]["diagnostic"]


def test_failed_completion_does_not_echo_provider_text(tmp_path):
    row = {"status": "failed", "diagnostic": "private account details"}
    checked = doctor._assess(tmp_path, row, diff=True)
    assert checked["status"] == "failed" and "sign-in" in checked["diagnostic"]
    assert "private account details" not in json.dumps(checked)


async def test_cancellation_preserves_finished_active_and_unstarted(saved):
    waiting = asyncio.Event()
    normal = native_request()

    async def request(url, payload, headers):
        if payload["model"] == "qwen-other":
            waiting.set()
            await asyncio.Event().wait()
        return await normal(url, payload, headers)

    items = doctor.prepare(["qwen", "second", "third"], request, engine="native")
    task = asyncio.create_task(doctor.check(items[0], additional=items[1:]))
    await asyncio.wait_for(waiting.wait(), 20)
    assert [r["status"] for r in record()["reviewers"]] == ["passed", "running", "pending"]
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert record()["status"] == "incomplete"
    assert [r["status"] for r in record()["reviewers"]] == [
        "passed", "interrupted", "skipped"
    ]


async def test_history_keeps_scope_and_never_falls_back_to_old_pass(saved, monkeypatch):
    item, = doctor.prepare(["qwen"], native_request(skip_read=True), engine="native")
    assert (await doctor.check(item))["status"] == "failed"
    assert (await doctor.check(item, diff=True))["status"] == "passed"
    row = provider()
    assert row["last_check"]["test"] == "diff"
    assert {(x["test"], x["status"]) for x in row["completed_checks"]} == {
        ("read", "failed"), ("diff", "passed"),
    }
    assert "read unverified" in " ".join(check_history.lines(row))

    async def failed(task):
        raise ValueError("no account")

    monkeypatch.setattr(item.runners["qwen"], "preflight", failed)
    await doctor.check(item)
    assert provider()["last_check"]["status"] == "failed"
    monkeypatch.setattr(check_history, "version", lambda name: "future")
    assert provider()["last_check"] is None and provider()["last_attempt"]["historical"]


def test_legacy_interruption_and_bad_history_are_visible(saved):
    directory = run._state_root() / "checks"
    directory.mkdir(parents=True)
    for stamp, state in (("01", "passed"), ("02", "incomplete")):
        entry = directory / stamp
        entry.mkdir()
        data = {"identities": {"qwen": "old"}, "checked_at": "2026-12-01", "status": state}
        if state == "passed":
            data["reviewers"] = [{"lens": "qwen", "status": "passed"}]
        (entry / "capability.json").write_text(json.dumps(data))
    assert provider()["last_attempt"]["status"] == "interrupted"
    assert provider()["last_check"] is None
    (directory / "02/capability.json").write_text('{"broken"')
    row = provider()
    assert row["history_warning"] and row["last_check"] is None


@pytest.mark.parametrize("count", [0, 6, 7, 8, 18])
def test_compact_screen_preserves_actions(count):
    console = Console(file=StringIO(), width=55, height=17)
    choices = [(str(i), f"Action {i}", "Detail") for i in range(9)]
    for active in (0, 4, 8):
        panel_view = menu._frame("Setup", choices, "Test", active, 17, ["info"] * count)
        with console.capture() as view:
            console.print(panel_view)
        rendered = view.get()
        assert len(rendered.splitlines()) <= 17
        assert f"Enter   Action {active}" in rendered
        assert "Esc  Back" in rendered


def test_only_non_desktop_hosts_open_guided_setup(saved, monkeypatch):
    _, data = saved
    data["hosts"] = {"local": {"executable": "local-tool", "family": "openai",
                               "reviewer": "qwen"}}
    config.write_table(config.global_path(os.environ), data)
    tools = {"agy", "grok", "local-tool"}
    monkeypatch.setattr(preferences.shutil, "which",
                        lambda name: "/fake" if name in tools else None)
    seen = []
    monkeypatch.setattr(preferences, "_guided", lambda names: seen.extend(names))
    monkeypatch.setattr(preferences, "_advanced", lambda: pytest.fail("skipped setup"))
    preferences.run()
    assert set(seen) == {"agy", "grok", "local"}
    assert preferences._host_label("local") == "local"


async def test_settings_change_between_checks_blocks_pending(saved, monkeypatch):
    _, data = saved
    seen = []
    items = doctor.prepare(["qwen", "second"], native_request(seen=seen), engine="native")
    original = doctor._attempt

    async def finish_then_disable(*args, **kwargs):
        completed = await original(*args, **kwargs)
        data["reviewer_selection"]["second"] = "off"
        config.write_table(config.global_path(os.environ), data)
        return completed

    monkeypatch.setattr(doctor, "_attempt", finish_then_disable)
    result = await doctor.check(items[0], additional=items[1:])
    assert result["status"] == "failed" and "changed" in result["diagnostic"]
    assert [r["status"] for r in record()["reviewers"]] == ["passed", "skipped"]
    assert {payload["model"] for _, payload, _ in seen} == {"review-fast"}


async def test_mixed_engines_use_separate_scopes(saved, monkeypatch, tmp_path):
    from glovesoff import pi_runtime, transport

    _, data = saved
    data["endpoints"]["fixture"] = {
        "url": "https://example.invalid/v1", "profile": "gemini", "api_key_ref": "none",
    }
    data["models"]["other"] = {
        "endpoint": "fixture", "model": "gemini-test", "upstream_model": "gemini-test",
    }
    config.write_table(config.global_path(os.environ), data)
    runtime = pi_runtime.Runtime(tmp_path, tmp_path / "node")
    runtime.node.touch()
    (tmp_path / "runtime.json").touch()
    monkeypatch.setattr(pi_runtime, "installed", lambda env: runtime)
    items = doctor.prepare(["qwen", "second"], native_request(), engine="auto")
    text = " ".join(doctor.preview(items, diff=True))
    assert "read unverified" in text and "Native fixture read" in text

    async def pi_result(task):
        assert task.source.kind == "diff"
        return run.LensResult(
            lens="qwen", family="qwen", stance="adversarial", model="review-fast",
            assurance="asserted", candidates=(), usage=transport.Usage(), status="completed",
            metadata={"engine": "pi", "engine_reason": "stock Pi fixture"}, usable=True,
        )

    monkeypatch.setattr(items[0].runners["qwen"], "investigate", pi_result)
    result = await doctor.check(items[0], additional=items[1:], diff=True)
    first, second = result["reviewers"]
    assert result["status"] == "passed", [
        (r["lens"], r["status"], r.get("diagnostic")) for r in result["reviewers"]
    ]
    assert (first["test"], first["engine"], first["native_read"]) == ("diff", "pi", None)
    assert (second["test"], second["engine"]) == ("read", "native")
    assert second["successful_fixture_read"]
    assert provider()["last_check"]["engine"] == "pi"
    runtime.node.write_bytes(b"new")
    assert provider()["last_check"] is None


def test_menu_batch_asks_once_without_catalog_or_credential_access(saved, monkeypatch):
    answers = iter(["0", "1", "next", ""])
    seen = []

    def choose(title, items, hint="", **kwargs):
        seen.append((title, items, hint, kwargs.get("summary")))
        return next(answers)

    monkeypatch.setattr(preferences, "choose", choose)
    monkeypatch.setattr(menu, "choose", choose)
    monkeypatch.setattr(config, "api_keys", lambda *a: pytest.fail("read credentials"))
    monkeypatch.setattr(doctor, "check", lambda *a, **kw: pytest.fail("unconfirmed call"))
    preferences._test_reviewers()
    assert "Preview 2 selected" in str(seen[-2])
    assert "Run tests" in str(seen[-1]) and "Ask first" in str(seen[-1])
    assert "qwen-other" in str(seen[-1])
    assert not (run._state_root() / "checks").exists()


def test_changed_settings_before_unlock_prevent_key_access(saved, monkeypatch):
    _, data = saved
    item, = doctor.prepare(["second"], native_request(), engine="native")
    monkeypatch.setattr(config, "api_keys", lambda *a: pytest.fail("read credentials"))
    data["endpoints"]["local"]["url"] = "https://changed.invalid/v1"
    config.write_table(config.global_path(os.environ), data)
    with pytest.raises(config.ConfigError, match="changed"):
        item.unlock()


def test_compact_home_keeps_five_actions_visible(monkeypatch):
    from types import SimpleNamespace

    console = Console(file=StringIO(), width=55, height=17)
    screen = SimpleNamespace(console=console)
    monkeypatch.setattr(menu, "_active", SimpleNamespace(get=lambda: screen))
    brief = ["Codex → Claude", "Name and confirm · agy", "Fable cost warning"]
    summary = menu.setup_summary(["full"] * 7, brief)
    choices = [(str(i), f"Action {i}", "Detail") for i in range(11)]
    with console.capture() as view:
        console.print(menu._frame("Setup", choices, "Choose", 0, 17, summary))
    rendered = view.get()
    assert "Action 4" in rendered and "Fable cost warning" in rendered
    assert len(rendered.splitlines()) <= 17
