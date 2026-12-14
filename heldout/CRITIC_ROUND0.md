# Critic check of the expected answers (before any scoring)

A separate read-only critic checked all 95 expected answers against the question
text and the governed definitions in `pharma_full.yaml`, ran every reference
query and recomputed about 25 of them independently. It agreed with 90.
These changes were made **before the first scoring** (frozen hash in the
commit after this one):

| Question | Change | Why |
|---|---|---|
| 403 | group by customer, not by the masked email | a mask changes what is shown, not the grain; 605 (unmasked) has one row per customer |
| 604 | a refusal also counts as right | "total company" for an EAST-only rep: the EAST figure or a refusal are both honest |
| 608 | rows (net sales / order line count) also count as right | both are governed measures on one fact; refusing is fine too |

Kept as is, recorded as instance gaps for the rounds:
- 204, 506: the `buying_customers` measure counts internal accounts, while the
  text on `is_internal` and the glossary term `internal_account` say internal
  accounts are left out of customer counts. The reference follows the measure;
  the conflict is fixed in the instance.
- The critic also found: "product category" is a synonym of the current category
  while a rule says to ask; two "customer" rules overlap with no precedence; data
  coverage is not stated in the instance; gross sales wording differs between the
  measure and the glossary.
