"""Structural checks: forbidden things the slots accept, double encodings, kind clashes."""
import sys; sys.path.insert(0, "/root/rounds/r2/critic_sql")
from h import *
from canonical_model import functions as F

def acc(label, adapter, d, note):
    try:
        adapter.validate_python(d); r = "ACCEPTED"
    except Exception: r = "rejected"
    print(f"{label:<5} {r:<9} {note}")

T = tbl("t")
acc("F01", EX, {"kind": "in", "value": col("a"), "items": [lit(1)], "subquery": sel(item(lit(1)))}, "IN with both a list and a subquery")
acc("F02", EX, {"kind": "in", "value": col("a")}, "IN () with nothing")
acc("F03", EX, ar("neg", col("a"), col("b")), "unary minus with two operands")
acc("F04", QE, sel(item(col("a")), from_items=[T], where={"kind": "ordinal_ref", "position": 2}), "WHERE 2 as an ordinal reference")
acc("F05", QE, sel(item(col("a")), from_items=[T], windows=[{"partition_by": [col("a")]}]), "WINDOW clause entry with no name")
acc("F06", EX, win(agg("sum", col("x")), frame={"unit": "rows", "start": {"bound": "current_row", "offset": lit(3)}}), "CURRENT ROW with an offset")
acc("F07", EX, {"kind": "is", "value": col("a"), "test": "distinct_from"}, "IS DISTINCT FROM without the other operand")
acc("F08", QE, sel(item(col("a")), from_items=[T], distinct=False, distinct_on=[col("a")]), "DISTINCT ON with distinct=False")
acc("F09", QE, sel(item(lit(1)), from_items=[join("left", T, tbl("u"))]), "LEFT JOIN with no ON/USING")
acc("F10", QE, {"kind": "values", "rows": [[lit(1)], [lit(1), lit(2)]]}, "VALUES rows of different width")
acc("F11", EX, {"kind": "star", "qualifier": ["t"], "except_columns": ["a"]}, "Star as a free-standing expression (e.g. a + t.*)")
acc("F12", QE, sel(star(), from_items=[T], **{"with": {"recursive": False, "ctes": [{"name": "c", "query": sel(item(lit(1))), "search": {"order": "depth", "by": ["a"], "set_column": "s"}}]}}), "SEARCH clause on a non-recursive WITH")
acc("F13", EX, {"kind": "arithmetic", "op": "contains", "operands": [col("a"), col("b")]}, "@> (a boolean predicate) filed under Arithmetic; PREDICATE_KINDS excludes it")
print("PREDICATE_KINDS has 'arithmetic'?", "arithmetic" in S.PREDICATE_KINDS)

# double encodings: same SQL text, two valid trees
print("\nDouble encodings (both validate):")
pairs = [
  ("E1 a <=> b", cmp("null_safe_eq", col("a"), col("b")), NOT({"kind": "is", "value": col("a"), "test": "distinct_from", "other": col("b")})),
  ("E2 FROM (VALUES ..) v", {"kind": "values_ref", "rows": [[lit(1)]], "alias": {"name": "v"}}, {"kind": "derived_table", "query": {"kind": "values", "rows": [[lit(1)]]}, "alias": {"name": "v"}}),
  ("E3 UNNEST(arr)", {"kind": "unnest", "values": [col("arr")]}, {"kind": "table_function", "call": fn("unnest", col("arr"))}),
  ("E4 j->'a'", ar("json_get", col("j"), lit("a")), {"kind": "path", "base": col("j"), "syntax": "json_path", "steps": [{"field": "a"}]}),
  ("E5 TRUE", lit(True), kw("TRUE")),
  ("E6 CURRENT_DATE", fn("current_date"), kw("CURRENT_DATE")),
  ("E7 count(x) as scalar", agg("count", col("x")), fn("count", col("x"))),
]
for label, a, b in pairs:
    ad = FI if a["kind"] in ("values_ref", "derived_table", "unnest", "table_function") else EX
    ad.validate_python(a); ad.validate_python(b); print("  ", label)

# kind collisions across modules
kinds = {}
import inspect
from canonical_model import sql, functions, physical, semantic, governance, document
for mod in (sql, functions, physical, semantic, governance, document):
    for n, c in inspect.getmembers(mod, inspect.isclass):
        f = getattr(c, "model_fields", {}).get("kind")
        if f is not None and isinstance(f.default, str):
            kinds.setdefault(f.default, set()).add(f"{c.__module__.split('.')[-1]}.{n}")
print("\nkind values used by more than one class:", {k: v for k, v in kinds.items() if len(v) > 1})
print("TimeTravel.kind is a field of enum type:", S.TimeTravel.model_fields["kind"].annotation)

# alias round trip vs schema
q = QE.validate_python(sel(item(lit(1)), **{"with": {"ctes": [{"name": "c", "query": sel(item(lit(1)))}]}}))
print("\nby_alias round trip ok:", QE.validate_python(q.model_dump(by_alias=True)) == q)

# FunctionCall.function link target
print("FunctionCall.function x-link:", S.FunctionCall.model_fields["function"].json_schema_extra)
print("aggregate_function('rank') ->", A.aggregate_function("rank"), "; registry key for hypothetical rank: rank_hypothetical")
print("OpaqueExpression only in Expression union; FromItem/QueryExpression/Statement have no opaque member:",
      "opaque" not in str(S.FromItem) and "Opaque" not in str(S.QueryExpression))
