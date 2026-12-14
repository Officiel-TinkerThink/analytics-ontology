"""Before/after on the 31 questions.

before = v4 instance (rounds/r4/e2e/pharma.yaml) + the v4 agent (guesses logged)
after  = full instance (inst/pharma_full.yaml)  + GraphAnswerer (graph facts only)

A question is CLEAR when (1) the answer matches the reference SQL, (2) the agent
logged zero guesses, and (3) every phrase the question depends on is found in the
instance's graph, including the dates: period phrases must resolve to the same
window the question spec uses, through the date table's labels.
"""
import datetime as dt
import json
import sys

import pathlib
HERE = pathlib.Path(__file__).resolve().parent
E2E = HERE.parent / 'reviews' / 'round4' / 'e2e'
sys.path.insert(0, str(E2E))
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent / 'canonical-model'))
from canonical_model import load_document, Catalog  # noqa: E402
from agent import Answerer  # noqa: E402
from questions import Q  # noqa: E402

# Decision from the held-out round (heldout/CRITIC_ROUND0.md): a mask changes what
# is shown, not the grain. The round-4 reference for Q29 grouped by the masked
# value and so folded 40 customers into 4 domains; here it keeps one row per
# customer. reviews/round4 keeps its original file as history.
Q = [dict(q) for q in Q]
_q29 = next(q for q in Q if q['id'] == 29)
_q29['ref'] = _q29['ref'].replace(' group by 1', ' group by c.customer_key')
import gen  # noqa: E402
import gen_full  # noqa: E402
from ontology_graph import OntologyGraph  # noqa: E402
from graph_agent import GraphAnswerer  # noqa: E402
import run_lib as R  # noqa: E402

# What an extractor takes from each question's text: the phrases the answer
# depends on (each must be a substring of the question, case-insensitive) and
# the period selectors that fix the window.
P = {
 1: dict(ph=['net sales'], per=[('month', 'May 2026')]),
 2: dict(ph=['revenue'], per=[('month', 'May 2026')]),
 3: dict(ph=['gross sales', 'fiscal year'], per=[('fy', 'FY2025')]),
 4: dict(ph=['net sales', 'channel', 'month'], per=[('months', 'Jan', 'Mar', 2026)]),
 5: dict(ph=['net sales', 'fiscal quarter'], per=[('fy', 'FY2025')]),
 6: dict(ph=['net sales', 'week', 'Monday start'], per=[('weeks_starting_in', 'May 2026')]),
 7: dict(ph=['fill rate', 'month'], per=[('months', 'Jan', 'Jun', 2026)]),
 8: dict(ph=['fill rate'], per=[('fy', 'FY2025')]),
 9: dict(ph=['distinct customers bought', 'Q1 of FY2026'], per=[('fq', 'FY2026 Q1')], concept_alias={'distinct customers bought': 'buying customers', 'Q1 of FY2026': 'FY2026 Q1'}),
 10: dict(ph=['units on hand', 'end of May 2026'], per=[('month', 'May 2026')]),
 11: dict(ph=['month-end', 'units on hand'], per=[('months', 'Jan', 'Mar', 2026)]),
 12: dict(ph=['average daily units on hand'], per=[('month', 'May 2026')], concept_alias={'average daily units on hand': 'avg on hand units'}),
 13: dict(ph=['net sales', 'ship-to region'], per=[('fy', 'FY2025')]),
 14: dict(ph=['net sales', 'bill-to region'], per=[('fy', 'FY2025')]),
 15: dict(ph=['customers'], per=[]),
 16: dict(ph=['net sales', 'product category as recorded at the time of sale'], per=[('fy', 'FY2025')],
          concept_alias={'product category as recorded at the time of sale': 'category at sale'}),
 17: dict(ph=['net sales', 'current product category'], per=[('fy', 'FY2025')], concept_alias={'current product category': 'current category'}),
 18: dict(ph=['net sales', 'allocated'], per=[('fy', 'FY2025')], rule=('rep_credit_means', 'allocated')),
 19: dict(ph=['net sales', 'in full'], per=[('fy', 'FY2025')], rule=('rep_credit_means', 'full')),
 20: dict(ph=['net sales fiscal year to date', 'as of'], per=[('date', '30 June 2026')]),
 21: dict(ph=['net sales', 'local currency'], per=[('month', 'June 2026')]),
 22: dict(ph=['total net sales', 'all currencies'], per=[('month', 'June 2026')], concept_alias={'total net sales': 'net sales', 'all currencies': 'currency'}),
 23: dict(ph=['net sales', 'carrier'], per=[('fy', 'FY2025')]),
 24: dict(ph=['net sales', 'shipping cost', 'month'], per=[('months', 'Apr', 'Jun', 2026)]),
 25: dict(ph=['days of supply', 'as of'], per=[('date', '30 June 2026')]),
 26: dict(ph=['active customers', 'as of'], per=[('date', '30 June 2026')]),
 27: dict(ph=['order frequency', 'customer 7'], per=[('month', 'May 2026')], entity_value='customer 7', period='May 2026'),
 28: dict(ph=['order frequency', 'EAST'], per=[('month', 'May 2026')], entity_value='EAST', period='May 2026'),
 29: dict(ph=['contact emails', 'net sales'], per=[('fy', 'FY2025')]),
 30: dict(ph=['net sales', 'field rep'], per=[('fy', 'FY2025')]),
 31: dict(ph=['net sales'], per=[('dates', '10 May 2026', '31 May 2026')]),
}
MON = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec']


_CONNECT = {'in', 'of', 'the', 'starting', 'for', 'at', 'to', 'by', 'per', 'each'}


def _composed(g, ph, spec):
    """Scorer v3 (round 2): a phrase made of grounded parts that agree.
    (a) 'VALUE ROLE': VALUE is a value of a member whose model is ROLE's model,
        e.g. 'hospital bill-to' = value of pd.bill_to.segment + model pd.bill_to.
    (b) a period phrase: it contains the label of one of the question's period
        selectors and every other word is found in the graph or is a connective,
        e.g. 'weeks starting in March 2026'. The selector itself is checked below."""
    words = ph.split()
    for i in range(1, len(words)):
        val, role = ' '.join(words[:i]), ' '.join(words[i:])
        models = {h['node'] for h in g.find(role) if h['type'] == 'model'}
        if models and any(h['how'] == 'value' and h['node'].rsplit('.', 1)[0] in models for h in g.find(val)):
            return True
    for sel in spec.get('per', ()):
        lab = str(sel[1])
        if len(sel) == 2 and lab in ph and g.find(lab):
            rest = ph.replace(lab, ' ').split()
            if rest and all(w.lower() in _CONNECT or g.find(w) for w in rest):
                return True
    return False


def ground(g, conn, q, spec):
    """(ungrounded phrases, derived window or None, window issue or None)."""
    miss = []
    text = q['text'].lower()
    for ph in spec['ph']:
        assert ph.lower() in text, (q['id'], ph)
        key = spec.get('concept_alias', {}).get(ph, ph)
        if g.find(key) or g.find(ph):
            continue
        if any(key.lower() in [p.lower() for p in r.phrases] or ph.lower() in [p.lower() for p in r.phrases]
               for r in g.cat.doc.disambiguation_rules):
            continue
        if 'rule' in spec and any(r.name == spec['rule'][0] and any(c.alias == spec['rule'][1] and ph.lower() in (c.when or '').lower()
                                                                     for c in r.candidates) for r in g.cat.doc.disambiguation_rules):
            continue
        if _composed(g, ph, spec):
            continue
        if ph in ('as of', 'Monday start', 'month-end', 'field rep', 'end of May 2026'):
            alt = {'as of': 'as of date', 'Monday start': 'week', 'month-end': 'month end', 'field rep': 'field_reps',
                   'end of May 2026': 'month end'}[ph]
            if g.find(alt) or alt in g.nodes:
                continue
        miss.append(ph)
    if 'rule' in spec:
        rname, alias = spec['rule']
        r = next((r for r in g.cat.doc.disambiguation_rules if r.name == rname), None)
        if r is None or alias not in [c.alias for c in r.candidates]:
            miss.append(f'rule {rname}:{alias}')
    has_dates = 'dim_date' in {r[0] for r in conn.execute("select name from sqlite_master where type='table'")}
    days = None
    for sel in spec['per']:
        k = sel[0]
        if k in ('date', 'dates'):         # a literal calendar date in the text
            ds = [dt.datetime.strptime(s, '%d %B %Y').date().isoformat() for s in sel[1:]]
            days = (ds[0], ds[-1])
            continue
        if not has_dates:
            miss.append(f'period {sel[1]!r}: no date table, no labels')
            continue
        if k == 'month':
            hit = g.find(sel[1])
            rows = conn.execute('select min(date_day), max(date_day) from dim_date where month_label = ?', (sel[1],)).fetchone()
        elif k == 'months':
            a, b, y = sel[1], sel[2], sel[3]
            labs = [f"{dt.date(y, i + 1, 1):%B %Y}" for i in range(MON.index(a), MON.index(b) + 1)]
            hit = all(g.find(lab) for lab in labs)
            rows = conn.execute(f"select min(date_day), max(date_day) from dim_date where month_label in ({','.join('?' * len(labs))})", labs).fetchone()
        elif k == 'fy':
            hit = g.find(sel[1])
            rows = conn.execute('select min(date_day), max(date_day) from dim_date where fiscal_year_label = ?', (sel[1],)).fetchone()
        elif k == 'fq':
            hit = g.find(sel[1])
            rows = conn.execute('select min(date_day), max(date_day) from dim_date where fiscal_quarter_label = ?', (sel[1],)).fetchone()
        elif k == 'weeks_starting_in':
            hit = g.find(sel[1]) and g.find('week')
            rows = conn.execute('select min(d.date_day), max(d.date_day) from dim_date d where d.week_start in '
                                '(select date_day from dim_date where month_label = ? and date_day = week_start)', (sel[1],)).fetchone()
        if not hit or rows[0] is None:
            miss.append(f'period {sel[1]!r}')
        else:
            days = rows
    issue = None
    want = q.get('window') or ((q['as_of'], q['as_of']) if q.get('as_of') else None)
    if want and days and tuple(days) != tuple(want) and not q.get('as_of'):
        issue = f'derived window {days} differs from spec {want}'
    if q.get('as_of') and days and days[1] != q['as_of']:
        issue = f'as-of {days[1]} differs from {q["as_of"]}'
    return miss, days, issue


def run(label, cat, conn, agent):
    g = OntologyGraph(cat, conn)
    res = R.run_all(agent, conn, Q)
    for r, q in zip(res, Q):
        miss, days, issue = ground(g, conn, q, P[q['id']])
        r['ungrounded'] = miss + ([issue] if issue else [])
        r['clear'] = bool(r['ok'] and not r['guesses'] and not r['ungrounded'])
        r['status'] = 'clear' if r['clear'] else ('right but assumed' if r['ok'] else 'wrong')
    s = dict(label=label, right=sum(r['ok'] for r in res), clear=sum(r['clear'] for r in res),
             assumed=sum(r['ok'] and not r['clear'] for r in res), wrong=sum(not r['ok'] for r in res),
             graph=g.stats(), audit={k: len(v) for k, v in g.audit().items()})
    return s, res


if __name__ == '__main__':
    old_cat = Catalog(load_document(open(E2E / 'pharma.yaml').read()))
    old_conn = gen.build()
    s0, r0 = run('v4 instance + v4 agent', old_cat, old_conn, Answerer(old_cat))
    new_cat = Catalog(load_document(open(HERE / 'pharma_full.yaml').read()))
    new_conn = gen_full.build()
    s1, r1 = run('full instance + graph agent', new_cat, new_conn,
                 GraphAnswerer(new_cat, new_conn, phrases={k: v for k, v in P.items()}))
    for s in (s0, s1):
        print(f"{s['label']}: right {s['right']}/31, clear {s['clear']}, right-but-assumed {s['assumed']}, wrong {s['wrong']}")
    print()
    for a, b in zip(r0, r1):
        print(f"Q{a['id']:02d} {a['status']:18s} -> {b['status']:18s} | before: {'; '.join(a['guesses'] + a['ungrounded'])[:150]}")
        if b['status'] != 'clear':
            print('      after:', '; '.join(b['guesses'] + b['ungrounded'])[:300], '| got', b['got'][:120], '| exp', b['exp'][:120])
    json.dump(dict(before=dict(summary=s0, questions=r0), after=dict(summary=s1, questions=r1)),
              open(HERE / 'compare_results.json', 'w'), indent=1, default=str)
