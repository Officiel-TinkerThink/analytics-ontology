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

def score(conn, q, o, err=None):
    if q.get('expect') == 'clarify':
        return o is not None and o.kind == 'clarify', (o.clarify if o else err), 'clarify'
    exp = norm(conn.execute(q['ref']).fetchall())
    if o is None: return False, err, exp
    if o.kind != 'rows': return False, f"{o.kind} {o.notes}", exp
    got = norm(o.rows); ok = close(got, exp)
    if not ok and len(got) == len(exp) and all(len(r) > 1 for r in got):
        ok = close(sorted([tuple(sorted(map(str, r))) for r in got]), sorted([tuple(sorted(map(str, r))) for r in exp]))
    return ok, got, exp

def run_all(agent, conn, Q, verbose=False):
    out = []
    for q in Q:
        err = None
        try:
            o = agent.answer(conn, q)
        except Exception as e:
            import traceback
            o = None; err = f"{type(e).__name__}: {str(e)[:300]}"
            if verbose: traceback.print_exc()
        ok, got, exp = score(conn, q, o, err)
        guesses = list(getattr(agent, 'guesses', []) or [])
        out.append(dict(id=q['id'], ok=ok, path=getattr(o, 'path', None), guesses=guesses,
                        evidence=list(getattr(agent, 'evidence', []) or []),
                        notes=getattr(o, 'notes', None), sql=getattr(o, 'sql', None), got=str(got)[:300], exp=str(exp)[:300]))
        if verbose:
            print(f"Q{q['id']:02d} {'PASS' if ok else 'FAIL'} [{getattr(o,'path','-')}] guesses={len(guesses)} {q['trap']}")
            if not ok:
                print('   got', str(got)[:300]); print('   exp', str(exp)[:300]); print('   notes', getattr(o, 'notes', None))
    return out
