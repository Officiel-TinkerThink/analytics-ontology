# Critic report, round 2: SQL edge cases in CAM v2.0.0

**Method.** I wrote the SQL for each construct, then built the CAM instance by hand as a dict passed to the v2 classes, so Pydantic validation ran on every one. The scripts are in `/root/rounds/r2/critic_sql/`: `h.py` holds the helpers, `probe_constructs.py` the 102 construct probes, `probe_analysis.py` the 35 checks of `analysis.py`, and `probe_structure.py` the slots that accept illegal SQL, the double encodings and the kind clashes. Saved outputs are the `out_*.txt` files. To rerun: `python3 -I <script>`.

**Results.**
- Construct probes: 47 fit exactly, 22 fit with loss, 23 do not fit, 8 have two valid encodings, and 2 are illegal SQL that validates.
- `analysis.py`: 29 of 35 checks give a wrong answer.
- `OpaqueExpression` was never needed, because nothing outside expressions can use it. That is itself a gap (S2-02).

## 1. Round-1 findings (S01–S30)

| Id | Status | Note |
|---|---|---|
| S01 join tree | Fixed | `JoinedTable` is now a tree. Residual: a parenthesized join can't take an alias (S2-22). |
| S02 bare boolean predicates | Fixed | Any `Expression` is allowed. Q06 checks only literals (S2-21). |
| S03 non-SELECT statements | Fixed | Residuals: S2-12, S2-13, S2-14. |
| S04 VALUES, UNNEST, table functions | Partly fixed | JSON_TABLE columns are thin (S2-15). The function link has the wrong target type (S2-10). |
| S05 quantifiers, EXISTS | Fixed | |
| S06 window specification | Partly fixed | `WindowSpec` and inheritance are fixed. IGNORE NULLS is missing for window functions (S2-05). |
| S07 window aggregates | Partly fixed | `is_aggregating` is right, but `check_query` Q03 rejects `SUM(SUM(x)) OVER ()` (S2-01). |
| S08 aggregate functions | Fixed | Residual: the registry ignores `dialect_names`, and two modifiers are missing (S2-10, S2-26). |
| S09 GROUP BY | Fixed | Residuals: `with_totals` mixes two meanings (S2-24), and single-column sets have two encodings (S2-08). |
| S10 expression ownership | Fixed | Ownership is now nesting (D-OWN). |
| S11 USING / NATURAL | Partly fixed | `using`, `using_alias` and `natural` exist, but there is no merged column and `join_keys` ignores USING (S2-07). |
| S12 ASOF, positional, strictness | Partly fixed | MATCH_CONDITION shares the ON slot, and `JoinMatch.range` stores a derived fact (S2-23). |
| S13 LATERAL as a flag | Fixed | `UnnestRef.lateral=True` by default carries no information. |
| S14 PIVOT / UNPIVOT | Fixed | Residuals: ANY ORDER BY, and multi-column FOR (S2-28). |
| S15 MATCH_RECOGNIZE | Fixed | Residual: FINAL / RUNNING (S2-28). |
| S16 recursive CTE | Partly fixed | SEARCH and CYCLE are fixed. A data-modifying CTE still has no slot (S2-13). |
| S17 CONNECT BY | Fixed | Residuals: pseudo-columns, and `filters()` omits START WITH (S2-27). |
| S18 simple CASE | Fixed | |
| S19 alias and ordinal refs | Fixed in classes | `item_kind` ignores `AliasRef` (S2-06). |
| S20 nested data | Partly fixed | Constructors and path steps are fixed. Missing: slices, typed constructors, and the type families geometry, vector, range, enum, xml (S2-25). |
| S21 star modifiers | Fixed | Residual: regex patterns can't be told from ILIKE patterns (S2-28). |
| S22 time travel, sampling | Fixed | Residual: CHANGES options, and `TimeTravel.kind` clashes with the discriminator name (S2-29). |
| S23 limits as expressions | Fixed | Residual: `LIMIT n BY` together with `LIMIT m` (S2-24). |
| S24 set operations | Fixed | Residual: `outer` can't tell LEFT from FULL (S2-28). |
| S25 parameters | Partly fixed | Styles and `binds` are fixed. `IDENTIFIER(:t)` in FROM is still impossible (S2-02). |
| S26 double encodings | Fixed for the v1 cases | Eight new ones exist (S2-08). |
| S27 literals, small operators | Fixed | A new problem: decimal literals turn into floats (S2-04). |
| S28 free-text slots | Mostly fixed | Still strings: `after_match`, `point_kind`, `locking`, `OtherStatement.statement_type`. |
| S29 relation slots | Fixed | MaterializedView has a `query`; derived-table alias is optional; columns are 0..n. |
| S30 dialect extras | Partly fixed | Oracle `(+)` is in the wrong place (S2-09). Statement-level hints / `OPTION()` and `TABLE t` have no slot. |

**Summary:** 19 fixed or mostly fixed, 9 partly fixed, 0 still fully open. The data-modifying CTE in S16 and `IDENTIFIER()` in S25 are the two pieces from round 1 that remain unrepresentable.

## 2. Findings

### Critical

**S2-01 `check_query` rejects common legal SQL (critical: the validator gives an error on valid input)**
```sql
SELECT a, SUM(SUM(x)) OVER () FROM t GROUP BY a;          -- Q03 "aggregate nested inside sum"
SELECT a FROM t WHERE a IN (SELECT max(b) FROM u GROUP BY c);  -- Q01 "aggregate in WHERE"
SELECT mode(x) FROM t;                                     -- DuckDB, legal: Q04
SELECT PERCENTILE_CONT(x, 0.5) OVER () FROM t;             -- BigQuery, legal: Q04
```
Why each one fails:
- **Q03.** `walk` reaches the `AggregateCall` that sits inside a `WindowCall` and checks its arguments with no context. Percent-of-total queries are common, so this fires often.
- **Q01.** `_local_nodes` skips `InList.subquery` only when the `InList` is not the root node. A WHERE whose top node is the IN descends into the subquery.
- **Q04.** `requires_ordering` is one global flag, but the ordering form differs by dialect.
- **Misses in the other direction.** Q01 never checks ROLLUP, CUBE, GROUPING SETS or join ON (probes CQ5 and CQ6).

```python
def _local_nodes(node):
    stack = [node]
    while stack:
        cur = stack.pop(); yield cur
        if isinstance(cur, (S.SubqueryExpression, S.Exists)):
            continue
        stack.extend(c for f, c in children(cur) if not (isinstance(cur, S.InList) and f == "subquery"))

# check_query: never treat a windowed aggregate as nesting
windowed = {id(n.function) for n in walk(node) if isinstance(n, S.WindowCall)}
if isinstance(n, S.AggregateCall) and id(n) not in windowed: ...
# Q04 only when no ordering form is present at all
if fn and fn.requires_ordering and not (n.within_group or n.order_by or len(n.args) > len(fn.signature.parameters)) and id(n) not in windowed: ...
# Q01 over every grouping element and every join condition
```

**S2-02 Outside expressions, nothing can be marked as a gap (critical)**
```sql
SELECT * FROM IDENTIFIER(:tbl);                                            -- Snowflake
SELECT t.$1, t.$2 FROM @stage/path/ (FILE_FORMAT => 'csv') t;             -- Snowflake stage read
SELECT * FROM a JOIN b USING (k) USING SAMPLE 10%;                         -- DuckDB
```
Why it fails:
- `OpaqueExpression` is a member of the `Expression` union only. `FromItem`, `QueryExpression` and clause slots have no escape hatch.
- So the only way to hold these is a fake string: `TableRef(path=[":tbl"])`, `path=["@stage/path/"]`, or `ColumnRef(column="$1")`.
- That hides the gap, which D-OPAQUE forbids, and the fake strings mislead lineage.
- `$1` is a positional column, not a numbered parameter, but `Parameter(style=numbered)` would validate too.

```python
class OpaqueFromItem(ModelElement):
    kind: Literal["opaque_from"] = "opaque_from"
    text: str
    dialect: str | None = None
    reason: str
    alias: TableAlias | None = None

class StageRef(ModelElement):
    """@stage/path (FILE_FORMAT => ..., PATTERN => ...). Snowflake, Databricks volumes."""
    kind: Literal["stage_ref"] = "stage_ref"
    stage: str
    path: str | None = None
    options: tuple[NamedArgument, ...] = ()
    alias: TableAlias | None = None

class PositionalColumnRef(ModelElement):  # t.$1
    kind: Literal["positional_column"] = "positional_column"
    qualifier: tuple[str, ...] = ()
    position: int = Field(ge=1)

class TableRef(ModelElement):
    path: tuple[str, ...] = ()            # empty when name_expression is set
    name_expression: Expression | None = Field(default=None, description="IDENTIFIER(:t), IDENTIFIER('db.t')")

class QueryBlock(ModelElement):
    sample: TableSample | None = Field(default=None, description="DuckDB USING SAMPLE: after FROM, before WHERE")

# Add OpaqueFromItem to FromItem, and an OpaqueQuery(kind="opaque_query") to QueryExpression.
```

### Major

**S2-03 IGNORE NULLS on window functions has no slot (major)**
```sql
SELECT LAST_VALUE(x IGNORE NULLS) OVER (ORDER BY d),
       LAG(x) IGNORE NULLS OVER (ORDER BY d)
FROM t;
```
`null_treatment` lives only on `AggregateCall`. Navigation functions are `FunctionCall`s, so a forward fill (the most common gap-filling idiom) loses its meaning. `OVER w` and `OVER (w)` also collapse into one encoding; ISO forbids `OVER (w)` when `w` has a frame.
```python
class WindowCall(ModelElement):
    ...
    null_treatment: NullTreatment | None = None
    by_reference: bool = Field(default=False, description="OVER w (no parentheses): w is used as is")
```

**S2-04 Decimal literals become floats (major, silent loss)**
`SELECT 0.10, 123456789012345678901234.5` is stored as `0.1` and `1.2345678901234567e+19`. Even `Decimal("0.10")` is coerced to float by `value: str | int | float | bool | None`, so exactness and scale are lost.
```python
class Literal_(ModelElement):
    value: StrictBool | StrictInt | StrictFloat | str | None
    numeric_text: str | None = Field(default=None, description="Exact numeric as written: '0.10'. Required for DECIMAL literals.")
```
Alternatively, require exact numerics to be `value: str` with `data_type.family = decimal`.

**S2-05 `item_kind` misclassifies common select items (major)**

| SQL | Got | Should be |
|---|---|---|
| `(SELECT count(*) FROM u WHERE u.k=t.k) * 2` | constant | scalar_subquery or row_calculation |
| `b * 2` where `b` is a lateral alias | constant | row_calculation |
| `CASE WHEN EXISTS(...) THEN 1 END` | constant | row_calculation |
| `upper(a)` with `GROUP BY upper(a)` | row_calculation | dimension |
| `GROUPING(a)` | row_calculation | aggregate |
| `random()` | constant | row_calculation |
| `ExpressionItem(Star)` | constant | star |
| `SemanticRef` to a measure | dimension | aggregate |

Why: the function counts only `ColumnRef` and `SemanticRef`, and it never reads its `block` argument.
```python
def item_kind(item, block):
    v = item.star if isinstance(item, S.StarItem) else item.value
    if isinstance(v, S.Star): return "star"
    if contains_window(v): return "window"
    if _contains_aggregate_outside_windows(v) or _has_call(v, {"grouping", "grouping_id"}):
        return "aggregate" if isinstance(v, S.AggregateCall) else "post_aggregate"
    if isinstance(v, S.SubqueryExpression): return "scalar_subquery"
    if is_aggregating(block) and v in _grouping_keys(block): return "dimension"   # frozen models compare by value
    dep = (S.ColumnRef, S.SemanticRef, S.AliasRef, S.SubqueryExpression, S.Exists, S.InList)
    if not any(isinstance(n, dep) for n in _local_nodes(v)) and not _volatile(v): return "constant"
    return "dimension" if isinstance(v, (S.ColumnRef, S.SemanticRef)) else "row_calculation"
```
A `SemanticRef` needs the catalog to tell a measure from a dimension. Add `item_kind(item, block, catalog=None)`.

**S2-06 `join_keys` and `output_columns` give wrong answers on common shapes (major)**
- `a JOIN b USING (id)` gives `[]`.
- `ON a.k <=> b.k` (Spark null-safe keys) gives `[]`.
- Inside `EXISTS (SELECT 1 FROM u WHERE u.k = t.k)`, the correlation is reported as a join key, although `t` is outside the block.
- `orders.x = public.orders.y` is reported as a key between two relations, though both name the same table.
- `output_columns` returns the left arm's columns for `UNION BY NAME` (`[a]`, should be `[a, b]`).
- For CORRESPONDING it returns `['*']` (should be `['a']`).
- For `SELECT AS STRUCT` it returns two columns (should be one).
- `ExpressionItem(Star)` gives `[None]`.
- For a struct path `s.f` it gives `None`; engines name the column `f`.
```python
for j in _joined_tables(block):
    for c in j.using:
        out.append(ImplicitJoinKey(_side_name(j.left), c, _side_name(j.right), c, "using"))
ok_ops = {S.ComparisonOp.eq, S.ComparisonOp.null_safe_eq}
in_scope = scope_names(block)  # both qualifiers must be in this block's scope
```
Also add a `null_safe: bool` field to `ImplicitJoinKey`.

**S2-07 USING / NATURAL merged column still missing (major, S11 residual)**
In `SELECT id FROM a FULL JOIN b USING (id)`, the unqualified `id` is `COALESCE(a.id, b.id)`. `ColumnRef.resolved` can point only at a `Field` of `a` or of `b`, and nothing derives the merged column.
```python
@dataclass(frozen=True)
class MergedColumn:  # analysis.py, derived (D-DERIVED)
    name: str
    sides: tuple[str, str]
    coalesced: bool  # True for FULL joins

def merged_columns(j: S.JoinedTable, catalog=None) -> list[MergedColumn]: ...
```
`ColumnRef.resolved` may then name `"<join path>.using.id"`.

**S2-08 Eight double encodings (major, breaks "exactly one form")**

All of these validate (`probe_structure.py` E1–E7 and X07):

| SQL | Encoding 1 | Encoding 2 | Keep |
|---|---|---|---|
| `a <=> b` / `IS NOT DISTINCT FROM` | `Comparison(null_safe_eq)` | `Not(IsPredicate(distinct_from))` | the IsPredicate form; drop the op |
| `FROM (VALUES ...) v` | `ValuesRef` | `DerivedTable(ValuesQuery)` | DerivedTable; drop ValuesRef |
| `UNNEST(arr)` / `explode(x)` | `UnnestRef` | `TableFunctionRef(unnest)` | see Q4 |
| `j->'a'` | `Arithmetic(json_get)` | `PathAccess(json_path)` | PathAccess; see S2-11 |
| `TRUE`, `CURRENT_DATE` | `Literal_` / `FunctionCall` | `Keyword` | validator: Keyword never holds TRUE, FALSE, NULL or a niladic function |
| `count(x)` | `AggregateCall` | `FunctionCall` | validator against the registry |
| `SELECT *` | `StarItem` | `ExpressionItem(Star)` | forbid `Star` as `ExpressionItem.value` |
| `GROUPING SETS (a, (a))` | `GroupingExpr` | 1-column `ExpressionSet` | `ExpressionSet` needs 2+ values |

Two more:
- `JoinMatch.range` versus `equality` for the same `ON x BETWEEN s AND e`. This is a stored derived fact (S2-23).
- ARRAY JOIN / LATERAL VIEW OUTER: `UnnestRef(outer=True)` versus `JoinedTable(left, ..., UnnestRef, ON TRUE)`. Likewise OUTER APPLY with `condition=None` or `Literal_(True)`.

Fix: add `analysis.check_canonical(node) -> list[Finding]` (rules C01…C10) and remove the redundant members.

**S2-09 Oracle `(+)` marker sits on the wrong object (major)**
```sql
SELECT * FROM a, b WHERE a.id = b.id(+)
```
Under D-COMMA there is no `JoinedTable`, so `JoinedTable.outer_marker` is unreachable. The marker belongs to the column in WHERE, and dropping it turns an outer join into an inner join.
```python
class ColumnRef(ModelElement):
    ...
    outer_join_marker: bool = Field(default=False, description="Oracle (+): this side is the optional side")
# Remove JoinedTable.outer_marker. join_keys reports origin="where_outer".
```

**S2-10 Wrong link targets and a kind clash (major)**
- `FunctionCall.function` has x-link target `ScalarFunction`. It is used for `ROW_NUMBER` (a WindowFunction) and inside `TableFunctionRef.call` (a TableFunction), so nothing ever references `WindowFunction` or `TableFunction`.
- `TableFunctionRef.kind == TableFunction.kind == "table_function"`. A loader that dispatches on `kind` across modules can't tell them apart.
- `aggregate_function("rank")` returns None, because the hypothetical aggregate is registered as `rank_hypothetical` and the lookup ignores `dialect_names`.
```python
class FunctionCall(ModelElement):
    function: Ref | None = link("Routine", inverse="called_by")   # Scalar, Window or Table function
class TableFunctionRef(ModelElement):
    kind: Literal["table_function_ref"] = "table_function_ref"

def aggregate_function(name, extra=None, dialect=None):
    reg = {**BUILTIN_AGGREGATES, **(extra or {})}
    return reg.get(name) or next((f for f in reg.values() if name in f.dialect_names.values()), None)
```

**S2-11 JSON paths: `->>` lost, syntax mixed per step, no slices (major)**
- `j->'a'->>'b'` as `PathAccess(syntax="json_path")`, the docstring's own example, can't mark that the last step returns text.
- `v:a.b[0]` mixes colon, dot and bracket steps under one `syntax` tag.
- `arr[2:3]` has no slot.
- `arr[SAFE_OFFSET(0)]` and `[ORDINAL(1)]` need fake function calls.
```python
class PathStep(ModelElement):
    field: str | None = None
    index: Expression | None = None
    slice_start: Expression | None = None
    slice_end: Expression | None = None
    wildcard: bool = False
    accessor: Literal["dot", "bracket", "colon", "arrow", "arrow_text", "hash_arrow", "hash_arrow_text"] = "dot"
    base: Literal[0, 1] | None = None   # OFFSET vs ORDINAL
    safe: bool = False                   # SAFE_OFFSET, ?.
# Drop PathAccess.syntax and ArithmeticOp.json_get / json_get_text.
```

**S2-12 MERGE and INSERT pieces common in dbt and Spark (major)**
```sql
MERGE ... WHEN MATCHED THEN UPDATE SET * WHEN NOT MATCHED THEN INSERT *;   -- Databricks, dbt default
INSERT OVERWRITE TABLE t PARTITION (dt='2024-01-01') SELECT ...;           -- Spark / Hive
INSERT INTO t BY NAME SELECT ...;                                          -- DuckDB, Spark
```
Why they fail:
- In MERGE, empty `assignments` means "nothing", not `*`.
- INSERT has no partition spec and no BY NAME.
- `MergeClause(matched=True, by_source=True)` and `matched=True, action=insert` both validate.
- ON CONFLICT reuses `MergeClause` with a meaningless `matched`, and can't tell `ON CONSTRAINT name` from a column list.
- MERGE has no RETURNING (PostgreSQL 17) and no OUTPUT (T-SQL).
```python
class MergeMatch(str, Enum):
    matched = "matched"
    not_matched_by_target = "not_matched_by_target"
    not_matched_by_source = "not_matched_by_source"

class MergeClause(ModelElement):
    match: MergeMatch
    all_columns: bool = Field(default=False, description="UPDATE SET * / INSERT *")
    ...  # validator: insert only with not_matched_by_target

class ConflictTarget(ModelElement):
    columns: tuple[Expression, ...] = ()
    constraint: str | None = None
    where: Expression | None = None

class InsertStatement(ModelElement):
    partition: tuple[Assignment, ...] = ()   # dt='x'; a dynamic partition has value=None
    by_name: bool = False
    conflict: ConflictTarget | None = None   # plus on_conflict: nothing|update, its assignments and WHERE
# MergeStatement.returning: tuple[SelectItem, ...] = ()
```

**S2-13 CTE bodies other than queries (major, S16 residual)**
- `WITH d AS (DELETE FROM t ... RETURNING *) SELECT count(*) FROM d` (PostgreSQL) is rejected.
- `WITH 10 AS n SELECT n` (ClickHouse scalar WITH) is rejected.
```python
class CommonTableExpression(ModelElement):
    query: QueryExpression | DmlStatement   # Insert/Update/Delete/Merge with returning
class WithClause(ModelElement):
    bindings: tuple[NamedArgument, ...] = Field(default=(), description="ClickHouse WITH expr AS name")
```

**S2-14 CREATE loses constraints and generated columns (major)**
`CREATE TABLE x (id INT PRIMARY KEY, net NUMERIC GENERATED ALWAYS AS (amt*0.9) STORED)` loses the key, the check and the generated expression. `physical.Column` already has `generated`, and `StoredRelationBase` has `keys` and `checks`. `CreateKind.temporary_table` makes `CREATE TEMPORARY VIEW` impossible, and Snowflake `CLONE` (which matters for lineage) is only text.
```python
class CreateStatement(ModelElement):
    columns: tuple[physical.Column, ...] = ()
    keys: tuple[physical.KeyConstraint, ...] = ()
    checks: tuple[physical.CheckConstraint, ...] = ()
    temporary: bool = False
    transient: bool = False
    clone_of: TableRef | None = None
    # CreateKind: table | view | materialized_view | external_table  (temporary removed)
```
`physical.py` already imports from `sql.py`, so the column class may need to move to `core`.

**S2-15 JSON_TABLE columns (major)**
`COLUMNS (rn FOR ORDINALITY, id INT PATH '$.id' NULL ON ERROR, NESTED PATH '$.tags[*]' COLUMNS (...))` loses ordinality, ON EMPTY / ON ERROR, EXISTS, FORMAT JSON and nesting. `ColumnDefinition` is also shared with DDL, so the two uses pull it in different directions.
```python
class JsonTableColumn(ModelElement):
    name: str | None = None
    data_type: DataType | None = None
    path: str | None = None
    ordinality: bool = False
    exists: bool = False
    on_empty: Expression | Literal["null", "error"] | None = None   # and on_error
    nested_path: str | None = None
    nested: tuple["JsonTableColumn", ...] = ()
```

**S2-16 Generators: LATERAL VIEW OUTER and UDTF partitioning (major)**
- `LATERAL VIEW OUTER posexplode(arr) e AS pos, v` (Spark): `TableFunctionRef` has no `outer`, and `UnnestRef` has `outer` but no generator name. One of the two facts is lost.
- `TABLE(my_udtf(t.x) OVER (PARTITION BY t.g ORDER BY t.d))` (Snowflake) and ISO `TABLE(t) PARTITION BY k` lose the partitioning.
- `ML.PREDICT(MODEL m, TABLE t)` has no MODEL argument.
```python
class TableFunctionRef(ModelElement):
    ...
    outer: bool = False
    ordinality: Literal["none", "ordinality", "offset"] = "none"
    ordinality_alias: str | None = None
    partition_by: tuple[Expression, ...] = ()
    order_by: tuple[SortKey, ...] = ()
```
See Q4 for merging `UnnestRef` into this class.

**S2-17 Output naming for set operations is wrong (major)**
`output_columns` ignores `matching` (see S2-06). dbt's `union_relations` and DuckDB/BigQuery `BY NAME` are common, so lineage built on this is wrong.
```python
if q.matching == S.ColumnMatching.by_name:
    l, r = output_columns(q.left), output_columns(q.right)
    return l + [c for c in r if c not in l] if q.outer else [c for c in l if c in r]
if q.matching == S.ColumnMatching.corresponding:
    return list(q.corresponding_columns) or [c for c in output_columns(q.left) if c in output_columns(q.right)]
```

### Minor

**S2-18 `is_correlated` misses common cases (minor).** It misses unqualified outer columns (`WHERE u.k = t_k`). It also misses a reference to outer `t` when a deeper block re-uses the alias `t`, because inner scopes are pooled. Fix: walk scope by scope and use `ColumnRef.resolved` when it is bound (open question in DECISIONS.md, see Q1).

**S2-19 `is_aggregating` edge cases (minor).**
- `SELECT (SELECT sum(t.x) FROM u) FROM t`: by ISO 6.9 the aggregate belongs to the outer query. The function returns False.
- An aggregate used only in a `WINDOW` clause's ORDER BY is ignored.

**S2-20 Slots accept illegal SQL (minor).** All of these validate (`probe_structure.py` F01–F13):
- IN with both a list and a subquery, or with neither
- unary minus with two operands
- `WHERE 2` as an `OrdinalRef`
- a nameless entry in the WINDOW clause
- CURRENT ROW with an offset
- `IS DISTINCT FROM` with no second operand
- `distinct_on` while `distinct=False`
- LEFT JOIN with no ON or USING
- NATURAL + USING + ON together
- VALUES rows of different widths
- SEARCH on a non-recursive WITH

Fix: `model_validator(mode="after")` on InList, Arithmetic (an arity table), FrameBound, IsPredicate, JoinedTable, ValuesQuery and WithClause. Have `distinct_on` imply `distinct`.

**S2-21 Q06 is too weak, and boolean operators are filed under Arithmetic (minor).** `WHERE a + 1` passes Q06. `@>`, `<@` and OVERLAPS are boolean but sit in `Arithmetic`, which `PREDICATE_KINDS` excludes. Fix: move them to `ComparisonOp`, or add `ARITH_BOOLEAN = {contains, contained_by, overlaps}`, and make Q06 flag arithmetic results.

**S2-22 A parenthesized join has no alias (minor).** `(a JOIN b USING (id)) AS j` is rejected. Add `alias: TableAlias | None` to `JoinedTable`.

**S2-23 ASOF and JoinMatch (minor).**
- Snowflake MATCH_CONDITION and ON must be ANDed into one slot.
- `match="range"` is derived from the ON predicate, which breaks D-DERIVED.
- `equality` is a misleading label for theta joins.
- Fix: `match_condition: Expression | None` on `JoinedTable`, and `JoinMatch = {standard, asof}`.

**S2-24 ClickHouse and MySQL grouping and limits (minor).**
- `LIMIT 2 BY user_id LIMIT 10` needs two counts: add `RowLimit.by_count`, `by_offset` and `by`.
- `with_totals` stands for both MySQL `WITH ROLLUP` and ClickHouse `WITH TOTALS`: use `modifier: Literal["rollup", "cube", "totals"]`.
- `SAMPLE 0.1 OFFSET 0.5` needs `TableSample.offset`.
- The parametric aggregate `quantiles(0.5, 0.9)(x)` needs `AggregateCall.parameters`.

**S2-25 Types and units (minor).**
- `TimeUnit` lacks nanosecond, epoch, isoweek, dow, doy, decade, century and BigQuery's `WEEK(MONDAY)`.
- `TypeFamily` lacks geometry, vector, range, enum, xml and user_defined.
- `DataType` lacks interval fields (`DAY TO SECOND(3)`) and collation.
- `ArrayConstructor` and `StructConstructor` lack a declared type (`ARRAY<INT64>[...]`, `STRUCT<a INT64>(...)`).
- `Lambda` parameters can't be typed.
- DuckDB list comprehensions have no node.

**S2-26 Aggregate modifiers (minor).** Missing:
- BigQuery `ARRAY_AGG(... LIMIT n)` and `ANY_VALUE(x HAVING MAX y)`
- Oracle `LISTAGG ... ON OVERFLOW TRUNCATE ... WITH COUNT`

Add `limit: Expression | None`, `having_extreme: tuple[Literal["max", "min"], Expression] | None` and `overflow: str | None` to `AggregateCall`.

**S2-27 CONNECT BY leftovers (minor).**
- LEVEL, CONNECT_BY_ISLEAF, CONNECT_BY_ISCYCLE and ROWNUM become `ColumnRef`s that a binder will try to bind to a Field: add `PseudoColumn(kind="pseudo_column", name)`.
- `filters()` omits START WITH: add stage `"start"`.

**S2-28 Smaller losses (minor).**
- PIVOT: `IN (ANY ORDER BY m)`, and an explicit `ANY` or `IN (subquery)`. Use `values_mode: Literal["list", "any", "subquery"]` and `any_order_by`.
- UNPIVOT: Oracle multi-column `FOR (n1, n2)` needs `name_columns: tuple[str, ...]`.
- DuckDB `UNPIVOT ... ON COLUMNS(*)` sources.
- MATCH_RECOGNIZE: FINAL / RUNNING per measure.
- Star patterns: `like_pattern` can't tell regex from ILIKE. Add `pattern_kind`.
- Set operations: BigQuery `LEFT` vs `FULL` with `outer`, `BY NAME ON (cols)` and `STRICT`. Use `outer: Literal["left", "full"] | None` and `strict: bool`.
- Parameters: `:a`, `@b` and `$c` all map to `named` and the prefix is lost; `%(d)s` and `${e}` have no style. Add `prefix: str | None`, plus `pyformat` and `substitution` styles.
- UNNEST WITH OFFSET without AS needs an invented alias (S2-16 fixes this).
- `Assignment.column` can't tell a path (`SET s.f = 1`) from a column list (`SET (a, b) = (SELECT ...)`). Use `columns: tuple[tuple[str, ...], ...]`.
- Multi-table UPDATE/DELETE (MySQL) and Snowflake `INSERT ALL WHEN ...` don't fit.
- DuckDB `FROM t` (meaning SELECT *) and PostgreSQL `SELECT FROM t` (zero columns) both become `select=()`. Add `select_star_implied: bool`.

**S2-29 `TimeTravel.kind` is a field, not a discriminator (minor).** Every other `kind` names a class. Here it holds a `TimeTravelKind` such as `as_of_timestamp`, so a reader that goes by `kind` misreads it. Rename it `mode`. CHANGES also loses `INFORMATION => APPEND_ONLY`, and AT and END share one `point_kind`.

## 3. Design questions

**Q1. Resolution in the tree versus in a binder.**
The same SQL text can be encoded in several ways:
- `a.b.c` is either `ColumnRef(qualifier=(a, b), column=c)` or `PathAccess(ColumnRef(a.b), c)`.
- `x` in GROUP BY or ORDER BY is either `ColumnRef` or `AliasRef`.
- `level` is either a `ColumnRef` or a pseudo-column.

The parser has to guess, and its guess becomes structure. Options:
- (a) Store only names as written (`Name(parts)`) and add `resolution: column | alias | struct_path | pseudo | outer` once a binder runs.
- (b) Require binding before a document is valid.
- (c) Keep today's mixture.

**Recommendation: (a).** It keeps parsing separate from binding (as `TableRef.resolved` already does). It also lets `is_correlated`, `item_kind` and `join_keys` work from facts instead of name heuristics.

**Q2. How much surface syntax to keep.** Examples: `x::int` versus CAST, `LIMIT 5, 10`, `OVER w` versus `OVER (w)`, `TABLE(f())`, `SUBSTRING(s FROM 2)`, keyword versus comma arguments. Options:
- (a) Canonical semantics only.
- (b) A `surface` hint enum on the handful of nodes where dialects differ.
- (c) A node type per spelling.

**Recommendation: (b).** Hints never change meaning and never create a second node type.

**Q3. Where to record vendor modifiers the model doesn't type.** ON OVERFLOW, `SETTINGS max_threads=1`, `OPTION (RECOMPILE)` and query hints are dropped today, and the coverage gap counter can't see them. Options:
- (a) Add a typed slot for each one, as they come up.
- (b) Add `unmodeled: tuple[OpaqueFragment, ...]` (each with `text`, `position` and `reason`) to QueryBlock, FromItem nodes and statements, and count every fragment as a gap.

**Recommendation: (b) now, then promote frequent fragments to typed slots.** This keeps D-OPAQUE's promise for clauses as well as expressions.

**Q4. UnnestRef versus TableFunctionRef.** UNNEST, FLATTEN, explode, posexplode, json_tuple, ARRAY JOIN and generate_series are all row generators. Options:
- (a) Keep both classes, with a canonical rule for which one to use.
- (b) Merge into `TableFunctionRef`, with `outer` and an `ordinality` mode, where UNNEST is a call to a known `TableFunction`.

**Recommendation: (b).** It removes double encoding E3, it lets `TableFunction` metadata (output columns, outer support) apply to UNNEST too, and it matches ISO, where UNNEST is a table function.

**Q5. Should FROM-level VALUES survive?** Options:
- (a) Keep `ValuesRef` for brevity.
- (b) Use only `DerivedTable(ValuesQuery)`.

**Recommendation: (b).** It is one form, and it already carries the alias and column list.

## 4. Constructs that fit exactly

Correlated subqueries in SELECT, WHERE, HAVING and ON; EXISTS, NOT EXISTS, IN and NOT IN; LATERAL subqueries; LATERAL UNNEST WITH ORDINALITY; LATERAL generate_series; CROSS APPLY; recursive CTEs with SEARCH and CYCLE; mutually recursive CTEs; nested parenthesized joins; NATURAL joins; LEFT SEMI and ANTI joins; DuckDB ASOF LEFT; ClickHouse ANY joins; POSITIONAL JOIN; mixed and nested ROLLUP, CUBE and GROUPING SETS with GROUPING and GROUPING_ID; FILTER on plain and window aggregates; ordered-set and hypothetical-set aggregates; ROWS, RANGE and GROUPS frames with interval offsets and EXCLUDE; named and inherited windows; windows over aggregates; QUALIFY; DISTINCT ON; static PIVOT with several aggregates; time travel AS OF; TABLESAMPLE with REPEATABLE; VALUES with ORDER BY and LIMIT; set operations with ORDER BY and LIMIT; CORRESPONDING BY; ORDER BY ordinal, alias and expression; TOP PERCENT WITH TIES with a parameter; OFFSET and FETCH WITH TIES; simple and searched CASE; casts and TRY_CAST; typed literals; YEAR TO MONTH intervals; AT TIME ZONE; COLLATE; Snowflake FLATTEN with named arguments; star EXCLUDE, RENAME and REPLACE; MERGE with four clauses including BY SOURCE; CTAS; UPDATE ... FROM; DELETE ... USING ... RETURNING; PREWHERE and FINAL; SELECT AS STRUCT; FOR UPDATE SKIP LOCKED.
