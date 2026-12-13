# CAM v4: design critic report, round 4

Scope: snapshot /root/rounds/r4/canonical-model (model 4.0.0, API 3.0.0). I ran the suite (484 passed) and probed the code with small scripts in /root/rounds/r4/critic_design/ (intro.py, inh.py, fields.py, p1–p11.py). Every claim below comes from a probe unless marked "read".

## 1. Round-3 findings: are the fixes real?

| Finding | Verdict | Evidence |
|---|---|---|
| D3-01 grain wired into ranking | **Fixed** | `resolve_concept('inventory', grain='day')` gives grain_match `rollup`/`snapshot_rollup` and layer `mart` over `staging`/`raw`. |
| D3-02 one identity (the relation) | **Fixed, small residue** | Candidates are relations. An ephemeral model (no relation) is still offered as a candidate (D4-08). |
| D3-03 one rollup home | **Fixed, small residue** | One DerivedArtifact, one `can_answer`. Weekly never answers monthly, and filters on members that aren't kept are refused. `AggregateTable.base_fact` is an unchecked second statement of what the rollup summarises (D4-07). |
| D3-04 suffix matching | **Fixed in the grep sense, regressed in substance** | The only suffix match left is in the v3 migration, which is intended. But `Catalog.resolver()` tries every project and warehouse as a root, so a bare name in project A resolves to project B (D4-01). |
| D3-05 one time roll-up rule | **Partly fixed** | TimeUnits go through `types.rolls_up_to`. Custom and fiscal grains still have a second rule in `core.grain_rolls_up`, and the two disagree (D4-02). |
| D3-06 freshness, one home | **Fixed** | `Stewardship.freshness`. `FreshnessCheck` defaults to the promise. `loaded_at_field` must equal `timestamp_field` (validated). |
| D3-07 one lineage graph | **Fixed, small residue** | One `Catalog.lineage_graph()`. It still emits a duplicate node per stored copy, plus unresolved bare names as nodes (D4-09). |
| D3-08 layer declared once | **Partly fixed** | The layer can still be stated in three places (WarehouseLayer, Schema.layer, AssetBase.layer), with a precedence order. A Schema.layer that contradicts its WarehouseLayer gives no finding, and the shipped example declares both (D4-06). |
| D3-09 one engine | **Fixed** | `connection.engine: bigquery` against profile `snowflake` gives ENG14. |
| D3-10 open/closed enums | **Fixed in Python, not in the schema** | 137 enums: 135 marked; `formats.TextEncoding` is unmarked and allow-listed in the test. The JSON Schema gives no open/closed marking and rejects values the Python model accepts (D4-04). |
| D3-11 DTO-only stable tier | **Fixed, minor leak** | DTOs throughout. `lineage_graph()` returns model `kind` strings (`transformation_model`, `derived_artifact`). The deprecated aliases emit no DeprecationWarning. |
| D3-12 / migrations | **Fixed** | The four r3 examples load, round-trip and resolve. One side effect: the r3 engineering example now gets a DRV08 error, and the migration report says nothing about it (D4-16). |
| D3-13 decision text | **Partly fixed** | Several open trade-off rows are stale or duplicated (D4-17). |
| D3-14 DerivationSpec | Fixed | `grain: TableGrain \| str`; period agreement is validated. |
| D3-15 units stated three ways | **Not fixed and not recorded** | `Column.unit` is structured, but `MeasureBase.unit`, `FactMeasure.unit`, `VerifiedAnswer.unit` and `ValidRange.unit` are still `str` (D4-13). |
| D3-16 StorageModel | Fixed | — |
| D3-17 observations | Fixed as far as decided | `content` and `definitions` markers exist; the rest is T25. |
| D3-18 versioning | Fixed | A newer MINOR or MAJOR document is rejected with a clear message. |
| D3-19 misleading names | **Partly fixed, rest unrecorded** | The bases were renamed. `SourceTier`, `governance.Snapshot` and `semantic.Fact` were not renamed, and no row says why (D4-14). |
| D3-20 DerivedArtifact as node | Fixed | It plays LineageNode, not LineageProcess. |
| D3-21 missing DE concepts | Mostly fixed | Added: inferred-member policy, transformation unit tests, stream dead-letter. Data products are T24. |

The COHERENCE findings-status file is not in the snapshot (its write was refused). The only record of D3 statuses is the lead's report, which counts "17 fixed, 3 partly, 1 deferred". That count doesn't match the table above.

## 2. Findings

### Major

**D4-01: The engineering resolver searches every project, so exact resolution breaks across projects.** `Catalog.resolver()` (facade.py:421) has no caller scope. It tries the root, then each data project, warehouse and mart, and accepts a single hit anywhere. ENG01, ENG03, ENG12, ENG13 and DRV use this resolver.
- Probe p5 uses two projects that each have `stg_orders`, and project A has no `dim_x`. `proj_a.fct.depends_on [stg_orders, dim_x]` gives:
  - ENG01 "stg_orders does not resolve": the local name fails because two projects define it.
  - `dim_x` resolves silently to `proj_b.dim_x`, while REF01, from the scoped `Catalog.resolve`, correctly says it has 0 matches.
  - The lineage graph gets a bare node `'dim_x'`.
- So two resolution rules coexist and give opposite answers, and the cross-project leak is the "unique anywhere" behaviour that J4 and decision 4 removed.
- Fix (cheap): give the resolver the holder's scope (`resolve(ref, role, scope)`), try `local_name` and then the root only, and make cross-project references explicit (`proj_b.dim_x`). The lineage graph should report an unresolved end as a finding, not add it as a node.

**D4-02: The "one grain lattice" is still two rules, and they disagree.**
- `types.TIME_GRAINS` has 26 names, including fiscal_*, retail_*, iso_week and half_year, with calendar-aware edges (`CalendarRules`, `week_start`). `core.Grain.unit` accepts only the 14 `TimeUnit` names, so `Grain(unit='fiscal_quarter')` is rejected. A fiscal quarter can only be a `CustomGrain`, and its roll-up is decided by the separate custom branch of `core.grain_rolls_up`.
- Results:
  - `types.rolls_up_to('month','fiscal_quarter')` is True, but the planner says "month rows do not roll up exactly to fiscal_quarter" (p6). Correct rollups are refused.
  - `CustomGrain` rejects only TimeUnit names, so a user grain named `fiscal_quarter` built from 13 weeks inherits the built-in month→fiscal_quarter edge. `rolls_up_to('month','fiscal_quarter', cal)` is True, which is wrong (p1).
  - The calendar-aware half of the types lattice is never called by model code (only TimeUnit forwarding uses it).
  - `semantic.Calendar` and `types.CalendarRules` repeat the same three fields by duck typing.
- Fix (moderate): one grain-name vocabulary, either `TimeUnit` extended with the named calendar grains or a `Grain.unit` over `TIME_GRAINS`. Route `grain_rolls_up` and knowledge's `grain_match` through `types.rolls_up_to(…, project_calendar)`. Forbid custom names that collide with built-ins. Make `Calendar` compose `CalendarRules`.

**D4-03: Semi-additivity is stated in two layers, and nothing checks that they agree.** Probe p10 adds a semantic `base_measure on_hand: sum(quantity_on_hand)` over `fact_inventory_daily`, whose `FactMeasure` says `semi_additive across snapshot_date_key`. Result: zero findings, and `Catalog.additivity(...) == "additive"`. An agent would sum stock levels across days.
- Decision 3 asked for "consistency checks where two views of a fact must agree". This pair (and `unit`, see D4-13) is the most important one, and it is missing.
- Fix (cheap): a cross-layer check. A BaseMeasure whose value is a column that a FactMeasure marks semi- or non-additive must declare `non_additive` (or a non-sum function), with the same dimension and choice.

**D4-05: AI fill-in guidance is missing exactly where AI fills things in.** In the schema, 164 of 426 object definitions have `x-ai-guidance`. semantic.py has one guidance line for the whole module. BaseMeasure, DerivedMeasure, Dimension, TimeDimension, Entity, SemanticModel, SemanticRelationship, Calendar, CustomGrain, Segment and SavedQuery have none. Neither do Schema, Table, View, MaterializedView, Source, Seed, Exposure and the materializations. Most of the other 262 are SQL tree nodes that the parser fills, which is fine. The guidance that exists (DerivedArtifact, FactTable, QualityCheck, WarehouseLayer) is good and usable.
- Fix (cheap, a few hours of writing): add guidance to every class a person or agent authors, plus a test that every non-SQL concrete class has it.

### Moderate severity

**D4-04: The JSON Schema rejects what the tolerant reader accepts.** `Schema(layer="platinum")` loads in Python as `other` + `layer_native` (p7), but the schema's `LayerKind` is a plain closed `enum`. None of the 121 enum definitions are marked open. A non-Python consumer that validates against the published schema rejects valid input, and a writer can't tell which lists are open.
- Fix (cheap): in export_schema, emit `x-cam-enum: open|closed`, and for open enums use `anyOf: [enum, {type: string}]`.
- Related, a trade-off rather than a bug: newer-MINOR documents are rejected (D3-18), so the tolerant reader serves vendor values, not forward compatibility. That is consistent, but record it.

**D4-06: The layer can still be stated three times, and one contradiction passes silently.** `layer_of` takes WarehouseLayer, then Schema.layer, then AssetBase.layer. ENG12 compares only an asset with its relation. A schema with `layer: mart` that a WarehouseLayer lists as `staging` gives no finding (p2), although the field description says "must be empty or equal (ENG12)". `examples/engineering.yaml` itself writes both. Fix (cheap): add the Schema-vs-WarehouseLayer check and remove the duplicate `layer:` lines from the example.

**D4-07: The thin aggregate role still says what it summarises, and nothing checks it.** `AggregateTable.base_fact` can point at `fact_inventory_daily` while its DerivedArtifact summarises order lines, with no finding (probe). `derived_from` may name a single measure (`net_sales`) while `spec.measures` lists two. "What this copy summarises" is therefore stated in three places: `base_fact`, `derived_from` and `spec.measures`. Fix (cheap): derive `base_fact` from the DerivedArtifact, or check that they agree, and limit `derived_from` to a model, view or relation (the measures live in the spec).

### Minor

**D4-08: An ephemeral model is offered as an answer candidate.** `resolve_concept('order lines')` lists `distribution_analytics.int_order_lines_enriched` (category `data_asset`, no relation). No agent can query it. Fix (cheap): drop assets without a produced relation from the candidates, or mark them as not queryable.

**D4-09: The lineage graph mixes identities.**
- Each stored copy appears twice: the `DerivedArtifact` node (`rollup_sales_monthly`, a dead end) and its relation (`agg_sales_monthly`), joined by two edges from `net_sales`.
- Unresolved references become bare-text nodes (D4-01).
- The third element of each edge is the model's `kind` string, which leaks into the stable tier.
- Fix (cheap): map a DerivedArtifact with `materialized_as` to its relation, as assets are mapped. Report unresolved ends as findings. Translate edge kinds into facade vocabulary.

**D4-10: There are two vocabularies for "what a transformation does".** `governance.TransformationKind` (14 values, on lineage edges) and `engineering.TransformationOperation` (22 values, on models) share 9 values and spell others differently (`aggregation`/`aggregate`, `expression`/`derive`). The owner asked specifically for transformations in the ontology, so they should have one vocabulary. Fix (cheap): one open enum, with a value map in the migration.

**D4-11: Small duplicated vocabularies and free-text copies.**
- `Cumulative.period_aggregation` (first/last/average) is a third semi-additivity spelling beside `SemiAdditiveChoice`.
- `partition_grain` is a `TimeUnit` on BackfillPolicy and CompletenessCheck but a `Grain` on DerivedArtifact.
- `Documentation.grain`, `KeyTableNote.grain` and `QuickReference.entity_grain` are free-text grains that can drift from `TableGrain`. Freshness was removed from Documentation for the same reason.
- Fix (cheap): reuse SemiAdditiveChoice and Grain, and derive the documentation grain from TableGrain or drop it.

**D4-12: View inherits storage facts.** `View` accepts `storage`, `size_bytes_estimate` and `indexes` (p: a view with a StorageLayout and 1 GB loads). The D3-19 rename fixed the base class's name but not its fields. Fix (cheap): move the storage fields to a mixin used by Table, MaterializedView and ExternalTable.

**D4-13: Units are still strings on measures (D3-15, unrecorded).** A semantic measure, a fact measure and a column can each say "IDR" in a different form, and nothing compares them. Fix (moderate): use `UnitOfMeasure` everywhere, with a migration that parses common strings (ISO currency, `%`, `units`), plus a unit-agreement check alongside D4-03.

**D4-14: Naming residue from D3-19.** "Source" still has eight meanings. `SourceTier` is a knowledge tier, `governance.Snapshot` is a definition memento, and `semantic.Fact` is a row-level field. One relation is reached as `produces` (asset), `relation` (alias property, and a real field on table roles) or `materialized_as` (copy). Fix: cheap if batched into 4.0 before release (renames with aliases plus migration); otherwise each rename costs a MAJOR.

**D4-15: Enum policy leftovers.**
- `TextEncoding` is unmarked.
- `SecretRef.provider` and `DocLink.link_kind` are Literals that contain `other` but have no `_native` sibling. Both are allow-listed in the test instead of fixed.
- `PIICategory`, `QualityDimension` and `TransformationKind` are closed, but vendors extend these lists. For PII in particular, a closed list means a MAJOR release to add a category.
- Fix (cheap).

**D4-16: DRV08 is opinionated, and the migration hides its effect.** "No contract on a copy's table" is an error, yet an aggregate table served to BI is a hand-over point that consumers rely on. The valid r3 engineering example migrates into a DRV08 error with an empty migration report. Fix (cheap): make DRV08 a warning, and add a migration note naming each contract it moves or flags.

**D4-17: The decision log has drifted.**
- T7 and T23 are the same trade-off.
- T17's text ("should write the full path") is stale: the migration now rewrites paths.
- T21 recommends adding `allowed_lateness`, which already exists on StreamIngestion and StreamingTableMaterialization.
- T24 lists tier bins as not built, but `Dimension.tier_edges` exists.
- D3-15 and D3-19 have no row.
- Fix (cheap).

## 3. Inheritance and schema checks (introspection)

The inheritance edges are sound: TypeBase shapes, Routine siblings, MeasureBase, SemanticField, TableRoleBase, MaskStrategyBase, AssertionBase and AssetBase subclasses all pass Liskov. There are two caveats:

1. `TransformationModel` plays both `LineageProcess` and the inherited `Dataset`/`DisambiguationTarget`. That is acceptable only because the facade maps assets to relations everywhere, so keep that mapping as an invariant test.
2. The `CatalogRelationBase` storage fields on `View` (D4-12).

The JSON Schema agrees with the classes on structure: every example's dump validates with jsonschema (p8). Raw YAML fails only on YAML date objects, which is not a model issue. The one disagreement is open enums (D4-04).

## 4. Open trade-offs T1–T25

| ID | Verdict | Who decides | Note |
|---|---|---|---|
| T1 | Agree | Lead | |
| T2 | Agree | Lead | |
| T3 | Agree | Lead | The preconditions (grain, one identity) now hold, so start the ablations once an eval set exists. |
| T4 | Agree | Lead | |
| T5 | Agree | Lead | |
| T6 | Agree | Lead | The "possible duplicate" advice is now cheap (same TableGrain and measure set); build it. |
| T7 | Agree; merge with T23 | Lead | |
| T8 | Agree | Lead | |
| T9 | Agree | Lead | It needs the owner only if a retention store is planned. |
| T10 | Agree | Lead | |
| T11 | Agree | Lead | |
| T12 | Closed (verified) | — | |
| T13 | Agree | Lead | |
| T14 | Agree | Lead | |
| T15 | **Disagree with deferring** | Lead | `DataProject.warehouse` is one optional link. Without it ENG03 is skipped for multi-warehouse documents, so add it in 4.0. |
| T16 | Agree | Lead | |
| T17 | Closed by `rewrite_legacy_refs`; fix the text | Lead | |
| T18 | Agree (warning-only for now) | **Owner** | This is a privacy posture for a distributor holding health-related data. |
| T19 | Agree (defer) | **Owner** | Effective-dated definitions commit the model to bitemporal definitions; significant. |
| T20 | Agree (defer) | Lead | The trigger condition is clear, and the folding data already exists. |
| T21 | Partly stale | Lead / **Owner** | Allowed lateness is already built. A table_format default on WarehouseLayer is cheap, so do it now. CDC apply-changes as SCD1/2 is the owner's call: is streaming in scope? |
| T22 | Agree | Lead | |
| T23 | Agree; merge with T7 | Lead | `needs_recheck()` in CI should warn, not fail; otherwise CI breaks on the calendar. |
| T24 | **Split it** | Lead / **Owner** | Tier bins exist. The SCD history-column type check, fiscal grain_to_date alignment and `reporting_timezone(query)` are cheap: build them. Data products (ports, SLOs, a mesh boundary) are the owner's direction. |
| T25 | Agree | Lead | |

The owner needs to decide only four: T18, T19, T21 (streaming/CDC scope) and T24 (data products). The lead can settle the rest, and T15, T17, T21-part and T24-part are cheap actions, not real trade-offs.

## 5. Completeness verdict

**Near complete.** Breadth is done. SQL, types and formats, physical, dimensional, engineering (ingestion, transforms, materializations, tests, orchestration, copies) and governance/knowledge are all present and consistently shaped. The lead's ten v4 decisions are implemented, and most are real. What remains are joins that weren't wired (D4-01, D4-03, D4-06, D4-07), one half-merged vocabulary (D4-02), and finish work (guidance, schema marking, names). None of these needs a new concept.

| Gap | Class | Cost |
|---|---|---|
| D4-01 scoped engineering resolver | cheap | Pass the holder's scope and drop the try-every-project loop; about 2 h plus tests. |
| D4-03 semi-additivity agreement check | cheap | One cross-layer check; about 1–2 h. |
| D4-04 open enums in the JSON Schema | cheap | A post-processing step in export_schema; about 1 h. |
| D4-05 AI guidance for authored classes | cheap | Writing about 60 guidance lines plus an invariant test; 3–4 h. |
| D4-06 layer contradiction check, clean example | cheap | About 1 h. |
| D4-07 aggregate role agreement | cheap | Derive or check `base_fact`; about 1 h. |
| D4-08 to D4-12, D4-15 to D4-17 | cheap | Each under 1 h; together about a day. |
| D4-14 renames | cheap now, MAJOR later | Batch into 4.0 before release. |
| D4-02 one grain vocabulary through one lattice with the project calendar | **moderate** | A contained change to core, types, facade, knowledge and the migration (Grain.unit values); about a day. |
| D4-13 structured units on measures | **moderate** | Change the field type, parse strings in the migration, add a unit agreement check; about a day. |
| T19 effective-dated definitions | **significant** | Adds time-versioned resolution to every definition lookup, which commits the model to bitemporality. |
| T24 data products | **significant** | A new boundary concept (ports, SLOs over several assets), which commits to a mesh direction. |
| T21 CDC apply-changes and streaming semantics | **significant** if streaming is in scope | It widens freshness and completeness semantics. |
| T18 PII enforcement through lineage | **significant** | Needs complete lineage first; enforcement errors either hide PII or invent it. |
| T20 full binder | **significant** | Per-engine case folding across every reference. |

Recommendation: do one more short round covering the cheap items and the two moderate ones (about 3–4 days in all). After that, stopping is justified by the owner's rule: every gap left is a significant trade-off that only the owner can choose (T18, T19, T21, T24, plus T20 when cross-engine merging becomes real).
