# ENGINEERING integration requests (for the integrator and other owners)

## FIXER — document.py
- Add collections: `warehouses: tuple[Warehouse, ...]` (dimensional.Warehouse) and `data_projects: tuple[DataProject, ...]`
  (engineering.DataProject). examples/engineering.yaml already uses these two top-level keys plus data_sources, contracts,
  lineage, projects. Bump MODEL_VERSION to 3.0.0 (the example declares "3.0.0").
- ROLES (or move to cam_roles): `Dataset` = {Table, View, MaterializedView, ExternalTable, SourceTable, Seed, SnapshotModel,
  TransformationModel} — never CommonTableExpression and never DerivedArtifact (D-PHY-01, D-ENG-15). All but the semantic
  ones already declare it via cam_roles.
- New roles used by my links: `DerivationSource` (canonical things a copy may derive from) = stored relations + engineering
  assets (declared via cam_roles) + {SemanticModel, SemanticView, BaseMeasure, DerivedMeasure} (please add "DerivationSource"
  to their cam_roles or to core.ROLES; see `engineering.ENGINEERING_ROLES`). `DataAsset` = engineering assets (declared).
  `DimensionalRole`, `DerivedArtifact` declared on my classes.
- `LineageProcess` gains Ingestion, TransformationModel, SnapshotModel, Pipeline, DerivedArtifact (declared via cam_roles);
  `LineageNode` gains SourceTable, Seed, SnapshotModel, TransformationModel (declared).
- Facade resolution: resolve(ref, "DimensionTable"/"FactTable") must find warehouse roles (`wh.dim`, `wh.mart.role`, and
  mart-local names from inside the mart) even when a TransformationModel of the same name exists (dim_date is both a model
  and a dimension role). tests/test_engineering.py has a stand-in resolver showing the expected behaviour.

## FIXER — facade planner (aggregate awareness)
- Rule: when answering a SemanticQuery, agents resolve concepts to the canonical object only. The planner may then pick a
  DerivedArtifact `a` where `a.planner_visible`, `derivation_covers(a, measures=..., dimensions=..., time_grain=...,
  filters=...)[0]` is true, every requested measure is additive across the dropped dimensions (semantic Additivity), and
  `a.consistency.max_lag` is not exceeded by the artifact's observed state. Pick the smallest qualifying artifact; else the
  canonical model. Record in AnswerProvenance that a copy was used and which canonical object it derives from.
- `semantic.PreAggregationSpec.materialized_as` relations should be declared as DerivedArtifacts with
  `artifact_kind: pre_aggregation`; long term, PreAggregationSpec could become the semantic-side view of a DerivedArtifact
  (same grain/measures/refresh) — suggest merging to avoid two definitions.
- `SemanticModel.source` must not bind to a relation in `engineering.derived_relations(project)` (a model binds the
  canonical fact, never its rollup). Please add this to the cross-layer integrity checks (or call `check_derived`).

## KNOWLEDGE — governance.py
- Already aligned: I import `CheckStage`, `Criticality`, `STAGE_RANK`, `STAGE_FOR_LAYER`, `FreshnessExpectation` and reference
  QualityCheck/DataContract by link. Thank you for `CompletenessCheck` (used in the example).
- LineageEdge: please add optional `facets: tuple[VendorExtension | OpenLineageFacet]` (OpenLineage column-lineage,
  schema, dataQualityMetrics facets) and `job: LineageIdentity`-compatible namespace/name, so edges imported from
  OpenLineage keep their identity. `engineering.LineageIdentity(namespace, name)` is the naming value object to reuse.
- Ranking signals for fallback resolution: lineage fan-out can be computed from `engineering.table_lineage(project)`;
  relation kind from `engineering.relation_kind_of`; grain from FactTable/AggregateTable `grain` (dimensional.TableGrain)
  and DerivedArtifact.spec.grain. Rank copies (DerivedArtifacts) BELOW their canonical source always.
- Stewardship.criticality vs my `criticality` field on Ingestion/AssetBase/Pipeline: when the metadata part is wired into
  these classes, drop mine and read Stewardship (decision row trade-off 4).
- RowCountCheck.compare_to and CompletenessCheck.expected_keys_from link "Relation"; a source-system count (outside the
  warehouse) cannot be referenced — consider an optional `expected_from_ingestion: Ref[Ingestion]` so a completeness check
  can compare landed rows with the extract's reported count.

## TYPES
- DataSource.engine_profile links `EngineProfile`; DerivedArtifact.engine links `EngineProfile` (cache/extract engines:
  Cube Store, Tableau Hyper, Power BI import). Please include those engines in the registry.
- physical.FileFormatKind / TableFormatKind / CompressionCodec stay in physical.py (storage formats). If formats.py also
  enumerates file formats, one should import the other — tell me which you prefer.

## v2 -> v3 migrations of physical shapes (versioning.py, FIXER)
- `physical.upgrade_v2_relation(rel) -> (rel, scd_type)`: moves `partitioning` (method/keys/granularity -> PartitionField
  transforms) and `clustering` into `storage`; removes `Table.scd_type` and returns it so the migrator creates a
  `DimensionTable` role (`scd_type`, relation = that table) in a Warehouse (conformed if unsure). Validity columns cannot
  be inferred: the migrator should emit a warning and leave the dimension as type 1 unless `valid_from/valid_to` columns
  exist by name.
- `Column.generated` (v2 string) and `ExternalTable.file_format` (v2 string) are accepted and wrapped on load; no migration.
- `MaterializedView` with v2 `refresh: {strategy: ...}` unchanged; Snowflake dynamic tables imported as MV with
  `strategy: max_staleness` (RelationKind derives `dynamic_table`).
- References to CTEs from contracts/bindings (allowed in v2 via `RowSource`) now fail: the migrator should report them.

## Test status
- tests/test_engineering.py: 26 passed. Other suites currently fail in test_model.py on semantic/sales.yaml and
  user_attributes schema changes that are not in my files.
