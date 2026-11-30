"""A mandate rail that binds no amount (e.g. Open Banking VRP), end to end (04 §1.2).

The approved amount travels to the adapter as a ceiling on every placement. An adapter that honours it cannot charge
more than was authorised, even if the merchant's total moves after Stage 2; that refusal is a near miss. Silence on
such a rail is allowed only through an adapter that declares the guarantee.
"""

from dataclasses import replace

import pytest

from gap_adapters.interface import CEILING_DECLINE
from gap_core.authority import RailProfile
from gap_evidence.bundle import evaluator_digest
from gap_flow.testing import LINES, make_world
from gap_ledger.money import replay

VRP = RailProfile("xx:vrp", "human_at_setup", "not_bound", ("explicit_tap", "silent_with_notice"))


def world(ledger, profile_conn, honours):
    w = make_world(ledger, profile_conn, evaluator_digest=evaluator_digest())
    w.merchant.honours_ceiling = honours
    base = w.merchant.describe
    w.merchant.describe = lambda: replace(base(), rails_offered=base().rails_offered + ("xx:vrp",))
    dep = w.flow.deployments["whl_1"]
    dep.ctx["rails"] = {**dep.ctx["rails"], "xx:vrp": VRP}
    rep = dep.spokes["spk_repeat"]
    dep.spokes["spk_repeat"] = replace(rep, instruction=replace(rep.instruction, rail_id="xx:vrp"))
    return w


@pytest.fixture
def honouring(ledger, profile_conn):
    return world(ledger, profile_conn, True)


@pytest.fixture
def plain(ledger, profile_conn):
    return world(ledger, profile_conn, False)


def repeat_request(w, n="w1"):
    w.merchant.add_cart(f"weekly-{n}", LINES)
    return w.request(f"weekly-{n}", f"si:spk_repeat:{n}", spoke="spk_repeat")


def test_without_the_guarantee_a_weekly_repeat_on_vrp_asks_for_a_tap(plain):
    p = plain.propose(repeat_request(plain))
    assert p.status == "awaiting_approval" and p.determination.approval_mode_set_by == "rail:xx:vrp:unbound_mandate"


def test_with_the_guarantee_the_repeat_may_run_silently(honouring):
    assert honouring.propose(repeat_request(honouring)).status == "notice"


def test_the_held_amount_is_passed_as_the_ceiling_and_written_on_the_attempt(honouring):
    honouring.merchant.add_cart("cart-1", LINES)
    out = honouring.approve(honouring.propose(honouring.request(rail_id="xx:vrp")))
    assert out.status == "executed" and out.result.outcome == "success"
    att = honouring.flow.ledger.records("whl_1", "execution_attempt")[-1]
    from gap_flow.testing import inr
    assert att["amount_ceiling"] == inr(19000).to_json()


def test_a_charge_that_moves_after_stage_two_is_refused_at_placement_as_a_near_miss(honouring):
    w = honouring
    w.merchant.add_cart("cart-1", LINES)
    w.merchant.script = ["overcharge:700"]  # the merchant would charge more than the payer approved
    p = w.propose(w.request(rail_id="xx:vrp"))
    out = w.approve(p)
    assert out.result.outcome == "failure" and out.result.decline_code == CEILING_DECLINE
    assert w.merchant.orders_for_cart("cart-1") == []
    assert replay(w.flow.ledger, "whl_1").payments[out.events[-1].determination_id].held == 0
    [nm] = [r for r in w.flow.ledger.records("whl_1", "near_miss") if r["proposal_id"] == p.proposal_id]
    assert (nm["caught_at"], nm["caught_by"], nm["reasons"]) == ("placement", "adapter", [CEILING_DECLINE])


def test_without_the_guarantee_the_overcharge_still_lands_and_reconciliation_catches_it(plain):
    w = plain
    w.merchant.add_cart("cart-1", LINES)
    w.merchant.script = ["overcharge:700"]
    out = w.approve(w.propose(w.request(rail_id="xx:vrp")))
    w.pay_bank(out.result)
    w.flow.tick(sweep=True)
    kinds = {r["kind"] for r in w.flow.ledger.records("whl_1", "finding") if r["status"] == "open"}
    assert "overcapture" in kinds


def test_an_adapter_that_claims_the_guarantee_and_breaks_it_is_caught_once_then_loses_silence(honouring):
    """The flag is the integration's own claim. If it lies, one silent overcharge can land; reconciliation opens an
    overcapture straight after, and an open overcapture forces taps on that spoke (05 §5). Narrowed, not closed."""
    from datetime import timedelta
    w = honouring
    real_place = w.merchant.place
    w.merchant.place = lambda *a, amount_ceiling=None, **kw: real_place(*a, amount_ceiling=None, **kw)  # ignores it
    w.merchant.script = ["overcharge:2500"]  # past the silent repeat's ceiling: 19,000 + 10% tolerance = 20,900
    p = w.propose(repeat_request(w))
    assert p.status == "notice"
    w.flow.notice_delivered(p.proposal_id)
    w.clock.advance(timedelta(minutes=6))
    w.flow.tick()
    assert p.status == "executed" and p.result.charged.amount_minor == 21500  # the breach happened
    w.pay_bank(p.result)
    w.flow.tick(sweep=True)
    assert w.flow.recon.open_tap_findings_by_spoke("whl_1").get("spk_repeat") == 1
    w.clock.advance(timedelta(minutes=11))
    assert w.propose(repeat_request(w, "w2")).status == "awaiting_approval"  # no more silence on that spoke
