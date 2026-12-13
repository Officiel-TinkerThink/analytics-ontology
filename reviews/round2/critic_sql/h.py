"""Helpers for hand-building CAM v2 SQL instances as dicts (validated by model_validate)."""
import sys
sys.path.insert(0, "/root/rounds/r2/canonical-model")
from pydantic import TypeAdapter
from canonical_model import sql as S, analysis as A

QE = TypeAdapter(S.QueryExpression)
EX = TypeAdapter(S.Expression)
ST = TypeAdapter(S.Statement)
FI = TypeAdapter(S.FromItem)

def col(*parts):
    *q, c = parts
    return {"kind": "column_ref", "qualifier": list(q), "column": c}
def lit(v, fam=None):
    d = {"kind": "literal", "value": v}
    if fam: d["data_type"] = {"family": fam}
    return d
def kw(w): return {"kind": "keyword", "word": w}
def fn(name, *args): return {"kind": "function_call", "name": name, "args": list(args)}
def agg(name, *args, **k): return {"kind": "aggregate_call", "name": name, "args": list(args), **k}
def win(call, **spec): return {"kind": "window_call", "function": call, "window": spec}
def cmp(op, l, r, **k): return {"kind": "comparison", "op": op, "left": l, "right": r, **k}
def AND(*o): return {"kind": "logical", "op": "and", "operands": list(o)}
def OR(*o): return {"kind": "logical", "op": "or", "operands": list(o)}
def NOT(o): return {"kind": "not", "operand": o}
def ar(op, *o, **k): return {"kind": "arithmetic", "op": op, "operands": list(o), **k}
def item(v, alias=None): return {"kind": "expression_item", "value": v, **({"alias": alias} if alias else {})}
def star(**k): return {"kind": "star_item", "star": {"kind": "star", **k}}
def tbl(*path, alias=None, **k):
    d = {"kind": "table_ref", "path": list(path), **k}
    if alias: d["alias"] = {"name": alias} if isinstance(alias, str) else alias
    return d
def join(t, l, r, on=None, **k):
    d = {"kind": "joined_table", "join_type": t, "left": l, "right": r, **k}
    if on is not None: d["condition"] = on
    return d
def sk(v, **k): return {"value": v, **k}
def sel(*items, **k): return {"kind": "select", "select": list(items), **k}
def subq(q): return {"kind": "subquery", "query": q}
def exists(q): return {"kind": "exists", "subquery": q}

def build(adapter, d):
    return adapter.validate_python(d)

def fits(label, verdict, adapter, d, note=""):
    """verdict: exact | loss | nofit. For nofit, d is the closest attempt and validation
    is expected to fail OR succeed only via OpaqueExpression / a hack (note says)."""
    try:
        obj = adapter.validate_python(d)
        ok = True; err = ""
    except Exception as e:  # noqa
        obj = None; ok = False; err = str(e).splitlines()[0] + " | " + " ".join(str(e).split()[1:12])
    opaque = obj is not None and any(isinstance(n, S.OpaqueExpression) for n in A.walk(obj))
    print(f"{label:<6} {verdict:<6} valid={ok!s:<5} opaque={opaque!s:<5} {note}{(' ERR: '+err) if err else ''}")
    return obj
