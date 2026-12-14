"""Setup from chat. Every provider CLI is a fake file and no process is started."""

import asyncio
import os

import pytest

from glovesoff import (
    accounts,
    chat_setup,
    config,
    discovery,
    gitsafe,
    mcp_server,
    model_updates,
    panel,
)

OPUS = "claude-opus-5-6"
FABLE = "claude-fable-5-2"
CODEX = "gpt-6.3-astra"


@pytest.fixture
def machine(monkeypatch, tmp_path):
    """Three installed CLIs, both checkable ones signed in, and a new enough Git."""
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))

    class Machine:
        def __init__(self):
            self.tools = {}
            self.claude_code = (2, 1, 354)
            self.signed_in = {"claude": True, "codex": True}
            self.listing = {"claude": discovery.Listing((FABLE, OPUS)),
                            "codex": discovery.Listing((CODEX,)),
                            "agy": discovery.Listing(("gemini-4-argon-high",))}

        def config(self):
            return config.load_file(config.global_path(os.environ))

    def login(provider, executable, *, check):
        assert check, "setup from chat must never start a sign-in"
        answer = state.signed_in[provider]
        if isinstance(answer, Exception):
            raise answer
        return answer

    state = Machine()
    for name in chat_setup.PROVIDERS:
        path = tmp_path / name
        path.write_text("#!/bin/sh\nexit 1\n")
        path.chmod(0o755)
        state.tools[name] = str(path)
    monkeypatch.setattr(discovery, "detected", lambda: dict(state.tools))
    monkeypatch.setattr(discovery, "lookup", lambda provider, exe: state.listing[provider])
    monkeypatch.setattr(accounts, "login", login)
    monkeypatch.setattr(gitsafe, "_version_problem", lambda path: "")
    monkeypatch.setattr(chat_setup, "_claude_code", lambda exe: state.claude_code)
    return state


@pytest.fixture
def plugin(machine, monkeypatch, git_repo):
    monkeypatch.setattr(mcp_server, "_BOUND_HOST", "claude")
    monkeypatch.setattr(mcp_server, "_PLUGIN", "0.3.0")
    monkeypatch.setattr(mcp_server, "_PROJECT", git_repo)
    return machine


def status(**changes):
    return chat_setup.status("claude", **{"can_connect": True, **changes})


def call(tool, **arguments):
    return asyncio.run(getattr(mcp_server, tool)(**arguments))


def test_a_fresh_machine_goes_from_nothing_to_ready_without_a_terminal(plugin):
    before = call("glovesoff_setup_status")
    assert before["ready"] is False and before["reviewers"] == []
    assert len(before["steps"]) == 1 and "glovesoff_connect_reviewer" in before["steps"][0]
    # Claude Code's own family is never offered as its reviewer.
    assert [row["provider"] for row in before["available"]] == ["codex", "agy"]
    assert not config.global_path(os.environ).exists(), "a check must not write"

    got = call("glovesoff_connect_reviewer", provider="codex", model=CODEX)
    assert got["connected"] == "codex_review" and got["notes"] == []

    after = call("glovesoff_setup_status")
    assert after["ready"] is True and after["steps"] == []
    (row,) = after["reviewers"]
    assert row["selection"] == "automatic" and row["asks_every_review"] is False
    # What a review from this agent would pick, resolved the way dispatch does.
    settings = plugin.config()
    chosen = panel.select(settings, settings, "claude", (), None, None, (), automatic=True)
    assert chosen["panel"] == ["codex_review"]


def test_the_menu_puts_models_that_ask_every_time_last(machine):
    (claude,) = [r for r in chat_setup.status("codex", can_connect=True)["available"]
                 if r["provider"] == "claude"]
    assert claude["models"][0]["model"] == OPUS
    assert claude["models"][-1]["model"] == FABLE
    assert [m["asks_every_review"] for m in claude["models"]] == [False, False, False, True]


def test_connecting_fable_says_it_asks_every_time(machine):
    got = chat_setup.connect("codex", "claude", FABLE)
    assert "approval on every review" in " ".join(got["notes"])
    (row,) = chat_setup.status("codex", can_connect=True)["reviewers"]
    assert row["asks_every_review"] is True


def test_a_reviewer_that_is_not_the_agents_default_becomes_it(machine):
    chat_setup.connect("claude", "agy", "gemini-4-argon-high")
    assert machine.config()["host_reviewers"] == {"claude": "agy_review"}
    # A second reviewer leaves the first choice alone.
    chat_setup.connect("claude", "codex", CODEX)
    settings = machine.config()
    assert settings["host_reviewers"] == {"claude": "agy_review"}
    assert settings["panel"] == ["agy_review"]


def test_signed_out_is_a_step_for_the_user_and_blocks_connecting(machine):
    machine.signed_in["codex"] = False
    del machine.tools["agy"]
    got = status()
    assert got["steps"] == ["Sign in to a reviewer: codex login"]
    with pytest.raises(config.ConfigError, match="codex login"):
        chat_setup.connect("claude", "codex", CODEX)
    assert not config.global_path(os.environ).exists()


def test_a_connected_reviewer_that_signed_out_is_not_ready(machine):
    chat_setup.connect("claude", "codex", CODEX)
    machine.signed_in["codex"] = False
    got = status()
    assert not got["ready"] and "codex login" in got["reviewers"][0]["problem"]


def test_an_unreadable_sign_in_is_unknown_not_signed_out(machine):
    machine.signed_in["codex"] = config.ConfigError("Remove credential overrides")
    (codex, _) = status()["available"]
    assert codex["signed_in"] is None and "overrides" in codex["note"]
    assert "sign_in" not in codex


def test_nothing_installed_names_what_to_install(machine):
    machine.tools.clear()
    (step,) = status()["steps"]
    assert "Install and sign in" in step and "codex, agy" in step
    with pytest.raises(config.ConfigError, match="not installed"):
        chat_setup.connect("claude", "codex", CODEX)


def test_an_old_git_is_named_once(machine, monkeypatch):
    chat_setup.connect("claude", "codex", CODEX)
    problem = "Gloves Off needs Git 2.44 or newer; git version 2.39.5 is on PATH."
    monkeypatch.setattr(gitsafe, "_version_problem", lambda path: problem)
    got = status(project_problem=problem)
    assert len(got["steps"]) == 1 and "restart" in got["steps"][0]
    assert got["git"] == problem and not got["ready"]


def test_outside_a_project_is_not_ready(plugin, monkeypatch):
    call("glovesoff_connect_reviewer", provider="codex", model=CODEX)
    monkeypatch.setattr(mcp_server, "_PROJECT", None)
    assert call("glovesoff_setup_status")["steps"] == [mcp_server.NO_PROJECT]


@pytest.mark.parametrize("provider,model,reason", [
    ("muse", "muse-wonder-1.0", "terminal"),
    ("together", "x", "terminal"),
    ("codex", "", "exact model"),
    ("codex", "gpt-9-imaginary", "does not offer"),
    ("claude", OPUS, "from another family"),  # the caller's own family
])
def test_refusals_save_nothing(machine, provider, model, reason):
    machine.listing["codex"] = discovery.Listing((CODEX,))
    with pytest.raises(chat_setup.FAILURES, match=reason):
        chat_setup.connect("claude", provider, model)
    assert not config.global_path(os.environ).exists()


def test_an_existing_reviewer_is_never_changed(machine):
    chat_setup.connect("codex", "claude", OPUS)
    before = config.global_path(os.environ).read_bytes()
    with pytest.raises(config.ConfigError, match="already connected as claude_review"):
        chat_setup.connect("codex", "claude", FABLE)
    assert config.global_path(os.environ).read_bytes() == before


def test_the_operators_exclusions_still_hold(machine):
    path = config.global_path(os.environ)
    config.write_table(path, {"drop_families": ["openai"]})
    before = path.read_bytes()
    with pytest.raises(chat_setup.FAILURES):
        chat_setup.connect("claude", "codex", CODEX)
    assert path.read_bytes() == before


def test_an_unlisted_model_catalog_leaves_the_model_pinned(machine):
    machine.listing["codex"] = discovery.Listing(error="codex timed out.")
    got = chat_setup.connect("claude", "codex", CODEX)
    assert "pinned" in got["notes"][0]
    assert not config.global_path(os.environ).with_name("model-updates.json").exists()
    machine.listing["agy"] = discovery.Listing(error="Check sign-in in agy, then retry.")
    with pytest.raises(config.ConfigError, match="Check sign-in in agy"):
        chat_setup.connect("claude", "agy", "gemini-4-argon-high")


@pytest.mark.parametrize("host,release", [("agy", "0.3.0"), ("grok", "0.3.0"),
                                          ("claude", ""), ("claude", "0.2.3")])
def test_only_an_agent_that_asks_the_user_can_connect(plugin, monkeypatch, host, release):
    """AGY and Grok ran MCP tools with no prompt, and an old or absent plugin proves none."""
    monkeypatch.setattr(mcp_server, "_BOUND_HOST", host)
    monkeypatch.setattr(mcp_server, "_PLUGIN", release)
    got = call("glovesoff_connect_reviewer", provider="codex", model=CODEX)
    assert "in a terminal" in got["error"]
    seen = call("glovesoff_setup_status")
    assert seen["can_connect_here"] is False and "terminal" in seen["steps"][0]
    assert not config.global_path(os.environ).exists()


def test_desktop_and_unbound_servers_are_sent_to_the_terminal(plugin, monkeypatch):
    monkeypatch.setattr(mcp_server, "_BOUND_HOST", None)
    assert "terminal" in call("glovesoff_setup_status")["error"]
    monkeypatch.setattr(mcp_server, "_BOUND_HOST", "claude")
    monkeypatch.setattr(mcp_server, "_DESKTOP", "desktop-id")
    assert "terminal" in call("glovesoff_setup_status")["error"]
    assert "terminal" in call("glovesoff_connect_reviewer", provider="codex",
                              model=CODEX)["error"]


def test_connecting_claude_never_starts_its_model_listing(machine, monkeypatch):
    """That listing coincided with a lost sign-in, and a catalog policy repeats it before
    each review, so a Claude reviewer connected here follows Gloves Off releases instead."""
    def lookup(provider, exe):
        raise AssertionError("listed Claude's models")

    monkeypatch.setattr(discovery, "lookup", lookup)
    assert chat_setup.connect("codex", "claude", OPUS)["notes"] == []
    (saved,) = model_updates.read(os.environ).values()
    assert saved["mode"] == model_updates.RELEASE
    config.global_path(os.environ).unlink()
    with pytest.raises(config.ConfigError, match="does not offer"):
        chat_setup.connect("codex", "claude", "claude-opus-9-9")


def test_an_older_claude_code_is_told_to_update_before_opus(machine):
    """Seen on a real Mac: 2.1.346 does not offer Opus 5.6, and nothing else would say so
    because connecting never reads Claude's own list."""
    machine.claude_code = (2, 1, 346)
    got = chat_setup.status("codex", can_connect=True)
    assert "claude update" in got["steps"][0] and "2.1.354" in got["steps"][0]
    (claude,) = [r for r in got["available"] if r["provider"] == "claude"]
    assert {m["model"] for m in claude["models"] if "problem" not in m} == {
        "claude-haiku-5-5", FABLE}
    with pytest.raises(config.ConfigError, match="claude update"):
        chat_setup.connect("codex", "claude", OPUS)
    assert not config.global_path(os.environ).exists()


def test_an_unreadable_claude_code_version_blocks_nothing(machine):
    machine.claude_code = None
    assert chat_setup.connect("codex", "claude", OPUS)["connected"] == "claude_review"


def test_the_version_is_read_from_the_real_output(tmp_path):
    fake = tmp_path / "claude-cli"
    for text, expected in (("2.1.346 (Claude Code)", (2, 1, 346)), ("nonsense", None)):
        fake.write_text(f"#!/bin/sh\necho '{text}'\n")
        fake.chmod(0o755)
        assert chat_setup._claude_code(str(fake)) == expected
    assert chat_setup._claude_code(str(tmp_path / "absent")) is None


def test_every_model_with_a_floor_is_one_this_release_offers():
    assert set(model_updates.CLAUDE_CODE_FOR) <= set(model_updates.RELEASES["claude"])


def test_the_write_is_not_marked_read_only():
    tools = {tool.name: tool for tool in asyncio.run(mcp_server.server.list_tools())}
    assert tools["glovesoff_setup_status"].annotations.read_only_hint is True
    assert tools["glovesoff_connect_reviewer"].annotations.read_only_hint is False


def test_an_exclusion_from_the_environment_is_refused_before_saving(machine, monkeypatch):
    monkeypatch.setenv("GLOVESOFF_DROP_FAMILIES", "openai")
    with pytest.raises(chat_setup.FAILURES):
        chat_setup.connect("claude", "codex", CODEX)
    assert not config.global_path(os.environ).exists()
