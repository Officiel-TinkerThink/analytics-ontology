import sys, json, re
sys.path.insert(0, "/root/rounds/r4/canonical-model")
from canonical_model.parse_sql import parse_detailed
from canonical_model import sql as S, analysis as A
from canonical_model.render_sql import render, Unrenderable
sys.path.insert(1, "/root/rounds/r3/critic_sql")
import render_v3  # canonical_model already bound to v4
from render_v3 import norm2, tree_diff
sys.path.insert(0, "/root/rounds/r4/canonical-model/tests")
import importlib.util
spec = importlib.util.spec_from_file_location("tp", "/root/rounds/r4/canonical-model/tests/test_parser.py")
tp = importlib.util.module_from_spec(spec); spec.loader.exec_module(tp)
import sqlglot

def compact(o):
    d = o.model_dump(exclude_defaults=True, exclude_none=True, mode="json") if hasattr(o, "model_dump") else o
    def strip(x):
        if isinstance(x, dict):
            return {k: strip(v) for k, v in x.items() if k not in ("extensions",) and v not in ((), [], {}, None)}
        if isinstance(x, list): return [strip(v) for v in x]
        return x
    return json.dumps(strip(d), separators=(",", ":"))

def run(pid, dialect, sql, note="", show=900):
    o = parse_detailed(sql, dialect)
    res = {"id": pid, "dialect": dialect, "sql": sql}
    line = f"== {pid} [{dialect}] {sql}\n"
    if o.sqlglot_error:
        res["status"] = "sqlglot_error"
        return line + f"   SQLGLOT_ERROR {o.sqlglot_error[:150]}\n", res
    mis = [f"{m.code}({m.how}): {m.snippet[:60]}" for m in o.misfits]
    stmts = list(o.statements)
    other = [s.statement_type for s in stmts if isinstance(s, S.OtherStatement)]
    oos = [s.category.value for s in stmts if isinstance(s, S.OutOfScopeStatement)]
    rt = "-"
    try:
        txt = "; ".join(render(s, dialect) for s in stmts if not isinstance(s, (S.OtherStatement, S.OutOfScopeStatement)))
        orig = [norm2(t) for t in sqlglot.parse(sql, read=dialect) if t is not None]
        back = [norm2(t) for t in sqlglot.parse(txt, read=dialect) if t is not None] if txt else []
        td = next((tree_diff(x, y) for x, y in zip(orig, back) if tree_diff(x, y)), None)
        rt = "same" if td is None and len(orig) == len(back) else f"DIFF {td} :: {txt[:200]}"
    except Unrenderable as e:
        rt = f"unrendered({str(e)[:80]})"
    except Exception as e:
        rt = f"rterr({type(e).__name__}: {str(e)[:80]})"
    cq = []
    for s in stmts:
        try: cq += [f"{f.rule}:{f.message[:60]}" for f in A.check_query(s, dialect=dialect)]
        except Exception as e: cq.append("CQCRASH " + str(e)[:60])
    faith = tp.faithfulness_issues(sql, stmts + list(o.expressions))
    res.update(misfits=mis, other=other, oos=oos, rt=rt, cq=cq, faith=faith)
    line += f"   misfits={mis} other={other} oos={oos} rt={rt} cq={cq} faith={faith}\n"
    if note: line += f"   note: {note}\n"
    line += "   cam: " + "; ".join(compact(s)[:show] for s in stmts) + "\n"
    return line, res
