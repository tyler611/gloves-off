"""The findings ledger: an index of run folders that never changes them or grades claims."""

import hashlib
import json
import sqlite3
import threading

import pytest
from _provider import FINDING

from glovesoff import ledger, recruitment, review, run
from glovesoff.transport import RawResponse, Usage

SETTINGS = {"panel": ["qwen"], "lenses": {"qwen": {"model": "Qwen-test"}}}
SECOND = {**FINDING, "claim": "subtraction where addition was meant",
          "failure_scenario": "add(2, 1) returns 1"}


def responder(findings):
    async def call(model, messages, **kwargs):
        return RawResponse(json.dumps({"findings": findings}), model, Usage(20, 10, 0.02))

    return call


@pytest.fixture
async def discovered(git_repo, tmp_path):
    (git_repo / "app.py").write_text("def add(a, b):\n    return a - b\n")
    outcome = await review.review(
        git_repo, settings=SETTINGS, run_root=tmp_path / "runs",
        lens_call=responder([FINDING, SECOND]),
    )
    return outcome.run_dir


@pytest.fixture
def base(tmp_path):
    return tmp_path / "state"


def rows(base, sql, params=()):
    return ledger.query(sql, params, base=base)[1]


def hashes(run_dir):
    return {p.name: hashlib.sha256(p.read_bytes()).hexdigest()
            for p in run_dir.iterdir() if p.is_file()}


def set_disposition(run_dir, index, value):
    path = run_dir / "host-review.json"
    host = json.loads(path.read_text())
    host["dispositions"][index]["disposition"] = value
    host["dispositions"][index]["evidence"] = ["app.py:2 subtracts"]
    path.write_text(json.dumps(host))


def test_records_a_run_without_touching_it_or_storing_paths(discovered, base, tmp_path):
    before = hashes(discovered)
    assert ledger.record_quietly(discovered, base=base) is None
    assert hashes(discovered) == before
    record = json.loads((discovered / "provenance.json").read_text())
    (state, repo_key, kind, source), = rows(
        base, "SELECT state, repo_key, target_kind, verdict_source FROM runs")
    assert (state, kind, source) == ("complete", "diff", "baseline")
    assert repo_key == record["fingerprint"]["repo_key"]
    assert rows(base, "SELECT COUNT(*), SUM(claim_id != '') FROM candidates") == [(2, 2)]
    assert rows(base, "SELECT disposition FROM verdicts") == [("pending",), ("pending",)]
    raw = ledger.db_path(base).read_bytes()
    assert raw and str(tmp_path).encode() not in raw, "no filesystem path may reach the ledger"
    assert ledger.db_path(base).stat().st_mode & 0o777 == 0o600


def test_disabled_ledger_writes_nothing(discovered, base):
    assert ledger.record_quietly(discovered, enabled=False, base=base) is None
    assert not ledger.db_path(base).exists()


def test_sync_rereads_changed_verdicts_and_skips_unchanged_runs(discovered, base):
    runs = discovered.parent
    assert ledger.sync(runs=runs, base=base).added == 1
    assert ledger.sync(runs=runs, base=base).unchanged == 1
    set_disposition(discovered, 0, "verified")
    result = ledger.sync(runs=runs, base=base)
    assert result.updated == 1
    verdicts = rows(base, "SELECT c.claim, v.disposition, v.evidence FROM verdicts v "
                    "JOIN candidates c USING (run_id, ordinal) ORDER BY c.ordinal")
    host = json.loads((discovered / "host-review.json").read_text())
    verified = [r for r in verdicts if r[1] == "verified"]
    assert len(verified) == 1 and json.loads(verified[0][2]) == ["app.py:2 subtracts"]
    assert host["dispositions"][0]["claim_id"] in {
        r[0] for r in rows(base, "SELECT c.claim_id FROM verdicts v JOIN candidates c "
                           "USING (run_id, ordinal) WHERE v.disposition = 'verified'")}


async def test_same_claim_id_twice_from_one_lens_keeps_both(git_repo, tmp_path, base):
    (git_repo / "app.py").write_text("def add(a, b):\n    return a - b\n")
    outcome = await review.review(
        git_repo, settings=SETTINGS, run_root=tmp_path / "runs",
        lens_call=responder([FINDING, {**FINDING, "failure_scenario": "another scenario"}]),
    )
    assert outcome.candidates[0].claim_id == outcome.candidates[1].claim_id
    ledger.sync(runs=outcome.run_dir.parent, base=base)
    assert rows(base, "SELECT COUNT(*), COUNT(DISTINCT claim_id) FROM candidates") == [(2, 1)]
    assert rows(base, "SELECT COUNT(*) FROM verdicts") == [(2,)]


async def test_repeated_claim_with_differing_verdicts_is_left_pending(git_repo, tmp_path, base):
    (git_repo / "app.py").write_text("def add(a, b):\n    return a - b\n")
    outcome = await review.review(
        git_repo, settings=SETTINGS, run_root=tmp_path / "runs",
        lens_call=responder([{**FINDING, "severity": "MEDIUM"},
                             {**FINDING, "severity": "CRITICAL", "failure_scenario": "other"}]),
    )
    run_dir = outcome.run_dir
    set_disposition(run_dir, 0, "verified")
    set_disposition(run_dir, 1, "rejected")
    ledger.sync(runs=run_dir.parent, base=base)
    assert rows(base, "SELECT COUNT(*) FROM verdicts") == [(0,)]
    set_disposition(run_dir, 1, "verified")
    ledger.sync(runs=run_dir.parent, base=base)
    assert rows(base, "SELECT disposition, COUNT(*) FROM verdicts GROUP BY 1") == [
        ("verified", 2)]


async def test_verdicts_follow_recruitments_frozen_baseline(discovered, base):
    cid = json.loads((discovered / "report.json").read_text())["findings"][0]["claim_id"]
    question = {
        "schema_version": 1, "question_id": "trace", "lens": "qwen",
        "question": "Is the subtraction reachable?", "why": "Material uncertainty.",
        "selection_reason": "Trace the caller.", "claim_ids": [cid],
        "evidence": ["app.py:2"], "counter_evidence": [], "max_followups": 1,
    }
    answer = {"answer": {"outcome": "answered", "summary": "Reachable.",
                         "evidence": ["app.py:2"], "counter_evidence": [],
                         "uncertainty": ""}}
    await recruitment.recruit(discovered, question, settings=SETTINGS,
                              lens_call=_answer(answer))
    # After a follow-up starts, the baseline is frozen: a later edit to host-review.json is
    # not what recruitment reports, so the ledger must not report it either.
    for index in range(2):
        set_disposition(discovered, index, "rejected")
    ledger.sync(runs=discovered.parent, base=base)
    assert rows(base, "SELECT verdict_source FROM runs") == [("recruitment",)]
    assert {r[0] for r in rows(base, "SELECT disposition FROM verdicts")} == {"pending"}


def _answer(answer):
    async def call(model, messages, **kwargs):
        return RawResponse(json.dumps(answer), model, Usage(20, 10, 0.02))

    return call


def test_verdicts_recruitment_refuses_are_reported_not_guessed(discovered, base):
    path = discovered / "host-review.json"
    host = json.loads(path.read_text())
    host["dispositions"][0]["disposition"] = "verified"
    del host["dispositions"][1]
    path.write_text(json.dumps(host))
    ledger.sync(runs=discovered.parent, base=base)
    (source, error), = rows(base, "SELECT verdict_source, verdict_error FROM runs")
    assert source == "none" and error
    assert rows(base, "SELECT COUNT(*) FROM verdicts") == [(0,)]


def test_incomplete_interrupted_and_unreadable_runs_are_kept(discovered, base):
    runs = discovered.parent
    incomplete = runs / "20260101-000000-000001"
    incomplete.mkdir()
    (incomplete / "provenance.json").write_text(
        (discovered / "provenance.json").read_text())
    interrupted = runs / "20260101-000000-000002"
    interrupted.mkdir()
    (interrupted / "interrupted.json").write_text('{"status": "interrupted"}')
    (runs / "20260101-000000-000003").mkdir()
    (runs / "not-a-run").mkdir()
    result = ledger.sync(runs=runs, base=base)
    assert (result.added, result.failed) == (4, [])
    states = dict(rows(base, "SELECT run_id, state FROM runs"))
    assert states["20260101-000000-000001"] == "incomplete"
    assert states["20260101-000000-000002"] == "interrupted"
    assert states["20260101-000000-000003"] == "unreadable"
    assert rows(base, "SELECT repo_key IS NULL FROM runs WHERE state = 'unreadable'") == [(1,)]


def test_full_text_index_follows_candidates(discovered, base):
    ledger.sync(runs=discovered.parent, base=base)
    found = rows(base, "SELECT c.claim FROM candidates_fts f JOIN candidates c "
                 "ON c.rowid = f.rowid WHERE candidates_fts MATCH 'subtraction'")
    assert found == [(SECOND["claim"],)]


def test_rebuild_matches_sync_and_swaps_atomically(discovered, base):
    runs = discovered.parent
    set_disposition(discovered, 1, "unresolved")
    ledger.sync(runs=runs, base=base)
    synced = rows(base, "SELECT run_id, ordinal, disposition FROM verdicts ORDER BY ordinal")
    result = ledger.rebuild(runs=runs, base=base)
    assert result.added == 1 and not result.failed
    assert rows(base, "SELECT run_id, ordinal, disposition FROM verdicts "
                "ORDER BY ordinal") == synced
    assert not list(base.glob("findings.db.rebuild-*"))


def test_rebuild_waits_for_other_ledger_users(discovered, base):
    ledger.sync(runs=discovered.parent, base=base)
    held, release = threading.Event(), threading.Event()

    def reader():
        with ledger.lock(base):
            held.set()
            release.wait(5)

    thread = threading.Thread(target=reader)
    thread.start()
    held.wait(5)
    try:
        with pytest.raises(ledger.LedgerError, match="busy"), \
                ledger.lock(base, exclusive=True, wait=0.2):
            pass
    finally:
        release.set()
        thread.join()
    with ledger.lock(base, exclusive=True, wait=0.2):
        pass


def test_query_is_read_only(discovered, base):
    ledger.sync(runs=discovered.parent, base=base)
    with pytest.raises(sqlite3.Error):
        ledger.query("DELETE FROM runs", base=base)
    assert rows(base, "SELECT COUNT(*) FROM runs") == [(1,)]


def test_forget_requires_the_run_folder_to_be_gone(discovered, base):
    runs = discovered.parent
    ledger.sync(runs=runs, base=base)
    with pytest.raises(ledger.LedgerError, match="still exists"):
        ledger.forget(discovered.name, runs=runs, base=base)
    moved = runs.parent / "elsewhere"
    discovered.rename(moved)
    assert ledger.sync(runs=runs, base=base).missing == [discovered.name]
    assert ledger.forget(discovered.name, runs=runs, base=base)
    assert rows(base, "SELECT COUNT(*) FROM candidates") == [(0,)]
    assert rows(base, "SELECT COUNT(*) FROM candidates_fts WHERE candidates_fts "
                "MATCH 'subtraction'") == [(0,)]
    path = ledger.db_path(base)
    raw = b"".join(p.read_bytes() for p in path.parent.glob(path.name + "*") if p.is_file())
    assert SECOND["failure_scenario"].encode() not in raw
    for token in ("subtraction", "addition", "returns"):
        assert token.encode() not in raw, token


def test_stats_count_verdicts_per_reviewer(discovered, base):
    set_disposition(discovered, 0, "verified")
    set_disposition(discovered, 1, "rejected")
    ledger.sync(runs=discovered.parent, base=base)
    columns, data = ledger.stats(base=base)
    row = dict(zip(columns, data[0], strict=True))
    assert (row["lens"], row["candidates"], row["verified"], row["rejected"],
            row["pending"]) == ("qwen", 2, 1, 1, 0)
    assert ledger.stats(repo="sha256:none", base=base)[1] == []


async def test_stats_keep_reviewers_that_found_nothing(git_repo, tmp_path, base):
    (git_repo / "app.py").write_text("def add(a, b):\n    return a - b\n")
    outcome = await review.review(
        git_repo, settings=SETTINGS, run_root=tmp_path / "runs", lens_call=responder([]),
    )
    ledger.sync(runs=outcome.run_dir.parent, base=base)
    columns, data = ledger.stats(base=base)
    assert [dict(zip(columns, r, strict=True)) for r in data] == [{
        "lens": "qwen", "family": rows(base, "SELECT family FROM lens_runs")[0][0],
        "runs": 1, "candidates": 0, "verified": 0, "rejected": 0, "unresolved": 0,
        "pending": 0, "issues": 0, "issues_only_family": 0}]


def test_ledger_lives_under_the_state_root(monkeypatch, tmp_path):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "xdg"))
    assert ledger.db_path() == tmp_path / "xdg" / "glovesoff" / "findings.db"
    assert run.runs_root() == tmp_path / "xdg" / "glovesoff" / "runs"


def test_newer_schema_is_refused(base):
    path = ledger.db_path(base)
    base.mkdir(parents=True)
    conn = sqlite3.connect(path)
    conn.execute("PRAGMA user_version = 99")
    conn.close()
    with pytest.raises(ledger.LedgerError, match="newer"):
        ledger.connect(path)
