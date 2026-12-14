from glovesoff import costs
from glovesoff.transport import Usage


def usage(cost=None, prompt=None):
    return Usage(prompt_tokens=prompt, cost_usd=cost)


def test_an_empty_ledger_has_no_total():
    assert costs.Ledger().metered_total() is None


def test_metered_costs_sum():
    ledger = costs.Ledger()
    ledger.add(costs.RoleUsage("lens", "glm", "m", usage(0.01), "metered"))
    ledger.add(costs.RoleUsage("lens", "minimax", "m", usage(0.02), "metered"))
    assert ledger.metered_total() == 0.03


def test_the_proctor_and_challenger_are_counted_in_the_total():
    """A total that omits half the model calls is not honest accounting (§14)."""
    ledger = costs.Ledger()
    ledger.add(costs.RoleUsage("lens", "glm", "m", usage(0.01), "metered"))
    ledger.add(costs.RoleUsage("proctor", "p", "m", usage(0.05), "metered"))
    ledger.add(costs.RoleUsage("challenger", "c", "m", usage(0.04), "metered"))
    ledger.add(costs.RoleUsage("adjudicator", "a", "m", usage(0.02), "metered"))
    assert ledger.metered_total() == 0.12


def test_costs_are_broken_out_by_role():
    ledger = costs.Ledger()
    ledger.add(costs.RoleUsage("lens", "glm", "m", usage(0.01), "metered"))
    ledger.add(costs.RoleUsage("challenger", "c", "m", usage(0.04), "metered"))
    by_role = ledger.by_role()
    assert by_role["lens"] == 0.01
    assert by_role["challenger"] == 0.04


def test_an_unknown_cost_does_not_become_zero():
    ledger = costs.Ledger()
    ledger.add(costs.RoleUsage("lens", "glm", "m", usage(None), "metered"))
    assert ledger.metered_total() is None


def test_a_mix_of_known_and_unknown_reports_the_known_sum_as_partial():
    ledger = costs.Ledger()
    ledger.add(costs.RoleUsage("lens", "glm", "m", usage(0.01), "metered"))
    ledger.add(costs.RoleUsage("lens", "minimax", "m", usage(None), "metered"))
    assert ledger.metered_total() == 0.01
    assert ledger.has_unknown() is True


def test_subscription_seats_are_counted_separately():
    ledger = costs.Ledger()
    ledger.add(costs.RoleUsage("lens", "codex", "m", usage(None), "subscription"))
    assert ledger.subscription_seats() == 1
    assert ledger.metered_total() is None


def test_the_advisory_ceiling_is_checked_against_the_full_total():
    ledger = costs.Ledger()
    ledger.add(costs.RoleUsage("lens", "glm", "m", usage(3.0), "metered"))
    ledger.add(costs.RoleUsage("proctor", "p", "m", usage(3.0), "metered"))
    assert ledger.over_ceiling(5.0) is True
    assert ledger.over_ceiling(10.0) is False


def test_no_ceiling_is_never_exceeded():
    ledger = costs.Ledger()
    ledger.add(costs.RoleUsage("lens", "glm", "m", usage(99.0), "metered"))
    assert ledger.over_ceiling(None) is False


def test_unknown_money_renders_as_a_dash_not_zero():
    assert costs.format_money(None) == "—"
    assert costs.format_money(0.0) == "$0.0000"
