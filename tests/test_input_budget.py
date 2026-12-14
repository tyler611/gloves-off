"""Route budgets, measured continuations and explicit wire caps stay distinct."""

import copy
import json
from dataclasses import replace

import pytest

from glovesoff import config, input_budget, run, snapshot, transport
from tests.test_run import PANEL


def test_counter_uses_utf8_and_never_credits_removed_or_changed_source():
    counter = input_budget.Counter()
    payload = {"model": "kimi", "messages": [{"role": "user", "content": "界" * 10000}],
               "tools": [{"name": "read"}], "max_tokens": 100}
    assert counter.estimate(payload) == input_budget.utf8_size(payload)
    assert counter.estimate(payload) < run.request_bytes(payload)
    counter.observe(payload, 10000)
    final = copy.deepcopy(payload)
    final.pop("tools")
    final["max_tokens"] = 500
    final["messages"].append({"role": "assistant", "content": "new", "reasoning": "r" * 7000})
    assert counter.estimate(final) == 10000 + input_budget.utf8_size(final["messages"][1:])
    # Observations cannot be changed by subsequent mutations of the request object.
    payload["messages"][0]["content"] = "changed"
    assert counter.estimate(payload) == input_budget.utf8_size(payload)
    changed = copy.deepcopy(final)
    changed["tools"] = [{"name": "other"}]
    assert counter.estimate(changed) == input_budget.utf8_size(changed)
    changed = {**final, "new_option": "provider context"}
    assert counter.estimate(changed) == input_budget.utf8_size(changed)
    counter.observe(final, None)
    assert counter.estimate(final) == 10000 + input_budget.utf8_size(final["messages"][1:])


def test_route_capacity_and_requested_output_both_bound_the_input():
    payload = {"model": "qwen", "messages": [{"role": "user", "content": "a" * 10000}],
               "max_tokens": 4096}
    counter = input_budget.Counter()
    window = counter.estimate(payload) + 4096 + input_budget.FRAMING_TOKENS
    assert input_budget.room(payload, byte_limit=999999, window_tokens=window,
                             counter=counter) == 0
    assert input_budget.room(payload, byte_limit=999999, window_tokens=window - 1,
                             counter=counter) == -1
    assert input_budget.room(payload, byte_limit=run.request_bytes(payload) - 1,
                             window_tokens=window + 1000, counter=counter) == -1


@pytest.mark.parametrize("window", [None, True, "1048576", 0, -1, 4096 + 8192])
def test_route_window_requires_positive_capacity_and_output_headroom(window):
    with pytest.raises(config.ConfigError, match="context_window_tokens"):
        config.check_model_spec("test", {"model": "qwen", "max_output_tokens": 4096,
                                         "context_window_tokens": window})


@pytest.mark.parametrize("purpose", ["discovery", "recruitment"])
async def test_large_input_uses_route_window_with_no_blanket_byte_cap(purpose):
    lens = replace(PANEL[0], context_window_tokens=1048576, max_output_tokens=65536)
    calls = []

    async def call(**kwargs):
        calls.append(kwargs)
        return transport.RawResponse('{"findings":[]}', lens.model, transport.Usage())

    task = run.Investigation(lens, "a" * 300000, 262144, 10, purpose=purpose)
    runner = run.ApiRunner(call)
    runner.validate(task)
    runner.validate(replace(task, lens=replace(lens, context_window_tokens=None)))
    with pytest.raises(ValueError, match="context"):
        runner.validate(replace(task, limits=run.Limits(context_bytes=262144)))
    assert not calls  # Validation never dials a tokenizer or provider.
    if purpose == "discovery":
        result = await runner.investigate(task)
        assert result.usable
        assert result.effective_limits["context_window_tokens"] == 1048576
        assert result.effective_limits["context_bytes"] == 6 * 1048576


async def test_measured_prefix_and_oversized_batch_preserve_final_and_receipts(
    git_repo, tmp_path,
):
    (git_repo / "app.py").write_text("x" * 35000)
    lens = replace(PANEL[0], context_window_tokens=34000, max_output_tokens=4096)
    calls = []

    async def call(*, model, messages, **options):
        calls.append(messages)
        if len(calls) == 1:
            return transport.RawResponse(
                "", model, transport.Usage(prompt_tokens=10000, completion_tokens=10),
                tool_calls=tuple(transport.ToolCall(str(i), "read_file", '{"path":"app.py"}')
                                 for i in range(3)),
            )
        assert options["tool_choice"] == "none"
        replies = [m for m in messages if m["role"] == "tool"]
        assert [m["tool_call_id"] for m in replies] == ["0", "1", "2"]
        assert all(m["content"] == "context budget exhausted" for m in replies)
        return transport.RawResponse('{"findings":[]}', model, transport.Usage())

    with snapshot.materialize(git_repo, "code") as snap:
        result = await run.ApiRunner(call).investigate(
            run.Investigation(lens, "a" * 5000, 32000, 10, source=snap, run_dir=tmp_path)
        )
    assert result.usable and result.status == "limited"
    assert len(calls) == 2
    events = [json.loads(line) for line in
              (tmp_path / f"{lens.name}-events.jsonl").read_text().splitlines()]
    receipts = [e for e in events if e["event"] == "tool"]
    assert len(receipts) == 3 and all(not e["ok"] and e["lines_read"] == 0 for e in receipts)


@pytest.mark.parametrize("finish", [
    "stop", "length", "content_filter", "PRIVATE_PROVIDER_TEXT",
])
async def test_empty_response_retains_safe_reason_and_usage_without_retry(finish, tmp_path):
    calls = []

    async def request(*args):
        calls.append(args)
        return {"choices": [{"finish_reason": finish, "message": {
            "content": "", "reasoning_content": "PRIVATE_REASONING",
        }}], "usage": {"prompt_tokens": 33174, "completion_tokens": 2717, "cost": .05}}

    async def call(**kwargs):
        return await transport.call_api(endpoint="http://fake", api_key="credential",
                                        model=kwargs["model"], messages=kwargs["messages"],
                                        token_cap=kwargs["token_cap"], request=request)

    result = await run._one(PANEL[0], context_text="seed", call=call, token_cap=65536,
                            watchdog_seconds=10, trusted_echo=False, run_dir=tmp_path)
    assert result.status == "failed" and not result.usable and len(calls) == 1
    assert result.usage.completion_tokens == 2717 and result.usage.cost_usd == .05
    shown = "unknown" if finish.startswith("PRIVATE") else finish
    # A final cut off by its cap is truncation; any other empty reply names its fixed class.
    assert result.diagnostic.endswith(
        "provider truncated the response (finish_reason=length)" if finish == "length"
        else f"completion was empty (finish_reason={shown})"
    )
    events = (tmp_path / f"{PANEL[0].name}-events.jsonl").read_text()
    response = next(json.loads(line) for line in events.splitlines()
                    if json.loads(line)["event"] == "response")
    assert response["response_diagnostics"] == {
        "finish_reason": shown, "content_chars": 0, "reasoning_present": True,
    }
    assert "PRIVATE" not in events
