"""Stock discovery must keep the selected route, scope, limits and evidence."""

import subprocess
from contextlib import asynccontextmanager
from dataclasses import replace
from pathlib import Path

import pytest

from glovesoff import access, pi_engine, pi_source, run, snapshot, transport
from glovesoff.pi_gateway import PiLimits
from glovesoff.registry import Lens

CLAUDE = Lens("rival", "claude_cli", "claude-fable-5-2", "full", "adversarial")
API = Lens(
    "rival",
    "api",
    "deepseek-v4.1-flash",
    "full",
    "adversarial",
    profile="litellm",
    endpoint="chosen",
    options={"reasoning_effort": "high"},
)


def git(repo, *args):
    return subprocess.check_output(["git", *args], cwd=repo).decode().strip()


def test_pair_uses_only_frozen_filtered_bytes(git_repo: Path, tmp_path: Path):
    (git_repo / ".gitignore").write_text("ignore.txt\n")
    (git_repo / "ignore.txt").write_text("not eligible")
    (git_repo / ".env").write_text("not eligible")
    (git_repo / "link").symlink_to("app.py")
    (git_repo / "app.py").rename(git_repo / "moved.py")
    (git_repo / "new résumé.txt").write_text("frozen")
    git(git_repo, "add", "moved.py")
    (git_repo / "moved.py").write_text("unstaged")
    with snapshot.materialize(git_repo, "diff") as snap:
        (git_repo / "new résumé.txt").write_text("AFTER CAPTURE")
        repo = tmp_path / "pair"
        base, head = pi_source.project(snap, repo, None)
        assert git(repo, "show", f"{base}:app.py").startswith("def add")
        assert git(repo, "show", f"{head}:new résumé.txt") == "frozen"
        assert git(repo, "show", f"{head}:moved.py") == "unstaged"
        assert git(
            repo, "-c", "core.quotePath=false", "ls-tree", "-r", "--name-only", head
        ).splitlines() == [".gitignore", "moved.py", "new résumé.txt"]
        assert git(repo, "remote") == ""
        assert git(repo, "rev-list", "--count", "HEAD") == "2"


def test_plan_addition_only(git_repo, tmp_path):
    (git_repo / "plan.md").write_text("proposed change")
    (git_repo / "app.py").write_text("supporting code")
    with snapshot.materialize(git_repo, "plan", target="plan.md") as snap:
        repo = tmp_path / "pair"
        base, head = pi_source.project(snap, repo, "plan.md")
        assert git(repo, "diff", "--name-only", base, head) == "plan.md"
        assert git(repo, "show", f"{base}:app.py") == "supporting code"


def test_pi_routes_per_reviewer(tmp_path):
    assert pi_engine.eligible(CLAUDE)
    assert pi_engine.eligible(API)
    for transport_name in ("codex_cli", "agy_cli", "muse_cli"):
        assert not pi_engine.eligible(replace(CLAUDE, transport=transport_name))
    assert not pi_engine.eligible(replace(API, profile="gemini"))
    assert pi_engine.preview(CLAUDE, {"HOME": str(tmp_path)})["engine"] == "native"


@pytest.mark.asyncio
async def test_provider_accounting_and_cap():
    from glovesoff.pi_gateway import Gateway

    calls = []

    async def send(**kw):
        calls.append(kw)
        return transport.RawResponse(
            "done", API.model, transport.Usage(10, 19, 1, 0.25), finish_reason="stop"
        )

    task = run.Investigation(API, "test", 20, 10, limits=run.Limits(requests=2))
    gateway = Gateway(task, send, PiLimits(completion_tokens=20, requests=2))
    request = {"model": API.model, "messages": [{"role": "user", "content": "hi"}]}
    assert b"done" in await gateway.respond(request)
    assert calls[0]["request_options"] == API.options
    assert calls[0]["endpoint"] == "chosen" and calls[0]["token_cap"] == 20
    with pytest.raises(ValueError):
        await gateway.respond({**request, "model": "substitute"})
    assert len(calls) == 1 and gateway.usage[0].cost_usd == 0.25


def test_pi_rejects_reserved_names_and_masks_credentials(git_repo, tmp_path):
    key = "sk-" + "1" * 32
    (git_repo / "log.txt").write_text(f"example\n{key}\nlast")
    with snapshot.materialize(git_repo, "diff") as snap:
        repo = tmp_path / "pair"
        pi_source.project(snap, repo, None)
        masked = git(repo, "show", "HEAD:log.txt")
        assert key not in masked and masked.count("\n") == 2
        for path in ("./a", "../x", ".GiT/HEAD", ".review-panel/key", "a/.git/config"):
            assert not pi_source.compatible(replace(snap, files={path: snap.files["log.txt"]}))


@pytest.mark.asyncio
async def test_prelaunch_projection_failure_can_use_same_native(
    git_repo, tmp_path, monkeypatch
):
    from glovesoff import pi_runtime

    (git_repo / "app.py").write_text("updated")
    seen = []

    async def native(self, task):
        seen.append(task.lens)
        return replace(pi_engine._initial(task), metadata={}, status="completed", usable=True)

    def unavailable(*args):
        raise FileNotFoundError("no git")

    monkeypatch.setattr(run.ApiRunner, "investigate", native)
    monkeypatch.setattr(pi_source, "project", unavailable)
    runner = pi_engine.Runner(
        run.ApiRunner(None), pi_runtime.Runtime(tmp_path, tmp_path), "auto"
    )
    with snapshot.materialize(git_repo, "diff") as source:
        task = run.Investigation(API, "question", 2048, 10, source=source)
        outcome = await runner.investigate(task)
        assert outcome.usable and outcome.metadata["engine"] == "native" and seen == [API]
        strict = await replace(runner, choice="pi").investigate(task)
        assert strict.status == "failed" and seen == [API]
        signed = await replace(runner, pin_preview=True).investigate(task)
        assert signed.termination == "pi_unavailable" and seen == [API]


@pytest.fixture
def fake_listener(monkeypatch):
    @asynccontextmanager
    async def serve(self):
        yield {"baseUrl": "http://127.0.0.1:1/v1"}

    monkeypatch.setattr(pi_engine.Gateway, "serve", serve)


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["diff", "excerpt", "proposal"])
async def test_review_brief_reaches_pi_and_native(
    git_repo, tmp_path, monkeypatch, fake_listener, mode
):
    from glovesoff import claude_runner, codex_runner, pi_runtime, process, review

    (git_repo / "app.py").write_text("def install(): pass\n")
    goal = "Support upgrades from v1. Trace app.py and rollback tests. GET returned 200."
    excerpt = "Proposal — migrate each record once.\n" if mode != "diff" else None
    target = snapshot.CHAT_FILE if excerpt else None
    notes = []

    async def inspect(argv, **kwargs):
        notes.append(kwargs["stdin"].decode())
        assert goal not in " ".join(argv)
        repo = kwargs["cwd"]
        files = git(repo, "ls-tree", "-r", "--name-only", "HEAD").splitlines()
        assert ("app.py" in files) == (mode != "excerpt")
        if excerpt:
            assert git(repo, "show", "HEAD:" + target) == excerpt.strip()
        raise process.ProcessError("offline test stops before launch")

    monkeypatch.setattr(process, "execute", inspect)
    runner = pi_engine.Runner(
        run.ApiRunner(None), pi_runtime.Runtime(tmp_path, tmp_path), "pi"
    )
    native = []
    investigate = runner.investigate

    async def probe(task):
        native.extend((claude_runner._prompt(task), codex_runner._prompt(task)))
        await investigate(task)
        return replace(pi_engine._initial(task), metadata={}, status="completed", usable=True)

    monkeypatch.setattr(runner, "investigate", probe)
    await review.review(
        git_repo, settings={"panel": ["glm"]}, runners={"glm": runner}, focus=goal,
        chat_text=excerpt, with_code=mode == "proposal", run_root=tmp_path / "runs",
    )
    assert len(notes) == 1 and len(native) == 2
    for prompt in [*notes, *native]:
        assert goal in prompt and "independently" in prompt
        if excerpt:
            assert excerpt in prompt
            assert ("No project files" in prompt) == (mode == "excerpt")


@pytest.mark.asyncio
async def test_pi_failure_after_launch_never_retries_native(
    git_repo, tmp_path, monkeypatch, fake_listener
):
    from glovesoff import pi_runtime, process

    (git_repo / "app.py").write_text("update")
    calls = []

    async def execute(argv, **kwargs):
        calls.append((argv, kwargs["cwd"]))
        assert "GLOVESOFF_LOCAL_KEY" in kwargs["environ"]
        assert "--no-pr-comment" in argv
        raise process.ProcessError("unknown outcome")

    async def fail(*args):
        pytest.fail("unexpected Native retry")

    monkeypatch.setattr(process, "execute", execute)
    monkeypatch.setattr(run.ApiRunner, "investigate", fail)
    runner = pi_engine.Runner(
        run.ApiRunner(None), pi_runtime.Runtime(tmp_path, tmp_path), "auto"
    )
    with snapshot.materialize(git_repo, "diff") as source:
        task = run.Investigation(API, "question", 2048, 10, source=source)
        result = await runner.investigate(task)
        assert len(calls) == 1 and not calls[0][1].exists()
        assert not result.usable and result.status == "failed"
        assert result.metadata["engine"] == "pi"


@pytest.mark.asyncio
async def test_gateway_rejects_identity_drift_and_tracks_failed_cost():
    from glovesoff import independence
    from glovesoff.pi_gateway import Gateway

    async def drift(**kw):
        return transport.RawResponse("reply", "wrong-model", transport.Usage(1, 1, 0, 0.2))

    gateway = Gateway(run.Investigation(API, "seed", 1024, 10), drift, PiLimits())
    with pytest.raises(independence.IdentityError):
        await gateway.respond({"model": API.model, "messages": []})
    assert gateway.usage[0].cost_usd == 0.2


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "scenario, expected",
    [
        ("normal", "completed"),
        ("partial", "limited"),
        ("aborted", "limited"),
        ("empty_partial", "failed"),
        ("missing", "failed"),
        ("wrong", "failed"),
        ("unbound", "failed"),
        ("unanchored", "failed"),
        ("bad_vote", "failed"),
        ("out_of_turns", "failed"),
        ("early_stop", "failed"),
        ("early_timeout", "failed"),
        ("final_vote", "completed"),
    ],
)
async def test_pi_submission_requires_binding(
    git_repo, tmp_path, monkeypatch, scenario, expected
):
    from glovesoff import pi_runtime, process

    (git_repo / "app.py").write_text("changed\nsecond line\n")

    async def execute(argv, **kwargs):
        import json

        config = json.loads((kwargs["cwd"].parent / "config.json").read_bytes())
        paths = config["roster"][0]["extraExtensionPaths"]
        assert Path(paths[-1]).name == "activity.mjs"
        assert "seatBudgetMs" not in config["defaults"]
        assert kwargs["timeout"] == (73 if scenario == "early_timeout" else None)
        calls = 12 if scenario in ("out_of_turns", "final_vote") else 1
        assert kwargs["environ"]["GLOVESOFF_MAX_TURNS"] == ("12" if capped else "Infinity")
        assert "GLOVESOFF_SUBMIT_TURNS" not in kwargs["environ"]
        (kwargs["cwd"].parent / "receipt").write_text(
            'start\n{"observed":["claude-fable-5-2"],"usage":{"input":60,"output":90}}\n'
            * calls
        )
        return process.Output(0, b'{"findings":[]}', b"")

    async def read(*args):
        if scenario == "unbound":
            raise ValueError("bad MAC")
        row = {
            "status": "missing" if scenario == "missing" else "voted",
            "model": "other" if scenario == "wrong" else CLAUDE.model,
            "aborted": scenario == "aborted",
            "seconds": 3,
            "findings": [
                {
                    "title": "Problem",
                    "evidence": "Example",
                    "severity": "low",
                    "file": "app.py",
                    "line": 90 if scenario == "unanchored" else 1,
                    "endLine": 2,
                }
            ],
        }
        if scenario in ("empty_partial", "missing"):
            row["findings"] = []
        if scenario in ("out_of_turns", "early_stop", "early_timeout"):
            failure = "killed" if scenario == "early_timeout" else "no-submit"
            row.update(
                status="failed",
                failureClass=failure,
                attempts=2,
                reason="private text must not leak",
                findings=[],
            )
        if scenario == "bad_vote":
            del row["findings"]
        return {"seats": [row], "id": "test", "complete": "partial" not in scenario}

    capped = scenario in ("out_of_turns", "final_vote")
    selected = replace(CLAUDE, max_turns=12) if capped else CLAUDE
    monkeypatch.setattr(process, "execute", execute)
    monkeypatch.setattr(pi_engine, "_read", read)
    native = pi_engine.claude_runner.ClaudeRunner(selected, {})
    native._executable = "/test"
    native._environment = {"HOME": str(tmp_path)}
    runner = pi_engine.Runner(native, pi_runtime.Runtime(tmp_path, tmp_path), "auto")
    if scenario == "early_timeout":
        runner = replace(runner, policy=PiLimits(watchdog_seconds=73))
    with snapshot.materialize(git_repo, "diff") as source:
        task = run.Investigation(selected, "seed", 2048, 10, source=source)
        result = await runner.investigate(task)
        assert result.status == expected
        assert result.usage.completion_tokens == (
            1080 if scenario in ("out_of_turns", "final_vote") else 90
        )
        assert "private text" not in str(result)
        if scenario == "out_of_turns":
            assert "12/12" in result.diagnostic and "max_turns" in result.diagnostic
            assert result.termination == "pi_turn_limit"
        if scenario == "early_stop":
            assert "no-submit" in result.diagnostic and "max_turns" not in result.diagnostic
        if scenario == "early_timeout":
            assert "killed" in result.diagnostic and "max_turns" not in result.diagnostic
        if expected != "failed":
            assert result.usable and len(result.candidates) == 1
            candidate = result.candidates[0]
            assert candidate.severity == "LOW" and candidate.confidence == "unrated"
            assert candidate.anchor.end == 2 and candidate.claim_id
        else:
            assert not result.usable


@pytest.mark.asyncio
async def test_cancel_joins_pi_before_removing_capture(
    git_repo, tmp_path, monkeypatch, fake_listener
):
    import asyncio

    from glovesoff import pi_runtime, process

    (git_repo / "app.py").write_text("changed")
    ready = asyncio.Event()
    paths = []

    async def execute(argv, *, cwd, **kwargs):
        paths.append(cwd)
        ready.set()
        try:
            await asyncio.Event().wait()
        finally:
            assert cwd.exists()

    monkeypatch.setattr(process, "execute", execute)
    runner = pi_engine.Runner(
        run.ApiRunner(None), pi_runtime.Runtime(tmp_path, tmp_path), "auto"
    )
    with snapshot.materialize(git_repo, "diff") as source:
        task = run.Investigation(API, "question", 2048, 10, source=source)
        live = asyncio.create_task(runner.investigate(task))
        await asyncio.wait_for(ready.wait(), 5)
        live.cancel()
        with pytest.raises(asyncio.CancelledError):
            await live
        assert len(paths) == 1 and not paths[0].exists()


def test_runtime_requires_sealed_stock_version(tmp_path):
    import json
    import sys

    from glovesoff import pi_runtime

    env = {"XDG_DATA_HOME": str(tmp_path)}
    root = pi_runtime.location(env)
    runtime = pi_runtime.Runtime(root, Path(sys.executable))
    runtime.dist.mkdir(parents=True)
    root.chmod(0o700)
    runtime.extension.parent.mkdir(parents=True)
    runtime.extension.write_text("extension")
    package = runtime.dist.parent.parent / "package.json"
    package.write_text(json.dumps({"name": "pi-review-panel", "version": pi_runtime.VERSION}))
    (root / "runtime.json").write_text(
        json.dumps(
            {
                "digest": runtime.digest(),
                "bridge": pi_runtime.BRIDGE,
                "node": sys.executable,
            }
        )
    )
    assert pi_runtime.installed(env) == runtime
    runtime.extension.write_text("edited")
    assert pi_runtime.installed(env) is None
    runtime.extension.write_text("extension")
    package.write_text(json.dumps({"name": "pi-review-panel", "version": "1.2.0"}))
    assert pi_runtime.installed(env) is None


def test_runtime_follows_a_homebrew_node_update(tmp_path):
    import json
    import shutil

    from glovesoff import pi_runtime

    def node(formula, version):
        path = tmp_path / "brew/Cellar" / formula / version / "bin/node"
        path.parent.mkdir(parents=True)
        path.write_text("#!/bin/sh\n")
        path.chmod(0o755)
        return path

    def link(formula, version):
        opt = tmp_path / "brew/opt" / formula
        opt.parent.mkdir(exist_ok=True)
        opt.unlink(missing_ok=True)
        opt.symlink_to(tmp_path / "brew/Cellar" / formula / version)

    env = {"XDG_DATA_HOME": str(tmp_path)}
    root = pi_runtime.location(env)
    old = node("node", "26.15.0")
    runtime = pi_runtime.Runtime(root, old)
    runtime.dist.mkdir(parents=True)
    root.chmod(0o700)
    runtime.extension.parent.mkdir(parents=True)
    runtime.extension.write_text("extension")
    (runtime.dist.parent.parent / "package.json").write_text(
        json.dumps({"name": "pi-review-panel", "version": pi_runtime.VERSION})
    )
    marker = root / "runtime.json"
    record = {"digest": runtime.digest(), "bridge": pi_runtime.BRIDGE, "node": str(old)}
    marker.write_text(json.dumps(record))

    # A recorded Node that still exists is kept, even beside a newer one.
    new = node("node", "26.15.1_1")
    link("node", "26.15.1_1")
    assert pi_runtime.installed(env) == runtime

    shutil.rmtree(old.parents[1])
    before = marker.read_bytes()
    assert pi_runtime.installed(env) == pi_runtime.Runtime(root, new)
    assert marker.read_bytes() == before

    # Never an older Node, another formula, a dangling link or a non-Homebrew path.
    node("node", "24.1.0")
    link("node", "24.1.0")
    assert pi_runtime.installed(env) is None
    node("other", "26.15.1")
    (tmp_path / "brew/opt/node").unlink()
    (tmp_path / "brew/opt/node").symlink_to(tmp_path / "brew/Cellar/other/26.15.1")
    assert pi_runtime.installed(env) is None
    link("node", "27.0.0")
    assert pi_runtime.installed(env) is None
    link("node", "26.15.1_1")
    marker.write_text(json.dumps({**record, "node": str(tmp_path / "elsewhere/bin/node")}))
    assert pi_runtime.installed(env) is None


@pytest.mark.asyncio
async def test_private_port_unavailable_keeps_same_selected_provider(
    git_repo, tmp_path, monkeypatch
):
    from glovesoff import pi_runtime

    @asynccontextmanager
    async def unavailable(self):
        raise PermissionError()
        yield

    async def native(self, task):
        assert task.lens is API
        return replace(pi_engine._initial(task), metadata={}, status="completed", usable=True)

    (git_repo / "app.py").write_text("changed")
    monkeypatch.setattr(pi_engine.Gateway, "serve", unavailable)
    monkeypatch.setattr(run.ApiRunner, "investigate", native)
    runner = pi_engine.Runner(
        run.ApiRunner(None), pi_runtime.Runtime(tmp_path, tmp_path), "auto"
    )
    with snapshot.materialize(git_repo, "diff") as source:
        task = run.Investigation(API, "question", 2048, 10, source=source)
        result = await runner.investigate(task)
        assert result.metadata["engine"] == "native" and result.usable


@pytest.mark.parametrize("cap", [None, 1, 4, 12, 20])
def test_pi_budget_only_enforces_explicit_caps(cap):
    lens = replace(CLAUDE, max_turns=cap)
    row = access.route(lens, {}, "")
    assert row["claude_turns"] == cap and "submission_reserve" not in row
    assert "submission_reserve" not in access.route(lens, {}, "operator selected Native")
    assert "submission_reserve" not in access.route(API, {}, "")
    data = dict.fromkeys(
        (
            "purpose",
            "repository",
            "kind",
            "target",
            "base",
            "head",
            "authorship",
            "tracked_changes",
            "eligible_current",
            "eligible_base",
            "tracked_only",
            "untracked",
            "excluded",
            "excluded_base",
            "dropped",
            "excluded_families",
            "focus",
            "scope",
        ),
        "",
    )
    data["reviewers"] = [dict(row, engine_policy="pi")]
    label = f"{cap} Claude calls max" if cap else "no Gloves Off call cap"
    assert label in access.show(data)
    assert "reserved" not in access.show(data)


def test_activity_counters_do_not_change_usage_or_store_tool_payload(tmp_path):
    file = tmp_path / "receipt"
    file.write_text(
        'start\n{"models":["claude-fable-5-2"],"observed":[],"usage":{"output":30}}\n'
        'budget {"reads":1,"accepted":false,"rejected":0,"finalizing":false,"args":"private"}\n'
        'start\n{"observed":["claude-fable-5-2"],"usage":{"output":90}}\n'
        'budget {"reads":0,"accepted":true,"rejected":0,"finalizing":true}\n'
    )
    task = run.Investigation(CLAUDE, "seed", 2048, 10, run_dir=tmp_path)
    turns, models = pi_engine._receipts(file, task)
    assert [u.completion_tokens for u in turns] == [30, 90]
    assert models == {CLAUDE.model}
    events = (tmp_path / "rival-events.jsonl").read_text()
    assert "private" not in events and events.count("pi_activity") == 2


@pytest.mark.asyncio
async def test_stock_pi_api_uses_its_own_limits_and_requested_tokens():
    from glovesoff.pi_gateway import Gateway

    calls = []

    async def send(**kwargs):
        calls.append(kwargs["token_cap"])
        return transport.RawResponse(
            "ok",
            API.model,
            transport.Usage(20, 3000),
            tool_calls=({}, {}, {}),
            finish_reason="tool_calls",
        )

    task = run.Investigation(API, "unused Native seed", 32000, 900)
    policy = PiLimits.resolve({}, API)
    gateway = Gateway(task, send, policy)
    for _ in range(15):
        await gateway.respond({"model": API.model, "messages": [], "max_tokens": 8192})
    await gateway.respond(
        {"model": API.model, "messages": [{"role": "tool", "content": "a" * 530000}]}
    )
    assert calls == [8192] * 15 + [None]
    assert gateway.tools == 48
    assert policy.watchdog_seconds is None


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "key",
    ["max_tool_calls", "max_requests", "max_tool_bytes", "max_context_bytes", "lens_token_cap"],
)
async def test_pi_respects_operator_limits(key):
    from glovesoff.pi_gateway import Gateway

    async def send(**kwargs):
        if key == "lens_token_cap":
            assert kwargs["token_cap"] == 1
        return transport.RawResponse(
            "ok",
            API.model,
            transport.Usage(10, 1),
            tool_calls=({},),
            finish_reason="tool_calls",
        )

    policy = PiLimits.resolve({key: 1}, API)
    task = run.Investigation(API, "seed", 32000, 900)
    gateway = Gateway(task, send, policy)
    with pytest.raises(ValueError, match="limit"):
        for _ in range(2):
            await gateway.respond(
                {"model": API.model, "messages": [{"role": "tool", "content": "x"}]}
            )


def test_pi_does_not_inherit_native_prompt_limits(git_repo, tmp_path):
    from glovesoff import pi_runtime, review

    (git_repo / "plan.md").write_text("word " * 56000)
    runner = pi_engine.Runner(run.ApiRunner(None), pi_runtime.Runtime(tmp_path, tmp_path), "pi")
    with snapshot.materialize(git_repo, "plan", target="plan.md") as source:
        task = run.Investigation(API, "word " * 56000, 32000, 900, source=source)
        runner.validate(task)
        assert review.seed_limit(source, [API], {API.name: runner}, run.Limits()) is None
        assert (
            review.seed_limit(source, [API], {API.name: runner}, run.Limits(context_bytes=9000))
            == 9000
        )
        assert review.seed_limit(source, [API], None, run.Limits()) is None


async def _pi_post(gateway, *, cap=8):
    """Send one authenticated Pi request through the real parser without a socket."""
    import asyncio
    import json
    from unittest.mock import AsyncMock, Mock

    body = json.dumps({"model": API.model, "messages": [], "max_tokens": cap}).encode()
    reader = asyncio.StreamReader()
    reader.feed_data(
        b"POST /v1/chat/completions HTTP/1.1\r\n"
        + f"Authorization: Bearer {gateway.key}\r\n".encode()
        + f"Content-Length: {len(body)}\r\n\r\n".encode()
        + body
    )
    reader.feed_eof()
    writer = Mock(drain=AsyncMock())
    await gateway._client(reader, writer)
    writer.write.assert_called_once()
    return writer.write.call_args.args[0]


def _scripted_gateway(tmp_path, responses, policy=PiLimits()):
    import httpx

    from glovesoff import http

    sent = []

    async def request(url, body, headers):
        sent.append(body)
        mock = httpx.MockTransport(lambda _: responses[len(sent) - 1])
        return await http.post_json(url, body, headers, transport=mock)

    async def send(**kwargs):
        kwargs.update(
            endpoint="https://private.invalid/v1", api_key="test-credential",
            request=request, profile="litellm",
        )
        return await transport.call_api(**kwargs)

    task = run.Investigation(API, "test", None, None, run_dir=tmp_path)
    return pi_engine.Gateway(task, send, policy), sent


@pytest.mark.parametrize("code", [408, 429, 500, 502, 503, 504, 520, 524])
async def test_pi_recovers_from_http_error_only_when_pi_retries(tmp_path, code):
    import json

    import httpx

    fail = httpx.Response(
        code,
        text="internal details test-credential",
        headers={"Retry-After": "3", "x-litellm-response-cost": "0.125",
                 "x-private": "sensitive-header"},
    )
    ok = httpx.Response(200, json={
        "model": API.model,
        "choices": [{"message": {"content": "ok"}, "finish_reason": "stop"}],
        "usage": {"completion_tokens": 1, "cost": 0.25},
    })
    gateway, sent = _scripted_gateway(tmp_path, [fail, ok], PiLimits(completion_tokens=12))
    wire = await _pi_post(gateway)
    assert wire.startswith(f"HTTP/1.1 {code} ".encode()) and b"Retry-After: 3\r\n" in wire
    private = (b"internal details", b"test-credential", b"sensitive-header", b"private.invalid")
    for value in private:
        assert value not in wire
    assert len(sent) == 1 and f"HTTP {code}" in gateway.error
    assert "test-credential" not in gateway.error
    assert (await _pi_post(gateway)).startswith(b"HTTP/1.1 200 OK")
    assert gateway.error == "" and gateway.observed == API.model
    assert [b["max_tokens"] for b in sent] == [8, 4]
    assert [u.cost_usd for u in gateway.usage] == [0.125, 0.25]
    events = (tmp_path / "rival-events.jsonl").read_text()
    records = [json.loads(line) for line in events.splitlines()]
    assert [r["request"] for r in records] == [1, 1, 2, 2]
    assert records[1]["http_status"] == code
    assert "internal details" not in events and "test-credential" not in events


@pytest.mark.parametrize(
    ("code", "message"),
    [
        (400, "HTTP 503"),
        (401, "too many requests"),
        (402, "credit limit exceeded"),
        (403, "service unavailable"),
        (429, "insufficient_quota"),
        (429, "billing limit"),
        (200, "HTTP 503"),
    ],
)
async def test_pi_permanent_failure_blocks_later_upstream_requests(tmp_path, code, message):
    import httpx

    fail = httpx.Response(code, json={"error": {"message": message, "status": 503}})
    gateway, sent = _scripted_gateway(tmp_path, [fail])
    for _ in range(2):
        assert (await _pi_post(gateway)).startswith(b"HTTP/1.1 400 ")
    assert len(sent) == 1 and len(gateway.usage) == 1 and message in gateway.error


@pytest.mark.parametrize("policy", [PiLimits(requests=1), PiLimits(completion_tokens=8)])
async def test_pi_retries_cannot_exceed_explicit_limits(tmp_path, policy):
    import httpx

    fail = httpx.Response(503, headers={"Retry-After": "private-data"})
    gateway, sent = _scripted_gateway(tmp_path, [fail], policy)
    wire = await _pi_post(gateway)
    assert wire.startswith(b"HTTP/1.1 503 ") and b"Retry-After" not in wire
    assert (await _pi_post(gateway)).startswith(b"HTTP/1.1 400 ")
    assert "limit reached" in gateway.error and len(sent) == 1
    assert gateway.usage == [transport.Usage()]


async def test_pi_persistent_outage_preserves_last_failure_and_usage(tmp_path):
    import httpx

    gateway, sent = _scripted_gateway(tmp_path, [httpx.Response(503), httpx.Response(502)])
    for status in [503, 502]:
        assert (await _pi_post(gateway)).startswith(f"HTTP/1.1 {status} ".encode())
        assert f"HTTP {status}" in gateway.error
    assert len(sent) == len(gateway.usage) == 2
