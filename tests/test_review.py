"""Discovery artifacts and failure semantics; host-verification supersedes machine grading."""

import json
import stat

import pytest

from glovesoff import provenance, registry, review, run, transport

FINDING = {
    "claim": "off-by-one", "failure_scenario": "n=0 reads index -1",
    "severity": "HIGH", "confidence": "high",
    "anchor": {"kind": "code", "file": "app.py", "start": 1, "end": 2},
}


def answer(seen, *, fail=None):
    async def call(*, model, messages, token_cap, **options):
        seen.append(model)
        if fail == "all" or model == fail:
            raise transport.TransportError("provider unavailable")
        return transport.RawResponse(
            text=json.dumps({"findings": [FINDING]}), reported_model=model,
            usage=transport.Usage(cost_usd=0.01),
        )
    return call


async def test_a_clean_tree_refuses_before_dispatch(git_repo, tmp_path):
    seen = []
    with pytest.raises(Exception, match="no changes"):
        await review.review(git_repo, settings={}, lens_call=answer(seen), run_root=tmp_path)
    assert seen == []


async def test_a_dirty_tree_records_private_candidates_and_no_grading(git_repo, tmp_path):
    (git_repo / "app.py").write_text("def add(a, b):\n    return a - b\n")
    seen = []
    outcome = await review.review(git_repo, settings={}, lens_call=answer(seen),
                                  run_root=tmp_path / "runs")
    assert len(seen) == len(registry.DEFAULT_LENSES)
    assert len(outcome.candidates) == len(seen)
    assert outcome.ledger.metered_total() == pytest.approx(0.01 * len(seen))
    assert run.is_complete(outcome.run_dir)
    assert provenance.check(outcome.run_dir)[0] == "current"
    payload = json.loads((outcome.run_dir / "report.json").read_text())
    assert payload["verification"] == "pending"
    assert not (outcome.run_dir / "grading.json").exists()
    assert (outcome.run_dir / "context.md").exists()
    assert stat.S_IMODE(outcome.run_dir.stat().st_mode) == 0o700
    for path in outcome.run_dir.iterdir():
        assert stat.S_IMODE(path.stat().st_mode) == 0o600, path
    (git_repo / "app.py").write_text("changed again\n")
    assert provenance.check(outcome.run_dir)[0] == "stale"
    assert json.loads((outcome.run_dir / "report.json").read_text()) == payload


async def test_partial_panel_failure_is_preserved_with_unknown_cost(git_repo, tmp_path):
    (git_repo / "app.py").write_text("changed\n")
    failed = registry.DEFAULT_LENSES[0].model
    outcome = await review.review(git_repo, settings={}, lens_call=answer([], fail=failed),
                                  run_root=tmp_path)
    payload = json.loads((outcome.run_dir / "report.json").read_text())
    assert len(payload["findings"]) == len(registry.DEFAULT_LENSES) - 1
    assert payload["panel"][0]["status"] == "failed"
    assert payload["panel"][0]["diagnostic"] == "provider unavailable"
    assert payload["cost"]["has_unknown"]
    assert "provider unavailable" in (outcome.run_dir / "report.md").read_text()


async def test_all_failed_is_not_a_clean_review(git_repo, tmp_path):
    (git_repo / "app.py").write_text("changed\n")
    with pytest.raises(run.RunError, match="every lens failed"):
        await review.review(git_repo, settings={}, lens_call=answer([], fail="all"),
                            run_root=tmp_path)


async def test_pr_requires_explicit_url_before_dispatch(git_repo, tmp_path):
    from glovesoff.snapshot import SnapshotError

    seen = []
    with pytest.raises(SnapshotError, match=r"PR review requires https://github\.com"):
        await review.review(git_repo, kind="pr", settings={}, lens_call=answer(seen),
                            run_root=tmp_path)
    assert seen == []
