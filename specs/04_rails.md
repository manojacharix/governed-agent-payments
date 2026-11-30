# 04 · Rails

**Problem:** how does one decision execute safely across payment methods with different guarantees?
**Status:** design approved 28 Sep 2026; rewritten infrastructure-only 28 Sep 2026. Reviewed 9 Oct 2026.
**Invariants referenced:** 18–20 (`README.md`). **Parameters:** `auth.strength.no_auth_rail`; rail profiles live in jurisdiction mappings.

---

## 1. Rail capability profile

Versioned data in each jurisdiction mapping. The core reads properties, never names.

```
rail_id              namespaced by jurisdiction
authentication       human_per_payment | human_at_setup | none
placement            pending_then_confirm | immediate
amount_binding       bound_at_rail | not_bound
                     bound_at_rail: the rail's own authentication shows the payer the payee and amount
                     and will not settle a different amount; not_bound: nothing on the rail stops a change
definitive_signals   statuses meaning success / failure / unknown, per merchant adapter
retry_policy         errors safe to retry, max retries, window
reversibility        refund_only | chargeback | …
dispute_route        identifier of the jurisdiction's dispute process for this rail
limits               per-transaction, per-period, duration
approval_modes       modes the jurisdiction permits on this rail
status               live | excluded | ready_no_merchant | placeholder | reference
```

The profile is one more layer in the decision: **strictest wins**. A rail with `authentication = none` requires `auth.strength.no_auth_rail` on a Trusted Surface unless a permitted, unlocked standing instruction applies.

**The gap between check and placement.** Stage 2 (`02`) re-fetches the cart just before execution, but merchant interfaces generally cannot place an order *only if* the cart still has a given hash. A change in that window is caught as follows:
- `bound_at_rail`: the payer sees the amount again at the rail's authentication; a different amount is not paid.
- `not_bound`: nothing stops it in real time. Reconciliation (`05`) compares the merchant's order and the charge against the authorised hash after every `ExecutionAttempt`, and raises `item_mismatch` or `overcapture`.

`not_bound` is recorded in every Determination that uses the rail, so evidence packs state which protection applied. Deployments can make `amount_binding` a condition for `silent_with_notice` through `approval.silent.preconditions`.

Concrete rail profiles belong to jurisdiction mappings (`../jurisdictions/`), not to this spec.

### 1.1 Rail mandates held at the payer's bank (added 30 Nov 2026)

On a mandate rail (`authentication = human_at_setup`, e.g. an Open Banking variable recurring payment) the payer's bank holds **its own copy** of the payer's limits and its own revoke switch. The bank is a second payer-side authority the layer does not control. Three rules keep the two in step:

1. **Reports.** The host records what the bank says as a signed `rail_mandate` record on the wheel's chain: `event_id (mdt_), rail_id, merchant_ref, status (active|suspended|revoked|expired), per_payment_max?, remaining?, source, reported_at`. The latest report per rail and merchant wins.
2. **Facts that only block.** Each evaluation receives the latest report as facts `rail.mandate.<rail_id>.status | per_payment_max | remaining` (source `rail`, never verified). Step 7b (`02`) refuses with `sys.rail_mandate_inactive`, `sys.rail_mandate_per_payment` or `sys.rail_mandate_remaining`, authored by the system and **not overridable** (an override cannot move the bank). Silent repeats are checked at their worst case. An absent report passes, because the bank still checks at the rail.
3. **Declines with a reason.** An adapter may return a `decline_code`. The codes `mandate_limit_exceeded | mandate_revoked | mandate_expired | mandate_suspended` mean the bank refused what the layer allowed: the code is written onto the `ExecutionAttempt`, the hold is released, a `rail_mandate` report with `source = rail_decline` is recorded, and a `near_miss` is recorded (`06` §4.1). A decline code comes through the merchant's adapter, so it is a lower-trust signal and **can only tighten**: the new report carries forward the previous report's limits, never reopens a mandate the last report closed, and after `mandate_limit_exceeded` sets `remaining` to at most one minor unit below the amount attempted. Only the bank's own report can loosen anything.

A mandate revoked at the bank **closes that rail for that merchant**. It never suspends a spoke or changes a rule: only the payer changes their own authority (`01` §5). Proposals already awaiting the payer are refused at Stage 2, which re-runs with fresh facts.

### 1.2 Mandate rails that bind no amount: the ceiling (added 30 Nov 2026)

On a mandate rail with `amount_binding = not_bound` (e.g. Open Banking VRP), the payee's side starts each payment and the bank checks it only against the mandate, so a change between Stage 2 and placement can move money within the mandate. This **narrows** that window; it does not close it.

1. **The ceiling.** Every placement passes `amount_ceiling`: the amount this decision held, i.e. the approved total, or a silent repeat's worst case within its signed `instruction.price_tolerance`. It is written on each `ExecutionAttempt`.
2. **The guarantee.** An adapter declares `honours_amount_ceiling` when its `place()` refuses to charge above the ceiling (or in another currency). It then declines with `amount_above_ceiling` and creates no order; the hold is released and a `near_miss` is recorded (`caught_at = placement`, `caught_by = adapter`). The contract tests (`packages/adapters/tests/test_contract.py`) must pass for any adapter that declares it.
3. **Silence needs the guarantee.** On a `human_at_setup` + `not_bound` rail, `silent_with_notice` is allowed only when the verified fact `merchant.honours_amount_ceiling` is true (`02` step 6, reason `rail:<id>:unbound_mandate`). The executor refuses a silent payment on such a rail through an adapter without it.

**What it does not cover.**
- The guarantee is the integration's own claim. An adapter that declares it and breaks it can land one charge above the ceiling. Reconciliation opens an `overcapture` straight after, and an open overcapture forces taps on that spoke (`05` §5).
- A ceiling bounds the amount, not the content. A substituted item or changed order at the same or lower price is still caught only by reconciliation (`item_mismatch`).
- The full fix is to start the payment from the payer's side for exactly the approved amount, which needs the host to act as, or through, a regulated payment initiator.

---

## 2. Choosing the rail

1. Default: the **safest permitted rail** (highest authentication class the spoke allows).
2. The agent may propose any permitted rail; never one outside the spoke's set.
3. `explicit_tap`: the rail is presented; the payer may switch among permitted rails; switching re-runs the engine and creates a new presented hash.
4. `silent_with_notice`: the rail fixed in the standing instruction.
5. The Determination records `rail_id` and `rail_chosen_by` (`default` | `agent` | `payer` | `instruction`).

---

## 3. Execution

### `ExecutionAttempt`
```
attempt_id, determination_id, rail_id, merchant_adapter, idempotency_key,
request_hash (payload in the profile store), response_status, outcome (success|failure|unknown),
merchant_order_ref, started_at, ended_at, retry_of, signature
```

### Ambiguous failures
1. Check the merchant adapter's order history for a matching order. Found → success; capture per `03`.
2. Not found → retry only if the rail profile marks the error safe, within its limits.
3. Never switch rail automatically; a rail failure re-presents to the payer.
4. Still unclear → `pending_outcome`; reconciliation (`05`).

---

## 4. Protocol adapters

After the core specs are implemented and verified:
- **AP2 v0.2:** export a spoke as an open Checkout/Payment Mandate (SD-JWT, selective disclosure); verify an incoming closed mandate against its open mandate as a proposal citing that spoke; publish dimensions without an AP2 equivalent as AP2 constraint types.
- **ACP:** documented mapping (one-time Allowance emitted per approved card payment); not implemented until a deployment needs it.

---

## 5. Tests

- A fake that creates the order and then times out never produces a second order.
- No rail change executes without a new authorisation.
- A rail outside the permitted set is always refused.
- An `authentication = none` rail never executes without the required authentication or a permitted, unlocked standing instruction.
- Retries never exceed the profile's limits or occur for errors not marked safe.
- An AP2 closed mandate outside its open mandate's constraints is always refused.
- The core never references a rail by name.
- Every execution on a `not_bound` rail is followed by a reconciliation comparison against the authorised hash.

---

## 6. Decisions

| # | Decision |
|---|---|
| D1 | Rails are capability profiles in mapping data; strictest wins |
| D2 | Rail is part of the authorisation; safest permitted by default |
| D3 | AP2 v0.2 adapter after the core; ACP mapping only |
| D4 | `ExecutionAttempt`; prove no order before retry; never auto-switch |
| D5 | Rail profiles declare `amount_binding`; the check-to-placement gap on `not_bound` rails is closed by mandatory post-execution reconciliation, and stated in evidence (approved 9 Oct) |
| D6 | The payer's bank is a second authority on mandate rails: its reports are recorded and only block; a mandate decline is a near miss; a bank-side revoke closes the rail, never the spoke (30 Nov 2026, pending review) |
| D7 | Mandate rails that bind no amount carry a per-placement ceiling; silence only through an adapter that honours it; narrows, does not close, the check-to-placement gap (30 Nov 2026, pending review) |
