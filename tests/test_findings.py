import json

import pytest

from glovesoff import findings


def payload(*items):
    return json.dumps({"findings": list(items)})


CODE = {
    "claim": "off-by-one in the loop bound",
    "failure_scenario": "with n=0 the loop reads index -1",
    "severity": "HIGH",
    "confidence": "high",
    "anchor": {"kind": "code", "file": "app.py", "start": 10, "end": 12},
}


def test_a_code_anchored_finding_parses():
    got = findings.parse_candidates(payload(CODE))
    assert len(got) == 1
    assert got[0].anchor.kind == "code"
    assert got[0].anchor.file == "app.py"
    assert got[0].severity == "HIGH"


def test_a_global_anchor_needs_no_file():
    item = {**CODE, "anchor": {"kind": "global"}}
    assert findings.parse_candidates(payload(item))[0].anchor.kind == "global"


def test_a_plan_anchor_carries_its_section():
    item = {**CODE, "anchor": {"kind": "plan", "plan_section": "Task 4"}}
    assert findings.parse_candidates(payload(item))[0].anchor.plan_section == "Task 4"


def test_a_deleted_side_diff_anchor_parses():
    item = {**CODE, "anchor": {"kind": "diff", "diff_side": "deleted",
                               "file": "old.py", "start": 3, "end": 3}}
    assert findings.parse_candidates(payload(item))[0].anchor.diff_side == "deleted"


def test_an_empty_findings_list_is_valid():
    assert findings.parse_candidates(json.dumps({"findings": []})) == []


def test_prose_that_is_not_json_is_a_parse_failure():
    with pytest.raises(findings.FindingsError):
        findings.parse_candidates("I reviewed the code and it looks fine to me.")


def test_json_missing_the_findings_key_is_a_parse_failure():
    with pytest.raises(findings.FindingsError):
        findings.parse_candidates(json.dumps({"results": []}))


def test_a_finding_missing_a_required_field_is_a_parse_failure():
    incomplete = {k: v for k, v in CODE.items() if k != "failure_scenario"}
    with pytest.raises(findings.FindingsError):
        findings.parse_candidates(payload(incomplete))


def test_an_unknown_anchor_kind_is_a_parse_failure():
    with pytest.raises(findings.FindingsError):
        findings.parse_candidates(payload({**CODE, "anchor": {"kind": "vibes"}}))


def test_json_wrapped_in_a_fenced_block_still_parses():
    fenced = "Here is my review:\n```json\n" + payload(CODE) + "\n```\n"
    assert len(findings.parse_candidates(fenced)) == 1


# --- strict validation: these are refusals, not coercions -----------------------------


def test_a_code_anchor_without_a_file_is_refused():
    """A None:None-None anchor reaches the proctor as an unusable claim."""
    item = {**CODE, "anchor": {"kind": "code", "start": 1, "end": 2}}
    with pytest.raises(findings.FindingsError):
        findings.parse_candidates(payload(item))


def test_a_code_anchor_without_a_range_is_refused():
    item = {**CODE, "anchor": {"kind": "code", "file": "app.py"}}
    with pytest.raises(findings.FindingsError):
        findings.parse_candidates(payload(item))


def test_a_reversed_line_range_is_refused():
    item = {**CODE, "anchor": {"kind": "code", "file": "app.py", "start": 40, "end": 2}}
    with pytest.raises(findings.FindingsError):
        findings.parse_candidates(payload(item))


def test_a_non_positive_line_number_is_refused():
    item = {**CODE, "anchor": {"kind": "code", "file": "app.py", "start": 0, "end": 2}}
    with pytest.raises(findings.FindingsError):
        findings.parse_candidates(payload(item))


def test_an_unknown_severity_is_refused():
    with pytest.raises(findings.FindingsError):
        findings.parse_candidates(payload({**CODE, "severity": "SPICY"}))


def test_an_unknown_confidence_is_refused():
    with pytest.raises(findings.FindingsError):
        findings.parse_candidates(payload({**CODE, "confidence": "vibes"}))


def test_a_non_string_claim_is_refused_not_coerced():
    with pytest.raises(findings.FindingsError):
        findings.parse_candidates(payload({**CODE, "claim": {"nested": "object"}}))


def test_an_empty_claim_is_refused():
    with pytest.raises(findings.FindingsError):
        findings.parse_candidates(payload({**CODE, "claim": "   "}))


def test_a_plan_anchor_without_a_section_is_refused():
    item = {**CODE, "anchor": {"kind": "plan"}}
    with pytest.raises(findings.FindingsError):
        findings.parse_candidates(payload(item))


def test_a_diff_anchor_with_an_invalid_side_is_refused():
    item = {**CODE, "anchor": {"kind": "diff", "diff_side": "sideways",
                               "file": "a.py", "start": 1, "end": 1}}
    with pytest.raises(findings.FindingsError):
        findings.parse_candidates(payload(item))


# --- claim identity -------------------------------------------------------------------


def test_the_claim_id_is_stable_for_the_same_claim_and_anchor():
    a = findings.parse_candidates(payload(CODE))[0]
    b = findings.parse_candidates(payload(CODE))[0]
    assert findings.claim_id_for(a) == findings.claim_id_for(b)


def test_the_claim_id_differs_when_the_anchor_moves():
    a = findings.parse_candidates(payload(CODE))[0]
    moved = {**CODE, "anchor": {**CODE["anchor"], "start": 40, "end": 42}}
    b = findings.parse_candidates(payload(moved))[0]
    assert findings.claim_id_for(a) != findings.claim_id_for(b)


def test_a_candidate_defaults_to_asserted_and_may_not_corroborate():
    """Assurance must be stamped by the orchestrator; the default must be the safe one."""
    got = findings.parse_candidates(payload(CODE))[0]
    assert got.assurance == "asserted"
    assert not hasattr(got, "tier")
