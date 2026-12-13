"""Derived functions in analysis.py on tricky inputs. Prints expected vs actual."""
import sys; sys.path.insert(0, "/root/rounds/r2/critic_sql")
from h import *

bad = 0
def chk(label, sql, actual, expected):
    global bad
    ok = actual == expected
    bad += not ok
    print(f"{'ok  ' if ok else 'WRONG'} {label:<5} {sql:<78} got={actual!r} want={expected!r}")

T = tbl("t", alias="t"); U = tbl("u", alias="u")
Q = lambda d: QE.validate_python(d)
gb = lambda *e: {"elements": [{"kind": "expr", "value": x} for x in e]}

# ---- item_kind
def ik(item_d, block_d):
    b = Q(block_d); i = S.ExpressionItem.model_validate(item_d) if item_d["kind"] == "expression_item" else S.StarItem.model_validate(item_d)
    return A.item_kind(i, b)
corr = subq(sel(item(agg("count", {"kind": "star"})), from_items=[U], where=cmp("eq", col("u", "k"), col("t", "k"))))
it = item(ar("mul", corr, lit(2)))
chk("IK1", "SELECT (SELECT count(*) FROM u WHERE u.k=t.k) * 2 FROM t", ik(it, sel(it, from_items=[T])), "scalar_subquery|row_calculation")
it = item(ar("mul", {"kind": "alias_ref", "alias": "b"}, lit(2)), "c")
chk("IK2", "SELECT a+1 AS b, b*2 AS c FROM t   (lateral alias)", ik(it, sel(item(ar("add", col("a"), lit(1)), "b"), it, from_items=[T])), "row_calculation")
it = item({"kind": "case", "branches": [{"when": exists(sel(item(lit(1)), from_items=[U], where=cmp("eq", col("u", "id"), col("t", "id")))), "then": lit(1)}]})
chk("IK3", "SELECT CASE WHEN EXISTS(SELECT 1 FROM u WHERE u.id=t.id) THEN 1 END", ik(it, sel(it, from_items=[T])), "row_calculation")
it = item(fn("upper", col("a")))
chk("IK4", "SELECT upper(a), count(*) FROM t GROUP BY upper(a)", ik(it, sel(it, item(agg("count", {"kind": "star"})), from_items=[T], group_by=gb(fn("upper", col("a"))))), "dimension")
it = item(fn("grouping", col("a")))
chk("IK5", "SELECT GROUPING(a) ... GROUP BY ROLLUP(a)", ik(it, sel(it, from_items=[T], group_by={"elements": [{"kind": "rollup", "elements": [[col("a")]]}]})), "aggregate|post_aggregate")
it = item({"kind": "semantic_ref", "target": "sales.revenue"})
chk("IK6", "SELECT <SemanticRef to measure revenue>", ik(it, sel(it)), "aggregate")
it = item(fn("random"))
chk("IK7", "SELECT random() FROM t", ik(it, sel(it, from_items=[T])), "row_calculation")
it = item({"kind": "star"})
chk("IK8", "SELECT * FROM t  as ExpressionItem(Star)", ik(it, sel(it, from_items=[T])), "star")

# ---- is_aggregating
blk = lambda d: Q(d)
chk("AG1", "SELECT (SELECT sum(t.x) FROM u) FROM t  (outer-level aggregate, ISO 6.9)",
    A.is_aggregating(blk(sel(item(subq(sel(item(agg("sum", col("t", "x"))), from_items=[U]))), from_items=[T]))), True)
chk("AG2", "SELECT sum(x) OVER () FROM t", A.is_aggregating(blk(sel(item(win(agg("sum", col("x")))), from_items=[T]))), False)
chk("AG3", "SELECT sum(sum(x)) OVER () FROM t", A.is_aggregating(blk(sel(item(win(agg("sum", agg("sum", col("x"))))), from_items=[T]))), True)
chk("AG4", "SELECT DISTINCT a FROM t", A.is_aggregating(blk(sel(item(col("a")), from_items=[T], distinct=True))), False)
chk("AG5", "SELECT a FROM t WINDOW w AS (ORDER BY count(*))  -- agg only in named window",
    A.is_aggregating(blk(sel(item(win(fn("rank"), base_window="w")), from_items=[T], windows=[{"name": "w", "order_by": [sk(agg("count", {"kind": "star"}))]}]))), True)

# ---- check_query
def rules(d): return sorted({f.rule for f in A.check_query(Q(d))})
chk("CQ1", "SELECT a, sum(sum(x)) OVER () FROM t GROUP BY a   (legal)",
    rules(sel(item(col("a")), item(win(agg("sum", agg("sum", col("x"))))), from_items=[T], group_by=gb(col("a")))), [])
chk("CQ2", "SELECT a FROM t WHERE a IN (SELECT max(b) FROM u GROUP BY c)   (legal)",
    rules(sel(item(col("a")), from_items=[T], where={"kind": "in", "value": col("a"), "subquery": sel(item(agg("max", col("b"))), from_items=[U], group_by=gb(col("c")))})), [])
chk("CQ3", "SELECT mode(x) FROM t   (DuckDB, legal)", rules(sel(item(agg("mode", col("x"))), from_items=[T])), [])
chk("CQ4", "SELECT PERCENTILE_CONT(x, 0.5) OVER () FROM t  (BigQuery, legal)", rules(sel(item(win(agg("percentile_cont", col("x"), lit(0.5)))), from_items=[T])), [])
chk("CQ5", "SELECT a FROM t GROUP BY ROLLUP(sum(x))   (illegal)", rules(sel(item(col("a")), from_items=[T], group_by={"elements": [{"kind": "rollup", "elements": [[agg("sum", col("x"))]]}]})), ["Q01"])
chk("CQ6", "SELECT * FROM t JOIN u ON sum(t.x) > 0   (illegal)", rules(sel(star(), from_items=[join("inner", T, U, cmp("gt", agg("sum", col("t", "x")), lit(0)))])), ["Q01"])
chk("CQ7", "SELECT a FROM t WHERE a + 1   (non-boolean predicate)", rules(sel(item(col("a")), from_items=[T], where=ar("add", col("a"), lit(1)))), ["Q06"])
chk("CQ8", "SELECT 1 UNION SELECT 1, 2 (nested in a derived table)", rules(sel(star(), from_items=[{"kind": "derived_table", "query": {"kind": "set_operation", "op": "union", "left": sel(item(lit(1))), "right": sel(item(lit(1)), item(lit(2)))}}])), ["Q05"])

# ---- filters
fl = A.filters(Q(sel(star(), from_items=[tbl("emp")], connect_by={"start_with": {"kind": "is", "value": col("mgr"), "test": "null"}, "connect_by": cmp("eq", ar("prior", col("id")), col("mgr"))})))
chk("FL1", "START WITH mgr IS NULL CONNECT BY PRIOR id = mgr  -> stages", [f.stage for f in fl], ["start", "connect"])

# ---- join_keys
def jk(d): return [(k.left_qualifier, k.left_column, k.right_qualifier, k.right_column) for k in A.join_keys(Q(d))]
chk("JK1", "SELECT * FROM a JOIN b USING (id)", jk(sel(star(), from_items=[join("inner", tbl("a"), tbl("b"), using=["id"])])), [("a", "id", "b", "id")])
chk("JK2", "SELECT * FROM a NATURAL JOIN b (a,b share id)", len(jk(sel(star(), from_items=[join("inner", tbl("a"), tbl("b"), natural=True)]))) > 0 or "needs binder", "needs binder")
chk("JK3", "SELECT * FROM a JOIN b ON a.k <=> b.k  (Spark null-safe key)", jk(sel(star(), from_items=[join("inner", tbl("a"), tbl("b"), cmp("null_safe_eq", col("a", "k"), col("b", "k")))])), [("a", "k", "b", "k")])
inner = sel(item(lit(1)), from_items=[U], where=cmp("eq", col("u", "k"), col("t", "k")))
chk("JK4", "inner block of EXISTS(SELECT 1 FROM u WHERE u.k = t.k): t is outer", jk(inner), [])
chk("JK5", "FROM public.orders o JOIN items i ON o.id = i.oid WHERE orders.x = public.orders.y", jk(sel(star(), from_items=[tbl("public","orders")], where=cmp("eq", col("orders","x"), col("public","orders","y")))), [])

# ---- output_columns
oc = lambda d: A.output_columns(Q(d))
chk("OC1", "SELECT * FROM t  as ExpressionItem(Star)", oc(sel(item({"kind": "star"}), from_items=[T])), ["*"])
chk("OC2", "SELECT AS STRUCT 1 AS a, 2 AS b", len(oc(sel(item(lit(1), "a"), item(lit(2), "b"), select_as="struct"))), 1)
chk("OC3", "SELECT a FROM t UNION ALL BY NAME SELECT b FROM u  (DuckDB)", oc({"kind": "set_operation", "op": "union", "all": True, "matching": "by_name", "left": sel(item(col("a")), from_items=[T]), "right": sel(item(col("b")), from_items=[U])}), ["a", "b"])
chk("OC4", "SELECT * FROM t EXCEPT CORRESPONDING BY (a) SELECT * FROM u", oc({"kind": "set_operation", "op": "except", "matching": "corresponding", "corresponding_columns": ["a"], "left": sel(star(), from_items=[T]), "right": sel(star(), from_items=[U])}), ["a"])
chk("OC5", "SELECT s.f FROM t  (struct path) -> engine names it f", oc(sel(item({"kind": "path", "base": col("s"), "steps": [{"field": "f"}]}), from_items=[T])), ["f"])

# ---- is_correlated
outer = A.scope_names(Q(sel(star(), from_items=[T])))
q_unq = Q(sel(item(lit(1)), from_items=[U], where=cmp("eq", col("u", "k"), col("t_k"))))
chk("CO1", "EXISTS (SELECT 1 FROM u WHERE u.k = t_k)  -- t_k is an outer column, unqualified", A.is_correlated(q_unq, outer | {"t_k"}), True)
deep = Q(sel(item(lit(1)), from_items=[U], where=AND(cmp("eq", col("u", "k"), col("t", "k")),
          exists(sel(item(lit(1)), from_items=[tbl("v", alias="t")])))))
chk("CO2", "SELECT 1 FROM u WHERE u.k = t.k AND EXISTS (SELECT 1 FROM v t)  -- inner alias t deeper", A.is_correlated(deep, outer), True)
lat = Q(sel(item(col("x", "v")), from_items=[{"kind": "unnest", "values": [col("t", "arr")], "alias": {"name": "x"}}]))
chk("CO3", "(SELECT x.v FROM UNNEST(t.arr) x) -- references t.arr", A.is_correlated(lat, outer), True)

print(f"\n{bad} wrong answers")
