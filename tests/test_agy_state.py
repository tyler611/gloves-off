"""Offline state-fixture contracts; no vendor, account, sockets or real credentials."""

import asyncio
import json
import os
from pathlib import Path

import pytest

from glovesoff.process import Output, ProcessError
from scripts import probe_agy_startup as startup
from scripts import probe_agy_state as state


@pytest.fixture
def setup(tmp_path, monkeypatch):
    home, temp = tmp_path / "home", tmp_path / "temp"
    home.mkdir()
    temp.mkdir()
    binary = home / "agy"
    binary.write_text("synthetic executable, never launched")
    binary.chmod(0o700)
    monkeypatch.setattr(startup, "valid_setup", lambda *_: True)
    return str(binary), {"HOME": str(home), "TMPDIR": str(temp)}, temp


def created_state(home):
    for relative, directory in state.STATE_PATHS.values():
        path = home / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        if directory:
            path.mkdir(exist_ok=True)
        else:
            path.write_text("{}")


def initialized(cwd, *, tools=None, terminal=None, code=0):
    events = [{"event": "init", "init": {
        "cwd": str(cwd), "agent": startup.AGENT, "model": startup.MODEL,
        "permission_mode": "request-review",
        "tools": list(startup.TOOLS) if tools is None else tools,
    }}]
    if terminal:
        events.append({"event": "result", "result": {
            "status": terminal, "error": "" if terminal == "SUCCESS" else "PRIVATE_ERROR",
            "response": "", "num_turns": 0, "usage": dict.fromkeys(startup.COUNTERS, 0),
        }})
    return Output(code, "\n".join(json.dumps(event) for event in events).encode(),
                  b"PRIVATE_STDERR")


@pytest.mark.parametrize("tools,matches", [
    (list(startup.TOOLS), True),
    ([*startup.TOOLS, "PRIVATE_TOOL"], False),
    (["view_file"], False),
])
@pytest.mark.parametrize("terminal", [None, "SUCCESS", "ERROR"])
async def test_state_observation_separates_tools_auth_and_unknown_usage(setup, tools, matches,
                                                                     terminal):
    binary, env, temp = setup
    calls = []
    parent_home = os.environ.get("HOME")

    async def run(argv, **kwargs):
        calls.append(argv)
        child = kwargs["environ"]
        home = Path(child["HOME"])
        root = Path(child["TMPDIR"])
        assert root.parent == temp
        assert home.parent == root and home != Path(env["HOME"])
        assert kwargs["stdin"] == b""
        assert child == {"HOME": str(home), "TMPDIR": str(root), "PATH": "/usr/bin:/bin",
                         "LANG": "en_US.UTF-8", "GEMINI_API_KEY": state.FIXTURE_KEY}
        assert root.stat().st_mode & 0o777 == 0o700
        assert (home / ".gemini/antigravity-cli/settings.json").stat().st_mode & 0o777 == 0o600
        if "--version" in argv:
            assert kwargs["timeout"] == 10 and kwargs["max_output"] == 4096
            return Output(0, startup.VERSION.encode(), b"")
        assert "--print" not in argv and "--allow-account-network" not in argv
        assert argv[-4:] == ["--input-format", "stream-json", "--output-format", "stream-json"]
        assert kwargs["timeout"] == 30 and kwargs["max_output"] == startup.MAX_OUTPUT
        created_state(home)
        return initialized(kwargs["cwd"], tools=tools, terminal=terminal)

    result = await state.probe(binary, {**env, "ANTHROPIC_API_KEY": "PRIVATE_UNUSED"}, run=run)
    assert len(calls) == 2 and not list(temp.iterdir())
    assert os.environ.get("HOME") == parent_home
    assert result["outcome"] == ("probe_error" if terminal == "ERROR" else "state_observed")
    assert result["declared_toolset_matches"] is matches
    assert not result["adapter_ready"] and not result["subscription_auth_verified"]
    assert not result["real_credentials_used"] and not result["external_network_allowed"]
    assert result["reported_total_tokens"] == (None if terminal is None else 0)
    assert result["observed_user_turns"] == (None if terminal is None else 0)
    assert all(result["state_paths_present"].values())
    assert result["executable_unchanged"]
    serialized = json.dumps(result)
    assert all(text not in serialized for text in ("PRIVATE", str(temp), state.FIXTURE_KEY))


@pytest.mark.parametrize("reason", ["invalid_setup", "unexpected_environment"])
async def test_refused_setup_does_not_launch_or_create_state(setup, monkeypatch, reason):
    binary, env, temp = setup
    if reason == "invalid_setup":
        monkeypatch.setattr(startup, "valid_setup", lambda *_: False)
    else:
        env["GEMINI_API_KEY"] = "PRIVATE_OPERATOR_KEY"

    async def run(*_, **__):
        pytest.fail("preflight refusal must not launch a process")

    result = await state.probe(binary, env, run=run)
    assert result["errors"] == [reason]
    assert not list(temp.iterdir())
    assert result["executable_unchanged"] is None
    assert all(value is None for value in result["state_paths_present"].values())


@pytest.mark.parametrize("code,version,error", [
    (1, b"", "version_check_failed"),
    (0, b"1.2.1", "unsupported_version"),
    (0, b"PRIVATE_OUTPUT", "unsupported_version"),
])
async def test_version_refusal_never_starts_session(setup, code, version, error):
    binary, env, temp = setup
    calls = []

    async def run(argv, **_):
        calls.append(argv)
        assert "--version" in argv
        return Output(code, version, b"PRIVATE_STDERR")

    result = await state.probe(binary, env, run=run)
    assert len(calls) == 1 and result["errors"] == [error]
    assert result["stage"] == "version" and result["outcome"] == "probe_error"
    assert not list(temp.iterdir()) and "PRIVATE" not in json.dumps(result)


@pytest.mark.parametrize("failure", ["cancel", "process", "io", "drift", "missing",
                                     "invalid_stream", "nonzero", "state_link", "deleted"])
async def test_failure_cleanup_and_truthful_results(setup, failure):
    binary, env, temp = setup

    async def run(argv, **kwargs):
        if "--version" in argv:
            return Output(0, startup.VERSION.encode(), b"")
        if failure == "cancel":
            raise asyncio.CancelledError
        if failure == "process":
            raise ProcessError("PRIVATE_PARTIAL_OUTPUT")
        if failure == "io":
            raise OSError("PRIVATE_FILESYSTEM_ERROR")
        if failure == "drift":
            Path(binary).write_text("changed binary fixture")
        if failure == "deleted":
            Path(binary).unlink()
        if failure != "missing":
            created_state(Path(kwargs["environ"]["HOME"]))
        if failure == "state_link":
            path = Path(kwargs["environ"]["HOME"]) / state.STATE_PATHS["cache_directory"][0]
            path.rmdir()
            path.symlink_to(path.parent, target_is_directory=True)
        if failure == "invalid_stream":
            return Output(0, b"PRIVATE_INVALID_JSON", b"")
        return initialized(kwargs["cwd"], code=1 if failure == "nonzero" else 0)

    if failure == "cancel":
        with pytest.raises(asyncio.CancelledError):
            await state.probe(binary, env, run=run)
    else:
        result = await state.probe(binary, env, run=run)
        assert result["outcome"] == "probe_error"
        assert "PRIVATE" not in json.dumps(result)
        if failure in {"process", "io"}:
            assert result["process_exit"] is result["output_bytes"] is None
        if failure == "drift":
            assert "executable_changed" in result["errors"]
        if failure == "missing":
            assert "state_incomplete" in result["errors"]
        if failure == "state_link":
            assert "invalid_state_path" in result["errors"]
        if failure == "deleted":
            assert "executable_check_failed" in result["errors"]
    assert not list(temp.iterdir())


@pytest.mark.parametrize("directory", [False, True])
@pytest.mark.parametrize("kind", ["valid", "missing", "wrong_type", "leaf_link", "parent_link"])
def test_known_state_validation_never_follows_links(tmp_path, directory, kind):
    root = tmp_path / "fixture"
    root.mkdir()
    parent = root / "parent"
    parent.mkdir()
    path = parent / "state"
    if kind == "missing":
        assert not state.state_present(root, path, directory)
        return
    target = root / "target"
    if kind == "parent_link":
        target.mkdir()
        parent.rmdir()
        parent.symlink_to(target, target_is_directory=True)
    elif kind == "leaf_link":
        target.mkdir() if directory else target.write_text("private target")
        path.symlink_to(target, target_is_directory=directory)
    elif directory == (kind == "valid"):
        path.mkdir()
    else:
        path.write_text("{}")
    if kind == "valid":
        assert state.state_present(root, path, directory)
    else:
        with pytest.raises(ValueError, match="invalid_state_path"):
            state.state_present(root, path, directory)


def test_profile_covers_resolved_home_and_confines_writes_and_exec(tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    alias = tmp_path / "alias"
    alias.symlink_to(home, target_is_directory=True)
    binary, root = home / "agy", tmp_path / "fixture"
    text = state.profile(binary, alias, root)
    assert '(deny network*)' in text and '(deny mach-lookup)' in text
    assert '(remote ip "localhost:*")' in text
    for path in (home, alias):
        assert f'(subpath {json.dumps(str(path))})' in text
    assert f'(deny file-write* (require-not (subpath {json.dumps(str(root))})))' in text
    assert f'(deny process-exec (require-not (literal {json.dumps(str(binary))})))' in text
