# Round 1 tester report: instance-level decomposition of CAM v1.0

## Method

`tester/instgraph.py` parses each item with sqlglot. It never runs anything from the corpus. For each query it builds a full instance graph: one `Query`, the recursive `QueryExpression` tree (blocks, set operations, CTEs, derived tables, lateral and expression subqueries at any depth), `RelationReference`s with aliases, `Join`s with `join_type`, `syntax` and `JoinKeyPair`s (taken from ON, USING, NATURAL and implicit WHERE `col = col` across two references), `Filter`s with stage, `SelectItem`s with `item_kind`, `OutputColumn`s, `GroupingSpec` and sets, `SortKey`s, `RowLimit`s, and the expression and predicate trees.

A generic checker, driven by model.yaml, then tests every object and link:
- the class exists and is not abstract;
- every required property (card 1, 1..n, 2..n, including inherited and interface properties) is set;
- enum values are valid, and `ref()` targets have the right class;
- every link exists and its from and to classes are subtypes of the link's ends;
- cardinality holds at both ends (`card` and `source_card`);
- each part has at most one composition owner, and no part is left without one.

The decomposer also records any SQL construct that no attribute or link can hold.

The physical chain (Table → Schema → Database → DataSource) is stubbed and not checked, because a SQL corpus has no catalog. Unqualified columns are resolved heuristically (qualified usages elsewhere in the query, and TPC column prefixes). Rules V01–V05, V08 and V18 are computed. All 14 synthetic positive and negative cases in `tester/rule_selftest.py` pass.

Scale: 6,603 items, of which 6,118 were decomposed (6,037 queries and 81 non-SELECT statements). The graphs hold 306,686 objects and 511,954 links. Items not decomposed:
- 33 BIRD parse errors;
- 16 BIRD items whose whole SQL is just `SELECT`;
- 436 stress items that are DDL or bare expressions, out of scope.

## Instance-level coverage

A query is valid when its whole graph has no misfit. Each column to the right assumes the fixes on the left are made.

| source | items | decomposed | strict valid | valid if T01 fixed | valid if critical T01–T04 fixed | valid if critical+major fixed |
|---|---|---|---|---|---|---|
| tpch | 22 | 22 | 0.0% | 54.5% | 59.1% | 68.2% |
| tpcds | 99 | 99 | 0.0% | 26.3% | 34.3% | 58.6% |
| spider | 322 | 322 | 0.0% | 64.3% | 72.4% | 96.3% |
| classical | 3509 | 3509 | 0.0% | 66.1% | 67.5% | 93.2% |
| bird_sqlite | 500 | 493 | 0.0% | 71.0% | 88.0% | 92.9% |
| bird_mysql | 500 | 485 | 0.0% | 65.8% | 80.8% | 95.1% |
| bird_postgresql | 500 | 473 | 0.0% | 69.3% | 82.9% | 98.9% |
| metricflow | 146 | 146 | 0.0% | 0.7% | 1.4% | 39.7% |
| stress | 1005 | 569 | 0.0% | 40.6% | 46.7% | 81.9% |
| **all** | 6603 | 6118 | **0.0%** | **62.0%** | **67.6%** | **90.9%** |

No query is valid as the model stands, because of T01. MetricFlow SQL is the worst fit: it nests derived tables (T02, T03), uses EXTRACT everywhere (T07) and filters on boolean dimensions (T11).

## Misfits, ranked

Counts are queries (occurrences in brackets).

### T01 critical: query output columns have no legal owner. 6,094 queries (12,045)
- Example: TPC-H_1, every `OutputColumn` such as `l_returnflag`.
- Why it fails: `has_field` (Relation→Field) has `source_card: "1"`, so every Field, `OutputColumn` included, must be owned by exactly one Relation. The columns of a root block, a scalar or IN subquery, or a set operand have no Relation: `QueryExpression` is a RowProducer, not a Relation.
- Fix (together with T02 and T10):
```yaml
- {name: has_field, from: Relation, to: Field, card: "0..n", source_card: "0..1", kind: composition, note: "Stored relations own Columns; Values/Unnest/TableFunctionCall own their columns. CTE, DerivedTable, LateralSubquery own none."}
- {name: has_output_column, from: QueryExpression, to: OutputColumn, card: "1..n", source_card: "0..1", kind: composition, note: "Ordered. A SetOperation owns its own columns, named from operand 1."}
- {name: exposes_column, from: Relation, to: OutputColumn, card: "0..n", source_card: "0..n", kind: association, note: "A CTE, DerivedTable or LateralSubquery exposes its body's columns."}
- {name: produces, from: SelectItem, to: OutputColumn, card: "1..n", source_card: "0..1", kind: association}
# validation_rules
- {id: V23, on: Field, rule: "exactly one owner among has_field and has_output_column", severity: error}
```

### T02 critical: CTE and derived-table columns have two composition owners. 347 queries (25,173)
- Example: TPC-H_7 `(SELECT n1.n_name AS supp_nation, ...) AS shipping`; 138 of 146 MetricFlow queries.
- Why it fails: the body's `SelectItem` owns the column through `produces` (composition), and the CTE or `DerivedTable` owns the same column through `has_field` (composition).
- Fix: as T01. Make `produces` an association and query relations use `exposes_column`.

### T03 critical: query-local relations have no owner. 317 queries (1,647)
- Example: TPC-H_7, the derived table above; also UNNEST, VALUES and LATERAL sources in stress.
- Why it fails: `refers_to` is an association. `DerivedTable`, `LateralSubquery`, `ValuesRelation`, `UnnestRelation` and `TableFunctionCall` are defined in place, but nothing composes them, so they outlive the query.
- Fix:
```yaml
- {name: inline_relation, from: RelationReference, to: Relation, card: "0..1", source_card: "0..1", kind: composition, note: "DerivedTable, LateralSubquery, ValuesRelation, UnnestRelation, TableFunctionCall. refers_to still points at the same object."}
```

### T04 critical: key expressions have no owner. 468 queries (954)
- Examples: TPC-DS_12 `SUM(SUM(x)) OVER (PARTITION BY i_class)`, where `i_class` has no owner; spider and BIRD `ORDER BY COUNT(*) DESC` and `GROUP BY T2.id` where the key is not selected.
- Breakdown (occurrences): ORDER BY 330, PARTITION BY 307, window ORDER BY 134, GROUP BY 108, GROUPING SETS 40, USING 18, WITHIN GROUP 5, DISTINCT ON 3.
- Why it fails: `sort_expression`, `partition_by`, `grouping_key`, `set_key`, `left_key`/`right_key` and the `distinct_on` property are associations, and no other link owns these expressions. A key equal to a select item can share that item's expression; any other key is orphaned.
- Fix:
```yaml
GroupingKey: {module: query, extends: OntologyObject, properties: {position: {type: integer, card: "1"}}}
- {name: sort_expression, from: SortKey, to: Expression, card: "0..1", source_card: "0..1", kind: composition, note: "Empty when sort_item is set."}
- {name: sort_item, from: SortKey, to: SelectItem, card: "0..1", source_card: "0..n", kind: association, note: "ORDER BY alias, ordinal or repeated select expression."}
- {name: grouping_key, from: GroupingSpec, to: GroupingKey, card: "0..n", source_card: "1", kind: composition}
- {name: key_expression, from: GroupingKey, to: Expression, card: "0..1", source_card: "0..1", kind: composition}
- {name: key_item, from: GroupingKey, to: SelectItem, card: "0..1", source_card: "0..n", kind: association}
- {name: partition_by, from: WindowCall, to: Expression, card: "0..n", source_card: "0..1", kind: composition}
- {name: distinct_on, from: QueryBlock, to: Expression, card: "0..n", source_card: "0..1", kind: composition}
- {name: using_column, from: JoinKeyPair, to: Field, card: "0..1", source_card: "0..n", kind: association, note: "USING/NATURAL: the shared column name; left_key/right_key may stay empty."}
```
Set `left_key`/`right_key` to card `"0..1"`.

### T05 major: comma-join keys land on a later Join. 1,067 queries (1,405)
- Example: TPC-H_2 `FROM part, supplier, partsupp ... WHERE s_suppkey = ps_suppkey`. supplier's key names partsupp, which comes later, so the key sits on partsupp's Join and supplier's Join has no key. Also 1,059 of 3,509 classical queries.
- Why it fails: `Join` "combines everything before it with one reference", which takes FROM order as join order. WHERE-implied keys form a graph. The model then reports a cartesian product that the query does not have: counting per Join, V05 would fire on about 1,200 queries instead of 135.
- Fix:
```yaml
- {name: key_left_ref, from: JoinKeyPair, to: RelationReference, card: "1", source_card: "0..n", kind: association}
- {name: key_right_ref, from: JoinKeyPair, to: RelationReference, card: "1", source_card: "0..n", kind: association}
- {name: join_key, from: Join, to: JoinKeyPair, card: "0..n", source_card: "0..1", kind: composition}
- {name: block_join_key, from: QueryBlock, to: JoinKeyPair, card: "0..n", source_card: "0..1", kind: composition, note: "WHERE-implied keys; the reference graph decides what is joined."}
- {id: V05, on: QueryBlock, rule: "the graph of references linked by key_left_ref/key_right_ref or ON conditions is disconnected = cartesian product", severity: warning}
```

### T06 major: window and WITHIN GROUP SortKeys break `has_sort_key` `source_card: "1"`. 72 queries (139)
- Example: TPC-DS_47 `RANK() OVER (PARTITION BY ... ORDER BY d_year, d_moy)`.
- Why it fails: the `source_card` of 1 says every SortKey needs a QueryExpression owner, but `window_order` and `within_group_order` own SortKeys too.
- Fix:
```yaml
- {name: has_sort_key, from: QueryExpression, to: SortKey, card: "0..n", source_card: "0..1", kind: composition}
- {id: V24, on: SortKey, rule: "exactly one owner among has_sort_key, window_order, within_group_order, query_order", severity: error}
```

### T07 major: keyword arguments are forced into string Literals. 189 queries (6,687)
- Example: TPC-H_7 `EXTRACT(YEAR FROM l_shipdate)`; 141 of 146 MetricFlow queries.
- Why it fails: `YEAR` is a keyword, not a value. ExpressionKind has no value for it, so the decomposer has to make it a `Literal('YEAR', string)`.
- Fix:
```yaml
ExpressionKind: [..., keyword]
KeywordArgument: {module: query, extends: Expression, description: "Bare keyword in an argument slot: date part, TRIM side, ...", properties: {keyword: {type: string, card: "1"}, date_part: {type: TimeGrainName, card: "0..1"}}}
```

### T08 major: `SELECT *` cannot produce its OutputColumns. 219 queries (247)
- Example: spider `SELECT * FROM singer`; TPC-H_4 `EXISTS (SELECT * ...)`.
- Why it fails: without a catalog the number of columns is unknown, but `produces` is 1..n. Each column also needs `output_lineage` to the one `StarReference`, whose `source_card` is 0..1. One placeholder column was used.
- Fix:
```yaml
- {name: star_expansion, from: StarReference, to: Field, card: "0..n", source_card: "0..n", kind: association, note: "Empty = not yet expanded."}
- {name: output_lineage, from: OutputColumn, to: Expression, card: "0..n", source_card: "0..n", kind: association}
# SelectItem: produces card "0..n" when item_kind = star and not expanded
```

### T09 major: `item_kind` cannot classify some items. 131 queries (156)
- Examples: TPC-DS_12 `SUM(x)*100/SUM(SUM(x)) OVER (...)`, which is both window and aggregate; BIRD `SELECT CAST((SELECT COUNT(*) ...) AS REAL) / (SELECT ...)`, a scalar subquery item.
- Why it fails: `item_kind` is a free `string` with six words in its description, not an enum.
- Fix (also covers T16):
```yaml
SelectItemKind: [dimension, row_calculation, aggregate, post_aggregate, window, window_over_aggregate, scalar_subquery, constant, star]
SelectItem: {properties: {item_kind: {type: SelectItemKind, card: "1"}}}
```

### T10 major: a set operation has no output columns. 93 queries (124)
- Example: TPC-DS_2 `wscs AS (SELECT ... UNION ALL SELECT ...)`.
- Why it fails: the result columns of a UNION have no owner. A CTE over a UNION can only expose the first operand's columns, and `output_lineage` (card 1) names one operand's expression.
- Fix: `has_output_column` from QueryExpression (T01), and `output_lineage` card `"1..n"`, one per operand.

### T11 major: a boolean expression used as a predicate is not a PredicateNode. 74 queries (144)
- Examples: MetricFlow `WHERE is_instant`; classical `ON TRUE`; stress `x IS TRUE`.
- Why it fails: `filter_predicate`, `child_predicate`, `join_condition` and `branch_when` require a PredicateNode, and ComparisonOperator has no `is_true`.
- Fix:
```yaml
ComparisonOperator: [..., is_true, is_false, is_unknown]
# classification_guide step 4: a boolean expression that is not a comparison becomes Condition(operator=is_true, left_operand=it)
```

### T12 major: EXISTS has no left operand. 23 queries (32)
- Example: TPC-H_22 `EXISTS (SELECT * FROM orders WHERE o_custkey = c_custkey)`.
- Why it fails: `left_operand` is card 1; the decomposer had to put the subquery there.
- Fix:
```yaml
- {name: left_operand, from: Condition, to: Expression, card: "0..1", source_card: "0..1", kind: composition}
- {id: V25, on: Condition, rule: "left_operand required unless operator in (exists, not_exists)", severity: error}
```

### T13 major: non-SELECT statements. 81 statements (111), all in stress
- Examples:
  - INSERT or CTAS target (63): `INSERT INTO foo SELECT ...`.
  - UPDATE, DELETE, MERGE (18): `DELETE FROM event USING sales WHERE ...`.
  - INSERT VALUES (6): `has_root` needs a QueryExpression, but VALUES is a `ValuesRelation`.
- Why it fails: `statement_type` is a free string, and nothing holds a target, SET assignments or MERGE branches.
- Fix:
```yaml
StatementType: [select, insert_select, insert_values, create_table_as, create_view, update, delete, merge]
- {name: writes_to, from: Query, to: Relation, card: "0..1", source_card: "0..n", kind: association}
- {name: has_root, from: Query, to: OntologyObject, card: "0..1", source_card: "0..1", kind: composition, note: "QueryExpression or ValuesRelation"}
Assignment: {module: query, extends: OntologyObject, description: "SET col = expr"}   # plus MergeClause(matched, action)
```

### T14 major: a simple CASE operand has no slot. 10 queries (12)
- Example: TPC-DS_39 `CASE mean WHEN 0 THEN NULL ELSE stdev/mean END`.
- Why it fails: `branch_when` needs a PredicateNode, so the operand has to be copied into one Condition per branch.
- Fix:
```yaml
- {name: case_operand, from: ConditionalExpression, to: Expression, card: "0..1", source_card: "0..1", kind: composition}
- {name: branch_when, from: CaseBranch, to: Expression, card: "1", source_card: "0..1", kind: composition, note: "Predicate for searched CASE; value for simple CASE."}
```

### T15 minor: NOT has three encodings. 353 queries (491)
- Example: TPC-H_16 `NOT ps_suppkey IN (...)`, which fits `not_in`, `in` with `negated=true`, and `ConditionGroup(not)`.
- Fix: drop `not_like, not_in, not_between, is_not_null, not_exists` from ComparisonOperator and `not` from LogicalOperator; NOT is always `negated: true`.

### T16 minor: row-level calculations are forced to `dimension`. 109 queries (163)
- Example: TPC-H_9 `l_extendedprice*(1-l_discount) - ps_supplycost*l_quantity AS amount`.
- Fix: `row_calculation` in SelectItemKind (T09).

### T17 minor: YAML bug in DataTypeFamily. 20 queries (50)
- Example: TPC-DS_2 `NULL`.
- Why it fails: `[..., null, unknown]` loads as YAML null (None), so `literal_type: "null"` fails the enum.
- Fix: `DataTypeFamily: [..., "null", unknown]`.

### T18 minor: grouping constructs. 22 queries (28)
- Example: TPC-DS_5 `ROLLUP(channel, id)`. GroupingSet may mean the listed keys or each expanded set, and the model does not say which.
- Also: `GROUP BY a, ROLLUP(b)` mixes modes, but `mode` holds one value; ROLLUP nested in GROUPING SETS has nowhere to go.
- Fix:
```yaml
GroupingElement: {module: query, extends: OntologyObject, properties: {element_kind: {type: GroupingMode, card: "1"}, position: {type: integer, card: "1"}}}
- {name: has_grouping_element, from: GroupingSpec, to: GroupingElement, card: "0..n", source_card: "1", kind: composition}
- {name: sub_element, from: GroupingElement, to: GroupingElement, card: "0..n", source_card: "0..1", kind: composition, recursive: true}
- {name: element_key, from: GroupingElement, to: GroupingKey, card: "0..n", source_card: "0..1", kind: composition}
# GroupingSet = one expanded set (derived), GroupingSpec.mode derived
```

### T19 minor: a parenthesized join group as one operand. 13 queries (24)
- Example: stress `a JOIN (b JOIN c ON b.id = c.id) ON ...`.
- Why it fails: `join_right` must be a single RelationReference, so the decomposer had to flatten the group.
- Fix: add an abstract `JoinOperand` class, with `RelationReference` and a new `JoinGroup` (which owns its own `has_join` list) extending it, and point `join_right` at `JoinOperand`.

### T20 minor: UNNEST, table functions, VALUES and LATERAL VIEW. 21 queries (40)
- Example: stress `FROM unnest([1,2])`, `LATERAL VIEW EXPLODE(scores)`.
- Why it fails: there is no link to the expanded expression, the function arguments or the rows. Their columns have no `produces` and no `output_lineage`, and both are required.
- Fix:
```yaml
- {name: relation_argument, from: Relation, to: Expression, card: "0..n", source_card: "0..1", kind: composition, note: "UNNEST input, table-function arguments, EXPLODE input"}
- {name: values_row, from: ValuesRelation, to: TupleExpression, card: "1..n", source_card: "0..1", kind: composition}
```

### T21 minor: RowLimit holds integers only. 7 queries (9)
- Example: stress `LIMIT ?`, `LIMIT (SELECT 1)`.
- Fix:
```yaml
- {name: limit_expression, from: RowLimit, to: Expression, card: "0..1", source_card: "0..1", kind: composition}
- {name: offset_expression, from: RowLimit, to: Expression, card: "0..1", source_card: "0..1", kind: composition}
```

### T22 minor: long tail. 51 queries (69), all stress plus 1 TPC-H

| Misfit | Count | Fix |
|---|---|---|
| PIVOT kept only as text | 6 | Pivot class with aggregates, IN list and outputs |
| Window frame bound is an expression or interval | 6 | Frame bound expression links |
| Quantified comparison `x > ANY(...)` keeps only `any` or `gt` | 4 | `quantifier` attribute on Condition |
| `* REPLACE / RENAME` | 4 | |
| NATURAL join keys can't be resolved without a catalog | 3 | |
| `JOIN` with no ON (MySQL) | 3 | |
| IGNORE/RESPECT NULLS | 2 | `null_treatment` attribute |
| Interval quantity is an expression | 2 | |
| Interval unit is inside the string | 2 | |
| Query hints | 2 | |
| Column alias lists on derived tables and references | 2 | `column_aliases` on RelationReference |
| Named `WINDOW w AS (...)` definitions | 1 | A WindowSpec class; `named_window` points at a call |
| COUNT(DISTINCT) and FILTER lost on window aggregates | 1 | WindowCall should compose its function as an AggregateCall |
| `STRAIGHT_JOIN` / ASOF | 1 | Add to JoinType |
| COLLATE | 1 | |
| Named arguments `=>` | 1 | |
| CONNECT BY predicates | 1 | |

The other 13 are sqlglot dialect oddities and are not counted against the model.

## Design findings without a per-query count

1. **Filter(stage=join) and `join_condition` both claim the ON predicate.** If both are used, the predicate has two composition owners. If only Filter is used, "at most one per stage" breaks in the 864 queries with two or more ON joins, and the Filter cannot say which Join it belongs to. The decomposer used `join_condition`, so stage=join was never set in 6,118 queries. Fix: drop `join` from FilterStage, or drop `join_condition`.
2. **`Describable.name` is card 1 on every OntologyObject.** 165,876 objects (54%), such as Conditions, Literals and SortKeys, got invented names. Fix: move `Describable` off the root class, onto named things only.
3. **`Typed.data_type` is card 1 on every OutputColumn.** 35,160 columns were forced to `unknown`. It also duplicates the `typed_as` link.
4. **Redundant pairs can disagree:**
   - `QueryBlock.grouping_mode` and `GroupingSpec.mode`;
   - `SubqueryExpression.usage` and `QueryExpression.role`;
   - `AggregationFunction.count_distinct` and `is_distinct`;
   - `Typed.data_type` and `typed_as`.

   Keep one of each.
5. **WindowCall cannot hold its aggregate.** "Its function may be an aggregate", but no link exists, so `SUM(DISTINCT x) FILTER(...) OVER` loses DISTINCT and FILTER. This also leaves `is_aggregating` unclear for blocks with only windowed aggregates. Fix: `window_function` composition from WindowCall to Expression.
6. **The physical chain is required for every table.** `has_relation` has `source_card: "1"`, so every referenced table needs a Schema → Database → DataSource. A query-only decomposition must invent them (stubbed here).
7. **V08 cannot be satisfied from SQL.** Its `role_name` half fires on every self-join (526 queries, 485 of them classical), because SQL never states a role. Make it info, or infer the role from the join key.

## Rule findings

These are about the SQL, not the model. They show the rules can be computed on instances.

| rule | queries | where |
|---|---|---|
| V01 WHERE holds an aggregate or window | 0 | corpus SQL is valid; the self-test fires |
| V02 HAVING without an aggregate | 6 | bird_mysql 1, stress 5 |
| V03 QUALIFY without a window | 0 | self-test fires |
| V04 ungrouped non-aggregate (approximate, no functional dependencies) | 147 | classical 33, bird_sqlite 29, bird_mysql 25, bird_postgresql 32, spider 3, stress 25 (SQLite bare columns) |
| V05 cartesian product, on reference connectivity | 135 | classical 95, stress 19, TPC-DS 9, MetricFlow 9 (time-spine cross joins), TPC-H 1, bird_sqlite 2 |
| V08 self-join without distinct aliases | 1 | stress |
| V08 role_name missing | 526 | see design finding 7 |
| V18 set operands differ in column count | 1 | stress |

V05 is approximate. Keys that sit only inside OR branches (TPC-H_19, TPC-DS_13 and _48) are not extracted, and unresolved unqualified columns in classical miss keys.

Recursion held everywhere: 76 queries nest 6 or more levels deep. Of 10,228 JoinKeyPairs, 6,827 came from implicit WHERE keys.

## Files

- `/root/rounds/r1/tester/instgraph.py`: decomposer and checker.
- `/root/rounds/r1/tester/summarize.py`: grouping and coverage.
- `/root/rounds/r1/tester/rule_selftest.py`: rule self-tests.
- `/root/rounds/r1/tester/results.json`: per query, with class counts, raw misfit kinds, rules, join syntax and key origins.
- `/root/rounds/r1/tester/per_query.json`: per query, with T-groups and valid flags.
- `/root/rounds/r1/tester/summary.json` and `/root/rounds/r1/tester/summary.md`: totals and examples.
- `/root/rounds/r1/tester/misfit_kinds_raw.json`: raw misfit kinds with examples.
- `/root/rounds/r1/tester/rule_selftest.json`: self-test results.
