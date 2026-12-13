# FIXER integration notes (v3)

Tests: `cd /root/v3/canonical-model && python3 -I -m pytest -q tests/test_model.py tests/test_sql.py tests/test_parser.py`
-> 77 passed. Whole package: `python3 -I -m pytest -q tests/` -> 254 passed (TYPES, ENGINEERING, KNOWLEDGE included).
`canonical-model.schema.json` regenerated with `python3 -I export_schema.py` (rerun after any shape change).

## Done this round for other owners' asks
- ENGINEERING: `CanonicalDocument` now has `warehouses` and `data_projects`; MODEL_VERSION 3.0.0;
  `DerivationSource` added to cam_roles of SemanticModel, SemanticView, BaseMeasure/DerivedMeasure (Measure base).
  examples/engineering.yaml loads as a CanonicalDocument with zero reference findings. The facade planner reads
  `DerivedArtifact` (derived_from, spec.measures/dimensions/time_dimension/time_grain/filters, planner_visible) by
  duck typing; a data asset that builds a copy (`built_by`) or stores it (`materialized_as`) resolves to the
  canonical object (test_engineering_example_loads_and_derived_artifacts_are_planned).
- KNOWLEDGE: document collections added: disambiguation_rules, quality_checks, verified_queries, eval_sets,
  reference_documents, routing_policies, ranking_policies, co_change_rules, monitoring_signals, sanity_checks,
  stewardship_annotations (ObservationLog stays a sibling document, as recommended). Facade fallback resolution uses
  `DEFAULT_SOURCE_ROUTING` / `RoutingStep.effective_method` / `rank_candidates` / `RankingSignals`.
- TYPES: `__init__` exports `types`, `formats`, `engines` (and `analysis`).

## Still to do — the integrator
1. **Governance mixins (KNOWLEDGE ask 1).** core still has `Owned/Certifiable/Classified/Tagged/Governed`. Replace by
   `governance.Stewarded` in semantic, physical, dimensional, engineering; add `migrate_v2_governance` to
   `versioning.V3_STEPS` (append, it runs on plain dicts; steps must not enter `extensions`). Facade `certified`
   then reads `stewardship.certified` (facade `_info` uses getattr, so only the attribute name changes).
2. **Duplicates in semantic (KNOWLEDGE ask 3).** Remove `semantic.VerifiedExample` and `semantic.AIContext` in favour
   of `knowledge.VerifiedQuery` and `Stewardship.documentation`; the facade's curated tier
   (`_tier_curated_reference`) already reads VerifiedQuery and ReferenceDocument when present. Update sales.yaml
   (it uses one VerifiedExample) and add the migration mapping.
3. **Roles registry.** `core.ROLES["Bindable"] = {"UserAttribute"}` is interim: KNOWLEDGE should declare
   `cam_roles = {"Bindable"}` on governance.UserAttribute; then delete the entry. `knowledge.KNOWLEDGE_ROLES` and
   `engineering.ENGINEERING_ROLES` tables should move into cam_roles the same way.
4. **TYPES replacement.** core.DataType/TypeFamily/StructMember are still the v2-style class used by sql/semantic/
   physical. Switching to `types.DataType` (and `formats.TypeUse` on columns) is a MAJOR change: re-export from core,
   add a `V3_STEPS` step that calls `types.from_v2` on every dict under a `data_type`/`to`/`returns` key (with the two
   review warnings), regenerate the schema. `parse_sql.CamMapper.data_type` is the one parser function to switch.
5. **Physical migrations (ENGINEERING).** Append a step calling `physical.upgrade_v2_relation` for relation dicts and
   creating DimensionTable roles for v2 `scd_type`; report CTE references from contracts/bindings (now illegal).
6. **Facade resolution of warehouse roles** (ENGINEERING ask): `Catalog.resolve(ref, "DimensionTable")` follows J4
   (exact path, role checked at each scope). Verify against the stand-in resolver in tests/test_engineering.py and
   replace the stand-in with `Catalog` there.
7. **Cross-layer rule:** `SemanticModel.source` must not bind to a relation in `engineering.derived_relations(...)`;
   add it to `Catalog.check_project` (rule SEM05) or call `engineering.check_derived`.
8. **knowledge.yaml** is a multi-document YAML stream; `load_document` reads one document. Either split it or load
   each part.

## Breaking changes other owners' code may hit
- `link()` with no default is REQUIRED (D2-01). SQL nodes are `ValueObject` (no `id`). Every concrete class needs a
  unique `kind` (test_every_kind_is_unique checks core/sql/semantic/functions). `Query.statements` optional.
- Renamed SQL shapes (migration provided): Arithmetic->Operator; json operators -> PathAccess steps; ValuesRef ->
  DerivedTable(ValuesQuery); UnnestRef -> TableFunctionRef(calls=[unnest]); grouping kinds grouping_expr /
  grouping_set / empty_grouping; WindowCall.function kind window_function_call; TimeTravel.mode; RowLimit.limit_by ->
  QueryBlock.limit_by; Insert conflict -> ConflictClause; MergeClause.match; ColumnDefinition.constraints.
- Semantic: view members `member:` (MemberPath), Presentation.visibility, NonAdditiveSpec single, KeyPair carries
  match/range_end, GrainDuration.grain, DerivedMeasure inputs live in the calculation's MeasureInput slots.
- Facade API 2.0.0: stable DTOs (frozen, keyword-only); model objects only through `Catalog.unstable`.
