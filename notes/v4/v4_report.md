# CAM v4 report (COHERENCE)

State: model 4.0.0, facade API 3.0.0. Whole suite `python3 -I -m pytest -q tests`: 484 passed. Schema regenerated
(canonical-model.schema.json current, 551 definitions). All four examples load with zero check_all findings; every round-2
critic vendor file and the round-2 sales v2 example migrate automatically (sales: 0 findings; the remaining findings on
edge/snowflake are the critics' planted errors: the `retail_wek` typo and the undeclared principal `Ana`).

## Lead's decisions, as built
1. Identity = the relation; `AssetBase.produces`; facade maps assets to relations everywhere.
2. One rollup home, DerivedArtifact (PreAggregationSpec removed, AggregateTable a thin `derived` reference); one rule
   `Catalog.can_answer` used by `choose_rollup` and DRV09 (kept-dimension filters, semi-additive recipes, exact vs
   approximate distinct, derived measures by parts, look-back windows, weekly never monthly).
3. One home each: freshness (Stewardship.freshness), lineage (Catalog.lineage_graph incl. copy and semantic-model edges;
   knowledge graph a view), layer (WarehouseLayer/Schema.layer, ENG12), engine (DataSource.engine_profile; Dialect gone),
   time grain (types.rolls_up_to; core forwards), semi-additivity (functions.SemiAdditiveChoice incl. average).
4. Exact resolution only; explicit scope rules; v3 suffix spellings rewritten by the migration.
5. Every enum open or closed; tolerant reader for open enums.
6-8. Grain end to end, governed concept resolution and answer-time access: KNOWLEDGE's `resolve_in_catalog`, called by
   `Catalog.resolve_concept` (one implementation); LIN01 PII propagation is a warning (open trade-off T18).
9. Deferred items recorded with recommendations in DECISIONS.md (T19-T22, T24).
10. Engine facts: TYPES (verified_against, needs_recheck; T23).

## Files
- DECISIONS.md: v3 rows kept with bold v4 corrections (23 rows), new "v4 decisions" (COHERENCE, TYPES, KNOWLEDGE rows),
  "v4 changes", open trade-offs T12 closed and T18-T25 added. SQL's rows to be merged when SQL finishes.
- findings_status_COHERENCE.md: the file write was refused by the harness; its content went to the lead in the
  hand-off report (D3: 17 fixed, 3 partly, 1 deferred; M3: 17 fixed incl. KNOWLEDGE-owned, 3 partly, 2 deferred; L3 COHERENCE items:
  3 fixed, 3 partly).
- notes: decisions_COHERENCE.md, integration_COHERENCE.md (DONE), findings_status_KNOWLEDGE.md (written for KNOWLEDGE).

## Open / deferred (see findings status and DECISIONS T19-T25)
Tier bins, sessionization, reporting_timezone(query), fiscal grain_to_date alignment check, dbt hooks/grants, SCD history
column type check, CDC apply-changes and table_format defaults, data products, effective-dated definitions, a full binder,
phrase normalisation, observations out of definitions.
