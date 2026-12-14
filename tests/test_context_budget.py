"""Context pressure must preserve matched tool replies and a usable limited final."""

import json
from dataclasses import replace

import pytest

from glovesoff import run, snapshot, tools, transport
from tests.test_run import PANEL


@pytest.mark.parametrize("aggregate, response, reserve", [
    (262144, 65536, 65536), (32000, 65536, 8000), (32000, 4096, 4096),
    (16, 65536, 4), (3, 4096, 1),
])
def test_response_reserve_respects_model_and_small_explicit_budgets(
    aggregate, response, reserve,
):
    options = {"token_cap": aggregate, "with_tools": True, "context_bytes": 262144,
               "max_output_tokens": response, "finalizing": False}
    initial = run.prepare_request("model", [], remaining=aggregate, **options)
    final = run.prepare_request("model", [], remaining=reserve, **options)
    assert initial["tool_choice"] == "auto"
    assert initial["max_tokens"] <= aggregate - reserve
    assert final["tool_choice"] == "none" and "tools" not in final
    assert final["max_tokens"] == reserve


@pytest.mark.parametrize("purpose", ["discovery", "recruitment"])
@pytest.mark.parametrize("used, expected_reads", [(None, 3), (65536, 3), (32768, 6)])
async def test_reasoning_final_gets_model_allowance_after_discovery_spends_budget(
    git_repo, purpose, used, expected_reads,
):
    calls = []

    async def call(*, model, messages, token_cap, **options):
        calls.append((token_cap, options["tool_choice"]))
        if options["tool_choice"] == "auto":
            return transport.RawResponse(
                "", model, transport.Usage(completion_tokens=used),
                tool_calls=(transport.ToolCall(str(len(calls)), "read_file",
                                              '{"path":"app.py"}'),),
            )
        assert token_cap == 65536
        assert "tools" not in options
        assert any(m["role"] == "tool" and "return a + b" in m["content"] for m in messages)
        final = {"findings": []} if purpose == "discovery" else {"answer": {
            "outcome": "unresolved", "summary": "No failing caller supplied", "evidence": [],
            "counter_evidence": ["Addition implementation inspected"], "uncertainty": "Caller",
        }}
        return transport.RawResponse(
            json.dumps(final), model,
            transport.Usage(completion_tokens=8192, reasoning_tokens=8000),
        )

    with snapshot.materialize(git_repo, "code") as snap:
        task = run.Investigation(replace(PANEL[0], max_output_tokens=65536), "seed",
                                 262144, 10, source=snap, purpose=purpose)
        runner = run.ApiRunner(call)
        await runner.preflight(task)
        result = await runner.investigate(task)
    assert result.usable and result.status == "limited"
    assert result.termination == "discovery budget reached"
    expected_caps = [65536] * expected_reads
    if used == 32768:
        expected_caps[-1] = 32768  # Only half a response remains above the final reserve.
    assert calls == [(cap, "auto") for cap in expected_caps] + [(65536, "none")]
    assert result.effective_limits["final_output_reserve"] == 65536
    assert result.effective_limits["max_output_tokens"] == 65536
    assert result.effective_limits["completion_tokens"] == 262144


def request_size(model, messages, token_cap, options):
    options = {k: v for k, v in options.items() if k not in {"endpoint", "request_options"}}
    return len(
        json.dumps(
            {"model": model, "messages": messages, "max_tokens": token_cap, **options},
            ensure_ascii=True,
        ).encode()
    )


@pytest.mark.parametrize("malformed", [False, True])
async def test_last_read_notice_preserves_budget_and_rejects_serialized_calls(
    git_repo, tmp_path, malformed,
):
    seen = []

    async def call(*, model, messages, token_cap, **options):
        seen.append((options["tool_choice"], list(messages)))
        usage = transport.Usage(completion_tokens=12, cost_usd=0.01)
        if len(seen) < 3:
            return transport.RawResponse(
                "", model, usage,
                tool_calls=(transport.ToolCall(str(len(seen)), "read_file",
                                              '{"path":"app.py"}'),),
            )
        assert "tools" not in options
        text = '{"findings":[]}'
        if malformed:
            tag = "\uff5cDSML\uff5c calls"
            text = f" <{tag}>\n```json\n{text}\n```\n</{tag}>"
        return transport.RawResponse(text, model, usage, finish_reason="stop")

    with snapshot.materialize(git_repo, "code") as snap:
        result = await run._one(
            PANEL[0], context_text="seed", call=call, token_cap=32000,
            watchdog_seconds=10, trusted_echo=False, source=snap,
            limits=run.Limits(requests=3), run_dir=tmp_path,
        )
    assert [choice for choice, _ in seen] == ["auto", "auto", "none"]
    assert run._LAST_READ_MESSAGE not in seen[0][1]
    assert seen[1][1][-1] == run._LAST_READ_MESSAGE
    assert seen[2][1].count(run._LAST_READ_MESSAGE) == 1
    assert seen[2][1][-1] == run._FINAL_MESSAGE
    assert result.usage.cost_usd == pytest.approx(0.03)
    assert result.usable == (not malformed)
    assert result.status == ("failed" if malformed else "limited")
    if malformed:
        assert "instead of final JSON" in result.termination


async def test_context_pressure_switches_to_final_when_it_fits(git_repo):
    (git_repo / "app.py").write_text("x" * 10000)
    seen = []

    async def call(*, model, messages, token_cap, **options):
        seen.append((request_size(model, messages, token_cap, options), options))
        if len(seen) == 1:
            return transport.RawResponse(
                "",
                model,
                transport.Usage(cost_usd=0.01, completion_tokens=10),
                tool_calls=(transport.ToolCall("read", "read_file", '{"path":"app.py"}'),),
            )
        assert "x" * 10000 in str(messages)
        return transport.RawResponse('{"findings":[]}', model, transport.Usage(cost_usd=0.02))

    with snapshot.materialize(git_repo, "code") as snap:
        kwargs = {
            "context_text": "seed",
            "call": call,
            "token_cap": 32000,
            "watchdog_seconds": 10,
            "trusted_echo": False,
            "source": snap,
        }
        baseline = await run._one(PANEL[0], **kwargs)
        assert baseline.status == "completed"
        # The old 1024-byte continuation guard refuses, although a final still fits.
        ceiling = seen[1][0] + 500
        seen.clear()
        result = await run._one(PANEL[0], **kwargs, limits=run.Limits(context_bytes=ceiling))
    assert result.status == "limited" and result.usable
    assert len(seen) == 2 and seen[1][1]["tool_choice"] == "none"
    assert all(size <= ceiling for size, _ in seen)
    assert result.usage.cost_usd == 0.03


async def test_batch_reserves_final_and_all_replies_without_false_receipts(
    git_repo, tmp_path, monkeypatch
):
    (git_repo / "small.py").write_text("small evidence\n")
    (git_repo / "large.py").write_text('é\\"' * 2000)
    reads, requests = [], []
    actual = tools.run_tool

    def record(ctx, name, args):
        reads.append(args["path"])
        return actual(ctx, name, args)

    monkeypatch.setattr(tools, "run_tool", record)
    ceiling = 8000  # Initial request fits; JSON-escaped large evidence cannot fit.

    async def call(*, model, messages, token_cap, **options):
        requests.append(messages)
        assert request_size(model, messages, token_cap, options) <= ceiling
        if len(requests) == 1:
            return transport.RawResponse(
                "",
                model,
                transport.Usage(cost_usd=0.01, completion_tokens=10),
                tool_calls=tuple(
                    transport.ToolCall(str(i), "read_file", json.dumps({"path": path}))
                    for i, path in enumerate(["small.py", "large.py", "app.py"])
                ),
            )
        assert options["tool_choice"] == "none"
        replies = [m for m in messages if m["role"] == "tool"]
        assert [m["tool_call_id"] for m in replies] == ["0", "1", "2"]
        assert "small evidence" in replies[0]["content"]
        assert all("context" in m["content"] for m in replies[1:])
        return transport.RawResponse('{"findings":[]}', model, transport.Usage(cost_usd=0.02))

    with snapshot.materialize(git_repo, "code") as snap:
        result = await run._one(
            PANEL[0],
            context_text="seed",
            call=call,
            token_cap=32000,
            watchdog_seconds=10,
            trusted_echo=False,
            source=snap,
            run_dir=tmp_path,
            limits=run.Limits(context_bytes=ceiling),
        )
    assert result.status == "limited" and result.usable
    assert reads == ["small.py", "large.py"]
    assert result.usage.cost_usd == 0.03
    events = [
        json.loads(line) for line in (tmp_path / "glm-events.jsonl").read_text().splitlines()
    ]
    receipts = [e for e in events if e["event"] == "tool"]
    assert receipts[0]["ok"] and receipts[0]["digest"]
    for event in receipts[1:]:
        assert not event["ok"]
        assert not event["digest"] and not event["ranges"] and not event["sources"]
        assert event["lines_read"] == 0


async def test_oversized_assistant_continuation_fails_with_paid_usage(git_repo, tmp_path):
    calls = []

    async def call(*, model, **kwargs):
        calls.append(kwargs)
        return transport.RawResponse(
            "",
            model,
            transport.Usage(cost_usd=0.01, completion_tokens=10),
            tool_calls=(transport.ToolCall("read", "read_file", '{"path":"app.py"}'),),
            assistant_message={
                "role": "assistant",
                "reasoning_content": "x" * 9000,
                "tool_calls": [
                    {
                        "id": "read",
                        "type": "function",
                        "function": {"name": "read_file", "arguments": '{"path":"app.py"}'},
                    }
                ],
            },
        )

    with snapshot.materialize(git_repo, "code") as snap:
        result = await run._one(
            PANEL[0],
            context_text="seed",
            call=call,
            token_cap=32000,
            watchdog_seconds=10,
            trusted_echo=False,
            source=snap,
            run_dir=tmp_path,
            limits=run.Limits(context_bytes=8000),
        )
    assert result.status == "failed" and not result.usable
    assert len(calls) == 1 and result.usage.cost_usd == 0.01
    assert "context" in result.diagnostic
    events = [
        json.loads(line) for line in (tmp_path / "glm-events.jsonl").read_text().splitlines()
    ]
    assert any(e["event"] == "response" and e["usage"]["cost_usd"] == 0.01 for e in events)
    assert events[-1]["status"] == "failed"


@pytest.mark.parametrize("room", [0, 1, 23, 300])
@pytest.mark.parametrize("tool_bytes", [1, 512])
async def test_exact_context_boundary_keeps_all_batch_ids(git_repo, room, tool_bytes):
    ceiling, count = 8000, 0
    calls = tuple(
        transport.ToolCall(str(i), "read_file", '{"path":"app.py"}') for i in range(16)
    )

    async def call(*, model, messages, token_cap, **options):
        nonlocal count
        count += 1
        assert request_size(model, messages, token_cap, options) <= ceiling
        if count == 1:
            assistant = {
                "role": "assistant",
                "content": None,
                "reasoning_content": "",
                "tool_calls": [
                    {
                        "id": t.id,
                        "type": "function",
                        "function": {"name": t.name, "arguments": t.arguments},
                    }
                    for t in calls
                ],
            }
            replies = [{"role": "tool", "tool_call_id": t.id, "content": ""} for t in calls]
            size = request_size(
                model,
                [*messages, assistant, *replies, run._FINAL_MESSAGE],
                32000 - 10,
                {"tool_choice": "none"},
            )
            assert size + room < ceiling
            assistant["reasoning_content"] = "x" * (ceiling - size - room)
            return transport.RawResponse(
                "",
                model,
                transport.Usage(completion_tokens=10),
                tool_calls=calls,
                assistant_message=assistant,
            )
        assert options["tool_choice"] == "none"
        replies = [m for m in messages if m["role"] == "tool"]
        assert [m["tool_call_id"] for m in replies] == [str(i) for i in range(16)]
        assert sum(len(m["content"].encode()) for m in replies) <= tool_bytes
        return transport.RawResponse('{"findings":[]}', model, transport.Usage())

    with snapshot.materialize(git_repo, "code") as snap:
        result = await run._one(
            PANEL[0],
            context_text="seed",
            call=call,
            token_cap=32000,
            watchdog_seconds=10,
            trusted_echo=False,
            source=snap,
            limits=run.Limits(context_bytes=ceiling, tool_bytes=tool_bytes),
        )
    assert result.status == "limited" and result.usable and count == 2


async def test_review_preflight_agrees_with_context_forced_final(git_repo, tmp_path):
    from glovesoff import review

    seen = []

    async def call(*, model, messages, token_cap, **options):
        seen.append((request_size(model, messages, token_cap, options), options["tool_choice"]))
        return transport.RawResponse('{"findings":[]}', model, transport.Usage())

    await review.review(
        git_repo, kind="code", settings={}, lens_call=call, run_root=tmp_path / "baseline"
    )
    ceiling = max(size for size, _ in seen) + 500
    seen.clear()
    result = await review.review(
        git_repo,
        kind="code",
        settings={"max_context_bytes": ceiling},
        lens_call=call,
        run_root=tmp_path / "bounded",
    )
    assert seen and all(size <= ceiling and choice == "none" for size, choice in seen)
    panel = json.loads((result.run_dir / "report.json").read_text())["panel"]
    assert all(row["status"] == "limited" for row in panel)
