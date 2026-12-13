# Coverage critic, round 4: CAM v4

**Scope.** I re-ran the round-3 probes and added 60 new SQL edge cases. I spot-checked 25 type cells, 15 date-format translations and 4 number-mask translations, and checked which types the examples and tests use. I re-translated the 36 round-3 vendor constructs, and mapped two new realistic sources into CAM: a dbt project and an OpenLineage run event. Nothing was executed against any engine. The corpus was read as data only.

**Workspace.** Everything is in `/root/rounds/r4/coverage/`.

| Script | What it does |
|---|---|
| `h4.py` | v4 harness: `parse_detailed`, then `render_sql`, then a sqlglot tree diff, then `check_query`, then the v4 source-text audit |
| `rerun_r3.py` | Re-runs the round-3 probe sets (outputs `out_new106.txt`, `out_fixed29.txt`, `out_r2.txt`) |
| `probes_r4.py` | The 60 new probes (outputs `out_r4new.txt`, `r4new.json`) |
| `corpus_run.py` | Full corpus and stress run |
| `cells.py` | Type-cell spot checks |
| `fmt4.py` | Format-translation spot checks |
| `retr4.py`, `retr4b.py` | Vendor re-translation |
| `vendors/` | dbt and OpenLineage translations, and the loader `dbt_load.py` |
| `layers/` | Round-3 scenario scripts patched for v4 |

## 1. SQL

### 1a. Re-runs

| Set | Items | Clean | Held misfit | sqlglot cannot parse | Crash |
|---|---|---|---|---|---|
| corpus.json | 5,598 | 5,565 | 0 | 33 | 0 |
| stress.json | 1,005 | 806 | 44 held misfits, 40 gaps (all ALTER) | 0 | 0 |
| round-3 edge cases | 106 | 99 | 1 (T-SQL `OPTION(...)` hints) | 6 | 0 |
| round-3 "fixed" probes | 29 | 28 | 0 | 1 | 0 |
| round-2 construct probes | 101 | 83 | 6 | 12 | 0 |

Notes on these numbers:
- **Stress.** The 115 statements that are out of scope by design are excluded. That leaves 806 / 890 = **90.6%** clean.
- **Corpus.** The source-text audit flags 0 items, and the JSON round trip is equal on every item. The numbers match the v4 notes exactly.
- **Round-3 critical fixes.** All seven are confirmed: OUTER APPLY, phantom ordinality, ClickHouse parametric aggregates, `SAFE.`, jsonb operators, FLATTEN and Snowflake paths.

### 1b. The 60 new edge cases

The dialects and features covered:
- **Teradata:** QUALIFY, SAMPLE, SEL, TOP WITH TIES
- **Trino/Presto:** UNNEST with ordinality, UNNEST over a map, lambdas (including a 4-argument `reduce`), polymorphic table functions, `FOR VERSION/TIMESTAMP AS OF`
- **Oracle:** MODEL, flashback `AS OF TIMESTAMP`, `FETCH … PERCENT`
- **SQL Server:** `FOR SYSTEM_TIME AS OF / BETWEEN / ALL`, temporal-table DDL, MERGE with BY SOURCE and OUTPUT `$action`, `TOP (n) PERCENT WITH TIES`, transaction savepoints
- **MySQL:** JSON_TABLE, NATURAL LEFT JOIN, ON DUPLICATE KEY UPDATE with `VALUES()`
- **Postgres:** LATERAL function WITH ORDINALITY, ROWS FROM, EXCLUDE CURRENT ROW / TIES with GROUPS frames, recursive CTE `CYCLE` and `SEARCH`, MERGE … RETURNING `merge_action()`, `DISTINCT ON`, row-value IN and `>`, range containment, ON CONFLICT ON CONSTRAINT … WHERE
- **DuckDB/Databricks:** GROUP BY ALL and ORDER BY ALL, star EXCLUDE / REPLACE / RENAME, ASOF JOIN, `list_transform`, `read_parquet` options
- **BigQuery:** QUALIFY with a named window, `FOR SYSTEM_TIME AS OF`, `UNNEST WITH OFFSET`, PIVOT
- **Spark and ClickHouse:** lambdas
- **Snowflake:** `CONDITIONAL_TRUE_EVENT`, FLATTEN with named arguments, ARRAY_AGG … WITHIN GROUP
- **Transaction boundaries:** BEGIN / COMMIT / ROLLBACK

| Class | n | Items |
|---|---|---|
| **Exact** (CAM holds the full meaning; checked by reading the dump) | 49 | All except the rows below. Transaction boundaries stay in order as typed `OutOfScopeStatement`s, with the DML between them fully mapped. |
| **Loss on a "clean" parse** (silent) | 6 | N03 Teradata two-way SAMPLE; N10 Trino `TABLE(t)` / `DESCRIPTOR` arguments; N21 ORDER BY ALL; N29 T-SQL OUTPUT `$action` / `inserted.`; N41 ClickHouse function case; N58 DuckDB `name = value` options |
| **Loss, held** (misfit, never silent) | 3 | N17 ROWS FROM; N27 recursive `CYCLE`; N53 SQL Server system-versioning columns and PERIOD |
| **No fit** (sqlglot cannot parse) | 1 | N33 T-SQL `SAVE TRANSACTION`, which loses the whole batch |
| **Out of scope** | 1 | N11 Oracle MODEL (sqlglot fails too) |

- Exact share: 49 of the 58 in-scope inputs that sqlglot parses, **84%**.
- Silent-loss share: 10%.

### 1c. Faithfulness problems the source-text scan misses

The audit matches names without regard to case, and it never compares structure. That is why each of the following passes it:

- **N58.** `read_parquet('…', hive_partitioning = true)` becomes `Comparison(eq, ColumnRef('hive_partitioning'), true)`, a predicate on a column that doesn't exist. Every name is still in the text.
- **N03.** `SAMPLE .25, .25` keeps one sample. The audit has no count check.
- **N41.** `arrayMap`, `uniqExact`, `toStartOfMonth`, `countIf` and `groupArray` are stored in lower case, and the case-insensitive audit accepts them.
- **N21.** `ORDER BY ALL` becomes a sort on `Keyword('ALL')`.
- **N10.** In `TABLE(t)`, the table argument becomes a `ColumnRef`.
- **X01 (renderer).** The CAM keeps `outer=true` for ClickHouse `LEFT ARRAY JOIN`, but the renderer drops it.

Suggested audit additions:
- Count matching sqlglot nodes on both sides (samples, arguments, list items).
- Compare names case-sensitively for dialects whose function names are case-sensitive (ClickHouse).
- Flag any `Comparison` whose left side is a bare column inside table-function arguments.

## 2. Types, formats, engines

### Type cells

I checked 25 cells that round 3 did not check, against what I know of each engine's documentation:

- **Correct (24):** PG `TIMETZ(6)`; the BigQuery array-of-array STRUCT wrapper (emulated); Oracle BOOLEAN with requires = 23ai; ClickHouse `Decimal(40,2)`; the BigQuery NUMERIC / BIGNUMERIC split at scale 10 and at `P ≤ S+29`; DuckDB UBIGINT; PG `NUMERIC(20,0)` for uint64; SQL Server `NVARCHAR(MAX)` above 4,000; MySQL `DATETIME(6)` (lossy); Oracle CLOB above 4,000 with the EXTENDED note; Redshift SUPER; ClickHouse Enum8; Spark int128 → `DECIMAL(38,0)` (lossy); Databricks `TIMESTAMP_NTZ`; and others.
- **One inconsistency (C4-13).** The same `CHAR(36)` storage for uuid is `emulated` on Redshift, where a rule exists, but `none` on MySQL, Snowflake and Spark, where the fallback is used.

### Date-format translations

Of the 15 new translations, **15 are correct**, with losses reported where they are real. I fetched the Snowflake element table (docs.snowflake.com, functions-conversion) to settle `MO`, `D`, `H24`, `ME` and `S`: CAM's table is right. Examples:
- ISO week from Postgres to Snowflake: correctly reported as inexpressible.
- MySQL `%W` to Snowflake: correctly unsupported.
- `lc_time_names` reported as a requirement for Spark → MySQL.
- PG `OF` to BigQuery `%Ez`: reported as approximate.
- The T-SQL style code 112.

Gaps found:
- The Snowflake `P` (A/P) marker isn't mapped.
- Translations leave stray separators where a token is dropped, for example `'--'` for an unsupported ISO pattern. The losses are reported, so this is harmless.

### Number masks

Of 4 number masks, only 1 is right:
- PG `999G999D99` → Snowflake adds `FM`, which changes the padding without reporting it (C4-14).
- .NET masks can be neither parsed nor rendered (C4-15).
- Oracle `FM9990.00` → Spark `0.00` is correct for values in range.

### Types in examples and tests

- Every one of the 58 canonical ids is exercised by the loop tests (sample, maps to a native type, reads back).
- **21 ids have no named test.** They are int256, uint16 / 128 / 256, float16, bfloat16, varbinary, bit, varbit, time_tz, timestamp_ltz, interval_ym, interval_dt, xml, multirange, inet, cidr, macaddr / macaddr8 and ipv4 / ipv6.
- **49 of 58 ids never appear in an example.**

## 3. Physical, dimensional, engineering

I re-ran the round-3 scenario scripts (in `layers/`; only S7 needed `engine` → `engine_profile`):
- Every scenario loads.
- Every intended validator still fires: bus-matrix drift, semi-additive across a non-grain column, a snapshot column outside the grain, unknown or reversed milestones, missing SCD columns, factless with a measure, a mart check on ingestion, and critical data without blocking checks.
- New in v4: a warning for a current join to a type-2 dimension without a durable key (S4c).
- Still open:
  - S2c: a balance declared additive draws no warning, because DIM11 only fires when *all* snapshot measures are additive.
  - S7: `table_format` is repeated per table, which produces 10 warnings.

Knowledge (the article's "single governed answer"):
- `resolve_concept("net sales", grain=month)` returns the canonical measure, never the rollup.
- `"inventory"` at day grain falls back to ranked lineage with `grain_match=rollup` and the additivity caveat.
- `rollup_plan` on net sales is derivable.
- `check_all` on the example is empty.
- Physical rollups and caches are `DerivedArtifact`s that point at the canonical measure, and they are planner-only.

## 4. Vendors

**Round-3 files.**
- All 8 migrated v3 files load in v4 unchanged (automatic path rewrite). The 3 reference findings are the seeded errors.
- 34 of the 36 round-3 vendor constructs now have a clean v4 home. In round 3 it was 24. Newly homed:
  - `sum_boolean`
  - Cube `leading`, currency, refresh `check_sql`, and `build_range` / `indexes` / `update_window`
  - LookML always_filter member, `tier_edges`, and datagroups as a `SharedRefreshPolicy`
  - OSI `none` / `auto` / `group_labels`
  - Palantir `title_field` and parent-child / ragged hierarchies
  - LOD as a derived measure

Remaining losses per vendor (from the probes plus a grep for constructs round 3 listed but did not probe):

| Vendor | Remaining loss |
|---|---|
| Hex | FieldGroup has no description |
| MetricFlow | `is_partition`; bare measure names need qualifying by the adapter |
| Cube | `switch` dimensions; `propagate_filters_to_sub_query` |
| LookML | duration dimension groups; `set` (only view-level FieldGroup); `extends` / refinements (authoring inheritance) |
| Snowflake semantic views | view-level facts and dimensions (`SemanticView.fields` refused); instruction modules keyed by purpose (one `agent_instructions` string) |
| OSI | none found |
| Palantir | plural display name, icon; interface link types |
| All | effective-dated definitions (M3-21, deferred) |

**New source: a realistic dbt project** (`vendors/dbt_cam_patch.yaml`, validated with 0 reference findings).

Homed, 30 constructs:
- sources: loader, identifier, `loaded_at_field`, freshness
- external tables
- models: incremental merge, `unique_key`, `on_schema_change`, group, access, `latest_version`, versions with `produces` and deprecation, tags, enforced contract, cross-project `ref` (dbt Mesh, which must be qualified)
- PK constraints as keys; partition and cluster (StorageLayout)
- tests: unique, not_null, accepted_values with severity, relationships with `where` / `error_if` / `warn_if`, `expect_column_values_to_be_between` with `row_condition`, `unique_combination_of_columns`, recency → freshness
- unit tests (given / expect)
- snapshots: check strategy, `check_cols`, `hard_deletes`, `dbt_valid_to_current`
- exposures
- semantic models: entities, time dimensions, sum, count_distinct, percentile, non-additive dimension
- metrics: simple with filter, ratio, cumulative MTD, derived YoY
- saved queries with exports

No home, 10 constructs: pre/post/on-run hooks; grants; `persist_docs`; source freshness `filter`; test `store_failures` / `limit`; unit-test `overrides`; version include/exclude column sets; a group object with its owner; `is_partition`; an exposure that depends on a `metric()` (REF03: a measure doesn't play Dataset).

Out of scope as authoring: vars, macros, selectors, analyses, doc blocks.

**New source: an OpenLineage COMPLETE run event from dbt** (`vendors/ol_event.json` → `dbt_ol_patch.yaml`, validated).

Homed:
- job identity
- input and output dataset identities
- a table edge, plus column edges: DIRECT/AGGREGATION → `aggregation` with expression text, and INDIRECT/FILTER → `filter`
- the facets, verbatim and typed by where they sit (job / run / input / output)
- latest `ObservedState` (status, time, row count)
- a `CheckResult` for an assertion that matches a declared check

No typed home:
- runId, parent run and nominal time, and the error message on FAIL (latest state only, by design D-ENG-01)
- the DIRECT/INDIRECT axis, with subtypes SORT / GROUP_BY / CONDITIONAL and the masking flag
- column metrics (null and distinct counts)
- the dataset version and lifecycle change
- an assertion that matches no declared check

All of these survive only as raw facets. Typed coverage is about 7 of 13 constructs; 100% is retained.

## 5. Findings

Severity: **critical** means a clean parse with a different meaning. **Major** means a common construct is lost or wrong. **Minor** means a rare construct or a surface issue. Class is the cost to close the gap.

| Id | Severity | Owner | Class | Finding and cost |
|---|---|---|---|---|
| C4-01 | critical | parser | cheap | DuckDB table-function options written `name = value` (`read_csv`, `read_parquet`, `hive_partitioning = true`) become comparisons on phantom columns. These are common in DuckDB ingestion SQL; the `:=` form is already right. *Cost: map a bare-column `EQ` inside DuckDB table-function arguments to `NamedArgument`.* |
| C4-02 | critical (rare) | parser | cheap | Teradata `SAMPLE .25, .25` silently keeps only the first sample. *Cost: misfit, or a tuple of sizes.* |
| C4-03 | major | model | cheap | `FunctionCall.name` is stored "lower case". ClickHouse function names are case-sensitive, so every camelCase ClickHouse function renders a name that doesn't exist. *Cost: keep the written case (`name_written`) or add a per-dialect case table.* |
| C4-04 | minor | parser | cheap | A Postgres recursive CTE with `CYCLE … SET … USING` is mapped into `SearchClause`; the model rejects it and the whole statement becomes `OtherStatement`, though `CycleClause` exists. *Cost: one branch.* |
| C4-05 | minor | parser | moderate | `ROWS FROM (f(), g()) WITH ORDINALITY` becomes `OtherStatement`. *Cost: multi-call `TableFunctionRef` (`calls` is already a tuple) plus parser work.* |
| C4-06 | minor | model | cheap | `ORDER BY ALL` (DuckDB, Databricks) is held as a sort on `Keyword('ALL')`. *Cost: `order_by_all: bool`, mirroring `GroupBy.all`.* |
| C4-07 | minor | model | moderate | Polymorphic table functions: `TABLE(t)` arguments become `ColumnRef`, and `DESCRIPTOR(a)` becomes a plain call. *Cost: a TableArgument / Descriptor node and parser.* |
| C4-08 | minor | model | cheap | T-SQL OUTPUT `$action` / `inserted.` / `deleted.` are ordinary columns in `returning`, while PG uses `merge_action()`, so one concept has two encodings and pre- and post-images are not distinguished. *Cost: a pseudo-column enum.* |
| C4-09 | major | parser | cheap | SQL Server system-versioned DDL: `GENERATED ALWAYS AS ROW START/END` and `PERIOD FOR SYSTEM_TIME` are dropped (flagged), and SYSTEM_VERSIONING is kept as raw text, though `physical.Table.system_versioned` / `history_table` exist. Temporal queries already map exactly. *Cost: fill the existing slots.* |
| C4-10 | major | renderer | cheap | `render_sql` problems: time travel is always rendered in Snowflake `AT(...)` syntax (Trino, Oracle and BigQuery come out wrong or unparseable); ClickHouse `LEFT ARRAY JOIN` renders as an invalid `CROSS JOIN arrayJoin(arr)(a)` and drops the outer flag; MySQL `VALUES(a)` in ON DUPLICATE KEY is unparseable; PG `COLLATE "C"` is unquoted (it folds to `c`); `LIKE ANY (ARRAY[…])` becomes `LIKE ANY ROW(…)`. The CAM is right in every case. *Cost: per-dialect branches.* |
| C4-11 | major | parser + model | moderate | ALTER statements are still `OtherStatement`: 40 stress items, and schema evolution is core data engineering (ADD / DROP / RENAME COLUMN, SET properties, partition changes). *Cost: about 8 statement shapes, reusing column definitions and properties.* |
| C4-12 | minor | sqlglot-bound | significant | 20 probe inputs fail inside sqlglot. N33 loses an entire T-SQL batch over one `SAVE TRANSACTION`; others include `NTH_VALUE … FROM LAST`, MySQL `NESTED PATH`, ClickHouse `LIMIT BY` and Snowflake `PIVOT ANY ORDER BY`. *Cheap part: split batches so one bad statement does not sink the others. Full fix: own parser or patching sqlglot.* |
| C4-13 | minor | types data | cheap | The same native storage gets a different quality depending on rule versus fallback (uuid `CHAR(36)`: emulated vs none). *Cost: compute the fallback quality from the fallback rule.* |
| C4-14 | minor | formats | cheap | PG `999G999D99` → Snowflake adds `FM` (padding change) without reporting it; Snowflake `P` isn't mapped. *Cost: data and test.* |
| C4-15 | moderate | formats | moderate | .NET / Excel numeric masks (`#,##0.00;(#,##0.00)`, `N2`, `C`) are neither parsed nor rendered, although SQL Server `FORMAT`, Power BI and Excel exports use them. *Cost: one mask grammar plus a renderer.* |
| C4-16 | minor | tests | cheap | 21 type ids have no named test and 49 of 58 appear in no example. Loop tests do cover all 58. *Cost: one fixture table.* |
| C4-17 | minor | example | cheap | The incremental filter in `examples/engineering.yaml` holds `"max(_loaded_at) from this - 3 days"` as a string literal; an agent would read it as a constant. *Cost: write it as a scalar subquery over the model's `produces`, and document that idiom.* |
| C4-18 | minor | physical | cheap | `table_format` has no schema-level or warehouse-level default (10 warnings in S7; L3-19 deferred). |
| C4-19 | minor | dimensional | cheap | DIM11 misses a balance declared additive next to a non-additive measure (S2c). *Cost: a name/unit heuristic, or require an explicit additivity choice on periodic snapshots.* |
| C4-20 | moderate | engineering | cheap each, moderate together | dbt: 10 constructs have no home (see §4: hooks, grants, persist_docs, freshness filter, store_failures/limit, unit-test overrides, version column sets, group object, is_partition, exposure → metric). Hooks and grants were already deferred (L3-20). |
| C4-21 | minor / significant | engineering | cheap / significant | OpenLineage: the DIRECT/INDIRECT axis, masking, column metrics and unmatched assertions have no typed home (cheap: a few enum values and a metrics record). Run history (runId, parent, nominal time, error) is out by design; adding it would turn CAM into an observation store (significant trade-off; keep out). |
| C4-22 | minor | semantic | cheap each | Vendor leftovers: Snowflake view-level facts and dimensions; instruction modules by purpose; MetricFlow `is_partition`; Cube `switch` and `propagate_filters`; LookML duration groups, `set` and `extends`; Palantir plural / icon / interface links; Hex group description. |
| C4-23 | moderate | semantic | moderate | Effective-dated metric definitions (M3-21) are still deferred. Versioning exists, but "which definition applied on date D" does not. |

## 6. Verdict per layer

**Method.** The percent is the share of tested constructs that have an exact, typed CAM home. It is weighted toward real workloads where a corpus exists, and it is stated separately for the long tail.

| Layer | Covered | Evidence | Remaining gaps by class |
|---|---|---|---|
| **SQL** | **~97% of real workloads; ~85% of the long tail** | corpus 100% of what sqlglot parses, 0 audit flags, 100% round trip; stress 90.6% of in-scope; edge sets: round 3 99/100, new 49/58 exact | cheap: C4-01, 02, 03, 04, 06, 08, 09, 10, and the batch split from C4-12. Moderate: C4-05, 07, 11. Significant: the inputs sqlglot cannot parse; Oracle MODEL (keep out of scope). |
| **Types / formats / engines** | **~95%** | 24/25 cells, 15/15 date formats, 1/4 number masks, all 58 types exercised by loop tests | cheap: C4-13, 14, 16. Moderate: C4-15 (.NET masks). No significant gaps found. |
| **Physical / dimensional / engineering** | **~88%** | every round-3 scenario loads and its validators fire; dbt 30/40 constructs; OpenLineage 7/13 typed (100% kept verbatim); stress ALTER gap | cheap: C4-17, 18, 19, most of C4-20 and C4-21. Moderate: C4-11 (ALTER family), C4-20 as a batch. Significant: run history in CAM (recommend: never). |
| **Semantic / vendors / knowledge** | **~95%** | 34/36 round-3 vendor constructs; all 8 v3 files load; governed answer and grain routing work on the example | cheap: C4-22. Moderate: C4-23 (effective dating), Snowflake view-level fields. No significant gaps. |

**Against the stopping rule.** Most gaps are cheap, and the three critical or major parser items (C4-01, 02, 03) are each a one-branch or one-field change. The moderate items are bounded: the ALTER family, .NET masks, ROWS FROM / polymorphic table functions, effective dating, and the dbt/OpenLineage field batch. The only significant trade-offs are:
- replacing or patching sqlglot for the remaining unparseable syntax;
- storing run history;
- Oracle MODEL.

None of these is worth taking on.

**Recommendation.** Do one more short round on the cheap list plus the ALTER family, add the structural checks from §1c to the faithfulness audit, then stop.
