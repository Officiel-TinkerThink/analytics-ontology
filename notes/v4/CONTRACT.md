# CAM v4 build contract (read before editing)

Working copy: /root/v4/canonical-model (package `canonical_model`, Pydantic 2.13, frozen models; 288 tests pass at start).
Snapshot of v3 for diffing: /root/rounds/r3/canonical-model. Round-3 reports: /root/rounds/r3/critic_design.md (D3-xx),
critic_semantic.md (M3-xx), critic_layers.md (L3-xx), critic_sql.md (S3-xx); scripts under /root/rounds/r3/critic_*/.
Run Python as `python3 -I`. Install nothing. Never touch /mnt/project-files or /root/rounds. No messaging tools.
Version target: MODEL_VERSION 4.0.0 (renames and removed duplicate fields batched into this one MAJOR, with AUTOMATIC migration).

## File ownership (edit only your files; ask others through /root/v4/notes/integration_<NAME>.md)
- SQL: sql.py, parse_sql.py, analysis.py, tests/test_sql.py, tests/test_parser.py (+ new render_sql.py and its test)
- TYPES: types.py, formats.py, engines.py, canonical_model/data/, tests/test_types.py
- KNOWLEDGE: governance.py, knowledge.py, stewardship.py, tests/test_knowledge.py, examples/knowledge*.yaml
- COHERENCE: core.py, semantic.py, functions.py, facade.py, versioning.py, document.py, __init__.py, physical.py, dimensional.py,
  engineering.py, export_schema.py, tests/test_model.py, tests/test_engineering.py, tests/test_integration.py, examples/sales.yaml,
  examples/engineering.yaml, DECISIONS.md
Shared names stay stable unless COHERENCE renames them with a migration step and announces it in notes/integration_COHERENCE.md.
Every owner: decision rows to notes/decisions_<NAME>.md (id, decision, alternatives, why, principle); finding status to
notes/findings_status_<NAME>.md (each round-3 id in your area: fixed / partly / deferred + why). Write notes early, update as you go.

## Lead's decisions on round-3 trade-offs (apply)
1. Canonical identity: the RELATION an agent queries (table/view) is the identity agents resolve to. A transformation model (dbt model)
   PRODUCES a relation (link `produces`); usage and lineage signals attach to the relation; the model is not a second candidate.
2. Rollups: ONE definition. engineering.DerivedArtifact is the single home for rollups, aggregate tables, pre-aggregations, caches,
   extracts. The dimensional aggregate-table role becomes a thin reference to its DerivedArtifact; semantic.PreAggregationSpec is
   replaced by DerivedArtifact (kind=pre_aggregation, relation optional). One "can this copy answer the query" rule, in one place
   (COHERENCE, facade/planner), reused by engineering checks; it must handle grain, filters on kept dimensions only, additivity incl.
   semi-additive snapshot dates, distinct counts (exact vs approximate), derived measures by components, look-back windows.
3. One home per fact: freshness (one FreshnessExpectation type, referenced elsewhere), lineage (one graph; dbt dependencies feed it),
   layer (declared once), engine (one EngineProfile reference per data source; Dialect folded into the profile), time-grain roll-up
   table (one calendar/grain lattice in types or semantic, used by knowledge grain matching), semi-additivity (one description, able
   to say last/first/min/max/avg over time). Remove the duplicates; add consistency checks where two views of a fact must agree.
4. Exact resolution everywhere: no last-segment/suffix matching anywhere (grep for it). Bare names inside a scope resolve in that
   scope by explicit rules (e.g. relationship model refs resolve within their project). v3→v4 migration rewrites paths automatically.
5. Open enums: tolerant reader — unknown values of OPEN enums are accepted and preserved (other + native text); closed enums reject.
   Mark every enum and every Literal choice field open or closed.
6. Grain is wired end to end: tables/facts declare grain; knowledge grain matching uses it (via the one grain lattice); fallback
   ranking uses grain match and model layer (prefer marts/gold over raw); weekly never answers monthly.
7. Concept resolution reads the glossary, disambiguation rules and stewardship (certified/canonical/deprecated) before anything else.
8. Access policies are applied at answer time: row filters, masking, return-SQL-only. Lineage propagation of PII is a WARNING only (not
   enforcement) — record as an open trade-off for the owner.
9. Deferred to the owner as significant trade-offs (don't build, record in DECISIONS.md open trade-offs): effective-dated metric
   definitions; a full name binder with case folding per engine (do the cheap part: keep names as written + quoting flags);
   streaming beyond a minimal streaming-table materialization with a watermark; phrase normalisation (left to the agent).
10. Engine facts: correct the wrong cells; mark each profile with a `verified_against` doc URL + date; record that they need periodic
   re-checks.
