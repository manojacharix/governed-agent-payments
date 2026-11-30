# SPDX-License-Identifier: Apache-2.0
"""The rail's own mandate held at the payer's bank (04 §1.1) and the observe effect (02 §2)."""

from dataclasses import replace

import pytest

from gap_core.evaluate import evaluate, mandate_fact
from gap_core.facts import Fact
from gap_core.testing import body, repeat_spoke, rule, scenario, xts

# body() totals 19,500 XTS: 2 x 6,000 + 4,500 + a 3,000 delivery fee


def ids(det):
    return {c.rule_id for c in det.failing_clauses}


def with_facts(inp, *facts):
    fs = inp.facts
    for f in facts:
        fs = fs.with_fact(f)
    return replace(inp, facts=fs)


def mandate(rail_id, field, value, verified=False):
    return Fact(mandate_fact(rail_id, field), value, "rail", verified, "capturer_signed")


# --- the bank's copy of the payer's limits -------------------------------------------------------

def test_no_mandate_report_changes_nothing():
    assert evaluate(scenario()).outcome == "allow"


def test_an_active_mandate_with_room_allows():
    inp = with_facts(scenario(), mandate("xx:pin", "status", "active"), mandate("xx:pin", "per_payment_max", xts(50000)),
                     mandate("xx:pin", "remaining", xts(19500)))
    assert evaluate(inp).outcome == "allow"


@pytest.mark.parametrize("status", ["revoked", "suspended", "expired", "something_new"])
def test_a_mandate_the_bank_no_longer_honours_refuses_before_the_payer_is_asked(status):
    det = evaluate(with_facts(scenario(), mandate("xx:pin", "status", status)))
    clause = next(c for c in det.failing_clauses if c.rule_id == "sys.rail_mandate_inactive")
    assert det.outcome == "refuse" and clause.author == "system" and not clause.overridable


def test_over_the_banks_per_payment_limit_refuses():
    det = evaluate(with_facts(scenario(), mandate("xx:pin", "per_payment_max", xts(19499))))
    assert det.outcome == "refuse" and ids(det) == {"sys.rail_mandate_per_payment"}


def test_over_what_is_left_in_the_banks_period_refuses():
    det = evaluate(with_facts(scenario(), mandate("xx:pin", "remaining", xts(10000))))
    assert det.outcome == "refuse" and ids(det) == {"sys.rail_mandate_remaining"}


def test_a_limit_in_another_currency_or_of_the_wrong_type_blocks():
    from gap_core.money import Money
    assert evaluate(with_facts(scenario(), mandate("xx:pin", "per_payment_max", Money(10**9, "GBP")))).outcome == "refuse"
    assert evaluate(with_facts(scenario(), mandate("xx:pin", "remaining", 10**9))).outcome == "refuse"


def test_an_unverified_report_still_blocks_because_blocking_needs_no_verification():
    assert evaluate(with_facts(scenario(), mandate("xx:pin", "status", "revoked", verified=False))).outcome == "refuse"


def test_a_mandate_on_another_rail_does_not_touch_this_one():
    det = evaluate(with_facts(scenario(), mandate("xx:wallet", "status", "revoked")))
    assert det.outcome == "allow" and det.rail_id == "xx:pin"


def test_a_silent_repeat_is_checked_at_its_worst_case_not_its_total():
    # worst case = 19,500 + 10% tolerance = 21,450: a bank limit of 20,000 fits the total but not the worst case
    spoke = repeat_spoke()
    inp = scenario(spoke=spoke, spoke_id=spoke.spoke_id, caller_id="clr_scheduler",
                   caller=replace(scenario().caller, caller_id="clr_scheduler", assurance="key_bound"))
    assert evaluate(inp).approval_mode == "silent_with_notice"
    det = evaluate(with_facts(inp, mandate("xx:wallet", "per_payment_max", xts(20000))))
    assert det.outcome == "refuse" and "sys.rail_mandate_per_payment" in ids(det)


def test_a_payer_override_cannot_clear_the_banks_refusal():
    from gap_core.evaluate import can_override
    det = evaluate(with_facts(scenario(), mandate("xx:pin", "per_payment_max", xts(100))))
    assert not can_override(det, ids(det))


# --- observe: proceed, but flag for review --------------------------------------------------------

def observe_rule(value=True):
    return rule("obs_new_destination", "conditions", when={"fact": "destination.is_new", "op": "eq", "value": value}, effect="observe")


def test_observe_fires_without_changing_the_outcome_or_the_approval_mode():
    inp = scenario(tier0_rules=(observe_rule(),))
    base = evaluate(scenario())
    det = evaluate(with_facts(inp, Fact("destination.is_new", True, "host", True, "injected")))
    assert det.outcome == base.outcome == "allow" and det.approval_mode == base.approval_mode
    assert det.observations == ("obs_new_destination",)
    assert det.to_record()["observations"] == ["obs_new_destination"]


def test_no_observation_leaves_the_record_unchanged():
    det = evaluate(scenario(tier0_rules=(observe_rule(),)))  # the fact is absent: the condition does not hold
    assert det.observations == () and "observations" not in det.to_record()


def test_an_unverified_fact_can_still_raise_an_observation():
    inp = scenario(tier0_rules=(observe_rule(),))
    det = evaluate(with_facts(inp, Fact("destination.is_new", True, "agent", False, "injected")))
    assert det.observations == ("obs_new_destination",)


def test_observe_is_recorded_even_on_a_refusal_and_never_softens_it():
    inp = scenario(tier0_rules=(observe_rule(),), body=body(agent_confidence=100))
    det = evaluate(with_facts(inp, Fact("destination.is_new", True, "host", True, "injected"),
                              Fact(mandate_fact("xx:pin", "status"), "revoked", "rail", False, "capturer_signed")))
    assert det.outcome == "refuse" and det.observations == ("obs_new_destination",)
