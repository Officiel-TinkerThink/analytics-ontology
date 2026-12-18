# Next plan: verified queries (resume Dec 18 night, Jakarta)

Status Dec 18: sections 1 and 2 are done and committed locally (b49338e, 43f6bbb,
d38cc52, adb36c1), after two critic rounds; all suites green. Not pushed yet.
Section 3 is still Bornok's to answer.

## 1. Move expected results out of the VQ (in progress)
- Done in the patch: `GoldenCase` -> `VQTestCase`/`VQTestSuite` (verified.py); golden
  field and checks removed from VerifiedQuery (knowledge.py); build_vqs.py writes
  `vq_tests.yaml`; test_vq.py reads it.
- Left: canonical tests/test_verified.py (move golden tests to VQTestSuite tests, drop
  the "lacks golden" sign test); rebuild instance, schema, graph JSON; Claude Doc
  fields table and card example; notes and README.
- Done when: no `golden` in any VQ, card or graph node; every VQ has a case in
  vq_tests.yaml; all suites green.

## 2. Gaps to close (one round each, then a joint round)
| Gap | Approach | Proven done when |
|---|---|---|
| User-chosen grouping / time grain | a `dimension` parameter type: a list of allowed members, bound into group_by | test cases pick each allowed grouping; a disallowed one is refused |
| Hiding small counts | a `min_count` rule on the result (suppress rows under k), applied by the runtime | rows under k never returned, totals don't leak them by subtraction |
| Multi-part answers | a VQ with several named outputs (one per final step) | agent returns all parts; card lists them in one line |
| Data-driven pivots | pivot columns from a step's distinct values, capped | pivot widens with new data; width cap refuses safely |
| Field rep losing bill-to rows | fix the row filter so a rep sees bill-to rows for their territory | rep tests match a hand-computed answer; no other territory leaks |
| Content hash is not a signature | add an optional detached signature (key id + signature over the hash), or document why signing belongs to the platform | tamper test fails verification; decision written in the doc |
| Reworded questions still ask | match paraphrases against the signed question's meaning, not exact words; ask only on real ambiguity | heldout rewordings served without a question; ambiguous ones still ask |

## 3. Open choice for Bornok
- Shorten stored YAML (drop repeated `kind:` labels, about -1,800 of 13,700 tokens)?

## Method for every item
Test-writer sub-agent writes simple, complex and edge cases first; build; critic and
reviewer sub-agents attack it; size/redundancy sub-agent checks tokens and that no
fact is stated twice. Repeat until no new defects. Then rerun all suites (canonical
pytest, test_vq, check_conflicts, validate, heldout 95, round2 30, compare 31).
Commit locally; push only on Bornok's word.
