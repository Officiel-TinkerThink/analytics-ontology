"""Score the held-out set per tier for both runs.

run A = v4 instance (reviews/round4/e2e/pharma.yaml) + the v4 rule-based agent
run B = full instance (analytics-ontology-instance/pharma_full.yaml) + GraphAnswerer

right  = the answer matches the reference (rows), or the agent asked back
         (clarify), or asked back / refused (refuse_or_clarify)
clear  = right, no guesses logged, and every phrase and period grounded in the graph
Usage: python -I run_heldout.py [--questions MODULE] [--instance PATH] [--out FILE] [--label TEXT]
"""
import argparse, collections, hashlib, json, pathlib, sys

HERE = pathlib.Path(__file__).resolve().parent
ROOT = HERE.parent
INST = ROOT / 'analytics-ontology-instance'
E2E = ROOT / 'reviews' / 'round4' / 'e2e'
for p in (str(HERE), str(INST), str(E2E), str(ROOT / 'canonical-model')):
    sys.path.insert(0, p)
from canonical_model import load_document, Catalog  # noqa: E402
from agent import Answerer  # noqa: E402
import gen, gen_full  # noqa: E402
from ontology_graph import OntologyGraph  # noqa: E402
from graph_agent import GraphAnswerer  # noqa: E402
import run_lib as R  # noqa: E402
import run_compare as C  # noqa: E402
import importlib  # noqa: E402
Q, TIERS = [], []


def spec_of(q):
    s = dict(ph=q['ph'], per=q['per'], concept_alias=q['alias'])
    for k in ('rule', 'entity_value', 'period'):
        if k in q:
            s[k] = q[k]
    return s


def score(conn, q, o, err):
    if q['expect'] == 'clarify':
        return (o is not None and o.kind == 'clarify'), (getattr(o, 'kind', None) or err), 'clarify'
    if q['expect'] == 'refuse_or_clarify':
        return (o is not None and o.kind in ('clarify', 'refused')), (f"{o.kind} {o.notes}" if o else err), 'refuse_or_clarify'
    if o is not None and o.kind in q.get('also', ()):
        return True, f"{o.kind} {o.notes}", f"rows or {'/'.join(q['also'])}"
    ok, got, exp = R.score(conn, q, o, err)
    if not ok and o is not None and o.kind == 'rows' and all(v is None for r in exp for v in r):
        got = R.norm(o.rows)           # no data: an empty answer or all nulls is right, a 0 is not
        ok = all(v is None for r in got for v in r)
    return ok, got, exp


def run_all(agent, conn):
    out = []
    for q in Q:
        err = None
        try:
            o = agent.answer(conn, q)
        except Exception as e:
            o, err = None, f'{type(e).__name__}: {str(e)[:200]}'
        ok, got, exp = score(conn, q, o, err)
        out.append(dict(id=q['id'], tier=q['tier'], ok=ok, kind=getattr(o, 'kind', None), path=getattr(o, 'path', None),
                        guesses=list(getattr(agent, 'guesses', []) or []), notes=getattr(o, 'notes', None),
                        sql=getattr(o, 'sql', None), got=str(got)[:300], exp=str(exp)[:300]))
    return out


def run(label, cat, conn, agent):
    g = OntologyGraph(cat, conn)
    res = run_all(agent, conn)
    for r, q in zip(res, Q):
        miss, days, issue = C.ground(g, conn, q, spec_of(q))
        if r['ok'] and r['kind'] in ('refused', 'clarify'):
            # asking back or refusing about a thing the instance does not have: the
            # missing phrase is the reason, not a gap (scorer v2, applied to every round)
            miss = [m for m in miss if m.startswith('period ') or m.startswith('rule ')]
        r['ungrounded'] = miss + ([issue] if issue else [])
        r['clear'] = bool(r['ok'] and not r['guesses'] and not r['ungrounded'])
        r['status'] = 'clear' if r['clear'] else ('right but assumed' if r['ok'] else 'wrong')
    tiers = {}
    for t in TIERS:
        rs = [r for r in res if r['tier'] == t]
        tiers[t] = dict(n=len(rs), right=sum(r['ok'] for r in rs), clear=sum(r['clear'] for r in rs))
    tot = dict(n=len(res), right=sum(r['ok'] for r in res), clear=sum(r['clear'] for r in res))
    return dict(label=label, tiers=tiers, total=tot), res


def qhash(mod='questions_heldout'):
    return hashlib.sha256((HERE / f'{mod}.py').read_bytes()).hexdigest()


def table(s):
    rows = [f"{s['label']}"]
    for t, v in list(s['tiers'].items()) + [('TOTAL', s['total'])]:
        rows.append(f"  {t:10s} right {v['right']:3d}/{v['n']:<3d} clear {v['clear']:3d}")
    return '\n'.join(rows)


if __name__ == '__main__':
    ap = argparse.ArgumentParser()
    ap.add_argument('--instance', default=str(INST / 'pharma_full.yaml'))
    ap.add_argument('--out', default=str(HERE / 'results_round0.json'))
    ap.add_argument('--label', default='round 0 (baseline)')
    ap.add_argument('--skip-v4', action='store_true')
    ap.add_argument('--questions', default='questions_heldout')
    ap.add_argument('-v', action='store_true')
    a = ap.parse_args()
    _m = importlib.import_module(a.questions)
    Q[:] = _m.Q
    TIERS[:] = _m.TIERS
    out = dict(questions=a.questions, questions_sha256=qhash(a.questions), label=a.label)
    runs = []
    if not a.skip_v4:
        cat = Catalog(load_document(open(E2E / 'pharma.yaml').read()))
        # v4 data plus dim_date and v_order_carrier, which the v4 agent never reads; the references need dim_date
        runs.append(('v4', *run('A: v4 instance + v4 agent', cat, gen_full.build(), Answerer(cat))))
    cat = Catalog(load_document(open(a.instance).read()))
    conn = gen_full.build()
    runs.append(('full', *run('B: full instance + graph agent', cat, conn,
                              GraphAnswerer(cat, conn, phrases={q['id']: spec_of(q) for q in Q}))))
    for key, s, res in runs:
        print(table(s))
        out[key] = dict(summary=s, questions=res)
    if a.v:
        for key, s, res in runs:
            print(f'\n== {s["label"]}: not clear')
            for r in res:
                if not r['clear']:
                    print(f"Q{r['id']} [{r['tier']}] {r['status']}: {'; '.join(r['guesses'] + r['ungrounded'])[:220]}")
                    if not r['ok']:
                        print(f"     got {r['got'][:160]} | exp {r['exp'][:160]}")
    json.dump(out, open(a.out, 'w'), indent=1, default=str)
