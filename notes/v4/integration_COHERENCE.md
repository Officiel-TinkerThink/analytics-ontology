# COHERENCE integration notes (v4) — renames, homes and asks

Status: DONE (v4 final). Everything below is in the code; suite green. Final changes in the resumed session:
- `Catalog.lineage_graph()` now carries copy edges (derived_from -> materialized_as relation, via `copy`) and semantic-model
  edges (source relation -> model, via `semantic_model`): KNOWLEDGE's graph is a view plus stored-edge kinds (KNOWLEDGE ask 3).
- `check_knowledge` passes KNOWLEDGE's rule codes and severities (`knowledge_finding_records`).
- `resolve_concept` delegates to `knowledge.resolve_in_catalog`; facade copies of access/grain/reference counts deleted.
- `core.TimeUnit.rolls_up_to` / `grain_rolls_up` forward to `types.rolls_up_to` (TYPES ask 1); migration drops
  `connection.engine` into `engine_profile`, reporting a disagreement (TYPES ask 2).
- v2 Cube column masks: `member_masking.includes` become member targets.
- SQL: nothing new asked; decisions_SQL.md rows go into DECISIONS.md 'v4 decisions' when SQL finishes.

## Homes COHERENCE owns (use these, do not duplicate)
- Time-grain lattice (now TYPES' `types.rolls_up_to`; core forwards): `core.TimeUnit.rolls_up_to(coarser) -> bool` (exact nesting only: week never into month/quarter/year;
  nanosecond..second..minute..hour..day..month..quarter..year..decade..century..millennium; day->week ok) and
  `core.grain_rolls_up(stored: Grain, asked: Grain) -> bool` (custom grains: only equal, or a custom grain whose
  `base` rolls up). TYPES/KNOWLEDGE: please import these instead of an own order table (knowledge `_UNIT_ORDER`,
  knowledge.grain_match `rollup` for week->month is wrong). If TYPES already ships a lattice, tell me and I delegate.
- "Can this copy answer?" rule: `facade.Catalog` (stable `can_answer(artifact, QueryRequest)` / `choose_rollup`);
  `engineering.derivation_covers` is REMOVED (it disagreed with the planner, L3-07).
- Semi-additivity vocabulary: `functions.SemiAdditiveChoice` (first, last, min, max, average) used by
  `semantic.NonAdditiveSpec.choose` and `dimensional.FactMeasure.over_time`.
- Lineage graph: `facade.Catalog.lineage_graph()` (declared depends_on / snapshots / ingestion streams /
  derived_from+built_by, parsed Query TableRefs, stored LineageEdges; ends resolved to canonical RELATION paths).
  Fan-out = number of distinct table-level downstream targets (one definition).
- Layer: `engineering.layer_of(asset, resolve)`: relation's schema -> WarehouseLayer listing it -> Schema.layer ->
  the asset's own declared layer (only meaningful for relation-less models). ENG12 = disagreement.

## Renames / removals in 4.0.0 (all migrated automatically v3 -> v4 by versioning._v3_to_v4)
- `semantic.PreAggregationSpec` REMOVED -> `engineering.DerivedArtifact(artifact_kind=pre_aggregation)`;
  `SemanticProject.pre_aggregations: tuple[DerivedArtifact, ...]`.
- `DerivedArtifact.derived_from` optional for pre_aggregation (home = model of its measures);
  `DerivedArtifact.consistency` and `refresh` optional except where the kind needs them;
  `SourceConsistency.max_lag` -> `max_lag_behind_source`.
- `DerivationSpec.grain`: `TableGrain` (a plain string is read as the statement); `DerivationSpec.dimensions`
  items are member paths (string shorthand, optional `via`).
- `dimensional.AggregateTable`: thin role; `grain` and `measures` REMOVED (read from its DerivedArtifact);
  new `derived: Ref(DerivedArtifact)`.
- `AssetBase.relation` -> `AssetBase.produces` (decision 1). A read-only property `relation` stays as an alias
  for readers (KNOWLEDGE/SQL code that does getattr(obj, "relation") keeps working).
- `physical.Dialect` REMOVED (folded into the EngineProfile); `CanonicalDocument.dialects` REMOVED;
  `DataSource.engine` and `DataSource.dialect` REMOVED; `DataSource.engine_profile` REQUIRED (string id).
- `physical.StoredRelationBase` -> `CatalogRelationBase` (alias kept); `dimensional.DimensionalRoleBase` ->
  `TableRoleBase` (alias kept); Data Vault roles keep the base under its new name.
- `physical.StorageModel` is `engines.StorageModel` re-exported (one enum).
- `Schema.medallion` REMOVED (medallion lives on WarehouseLayer).
- `engineering.ServiceLevelObjective.freshness` REMOVED: freshness is one `governance.FreshnessExpectation`
  on `AssetBase.freshness` (was SourceTable only); SLO freshness entries migrate into it.

## Asks
- TYPES: (1) add `Support.unknown` (Dialect.supports returned `no` for unknown); (2) `ConnectionSettings.engine`
  duplicates `DataSource.engine_profile`: please make it optional/remove it; until then COHERENCE reports ENG14 when
  it disagrees; (3) keep `engines.StorageModel` as the one enum; (4) if you add a grain lattice, use/forward to
  `core.TimeUnit.rolls_up_to` (TimeUnit lives in core.py).
- KNOWLEDGE: (1) `Documentation.freshness` duplicates `FreshnessExpectation`; please remove or derive it;
  (2) `grain_match`: use `core.grain_rolls_up` (weekly never answers monthly), and add a snapshot/semi-additive
  flag so an all-time total from a daily snapshot is not `rollup`; (3) a layer signal in RankingCandidate /
  RankingWeights (mart/gold > intermediate > staging > raw); COHERENCE passes `layer` (LayerKind value) when the
  field exists; (4) the facade will call your concept-resolution entry point (glossary, disambiguation, stewardship
  annotations) and `effective_access` — tell me the function names/signatures in integration_KNOWLEDGE.md.
- SQL: `analysis.py:389` suffix match (decision 4) is yours; please remove.
