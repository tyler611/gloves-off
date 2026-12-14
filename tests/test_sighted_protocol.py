"""Native continuation, independent evidence and paid failures are release boundaries."""

import json

import pytest

from glovesoff import snapshot, tools, transport


@pytest.mark.parametrize("calls", [None, [], False, 0, "", {}])
async def test_nullable_tool_calls_accepts_only_null_or_a_list(calls):
    async def request(*args):
        return {
            "usage": {"cost": 0.01},
            "choices": [{"message": {"content": '{"findings":[]}', "tool_calls": calls}}],
        }

    kwargs = {
        "endpoint": "http://fake",
        "api_key": "credential",
        "model": "model",
        "messages": [],
        "token_cap": 100,
        "request": request,
    }
    if calls is None or isinstance(calls, list):
        response = await transport.call_api(**kwargs)
        assert response.tool_calls == ()
        assert response.usage.cost_usd == 0.01
    else:
        with pytest.raises(transport.TransportError) as error:
            await transport.call_api(**kwargs)
        assert error.value.usage.cost_usd == 0.01


@pytest.mark.parametrize("reason", ["eos", "error", "model_length", "content_filter", "other"])
@pytest.mark.parametrize("has_finding", [False, True])
async def test_finish_reason_distinguishes_success_from_incomplete(reason, has_finding):
    from glovesoff import run
    from tests.test_run import FINDING, PANEL

    async def call(*, model, **kwargs):
        return transport.RawResponse(
            json.dumps({"findings": [FINDING] if has_finding else []}),
            model,
            transport.Usage(cost_usd=0.01),
            finish_reason=reason,
        )

    result = await run._one(
        PANEL[0],
        context_text="seed",
        call=call,
        token_cap=100,
        watchdog_seconds=10,
        trusted_echo=False,
    )
    assert result.usable == (reason == "eos")
    assert result.status == ("completed" if reason == "eos" else "failed")
    assert result.usage.cost_usd == 0.01


@pytest.mark.asyncio
async def test_native_tool_only_reply_preserves_private_continuation():
    async def request(url, payload, headers):
        assert payload["tools"] == tools.DEFINITIONS
        return {
            "model": "model",
            "usage": {"completion_tokens": 12, "cost": 0.01},
            "choices": [
                {
                    "finish_reason": "tool_calls",
                    "message": {
                        "role": "assistant",
                        "content": None,
                        "reasoning_content": "private reasoning",
                        "tool_calls": [
                            {
                                "id": "call1",
                                "type": "function",
                                "function": {
                                    "name": "read_file",
                                    "arguments": '{"path":"app.py"}',
                                },
                            }
                        ],
                    },
                }
            ],
        }

    response = await transport.call_api(
        endpoint="http://fake",
        api_key="secret-value",
        model="model",
        messages=[],
        token_cap=100,
        tools=tools.DEFINITIONS,
        request=request,
    )
    assert response.tool_calls[0].id == "call1"
    assert response.assistant_message["reasoning_content"] == "private reasoning"
    assert response.usage.cost_usd == 0.01


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "message",
    [
        None,
        {"content": None},
        {
            "content": "ok",
            "tool_calls": [
                {"id": "same", "function": {"name": "grep", "arguments": "{}"}},
                {"id": "same", "function": {"name": "grep", "arguments": "{}"}},
            ],
        },
    ],
)
async def test_paid_malformed_response_retains_usage(message):
    async def request(*args):
        return {"usage": {"cost": 0.03}, "choices": [{"message": message}]}

    with pytest.raises(transport.TransportError) as error:
        await transport.call_api(
            endpoint="http://fake",
            api_key="credential",
            model="model",
            messages=[],
            token_cap=100,
            request=request,
        )
    assert error.value.usage.cost_usd == 0.03


@pytest.mark.asyncio
async def test_credentials_are_removed_from_all_continuation_strings():
    async def request(*args):
        return {
            "model": "credential",
            "choices": [
                {
                    "message": {
                        "content": "credential",
                        "reasoning_content": "credential",
                        "tool_calls": [
                            {
                                "id": "credential",
                                "type": "function",
                                "function": {
                                    "name": "read_file",
                                    "arguments": '{"path":"credential"}',
                                },
                            }
                        ],
                    }
                }
            ],
        }

    response = await transport.call_api(
        endpoint="http://fake",
        api_key="credential",
        model="model",
        messages=[],
        token_cap=100,
        request=request,
    )
    assert "credential" not in json.dumps(response.assistant_message)
    assert "credential" not in response.reported_model


def test_tools_read_both_captured_versions_after_live_edit(git_repo):
    with snapshot.materialize(git_repo, "code") as snap:
        ctx = tools.ToolContext(
            snap.root, None, snap.base_ref, snap.head_ref, snap.files, snap.base_files
        )
        (git_repo / "app.py").write_text("later content\n")
        for name in ("read_file", "git_show"):
            result = tools.run_tool(ctx, name, {"path": "app.py"})
            assert "return a + b" in result.text
            assert result.digest and result.sources
            assert "later content" not in result.text


def test_literal_search_and_lf_lines(git_repo):
    (git_repo / "app.py").write_text("a\fb\nregex [ literal\n")
    with snapshot.materialize(git_repo, "code") as snap:
        ctx = tools.ToolContext(snap.root, None, snap.base_ref, files=snap.files)
        result = tools.run_tool(ctx, "grep", {"pattern": "["})
        assert result.ok and result.sources[0]["line"] == 2
        assert tools.run_tool(ctx, "read_file", {"path": "app.py"}).lines_read == 2
        assert tools.run_tool(ctx, "grep", {"pattern": "missing"}).ok
        assert not tools.run_tool(ctx, "read_file", {"path": "app.py", "start": True}).ok
        assert not tools.run_tool(ctx, "grep", {"pattern": "[", "shell": True}).ok


@pytest.mark.asyncio
async def test_each_reviewer_has_an_independent_native_conversation(git_repo, tmp_path):
    from glovesoff import review

    histories = {}

    async def call(*, model, messages, token_cap, **options):
        histories.setdefault(model, []).append(messages)
        if len(histories[model]) == 1:
            return transport.RawResponse(
                "",
                model,
                transport.Usage(cost_usd=0.01, completion_tokens=5),
                tool_calls=(transport.ToolCall("read", "read_file", '{"path":"app.py"}'),),
            )
        assert messages[-1]["role"] == "tool"
        assert messages[-1]["tool_call_id"] == "read"
        assert "return a + b" in messages[-1]["content"]
        assert all(other not in json.dumps(messages) for other in histories if other != model)
        return transport.RawResponse(
            '{"findings":[]}', model, transport.Usage(cost_usd=0.02, completion_tokens=5)
        )

    outcome = await review.review(
        git_repo, kind="code", settings={}, lens_call=call, run_root=tmp_path / "runs"
    )
    assert all(len(turns) == 2 for turns in histories.values())
    assert outcome.ledger.metered_total() == pytest.approx(0.03 * len(histories))
    payload = json.loads((outcome.run_dir / "report.json").read_text())
    assert payload["schema_version"] == 4
    assert payload["verification"] == "pending"
    for lens in payload["panel"]:
        events = [
            json.loads(line)
            for line in (outcome.run_dir / lens["evidence"]).read_text().splitlines()
        ]
        reads = [event for event in events if event["event"] == "tool"]
        assert reads[0]["digest"] and reads[0]["ranges"] == [[1, 2]]
        assert lens["requests"] == 2 and lens["tool_count"] == 1


@pytest.mark.asyncio
async def test_all_paid_invalid_finals_leave_metered_incomplete_artifacts(git_repo, tmp_path):
    from glovesoff import review, run

    async def call(*, model, **kwargs):
        return transport.RawResponse("invalid JSON", model, transport.Usage(cost_usd=0.01))

    with pytest.raises(run.RunError) as error:
        await review.review(
            git_repo, kind="code", settings={}, lens_call=call, run_root=tmp_path / "runs"
        )
    directory = error.value.run_dir
    assert directory and not run.is_complete(directory)
    assert json.loads((directory / "ledger.json").read_text())[
        "metered_total"
    ] == pytest.approx(0.03)
    assert len(list(directory.glob("*-events.jsonl"))) == 3


@pytest.mark.asyncio
async def test_later_unmetered_failure_preserves_known_earlier_cost(git_repo, tmp_path):
    from glovesoff import review, run

    counts = {}

    async def call(*, model, **kwargs):
        counts[model] = counts.get(model, 0) + 1
        if counts[model] == 1:
            return transport.RawResponse(
                "",
                model,
                transport.Usage(cost_usd=0.01),
                tool_calls=(transport.ToolCall("x", "grep", '{"pattern":"add"}'),),
            )
        raise transport.TransportError("offline")

    with pytest.raises(run.RunError) as error:
        await review.review(
            git_repo, kind="code", settings={}, lens_call=call, run_root=tmp_path / "runs"
        )
    ledger = json.loads((error.value.run_dir / "ledger.json").read_text())
    assert ledger["metered_total"] == pytest.approx(0.03)
    assert ledger["has_unknown"]


@pytest.mark.asyncio
async def test_budget_finalization_disables_tools_and_is_marked_limited(git_repo, tmp_path):
    from glovesoff import review

    seen = []

    async def call(*, model, messages, token_cap, **options):
        seen.append((model, token_cap, options["tool_choice"]))
        if options["tool_choice"] == "auto":
            return transport.RawResponse(
                "",
                model,
                transport.Usage(),
                tool_calls=(transport.ToolCall("x", "list_files", "{}"),),
            )
        return transport.RawResponse('{"findings":[]}', model, transport.Usage())

    result = await review.review(
        git_repo,
        kind="code",
        settings={"max_requests": 2, "lens_token_cap": 100},
        lens_call=call,
        run_root=tmp_path / "runs",
    )
    payload = json.loads((result.run_dir / "report.json").read_text())
    assert all(row["status"] == "limited" for row in payload["panel"])
    for model in {row[0] for row in seen}:
        turns = [row for row in seen if row[0] == model]
        assert [row[2] for row in turns] == ["auto", "none"]
        assert sum(row[1] for row in turns) <= 100


@pytest.mark.asyncio
async def test_identity_is_checked_before_each_tool_read(git_repo, tmp_path, monkeypatch):
    from glovesoff import review, run

    counts, reads = {}, []
    actual = tools.run_tool

    def record(*args):
        reads.append(args[1])
        return actual(*args)

    monkeypatch.setattr(tools, "run_tool", record)

    async def call(*, model, **kwargs):
        counts[model] = counts.get(model, 0) + 1
        reported = model if counts[model] == 1 else "wrong-model"
        return transport.RawResponse(
            "",
            reported,
            transport.Usage(),
            tool_calls=(transport.ToolCall("x", "list_files", "{}"),),
        )

    with pytest.raises(run.RunError):
        await review.review(
            git_repo, kind="code", settings={}, lens_call=call, run_root=tmp_path / "runs"
        )
    assert len(reads) == 3


@pytest.mark.asyncio
async def test_truncated_empty_final_is_not_a_clean_review(git_repo, tmp_path):
    from glovesoff import review, run

    async def call(*, model, **kwargs):
        return transport.RawResponse(
            '{"findings":[]}', model, transport.Usage(), finish_reason="length"
        )

    with pytest.raises(run.RunError, match="truncated"):
        await review.review(
            git_repo, kind="code", settings={}, lens_call=call, run_root=tmp_path / "runs"
        )


ANSWER = {"answer": {"outcome": "unresolved", "summary": "cut short", "evidence": [],
                     "counter_evidence": [], "uncertainty": "exploration was truncated"}}


@pytest.mark.parametrize("purpose", ["discovery", "recruitment"])
@pytest.mark.parametrize("final_finish", ["stop", "length"])
@pytest.mark.parametrize("token_cap,caps", [(100, (75, 25)), (32000, (24000, 8000))])
async def test_truncated_tool_turn_spends_the_reserved_final(
    git_repo, tmp_path, purpose, final_finish, token_cap, caps
):
    """The reserve exists to guarantee one final; a capped tool turn must not waste it.

    The small cap leaves exactly the reserve; the large one leaves room to keep exploring.
    """
    from glovesoff import run
    from tests.test_run import PANEL

    requests = []

    async def call(*, model, messages, token_cap, **options):
        requests.append((list(messages), token_cap, options))
        if len(requests) == 1:
            return transport.RawResponse(
                "partial", model, transport.Usage(completion_tokens=token_cap),
                tool_calls=(transport.ToolCall("cut", "read_file", '{"path":"app.py"}'),),
                finish_reason="length",
            )
        final = ANSWER if purpose == "recruitment" else {"findings": []}
        return transport.RawResponse(json.dumps(final), model,
                                     transport.Usage(completion_tokens=5),
                                     finish_reason=final_finish)

    with snapshot.materialize(git_repo, "code") as snap:
        result = await run.ApiRunner(call).investigate(run.Investigation(
            PANEL[0], "seed", token_cap, 10, source=snap, run_dir=tmp_path, purpose=purpose,
        ))
    assert len(requests) == 2, result.diagnostic
    (first, first_cap, first_options), (final, final_cap, final_options) = requests
    assert first_cap == caps[0] and first_options["tool_choice"] == "auto"
    # Neither the truncated assistant turn nor its requested read reaches the final.
    assert final == [*first, run._FINAL_MESSAGE]
    assert final_options["tool_choice"] == "none" and "tools" not in final_options
    assert final_cap == caps[1]
    assert result.requests == 2 and result.tool_count == 0
    assert result.usage.completion_tokens == caps[0] + 5
    events = [json.loads(line) for line in
              (tmp_path / f"{PANEL[0].name}-events.jsonl").read_text().splitlines()]
    assert not [e for e in events if e["event"] == "tool"]
    if final_finish == "length":
        assert result.status == "failed" and not result.usable
        assert result.diagnostic == "provider truncated the response (finish_reason=length)"
        return
    assert result.status == "limited" and result.usable
    assert result.diagnostic == "response truncated before final"
    assert (result.answer is not None) == (purpose == "recruitment")
    assert events[-1]["status"] == "limited"


async def test_empty_truncated_tool_turn_forces_the_final(git_repo, tmp_path):
    """A reasoning-only reply cut off by its cap is truncation, not an empty completion."""
    from glovesoff import run
    from tests.test_run import PANEL

    bodies = [
        {"model": PANEL[0].model, "usage": {"completion_tokens": 75},
         "choices": [{"finish_reason": "length", "message": {
             "content": None, "reasoning_content": "PRIVATE_REASONING"}}]},
        {"model": PANEL[0].model, "usage": {"completion_tokens": 5},
         "choices": [{"finish_reason": "stop", "message": {"content": '{"findings":[]}'}}]},
    ]
    sent = []

    async def request(url, payload, headers):
        sent.append(payload)
        return bodies[len(sent) - 1]

    async def call(*, model, messages, token_cap, tools=None, tool_choice=None, **_):
        return await transport.call_api(
            endpoint="http://fake", api_key="credential", model=model, messages=messages,
            token_cap=token_cap, request=request, tools=tools, tool_choice=tool_choice,
        )

    with snapshot.materialize(git_repo, "code") as snap:
        result = await run.ApiRunner(call).investigate(run.Investigation(
            PANEL[0], "seed", 100, 10, source=snap, run_dir=tmp_path,
        ))
    assert result.status == "limited" and result.usable, result.diagnostic
    assert result.diagnostic == "response truncated before final"
    assert len(sent) == 2 and "tools" not in sent[1] and sent[1]["tool_choice"] == "none"
    assert not any(m.get("role") == "assistant" for m in sent[1]["messages"])
    events = (tmp_path / f"{PANEL[0].name}-events.jsonl").read_text()
    first = next(json.loads(line) for line in events.splitlines()
                 if json.loads(line)["event"] == "response")
    assert first["finish_reason"] == "length"
    assert first.get("response_diagnostics") == {
        "finish_reason": "length", "content_chars": None, "reasoning_present": True,
    }
    assert "PRIVATE" not in events


@pytest.mark.asyncio
async def test_cancellation_leaves_evidence_and_no_completion_marker(git_repo, tmp_path):
    import asyncio

    from glovesoff import review, run

    started = asyncio.Event()

    async def call(**kwargs):
        started.set()
        await asyncio.Event().wait()

    task = asyncio.create_task(
        review.review(
            git_repo, kind="code", settings={}, lens_call=call, run_root=tmp_path / "runs"
        )
    )
    await started.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    directory = next((tmp_path / "runs").iterdir())
    assert not run.is_complete(directory)
    events = list(directory.glob("*-events.jsonl"))
    assert events
    assert all('"cancelled"' in path.read_text() for path in events)


@pytest.mark.asyncio
async def test_too_small_context_refuses_before_spending(git_repo, tmp_path):
    from glovesoff import review

    seen = []

    async def call(**kwargs):
        seen.append(kwargs)
        raise AssertionError("must refuse before dispatch")

    with pytest.raises(review.ReviewError, match="initial request"):
        await review.review(
            git_repo,
            kind="code",
            settings={"max_context_bytes": 100},
            lens_call=call,
            run_root=tmp_path / "runs",
        )
    assert seen == []
    assert not (tmp_path / "runs").exists()


@pytest.mark.asyncio
async def test_forced_diff_path_is_not_silently_ignored(git_repo, tmp_path):
    from glovesoff import review

    async def never(**kwargs):
        raise AssertionError("must refuse before dispatch")

    with pytest.raises(review.ReviewError, match="does not accept a path"):
        await review.review(
            git_repo,
            target="app.py",
            kind="diff",
            settings={},
            lens_call=never,
            run_root=tmp_path / "runs",
        )


def test_read_pages_report_only_returned_lines_and_advance(git_repo):
    (git_repo / "app.py").write_text("line\n" * 401)
    with snapshot.materialize(git_repo, "code") as snap:
        ctx = tools.ToolContext(snap.root, None, snap.base_ref, files=snap.files)
        first = tools.run_tool(ctx, "read_file", {"path": "app.py"})
        assert first.lines_read == 200 and first.ranges == ((1, 200),)
        assert first.truncated and first.next_cursor == 201
        last = tools.run_tool(ctx, "read_file", {"path": "app.py", "start": 401})
        assert last.lines_read == 1 and last.ranges == ((401, 401),)
        assert not last.truncated and last.next_cursor is None


def test_literal_search_pages_report_returned_match_sources(git_repo):
    (git_repo / "app.py").write_text("match\n" * 201)
    with snapshot.materialize(git_repo, "code") as snap:
        ctx = tools.ToolContext(snap.root, None, snap.base_ref, files=snap.files)
        first = tools.run_tool(ctx, "grep", {"pattern": "match"})
        assert first.lines_read == 100 and first.next_cursor == 100
        last = tools.run_tool(ctx, "grep", {"pattern": "match", "cursor": 200})
        assert last.lines_read == 1 and last.sources[0]["line"] == 201
        assert not last.truncated


def test_large_single_line_is_explicitly_partial(git_repo):
    (git_repo / "app.py").write_text("x" * 20_000)
    with snapshot.materialize(git_repo, "code") as snap:
        ctx = tools.ToolContext(snap.root, None, snap.base_ref, files=snap.files)
        result = tools.run_tool(ctx, "read_file", {"path": "app.py"})
        assert len(result.text.encode()) <= tools.MAX_TOOL_RESULT_BYTES
        assert result.truncated and result.sources[0]["partial"]


@pytest.mark.asyncio
async def test_tiny_tool_budget_keeps_all_ids_matched_without_exceeding_bytes(
    git_repo, tmp_path
):
    from glovesoff import review

    supplied = []

    async def call(*, model, messages, **options):
        if options["tool_choice"] == "auto":
            return transport.RawResponse(
                "",
                model,
                transport.Usage(),
                tool_calls=(
                    transport.ToolCall("one", "read_file", '{"path":"app.py"}'),
                    transport.ToolCall("two", "read_file", '{"path":"app.py"}'),
                ),
            )
        replies = [message for message in messages if message["role"] == "tool"]
        assert {reply["tool_call_id"] for reply in replies} == {"one", "two"}
        supplied.append(sum(len(reply["content"].encode()) for reply in replies))
        return transport.RawResponse('{"findings":[]}', model, transport.Usage())

    await review.review(
        git_repo,
        kind="code",
        settings={"max_tool_bytes": 4},
        lens_call=call,
        run_root=tmp_path / "runs",
    )
    assert supplied and all(size <= 4 for size in supplied)


def test_base_search_can_find_removed_code(git_repo):
    (git_repo / "app.py").write_text("replacement = True\n")
    with snapshot.materialize(git_repo, "code") as snap:
        ctx = tools.ToolContext(
            snap.root, None, snap.base_ref, files=snap.files, base_files=snap.base_files
        )
        current = tools.run_tool(ctx, "grep", {"pattern": "return a + b"})
        old = tools.run_tool(ctx, "grep", {"pattern": "return a + b", "version": "base"})
        assert current.ok and current.lines_read == 0
        assert old.ok and old.lines_read == 1
        assert old.version == "base" and old.sources[0]["version"] == "base"
        assert old.sources[0]["digest"] == snap.base_files["app.py"].digest
