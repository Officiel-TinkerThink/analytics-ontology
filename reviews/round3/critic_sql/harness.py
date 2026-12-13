import sys, json, ast
sys.path.insert(0, "/root/rounds/r3/critic_sql"); sys.path.insert(0, "/root/rounds/r3/canonical-model")
from render_v3 import R, Unsupported, norm2, tree_diff
from canonical_model.parse_sql import parse_detailed
from canonical_model import sql as S, analysis as A
import sqlglot

def compact(o, depth=0):
    d = o.model_dump(exclude_defaults=True, exclude_none=True, mode="json") if hasattr(o, "model_dump") else o
    def strip(x):
        if isinstance(x, dict):
            return {k: strip(v) for k, v in x.items() if k not in ("extensions",) and v not in ((), [], {}, None)}
        if isinstance(x, list): return [strip(v) for v in x]
        return x
    return json.dumps(strip(d), separators=(",", ":"))

def run(pid, dialect, sql, note="", show=900):
    o = parse_detailed(sql, dialect)
    line = f"== {pid} [{dialect}] {sql}\n"
    if o.sqlglot_error:
        return line + f"   SQLGLOT_ERROR {o.sqlglot_error[:150]}\n"
    mis = [f"{m.code}({m.how}): {m.snippet[:60]}" for m in o.misfits]
    stmts = o.statements
    other = [s.statement_type for s in stmts if isinstance(s, S.OtherStatement)]
    rt = "-"
    try:
        r = R(dialect); txt = "; ".join(r.stmt(s) for s in stmts if not isinstance(s, S.OtherStatement))
        orig = [norm2(t) for t in sqlglot.parse(sql, read=dialect) if t is not None]
        back = [norm2(t) for t in sqlglot.parse(txt, read=dialect) if t is not None]
        td = next((tree_diff(x, y) for x, y in zip(orig, back) if tree_diff(x, y)), None)
        rt = "same" if td is None and len(orig) == len(back) else f"DIFF {td}"
    except Unsupported as e:
        rt = f"unrendered({e})"
    except Exception as e:
        rt = f"rterr({type(e).__name__}: {str(e)[:60]})"
    cq = []
    for s in stmts:
        try: cq += [f"{f.rule}:{f.message[:60]}" for f in A.check_query(s)]
        except Exception as e: cq.append("CQCRASH " + str(e)[:60])
    line += f"   misfits={mis} other={other} rt={rt} cq={cq}\n"
    if note: line += f"   note: {note}\n"
    line += "   cam: " + "; ".join(compact(s)[:show] for s in stmts) + "\n"
    return line
