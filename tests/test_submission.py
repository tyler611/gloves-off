"""Native discovery can submit a typed report independently of the read tools."""

import json

import pytest

from glovesoff import run, snapshot, transport
from tests.test_run import FINDING, PANEL


def reply(model, *, text="", calls=(), reason="stop", usage=8):
    return transport.RawResponse(
        text,
        model,
        transport.Usage(completion_tokens=usage, cost_usd=0.01),
        tool_calls=calls,
        finish_reason=reason,
    )


def submit(payload):
    return transport.ToolCall("done", "submit_findings", payload)


async def investigate(repo, d, call, **kw):
    with snapshot.materialize(repo, "code") as snap:
        return await run.ApiRunner(call).investigate(
            run.Investigation(PANEL[0], "seed", 32000, 4, source=snap, run_dir=d, **kw)
        )


@pytest.mark.parametrize("items", [[], [FINDING]])
async def test_terminal_submission_is_a_report_not_a_read(git_repo, tmp_path, items):
    async def call(*, model, messages, tools, **kwargs):
        assert any(tool["function"]["name"] == "submit_findings" for tool in tools)
        assert "submit_findings" in messages[0]["content"]
        return reply(
            model, calls=(submit(json.dumps({"findings": items})),), reason="tool_calls"
        )

    result = await investigate(git_repo, tmp_path, call)
    assert result.status == "completed" and result.usable
    assert result.requests == 1 and result.tool_count == 0
    assert len(result.candidates) == len(items)
    if items:
        assert result.candidates[0].claim_id and result.candidates[0].model == PANEL[0].model
    events = [
        json.loads(line) for line in (tmp_path / "glm-events.jsonl").read_text().splitlines()
    ]
    assert not any(x["event"] == "tool" for x in events)
    assert next(x for x in events if x["event"] == "final_text")["channel"] == "submit_findings"


@pytest.mark.parametrize("invalid", ["prose", "args", "empty"])
async def test_single_corrective_final_is_metered_and_keeps_evidence(
    git_repo,
    tmp_path,
    invalid,
):
    calls = []

    async def call(*, model, messages, **kwargs):
        calls.append(kwargs["tool_choice"])
        if len(calls) == 1:
            return reply(
                model, calls=(transport.ToolCall("r", "read_file", '{"path":"app.py"}'),)
            )
        if len(calls) == 2:
            if invalid == "prose":
                return reply(model, text="I found one issue")
            return reply(
                model, calls=(submit('{"findings":[{}]}' if invalid == "args" else "not JSON"),)
            )
        assert "tools" not in kwargs and "return a + b" in str(messages)
        assert "format" in messages[-1]["content"].lower()
        return reply(model, text=json.dumps({"findings": [FINDING]}))

    result = await investigate(git_repo, tmp_path, call)
    assert calls == ["auto", "auto", "none"]
    assert result.usable and result.status == "completed" and len(result.candidates) == 1
    assert result.tool_count == 1 and result.usage.cost_usd == pytest.approx(0.03)
    assert len(result.turn_usage) == 3


@pytest.mark.parametrize("kind", ["mixed", "multiple", "repeat", "drift", "truncated"])
async def test_invalid_submission_never_bypasses_validation(git_repo, tmp_path, kind):
    count = 0

    async def call(*, model, **kwargs):
        nonlocal count
        count += 1
        ok = submit('{"findings":[]}')
        if kind in ("mixed", "multiple"):
            other = transport.ToolCall(
                "other",
                "read_file" if kind == "mixed" else "submit_findings",
                '{"findings":[]}',
            )
            return reply(model, calls=(ok, other))
        if kind == "truncated":
            return reply(model, calls=(ok,), reason="length")
        if kind == "drift" and count > 1:
            return reply("other-model", text='{"findings":[]}')
        return reply(model, text="No issues")

    result = await investigate(git_repo, tmp_path, call)
    assert not result.usable and result.status == "failed"
    assert result.tool_count == 0 and not result.candidates
    assert count == (1 if kind in ("mixed", "multiple") else 2)


async def test_recruitment_keeps_separate_contract(git_repo, tmp_path):
    async def call(*, model, messages, tools, **kwargs):
        assert "submit_findings" not in str(tools) + str(messages)
        return reply(
            model,
            text=json.dumps(
                {
                    "answer": {
                        "outcome": "unresolved",
                        "summary": "Cannot tell",
                        "evidence": [],
                        "counter_evidence": [],
                        "uncertainty": "No callers",
                    }
                }
            ),
        )

    result = await investigate(git_repo, tmp_path, call, purpose="recruitment")
    assert result.usable and result.answer is not None


def test_no_implicit_discovery_limits():
    assert run.discovery_limits({}) == run.Limits()
    assert run.discovery_limits({"lens_token_cap": 262144}) == run.Limits()
    assert run.discovery_limits(
        {"lens_token_cap": 262144, "max_requests": 4, "max_tool_calls": 3}
    ) == run.Limits(requests=4, tools=3)


@pytest.mark.parametrize(
    "name,size,ok",
    [
        ("submit_findings", 65536, True),
        ("submit_findings", 65537, False),
        ("read_file", 8192, True),
        ("read_file", 8193, False),
    ],
)
async def test_only_reports_have_more_argument_space(name, size, ok):
    async def request(*args):
        return {
            "model": "model",
            "usage": {"completion_tokens": 20, "cost": 0.05},
            "choices": [
                {
                    "finish_reason": "tool_calls",
                    "message": {
                        "tool_calls": [
                            {
                                "id": "final",
                                "type": "function",
                                "function": {"name": name, "arguments": "x" * size},
                            }
                        ]
                    },
                }
            ],
        }

    async def fetch():
        return await transport.call_api(
            endpoint="http://fake",
            api_key="test",
            model="model",
            messages=[],
            token_cap=32,
            request=request,
        )

    if ok:
        result = await fetch()
        assert len(result.tool_calls[0].arguments) == size
    else:
        with pytest.raises(transport.TransportError) as exc:
            await fetch()
        assert exc.value.usage.cost_usd == 0.05


async def test_invalid_forced_final_cannot_get_an_extra_request(git_repo, tmp_path):
    calls = []

    async def call(*, model, **kwargs):
        calls.append(kwargs["tool_choice"])
        if len(calls) == 1:
            return reply(model, calls=(transport.ToolCall("r", "list_files", "{}"),))
        return reply(model, text="looks good")

    r = await investigate(git_repo, tmp_path, call, limits=run.Limits(requests=2))
    assert calls == ["auto", "none"]
    assert not r.usable and r.status == "failed" and r.requests == 2


async def test_text_inside_tool_arguments_cannot_pass_as_a_submission(git_repo, tmp_path):
    async def call(*, model, **kwargs):
        raw = 'example: ```json\n{"findings":[]}\n```'
        return reply(model, calls=(submit(raw),), usage=None)

    r = await investigate(git_repo, tmp_path, call)
    assert r.status == "failed" and not r.usable and r.requests == 1


async def test_explicit_limits_are_independent_and_doctor_agrees(git_repo, tmp_path):
    from glovesoff import doctor, review
    from tests.test_gateways import compose, native_request, settings

    cfg = settings()
    cfg.update(lens_token_cap=262144, max_tool_calls=5)
    limits = run.discovery_limits(cfg)
    assert (limits.requests, limits.tools) == (None, 5)
    assert run.discovery_limits({"lens_token_cap": 65535}).requests is None
    assert run.discovery_limits({"lens_token_cap": 65536, "max_requests": 2}).tools is None

    wired = compose(git_repo, cfg, native_request())
    report = doctor.describe(wired)["configuration"]["limits"]
    assert (report["max_requests"], report["max_tool_calls"]) == (None, 5)
    outcome = await review.review(
        git_repo,
        kind="code",
        settings=wired.settings,
        runners=wired.runners,
        lens_call=wired.lens_call,
        run_root=tmp_path / "runs",
    )
    panel = json.loads((outcome.run_dir / "report.json").read_text())["panel"]
    assert panel[0]["effective_limits"]["requests"] is None
    assert panel[0]["effective_limits"]["tools"] == 5


async def test_native_defaults_allow_long_investigations(git_repo, tmp_path, monkeypatch):
    from glovesoff import tools

    monkeypatch.setattr(tools, "run_tool", lambda *_: tools.ToolResult("a" * 8200, True))
    turns = 0

    async def call(*, model, token_cap, messages, tool_choice, **kwargs):
        nonlocal turns
        turns += 1
        assert token_cap is None and tool_choice == "auto"
        assert not any(m == run._LAST_READ_MESSAGE for m in messages)
        if turns == 26:
            assert sum(m["role"] == "tool" for m in messages) == 75
            return reply(model, calls=(submit('{"findings":[]}'),))
        return reply(model, usage=2000, calls=tuple(
            transport.ToolCall(f"{turns}-{i}", "list_files", "{}") for i in range(3)
        ))

    with snapshot.materialize(git_repo, "code") as snap:
        result = await run.ApiRunner(call).investigate(
            run.Investigation(PANEL[0], "seed", None, None, source=snap, run_dir=tmp_path)
        )
    assert result.status == "completed" and result.requests == 26
    assert result.tool_count == 75 and len(result.turn_usage) == 26
    assert result.usage.completion_tokens == 50008
    for key in ("completion_tokens", "requests", "tools", "tool_bytes", "context_bytes",
                "max_output_tokens", "watchdog_seconds"):
        assert result.effective_limits[key] is None


async def test_uncapped_bad_submission_still_gets_only_one_format_repair(git_repo):
    seen = []

    async def call(*, model, token_cap, tool_choice, **kwargs):
        seen.append((tool_choice, token_cap))
        assert len(seen) <= 2
        return reply(model, text="No JSON")

    with snapshot.materialize(git_repo, "code") as snap:
        result = await run.ApiRunner(call).investigate(
            run.Investigation(PANEL[0], "seed", None, None, source=snap)
        )
    assert seen == [("auto", None), ("none", None)]
    assert result.status == "failed" and result.requests == 2 and not result.usable
