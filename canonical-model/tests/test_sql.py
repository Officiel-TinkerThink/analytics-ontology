"""SQL layer and analysis tests (S2-*, D2-*, J1). Trees are written as
dicts (the stored form) so these tests do not need the parser; the few
that read SQL text use it and skip without sqlglot."""
import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import pytest
from pydantic import TypeAdapter, ValidationError

from canonical_model import analysis as A
from canonical_model import sql as S
from canonical_model.functions import AggregateFunction

EXPR = TypeAdapter(S.Expression)


def col(c, *q):
    return {"kind": "column_ref", "column": c, "qualifier": list(q)}


def lit(v):
    return {"kind": "literal", "value": v}


def agg(name, *args, **kw):
    return {"kind": "aggregate_call", "name": name, "args": list(args), **kw}


def block(**kw):
    kw.setdefault("select", [{"kind": "expression_item", "value": col("a")}])
    kw.setdefault("from_items", [{"kind": "table_ref", "path": ["t"]}])
    return S.QueryBlock.model_validate(kw)


def item(v, alias=None):
    d = {"kind": "expression_item", "value": v}
    if alias:
        d["alias"] = alias
    return d


def rules(node, **kw):
    return sorted({f.rule for f in A.check_query(node, **kw)})


# -- J1: one spelling per meaning; illegal combinations rejected ----------------

@pytest.mark.parametrize("bad", [
    {"kind": "comparison", "op": "null_safe_eq", "left": col("a"), "right": col("b")},       # use Not(Is distinct)
    {"kind": "arithmetic", "op": "add", "operands": [col("a"), lit(1)]},                     # renamed Operator
    {"kind": "operator", "op": "neg", "operands": [col("a"), lit(1)]},                       # arity
    {"kind": "operator", "op": "add", "operands": [col("a"), lit(1)], "collation": "C"},     # collation only for collate
    {"kind": "in", "value": col("a"), "items": [lit(1)],
     "subquery": {"kind": "select", "select": [item(lit(1))]}},                               # list AND subquery
    {"kind": "is", "value": col("a"), "test": "null", "other": col("b")},                    # other only for distinct_from
    {"kind": "literal", "value": 1.5, "numeric": "approximate", "extra": 1},                 # extra=forbid
])
def test_illegal_expressions_rejected(bad):
    with pytest.raises(ValidationError):
        EXPR.validate_python(bad)


def test_exact_numerics_are_text():
    """S2-04 / T02: a float is never stored; 1.10 keeps its scale."""
    v = EXPR.validate_python({"kind": "literal", "value": 0.1})
    assert v.value == "0.1" and v.numeric == S.NumericKind.exact
    assert EXPR.validate_python({"kind": "literal", "value": "1.10", "numeric": "exact"}).value == "1.10"


def test_one_value_grouping_set_is_grouping_expr():
    with pytest.raises(ValidationError):
        S.ExpressionSet.model_validate({"values": [col("a")]})                                 # S2-08


def test_window_call_wraps_only_window_or_aggregate_functions():
    spec = {"kind": "window_spec"}
    S.WindowCall.model_validate({"function": {"kind": "window_function_call", "name": "rank"}, "window": spec})
    with pytest.raises(ValidationError):
        S.WindowCall.model_validate({"function": {"kind": "function_call", "name": "round"}, "window": spec})


def test_joins_need_or_refuse_conditions():
    t = {"kind": "table_ref", "path": ["t"]}
    with pytest.raises(ValidationError):
        S.JoinedTable.model_validate({"join_type": "left", "left": t, "right": t})
    with pytest.raises(ValidationError):
        S.JoinedTable.model_validate({"join_type": "cross", "left": t, "right": t, "condition": lit(True)})
    with pytest.raises(ValidationError):
        S.JoinedTable.model_validate({"join_type": "inner", "left": t, "right": t, "condition": lit(True),
                                      "match_condition": lit(True)})                          # T12: ASOF only
    S.JoinedTable.model_validate({"join_type": "inner", "match": "asof", "left": t, "right": t,
                                  "condition": lit(True), "match_condition": lit(True)})


def test_query_needs_text_or_tree():
    with pytest.raises(ValidationError):
        S.Query.model_validate({"name": "q"})
    assert S.Query.model_validate({"name": "q", "sql": "select 1"}).statements == ()


def test_distinct_on_implies_distinct():
    with pytest.raises(ValidationError):
        block(distinct_on=[col("a")])


# -- normalize / equivalent (J1) ------------------------------------------------

def test_normalize_makes_spellings_equivalent():
    a = EXPR.validate_python({"kind": "not", "operand": {"kind": "comparison", "op": "eq", "left": col("a"),
                                                         "right": col("b")}})
    b = EXPR.validate_python({"kind": "comparison", "op": "neq", "left": col("a"), "right": col("b")})
    assert a != b and A.equivalent(a, b)                                     # faithful tree, one normal form
    x = EXPR.validate_python({"kind": "logical", "op": "and", "operands": [col("p"), col("q")]})
    y = EXPR.validate_python({"kind": "logical", "op": "and", "operands": [col("q"), col("p")]})
    assert A.equivalent(x, y)
    one = EXPR.validate_python({"kind": "in", "value": col("a"), "items": [lit(1)]})
    eq = EXPR.validate_python({"kind": "comparison", "op": "eq", "left": col("a"), "right": lit(1)})
    assert A.equivalent(one, eq)
    assert not A.equivalent(x, EXPR.validate_python({"kind": "logical", "op": "or", "operands": [col("p"), col("q")]}))


# -- check_query (S2-01, S2-21) -------------------------------------------------

def test_q03_windowed_aggregate_over_aggregate_is_legal():
    b = block(select=[item(col("a")), item({"kind": "window_call", "function": agg("sum", agg("sum", col("x"))),
                                            "window": {"kind": "window_spec"}})],
              group_by={"elements": [{"kind": "grouping_expr", "value": col("a")}]})
    assert "Q03" not in rules(b)
    nested = block(select=[item(agg("sum", agg("sum", col("x"))))])
    assert "Q03" in rules(nested)


def test_q01_subquery_is_its_own_scope_even_at_the_root():
    sub = {"kind": "select", "select": [item(agg("max", col("b")))], "from_items": [{"kind": "table_ref", "path": ["u"]}]}
    b = block(where={"kind": "in", "value": col("a"), "subquery": sub})
    assert "Q01" not in rules(b)


@pytest.mark.parametrize("where", ["where", "rollup", "on"])
def test_q01_aggregate_in_where_rollup_on(where):
    bad = {"kind": "comparison", "op": "gt", "left": agg("sum", col("x")), "right": lit(1)}
    if where == "where":
        b = block(where=bad)
    elif where == "rollup":
        b = block(group_by={"elements": [{"kind": "rollup", "elements": [
            {"kind": "grouping_expr", "value": col("a")}, {"kind": "grouping_expr", "value": agg("sum", col("b"))}]}]})
    else:
        t = {"kind": "table_ref", "path": ["t"]}
        b = block(from_items=[{"kind": "joined_table", "join_type": "inner", "left": t,
                               "right": {"kind": "table_ref", "path": ["u"]}, "condition": bad}])
    assert "Q01" in rules(b)


def test_q04_ordered_aggregates():
    pc = agg("percentile_cont", lit("0.5"))
    assert "Q04" in rules(block(select=[item(pc)]))
    ok = agg("percentile_cont", lit("0.5"), within_group=[{"kind": "sort_key", "value": col("x")}])
    assert "Q04" not in rules(block(select=[item(ok)]))
    windowed = {"kind": "window_call", "function": agg("percentile_cont", col("x"), lit("0.5")),
                "window": {"kind": "window_spec"}}
    assert "Q04" not in rules(block(select=[item(windowed)]))
    assert "Q04" not in rules(block(select=[item(agg("mode", col("x")))]))   # MODE(x) has a built-in form


def test_q04_user_aggregate_from_functions_mapping():
    fn = AggregateFunction.model_validate({"name": "my_median", "additivity": "non_additive", "order_forms": ["within_group"]})
    b = block(select=[item(agg("my_median", col("x")))])
    assert "Q04" in rules(b, functions={"my_median": fn})
    assert "Q04" not in rules(b)


def test_q05_q06_q07():
    l = {"kind": "select", "select": [item(col("a")), item(col("b"))]}
    r = {"kind": "select", "select": [item(col("a"))]}
    assert "Q05" in rules(S.SetOperation.model_validate({"op": "union", "left": l, "right": r}))
    assert "Q06" in rules(block(where={"kind": "operator", "op": "add", "operands": [col("a"), lit(1)]}))
    assert "Q07" in rules(block(where={"kind": "ordinal_ref", "position": 1}))
    assert "Q07" not in rules(block(order_by=[{"kind": "sort_key", "value": {"kind": "ordinal_ref", "position": 1}}]))


# -- derived facts (S2-05, S2-06, S2-17, S2-18, S2-02) ---------------------------

def test_item_kind_uses_grouping_keys():
    b = block(select=[item(col("a")), item(agg("sum", col("x"))),
                      item({"kind": "operator", "op": "div", "operands": [agg("sum", col("x")), lit(2)]}),
                      item(lit(1)), item({"kind": "operator", "op": "add", "operands": [col("a"), lit(1)]}, "a1")],
              group_by={"elements": [{"kind": "grouping_expr", "value": col("a")},
                                     {"kind": "grouping_expr", "value": {"kind": "operator", "op": "add",
                                                                         "operands": [col("a"), lit(1)]}}]})
    assert [A.item_kind(i, b) for i in b.select] == ["dimension", "aggregate", "post_aggregate", "constant",
                                                    "dimension"]


def test_join_keys_using_null_safe_and_scope():
    t = {"kind": "table_ref", "path": ["t"]}
    u = {"kind": "table_ref", "path": ["u"]}
    ns = {"kind": "not", "operand": {"kind": "is", "value": col("id", "t"), "test": "distinct_from",
                                     "other": col("id", "u")}}
    b = block(from_items=[{"kind": "joined_table", "join_type": "inner", "left": t, "right": u, "condition": ns}])
    keys = A.join_keys(b)
    assert len(keys) == 1 and keys[0].null_safe and keys[0].origin == "on"
    b = block(from_items=[{"kind": "joined_table", "join_type": "inner", "left": t, "right": u, "using": ["id"]}])
    assert A.join_keys(b)[0].origin == "using"
    corr = block(where={"kind": "comparison", "op": "eq", "left": col("id", "t"), "right": col("id", "outer")})
    assert A.join_keys(corr) == []                                           # correlation, not a join key


def test_output_columns_by_name_and_corresponding():
    l = {"kind": "select", "select": [item(col("a")), item(col("b"))]}
    r = {"kind": "select", "select": [item(col("b")), item(col("c"))]}
    by_name = S.SetOperation.model_validate({"op": "union", "left": l, "right": r, "matching": "by_name"})
    assert A.output_columns(by_name) == ["a", "b", "c"]
    corr = S.SetOperation.model_validate({"op": "union", "left": l, "right": r, "matching": "corresponding"})
    assert A.output_columns(corr) == ["b"]


def test_is_correlated_walks_scopes():
    inner = S.QueryBlock.model_validate({"select": [item(col("x", "o"))], "from_items": [
        {"kind": "table_ref", "path": ["t"], "alias": {"name": "i"}}]})
    assert A.is_correlated(inner, {"o"})
    shadow = S.QueryBlock.model_validate({"select": [item(col("x", "o"))], "from_items": [
        {"kind": "table_ref", "path": ["t"], "alias": {"name": "o"}}]})
    assert not A.is_correlated(shadow, {"o"})


def test_gaps_are_counted():
    b = block(where={"kind": "opaque", "text": "x @@ y", "reason": "operator"},
              unmodeled=[{"clause": "options", "text": "OPTION (RECOMPILE)", "reason": "hint"}])
    assert {g[0] for g in A.gaps(b)} == {"opaque", "unmodeled:options"}


def test_visitor_and_walk_reach_value_objects():
    b = block(where={"kind": "comparison", "op": "eq", "left": col("a"), "right": lit(1)})
    assert sum(isinstance(n, S.ColumnRef) for n in A.walk(b)) == 2


# -- parser-backed checks -------------------------------------------------------

def test_parsed_rules():
    pytest.importorskip("sqlglot")
    from canonical_model.parse_sql import parse
    st = parse("SELECT a, SUM(SUM(x)) OVER () FROM t GROUP BY a", "duckdb")[0]
    assert A.check_query(st) == []
    st = parse("SELECT a, count(*) FROM t GROUP BY ROLLUP(a, sum(b))", "duckdb")[0]
    assert "Q01" in rules(st)


# -- v4: one encoding per meaning (S3-13), new nodes (S3-14/16) -------------------

@pytest.mark.parametrize("bad", [
    {"kind": "function_call", "name": "sum", "args": [col("x")]},                      # aggregate as FunctionCall
    {"kind": "function_call", "name": "date_trunc", "args": [lit("month"), col("ts")]},  # date part as string
    {"kind": "function_call", "name": "dateadd", "args": [{"kind": "keyword", "word": "MONTH"}, lit(1), col("d")]},
    {"kind": "aggregate_call", "name": "string_agg", "args": [col("a"), lit(",")]},     # separator as argument
    {"kind": "cast", "value": {"kind": "literal", "value": "2024-01-01", "data_type": {"kind": "simple_type",
                                                                                     "name": "date"}},
     "to": {"kind": "simple_type", "name": "date"}},                                   # typed literal cast to itself
    {"kind": "date_part", "unit": "week", "field": "epoch"},
    {"kind": "date_part", "unit": "day", "week_start": "monday"},
])
def test_double_encodings_rejected(bad):
    with pytest.raises(ValidationError):
        TypeAdapter(S.Expression).validate_python(bad)


def test_v3_group_modifier_and_time_travel_migrate():
    g = S.GroupBy.model_validate({"modifier": "rollup", "elements": [{"kind": "grouping_expr", "value": col("a")}]})
    assert g.modifier is None and g.elements[0].kind == "rollup"
    tt = S.TimeTravel.model_validate({"mode": "as_of_timestamp", "point": lit(-60), "point_kind": "OFFSET"})
    assert tt.mode == S.TimeTravelMode.as_of_offset


def test_create_and_copy_shapes():
    t = {"kind": "table_ref", "path": ["t"]}
    with pytest.raises(ValidationError):
        S.CreateStatement.model_validate({"object_kind": "table", "target": t, "clone_depth": "shallow"})
    with pytest.raises(ValidationError):
        S.CopyStatement.model_validate({"target_table": t})
    with pytest.raises(ValidationError):
        S.OutOfScopeStatement.model_validate({"category": "procedural", "reason": "x", "statement_type": "DO",
                                              "text": "DO", "kind": "other_statement"})


def test_ident_key_folds_per_dialect():
    assert A.ident_key("Foo") == "foo" and A.ident_key("Foo", dialect="snowflake") == "FOO"
    assert A.ident_key("Foo", quoted=True, dialect="snowflake") == "Foo"


# -- v4 analysis answers (S3-15) --------------------------------------------------

def _p(sql, d="postgres"):
    pytest.importorskip("sqlglot")
    from canonical_model.parse_sql import parse
    return parse(sql, d)[0]


def _rules(sql, d="postgres"):
    return [f.rule for f in A.check_query(_p(sql, d), dialect=d)]


@pytest.mark.parametrize("sql,d,want", [
    ("SELECT (SELECT 1 FROM u WHERE u.x = MAX(t.x)) FROM t", "postgres", []),          # outer reference
    ("SELECT a, b, SUM(x) FROM t GROUP BY a", "postgres", ["Q08"]),
    ("SELECT a FROM t HAVING COUNT(*) > 1", "postgres", ["Q08"]),
    ("SELECT a, SUM(x) FROM t GROUP BY ALL", "duckdb", []),
    ("SELECT upper(a), count(*) FROM t GROUP BY 1", "postgres", []),
    ("SELECT MAX(SUM(x)) FROM t GROUP BY a", "oracle", []),
    ("SELECT MAX(SUM(x)) FROM t GROUP BY a", "postgres", ["Q03"]),
    ("SELECT RANK() OVER (ORDER BY 1) FROM t", "postgres", []),
    ("SELECT string_agg(a, ',' ORDER BY count(*)) FROM t GROUP BY a", "postgres", ["Q03"]),
    ("SELECT SUM(ROW_NUMBER() OVER ()) FROM t", "postgres", ["Q03"]),
])
def test_check_query_v4(sql, d, want):
    assert _rules(sql, d) == want


def test_item_kind_resolves_ordinals_aliases_and_flags_ungrouped():
    b = _p("SELECT upper(a), upper(a) AS u, b, count(*) FROM t GROUP BY 1, u").query
    assert [A.item_kind(i, b) for i in b.select] == ["dimension", "dimension", "ungrouped", "aggregate"]
    b = _p('SELECT "A" FROM t GROUP BY a').query
    assert A.item_kind(b.select[0], b) == "ungrouped"


def test_join_keys_v4():
    keys = A.join_keys(_p("SELECT * FROM a JOIN b USING (k) JOIN c USING (k)").query)
    assert [(k.left_qualifier, k.right_qualifier) for k in keys] == [("a", "b"), ("a|b", "c")]
    k = A.join_keys(_p("SELECT * FROM a, b WHERE a.id = b.id(+)", "oracle").query)[0]
    assert k.origin == "where_outer" and k.optional_side == "b"
    k = A.join_keys(_p("SELECT * FROM a NATURAL JOIN b").query)[0]
    assert k.origin == "natural" and k.needs_catalog
    assert len(A.join_keys(_p("SELECT * FROM a JOIN b ON A.k = B.k").query)) == 1


def test_output_columns_v4():
    assert A.output_columns(_p("SELECT x::int FROM t").query, "postgres") == ["x"]
    assert A.output_columns(_p("SELECT x::int FROM t", "snowflake").query, "snowflake") == [None]
    assert A.output_columns(_p("SELECT j->>'a' FROM t").query) == [None]
    assert A.output_columns(_p("SELECT posexplode(m) AS (p, k) FROM t", "spark").query) == ["p", "k"]


def test_correlation_and_equivalence_fold_case():
    b = _p("SELECT 1 FROM u WHERE u.k = T.k").query
    assert A.is_correlated(b, {"t"})
    w = lambda s: _p("SELECT 1 FROM t WHERE " + s).query.where  # noqa: E731
    assert A.equivalent(w("T.A = 1"), w("t.a = 1"))
    assert not A.equivalent(w('"A" = 1'), w("a = 1"))
    assert A.equivalent(w('"A" = 1'), w("a = 1"), dialect="snowflake")       # Snowflake folds a to A
    assert A.equivalent(w("x IN (1, 2)"), w("x IN (2, 1)"))
    assert A.equivalent(w("x BETWEEN 1 AND 2"), w("x >= 1 AND x <= 2"))
    assert A.equivalent(w("x = 1.0"), w("x = 1.00"))


def test_ddl_converters_link_to_physical():
    st = _p("CREATE TABLE d.t (ts TIMESTAMP, a INT64) PARTITION BY DATE(ts) CLUSTER BY a", "bigquery")
    layout = A.ddl_layout(st)
    assert layout.partitioning.fields[0].transform.value == "day" and len(layout.clustering.keys) == 1
    st = _p("CREATE DYNAMIC TABLE d TARGET_LAG = '5 minutes' WAREHOUSE = w AS SELECT * FROM t", "snowflake")
    policy, _mode = A.ddl_refresh(st)
    assert policy.strategy.value == "max_staleness" and policy.max_staleness.quantity == 5


@pytest.mark.parametrize("sql,d,want", [
    ("SELECT 1 UNION SELECT '2'", "postgres", []),                       # untyped literal takes int (S3-19)
    ("SELECT 1 UNION DISTINCT SELECT '2'", "bigquery", ["Q05"]),
    ("SELECT 1 UNION SELECT DATE '2024-01-01'", "postgres", ["Q05"]),
    ("VALUES (1), ('a')", "sqlite", []),                                  # dynamic typing
    ("SELECT 1.5 UNION ALL SELECT 2", None, []),
])
def test_q05_literal_row_types(sql, d, want):
    from canonical_model.parse_sql import parse
    assert [f.rule for f in A.check_query(parse(sql, d)[0], dialect=d)] == want


def test_top_level_values_is_a_statement():
    from canonical_model.parse_sql import parse_detailed
    o = parse_detailed("VALUES (1, 2)", "postgres")
    assert not o.expressions and isinstance(o.statements[0].query, S.ValuesQuery)
