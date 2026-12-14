"""Synthetic auth files and injected processes only; no vendor account access."""

import asyncio
import json
import os
from pathlib import Path

import pytest

from glovesoff.process import Output, ProcessError
from scripts import probe_agy_account_state as account
from scripts import probe_agy_startup as startup
from scripts import probe_agy_state as state


def test_auth_log_classification_retains_no_arbitrary_values(tmp_path):
    log, diagnostics = tmp_path / "startup.log", {}
    with account.capture_auth_log(log, diagnostics):
        assert log.stat().st_mode & 0o777 == 0o600
        log.write_bytes(b"\n".join([
            b"Failed to load stored token from keyring, falling back to file: PRIVATE_PATH",
            b"Using file-based token storage because PRIVATE_REASON",
            b"keyringAuth: failed to load stored token: failed to unmarshal token: "
            b"PRIVATE_TOKEN",
            b"keyringAuth: loaded token, expiry=PRIVATE_DATE expired=false",
            b"keyringAuth: loaded token, expiry=PRIVATE_DATE expired=true",
            b"keyringAuth: failed to fetch user info: PRIVATE_URL",
            b"ChainedAuth: authenticated via keyring PRIVATE_EMAIL",
            b"keyringAuth: saved token invalid: PRIVATE_TOKEN",
            b"token refresh failed due to network error: PRIVATE_URL",
            b"keyringAuth: token validation failed due to network error: PRIVATE_URL",
            b"unrecognized failure with PRIVATE_DATA\xff",
        ]))
    assert diagnostics == {"auth_log": {"status": "complete", "signals": sorted([
        "keyring_file_fallback", "file_storage_selected", "stored_token_load_failed",
        "stored_token_parse_failed", "stored_token_loaded", "stored_token_unexpired",
        "stored_token_expired", "user_info_failed", "local_auth_accepted",
        "stored_token_invalid", "token_refresh_network_failed",
        "token_validation_network_failed",
    ])}}
    assert "PRIVATE" not in json.dumps(diagnostics)


@pytest.mark.parametrize("diagnostics", [None, {}])
def test_auth_log_empty_and_disabled(tmp_path, diagnostics):
    log = tmp_path / "startup.log"
    with account.capture_auth_log(log, diagnostics):
        assert log.exists() is (diagnostics is not None)
    if diagnostics is not None:
        assert diagnostics == {"auth_log": {"status": "complete", "signals": []}}


@pytest.mark.parametrize("change", ["replace", "symlink", "hardlink", "directory",
                                    "mode", "remove"])
def test_auth_log_changed_path_never_reopened(tmp_path, monkeypatch, change):
    log, sentinel, diagnostics = tmp_path / "startup.log", tmp_path / "sentinel", {}
    sentinel.write_text("keyringAuth: loaded token, expiry=PRIVATE expired=true")
    original_open = Path.open

    def no_sentinel_read(path, *args, **kwargs):
        assert path.resolve() != sentinel
        return original_open(path, *args, **kwargs)

    monkeypatch.setattr(Path, "open", no_sentinel_read)
    with account.capture_auth_log(log, diagnostics):
        if change in {"replace", "symlink", "directory", "remove"}:
            log.unlink()
        if change == "replace":
            log.write_text("keyringAuth: loaded token, expiry=PRIVATE expired=true")
        elif change == "symlink":
            log.symlink_to(sentinel)
        elif change == "hardlink":
            (tmp_path / "other").hardlink_to(log)
        elif change == "directory":
            log.mkdir()
        elif change == "mode":
            log.chmod(0o644)
    assert diagnostics["auth_log"] == {
        "status": "unavailable" if change == "remove" else "replaced", "signals": [],
    }


@pytest.mark.parametrize("existing", ["regular", "symlink"])
def test_auth_log_existing_path_refuses_before_launch(tmp_path, existing):
    log, diagnostics = tmp_path / "startup.log", {}
    if existing == "regular":
        log.write_text("PRIVATE_EXISTING")
    else:
        log.symlink_to(tmp_path / "missing")
    with pytest.raises(FileExistsError), account.capture_auth_log(log, diagnostics):
        pytest.fail("must refuse before yielding")
    assert diagnostics["auth_log"] == {"status": "unavailable", "signals": []}


@pytest.mark.parametrize("ending", [b"", b"\n", b"true", b"trueX"])
def test_auth_log_bound_drops_partial_line(tmp_path, monkeypatch, ending):
    log, diagnostics = tmp_path / "startup.log", {}
    complete = b"keyringAuth: saved token invalid: PRIVATE\n"
    partial = b"keyringAuth: loaded token, expiry=PRIVATE expired="
    monkeypatch.setattr(account, "MAX_AUTH_LOG_BYTES", len(complete + partial))
    with account.capture_auth_log(log, diagnostics):
        log.write_bytes(complete + partial + ending + b"trailing data")
    assert diagnostics["auth_log"] == {
        "status": "truncated", "signals": ["stored_token_invalid"],
    }


def test_auth_log_unfinished_only_line_has_no_signal(tmp_path, monkeypatch):
    log, diagnostics = tmp_path / "startup.log", {}
    monkeypatch.setattr(account, "MAX_AUTH_LOG_BYTES", 30)
    with account.capture_auth_log(log, diagnostics):
        log.write_bytes(b"keyringAuth: saved token invalid: PRIVATE")
    assert diagnostics["auth_log"] == {"status": "truncated", "signals": []}


@pytest.mark.parametrize("failure", ["cancel", "process", "io"])
async def test_auth_log_survives_process_failure_and_cleanup(setup, failure):
    binary, env, _, temp = setup
    diagnostics, audit = {}, {}

    async def run(argv, **kwargs):
        if "--version" in argv:
            return Output(0, startup.VERSION.encode(), b"")
        log = Path(argv[argv.index("--log-file") + 1])
        assert log.stat().st_size == 0
        log.write_bytes(b"keyringAuth: loaded token, expiry=PRIVATE expired=true\n")
        error = {"cancel": asyncio.CancelledError, "process": ProcessError, "io": OSError}
        raise error[failure]()

    if failure == "cancel":
        with pytest.raises(asyncio.CancelledError):
            await account.probe(binary, env, run=run, diagnostics=diagnostics, audit=audit)
    else:
        await account.probe(binary, env, run=run, diagnostics=diagnostics, audit=audit)
    assert diagnostics["auth_log"] == {
        "status": "complete", "signals": ["stored_token_expired", "stored_token_loaded"],
    }
    assert audit["auth_metadata_unchanged"] and audit["executable_unchanged"]
    assert audit["outcome"] == "probe_error" and not list(temp.iterdir())


def test_auth_log_io_failure_does_not_mask_cancellation(tmp_path, monkeypatch):
    log, diagnostics = tmp_path / "startup.log", {}
    with pytest.raises(asyncio.CancelledError), account.capture_auth_log(log, diagnostics):
        monkeypatch.setattr(account.os, "fstat", lambda *_: (_ for _ in ()).throw(OSError()))
        raise asyncio.CancelledError
    assert diagnostics["auth_log"] == {"status": "unavailable", "signals": []}


@pytest.fixture
def setup(tmp_path, monkeypatch):
    home, temp = tmp_path / "home", tmp_path / "temp"
    home.mkdir(mode=0o700)
    temp.mkdir(mode=0o700)
    auth = home / account.AUTH_RELATIVE
    auth.parent.mkdir(parents=True, mode=0o700)
    auth.write_text("SYNTHETIC_AUTH_SENTINEL")
    auth.chmod(0o600)
    binary = home / "agy"
    binary.write_text("synthetic executable")
    binary.chmod(0o700)
    monkeypatch.setattr(startup, "valid_setup", lambda *_: True)
    return str(binary), {"HOME": str(home), "TMPDIR": str(temp)}, auth, temp


def initialized(kwargs, *, terminal=None, extra=False):
    home = Path(kwargs["environ"]["HOME"])
    for relative, directory in state.STATE_PATHS.values():
        path = home / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.mkdir(exist_ok=True) if directory else path.write_text("{}")
    events = [{"event": "init", "init": {
        "cwd": str(kwargs["cwd"]), "agent": startup.AGENT, "model": startup.MODEL,
        "permission_mode": "request-review",
        "tools": [*startup.TOOLS, *(["PRIVATE_EXTRA_TOOL"] if extra else [])],
    }}]
    if terminal:
        events.append({"event": "result", "result": {
            "status": terminal, "error": "" if terminal == "SUCCESS" else "refresh denied",
            "response": "", "num_turns": 0, "usage": dict.fromkeys(startup.COUNTERS, 0),
        }})
    return Output(0, "\n".join(map(json.dumps, events)).encode(), b"Bearer private-token")


@pytest.mark.parametrize("network", [False, True])
@pytest.mark.parametrize("terminal", [None, "SUCCESS", "ERROR"])
async def test_isolated_reference_empty_input_and_honest_outcome(setup, monkeypatch,
                                                               network, terminal):
    binary, env, auth, temp = setup
    original_open = Path.open
    parent_home = os.environ.get("HOME")
    auth_before = account.auth_metadata(Path(env["HOME"]))
    calls = []

    def forbid_auth_open(path, *args, **kwargs):
        assert path.resolve() != auth, "the host must never open credential contents"
        return original_open(path, *args, **kwargs)

    monkeypatch.setattr(Path, "open", forbid_auth_open)

    async def run(argv, **kwargs):
        calls.append(argv)
        child = kwargs["environ"]
        home, root = Path(child["HOME"]), Path(child["TMPDIR"])
        link = home / account.AUTH_RELATIVE
        assert child == {"HOME": str(home), "TMPDIR": str(root),
                         "PATH": "/usr/bin:/bin", "LANG": "en_US.UTF-8"}
        assert link.is_symlink() and link.readlink() == auth
        assert (link.parent / "settings.json").read_text() == "{}\n"
        assert (link.parent / "settings.json").stat().st_mode & 0o777 == 0o600
        assert root.stat().st_mode & 0o777 == 0o700
        assert root.parent == temp and kwargs["stdin"] == b""
        profile = Path(argv[2]).read_text()
        assert ('(deny network*)' not in profile) is network
        if "--version" in argv:
            assert kwargs["timeout"] == 10 and kwargs["max_output"] == 4096
            return Output(0, startup.VERSION.encode(), b"")
        assert "--print" not in argv and "--dangerously-skip-permissions" not in argv
        assert kwargs["timeout"] == 40 and kwargs["max_output"] == startup.MAX_OUTPUT
        return initialized(kwargs, terminal=terminal, extra=True)

    audit, diagnostics = {}, {}
    result = await account.probe(binary, {**env, "ANTHROPIC_API_KEY": "PRIVATE_IGNORED"},
                                 run=run, account_network=network, audit=audit,
                                 diagnostics=diagnostics)
    assert len(calls) == 2 and not list(temp.iterdir())
    assert os.environ.get("HOME") == parent_home
    assert account.auth_metadata(Path(env["HOME"])) == auth_before
    assert result == audit
    assert result["outcome"] == ("probe_error" if terminal == "ERROR"
                                 else "account_state_observed")
    assert result["auth_metadata_unchanged"] and result["executable_unchanged"]
    assert result["existing_auth_read_access"] and not result["credential_copy_created"]
    assert not result["adapter_ready"] and not result["billing_verified"]
    assert not result["model_review_verified"] and not result["declared_toolset_matches"]
    assert result["reported_total_tokens"] == (None if terminal is None else 0)
    assert result["observed_user_turns"] == (None if terminal is None else 0)
    assert all(result["state_paths_present"].values())
    assert "private-token" not in json.dumps(diagnostics)
    assert not any(value in json.dumps(result) for value in ("PRIVATE", str(auth), str(temp)))


@pytest.mark.parametrize("failure", ["missing", "empty", "large", "mode", "directory",
                                     "symlink", "parent_link", "parent_mode", "owner"])
async def test_invalid_auth_is_refused_without_launch(setup, monkeypatch, failure):
    binary, env, auth, temp = setup
    if failure == "missing":
        auth.unlink()
    elif failure == "empty":
        auth.write_text("")
    elif failure == "large":
        auth.write_text("a" * 65_537)
    elif failure == "mode":
        auth.chmod(0o640)
    elif failure == "directory":
        auth.unlink()
        auth.mkdir()
    elif failure == "symlink":
        auth.unlink()
        auth.symlink_to(binary)
    elif failure == "parent_link":
        parent = auth.parent
        moved = parent.with_name("moved")
        parent.rename(moved)
        parent.symlink_to(moved)
    elif failure == "parent_mode":
        auth.parent.chmod(0o770)
    else:
        monkeypatch.setattr(os, "getuid", lambda: auth.stat().st_uid + 1)

    async def run(*_, **__):
        pytest.fail("invalid credential metadata must refuse before process launch")

    audit = {}
    result = await account.probe(binary, env, run=run, audit=audit)
    assert result == audit and result["outcome"] == "probe_error"
    assert not result["existing_auth_read_access"] and not list(temp.iterdir())


@pytest.mark.parametrize("stage", ["version", "startup"])
@pytest.mark.parametrize("failure", ["cancel", "process", "io", "auth_drift", "binary_drift",
                                     "auth_removed", "binary_removed"])
async def test_failure_and_cancellation_preserve_final_comparisons(setup, stage, failure):
    binary, env, auth, temp = setup
    audit = {}
    calls = []

    async def run(argv, **kwargs):
        current = "version" if "--version" in argv else "startup"
        calls.append(current)
        if current == stage:
            if failure == "cancel":
                auth.write_text("changed synthetic auth")
                Path(binary).write_text("changed synthetic binary")
                raise asyncio.CancelledError
            if failure == "process":
                raise ProcessError("PRIVATE_PROCESS_ERROR")
            if failure == "io":
                raise OSError("PRIVATE_IO_ERROR")
            if failure == "auth_drift":
                auth.write_text("changed synthetic auth")
            if failure == "binary_drift":
                Path(binary).write_text("changed synthetic binary")
            if failure == "auth_removed":
                auth.unlink()
            if failure == "binary_removed":
                Path(binary).unlink()
        return (Output(0, startup.VERSION.encode(), b"") if current == "version"
                else initialized(kwargs))

    if failure == "cancel":
        with pytest.raises(asyncio.CancelledError):
            await account.probe(binary, env, run=run, audit=audit)
        assert "cancelled" in audit["errors"]
        assert audit["auth_metadata_unchanged"] is False
        assert audit["executable_unchanged"] is False
    else:
        result = await account.probe(binary, env, run=run, audit=audit)
        assert audit == result
        if failure.endswith("drift"):
            assert audit["auth_metadata_unchanged" if failure == "auth_drift"
                         else "executable_unchanged"] is False
        if failure.endswith("removed"):
            assert ("auth_metadata_check_failed" if failure == "auth_removed"
                    else "executable_check_failed") in audit["errors"]
    assert audit["outcome"] == "probe_error" and not list(temp.iterdir())
    assert "PRIVATE" not in json.dumps(audit)
    if stage == "version":
        assert calls == ["version"]


@pytest.mark.parametrize("failure", [
    "invalid_setup", "unexpected_environment", "version", "nonzero_version",
    "stream", "missing_state", "state_link",
])
async def test_setup_and_observation_failures(setup, monkeypatch, failure):
    binary, env, _, temp = setup
    calls = []
    if failure == "invalid_setup":
        monkeypatch.setattr(startup, "valid_setup", lambda *_: False)
    if failure == "unexpected_environment":
        env["GEMINI_API_KEY"] = "PRIVATE_OPERATOR_KEY"

    async def run(argv, **kwargs):
        calls.append(argv)
        if "--version" in argv:
            return Output(1 if failure == "nonzero_version" else 0,
                          b"1.2.1" if failure == "version" else startup.VERSION.encode(), b"")
        if failure == "stream":
            return Output(0, b"PRIVATE_INVALID_JSON", b"")
        output = initialized(kwargs)
        path = Path(kwargs["environ"]["HOME"]) / state.STATE_PATHS["cache_directory"][0]
        path.rmdir()
        if failure == "state_link":
            path.symlink_to(path.parent)
        return output

    result = await account.probe(binary, env, run=run)
    assert result["outcome"] == "probe_error" and not list(temp.iterdir())
    assert "PRIVATE" not in json.dumps(result)
    if failure in {"invalid_setup", "unexpected_environment"}:
        assert not calls and result["errors"] == [failure]


@pytest.mark.parametrize("account_network", [False, True])
def test_profile_protects_auth_and_each_ancestor_but_allows_state_children(
    setup, account_network,
):
    binary, env, _, temp = setup
    auth = account.auth_metadata(Path(env["HOME"]))
    root = temp / "fixture"
    link = root / "isolated-home" / account.AUTH_RELATIVE
    work = root / "workspace"
    text = account.profile(Path(binary), auth, root, link, work, account_network)
    assert ('(deny network*)' in text) is not account_network
    assert '(deny mach-lookup)' in text
    cursor = root
    for part in ("", *link.relative_to(root).parts):
        cursor /= part
        assert f'(deny file-write* (literal {json.dumps(str(cursor))}))' in text
    assert f'(deny file-write* (literal {json.dumps(str(auth.path))}))' in text
    assert f'(deny file-write* (subpath {json.dumps(str(work))}))' in text
    assert f'(deny file-write* (subpath {json.dumps(str(link.parent))}))' not in text


@pytest.mark.parametrize("parent", [".local/bin", 'directory with "quotes"/bin'])
@pytest.mark.parametrize("account_network", [False, True])
def test_profile_exposes_only_exact_executable_parent_metadata(setup, parent, account_network):
    _, env, _, temp = setup
    auth = account.auth_metadata(Path(env["HOME"]))
    binary = Path(env["HOME"]) / parent / "agy"
    root = temp / "fixture"
    link = root / "isolated-home" / account.AUTH_RELATIVE
    text = account.profile(binary, auth, root, link, root / "workspace", account_network)
    metadata_rules = [line for line in text.splitlines()
                      if line.startswith("(allow file-read")]
    assert metadata_rules == [
        f'(allow file-read-metadata (literal {json.dumps(str(binary.parent))}))',
    ]
    mach_rules = [line for line in text.splitlines() if line.startswith("(allow mach-lookup")]
    assert mach_rules == (
        ['(allow mach-lookup (global-name "com.apple.trustd.agent"))']
        if account_network else []
    )
    assert f'(deny process-exec (require-not (literal {json.dumps(str(binary))})))' in text
