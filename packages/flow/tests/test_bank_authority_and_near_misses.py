"""The payer's bank as a second authority (04 §1.1) and near-miss records (06 §5), end to end.

Gaps closed: a mandate revoked at the bank now reaches the layer; the bank's own limits refuse here before the payer
is asked; a decline for a mandate breach is told apart from an ordinary decline; and a payment that passed one
checkpoint and was stopped at a later one leaves a near_miss record.
"""

import random
from datetime import timedelta

import pytest

from gap_evidence.bundle import EvidenceBuilder, evaluator_digest
from gap_flow.flow import FlowError
from gap_flow.testing import LINES, inr, make_world
from gap_ledger.money import replay
from gap_verify import verify_bundle

# LINES total 16,500 INR; fake-b adds a flat 2,500 fee, so every test cart is 19,000 INR.


@pytest.fixture
def w(ledger, profile_conn):
    return make_world(ledger, profile_conn, evaluator_digest=evaluator_digest())


def near_misses(w, proposal_id=None):
    recs = w.flow.ledger.records("whl_1", "near_miss")
    return [r for r in recs if proposal_id is None or r["proposal_id"] == proposal_id]


def failing(p):
    return {c.rule_id for c in p.determination.failing_clauses}


def repeat_request(w, n="w1"):
    w.merchant.add_cart(f"weekly-{n}", LINES)
    return w.request(f"weekly-{n}", f"si:spk_repeat:{n}", spoke="spk_repeat")


# --- A1: a mandate revoked at the bank reaches the layer -----------------------------------------------

def test_a_mandate_revoked_at_the_bank_refuses_new_proposals_on_that_rail(w):
    w.flow.report_mandate("whl_1", "xx:upi", "mrc_shop", status="revoked")
    w.merchant.add_cart("cart-1", LINES)
    p = w.propose(w.request(rail_id="xx:upi"))
    assert p.determination.outcome == "refuse" and "sys.rail_mandate_inactive" in failing(p)
    assert w.merchant.place_calls == 0


def test_revocation_closes_the_rail_for_that_merchant_only_and_never_touches_the_payers_rules(w):
    w.flow.report_mandate("whl_1", "xx:upi", "mrc_other", status="revoked")
    w.merchant.add_cart("cart-1", LINES)
    assert w.propose(w.request(rail_id="xx:upi")).determination.outcome == "allow"
    assert w.flow.deployments["whl_1"].spokes["spk_grocery"].status == "active"


def test_a_revocation_that_lands_while_the_payer_is_deciding_stops_the_payment_at_authorisation(w):
    w.merchant.add_cart("cart-1", LINES)
    p = w.propose(w.request(rail_id="xx:upi"))
    assert p.determination.outcome == "allow"
    w.flow.report_mandate("whl_1", "xx:upi", "mrc_shop", status="revoked")
    out = w.approve(p)
    assert out.status == "refused" and w.merchant.place_calls == 0
    [nm] = near_misses(w, p.proposal_id)
    assert (nm["caught_at"], nm["caught_by"], nm["reasons"]) == ("authorisation", "layer", ["sys.rail_mandate_inactive"])
    assert nm["passed"] == ["evaluation", "payer_approval"]


def test_the_latest_report_wins_so_a_reinstated_mandate_reopens_the_rail(w):
    w.flow.report_mandate("whl_1", "xx:upi", "mrc_shop", status="revoked")
    w.flow.report_mandate("whl_1", "xx:upi", "mrc_shop", status="active")
    w.merchant.add_cart("cart-1", LINES)
    assert w.propose(w.request(rail_id="xx:upi")).determination.outcome == "allow"


def test_bad_reports_are_refused_and_nothing_is_recorded(w):
    with pytest.raises(FlowError, match="unknown rail"):
        w.flow.report_mandate("whl_1", "xx:nope", "mrc_shop", status="revoked")
    with pytest.raises(FlowError, match="unknown mandate status"):
        w.flow.report_mandate("whl_1", "xx:upi", "mrc_shop", status="paused")
    with pytest.raises(FlowError, match="must be Money"):
        w.flow.report_mandate("whl_1", "xx:upi", "mrc_shop", status="active", remaining=500)
    assert w.flow.ledger.records("whl_1", "rail_mandate") == []


# --- A2: the bank's own limits refuse here first --------------------------------------------------------

def test_over_the_banks_per_payment_limit_is_refused_before_the_payer_is_asked(w):
    w.flow.report_mandate("whl_1", "xx:upi", "mrc_shop", status="active", per_payment_max=inr(18999))
    w.merchant.add_cart("cart-1", LINES)
    p = w.propose(w.request(rail_id="xx:upi"))
    assert p.determination.outcome == "refuse" and failing(p) == {"sys.rail_mandate_per_payment"}


def test_within_the_banks_limits_the_payment_runs(w):
    w.flow.report_mandate("whl_1", "xx:upi", "mrc_shop", status="active", per_payment_max=inr(19000), remaining=inr(19000))
    w.merchant.add_cart("cart-1", LINES)
    out = w.approve(w.propose(w.request(rail_id="xx:upi")))
    assert out.status == "executed" and out.result.outcome == "success" and near_misses(w) == []


def test_the_mandate_facts_are_replayable_from_the_stored_input(w):
    from gap_core.canonical import canonical
    from gap_core.codec import decode
    from gap_core.evaluate import evaluate
    w.flow.report_mandate("whl_1", "xx:upi", "mrc_shop", status="active", remaining=inr(100))
    w.merchant.add_cart("cart-1", LINES)
    p = w.propose(w.request(rail_id="xx:upi"))
    rec = next(r for r in w.flow.ledger.records("whl_1", "determination") if r["determination_id"] == p.determination.determination_id)
    replayed = evaluate(decode(w.flow.profile.get(rec["input_ref"]))).to_record()
    assert canonical(replayed) == canonical({k: v for k, v in rec.items() if k not in ("chain", "signature", "input_hash", "input_ref")})
    assert "sys.rail_mandate_remaining" in {c["rule_id"] for c in rec["failing_clauses"]}


# --- A3: a decline for a mandate breach is its own signal ------------------------------------------------

def test_a_bank_decline_for_a_mandate_breach_is_recorded_as_a_near_miss_and_the_room_is_released(w):
    w.merchant.add_cart("cart-1", LINES)
    w.merchant.script = ["decline:mandate_limit_exceeded"]
    p = w.propose(w.request(rail_id="xx:upi"))
    out = w.approve(p)
    assert out.status == "executed" and out.result.outcome == "failure" and out.result.decline_code == "mandate_limit_exceeded"
    det2 = out.events[-1].determination_id
    assert replay(w.flow.ledger, "whl_1").payments[det2].held == 0
    [att] = [a for a in w.flow.ledger.records("whl_1", "execution_attempt") if a["determination_id"] == det2]
    assert att["decline_code"] == "mandate_limit_exceeded"
    [nm] = near_misses(w, p.proposal_id)
    assert (nm["caught_at"], nm["caught_by"], nm["reasons"]) == ("rail", "rail", ["mandate_limit_exceeded"])
    assert nm["passed"] == ["evaluation", "payer_approval", "authorisation"]
    rep = w.flow.mandate("whl_1", "xx:upi", "mrc_shop")
    assert (rep["status"], rep["source"]) == ("active", "rail_decline")


def test_a_decline_that_reveals_a_revoked_mandate_closes_the_rail_for_the_next_proposal(w):
    w.merchant.add_cart("cart-1", LINES)
    w.merchant.script = ["decline:mandate_revoked"]
    w.approve(w.propose(w.request(rail_id="xx:upi")))
    assert w.flow.mandate("whl_1", "xx:upi", "mrc_shop")["status"] == "revoked"
    w.clock.advance(timedelta(minutes=11))  # past the duplicate window
    w.merchant.add_cart("cart-2", LINES)
    p2 = w.propose(w.request("cart-2", "i-2", rail_id="xx:upi"))
    assert "sys.rail_mandate_inactive" in failing(p2)


def test_an_ordinary_decline_is_not_a_near_miss(w):
    w.merchant.add_cart("cart-1", LINES)
    w.merchant.script = ["decline"]
    out = w.approve(w.propose(w.request(rail_id="xx:upi")))
    assert out.result.outcome == "failure" and out.result.decline_code is None
    assert near_misses(w) == [] and w.flow.ledger.records("whl_1", "rail_mandate") == []


# --- B1: near misses and observe -------------------------------------------------------------------------

def test_a_price_change_after_approval_is_a_near_miss(w):
    w.merchant.add_cart("cart-1", LINES)
    p = w.propose(w.request())
    w.merchant.set_price("cart-1", "item_milk", inr(6100))
    w.approve(p)
    [nm] = near_misses(w, p.proposal_id)
    assert nm["caught_at"] == "authorisation" and nm["reasons"] == ["sys.drift"] and w.merchant.place_calls == 0


def test_a_payer_cancelling_a_silent_repeat_during_its_notice_is_a_near_miss(w):
    p = w.propose(repeat_request(w))
    assert p.status == "notice"
    w.decline(p)
    [nm] = near_misses(w, p.proposal_id)
    assert (nm["caught_at"], nm["caught_by"], nm["passed"]) == ("notice", "payer", ["evaluation"])


def test_declining_an_ordinary_proposal_is_not_a_near_miss(w):
    w.merchant.add_cart("cart-1", LINES)
    w.decline(w.propose(w.request()))
    assert near_misses(w) == []


def test_observed_decisions_and_near_misses_reach_the_review_queue(w):
    from dataclasses import replace
    from gap_core.facts import Fact
    from gap_core.testing import rule
    dep = w.flow.deployments["whl_1"]
    obs = rule("obs_new_destination", "conditions", "operator", when={"fact": "destination.is_new", "op": "eq", "value": True},
               effect="observe")
    dep.ctx["tier0_rules"] = (obs,)
    w.merchant.add_cart("cart-1", LINES)
    p = w.propose(replace(w.request(), facts=w.request().facts + (Fact("destination.is_new", True, "host", True, "injected"),)))
    assert p.determination.outcome == "allow" and p.determination.observations == ("obs_new_destination",)
    assert w.approve(p).status == "executed"  # observe never blocks
    q = w.flow.review_queue("whl_1")
    assert {r["determination_id"] for r in q["observed"]} >= {p.determination.determination_id}
    assert q["near_misses"] == []


def test_near_misses_sit_on_the_signed_chain_and_in_the_payers_bundle_but_not_the_operators(w):
    w.merchant.add_cart("cart-1", LINES)
    w.merchant.script = ["decline:mandate_limit_exceeded"]
    p = w.propose(w.request(rail_id="xx:upi"))
    w.approve(p)
    assert w.flow.ledger.verify_integrity(w.flow.keylog.public_keys()).ok
    b = EvidenceBuilder(w.flow.ledger, w.flow.keylog, w.flow.profile, w.clock, random.Random(5))
    payer = b.build("whl_1", p.proposal_id, role="payer", requester_ref="pyr_1")
    assert any(r["record_type"] == "near_miss" for r in payer["records"])
    r = verify_bundle(payer, w.host.public_jwk, evaluator=evaluator_digest())
    assert r["ok"], r["problems"]
    operator = b.build("whl_1", p.proposal_id, role="operator", requester_ref="opr_1")
    assert not any(r["record_type"] == "near_miss" for r in operator["records"])


# --- a decline can only tighten (security review, 30 Nov 2026) -------------------------------------------

from gap_flow.flow import tightened_by_decline  # noqa: E402


def _rep(status, per=None, rem=None):
    r = {"status": status}
    if per is not None:
        r["per_payment_max"] = inr(per).to_json()
    if rem is not None:
        r["remaining"] = inr(rem).to_json()
    return r


@pytest.mark.parametrize("prev_status", ["revoked", "suspended", "expired"])
def test_a_limit_decline_never_reopens_a_closed_mandate(prev_status):
    out = tightened_by_decline(_rep(prev_status), "mandate_limit_exceeded", inr(19000))
    assert out["status"] == prev_status


def test_a_limit_decline_keeps_the_banks_limits_and_lowers_the_room_below_the_attempt():
    out = tightened_by_decline(_rep("active", per=50000, rem=40000), "mandate_limit_exceeded", inr(19000))
    assert out == {"status": "active", "per_payment_max": inr(50000), "remaining": inr(18999)}


def test_a_limit_decline_never_raises_a_lower_room():
    out = tightened_by_decline(_rep("active", rem=100), "mandate_limit_exceeded", inr(19000))
    assert out["remaining"] == inr(100)


def test_a_revoke_decline_keeps_the_limits_it_does_not_know_about():
    out = tightened_by_decline(_rep("active", per=50000), "mandate_revoked", inr(19000))
    assert out == {"status": "revoked", "per_payment_max": inr(50000), "remaining": None}


def test_after_a_limit_decline_the_same_payment_is_refused_here_first(w):
    w.flow.report_mandate("whl_1", "xx:upi", "mrc_shop", status="active", per_payment_max=inr(50000))
    w.merchant.add_cart("cart-1", LINES)
    w.merchant.script = ["decline:mandate_limit_exceeded"]
    w.approve(w.propose(w.request(rail_id="xx:upi")))
    rep = w.flow.mandate("whl_1", "xx:upi", "mrc_shop")
    assert rep["per_payment_max"] == inr(50000).to_json() and rep["remaining"] == inr(18999).to_json()
    w.clock.advance(timedelta(minutes=11))
    w.merchant.add_cart("cart-2", LINES)
    p2 = w.propose(w.request("cart-2", "i-2", rail_id="xx:upi"))
    assert failing(p2) == {"sys.rail_mandate_remaining"} and w.merchant.place_calls == 1
