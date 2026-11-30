# Cashfree sandbox adapter: test plan

Working note for gap A5 (no real rail or provider adapter). Goal: one adapter against a real provider API with test money, so the README can say "tested against a provider sandbox". Not live; no real money.

Source: Cashfree docs, "Sandbox Environment" (pasted 30 Nov 2026) and "Data to Test Integration" (cashfree.com/docs/api-reference/payments/data-to-test-integration). Re-check both before relying on any value.

## Scope

- Product: Subscriptions API, UPI Reserve Pay (block once, then charge). Endpoints under `{CASHFREE_BASE_URL}/subscriptions`, sandbox host only.
- Keys: `.env` (gitignored), template in `.env.example`. Subscriptions keys first; Payment Gateway keys only if those are rejected on `/pg/subscriptions`.
- Rail profile: `in:reserve_pay`, `human_at_setup`, `not_bound` per debit. The adapter creates each charge for an exact amount, so it can declare `honours_amount_ceiling` honestly (04 §1.2).

## Open question before building

The sandbox page lists test data for one-off payments (cards, net banking, UPI addresses) but says nothing about Subscriptions or Reserve Pay mandates. First call: create a subscription in the sandbox and see whether mandate authorisation can complete. If it cannot, fall back to the Payment Gateway's UPI one-time mandate (block, capture, void) or UPI Intent payments, and say so in the README.

## Test UPI addresses → GAP outcomes

| Sandbox VPA | Cashfree result | GAP outcome | What it tests |
|---|---|---|---|
| testsuccess@gocash | Success | `success` | Happy path; capture posts; reconciliation matches |
| testfailure@gocash | Failed | `failure` | Hold released; not a near miss |
| testinsufficientfunds@gocash | Failed: insufficient funds | `failure`, decline code kept | Decline reason lands on the ExecutionAttempt |
| testinvalidpin@gocash | Failed: wrong UPI PIN | `failure` | Payer-side authentication failure at the rail |
| testdeclineuser@gocash | Failed: customer cancelled | `failure` | Payer refused at the rail after GAP allowed it |
| testuserdropped@gocash | Failed: `user_dropped` | `failure` | Abandoned at the rail |
| testexpired@gocash | Failed: not completed in time | `failure` | Mandate or payment window lapsed |
| testtimeoutbank@gocash | Failed: issuing bank timed out | **`unknown` until a final status** | The core rule: a timeout is not a failure; poll and wait, never retry blind (04 §3) |
| testremitterunavailable@gocash | Failed: remitter bank unavailable | `failure` or `unknown` per Cashfree's final status | Retry only if the rail profile marks it safe |
| testinvalid@gocash | Invalid VPA | refused before placement | Bad payee data never reaches money movement |

To check in the sandbox: whether Cashfree reports the bank timeout as a definitive failure or a pending status. GAP must map it from the final status, not the first response.

## Mandate-specific cases to find in the Subscriptions docs

- Mandate revoked by the customer: should become a `rail_mandate` report (`04` §1.1).
- Charge above the block amount: should decline with a mandate code, recorded as a near miss.
- Block expiry: status `expired`.

## Definition of done

- Adapter passes `packages/adapters/tests/test_contract.py`, including the ceiling contract.
- Sandbox tests are marked and skipped when `.env` is absent, so CI and contributors without keys still pass.
- No key, secret or customer data in logs, records or test output.

## Findings, 30 Nov 2026

- Auth works with the Subscriptions keys (a GET for an unknown ID returns `subscription_not_found`, not an auth error).
- Created `gap-test-001`: HTTP 200, status `INITIALIZED`, ON_DEMAND plan, `plan_max_amount` 100 INR, `authorization_amount` 1, expiry 2027-01-30.
- **`subscription_meta.category = "SBMD"` was not stored.** It is absent from the create response and from a read-back with API versions 2025-01-01 and 2026-01-01; only `return_url` was kept. So this is an ordinary on-demand UPI mandate, not confirmed Reserve Pay. Either SBMD is not enabled on this sandbox account or the read API does not return it. Ask Cashfree (Discord support) before relying on it.
- Fallback that already works for the adapter: an ON_DEMAND UPI mandate is still a `human_at_setup` mandate rail with a maximum, charged per debit, which is what the GAP adapter needs to exercise.
- AUTH via `{"upi": {"channel": "link"}}` (payment `gap-test-001-auth-1`) returns per-app links to Cashfree's sandbox UPI simulator (`payments-test.cashfree.com/subs-checkout/checkout/simulator/UPI/...`). Approved there: subscription `ACTIVE`, authorization_status `ACTIVE`, AUTH payment `SUCCESS`, ₹1, 13:19 IST, upi_id `test@upi`.
- CHARGE ₹10 (`gap-test-001-charge-1`, scheduled 2026-12-01T13:30+05:30): HTTP 200, `payment_status: INITIALIZED`. A UPI debit is scheduled, not instant; the adapter must treat it as pending until the payment reaches a final status (poll `GET /subscriptions/{id}/payments` or the webhook). Check tomorrow.
- CHARGE ₹150 over the ₹100 cap: **HTTP 400, `code: api_request_failed`, `type: invalid_request_error`, message "Cannot charge more than Max Amount of the Subscription"**. Refused synchronously, nothing created. Adapter mapping: this message → `decline_code: mandate_limit_exceeded` (04 §1.1). The code alone is generic, so match on the message and keep the raw message on the attempt.
- **Adapter built** (`packages/adapters/src/gap_adapters/cashfree.py`, branch `feat/cashfree-sandbox-adapter`): passes 14 offline tests against a stand-in that replays the behaviour above, and the opt-in live test against the sandbox (30 Nov 2026: a ₹5 charge created, a same-key retry returned the same payment, ₹500 over the ₹100 cap mapped to `mandate_limit_exceeded`).
- Follow-ups: add `in:upi_autopay` as a rail to the India mapping in a new mapping version (AFA at registration, debits up to ₹15,000 without AFA, 24-hour pre-debit notice, per the RBI e-mandate framework; re-verify); map mandate-revoked and expiry responses once seen; wire refunds; webhooks instead of polling; SBMD (Reserve Pay) once Cashfree confirms it for the account.
