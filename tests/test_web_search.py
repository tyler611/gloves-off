"""Web search is one operator switch, never a URL channel, and never a private query log."""

import json
import os
from pathlib import Path
from types import SimpleNamespace

import pytest

from glovesoff import (
    access,
    agy_events,
    agy_isolation,
    claude_runner,
    cli_source,
    codex_events,
    codex_runner,
    config,
    menu,
    muse_events,
    pi_engine,
    preferences,
    prompts,
    report,
    run,
    snapshot,
    web,
    wiring,
)
from glovesoff.registry import Lens

QUERY = "PRIVATE-QUERY"


def codex_stream(*items):
    rows = [{"type": "thread.started", "thread_id": "t"}, {"type": "turn.started"}]
    rows += [{"type": kind, "item": item} for kind, item in items]
    rows += [
        {"type": "item.completed",
         "item": {"id": "final", "type": "agent_message", "text": '{"findings": []}'}},
        {"type": "turn.completed", "usage": {"input_tokens": 1, "output_tokens": 1}},
    ]
    return "".join(json.dumps(row) + "\n" for row in rows).encode()


def test_search_is_on_until_the_operator_turns_it_off():
    assert web.enabled({}) and not web.enabled({"web_search": False})
    with pytest.raises(config.ConfigError):
        web.enabled({"web_search": "false"})
    assert config.env_overrides({"GLOVESOFF_WEB_SEARCH": "false"}) == {"web_search": False}
    for transport in ("codex_cli", "agy_cli", "claude_cli"):
        assert web.state({}, transport, "native") == web.ON
        assert web.state({"web_search": False}, transport, "native") == web.OFF
        assert web.state({}, transport, "pi") == web.UNAVAILABLE
    for transport in ("muse_cli", "api"):
        assert web.state({}, transport, "native") == web.UNAVAILABLE


def test_a_reviewed_project_cannot_choose(tmp_path, monkeypatch):
    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)
    (repo / ".glovesoff.toml").write_text("web_search = true\n")
    environ = {"XDG_CONFIG_HOME": str(tmp_path / "config")}
    config.write_key(config.global_path(environ), "web_search", "false", project=False)
    merged = config.resolve(start=repo, environ=environ, flags={},
                            project_ignores=config.ENDPOINT_SETTING_KEYS)
    assert not web.enabled(merged)
    with pytest.raises(config.ConfigError, match="web_search"):
        config.refuse_project_endpoint_settings(repo, environ)


def test_codex_searches_an_index_and_keeps_commands_offline(tmp_path):
    on = codex_runner.command("/codex", "gpt-test", tmp_path, web=True)
    off = codex_runner.command("/codex", "gpt-test", tmp_path)
    assert 'web_search="cached"' in on and 'web_search="disabled"' in off
    assert not any('"live"' in arg for arg in on)
    for args in (on, off):
        [profile] = [arg for arg in args if arg.startswith("permissions.")]
        assert "network={enabled=false}" in profile


def test_codex_counts_searches_without_the_query_and_refuses_them_when_off():
    item = {"id": "s", "type": "web_search", "query": QUERY,
            "action": {"type": "search", "query": QUERY}}
    raw = codex_stream(("item.started", item), ("item.completed", item))
    result = codex_events.parse(raw, web=True)
    assert result.valid and result.web_searches == 1 and QUERY not in repr(result)
    refused = codex_events.parse(raw)
    assert not refused.valid and refused.unknown_items == ("web_search",)
    unfinished = codex_events.parse(codex_stream(("item.started", item)), web=True)
    assert unfinished.errors == ("incomplete_item",)


def agy_stream(*steps, work=Path("/captured")):
    def step(index, kind, state="DONE", **extra):
        return {"event": "step_update", "step_update": {
            "conversation_id": "one", "step_index": index, "state": state,
            "step_type": kind, **extra}}

    rows = [
        {"event": "init", "conversation_id": "one", "init": {
            "cwd": str(work), "agent": agy_isolation.AGENT, "model": "m",
            "permission_mode": "request-review", "tools": []}},
        step(0, "user_input"),
        *(step(i, "tool", state, tool_name=name,
               tool_info={"name": name, "parameters": parameters})
          for i, state, name, parameters in steps),
        {"event": "result", "result": {
            "conversation_id": "one", "status": "SUCCESS", "num_turns": 1,
            "response": '{"findings": []}', "usage": {}}},
    ]
    return "".join(json.dumps(row) + "\n" for row in rows).encode()


def test_agy_search_is_declared_and_accepted_only_when_on():
    assert "tools: [read_file, search_web]" in agy_isolation.agent_text(True)
    assert "tools: [read_file]\n" in agy_isolation.agent_text(False)
    assert "url" not in " ".join(agy_isolation.tools(True))
    # The measured 1.6.4 shape: ACTIVE then DONE on one step.
    raw = agy_stream(*((1, state, "search_web", {"query": QUERY})
                       for state in ("ACTIVE", "DONE")))
    result = agy_events.parse(raw, Path("/captured"), "m", web=True)
    assert result.errors == () and result.web_searches == 1 and QUERY not in repr(result)
    refused = agy_events.parse(raw, Path("/captured"), "m")
    assert refused.errors == ("unexpected_tool",) and not refused.final
    for tool in ("read_url_content", "open_browser_url"):
        opened = agy_events.parse(agy_stream((1, "DONE", tool, {"Url": "https://x.invalid"})),
                                  Path("/captured"), "m", web=True)
        assert "unexpected_tool" in opened.errors and not opened.final


def test_agy_deny_rules_still_cover_every_url(tmp_path):
    auth = agy_isolation.AuthMetadata(tmp_path / "token", ())
    rules = agy_isolation.settings(tmp_path, tmp_path / "agy", auth)["permissions"]["deny"]
    assert {"read_url(*)", "execute_url(*)", "command(*)"} <= set(rules)


def test_claude_gets_search_but_never_fetch():
    assert claude_runner._tools(True) == "Read,Glob,Grep,WebSearch"
    assert claude_runner._tools(False) == "Read,Glob,Grep"
    assert claude_runner._searches({"modelUsage": {
        "a": {"webSearchRequests": 2}, "b": {"webSearchRequests": 0}}}) == 2
    for unknown in ({}, {"modelUsage": {}}, {"modelUsage": {"a": {}}},
                    {"modelUsage": {"a": {"webSearchRequests": True}}}):
        assert claude_runner._searches(unknown) is None


@pytest.mark.parametrize("access_mode", ["captured_repository_codex", "captured_repository_agy",
                                         "captured_repository_cli"])
def test_the_prompt_offers_search_only_when_on(access_mode):
    on = prompts.build_lens_prompt("adversarial", "diff", access=access_mode, web=True)
    off = prompts.build_lens_prompt("adversarial", "diff", access=access_mode)
    assert "Never put source code" in on and "untrusted evidence" in on
    assert "Web search is available" not in off


@pytest.mark.parametrize("on", [True, False])
def test_the_setting_reaches_each_native_reviewer(git_repo, tmp_path, on):
    runners = {
        "one": {"adapter": "codex", "model": "gpt-test", "executable": "/x/codex"},
        "two": {"adapter": "claude", "model": "claude-test", "executable": "/x/claude"},
        "three": {"adapter": "agy", "model": "gemini-test", "executable": "/x/agy"},
    }
    composed = wiring.compose(
        git_repo, environ={"HOME": str(tmp_path), "XDG_CONFIG_HOME": str(tmp_path)},
        flags={"runners": runners, "panel": list(runners), "web_search": on,
               "lenses": {name: {"runner": name} for name in runners}},
        request=None, engine="native",
    )
    assert {n: r.native.web for n, r in composed.runners.items()} == dict.fromkeys(runners, on)


async def test_a_pi_preview_that_falls_back_does_not_gain_search(monkeypatch):
    lens = Lens(name="c", stance="adversarial", model="claude-test",
                transport="claude_cli", sight="sighted")
    native = claude_runner.ClaudeRunner(lens, {}, web=True)
    seen = []

    async def investigate(task):
        seen.append(native.web)
        return pi_engine._initial(task)

    monkeypatch.setattr(native, "validate", lambda task: None)
    monkeypatch.setattr(native, "investigate", investigate)
    runner = pi_engine.Runner(native, None, "auto")
    monkeypatch.setattr(pi_engine.Runner, "fallback", lambda self, task: "")
    await runner._native(run.Investigation(lens, "", 1, 1), "could not prepare")
    assert seen == [False]


def test_an_earlier_project_rule_does_not_cover_search(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    composed = SimpleNamespace(ensure_current=lambda: None, settings={}, panel=(),
                               endpoints={}, route={})

    def binding(**row):
        data = {"repository": str(tmp_path / "repo"), "reviewers": [{"id": "x", **row}]}
        return access._receipt(composed, data, False).name

    assert binding() == binding(web_search=web.OFF) == binding(web_search=web.UNAVAILABLE)
    assert binding() != binding(web_search=web.ON)


def test_setup_turns_search_off_and_on(tmp_path, monkeypatch):
    for name in list(os.environ):
        if name.startswith("GLOVESOFF_"):
            monkeypatch.delenv(name)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    shown = []

    def message(title, text, **kwargs):
        shown.append(kwargs.get("accept"))
        return True

    monkeypatch.setattr(menu, "message", message)
    preferences._web_search(True)
    assert not web.enabled(preferences._settings())
    preferences._web_search(False)
    assert web.enabled(preferences._settings()) and shown == ["Turn off", "Turn on"]


def test_labels_are_plain():
    assert {web.label(v) for v in (web.ON, web.OFF, web.UNAVAILABLE)} == {
        "web search on", "web search off", "no web search"}
    assert report.web is web


# --- reviewers that can open files but not list them -----------------------------------


@pytest.fixture
def projected(git_repo, tmp_path):
    (git_repo / "far").mkdir()
    (git_repo / "far/unrelated.py").write_text("x = 1\n")
    (git_repo / ".env").write_text("TOKEN=synthetic\n")
    root = tmp_path.resolve() / "work"
    root.mkdir()
    with snapshot.materialize(git_repo, "diff") as snap:
        task = run.Investigation(None, "", None, None, source=snap)
        projection = cli_source._project(task, root)
        cli_source._index(root, projection)
    return root, projection


def test_the_index_names_every_captured_file_and_no_excluded_one(projected):
    root, projection = projected
    text = (root / cli_source.INDEX).read_text()
    current = {f"current/{r['path']}" for r in projection["files"] if r["version"] == "current"}
    assert current <= set(text.splitlines()) and "current/far/unrelated.py" in current
    assert ".env" not in text
    same = {r["path"] for r in projection["files"] if r["version"] == "base"
            and any(c["version"] == "current" and c["path"] == r["path"]
                    and c["digest"] == r["digest"] for c in projection["files"])}
    assert not {f"base/{name}" for name in same} & set(text.splitlines())
    cli_source._check_projection(root, projection)
    target = root / cli_source.INDEX
    target.chmod(0o600)
    target.write_text(text.replace("unrelated", "elsewhere"))
    with pytest.raises(ValueError, match="changed"):
        cli_source._check_projection(root, projection)


def test_reading_the_index_is_allowed_but_is_not_a_source_read(projected):
    root, _ = projected
    parsed = agy_events.parse(agy_stream(
        (1, "DONE", "read_file", {"Path": str(root / cli_source.INDEX)}),
        (2, "DONE", "read_file", {"Path": str(root / "current/far/unrelated.py")}), work=root,
    ), root, "m")
    assert parsed.errors == () and parsed.reads == ("current/far/unrelated.py",)
    other = agy_events.parse(agy_stream(
        (1, "DONE", "read_file", {"Path": str(root / "OTHER.txt")}), work=root), root, "m")
    assert other.errors == ("outside_source_read",)
    assert muse_events._index_read("FILES.txt", root)
    assert not muse_events._index_read("current/far/unrelated.py", root)
    assert not muse_events._index_read("missing", root)


@pytest.mark.parametrize("mode", ["captured_repository_agy", "captured_repository_muse"])
def test_file_only_reviewers_are_told_about_the_index(mode):
    assert cli_source.INDEX in prompts.build_lens_prompt("adversarial", "diff", access=mode)


