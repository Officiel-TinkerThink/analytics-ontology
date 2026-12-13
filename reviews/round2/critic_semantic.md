# Critic round 2: semantic layer and vendor adapters (CAM v2.0.0)

Snapshot: /root/rounds/r2/canonical-model/. I wrote one vendor file per vendor (`critic_semantic/vendor/*.yaml`), its CAM v2 document (`critic_semantic/*.cam.yaml`), and a hand-written reverse file (`critic_semantic/roundtrip/*.yaml`, with each loss marked `# LOST` or `# WRONG`). I also wrote an edge-case document (`edge.cam.yaml`), probes (`edge_probe.py`, `probe.py`, `probe2.py`) and a deeper checker (`check.py`). Outputs are in `check_output.txt`, `edge_probe_output.txt` and `probe_output.txt`. Sketches of the fixes, checked so they import and validate, are in `fixes_sketch.py`.

All eight CAM documents load with `load_document`, and dump then load back to an equal object. `Catalog.dangling_refs()` returns `[]` for seven of them, but the deeper walk finds broken references in four (see M2-01 and M2-02).

## Headline

1. **v2 fixed most of round 1's structural gaps.** It has a relationship class, a project container, free SQL metrics, semantic references, view filters, LOD, the instance-level Palantir classes and better cardinalities. Every vendor now loads with no invented objects except two (a hidden helper measure for Snowflake, a SemanticModel for Palantir's join table).
2. **The facade's validation is shallow.** (M2-01, critical) `dangling_refs` only checks Refs held directly by a NamedElement. It never checks references inside MeasureInput, NonAdditiveSpec, ExposedMember, ViewFilter, KeyPair, a Calculation, or any SemanticRef or Parameter inside an expression. A measure input `ghost_measure`, a filter on `no_such_field` and a view member `ghost_member` all pass.
3. **Name resolution breaks on ordinary vendor names.** (M2-02, critical) A dbt metric named `orders` on a model named `orders` can't be resolved by name. A LookML join named after its view (`customers`) can't be reached at all.
4. **Additivity is answered too coarsely to plan rollups or warn about wrong totals.** (M2-06, M2-07, M2-08) `revenue_local`, summed across currencies, is reported `additive`. `aov` is reported `non_additive` even when a rollup holds both its inputs. Builtin STDDEV decomposes into `(sum, count)`, which is mathematically wrong. The model can't say which aggregates are safe under fan-out.
5. **Role-playing dimensions in views and per-column join semantics have no home.** (M2-04, M2-05) Hex, Cube and LookML views that show `buyer.region` and `seller.region` come back pointing both at the default join. Snowflake `asof` on one column, and SCD2 `key = AND ts BETWEEN`, come back with every key in range or asof.

---

## 1. Round-1 status (A01–A26)

| Id | Topic | Status in v2 | Residue |
|---|---|---|---|
| A01 | Semantic join edge | Fixed | `SemanticRelationship`. Residue: no side names, visibility, source text or ai_context (M2-21); match is per relationship (M2-05) |
| A02 | Container | Fixed | `SemanticProject`, `base_model` optional. Snowflake top-level facts and dimensions have no home (M2-19) |
| A03 | Free SQL metrics | Partly | `Formula` holds inline aggregates. Evaluation rule across models unstated (M2-14) |
| A04 | Expression languages | Fixed | `ExpressionText(language, dialect)`. Relationships carry no `source_text` |
| A05 | Semantic refs in expressions | Partly | `SemanticRef` exists but is never validated (M2-01) |
| A06 | Extension bag | Partly | Dict keyed by vendor merges OSI duplicates. Bags only on NamedElements. v1 migration rewrites payload keys (M2-20) |
| A07 | Exposure with overrides | Partly | `ExposedMember` has alias, label and description, but no path (M2-04), prefix or selector |
| A08 | Presentation | Partly | Format, hidden, folder, drill, default aggregation, direction. No currency, label list, default sort or links |
| A09 | Calendars, grains, spine | Partly | `Calendar`, `CustomGrain(column)`, `default_grain`. Custom grains unusable in durations; no Cube interval grains (M2-10) |
| A10 | View filters | Fixed | `ViewFilter(mode, unless, stage)`. Required filter has no target member (M2-23) |
| A11 | Access | Partly | Policy kinds and UserAttribute. `Parameter.binds` targets the wrong class; fields are not Securable (M2-13) |
| A12 | Cache and refresh | Partly | `RefreshPolicy` on rollups and saved queries. No shared datagroup, no project-level `max_staleness`, no dbt cache |
| A13 | Saved queries, object sets | Mostly fixed | Measures optional, any group-by. An NDT can't use a SavedQuery as its source |
| A14 | Definition inheritance | Open | No `extends` or refinements (LookML, Cube, Snowflake `imports`) |
| A15 | Level of detail | Mostly fixed | `LevelOfDetail`. Missing Cube filter mode and Snowflake row-level LOD facts |
| A16 | Semi-additive detail | Mostly fixed | List, `within`, `nulls`. `choose` overlaps and the dimension is time-only (M2-15, M2-06) |
| A17 | Aggregation enum | Partly | See the aggregation table (section 3) |
| A18 | Cardinalities | Fixed | Unit optional, columns 0..n, hierarchy 1..n |
| A19 | Metric join path | Open | No per-measure join path (Snowflake `using_relationships`) |
| A20 | Hierarchy owner | Fixed | On SemanticModel; levels may cross models |
| A21 | Semantic-level values | Fixed | `value_domain`, `samples`, `search_service` (Cortex sub-fields lost) |
| A22 | Agent instructions | Partly | One `instructions` string. `verified_by` is a string, not a Principal |
| A23 | Palantir instance types | Mostly fixed | Interfaces, shared properties, actions. No title key, link side names or interface links |
| A24 | Range joins | Partly | Range and asof are per relationship, not per key (M2-05) |
| A25 | Metric as dimension | Mostly fixed | `from_measure` and `per_entity`. No filter context or link path (M2-18) |
| A26 | dbt leftovers | Mostly fixed | `offset_to_grain` and `constant_properties` exist; custom grains don't fit `TimeUnit` |

Summary: 7 fixed, 7 mostly fixed, 10 partly fixed, 2 open.

---

## 2. Per-vendor results

Clean = canonical field, same on the way back. Loss = only in `extensions` or text, or changed. Full reverse files with `# LOST` / `# WRONG` marks: `critic_semantic/roundtrip/`.

| Vendor | Clean (main constructs) | Loss / no home | Wrong on the way back |
|---|---|---|---|
| Hex | model, all dim types, `expr_sql`, `expr_calc` (hex_calc text), `unique`, every `func`, `of`, `filters`, `func_sql` (Formula), `func_calc`, `semi_additive` over/groupings, relations, view `base`, `...`, `~x`, overrides | `internal` vs `private` both become `hidden` (M2-09); relation visibility; inline dims hoisted; `pick: max` -> `last` by convention (M2-15); group description | groups `relation: buyer` / `relation: seller` both expose `customers.region`; seller returns via the default join (M2-04) |
| dbt MetricFlow | semantic_model on model, model `agg_time_dimension`, entity types incl. natural, `validity_params`, simple metrics incl. percentile disc/cont, `non_additive_dimension` + group_by, `Dimension('customer__region')` filters, ratio/cumulative/derived/conversion, saved queries + exports, time spine custom grains | `sum_boolean`; `fill_nulls_with`/`join_to_timespine` on simple metrics (M2-12); `is_partition`; `config.meta`; `cache.enabled` | `offset_to_grain: fiscal_quarter` -> `quarter` (M2-10); `metric_time` -> one model's time dim (M2-11); measures `orders`, `signups` unresolvable (M2-02) |
| Cube | cube basics, `case`, `sub_query`, base measure types, `number`/`time`/`number_agg` (Formula), measure filters, rolling_window trailing/to_date, time_shift prior, multi_stage grain exclude (LOD), rank, segments, cross-cube hierarchies, drill, format, joins, view includes/alias/excludes, folders, pre-agg core, row-level RLS | `sql_alias`, `data_source`, `refresh_key`, `meta`, `currency`, `order`, `links`; interval/offset/origin grains (M2-10); `switch`, `geo`; `propagate_filters_to_sub_query` (M2-18); `leading`/`offset`; time_shift lists, `next`; pre-agg `update_window`/`build_range`/`indexes`; access `conditions`/`excludes`/`member_masking` (M2-13); join template text | view `join_path: orders.customers` (M2-04); `count_distinct_approx` not rollup-able (M2-07) |
| LookML | explore as view, four filter kinds incl. `conditionally_filter` unless, joins with `from`, base and post-SQL measure types, `sum_distinct` + key, parameters, group_label, value_format, allowed_value, aggregate_table | `access_grant`, shared datagroup, `persist_with`, join `view_label`/`fields`, `tiers`, `timeframes`, `convert_tz`, duration groups, `set`, templated `filter:`, `extends` (A14), NDT `explore_source` (text only) | `access_filter` can't bind a UserAttribute (M2-13); joins `customers`, `line_items` collide with their views (M2-02); ship_to/bill_to collapse (M2-04) |
| Snowflake | tables, base_table/definition, keys, dims/time dims/facts, `is_enum` + samples, Cortex search (domain), table filters (segments), table and view-level metrics, `non_additive_dimensions` + null_order, relationships, variables, verified queries with provenance | `execute_as` value, tag values, `imports`, `max_staleness` (parked on an empty rollup), `labels: [filter]`, `private_access` (M2-09), `using_relationships` (A19), `sort_direction`, `PARTITION BY EXCLUDING`, top-level LOD facts (M2-19), instruction modules, composite unique key only as a RowConstructor | `currency_code` equality + `as_of_date` asof comes back asof on both (M2-05); SQL rules Q04 on `MODE(x)` and Q03 on `AVG(SUM(x)) OVER` are false positives (M2-22) |
| OSI 0.3.0.dev0 | name/description, table or query `source` with undeclared columns, primary_key, `nonportable_dialects`, datatype, `is_time`, display_name, hidden, `default_aggregation` incl. none, `default_time_granularity: auto`, desired_direction, dataset and model metrics, `AGG(dataset.metric)` as an input, composite relationships, extensions with nested JSON and null | `unique_keys` (RowConstructor), field `label`, relationship `ai_context`, string `examples`, duplicate `vendor_name` entries merge (M2-20), `version` conflated with object version | `group_labels: [Revenue, Financial Metrics]` -> folder `Revenue/Financial Metrics` (spec: labels "do not form a hierarchy") |
| Palantir | object types, properties, primary key, shared properties, interfaces + extends, implements, 1:n and m:n links, action types (parameters, submission criteria), struct, status | plural name, icon, `prominent`, title key, several datasources, link side API names, interface links, reusable value types, TimeSeries/Vector (native_name only), action rules (text), derived-over-link property (M2-18) | property markings: semantic fields are not Securable (M2-13); m:n join table forced into a SemanticModel whose name collides with the link (M2-02) |

## 3. Aggregation mapping onto `BUILTIN_AGGREGATES`

| Vendor value | CAM | CAM additivity | Verdict |
|---|---|---|---|
| Hex `count`, MF `count`, Cube `count`, LookML `count`, SQL COUNT | count (value None = COUNT(*); value = COUNT(col)) | additive | ok |
| `count_distinct` (all), SQL COUNT(DISTINCT) | count, distinct=true | non_additive | ok |
| `sum` (all) | sum | additive | ok, but additive across currencies (M2-06) |
| Hex `avg`, MF `average`, Cube `avg`, LookML `average` | avg, decomposes into (sum, count) | non_additive | parts lose COUNT(col) vs COUNT(*), so NULL rows give a wrong average (M2-07) |
| `min`, `max` | min, max | additive | ok; not marked fan-out safe (M2-08) |
| `median` (Hex, MF, LookML), SQL MEDIAN | median | non_additive | ok |
| MF `percentile` (continuous or discrete), LookML `percentile`, SQL PERCENTILE_CONT and PERCENTILE_DISC | percentile_cont and percentile_disc plus params | non_additive | ok |
| MF approximate percentile, SQL APPROX_PERCENTILE | no home | n/a | add `approx_percentile` (t-digest, mergeable) |
| Hex `stddev`, SQL STDDEV and STDDEV_SAMP | stddev, decomposes into (sum, count) | non_additive | **wrong:** needs Σx², Σx and n (M2-07) |
| Hex `stddev_pop`, `variance`, `variance_pop`; SQL VAR_SAMP and VAR_POP | stddev_pop, variance, variance_pop | non_additive | ok, but no decomposition although one exists |
| MF `sum_boolean` | sum over a cast | additive | loss of spelling only; add a dialect name |
| Cube `count_distinct_approx`, SQL APPROX_COUNT_DISTINCT | approx_count_distinct | non_additive | rollups can't use it; Cube rolls it up through HLL. Link it to hll_merge (M2-07) |
| SQL HLL, HLL_ACCUMULATE and HLL_COMBINE | hll_merge | additive | partial: no accumulate or estimate pair |
| LookML `sum_distinct`, `average_distinct`, `median_distinct`, `percentile_distinct` | base function plus `distinct_key` | as base | semantics differ from SQL `SUM(DISTINCT)` and are undefined when both are set (M2-16) |
| LookML `list` | dialect name on array_agg | non_additive | LookML `list` is a distinct string list: map to string_agg with distinct |
| SQL ARRAY_AGG, LISTAGG, STRING_AGG | array_agg, string_agg | non_additive | ok |
| SQL ANY_VALUE | any_value | non_additive | could re-aggregate with itself; harmless |
| SQL BOOLAND_AGG and BOOLOR_AGG | bool_and, bool_or | additive | ok; no Snowflake dialect name |
| SQL MAX_BY, MIN_BY, CORR, MODE | max_by, min_by, corr, mode | non_additive | MODE `requires_ordering` is wrong in Snowflake (Q04 false positive) |
| SQL COUNT_IF, COVAR_POP and COVAR_SAMP, REGR_*, KURTOSIS, SKEW, BITAND_AGG, BITOR_AGG and BITXOR_AGG, OBJECT_AGG, APPROX_TOP_K | **no home** | n/a | add; COUNT_IF is additive; bit aggregates are additive with themselves |
| Cube `number`, `string`, `time`, `boolean`, `number_agg`; LookML `number`, `string`, `date`, `yesno` | DerivedMeasure Formula | non_additive | ok (conservative) |
| LookML `percent_of_total`, `running_total`, `percent_of_previous`; Cube `rank` | WindowCalculation (function is free text) | non_additive | ok; function not linked to a WindowFunction |
| LookML `period_over_period` | PeriodComparison | non_additive | ok |

---

## 4. Edge cases

| Case | Representable? | Facade answer | Verdict |
|---|---|---|---|
| Semi-additive balance (last per account per month, summed across accounts) | yes: `non_additive: [{dimension: snapshot_date, choose: last, within: [account]}]` | `semi_additive`, with no dimension or `within` in `MeasureInfo` | model ok; facade gap (M2-06) |
| Average daily balance | yes, as a Formula: `SUM / COUNT(DISTINCT snapshot_date)` | non_additive | ok |
| Ratio of sums vs sum of ratios | Ratio (correct by D-RATIO); `avg(discount/amount)` deliberately per row | both non_additive | ok |
| Distinct counts across grains | count distinct | non_additive, so a daily rollup can't answer months | correct; a sketch can't be declared as the way out (M2-07) |
| Fan-out (orders.revenue grouped by line_items.category) | relationship cardinality one_to_many is stored | no method; `dir(Catalog)` has only `path_of` | facade gap; no duplicate-insensitive flag (M2-08) |
| Chasm trap (orders and returns through customers) | `net_revenue` with two base inputs is plannable per model | none | ok for lifted measures; ambiguous for inline-aggregate Formulas (M2-14) |
| Many-to-many through a bridge | `bridge: account_holders`, but keys describe one hop and there's no weight | none | gap (M2-17) |
| Role-playing ship_to and bill_to | relationships with role; SemanticRef `entity_path` works in queries | a view can't tell `ship_country` from `bill_country` | gap (M2-04) |
| SCD2 as of the order time | `match: range` plus `range_end` | n/a | which key is the range key is unknowable (M2-05) |
| Fiscal or retail calendar, custom grains | Calendar `retail_445` plus custom grains with a column | the grain typo `retail_wek` is accepted | gaps: grain validation (M2-03), custom-grain durations (M2-10) |
| Time zones | field `timezone: UTC`, Calendar `America/New_York`, query `timezone` | no precedence rule | minor (M2-24) |
| NULLs | COUNT(*) vs COUNT(col) clean; `ignores_nulls`; `empty_input_result`; IsPredicate | `status != 'returned'` drops NULL statuses, which is faithful SQL | AVG decomposition loses NULL semantics (M2-07) |
| Period over period with missing periods | MeasureInput `join_to_timespine` and `fill_nulls_with` | n/a | ok; PeriodComparison has no `on_zero` |
| Retail year over year | 52 weeks works; "1 retail_year" can't be written | n/a | M2-10 |
| Cumulative trailing 28 days | `window: 28 day` | n/a | ok; no leading or offset |
| Conversion funnel | Conversion with two steps and a window | n/a | ok for two steps; three steps take chained measures |
| Percent of parent total | LevelOfDetail exclude category, then Ratio | n/a | ok |
| CLV bucket | Dimension `from_measure` per customer, and a Case over it | n/a | ok, but the filter context is undefined (M2-18) |
| Row-level security with user attributes | AccessPolicy predicate IN a session parameter | `Parameter.binds: allowed_regions` doesn't resolve | gap (M2-13); no multi-value attribute |
| Required and default view filters | ViewFilter modes | n/a | ok; a required filter names no member (M2-23) |
| Rollup matching | rollup with measures, dimensions, grain | prototype planner: revenue by status by month yes; buyers by month no (correct); `avg_discount` by month no (wrong: parts would answer); `buyers_sketch` no (wrong with HLL); `aov` "non_additive" although both inputs are stored (wrong); `ending_balance` by month no (correct, because the rollup lacks `account`, but the facade gives no reason) | M2-06, M2-07 |
| Multi-currency | `unit: USD` static; FX via an asof relationship plus a parameter | `revenue_local` (mixed currencies) reported additive | gap (M2-06); NonAdditiveSpec can't target `currency_code` |

---

## 5. Findings

Severity is critical, major or minor. Type is one of: class, attribute, cardinality, rule (validation rule), facade.

**M2-01 critical, facade. `dangling_refs` skips every Ref held by an unnamed part.** It iterates `_entries`, which holds only NamedElements and CTEs. `probe.py` shows four bad references passing: an input to `ghost_measure`, `non_additive` on `nonexistent_time`, a view member `ghost_member`, and a SemanticRef to `no_such_field`. Fix: walk every ModelElement and use the nearest named ancestor as the scope.
```python
def dangling_refs(self):
    out = []
    def walk(node, scope):
        if isinstance(node, NamedElement):
            scope = self.path_of(node)
        for fname, info in type(node).model_fields.items():
            link = (info.json_schema_extra or {}).get("x-link")
            for v in _items(getattr(node, fname)):
                if link and isinstance(v, Ref) and not self._resolves(v, link["target"], scope):
                    out.append((scope, f"{type(node).__name__}.{fname}", v.ref))
                elif isinstance(v, ModelElement):
                    walk(v, scope)
    walk(self.doc, "")
    return out
```
`check.py: deep_refs` is a working version.

**M2-02 critical, facade and rule. Resolution chooses by scope before it checks the role, and every collection shares one path namespace.** The dbt input `orders` resolves to the model `orders` and then fails the Measure role (`metricflow.cam.yaml`). The LookML join `customers` and the Palantir link `staffing` are unreachable, because `_by_key.setdefault` keeps the first object at a path. Fix: filter by role at every scope level and keep one index per role family; add a uniqueness rule per owner and collection.
```python
self._by_key: dict[tuple[str, str], _Entry]   # (path, role family) -> entry
def resolve(self, ref, role=None, scope=None):
    for key in self._scoped_keys(ref, scope):            # id, full path, scope chain, suffix
        hits = [e for e in self._lookup(key) if role is None or type(e.obj).__name__ in ROLES.get(role, {role})]
        if len(hits) == 1: return hits[0].obj
        if len(hits) > 1: raise LookupError(f"{key!r} ambiguous for {role}")
    raise LookupError(ref)
```

**M2-03 major, rule. The semantic layer has no validation rules.** `analysis.check_query` covers SQL only. These all pass today:
- duplicate names in one model (`rev` twice);
- a calculation alias that is not an input;
- `primary_entity: no_such_entity` (a plain string);
- grain names (`retail_wek`);
- `default_grain` values;
- a SemanticField with neither `expression` nor `source_text`, although its docstring requires one.

Fix: add `analysis.check_semantic(doc) -> list[Finding]` with:
- S01 unique names per owner and collection;
- S02 Ratio, Cumulative and Conversion aliases ⊆ input aliases, and the AliasRefs in a Formula ⊆ input aliases;
- S03 `primary_entity` names an Entity of the model (better: make it `Ref = link("Entity")`);
- S04 `grain` ∈ TimeUnit ∪ the calendar's custom grains;
- S05 SemanticField has an expression or source text;
- S06 `NonAdditiveSpec.within` entities belong to the measure's model;
- S07 no cycles among DerivedMeasure inputs;
- S08 a `match: range` relationship has a `range_end`.

**M2-04 major, attribute. Exposed members, rollup dimensions and hierarchy levels name a member but not the path to it.** Role-playing joins (Hex groups with `relation`, Cube `join_path`, LookML `ship_to` and `bill_to`) collapse onto the default relationship, so `seller_region` silently returns buyer regions. Fix (`fixes_sketch.py`): a `MemberPath` base with `via: tuple[Ref[SemanticRelationship]]`, used by ExposedMember, PreAggregationSpec dimensions, Hierarchy levels and AccessPolicy members. Make `SemanticRef.entity_path` and `via` convertible; see judgement J2.

**M2-05 major, attribute in the wrong place. `match` and `range_end` belong on the key pair.** Snowflake sets `type: asof` per relationship column, and SCD2 is `key = key AND ts ∈ [valid_from, valid_to)`. Fix: `KeyPair.match`, `KeyPair.range_end` and `KeyPair.range_bounds` (in `fixes_sketch.py`). Remove `SemanticRelationship.match` and `range_end` in 3.0, with a migration that moves them onto the last key pair.

**M2-06 major, facade and attribute. The additivity answer is too coarse.**
- DerivedMeasure is always `non_additive`, although a Ratio or Formula over additive inputs can be answered from any rollup that holds the inputs.
- `semi_additive` doesn't say along which dimension, or within which entities.
- Units that vary by row (currency) aren't modeled, so `revenue_local` is "additive".

Fix: keep `additivity()` and add a plan answer, a unit field, and non-additivity over any field.
```python
@dataclass(frozen=True)
class RollupPlan:
    derivable: bool
    parts: tuple[str, ...]           # base measures or decomposition parts a rollup must store
    must_keep: tuple[str, ...]       # dimensions the rollup must hold (non_additive dimension, within, unit_field)
    reason: str | None = None
def rollup_plan(self, measure) -> RollupPlan: ...
# MeasureBase
unit_field: Ref | None = link("SemanticField", description="Row-level unit; never summed across different values.")
# NonAdditiveSpec.dimension: link("SemanticField") instead of link("TimeDimension")
```

**M2-07 major, data. The decompositions in `BUILTIN_AGGREGATES` are wrong or incomplete.**
- `stddev` decomposes into (sum, count), which can't produce a standard deviation.
- `variance`, `stddev_pop` and `variance_pop` have no decomposition.
- `avg` doesn't say that its count is COUNT(value), so a rollup that stores COUNT(*) gives a wrong average when values are NULL.
- `approx_count_distinct` isn't linked to its mergeable sketch.

Fix: decomposition parts that carry their argument transform, plus a combine formula (`DecompositionPart`, `AggregateFunctionV21` in `fixes_sketch.py`). Add `approx_percentile` with a t-digest part.

**M2-08 major, attribute and facade. Nothing says which aggregates survive fan-out, and the facade can't answer fan-out or chasm questions.** MIN, MAX, COUNT DISTINCT, BOOL_AND and BOOL_OR give the same result over duplicated rows; SUM, COUNT and AVG don't. Fix: `AggregateFunction.duplicate_insensitive: bool`, and `Catalog.fanout_risk(measure, group_by) -> list[str]`. The second walks relationships from the measure's model. It warns when the path crosses a `one_to_many` or `many_to_many` step, the function is duplicate-sensitive, and there is no `distinct_key`.

**M2-09 major, attribute. `Presentation.hidden` conflates four vendor meanings.**
- OSI and LookML hidden: still queryable.
- Snowflake `private_access`, Cube `public: false`, Hex `internal`: usable in definitions, not queryable.
- Hex `private`: not referable outside its model.
- Palantir `prominent`.

Fix: the `Visibility` enum (`fixes_sketch.py`) on SemanticField, MeasureBase, SemanticModel and SemanticRelationship; `hidden` becomes `visibility == hidden`. This changes query results, so it must not live in Presentation (OSI requires that extended metadata never changes results).

**M2-10 major, attribute. Custom grains can't be used where grains matter.** `Duration.unit`, `Cumulative.grain_to_date`, `MeasureInput.offset_to_grain` and `PreAggregationSpec.partition_grain` are TimeUnit. `CustomGrain` needs a spine column, so Cube grains defined by `interval`, `offset` and `origin` don't fit. Fix: `GrainDuration(quantity, grain: GrainName)` validated by S04, and a `CustomGrain` that is either a column or an interval (`fixes_sketch.py`, with a validator).

**M2-11 major, class. `metric_time` has no home.** dbt queries and saved queries group by a virtual time dimension that means "each measure's own `agg_time_dimension`", which is how a query puts revenue and signups by month. In CAM a query must name one model's time dimension. Fix: a reserved expression node.
```python
class MetricTime(ModelElement):
    """The agg_time_dimension of each measure in the query, aligned on one grain."""
    kind: Literal["metric_time"] = "metric_time"
    grain: GrainName = "day"
```
Add it to `Expression`, and allow it in `SemanticQuery.group_by` and `filters`.

**M2-12 major, attribute in the wrong place. `fill_nulls_with` and `join_to_timespine` exist only on MeasureInput, and no measure has a join path.** dbt simple metrics carry the first two; Snowflake `using_relationships` needs the third (A19). Fix: move `fill_nulls_with`, `join_to_timespine` and `join_path: Ref = link("JoinPath")` onto MeasureBase, and keep the MeasureInput fields as overrides.

**M2-13 major, link targets and attributes. Access control has four gaps.**
- `Parameter.binds` links to SemanticParameter, so a UserAttribute can't be bound. The `Bindable` role exists but is unused.
- The `Securable` role has no semantic fields or measures, so Cube member masking, Palantir property markings and LookML field grants have no target.
- AccessPolicy has no `condition` (Cube `conditions`, LookML `access_grant` allowed values), no `denied_members`, and no value for `execution`.
- UserAttribute has no multi-value flag.

Fix:
- `Parameter.binds = link("Bindable")`.
- Add the semantic member classes to `ROLES["Securable"]`.
- Use `AccessPolicyV21` from `fixes_sketch.py`, with `condition`, `denied_members`, `execute_as` and `combine`.
- Add `UserAttribute.multiple: bool` and type it as `DataType`, not `str`.

**M2-14 major, rule. Inline aggregates in a Formula have no stated evaluation rule.** OSI's `SUM(orders.amount) / COUNT(DISTINCT customers.id)` must aggregate each dataset's own rows ("no-duplication guarantee"). A planner that joins first and then aggregates double counts: the chasm trap. Fix: state in D-FREE that "each AggregateCall in a Formula aggregates the rows of the model its arguments come from, at the query grain, before the formula combines them". Then add `analysis.lift_inline_aggregates(measure) -> DerivedMeasure`, and have the facade's planning answers run on the lifted form.

**M2-15 minor, rule. `NonAdditiveSpec.choose` offers both `first`/`last` and `min`/`max`, which overlap.** Hex `pick: max`, dbt `window_choice: max` and Snowflake `sort_direction` all mean "the latest point along the dimension". Two adapters can map the same input differently. Fix: `choose: Literal["first", "last"]` and a migration from `min` to `first` and `max` to `last`. If a row with an equal timestamp has to be chosen, add `tie_break: tuple[SortKey, ...]`.

**M2-16 minor, rule. The meaning of `distinct` together with `distinct_key` is undefined.** LookML `sum_distinct` sums the value once per distinct key; SQL `SUM(DISTINCT x)` sums the distinct values. Fix: a rule that `distinct_key` set means deduplicate by key, with `distinct` required to be false. Rename the field `dedupe_by` and document it.

**M2-17 major, class. A many-to-many bridge can't be described.** A single KeyPair set covers one hop; there is no allocation weight; Palantir's join table must become a full SemanticModel. Fix: `SemanticRelationship.bridge: Bridge | None` (composition), with `model`, `from_keys`, `to_keys` and `weight` (`fixes_sketch.py`). Alternatively, ban `many_to_many` and require two relationships plus a JoinPath; see J5.

**M2-18 minor, attribute. Measure-as-dimension lacks a filter context and a path.** The missing pieces are Cube `propagate_filters_to_sub_query`, dbt `Metric('x', group_by=[...])` in filters, and Palantir derived properties over a named link. Fix: `Dimension.measure_context: Literal["fixed", "query_filters"] = "fixed"` and `Dimension.via: tuple[Ref, ...] = link("SemanticRelationship")`.

**M2-19 minor, class. View-level fields and row-level LOD facts have no home.** Snowflake's top-level `facts` and `dimensions` (with `lod_dimension_type` and `lod_dimensions`) are both missing. Fix: `SemanticView.fields: tuple[SemanticFieldUnion, ...]` and `Fact.level_of_detail: LevelOfDetailSpec | None` (mode plus dimensions).

**M2-20 minor, attribute and migration. Extensions lose data in three ways.**
- A dict keyed by vendor merges OSI's repeated `vendor_name` entries.
- Unnamed parts (KeyPair, MeasureInput, ViewFilter, ExposedMember) have no bag.
- `_v1_to_v2` rewrites `metrics`, `kind` and `negated` keys inside extension payloads, which breaks OSI's "MUST preserve".

Fix: `extensions: tuple[VendorExtension, ...]` on ModelElement, and skip `extensions` subtrees in `_walk_dicts`.

**M2-21 minor, attributes. Small losses are listed per vendor in section 2.** The ones worth adding:
- `SemanticRelationship.source_text`, `ai_context`, `from_name` and `to_name` (Palantir side names);
- `Presentation.currency`, `labels: tuple[str, ...]` (OSI `group_labels`), `default_sort` and `links`;
- `AIContext.instructions` keyed by purpose (Snowflake modules);
- `VerifiedExample.verified_by` as a Principal ref; OSI string examples;
- `SemanticModel.title_field`;
- a TimeDimension list of `allowed_grains`;
- pre-aggregation `indexes`, `build_range` and `refresh` with `update_window`;
- a shared RefreshPolicy (LookML datagroup) as a named object;
- a Palantir `value_type` as a named, shared ValueDomain;
- type families `time_series` and `vector`;
- `SemanticProject.spec_version`.

**M2-22 minor, attributes and rules.**
- WindowCalculation: `function` is free text (make it a Ref to WindowFunction); it has no `partition_mode: include | excluding`; `frame_rows` has no range frames.
- Cumulative has no `leading` or `offset`; PeriodComparison has no `on_zero` or `direction`.
- SQL rules Q04 (MODE) and Q03 (a window over an aggregate) are false positives in Snowflake. Fix them by making Q04 dialect-aware and by skipping aggregates inside a WindowCall in Q03.

**M2-23 minor, attribute. A required view filter names no member.** LookML `always_filter` forces a filter on a field and lets the user change its value. Fix: `ViewFilter.member: Ref | None = link("SemanticMember")`, required when mode is `required`, and a default value that the user can change.

**M2-24 minor, rule. Time-zone precedence and DST are unstated.** Fix: write the rule that the reporting zone is the query's, else the view's, else the calendar's, else UTC. Values are converted from the field's stored zone before truncation, so day buckets follow local midnight across DST. Add a facade method `Catalog.reporting_timezone(query) -> str`.

---

## 6. Judgement calls for the owner

**J1. Where does rollup capability live?**
- (a) As data on AggregateFunction: parts with transforms and a combine formula.
- (b) As planner code keyed by function name.

Recommendation: (a). Vendor aggregates such as HLL, t-digest and Cube `number_agg` stay extensible, which is the reason for D-AGG.

**J2. How do paths name joins?**
- (a) An entity path (dbt style, `entity_path: [ship_to]`).
- (b) A relationship path (Hex, Cube and LookML style, `via: [ship_to]`).
- (c) Both, convertible.

Recommendation: (b) as canonical, with (a) accepted on import and converted when the entity's foreign key is used by exactly one relationship. Relationship names are unique per role; entity names aren't always.

**J3. Visibility values.** The question is whether `internal` (referable but not queryable) and `private` (model-local) are both needed. Recommendation: keep both, because Snowflake and Hex distinguish them, and map Cube `public: false` to `internal`.

**J4. metric_time.**
- (a) A reserved member name.
- (b) A `MetricTime` expression node.

Recommendation: (b). It can't collide with user names, and validators can see it.

**J5. Many-to-many.**
- (a) A Bridge composition on the relationship.
- (b) Ban `many_to_many` and require two relationships plus a JoinPath.

Recommendation: (a). Palantir and Snowflake declare a single link, and the weight has to live somewhere.

**J6. Units that vary by row.**
- (a) A `unit_field` on the measure.
- (b) A NonAdditiveSpec over `currency_code`.
- (c) Both.

Recommendation: (c). `unit_field` carries the meaning (display and conversion); additivity derives the non-additive rule from it.

**J7. DerivedMeasure additivity.** Keep `additivity()` returning `non_additive` (safe and stable for API 1.x), and add `rollup_plan()` (API 1.1, additive change). Recommendation: yes. It doesn't break the facade's contract.

**J8. Inline aggregates in Formula (D-FREE).**
- (a) Keep them, with the per-model evaluation rule.
- (b) Lift them into BaseMeasures at import.

Recommendation: (a) for storage, so the vendor form survives the round trip, and (b) inside the facade before any planning answer.

**J9. Path namespace.**
- (a) Collection-qualified paths (`sales.models.orders`).
- (b) Role-aware resolution with names unique per collection.

Recommendation: (b). It keeps the YAML readable, and LookML and Palantir need the same name for a join and its target.

## Sources
- Hex modeling specification: https://learn.hex.tech/docs/connect-to-data/semantic-models/semantic-authoring/modeling-specification
- dbt latest metrics spec: https://docs.getdbt.com/docs/build/latest-metrics-spec
- dbt measures: https://docs.getdbt.com/docs/build/measures
- dbt saved queries: https://docs.getdbt.com/docs/build/saved-queries
- dbt time spine: https://docs.getdbt.com/docs/build/metricflow-time-spine.md
- Cube dimensions: https://docs.cube.dev/reference/data-modeling/dimensions
- Cube measures: https://docs.cube.dev/reference/data-modeling/measures.md
- LookML measure types: https://docs.cloud.google.com/looker/docs/reference/param-measure-types?hl=es (English content)
- Snowflake semantic view YAML: https://docs.snowflake.com/en/user-guide/views-semantic/semantic-view-yaml-spec
- Palantir Ontology types: https://palantir.com/docs/foundry/object-link-types/type-reference/
- Palantir property metadata: https://palantir.com/docs/foundry/object-link-types/property-metadata/
- OSI: /root/corpus/ossie/spec.md
- Round-1 LookML explore and field pages, as cited in /root/rounds/r1/critic_adapters.md.

The Palantir link-type and action-type details (side API names, join-table datasources, rules) come from general knowledge of the product. The two pages fetched list them only by name.
