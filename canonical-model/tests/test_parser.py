"""SQL text -> CAM v4 (canonical_model.parse_sql), over the downloaded
corpus, a faithfulness audit of CAM against the SOURCE text (S3-20), and
targeted cases from the tester and critic reports (T02-T16, S2-*, S3-*).

The corpus files are data: read as JSON and parsed as text, never executed.
Run as a script for the full corpus + stress numbers:
    python3 -I tests/test_parser.py
"""
import collections
import json
import os
import pathlib
import re
import sys
import time

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import pytest

sqlglot = pytest.importorskip("sqlglot")

from pydantic import TypeAdapter  # noqa: E402

from canonical_model import analysis as A  # noqa: E402
from canonical_model import sql as S  # noqa: E402
from canonical_model.parse_sql import parse_detailed  # noqa: E402

_CORPUS_DIR = pathlib.Path(os.environ.get("CAM_CORPUS_DIR", pathlib.Path(__file__).resolve().parents[2] / "corpus" / "out"))
CORPUS = _CORPUS_DIR / "corpus.json"
STRESS = _CORPUS_DIR / "stress.json"
STATEMENT = TypeAdapter(S.Statement)
# Full corpus behind an env var; by default every STEP-th item (keeps the suite fast).
FULL = os.environ.get("CAM_FULL_CORPUS") == "1"
STEP = 1 if FULL else 10


def harness_free(sql: str) -> str:
    """Drop leading test-harness directive lines ('# execute: true')."""
    lines = sql.split("\n")
    while lines and re.match(r"\s*#\s*[\w-]+\s*:", lines[0]):
        lines.pop(0)
    return "\n".join(lines)


def classify(item: dict, round_trip: bool = False) -> tuple[str, list[str]]:
    """clean | misfit | gap | out_of_scope | sqlglot_failed | crash, plus codes.
    gap: an in-scope statement kept as OtherStatement; out_of_scope: only
    statements declared out of scope (OutOfScopeStatement, S3-14)."""
    try:
        o = parse_detailed(harness_free(item["sql"]), item["dialect"])
    except Exception as e:  # the mapper must never raise
        return "crash", [f"{type(e).__name__}: {e}"[:120]]
    if o.sqlglot_error:
        return "sqlglot_failed", []
    for st in list(o.statements) + list(o.expressions):
        A.check_query(st, dialect=item["dialect"])   # must not crash on any parsed tree
    if o.misfits:
        return "misfit", sorted({m.code for m in o.misfits})
    if any(isinstance(s, S.OtherStatement) for s in o.statements):
        return "gap", sorted({s.statement_type for s in o.statements if isinstance(s, S.OtherStatement)})
    modeled = [s for s in o.statements if not isinstance(s, S.OutOfScopeStatement)]
    if not modeled and not o.expressions:
        return "out_of_scope", sorted({s.category.value for s in o.statements})
    if round_trip:
        for st in modeled:
            back = STATEMENT.validate_json(st.model_dump_json(by_alias=True))
            assert back == st, item["id"]
    return "clean", []


def run(path: pathlib.Path, step: int = 1, round_trip: bool = False) -> dict:
    items = json.loads(path.read_text())[::step]
    status, codes, faith = collections.Counter(), collections.Counter(), collections.Counter()
    t0 = time.time()
    for it in items:
        st, cs = classify(it, round_trip)
        status[st] += 1
        codes.update(f"{st}:{c}" for c in cs)
        o = parse_detailed(harness_free(it["sql"]), it["dialect"])
        if not o.sqlglot_error:
            issues = faithfulness_issues(harness_free(it["sql"]), list(o.statements) + list(o.expressions))
            faith["scanned"] += 1
            faith["flagged"] += bool(issues)
            faith.update(set(re.sub(r" \S+ not", " X not", i)[:60] for i in issues))
    return {"items": len(items), "status": dict(status), "codes": dict(codes.most_common()),
            "faithfulness": dict(faith), "seconds": round(time.time() - t0, 1)}


# -- faithfulness: CAM against the SOURCE text (S3-20) ---------------------------
# A round trip through sqlglot cannot see rewrites sqlglot makes at parse time
# (they are on both sides). This audit checks that every name, word, constant
# and clause the CAM tree holds is written in the source text.

def _word_in(text: str, word: str, flags: int = re.IGNORECASE) -> bool:
    return re.search(r"(?<![\w$])" + re.escape(word) + r"(?![\w$])", text, flags) is not None


def faithfulness_issues(sql: str, roots: list) -> list[str]:
    out = []
    for root in roots:
        for n in A.walk(root):
            k = getattr(n, "kind", None)
            if k in ("function_call", "aggregate_call", "window_function_call", "table_function_call"):
                if not re.search(re.escape(n.name), sql, re.IGNORECASE):
                    out.append(f"{k} {n.name} not in text")
            elif k == "column_ref" and not re.search(re.escape(n.column), sql, re.IGNORECASE):
                out.append(f"column {n.column} not in text")
            elif k == "literal" and isinstance(n.value, str) and n.numeric is None and n.value:
                v = n.value
                if all(x not in sql for x in (v, v.replace("'", "''"), v.replace("'", "\\'"), v.replace("\\", "\\\\"))):
                    out.append(f"string literal {v[:30]!r} not in text")
            elif k == "date_part" and n.written and n.written not in sql:
                out.append(f"date part {n.written} not written so")
            elif k == "keyword" and not re.search(re.escape(n.word), sql, re.IGNORECASE):
                out.append(f"keyword {n.word} not in text")
            elif k == "window_frame" and not re.search(r"\b(rows|range|groups)\b", sql, re.IGNORECASE):
                out.append("window frame not in text")
            elif k == "table_function_ref" and n.ordinality != S.Ordinality.none and \
                    not re.search(r"\b(ordinality|offset)\b", sql, re.IGNORECASE):
                out.append("ordinality not in text")
            elif k == "operator" and n.op_native and n.op_native not in sql:
                out.append(f"operator {n.op_native} not in text")
            elif k == "pseudo_column" and not _word_in(sql, n.name.value):
                out.append(f"pseudo column {n.name.value} not in text")
            elif k == "path_step" and n.field is not None and not re.search(re.escape(n.field), sql, re.IGNORECASE):
                out.append(f"path field {n.field} not in text")
            elif k == "joined_table" and n.join_type == S.JoinType.cross and not re.search(
                    r"\bcross\b|\bapply\b|\bjoin\b|straight_join|lateral", sql, re.IGNORECASE):
                out.append("cross join not written (comma?)")
    return out


@pytest.mark.skipif(not CORPUS.exists(), reason="corpus not downloaded")
def test_corpus_at_least_99_percent_clean():
    r = run(CORPUS, step=STEP)
    clean = r["status"].get("clean", 0)
    assert r["status"].get("crash", 0) == 0, r
    assert clean / r["items"] >= 0.99, r


@pytest.mark.skipif(not CORPUS.exists(), reason="corpus not downloaded")
def test_corpus_faithful_to_source_text():
    """At most 0.1% of corpus items hold a name, word or constant not in their text."""
    r = run(CORPUS, step=STEP)
    f = r["faithfulness"]
    assert f["scanned"] > 5500 // STEP and f["flagged"] / f["scanned"] <= 0.001, f


@pytest.mark.skipif(not CORPUS.exists(), reason="corpus not downloaded")
def test_corpus_sample_round_trips():
    r = run(CORPUS, step=25, round_trip=True)
    assert r["status"].get("crash", 0) == 0


@pytest.mark.skipif(not STRESS.exists(), reason="stress set not downloaded")
def test_stress_never_crashes():
    r = run(STRESS, step=1 if FULL else 3)
    assert r["status"].get("crash", 0) == 0, r


# -- targeted cases (tester report T02-T16, critic SQL S2-*) ---------------------

def one(sql, dialect=None):
    o = parse_detailed(sql, dialect)
    assert not o.sqlglot_error and not o.misfits, (o.sqlglot_error, o.misfits)
    return o.statements[0]


def first_item(sql, dialect=None):
    return one(sql, dialect).query.select[0].value


def test_t02_exact_decimals():
    v = first_item("SELECT 100.00")
    assert v.value == "100.00" and v.numeric == S.NumericKind.exact
    assert first_item("SELECT 1e400").numeric == S.NumericKind.approximate
    assert first_item("SELECT 7").value == 7


def test_t03_insert_conflict_partition_by_name():
    st = one("INSERT INTO t (a) VALUES (1) ON CONFLICT (a) DO UPDATE SET a = excluded.a", "postgres")
    assert st.conflict.action == "update" and st.conflict.target_columns[0].column == "a"
    st = one("INSERT INTO t PARTITION (dt = '2024-01-01') SELECT 1", "hive")
    assert st.partition[0].column == "dt" and st.partition[0].value.value == "2024-01-01"
    assert one("INSERT INTO t BY NAME SELECT 1 AS a", "duckdb").by_name


def test_t03_merge_by_source_and_star():
    st = one("MERGE INTO t USING s ON t.id = s.id WHEN NOT MATCHED BY SOURCE THEN DELETE "
             "WHEN MATCHED THEN UPDATE SET *", "databricks")
    assert [(c.match.value, c.action.value, c.all_columns) for c in st.clauses] == [
        ("not_matched_by_source", "delete", False), ("matched", "update", True)]


def test_t05_select_into():
    q = one("SELECT a INTO new_t FROM t", "postgres").query
    assert q.into.target.path == ("new_t",)


def test_t06_slices_and_index_base():
    p = first_item("SELECT xs[1:2] FROM t", "duckdb")
    assert p.steps[0].is_slice and p.steps[0].slice_end.value == 2
    p = first_item("SELECT arr[OFFSET(1)] FROM t", "bigquery")
    assert p.steps[0].index_base == 0
    p = first_item("SELECT arr[SAFE_ORDINAL(2)] FROM t", "bigquery")
    assert p.steps[0].index_base == 1 and p.steps[0].safe


def test_t08_null_treatment_on_window_function():
    w = first_item("SELECT lag(x) IGNORE NULLS OVER (ORDER BY y) FROM t", "snowflake")
    assert isinstance(w.function, S.WindowFunctionCall) and w.function.null_treatment == S.NullTreatment.ignore


def test_t12_asof_match_condition_and_oracle_marker():
    j = one("SELECT * FROM a ASOF JOIN b MATCH_CONDITION (a.t >= b.t) ON a.id = b.id", "snowflake").query.from_items[0]
    assert j.match == S.JoinMatch.asof and j.match_condition.op == S.ComparisonOp.gte and j.condition is not None
    w = one("SELECT * FROM a, b WHERE a.id = b.id(+)", "oracle").query.where
    assert w.right.outer_join_marker and not w.left.outer_join_marker


def test_t14_lambda_parameters_are_not_columns():
    lam = first_item("SELECT list_transform(xs, x -> x + 1) FROM t", "duckdb").args[1]
    assert lam.params[0].name == "x" and isinstance(lam.body.operands[0], S.LambdaParamRef)


def test_t16_quoted_flags():
    c = first_item('SELECT "Foo".bar FROM t')
    assert c.quoted == (True, False)


def test_t17_parameter_prefix_and_t18_separator():
    q = one("SELECT :x, $1 FROM t", "postgres").query
    assert [i.value.prefix for i in q.select] == [":", "$"]
    a = first_item("SELECT GROUP_CONCAT(x SEPARATOR '; ') FROM t", "mysql")
    assert len(a.args) == 1 and a.separator.value == "; "


def test_j1_single_encodings():
    assert isinstance(first_item("SELECT a <=> b FROM t", "mysql"), S.Not)                # null-safe eq
    p = first_item("SELECT j->'a'->>'b' FROM t", "postgres")
    assert [s.accessor.value for s in p.steps] == ["arrow", "arrow_text"]                 # json ops are paths
    f = one("SELECT * FROM UNNEST([1,2]) AS x WITH OFFSET AS o", "bigquery").query.from_items[0]
    assert isinstance(f, S.TableFunctionRef) and f.calls[0].name == "unnest" and f.ordinality == S.Ordinality.offset
    f = one("SELECT * FROM (VALUES (1), (2)) AS v(a)", "postgres").query.from_items[0]
    assert isinstance(f, S.DerivedTable) and isinstance(f.query, S.ValuesQuery)
    g = one("SELECT a FROM t GROUP BY ROLLUP((a), (a, b))").query.group_by.elements[0]
    assert [e.kind for e in g.elements] == ["grouping_expr", "grouping_set"]


def test_s2_13_data_modifying_cte():
    q = one("WITH d AS (DELETE FROM t RETURNING *) SELECT * FROM d", "postgres").query
    assert isinstance(q.with_.ctes[0].query, S.DeleteStatement)


def test_limit_by_is_on_the_block():
    q = one("SELECT a FROM t LIMIT 2 BY a", "clickhouse").query
    assert q.limit_by.count.value == 2 and q.limit is None


def test_untyped_clause_is_held_not_dropped():
    o = parse_detailed("SELECT a FROM t OPTION (RECOMPILE)", "tsql")
    st = o.statements[0]
    assert [m.how for m in o.misfits] == ["held"]
    assert A.gaps(st) and st.query.unmodeled[0].clause == "options"


def test_model_rejection_is_a_misfit_not_an_exception():
    o = parse_detailed("SELECT 1 FROM a LEFT JOIN b", None)
    assert o.statements[0].kind == "other_statement" and o.misfits


# -- round-3 critic findings (S3-*) ----------------------------------------------

def test_s3_01_outer_apply_is_a_left_lateral_join():
    st = one("SELECT * FROM a OUTER APPLY (SELECT TOP 1 x FROM b WHERE b.id = a.id) t", "tsql")
    j = st.query.from_items[0]
    assert j.join_type == S.JoinType.left and j.right.lateral and j.condition == S.Literal_(value=True)
    st = one("SELECT * FROM a CROSS APPLY dbo.fn(a.id) f", "tsql")
    f = st.query.from_items[0].right
    assert f.calls[0].name == "fn" and f.calls[0].schema_path == ("dbo",)


def test_s3_02_no_phantom_ordinality():
    f = one("SELECT * FROM t CROSS JOIN UNNEST(arr) AS u(x)", "postgres").query.from_items[0].right
    assert f.ordinality == S.Ordinality.none
    f = one("SELECT * FROM t, LATERAL unnest(arr) WITH ORDINALITY AS u(v, n)", "postgres").query.from_items[1]
    assert f.ordinality == S.Ordinality.ordinality and f.ordinality_alias == "n" and f.lateral


def test_s3_03_parametric_aggregate():
    v = first_item("SELECT quantiles(0.5, 0.9)(x) FROM t", "clickhouse")
    assert v.name == "quantiles" and len(v.parameters) == 2 and v.args == (S.ColumnRef(column="x"),)


def test_s3_04_safe_prefix_and_source_arguments():
    v = first_item("SELECT SAFE.PARSE_DATE('%Y', s) FROM t", "bigquery")
    assert v.safe and v.name == "parse_date" and len(v.args) == 2      # no invented 1970 default
    v = first_item("SELECT TIMESTAMP_SUB(ts, INTERVAL 1 HOUR) FROM t", "bigquery")
    assert v.args[1] == S.IntervalLiteral(value=S.Literal_(value=1), unit="hour")


def test_s3_05_jsonb_operators_are_operators():
    st = one("SELECT j @? '$.a', ts @@ q, j ? 'k' FROM t", "postgres")
    ops = [i.value.op_native for i in st.query.select]
    assert ops == ["@?", "@@", "?"]
    assert st.query.select[1].value.operands[0] == S.ColumnRef(column="ts")     # written order


def test_s3_06_flatten_identity_pseudo_columns_and_slots():
    f = one("SELECT f.value FROM t, LATERAL FLATTEN(input => t.v) f", "snowflake").query.from_items[1]
    assert f.calls[0].name == "flatten" and f.alias.columns == ()            # no invented columns
    assert first_item("SELECT LEVEL FROM t CONNECT BY PRIOR id = pid", "oracle") == \
        S.PseudoColumn(name=S.PseudoColumnName.level)
    v = first_item("SELECT MAX(x) KEEP (DENSE_RANK FIRST ORDER BY y) FROM t", "oracle")
    assert v.keep.rank == "first"
    v = first_item("SELECT ARRAY_AGG(x ORDER BY y LIMIT 10) FROM t", "bigquery")
    assert v.limit == S.Literal_(value=10)
    v = first_item("SELECT ANY_VALUE(x HAVING MAX y) FROM t", "bigquery")
    assert v.having_extreme.extreme == "max"
    st = one("SELECT COLUMNS('a.*') FROM t", "duckdb")
    assert st.query.select[0].star.pattern_kind == S.StarPatternKind.regex
    assert first_item("SELECT MAP {'k': 1}", "duckdb").kind == "map"
    assert first_item("SELECT x ~* 'a' FROM t", "postgres").op == S.PatternOp.iregex
    assert one("WITH 10 AS n SELECT n", "clickhouse").query.with_.bindings[0].name == "n"
    st = one("SELECT * FROM a STRAIGHT_JOIN b ON a.id = b.id", "mysql")
    assert st.query.from_items[0].hint == S.JoinHint.straight


def test_s3_07_snowflake_path_steps():
    v = first_item("SELECT v:a.b[0] FROM t", "snowflake")
    assert [s.accessor.value for s in v.steps] == ["colon", "dot", "bracket"]


def test_s3_08_no_injected_frame_and_constant_one():
    v = first_item("SELECT LAST_VALUE(x) OVER (PARTITION BY g ORDER BY o) FROM t", "snowflake")
    assert v.window.frame is None
    v = first_item("SELECT RANK() OVER (ORDER BY 1) FROM t", "postgres")
    assert v.window.order_by[0].value == S.Literal_(value=1)


def test_s3_13_date_parts_as_written():
    v = first_item("SELECT DATEADD(mm, 1, d) FROM t", "snowflake")
    assert v.args[0] == S.DatePart(unit="month", written="mm")
    v = first_item("SELECT date_trunc('month', ts) FROM t", "postgres")
    assert v.args[0] == S.DatePart(unit="month", written="month", quoted=True)
    v = first_item("SELECT DATE_TRUNC(d, WEEK(MONDAY)) FROM t", "bigquery")
    assert v.args == (S.ColumnRef(column="d"), S.DatePart(unit="week", week_start="monday"))


def test_s3_14_statements_in_scope_and_out_of_scope():
    st = one("CREATE MATERIALIZED VIEW m AS SELECT 1 WITH NO DATA", "postgres")
    assert st.object_kind == S.CreateKind.materialized_view and st.with_data is False
    st = one("CREATE TABLE x SHALLOW CLONE src VERSION AS OF 5", "databricks")
    assert st.clone_depth == "shallow" and st.clone_of.time_travel.point_kind == S.PointKind.version
    st = one("COPY INTO t FROM @st/f.csv FILE_FORMAT = (TYPE = CSV)", "snowflake")
    assert st.kind == "copy" and st.source_location.stage == "st"
    st = one("INSERT ALL WHEN a > 1 THEN INTO t1 ELSE INTO t2 SELECT a FROM s", "snowflake")
    assert st.kind == "multi_insert" and len(st.branches) == 2
    st = one("PIVOT t ON c USING SUM(v) GROUP BY g", "duckdb")
    assert st.query.from_items[0].statement_form
    st = one("CREATE DYNAMIC TABLE d TARGET_LAG = '5 minutes' WAREHOUSE = w AS SELECT * FROM t", "snowflake")
    assert st.object_kind == S.CreateKind.dynamic_table and st.refresh.target_lag.quantity == 5
    for sql, cat in (("GRANT SELECT ON t TO u", "access_control"), ("SET search_path = x", "session"),
                     ("BEGIN", "transaction"), ("DO $$ BEGIN END $$", "procedural")):
        o = parse_detailed(sql, "postgres")
        assert o.statements[0].kind == "out_of_scope_statement" and o.statements[0].category.value == cat, sql
        assert not A.gaps(o.statements[0]) and A.out_of_scope(o.statements[0])


def test_s3_comments_keep_positions_only():
    o = parse_detailed("SELECT 1 -- note\n/* block */", "postgres")
    assert [(c.start, c.end) for c in o.comments] == [(9, 16), (17, 28)]


def test_s3_comma_join_stays_a_comma_in_sqlite():
    st = one("SELECT 1 FROM a AS x , b AS y WHERE x.id = y.id", "sqlite")
    assert len(st.query.from_items) == 2


def test_v4_resume_ddl_refresh_layout_and_quoting():
    """BigQuery MV refresh options fill the one refresh slot; RANGE partitioning
    is a method, not a call; table names keep quoting flags; REFRESH runs are
    administration, not plan tooling; top-level VALUES is a statement."""
    mv = one("CREATE MATERIALIZED VIEW m OPTIONS(enable_refresh=true, refresh_interval_minutes=60) AS SELECT 1",
             "bigquery")
    assert mv.refresh.every.quantity == 60 and not mv.properties
    off = one("CREATE MATERIALIZED VIEW m OPTIONS(enable_refresh=false) AS SELECT 1", "bigquery")
    assert off.refresh.on_demand
    lay = A.ddl_layout(one("CREATE TABLE t (a INT) PARTITION BY RANGE (a)", "postgres"))
    assert lay.partitioning.fields[0].transform.value == "range"
    assert one('SELECT 1 FROM "S".t', "postgres").query.from_items[0].quoted == (True, False)
    o = parse_detailed("REFRESH MATERIALIZED VIEW m", "postgres")
    assert o.statements[0].category == S.OutOfScopeKind.administration
    assert isinstance(one("VALUES (1, 2)", "postgres").query, S.ValuesQuery)


if __name__ == "__main__":
    out = {}
    for name, path in (("corpus", CORPUS), ("stress", STRESS)):
        if path.exists():
            out[name] = run(path, round_trip=True)
    print(json.dumps(out, indent=1))
