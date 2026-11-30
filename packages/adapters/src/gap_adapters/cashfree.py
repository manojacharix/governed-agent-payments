"""A merchant adapter whose payments run on a real provider sandbox: Cashfree UPI on-demand mandates (04 §1.2).

No real merchant is integrated. The cart side is a local test catalogue (like the fakes); the payment side calls
Cashfree's Subscriptions API in its SANDBOX only: each placement raises one CHARGE on a mandate the payer already
authorised, for exactly the cart total. No real money moves. Findings that shaped it: plan/cashfree_sandbox_adapter.md.

What it guarantees:
- honours_amount_ceiling: it never asks Cashfree for more than `amount_ceiling`, and charges exactly the cart total.
- honours_idempotency: the Cashfree payment_id is derived from the idempotency key, so a retry with the same key finds
  the same payment instead of creating a second one.
- A UPI debit is scheduled, not instant: a new charge is `unknown` until Cashfree reports a final status.
- History coverage is reported as incomplete, so the executor never treats "not found" as proof of absence.

Credentials come from the caller (see `from_env`), are sent only as request headers, and are scrubbed from every error
message this module raises. It refuses any base URL that is not Cashfree's sandbox host.
"""

from __future__ import annotations

import json
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Callable

from gap_core.clock import Clock
from gap_core.hashing import hash_value
from gap_core.money import Money
from gap_core.proposal import CartLine, Fee, content_hash

from .interface import (CEILING_DECLINE, AdapterInfo, CartView, Coverage, MerchantError, MerchantTimeout, OrderView, PlaceResult,
                        RefundView)

SANDBOX_HOST = "https://sandbox.cashfree.com/pg"
IST = timezone(timedelta(hours=5, minutes=30))
STATUS_OUTCOMES = {"SUCCESS": "success", "FAILED": "failure", "CANCELLED": "failure",
                   "INITIALIZED": "unknown", "PENDING": "unknown", "QUEUED": "unknown", "PROCESSING": "unknown"}
# Synchronous refusals whose meaning was verified in the sandbox (plan/cashfree_sandbox_adapter.md, 30 Nov 2026).
# Only verified messages are mapped; anything else is a MerchantError carrying Cashfree's code.
MESSAGE_DECLINES = {"cannot charge more than max amount of the subscription": "mandate_limit_exceeded"}

# transport(method, url, headers, body_or_None, timeout_s) -> (http_status, parsed_json); raises TimeoutError on timeout
Transport = Callable[[str, str, dict, dict | None, float], tuple[int, dict | list]]


def urllib_transport(method: str, url: str, headers: dict, body: dict | None, timeout: float) -> tuple[int, dict | list]:
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, method=method, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            status, raw = r.status, r.read()
    except urllib.error.HTTPError as e:
        status, raw = e.code, e.read()
    except (urllib.error.URLError, TimeoutError) as e:
        if isinstance(getattr(e, "reason", e), TimeoutError) or isinstance(e, TimeoutError):
            raise TimeoutError("cashfree request timed out") from None
        raise MerchantError("NETWORK") from None
    try:
        return status, json.loads(raw.decode() or "{}")
    except ValueError:
        return status, {"code": "unparseable_response"}


def read_env(path: str | Path) -> dict:
    out = {}
    for line in Path(path).read_text().splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            k, v = line.split("=", 1)
            out[k.strip()] = v.strip()
    return out


@dataclass
class _Cart:
    lines: tuple[CartLine, ...]
    fees: tuple[Fee, ...]
    attributes: dict
    merchant_ref: str


@dataclass
class _Order:
    merchant_order_ref: str  # the Cashfree payment_id
    cart_ref: str
    total: Money
    content: str
    placed_at: datetime
    idempotency_key: str


@dataclass
class CashfreeMandateMerchant:
    """One test merchant charging one authorised Cashfree mandate (subscription) per payer."""

    client_id: str
    client_secret: str
    subscription_id: str
    clock: Clock
    rail_id: str = "in:upi_autopay"
    base_url: str = SANDBOX_HOST
    api_version: str = "2025-01-01"
    merchant_ref: str = "mrc_cashfree_test"
    schedule_lead: timedelta = timedelta(hours=26)  # UPI debits need advance notice; tomorrow, as verified in the sandbox
    transport: Transport = urllib_transport
    timeout_s: float = 20.0
    carts: dict = field(default_factory=dict)
    orders: dict = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not self.base_url.startswith(SANDBOX_HOST):
            raise ValueError("CashfreeMandateMerchant only talks to the Cashfree sandbox")
        if not (self.client_id and self.client_secret and self.subscription_id):
            raise ValueError("client_id, client_secret and subscription_id are required")

    @classmethod
    def from_env(cls, path: str | Path, subscription_id: str, clock: Clock, **kw) -> "CashfreeMandateMerchant":
        env = read_env(path)
        return cls(env.get("CASHFREE_CLIENT_ID", ""), env.get("CASHFREE_CLIENT_SECRET", ""), subscription_id, clock,
                   base_url=env.get("CASHFREE_BASE_URL", SANDBOX_HOST), api_version=env.get("CASHFREE_API_VERSION", "2025-01-01"), **kw)

    def __repr__(self) -> str:  # never print the credentials
        return f"CashfreeMandateMerchant(subscription_id={self.subscription_id!r}, base_url={self.base_url!r})"

    # --- HTTP --------------------------------------------------------------------------------

    def _scrub(self, text: str) -> str:
        for s in (self.client_id, self.client_secret):
            text = text.replace(s, "***")
        return text

    def _call(self, method: str, path: str, body: dict | None = None) -> tuple[int, dict | list]:
        headers = {"x-client-id": self.client_id, "x-client-secret": self.client_secret, "x-api-version": self.api_version,
                   "Content-Type": "application/json", "Accept": "application/json"}
        try:
            return self.transport(method, f"{self.base_url}{path}", headers, body, self.timeout_s)
        except TimeoutError:
            raise MerchantTimeout() from None
        except MerchantError as e:
            raise MerchantError(self._scrub(e.code)) from None

    # --- test controls (the cart side is local) -------------------------------------------------

    def add_cart(self, cart_ref: str, lines, fees=(), attributes=None) -> None:
        self.carts[cart_ref] = _Cart(tuple(lines), tuple(fees), attributes or {}, self.merchant_ref)

    # --- the adapter interface ---------------------------------------------------------------------

    def describe(self) -> AdapterInfo:
        return AdapterInfo("cashfree-sbx", "1", (self.rail_id,), False, True, Coverage(False, "partial_fields"),
                           dict(STATUS_OUTCOMES), honours_amount_ceiling=True)

    def get_cart(self, cart_ref: str) -> CartView:
        c = self.carts[cart_ref]
        total = sum(l.unit_price.amount_minor * l.quantity for l in c.lines) + sum(f.amount.amount_minor for f in c.fees)
        h = hash_value({"lines": [l.to_json() for l in c.lines], "fees": [{"kind": f.kind, "amount": f.amount.to_json()} for f in c.fees]})
        return CartView(c.lines, c.fees, Money(total, "INR"), h, c.merchant_ref)

    def get_item_attributes(self, item_ids: list[str]) -> dict:
        return {}

    @staticmethod
    def payment_id_for(idempotency_key: str) -> str:
        return "gap-" + idempotency_key.replace("sha256:", "")[:40]

    def place(self, cart_ref: str, rail_id: str, idempotency_key: str, destination_ref: str,
              amount_ceiling: Money | None = None) -> PlaceResult:
        if rail_id != self.rail_id:
            raise MerchantError("RAIL_NOT_OFFERED")
        view = self.get_cart(cart_ref)
        if amount_ceiling is not None and (amount_ceiling.currency != "INR" or view.total.amount_minor > amount_ceiling.amount_minor):
            return PlaceResult("FAILED", decline_code=CEILING_DECLINE)  # never sent to Cashfree
        pid = self.payment_id_for(idempotency_key)
        existing = self._find_payment(pid)
        if existing is not None:  # same key: the same payment, never a second one
            self._remember(pid, cart_ref, view, idempotency_key)
            return PlaceResult(existing.get("payment_status", "PENDING"), pid)
        when = (self.clock.now() + self.schedule_lead).astimezone(IST).replace(microsecond=0)
        status, j = self._call("POST", "/subscriptions/pay", {
            "subscription_id": self.subscription_id, "payment_id": pid, "payment_type": "CHARGE",
            "payment_amount": round(view.total.amount_minor / 100, 2), "payment_schedule_date": when.isoformat(),
            "payment_remarks": f"GAP {cart_ref}"[:100]})
        if 200 <= status < 300 and isinstance(j, dict):
            self._remember(pid, cart_ref, view, idempotency_key)
            return PlaceResult(j.get("payment_status", "PENDING"), pid)
        msg = (j.get("message") or "").strip().lower() if isinstance(j, dict) else ""
        if msg in MESSAGE_DECLINES:
            return PlaceResult("FAILED", decline_code=MESSAGE_DECLINES[msg])
        code = j.get("code", "") if isinstance(j, dict) else ""
        raise MerchantError(self._scrub(f"HTTP_{status}:{code}" if code else f"HTTP_{status}"))

    def _remember(self, pid: str, cart_ref: str, view: CartView, key: str) -> None:
        if pid not in self.orders:
            self.orders[pid] = _Order(pid, cart_ref, view.total, content_hash(view.lines, view.fees), self.clock.now(), key)

    def _payments(self) -> list[dict]:
        status, j = self._call("GET", f"/subscriptions/{self.subscription_id}/payments")
        if not 200 <= status < 300:
            raise MerchantError(self._scrub(f"HTTP_{status}:{j.get('code', '') if isinstance(j, dict) else ''}"))
        items = j if isinstance(j, list) else [j]
        return [p for p in items if isinstance(p, dict) and p.get("payment_type") == "CHARGE"]

    def _find_payment(self, pid: str) -> dict | None:
        return next((p for p in self._payments() if p.get("payment_id") == pid), None)

    def _view(self, p: dict) -> OrderView:
        pid = p["payment_id"]
        local = self.orders.get(pid)
        amount = Money(round(float(p.get("payment_amount", 0)) * 100), "INR")
        status = p.get("payment_status", "PENDING")
        return OrderView(pid, local.cart_ref if local else "", status, local.total if local else amount,
                         amount if status == "SUCCESS" else None, local.placed_at if local else self.clock.now(),
                         local.idempotency_key if local else None, local.content if local else None)

    def get_order(self, merchant_order_ref: str) -> OrderView:
        p = self._find_payment(merchant_order_ref)
        if p is None:
            raise MerchantError("ORDER_NOT_FOUND")
        return self._view(p)

    def list_orders(self, since: datetime) -> tuple[list[OrderView], Coverage]:
        views = [self._view(p) for p in self._payments()]
        return [v for v in views if v.placed_at >= since], self.describe().history_coverage

    def cancel(self, merchant_order_ref: str) -> str:
        raise MerchantError("CANCEL_NOT_SUPPORTED")

    def list_refunds(self, since: datetime) -> list[RefundView]:
        return []  # refunds are not wired yet (plan/cashfree_sandbox_adapter.md)
