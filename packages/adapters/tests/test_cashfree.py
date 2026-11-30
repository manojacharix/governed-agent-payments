"""The Cashfree sandbox adapter (plan/cashfree_sandbox_adapter.md).

Every test here runs against FakeCashfree, a stand-in that replays the behaviour verified in the sandbox on
30 Nov 2026, so CI and contributors need no keys. One test talks to the real sandbox; it runs only when
GAP_CASHFREE_SANDBOX=1 and a .env with sandbox keys exists, because it creates a test payment.
"""

import os
import random
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from gap_adapters.cashfree import IST, CashfreeMandateMerchant, SANDBOX_HOST
from gap_adapters.execute import Authorisation, Executor
from gap_adapters.interface import CEILING_DECLINE, OUTCOMES, MerchantError, MerchantTimeout
from gap_core.authority import RailProfile
from gap_core.clock import FixedClock
from gap_core.evaluate import evaluate
from gap_core.money import Money
from gap_core.proposal import CartLine, Fee
from gap_core.testing import WHEEL, body, scenario
from gap_keys.local import LocalSigner

T0 = datetime(2026, 11, 30, 8, 0, tzinfo=timezone.utc)
ID, SECRET = "TEST_CLIENT_ID_123", "cfsk_ma_test_SECRET_456"
LINES = (CartLine("item_milk", 2, Money(3000, "INR")), CartLine("item_bread", 1, Money(2500, "INR")))  # 85 INR
AUTOPAY = RailProfile("in:upi_autopay", "human_at_setup", "not_bound", ("explicit_tap", "silent_with_notice"))


class FakeCashfree:
    """Replays the sandbox: one ACTIVE subscription with a max amount; CHARGE creates an INITIALIZED payment."""

    def __init__(self, max_rupees=100):
        self.max_rupees, self.payments, self.calls, self.fail_next = max_rupees, [], [], None

    def __call__(self, method, url, headers, body, timeout):
        self.calls.append((method, url, dict(headers), body))
        if self.fail_next:
            kind, self.fail_next = self.fail_next, None
            if kind == "timeout":
                raise TimeoutError()
            return 400, {"code": "request_failed", "message": f"bad request for {headers['x-client-secret']}"}
        if method == "POST" and url.endswith("/subscriptions/pay"):
            if body["payment_amount"] > self.max_rupees:
                return 400, {"code": "api_request_failed", "type": "invalid_request_error",
                             "message": "Cannot charge more than Max Amount of the Subscription"}
            p = {"payment_id": body["payment_id"], "payment_type": "CHARGE", "payment_status": "INITIALIZED",
                 "payment_amount": body["payment_amount"], "payment_schedule_date": body["payment_schedule_date"]}
            self.payments.append(p)
            return 200, dict(p)
        if method == "GET" and url.endswith("/payments"):
            return 200, [{"payment_id": "auth-1", "payment_type": "AUTH", "payment_status": "SUCCESS", "payment_amount": 1}] + [dict(p) for p in self.payments]
        return 404, {"code": "not_found"}

    def settle(self, status="SUCCESS"):
        for p in self.payments:
            p["payment_status"] = status


@pytest.fixture
def cf():
    return FakeCashfree()


def adapter(cf, **kw):
    m = CashfreeMandateMerchant(ID, SECRET, "gap-test-001", FixedClock(T0), transport=cf, **kw)
    m.add_cart("cart-1", LINES, (Fee("delivery", Money(1500, "INR")),))  # 100 INR in all
    return m


# --- safety -----------------------------------------------------------------------------------------------

def test_it_refuses_anything_but_the_sandbox_host(cf):
    with pytest.raises(ValueError, match="sandbox"):
        adapter(cf, base_url="https://api.cashfree.com/pg")


def test_credentials_never_appear_in_repr_or_errors(cf):
    m = adapter(cf)
    assert SECRET not in repr(m) and ID not in repr(m)
    cf.fail_next = "error"
    with pytest.raises(MerchantError) as e:
        m.place("cart-1", "in:upi_autopay", "k-1", "dst_home")
    assert SECRET not in str(e.value) and "HTTP_400" in str(e.value)


def test_credentials_travel_only_as_headers(cf):
    adapter(cf).place("cart-1", "in:upi_autopay", "k-1", "dst_home")
    for method, url, headers, body in cf.calls:
        assert SECRET not in url and SECRET not in repr(body) and headers["x-client-secret"] == SECRET


# --- the adapter contract -------------------------------------------------------------------------------------

def test_describe(cf):
    info = adapter(cf).describe()
    assert info.rails_offered == ("in:upi_autopay",) and info.honours_amount_ceiling and info.honours_idempotency
    assert all(o in OUTCOMES for o in info.outcomes.values()) and set(info.outcomes.values()) >= {"success", "failure", "unknown"}
    assert not info.history_coverage.complete  # never proof of absence


def test_cart_total_adds_up_and_hash_is_stable(cf):
    m = adapter(cf)
    v = m.get_cart("cart-1")
    assert v.total == Money(10000, "INR") and v.merchant_cart_hash == m.get_cart("cart-1").merchant_cart_hash


def test_a_charge_is_for_exactly_the_cart_total_and_scheduled_ahead(cf):
    res = adapter(cf).place("cart-1", "in:upi_autopay", "k-1", "dst_home")
    assert res.status == "INITIALIZED" and res.decline_code is None
    _, _, _, sent = cf.calls[-1]
    assert sent["payment_type"] == "CHARGE" and sent["payment_amount"] == 100.0 and sent["subscription_id"] == "gap-test-001"
    when = datetime.fromisoformat(sent["payment_schedule_date"])
    assert when.utcoffset() == IST.utcoffset(None) and when - T0 == timedelta(hours=26)


def test_a_scheduled_debit_is_unknown_until_cashfree_settles_it(cf):
    m = adapter(cf)
    res = m.place("cart-1", "in:upi_autopay", "k-1", "dst_home")
    assert m.describe().outcomes[res.status] == "unknown"
    o = m.get_order(res.merchant_order_ref)
    assert o.charged is None and o.cart_ref == "cart-1"
    cf.settle("SUCCESS")
    o = m.get_order(res.merchant_order_ref)
    assert m.describe().outcomes[o.status] == "success" and o.charged == Money(10000, "INR")


def test_the_same_key_never_creates_a_second_payment(cf):
    m = adapter(cf)
    a = m.place("cart-1", "in:upi_autopay", "k-1", "dst_home")
    b = m.place("cart-1", "in:upi_autopay", "k-1", "dst_home")
    assert a.merchant_order_ref == b.merchant_order_ref and len(cf.payments) == 1


def test_an_unknown_rail_is_an_error(cf):
    with pytest.raises(MerchantError, match="RAIL_NOT_OFFERED"):
        adapter(cf).place("cart-1", "in:upi_intent", "k-1", "dst_home")


def test_a_timeout_is_a_timeout_not_a_failure(cf):
    m = adapter(cf)
    cf.fail_next = "timeout"
    with pytest.raises(MerchantTimeout):
        m.place("cart-1", "in:upi_autopay", "k-1", "dst_home")


# --- the ceiling and the mandate's own limit -----------------------------------------------------------------

def test_above_the_ceiling_nothing_is_sent_to_cashfree(cf):
    m = adapter(cf)
    res = m.place("cart-1", "in:upi_autopay", "k-1", "dst_home", amount_ceiling=Money(9999, "INR"))
    assert res.decline_code == CEILING_DECLINE and not any(c[0] == "POST" for c in cf.calls)


def test_at_the_ceiling_the_charge_goes_through(cf):
    res = adapter(cf).place("cart-1", "in:upi_autopay", "k-1", "dst_home", amount_ceiling=Money(10000, "INR"))
    assert res.decline_code is None and len(cf.payments) == 1


def test_over_the_mandates_max_amount_is_a_mandate_decline(cf):
    m = adapter(cf)
    m.add_cart("cart-big", LINES * 2, (Fee("delivery", Money(1500, "INR")),))  # 185 INR, mandate max 100
    res = m.place("cart-big", "in:upi_autopay", "k-2", "dst_home")
    assert res.decline_code == "mandate_limit_exceeded" and cf.payments == []


# --- through the executor -----------------------------------------------------------------------------------

def test_through_the_executor_a_scheduled_debit_stays_held_for_reconciliation(cf, ledger):
    b = body("INR", rail_id="in:upi_autopay")
    rails = {"in:upi_autopay": AUTOPAY}
    first = evaluate(scenario("INR", body=b, rails=rails))
    det = evaluate(scenario("INR", body=b, rails=rails, stage="authorisation", authorised_presented_hash=first.presented_hash))
    ex = Executor(ledger, LocalSigner.generate("key_host"), FixedClock(T0), random.Random(3))
    m = adapter(cf)
    res = ex.execute(WHEEL, det, "cart-1", "dst_home", AUTOPAY, m, Authorisation("payer_approval"), ceiling=Money(10000, "INR"))
    assert res.outcome == "unknown" and res.needs_reconciliation
    assert res.attempts[-1]["amount_ceiling"] == Money(10000, "INR").to_json() and len(cf.payments) == 1


# --- the real sandbox (opt in) -------------------------------------------------------------------------------

ENV = Path(__file__).resolve().parents[3] / ".env"
LIVE = os.environ.get("GAP_CASHFREE_SANDBOX") == "1" and ENV.exists()


@pytest.mark.skipif(not LIVE, reason="set GAP_CASHFREE_SANDBOX=1 with sandbox keys in .env to run against Cashfree's sandbox")
def test_against_the_real_sandbox():
    sub = os.environ.get("GAP_CASHFREE_SUBSCRIPTION", "gap-test-001")
    m = CashfreeMandateMerchant.from_env(ENV, sub, FixedClock(datetime.now(timezone.utc)))  # real time, read outside the core
    assert m.base_url.startswith(SANDBOX_HOST)
    m.add_cart("cart-live", (CartLine("item_test", 1, Money(500, "INR")),))  # 5 INR
    key = f"live-{random.getrandbits(48):x}"
    res = m.place("cart-live", "in:upi_autopay", key, "dst_home", amount_ceiling=Money(500, "INR"))
    assert res.decline_code is None and m.describe().outcomes[res.status] in ("unknown", "success")
    assert m.place("cart-live", "in:upi_autopay", key, "dst_home").merchant_order_ref == res.merchant_order_ref  # no second charge
    m.add_cart("cart-over", (CartLine("item_test", 1, Money(50000, "INR")),))  # 500 INR, above the 100 INR mandate
    assert m.place("cart-over", "in:upi_autopay", key + "-over", "dst_home").decline_code == "mandate_limit_exceeded"
