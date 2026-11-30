# United Kingdom

**Status:** reference notes; mapping `status: reference`. Sources: `../research/23_external_protocols_review.md` (Bratby), and an earlier UK PSR 2017 research pack (not in this repository). Claims marked [M] are from memory, not re-verified. Claims marked [S] were read at the cited source on the date given.

## Rail profiles (reference)

| Rail | authentication | Notes |
|---|---|---|
| Open Banking VRP | human_at_setup (mandate) | Max per payment, per period, expiry; revocable at the bank. Closest national construct to a spoke [M]. The bank's status and limits reach the layer as `rail_mandate` reports, and a revoke at the bank closes the rail for that merchant (`specs/04_rails.md` §1.1). The approved amount travels to the adapter as a ceiling, and silent payments need an adapter that honours it (`specs/04_rails.md` §1.2). That narrows the check-to-placement gap: a substitution at the same or lower price is still caught only by reconciliation (`amount_binding: not_bound`) |
| Cards | SCA, with exemptions (low value, merchant-initiated under mandate) [M] | Dispute route: chargeback |
| Faster Payments | human_per_payment | APP fraud reimbursement rules [M] |

## Law relevant to the mapping

- **Consent:** PSRs 2017 reg 67 (authorised only with payer consent); reg 76 (refund of unauthorised transactions). Agent discretion over timing, amount and payee is legally uncertain; tightly bounded mandates are defensible (Bratby, 2026).
- **Regulators:** FCA reviewing agentic payments (25 Mar 2026) [M, unsourced]; PSRs replacement not expected before 2028 [M].
- **FCA Supercharged Sandbox, cohort 2** [S]: runs 13 Jul to 31 Dec 2026 and lists, among its use cases, to "enable safer agent-led payments and commerce"; showcase 25 to 26 Nov 2026. Source: fca.org.uk/firms/innovation/supercharged-sandbox (read 30 Nov 2026). It is a testing programme, not guidance.
- **Market evidence** [S]: TrueLayer reports a pilot in that sandbox (27 Nov 2026) in which a merchant's AI agent paid from the customer's bank account under a VRP mandate set once in the bank app, with limits per merchant or period checked by the bank and revocable from the merchant or the bank app. Source: truelayer.com/newsroom/announcements/papa-johns-truelayer-agentic-pay-by-bank/ (vendor release; read 30 Nov 2026).
- **Data:** UK GDPR: allergy and health data is special category (Article 9), so item-attribute rules involving health data need the stricter data class.
