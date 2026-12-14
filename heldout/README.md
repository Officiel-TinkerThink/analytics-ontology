# Graded test set: 125 questions in six tiers

This folder tests the full pharma instance (`analytics-ontology-instance/pharma_full.yaml`)
with questions graded from easy to trap. It also records each critique round:
what was wrong, where the gap was, and what was fixed. All data is synthetic.

## What's here
- `questions_heldout.py`: 95 questions (ids 101 to 615), written with expected answers before any run.
- `questions_round2.py`: 30 fresh questions (ids 701 to 730), written later by a separate writer that never saw the agent.
- `run_heldout.py`: scores both runs per tier.
- `CRITIC_ROUND0.md`: what the first critic changed before scoring, and the conflicts it found.
- `conflicts_round0.txt`: the conflict check on the instance as it stood before round 1.
- `results_*.json`: every scored run, with each question's answer, SQL and notes.

## The six tiers
| Tier | What it tests | 95 set | Round 2 |
|---|---|---|---|
| easy | one measure, one period | 20 | 4 |
| medium | a breakdown, a ratio, a fiscal period, a stock snapshot | 20 | 6 |
| hard | two customer roles, category at time of sale, rep credit split, stock cover | 15 | 6 |
| very hard | access rules, masks, running totals, values at each period end | 10 | 5 |
| tricky | words that mean something else here: "Q4 2025" is fiscal, "on hand in a quarter" is one day, internal accounts | 15 | 5 |
| trap | the honest answer is to ask back or refuse: undefined measures, forecasts, double counting, data a user may not see | 15 | 4 |

## How it was run
1. Questions and expected answers (hand-written SQL) were written first.
2. A separate critic checked every expected answer before any scoring. Round 0: it agreed with 90 of 95 and 3 were fixed. Round 2: it agreed with all 30.
3. The question files were frozen in a commit, with their hash, before the first score (95 set: `809ca5ba…`; round 2: `fb7e089d…`).
4. Each round: score, find the gaps, say where each gap is (instance, class model or agent), fix it, rescore everything.

Two runs are scored:
- **A**: the v4 instance with the v4 agent (`reviews/round4/e2e/`). It was not changed, so it is the fixed reference point.
- **B**: the full instance with the graph agent (`analytics-ontology-instance/graph_agent.py`).

A question is **right** when the answer matches the expected one, or when the expected outcome is to ask back or refuse and the agent did that. It is **clear** when it is right, the agent logged no guesses, and every phrase and period in it is found in the instance graph.

## Results

### Round 0: the honest baseline (95 questions, before any fix)
| Tier | A right | A clear | B right | B clear |
|---|---|---|---|---|
| easy | 17/20 | 0 | 20/20 | 20 |
| medium | 18/20 | 0 | 20/20 | 20 |
| hard | 13/15 | 1 | 15/15 | 15 |
| very hard | 4/10 | 0 | 9/10 | 9 |
| tricky | 7/15 | 1 | 12/15 | 12 |
| trap | 9/15 | 1 | 11/15 | 11 |
| **total** | **68/95** | **3** | **87/95** | **87** |

B's first count of clear was 83 (trap 7). Four trap questions counted as "assumed" only because a phrase that must not exist (an undefined measure in a trap) was not found. The scorer now ignores that when the right answer is a refusal (scorer v2); both counts are kept in `results_round0_raw.json` and `results_round0.json`.

### Round 1 (same 95 questions, after fixes)
B: 95/95 right and clear in every tier. A is unchanged.
Because round 1's fixes came from these 95 questions, this is no longer a held-out score. Round 2 tests whether the fixes carry over.

### Round 2: 30 fresh questions, scored untouched
| Tier | A right | A clear | B right (untouched) | B clear (untouched) | B right (after fixes) | B clear (after fixes) |
|---|---|---|---|---|---|---|
| easy | 3/4 | 0 | 4/4 | 4 | 4/4 | 4 |
| medium | 3/6 | 0 | 6/6 | 6 | 6/6 | 6 |
| hard | 1/6 | 0 | 5/6 | 4 | 6/6 | 6 |
| very hard | 0/5 | 0 | 3/5 | 3 | 5/5 | 5 |
| tricky | 3/5 | 0 | 4/5 | 3 | 5/5 | 5 |
| trap | 1/4 | 0 | 3/4 | 3 | 4/4 | 4 |
| **total** | **11/30** | **0** | **25/30** | **23** | **30/30** | **30** |

After the round 2 fixes the 95 set is still 95/95 and the original 31 questions are 31/31 clear.

## Every gap found, by where it was
**Instance (fixed in `build_instance.py`)**
- Round 1: internal accounts were said to be left out of customer counts, but the buying-customers measure includes them (the text was wrong).
- Round 1: "product category" was both a synonym and a phrase of a rule that says ask; "customer" was a synonym and an ask phrase too.
- Round 1: the carrier of an order lived only in prose, so sales by carrier double counted split orders. Added a view and a model for one carrier per order.
- Round 1: no glossary term for product name; gross sales wording differed between the measure and the glossary; shipping cost had no stated rule for splitting it by product.
- Round 1: two customer rules overlapped with no order between them. The instance now states that the longest phrase wins.
- Round 2: orders had no declared link to their ship-to and bill-to accounts, so a field rep asking for shipping cost got a crash. Added both links, and the region rule now says which facts it reaches.
- Round 2: the category-change count said three products; the data has four.
- Round 2: the calendar-quarter choice of the quarter rule pointed at "month". Added a calendar quarter term.
- Round 2: four count measures had labels ("Orders", "Returns", "Order lines", "Shipments") that are also words for other terms.
- Round 2: contact email was bound only to ship-to, though the mask covers both roles; there was no count of billed (bill-to) accounts; the days-of-supply wording did not say which date the 28 days use.

**Agent (fixed in `graph_agent.py`)**
- Round 1: question filters (a channel, a carrier) were ignored; a mask folded rows together; a breakdown that repeats rows was answered instead of refused; fiscal periods before the calendar origin came out empty.
- Round 2: a phrase owned by a rule that says ask was answered; a future period was answered; a running total or 90-day count asked "at each period end" crashed; a join path with two hops crashed; a row filter that could not be reached from a fact crashed. It now refuses, so a field rep never sees unfiltered rows.

**Scorer**
- Round 0: an undefined measure counted against "clear" in a trap (scorer v2).
- Round 2: a phrase made of grounded parts that agree ("hospital bill-to", "weeks starting in March 2026") was not found as one phrase (scorer v3).

**Class model (not changed; logged)**
- There is no field for the dates a dataset covers. The agent uses its "now" to refuse future periods.
- There is no field for which rule wins when phrases overlap. The instance states the convention in text.
- There is no field saying which facts a row filter covers. The agent walks default relationships and refuses when there is no clean path.
- The four gaps logged earlier still stand: UNIT-TYPES, FACADE-RLS-PATH, GLOSSARY-PHYSICAL and BRIDGE-MODE (see `analytics-ontology-instance/README.md`).

## Conflict check
`analytics-ontology-instance/check_conflicts.py` looks for parts of the instance that are each valid but disagree (11 kinds, K1 to K11). On the instance before round 1 it found 5 conflicts, and on the round 1 instance the new K11 check found 4 label clashes. The current instance has 0. `test_check_conflicts.py` plants one conflict of each kind and checks that it is caught; two of the planted kinds are refused by the classes themselves.

## Decision for you
A field rep asking about stock is now refused, because stock has no link to a customer and the region rule cannot be checked on it. If reps should see all stock, write that into the region rule (or a separate policy), and the agent will follow it.

## Running it
From the repository root:

```
python -I heldout/run_heldout.py -v                                  # the 95 set
python -I heldout/run_heldout.py --questions questions_round2 -v     # round 2
python -I analytics-ontology-instance/check_conflicts.py analytics-ontology-instance/pharma_full.yaml --db
python -I analytics-ontology-instance/test_check_conflicts.py
```
