"""Synthetic agy startup observations; no vendor, credentials or sockets."""

import asyncio
import json
import os
import sys
from pathlib import Path

import pytest

from glovesoff.process import Output, ProcessError
from scripts import probe_agy_startup as probe


def init(root, **changes):
    return {"event": "init", "init": {
        "cwd": str(root), "model": probe.MODEL, "agent": probe.AGENT,
        "permission_mode": "request-review", "tools": list(probe.TOOLS), **changes,
    }}


def terminal(**changes):
    return {"event": "result", "result": {
        "status": "SUCCESS", "response": "", "num_turns": 0,
        "usage": dict.fromkeys(probe.COUNTERS, 0), **changes,
    }}


def output(*events, code=0, stderr=b""):
    return Output(code, "\n".join(json.dumps(event) for event in events).encode(), stderr)


@pytest.mark.parametrize("with_terminal", [False, True])
def test_empty_input_startup_is_only_an_observation(tmp_path, with_terminal):
    observed = probe.Observation()
    events = [init(tmp_path)] + ([terminal()] if with_terminal else [])
    observed.inspect(output(*events), tmp_path)
    assert not observed.errors
    assert observed.expected_tools == dict.fromkeys(probe.TOOLS, True)
    assert observed.extra_tool_count == 0
    assert observed.user_turns == (0 if with_terminal else None)
    assert observed.reported_tokens == (0 if with_terminal else None)


def test_eligibility_failure_never_becomes_startup_success(tmp_path):
    observed = probe.Observation()
    observed.inspect(output(terminal(status="ERROR", error=(
        "Eligibility check failed: PRIVATE_ACCOUNT_DIAGNOSTIC"
    ))), tmp_path)
    assert observed.errors == {"terminal_error", "eligibility_failed", "init_unavailable"}
    assert observed.user_turns == observed.reported_tokens == 0
    assert "PRIVATE" not in repr(observed)


@pytest.mark.parametrize("changes,error", [
    ({"status": "ERROR"}, "terminal_error"),
    ({"status": "RUNNING"}, "terminal_error"),
    ({"error": "PRIVATE_ERROR"}, "terminal_error"),
    ({"num_turns": True}, "unexpected_user_turns"),
    ({"num_turns": -1}, "unexpected_user_turns"),
    ({"num_turns": 1}, "unexpected_user_turns"),
    ({"num_turns": 0.0}, "unexpected_user_turns"),
    ({"response": "PRIVATE_ANSWER"}, "unexpected_response"),
    ({"structured_output": None}, "unexpected_response"),
    ({"usage": {}}, "unexpected_usage"),
    ({"usage": {**dict.fromkeys(probe.COUNTERS, 0), "thinking_tokens": 1}}, "unexpected_usage"),
    ({"usage": {**dict.fromkeys(probe.COUNTERS, 0), "input_tokens": False}},
     "unexpected_usage"),
])
def test_terminal_validation_overrides_zero_process_exit(tmp_path, changes, error):
    observed = probe.Observation()
    observed.inspect(output(init(tmp_path), terminal(**changes)), tmp_path)
    assert error in observed.errors
    assert "PRIVATE" not in repr(observed)


@pytest.mark.parametrize("changes,error", [
    ({"cwd": "PRIVATE_OTHER_WORKSPACE"}, "init_configuration_mismatch"),
    ({"model": "gemini-other"}, "init_configuration_mismatch"),
    ({"agent": "default"}, "init_configuration_mismatch"),
    ({"permission_mode": "always-proceed"}, "init_configuration_mismatch"),
    ({"tools": None}, "invalid_tool_list"),
    ({"tools": [{}]}, "invalid_tool_list"),
    ({"tools": ["view_file", "view_file"]}, "invalid_tool_list"),
])
def test_bad_init_cannot_look_observed(tmp_path, changes, error):
    observed = probe.Observation()
    observed.inspect(output(init(tmp_path, **changes)), tmp_path)
    assert error in observed.errors
    assert "PRIVATE" not in repr(observed)


def test_extra_tools_are_counted_without_publishing_their_names(tmp_path):
    observed = probe.Observation()
    observed.inspect(output(init(tmp_path, tools=["view_file", "PRIVATE_MCP_TOOL"])), tmp_path)
    assert not observed.errors  # Metadata was observed; this does not pass an adapter gate.
    assert observed.extra_tool_count == 1
    assert observed.expected_tools == {
        "view_file": True, "grep_search": False, "find_by_name": False,
    }
    assert "PRIVATE_MCP_TOOL" not in repr(observed)


@pytest.mark.parametrize("payload", [
    b"not JSON", b"[]", b"\xff", b'{"event":"init","event":"result"}',
    b'{"event":"init","init":{"tools":[],"tools":[]}}',
    b'{"event":"init","unknown":NaN}', b'{"event":"init","unknown":1e999}',
])
def test_ambiguous_streams_fail(tmp_path, payload):
    observed = probe.Observation()
    observed.inspect(Output(0, payload, b"PRIVATE_LOG"), tmp_path)
    assert "invalid_stream" in observed.errors


@pytest.mark.parametrize("case,error", [
    ("duplicate_init", "invalid_event_order"), ("after_terminal", "invalid_event_order"),
    ("duplicate_result", "duplicate_terminal"), ("tool", "unexpected_activity"),
    ("empty", "init_unavailable"), ("exit", "nonzero_exit"),
])
def test_lifecycle_gaps_are_errors(tmp_path, case, error):
    cases = {
        "duplicate_init": output(init(tmp_path), init(tmp_path)),
        "after_terminal": output(terminal(), init(tmp_path)),
        "duplicate_result": output(init(tmp_path), terminal(), terminal()),
        "tool": output(init(tmp_path), {"event": "step_update"}),
        "empty": output(), "exit": output(init(tmp_path), code=1),
    }
    observed = probe.Observation()
    observed.inspect(cases[case], tmp_path)
    assert error in observed.errors


def test_combined_byte_bound_precedes_parsing(tmp_path):
    observed = probe.Observation()
    observed.inspect(Output(0, b"", b"x" * (probe.MAX_OUTPUT + 1)), tmp_path)
    assert observed.errors == {"output_limit"}


@pytest.fixture
def setup(tmp_path, monkeypatch):
    home = tmp_path / "account"
    home.mkdir()
    temp = tmp_path / "ephemeral"
    temp.mkdir()
    binary = tmp_path / "agy"
    binary.write_text("synthetic executable; never launched")
    binary.chmod(0o700)
    env = {"HOME": str(home), "TMPDIR": str(temp), "PATH": "/usr/bin", "LANG": "C"}
    monkeypatch.setattr(probe.platform, "system", lambda: "Darwin")
    original = Path.is_file
    monkeypatch.setattr(Path, "is_file", lambda p: (
        True if str(p) == "/usr/bin/sandbox-exec" else original(p)
    ))
    return str(binary), env, temp


@pytest.mark.parametrize("ending", [
    "observed", "failed", "cancelled", "settings_changed", "executable_changed",
])
@pytest.mark.parametrize("account_network", [False, True])
async def test_private_lifecycle_and_explicit_network_mode(setup, ending, account_network):
    executable, env, temp = setup
    settings = Path(env["HOME"]) / ".gemini/antigravity-cli/settings.json"
    settings.parent.mkdir(parents=True)
    settings.write_text('{"private":"PRIVATE_SETTING"}')
    calls = []

    async def run(argv, *, cwd, environ, stdin, timeout, max_output):
        calls.append(argv)
        assert environ == env and stdin == b""
        assert cwd.stat().st_mode & 0o777 == 0o700
        for p in cwd.rglob("*"):
            assert p.stat().st_mode & 0o777 == (0o700 if p.is_dir() else 0o600)
        profile = (cwd / "startup.sb").read_text()
        assert ("(deny network-outbound)" in profile) is not account_network
        assert "file-read-data file-write*" in profile
        assert "process-exec" in profile
        if "--version" in argv:
            assert timeout == 10 and max_output == 4096
            return Output(0, (probe.VERSION + "\n").encode(), b"PRIVATE_LOG")
        assert timeout == 40 and max_output == probe.MAX_OUTPUT
        assert not set(argv) & {"-p", "--print", "--continue", "--conversation",
                                "--dangerously-skip-permissions"}
        if ending == "failed":
            raise ProcessError("PRIVATE_PROCESS_DIAGNOSTIC")
        if ending == "cancelled":
            raise asyncio.CancelledError
        if ending == "settings_changed":
            settings.write_text("changed by synthetic vendor")
        if ending == "executable_changed":
            Path(executable).write_text("replaced by synthetic updater")
        return output(init(cwd, tools=[*probe.TOOLS, "PRIVATE_TOOL"]), stderr=b"PRIVATE_LOG")

    previous = os.umask(0o077)
    os.umask(previous)
    if ending == "cancelled":
        with pytest.raises(asyncio.CancelledError):
            await probe.probe(executable, env, account_network=account_network, run=run)
    else:
        result = await probe.probe(executable, env, account_network=account_network, run=run)
        assert result["adapter_ready"] is False
        expected = "startup_observed" if ending == "observed" else "probe_error"
        assert result["outcome"] == expected
        assert "PRIVATE" not in json.dumps(result)
        assert str(temp) not in json.dumps(result)
        assert result["settings_unchanged"] is (ending != "settings_changed")
        assert result["executable_unchanged"] is (ending != "executable_changed")
        if ending == "settings_changed":
            # Never restore config changed by a vendor.
            assert settings.read_text() == "changed by synthetic vendor"
    assert len(calls) == 2
    assert not list(temp.iterdir())
    current = os.umask(previous)
    assert current == previous


@pytest.mark.parametrize("key", ["AGY_ADC_AUTH", "GEMINI_API_KEY", "GOOGLE_API_KEY",
                                 "ANTIGRAVITY_LS_ADDRESS", "CLOUD_CODE_URL", "CASCADE_X"])
async def test_auth_or_provider_overrides_refuse_before_launch(setup, key):
    executable, env, temp = setup

    async def run(*args, **kwargs):
        pytest.fail("unexpected environment must refuse before launch")

    result = await probe.probe(executable, {**env, key: "PRIVATE_VALUE"}, run=run)
    assert result["errors"] == ["unexpected_environment"]
    assert not list(temp.iterdir())
    assert "PRIVATE" not in json.dumps(result)


@pytest.mark.parametrize("version", [b"1.1.28", b"PRIVATE_VERSION", b"", b"1.2.0 trailing"])
async def test_version_drift_never_starts_account_service(setup, version):
    executable, env, temp = setup
    calls = []

    async def run(argv, **kwargs):
        calls.append(argv)
        return Output(0, version, b"")

    result = await probe.probe(executable, env, run=run)
    assert result["errors"] == ["unsupported_version"]
    assert len(calls) == 1 and "--version" in calls[0]
    assert not list(temp.iterdir())


def test_setup_refuses_unsupported_platform_and_global_temp(setup, monkeypatch):
    executable, env, _ = setup
    assert probe.valid_setup(executable, env)
    assert not probe.valid_setup(executable, {**env, "TMPDIR": "/tmp"})
    assert not probe.valid_setup(executable, {**env, "TMPDIR": "relative"})
    assert not probe.valid_setup("agy", env)
    assert not probe.valid_setup(executable, {})
    monkeypatch.setattr(probe.platform, "system", lambda: "Linux")
    assert not probe.valid_setup(executable, env)


def test_settings_hash_refuses_symlink_and_does_not_open_its_target(tmp_path):
    directory = tmp_path / ".gemini/antigravity-cli"
    directory.mkdir(parents=True)
    target = tmp_path / "missing-account-file"
    (directory / "settings.json").symlink_to(target)
    with pytest.raises(ValueError, match="unsupported_settings_file"):
        probe.settings_digest(tmp_path)
    assert not target.exists()


def test_local_diagnostic_keeps_operation_and_path_role_but_removes_sensitive_text(tmp_path):
    home, workspace = tmp_path / "account", tmp_path / "workspace"
    message = (
        f'failed to start conversation: mkdir {home}/.gemini/antigravity-cli/brain/id/log: '
        'operation not permitted\nAuthorization: Bearer SHORT_SECRET\n'
        'email: someone@' + 'example.test\nurl: https://example.test/?token=PRIVATE_QUERY\n'
        f'file: {workspace}/.agents/agents/test/agent.md\n'
        '-----BEGIN PRIVATE KEY-----\nPRIVATE_KEY_BODY\n-----END PRIVATE KEY-----\n'
        'JWT: ' + 'eyJ' + 'a' * 40 + '.' + 'b' * 40 + '.' + 'c' * 40 + '\n'
        'OAuth: ' + 'ya29.' + 'd' * 100 + '\n'
        '"content": "PRIVATE_TRANSCRIPT"\n'
    )
    actual = probe.diagnostic_text(message, home, workspace)
    assert 'mkdir [conversation-state]' in actual and 'operation not permitted' in actual
    assert '[agent-definition]' in actual
    for private in ['SHORT_SECRET', 'PRIVATE', 'someone@', 'example.test', str(tmp_path),
                    'eyJ', 'ya29.']:
        assert private not in actual
    assert len(actual.encode()) <= probe.MAX_DIAGNOSTIC_BYTES


def test_redaction_precedes_byte_cap(tmp_path):
    token = 'sk-' + 'z' * 100
    text = 'a' * (probe.MAX_DIAGNOSTIC_BYTES - 10) + token
    # Credential needs a word boundary for the shared redactor.
    result = probe.diagnostic_text(text.replace(token, ' ' + token), tmp_path, tmp_path)
    assert 'sk-' not in result and 'zzzz' not in result
    assert len(result.encode()) <= probe.MAX_DIAGNOSTIC_BYTES


@pytest.mark.parametrize('failure', ['version', 'startup', 'watchdog', 'spawn', 'overflow'])
async def test_failure_stages_and_opt_in_diagnostics(setup, failure):
    executable, env, _ = setup
    diagnostics = {}

    async def run(argv, *, cwd, **kwargs):
        if '--version' in argv:
            if failure == 'version':
                return Output(1, b'', b'failed to compile profile: synthetic syntax error')
            return Output(0, probe.VERSION.encode(), b'')
        if failure in {'watchdog', 'spawn', 'overflow'}:
            raise ProcessError({
                'watchdog': 'CLI watchdog fired after 40s',
                'spawn': 'could not start CLI: PermissionError',
                'overflow': 'CLI output exceeded its byte limit',
            }[failure])
        message = ('failed to start conversation: mkdir ' + env['HOME']
                   + '/.gemini/antigravity-cli/brain/test: operation not permitted')
        return output(terminal(status='ERROR', error=message), code=1,
                      stderr=('error: ' + message).encode())

    result = await probe.probe(executable, env, diagnostics=diagnostics, run=run)
    assert result['stage'] == ('version' if failure == 'version' else 'startup')
    assert result['elapsed_ms'] >= 0
    assert result['outcome'] == 'probe_error'
    if failure == 'version':
        assert result['errors'] == ['version_check_failed']
        assert result['process_exit'] == 1
        assert 'synthetic syntax error' in diagnostics['stderr_head']
        assert result['first_event'] is None
    elif failure == 'startup':
        assert result['first_event'] == 'result' and result['terminal_status'] == 'ERROR'
        assert 'operation not permitted' in diagnostics['terminal_error']
        assert '[conversation-state]' in diagnostics['terminal_error']
    else:
        assert {'watchdog': 'watchdog', 'spawn': 'spawn_failed', 'overflow': 'output_limit'}[
            failure
        ] in result['errors']
        assert not diagnostics  # The shared process interface supplies no partial output.
    assert 'synthetic syntax' not in json.dumps(result)
    assert 'operation not permitted' not in json.dumps(result)
    assert env['HOME'] not in json.dumps(diagnostics)


@pytest.mark.parametrize('case', ['existing', 'symlink', 'shared_parent', 'relative'])
def test_diagnostic_destination_refuses_unsafe_or_overwriting_writes(tmp_path, case):
    private = tmp_path / 'private'
    private.mkdir(mode=0o700)
    dest = private / 'diagnostics.json'
    if case == 'existing':
        dest.write_text('preserve')
    elif case == 'symlink':
        dest.symlink_to(private / 'other')
    elif case == 'shared_parent':
        private.chmod(0o755)
    else:
        dest = Path('relative-diagnostics.json')
    with pytest.raises((OSError, ValueError)):
        probe.diagnostic_file(dest)
    if case == 'existing':
        assert dest.read_text() == 'preserve'


def test_diagnostic_destination_is_exclusive_and_private(tmp_path):
    private = tmp_path / 'private'
    private.mkdir(mode=0o700)
    target = private / 'diagnostics.json'
    with probe.diagnostic_file(target) as output_file:
        output_file.write('synthetic local diagnostic')
    assert target.stat().st_mode & 0o777 == 0o600
    with pytest.raises(FileExistsError):
        probe.diagnostic_file(target)


def test_cli_writes_details_only_to_the_opt_in_private_file(tmp_path, monkeypatch, capsys):
    private = tmp_path / 'private'
    private.mkdir(mode=0o700)
    target = private / 'diagnostics.json'

    async def run(*args, diagnostics, **kwargs):
        diagnostics['terminal_error'] = 'synthetic local failure detail'
        return {'schema': 1, 'outcome': 'probe_error', 'errors': ['terminal_error']}

    monkeypatch.setattr(probe, 'probe', run)
    monkeypatch.setattr(sys, 'argv', ['probe', '--executable', '/synthetic/agy',
                                    '--diagnostics-file', str(target)])
    assert probe.main() == 2
    summary = json.loads(capsys.readouterr().out)
    assert 'synthetic local failure detail' not in json.dumps(summary)
    saved = json.loads(target.read_text())
    assert saved['summary'] == summary
    assert saved['diagnostics']['terminal_error'] == 'synthetic local failure detail'
    assert target.stat().st_mode & 0o777 == 0o600


def test_bad_diagnostic_destination_refuses_before_vendor_launch(tmp_path, monkeypatch, capsys):
    private = tmp_path / 'private'
    private.mkdir(mode=0o700)
    target = private / 'existing.json'
    target.write_text('preserve')

    async def run(*args, **kwargs):
        pytest.fail('destination refusal must precede vendor launch')

    monkeypatch.setattr(probe, 'probe', run)
    monkeypatch.setattr(sys, 'argv', ['probe', '--executable', '/synthetic/agy',
                                    '--diagnostics-file', str(target)])
    assert probe.main() == 2
    assert json.loads(capsys.readouterr().out)['errors'] == ['diagnostics_unavailable']
    assert target.read_text() == 'preserve'


def test_clean_eof_without_init_is_missing_evidence_not_a_terminal_error(tmp_path):
    observed = probe.Observation()
    observed.inspect(output(), tmp_path)
    assert observed.errors == {'init_unavailable'}
    assert observed.first_event is None and observed.terminal_status is None
    assert observed.reported_tokens is None
