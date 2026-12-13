# Critic report, round 3: the SQL layer of CAM v3

**Method.** Everything is in `/root/rounds/r3/critic_sql/`. The corpora were read as JSON and parsed as text. Nothing was executed.

| Script | What it does |
|---|---|
| `run_corpus.py` | Coverage run over both corpora |
| `render_v3.py` + `roundtrip.py` | A new CAM → SQL renderer, plus a sqlglot tree diff of the source against the re-parsed rendering |
| `reprobe_r2.py` | The 101 round-2 construct probes, re-parsed by the v3 parser |
| `probes_fixed.py` | 29 probes of findings marked fixed |
| `probes_new.py` | 106 new edge cases |
| `probe_analysis.py` | 69 checks of `analysis.py` |
| `scan_silent.py` | Corpus scan for silent rewrites |

Outputs are in the matching `out_*.txt` and `*.json` files. Rerun any of them with `python3 -I <script>`.

**Headline.** Coverage numbers are unchanged from FIXER's, and the corpus round trip is clean. The model is broad. The parser is where the remaining problems are:
- **Silent wrong meanings on "clean" parses.** OUTER APPLY, phantom WITH ORDINALITY, ClickHouse parametric aggregates, `SAFE.` calls, jsonb operators, FLATTEN, Snowflake paths.
- **About 20 places where the model has a slot and the parser doesn't fill it.**
- **J1 double encodings the validators still accept.**
- **`analysis.py`:** 20 wrong answers in 69 checks. The main gaps are the missing "column not in GROUP BY" rule and the lack of identifier case folding.

## 1. Coverage

| Set | Items | Clean | Misfit | Out of scope (OtherStatement) | sqlglot failed | Crash | Clean / in-scope parsed |
|---|---|---|---|---|---|---|---|
| corpus.json | 5,598 | 5,565 | 0 | 0 | 33 (BIRD: pg 17, mysql 9, sqlite 7) | 0 | 100% |
| stress.json | 1,005 | 797 | 46 | 162 | 0 | 0 | 94.5% (797/843) |

Round-trip dump → validate → equal: 0 failures.

`check_query` on every tree gives no crashes and 9 findings:
- 3 × Q03 on `MAX(SUM(x)) … GROUP BY` in corpus BIRD items. Correct for sqlite, mysql and pg (Oracle would accept it; see S3-10).
- 1 × Q05 on stress `pretty_4`. Correct: the UNION arms really differ in width.
- 5 × Q07 on `RANK() OVER (ORDER BY 1)`. **False positives**, caused by S3-08.

**The 46 stress misfits by cause:**

| Cause | Items | Codes (items) |
|---|---|---|
| **Parser gap** (the model has the slot) | 9 | `stmt.target_not_table` 3 (INSERT OVERWRITE [LOCAL] DIRECTORY → `DirectoryTarget`); `from.nested_comma` 2 (→ `FromGroup`); `insert.where` 1 (→ `replace_where`); `join.straight` 1 (→ `JoinHint.straight`); `pivot.aggregate` 1 (unknown function in PIVOT); `ANY(x) OVER` 1 (aggregate `any`) |
| **Model gap** | 20 | Teradata column options FORMAT/TITLE/COMPRESS/UPPERCASE/CASESPECIFIC 3 (CHARACTER SET itself is a parser gap: `StringType.charset` exists); `insert.if_exists` 3; Teradata PRIMARY/UNIQUE INDEX 2; `query.parenthesized_alias` 2; PARTITION BY EXCLUDING 2; Spark multi-alias `AS (a, b)` 1; `from.paren_alias` 1; MySQL multi-table UPDATE 1; `IS ?` 1; JSON_OBJECT … RETURNING … FORMAT JSON 1; unnamed STRUCT members 1; BPCHAR without length 1; Teradata `INTERVAL DAYS` 1 |
| **Invalid SQL / sqlglot test artifacts** | 17 | `create.body` 5 (`CREATE TABLE t AS "minvalue"`); bare `expr AS alias` with no statement 5; `create.view_without_query` 2; `LEFT JOIN RIGHT` 1; scalar `IGNORE NULLS` with no OVER 1; garbage interval unit 1; `DECIMAL(1,2)` 1; `CASE … END OVER` 1 |

**Hidden gap.** The 162 out-of-scope stress items include several that are in scope (S3-14):
- DuckDB `PIVOT`/`UNPIVOT` statements
- Snowflake `INSERT ALL`
- `CREATE MATERIALIZED VIEW … WITH NO DATA`
- Databricks `SHALLOW CLONE`
- `COPY INTO`

So "94.5% of in-scope" is optimistic.

**Round trip** (renderer: `render_v3.py`; comparison: normalized sqlglot trees of the source and of the re-parsed rendering):

| Sample | Rendered | Identical | Differ | Not rendered |
|---|---|---|---|---|
| corpus, 300 random clean | 300 | 300 | 0 | 0 |
| corpus, all clean (extra) | 5,564 | 5,547 tree + 17 text | 0 | 1 (a renderer spelling, not a CAM loss) |
| stress, 100 random clean | 73 | 68 | 5 | 25 (DDL/DML the renderer skips) + 2 renderer bugs |

The 5 stress differences break down as follows:
- **2 real losses:**
  - `CROSS JOIN UNNEST(scores) AS t(score)` comes back WITH ORDINALITY (S3-02).
  - `map[ARRAY('x'), ARRAY(0)]` (one subscript with two keys) becomes two chained subscripts.
- **3 harmless:**
  - FROM parentheses dropped
  - FETCH spelled as LIMIT by my renderer
  - LATERAL VIEW rendered as CROSS JOIN LATERAL

**Losses the round trip cannot see (S3-20).** The comparison parses both sides with sqlglot, so any rewrite sqlglot makes at parse time is on both sides and compares equal. Those losses only show up when CAM is checked against the source text itself. `scan_silent.py` does a crude version of that check:
- **3,119 date-part literals** in 141 corpus items changed case (`'month'` became `'MONTH'`).
- `substr` became `substring`.
- FLATTEN became `explode`, with 6 alias columns the source never wrote.
- An explicit window frame was added to Snowflake `LAST_VALUE`.

I also read the CAM dump of every probe by hand. My diff treats `False` and `None` as equal, which is how it missed S3-01. Fix that in the harness.

## 2. Round-2 findings marked fixed: re-probe

All 101 round-2 construct probes were re-parsed (`out_reprobe_r2.txt`), plus 29 targeted probes (`out_fixed.txt`).

**Confirmed fixed in both model and parser:**
- S2-03: IGNORE NULLS on LAG/LAST_VALUE; `OVER w` versus `OVER (w)` via `by_reference`
- S2-04: exact decimals, including `1e308` and a 30-digit integer
- S2-06: `<=>` and IS NOT DISTINCT FROM give the same tree; null-safe join keys
- S2-09: `(+)`
- S2-12: MERGE with `*` / BY SOURCE / INSERT BY NAME
- S2-13: DELETE … RETURNING inside a CTE
- S2-15: JSON_TABLE in Oracle
- S2-16: LATERAL VIEW OUTER
- S2-22: `(a JOIN b USING (id)) AS j`
- S2-23: Snowflake ASOF MATCH_CONDITION
- S2-24: WITH TOTALS
- S2-28: MATCH_RECOGNIZE FINAL; LEFT UNION BY NAME; parameter prefixes; `FROM t`; `SELECT FROM t`
- S2-29

**Model fixed, parser does not use it** (so the finding is still open in practice):

| r2 id | Probe | v3 result |
|---|---|---|
| S2-11 | Snowflake `v:a.b[0]` | One `arrow` step whose index is the string `"a.b[0]"`. The colon accessor is never produced (S3-07). |
| S2-26 | `ARRAY_AGG(x IGNORE NULLS ORDER BY y LIMIT 10)`, `ANY_VALUE(n HAVING MAX amt)`, Oracle `KEEP (DENSE_RANK FIRST …)` | Opaque, although `limit`, `having_extreme` and `KeepClause` exist |
| S2-24 | ClickHouse `quantiles(0.5,0.9)(x)` | `args=[Keyword('quantiles'), 0.5, 0.9, x]`; `parameters` is unused (S3-03) |
| S2-27 | `LEVEL`, `ROWNUM`, `CONNECT_BY_ISLEAF` | Plain `ColumnRef`s; `PseudoColumn` is never produced |
| S2-28 | DuckDB `COLUMNS('a.*')` | `FunctionCall('columns')`, not `Star.pattern` |
| S2-28 | Oracle multi-column UNPIVOT | `value_columns=["(v1, v2)"]` (one string), and each group's alias is a string literal `"('x', 'y')"` |
| S2-13 | ClickHouse `WITH 10 AS n` | Misfit `cte.scalar`, so the whole statement becomes OtherStatement, though `WithBinding` exists |
| S2-02 | `@stage/path (FILE_FORMAT=>…)` | Misfit, so the statement becomes OtherStatement, though `StageRef` exists |
| S2-16 | Snowflake `TABLE(udtf(x) OVER (PARTITION BY …))`, `TABLE(GENERATOR(ROWCOUNT=>10))`, `TABLE(FLATTEN(…))` | Misfit `from.kind` on all three, so the statement becomes OtherStatement |
| S2-14 / T01 | `GENERATED ALWAYS AS (…) STORED` | Dropped, though `GeneratedColumn` exists |
| S2-12 | `ON CONFLICT (a) WHERE a > 0 DO NOTHING` | The WHERE goes opaque, though `target_where` exists |

**Regressions:**
- **J13 / E87: T-SQL `CROSS APPLY dbo.fn(t.id) f` no longer maps.** The misfit `lateral.kind` turns the whole statement into OtherStatement. In round 2 it fitted exactly when the CAM was built by hand, so the model can hold it and the v3 parser is what fails.
- **OUTER APPLY of a subquery is silently turned into CROSS APPLY** (S3-01).

## 3. Findings

Severity: **critical** means a "clean" parse with a different meaning. **Major** means a common construct is lost or wrong. **Minor** means a rare construct or surface spelling.

### Critical

**S3-01 OUTER APPLY becomes CROSS APPLY.** Parser bug.
- SQL: `SELECT * FROM t OUTER APPLY (SELECT TOP 1 * FROM u WHERE u.k = t.k) x` (tsql).
- Both APPLY forms produce `from_items=[t, DerivedTable(lateral=True)]`, so rows of `t` with no match disappear.
- Cause: `Lateral.cross_apply == False` (OUTER) is not checked.
```python
if isinstance(node, exp.Lateral) and node.args.get("cross_apply") is False:   # OUTER APPLY
    return S.JoinedTable(join_type=S.JoinType.left, left=prev, right=derived,
                         condition=S.Literal_(value=True))   # = LEFT JOIN LATERAL ... ON TRUE (one encoding)
```

**S3-02 Phantom WITH ORDINALITY on every aliased UNNEST.** Parser bug.
- SQL: `CROSS JOIN UNNEST(scores) AS t(score)` (pg, trino) gets `ordinality="ordinality"`.
- In Trino, `UNNEST(m) AS u(k, v)` over a map then reads as "v is the ordinal".
- 5 of the 8 UNNESTs in the corpora are affected, and all of them count as "clean".
- Cause: sqlglot stores `offset=False`, and the check `offset is not None` treats that as present.
```python
offset = node.args.get("offset")
if offset not in (None, False): ...
```

**S3-03 ClickHouse parametric aggregate is scrambled.** Parser bug.
- SQL: `quantiles(0.5, 0.9)(x)` becomes `AggregateCall(name="quantiles", args=(Keyword("quantiles"), 0.5, 0.9, x))`.
- Fix: map `exp.ParameterizedAgg` to `parameters=(0.5, 0.9), args=(x,)`.

**S3-04 Calls rewritten through sqlglot's canonical argument order invent arguments.** Parser bug.
- SQL: BigQuery `SAFE.PARSE_DATE('%Y%m%d', s)` becomes `FunctionCall("safe_func", [FunctionCall("parse_date", [s, '%Y%m%d', 1970])])`.
- Three things go wrong:
  - The arguments are reordered.
  - A literal 1970, which is sqlglot's default, appears.
  - `SAFE.` becomes a fake function.
- `TIMESTAMP_SUB(x, INTERVAL 1 HOUR)` likewise becomes `args=(x, Literal('1'), Keyword('HOUR'))`: the amount turns into a string and the interval disappears.
- Fixes:
  - When `_written_args` fails, keep the original argument nodes only. If arguments can't be matched to the text, emit an `OpaqueExpression`.
  - Give `FunctionCall` a `safe: bool` field (BigQuery `SAFE.`, Snowflake `TRY_*` stays a name).
  - Rebuild `IntervalLiteral` from `exp.Interval`.

**S3-05 jsonb operators become fake or wrong functions.** Parser bug.
- SQL: `j @? '$.a'` becomes `FunctionCall("j_s_o_n_b_path_exists")`, a name built from sqlglot's class name.
- SQL: `j @@ '$.b == 1'` becomes `FunctionCall("match_against", ['$.b == 1', j])`. That is MySQL MATCH … AGAINST, with the arguments reversed.
- Rule: never build a function name from a sqlglot class name. Unknown operators become `Operator(op=other, op_native="@?")`.

**S3-06 Snowflake FLATTEN becomes `explode` with invented columns.** Parser and sqlglot rewrite.
- SQL: `LATERAL FLATTEN(input => t.v:items, path => 'a') f` becomes `TableFunctionCall("explode")` with `alias.columns = SEQ, KEY, PATH, INDEX, VALUE, THIS`.
- The function's identity (path, recursive and mode arguments) is lost, and the alias columns never appear in the text.
- Fixes:
  - Take the name from the source text (as `_meta_name` already does for scalar calls).
  - Drop alias columns that the source did not write.

**S3-07 Snowflake semi-structured paths are one opaque string.** Parser gap.
- SQL: `v:a.b[0]::string` becomes `PathAccess(v, [PathStep(accessor=arrow, index=Literal("a.b[0]"))])`.
- Field lineage on VARIANT columns, the most common Snowflake pattern, is lost, and the accessor is wrong.
- Fix: split the JSONPath (`exp.JSONPath` parts) into colon, dot and bracket `PathStep`s.

### Major

**S3-08 `ORDER BY 1` inside OVER or an aggregate becomes an ordinal.** Parser bug.
- SQL: `RANK() OVER (ORDER BY 1)`, `SUM(x) OVER (PARTITION BY 1)`, `string_agg(a, ',' ORDER BY 1)`.
- All three become `OrdinalRef`, so Q07 fires: 5 false errors in stress.
- Postgres applies SQL99 rules here, so the 1 is a constant.
- Fix: map integer literals to `Literal_` inside `WindowSpec` and inside `AggregateCall.order_by`/`within_group`.

**S3-09 `check_query` has no "ungrouped column" rule.** Analysis gap.
- `SELECT a, b, SUM(x) FROM t GROUP BY a` and `SELECT a FROM t HAVING COUNT(*) > 1` both pass.
- This is the most common error in generated SQL.
- `item_kind` even calls the ungrouped `b` a `dimension`, because the final fallback returns `dimension` for any `ColumnRef`.
```python
# Q08: in an aggregating block every select/HAVING/ORDER BY column outside aggregates and
# windows must equal a grouping value (after normalize + identifier folding) or be functionally
# dependent on a grouped key (catalog: primary key). GROUP BY ALL is exempt.
```

**S3-10 Other `check_query` misfires.**
- **Q01 false positive.** `SELECT (SELECT 1 FROM u WHERE u.x = MAX(t.x)) FROM t` is legal: by ISO 6.9 the aggregate belongs to the outer query.
- **Q03 misses:**
  - `SUM(ROW_NUMBER() OVER ())`
  - `string_agg(a, ',' ORDER BY count(*))`. `contains_aggregate` skips `order_by`, `within_group` and `filter` of a windowed aggregate.
- **Q03 is dialect-blind.** Oracle allows `MAX(SUM(x)) … GROUP BY`.
- **Q05** ignores VALUES rows of different widths.
- Fix: `check_query(node, dialect=None, functions=None)`. Bind an aggregate to the block that owns all its column qualifiers.

**S3-11 No identifier case folding anywhere in `analysis`.**
- Wrong answers:
  - `join_keys` on `a JOIN b ON A.k = B.k` returns `[]`.
  - `is_correlated` with outer `t` and reference `T.k` returns False.
  - `equivalent(T.A = 1, t.a = 1)` returns False.
- The goal ("an agent searching a concept finds one governed answer") depends on name matching.
```python
def ident_key(name: str, quoted: bool, dialect: str | None) -> str:
    if quoted: return name
    return name.upper() if dialect in ("snowflake", "oracle", "db2") else name.lower()
# use in scope_names, _relation_of, is_correlated, join_keys, normalize (ColumnRef/TableRef keys)
```

**S3-12 Twenty parser gaps where the model already has the slot** (cheap; listed in §2 and below).

| Construct | Slot | Notes |
|---|---|---|
| REPLACE WHERE | `InsertStatement.replace_where` | Dropped. Databricks selective overwrite, a core data-engineering idiom. |
| GENERATED … STORED | `GeneratedColumn` | |
| ON CONFLICT … WHERE | `target_where` | |
| KEEP | `KeepClause` | |
| ARRAY_AGG LIMIT / HAVING MAX | `limit`, `having_extreme` | |
| ClickHouse scalar WITH | `WithBinding` | |
| DuckDB USING SAMPLE | `QueryBlock.sample` | Currently a "held" misfit |
| STRAIGHT_JOIN | `JoinHint` | |
| `@stage` | `StageRef` | |
| `TABLE(…)` | `TableFunctionRef` | GENERATOR is the Snowflake time spine |
| `~*` / `!~*` | `PatternOp.iregex` | The misfit text says "no PatternOp", which is wrong |
| LEVEL / ROWNUM | `PseudoColumn` | |
| `COLUMNS('re')` | `Star.pattern` | |
| DuckDB `MAP {…}` | `MapConstructor` | Parsed as `to_map(struct)` |
| INSERT OVERWRITE DIRECTORY | `DirectoryTarget` | |
| `(a, b JOIN c)` | `FromGroup` | |
| CHARACTER SET | `StringType.charset` | |
| Multi-column UNPIVOT | tuple slots | |
| CROSS / OUTER APPLY of a table function | | |
| `UPDATE … SET c = DEFAULT` | `Keyword` | Currently `ColumnRef("DEFAULT")` |

**S3-13 J1 double encodings still accepted.** Every alternative below passes Pydantic validation today:

| Meaning | Encodings seen or accepted | Keep |
|---|---|---|
| MySQL `WITH ROLLUP` | `Rollup` element (what the parser emits) or `GroupBy.modifier="rollup"` (what the docstring says) | the `Rollup` element; drop rollup/cube from `GroupModifier`, keep `totals` |
| `DATE '2024-01-01'` | `Cast(Literal, date)` (parser) or `Literal_(data_type=date)` (what sql.py:322 and D-INT-LIT say) | `Literal_.data_type`; reject Cast of a literal to the same type |
| `ARRAY<INT64>[1]` | `Cast(ArrayConstructor)` or `ArrayConstructor.data_type` | `data_type` |
| `string_agg(x, ',')` | `separator` slot (parser) or a 2nd arg (validates) | separator; add a validator via the registry |
| `count(x)` | `AggregateCall` or `FunctionCall("count")` | validator against `BUILTIN_AGGREGATES` |
| Date part | `Literal('MONTH')` (pg `date_trunc`, case altered, 3,119 calls), `Keyword('MONTH')` (Snowflake DATEADD), `FunctionCall("week",[Keyword MONDAY])` (BigQuery) | a `DatePart` node: `unit: TimeUnit`, `week_start`, `written` |
| ASOF inequality | in `condition` (DuckDB) or in `match_condition` (Snowflake) | always `match_condition` |
```python
class DatePart(ValueObject):
    kind: Literal["date_part"] = "date_part"
    unit: TimeUnit
    week_start: Literal["sunday","monday","tuesday","wednesday","thursday","friday","saturday"] | None = None
    written: str | None = None          # 'month' as in the source, for round trip
```

**S3-14 In-scope statements silently counted as out of scope.**
- `PIVOT t ON c USING SUM(x)` (DuckDB), `INSERT ALL`, and `CREATE MATERIALIZED VIEW … WITH NO DATA` become OtherStatement("Pivot" / "MultitableInserts" / "Command").
- `CREATE TABLE … SHALLOW CLONE … VERSION AS OF` and `COPY INTO` also become OtherStatement.
- D-STMT states that MVs and CTAS are in scope.
- Fixes:
  - DuckDB PIVOT/UNPIVOT statements become a `SelectStatement` over `PivotRef`.
  - `with_data: bool` on `CreateStatement`.
  - Add `CopyStatement` (source stage or query, target, format options): it is the load edge of lineage, which the data-engineering ontology needs.
  - Fall back to `Command` only after trying the text with the source dialect's `parse_one`.

**S3-15 Time-travel points are untyped.**
- Snowflake `AT (OFFSET => -60*5)` becomes `mode=as_of_timestamp, point=-300, point_kind="OFFSET"`.
- `point_kind` accepts `"BANANA"`.
- A consumer testing `mode == as_of_timestamp` gets seconds instead of a timestamp.
```python
class PointKind(str, Enum): timestamp="timestamp"; offset="offset"; statement="statement"; version="version"; stream="stream"
# TimeTravelMode += as_of_offset ; point_kind: PointKind
```

**S3-16 Data-engineering DDL is text.**
- BigQuery `PARTITION BY DATE(ts) CLUSTER BY a OPTIONS(...)` and Snowflake `DYNAMIC TABLE … TARGET_LAG='1 hour'` become `Property(name="PartitionedByProperty", value="PARTITION BY DATE(ts)")` and similar.
- The value repeats the name.
- `CreateKind` has no dynamic or streaming table.
- Partition pruning, freshness (target lag) and materialization kind are what the owner wants in the ontology ("physical rollups and caches derive mechanically from canonical models").
- Fixes:
  - `CreateStatement.partition_by: tuple[Expression, ...]`, `cluster_by`.
  - `CreateKind.dynamic_table`, plus `refresh: RefreshPolicy(lag, mode)`, linked to `physical.py`'s materialization classes.
  - Property `value` without the name.

### Minor

**S3-17 Smaller wrong answers in `item_kind`, `output_columns`, `join_keys` and `normalize`.**
- **`item_kind`:**
  - `SELECT upper(a), count(*) … GROUP BY 1` and `… GROUP BY u` (alias) give `row_calculation`, but the item is a dimension. Resolve ordinals and aliases first.
- **`output_columns`:**
  - Postgres `x::int` should be `x`, not None.
  - `j->>'a'` should be None (pg `?column?`), not `a`.
  - Spark `posexplode(m) AS (p, k)` needs `[p, k]`; there's no model slot for it (stress `bare.alias`).
- **`join_keys`:**
  - Oracle `a.id = b.id(+)` is reported as an inner WHERE key. Set `origin="where_outer"`.
  - NATURAL JOIN gives `[]` silently. Flag it as `needs_catalog`.
  - Chained `USING` names the rightmost relation (`b`), not the merged column.
- **`normalize`:**
  - `x IN (1, 2)` and `x IN (2, 1)` are not equivalent. Sort IN items.

**S3-18 Small parser and model leftovers.**
- A top-level `VALUES (1, 2)` comes back as a bare expression, not a statement.
- `x[a, b]` becomes two subscripts.
- `substr` is renamed `substring`.
- Comments are dropped. Hints are kept.
- An explicit frame is injected into Snowflake `LAST_VALUE`. It is semantically right for Snowflake, but it isn't in the text: mark it `inferred` or drop it.
- Model gaps from the stress table: `INSERT … IF EXISTS`, multi-table UPDATE, `IS ?`, unnamed STRUCT fields, `bpchar`, `(SELECT 1) AS a` in a set-operation arm.

**S3-19 types.py least upper bound** (`common_supertype` probes):
- Correct for: int+decimal → decimal(11,1), NULL+date, char+varchar, ts+tstz (contextual), arrays and structs element-wise, uint64+int64 → int128, the decimal precision cap.
- One engine dependency is missing: in Postgres a quoted literal is `unknown` and coerces (`SELECT 1 UNION SELECT '2'` works), but `literal_type("'2'")` is varchar(1), so `NoCommonType` is raised.
- Fix: `literal_type` returns `unknown` for string literals when the engine resolves them late.

**S3-20 Process: checks can't see sqlglot's parse-time rewrites** (see §1). Add a source-token audit to the test suite:
- Every function name, string literal and alias in CAM must appear in the source text.
- Every source keyword such as OUTER, ORDINALITY or SAFE must be represented.

## 4. New edge cases (106 probes, `out_new.txt`)

Verdicts are from reading each CAM dump, plus the round-trip diff where the renderer covers the construct.

| Verdict | n | Probes |
|---|---|---|
| **Fits exactly** | 64 | E01 window over GROUPING SETS with GROUPING() in PARTITION BY; E02 nested aggregate in correlated HAVING; E03; E04 recursive UNION (distinct); E05 recursive with two recursive members; E06 LATERAL referencing two earlier items; E07 FULL JOIN USING + COALESCE; E09 MySQL JSON; E11 BigQuery raw-string regex; E12 Snowflake REGEXP_SUBSTR flags; E13 COLLATE in GROUP/ORDER BY; E14 DISTINCT in windowed COUNT; E15/E15b STRING_AGG DISTINCT + ORDER BY; E16 FILTER + OVER; E17/E18 percentile over window (both forms); E19; E22 generate_series spine; E23; E26 TRY_CAST; E28 typed NULLs in UNION; E29 mixed-type VALUES; E30/E31 sample with seed; E32/E34 time travel by timestamp/version; E38 INSERT OVERWRITE with static+dynamic partition; E45 UNNEST WITH OFFSET; E47 LATERAL VIEW (OUTER); E48 BigQuery dotted quoted names; E49 case-sensitive quoted identifiers; E50 reserved words; E52 Oracle hints; E54 WINDOW inheritance + frame; E56–E59; E60 row IN/ANY; E61–E64; E67 EXTRACT(EPOCH/ISODOW); E68/E69 PERCENT WITH TIES; E70 MATERIALIZED CTE; E71 mixed set ops; E72 BY NAME; E73/E74 MERGE; E75–E82; E98 DELETE USING RETURNING; E101; E102 EXCLUDE/REPLACE; E103 BigQuery pseudo-columns (as ColumnRef: acceptable) |
| **Fits with loss** | 22 | E10 `~*` opaque; E20 `WEEK(MONDAY)` as a function; E21/E25 date part as literal or keyword (S3-13); E24 `'1 month 2 days'` interval with no unit; E33, E36 OFFSET time travel (S3-15; `CREATE … CLONE … AT` otherwise fits); E35 interval flattened (S3-04); E39 REPLACE WHERE dropped; E44 FLATTEN (S3-06); E46 multi-alias dropped; E51 comments dropped; E53 OPTION held as a fragment; E65 typed constructor as Cast; E66 MAP as `to_map`; E84 ordinal (S3-08); E91 opaque; E92 held; E94 generated column dropped; E96/E97 DDL properties as text; E99 DEFAULT as a column |
| **Silently wrong** | 4 | E08 jsonb operators (S3-05); E27 SAFE. (S3-04); E85/E86 phantom ordinality (S3-02). X2 OUTER APPLY (S3-01) belongs here too but is outside the 106. |
| **Doesn't fit** (becomes OtherStatement) | 7 | E37 SHALLOW CLONE; E40 COPY INTO; E87 OUTER APPLY of a function; E88 ClickHouse scalar WITH; E89 `TABLE(GENERATOR())`; E90 stage; E95 MV WITH NO DATA. Two extra probes, X3 `TABLE(FLATTEN())` and X4 DuckDB PIVOT statement, fail the same way. |
| **sqlglot can't parse** (no CAM verdict) | 6 | E43 Snowflake scripting (out of scope anyway); E55 `NTH_VALUE … FROM LAST` + EXCLUDE TIES; E83 psql `:'var'`; E93 ClickHouse `SAMPLE … OFFSET` + params; E104 `INTERVAL DAY TO SECOND(3)` cast; E105 `ORDER BY x USING >` |
| **Intentionally out of scope** | 3 | E41 EXPLAIN; E42 PREPARE/EXECUTE; E100 GRANT |

Total: 64 + 22 + 4 + 7 + 6 + 3 = 106.

## 5. `analysis.py` (69 checks, `probe_analysis.py`)

Results: 49 correct, 20 wrong.

| Function | Wrong / checked | Wrong answers |
|---|---|---|
| `check_query` | 8 / 20 | No Q08 (2 cases); Q01 outer-reference false positive; Q07 window and aggregate `ORDER BY 1` (2); Q03 Oracle; Q03 misses windows and aggregates inside an aggregate's ORDER BY (2); Q05 VALUES |
| `item_kind` | 3 / 12 | GROUP BY ordinal; GROUP BY alias; ungrouped column called `dimension` |
| `join_keys` | 3 / 8 | Case folding; `(+)` outer-ness; NATURAL silent. Chained USING (`b.k=c.k`) is acceptable but undocumented. |
| `output_columns` | 3 / 7 | Cast name; `->>` name; multi-alias |
| `is_correlated` | 1 / 8 | Case folding |
| `normalize` / `equivalent` | 2 / 14 | Case folding; IN-list order. BETWEEN versus `>= AND <=` and `1.0` versus `1.00` are deliberately not counted as wrong: the first is not promised, and the second differs in type. |

## 6. Completeness verdict for the SQL layer

**Verdict.** The model is close to complete for analytical SQL. Nearly every construct in 5,598 real queries and 106 new edge cases has a slot.

The parser is not yet faithful:
- 7 critical silent-meaning bugs (S3-01 to S3-07)
- about 20 constructs dropped although the model has their slot
- the J1 single-encoding promise is not enforced by validators

Until S3-01 to S3-08 are fixed, "clean" in the coverage table does not mean "correct".

**What's left, and what each costs:**

| Gap | Cost |
|---|---|
| S3-01–S3-05, S3-08: parser fixes of a few lines each, plus tests | Cheap |
| S3-12: wire the existing slots (about 20 mapper cases) | Cheap |
| S3-07: Snowflake and JSON path splitting | Cheap to moderate |
| S3-11: identifier folding helper threaded through analysis | Cheap to moderate |
| S3-06, S3-20: stop trusting sqlglot's transpile rewrites (FLATTEN, defaults, frames); add the source-token audit | Moderate |
| S3-09, S3-10: Q08 plus a dialect-aware `check_query` | Moderate. Functional dependency needs the catalog. |
| S3-13: `DatePart` node, `check_canonical` validators, ASOF canonicalization | Moderate. Touches the semantic layer's time grains, which is good: one TimeUnit. |
| S3-14, S3-16: `CopyStatement`, MV `with_data`, DuckDB PIVOT statement, typed partition/cluster/refresh DDL linked to `physical.py` | Moderate. This is the bridge to the data-engineering ontology. |
| S3-15: typed time-travel points | Cheap |
| Model gaps from stress (multi-alias, IF EXISTS insert, multi-table UPDATE, `INSERT ALL`, `IS ?`, unnamed struct fields) | Cheap each, but each adds a slot. Weigh multi-table DML and INSERT ALL as a significant trade-off: they need a target list on DML. |
| Q1 from round 2 (a name-as-written plus a binder, instead of parser guesses such as `s.a` as qualifier versus struct field, or LEVEL as a column) | Significant trade-off. Still the root cause of the `item_kind`, `join_keys` and pseudo-column errors. |

**Should be declared out of scope, with a reason** (today they are only "OtherStatement", which is undeclared):

| Out of scope | Reason |
|---|---|
| Procedural SQL: Snowflake scripting, PL/pgSQL bodies, T-SQL batches, DECLARE/BEGIN…END, cursors, IF/LOOP | Control flow, not relational meaning. Keep the procedure as an opaque routine body whose inner static statements may be parsed separately. |
| Security and administration DDL: GRANT, REVOKE, CREATE USER/ROLE, ALTER WAREHOUSE, KILL, session SET/USE | Governance is modeled in `governance.py` from catalog metadata, not from DDL text. |
| Plan and session tooling: EXPLAIN, ANALYZE, CACHE/UNCACHE, PRAGMA, PREPARE/EXECUTE/DEALLOCATE, transactions | No query meaning. A PREPAREd body could be parsed as its inner statement. |
| Physical storage clauses: Teradata COMPRESS/FORMAT/TITLE, indexes, tablespaces, ROW FORMAT SERDE | Storage, not semantics. Keep them as typed `Property` name/value if anything. |
| Comments | Keep a `source_span` so tools can recover them; don't model them. |

**Should not be out of scope** (move them in): COPY INTO / LOAD DATA, CREATE MV / DYNAMIC TABLE, CLONE, INSERT ALL, DuckDB PIVOT statements, ALTER TABLE … ADD/DROP COLUMN. These are lineage and schema-evolution edges that the data-engineering part of the ontology needs.
