import sys, json, traceback
import pathlib
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
from load import cat
from gen import build
from agent import Answerer
from questions import Q

def norm(rows):
    out = []
    for r in rows:
        out.append(tuple(round(float(v), 2) if isinstance(v, (int, float)) and not isinstance(v, bool) else v for v in r))
    return sorted(out, key=lambda r: tuple(str(x) for x in r))

def close(a, b):
    if len(a) != len(b): return False
    for ra, rb in zip(a, b):
        if len(ra) != len(rb): return False
        for x, y in zip(ra, rb):
            if isinstance(x, float) and isinstance(y, float):
                if abs(x - y) > max(0.011, 1e-6 * abs(y)): return False
            elif x != y: return False
    return True

conn = build()
ag = Answerer(cat)
results = []
only = set(int(a) for a in sys.argv[1:])
for q in Q:
    if only and q['id'] not in only: continue
    try:
        o = ag.answer(conn, q)
    except Exception as e:
        o = None; err = f"{type(e).__name__}: {str(e)[:300]}"
    if q.get('expect') == 'clarify':
        ok = o is not None and o.kind == 'clarify'
        got = o.clarify if o else err
        exp = 'clarify'
    else:
        exp = norm(conn.execute(q['ref']).fetchall())
        if o is None: ok, got = False, err
        elif o.kind != 'rows': ok, got = False, f"{o.kind} {o.notes}"
        else:
            got = norm(o.rows); ok = close(got, exp)
            if not ok and len(got)==len(exp) and all(len(r)>1 for r in got):   # agent may order columns differently (keys)
                ok = close(sorted([tuple(sorted(map(str,r))) for r in got]), sorted([tuple(sorted(map(str,r))) for r in exp]))
    results.append(dict(id=q['id'], ok=ok, path=getattr(o, 'path', None), notes=getattr(o, 'notes', None), sql=getattr(o, 'sql', None), got=str(got)[:300], exp=str(exp)[:300]))
    print(f"Q{q['id']:02d} {'PASS' if ok else 'FAIL'} [{getattr(o,'path','-')}] {q['trap']}")
    if not ok or len(only)>0:
        print('   got', str(got)[:300]); print('   exp', str(exp)[:300]); print('   notes', getattr(o,'notes',None)); print('   sql', (getattr(o,'sql',None) or '')[:600])
print(sum(r['ok'] for r in results), '/', len(results))
json.dump(results, open(pathlib.Path(__file__).resolve().parent / 'results.json', 'w'), indent=1, default=str)
