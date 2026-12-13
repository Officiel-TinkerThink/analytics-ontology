# Critic round 1: vendor adapters (CAM v1.0)

Docs fetched 2026-12-11. Every page listed in the brief loaded. For Palantir only the overview pages were read, not the metadata reference. Status: clean / loss / none (no home). Finding ids are in brackets.

## Headline

1. **No semantic join edge** (A01, critical). Every vendor has one, but `JoinPathStep` has no from/to model, name, alias or ON condition, and no link to `JoinKeyPair`, which only the query-level `Join` owns. The LookML adapter's `Join.join_type` creates a Join with no QueryBlock, which breaks V21.
2. **No container** (A02, critical). Nothing owns top-level metrics, joins and views (OSI document, LookML model, dbt project, Snowflake semantic view). OSI and Snowflake are mapped to `SemanticView`, which requires a single `view_base` they don't have.
3. **Free-form aggregate metrics have no home** (A03, critical). OSI, Snowflake, Hex `func_sql`, Cube `number` and LookML `number` all write SQL like `SUM(a)/COUNT(DISTINCT b)`.
4. **Expressions can't reference semantic members** (A05, critical). `ColumnReference` → physical Field only, but every vendor filter refers to dimensions or metrics.
5. **No round-trip carriers** for vendor extensions (A06) or for non-SQL and templated expression languages (A04).
6. **Six wrong gap_analysis cells**, listed at the end.

---

## 1. Hex (modeling specification)

| Construct | Status | Target / loss |
|---|---|---|
| dimension `expr_calc`, measure `func_calc` (Hex formula language) | none | no language attribute [A04] |
| dimension `unique: true` | loss | SemanticEntity; unique vs primary is ambiguous |
| measure `func` `stddev_pop`, `variance_pop` | loss | not in AggregationFunction [A17] |
| measure `func_sql` (any aggregating SQL) | none | [A03] |
| measure `filters` (list of boolean dims) | loss | metric_filter is 0..1 and can't reference a dimension [A05] |
| `semi_additive.groupings` | none | [A16] |
| relation `id` (alias), `target`, `type`, `join_sql`, `visibility` | none | [A01] |
| group items `...`, `~item`, name/description overrides | none | [A07] |
| `${relation.dim}`, `${measure}` | none | [A05] |

Clean: `id`, `type`, base_sql_table/query, name, description, visibility, data types, `expr_sql`, `of`, `semi_additive.over/pick`, view `base`, group `relation` and nesting.

Round trip:
```yaml
id: orders
type: model
base_sql_table: analytics.orders
dimensions:
  - {id: order_id, type: number, unique: true}
  - {id: is_paid, type: boolean, expr_sql: "status = 'paid'"}
measures:
  - {id: aov, func_sql: "sum(amount) / count(distinct order_id)", filters: [is_paid]}
relations:
  - {id: buyer, target: customers, type: many_to_one, join_sql: "customer_id = ${buyer}.id"}
```
Canonical: SemanticModel → model_of Table; SemanticEntity(order_id); Dimension(is_paid, is_filter_flag). `aov` is neither a BaseMetric (two aggregates) nor a DerivedMetric (no metric inputs). The relation becomes an orphan JoinPathStep with no target, alias or condition. Back out: `aov` and `buyer` are lost, and `unique` becomes primary.

## 2. dbt MetricFlow (v1.12+)

The current spec puts `semantic_model:` on the dbt model, puts entities and dimensions on `columns`, and says "Simple metrics replace measures" (https://docs.getdbt.com/docs/build/semantic-models). The adapter still describes measures.

| Construct | Status | Target / loss |
|---|---|---|
| `semantic_model.config.meta`, `enabled` | none | [A06] |
| dimension `validity_params is_start/is_end` | none | scd_validity_field is physical only [A26] |
| `percentile_type` discrete/continuous | loss | [A17] |
| `non_additive_dimension.group_by` | none | [A16] |
| `join_to_timespine` | none | [A09] |
| `filter` with `Dimension()`/`Entity()`/`Metric()` | loss | opaque text [A05] |
| input_metrics `offset_to_grain` | none | MetricInput has offset_window only [A26] |
| conversion `constant_properties` | none | [A26] |
| saved query (metrics optional, group_by entities) | loss | asks_metric 1..n; GroupByItem → Dimension only [A13] |
| saved query `exports`, `config.cache` | none | [A12, A13] |
| time spine `standard_granularity_column`, `custom_granularities {name, column_name}` | none | Relation(time_spine) drops both [A09] |

Clean: name, label, description, agg_time_dimension, primary_entity, entity types and `expr`, dimension types, `granularity`, `is_partition`, `derived_semantics`, simple `agg`/`expr`/`percentile`, `fill_nulls_with`, ratio, cumulative, conversion core keys, `config.tags`, `group` (→ owner).

Round trip:
```yaml
metrics:
  - name: wow_revenue_growth
    type: derived
    expr: revenue - revenue_lw
    input_metrics:
      - {name: revenue}
      - {name: revenue, alias: revenue_lw, offset_window: 1 week,
         filter: "{{ Dimension('customer__region') }} = 'EU'"}
```
Canonical: DerivedMetric + 2 MetricInput. The input_filter Condition has no left operand that can point at `region` via entity `customer`, so the filter survives only as text. `unit` (card 1) has to be invented to pass V21. Back out: the output matches only if the original string is kept. It can't be re-rendered from the tree.

## 3. Cube

| Construct | Status | Target / loss |
|---|---|---|
| `sql_alias`, `meta`, `meta.ai_context` | none | [A06, A22] |
| `extends` (cube, view) | loss | LineageEdge can't hold overrides [A14] |
| cube `refresh_key` | none | [A12] |
| `calendar: true`, named `time_shift` on dimensions, custom `granularities {interval, offset, origin, sql}` | none / loss | [A09] |
| `access_policy {group(s), conditions, member_level, row_level, member_masking}` | loss | [A11] |
| join `name`, `alias`, `relationship`, `sql` | none | [A01] |
| dimension type `switch`; `geo` (latitude+longitude) | loss | not in DimensionType; one expression only |
| dimension `case` labels | loss | no SemanticField→ValueDomain [A21] |
| `sub_query`, `propagate_filters_to_sub_query` | none | [A25] |
| `format`, `currency`, `links`, `order`, `drill_members` | none | [A08] |
| measure `number` with non-measure refs; `number_agg`, `string`, `time`, `boolean` | none | [A03] |
| `rolling_window.leading`, `offset` | loss | window is one string |
| `time_shift` list, `type: next`, `time_dimension` | loss | one offset, no direction [A09] |
| `multi_stage`, `grain`, multi-stage `filter`, `case/switch` measures | none | [A15] |
| hierarchy (levels across cubes) | loss | Hierarchy has no owner [A20] |
| view `cubes {includes, excludes, prefix, alias, title, format, meta}`; `folders` | loss | [A07] |
| view-level `measures`/`dimensions` | none | [A02] |
| view `default_filters {…, unless}` | loss | [A10] |
| pre-agg `time_dimensions` (several), `refresh_key {sql, incremental, update_window}`, `scheduled_refresh`, `union_with_source_data` | loss | [A12] |

Clean: name, title, description, public, sql/sql_table, data_source, primary_key, base measure types, measure `filters`, segments, pre-agg type/measures/dimensions/segments/granularity/partition_granularity/indexes/rollups/build_range. The adapter's `shown` is not a documented parameter.

Round trip: `joins: [{name: users, alias: buyer, relationship: many_to_one, sql: "{CUBE}.buyer_id = {buyer.id}"}]` and `{name: paid_share, type: number, multi_stage: true, sql: "{paid_count} / {count}", grain: {exclude: [status]}}`. Canonical: RatioMetric only. Back out: the alias join and `grain.exclude` are gone, so the metric now computes a different number.

## 4. LookML

| Construct | Status | Target / loss |
|---|---|---|
| model (connection, datagroups, access_grants) | none | "namespace" is not a class [A02] |
| join `relationship`, `type`, `sql_on`, `foreign_key`, `sql_where`, `from`, `required_joins` | none | [A01]; joins are per explore |
| `sql_always_where`/`having`, `always_filter`, `conditionally_filter` | loss | one 0..1 always_filter [A10] |
| `access_filter`, `required_access_grants`, `access_grant` | loss | [A11] |
| `persist_with`, `persist_for`, datagroups, PDT triggers | none | [A12] |
| `derived_table.explore_source` (NDT), explore `query` | loss / none | [A13] |
| `extends`, `extension: required`, refinements, `final` | none | [A14] |
| `set`, `drill_fields`, `group_label`, `value_format(_name)`, `html`, `link` | none | adapter's set→FieldGroup is wrong [A08] |
| `case`, `allowed_value` labels, `suggestions` | loss | [A21] |
| `*_distinct` measures + `sql_distinct_key`; `list`, `date`, `string`, `yesno` measures | none | [A17] |
| `period_over_period {based_on_time, kind, custom_calendar_period}` | loss | [A09] |
| `tiers`, `convert_tz`, duration dimension_group, `units` | loss | minor |
| filter field (templated) | loss | no predicate-valued parameter kind |

Clean: explore/view basics, labels, descriptions, hidden, synonyms, sql_table_name, derived_table.sql, primary_key, dimension_group timeframes, base measure types, percent_of_total/running_total/percent_of_previous, measure filters, parameter (minus labels), aggregate_table.

Round trip: explore `orders` with `sql_always_where: ${orders.is_test} = no`, `always_filter: {filters: [orders.created_date: "7 days"]}` and `join: buyer {from: users, sql_on: ${orders.buyer_id} = ${buyer.id}, relationship: many_to_one}`. Canonical: both filters collapse into one AND in `always_filter`, and the join has no home. Back out: the 7-day filter becomes mandatory and the join is lost.

## 5. Snowflake semantic views (YAML)

| Construct | Status | Target / loss |
|---|---|---|
| object `tags` (db.schema.tag + value) | loss | Governed.tags is a string [A06] |
| `execute_as` | none | [A11] |
| `imports` | none | [A14] |
| `max_staleness` (materializations) | none | [A12] |
| `custom_instructions`, `module_custom_instructions` | none | [A22] |
| verified query `verified_at`, `verified_by`, `use_as_onboarding_question` | none | [A22] |
| `sample_values`, `is_enum` on dimensions | loss | SampleValue hangs off a physical FieldProfile with required profiled_at [A21] |
| `cortex_search_service` | loss | domain_reference → Field, not a service [A21] |
| table metrics with free SQL | loss | [A03] |
| view-level metrics | loss | no owner [A02] |
| `non_additive_dimensions` list with `sort_direction`, `null_order` | loss | [A16] |
| `using_relationships` | none | [A19] |
| relationship (name, left/right table, columns) | none | [A01] |
| column `type: range` + `right_range` | none | [A24] |
| column `type: asof` | loss | operator only |

Clean: name, description, `variables`, base_table/definition, keys, dimension/time_dimension/fact expr/data_type/synonyms, `access_modifier`, table `filters` (Segment), `labels: [filter]` (is_filter_flag, missing from adapter), verified query question/sql.

Round trip:
```yaml
tables:
  - name: balances
    base_table: {database: fin, schema: core, table: daily_balance}
    dimensions: [{name: account_type, expr: acct_type, data_type: varchar, is_enum: true, sample_values: [CHK, SAV]}]
    time_dimensions: [{name: as_of, expr: as_of_date, data_type: date}]
    metrics:
      - name: closing_balance
        expr: SUM(balance)
        non_additive_dimensions: [{table: balances, dimension: as_of, sort_direction: descending, null_order: last}]
```
Canonical: BaseMetric(sum, semi_additive, last). The samples need a fake FieldProfile on physical `acct_type`. Everything has to be wrapped in a SemanticView with an arbitrary `view_base`. Back out: sort direction and null order come back as defaults, and the samples are lost unless profiling is re-read.

## 6. Apache Ossie (OSI) 0.3.0.dev0

| Construct | Status | Target / loss |
|---|---|---|
| document `version`, `name` | none | SemanticView needs view_base [A02] |
| `ai_context.instructions` | none | [A22] |
| dataset `source` with undeclared columns | loss | has_field 1..n fails; "The Ossie document does not declare them" [A18] |
| measure-relation source, `AGG(source.measure)` | none | model can't sit on a semantic source |
| `expression.nonportable_dialects` | none | [A04] |
| field `label` | none | missing from adapter [A08] |
| dataset/model metrics (free SQL), `AGG(dataset.metric)` | loss | [A03, A05] |
| relationship `name`, `from_columns`, `to_columns`, `cardinality`, `ai_context` | none | [A01] |
| `group_labels` | loss | adapter → FieldGroup is wrong; labels "do not form a hierarchy" [A08] |
| `default_aggregation` | none | no attribute [A08] |
| `default_time_granularity` | loss | mapped to min_grain, which is the finest grain, not the suggested one [A09] |
| `nonportable_extensions` | none | spec: consumers "MUST preserve `data`" [A06] |

Clean: field name/expression.sql/datatype/display_name/description, `is_time`, keys, `hidden`, `desired_direction`, ai_context synonyms and examples.

Round trip (the spec's complete example): two datasets, one relationship, and model metric `SUM(orders.amount) / COUNT(DISTINCT customers.id)`. Back out: the relationship, the model metric, the document name/version and the extensions are all lost, which breaks the spec's MUST.

## 7. Palantir Ontology (overview pages only)

| Construct | Status | Target / loss |
|---|---|---|
| object type metadata (plural name, icon, status, visibility prominent/normal/hidden, multiple datasources) | loss | Visibility values differ |
| base types struct, time series, media, vector, marking | loss | missing from DataTypeFamily |
| title key | loss | mapped to a string, needs a field link [A23] |
| shared property | none | SemanticField is a composition part (source_card 1) [A23] |
| interface (extends many, implemented by many) | none | mapped to CAM's own meta-level `interfaces:` [A23] |
| link type with two named sides, self links | loss | EntityRelationship has one role_name [A01] |
| action type (parameters, rules, submission criteria) and functions | none | mapped to CAM's own `actions:`/`functions:` [A23] |
| object set | loss | SemanticQuery needs asks_metric 1..n [A13] |
| markings, roles | loss | [A11] |

Clean: object type (BusinessEntity + Relation), property, primary key, value type (minus the base-type link), many-to-many link.

Round trip: `Employee` implementing interface `Person`, self link `manager ↔ direct_reports`, action `ChangeManager`. Back out: an object type with a one-sided link; the interface and action are lost.

---

## Findings and fixes

The snippets use the model's format. `text` stands in for JSON, because the validator's PRIM set has no `json`. All snippets merged into a copy of model.yaml pass validate_model.py with 0 errors.

**A01 critical. A semantic join edge (Hex, Cube, LookML, Snowflake, OSI, Palantir).**
```yaml
classes:
  SemanticRelationship:
    module: semantic
    extends: OntologyObject
    implements: [Governed]
    properties:
      alias: {type: string, card: "0..1", description: Role name when the same target is joined twice (Cube alias, Hex relation id, LookML join with from).}
      cardinality: {type: Cardinality, card: "1"}
      join_type: {type: JoinType, card: "1"}
      from_side_name: {type: string, card: "0..1"}
      to_side_name: {type: string, card: "0..1"}
      visibility: {type: Visibility, card: "1", default: public}
links:
  - {name: relationship_from, from: SemanticRelationship, to: SemanticModel, card: "1", source_card: "0..n", kind: association}
  - {name: relationship_to, from: SemanticRelationship, to: SemanticModel, card: "1", source_card: "0..n", kind: association}
  - {name: relationship_key, from: SemanticRelationship, to: JoinKeyPair, card: "0..n", source_card: "0..1", kind: composition, note: "Ordered. A JoinKeyPair is owned by a Join or a SemanticRelationship, never both; change join_key source_card to 0..1."}
  - {name: relationship_condition, from: SemanticRelationship, to: PredicateNode, card: "0..1", source_card: "0..1", kind: composition, note: Free ON text (sql_on, join_sql, Cube sql) not reducible to key pairs.}
  - {name: step_relationship, from: JoinPathStep, to: SemanticRelationship, card: "1", source_card: "0..n", kind: association}
  - {name: view_relationship, from: SemanticView, to: SemanticRelationship, card: "0..n", source_card: "0..1", kind: composition, note: LookML joins declared per explore.}
```
Adapter lines: `cube.join: SemanticRelationship(+relationship_condition)`, `lookml.join: SemanticRelationship owned by SemanticView`, and remove `Join.join_type` from LookML.

**A02 critical. A container.**
```yaml
classes:
  SemanticProject:
    module: semantic
    extends: OntologyObject
    implements: [Governed, Versioned]
    properties:
      spec_version: {type: string, card: "0..1"}
links:
  - {name: project_model, from: SemanticProject, to: SemanticModel, card: "0..n", source_card: "1", kind: composition}
  - {name: project_view, from: SemanticProject, to: SemanticView, card: "0..n", source_card: "1", kind: composition}
  - {name: project_relationship, from: SemanticProject, to: SemanticRelationship, card: "0..n", source_card: "0..1", kind: composition}
  - {name: project_metric, from: SemanticProject, to: Metric, card: "0..n", source_card: "0..1", kind: composition}
  - {name: view_metric, from: SemanticView, to: Metric, card: "0..n", source_card: "0..1", kind: composition, note: Cube view measures, Snowflake view-level metrics.}
  - {name: view_field, from: SemanticView, to: SemanticField, card: "0..n", source_card: "0..1", kind: composition}
```
Also change `view_base` to card "0..1", because Snowflake semantic views and OSI documents have no single base. Then `osi.semantic model: SemanticProject` and `snowflake.semantic view: SemanticProject + SemanticView(view_base empty)`.

**A03 critical. Free-form aggregate metric.**
```yaml
value_types:
  MetricKind: [base, expression, ratio, derived, cumulative, conversion, period_offset, window, snapshot]
classes:
  ExpressionMetric:
    module: semantic
    extends: Metric
links:
  - {name: metric_expression, from: ExpressionMetric, to: Expression, card: "1", source_card: "0..1", kind: composition}
```
Classification rule 8: "aggregates in the formula reference fields, not metrics → ExpressionMetric; normalize to BaseMetric only when it is exactly one aggregate."

**A04 major. Expression languages and variants (OSI nonportable_dialects, Hex expr_calc, Jinja, Liquid, Cube templates).**
```yaml
value_types:
  ExpressionLanguage: [sql, ossie_sql, hex_calc, dbt_jinja_sql, lookml_liquid_sql, cube_template_sql, other]
classes:
  ExpressionVariant:
    module: query
    extends: OntologyObject
    properties:
      language: {type: ExpressionLanguage, card: "1"}
      dialect: {type: string, card: "0..1"}
      text: {type: text, card: "1"}
      is_portable: {type: boolean, card: "1", default: false}
links:
  - {name: has_variant, from: OntologyObject, to: ExpressionVariant, card: "0..n", source_card: "0..1", kind: composition, note: Holds the vendor text behind any *_sql attribute.}
```

**A05 critical. Semantic references in expressions.**
```yaml
value_types:
  ExpressionKind: [column_reference, semantic_reference, literal, parameter, star, operator, function_call, aggregate_call, window_call, conditional, cast, interval, subquery, tuple, path_access, lambda, condition, condition_group]
classes:
  SemanticReference:
    module: query
    extends: Expression
    properties:
      entity_path: {type: string, card: "0..n"}
      grain: {type: TimeGrainName, card: "0..1"}
links:
  - {name: references_member, from: SemanticReference, to: OntologyObject, card: "1", source_card: "0..n", kind: association}
  - {name: references_parameter, from: ParameterReference, to: SemanticParameter, card: "0..1", source_card: "0..n", kind: association}
```

**A06 critical. Vendor extension bag (OSI MUST preserve, dbt meta, Cube meta/sql_alias, Snowflake tag values).**
```yaml
classes:
  VendorExtension:
    module: core
    implements: [Identified]
    properties:
      vendor: {type: string, card: "1"}
      key_path: {type: string, card: "0..1"}
      data: {type: text, card: "1", description: JSON.}
links:
  - {name: has_extension, from: OntologyObject, to: VendorExtension, card: "0..n", source_card: "1", kind: composition}
```

**A07 major. Exposure with local overrides (Cube includes/alias/prefix, Hex `...`/`~`/overrides, LookML fields).** Replace `exposes_field`/`exposes_metric`, which are links and cannot carry renames.
```yaml
classes:
  FieldExposure:
    module: semantic
    extends: OntologyObject
    properties:
      alias: {type: string, card: "0..1"}
      prefix: {type: string, card: "0..1"}
      position: {type: integer, card: "0..1"}
      selector: {type: string, card: "0..1", description: "Raw pattern kept for round trip: '*', '...', '~item'."}
      is_excluded: {type: boolean, card: "1", default: false}
links:
  - {name: has_exposure, from: FieldGroup, to: FieldExposure, card: "0..n", source_card: "1", kind: composition}
  - {name: exposure_of, from: FieldExposure, to: OntologyObject, card: "1", source_card: "0..n", kind: association}
```
Also add `FieldGroup.purpose: {type: string, card: "1", description: join_scope or folder}`. Cube folders and LookML group_label are presentation, while Hex groups and Cube join_path are scope.

**A08 major. Presentation: format, drill, labels, default aggregation.**
```yaml
interfaces:
  Presentable:
    properties:
      format: {type: string, card: "0..1", description: Cube format, LookML value_format(_name), Palantir value formatting.}
      currency: {type: string, card: "0..1"}
      labels: {type: string, card: "0..n", description: OSI group_labels, LookML group_label, Snowflake labels.}
      default_sort: {type: SortDirection, card: "0..1"}
      default_aggregation: {type: AggregationFunction, card: "0..1", description: OSI default_aggregation; empty plus no_default_aggregation=true for 'none'.}
links:
  - {name: drill_member, from: OntologyObject, to: SemanticField, card: "0..n", source_card: "0..n", kind: association, note: Ordered. Cube drill_members, LookML drill_fields.}
```
Apply `implements: [Presentable]` to SemanticField and Metric, and remove `Metric.format`. Change `lookml.set` to a named field list (a new FieldGroup with purpose=set), not a folder.

**A09 major. Calendars, custom grains, time spine.**
```yaml
classes:
  Calendar:
    module: semantic
    extends: OntologyObject
    properties:
      week_start_day: {type: string, card: "0..1"}
      fiscal_year_start_month: {type: integer, card: "0..1"}
links:
  - {name: calendar_spine, from: Calendar, to: Relation, card: "0..1", source_card: "0..n", kind: association}
  - {name: grain_calendar, from: TimeGrain, to: Calendar, card: "0..1", source_card: "0..n", kind: association}
  - {name: grain_column, from: TimeGrain, to: Field, card: "0..1", source_card: "0..n", kind: association, note: dbt custom_granularities.column_name / standard_granularity_column.}
```
Add `TimeGrain.offset`, `TimeGrain.origin` and `TimeGrain.sql_override` (Cube granularities). Add `Metric.join_to_timespine: {type: boolean, card: "0..1"}` and `Dimension.default_grain: {type: TimeGrainName, card: "0..1"}` (OSI default_time_granularity; add `auto` to TimeGrainName). Add `PeriodOffsetMetric.direction` (prior/next) and link `offset_time_dimension` → Dimension 0..1.

**A10 major. View default and required filters.** Replace `always_filter` with:
```yaml
classes:
  ViewFilter:
    module: semantic
    extends: OntologyObject
    properties:
      stage: {type: FilterStage, card: "1"}
      enforcement: {type: string, card: "1", description: "required (sql_always_where/having), default_editable (always_filter, Cube default_filters), conditional (conditionally_filter), ui_only (default_ui_filters)."}
links:
  - {name: view_filter, from: SemanticView, to: ViewFilter, card: "0..n", source_card: "1", kind: composition}
  - {name: view_filter_predicate, from: ViewFilter, to: PredicateNode, card: "1", source_card: "0..1", kind: composition}
  - {name: filter_unless, from: ViewFilter, to: SemanticField, card: "0..n", source_card: "0..n", kind: association}
```

**A11 major. Access: conditions, member lists, user attributes, execution rights.**
```yaml
value_types:
  PolicyKind: [row_filter, column_mask, object_grant, member_access, execution_rights, marking]
classes:
  UserAttribute:
    module: governance
    extends: OntologyObject
    implements: [Typed]
links:
  - {name: policy_condition, from: AccessPolicy, to: PredicateNode, card: "0..1", source_card: "0..1", kind: composition, note: Cube conditions; when the policy applies.}
  - {name: policy_include, from: AccessPolicy, to: OntologyObject, card: "0..n", source_card: "0..n", kind: association}
  - {name: policy_exclude, from: AccessPolicy, to: OntologyObject, card: "0..n", source_card: "0..n", kind: association}
```
SemanticReference (A05) may point at a UserAttribute inside `policy_predicate`.

**A12 major. Cache and refresh policy (Cube refresh_key, LookML datagroup/persist_with, dbt cache, Snowflake max_staleness).**
```yaml
classes:
  CachePolicy:
    module: semantic
    extends: OntologyObject
    properties:
      refresh_strategy: {type: RefreshStrategy, card: "1"}
      every: {type: string, card: "0..1", description: Interval or cron.}
      check_sql: {type: text, card: "0..1"}
      max_staleness: {type: string, card: "0..1"}
      update_window: {type: string, card: "0..1"}
links:
  - {name: cached_by, from: OntologyObject, to: CachePolicy, card: "0..1", source_card: "0..n", kind: aggregation, note: Shared like a LookML datagroup.}
```

**A13 major. Saved queries, exports, object sets.**
```yaml
links:
  - {name: exported_as, from: SemanticQuery, to: StoredRelation, card: "0..n", source_card: "0..1", kind: association, note: dbt exports, LookML native derived tables.}
  - {name: group_by_member, from: GroupByItem, to: SemanticField, card: "1", source_card: "0..n", kind: association, note: Replaces group_by_dimension so entities can be grouped.}
```
Change `asks_metric` to card "0..n" (saved queries, object sets, Quick Starts).

**A14 major. Definition inheritance (Cube/LookML extends, refinements, Snowflake imports).**
```yaml
links:
  - {name: extends_definition, from: OntologyObject, to: OntologyObject, card: "0..n", source_card: "0..n", kind: association, note: Ordered. Child holds the overrides. Replaces "Prototype (LineageEdge)".}
```
Add `is_abstract` (LookML `extension: required`), `is_refinement` and `is_final` booleans to SemanticModel and SemanticView.

**A15 major. Level-of-detail metrics (Cube multi_stage grain/filter, Snowflake window metrics).**
```yaml
classes:
  MetricGrainOverride:
    module: semantic
    extends: OntologyObject
    properties:
      mode: {type: string, card: "1", description: keep_only, exclude, include.}
      filter_mode: {type: string, card: "0..1", description: relative or fixed.}
links:
  - {name: grain_override, from: Metric, to: MetricGrainOverride, card: "0..1", source_card: "1", kind: composition}
  - {name: override_dimension, from: MetricGrainOverride, to: Dimension, card: "0..n", source_card: "0..n", kind: association}
```

**A16 major. Semi-additive detail.** Replace `non_additive_dimension` (0..1) with an association class:
```yaml
classes:
  NonAdditiveSpec:
    module: semantic
    extends: OntologyObject
    properties:
      position: {type: integer, card: "1"}
      window_agg: {type: string, card: "1", description: first, last, min, max.}
      direction: {type: SortDirection, card: "0..1"}
      nulls: {type: NullsOrder, card: "0..1"}
links:
  - {name: non_additive_spec, from: BaseMetric, to: NonAdditiveSpec, card: "0..n", source_card: "1", kind: composition}
  - {name: spec_dimension, from: NonAdditiveSpec, to: Dimension, card: "1", source_card: "0..n", kind: association}
  - {name: spec_group_by, from: NonAdditiveSpec, to: Dimension, card: "0..n", source_card: "0..n", kind: association, note: dbt group_by, Hex groupings.}
```

**A17 minor. Aggregation enum.** Add `stddev_pop`, `variance_pop`, `sum_distinct`, `avg_distinct`, `median_distinct`, `percentile_distinct`, `list`. Add `BaseMetric.percentile_type: {type: string, card: "0..1"}` (discrete or continuous) and link `distinct_key` BaseMetric→SemanticField 0..n (LookML sql_distinct_key).

**A18 major. Cardinalities that make every import invalid.** `Metric.unit` card 1 → "0..1" (V14 already requires it at certification). `has_field` 1..n → "0..n" (OSI sources declare no columns). `has_level` 2..n → "1..n".

**A19 minor. Metric join path.** `{name: metric_join_path, from: Metric, to: JoinPath, card: "0..n", source_card: "0..n", kind: association, note: Snowflake using_relationships.}`

**A20 major. Hierarchy owner.** `{name: has_hierarchy, from: SemanticModel, to: Hierarchy, card: "0..n", source_card: "0..1", kind: composition}` and the same from SemanticView. Today Hierarchy is unreachable.

**A21 major. Semantic-level values.** `{name: semantic_domain, from: SemanticField, to: ValueDomain, card: "0..1", source_card: "0..n", kind: association}` and `{name: curated_sample, from: SemanticField, to: SampleValue, card: "0..n", source_card: "0..1", kind: composition}`. Add ValueDomainKind `search_service` and `ValueDomain.service_ref`.

**A22 major. Agent instructions and example provenance.**
```yaml
classes:
  AgentInstruction:
    module: interaction
    extends: OntologyObject
    properties:
      purpose: {type: string, card: "1", description: general, sql_generation, question_categorization.}
      text: {type: text, card: "1"}
links:
  - {name: instructs, from: AgentInstruction, to: OntologyObject, card: "1", source_card: "0..n", kind: association}
```
Add `VerifiedExample.verified_at`, link `verified_by` → Principal, and `is_onboarding`.

**A23 critical for Palantir. Instance-level ontology types confused with the model's own meta-level.** `interfaces:`, `actions:` and `functions:` describe CAM itself; they cannot hold a user's Palantir interface, action type or function. Add classes `ObjectInterface` (link `implemented_by` → SemanticModel 0..n, aggregation; `interface_extends` recursive), `SharedProperty` (link `uses_shared` from SemanticField, aggregation, source_card 0..n), `ActionType` with `ActionParameter`, `ActionRule` and `SubmissionCriterion` (compositions), and `OntologyFunction`. Add link `title_field` SemanticModel→SemanticField 0..1.

**A24 minor. Range joins.** `{name: right_range_end, from: JoinKeyPair, to: Expression, card: "0..1", source_card: "0..n", kind: association, note: Snowflake right_range.end_column; right_key is the start.}` Add JoinKeyOrigin values `asof` and `range`.

**A25 major. Metric-as-dimension (Cube sub_query, dbt metrics in filters).** `{name: dimension_from_metric, from: Dimension, to: Metric, card: "0..1", source_card: "0..n", kind: association, note: Value is the metric evaluated per entity.}` plus `Dimension.metric_entity` → SemanticEntity.

**A26 minor. dbt leftovers.** Add `MetricInput.offset_to_grain: TimeGrainName 0..1`. Add `ConversionMetric` link `constant_property` → `ConstantPropertyPair` (base_field, conversion_field). Add `Dimension.validity_role: {type: string, card: "0..1", description: valid_from or valid_to}`. Update the adapter to the v1.12 syntax (semantic_model on the model, simple metrics).

Also fix adapter lines: `cube.public / shown` → `public` (Cube docs list no `shown`); `osi.group_labels` → `Presentable.labels`; `osi.default_time_granularity` → `Dimension.default_grain`; `snowflake.labels [filter]` → `is_filter_flag`; `palantir.title key` → `title_field`.

---

## Wrong gap_analysis cells

| Cell | Is | Should be | Evidence |
|---|---|---|---|
| lookml.access_policy | not checked | yes | Explore filter params include "`access_filter`"; view `required_access_grants` "Limits access to the view to only users whose user attribute values match the access grants" — https://docs.cloud.google.com/looker/docs/reference/param-explore , …/param-view |
| lookml.value_domains_samples | no | partial | Field params include "`allowed_value`", "`suggestions`", "`case`" — https://docs.cloud.google.com/looker/docs/reference/param-field |
| metricflow.pre_aggregation | no | partial | Exports `export_as` "table or view"; "`config.cache.enabled`" caches saved queries — https://docs.getdbt.com/docs/build/saved-queries |
| metricflow.views_facade | partial | no | No view or facade construct in the semantic-model, metrics or saved-query pages; saved queries are queries |
| snowflake.pre_aggregation | no | partial | "`max_staleness`: Enables materializations" — https://docs.snowflake.com/en/user-guide/views-semantic/semantic-view-yaml-spec |
| cube.value_domains_samples | no | partial | dimension `case` "with `when` entries (`sql` and `label`)"; `switch` type "takes only `values`" — https://docs.cube.dev/reference/data-modeling/dimensions |

Cells confirmed: osi.many_to_many no ("Many-to-many cardinality is unsupported"), hex.parameters/access_policy no (visibility "is not a security control"), cube.access_policy yes, snowflake.parameters yes (`variables`), snowflake.verified_examples yes, palantir.many_to_many yes ("many-to-many link types get datasources of their own").

Missing areas to add to `areas`: `semantic_joins` (as an object, not just "relationships"), `calendars_custom_grains`, `drill_and_format`, `ai_instructions`, `caching`, `definition_inheritance`, `level_of_detail_metrics`, `vendor_extensions`.
