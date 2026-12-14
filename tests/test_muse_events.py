"""Muse Code stream, version, subscription and boundary helpers, without a vendor process.

The `fixtures/muse/*.jsonl` streams were emitted by the installed 1.4.24 binary running the
production command against an inert loopback mock provider (fake key, network denied), so
the parser is pinned to the shape the vendor actually produces, not to a hand-written one.
`read_then_bash.session.jsonl` holds the structured tool-call records from that run's own
session log; the other streams are paired with the calls the mock actually sent.
"""

import json
from pathlib import Path

import pytest

from glovesoff import muse_events, muse_isolation, process

FIXTURES = Path(__file__).parent / "fixtures" / "muse"
PROMPT = "Read current/app.py and reply DONE"
MODEL = "muse-wonder-1.0"
Call = muse_events.Call


def fixture(name: str) -> bytes:
    return (FIXTURES / f"{name}.jsonl").read_bytes()


def read(path: str, call_id: str = "call_0", **extra) -> Call:
    return Call(call_id, "read_file", {"path": path, **extra})


# The calls the mock sent for each captured stream, one batch per model response.
CALLS = {
    "read_two": [[read("current/app.py")], [read("base/four.txt", "call_1")]],
    "refused_bash": [[Call("call_0", "bash", {"command": "cat /etc/hosts"})]],
    "bad_arguments": [[Call("call_0", "read_file", {"file": "current/app.py"})]],
    "outside_denied": [[read("/private/var/folders/x/outside/secret.txt")]],
    "runtime_read": [[read("/etc/hosts")]],
    "provider_400": [],
}


def workspace(tmp_path: Path) -> Path:
    work = tmp_path / "source"
    (work / "current").mkdir(parents=True, exist_ok=True)
    (work / "base").mkdir(exist_ok=True)
    (work / "current/app.py").write_text("def add(a, b):\n    return a + b\n")
    (work / "current/captured.py").write_text("CAPTURE\n")
    (work / "base/four.txt").write_text("a\nb\nc\nd\n")
    return work


def parse(raw: bytes, tmp_path: Path, calls=None, model: str = MODEL, prompt: str = PROMPT,
          name: str = "read_two"):
    batches = CALLS[name] if calls is None else calls
    return muse_events.parse(raw, workspace(tmp_path), model, prompt, batches)


def test_measured_two_read_stream_parses_clean(tmp_path):
    observed = parse(fixture("read_two"), tmp_path)
    assert observed.errors == ()
    assert observed.final == '{"findings": []}'
    assert observed.reads == ("base/four.txt", "current/app.py")
    assert observed.tool_calls == 2 and observed.tool_errors == 0
    assert observed.terminal_status == "completed"
    assert observed.reported_models == (MODEL,)
    assert observed.run_allowance == "absent"
    assert observed.usage.prompt_tokens == 300 and observed.usage.completion_tokens == 21
    assert observed.usage.reasoning_tokens == 6
    assert observed.counters["model_calls"] == 3


def test_real_session_log_calls_correlate_with_the_real_stream(tmp_path):
    batches, errors = muse_events.session_calls(fixture("read_then_bash.session"))
    assert errors == ()
    # The mock reused call_0 in both responses; batches keep them apart.
    assert batches == [
        [Call("call_0", "read_file", {"path": "current/captured.py", "offset": 1})],
        [Call("call_0", "bash", {"command": "true"})],
    ]
    observed = muse_events.parse(fixture("read_then_bash"), workspace(tmp_path), MODEL,
                                 "Read current/captured.py, then answer.", batches)
    assert observed.errors == () and observed.reads == ("current/captured.py",)
    assert observed.refused_tools == ("bash",)


def test_session_log_parser_is_strict():
    good = fixture("read_then_bash.session")
    assert "session_log_malformed" in muse_events.session_calls(b"not json\n" + good)[1]
    record = json.loads(good.splitlines()[0])
    record["payload"]["event"]["tool_calls"].append(
        dict(record["payload"]["event"]["tool_calls"][0]))
    duplicate = json.dumps(record).encode() + b"\n"
    assert "duplicate_call_id" in muse_events.session_calls(duplicate)[1]
    record["payload"]["event"]["tool_calls"] = [{"call_id": "c", "name": "read_file",
                                                 "args": "{not json"}]
    batches, errors = muse_events.session_calls(json.dumps(record).encode() + b"\n")
    assert errors == () and batches == [[Call("c", "read_file", None)]]
    record["payload"]["event"]["tool_calls"] = [{"call_id": 1, "name": "read_file"}]
    assert "session_log_malformed" in muse_events.session_calls(
        json.dumps(record).encode() + b"\n")[1]


def test_refused_undeclared_tool_is_counted_not_failed(tmp_path):
    observed = parse(fixture("refused_bash"), tmp_path, name="refused_bash")
    assert observed.errors == ()
    assert observed.refused_tools == ("bash",) and observed.refused_tool_calls == 1
    assert observed.tool_calls == 0 and observed.final


def test_malformed_read_arguments_are_a_tool_error(tmp_path):
    # Schema-invalid arguments carry no path; the tool failed, so nothing was read.
    observed = parse(fixture("bad_arguments"), tmp_path, name="bad_arguments")
    assert observed.errors == () and observed.tool_errors == 1 and observed.reads == ()


def test_undeclared_tool_that_runs_fails(tmp_path):
    def ran(records):
        rejected = first(records, "task.lifecycle.rejected")
        rejected["payload_type"] = "task.lifecycle.started"
        rejected["payload"]["event"] = {"kind": "started", "task_id": rejected["payload"][
            "task_id"]}

    observed = parse(edited(ran, "refused_bash"), tmp_path, name="refused_bash")
    assert "unexpected_tool" in observed.errors and observed.unexpected == ("bash",)


def test_sandbox_denied_outside_read_is_a_tool_error(tmp_path):
    observed = parse(fixture("outside_denied"), tmp_path, name="outside_denied")
    assert observed.errors == ()
    assert observed.tool_errors == 1 and observed.reads == ()


def test_successful_read_outside_captured_source_fails(tmp_path):
    # The OS allowlist keeps runtime files such as /etc/hosts readable for the vendor
    # process; the harness rejects the model having read one.
    observed = parse(fixture("runtime_read"), tmp_path, name="runtime_read")
    assert "outside_source_read" in observed.errors and observed.final == ""


def test_provider_failure_terminal_fails(tmp_path):
    observed = parse(fixture("provider_400"), tmp_path, name="provider_400")
    assert {"model_task_failed", "vendor_error"} <= set(observed.errors)
    assert observed.terminal_status == "failed" and observed.final == ""


def rows(name: str = "read_two") -> list[dict]:
    return [json.loads(line) for line in fixture(name).splitlines()]


def encode(records: list[dict]) -> bytes:
    return b"".join(json.dumps(r).encode() + b"\n" for r in records)


def edited(change, name: str = "read_two") -> bytes:
    records = rows(name)
    change(records)
    return encode(records)


def first(records, payload_type):
    return next(r for r in records if r["payload_type"] == payload_type)


def displayed(path: str, body: str = "1|x") -> bytes:
    """The read_two stream with its first read answered as the vendor displays `path`."""
    text = f"Read text file `{path}`.\n{body}"
    return edited(lambda r: first(r, "tool.result")["payload"].update(text=text))


@pytest.mark.parametrize(
    "change, error",
    [
        (lambda r: r.insert(3, {**r[3], "payload_type": "subagent.spawned"}), "unknown_event"),
        (lambda r: first(r, "run.model.configured")["payload"].update(
            model_id="muse-spark-1.3"), "model_mismatch"),
        (lambda r: first(r, "run.usage")["payload"]["models"][0].update(model="other"),
         "model_mismatch"),
        (lambda r: first(r, "turn.input.user")["payload"].update(prompt="other"),
         "prompt_mismatch"),
        (lambda r: first(r, "tool.result")["payload"]["correlation_facts"].update(
            tool_name="bash"), "unexpected_tool"),
        (lambda r: first(r, "tool.result")["payload"].update(text="something else"),
         "tool_result_mismatch"),
        (lambda r: first(r, "tool.result")["payload"].update(call_id="call_9"),
         "unrecognized_tool_result"),
        (lambda r: first(r, "tool.result")["payload"].pop("call_id"),
         "unrecognized_tool_result"),
        (lambda r: first(r, "task.lifecycle.proposed")["payload"]["event"].update(
            task_kind="workflow.child"), "unexpected_task"),
        (lambda r: first(r, "task.lifecycle.side_effect_intent")["payload"]["event"].update(
            parent_task_id="parent"), "unexpected_delegation"),
        (lambda r: first(r, "run.usage")["payload"].update(children_included=True),
         "unexpected_delegation"),
        (lambda r: first(r, "run.usage")["payload"].update(
            children_included=True, children={"models": [{"model": MODEL}]}),
         "unexpected_delegation"),
        (lambda r: r.append(dict(r[-1])), "after_terminal"),
        (lambda r: r.pop(), "incomplete_lifecycle"),
        (lambda r: r.remove(first(r, "run.usage")), "incomplete_lifecycle"),
        (lambda r: first(r, "run.terminal.completed")["payload"].update(text=" "),
         "missing_final"),
        (lambda r: r[2].update(stream={"kind": "session", "id": "other"}), "session_mismatch"),
        (lambda r: r[2]["payload"].update(command_id="other"), "command_mismatch"),
        (lambda r: r[2].update(schema_version=2), "malformed_event"),
        (lambda r: r.remove(next(x for x in r if x["payload_type"] ==
                                 "task.lifecycle.completed")), "unfinished_task"),
    ],
)
def test_fail_closed_on_unmeasured_or_inconsistent_streams(tmp_path, change, error):
    observed = parse(edited(change), tmp_path)
    assert error in observed.errors and observed.final == ""


def test_an_empty_child_list_is_not_delegation(tmp_path):
    # Muse Code 1.5.1 always sets the flag and lists the child models that ran.
    observed = parse(edited(lambda r: first(r, "run.usage")["payload"].update(
        children_included=True, children={"models": []})), tmp_path)
    assert observed.errors == () and observed.final


# --- the read target comes from the structured call, never from display text ----------


def crafted_directory(tmp_path: Path) -> tuple[Path, str]:
    work = workspace(tmp_path).resolve()
    # A reviewed repository can name a directory "x`.<newline>"; capture projects it.
    (work / "current" / "x`.\n").mkdir()
    (tmp_path / "state.txt").write_text("STATE\n")
    return work, f"{work}/current/x`.\n/../../../state.txt"


def test_crafted_name_cannot_disguise_an_outside_read(tmp_path):
    work, path = crafted_directory(tmp_path)
    raw = displayed(path, "1|STATE")
    # What the display text alone suggests: a complete first line naming a path inside
    # current/. A text-only check is fooled; the structured path is not.
    text = first([json.loads(line) for line in raw.splitlines()], "tool.result")[
        "payload"]["text"]
    assert text.split("\n", 1)[0] == f"Read text file `{work}/current/x`."
    observed = parse(raw, tmp_path, [[read(path)], [read("base/four.txt", "call_1")]])
    assert "unsafe_read_path" in observed.errors and observed.final == ""
    assert "current/x" not in " ".join(observed.reads)


@pytest.mark.parametrize("name", ["b`q.py", "c\x01d.py", "n\nl.py", "t\td.py", "d\x7fe.py"])
def test_backtick_and_control_character_paths_fail_even_inside(tmp_path, name):
    workspace(tmp_path)
    (tmp_path / "source" / "current" / name).write_text("x\n")
    path = f"current/{name}"
    observed = parse(displayed(path), tmp_path, [[read(path)], [read("base/four.txt",
                                                                      "call_1")]])
    assert "unsafe_read_path" in observed.errors and observed.final == ""


@pytest.mark.parametrize("path", ["current/../current/app.py", "../source/current/app.py",
                                  "current/./../base/four.txt"])
def test_dot_dot_segments_fail(tmp_path, path):
    observed = parse(displayed(path), tmp_path, [[read(path)], [read("base/four.txt",
                                                                      "call_1")]])
    assert "unsafe_read_path" in observed.errors and observed.final == ""


def test_text_and_structured_path_disagree(tmp_path):
    raw = displayed("current/app.py")
    observed = parse(raw, tmp_path, [[read("base/four.txt")], [read("base/four.txt",
                                                                    "call_1")]])
    assert "tool_result_mismatch" in observed.errors and observed.final == ""


@pytest.mark.parametrize(
    "calls, error",
    [
        ([[read("current/app.py")]], "unrecognized_tool_result"),  # second result unmatched
        ([[read("current/app.py")], [read("base/four.txt", "call_1")],
          [read("base/four.txt", "call_2")]], "unanswered_tool_call"),
        ([[read("current/app.py"), read("base/four.txt", "call_1")]],
         "unrecognized_tool_result"),  # results arrive in two batches, not one
        ([[Call("call_0", "search", {"path": "current/app.py"})],
          [read("base/four.txt", "call_1")]], "unrecognized_tool_result"),
        ([[Call("call_0", "read_file", None)], [read("base/four.txt", "call_1")]],
         "unrecognized_tool_result"),  # a successful read without a structured path
    ],
)
def test_results_must_correlate_one_to_one(tmp_path, calls, error):
    observed = parse(fixture("read_two"), tmp_path, calls)
    assert error in observed.errors and observed.final == ""


@pytest.mark.parametrize("path", ["current/missing.py", "/etc/hosts", "current",
                                  "current/x"])
def test_successful_read_must_resolve_to_an_existing_projected_file(tmp_path, path):
    observed = parse(displayed(path), tmp_path, [[read(path)], [read("base/four.txt",
                                                                      "call_1")]])
    assert "outside_source_read" in observed.errors and observed.final == ""


def test_symlink_inside_projection_to_outside_fails(tmp_path):
    workspace(tmp_path)
    (tmp_path / "secret.txt").write_text("S\n")
    (tmp_path / "source/current/link.py").symlink_to(tmp_path / "secret.txt")
    observed = parse(displayed("current/link.py"), tmp_path,
                     [[read("current/link.py")], [read("base/four.txt", "call_1")]])
    assert "outside_source_read" in observed.errors


def test_absolute_read_inside_captured_source_counts(tmp_path):
    work = workspace(tmp_path).resolve()
    path = str(work / "current" / "app.py")
    observed = parse(displayed(path), tmp_path, [[read(path)], [read("base/four.txt",
                                                                      "call_1")]])
    assert observed.errors == () and "current/app.py" in observed.reads


def test_malformed_partial_and_oversized_lines(tmp_path):
    raw = fixture("read_two")
    assert "partial_stream" in parse(raw.rstrip(b"\n"), tmp_path).errors
    assert "malformed_event" in parse(b"not json\n" + raw, tmp_path).errors
    assert "malformed_event" in parse(b'{"a": 1, "a": 2}\n' + raw, tmp_path).errors
    assert "malformed_event" in parse(b"[1]\n" + raw, tmp_path).errors
    assert "incomplete_lifecycle" in parse(b"", tmp_path, []).errors


def test_unknown_labels_are_bounded(tmp_path):
    long_kind = "x" * 500
    observed = parse(edited(lambda r: r.insert(3, {**r[3], "payload_type": long_kind})),
                     tmp_path)
    assert observed.unexpected == ("unrecognized",)


# --- version --------------------------------------------------------------------------

FLOOR = muse_isolation.MINIMUM_VERSION


@pytest.mark.parametrize(
    "stdout, expected",
    [
        (f"Muse Code {FLOOR} ({FLOOR}-R9131.1)\n", (FLOOR, f"{FLOOR}-R9131.1")),
        (f"Muse Code {FLOOR} ({FLOOR}-R9131)", (FLOOR, f"{FLOOR}-R9131")),
        ("Muse Code 1.4.100 (1.4.100-R1)\n", ("1.4.100", "1.4.100-R1")),
        ("Muse Code 2.0.0 (2.0.0-R7.2)\n", ("2.0.0", "2.0.0-R7.2")),
    ],
)
def test_version_at_or_above_floor(stdout, expected):
    assert muse_isolation.version(process.Output(0, stdout.encode(), b"")) == expected


@pytest.mark.parametrize("found", ["1.4.23", "1.4.18", "1.3.99", "0.9.0"])
def test_version_below_floor_refuses_with_parsed_numbers(found):
    with pytest.raises(ValueError, match=f"Muse Code {FLOOR} or later") as raised:
        muse_isolation.version(process.Output(0, f"Muse Code {found} ({found}-R1)\n".encode(),
                                              b""))
    assert str(raised.value).endswith(f"found {found}")


@pytest.mark.parametrize(
    "output",
    [
        process.Output(0, b"Muse Code 1.4.25 (1.4.24-R1)\n", b""),
        process.Output(0, b"Muse Code 1.4.25-beta (1.4.25-beta-R1)\n", b""),
        process.Output(0, b"Muse Code 1.4.25 (1.4.25-PRIVATE)\n", b""),
        process.Output(0, b"PRIVATE Muse Code 1.4.25 (1.4.25-R1)\n", b""),
        process.Output(0, b"1.4.25\n", b""),
        process.Output(0, b"Muse Code 1.04.25 (1.04.25-R1)\n", b""),
        process.Output(0, b"", b""),
        process.Output(2, b"Muse Code 1.4.25 (1.4.25-R1)\n", b""),
    ],
)
def test_unrecognized_version_refuses_without_quoting(output):
    with pytest.raises(ValueError) as raised:
        muse_isolation.version(output)
    assert "PRIVATE" not in str(raised.value) and "found" not in str(raised.value)


# --- subscription ---------------------------------------------------------------------


def usage(payload, code=0) -> process.Output:
    data = payload if isinstance(payload, bytes) else json.dumps(payload).encode()
    return process.Output(code, data, b"")


ACTIVE = {"schemaVersion": 1, "allowance": {
    "tier": "muse_code_pro", "window": {"usedPercent": 12.5, "resetsAtMs": 1},
    "weekly": {"usedPercent": 40, "resetsAtMs": 2}}, "reason": None, "hint": None}


def test_reported_allowance_is_accepted_and_bounded():
    assert muse_isolation.subscription(usage(ACTIVE)) == {
        "status": "allowance_reported", "tier": "muse_code_pro",
        "window_used_percent": 12.5, "weekly_used_percent": 40.0,
    }
    odd = {**ACTIVE, "allowance": {"tier": "PRIVATE tier text!", "window": "x"}}
    assert muse_isolation.subscription(usage(odd))["tier"] is None


@pytest.mark.parametrize(
    "output, words",
    [
        # Measured on this machine with no plan (1.4.24).
        (usage({"schemaVersion": 1, "allowance": None, "reason": "no_allowance", "hint": None}),
         ["no_allowance", "pay-as-you-go", "muse login", "muse usage"]),
        (usage({"schemaVersion": 1, "allowance": None, "reason": "api_key", "hint": None}),
         ["api_key", "API-key credential"]),
        (usage({"schemaVersion": 1, "allowance": None, "reason": "server_sent_no_usage"}),
         ["server_sent_no_usage", "interactively"]),
        (usage({"schemaVersion": 1, "allowance": {}, "reason": None}), ["unrecognized"]),
        (usage({"schemaVersion": 1, "allowance": None, "reason": "PRIVATE reason text"}),
         ["unrecognized"]),
        (usage({**ACTIVE, "allowance": {"window": {"usedPercent": 100}}}), ["fully used"]),
        (usage({**ACTIVE, "allowance": {"weekly": {"usedPercent": 101.5}}}), ["weekly"]),
        (usage({"schemaVersion": 2, "allowance": {"tier": "x"}}), ["unrecognized reply"]),
        (usage(b"PRIVATE not json"), ["unrecognized reply"]),
        (usage(b'{"schemaVersion":1,"schemaVersion":1,"allowance":{"t":1}}'),
         ["unrecognized reply"]),
        (usage(ACTIVE, code=1), ["exited nonzero"]),
    ],
)
def test_no_reported_allowance_refuses_with_reason_and_remedy(output, words):
    with pytest.raises(muse_isolation.SubscriptionRefused) as raised:
        muse_isolation.subscription(output)
    message = str(raised.value)
    assert all(word in message for word in words), message
    assert "PRIVATE" not in message
    assert "billed pay-as-you-go" in message or "overage" in message


# --- executable, environment and boundary ---------------------------------------------


def install(directory: Path, build: str = f"{FLOOR}-R9131.1") -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    launcher = directory / "muse"
    launcher.write_text("#!/bin/bash\nexit 99\n")
    launcher.chmod(0o755)
    (directory / ".muse-version").write_text(build + "\n")
    binary = directory / f"muse-bin-{build}"
    binary.write_bytes(b"\xcf\xfa\xed\xfe binary")
    binary.chmod(0o755)
    return launcher


def test_launcher_resolves_to_its_selected_binary(tmp_path):
    launcher = install(tmp_path / "bin")
    link = tmp_path / "link-muse"
    link.symlink_to(launcher)
    resolved = muse_isolation.resolve(str(link))
    assert resolved.binary == (tmp_path / "bin" / f"muse-bin-{FLOOR}-R9131.1").resolve()
    assert resolved.launcher == launcher.resolve() and resolved.build == f"{FLOOR}-R9131.1"
    direct = muse_isolation.resolve(str(resolved.binary))
    assert direct.binary == resolved.binary and direct.launcher is None


@pytest.mark.parametrize("fault", ["relative", "missing_binary", "bad_selection",
                                   "writable_binary", "symlinked_binary", "long_selection"])
def test_unsafe_or_unrecognized_install_refuses(tmp_path, fault):
    launcher = install(tmp_path / "bin")
    binary = tmp_path / "bin" / f"muse-bin-{FLOOR}-R9131.1"
    configured = str(launcher)
    if fault == "relative":
        configured = "bin/muse"
    elif fault == "missing_binary":
        binary.unlink()
    elif fault == "bad_selection":
        (tmp_path / "bin" / ".muse-version").write_text("../../evil\n")
    elif fault == "writable_binary":
        binary.chmod(0o777)
    elif fault == "symlinked_binary":
        target = tmp_path / "elsewhere"
        binary.rename(target)
        binary.symlink_to(target)
    else:
        (tmp_path / "bin" / ".muse-version").write_text("1.4.24-R1" + "\n" * 80)
    with pytest.raises(ValueError):
        muse_isolation.resolve(configured)


@pytest.fixture
def mac(monkeypatch):
    monkeypatch.setattr(muse_isolation, "supported_platform", lambda: True)


@pytest.mark.parametrize("name", ["META_API_KEY", "META_BASE_URL", "MUSE_CHANNEL",
                                  "MUSE_AUTH_PATH", "TBH_MINT_BASE_URL", "LLAMA_API_KEY",
                                  "meta_api_key"])
def test_environment_refuses_provider_and_credential_overrides(tmp_path, mac, name):
    environ = {"HOME": str(tmp_path), "TMPDIR": str(tmp_path), name: "set"}
    with pytest.raises(ValueError, match="META_\\*"):
        muse_isolation.environment(environ)
    # An empty value is not an override.
    assert muse_isolation.environment({**environ, name: ""})["HOME"] == str(tmp_path)


def test_environment_keeps_only_locating_values(tmp_path, mac):
    config = tmp_path / "xdg"
    config.mkdir()
    env = muse_isolation.environment({
        "HOME": str(tmp_path), "TMPDIR": str(tmp_path), "XDG_CONFIG_HOME": str(config),
        "OPENAI_API_KEY": "unrelated", "PATH": "/opt/evil",
    })
    assert env == {"HOME": str(tmp_path), "TMPDIR": str(tmp_path),
                   "XDG_CONFIG_HOME": str(config)}
    assert muse_isolation.config_dir(env) == config / "muse"
    with pytest.raises(ValueError, match="user-owned temporary"):
        muse_isolation.environment({"HOME": str(tmp_path), "TMPDIR": "/tmp"})


def account(tmp_path: Path) -> Path:
    config = tmp_path / "account" / ".config" / "muse"
    config.mkdir(parents=True, mode=0o700)
    auth = config / "auth.json"
    auth.write_text("SYNTHETIC-CREDENTIAL")
    auth.chmod(0o600)
    return config


def test_credential_metadata_never_reads_contents(tmp_path, monkeypatch):
    config = account(tmp_path)
    opened = []
    real_open = Path.open
    monkeypatch.setattr(Path, "open", lambda self, *a, **k: opened.append(self)
                        or real_open(self, *a, **k))
    metadata = muse_isolation.auth_metadata(config)
    assert metadata.path == (config / "auth.json").resolve() and not opened
    for change in (lambda p: p.chmod(0o644), lambda p: p.write_text("")):
        change(config / "auth.json")
        with pytest.raises(ValueError, match="muse login"):
            muse_isolation.auth_metadata(config)


def test_prepare_links_credential_and_writes_private_settings(tmp_path):
    config = account(tmp_path)
    auth = muse_isolation.auth_metadata(config)
    binary = tmp_path / "muse-bin"
    binary.write_text("x")
    root = tmp_path / "root"
    root.mkdir()
    home, work, env, prefix = muse_isolation.prepare(root, binary, auth)
    linked = home / ".config" / "muse" / "auth.json"
    assert linked.is_symlink() and linked.resolve() == auth.path
    settings = json.loads((home / ".config" / "muse" / "settings.json").read_text())
    assert settings["contributor_mode_enabled"] is False
    assert env["HOME"] == str(home) and env["XDG_CONFIG_HOME"] == str(home / ".config")
    assert set(env) == {"HOME", "TMPDIR", "PATH", "LANG", "XDG_CONFIG_HOME",
                        "XDG_DATA_HOME", "XDG_STATE_HOME", "XDG_CACHE_HOME"}
    assert prefix[:2] == ["/usr/bin/sandbox-exec", "-f"] and prefix[3] == str(binary)
    policy = Path(prefix[2]).read_text()
    assert "(deny file-read* (require-all" in policy
    assert f'(require-not (subpath "{work.resolve()}"))' in policy
    assert f'(require-not (subpath "{auth.path}"))' in policy
    # Only the credential file itself is readable; its directory and the account are not.
    assert f'(subpath "{config.resolve()}")' not in policy
    assert f'(subpath "{config.parent.parent.resolve()}")' not in policy
    assert '(literal "/Library/Application Support")' in policy
    assert f'(deny file-write* (require-not (subpath "{home.resolve()}")))' in policy
    assert f'(deny file-write* (literal "{auth.path}"))' in policy
    assert f'(deny process-exec (require-not (literal "{binary}")))' in policy


def test_command_is_fixed_and_carries_no_forbidden_flag(tmp_path):
    prompt = tmp_path / "prompt.md"
    argv = muse_isolation.command(["muse"], MODEL, "high", prompt)
    assert argv == [
        "muse", "exec", "--json", "--provider", "meta", "--model", MODEL,
        "--reasoning-effort", "high", "--prompt-file", str(prompt),
        "--contributor-mode", "off", "--approval-mode", "never", "--approval-judge", "off",
        "--disable-web-tools", "--disable-write", "--disable-shell",
        "--disable-request-user-input", "--no-foreign-personal-context",
        "--disable-reminders", "--sandbox-network", "restricted",
        "-c", 'run.toolset=["read_file"]', "-c", "telemetry.enabled=false",
        "-c", "local_session_messaging.enabled=false",
    ]
    assert "--no-session-log" in muse_isolation.FORBIDDEN
    assert not set(argv) & set(muse_isolation.FORBIDDEN)
    assert "--reasoning-effort" not in muse_isolation.command(["muse"], MODEL, None, prompt)
