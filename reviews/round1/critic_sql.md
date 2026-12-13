# Critic report, round 1: SQL completeness of CAM v1.0

Reviewer angle: can every SQL construct be held correctly by the model's classes, attributes and links (not just mapped to a class name)? Method: for each construct a one-line query was written, parsed with sqlglot in its dialect (all 26 probe queries parse; script at /tmp/critic_sql/probe.py), and then hand-instantiated against model.yaml. Snippets below use the model's own format.

Confidence: H = checked against the file and the dialect's syntax; M = judgement call on design.

---

## Critical

**S01 Join tree: nested joins and the left side cannot be represented (H)**
`SELECT * FROM a LEFT JOIN (b JOIN c ON b.id = c.bid) ON a.id = b.aid`
`Join` has only `join_right -> RelationReference (1)`; its left side is "everything before it" in `has_join` order. A parenthesized join, whose right side is itself a join, has no slot. The same flat list also makes `FROM a, b` ambiguous (two `has_source` entries, or a `Join(syntax=comma)`?), which breaks "exactly one class". Join order also can't express `a RIGHT JOIN (b LEFT JOIN c)` semantics correctly.
Fix: a Composite for FROM.
```yaml
classes:
  FromItem: {module: query, abstract: true, extends: OntologyObject, description: A node of the FROM tree - a leaf reference or a join of two FromItems.}
  RelationReference: {module: query, extends: FromItem}          # was OntologyObject
  JoinedTable: {module: query, extends: FromItem, description: Replaces Join. Binary node of the join tree.,
    properties: {join_type: {type: JoinType, card: "1"}, syntax: {type: JoinSyntax, card: "1"}, is_parenthesized: {type: boolean, card: "1", default: false}}}
links:
  - {name: from_item, from: QueryBlock, to: FromItem, card: "0..n", source_card: "0..1", kind: composition, note: "Ordered comma list; 0 for no FROM. Replaces has_source and has_join."}
  - {name: join_left, from: JoinedTable, to: FromItem, card: "1", source_card: "0..1", kind: composition, recursive: true}
  - {name: join_right, from: JoinedTable, to: FromItem, card: "1", source_card: "0..1", kind: composition, recursive: true}
validation_rules:
  - {id: V23, on: QueryBlock, rule: "every RelationReference of a block is reachable from exactly one from_item root", severity: error}
```

**S02 Bare boolean expressions are not predicates (H)**
`WHERE is_active AND NOT deleted`, `WHERE startswith(name,'A')`, `HAVING bool_or(flag)`, `CASE WHEN flag THEN …`
`filter_predicate`, `child_predicate`, `branch_when`, `join_condition` all target `PredicateNode`, whose only concrete subclasses are `Condition` (operator + operands) and `ConditionGroup`. A boolean column, a boolean function call, a boolean scalar subquery or a boolean CASE is an `Expression` but not a `PredicateNode`, so it can't sit in a filter. Very common in Snowflake/BigQuery/Spark (array_contains, regexp_like, ST_Intersects as a join condition).
Fix: a truth-test leaf, or let the slots take any `Expression<boolean>`.
```yaml
value_types:
  ComparisonOperator: [..., is_true, is_false, is_unknown]
classes:
  BooleanTest: {module: query, extends: PredicateNode, description: "Wraps any boolean Expression so it can be a predicate (WHERE flag, WHERE f(x))."}
links:
  - {name: tested_expression, from: BooleanTest, to: Expression, card: "1", source_card: "0..1", kind: composition}
validation_rules:
  - {id: V24, on: BooleanTest, rule: "tested_expression.result_type.family = boolean (or unknown)", severity: error}
```

**S03 Statements other than SELECT cannot be represented (H)**
`UPDATE t SET v = s.v FROM s WHERE t.id = s.id`; `MERGE INTO t USING s ON … WHEN MATCHED THEN UPDATE …`; `INSERT INTO t (a,b) SELECT …`; `DELETE FROM t USING s WHERE …`
`Query.has_root -> QueryExpression` is card 1, so DELETE/UPDATE (no query expression) violate V21. INSERT…SELECT and CTAS keep the SELECT but lose the target, column list, overwrite flag, ON CONFLICT and RETURNING. MERGE (how dbt incremental models and most warehouse tables are built) has nowhere to put its clauses. `statement_type` is free text. For lineage this is the main gap: the writes are where data flows.
Minimum fix: model the target, the assignments and the source; leave DCL/TCL opaque.
```yaml
value_types:
  StatementType: [select, create_table, create_table_as, create_view, create_materialized_view, insert, update, delete, merge, copy, other_ddl, other]
  MergeMatchKind: [matched, not_matched_by_target, not_matched_by_source]
  MergeAction: [update, delete, insert, do_nothing]
classes:
  Statement: {module: query, abstract: true, extends: OntologyObject, description: "Query becomes Statement's SELECT subclass; Query keeps sql_text, dialect.",
    properties: {statement_type: {type: StatementType, card: "1"}}}
  CreateRelationStatement: {module: query, extends: Statement, properties: {or_replace: {type: boolean, card: "0..1"}, if_not_exists: {type: boolean, card: "0..1"}, is_temporary: {type: boolean, card: "0..1"}}}
  InsertStatement: {module: query, extends: Statement, properties: {is_overwrite: {type: boolean, card: "0..1"}, on_conflict: {type: string, card: "0..1"}}}
  UpdateStatement: {module: query, extends: Statement}
  DeleteStatement: {module: query, extends: Statement}
  MergeStatement: {module: query, extends: Statement}
  MergeClause: {module: query, extends: OntologyObject, properties: {position: {type: integer, card: "1"}, match_kind: {type: MergeMatchKind, card: "1"}, action: {type: MergeAction, card: "1"}}}
  Assignment: {module: query, extends: OntologyObject, description: "SET col = expr; also INSERT column/value pairs."}
links:
  - {name: statement_target, from: Statement, to: RelationReference, card: "0..1", source_card: "0..1", kind: composition}
  - {name: statement_source, from: Statement, to: QueryExpression, card: "0..1", source_card: "0..1", kind: composition, note: "CTAS, INSERT SELECT, view body; replaces has_root."}
  - {name: statement_from, from: Statement, to: FromItem, card: "0..n", source_card: "0..1", kind: composition, note: "UPDATE FROM, DELETE USING, MERGE USING."}
  - {name: statement_filter, from: Statement, to: PredicateNode, card: "0..1", source_card: "0..1", kind: composition, note: "WHERE of UPDATE/DELETE, ON of MERGE."}
  - {name: target_column, from: Statement, to: Field, card: "0..n", source_card: "0..n", kind: association, note: Ordered INSERT column list.}
  - {name: has_merge_clause, from: MergeStatement, to: MergeClause, card: "1..n", source_card: "1", kind: composition}
  - {name: merge_condition, from: MergeClause, to: PredicateNode, card: "0..1", source_card: "0..1", kind: composition}
  - {name: has_assignment, from: Statement, to: Assignment, card: "0..n", source_card: "0..1", kind: composition}
  - {name: clause_assignment, from: MergeClause, to: Assignment, card: "0..n", source_card: "0..1", kind: composition}
  - {name: assigns_field, from: Assignment, to: Field, card: "1", source_card: "0..n", kind: association}
  - {name: assigned_value, from: Assignment, to: Expression, card: "1", source_card: "0..1", kind: composition}
  - {name: returning_item, from: Statement, to: SelectItem, card: "0..n", source_card: "0..1", kind: composition}
```
COPY, GRANT, ALTER: `Statement(statement_type=copy|other_ddl)` with `source_text` only.

**S04 VALUES, UNNEST and table functions have no link to what they read (H)**
`SELECT * FROM (VALUES (1,'a'),(2,'b')) AS v(id, name)`; `FROM t, UNNEST(t.arr) AS x WITH OFFSET AS pos`; `FROM TABLE(FLATTEN(input => t.v, outer => true))`; `VALUES (1,2) ORDER BY 1 LIMIT 1`
`ValuesRelation` has no link to its rows; `UnnestRelation` none to the array expression; `TableFunctionCall` none to its arguments or `FunctionDefinition`. Standalone VALUES can't be a root (root must be a QueryExpression), nor a set operand (`SELECT 1 UNION VALUES (2)`). Named arguments (`input => x`) and table arguments (`TABLE(t) PARTITION BY …`, ISO polymorphic table functions, `ML.PREDICT(MODEL m, TABLE t)`) have no slot. JSON_TABLE's COLUMNS/PATH/NESTED/FOR ORDINALITY has no class. The RelationReference has no column-alias list, needed for `AS v(id, name)`.
```yaml
classes:
  ValuesExpression: {module: query, extends: QueryExpression, description: "VALUES rows. In FROM it is wrapped by a DerivedTable. Replaces ValuesRelation."}
  FunctionArgument: {module: query, extends: OntologyObject, properties: {position: {type: integer, card: "1"}, name: {type: string, card: "0..1"}, is_table_argument: {type: boolean, card: "1", default: false}}}
  JsonTableColumn: {module: query, extends: OntologyObject, properties: {path: {type: string, card: "0..1"}, is_ordinality: {type: boolean, card: "1", default: false}, nested_path: {type: string, card: "0..1"}, on_error: {type: string, card: "0..1"}}}
links:
  - {name: values_row, from: ValuesExpression, to: TupleExpression, card: "1..n", source_card: "0..1", kind: composition}
  - {name: generator_argument, from: TableFunctionCall, to: FunctionArgument, card: "0..n", source_card: "0..1", kind: composition, note: UnnestRelation becomes a TableFunctionCall subclass.}
  - {name: call_argument, from: FunctionCall, to: FunctionArgument, card: "0..n", source_card: "0..1", kind: composition, note: Replaces argument for calls; keeps names.}
  - {name: argument_value, from: FunctionArgument, to: Expression, card: "0..1", source_card: "0..1", kind: composition}
  - {name: argument_table, from: FunctionArgument, to: FromItem, card: "0..1", source_card: "0..1", kind: composition}
  - {name: table_function_def, from: TableFunctionCall, to: FunctionDefinition, card: "0..1", source_card: "0..n", kind: association}
  - {name: json_column, from: TableFunctionCall, to: JsonTableColumn, card: "0..n", source_card: "0..1", kind: composition}
# RelationReference.column_aliases: {type: string, card: "0..n"}; UnnestRelation.offset_alias: {type: string, card: "0..1"}
```

## Major

**S05 Condition shape: quantifier lost, EXISTS has no left operand (H)**
`WHERE x > ALL (SELECT y FROM u)`; `WHERE price >= ANY(array_col)`; `WHERE name LIKE ANY ('a%','b%')`; `WHERE EXISTS (SELECT …)`
`any`/`all` are values of the same `operator` slot as `gt`, so `> ALL` must drop either `gt` or `all`. `left_operand` is card 1 but EXISTS/NOT EXISTS has no left operand (TPC-H Q4, Q21, Q22). Fix:
```yaml
value_types:
  Quantifier: [none, any, all]
  ComparisonOperator: [eq, neq, lt, lte, gt, gte, between, in, like, ilike, similar_to, regex_match, glob, is_null, is_distinct_from, exists, unique, overlaps, contains, contained_by, is_json, match, adjacent, is_true, is_false, is_unknown]
classes:
  Condition: {properties: {quantifier: {type: Quantifier, card: "1", default: none}, symmetric: {type: boolean, card: "0..1"}}}
links:
  - {name: left_operand, from: Condition, to: Expression, card: "0..1", source_card: "0..1", kind: composition, note: "0 only for exists/unique."}
```
(Drops not_in/not_like/not_between/is_not_null/not_exists; see S26.)

**S06 Window specification: named windows point at calls, frame bounds are strings (H)**
`SUM(x) OVER w2 … WINDOW w1 AS (PARTITION BY a), w2 AS (w1 ORDER BY b ROWS BETWEEN 3 PRECEDING AND CURRENT ROW EXCLUDE TIES)`; `LAST_VALUE(x IGNORE NULLS) OVER (…)`; `RANGE BETWEEN INTERVAL '7 days' PRECEDING AND CURRENT ROW`
`named_window: QueryBlock -> WindowCall` is wrong: WINDOW defines a specification, not a call. Inheritance (`w2 AS (w1 …)`) has no link. `start_bound`/`end_bound` strings can't hold an expression offset or a parameter; `exclusion` is free text. IGNORE/RESPECT NULLS and NTH_VALUE FROM FIRST/LAST missing.
```yaml
value_types:
  FrameBoundKind: [unbounded_preceding, preceding, current_row, following, unbounded_following]
  FrameExclusion: [no_others, current_row, group, ties]
  NullTreatment: [respect, ignore]
classes:
  WindowSpecification: {module: query, extends: OntologyObject, properties: {name: {type: string, card: "0..1"}}}
  FrameBound: {module: query, extends: OntologyObject, properties: {bound_kind: {type: FrameBoundKind, card: "1"}}}
  WindowFrame: {properties: {exclusion: {type: FrameExclusion, card: "0..1"}}}
  WindowCall: {properties: {null_treatment: {type: NullTreatment, card: "0..1"}, from_last: {type: boolean, card: "0..1"}}}
links:
  - {name: window_spec, from: WindowCall, to: WindowSpecification, card: "1", source_card: "0..n", kind: association, note: "Inline OVER(...) is an anonymous spec owned by the call."}
  - {name: defines_window, from: QueryBlock, to: WindowSpecification, card: "0..n", source_card: "0..1", kind: composition}
  - {name: inherits_window, from: WindowSpecification, to: WindowSpecification, card: "0..1", source_card: "0..n", kind: association, recursive: true}
  - {name: spec_partition, from: WindowSpecification, to: Expression, card: "0..n", source_card: "0..1", kind: composition}
  - {name: spec_order, from: WindowSpecification, to: SortKey, card: "0..n", source_card: "0..1", kind: composition}
  - {name: spec_frame, from: WindowSpecification, to: WindowFrame, card: "0..1", source_card: "0..1", kind: composition}
  - {name: frame_start, from: WindowFrame, to: FrameBound, card: "1", source_card: "0..1", kind: composition}
  - {name: frame_end, from: WindowFrame, to: FrameBound, card: "0..1", source_card: "0..1", kind: composition}
  - {name: bound_offset, from: FrameBound, to: Expression, card: "0..1", source_card: "0..1", kind: composition}
validation_rules:
  - {id: V25, on: WindowSpecification, rule: "an inheriting spec may not redefine PARTITION BY, may add ORDER BY only if the base has none, and the base may not have a frame (ISO 7.11)", severity: error}
```

**S07 Window aggregates are classified as aggregates (H)**
`SELECT sum(x) OVER (PARTITION BY a) FROM t`
Guide step 5 checks "Aggregate inside -> AggregateCall" before "OVER -> WindowCall", and first match wins, so this becomes an AggregateCall; `QueryBlock.is_aggregating` ("any aggregate") then turns true and V04 fires on a non-grouped query. Also `count(*) FILTER (WHERE …) OVER w` has nowhere for the filter on a WindowCall. Fix: guide step 5 starts "OVER -> WindowCall"; WindowCall composes its function:
```yaml
links:
  - {name: window_function, from: WindowCall, to: Expression, card: "1", source_card: "0..1", kind: composition, note: "An AggregateCall (sum, count + FILTER) or a FunctionCall (rank, lag). The inner AggregateCall has is_window_aggregate=true and does not make the block aggregating."}
validation_rules:
  - {id: V26, on: QueryBlock, rule: "is_aggregating counts only AggregateCalls not under a WindowCall", severity: error}
```

**S08 Aggregate functions: closed enum, no ordered-set/hypothetical-set structure (H)**
`percentile_cont(0.5) WITHIN GROUP (ORDER BY x)`, `mode() WITHIN GROUP (ORDER BY x)`, `rank(5) WITHIN GROUP (ORDER BY x)`, `max_by(a, b)`, `corr(a,b)`, `listagg(x, ',') WITHIN GROUP (ORDER BY x)`, `array_agg(x IGNORE NULLS ORDER BY y LIMIT 10)`
`AggregateCall.function` is a closed `AggregationFunction` with no name slot, so cont vs disc, mode, hypothetical rank, max_by/arg_max, count_if, corr/covar/regr_*, bit_and, product, approx_percentile, json/object_agg are unrepresentable. Direct arguments (0.5, 5) can't be told from aggregated ones. AggregateCall doesn't extend FunctionCall, so no `calls` link. `count_distinct` plus `is_distinct` is a double encoding.
```yaml
value_types:
  AggregateKind: [general, ordered_set, hypothetical_set]
  AggregationFunction: [sum, count, avg, min, max, median, percentile_cont, percentile_disc, mode, stddev_samp, stddev_pop, var_samp, var_pop, first, last, any_value, array_agg, string_agg, bool_and, bool_or, count_if, max_by, min_by, corr, covar, regr, bit_and, bit_or, product, approx_count_distinct, approx_percentile, json_agg, object_agg, rank, dense_rank, percent_rank, cume_dist, other]
classes:
  AggregateCall: {extends: FunctionCall, properties: {canonical_function: {type: AggregationFunction, card: "0..1"}, aggregate_kind: {type: AggregateKind, card: "1", default: general}, null_treatment: {type: NullTreatment, card: "0..1"}, inner_limit: {type: integer, card: "0..1"}}}
# FunctionArgument (S04) gets is_direct: {type: boolean, card: "0..1"} for ordered-set direct args.
```
BaseMetric keeps the canonical enum; parsed SQL keeps the dialect name.

**S09 GROUP BY: one mode per block can't hold mixed or nested grouping (H)**
`GROUP BY a, ROLLUP(b, c), CUBE(d)`; `GROUP BY GROUPING SETS ((a,b), ROLLUP(c,d))`; `ROLLUP((a,b), c)`; `GROUP BY DISTINCT ROLLUP(a,b)`; `GROUPING(b), GROUPING_ID(b,c)`
`GroupingSpec.mode` is single; mixed elements form a cross product; composite columns `(a,b)` inside ROLLUP are one unit. `GroupingMode.all` conflates Snowflake/DuckDB `GROUP BY ALL` with ISO's `GROUP BY ALL|DISTINCT` set quantifier. `QueryBlock.grouping_mode` duplicates `GroupingSpec.mode`. GROUPING() can't say which key it tests.
```yaml
value_types:
  GroupingElementKind: [key, composite, rollup, cube, grouping_sets, empty]
classes:
  GroupingElement: {module: query, extends: OntologyObject, description: Replaces GroupingSet. Composite node of GROUP BY.,
    properties: {element_kind: {type: GroupingElementKind, card: "1"}, position: {type: integer, card: "1"}}}
  GroupingSpec: {properties: {group_by_all_columns: {type: boolean, card: "1", default: false}, set_quantifier: {type: string, card: "0..1", description: "all | distinct (ISO)."}}}
links:
  - {name: grouping_element, from: GroupingSpec, to: GroupingElement, card: "0..n", source_card: "0..1", kind: composition}
  - {name: sub_element, from: GroupingElement, to: GroupingElement, card: "0..n", source_card: "0..1", kind: composition, recursive: true}
  - {name: element_key, from: GroupingElement, to: Expression, card: "0..1", source_card: "0..1", kind: composition, note: element_kind=key only.}
  - {name: grouping_function_key, from: FunctionCall, to: GroupingElement, card: "0..n", source_card: "0..n", kind: association, note: "GROUPING(...) / GROUPING_ID arguments."}
```
Remove `QueryBlock.grouping_mode` (derive it).

**S10 Expression ownership and composition conflicts (H)**
`SELECT sum(c) FROM t GROUP BY a + b`; `ORDER BY lower(name)`; `PARTITION BY date_trunc('month', d)`
`grouping_key`, `set_key`, `sort_expression`, `partition_by`, `left_key`, `right_key` and the `distinct_on` property are associations, so an expression written only in GROUP BY / ORDER BY / PARTITION BY has no composition owner: an orphan that tools can't walk to. Separately: `has_sort_key` has `source_card "1"` (every SortKey owned by a QueryExpression) yet SortKeys are also owned by windows, aggregates and SemanticQuery; and OutputColumn is composed by both `SelectItem.produces` and `Relation.has_field` (both `source_card 1`), while the root query's output columns have no Relation at all. Fix:
```yaml
links:
  - {name: sort_expression, from: SortKey, to: Expression, card: "1", source_card: "0..1", kind: composition}
  - {name: sort_select_item, from: SortKey, to: SelectItem, card: "0..1", source_card: "0..n", kind: association, note: "ORDER BY 2 or ORDER BY alias; keeps how it was written."}
  - {name: has_sort_key, from: QueryExpression, to: SortKey, card: "0..n", source_card: "0..1", kind: composition}
  - {name: produces, from: SelectItem, to: OutputColumn, card: "1..n", source_card: "1", kind: association, note: "Ownership stays with has_field on the producing Relation or, for the root, with Query.result_column."}
  - {name: result_column, from: Query, to: OutputColumn, card: "0..n", source_card: "0..1", kind: composition}
validation_rules:
  - {id: V27, on: Expression, rule: "every Expression has exactly one composition owner", severity: error}
```
(partition_by moves to `spec_partition` in S06; JoinKeyPair keys stay associations into the owned join condition.)

**S11 USING / NATURAL merged columns (H)**
`SELECT id FROM a FULL JOIN b USING (id)`
USING makes one merged column, COALESCE(a.id, b.id) for FULL joins, visible unqualified. JoinKeyPair needs left/right Expressions that don't exist in the text; the join has no column list; unqualified `id` resolves through neither RelationReference. PG 14 `USING (id) AS j` alias is lost.
```yaml
classes:
  MergedJoinColumn: {module: query, extends: Field, description: "Column produced by USING/NATURAL; for FULL joins it is COALESCE(left, right)."}
  JoinedTable: {properties: {using_columns: {type: string, card: "0..n"}, using_alias: {type: string, card: "0..1"}}}
links:
  - {name: merged_column, from: JoinedTable, to: MergedJoinColumn, card: "0..n", source_card: "1", kind: composition}
  - {name: merges_fields, from: MergedJoinColumn, to: Field, card: "2", source_card: "0..n", kind: association}
```
(Add "2" to the validator's CARD set or use "1..n" with a rule.)

**S12 ASOF, positional and strictness joins (H)**
`FROM trades t ASOF JOIN quotes q MATCH_CONDITION(t.ts >= q.ts) ON t.sym = q.sym` (Snowflake); DuckDB `ASOF JOIN … ON … AND t.ts >= q.ts`; `POSITIONAL JOIN`; ClickHouse `ANY LEFT JOIN`; range join `ON a.ts BETWEEN b.s AND b.e`.
JoinType has no `asof`/`positional`; there's no slot for the match condition separate from ON; JoinKeyPair has one left and one right key, so BETWEEN must be split into two pairs (loss of intent).
```yaml
value_types:
  JoinType: [inner, left, right, full, cross, left_semi, right_semi, left_anti, right_anti, asof, left_asof, positional]
  JoinStrictness: [all, any, default]
links:
  - {name: match_condition, from: JoinedTable, to: PredicateNode, card: "0..1", source_card: "0..1", kind: composition, note: "ASOF inequality; DuckDB's is lifted from ON."}
classes:
  JoinKeyPair: {properties: {pair_group: {type: integer, card: "0..1", description: "Same value for the two halves of a range (BETWEEN) key."}}}
  JoinedTable: {properties: {strictness: {type: JoinStrictness, card: "0..1"}}}
```

**S13 LATERAL is a class, not a property of the reference (H)**
`FROM t, LATERAL generate_series(1, t.n) g`; `CROSS APPLY dbo.fn(t.id)`; `FROM t, UNNEST(t.arr)` (implicitly lateral)
LateralSubquery duplicates DerivedTable, and lateral table functions / UNNEST have no lateral class, so the same thing gets two classifications. Fix: delete LateralSubquery and `lateral` from QueryBlockRole / JoinSyntax; add `RelationReference.is_lateral: {type: boolean, card: "1", default: false}`. OUTER APPLY = `join_type left` + `is_lateral`.

**S14 PIVOT / UNPIVOT stored as text (H)**
`FROM t PIVOT(SUM(amt) FOR month IN ('JAN','FEB')) AS p`; `UNPIVOT INCLUDE NULLS (val FOR col IN (a, b))`; `PIVOT(… FOR m IN (ANY ORDER BY m))`
`RelationReference.pivot` text loses the aggregate, the pivot column, the value list, aliases, and, most of all, the generated output fields (the reference has no fields of its own; `refers_to` points at the unpivoted base).
```yaml
classes:
  PivotOperation: {module: query, extends: FromItem, properties: {is_unpivot: {type: boolean, card: "1"}, include_nulls: {type: boolean, card: "0..1"}, value_column_name: {type: string, card: "0..1"}, name_column_name: {type: string, card: "0..1"}, alias: {type: string, card: "0..1"}}}
links:
  - {name: pivot_input, from: PivotOperation, to: FromItem, card: "1", source_card: "0..1", kind: composition, recursive: true}
  - {name: pivot_aggregate, from: PivotOperation, to: AggregateCall, card: "0..n", source_card: "0..1", kind: composition}
  - {name: pivot_for, from: PivotOperation, to: Expression, card: "1..n", source_card: "0..1", kind: composition}
  - {name: pivot_value, from: PivotOperation, to: Expression, card: "0..n", source_card: "0..1", kind: composition, note: "IN list; a SubqueryExpression for IN (SELECT ...); empty for ANY."}
  - {name: pivot_output, from: PivotOperation, to: OutputColumn, card: "0..n", source_card: "0..1", kind: composition}
```

**S15 MATCH_RECOGNIZE has no class (H)**
`FROM t MATCH_RECOGNIZE(PARTITION BY s ORDER BY d MEASURES FIRST(d) AS sd ONE ROW PER MATCH AFTER MATCH SKIP PAST LAST ROW PATTERN (A B+) DEFINE B AS price < PREV(price))` (Snowflake, Oracle, Trino)
Nothing holds it; the node mapper presumably sends it to RelationReference text slots.
```yaml
classes:
  RowPatternRecognition: {module: query, extends: FromItem, properties: {pattern: {type: string, card: "1"}, rows_per_match: {type: string, card: "0..1", description: one | all | all_show_empty | all_with_unmatched}, after_match_skip: {type: string, card: "0..1"}, alias: {type: string, card: "0..1"}}}
  PatternVariable: {module: query, extends: OntologyObject, properties: {name: {type: string, card: "1"}}}
links:
  - {name: mr_input, from: RowPatternRecognition, to: FromItem, card: "1", source_card: "0..1", kind: composition, recursive: true}
  - {name: mr_partition, from: RowPatternRecognition, to: Expression, card: "0..n", source_card: "0..1", kind: composition}
  - {name: mr_order, from: RowPatternRecognition, to: SortKey, card: "0..n", source_card: "0..1", kind: composition}
  - {name: mr_measure, from: RowPatternRecognition, to: SelectItem, card: "0..n", source_card: "0..1", kind: composition}
  - {name: mr_variable, from: RowPatternRecognition, to: PatternVariable, card: "1..n", source_card: "1", kind: composition}
  - {name: variable_definition, from: PatternVariable, to: PredicateNode, card: "0..1", source_card: "0..1", kind: composition}
```
PREV/NEXT/FIRST/LAST/CLASSIFIER/MATCH_NUMBER stay FunctionCalls.

**S16 Recursive CTE details (H)**
`WITH RECURSIVE r AS (anchor UNION ALL step) SEARCH DEPTH FIRST BY id SET ord CYCLE id SET is_cycle USING path SELECT …`; PG `WITH d AS (DELETE FROM t RETURNING *) SELECT …`
No slot for SEARCH/CYCLE, no marker of which operand is the anchor, no CTE position in the WITH list (later CTEs see earlier ones), and a CTE body can't be a DML statement.
```yaml
classes:
  CommonTableExpression: {properties: {position: {type: integer, card: "1"}, search_order: {type: string, card: "0..1", description: depth_first | breadth_first}, search_sequence_column: {type: string, card: "0..1"}, cycle_mark_column: {type: string, card: "0..1"}, cycle_path_column: {type: string, card: "0..1"}}}
links:
  - {name: search_by, from: CommonTableExpression, to: Expression, card: "0..n", source_card: "0..1", kind: composition}
  - {name: cycle_by, from: CommonTableExpression, to: Expression, card: "0..n", source_card: "0..1", kind: composition}
  - {name: cte_statement_body, from: CommonTableExpression, to: Statement, card: "0..1", source_card: "0..1", kind: composition, note: "Data-modifying CTE; exclusive with cte_body."}
validation_rules:
  - {id: V28, on: CommonTableExpression, rule: "is_recursive: body is a SetOperation whose first operand does not reference the CTE (anchor) and some later operand does", severity: error}
```

**S17 CONNECT BY has no predicates (H)**
`SELECT id, LEVEL, SYS_CONNECT_BY_PATH(name,'/') FROM emp START WITH mgr IS NULL CONNECT BY NOCYCLE PRIOR id = mgr ORDER SIBLINGS BY name`
HierarchicalClause only has `nocycle`. Add `start_with` and `connect_by` links to PredicateNode (0..1 and 1, composition), `order_siblings -> SortKey 0..n`, and `prior` / `connect_by_root` as OperatorExpression operators (enumerate them, S28). LEVEL becomes a pseudo-column `ColumnReference` with `is_pseudo_column: true`.

**S18 Simple CASE loses its operand (H)**
`CASE status WHEN 'A' THEN 1 WHEN 'B' THEN 2 ELSE 0 END`
`branch_when` must be a PredicateNode; the operand has no slot, so the only option is rewriting to `status = 'A'`, which re-evaluates the operand per branch and loses DECODE-style intent.
```yaml
value_types:
  CaseForm: [searched, simple, if_function, iif, decode]
classes:
  ConditionalExpression: {properties: {case_form: {type: CaseForm, card: "1", default: searched}}}
links:
  - {name: case_operand, from: ConditionalExpression, to: Expression, card: "0..1", source_card: "0..1", kind: composition}
  - {name: branch_when, from: CaseBranch, to: Expression, card: "1", source_card: "0..1", kind: composition, note: "A PredicateNode when searched; a value when simple."}
```

**S19 Alias and ordinal references, lateral column aliases (H)**
`SELECT a+1 AS b, b*2 AS c FROM t WHERE b > 1` (Snowflake, BigQuery, Databricks, DuckDB); `GROUP BY 1`; `ORDER BY total`
`ColumnReference` can only resolve to a Field through a RelationReference; a reference to a sibling select item's alias has neither. Grouping by ordinal "resolves to the select item's expression", which loses how it was written. Add:
```yaml
links:
  - {name: references_select_item, from: ColumnReference, to: SelectItem, card: "0..1", source_card: "0..n", kind: association, note: "Lateral column alias, or alias in GROUP BY/HAVING/ORDER BY."}
classes:
  ColumnReference: {properties: {is_ordinal: {type: boolean, card: "1", default: false}}}
```

**S20 Nested data: struct field names, map keys, constructors, subscripts (H)**
`STRUCT(1 AS a, 'x' AS b)`, `ARRAY[1,2]`, `MAP {'k': 1}`, `{'a': 1}` (DuckDB), `arr[i + 1]`, `arr[SAFE_OFFSET(0)]`, `v:a.b[0]::string`
`DataType.fields` lists member types without names; map has one `element_type`, no key type; `element_type`, `fields` and the `element_of` link encode the same thing three ways. No constructor kind. `PathAccess.path` is a string, so a computed index can't be an Expression.
```yaml
value_types:
  DataTypeFamily: [..., variant, geometry, vector, range, enum, bit, xml, user_defined]
  PathStepKind: [field, index, safe_index, key, json_path, wildcard]
classes:
  StructMember: {module: core, extends: OntologyObject, properties: {position: {type: integer, card: "1"}}}
  ConstructorExpression: {module: query, extends: Expression, properties: {constructor: {type: string, card: "1", description: array | struct | map | row | object.}}}
  PathStep: {module: query, extends: OntologyObject, properties: {step_kind: {type: PathStepKind, card: "1"}, name: {type: string, card: "0..1"}, position: {type: integer, card: "1"}, base: {type: integer, card: "0..1", description: "0 or 1-based."}}}
links:
  - {name: struct_member, from: DataType, to: StructMember, card: "0..n", source_card: "0..1", kind: composition}
  - {name: member_type, from: StructMember, to: DataType, card: "1", source_card: "0..n", kind: association}
  - {name: key_type, from: DataType, to: DataType, card: "0..1", source_card: "0..n", kind: association}
  - {name: path_step, from: PathAccess, to: PathStep, card: "1..n", source_card: "1", kind: composition}
  - {name: step_index, from: PathStep, to: Expression, card: "0..1", source_card: "0..1", kind: composition}
```
Drop `DataType.fields` and `element_of` (keep `element_type`).

**S21 SELECT * modifiers (H)**
BigQuery `SELECT * EXCEPT (a) REPLACE (b*2 AS b)`; Snowflake `* EXCLUDE (a) RENAME (b AS c)`, `* ILIKE '%id'`; DuckDB `COLUMNS('^amt_')`
Only `except_columns` exists. Star columns' `output_lineage` all point at the same StarReference, losing per-column lineage.
```yaml
classes:
  StarReference: {properties: {rename_map: {type: string, card: "0..n", description: "old=new"}, name_pattern: {type: string, card: "0..1"}, pattern_kind: {type: string, card: "0..1", description: ilike | regex}}}
links:
  - {name: star_replace, from: StarReference, to: SelectItem, card: "0..n", source_card: "0..1", kind: composition}
  - {name: lineage_field, from: OutputColumn, to: Field, card: "0..n", source_card: "0..n", kind: association, note: "Source fields, set for star expansion."}
```

**S22 Time travel and sampling are strings (H for time travel, M for sampling)**
`FOR SYSTEM_TIME AS OF TIMESTAMP_SUB(CURRENT_TIMESTAMP(), INTERVAL 1 HOUR)`; Snowflake `AT(OFFSET => -60)`, `BEFORE(STATEMENT => '…')`, `CHANGES(INFORMATION => DEFAULT)`; Delta `VERSION AS OF 3`; ISO `FOR SYSTEM_TIME BETWEEN … AND …`; `TABLESAMPLE BERNOULLI (10) REPEATABLE (42)`
The time point is an expression (often a parameter) and the kind matters for lineage and reproducibility.
```yaml
value_types:
  TimeTravelKind: [as_of_timestamp, as_of_version, before_statement, offset, between, from_to, contained_in, all, changes]
classes:
  TimeTravelClause: {module: query, extends: OntologyObject, properties: {kind: {type: TimeTravelKind, card: "1"}}}
  SampleClause: {module: query, extends: OntologyObject, properties: {method: {type: string, card: "0..1"}, size_unit: {type: string, card: "1", description: percent | rows}, seed: {type: integer, card: "0..1"}}}
links:
  - {name: time_travel, from: RelationReference, to: TimeTravelClause, card: "0..1", source_card: "1", kind: composition}
  - {name: time_point, from: TimeTravelClause, to: Expression, card: "1..n", source_card: "0..1", kind: composition}
  - {name: sample, from: RelationReference, to: SampleClause, card: "0..1", source_card: "1", kind: composition}
  - {name: sample_size, from: SampleClause, to: Expression, card: "1", source_card: "0..1", kind: composition}
```

## Minor

- **S23 RowLimit values are integers (H).** `LIMIT :n`, `TOP (@n)`, `FETCH FIRST (SELECT …) ROWS ONLY` need Expressions: add `limit_value`/`offset_value -> Expression 0..1 composition`. ClickHouse `LIMIT 2 BY user_id` needs `limit_by -> Expression 0..n`.
- **S24 Set operations (H).** Add `corresponding_columns: {type: string, card: "0..n"}` and `column_matching: {by_position, by_name, corresponding}`, plus `outer: boolean` for BigQuery `FULL UNION ALL BY NAME`. V18 must be skipped when matching by name.
- **S25 Parameters (H).** `?` has no name but `parameter_name` is card 1. Add `parameter_style: [named, positional, numbered, session_variable, template]`, `position: integer 0..1`, link `binds -> SemanticParameter 0..1`. Snowflake `IDENTIFIER(:tbl)` in FROM can't be a RelationReference with `refers_to` card 1: allow `refers_to 0..1` plus `relation_parameter -> ParameterReference 0..1`.
- **S26 Double encodings break "exactly one" (H).** `not_in` vs `in + negated`, `count_distinct` vs `is_distinct`, `QueryBlock.grouping_mode` vs `GroupingSpec.mode`, `FilterStage.join` on a block vs `join_condition` (a block-level join Filter can't say which join), `FunctionCategory.table` vs TableFunctionCall, `QueryExpression.role` vs `SubqueryExpression.usage`, `Filter.is_pre_aggregation` vs `stage`. Keep one of each pair; add a rule that `negated` is the only negation.
- **S27 Literals and small operators (H).** `Literal.value` card 1 has no clean NULL: make it 0..1 with `is_null`. `COLLATE`, `AT TIME ZONE`, `EXTRACT(YEAR FROM d)` keyword arguments and `INTERVAL '1-2' YEAR TO MONTH` fit only as untyped OperatorExpression/FunctionCall: add `Expression.collation: string 0..1`, IntervalLiteral `end_unit 0..1`, and an `OperatorKind` enum including `at_time_zone`, `collate`, `prior`, `connect_by_root`, `concat`, `json_arrow`.
- **S28 Free-text slots that should be enums (H).** `Query.statement_type`, `SelectItem.item_kind`, `Filter.clause`, `PartitionScheme.method`, `OperatorExpression.operator`, `HierarchicalClause`-related operators, `ConversionMetric.calculation` and `PeriodOffsetMetric.comparison` are free strings. A canonical model needs closed sets with `other`.
- **S29 Relation slots (H).** MaterializedView and PreAggregation(original_sql) have `definition_sql` but no body link (add `mv_body -> QueryExpression 0..1`). `name` is required by Describable, but PostgreSQL 16 allows `FROM (SELECT …)` without an alias: allow a generated name with `is_anonymous`. `has_field 1..n` blocks zero-column tables (PG allows them): use 0..n.
- **S30 Dialect extras (M).** Oracle `(+)` outer join (add JoinKeyOrigin `oracle_outer_marker`), ClickHouse `PREWHERE`/`FINAL`/`ARRAY JOIN`/`WITH TOTALS`, `FOR UPDATE [SKIP LOCKED]`, BigQuery `SELECT AS STRUCT|VALUE`, statement-level hints/`OPTION(...)`, ISO `TABLE t` shorthand. Add `QueryBlock.select_as: string 0..1`, `locking: string 0..1`, `FilterStage.prewhere`, and treat ARRAY JOIN as UNNEST with `is_lateral`.

## Cardinality and recursion check

- Zero subqueries: a single QueryBlock with no `derived_body`/`subquery_body` links is valid. Ten levels of nesting: each level is DerivedTable/SubqueryExpression -> QueryExpression, and the recursive links have no depth limit, so this works. `nesting_depth` is redundant (derivable) but harmless.
- Wrong cardinalities found: `has_sort_key.source_card 1` (S10); `produces` and `has_field` both composition (S10); `Condition.left_operand 1` (S05); `ParameterReference.parameter_name 1` (S25); `Literal.value 1` (S27); `has_field 1..n` (S29); `refers_to 1` (S25); `Query.has_root 1` (S03); `QueryBlock.has_select_item 1..n` is fine except PG's `SELECT FROM t` (zero items), accept as edge case.
- `SetOperation.operand 2..n` is fine; precedence (INTERSECT binds tighter) is carried by tree shape.

## Counts

| Severity | Count | Ids |
|---|---|---|
| critical | 4 | S01-S04 |
| major | 18 | S05-S22 |
| minor | 8 | S23-S30 |
| total | 30 | |

## Constructs checked that fit

- Scalar subquery in SELECT, ON and HAVING (SubqueryExpression usage=scalar).
- Correlated subqueries (`is_correlated`, `is_outer_reference`, `resolves_through` an outer alias).
- CTEs inside subqueries and on set operations (`defines_cte` from any QueryExpression).
- Set operations with their own ORDER BY / LIMIT (`has_sort_key`, `has_limit` on QueryExpression).
- FETCH FIRST n ROWS WITH TIES, PERCENT (constant n).
- FILTER (WHERE) on plain aggregates (`aggregate_filter`).
- DISTINCT and DISTINCT ON (ownership aside, S10).
- QUALIFY with an inline window function (Filter stage=window, V03).
- Window functions in ORDER BY and QUALIFY.
- IS [NOT] DISTINCT FROM (`is_distinct_from` + negated).
- Row constructors and row comparison `(a,b) > (1,2)` (TupleExpression).
- Typed literals `DATE '2024-01-01'`, TIMESTAMP literal (Literal.literal_type).
- CAST, TRY_CAST, `::` (CastExpression, `cast_to`).
- IN list, BETWEEN, LIKE … ESCAPE, IS NULL.
- Lambdas `x -> x + 1` (LambdaExpression).
- Semi/anti join keywords (Spark LEFT SEMI, DuckDB ANTI); IN/EXISTS as semi joins.
- Implicit joins in WHERE (JoinKeyPair origin=where_clause_implicit).
- Self-joins with distinct aliases and role names (RelationReference, V08).
- UNNEST … WITH ORDINALITY flag (input link aside, S04).
- SELECT without FROM; `SELECT (subquery) / (subquery)`.
- COUNT(*) (StarReference argument).
- Nested aggregates in windows `SUM(SUM(x)) OVER ()` via `argument` (after S07 fix).
- HAVING without GROUP BY (is_aggregating with grouping none).
- CREATE TABLE structure: columns, keys, checks, indexes, partitions, generated columns.
- CREATE VIEW body (`view_body`).
