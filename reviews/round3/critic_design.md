# CAM v3: design critic report, round 3

Snapshot: /root/rounds/r3/canonical-model (288 tests pass). Probes (run against the snapshot) are in /root/rounds/r3/critic_design/.

**Counts:** 2 critical, 12 major, 7 minor.

**Main theme:** v3 added the right concepts: grain, derived copies, lineage ranking, freshness, layers and engines. But several are stated in two to six places, and the code that should join them is missing or matches names by their last segment. So the owner's goal, "one concept → one governed answer at the right grain", is not yet met at run time, even though every class exists.

## 1. Round-2 findings: are the fixes real?

Probes confirm these fixes: D2-01 (a required link without a default is rejected), D2-02, D2-03, D2-04 (JC-3), D2-07, D2-08 (frozen; `model_copy` re-validates), D2-09, D2-15, D2-17 and D2-25. The tests also pass.

Regressions and partial fixes:

| R2 id | Status now | Evidence |
|---|---|---|
| D2-13 / J4 (exact resolution) | **Regressed.** Suffix matching is back in 9 places. | engineering.py:827, 1447–1457, 1640–1645; facade.py:400, 986; governance.py:287; analysis.py:389. Two probes show real damage: the DRV04 bypass and a false self-dependency (D3-04). |
| D2-05 / J7 (two-tier facade) | **Partial.** The stable tier leaks model types. | D3-11 |
| D2-16 / J5 (open/closed enums) | **Not extended to the new layers.** | 35 enums are unmarked, and 117 Literal choice fields sit outside J5 (D3-10). |
| D2-06 | Still partial. | Roles are fine now. The problem moved to `Dataset`, which is played twice per asset (D3-02). |

## 2. Findings

### Critical

**D3-01: Grain matching in fallback resolution never runs.** The facade builds candidates with `grain=getattr(e.obj, "grain_spec", None)` (facade.py:903), but no class has a `grain_spec` attribute. `GrainSpec.from_table_grain` is called only by a test.

Probe: `resolve_concept('fact_order_line', asked_grain=GrainSpec(entities=('product',), time_grain='month'))` returns both candidates with `grain_match='unknown'`, even though the FactTable role declares a TableGrain.

A second fault sits behind the first. If the grain were wired in, a TableGrain that lists only columns would compare `product_key` with the entity `product` and give `missing_entity`.

- Principle: the owner's explicit ask ("which serve grain"), and D-KN-FALLBACK and D-KN-GRAIN as written.
- Fix: the Information Expert, the dimensional role, supplies the grain.

```python
# facade: grain of a dataset = grain of the dimensional role(s) that play it
def _grain_of(self, e) -> K.GrainSpec | None:
    role = next((r for r in self._roles_on(e.path) if hasattr(r, "grain")), None)
    if role is None: return None
    ents = [self.path_of(self.resolve(x, "Entity")) for x in role.grain.entities] \
           or self._entities_for_columns(role, role.grain.columns)   # key column -> entity via SemanticModel bindings
    return K.GrainSpec(entities=ents, reachable=self._reachable(role), time_grain=role.grain.time_grain)
```

Also add a test that asks a month/product question and expects `exact` or `rollup`.

**D3-02: One concept has two governed identities: the asset and its relation.** `AssetBase` plays `Dataset`, `DerivationSource` and `LineageNode`, and so does the stored relation it writes (roles.py).

Probe: `resolve_concept('fact_order_line')` returns two candidates, `distribution_analytics.fact_order_line` (data_asset) and `warehouse.analytics.marts.fact_order_line` (relation), each with its own score. The scores split, too: query references count against the table path, while `depends_on` counts against the model.

Contracts, dimensional roles and semantic bindings may target either one. This is the same "near-duplicate living alongside" problem the article warns about, made by the model itself.

- Principle: single source of truth. The physical realisation should be a Bridge implementation, not a second abstraction.
- Fix: the asset is the canonical Dataset, and a relation that has `defined_by` collapses to that asset, just as a copy collapses to `derived_from`.

```python
def canonical(self, e):                       # facade, used by search, ranking, resolve_concept
    asset = self._defined_by(e.path)          # inverse of AssetBase.relation
    return self._entry(asset) if asset is not None else self._derived_home(e) or e
# Catalog check REF02: a contract/role/binding that targets a relation which has a defining
# asset -> warning "target the asset <name>"; RankingSignals keyed by canonical path.
```

### Major

**D3-03: One rollup is described in up to four places, and nothing checks that they agree.** The four places are:

- the `AggregateTable` role (TableGrain plus FactMeasure columns);
- `DerivedArtifact(aggregate_table|rollup)` (free-text grain words, `time_grain` and canonical measures);
- `DerivedArtifactKind.pre_aggregation`;
- `semantic.PreAggregationSpec`.

Probes: an artifact at day grain beside a role at month grain gives 0 findings, and role measures {quantity} beside artifact measures {net_sales} also give 0 findings.

D-INT-ROLLUP's own guidance ("Cube pre-aggregations are PreAggregationSpec") contradicts the `pre_aggregation` enum member, whose docstring says "Cube pre-aggregation".

- Principle: DRY, and the owner's rule that rollups are "derived mechanically, not alternatives".
- Fix:

```python
class AggregateTable(DimensionalRoleBase):          # thin role; WHAT is read from the artifact
    base_fact: Ref = link("FactTable")
    derived: Ref = link("DerivedArtifact", inverse="role")   # required; replaces DRV04's name match
    # grain/measures become read-only properties computed from derived.spec
# DerivedArtifactKind: drop `pre_aggregation` (MAJOR; migrate to PreAggregationSpec or rollup)
```

**D3-04: Checks match on the last name segment instead of resolving (a J4 regression).** Three probes show the damage:

- Removing the aggregate's DerivedArtifact while an unrelated cache has `built_by: agg_sales_monthly` gives **0 findings**. DRV04 passes because `rel.split(".")[-1] in built`.
- A staging model named `orders` that reads the source `erp.orders` is **rejected at load** with "a model cannot depend on itself" (engineering.py:827).
- The DAG cycle check (1447) and the facade's `_reference_counts` (986) use the same tail match.

- Principle: J4, and fail fast without false positives.
- Fix: every cross-object comparison goes through the resolver.

```python
key = lambda ref, role, scope=None: id(resolve(ref, role))            # identity, not spelling
built = {key(a.built_by, "DataAsset") for a in project.derived_artifacts if a.built_by}
# self-dependency: move from the field validator to check_project, comparing resolved identities
```

`derivation_covers` also compares raw ref strings, so `order_lines.net_sales` does not match `distribution.order_lines.net_sales`. Normalise both sides with `Catalog.path_of(resolve(...))`.

**D3-05: The time roll-up rule is written three times, and one copy is wrong.** The copies are `facade._ROLLS_UP`, `engineering._ROLLS_UP` and `knowledge.grain_match`, which uses the enum order.

Probe: a question at month grain against a table at week grain gives `GrainMatch.rollup`, which wrongly says it is compatible (weeks do not nest in months). Both tables also lack minute→hour and second→minute.

- Principle: Information Expert; the knowledge belongs to `TimeUnit`.
- Fix:

```python
class TimeUnit(str, Enum):
    ...
    def rolls_up_to(self, coarser: "TimeUnit") -> bool:   # exact nesting only
        return coarser in _NESTS[self]                      # week -> {} except via day; minute -> hour ...
```

**D3-06: Freshness can be stated in six places, with no precedence and no agreement rule.** The six are:

- `Documentation.freshness`;
- `Source.freshness` and `SourceTable.freshness` (FreshnessExpectation);
- `ServiceLevel(objective=freshness, threshold)` on assets, pipelines and ingestions;
- the `FreshnessCheck` spec;
- `RefreshPolicy.max_staleness` on a MaterializedView or PreAggregationSpec;
- `SourceConsistency.max_lag`.

On top of these, `ObservedState.latest_data_at` and `AnswerProvenance.data_freshness` report observed freshness. The example has both `max_lag` and a freshness check on the same rollup.

This contradicts D-ENG-07 ("freshness reuses FreshnessExpectation, not redefined").

- Fix: one promise per asset, with everything else either derived from it or enforcing it.

```python
class FreshnessExpectation(ValueObject):   # the ONE promise (absolute, vs the clock)
    ...
# ServiceLevelObjective: drop `freshness` (MAJOR) or validate threshold == asset expectation (FRS01)
# Documentation.freshness: remove; readers call freshness_of(obj) (asset > source default > None)
# FreshnessCheck.spec: Ref to the expectation instead of a copy
# SourceConsistency.max_lag -> rename max_lag_behind_source (relative), documented as a different fact
```

**D3-07: There are two lineage graphs and two meanings of "fan-out", and ranking ignores the declared DAG.**

- `engineering.table_lineage` returns unresolved string tuples (with `"system:object"` and bare model names) built from declarations.
- `LineageEdge` is a separate graph of stored edges.
- `knowledge.compute_ranking_signals` counts *distinct targets*, while `facade._reference_counts` counts *edges*, so 20 column edges count as a fan-out of 20.
- Neither one reads `depends_on`, so a plain dbt project has a fan-out of zero everywhere.

The owner's article puts lineage plus reference ranking at the centre of fallback resolution.

- Fix:

```python
def lineage_graph(cat) -> tuple[LineageEdge, ...]:
    """Union of declared (depends_on, streams, snapshots, derived_from/built_by: origin=declared),
    parsed (Query TableRefs: origin=parsed) and stored edges; ends resolved to canonical paths (D3-02)."""
fan_out = len({e.target for e in graph if e.source == p and e.is_table_level})   # one definition
```

**D3-08: The layer is declared three times, and the medallion tier twice.** The places are `Schema.layer` and `.medallion`, `WarehouseLayer.layer`, `.medallion` and `.schemas`, and `AssetBase.layer`.

Probe: a model with `layer: raw` whose relation sits in the marts schema gives only side-effect ENG03 messages ("raw may not read mart"), never "layer disagrees with schema".

`STAGE_FOR_LAYER` is keyed by bare strings, so it ignores the `layer_native` of `other`. T15 fixes only the choice of warehouse.

- Fix: the layer is declared once, on the WarehouseLayer that owns the schema. `layer_of(asset)` derives it from `asset.relation → schema → WarehouseLayer`. A declared `AssetBase.layer` is allowed only for ephemeral or relation-less models, and a validator (ENG12) reports any disagreement. Drop `Schema.medallion`.

**D3-09: The engine is named four ways on one DataSource, and contradictions are accepted.** The four are `engine: str` (required), `engine_profile: Ref`, `connection.engine: str`, and `dialect → Dialect.family / engine_profile`.

Probe: `engine='postgres', engine_profile='snowflake', connection.engine='bigquery'` validates. `profile()` silently picks Snowflake, and the only finding is a missing account.

`Dialect.supports` returns `Support.no` for an unknown capability, because the `Support` enum has no `unknown` member. That treats "we don't know" as "the engine can't".

- Fix: make `engine_profile` required, taking a string shorthand. Drop `engine` and `connection.engine` (MAJOR, with a migration). Keep Dialect only for rendering overrides. Add `Support.unknown`.

**D3-10: J5 (every enum declared open or closed) is not applied to the new layers.**

- 35 enums have no policy (enums.py), including `CheckStage`, `Criticality`, `SourceTier`, `LifecycleStatus`, `Capability`, `TypeFamily` and `MappingQuality`.
- 117 multi-value `Literal` fields act as closed enums outside J5. Several are open by nature: `Connector.tool`, `StreamIngestion.platform` (it has `other` but no `_native` field), `Exposure.exposure_type`, `Notify.channel` and `ApiExtract.auth_kind`. Adding a tool is then MAJOR.
- The five `AssetBase.layer` fields use the open `LayerKind` but have no `layer_native`.

- Fix: extend the invariant test.

```python
for enum in all_enums(): assert enum_policy(enum) is not None
for cls, f in literal_choice_fields(): assert f in CLOSED_LITERALS_ALLOWLIST   # else convert to @open_enum + *_native
for cls, f, e in open_enum_fields(): assert f"{f}_native" in cls.model_fields
```

**D3-11: The stable facade still leaks model classes.**

- `Catalog.additivity()` returns `functions.Additivity`, and `aggregate_functions()` returns `dict[str, AggregateFunction]`.
- `check_semantic_query` and `choose_rollup` take a model `SemanticQuery`, and `resolve_concept` takes `Any` for `asked_grain`, `routing` and `ranking`.
- The unstable `resolve`, `resolver` and `path_of` sit on the same class as the stable methods, so the boundary is marked only in docstrings.
- A MAJOR model change in `SemanticQuery` therefore breaks "stable" callers. This contradicts J7.
- Fix:

```python
@dataclass(frozen=True, kw_only=True)
class QueryRequest:  measures: tuple[str, ...]; group_by: tuple[str, ...] = (); time_grain: str | None = None
                     filters: tuple[str, ...] = (); grain_entities: tuple[str, ...] = ()
def choose_rollup(self, req: QueryRequest | Mapping) -> RollupChoice: ...   # adapter builds SemanticQuery inside
def additivity(self, measure: str) -> str: ...                               # DTO string
# move resolve/resolver/path_of/aggregate_functions to self.unstable; API 3.0.0 (MAJOR)
```

**D3-12: The v2→v3 migration does not carry the change in resolution meaning.** Probe (mig.py on the round-2 examples/sales.yaml): the file loads and round-trips, and the only report line is the timestamp_tz review. But `check_all` then gives **10 REF01 errors** (`revenue`, `order_count` and `region` no longer resolve).

J4 changed what an existing spelling means, which is a `change_meaning`, and that is MAJOR. D-SEMVER says every MAJOR change ships a migration. T17 leaves this to manual edits.

- Fix: add a document step that resolves each Ref with the v2 rule (a unique suffix) against the v2 document and rewrites it to the exact path. Ambiguous cases go to the report, never to a guess.

```python
def _step_exact_refs(doc):        # V3_DOCUMENT_STEPS, after the shape steps
    idx = _v2_suffix_index(doc)
    for holder, field, ref in _iter_refs(doc):
        hits = idx.get(ref)
        if len(hits) == 1 and hits[0] != ref: holder[field] = hits[0]
        elif len(hits) > 1: _note(f"{ref}: ambiguous under v2 rules {hits}")
```

**D3-13: Several decision rows say things the code or the examples do not do.**

- D-ENG-15 and D-PHY-01 say "contracts and dimensional roles cannot target a copy". But the shipped example puts `rollup_sales_monthly_contract` on the copy's table, and every `AggregateTable` role targets a copy's relation, because the copy's Table plays `Dataset`.
- D-PHY-10 says the relation kind is derived and "cannot drift". Probe: setting `agg_sales_monthly`'s materialization to `view` while its relation is a `Table` gives 0 findings.
- D-INT-ROLLUP contradicts `DerivedArtifactKind.pre_aggregation` (D3-03).
- D-KN-GRAIN's adapter is never wired in (D3-01).
- D-KN-TIER: `Stewardship.trust_tier` is read by nothing, and trust actually comes from the lifecycle status (`TRUST_BY_STATUS`). The row applies DRY to concepts that only look alike: where an answer came from is not how much an object is trusted.
- D-ENG-07 is contradicted by D3-06.

- Fix: correct D-ENG-15's claim to "the DerivedArtifact object is not a Dataset; its relation is, and only consistency checks may target it". Add ENG13 (materialization vs relation class). Drop `trust_tier`, or derive it.

**D3-14: DerivedArtifact derivation is under-specified.**

- (a) `derived_from` is a single Ref, but `spec.measures` may hold several. The example sets `derived_from: net_sales` while also storing `units_sold`, and nothing checks that the spec's members are reachable from `derived_from`.
- (b) `DerivationSpec.grain` is free text, which repeats the alternative D-DIM-02 rejected.
- (c) `spec.measures` links only to semantic `Measure` (roles.py: FactMeasure does not play it). So a rollup of a fact table in a warehouse with no semantic layer cannot be declared, and that is common in dbt-only shops.

- Fix:

```python
class DerivationSpec(ValueObject):
    grain: TableGrain                          # reuse; statement + entities/columns + time_grain
    measures: tuple[Ref, ...] = link("CanonicalMeasure", ...)   # role played by MeasureBase AND FactMeasure
# derived_from: optional; DRV07 = every spec member resolves under derived_from (or derived_from computed as their common owner)
```

### Minor

**D3-15: Units are stated three ways, and formats bypass formats.py.**

- `Column.unit` is the structured `UnitOfMeasure`, but `MeasureBase.unit` and `FactMeasure.unit` are `str`, and `unit_field` is `str` rather than a Field link.
- `Presentation.format: str` and `FileFormatSpec.date_format/timestamp_format: str` ignore `NumericFormat`, `TemporalPattern` and `TypeUse.formats` (D-FMT-06 says a CSV column's format belongs on the TypeUse).
- Fix: use `UnitOfMeasure | None` everywhere, make `unit_field = link("Field")`, and make `Presentation.format: FormatBinding | NamedFormatRef`.

**D3-16: The `StorageModel` enum is duplicated** (physical.py:300 and engines.py:98 are identical, and only one is closed). Fix: keep `engines.StorageModel` and re-export it.

**D3-17: Observations live inside definitions.** `ObservedState` sits on Ingestion, AssetBase and Pipeline. `LineageEdge(origin=observed)` and `RankingSignals` share the envelope with definitions, and no marker says which kind of file a document is. This weakens D-KN-OBS and T9.

Fix: move ObservedState into the observation collections (`asset_states`), give LineageEdge a definitions/observations split by origin, and add `CanonicalDocument.content: Literal["definitions","observations","mixed"]` plus `definitions: str | None` (a path) for observation files.

**D3-18: Forward compatibility and SemVer tooling are weak.**

- Probe: a 3.1 document with a new open-enum value or a new optional field fails in a 3.0 library with `enum`/`extra_forbidden` errors, not "the document is newer than the library".
- Open enums do not read unknown values as `other` plus `_native`.
- The bump is chosen by hand from `CHANGE_RULES`.
- Fix: compare MINOR as well in `_migrate`. Read unknown open-enum values as `other` and keep the native text. Make the release check diff `canonical-model.schema.json` against the previous tag and classify the diff automatically.

**D3-19: Names a newcomer will misread.**

- "Source" has eight meanings: SourceSystem, Source, SourceTable, SourceTier, `source_contract`, DerivationSource, RelationSource and `source_dataset`.
- `governance.Snapshot` (a Memento of a definition) sits beside SnapshotModel (dbt), periodic_snapshot and CloneKind.snapshot.
- `StoredRelationBase` is the base of View, which stores nothing.
- `DimensionalRoleBase` is the base of the Data Vault hub, link and satellite.
- `semantic.Fact` sits beside `FactTable`.
- Fix (renames are MAJOR, so batch them into 4.0 with aliases): `DefinitionSnapshot`, `CatalogRelationBase`, `TableRoleBase`, `SourceTier → KnowledgeTier`.

**D3-20: DerivedArtifact plays `LineageProcess`.** A copy is a dataset; the process is its `built_by` asset or the engine's refresh. OpenLineage keeps jobs and datasets apart. Fix: let it play `LineageNode` instead, and emit a declared edge `derived_from → materialized_as` via `built_by`.

**D3-21: Data-engineering concepts that are missing.** Each is cheap to add except data products, which is moderate:

- late-arriving facts and inferred dimension members (`DimensionTable.inferred_member_policy`);
- transformation unit tests with fixture rows (dbt unit tests);
- a bad-record quarantine or dead-letter target on ingestions;
- data product with output ports (mesh), which is moderate because it needs its own boundary rules.

## 3. Inheritance audit

All edges come from introspection of 620 classes (inh.py). `ValueObject` (314 subclasses) and `ModelElement`/`NamedElement` are roots of identity: keep them.

| Edge | Verdict | Reason |
|---|---|---|
| CamBase ← ValueObject, ModelElement | keep | The split between identity and value is sound. |
| ModelElement ← LineageEdge, UsageStat, Snapshot, RankingSignals, AnswerProvenance, EvalRun, CheckResult, CanonicalDocument | keep | These are records with an id and no name. |
| ModelElement ← EngineProfile, CanonicalTypeSpec, FamilySpec | doubtful | This is registry reference data, not document content; it gets an extensions bag and an id it doesn't need. A plain frozen ValueObject would do. |
| NamedElement ← 59 classes | keep | Things people search for. |
| NamedElement ← Dialect | change | It becomes a rendering override inside EngineProfile (D3-09). |
| Versioned, HasUnmodeled, LocallyNamed (traits); QueryExpressionBase ← 4; Routine ← 4; MeasureBase ← 2; SemanticField ← 4; TypeBase ← 17 shapes; MaskStrategyBase ← 10; AssertionBase ← 7 | keep | Each subclass passes Liskov. TypeBase uses one class per parameter shape with no SQL-type subtyping (D-TY-02 is right). The mask and assertion bases are Strategies. TimeDimension is correctly a sibling of Dimension. |
| Stewarded (trait) ← 41 | keep | Composition through one field. It is right on Column (for PII and classification). |
| StoredRelationBase ← Table, View, MaterializedView, ExternalTable | keep the edge, rename the base | View stores nothing (D3-19). |
| AssetBase ← SourceTable, TransformationModel, Seed, SnapshotModel | keep the edge, change the roles | The inheritance is fine; it is the `Dataset` role played by both the asset and its relation that is wrong (D3-02). |
| DimensionalRoleBase ← Fact/Dimension/Bridge/Aggregate | keep | Role Object (D-DIM-01). |
| DimensionalRoleBase ← Hub/Link/Satellite | doubtful | It is the right shape under the wrong name: Data Vault is not dimensional. Rename the base. |
| AggregateTable (as a role class) | change | Make it a thin role referencing the DerivedArtifact (D3-03). |
| facade.ObjectInfo ← MeasureInfo | keep | Keyword-only frozen DTOs, so adding a base field is safe. |
| DerivedArtifact (one class with a kind) | keep the class, change the kind enum | Drop `pre_aggregation` (D3-03). Its role change is D3-20. |
| CheckAttachment / QualityCheck(spec) | keep | Composition with a typed spec. T8: see below. |

## 4. The 17 open trade-offs

| # | Verdict | Note |
|---|---|---|
| T1 | Agree | |
| T2 | Agree | |
| T3 | Agree, after fixes | Tuning weights is meaningless while grain is dead (D3-01), fan-out has two definitions (D3-07) and scores split across asset and relation (D3-02). Fix those first, then run ablations. |
| T4 | Agree | The example misuses a contract for the internal consistency of a rollup. That should be plain QualityChecks attached through `SourceConsistency.checks`. |
| T5 | Agree | |
| T6 | Agree | But first remove the duplicates the model creates itself (D3-02, D3-03). After that, the "possible duplicate" advice is cheap: two canonical identities with an equal GrainSpec and equal measure sets. |
| T7 | Agree | Add `Support.unknown` and a `verified_on` date per fact. |
| T8 | Partly disagree | Require `dimension` only for `custom_sql` and `expression` specs, and derive it for typed specs. A redundant required field is a drift source, even with ENG08 checking it. |
| T9 | Agree, but enforce it | One envelope is fine only with a content marker and a `definitions` pointer (D3-17). Today a file can silently mix the two. |
| T10 | Agree | Fix the unit inconsistency (D3-15) independently. |
| T11 | Agree | |
| T12 | Partly disagree | Two classes are acceptable. But remove `DerivedArtifactKind.pre_aggregation` and make AggregateTable reference its artifact. The real duplication is role versus artifact, not pre-aggregation versus artifact. |
| T13 | Agree | |
| T14 | Agree | |
| T15 | Agree, but it is not enough | The link fixes which warehouse is used, not the layer being declared three times (D3-08). Do both in the same MINOR release. |
| T16 | Agree | |
| T17 | Disagree | Exact resolution is right, but asking owners to rewrite paths by hand breaks D-SEMVER. Ship the deterministic rewrite (D3-12). |

## 5. Completeness verdict

**Near complete in breadth; not complete in coherence.** Every concept a data or analytics engineer expects is present except those in D3-21. The remaining gaps are joins between concepts that already exist.

**Cheap fixes** (hours each, no trade-off; many are MINOR or bug fixes):

- D3-04: resolve instead of matching tails (a bug fix; it also unblocks valid documents).
- D3-05: `TimeUnit.rolls_up_to`.
- D3-10: J5 markings plus the invariant test (open Literals → enums is MAJOR, so batch it).
- D3-16: one StorageModel enum.
- D3-13: correct the decision text, add ENG13 and drop the unused `trust_tier`.
- D3-20: DerivedArtifact plays LineageNode.
- D3-18 (part): the MINOR version check and the release-time schema diff.
- D3-21: three of the four missing concepts.

**Moderate** (a day or two each; MAJOR where shapes change; one migration batch):

- D3-01: wire grain into ranking.
- D3-07: one lineage graph.
- D3-06: one freshness promise.
- D3-08: layer derived from the WarehouseLayer.
- D3-09: one engine identity.
- D3-11: DTO requests, API 3.0.0.
- D3-12: v2 reference rewrite.
- D3-14: TableGrain in DerivationSpec and a canonical-measure role.
- D3-15: units and formats.
- D3-17: observation placement.

**Significant trade-offs** (decide deliberately):

1. **Canonical identity, asset versus relation (D3-02).** Collapsing the relation into the asset gives one answer per concept. The cost: data stewards who think in warehouse tables (DBA-owned schemas, tables with no dbt model) see the asset as the "real" object, so every catalog import that has no project layer gets synthetic assets or must leave the relation canonical. The rule then becomes "the asset if one exists, else the relation", which is a little less simple to explain.
2. **Rollup unification (D3-03 and T12).** A thin AggregateTable role plus DerivedArtifact is cheap. Fully merging PreAggregationSpec into DerivedArtifact would lose the round-trip fidelity of Cube and AtScale (member paths with `via`, segments, lambda/rollup_join strategies) or make half the fields optional. I recommend stopping at the thin role.
3. **Lenient reading of open enums (D3-18).** Mapping unknown values to `other` lets 3.0 read 3.1 files, but it means a validating model accepts values it does not understand. That is a deliberate move from "fail fast" to "tolerant reader" at the edges only.
4. **Renames (D3-19) and dropping duplicate fields (D3-06, D3-09).** Each is MAJOR, and the value is clarity for newcomers and agents. Batch them into one 4.0 release with migrations, rather than drifting through several majors.

With the cheap and moderate items done, I would call the design layer complete for the owner's stated goal. The four trade-offs above are policy choices, not missing design.
