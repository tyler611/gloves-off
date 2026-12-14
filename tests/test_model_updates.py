"""Model selection, provider isolation and version-aware consent without live calls."""

import os

import pytest

from glovesoff import access, accounts, config, panel, wiring
from glovesoff import model_updates as updates


@pytest.fixture
def operator(tmp_path, monkeypatch):
    for key in list(os.environ):
        if key.startswith(("GLOVESOFF_", "XDG_", "CLAUDE_", "ANTHROPIC_")):
            monkeypatch.delenv(key)
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / ".config"))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / ".local/share"))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / ".local/state"))
    path = config.global_path(os.environ)
    config.write_table(path, {
        "runners": {"a": {"adapter": "claude", "executable": "/bin/sh",
                          "model": "claude-opus-5-1"}},
        "lenses": {"r": {"runner": "a"}, "api": {"route": "site"}},
        "endpoints": {"site": {"url": "https://example.org/v1", "api_key_ref": "none"}},
        "models": {"site": {"model": "Org/Qwen3.5-Pro", "endpoint": "site"}},
    })
    return path


@pytest.mark.parametrize("old,new,wrong", [
    ("claude-opus-5-5", "claude-opus-5-10", "claude-fable-6-0"),
    ("gpt-6-astra", "gpt-6.3-astra", "gpt-7-sol"),
    ("gemini-4-argon-high", "gemini-5-argon-high", "gemini-6-flash"),
    ("muse-wonder-1.0", "muse-wonder-1.1", "muse-spark-3.0"),
    ("zai-org/GLM-5.3-Flash", "zai-org/GLM-5.4-Flash", "other/GLM-8.4-Flash"),
    ("anthropic/claude-opus-5.5", "anthropic/claude-opus-5.6", "claude-opus-6.0"),
    ("Org/Qwen3.5-Pro", "Org/Qwen3.6-Pro", "Org/Qwen4-Pro:free"),
    ("gemini-3.1-pro", "gemini-4.1-pro", "gemini-5-pro-preview"),
    ("deepseek-ai/DeepSeek-V4.1-Flash-1017", "deepseek-ai/DeepSeek-V4.2-Flash-1017",
     "deepseek-ai/DeepSeek-V5-Chat"),
])
def test_matching_product_only(old, new, wrong):
    assert updates.latest(old, [wrong, old, new]) == new
    assert updates.latest(new, [old]) == new
    assert updates.latest(old, [wrong, new + "-preview", new + "\x1b"]) == old


def compose(repo, name):
    return wiring.compose(
        repo, environ=os.environ, flags={}, request=lambda **kw: None,
        endpoint_settings=config.user_settings(environ=os.environ, flags={}),
        resolve_keys=False, require_selection=True, reviewer=name,
    )


def test_pin_follow_and_rollback(operator, git_repo):
    before = operator.read_bytes()
    assert compose(git_repo, "r").panel[0].model == "claude-opus-5-1"
    updates.save("r", "release", before)
    c = compose(git_repo, "r")
    assert c.panel[0].model == "claude-opus-5-6"
    assert panel.dispatch_plan(c.settings).lenses == c.panel
    assert operator.read_bytes() == before
    updates.save("r", "pin", before)
    with pytest.raises(config.ConfigError):
        c.ensure_current()
    assert compose(git_repo, "r").panel[0].model == "claude-opus-5-1"


def test_offline_and_preapproval_never_fetch(operator, git_repo, monkeypatch):
    calls = []
    monkeypatch.setattr(accounts, "catalog", lambda ep: calls.append(ep.name) or [
        "Org/Qwen3.6-Pro", "Org/Qwen4.0-Flash", "vendor/Qwen4.0-Pro"])
    updates.save("api", "catalog", operator.read_bytes())
    c = compose(git_repo, "api")
    access.preview(git_repo, c, None, "code", None, False)
    assert not calls
    with pytest.raises(config.ConfigError, match="updated"):
        c.refresh()
    assert calls == ["site"]
    assert c.panel[0].model == "Org/Qwen3.5-Pro"
    new = compose(git_repo, "api")
    assert new.panel[0].model == "Org/Qwen3.6-Pro"
    assert new.panel == panel.dispatch_plan(new.settings).lenses
    assert calls == ["site"]
    with pytest.raises(config.ConfigError):
        c.ensure_current()


def test_cli_catalog_picks_up_an_unknown_model(operator, git_repo, monkeypatch):
    """No Gloves Off release names 6.9. A release newer than the CLI's list must not apply."""
    data = config.load_file(operator)
    data["runners"]["a"].update(adapter="codex", model="gpt-6.1-astra")
    config.write_table(operator, data)
    listed = ["gpt-6.1-astra", "gpt-9-sol"]
    monkeypatch.setattr(updates, "cli_catalog", lambda *a: listed)
    updates.save("r", "catalog", operator.read_bytes())
    c = compose(git_repo, "r")
    c.refresh()
    assert c.panel[0].model == "gpt-6.1-astra"
    listed.append("gpt-6.9-astra")
    with pytest.raises(config.ConfigError, match=r"updated to gpt-6\.9-astra"):
        c.refresh()
    assert compose(git_repo, "r").panel[0].model == "gpt-6.9-astra"


def _no_process(monkeypatch):
    monkeypatch.setattr(updates.subprocess, "run",
                        lambda *a, **kw: pytest.fail("started a CLI to list models"))


@pytest.mark.parametrize("resolved,expected", [
    ("claude-opus-5-1", updates.RELEASES["claude"][1]),
    ("claude-opus-5-99", "claude-opus-5-99"),  # Found by an earlier listing. Never undone.
])
def test_saved_claude_catalog_policy_follows_releases_without_starting_claude(
        operator, git_repo, monkeypatch, resolved, expected):
    _no_process(monkeypatch)
    raw = config.load_file(operator)
    updates._write(os.environ, {"runners.a": {
        "binding": updates._binding(raw, "runners.a"), "mode": "catalog", "model": resolved}})
    c = compose(git_repo, "r")
    assert c.panel[0].model == expected
    c.refresh()
    assert compose(git_repo, "r").panel[0].model == expected
    assert updates.active(raw, os.environ)["runners.a"]["mode"] == "release"
    with pytest.raises(config.ConfigError, match="Gloves Off releases"):
        updates.save("r", "catalog", operator.read_bytes())
    with pytest.raises(config.ConfigError, match="no supported model listing"):
        updates.cli_catalog("claude_cli", "/bin/sh", os.environ)


def _page(monkeypatch, handler):
    import httpx

    real, seen = httpx.Client, []

    def handle(request):
        seen.append(request)
        return handler(request)

    monkeypatch.setattr(updates.httpx, "Client", lambda **kw: real(
        transport=httpx.MockTransport(handle), **kw))
    return seen


def test_new_claude_models_come_from_the_public_page(monkeypatch):
    import httpx

    from glovesoff import discovery

    _no_process(monkeypatch)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "private-key")
    text = ("| `claude-opus-5-6` | `claude-opus-5-9` | claude-opus-4-1 | claude-sonnet-6 |"
            " claude-opus-7-0-preview | claude-haiku-5-5-20260101 | claude-saga-9 |")

    def handler(request):
        if request.url.path.endswith("overview.md"):
            return httpx.Response(307, headers={"location": "/docs/en/moved.md"})
        return httpx.Response(200, text=text)

    seen = _page(monkeypatch, handler)
    got = discovery.lookup("claude", "/absent/claude")
    assert got == discovery.Listing(
        (*updates.RELEASES["claude"], "claude-opus-5-9", "claude-sonnet-6"))
    assert [r.url.host for r in seen] == ["platform.claude.com"] * 2
    assert "private-key" not in str([r.headers for r in seen])
    private = ("authorization", "cookie", "x-api-key")
    assert not any(h in r.headers for r in seen for h in private)


@pytest.mark.parametrize("status,headers,text", [
    (500, {}, ""),
    (200, {}, "a page about something else"),
    (302, {"location": "https://example.org/claude-opus-5-9"}, ""),
    (302, {"location": "http://platform.claude.com/x"}, ""),
    (302, {"location": "https://platform.claude.com/loop"}, ""),
])
def test_a_failed_check_offers_the_built_in_list_and_says_so(
        monkeypatch, status, headers, text):
    import httpx

    from glovesoff import discovery

    seen = _page(monkeypatch, lambda r: httpx.Response(status, headers=headers, text=text))
    got = discovery.lookup("claude", "/absent/claude")
    assert got.models == updates.RELEASES["claude"] and "Could not check" in got.error
    assert {r.url.host for r in seen} == {"platform.claude.com"}


@pytest.mark.parametrize("model,label", [
    ("claude-opus-5-6", "Opus 5.6"), ("claude-sonnet-6", "Sonnet 6"),
    ("claude-opus-4-5-20251101", "claude-opus-4-5-20251101"), ("gpt-6.3-astra",) * 2,
])
def test_label_needs_no_release(model, label):
    assert updates.label(model) == label


def test_opaque_alias_cannot_follow(operator):
    data = config.load_file(operator)
    data["models"]["site"].update(model="gateway-fast", upstream_model="gpt-6-astra")
    config.write_table(operator, data)
    with pytest.raises(config.ConfigError):
        updates.save("api", "catalog", operator.read_bytes())


def test_fable_needs_explicit_consent(operator, git_repo, monkeypatch):
    data = config.load_file(operator)
    data["runners"]["a"]["model"] = "claude-fable-5-2"
    config.write_table(operator, data)
    c = compose(git_repo, "r")
    (git_repo / "app.py").write_text("a = 1")
    preview = access.preview(git_repo, c, None, "diff", None, True)
    assert "usage credits" in access.show(preview)
    with pytest.raises(config.ConfigError, match="Fable"):
        access.confirm(c, preview, interactive=True, save="project")


@pytest.mark.parametrize("profile", ["generic", "litellm", "openrouter", "gemini"])
def test_api_catalog_consent_and_isolation(profile, operator, git_repo, monkeypatch):
    data = config.load_file(operator)
    data["endpoints"]["site"]["profile"] = profile
    data["models"]["site"]["model"] = "gemini-3.1-pro"
    config.write_table(operator, data)
    updates.save("api", "catalog", operator.read_bytes())
    touched = []
    monkeypatch.setattr(accounts, "catalog", lambda end: touched.append(end.profile) or [
        "gemini-3.2-pro", "gemini-4-flash"])
    compose(git_repo, "r").refresh()
    assert not touched
    with pytest.raises(config.ConfigError, match="updated"):
        compose(git_repo, "api").refresh()
    assert touched == [profile]
    assert compose(git_repo, "api").panel[0].model == "gemini-3.2-pro"


def test_catalog_change_invalidates_once_and_never_dispatches(operator, git_repo, monkeypatch):
    updates.save("api", "catalog", operator.read_bytes())
    calls = []
    monkeypatch.setattr(accounts, "catalog", lambda endpoint: calls.append("check") or [
        "Org/Qwen4-Pro"])
    monkeypatch.setattr(access, "terminal", lambda: True)
    monkeypatch.setattr(access.typer, "confirm", lambda *a, **kw: True)
    c = compose(git_repo, "api")
    access.preview(git_repo, c, None, "code", None, False, save="once")
    assert not calls
    from glovesoff import permissions, snapshot

    with snapshot.materialize(git_repo, "code") as snap:
        with pytest.raises(config.ConfigError, match="updated"):
            access.authorize(git_repo, c, snap, interactive=False)
        assert calls == ["check"]
        with pytest.raises(permissions.Required):
            access.authorize(git_repo, compose(git_repo, "api"), snap, interactive=False)
        assert calls == ["check"]


def test_cli_catalog_formats_and_constraints(operator, git_repo, monkeypatch):
    from dataclasses import replace
    from types import SimpleNamespace

    lens = compose(git_repo, "r").panel[0]
    from glovesoff import agy_isolation, codex_runner

    monkeypatch.setattr(agy_isolation, "environment", lambda env: {})
    monkeypatch.setattr(codex_runner, "environment", lambda env: {})
    monkeypatch.setenv("TMPDIR", str(operator.parent))
    for adapter, text, want in [
        ("codex", '{"models":[{"slug":"gpt-6.3-astra","visibility":"list"}]}',
         ["gpt-6.3-astra"]),
        ("agy", "gemini-4-neon-high\tGemini (High)\nother-3-high", ["gemini-4-neon-high"]),
    ]:
        def fake(command, output=text, **kw):
            assert "--bundled" not in command
            assert not kw["input"]
            assert kw["cwd"] != str(git_repo)
            assert "ANTHROPIC_API_KEY" not in kw["env"]
            return SimpleNamespace(stdout=output)

        monkeypatch.setattr(updates.subprocess, "run", fake)
        selected = replace(lens, transport=adapter + "_cli")
        assert updates.cli_catalog(selected.transport, selected.executable, os.environ) == want


@pytest.mark.parametrize("transport,out,err,expected", [
    ("muse_cli", "muse-spark-1.3\nmuse-wonder-1.0\nother", "",
     ["muse-spark-1.3", "muse-wonder-1.0"]),
    ("agy_cli", "", "\x1b[36m * gemini-4-neon-high\x1b[0m\tNeon\n- claude-opus",
     ["gemini-4-neon-high"]),
    ("grok_cli", " * grok-4.7 (default)\n - gpt-5\n - grok-4.7", "", ["grok-4.7"]),
])
def test_model_lookup_sibling_temp_and_format(operator, monkeypatch, transport, out, err,
                                              expected):
    from pathlib import Path
    from types import SimpleNamespace

    from glovesoff import agy_isolation, muse_isolation

    for module in (agy_isolation, muse_isolation):
        monkeypatch.setattr(module, "environment", lambda env: {})
    seen = []

    def fake(command, **kw):
        seen.append(Path(kw["cwd"]))
        temp = Path(kw["env"]["TMPDIR"])
        assert temp.parent == seen[0].parent and temp != seen[0]
        assert not list(seen[0].iterdir()) and not kw["input"]
        if transport == "muse_cli":
            assert command[1:] == ["exec", "--provider", "meta", "--list-models"]
        else:
            assert command[1:] == ["models"]
        return SimpleNamespace(stdout=out, stderr=err)

    monkeypatch.setattr(updates.subprocess, "run", fake)
    assert updates.cli_catalog(transport, "/bin/cli", os.environ) == expected
    assert not seen[0].parent.exists()


def test_muse_follows_reviewed_releases_operator_only(operator, git_repo, monkeypatch):
    data = config.load_file(operator)
    data["runners"]["a"].update(adapter="muse", model="muse-wonder-1.0")
    config.write_table(operator, data)
    updates.save("r", "release", operator.read_bytes())
    monkeypatch.setitem(updates.RELEASES, "muse", ("muse-wonder-1.1", "muse-spark-2.0"))
    lens = panel.catalog(config.user_settings(environ=os.environ, flags={}))["r"]
    assert lens.model == "muse-wonder-1.1" and "unmeasured" in access.warning(lens)
    with pytest.raises(config.ConfigError, match="Muse"):
        updates.save("r", "catalog", operator.read_bytes())


def test_unavailable_catalog_refuses_and_keeps_exact_model(operator, git_repo, monkeypatch):
    updates.save("api", "catalog", operator.read_bytes())
    monkeypatch.setattr(accounts, "catalog", lambda e: ["unrelated", "Org/Qwen3.4-Pro"])
    with pytest.raises(config.ConfigError, match="unavailable"):
        compose(git_repo, "api").refresh()
    assert compose(git_repo, "api").panel[0].model == "Org/Qwen3.5-Pro"
