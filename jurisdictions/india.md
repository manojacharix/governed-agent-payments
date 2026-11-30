# India

**Status:** notes. The machine-readable mapping built from them is `../mappings/in/v0.1.0.yaml` (12 Oct 2026). Sources: `../research/18_silence_and_approval_rules.md`, `../research/21_npci_uap_deep_dive.md`.

## Rail profiles (candidates)

| Rail | authentication | placement | amount_binding | Notes |
|---|---|---|---|---|
| UPI intent | human_per_payment (UPI PIN) | pending_then_confirm | bound_at_rail (UPI app shows payee and amount at PIN) | Dispute route: UPI Online Dispute Resolution; RBI 2019 turnaround-time and compensation rules; customer liability under the 2017 circular now, and under the 2026 directions for transactions from 1 Jan 2027 (see below) |
| Merchant wallet (closed or bank-issued PPI) | none (as observed on at least one merchant) | immediate | not_bound | Authentication basis under RBI's 2025 directions unclear per merchant; treat as `none` |
| Cash on delivery | none | immediate | not_bound (amount seen only at the door) | Places an order with no payment authentication |
| UPI Reserve Pay (NPCI OC-228, 8 Oct 2025) | human_at_setup | immediate per debit | not_bound per debit (bounded only by the block) | Block ≤ ₹10,000, ≤ 90 days, one block per merchant per mobile number; timeout = decline; ≤ 3 retries in 24h for timeouts; issuer notices on create, modify, debit, revoke, expiry. The issuer's revoke and expiry notices are `rail_mandate` reports (`specs/04_rails.md` §1.1) |
| UAP (Unified Agent Protocol) | TBD | TBD | TBD | Held back at GFF 2026 pending RBI clearance; placeholder |

## National schemes → wheel constructs

| Scheme | Wheel equivalent |
|---|---|
| NPCI UAP power of attorney / logbook / agent identity (not launched) | Caller-bound spoke / ledger export / caller binding + origin |
| UPI Reserve Pay block | Merchant-bound spoke within the limits above |
| UPI Circle partial delegation (OC-201) | `explicit_tap` spoke: agent proposes, payer completes with PIN |
| UPI Circle full delegation | Capped spoke (₹5,000 per transaction, ₹15,000 per month, as reported) |
| RBI E-mandate Framework 2026 | Standing-instruction spoke; AFA at registration; pre-debit notice ≥ 24h with opt-out; post-debit notice |

## Law relevant to the mapping

- **Authentication:** RBI Authentication Mechanisms Directions 2025 (in force 1 Apr 2026): two factors, one dynamic or provable (biometric qualifies); exemptions include e-mandate recurring transactions.
- **Consent to purchase:** Consumer Protection (E-Commerce) Rules 2020, r. 4(9): explicit and affirmative; never recorded automatically. Silent execution only as a standing instruction created by an explicit act.
- **Dark patterns:** CCPA Guidelines 2023 (false urgency, basket sneaking, subscription trap, drip pricing).
- **Data:** DPDP Act 2023 (no special category); Consent Manager framework from 13 Nov 2026; remaining obligations May 2027.
- **Agent payments:** NPCI chairman (GFF, 10 Sep 2026): AI may recommend; authentication and settlement follow deterministic auditable rules. CERT-In: human-in-the-loop above thresholds (thresholds unpublished) → silent-approval limit is a versioned mapping value, currently unset.
- **Food labelling (relevant to item-attribute rules):** FSSAI Labelling and Display Regulations 2020 (allergen declaration, exempt where the product is itself the allergen); FSSAI 2022 e-commerce direction to display ingredients and allergens.

## To decide when building the mapping

- Authentication-strength scale (e.g. none < possession < possession + PIN or biometric).
- ~~`evidence.retention`~~ **Decided 12 Oct: 3 years by default; 5 years when the operator is a regulated reporting entity.** Basis (from memory, to verify): Consumer Protection Act 2019 complaints within 2 years of the cause of action; Limitation Act 1963, 3 years for most contract claims; PMLA record-keeping rules, 5 years for reporting entities such as banks and payment system operators; DPDP Act pushes toward the shortest defensible period. **Confirm with a lawyer before real payers.**

## Customer liability for unauthorised electronic transactions (added 30 Nov 2026)

The dispute route for a debit the payer says they did not authorise. Two regimes, chosen by the **transaction date**:

- **Before 1 Jan 2027:** RBI circular of 6 July 2017 (customer liability in unauthorised electronic banking transactions). Reporting clock runs from the bank's alert (zero liability within 3 working days for third-party breach).
- **From 1 Jan 2027:** RBI Commercial Banks (Third Amendment) Directions, 2026, paras 76K, 76M, 76Q, 76T [S]. Reporting window 5 calendar days from the transaction; resolution within 45 calendar days; the bank bears the burden of proving customer liability; a negligent customer with a loss up to ₹50,000 may receive 85% of the net loss or ₹25,000, whichever is less, once.

What this means for the layer: authentication evidence (PIN, device, SIM binding) answers who; the Determination and resolution records answer what the payer authorised, which is the evidence a bank needs to carry its burden. Record the transaction date on every evidence pack so the right regime is applied.

Sources: rbi.org.in/scripts/NotificationUser.aspx?Id=13543&Mode=0 (2026 directions); rbi.org.in/Scripts/NotificationUser.aspx?Id=11040&Mode=0 (2017 circular, para 12). [S] = read at the primary source on 23 Nov 2026; re-verify before relying on any figure.
