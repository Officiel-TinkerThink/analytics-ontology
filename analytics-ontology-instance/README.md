# Full explicit instance of the v4 ontology, as a traversable graph

The v4 classes are unchanged. This folder adds a complete instance for the pharma test case, a graph layer over it, and an agent that answers only from graph facts.

## What's here
- `pharma_full.yaml`: the instance (4,129 lines). It has 14 tables, 1 view and 13 semantic models. Every column has a description, and every member has one too, with its value list. It also has 59 glossary terms, 7 ambiguity rules, 14 relationships, column lineage and member-to-stored-column lineage, a date table with labels (FY2025, FY2026 Q1, May 2026, Monday weeks), 9 principals and 2 access policies. It passes every v4 check with no findings.
- `build_instance.py`: generates the YAML. Row counts and value lists are read from the data.
- `gen_full.py`: the synthetic database plus the `dim_date` table.
- `ontology_graph.py`: `OntologyGraph(catalog, conn)`. It has 341 nodes, 846 edges and 454 searchable phrases. API: `find`, `node`, `neighbors`, `walk`, `path`, `stored_column`, `explain`, `audit`, `stats`, `to_json`.
- `pharma_full_graph.json`: the whole graph exported (nodes, edges, phrase index).
- `graph_agent.py`: `GraphAnswerer`, the v4 test agent with every guess replaced by a graph lookup. It logs each decision with the edge it used.
- `run_compare.py`: before/after on the 31 questions. Results are in `compare_results.json`.
- `check_conflicts.py`: finds parts of the instance that are each valid but disagree (11 kinds, K1 to K11: one phrase with two meanings, a rule that says ask while a synonym answers, exclusions a measure does not apply, two lookback windows, calendar labels, access rules, units, rollup grains, measure labels that are another term's word). The current instance has 0. `test_check_conflicts.py` plants one of each kind.
- Verified queries (VQs): `build_vqs.py` writes the 23 VQs into the instance, signs them, and writes their expected results to `vq_tests.yaml`. `vq_runtime.py` runs them (`VQRuntime`) and puts them first in an agent loop (`VQAgent`: search VQs, fit, ask, run, else fall back to the graph agent). `secure_sql.py` applies row filters and masks to every table any SQL reads. `test_vq.py` holds 66 tests. The format, its five test rounds and what it can't do are in `../notes/verified_queries.md`.
- The graded test set with 125 questions, the critique rounds and their scores are in `../heldout/`.

## Running it
From the repository root, with the packages from the main README installed:

```
python analytics-ontology-instance/build_instance.py      # regenerates pharma_full.yaml
python analytics-ontology-instance/validate.py analytics-ontology-instance/pharma_full.yaml
python analytics-ontology-instance/run_compare.py         # before/after on the 31 questions
python analytics-ontology-instance/check_conflicts.py analytics-ontology-instance/pharma_full.yaml --db
python analytics-ontology-instance/test_check_conflicts.py
python -m pytest analytics-ontology-instance/test_vq.py   # verified queries
```

`run_compare.py` reuses the round 4 test in `reviews/round4/e2e/` (data generator, questions, v4 agent). All data is synthetic.

## Result
| | right | clear (zero guesses) | right but assumed | wrong |
|---|---|---|---|---|
| v4 instance + v4 agent | 27 | 1 | 26 | 4 |
| full instance + graph agent | 31 | 31 | 0 | 0 |

A question counts as clear only when all three of these hold:
1. The answer matches the reference SQL.
2. The agent logged no guesses.
3. Every phrase it depends on is found in the instance, including the dates. The window must come out the same from the date table's labels.

The v4 run shows 27 here, not the 28 of round 4, because question 29's expected answer now groups by customer: a mask changes what is shown, not how rows are grouped.

## Caveats
- The graph agent was built while looking at these 31 questions, so this is not a held-out test. The graded set in `../heldout/` adds 30 questions that a separate writer made later, scored before any fix: 25 of 30 right, then 30 of 30 after the round 2 fixes.
- The phrase extraction per question (table `P` in run_compare.py) is written by hand. It stands in for what an LLM would pull from the text.

## Gaps the v4 classes could not express (logged, not fixed)
- UNIT-TYPES: a column's unit is typed, but a measure's unit is a plain string.
- FACADE-RLS-PATH: a region rule on the customer model is not applied to sales that reach customers through a join. Writing the rule on the sales model makes the facade render it as FALSE, which denies everything. The graph agent applies it through default joins instead.
- GLOSSARY-PHYSICAL: a glossary term cannot bind to a physical column. "Order frequency" lives only in gold tables, so it is reached through ranking and lineage.
- BRIDGE-MODE: allocated vs full rep credit is a query option. A glossary term cannot bind to a relationship or a mode.
- No sqlite engine profile in v4. The instance says duckdb.
- choose_rollup ignores whether the window fits the rollup's months, and ignores row filters the stored copy can't apply. The graph agent checks both.
