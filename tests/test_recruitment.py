"""Evidence-driven host workflows, using real captures and offline reviewer calls."""

import asyncio
import hashlib
import json

import pytest
from _provider import FINDING

from glovesoff import recruitment, review, run
from glovesoff.transport import RawResponse, Usage

SETTINGS = {"panel": ["qwen"], "lenses": {"qwen": {"model": "Qwen-test"}}}
ANSWER = {
    "outcome": "answered",
    "summary": "The counterexample is reachable.",
    "evidence": ["app.py:2 returns a - b; add(2, 1) == 1"],
    "counter_evidence": ["The caller has no guard changing these arguments."],
    "uncertainty": "",
}


def question(claims=(), **changes):
    return {
        "schema_version": 1,
        "question_id": "trace-caller",
        "lens": "qwen",
        "question": "Can add(2, 1) reach subtraction through its caller?",
        "why": "The host may have rejected a reachable defect.",
        "selection_reason": "Trace a concrete caller and seek a counterexample.",
        "claim_ids": list(claims),
        "evidence": ["app.py:2 returns a - b"],
        "counter_evidence": ["Host believes the caller guards this input."],
        "max_followups": 2,
        **changes,
    }


def resolution(claims=(), *, disposition="verified", **changes):
    return {
        "schema_version": 1,
        "revision": 1,
        "outcome": "answered",
        "reason": "Checked the caller and reproduced the concrete input.",
        "evidence": ANSWER["evidence"],
        "counter_evidence": ANSWER["counter_evidence"],
        "dispositions": [
            {
                "claim_id": cid,
                "lens": "qwen",
                "disposition": disposition,
                "evidence": ANSWER["evidence"],
                "counter_evidence": ANSWER["counter_evidence"],
                "action": "Correct addition.",
                "uncertainty": "",
            }
            for cid in claims
        ],
        "stop_reason": "continue",
        **changes,
    }


def responder(answer, seen):
    async def call(model, messages, **kwargs):
        seen.append(messages[0]["content"])
        return RawResponse(json.dumps(answer), model, Usage(20, 10, cost_usd=0.02))

    return call


@pytest.fixture
async def discovery(git_repo, tmp_path):
    (git_repo / "app.py").write_text("def add(a, b):\n    return a - b\n")
    outcome = await review.review(
        git_repo,
        settings=SETTINGS,
        run_root=tmp_path / "runs",
        lens_call=responder({"findings": [FINDING]}, []),
    )
    return git_repo, outcome.run_dir, outcome.candidates[0].claim_id


def hashes(parent):
    return {
        p.name: hashlib.sha256(p.read_bytes()).hexdigest()
        for p in parent.iterdir()
        if p.is_file()
    }


async def test_singleton_followup_preserves_discovery_and_never_verifies_itself(discovery):
    _, parent, cid = discovery
    original = hashes(parent)
    seen = []
    outcome = await recruitment.recruit(
        parent,
        question([cid]),
        settings=SETTINGS,
        lens_call=responder({"answer": ANSWER}, seen),
    )
    assert outcome.exit_code == 0
    assert len(seen) == 1
    assert "not independent discovery" in seen[0]
    assert "caller guards this input" in seen[0]
    assert '"answer"' in seen[0]
    assert "You cannot see other reviewers" not in seen[0]
    state = recruitment.status(parent)
    assert state["remaining"] == 1
    assert state["dispositions"][0]["disposition"] == "pending"
    assert state["attempts"][0]["response"]["answer"] == ANSWER
    recruitment.resolve(parent, "trace-caller", resolution([cid]))
    assert recruitment.status(parent)["dispositions"][0]["disposition"] == "verified"
    assert hashes(parent) == original
    assert not run.is_complete(outcome.run_dir)


async def test_host_rejection_can_be_reversed_and_then_corrected_without_another_call(
    discovery,
):
    _, parent, cid = discovery
    host = parent / "host-review.json"
    baseline = json.loads(host.read_text())
    baseline["dispositions"][0].update(
        disposition="rejected", evidence=["Assumed caller guard"], counter_evidence=[]
    )
    host.write_text(json.dumps(baseline))
    await recruitment.recruit(
        parent, question([cid]), settings=SETTINGS, lens_call=responder({"answer": ANSWER}, [])
    )
    first = recruitment.resolve(parent, "trace-caller", resolution([cid]))
    assert first["before"][0]["disposition"] == "rejected"
    assert recruitment.status(parent)["dispositions"][0]["disposition"] == "verified"
    # Editing the old scratch record cannot silently rewrite recruitment history.
    host.write_text(json.dumps({**baseline, "dispositions": []}))
    assert recruitment.status(parent)["dispositions"][0]["disposition"] == "verified"
    recruitment.resolve(
        parent,
        "trace-caller",
        resolution(
            [cid],
            disposition="rejected",
            revision=2,
            reason="New counter-evidence disproves it.",
        ),
    )
    state = recruitment.status(parent)
    assert state["dispositions"][0]["disposition"] == "rejected"
    assert len(state["attempts"][0]["resolutions"]) == 2
    assert state["remaining"] == 1


async def test_repetition_never_promotes_false_claim_and_budget_stops_followups(discovery):
    _, parent, cid = discovery
    for index in (1, 2):
        qid = f"repeat-{index}"
        await recruitment.recruit(
            parent,
            question([cid], question_id=qid),
            settings=SETTINGS,
            lens_call=responder({"answer": ANSWER}, []),
        )
        recruitment.resolve(parent, qid, resolution([cid], disposition="rejected"))
    state = recruitment.status(parent)
    assert state["state"] == "exhausted"
    assert state["dispositions"][0]["disposition"] == "rejected"
    seen = []
    with pytest.raises(review.ReviewError, match="exhausted"):
        await recruitment.recruit(
            parent,
            question([cid], question_id="repeat-3"),
            settings=SETTINGS,
            lens_call=responder({"answer": ANSWER}, seen),
        )
    assert not seen


async def test_unresolved_answer_is_not_a_clean_or_verified_result(discovery):
    _, parent, cid = discovery
    answer = {
        **ANSWER,
        "outcome": "unresolved",
        "evidence": [],
        "uncertainty": "Need the deployment caller, absent from captured source.",
    }
    await recruitment.recruit(
        parent, question([cid]), settings=SETTINGS, lens_call=responder({"answer": answer}, [])
    )
    state = recruitment.status(parent)
    assert state["attempts"][0]["response"]["status"] == "completed"
    assert state["attempts"][0]["response"]["answer"]["outcome"] == "unresolved"
    assert state["dispositions"][0]["disposition"] == "pending"


async def test_failed_attempt_is_retained_consumed_and_duplicate_never_redispatched(discovery):
    _, parent, _ = discovery
    seen = []
    call = responder({"findings": []}, seen)  # Wrong contract: can't disguise failure as clean.
    for _ in range(2):
        with pytest.raises(run.RunError) as error:
            await recruitment.recruit(parent, question(), settings=SETTINGS, lens_call=call)
        assert error.value.run_dir.is_dir()
    assert len(seen) == 1
    assert recruitment.status(parent)["remaining"] == 1
    with pytest.raises(review.ReviewError, match="resolve"):
        await recruitment.recruit(
            parent, question(question_id="new"), settings=SETTINGS, lens_call=call
        )


async def test_cancelled_followup_retains_reservation_and_releases_lock(discovery):
    _, parent, _ = discovery
    started = asyncio.Event()

    async def slow(*args, **kwargs):
        started.set()
        await asyncio.Event().wait()

    task = asyncio.create_task(
        recruitment.recruit(parent, question(), settings=SETTINGS, lens_call=slow)
    )
    await started.wait()
    with pytest.raises(review.ReviewError, match="running"):
        await recruitment.recruit(
            parent, question(question_id="racing"), settings=SETTINGS, lens_call=slow
        )
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    state = recruitment.status(parent)
    assert state["remaining"] == 1
    assert state["attempts"][0]["response"]["status"] == "interrupted"


@pytest.mark.parametrize(
    "change",
    [
        {"max_followups": True},
        {"max_followups": 11},
        {"question_id": "../escape"},
        {"question": ""},
        {"why": "x" * 8193},
        {"unexpected": "ignored?"},
        {"claim_ids": ["absent"]},
        {"previous_question": "absent"},
    ],
)
async def test_invalid_question_never_dispatches(discovery, change):
    _, parent, _ = discovery
    seen = []
    with pytest.raises(review.ReviewError):
        await recruitment.recruit(
            parent,
            question(**change),
            settings=SETTINGS,
            lens_call=responder({"answer": ANSWER}, seen),
        )
    assert not seen


async def test_source_changes_refuse_followup_and_host_resolution(discovery):
    repo, parent, cid = discovery
    seen = []
    original = (repo / "app.py").read_text()
    (repo / "app.py").write_text("different source\n")
    with pytest.raises(review.ReviewError, match="stale"):
        await recruitment.recruit(
            parent, question(), settings=SETTINGS, lens_call=responder({"answer": ANSWER}, seen)
        )
    assert not seen
    (repo / "app.py").write_text(original)
    await recruitment.recruit(
        parent,
        question([cid]),
        settings=SETTINGS,
        lens_call=responder({"answer": ANSWER}, seen),
    )
    (repo / "app.py").write_text("changed again\n")
    with pytest.raises(review.ReviewError, match="stale"):
        recruitment.resolve(parent, "trace-caller", resolution([cid]))
    assert not recruitment.status(parent)["attempts"][0]["resolutions"]


async def test_budget_stop_immutable_inputs_and_host_revision_idempotency(discovery):
    _, parent, _ = discovery
    await recruitment.recruit(
        parent, question(), settings=SETTINGS, lens_call=responder({"answer": ANSWER}, [])
    )
    first = resolution(stop_reason="no_further_value")
    original = recruitment.resolve(parent, "trace-caller", first)
    assert recruitment.resolve(parent, "trace-caller", first) == original
    with pytest.raises(review.ReviewError, match="different"):
        recruitment.resolve(parent, "trace-caller", {**first, "reason": "rewrite history"})
    recruitment.resolve(parent, "trace-caller", resolution(revision=2))
    assert recruitment.status(parent)["state"] == "stopped"
    for q, error in [
        (question(why="rewrite history"), "different"),
        (question(question_id="other", max_followups=3), "cannot change"),
        (question(question_id="other"), "stopped"),
    ]:
        with pytest.raises(review.ReviewError, match=error):
            await recruitment.recruit(
                parent, q, settings=SETTINGS, lens_call=responder({"answer": ANSWER}, [])
            )


async def test_original_exclusions_survive_new_configuration(discovery):
    from glovesoff import independence

    _, parent, _ = discovery
    report = parent / "report.json"
    payload = json.loads(report.read_text())
    payload["excluded_families"] = ["qwen"]
    report.write_text(json.dumps(payload))
    seen = []
    with pytest.raises(independence.IndependenceError):
        await recruitment.recruit(
            parent, question(), settings=SETTINGS, lens_call=responder({"answer": ANSWER}, seen)
        )
    assert not seen


async def test_changed_discovery_artifact_refuses_reuse(discovery):
    _, parent, _ = discovery
    await recruitment.recruit(
        parent, question(), settings=SETTINGS, lens_call=responder({"answer": ANSWER}, [])
    )
    (parent / "report.md").write_text("rewritten discovery")
    with pytest.raises(review.ReviewError, match="artifacts changed"):
        recruitment.status(parent)


@pytest.mark.parametrize("location", ["root", "session", "attempt", "request", "resolution"])
async def test_symlinks_are_refused_without_reading_or_writing_target(
    discovery, tmp_path, location
):
    _, parent, _ = discovery
    outside = tmp_path / "outside"
    outside.mkdir()
    target = outside / "secret.json"
    target.write_text('{"secret": "unchanged"}')
    if location == "root":
        (parent / "recruitment").symlink_to(outside, target_is_directory=True)
        with pytest.raises(review.ReviewError):
            await recruitment.recruit(
                parent,
                question(),
                settings=SETTINGS,
                lens_call=responder({"answer": ANSWER}, []),
            )
    else:
        await recruitment.recruit(
            parent, question(), settings=SETTINGS, lens_call=responder({"answer": ANSWER}, [])
        )
        root = parent / "recruitment"
        if location == "attempt":
            (root / "escaped").symlink_to(outside, target_is_directory=True)
        else:
            path = (
                root / "session.json"
                if location == "session"
                else (
                    root
                    / "trace-caller"
                    / ("request.json" if location == "request" else "resolution-000001.json")
                )
            )
            path.unlink(missing_ok=True)
            path.symlink_to(target)
        with pytest.raises(review.ReviewError):
            recruitment.status(parent)
    assert target.read_text() == '{"secret": "unchanged"}'


async def test_local_size_refusal_preserves_budget_and_limited_result_preserves_usage(
    discovery,
):
    _, parent, _ = discovery
    with pytest.raises(review.ReviewError, match="context"):
        await recruitment.recruit(
            parent,
            question(),
            settings={**SETTINGS, "max_context_bytes": 1},
            lens_call=responder({"answer": ANSWER}, []),
        )
    assert recruitment.status(parent)["state"] == "not_started"
    assert not (parent / "recruitment" / "trace-caller").exists()
    from glovesoff.transport import ToolCall

    calls = []

    async def limited(model, messages, **kwargs):
        calls.append(messages)
        if len(calls) == 1:
            return RawResponse(
                "",
                model,
                Usage(10, 10, cost_usd=0.02),
                tool_calls=(ToolCall("a", "read_file", '{"path":"app.py"}'),),
            )
        return RawResponse(json.dumps({"answer": ANSWER}), model, Usage(20, 10, cost_usd=0.03))

    result = await recruitment.recruit(
        parent,
        question(question_id="bounded"),
        settings={**SETTINGS, "max_tool_calls": 1},
        lens_call=limited,
    )
    assert result.response["status"] == "limited"
    assert result.response["cost"]["metered_total"] == pytest.approx(0.05)
    assert result.response["reviewer"]["requests"] == 2
    assert recruitment.status(parent)["remaining"] == 1
    assert recruitment.status(parent)["dispositions"][0]["disposition"] == "pending"


async def test_secret_redaction_and_prior_exposure_are_recorded(discovery):
    _, parent, _ = discovery
    secret = "sk-" + "a" * 40
    seen = []
    q = question(evidence=[secret])
    first = await recruitment.recruit(
        parent, q, settings=SETTINGS, lens_call=responder({"answer": ANSWER}, seen)
    )
    assert secret not in seen[0]
    assert "[REDACTED:api-token]" in seen[0]
    for path in first.run_dir.iterdir():
        if path.is_file():
            assert secret not in path.read_text()
            assert path.stat().st_mode & 0o777 == 0o600
    recruitment.resolve(parent, "trace-caller", resolution())
    second = await recruitment.recruit(
        parent,
        question(question_id="next", previous_question="trace-caller"),
        settings=SETTINGS,
        lens_call=responder({"answer": ANSWER}, seen),
    )
    request = json.loads((second.run_dir / "request.json").read_text())
    assert len(request["prior_exposure"]) == 1
    assert request["prior_exposure"][0]["answer"] == ANSWER
    assert request["prior_exposure"][0]["host_resolutions"][0]["outcome"] == "answered"


async def test_duplicate_ids_keep_every_occurrence_and_separate_lens_dispositions(discovery):
    _, parent, cid = discovery
    report_path = parent / "report.json"
    report = json.loads(report_path.read_text())
    row = report["findings"][0]
    report["findings"] += [
        {**row, "failure_scenario": "another same-lens scenario"},
        {**row, "lens": "another"},
    ]
    report_path.write_text(json.dumps(report))
    host_path = parent / "host-review.json"
    host = json.loads(host_path.read_text())
    host["dispositions"] += [
        dict(host["dispositions"][0]),
        {**host["dispositions"][0], "lens": "another"},
    ]
    host_path.write_text(json.dumps(host))
    result = await recruitment.recruit(
        parent, question([cid]), settings=SETTINGS, lens_call=responder({"answer": ANSWER}, [])
    )
    assert len(json.loads((result.run_dir / "request.json").read_text())["claims"]) == 3
    recruitment.resolve(parent, "trace-caller", resolution([cid]))
    rows = recruitment.status(parent)["dispositions"]
    assert len(rows) == 3
    assert [row["disposition"] for row in rows] == ["verified", "verified", "pending"]


async def test_configured_advisory_ceiling_is_visible_in_followup(discovery):
    _, parent, _ = discovery
    result = await recruitment.recruit(
        parent,
        question(),
        settings={**SETTINGS, "run_dollar_ceiling": 0.01},
        lens_call=responder({"answer": ANSWER}, []),
    )
    assert result.response["cost"]["ceiling"] == 0.01
    assert result.response["cost"]["over_ceiling"] is True


@pytest.mark.parametrize("malformation", ["one_missing_lens", "all_missing_lens", "numeric_id"])
async def test_malformed_host_identity_is_a_refusal_before_reserving(discovery, malformation):
    _, parent, _ = discovery
    report_path = parent / "report.json"
    report = json.loads(report_path.read_text())
    report["findings"].append(dict(report["findings"][0]))
    report_path.write_text(json.dumps(report))
    host_path = parent / "host-review.json"
    host = json.loads(host_path.read_text())
    host["dispositions"].append(dict(host["dispositions"][0]))
    if malformation == "numeric_id":
        host["dispositions"][0]["claim_id"] = 1
    else:
        host["dispositions"][0].pop("lens")
        if malformation == "all_missing_lens":
            host["dispositions"][1].pop("lens")
    host_path.write_text(json.dumps(host))
    with pytest.raises(review.ReviewError, match=r"claim_id.*lens"):
        await recruitment.recruit(
            parent, question(), settings=SETTINGS, lens_call=responder({"answer": ANSWER}, [])
        )
    assert not (parent / "recruitment" / "trace-caller").exists()


async def test_growing_prior_exposure_refuses_without_burning_a_slot_and_can_recover(discovery):
    _, parent, _ = discovery
    seen = []
    answer = {**ANSWER, "evidence": ["observation " + "x" * 7980] * 4}
    small = {**SETTINGS, "max_context_bytes": 32768}
    await recruitment.recruit(
        parent, question(), settings=small, lens_call=responder({"answer": answer}, seen)
    )
    recruitment.resolve(parent, "trace-caller", resolution())
    with pytest.raises(review.ReviewError, match="context"):
        await recruitment.recruit(
            parent,
            question(question_id="next"),
            settings=small,
            lens_call=responder({"answer": ANSWER}, seen),
        )
    assert len(seen) == 1
    assert recruitment.status(parent)["remaining"] == 1
    assert not (parent / "recruitment" / "next").exists()
    await recruitment.recruit(
        parent,
        question(question_id="next"),
        settings={**SETTINGS, "max_context_bytes": 131072},
        lens_call=responder({"answer": ANSWER}, seen),
    )
    assert len(seen) == 2
    assert recruitment.status(parent)["remaining"] == 0


async def test_first_question_and_frozen_baseline_use_the_same_host_snapshot(
    discovery, monkeypatch
):
    from contextlib import contextmanager

    from glovesoff import snapshot

    _, parent, _ = discovery
    original = snapshot.materialize

    @contextmanager
    def concurrent_host_edit(*args, **kwargs):
        with original(*args, **kwargs) as source:
            path = parent / "host-review.json"
            host = json.loads(path.read_text())
            host["dispositions"][0]["disposition"] = "rejected"
            path.write_text(json.dumps(host))
            yield source

    monkeypatch.setattr(snapshot, "materialize", concurrent_host_edit)
    result = await recruitment.recruit(
        parent, question(), settings=SETTINGS, lens_call=responder({"answer": ANSWER}, [])
    )
    request = json.loads((result.run_dir / "request.json").read_text())
    assert recruitment.status(parent)["dispositions"] == request["host_dispositions"]


async def test_followup_refuses_a_different_model_version(discovery):
    _, parent, cid = discovery
    seen = []
    settings = {**SETTINGS, "lenses": {"qwen": {"model": "Qwen-new"}}}
    with pytest.raises(recruitment.ReviewError, match="Reviewer model changed"):
        await recruitment.recruit(
            parent, question([cid]), settings=settings, lens_call=responder(ANSWER, seen)
        )
    assert not seen
