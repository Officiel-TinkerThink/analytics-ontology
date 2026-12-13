# CAM v5 build contract (read before editing)

Working copy: /root/v5/canonical-model (package `canonical_model`, Pydantic 2.13, frozen models; 484 tests pass at start:
`cd /root/v5/canonical-model && timeout 600 python3 -I -m pytest -q tests`). v4 snapshot for diffing: /root/rounds/r4/canonical-model.
Round-4 reports (your task list): /root/rounds/r4/critic_design.md (D4-xx), /root/rounds/r4/e2e_report.md (E4-xx, scripts in
/root/rounds/r4/e2e/: agent.py, questions.py, pharma.yaml — reuse them to verify your fixes), /root/rounds/r4/coverage_report.md
(C4-xx, scripts in /root/rounds/r4/coverage/).
Run Python as `python3 -I`. Install nothing. Never touch /mnt/project-files or /root/rounds (read only). No messaging tools.
Version target: MODEL_VERSION 5.0.0 (renames and field-type changes batched into this MAJOR, with AUTOMATIC v4->v5 migration written by
INTEGRATION afterwards from your notes). Work efficiently: there is a usage budget. Run only your own tests while working; run the full
suite once at the end.

## File ownership (edit only your files; ask others through /root/v5/notes/integration_<NAME>.md, read the others' notes)
- SQL: sql.py, parse_sql.py, render_sql.py, analysis.py, functions.py, tests/test_sql.py, tests/test_parser.py, tests/test_render.py
- TYPES: types.py, formats.py, engines.py, core.py, canonical_model/data/, tests/test_types.py
- SEM: semantic.py, knowledge.py, governance.py, stewardship.py, facade.py, document.py (not MODEL_VERSION), examples/sales.yaml,
  examples/knowledge*.yaml, tests/test_model.py, tests/test_knowledge.py, tests/test_integration.py
- ENG: physical.py, dimensional.py, engineering.py, examples/engineering.yaml, tests/test_engineering.py
- INTEGRATION (runs after the four): versioning.py, export_schema.py, __init__.py, MODEL_VERSION, DECISIONS.md, schema export,
  cross-module fixes reported in the integration notes, full suite.
New test files are fine if prefixed with your name (e.g. tests/test_sem_v5.py).

Every owner writes, early and as you go:
- notes/decisions_<NAME>.md: decision rows (id D-<NAME>5-nn | decision | alternatives | why | principle).
- notes/findings_status_<NAME>.md: each round-4 id assigned to you: fixed / partly / deferred + why + test name.
- notes/migration_<NAME>.md: every rename, removed field or changed field type, with the exact v4 -> v5 rewrite INTEGRATION must do.
- notes/integration_<NAME>.md: requests to other owners and announcements of new shared APIs.

## Cross-owner APIs (agree via notes; the provider writes it first, early)
- TYPES provides ONE grain API (D4-02): one grain vocabulary (Grain.unit values = the lattice's grain ids, including custom/fiscal
  grains from a project calendar), `rolls_up_to(fine, coarse, calendar=None)` as the only roll-up rule, core.grain_rolls_up deleted or
  delegating. A custom grain never inherits edges by name. SEM switches facade/knowledge callers to it.
- TYPES provides UnitOfMeasure parsing (`parse_unit(str)`, ISO currency, %, counts, physical units) and `units_compatible`; SEM and
  ENG change measure/column unit fields to the structured type (D4-13) and add the unit agreement check.
- ENG provides the TransformationKind vocabulary (one open enum, D4-10) in engineering.py; SEM switches governance to it.
- ENG adds the measure->column mapping on DerivedArtifact (E4-04) and its check; SEM's planner (`can_answer`) uses it.
- ENG owns the semi-additive FactMeasure; SEM adds the cross-layer agreement check (D4-03) in semantic/facade.

## Lead's decisions (apply)
1. Open trade-offs the lead settles now (build them): T15 (DataProject.warehouse link), T17 (fix the text), T21 cheap part
   (table_format default on WarehouseLayer/Schema), T24 cheap part (SCD history-column type check, fiscal grain_to_date alignment,
   reporting_timezone on the query), T6 "possible duplicate" advice (same TableGrain + measure set, advice only), T7+T23 merged
   (needs_recheck warns in CI, never fails).
2. Still the owner's (don't build; INTEGRATION records them): T18 PII enforcement via lineage, T19 effective-dated definitions
   (C4-23), T20 full binder, T21 CDC/streaming scope, T24 data products, E4-01 SQL generation from the semantic layer (see 3),
   C4-12 own parser, OpenLineage run history, Oracle MODEL.
3. E4-01: the model stays a model, not a compiler. Make the gap small and explicit instead: SEM adds a `QueryPlan` the planner returns
   (chosen relation, join path with fan-out-safe strategy per measure, grouping, filters incl. row-level security filters, semi-additive
   strategy, time window with inclusive/exclusive bounds, currency conversion step, SCD as-of rule) that a compiler can follow
   mechanically, plus a conformance eval spec (the round-4 question set shape) any agent's SQL must pass. Building a full SQL
   compiler stays an owner decision.
4. Security first: row filters must follow the answer (E4-02): every access rule on any dimension/entity reached by the plan is in the
   plan; a filter that renders to constant FALSE or a dangling reference is a check finding, not silent.
5. Renames (D4-14) are allowed in this MAJOR: rename when the critic's case is clear (SourceTier -> TrustTier, governance.Snapshot ->
   DefinitionSnapshot, semantic.Fact -> RowField or similar; one name for "the relation a thing produces"). Record each in
   notes/migration_<NAME>.md. Don't rename for taste.
6. Guidance (D4-05/E4-07): every class a person or AI authors (not SQL tree nodes the parser fills) gets a docstring guidance line, and
   key fields get field guidance via stewardship.ai_hint. Owners write guidance for their own modules. Test: every authored class in
   your modules has guidance.
