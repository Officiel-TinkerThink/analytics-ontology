# Round 1 critique: object-oriented design, patterns and relationships

Model: /root/rounds/r1/model.yaml v1.0. The validator reports 0 errors. I read the whole file and ran extra checks with `python3 -I`. Confidence: H = high, M = medium, L = low.

---

## Critical

### D01. The root class makes every node need a name (critical, H)
**What is wrong.** `OntologyObject` implements `Describable`, and `Describable.name` has card "1". `Classifiable` is on the root too. So every `Literal`, `SortKey`, `CaseBranch`, `JoinKeyPair`, `SampleValue` and `FieldProfile` must have a name, and V21 makes that an error. Agents will make names up for anonymous nodes.
**Why.** Interface Segregation: classes are forced to take on a contract they don't need.
**Fix.**
```yaml
classes:
  ModelElement: {module: core, abstract: true, implements: [Identified, Classifiable], description: Root of every class.}
  NamedElement: {module: core, abstract: true, extends: ModelElement, implements: [Describable], description: Root of everything people name and search for.}
# Relation, Field, Metric, SemanticField, SemanticView, CommonTableExpression ... extend NamedElement.
# Expression, SortKey, CaseBranch, JoinKeyPair, Join, GroupingSet, SampleValue, FieldProfile extend ModelElement.
```

### D02. OutputColumn has two owners, and many relations can't own fields (critical, H)
**What is wrong.** An `OutputColumn` is the target of two compositions that are both required: `produces` (SelectItem, source_card "1") and `has_field` (Relation, source_card "1"). That gives one part two composite owners. Because `produces` is required, any output column that no `SelectItem` makes has no legal owner. That covers SetOperation results, VALUES, UNNEST and table-function outputs (`Column` is only for stored relations). On top of that, `QueryBlock` is not a `Relation`, so a top-level query result has no `has_field` at all. `RowProducer` says "can appear in FROM", but `refers_to` only targets `Relation`, so a `QueryExpression` never appears in FROM. `grain` and `output_grain` are also duplicates of each other.
**Why.** Composition means exactly one owner. An interface should state one real capability. Here every row producer has a row type, but only relations can be named in FROM.
**Fix.** Split the interface. Give the row type to `RowProducer`, and make `SelectItem` define a column rather than own it.
```yaml
interfaces:
  RowProducer: {description: Computes rows with an ordered row type. Implemented by Relation and QueryExpression.,
                properties: {output_grain: {type: text, card: "0..1"}}}
  FromReferenceable: {description: Can be named by a RelationReference. Implemented by Relation only.}
links:
  - {name: has_output_column, from: QueryExpression, to: OutputColumn, card: "1..n", source_card: "0..1", kind: composition, ordered: true}
  - {name: defines_column, from: SelectItem, to: OutputColumn, card: "1..n", source_card: "0..1", kind: association, note: 0 for set-operation columns.}
  - {name: column_from_operand, from: OutputColumn, to: OutputColumn, card: "0..n", source_card: "0..n", kind: association, note: "Set operations: column i of each operand."}
# Remove Relation.grain (use output_grain). Query-defined relations expose their body's columns; see D03.
```

### D03. CTE, DerivedTable and LateralSubquery as Relation subclasses fail Liskov (critical, H)
**What is wrong.** Every `Relation` is `Governed`, can `represent` a BusinessEntity, and can be the target of `model_of`, `contract_for` and `summarizes`. An anonymous derived table or a LATERAL subquery can't play those roles. A lateral subquery can't even be evaluated without an outer row, so putting it in place of a Relation gives wrong answers. LATERAL is really a property of the FROM item: it applies to UNNEST and table functions too, and `QueryBlockRole.lateral` already says the same thing. The three classes also repeat the same "has a body" link three times (`cte_body`, `derived_body`, `lateral_body`), and `View` has a fourth one as an association.
**Why.** Liskov Substitution, Favor composition over inheritance, and Don't Repeat Yourself in links.
**Fix.**
```yaml
interfaces:
  HasQueryBody: {description: Defined by a query. Implemented by View, MaterializedView, QueryDefinedRelation, SubqueryExpression, PreAggregationSpec.}
classes:
  QueryDefinedRelation: {module: query, abstract: true, extends: Relation, implements: [HasQueryBody],
     description: A relation whose rows come from a body inside the statement. Not Governed; its fields are the body's output columns.}
  CommonTableExpression: {extends: QueryDefinedRelation, ...}
  DerivedTable: {extends: QueryDefinedRelation, ...}
  # delete LateralSubquery
  RelationReference: {properties: {is_lateral: {type: boolean, card: "1", default: false}}}
links:
  - {name: has_body, from: QueryDefinedRelation, to: QueryExpression, card: "1", source_card: "0..1", kind: composition}
  - {name: view_body, from: View, to: QueryExpression, card: "0..1", source_card: "0..1", kind: composition}
# Move Governed from Relation down to StoredRelation (see D13).
```

### D04. FROM is a flat list, so nested joins can't be represented (critical, M)
**What is wrong.** `has_source` gives a list of references, and each `Join` adds "one more RelationReference" to what came before. SQL's FROM clause is a tree, for example `a LEFT JOIN (b JOIN c ON ...) ON ...`. Moving that to a left-deep list changes how the outer join behaves. The goal of "cover all SQL" fails right here.
**Why.** This is exactly the problem Composite solves.
**Fix.**
```yaml
classes:
  FromItem: {module: query, abstract: true, extends: ModelElement, description: One node of the FROM tree.}
  RelationReference: {extends: FromItem, ...}
  JoinedTable: {module: query, extends: FromItem, properties: {join_type: {type: JoinType, card: "1"}, syntax: {type: JoinSyntax, card: "1"}}}
links:
  - {name: from_item, from: QueryBlock, to: FromItem, card: "0..n", source_card: "0..1", kind: composition, ordered: true, note: Comma-separated items.}
  - {name: join_left, from: JoinedTable, to: FromItem, card: "1", source_card: "0..1", kind: composition, recursive: true}
  - {name: join_right, from: JoinedTable, to: FromItem, card: "1", source_card: "0..1", kind: composition, recursive: true}
# Join becomes JoinedTable; join_condition and join_key move to it.
```

### D05. Semantic joins can't own their key pairs, and the relationship definition is missing (critical, H)
**What is wrong.** The adapters map Cube, Hex, LookML, Snowflake and OSI joins to "JoinPathStep + JoinKeyPair". But `JoinKeyPair` can only be owned by a query `Join` (`join_key`, source_card "1"). `JoinPathStep` is one hop of a path someone computed. It is not the relationship the vendor declared once (from model, to model, cardinality, keys). Today the declared relationship has no class.
**Why.** Single Responsibility: a definition and its use in a path are two things. Composition: keys belong to the relationship.
**Fix.**
```yaml
classes:
  SemanticRelationship: {module: semantic, extends: NamedElement, implements: [Governed],
    properties: {cardinality: {type: Cardinality, card: "1"}, join_type: {type: JoinType, card: "1", default: left}, role_name: {type: string, card: "0..1"}}}
links:
  - {name: rel_from, from: SemanticRelationship, to: SemanticModel, card: "1", source_card: "0..n", kind: association}
  - {name: rel_to, from: SemanticRelationship, to: SemanticModel, card: "1", source_card: "0..n", kind: association}
  - {name: rel_key, from: SemanticRelationship, to: JoinKeyPair, card: "1..n", source_card: "0..1", kind: composition}
  - {name: step_uses, from: JoinPathStep, to: SemanticRelationship, card: "1", source_card: "0..n", kind: association}
# join_key changes to source_card "0..1". A rule says a JoinKeyPair has exactly one owner (D15).
```

### D06. No expression can point at a semantic object (critical, H)
**What is wrong.** `ColumnReference` points only at a physical `Field`. Many things need to point at Dimensions, Entities or Metrics instead: `DerivedMetric.expression_sql`, `metric_filter`, `segment_predicate`, `always_filter` and `SemanticQuery.query_filter`. Examples are MetricFlow `{{ Dimension('order__status') }}`, Cube `${CUBE.x}` and Hex `${measure}`. Today those are left as SQL strings. This breaks the model's own claim that it is "structural, not opaque text".
**Fix.**
```yaml
classes:
  SemanticReference: {module: semantic, extends: Expression, description: Points at a dimension, entity, fact or metric inside a semantic formula or filter.,
    properties: {grain: {type: TimeGrainName, card: "0..1"}, entity_path: {type: string, card: "0..n"}}}
links:
  - {name: refers_to_semantic, from: SemanticReference, to: SemanticMember, card: "1", source_card: "0..n", kind: association}
interfaces:
  SemanticMember: {description: Anything a semantic formula may name. Implemented by SemanticField and Metric.}
  # Link ends need to be allowed to be interfaces; see D12.
```

### D07. Predicate slots are too narrow, and NOT can be written three ways (critical, H)
**What is wrong.**
(a) `filter_predicate`, `join_condition`, `branch_when` and the others target `PredicateNode`. That leaves out boolean expressions that aren't comparisons: `WHERE is_active`, `WHERE starts_with(x,'a')`, `WHERE TRUE`, a boolean CASE, and Hex filter-flag dimensions.
(b) `Condition` requires `left_operand`, but EXISTS has no left operand.
(c) `any` and `all` are quantifiers on a comparison (`x > ANY (...)`), not operators.
(d) NOT is written three ways: `negated`, `LogicalOperator.not`, and `not_in`/`not_like`/`is_not_null`/`not_exists`. That is not canonical.
**Why.** Liskov and generics: the slot's real type is `Expression<boolean>`. A canonical form needs one spelling.
**Fix.**
```yaml
links:
  - {name: filter_predicate, from: Filter, to: Expression, card: "1", source_card: "0..1", kind: composition, type_argument: boolean}
value_types:
  ComparisonOperator: [eq, neq, lt, lte, gt, gte, between, in, like, ilike, regex_match, is_null, is_distinct_from, overlaps, adjacent]
  Quantifier: [none, any, all]
  LogicalOperator: [and, or, xor]
classes:
  Condition: {properties: {quantifier: {type: Quantifier, card: "1", default: none}}}
  ExistsPredicate: {module: query, extends: PredicateNode, description: EXISTS (subquery). It has no left operand.}
  # NOT is only negated=true on the node. Lists of operands belong on a link, not in operator names.
```

### D08. The generics and variance section explains variance wrongly (critical, H)
**What is wrong.**
- The "covariant" example (a Relation slot accepts a Table) is ordinary subtype substitution (Liskov). It is not variance. Variance says how `G<Sub>` relates to `G<Super>`.
- The "invariant" example (`includes_dimension` holds Dimension rather than SemanticField) is just a narrower element type.
- The type parameters are phantom and never bound. `PredicateNode` doesn't say `Expression<boolean>`. `Condition` operands don't share a `T`. `Metric<T, A>` repeats the `additivity` property. `DataType<T>` is a metatype, so `element_type` already carries T.

Only the contravariant example (a function on Expression used where one on ColumnReference is expected) is right.
**Fix.**
```yaml
generics_and_variance:
  subtyping: "Liskov: any slot typed Relation accepts a Table or a CTE. This is subtype substitution, not variance."
  covariant: "out T. A read-only producer of a subtype is a subtype: RowProducer<OutputColumn> can be read where RowProducer<Field> is expected; a derived read-only link like allowed_dimension may be narrowed."
  contravariant: "in T. A consumer of a supertype can stand in for a consumer of a subtype: Visitor<Expression> can be used where Visitor<ColumnReference> is needed."
  invariant: "A collection that tools both read and write. PreAggregation.includes_dimension: List<Dimension> is neither List<SemanticField> (a Fact could be written in) nor List<TimeDimension> (a categorical one could be read out)."
classes:
  Expression: {generic: {T: {bound: DataTypeFamily, variance: out}}}
  PredicateNode: {extends: "Expression<boolean>"}
  Condition: {generic: {T: {bound: DataTypeFamily, variance: invariant}}, note: "left_operand Expression<T>; right_operand Expression<T> (comparable)"}
  Metric: {generic: {T: {bound: DataTypeFamily, variance: out}}, note: Drop A. Additivity stays a property, which V09 and V10 check.}
  DataType: {generic: null}
interfaces:
  Typed: {generic: {T: {variance: out}}}
```

---

## Major

### D09. The Decorator claim is wrong for MetricInput and Segment (major, H)
A Decorator has to implement the component's own interface (refactoring.guru: "wrapper implements the same interface as the wrapped object"). `MetricInput` and `Segment` aren't Metrics. `MetricInput` is an association class (attributes on a link), and `Segment` is a reusable predicate. `PeriodOffsetMetric` and `CumulativeMetric` really are Decorators, but nothing limits them to one input.
```yaml
patterns:
  Decorator: {where: [PeriodOffsetMetric, CumulativeMetric, FilteredMetric], why: "Each is a Metric that wraps exactly one Metric."}
classes:
  FilteredMetric: {module: semantic, extends: Metric, description: One input metric with a filter or segment. Cube measure filters, LookML filtered measures.}
validation_rules:
  - {id: V23, on: [PeriodOffsetMetric, CumulativeMetric, FilteredMetric], rule: "exactly one MetricInput", severity: error}
```

### D10. The Proxy claim for PreAggregation is wrong, and so is inheriting from StoredRelation (major, H)
A Proxy must offer the same interface as its real subject. A rollup has a different grain and different fields from its base relation. If you put it where the base relation is expected, you get different rows. The real shared interface is "answers a SemanticQuery". `PreAggregation` also mixes the semantic spec (metrics, dimensions, grain, matching rules) with the physical table (keys, indexes, `scd_type`). Its refresh fields repeat `MaterializedView`'s.
```yaml
interfaces:
  SemanticQueryAnswerer: {description: Can answer a SemanticQuery. Implemented by SemanticView (through compile) and PreAggregationSpec (caching proxy).}
classes:
  PreAggregationSpec: {module: semantic, extends: NamedElement, implements: [SemanticQueryAnswerer, HasQueryBody], properties: {pre_aggregation_type: ..., granularity: ...}}
  RefreshPolicy: {module: physical, extends: ModelElement, properties: {strategy: {type: RefreshStrategy, card: "1"}, every: {type: Duration, card: "0..1"}, last_refreshed_at: {type: timestamp, card: "0..1"}}}
links:
  - {name: materialized_as, from: PreAggregationSpec, to: StoredRelation, card: "0..1", source_card: "0..1", kind: association}
  - {name: refreshed_by, from: StoredRelation, to: RefreshPolicy, card: "0..1", source_card: "1", kind: composition}
```

### D11. Bridge is claimed, but there is no implementation hierarchy (major, H)
A Bridge needs two hierarchies, with the abstraction holding a reference to the implementation. Here dialect is a free string in three places (`DataSource.dialect`, `Query.dialect`, `FunctionDefinition.dialects`), and there is no renderer.
```yaml
classes:
  Dialect: {module: physical, extends: NamedElement, description: An SQL dialect and what it supports (Flyweight; the Bridge implementor).,
    properties: {supports_qualify: {type: boolean, card: "1"}, supports_lateral: {type: boolean, card: "1"}, identifier_quote: {type: string, card: "1"}}}
links:
  - {name: speaks, from: DataSource, to: Dialect, card: "1", source_card: "0..n", kind: association}
  - {name: written_in, from: Query, to: Dialect, card: "1", source_card: "0..n", kind: association}
  - {name: available_in, from: FunctionDefinition, to: Dialect, card: "0..n", source_card: "0..n", kind: association}
```

### D12. "Program to an interface" can't happen, and the cross-cutting links are too wide (major, H)
The validator requires link ends to be classes, so the principle's claim that "links target interfaces (RowProducer...)" is false. Seven links (`owned_by`, `policy_on`, `check_on`, `lineage_from`, `lineage_to`, `usage_of`, `defines_term`) target `OntologyObject`, which accepts a `CaseBranch` as a lineage node. `owned_by` also repeats `Governed.owner`.
```yaml
# Validator: allow link from/to in interfaces as well as classes.
interfaces:
  LineageNode: {description: Can sit on a lineage edge. Implemented by Relation, Field, SemanticField, Metric.}
  Securable: {description: Can carry an AccessPolicy. Implemented by StoredRelation, Column, SemanticModel, SemanticView.}
  Testable: {description: Can carry a QualityCheck. Implemented by StoredRelation, Column.}
links:
  - {name: lineage_from, from: LineageEdge, to: LineageNode, card: "1", source_card: "0..n", kind: association}
  - {name: policy_on, from: AccessPolicy, to: Securable, card: "1..n", source_card: "0..n", kind: association}
# Delete owned_by; Governed.owner becomes the link owned_by from Owned (D13).
```

### D13. Governed is too big and is applied to throwaway objects (major, H)
`Field` and every `Relation` are Governed, so every `OutputColumn` of every CTE carries a required `certification_status`. The interface bundles four concerns.
```yaml
interfaces:
  Owned: {}            # link owned_by -> Principal
  Certifiable: {properties: {certification_status: {type: CertificationStatus, card: "1", default: draft}}}
  Classified: {properties: {sensitivity: {type: Sensitivity, card: "0..1"}}}
  Tagged: {properties: {tags: {type: string, card: "0..n"}}}
# Governed = Owned + Certifiable + Classified + Tagged, for StoredRelation, Column, semantic objects.
# OutputColumn implements Classified only (sensitivity flows through lineage).
```

### D14. Filters are modeled three different ways (major, H)
Only `QueryBlock` implements `Filterable`, and it is an empty marker. Nine other owners (`metric_filter`, `query_filter`, `always_filter`, `baked_filter`, `input_filter` and others) hold a bare `PredicateNode` with no stage. A SemanticQuery filter on a metric is HAVING, and on a dimension it is WHERE, so the stage matters there. That is the point of the model's own `FilterStage` idea. `Filter.is_pre_aggregation` can be worked out from `stage`, and `Filter.clause` is a hidden enum.
```yaml
interfaces:
  Filterable: {description: Owns staged filters. Implemented by QueryBlock, SemanticQuery, SemanticView, Metric, MetricInput, PreAggregationSpec, Segment.}
links:
  - {name: has_filter, from: Filterable, to: Filter, card: "0..n", source_card: "0..1", kind: composition}
value_types:
  FilterClause: [on, where, having, qualify, outer]
classes:
  Filter: {properties: {clause: {type: FilterClause, card: "0..1"}, is_pre_aggregation: {type: boolean, card: "1", derived: true}}}
```

### D15. Parts have conflicting owner counts, and the validator misses it (major, H)
`SortKey` is owned by `has_sort_key` with source_card "1", which says every SortKey has a QueryExpression owner. It is also owned by `within_group_order`, `window_order` and `query_order`. `FieldGroup` has the same problem (`has_group` "1" against `subgroup`). The validator checks each link on its own. A SemanticQuery should also sort by a Metric or Dimension, not by an `Expression`.
```yaml
links:
  - {name: has_sort_key, from: QueryExpression, to: SortKey, card: "0..n", source_card: "0..1", kind: composition}
  - {name: has_group, from: SemanticView, to: FieldGroup, card: "0..n", source_card: "0..1", kind: composition}
validation_rules:
  - {id: V24, on: ModelElement, rule: "each instance is the part of at most one composition link instance across all links (exclusive owner)", severity: error}
classes:
  SemanticSortKey: {module: interaction, extends: ModelElement, properties: {direction: ..., nulls: ...}}
links:
  - {name: sorts_by, from: SemanticSortKey, to: SemanticMember, card: "1", source_card: "0..n", kind: association}
```

### D16. WindowCall and AggregateCall are badly shaped (major, H)
`WindowCall` repeats `function_name` even though "its function may be an aggregate". That is a natural Decorator: OVER wraps a function call. There is no window specification, and `named_window` points at a *call*. `WINDOW w AS (...)` defines a spec, and specs inherit (`OVER (w ORDER BY x)`). `AggregateCall` isn't a `FunctionCall` and doesn't link to `FunctionDefinition`, while `FunctionCall` does.
```yaml
classes:
  AggregateCall: {extends: FunctionCall}
  WindowSpec: {module: query, extends: ModelElement, properties: {name: {type: string, card: "0..1"}}}
links:
  - {name: windowed_function, from: WindowCall, to: FunctionCall, card: "1", source_card: "0..1", kind: composition}
  - {name: over, from: WindowCall, to: WindowSpec, card: "1", source_card: "0..1", kind: composition}
  - {name: defines_window, from: QueryBlock, to: WindowSpec, card: "0..n", source_card: "0..1", kind: composition}
  - {name: extends_window, from: WindowSpec, to: WindowSpec, card: "0..1", source_card: "0..n", kind: association, recursive: true}
  # partition_by, window_order and has_frame move from WindowCall to WindowSpec.
```

### D17. The Strategy claims are really type codes (major, M)
`aggregation: AggregationFunction` is an enum, so there is no algorithm object behind it. Pre-aggregation matching and V10 need facts about each aggregation: is it additive, how do you re-aggregate it, and what does it split into (avg into sum and count). That calls for a Flyweight strategy object.
```yaml
classes:
  AggregationDefinition: {module: semantic, extends: NamedElement, description: Strategy object for one aggregation (Flyweight).,
    properties: {function: {type: AggregationFunction, card: "1"}, additivity: {type: Additivity, card: "1"}, reaggregate_with: {type: AggregationFunction, card: "0..1"}}}
links:
  - {name: uses_aggregation, from: BaseMetric, to: AggregationDefinition, card: "1", source_card: "0..n", kind: association}
  - {name: decomposes_into, from: AggregationDefinition, to: AggregationDefinition, card: "0..n", source_card: "0..n", kind: association}
```

### D18. Duplicate discriminators and stored facts that can be worked out (major, H)
Several values repeat what the class or the tree position already says, and they can drift apart: `Expression.kind` (ExpressionKind repeats the subclasses), `Metric.metric_kind`, `QueryExpression.role`, `nesting_depth` and `is_correlated`, `OutputColumn.is_aggregated` (repeats `Expression.is_aggregate`), `JoinKeyPair.is_equi`, and `DataType.element_type` against the `element_of` link. Also, `SubqueryExpression.usage` borrows `QueryBlockRole`. Fix: add a `derived: true` flag that the validator understands, and recompute these values instead of storing them.
```yaml
classes:
  Expression: {properties: {kind: {type: ExpressionKind, card: "1", derived: true, description: Equals the concrete class.}}}
value_types:
  SubqueryUsage: [scalar, in, exists, quantified]
```

### D19. No link has an inverse name (major, H)
None of the 143 links names its reverse direction. Agents need to ask things like "which metrics use this metric", "which relation owns this field" and "which queries read this table".
```yaml
links:
  - {name: has_field, ..., inverse: field_of}
  - {name: input_metric, ..., inverse: used_by_input}
  - {name: refers_to, ..., inverse: referenced_by}
# The validator checks that inverse names are unique across the model.
```

### D20. Many top-level objects have no container (major, H)
Non-base Metrics, SemanticView, Segment (it has only an association), Hierarchy, JoinPath, GlossaryTerm, Principal and AccessPolicy have no composite owner. The LookML adapter even maps "model" to prose ("namespace of SemanticViews"). A Composite tree needs a root.
```yaml
classes:
  SemanticProject: {module: semantic, extends: NamedElement, implements: [Governed, Versioned], synonyms: [LookML model, dbt project, OSI document]}
links:
  - {name: project_metric, from: SemanticProject, to: Metric, card: "0..n", source_card: "0..1", kind: composition}
  - {name: project_view, from: SemanticProject, to: SemanticView, card: "0..n", source_card: "1", kind: composition}
  - {name: project_model, from: SemanticProject, to: SemanticModel, card: "0..n", source_card: "1", kind: composition}
```

### D21. The Flyweight claims contradict the model, and DataType loses information (major, H)
The Palantir adapter says "shared property: SemanticField reused across models (Flyweight)", but `has_dimension` and `has_fact` are compositions with one owner. `DataType.fields: ref(DataType) 0..n` loses the names of struct members, and a map has no key type.
```yaml
classes:
  SharedPropertyType: {module: semantic, extends: NamedElement, implements: [Typed], description: Flyweight shared by SemanticFields in many models.}
  StructMember: {module: core, properties: {name: {type: string, card: "1"}, position: {type: integer, card: "1"}}}
links:
  - {name: uses_shared_property, from: SemanticField, to: SharedPropertyType, card: "0..1", source_card: "0..n", kind: association}
  - {name: has_member, from: DataType, to: StructMember, card: "0..n", source_card: "1", kind: composition}
  - {name: member_type, from: StructMember, to: DataType, card: "1", source_card: "0..n", kind: association}
  - {name: key_type, from: DataType, to: DataType, card: "0..1", source_card: "0..n", kind: association, note: For map.}
```

### D22. A YAML mistake hides 26 descriptions, and those hide enums (major, H)
Flow mappings with unquoted commas break into extra keys. For example `DataSource.engine` parses as `description: postgres` plus keys `bigquery`, `snowflake` and others. The same happens to `Filter.clause` (where `on` even becomes the boolean `True`) and to `Identified.id`. In total 20 properties and 6 link notes are affected. The validator doesn't complain about unknown keys. Almost all of the broken ones are enums written as strings: `statement_type`, `item_kind`, `clause`, `direction`, `non_additive_window`, `period_aggregation`, `comparison`, `MetricInput.role`, `principal_type`, `last_status`, `Schema.layer`, `PartitionScheme.method`. Durations are also strings (`window`, `offset_window`, `refresh_every`, `freshness_*`). Fix: quote every description and note. Have the validator reject unknown keys. Add enums and a `Duration` value type.
```yaml
value_types:
  StatementType: [select, insert_select, create_table_as, create_view, merge, update, delete]
  MetricInputRole: [numerator, denominator, input, base_event, conversion_event]
  MetricDirection: [higher_is_better, lower_is_better, neutral]
classes:
  Duration: {module: core, properties: {quantity: {type: integer, card: "1"}, unit: {type: TimeGrainName, card: "1"}}}
```

### D23. Useful patterns are missing, and Prototype misuses lineage (major, M)
- **State**: `CertificationStatus` has no allowed transitions or guards.
- **Memento**: `Versioned` has no stored history, so Command's "undone" has nothing to restore from.
- **Observer**: refresh `on_upstream_change` should subscribe through lineage.
- **Abstract Factory**: one factory per vendor adapter, each making a matching family of objects.
- **Iterator**: walking the Composite trees.
- **Prototype**: recording `extends` and refinements as a `LineageEdge` mixes definition ancestry with data flow.
```yaml
patterns:
  State: {where: [CertificationStatus transitions draft->in_review->certified->deprecated, guarded by V14]}
  Memento: {where: [ObjectSnapshot]}
  Observer: {where: [RefreshPolicy(strategy=on_upstream_change) subscribes to upstream LineageNodes]}
  Abstract_Factory: {where: [one VendorAdapter per format creating SemanticModel, Dimension and Metric families]}
classes:
  ObjectSnapshot: {module: governance, extends: ModelElement, properties: {taken_at: {type: timestamp, card: "1"}, content: {type: text, card: "1"}}}
links:
  - {name: has_snapshot, from: Versioned, to: ObjectSnapshot, card: "0..n", source_card: "1", kind: composition}
  - {name: derived_from_definition, from: NamedElement, to: NamedElement, card: "0..1", source_card: "0..n", kind: association, note: Prototype or refinement; overrides are recorded on the clone.}
```

### D24. Entity and Dimension as separate subclasses force duplicate objects (major, M)
In Cube and Hex, one column can be both a key and a dimension you group by. Making them separate subclasses forces two objects for it. `DimensionType.entity_key` overlaps with `SemanticEntity`. Time-only properties (`min_grain`, `timezone`) are checked by V19 instead of by a type.
```yaml
classes:
  TimeDimension: {module: semantic, extends: Dimension, properties: {min_grain: {type: TimeGrainName, card: "1"}, timezone: {type: string, card: "0..1"}}}
links:
  - {name: entity_also_dimension, from: SemanticEntity, to: Dimension, card: "0..1", source_card: "0..1", kind: association}
value_types:
  DimensionType: [categorical, boolean, numeric_attribute, tier, geographic]   # drop time and entity_key
```

---

## Minor

**D25. Put order on the link, not in a position attribute (minor, H).** Ten classes carry `position` or `level`, which describe their place in a list, not the thing itself. Add `ordered: true` to links instead (`has_select_item`, `operand`, `has_step`, `has_level`, `key_field`), and drop the position attributes, or mark them derived.

**D26. Visitor and Template Method claim the same job (minor, M).** Metric compilation can't live both in the Metric subclasses (Template Method) and in an outside Visitor. Pick one: a `MetricCompiler` visitor whose `compile()` is the template method. Add a `Visitable` interface (`accept`, `children`) on Expression, QueryExpression, FromItem and Metric so the Visitor and an Iterator both have a hook. Builder has no builder or director classes; name `QueryBuilder` with one builder per `Dialect`.

**D27. Required and optional card values and attribute-or-link choices disagree (minor, H).**
- `Metric.unit` is card "1", but V14 asks for it only before certification. Make it "0..1".
- `View.definition_sql` is "1" while `view_body` is 0..1. That is fine, but `view_body` should be a composition (D03).
- `Expression.result_type` repeats the `Typed` interface. Implement `Typed` instead.
- Class references held as attributes (`QueryBlock.distinct_on`, `Governed.owner`, `DataType.element_type`, `FunctionDefinition.return_type`) should be links, like everything else.
- `agg_time_dimension` belongs on BaseMetric. Derived metrics inherit it from their inputs.

**D28. Small naming problems (minor, H).** `refers_to` and `references_field`/`references_key` use different verbs for the same idea. `Literal.literal_type` repeats the result type. `HierarchyLevel.level` should be `position`. `QueryBlockRole` mixes roles with set-operand and view-body contexts; once D03 and D04 are done, it can be derived and narrowed.

---

## Counts

| Severity | Count | IDs |
|---|---|---|
| critical | 8 | D01–D08 |
| major | 16 | D09–D24 |
| minor | 4 | D25–D28 |
| **total** | **28** | |

## Design choices I checked and judge sound
- `QueryExpression` as a Composite: `SetOperation` operands are any QueryExpression, `defines_cte`, `has_sort_key` and `has_limit` sit at any level, and SubqueryExpression wraps a full query.
- `RelationReference` keeps the use of a relation apart from its definition, which handles self-joins and role-playing.
- `Filter.stage` as one attribute replacing WHERE, HAVING and QUALIFY is a strong canonical idea. It only needs to be applied everywhere (D14).
- `JoinKeyPair.origin` covers implicit WHERE joins.
- Physical containment uses compositions (DataSource > Database > Schema > StoredRelation > Column/Key/Index).
- `KeyConstraint.references_key` is an association.
- ValueDomain, DomainValue and SampleValue, with `literal_matches_value` for grounding.
- `TimeGrain.coarser_than` is a DAG, so week vs month is handled correctly.
- Flyweight for DataType and FunctionDefinition.
- Facade for SemanticView, Chain of Responsibility for the classification guide, and Command for actions (it still needs Memento for undo, D23).
- The contravariance example (a function on a wider parameter type).
- The leaf/container split between BaseMetric and RatioMetric/DerivedMetric through `MetricInput` as an association class.
