# Critic report, round 3: types, formats, engines, dimensional and engineering, governance and knowledge

Snapshot: /root/rounds/r3/canonical-model. I probed it only with small scripts, which are in /root/rounds/r3/critic_layers/ (matrix.txt, edge.txt, fmt.out, scen*.py, gov*.py, kn.py, drv.py). I checked the documentation where I was unsure: the Snowflake numeric and conversion pages, the Snowflake AVG page and the Databricks GEOMETRY page. Every other engine fact below comes from documentation I know well and is marked "(doc)".

**Counts: 7 high, 13 medium, 9 low (29 findings).** The architecture is sound. The serious problems are wiring and data errors, not design errors.

---

## High

**L3-01. A credential can be stored (HIGH).** `ConnectionPropertySpec` rejects names that look like secrets, but `ConnectionSettings.properties` checks nothing. This is accepted:

`ConnectionSettings(engine='postgres', properties=(('password','hunter2'),('dsn','postgresql://u:hunter2@db/x')))`

`check_against` only lists "unknown property" and never refuses. `SecretRef(reference='sk-live-…' / 'AKIA…')` is accepted too, and `HashMask.salt_secret` is a free string.

Fix: validate the values in `ConnectionSettings`.
```python
@field_validator("properties")
@classmethod
def _no_secrets(cls, v):
    for k, val in v:
        if _SECRET_NAME.search(k) or re.search(r"://[^/@\s]+:[^/@\s]+@", val):
            raise ValueError(f"{k!r} holds a credential; use secret: SecretRef")
    return v
```
Also make `SecretRef.reference` refuse strings that look like keys: `^(AKIA|ASIA)[A-Z0-9]{16}$`, `^sk-`, long base64 or hex with high entropy.

**L3-02. Reading a native type falls back to opaque for every mapping that is not exact (HIGH).** D-EP-04 reads only the exact rules. As a result, 25 of the native spellings the profiles themselves write do not read back. Examples: Snowflake `CHAR(10)`, `GEOMETRY`; SQL Server `UNIQUEIDENTIFIER`, `GEOGRAPHY`, `FLOAT(24)`; ClickHouse `UUID` and `DateTime64(3, 'UTC')`, which is the profile's own output for `timestamp(3)`; DuckDB `TIMETZ`, `BIT`; Oracle `SDO_GEOMETRY`, `VARCHAR2(10 BYTE)`, `FLOAT(126)`; MySQL `TIMESTAMP(3)`. Catalog introspection therefore degrades to opaque on ordinary columns.

Fix: read through non-exact rules as well, using `canonical_reading`. Give each rule a reading (for example `UNIQUEIDENTIFIER → uuid`, `GEOMETRY → geometry` with no SRID). Then add a test that `from_native(to_native(t).native)` is not opaque for every row of the type matrix.

**L3-03. MySQL reads any unknown word as geometry (HIGH, small fix).** The template `"{shape}[ SRID {srid}]"` captures a bare word, so `YEAR`, `SERIAL` and even `FOO` read as `geometry`. This breaks D-TY-10, which promises "unknown spellings read as opaque". Fix: restrict `{shape}` to the values of `SpatialShape` in `_match_template` (for example `(?i:point|linestring|polygon|multipoint|…|geometry)`), and add `YEAR: int16` to the MySQL aliases.

**L3-04. Fallback chains drop type parameters (HIGH, data fix).** Three entries in `type_fallbacks.yaml` lose the precision:
- `time_tz → time`
- `timestamp_tz → timestamp_ltz`
- `timestamp_ltz → timestamp`

The effect on real engines:
- `timestamp(3) with time zone` becomes MySQL `TIMESTAMP`, whose precision defaults to 0, so milliseconds are silently cut.
- `timestamp(9) tz` becomes ClickHouse `DateTime64(6)`.
- Oracle `time(3) tz` becomes `INTERVAL DAY(0) TO SECOND`.

Fix: `timestamp_tz: {fallback: "timestamp_ltz[({precision})]"}` and the same pattern for `time_tz` and `timestamp_ltz`. Add a test that the precision survives every fallback chain.

**L3-05. "Which tables serve this grain" is not wired up (HIGH).** `Catalog._tier_transformation_graph` passes `grain=getattr(e.obj, "grain_spec", None)`, but no class defines `grain_spec`. Every lineage candidate therefore scores `GrainMatch.unknown`.

On the example, the question "quantity_on_hand at product × month" ranks the gold `fact_inventory_daily` and the bronze `raw_wms.inventory_levels` at exactly the same score (0.04375). The gold table only wins on alphabetical order. The declared `TableGrain` on the FactTable role is never consulted.

Fix: in the facade, build `GrainSpec.from_table_grain(role.grain, reachable=…)` from the dimensional role that points at the relation or model, with `reachable` filled from the role's dimension usages. Also add a layer or medallion signal to `RankingWeights` (gold above silver above bronze) as a tie-break.

**L3-06. Access policies are never applied when the agent answers (HIGH).**
- `ConceptRequest.principal` is never read.
- `effective_access` is called nowhere.
- A policy matches only when the queried ref is exactly its target. A row filter on `fact_sales` therefore does not apply to a measure bound to `fact_sales`, or to its columns.
- `sql_only` exists only as an assertion and a provenance record, so nothing makes the agent return SQL for PII.

Fix: expand the targets before evaluating. Map a measure or field to its bound relation and columns through `SemanticModel.source`, then to lineage upstreams for copies. Then call `effective_access` inside `resolve_concept`, and attach the decision to the `Resolution` and `AnswerProvenance`. Add an eval assertion that runs end to end.

**L3-07. `derivation_covers` answers queries it cannot answer (HIGH).** A request filtering `region = 'EAST'` against `rollup_sales_monthly`, which keeps only product and month, returns `(True, 'covers')`. A caller that trusts it gets unfiltered totals. The facade's `_covers` does check filtered members, so there are two implementations of aggregate awareness and they disagree.

Fix: delete `derivation_covers`, or make it delegate. If it stays, add this check:
```python
fdims = {r for f in filters for r in semantic_refs(f)}
if fdims - {r.ref for r in s.dimensions}: return False, "filters on a dimension not kept"
```

---

## Medium

**L3-08. Wrong cells in the type mapping (MEDIUM).** The full list is in the "Wrong cells" section.

**L3-09. Wrong aggregate result types (MEDIUM).** Oracle SUM, Snowflake AVG and ClickHouse SUM over Decimal256 are wrong. The list is in "Wrong cells".

**L3-10. Common-type rules reject idioms that engines accept (MEDIUM).** `literal_type("'2024-01-01'")` is `varchar(10)`, so `COALESCE(order_date, '2024-01-01')` raises `NoCommonType`. Postgres, BigQuery, Snowflake and DuckDB all type an untyped string literal from its context. Fix: add `SimpleType('unknown_literal')`, or a flag on the literal's StringType, that joins with any family which can be cast from text, with safety `contextual`.

Two smaller points:
- The decimal overflow policy for UNION differs by engine. SQL Server reduces the scale and keeps the integer digits; Snowflake keeps the scale and fails at run time. CAM has only the `max_decimal_precision` cap. Add an `EngineProfile.decimal_overflow: reduce_scale | error`.
- `uint64 ∪ int64 → int128` is then reported as `lossy` on Snowflake, although every value fits in `NUMBER(20,0)`. Joining to `decimal(20,0)` would avoid the false alarm.

**L3-11. Format translation produces wrong output without reporting it (MEDIUM).** Of 27 canonical patterns rendered into 10 syntaxes (fmt.out) plus 16 cross-engine translations (fmt2.py), these are wrong:

| Input | Output | Problem |
|---|---|---|
| Postgres `FMDay, DDth Month YYYY` | BigQuery `%A, %dth %B %Y` | `th` is read as literal text, so day 1 prints "01th". **No loss is reported.** |
| Oracle number mask `L999G999D99PR` | Java `¤#,###.##;…` | Oracle `9` after `D` prints trailing zeros (1.5 gives "1.50"); Java `#` drops them. It should be `.00`. **No loss is reported.** |
| BigQuery `%Y-%m-%dT%H:%M:%E*S%Ez` | Snowflake `…HH24:MI":%E*S"TZH:TZM` | Seconds vanish. `%E*S` (full fractional seconds) is BigQuery's default. It should map to `SS.FF9`, reported as approximate. |
| Oracle `DD-MON-RR` | MySQL `%d-%b-RR` | `RR` is not a token, although `DD-MON-RR` is Oracle's default date format. It should map to year2 with a pivot loss. |
| Oracle `HH.MI.SSXFF AM` | Spark `…'X'SSSSSS a` | `X` (the local radix character) is not a token. This is part of Oracle's default timestamp format. |
| canonical `{day_ordinal}` | Oracle / Postgres | A loss is reported that is not real: both support the `DDTH` / `DDth` suffix (doc). |
| canonical `{tz_offset_compact}` | Oracle / Postgres | A loss is reported that is not real: both render it as `TZHTZM` (doc). |
| BigQuery fraction9 | `%H:%M:%S.` | Leaves a trailing dot. Render `%E6S` and report it as approximate instead. |

Translations I sampled that came out correct: Snowflake's elements (I checked the token table against the doc), Oracle FM toggling, Postgres FM as a prefix, ISO week across BigQuery, DuckDB, ClickHouse, MySQL and Postgres, the T-SQL style codes 23, 126, 106 and 4, the fraction losses on MySQL and ClickHouse, and the fiscal tokens, which are always reported.

**L3-12. Month and day names in other languages are lost without a loss (MEDIUM).** With `locale='de-DE'`:
- Snowflake and BigQuery correctly report that names come out in English only.
- Postgres renders `FMMonth`, which always prints English. It needs the `TM` prefix plus `lc_time`.
- MySQL needs `lc_time_names` set for the session.
- Oracle needs the `NLS_DATE_LANGUAGE` argument.
- SQL Server `FORMAT` needs the culture argument.

None of the last four is reported. Fix: add a `Translation.requirements` list (session setting or extra argument), and have `format_call` emit the argument. A smaller related point: `TemporalPattern` cannot be written as text together with `locale` or `fiscal_year_start_month`, because `tokens` then has to be a tuple.

**L3-13. One case-folding value per engine is not enough (MEDIUM).**
- BigQuery: dataset and table names are case-sensitive, column names are not (doc).
- MySQL: table names follow `lower_case_table_names`, which defaults to case-sensitive on Linux; column names are case-insensitive (doc).

Fix: `IdentifierRules.folding: dict[ObjectClass, CaseFolding]` for table, column and schema, plus a `depends_on_setting` note.

**L3-14. `grain_match` gives wrong answers (MEDIUM).**
- Asking for months from weekly rows returns `rollup`. Weeks do not nest in months, and the engineering module's own `_ROLLS_UP` says so. Share one rollup table.
- Asking for an all-time total from a daily periodic snapshot returns `rollup`, which means summing balances. `GrainSpec` needs a `snapshot: bool` (or the measure's additivity), and the answer should then be `coarser` or flagged.
- `from_table_grain` falls back to column names when no entities are declared, and the example declares none. It then compares `product_key` with the question's entity `product` and reports `missing_entity`. Map grain columns to entities through the dimension usages.
- The score does not prefer an `exact` match over a `rollup`. Add a grain factor.

**L3-15. Semi-additivity is described twice, and both versions are incomplete (MEDIUM).**
- `dimensional.FactMeasure` has `non_additive_across` but nothing that says *how* to aggregate over time.
- `semantic.NonAdditiveSpec` offers `first` or `last`, but not average, min or max. Average inventory over a month is the most common question asked of a snapshot.
- A periodic-snapshot balance declared `additive` loads with 0 findings (scenario S2c).

Fix: one value object used from both places.
```python
class SemiAdditivity(ValueObject):
    across: tuple[Ref, ...]
    choose: Literal["first", "last", "min", "max", "average"] = "last"
```
Also emit a warning when every measure of a `periodic_snapshot` is additive.

**L3-16. Certification can be gamed or go stale (MEDIUM).**
- The drafter can approve their own definition (accepted).
- An `approved` followed later by a `rejected` still counts as certified.
- `Approval` does not record which definition `version` it approved, so editing a certified measure keeps the certification.

Fix: use the latest decision per round; when `drafted_by` is set, require at least one approver who is someone else; add `Approval.version` and emit a finding when it differs from the object's version.

**L3-17. Glossary and disambiguation integrity is unchecked (MEDIUM).** Each of these produced 0 findings (kn.py):
- the same synonym on two terms
- one phrase claimed by two `DisambiguationRule`s
- an abbreviation that collides with another term's synonym
- a `broader` cycle
- a retired term still used as a disambiguation candidate

SKOS requires labels to be unique within a scheme and `broader` to have no cycles. These are cheap rules to add to `knowledge_findings`.

**L3-18. The critical-data rule blocks loading drafts (MEDIUM).** "Critical data needs blocking freshness and completeness checks" is a Pydantic validator. A document with a critical ingestion that has no checks yet does not load at all (S10b, S10e). That contradicts the lifecycle: a draft should be storable. Fix: make it a finding, an error only when the object is certified or canonical. ENG09 already has that shape.

**L3-19. Streaming and lakehouse are only partly covered (MEDIUM).**
- There is no streaming-table materialization (Databricks streaming tables, Flink, Snowflake Dynamic Tables with incremental streams); only `custom_materialization(name=…)`, which has no meaning attached.
- `StreamIngestion` has no event-time column, watermark or allowed lateness. Those are exactly the freshness and completeness semantics of a stream.
- There is no declarative "apply changes as SCD1/SCD2" from CDC beyond `IngestionStream.history_mode`.
- `table_format` must be repeated on every table: scenario S7 raised 10 warnings. Allow a default on the Schema or WarehouseLayer.

**L3-20. Parts of dbt that matter to agents are missing (MEDIUM).** Missing: tags (so a selector such as `tag:nightly` cannot be validated), versioned models (`v1`/`v2`, `latest_version`; this is not the same as the semver of the definition), unit tests (given/expect fixtures, which are not QualityChecks), `deprecation_date`, pre and post hooks, and grants.

---

## Low

**L3-21.** Reads ignore the `when` limits, so Snowflake `NUMBER(39,0)` and `TIMESTAMP_NTZ(10)` read without complaint.

**L3-22.** `NativeMapping` drops the rule's `requires` (PostGIS, pgvector, DuckDB spatial), so a caller cannot tell that an extension is needed. Add `requires: tuple[str, ...]`.

**L3-23.** An enum falls back to `CLOB` on Oracle, `NVARCHAR(MAX)` on SQL Server and `VARCHAR(65535)` on Redshift (lossy). Use `varchar(max label length)`.

**L3-24.** The eval gate checks regression on overall accuracy only. It has no per-case "no new failures" rule and no repeats or variance for non-deterministic agents. `min_cases` defaults to 1.

**L3-25.** Dimensional rules that are missing:
- A junk dimension must declare an `entity` (S5a). Make `entity` optional when `dimension_kind` is `junk`, `audit` or `date`.
- The types of SCD history columns are not checked (`valid_from` pointing at a string column is accepted).
- `lag_between` milestones in reverse order are accepted (S3c).
- `join_mode: current` on a type-2 dimension raises no warning.
- With type 6 set on the dimension, *every* attribute needs a `current_value_column` (S4a). Kimball applies it to chosen attributes; the default should be type 2, with type 6 only where requested.

**L3-26.** Masking:
- `HashMask` allows `md5` and an optional salt; low-entropy PII hashed without salt can be reversed with a dictionary.
- Masks do not declare their output type (hashing an int64 yields a string).
- There is no mask for a field inside a struct, VARIANT or JSON.

**L3-27.** When several row-filter policies apply, the combination rule (AND or OR) is not stated. BigQuery ORs row access policies (doc); Snowflake and Databricks allow one per table. Add `AccessDecision.row_filter_combine`.

**L3-28.** API drift:
- DECISIONS says `Lifecycle.move()`; the method is `transition()`.
- `transition('certified')` with a string raises `AttributeError` instead of coercing.
- `Lifecycle(status='certified')` can be constructed with no history (acceptable for declarative documents; mention it in D-GOV-STATE).

**L3-29.** Teaching quality. See the "Teaching" section.

---

## Wrong cells

**Type mapping** (data in matrix.txt and edge.txt):

| Engine | Canonical | CAM gives | Should be |
|---|---|---|---|
| SQL Server | `timestamp(9) with time zone` | `DATETIMEOFFSET(9)`, exact | `DATETIMEOFFSET(7)`, lossy. The maximum precision is 7 (doc). The output is invalid DDL. |
| Snowflake | `decimal(38,38)` | `NUMBER(38,38)`, exact | Invalid: the maximum scale is 37 (Snowflake doc, checked). It should fall back or be lossy. |
| BigQuery | `int128` | `STRING`, emulated | `BIGNUMERIC` (unparameterized), widened. The maximum, about 5.79e38, is above int128's maximum of about 1.70e38. Parameterized `BIGNUMERIC(39,0)` is invalid because P ≤ S+38. |
| Snowflake | `decfloat` | `FLOAT`, lossy | `DECFLOAT`, exact: 38 significant digits (Snowflake doc, checked). |
| Databricks | `geometry`, `geography` | `BINARY` | `GEOMETRY(srid)` and `GEOGRAPHY(srid)` from DBR 17.1 (Databricks doc, checked). The profile says DBR 16; update `version_tested`. |
| Postgres, MySQL, BigQuery, DuckDB | `json` | `JSONB` / `JSON`, all exact | Inconsistent: Snowflake `VARIANT` is called emulated because "key order and duplicates are not kept", but JSONB, MySQL JSON and BigQuery JSON also normalize keys and duplicates (doc). Use one rule for all. |
| SQL Server | `vector` | `VECTOR(768)`, exact | The profile is SQL Server 2022, which has no VECTOR type; it exists in SQL Server 2025 and Azure SQL. Make it conditional on the version. |
| Redshift | `uuid` | `CHAR(36)`, lossy | Emulated: the ASCII text fits. |
| DuckDB 1.4, Databricks DBR 17, Snowflake | — | — | Out of date relative to the current releases: DuckDB 1.4 has MERGE, Databricks DBR 17 has recursive CTEs, Snowflake VARCHAR now goes up to 128 MB. |

**Aggregate result types:**

| Engine | Rule | Problem |
|---|---|---|
| Oracle | `sum numeric → decfloat` | Also catches BINARY_FLOAT and BINARY_DOUBLE. Oracle SUM "returns the same data type as the argument" (doc). Add float rows before the numeric row. |
| Snowflake | AVG of a decimal → scale `max(s,6)` | The doc example shows AVG of `DECIMAL(10,5)` printing 11 decimals, which suggests s+6. Probe a live account to settle it. |
| ClickHouse | SUM of a decimal → `{max(p,38)}` | Sums of Decimal256 stay at 76 digits, not p. |
| MySQL | SUM and AVG precision 65 | An approximation: MySQL uses p+22 for SUM of integers. Acceptable, but mark it in a note. |

**Checked and correct:** SQL Server SUM and AVG for every integer width; Databricks p+10 and p+4/s+4; Redshift AVG of integers giving BIGINT; DuckDB SUM of integers giving HUGEINT and AVG of decimals giving DOUBLE; BigQuery and Postgres rows.

**Capability flags:** 17 capabilities × 10 engines. Every flag I checked against the docs is correct. Three need a note:
- `returning: yes` on SQL Server is really the `OUTPUT` clause; call it partial.
- ClickHouse `materialized_view: yes` means a trigger on insert, not a stored query result. Add a note.
- The NULL-ordering defaults are all correct, including DuckDB and ClickHouse sorting NULLs last in both directions.

---

## Scenario results (8 of the requested scenarios plus 2 extra variants, about 20 mutations of examples/engineering.yaml)

1. **Kimball bus matrix: orders, shipments, inventory, returns.** It fits. DIM06 catches a shipping row in the matrix that leaves out dimensions the fact uses. The message does not name which dimensions differ. A text attribute (`return_reason`) is accepted as a degenerate dimension; that should at most be a warning.
2. **Periodic snapshot, semi-additive.** It fits. A snapshot column missing from the grain is rejected, and so is semi-additivity across a column that is not a key. Gaps: there is no way to say *how* to aggregate over time, and a balance declared additive raises no warning (L3-15).
3. **Accumulating snapshot with lags.** It fits. An unknown milestone is rejected and missing columns are caught. A reversed lag and business-day lags cannot be expressed or checked.
4. **SCD 2 + type 6.** It fits, with per-attribute overrides. The type-6 default for every attribute is too strict, and the types of the history columns are not checked (L3-25).
5. **Junk and degenerate dimensions.** A junk dimension needs a made-up `entity` (misfit). The degenerate dimension works, and a missing column is caught.
6. **Factless coverage fact.** It fits cleanly, and measures are correctly forbidden on it.
7. **Medallion lakehouse with Delta/Iceberg, CDC and Kafka.** Partition transforms, liquid clustering and stream ingestion fit, and the warnings about missing table formats work. Misfits: there is no streaming-table materialization, no watermark, and the table format must be repeated per table (L3-19).
8. **dbt project with Airflow and Dagster.** Incremental merge and microbatch, snapshots, seeds, exposures, source freshness, backfill, slim CI (`defer_to`) and write-audit-publish all fit. Tags, model versions and unit tests are missing (L3-20).
9. **Rollup and BI extract.** DRV01–06 and the planner's `choose_rollup` are sound. `derivation_covers` is the weak duplicate (L3-07). Two DRV rules are missing: an extract's engine must be able to hold the types of the measures it stores, and a re-aggregatable measure should be required when the artifact's grain is coarser than the fact's.
10. **Shift left.** ENG10 catches a mart check attached to an ingestion, and a `source_contract`-stage check on an ingestion is accepted. A `completeness` attachment backed by a `row_count_check` raised no ENG08 warning; a row count is evidence of volume, not completeness. The critical-data rule fires at load time instead of as a finding (L3-18).

**How sound the rules are.** Deriving relation kinds is the right design, and the DRV rules (only one governed answer) and the ENG03/08–11 rules are well chosen. What is missing is integration, not design.

---

## Subtype, parameter or composition: per-family verdict

- **Kept as decided:**
  - time-zone meaning is a parameter, not a subclass
  - formats are composed onto the use of a type
  - vector is its own shape
  - ranges are composition
  - collation belongs to the string type
  - the family tree is closed

  This matches "encapsulate what varies" and "prefer composition", and it answers the owner's question about a type hierarchy: there is a taxonomy for classification and parameters for what varies.
- **One flag smell:** `DecimalType.floating` puts decimal floating point (DECFLOAT, Oracle NUMBER without precision) in the same class as fixed-point decimal. SUM and AVG already branch on it, and a `DecFloatType(digits)` would be clearer. The trade-off is low: it needs a parser keyword and a v2 migration.
- **Coercion:** join-semilattices per family (T1) are right. The issues are L3-10 and the false lossy alarm in L3-10.

---

## Teaching: the 10 weakest docstrings or entries for a reader six months into data work

1. `FamilySpec`, `LengthUnit`, `SpatialModel`, `SpatialShape`, `Support`, `CapabilitySupport`: no docstring at all.
2. `FactlessPurpose`, `ChangeAction`, `CatalogRole`, `RefreshMode`, `RefreshStrategy`, `IndexMethod`, `StyleCode`: empty. "coverage" in particular needs an example (products on promotion that did not sell).
3. `CommonSupertypeOf`: "Returns the join of …". "Join" here means a lattice join, not a SQL join. Say "the smallest type both fit into".
4. `Dialect`: "the implementation side of the Bridge". Explain this as the place where engine-specific SQL text is rendered; leave the pattern name to DECISIONS.
5. `RowFilterRule` ("fixes M2-13"), `RelationKind` ("D-PHY-10"), `DerivedArtifact` ("D-ENG-15"), `KnowledgeIndex` ("J4"): decision codes in teaching text mean nothing to the reader.
6. `RankingPolicy` and `GrainSpec` ("a Strategy", "a Specification"): a pattern name used where a plain explanation is needed.
7. `MappingQuality`: does not say that `effective_quality` can be worse than `quality` because of fallbacks, which is exactly what tripped L3-04.
8. `CastSafety.contextual`: needs an example such as "`timestamp = timestamptz` depends on the session's TIMEZONE".
9. `TemporalPattern`: the docstring says "write the canonical text", but `fraction3` fails; the syntax is `{fraction:3}`. Show that syntax, and show how to add a locale.
10. The DECISIONS row D-GOV-STATE names `Lifecycle.move()`, which does not exist.

`glossary_ENGINEERING.md` is clear and accurate. I found no errors in it.

---

## Completeness verdict

These layers are **about 85% complete for an agent to rely on**. The models are close to complete. The remaining gap is mostly in how the parts are wired together and in the accuracy of the engine data, not in the vocabulary.

| Gap | Cost to close | Trade-off |
|---|---|---|
| L3-01, L3-03, L3-04, L3-21–23, and the type and aggregate cells | Cheap | None. Data and validator fixes. |
| L3-02: reading natives that are not exact | Cheap to moderate | One reading per rule. The risk is several native types reading as the same canonical type; add a round-trip test. |
| L3-05: wiring grain into resolution | Moderate | The facade needs a lookup from relation to its dimensional role. Ranking then depends on how complete the warehouse declarations are; undeclared tables keep the `unknown` penalty. |
| L3-06: applying access in resolution | Moderate to significant | Expanding targets through bindings and lineage makes the decision conservative: one PII column upstream can turn many answers into SQL-only. Choose propagation per rule kind (masks propagate only to columns derived by identity or cast; row filters propagate to everything bound). |
| L3-07, L3-14, L3-15: one aggregate-awareness rule, grain, semi-additivity | Moderate | Unifying semi-additivity touches both semantic and dimensional, and needs a migration of `non_additive_across` (one MINOR version). |
| L3-16, L3-17, L3-18 | Cheap | A version pin on approvals invalidates certifications on every edit; that is deliberate friction. |
| L3-11, L3-12: format losses | Moderate | Requirement lists make `format_call` emit session settings, and some targets need `SET` statements that cannot be inlined. |
| L3-13: folding per object class | Moderate | A schema change to every profile, but the data is known. |
| L3-19, L3-20: streaming and dbt depth | Significant | Each new materialization or stream semantic adds validators and engine-capability rows. Model only what agents reason about (event time, watermark, lateness, tags, versions) and leave runtime details in `extensions`. Going further turns CAM into a copy of the orchestrators. |
| Engine capability facts drifting out of date (T7) | Significant and permanent | Docs move monthly: four facts were already out of date. Only live probes or a scheduled doc check keep the matrix true. |
