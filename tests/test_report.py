"""Report invariants: evidence ownership, singleton retention, costs and coverage."""

import json

from glovesoff import costs, findings, report, run
from glovesoff.transport import Usage


def candidate(claim="one", severity="HIGH", family="glm"):
    return findings.Candidate(
        claim=claim, severity=severity, confidence="low", failure_scenario="n=0 crashes",
        anchor=findings.Anchor(kind="code", file="app.py", start=2, end=3),
        lens=family, family=family, model=family + "-reviewer",
    )


def payload(candidates=(), *, unknown=False, ceiling=None, authors=frozenset(), omitted=()):
    led = costs.Ledger()
    led.add(costs.RoleUsage("lens", "glm", "glm-reviewer",
                           Usage(cost_usd=None if unknown else 0.25)))
    results = [run.LensResult(lens="glm", family="glm", stance="adversarial",
                             model="glm-reviewer", assurance="asserted",
                             candidates=tuple(candidates), usage=Usage(), status="completed",
                             usable=True)]
    return report.build(candidates, results=results, ledger=led, authors=authors,
                        omitted=omitted, ceiling=ceiling)


def test_singleton_severity_precedes_repeated_lower_impact_claims():
    repeated = [candidate("repeated", "MEDIUM", family) for family in ("glm", "minimax")]
    data = payload([*repeated, candidate("singleton", "CRITICAL", "deepseek")])
    assert [f["claim"] for f in data["findings"]] == ["singleton", "repeated", "repeated"]
    assert all(f["verification"] == "pending" for f in data["findings"])
    assert all("tier" not in f and "lane" not in f for f in data["findings"])


def test_json_and_markdown_keep_the_candidate_and_origin():
    data = payload([candidate()])
    assert data["outcome"] == "complete" and data["coverage"]["usable"] == 1
    assert json.loads(report.render_json(data)) == data
    text = report.render_markdown(data)
    assert "app.py:2-3" in text
    assert "glm-reviewer" in text
    assert "n=0 crashes" in text
    assert "pending" in text
    assert data["verifier"] == "invoking_host"


def test_unknown_cost_keeps_the_ceiling_unconfirmed():
    data = payload(unknown=True, ceiling=1)
    assert data["cost"]["metered_total"] is None
    assert data["cost"]["over_ceiling"] is None
    assert "UNCONFIRMED" in report.render_markdown(data)


def test_exceeding_the_ceiling_is_visible():
    data = payload(ceiling=0.1)
    assert data["cost"]["over_ceiling"] is True
    assert "OVER" in report.render_markdown(data)


def test_omissions_and_authorship_are_explicit():
    data = payload(authors=frozenset({"openai"}), omitted=["large.py"])
    assert data["excluded_families"] == ["openai"]
    assert data["authorship_known"]
    assert "large.py" in report.render_markdown(data)
    assert not payload()["authorship_known"]


def test_an_empty_panel_answer_is_not_a_correctness_verdict():
    data = payload()
    assert data["findings"] == []
    assert data["verification"] == "pending"
    assert "does not establish" in report.render_markdown(data)
