# CAM v2 tester report (round 2)

`parse_sql.py` (in `/root/rounds/r2/tester/`) maps sqlglot 30.x trees onto the CAM classes, one Visitor method per node family, so every object is validated. Where SQL has no faithful home it records `Misfit(code, how, detail, snippet)`. `how` is opaque (OpaqueExpression), dropped, approximated, or statement (the whole statement became `OtherStatement("unmappable:<code>")`). One misfit makes an item **not clean**. Also there: `run_corpus.py` (harness), `render_sql.py` (CAM back to SQL), 124 analytics probes (`probes.json`), per-item `results_*.json` and `summary.json`.

## 1. Coverage

| source | items | sqlglot parsed | clean | with misfits | validation errors | out of scope* |
|---|---|---|---|---|---|---|
| classical | 3509 | 3509 | 3509 | 0 | 0 | 0 |
| spider | 322 | 322 | 322 | 0 | 0 | 0 |
| bird_sqlite | 500 | 493 | 492 | 1 | 0 | 0 |
| bird_mysql | 500 | 491 | 490 | 1 | 0 | 0 |
| bird_postgresql | 500 | 483 | 482 | 1 | 0 | 0 |
| metricflow | 146 | 146 | 146 | 0 | 0 | 0 |
| tpch | 22 | 22 | 20 | 2 | 0 | 0 |
| tpcds | 99 | 99 | 96 | 3 | 0 | 0 |
| **corpus total** | **5598** | **5565** | **5557 (99.9 % of parsed)** | **8** | **0** | 0 |
| stress_identity | 980 | 980 | 713 | 108 | 0 | 159 |
| stress_pretty | 25 | 25 | 20 | 2 | 0 | 3 |
| **stress total** | **1005** | **1005** | **733 (87.0 % of in-scope)** | **110** | **0** | 162 |
| probes | 124 | 123 | 95 (79.8 % of in-scope) | 24 | 0 | 3 (+1 sqlglot Command) |

\*Out of scope means a statement the model leaves out by design (D-STMT): ALTER 40, DROP 20, CREATE FUNCTION 13, PRAGMA 12, CREATE INDEX 9, CACHE 9, USE 7, SET/GRANT/REVOKE/LOAD 6 each, and so on.

- **Validation errors:** 0 across 6,727 items. All those seen during development were parser bugs (wrong field shapes), none model bugs.
- **Round trip** (`model_dump(mode="json", by_alias=True, exclude_defaults=True)` then `model_validate`): **0 mismatches** over all clean objects.
- **sqlglot failures:** all 33 corpus failures are broken or truncated BIRD SQL.
- **Caveat:** the corpus hardly uses advanced constructs (no IGNORE NULLS, PIVOT, QUALIFY). 99.9 % shows a sound core, not completeness; the stress set and probes show the gaps.

## 2. Misfits found by the parser (ranked by number of items)

Each count is the number of items across all three sources that have the misfit.

### T01: DDL column and table constraints, indexes, TEMPORARY VIEW (43 items, minor)
- `identity_545` `CREATE TABLE foo (id INT PRIMARY KEY ASC)`
- `identity_580` `CREATE TABLE z (a INT, FOREIGN KEY (a) REFERENCES parent (b, c))`
- `identity_615` `CREATE OR REPLACE TEMPORARY VIEW x AS SELECT *`

Why it fails: no constraint slots anywhere; `CreateKind` lacks temporary_view and transient. Minor for analytics, though keys feed join inference.

```python
class CreateKind(str, Enum):
    ...
    temporary_view = "temporary_view"
    transient_table = "transient_table"     # Snowflake

class Constraint(ModelElement):
    kind: Literal["primary_key", "unique", "foreign_key", "check", "not_null"]
    columns: tuple[str, ...] = ()
    references: TableRef | None = None
    referenced_columns: tuple[str, ...] = ()
    check: Expression | None = None
    name: str | None = None

class ColumnDefinition(ModelElement):
    ...
    constraints: tuple[Constraint, ...] = ()
    comment: str | None = None

class CreateStatement(ModelElement):
    ...
    constraints: tuple[Constraint, ...] = Field(default=(), description="Table-level constraints.")
```

### T02: Exact numeric literals (17 items: 8 corpus, 8 stress, 1 probe; major)
- `TPC-H_14` `100.00 * sum(...)`
- `TPC-DS_48` `ss_sales_price BETWEEN 100.00 AND 150.00`

Why it fails: `Literal_.value` is `str | int | float`. A float loses the scale of `100.00`, which is DECIMAL(5,2) in DuckDB and Postgres, and it cannot hold `1e400` or 38-digit decimals. The parser stores the text with `data_type=decimal`, but then a numeric literal looks the same as the string `'100.00'` unless you inspect `data_type`. This hits two TPC benchmarks.

```python
class Literal_(ModelElement):
    ...
    exact: str | None = Field(default=None, description="Digits of a numeric literal as written "
        "(100.00, 1e400) when value cannot hold them exactly; value then holds the nearest float.")
```

### T03: DML target extras (15 items, major)
- `identity_667` `INSERT OVERWRITE TABLE a.b PARTITION(ds = 'YYYY-MM-DD') SELECT ...` (6 items)
- `identity_708` `INSERT OVERWRITE DIRECTORY 'x' SELECT 1`
- `pretty_9` `INSERT INTO foo REPLACE WHERE cond SELECT ...`
- `probe_st_merge_star` `WHEN MATCHED THEN UPDATE SET * WHEN NOT MATCHED THEN INSERT *`
- `identity_725` `UPDATE t1 AS a, t2 AS b ... SET`

Why it fails: no partition spec, so a static partition value (a filter in Hive/Spark pipelines) is lost; `MergeClause` cannot say "all columns".

```python
class PartitionValue(ModelElement):
    column: str
    value: Expression | None = Field(default=None, description="None: dynamic partition column.")

class InsertStatement(ModelElement):
    ...
    partition: tuple[PartitionValue, ...] = ()
    replace_where: Expression | None = Field(default=None, description="Databricks REPLACE WHERE")
    if_exists: bool | None = None
    target_directory: str | None = Field(default=None, description="INSERT OVERWRITE [LOCAL] DIRECTORY")

class MergeClause(ModelElement):
    ...
    all_columns: bool = Field(default=False, description="UPDATE SET * / INSERT *")
```

### T04: Parenthesized FROM and query shapes (8 items, major)
- `identity_454` `FROM (tbl1 CROSS JOIN tbl2) AS t`: the alias is dropped. `JoinedTable` has no alias, so `t.col` references cannot be resolved.
- `identity_452` `FROM (tbl1, tbl2 JOIN tbl3 ON TRUE)`: unmappable. A comma group can only be top-level `from_items`.
- `identity_447` `((SELECT 1) AS a UNION ALL (SELECT 2) AS b)`: the alias is dropped.
- `probe_q_nested_limit` `(SELECT * FROM t ORDER BY a LIMIT 10) ORDER BY b LIMIT 5`: unmappable. A QueryBlock holds only one ORDER BY and one LIMIT, and there is no node for a query in parentheses.

```python
class JoinedTable(ModelElement):
    ...
    alias: TableAlias | None = Field(default=None, description="(a JOIN b) AS j")

class FromGroup(ModelElement):
    """(a, b JOIN c): comma siblings inside parentheses."""
    kind: Literal["from_group"] = "from_group"
    items: tuple["FromItem", ...] = Field(min_length=2)
    alias: TableAlias | None = None

class ParenthesizedQuery(ModelElement):
    """(q ORDER BY .. LIMIT ..) ORDER BY .. LIMIT ..: outer modifiers over a closed query."""
    kind: Literal["parenthesized_query"] = "parenthesized_query"
    query: "QueryExpression"
    order_by: tuple[SortKey, ...] = ()
    limit: RowLimit | None = None
```

### T05: Dialect clauses on a SELECT (8 items, major; SELECT INTO is critical)
- `probe_q_select_into` `SELECT * INTO new_table FROM t`
- `identity_810` `... HAVING b SORT BY s ORDER BY c`
- `probe_q_distribute_sort` `DISTRIBUTE BY k SORT BY v`
- `probe_q_prewhere_final` `... SETTINGS max_threads = 4`
- `probe_q_for_json` `FOR JSON PATH`
- `identity_847` `SELECT /*+ SOME_HINT(foo) */ 1`
- `identity_881` `a STRAIGHT_JOIN b`

Why it fails: no slots. Dropping INTO turns a write into a read; SORT BY is per reducer, not ORDER BY; FOR JSON changes the result shape.

```python
class SelectStatement(ModelElement):
    ...
    into: TableRef | None = Field(default=None, description="SELECT ... INTO t: creates t")

class QueryBlock(ModelElement):
    ...
    distribute_by: tuple[Expression, ...] = ()
    sort_by: tuple[SortKey, ...] = Field(default=(), description="Hive SORT BY: per reducer, not global")
    cluster_by: tuple[Expression, ...] = ()
    hints: tuple[str, ...] = Field(default=(), description="Optimizer hints as written")
    settings: dict[str, str] = Field(default_factory=dict, description="ClickHouse SETTINGS")
    output_format: str | None = Field(default=None, description="FOR JSON PATH, FOR XML RAW, FORMAT JSONEachRow")

class JoinedTable(ModelElement):
    ...
    hint: Literal["straight", "loop", "hash", "merge"] | None = None
```

### T06: Array slices and index base (7 items, major)
- `identity_54` `x[1:]`, emitted as opaque
- `probe_expr_bracket_offset` `arr[OFFSET(0)], arr[SAFE_ORDINAL(1)]`, where the base is dropped

Why it fails: `PathStep` has one index with no base, so `arr[OFFSET(0)]` and `arr[ORDINAL(1)]` look the same while each picks a different element. A SAFE_ index returns NULL where a plain one errors.

```python
class PathStep(ModelElement):
    field: str | None = None
    index: "Expression | None" = None
    index_base: Literal[0, 1] | None = Field(default=None, description="OFFSET=0, ORDINAL=1; None = dialect default")
    safe: bool = Field(default=False, description="SAFE_OFFSET/SAFE_ORDINAL, TRY: NULL instead of error")
    slice: bool = Field(default=False, description="arr[start:stop:step]; index is start")
    stop: "Expression | None" = None
    step: "Expression | None" = None
    wildcard: bool = False
```

### T07: Data types and time units (6 items, major)
- `identity_399` `CAST(a AS MAP<INT, INT>)`: the DataType docstring says "key and value for maps", but there is **no `value` field**. The parser puts the value type in `element`.
- `identity_792` `STRUCT<INT, DOUBLE>`: `StructMember.name` is required.
- `probe_expr_interval_ns` `INTERVAL 1 DECADE`: TimeUnit has no decade or nanosecond.
- `identity_158` `INTERVAL DAYS` as a type.

```python
class DataType(ModelElement):
    ...
    value: DataType | None = Field(default=None, description="Map value type.")

class StructMember(ModelElement):
    name: str | None = None          # BigQuery/Hive allow unnamed members

class TimeUnit(str, Enum):
    nanosecond = "nanosecond"
    ...
    decade = "decade"
    century = "century"
    millennium = "millennium"
```

### T08: IGNORE / RESPECT NULLS on window and value functions (5 items, critical)
- `probe_win_ignore_nulls` `LAST_VALUE(price IGNORE NULLS) OVER (PARTITION BY sku ORDER BY ts)`
- `probe_win_lag_ignore_nulls` `LAG(x) IGNORE NULLS OVER (...)`
- `identity_374`

Why it fails: only `AggregateCall` has `null_treatment`; LAG/LEAD/FIRST_VALUE/LAST_VALUE/NTH_VALUE are FunctionCalls, so the window call goes opaque. Gap-filling with LAST_VALUE IGNORE NULLS is everyday analytics.

```python
class FunctionCall(ModelElement):
    ...
    null_treatment: NullTreatment | None = Field(default=None,
        description="IGNORE|RESPECT NULLS, written inside or after the parentheses (LAG, FIRST_VALUE, ...).")
```

### T09: TABLESAMPLE BUCKET and unspecified unit (5 items, minor)
- `identity_346` `TABLESAMPLE (BUCKET 1 OUT OF 5 ON col)`: `unit="bucket"` exists, but there is nowhere to put the "OUT OF 5" and "ON col" parts.
- `identity_351`: a bare size has no unit and is held as percent.

```python
class TableSample(ModelElement):
    ...
    unit: Literal["percent", "rows", "fraction", "bucket"] | None = "percent"   # None: dialect default
    bucket_total: Expression | None = Field(default=None, description="BUCKET x OUT OF y")
    bucket_on: Expression | None = None
```

### T10: Window shapes outside function calls (5 items, minor)
- `probe_keep_dense_rank` `MAX(salary) KEEP (DENSE_RANK FIRST ORDER BY hire_date)` (Oracle)
- `identity_184` `CASE ... END OVER (...)`
- `identity_515` `PARTITION BY EXCLUDING a`

Only KEEP is worth modeling.

```python
class KeepClause(ModelElement):
    first: bool = True                      # DENSE_RANK FIRST | LAST
    order_by: tuple[SortKey, ...] = Field(min_length=1)

class AggregateCall(ModelElement):
    ...
    keep: KeepClause | None = None
```

### T11: Column aliases without a table name (3 items, minor)
- `probe_from_unnest_offset` `UNNEST(t.events) AS e WITH OFFSET AS o`
- `identity_533` `LATERAL VIEW EXPLODE(scores) AS score`
- ClickHouse `ARRAY JOIN tags AS tag`

Why it fails: `TableAlias.name` is required, so the parser writes `''`.

```python
class TableAlias(ModelElement):
    name: str | None = None
    columns: tuple[str, ...] = ()
```

### T12: Join conditions that do not fit (2 items, major)
- `probe_from_asof_match` Snowflake `ASOF JOIN q MATCH_CONDITION (t.ts >= q.ts) ON t.sym = q.sym`: `condition` holds only one of the two, so the equality key is lost.
- `probe_from_outer_marker` `WHERE a.id = b.aid(+)`: `outer_marker` exists only on JoinedTable, so with comma joins dropping the marker turns an outer join into an inner one.

```python
class JoinedTable(ModelElement):
    ...
    match_condition: Expression | None = Field(default=None, description="ASOF MATCH_CONDITION; condition keeps ON.")

class ColumnRef(ModelElement):
    ...
    outer_join_marker: bool = Field(default=False, description="Oracle col(+) in WHERE")
```

### T13: Single-item misfits (minor)

| code | example | fix |
|---|---|---|
| `pattern.regex_ilike` | `name ~* 'b$'` | `PatternOp.regex_ilike`, or `PatternMatch.case_insensitive: bool` |
| `group.with_totals` | ClickHouse `WITH TOTALS` | Fix the docstring: MySQL `WITH ROLLUP` maps to `Rollup` (the parser does this), so `with_totals` means ClickHouse only |
| `from.rows_from` | `ROWS FROM (f(), g()) AS t(a, b)` | `TableFunctionRef.calls: tuple[FunctionCall, ...]` |
| `is.test` | `c IS ?` | none needed (a sqlglot oddity) |
| `pivot.aggregate` | `PIVOT(SOMEAGG(x, y, z) FOR ...)`, DuckDB `IN (ANY ORDER BY m)` | `PivotAggregate.call: AggregateCall \| FunctionCall`; `PivotRef.any_values: tuple[SortKey, ...]` |
| `expr.unhandled` | `RETURNING VARBINARY FORMAT JSON` | `FunctionCall.returning: DataType \| None` |

## 3. Silent losses: found by rendering or inspection, not flagged as misfits

`render_sql.py` rebuilds a sqlglot tree from CAM and diffs it with the original after normalization. Corpus: **0 diffs** on 5,557 clean items. Stress: 129 diff items; probes: 44. About 75 % are renderer limitations (CREATE properties 45, lateral/unnest/sample/time travel 19, joins 13, pivot 8, MERGE/INSERT 6) or sqlglot equivalences. The rest are real losses that validation cannot see:

- **T14 Lambda parameters are ColumnRefs (7 items, major).** In `TRANSFORM(arr, x -> x + 1)` the body's `x` is `ColumnRef("x")`, which cannot be told apart from a column named x. Binders will resolve it against the FROM tables. Examples: `identity_161`, `probe_expr_lambda`.
  ```python
  class LambdaParamRef(ModelElement):
      kind: Literal["lambda_param"] = "lambda_param"
      name: str
  ```
- **T15 Two spellings of one meaning (major; breaks D-NOT and instance comparison).** `IS NOT DISTINCT FROM` is `Comparison(null_safe_eq)` or `Not(IsPredicate(distinct_from))`; `doc->'a'` is `Arithmetic(json_get)` or `PathAccess`; `Arithmetic(overlaps)` covers period `OVERLAPS` and array `&&` (`identity_816`); `@>` (array vs JSONB) sits in Arithmetic, documented as not a truth value. Proposal: keep only `IsPredicate(distinct_from)`; route `->`/`->>` to PathAccess (`as_text: bool`); add `ContainmentPredicate(op: Literal["contains", "contained_by", "array_overlaps", "period_overlaps"])`.
- **T16 Identifier quoting and case are not kept (major for Postgres and Snowflake).** `"Foo"` and `foo` are different columns in those dialects. See `identity_467`. Proposal: `ColumnRef.quoted: bool = False` and `TableRef.quoted_path: tuple[bool, ...] = ()`.
- **T17 Parameter prefix is lost (minor).** `@x`, `:x` and `$x` are all `style=named`. See `identity_202` and `probe_expr_tsql_params`. Proposal: `Parameter.prefix: str | None = None`.
- **T18 Keyword clauses on calls (minor).** `GROUP_CONCAT(... SEPARATOR '; ')` is held as an extra argument, and `LISTAGG ... ON OVERFLOW` as a Keyword argument. Proposal: `AggregateCall.separator: Expression | None`. Also, `ANY (ARRAY['x%','y%'])` and `ANY ('x%','y%')` become the same `PatternMatch` (`probe_expr_like_escape_any`), and `Star.except_columns: tuple[str, ...]` cannot hold a qualified `t.col`.

## 4. `analysis.check_query` results

| rule | items | verdict |
|---|---|---|
| Q03 "aggregate nested inside an aggregate" | 12 | **9 false positives**: TPC-DS 12, 20, 47, 51, 53, 57, 63, 89 and 98 use `Sum(Sum(x)) OVER (...)`, which is legal because the outer sum is a window function over grouped rows. 3 true positives: `bird_*_326`, `MAX(SUM(ViewCount))`. |
| Q01 "aggregate in WHERE / GROUP BY" | 4 | **4 false positives**: `classical_2506`, `2512`, `2520` and `bird_postgresql_75`. When the WHERE root is `x IN (subquery)`, `_local_nodes` descends into that subquery because of the `current is not node` exception. |
| Q04 "ordered-set aggregate needs WITHIN GROUP" | 2 | **2 false positives**: DuckDB `MODE(x)` (`probe_agg_mode_plain`) and `PERCENTILE_CONT(x, 0.5) OVER ()` (`identity_840`). These dialects take the order argument inline. |
| Q05 set-operation widths | 1 | True positive (`pretty_4`). |

Proposed fixes in `analysis.py`:

```python
# _local_nodes: never enter an InList's subquery, even at the root
if isinstance(current, S.InList) and current.subquery is not None:
    stack.append(current.value); continue
# check_query Q03: an aggregate that is a window's function aggregates grouped rows
window_fns = {id(w.function) for w in walk(node) if isinstance(w, S.WindowCall)}
if isinstance(n, S.AggregateCall) and id(n) not in window_fns: ...
# Q04: make requires_ordering per dialect (functions.py), or skip when len(n.args) > arity
```

## 5. Parser limitations (not model problems)

- An explicit `NULLS FIRST/LAST` equal to the dialect default is dropped (same meaning).
- `TOP` vs `LIMIT`, `FETCH NEXT` vs `FIRST` and `ROWS ONLY` are lost (8 render diffs; cosmetic).
- sqlglot artifacts: SQLite double-quoted strings read as identifiers, `DATE '…'` becomes Cast, Hive `DAYS` becomes `day`, and `CREATE TABLE t AS "minvalue"` (5 items, `create.body`) is a misparse.
- Written argument order comes from regenerating the call and matching arguments by text, with canonical order as a fallback for a few typed functions. A heuristic removes synthetic wrappers such as `TsOrDsToDate`.
- Boolean flags on typed functions are unchecked, e.g. `JSON_OBJECT(... WITH UNIQUE KEYS)` (`identity_834`) is dropped silently.
- Comments are dropped. A bare top-level `expr AS name` (`bare.alias`, 6 items) keeps only the expression.
- REPLACE INTO (sqlglot Command) and `JOIN ... USING (...) AS j` (a sqlglot failure) are out of reach.
- SEARCH/CYCLE goes on the last CTE, because sqlglot hangs it on WITH.
- The renderer skips PIVOT, MATCH_RECOGNIZE, CREATE properties, MERGE WHEN details, unnest offset, time travel, locks and hints, so the render check is blind there.

## 6. Priorities

T08, T15, T14, T02, T04 (plus an opaque FromItem and an opaque QueryExpression: today any unknown FROM or query form turns a whole statement into OtherStatement), T05, T06, T07, then the Q01/Q03/Q04 fixes.
