# analytics-ontology

A canonical, object-oriented model (CAM) of SQL, analytics semantics, data engineering and agent knowledge, for agentic self-serve analytics.

The goal is one model that sits above tools like Hex, dbt MetricFlow, Cube, LookML, Snowflake semantic views and OSI, each mapped in through an adapter. An answering agent should then find one governed answer per business concept, at the right grain, respecting access rules. The design follows the principles and patterns in Alexander Shvets' "Dive Into Design Patterns".

Status: **version 4 (model 4.0.0), paused for review.** All data in this repository is synthetic or invented. It contains no company data.

## What's here

| Folder | What it holds |
|---|---|
| `canonical-model/` | The model: Pydantic v2 classes (`canonical_model/`), the exported JSON Schema, YAML examples, the tests, and `DECISIONS.md` (every design decision with its alternatives, plus the open trade-offs T1 to T25) |
| `reviews/round1` to `round4` | The critique and test rounds: reports from separate reviewer agents and the scripts they used |
| `reviews/round4/e2e/` | The end-to-end test: a synthetic pharma-distribution dataset (`gen.py`), the semantic model filled in from the model's own guidance (`pharma.yaml`), 31 questions with hand-written reference SQL (`questions.py`), the test agent (`agent.py`), and results (28 of 31 right) |
| `analytics-ontology-instance/` | A full, explicit instance of the v4 model for the pharma case (every table, column, glossary term, rule and access policy described), a graph layer an agent can walk (`ontology_graph.py`), an agent that answers only from graph facts (`graph_agent.py`), and a before/after rerun of the 31 questions (31 of 31 right and clear, up from 1 clear). The v4 classes are unchanged |
| `heldout/` | A graded test set: 95 questions plus 30 fresh ones in six tiers (easy, medium, hard, very hard, tricky, trap), written and checked by a separate critic before scoring. It holds the scores per tier for each critique round and where each gap was (instance, class model or agent). Fresh questions, before fixes: 25 of 30 right; after: 30 of 30, and 95 of 95 |
| `notes/` | Working notes from the v3 and v4 builds: ownership contracts, decision logs, findings status, the type matrix. `v5-plan-not-started.md` is the planned next round, which has not been run |
| `history/` | Earlier drafts (v0 and v1, YAML) |

## Words used here

- **Base class**: a shared parent nobody fills in directly, such as `Routine` or `MeasureBase`. Design-pattern books call it abstract.
- **Fillable class**: a class you fill in, such as `Table` or `GlossaryTerm`. Design-pattern books call it concrete.
- **Instance**: filled-in data. `analytics-ontology-instance/` holds the full pharma example.

The old review reports in `reviews/` and the drafts in `history/` keep their original wording.

## The model in one paragraph

The layers are:
- SQL, as a typed tree with a sqlglot-based parser and a renderer;
- types, formats and engine profiles for 14 engines;
- physical tables and views;
- dimensional modelling;
- data engineering: transformations, materializations, quality checks, freshness and rollups;
- the semantic layer: measures, dimensions, entities and relationships;
- governance and knowledge: the glossary, disambiguation, stewardship, access rules, eval sets and fallback table ranking.

A stable `Catalog` facade gives agents a small API on top of these layers. Documents carry a semantic version and migrate automatically from v1 onward.

## Running it

```
cd canonical-model
python -m pip install "pydantic>=2.13" pyyaml "sqlglot>=30"
python -m pytest -q tests
```

The suite has 484 tests: 479 pass and 5 are skipped. The skipped tests need the SQL corpus.

To rerun the end-to-end test from the repository root:

```
python reviews/round4/e2e/run.py
```

To rebuild the full instance, check it, and rerun the before/after test:

```
python analytics-ontology-instance/build_instance.py
python analytics-ontology-instance/validate.py analytics-ontology-instance/pharma_full.yaml
python analytics-ontology-instance/run_compare.py
```

To run the graded test set and the conflict check:

```
python -I heldout/run_heldout.py -v
python -I heldout/run_heldout.py --questions questions_round2 -v
python -I analytics-ontology-instance/check_conflicts.py analytics-ontology-instance/pharma_full.yaml --db
```

To walk the graph from Python, run from the repository root:

```
import sys; sys.path[:0] = ['canonical-model', 'analytics-ontology-instance']
from canonical_model import load_document, Catalog
from ontology_graph import OntologyGraph
from gen_full import build
cat = Catalog(load_document(open('analytics-ontology-instance/pharma_full.yaml').read()))
g = OntologyGraph(cat, build())
g.find('FY2025'); g.explain('net sales'); g.path('pd.order_lines.net_sales', 'pd.ship_to.region')
```

The whole graph is also exported as `analytics-ontology-instance/pharma_full_graph.json`.

## SQL corpus (not included)

The parser was measured on about 5,600 SQL statements. They were taken from public benchmarks and repositories: Spider, BIRD mini-dev, TPC queries, the MetricFlow and sqlglot test suites, and the Apache Ossie spec. Those are third-party works under their own licences, so the corpus and the result dumps built from it are not in this repository.

To run the corpus tests, build `corpus.json` and `stress.json` and point `CAM_CORPUS_DIR` at their folder. Each file is a list of items with the SQL and its dialect. Set `CAM_FULL_CORPUS=1` to run the full corpus instead of a sample.

## Notes

- Scripts under `reviews/` were written for the working folders they ran in. Apart from the round 4 end-to-end test, they may need their paths adjusted.
- Test fixtures contain AWS's documented placeholder key `AKIAIOSFODNN7EXAMPLE`. It's used to check that the model refuses secrets, and it is not a real credential.
