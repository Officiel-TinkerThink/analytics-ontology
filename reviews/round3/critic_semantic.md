# Critic round 3: semantic layer, adapters and the agent-facing knowledge layer (CAM v3.0.0)

Snapshot: `/root/rounds/r3/canonical-model/`. Scripts and outputs are in `/root/rounds/r3/critic_semantic/`:
- `migrate_r2.py` and `shim.py`, with output in `migrate_r2_output.txt` and the migrated files in `migrated/`
- `build_edge3.py`, which writes `edge3.yaml` and `edge3_qualified.yaml`
- `probe3.py`, with output in `probe3_output.txt` and `probe3b_output.txt`
- `probe_countdistinct.txt`
- `retranslate_probe.py`, with output in `retranslate_output.txt`
- `knowledge_probe.py`, with output in `knowledge_probe_output.txt`

## Headline

- **Most of round 2's model gaps now have a home.** MemberPath `via`, KeyPair `match`, Visibility, GrainDuration with custom grains, MetricTime, `unit_field`, Bridge with a weight, `duplicate_insensitive`, corrected decompositions and VendorExtension lists all work. 24 of the 36 vendor constructs I re-translated have a clean v3 home.
- **The facade's planning and resolution answers are not trustworthy yet.** Four critical findings:
  - The v2→v3 migration doesn't convert access policies, so 6 of 8 round-2 files fail to load, and none of the 8 loads cleanly without a shim.
  - Exact `count_distinct` resolves to approximate HLL, and the planner then serves it from rollups.
  - The fan-out and reachability checks resolve relationship model refs from the wrong scope. FANOUT never fires, and SEM04 reports false errors, whenever relationships use bare model names.
  - `resolve_concept` ignores the glossary, the disambiguation rules and stewardship annotations. For "revenue", "active customers" and "turnover" it doesn't return the governed answer.
- Counts: **4 critical, 8 major, 10 minor** (M3-01…M3-22).

---

## 1. Migration of the round-2 vendor files, and the status of M2 fixes

### 1a. `load_document` on the round-2 `*.cam.yaml` files (v2.0.0 stamp)

| File | Plain v2→v3 load | Cause | After my shim, `check_all` reports |
|---|---|---|---|
| hex | loads | — | 3× SEM04, all false (M3-03) |
| osi | loads | — | REF01 on `default_aggregation: none` and on `default_time_granularity: auto` (M3-09) |
| cube | **fails** | access policies (M3-01); the `switch` dimension has no expression | REF03: a column mask target is a model (my shim's guess) |
| edge | **fails** | access policies | REF01 on the `retail_wek` typo (correct); 2× SEM04, both false |
| lookml | **fails** | access policies, including an `access_grant` with no members | REF01: view filter `is_test` (M3-17); 2× SEM04, both false |
| metricflow | **fails** | `constant_properties` pairs weren't migrated | 14× REF01/REF03: bare dbt measure names (adapter, J1 below) |
| palantir | **fails** | access policies; the v2 `bridge:` string leaves an invalid relationship (M3-12) | clean once the shim builds the Bridge hops |
| snowflake | **fails** | access policy `execution` | REF01: principal `Ana` isn't declared (correct) |

Shapes the migration did convert correctly:
- KeyPair `match` and `range_end` moved onto the last key pair, for both the SCD2 range and the FX asof.
- ViewMember became MemberPath.
- Verified examples became VerifiedQuery.
- v2 types became TYPES shapes, with the review note on `timestamp_tz`.
- Governance mixins became a `stewardship` part.
- `choose: max` is rejected, as JC-1 intends.

### 1b. Status of the M2 findings marked fixed

| M2 | Recheck | Verdict |
|---|---|---|
| 01 deep reference check | REF01 is reported inside unnamed parts (Grain.custom, Presentation, MeasureInput) | fixed |
| 02 role-aware resolution | Role is filtered at every scope level | fixed. Residual: bare dbt measure names don't resolve from the project scope (J1); view filters can't see base-model fields (M3-17) |
| 03 semantic rules | SEM01–05 exist | **regression:** SEM04 gives false positives (M3-03) |
| 04 MemberPath | `ship_country`/`bill_country` with `via` are distinguished | fixed |
| 05 KeyPair match | Migration is correct | fixed |
| 06 additivity | `not_additive_over` is filled, and `revenue_local` is semi-additive over `currency_code` | partly: affine formulas are wrong (M3-07); the semi-additive dimension is missing from the plan (M3-05) |
| 07 decompositions | `avg` = sum/count(value); variance and covariance use power sums; HLL and t-digest sketches | fixed. **New regression:** the `count_distinct` alias (M3-02) |
| 08 fan-out | `duplicate_insensitive` and the FANOUT rule exist | **broken for bare refs** (M3-03); works with qualified refs |
| 09 Visibility | Five values plus `QUERYABLE` | fixed. The docstring maps Cube `public: false` to `private`, contrary to J3 (M3-16) |
| 10 custom grains | `GrainDuration.grain` and interval grains validate | fixed in the model; bare grain names don't resolve (M3-09) |
| 11 MetricTime | The saved query with `metric_time` validates, and the rollup matcher handles it | fixed |
| 12 fill_nulls/join_to_timespine | On BaseMeasure, and they validate | fixed |
| 14 inline aggregates | A `inline_aggregate_scope` field exists | rule fixed; planning still ignores inline aggregates (M3-08) |
| 15, 16, 20, 24 | first/last only; `dedupe_by`; VendorExtension list; JC-4 written | fixed. There's no `reporting_timezone()` method (M3-22) |
| 17 Bridge | Hops with a weight validate | fixed in the model; the migration of v2 bridges is wrong (M3-12) |

### 1c. Re-translating each vendor directly into v3

`retranslate_probe.py` patches the v3 base document with the native v3 form of each construct that was lost in round 2. It then loads the document and runs the deep reference check.

| Vendor | Clean v3 home now | Still a loss or no home |
|---|---|---|
| Hex | `internal`/`private` visibility; relationship visibility; buyer/seller groups through MemberPath `via`; `pick: max` → `last` | group description (FieldGroup has none); `count_distinct` → approx (M3-02) |
| dbt MetricFlow | `fill_nulls_with`/`join_to_timespine` on simple metrics; `offset_to_grain: fiscal_quarter`; `metric_time`; percentile; non-additive dimension | `sum_boolean` (no alias); `is_partition`; `count_distinct` → approx (M3-02); bare measure names need qualifying by the adapter |
| Cube | interval/origin/offset grains; `geo`; `order` → `default_sort`; `time_shift` next (negative offset, meaning unstated); access `conditions` + member masking; `excludes` → DenyRule; `join_path` → `via`; `count_distinct_approx` → sketch | rolling `leading`/`offset`; `currency`; pre-aggregation `build_range`/`indexes`/`update_window`; refresh strategy `every` without a cron (enum has no "periodic"); `switch`; `propagate_filters_to_sub_query` (M2-18 deferred) |
| LookML | ship_to/bill_to; `access_filter` binds a UserAttribute; `access_grant` → DenyRule + `condition`; timeframes → `allowed_grains`; `sum_distinct` → `dedupe_by` | `always_filter` member (`ViewFilter.member` was refused); `tiers` bins; datagroup as a named shared RefreshPolicy; `convert_tz`; duration groups; `set`; `extends` |
| Snowflake | `execute_as` → ExecutionRightsRule; `using_relationships` → `BaseMeasure.via`; `PARTITION BY EXCLUDING` → `partition_mode`; per-pair asof; `private_access` → `internal` | view-level facts and dimensions (M2-19); Fact `level_of_detail`; instruction modules keyed by purpose |
| OSI | repeated `vendor_name` entries kept (VendorExtension list); composite relationships | `group_labels` (non-hierarchical; `Presentation.labels` holds localized labels); `default_aggregation: none` and `default_time_granularity: auto` fail as references (M3-09) |
| Palantir | m:n link → Bridge; `prominent`; side API names → `from_name`/`to_name`; property markings → ColumnMaskRule on a field | `title_field`; plural name, icon; interface links; shared value types; parent-child hierarchies |

Tally of the 36 probes: 24 clean, 12 with no home or failing a reference check.

---

## 2. Edge cases (facade answers judged)

Source: `edge3.yaml`, the v3-native document. FANOUT and SEM04 were also run on `edge3_qualified.yaml`, because of M3-03.

### 2a. The 21 round-2 cases

| # | Case | Facade answer | Verdict |
|---|---|---|---|
| 1 | Semi-additive balance | semi_additive over `snapshot_date`; plan: must keep `account` | Additivity is right. **The plan misses the snapshot dimension.** For "by account, all time", a daily rollup is chosen and the days are summed (M3-05) |
| 2 | Average daily balance (Formula with inline COUNT DISTINCT) | derivable from the SUM part alone | **Wrong reasoning.** The inline aggregate is ignored (M3-08) |
| 3 | Ratio of sums vs sum of ratios | `aov` non-additive, derivable from its components; `margin_pct_avg` = avg parts | correct |
| 4 | Distinct counts across grains | `buyers` not derivable | correct with the `count` + distinct spelling; **wrong with the `count_distinct` spelling** (M3-02) |
| 5 | Fan-out (orders.revenue by line category) | `[]` with bare refs; FANOUT with qualified refs | **M3-03.** The qualified answer is right, and `buyers` (distinct) is correctly exempt |
| 6 | Chasm trap | CHASM info: evaluate per model, then join | correct |
| 7 | M:N bridge | FANOUT warning even though a weight is declared | acceptable, but the weight is ignored (M3-18) |
| 8 | Role-playing | view `via` resolves; SEM04 is false with bare refs | model fixed; check noisy (M3-03) |
| 9 | SCD2 as-of | range on the last key pair | correct |
| 10 | Fiscal/retail calendars | `retail_week` resolves only as `edge.retail.retail_week` | M3-09 |
| 11 | Time zones/DST | rule is stated in DECISIONS only | minor (M3-22) |
| 12 | NULLs | avg part is COUNT(value); `ignores_nulls`; `empty_input_result` | correct |
| 13 | Period-over-period with missing periods | `join_to_timespine` + `fill_nulls_with` on the input | correct. The matcher picks a rollup without checking that it holds the prior-year rows (M3-06) |
| 14 | Trailing cumulative | derivable from components | The rollup matcher accepts a rollup that stores the derived value (M3-06) |
| 15 | Conversion funnel | not derivable; evaluated on canonical rows | correct. Three-step funnels still need chaining |
| 16 | LOD percent of parent | not derivable (LevelOfDetail) | correct, and conservative |
| 17 | Measure-as-dimension (CLV) | `from_measure` + `per_entity` + `via` | ok; filter context undefined (M2-18 deferred) |
| 18 | RLS with user attributes | RowFilterRule `binds` UserAttribute (`multiple: true`) | fixed. `AccessPolicy.condition` isn't checked for bound attributes (M3-20) |
| 19 | Required/default view filters | modes work; the required filter names no member | M2-23 still open (M3-15) |
| 20 | Rollup matching, non-additive | avg from parts yes; sketch yes; distinct no; ratio from components yes | right where parts are stored. Wrong when only the derived value is stored, and the matcher misses rollups that hold the parts (M3-06) |
| 21 | Multi-currency | UNIT error unless grouped by `currency_code` | correct |

### 2b. Ten new hard cases

| # | Case | Representable? | Facade | Verdict |
|---|---|---|---|---|
| N1 | Weighted average price | yes: Ratio of `sum(price*qty)` and `sum(qty)` | non-additive, derivable from both parts | correct. Not served by `lines_monthly`, which holds both parts (missed by M3-06) |
| N2 | Cohort retention | partly: `cohort_month` as `from_measure` min(sold_at) per customer; cohort size as LOD fixed | `retention_rate` not derivable | correct, but `dimension_type` has no time value, so the cohort can't be bucketed by grain |
| N3 | Sessionization | only as `source_text` (LAG window in a dimension) | — | no first-class home. Push to an engineering model (judgement J4) |
| N4 | Metric definition changes over time | `version: "2.0.0"` string only | — | **no home** for effective-dated definitions (M3-21) |
| N5 | Budget vs actual at different grains | Formula across models; CHASM reported | budget by week: no finding; budget by `order_lines.sold_at` (no path): no finding | **gap:** no GRAIN or PATH rule (M3-11) |
| N6 | Allocation | Bridge `weight` | ignored by checks and plans | gap (M3-18) |
| N7 | M:N with double-count correction | DISTINCT is fan-out safe; SUM warns | — | correct, but no "allocated vs naive" mode (M3-18) |
| N8 | Ragged/unbalanced or parent-child hierarchy | level hierarchies only | — | no home (M3-15) |
| N9 | Top-N with "other" | WindowCalculation rank exists; no "rank as dimension" with a remainder bucket | — | no home; judgement J4 |
| N10 | YTD with the fiscal year starting in July | Cumulative `grain_to_date: edge.retail.fiscal_year_jul` | derivable | Works only with the qualified grain (M3-09). A month rollup is accepted although `fiscal_year_jul` boundaries aren't checked against months (assumed aligned) |
| + | Affine formula `sales + 100` | yes | reported **additive** | **wrong** (M3-07) |

---

## 3. Vendor aggregation types against `BUILTIN_AGGREGATES`

| Vendor value | CAM | Additivity / fan-out safe | Verdict |
|---|---|---|---|
| count, sum, avg/average, min, max, bool_and/or, bit_and/or/xor, count_if, regr_count, median, percentile_cont/disc, mode, stddev/variance (samp and pop), covar, corr, any_value, `count_distinct_approx`/HLL | registry entries with correct additivity, decompositions, sketches and `duplicate_insensitive` | — | ok (Cube camelCase `countDistinctApprox` isn't an alias) |
| **`count_distinct`** (Hex, MetricFlow, Cube, LookML) | **approx_count_distinct**, through `"metricflow": "count_distinct"` and the any-dialect fallback in `lookup()` | N, sketch / yes | **wrong (M3-02).** Should be count + distinct |
| MetricFlow percentile with `use_approximate_percentile` | approx_percentile (t-digest) | sketch | ok. The adapter reads the flag |
| regr_slope etc., kurtosis, skewness, approx_top_k, max_by, min_by | no decomposition or sketch | N | minor: each is mergeable in principle |
| **MetricFlow `sum_boolean`** | **no home** (REF01) | — | add an alias for sum over a cast, or a dialect name |
| LookML `sum_distinct`, `average_distinct`, … | base + `dedupe_by` | as base | ok. `lookup()` returns None, so the adapter must map it |
| LookML `list` | array_agg | N | still not a distinct string list (minor) |
| LookML/Cube `number`, `string`, `date`, `yesno` | Formula | N | ok |
| LookML `percent_of_total`, `running_total`; Cube `rank` | WindowCalculation (`function` is now a Ref) | N | ok |

---

## 4. The agent-facing knowledge layer against the Anthropic article

### What the data model covers (good)

- Routing order as data (SourceRoutingPolicy, Chain of Responsibility, with a trace).
- DisambiguationRule with default and AmbiguityPolicy.
- GlossaryTerm with exact/broader bindings, `lookback_window`, `exclusions`, `counts_entity`, abbreviations and `not_to_be_confused_with`.
- AnswerProvenance, which carries every footer field the article lists.
- EvalSet/EvalCase/LaunchGate, and EvalRun with SHA, model, tokens and per-assertion results.
- CoChangeRule (PR hook), MonitoringSignal (semantic-layer resolution rate, correction rate) and KpiSanityCheck.
- DisclosureRule (`sql_only`, `redirect`).
- RankingPolicy (references, fan-out, recency, trust, excluded statuses).
- SEM05 and DRV rules that keep rollups derived.

All six of the article's control areas have a home.

### What the executor does (bad)

`resolve_concept` on `examples/knowledge.yaml`:

| Asked | Got | Governed answer | Verdict |
|---|---|---|---|
| "revenue" | curated tier: a verified query and a reference doc, both scored 1.0 | `dr_revenue` → net_sales, "use default and state" | **wrong tier, no single answer** |
| "sales" | same as "revenue" | same | wrong |
| "turnover" (a revenue synonym in the glossary) | raw_search hint: the glossary term, score 0 | net_sales | wrong |
| "net revenue" (a net_sales synonym) | a verified query | `ms_net_sales` | indirect |
| "active customers" | `ms_active_customers`, count distinct over any period | glossary: the certified binding is the segment `active_customer_90d`; the measure is only "broader" | **wrong object**, an agent would over-count |
| "customers" | reference docs | `dr_customer` with `on_ambiguity: ask_user` | the "clarify" isn't surfaced |
| "sales last quarter" | nothing (all 4 tiers tried) | net_sales + a last-quarter window | no phrase handling |
| "GS", "DOS" (glossary abbreviations) | nothing | gross_sales, days_of_supply | missed |
| "amount" | transformation graph: `sales_daily_legacy`, score 0.05 | the legacy table is described as deprecated, but no Lifecycle is set; a known issue says "do not use" | answered with the deprecated table |
| "order lines" (engineering example) | raw source tables `raw_erp.order_lines` | the mart `fact_order_line` | **no layer/tier signal; grain never read** (M3-10) |

The facade also reports `net_sales` as `certified=False`, although a StewardshipAnnotation marks it canonical. The facade reads `obj.stewardship` and never applies annotations.

Judged against the article's points:

| Article point | Verdict |
|---|---|
| Single governed answer | Not met. M3-04 and M3-14 |
| Routing order | Implemented as data and executed |
| Provenance | Record exists; `resolve_concept` doesn't produce one (M3-14) |
| Eval sets | Complete as data |
| Staleness controls | Complete as data |
| Entity disambiguation | Modeled, but never executed |

---

## 5. Findings

### M3-01 critical, migration: v2 access policies, conversion pairs and bridges aren't migrated

**Why it matters.** `_v2_to_v3` has no step for `AccessPolicy.policy_kind`/`predicate`/`allowed_members`/`mask`/`execute_as`. Every v2 file with a policy fails validation; that's 5 of the 7 vendor files plus edge. MetricFlow `constant_properties: [[a, b]]` and dimensions that carry only a vendor bag (Cube `switch`) fail too.

**Fix.** `shim.py` is a working draft of the migration step. It also builds Bridge hops (M3-12).

```python
def _step_access_policy(d, path):
    if path[-1:] == ("access_policies",) and "policy_kind" in d:
        k = d.pop("policy_kind")
        if k == "row_filter":
            p = d.pop("predicate")
            d["rule"] = {"kind": "row_filter_rule", "predicate": p, "binds": sorted(_session_vars(p))}
        elif k == "member_grant" and "allowed_members" in d:
            d["rule"] = {"kind": "member_grant_rule", "allowed_members": d.pop("allowed_members")}
        elif k == "column_mask":
            d["rule"] = {"kind": "column_mask_rule", "targets": d.pop("masked_members", d.get("applies_to")),
                         "strategy": _mask_from_v2(d.pop("mask", None))}
        elif k == "execution":
            d["rule"] = {"kind": "execution_rights_rule", "execute_as": d.pop("execute_as", "caller").lower()}
        else:
            raise MigrationError(f"{d.get('name')}: v2 {k} policy needs a hand-written rule")
    return d
```

Add a regression test that loads every file in `tests/fixtures` and round-2's `*.cam.yaml`.

### M3-02 critical, data: `count_distinct` resolves to approx_count_distinct

**Why it matters.** `approx_count_distinct.dialect_names` contains `"metricflow": "count_distinct"`. `lookup()` then falls back to any dialect's spelling. So every vendor's exact `count_distinct` becomes HLL, and `rollup_plan` says it's derivable by sketch. In `probe_countdistinct.txt`, an exact distinct count by month is served from a daily rollup, which gives a wrong number.

**Fix.** Remove that dialect name. Map vendor spellings to a call shape, not a function:

```python
VENDOR_AGG_ALIASES = {"count_distinct": ("count", {"distinct": True}), "countDistinct": ("count", {"distinct": True}),
                      "sum_boolean": ("sum", {"cast": "integer"}), "count_distinct_approx": ("approx_count_distinct", {}),
                      "countDistinctApprox": ("approx_count_distinct", {}), "sum_distinct": ("sum", {"dedupe": True})}
# lookup(): drop the any-dialect fallback; a spelling counts only for the dialect that owns it.
```

### M3-03 critical, facade: relationship refs are resolved from scope `""`

**Why it matters.** `_fans_out`, `_reachable` and `check_project` call `self._ref_path(r.from_model, "", "SemanticModel")`. A relationship with `from_model: orders` (valid under D-REF, and what Hex, edge and LookML use) yields the string `"orders"`, which never equals `"hex.orders"`. Two effects:
- FANOUT never fires.
- SEM04 reports every cross-model view member as unreachable.

**Fix.** Iterate over entries:

```python
rels = [(self._ref_path(e.obj.from_model, e.path, "SemanticModel"),
         self._ref_path(e.obj.to_model, e.path, "SemanticModel"), e.obj.cardinality.value)
        for e in self._entries if isinstance(e.obj, SemanticRelationship)]
```

Add a test that uses bare model names.

### M3-04 critical, facade and knowledge: `resolve_concept` ignores glossary, disambiguation and annotations

**Why it matters.** The semantic tier matches only member names, labels and synonyms. As a result:
- GlossaryTerm bindings (exact vs broader), abbreviations and synonyms are never read.
- DisambiguationRule is never executed.
- `is_certified` and ranking don't apply StewardshipAnnotations.

This defeats the article's main failure mode, concept-to-entity ambiguity, and the "single governed answer" goal. See the section 4 table.

**Fix.** Add a step 0 in the governed lookup, and give the DTO new fields (API 2.2, additive):

```python
@dataclass(frozen=True, kw_only=True)
class Resolution:  # added fields
    answer: str | None = None            # the one governed object, when there is one
    clarify: tuple[str, ...] = ()        # candidate meanings when on_ambiguity == ask_user
    statement: str | None = None         # "Revenue = net sales (default)" for use_default_and_state
    via_rule: str | None = None          # disambiguation rule or glossary term used
def _tier_semantic_layer(self, concept):
    rule = self._disambiguation(concept)          # phrases, case-folded, plural-stripped
    term = rule.default_term if rule else self._glossary(concept)  # name, synonyms, abbreviations
    if term: return [self._candidate(b) for b in term.bindings if b.match == "exact"]  # broader -> note only
    ...
```

Use `stewardship_of(obj, doc)` (annotation-aware) in `_info`, `_tier_semantic_layer` and `candidates_for`.

### M3-05 major, facade: semi-additive plans omit the non-additive dimension, and choices carry no recipe

**Why it matters.** For `ending_balance`, `must_keep = (account,)` only. "By account, all time" picks `balance_by_account_daily`, and nothing tells the executor to take the last day instead of summing.

**Fix.**
- When the query doesn't group by `non_additive.dimension`, require the stored artifact to keep that dimension.
- Add a recipe to `RollupChoice`:

```python
reaggregate: tuple[tuple[str, str], ...] = ()  # (measure, "sum" | "min" | "merge:hll_merge" | "recombine:s/n" | "last over snapshot_date within account, then sum")
```

### M3-06 major, facade: the rollup matcher tests derived measures by name, not by parts

**Why it matters.** Two errors in opposite directions:
- **Wrong reuse.** `aov_only`, which stores only `aov` daily, is chosen for `aov` by month. `t7d_daily` is chosen for `sales_t7d` by quarter and for a query with no time at all. Neither stores the parts.
- **Missed reuse.** `weighted_avg_price` and `sales_plus_fee` aren't served by `lines_monthly`, which holds every part.

Time look-backs (Cumulative windows, PeriodComparison offsets) also aren't checked against the stored grain or range.

**Fix.** In `_covers`:
- On an exact match, accept a stored derived value.
- Otherwise require `set(plan.parts) <= stored_parts`, where `stored_parts` expands each stored base measure to its decomposition parts.
- For Cumulative/offset inputs, require `stored grain <= window/offset grain` and no row-range filter that cuts the look-back.

### M3-07 major, facade: affine formulas are reported additive

**Why it matters.** `_linear` accepts literals, so `sales + 100` is "additive". Summing groups adds 100 per group.

**Fix.** Allow literals only as factors:

```python
def _linear(e):
    if isinstance(e, AliasRef): return True
    if isinstance(e, Operator) and e.op in (add, sub, neg, pos): return all(_linear(o) for o in e.operands)
    if isinstance(e, Operator) and e.op == mul: return sum(not isinstance(o, Literal_) for o in e.operands) == 1 and all(_linear(o) or isinstance(o, Literal_) for o in e.operands)
    if isinstance(e, Operator) and e.op == div: return _linear(e.operands[0]) and isinstance(e.operands[1], Literal_)
    return False
```

### M3-08 major, facade: inline aggregates are invisible to planning and fan-out (J8 lifting not implemented)

**Why it matters.** `avg_daily_balance = SUM(balance) / COUNT(DISTINCT snapshot_date)` plans as derivable from the SUM alone. A monthly rollup is chosen for quarterly results. That happens to be right here, because days don't overlap across months, but it's wrong for any regrouping across non-time dimensions. FANOUT and CHASM also skip inline aggregates.

**Fix.** Add `analysis.lift_inline_aggregates(measure) -> DerivedMeasure`, which turns each AggregateCall into a synthetic BaseMeasure on its argument's model. Call it at the top of `_plan`, `_additivity` and `check_semantic_query`.

### M3-09 major, resolution: bare custom-grain names don't resolve; OSI `none` and `auto` give REF01

**Why it matters.** `Grain.custom` is resolved from the measure's or view's scope. Custom grains live at `project.calendar.grain`, so `retail_week` and `fiscal_year_jul` resolve only when the calendar is written out. The migration leaves v2 bare grains as they are. OSI's documented tokens `none` (default aggregation) and `auto` (time granularity) now fail as references.

**Fix.**
- Resolve the CustomGrain role in the owning project's `default_calendar`, then in each of its calendars. If more than one calendar matches, report an error.
- Model `default_aggregation: Ref | Literal["none"]` and `default_grain: Grain | Literal["auto"]`.

### M3-10 major, facade: ranked lineage can't see grain, layer or annotated lifecycle

**Why it matters.** Candidates take `grain=getattr(obj, "grain_spec", None)`, and no class has that attribute, so every candidate is "grain not declared". LayerKind (raw/staging/mart) isn't a signal, and a deprecated table without a Lifecycle wins. "Order lines" returns raw ERP tables instead of `fact_order_line`, which the article's tiering forbids.

**Fix.** Build the candidate's GrainSpec from the FactTable/DimensionTable role of the relation, else from `stewardship.documentation.grain` (statement only). Add a `layer` weight to RankingWeights (mart 1.0, intermediate 0.5, staging 0.2, raw 0) and exclude `raw` by default. Make `is_deprecated` annotation-aware.

### M3-11 major, facade: no GRAIN or PATH checks on semantic queries

**Why it matters.** Monthly `budget_amount` grouped by week, and `budget_amount` grouped by `order_lines.sold_at` with no join path, both return `[]`. Budget-vs-actual is the textbook case.

**Fix.**

```python
if g.grain finer than td.min_grain or (td.allowed_grains and g.grain not in td.allowed_grains):
    out.append(Finding(rule="GRAIN", severity="error", ...))
if not self._reachable(home, dm):
    out.append(Finding(rule="PATH", severity="error", message=f"{dm} has no join path from {home}"))
```

### M3-12 major, migration and rule: a v2 m:n bridge silently changes meaning

**Why it matters.** The migration parks `bridge: account_holders` in a bag. It keeps `keys` that join `accounts` to `account_holders.account`, while the relationship says `to_model: customers_scd`. SEM03 checks only `from_key`, and no review note is written. Palantir's bridge has no keys at all, so the document becomes invalid.

**Fix.** Infer one hop when the bridge model's foreign entities match each side's primary entity uniquely (as `shim.py` does). Otherwise raise MigrationError. Add the rule `SEM03b: to_key must be a member of to_model`.

### M3-13 minor, knowledge: no phrase normalisation

**Why it matters.** "Sales last quarter", plurals and `GS`/`DOS` find nothing.

**Fix.** Add a normaliser to `ConceptRequest`: strip time phrases into `time_window` (against the calendar), stem plurals, and expand glossary abbreviations.

### M3-14 minor, facade: Resolution has no chosen answer and no provenance

**Why it matters.** Several candidates with score 1.0 come back. Owner, lifecycle, freshness, disclosure mode and the `AnswerProvenance` seed aren't returned.

**Fix.** Add `Resolution.provenance() -> AnswerProvenance` (tier, method, objects, owning team, lifecycle, `DisclosureRule` mode). Break ties with certified first, then fewest hops.

### M3-15 minor, model: remaining vendor constructs with no home

**Why it matters.** These are the "no home" rows of section 1c:
- `sum_boolean`
- Cumulative `leading`/`offset`
- `Presentation.currency` and `group_labels: tuple[str, ...]`
- pre-aggregation `build_range`/`indexes`
- RefreshPolicy `every` without a strategy enum value
- `ViewFilter.member` (M2-23)
- tier bins
- a named shared RefreshPolicy
- view-level fields and `Fact.level_of_detail` (M2-19)
- `SemanticModel.title_field`
- parent-child or ragged hierarchies: `Hierarchy.parent_child: (child, parent)` plus `ragged: bool`

**Fix.** Each is one field or one small class.

### M3-16 minor, documentation: the Visibility docstring maps Cube `public: false` to `private`

**Why it matters.** Cube members with `public: false` can still be referenced across cubes. That is `internal` (J3). Two adapter authors will disagree.

**Fix.** Change the docstring.

### M3-17 minor, resolution: view filters can't see base-model fields by bare name

**Why it matters.** LookML `is_test` in an explore filter doesn't resolve.

**Fix.** Make a view's scope chain view, then `base_model`, then project.

### M3-18 minor, facade: the bridge weight is ignored

**Why it matters.** FANOUT warns on weighted bridges, and nothing says "allocated" vs "naive" totals.

**Fix.** Add `SemanticQuery.bridge_mode: Literal["allocate", "distinct", "naive"] = "allocate"`. Stay silent when a weight exists and the mode is `allocate`.

### M3-19 minor, model: sessionization and top-N with "other" have no home

**Fix.** Document that both belong in engineering models (sessionization) or the query layer (`SemanticQuery.limit_other_bucket: bool`). See J4.

### M3-20 minor, governance: `AccessPolicy.condition` session variables are unchecked

**Why it matters.** The `department` attribute was never declared and still passes.

**Fix.** Run the RowFilterRule `binds` check on `condition` too.

### M3-21 minor, model: definitions can't be dated

**Why it matters.** `Versioned.version` is a string. An agent asked about "active customers in 2025" can't find the definition that was valid then.

**Fix.** Add `effective_from` and `effective_to` on MeasureBase, plus a `supersedes: Ref` link. `resolve_concept(as_of=...)` then picks by date.

### M3-22 minor, facade: small gaps

- There's no `reporting_timezone(query)`, although the JC-4 rule is written.
- A negative PeriodComparison offset (Cube `next`) has no stated meaning.
- A fiscal `grain_to_date` isn't checked against month alignment.

---

## 6. Judgement calls

**J1. Project-global measure names (dbt).**
- (a) The adapter qualifies names.
- (b) The resolver adds a "unique in project for role Measure" lookup.

Recommendation: (a). It keeps resolution exact (D-REF). The MetricFlow adapter must emit `jaffle.orders.revenue`. Document it in `formats.py`.

**J2. What a rollup stores for a derived measure.** Recommendation: it stores the plan's parts. A derived value is accepted only on an exact grain match. This makes "rollups derive mechanically" checkable (M3-06).

**J3. Disambiguation placement.**
- (a) Inside the semantic tier.
- (b) A separate tier 0.

Recommendation: (a). The article treats the semantic layer plus disambiguation as one governed lookup, and the routing trace stays four steps.

**J4. Sessionization, top-N "other", ragged hierarchies.** Recommendation: model parent-child hierarchies in semantic.py, because vendors (LookML, Power BI, Palantir) have them. Leave sessionization to engineering models with a declared grain. Put top-N "other" in the query layer.

**J5. Ranking by layer.** Recommendation: exclude `raw` and `staging` from answers by default, and allow them only as hints (raw_search tier). This follows the article: "routing to canonical first".

---

## 7. Completeness verdict

The **semantic model is about 90% complete** for the seven vendors. Core shapes round-trip, and the twelve remaining "no home" constructs are each one field or one small class. The **facade's semantic answers are about 60% correct**: additivity and fan-out logic are mostly right, but scoping bugs and the rollup matcher make the stable answers wrong in ordinary documents. The **knowledge data model is complete** for the article's controls. **Knowledge execution is about 40%**: routing runs, but the governed-answer step ignores glossary, disambiguation and annotations.

| Gap | Cost |
|---|---|
| M3-01 migration of policies, pairs and bridges (+ fixture regression test) | cheap |
| M3-02 `count_distinct` alias | cheap |
| M3-03 relationship scope | cheap |
| M3-07 affine additivity; M3-09 grain/token resolution; M3-16, M3-17, M3-20 | cheap |
| M3-04 glossary and disambiguation in resolution; M3-14 provenance | moderate (new DTO fields, API 2.2) |
| M3-05, M3-06 rollup plans with parts and recipes | moderate |
| M3-10 grain and layer in ranking | moderate (needs role and annotation lookup) |
| M3-11 GRAIN and PATH rules | cheap |
| M3-08 lifting inline aggregates | moderate |
| M3-12 bridge migration | cheap |
| M3-15 vendor no-home fields | cheap each, moderate in total |
| M3-21 effective-dated definitions | significant trade-off: time-travel semantics across resolution, evals and lineage |
| M3-13 phrase normalisation | significant trade-off: NL parsing inside the model library vs the agent. Recommend keeping it in the agent and making `ConceptRequest` carry `time_window` |

After the cheap and moderate items (about two focused work rounds), the stable facade would answer additivity, fan-out, rollup choice and concept resolution correctly on every round-2 and round-3 probe.
