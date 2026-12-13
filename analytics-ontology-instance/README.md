# Full explicit instance of the v4 ontology, as a traversable graph

The v4 classes are unchanged. This folder adds a complete instance for the pharma test case, a graph layer over it, and an agent that answers only from graph facts.

## What's here
- `pharma_full.yaml`: the instance (3,919 lines). It has 14 tables and 12 semantic models. Every column has a description, and every member has one too, with its value list. It also has 56 glossary terms, 7 ambiguity rules, 11 relationships, column lineage and member-to-stored-column lineage, a date table with labels (FY2025, FY2026 Q1, May 2026, Monday weeks), 9 principals and 2 access policies. It passes every v4 check with no findings.
- `build_instance.py`: generates the YAML. Row counts and value lists are read from the data.
- `gen_full.py`: the synthetic database plus the `dim_date` table.
- `ontology_graph.py`: `OntologyGraph(catalog, conn)`. It has 326 nodes, 791 edges and 438 searchable phrases. API: `find`, `node`, `neighbors`, `walk`, `path`, `stored_column`, `explain`, `audit`, `stats`, `to_json`.
- `pharma_full_graph.json`: the whole graph exported (nodes, edges, phrase index).
- `graph_agent.py`: `GraphAnswerer`, the v4 test agent with every guess replaced by a graph lookup. It logs each decision with the edge it used.
- `run_compare.py`: before/after on the 31 questions. Results are in `compare_results.json`.

## Running it
From the repository root, with the packages from the main README installed:

```
python analytics-ontology-instance/build_instance.py      # regenerates pharma_full.yaml
python analytics-ontology-instance/validate.py analytics-ontology-instance/pharma_full.yaml
python analytics-ontology-instance/run_compare.py         # before/after on the 31 questions
```

`run_compare.py` reuses the round 4 test in `reviews/round4/e2e/` (data generator, questions, v4 agent). All data is synthetic.

## Result
| | right | clear (zero guesses) | right but assumed | wrong |
|---|---|---|---|---|
| v4 instance + v4 agent | 28 | 1 | 27 | 3 |
| full instance + graph agent | 31 | 31 | 0 | 0 |

A question counts as clear only when all three of these hold:
1. The answer matches the reference SQL.
2. The agent logged no guesses.
3. Every phrase it depends on is found in the instance, including the dates. The window must come out the same from the date table's labels.

## Caveats
- The graph agent was built while looking at these 31 questions, so this is not a held-out test.
- The phrase extraction per question (table `P` in run_compare.py) is written by hand. It stands in for what an LLM would pull from the text.

## Gaps the v4 classes could not express (logged, not fixed)
- UNIT-TYPES: a column's unit is typed, but a measure's unit is a plain string.
- FACADE-RLS-PATH: a region rule on the customer model is not applied to sales that reach customers through a join. Writing the rule on the sales model makes the facade render it as FALSE, which denies everything. The graph agent applies it through default joins instead.
- GLOSSARY-PHYSICAL: a glossary term cannot bind to a physical column. "Order frequency" lives only in gold tables, so it is reached through ranking and lineage.
- BRIDGE-MODE: allocated vs full rep credit is a query option. A glossary term cannot bind to a relationship or a mode.
- No sqlite engine profile in v4. The instance says duckdb.
- choose_rollup ignores whether the window fits the rollup's months, and ignores row filters the stored copy can't apply. The graph agent checks both.
