"""Verified queries in the full pharma instance: results (vq_tests.yaml), staleness,
the graph walk ("how is this metric used?"), the VQ-first agent and token
sizes. Run: python -I -m pytest -q test_vq.py"""
import copy, json, pathlib, sys
import pytest
import yaml
HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE)); sys.path.insert(0, str(HERE.parent / 'canonical-model'))
from canonical_model import load_document, Catalog  # noqa: E402
from canonical_model.knowledge import KnowledgeIndex, knowledge_finding_records  # noqa: E402
import gen_full  # noqa: E402
from ontology_graph import OntologyGraph  # noqa: E402
from vq_runtime import VQAgent, VQRuntime, SERVED  # noqa: E402

RAW = yaml.safe_load(open(HERE / 'pharma_full.yaml'))
RAW_BY = {v['name']: v for v in RAW['verified_queries']}
DOC = load_document(open(HERE / 'pharma_full.yaml').read())
CAT = Catalog(DOC)
CONN = gen_full.build()
G = OntologyGraph(CAT, CONN)
RT = VQRuntime(DOC, CAT, CONN)
AG = VQAgent(DOC, CAT, CONN, graph=G, runtime=RT)
VQS = {v.name: v for v in DOC.verified_queries}


def tok(x):
    """Rough token count: 4 characters a token, compact JSON for dicts."""
    s = x if isinstance(x, str) else json.dumps(x, separators=(',', ':'))
    return len(s) // 4


def findings(doc):
    return [(f.rule, f.message) for f in knowledge_finding_records(KnowledgeIndex(doc), doc)]


# ---------------------------------------------------------------- tests file
from canonical_model.verified import VQTestSuite, resolve_period  # noqa: E402
import datetime as _dt  # noqa: E402
NOW = _dt.date(2026, 6, 30)
SUITE = VQTestSuite(**yaml.safe_load(open(HERE / 'vq_tests.yaml')))


def test_test_file_fits_the_vqs():
    assert SUITE.problems(VQS) == []
    assert {c.query for c in SUITE.cases} == set(VQS)          # every VQ is tested


def test_no_results_inside_vqs():
    # no expected value from the test file appears anywhere in a stored VQ, its card or the graph
    values = {json.dumps(v) for c in SUITE.cases for r in (c.rows or ()) for v in r
              if isinstance(v, float) and not v.is_integer()}           # amounts like 570105.35, not 1.0
    graph = (HERE / 'pharma_full_graph.json').read_text()
    for raw in RAW['verified_queries']:
        stored, card = json.dumps(raw), VQS[raw['name']].card()
        assert 'golden' not in raw and not any(v in stored or v in card for v in values), raw['name']
    assert not any(f'"{v}"' in graph or f':{v},' in graph for v in values)


@pytest.mark.parametrize('name', sorted(VQS))
def test_vq_results_still_hold(name):
    vq = VQS[name]
    for g in SUITE.for_query(name):
        given = {b.parameter: b.value for b in g.bindings}
        rt = RT if g.now == RT.as_of else VQRuntime(DOC, CAT, CONN, as_of=g.now)
        o = rt.run(vq, given, g.principal, check_servable=False)
        assert o.kind == 'rows', (name, g.name, o.notes)
        rows = o.parts[g.part][1] if g.part else o.rows
        if g.rows is not None:
            got = sorted(tuple(r) for r in rows)
            want = sorted(tuple(r) for r in g.rows)
            assert len(got) == len(want), (name, g.name)
            for a, b in zip(got, want):
                for x, y in zip(a, b):
                    if isinstance(y, float):
                        assert abs(x - y) <= (g.tolerance or 1e-6) * max(1, abs(y)), (name, g.name, a, b)
                    else:
                        assert x == y, (name, g.name, a, b)
        else:
            assert len(rows) == g.row_count, (name, g.name)


def test_every_served_vq_is_signed_and_current():
    for vq in VQS.values():
        if vq.status.value in SERVED:
            assert vq.verification.content_hash == vq.content_hash(), vq.name
            assert vq.verification.definitions_hash == RT.definitions_hash(vq), vq.name
            assert RT.servable(vq) == [], vq.name
    assert not [f for f in findings(DOC) if f[0].startswith('VQ')]


def test_changing_a_definition_makes_its_vqs_stale():
    d = copy.deepcopy(RAW)
    m = next(x for x in d['projects'][0]['models'] if x['name'] == 'order_lines')
    ns = next(x for x in m['measures'] if x['name'] == 'net_sales')
    ns['function'] = 'avg'
    doc = load_document(yaml.safe_dump(d, sort_keys=False))
    stale = {msg.split()[2].rstrip(':') for code, msg in findings(doc) if code == 'VQ02'}
    users = {r['vq'] for r in G.usage('pd.order_lines.net_sales')['verified_queries']}
    assert users <= stale and 'fill_rate_by_channel' not in stale
    rt = VQRuntime(doc, Catalog(doc), CONN)
    assert any('stale' in m for m in rt.servable(next(v for v in doc.verified_queries if v.name == 'net_sales_by_region')))


def test_renaming_a_label_does_not_stale():
    d = copy.deepcopy(RAW)
    m = next(x for x in d['projects'][0]['models'] if x['name'] == 'order_lines')
    ns = next(x for x in m['measures'] if x['name'] == 'net_sales')
    ns['label'] = 'Net sales (USD)'
    doc = load_document(yaml.safe_dump(d, sort_keys=False))
    assert not [f for f in findings(doc) if f[0] == 'VQ02']


def test_a_decision_must_pick_a_real_candidate():
    d = copy.deepcopy(RAW)
    vq = next(v for v in d['verified_queries'] if v['name'] == 'net_sales_by_rep_allocated')
    vq['decisions'][0]['candidate'] = 'sold_to'
    # an edit after signing loads, is reported, and the VQ is withdrawn
    doc = load_document(yaml.safe_dump(d, sort_keys=False))
    got = findings(doc)
    assert any(c == 'VQ01' and 'sold_to' in m for c, m in got)
    assert any(c == 'VQ05' and 'net_sales_by_rep_allocated' in m for c, m in got)
    rt = VQRuntime(doc, Catalog(doc), CONN)
    assert 'edited after it was signed' in ' '.join(rt.servable(rt.vqs['net_sales_by_rep_allocated']))


def test_a_stated_decision_the_parts_already_make_is_reported():
    d = copy.deepcopy(RAW)
    vq = next(v for v in d['verified_queries'] if v['name'] == 'aov_by_segment')
    vq['decisions'] = [{'rule': 'customer_means', 'candidate': 'ship_to'}]
    assert any(c == 'VQ04' and 'aov_by_segment' in m for c, m in findings(load_document(yaml.safe_dump(d, sort_keys=False))))
    vq['decisions'] = [{'rule': 'customer_means', 'candidate': 'bill_to'}]
    assert any(c == 'VQ04' and 'aov_by_segment' in m for c, m in findings(load_document(yaml.safe_dump(d, sort_keys=False))))


def test_a_served_vq_cannot_reuse_a_retired_one():
    d = copy.deepcopy(RAW)
    first = next(v for v in d['verified_queries'] if v['name'] == 'customer_first_order')
    first['stewardship']['lifecycle'].update(status='deprecated', deprecation={'reason': 'test'})
    doc = load_document(yaml.safe_dump(d, sort_keys=False))
    assert any(c == 'VQ03' and 'cohort_retention_90d' in m for c, m in findings(doc))


# ------------------------------------------------------------- graph walk
def test_vq_edges_are_typed_and_have_inverses():
    kinds = set(G.VQ_EDGES)
    for p in G.vq_paths:
        for e in G.out[p]:
            if e['edge'] not in kinds:
                assert e['edge'] in ('owner', 'replaced_by'), (p, e)
    # parameters and steps are part of the VQ node, not nodes of their own
    assert not [n for n in G.nodes if G._in_vq(n) and n not in G.vq_paths]


def test_no_edges_from_a_vq_to_tables():
    for p in G.vq_paths:
        for e in G.out[p]:
            if G.nodes[e['to']]['type'] in ('facttable', 'dimensiontable', 'table', 'view') or \
                    (G.nodes[e['to']]['type'] == 'model' and e['edge'] not in ('decides', 'rules_out')):
                pytest.fail(f'{p} -> {e["to"]}')
            if e['edge'] == 'reads':
                assert G.nodes[e['to']]['type'] == 'column'


def test_how_is_net_sales_used():
    u = G.usage('pd.order_lines.net_sales')
    names = {r['vq'] for r in u['verified_queries']}
    assert {'net_sales_by_region', 'top_customers_by_net_sales', 'category_share_at_sale',
            'net_sales_by_rep_allocated', 'net_sales_share_by_region'} <= names
    # measures built on net sales count too (average order value, fiscal year to date)
    roles = {r['vq']: r['as'] for r in u['verified_queries']}
    assert roles['aov_by_segment'] == ['used_in'] and roles['net_sales_fiscal_ytd'] == ['used_in']
    assert 'net_sales_by_region_v1' not in names          # deprecated: hidden by default
    assert 'net_sales_by_region_v1' in {r['vq'] for r in G.usage('pd.order_lines.net_sales', include_retired=True)['verified_queries']}
    row = next(r for r in u['verified_queries'] if r['vq'] == 'net_sales_by_region')
    assert row['as'] == ['answered_by'] and 'pd.ship_to.region' in row['with']
    assert 'customer_means=ship_to' in row['means']        # a rule that says ask: worth a line
    assert 'revenue_means=net' not in row['means']        # the rule's default: one hop away, not repeated
    assert 'status' not in row                             # shown only when not served
    assert tok(u) < 70 * len(u['verified_queries'])


def test_walk_measure_to_vq_to_rule_and_back():
    # measure -> a VQ that answers it -> the rule it decides -> every VQ deciding that rule
    vqs = [e['from'] for e in G.inc['pd.order_lines.net_sales'] if e['edge'] == 'answers']
    rules = {e['to'] for v in vqs for e in G.out[v] if e['edge'] == 'decides'}
    assert {'customer_means', 'revenue_means', 'rep_credit_means', 'category_means'} <= rules
    deciders = {r['vq'] for r in G.usage('customer_means')['verified_queries']}
    assert {'aov_by_segment', 'customer_first_order'} <= deciders
    # meanings it rules out are derived from the rule, never written on the VQ
    out = {(e['edge'], e['to']) for e in G.out['net_sales_by_region']}
    assert ('rules_out', 'gross_sales') in out and ('rules_out', 'pd.bill_to') in out
    assert not RAW_BY['net_sales_by_region'].get('not_for') and not RAW_BY['net_sales_by_region'].get('decisions')
    # a stated near miss walks to the VQ to use instead
    assert ('redirects_to', 'running_net_sales_fiscal_year') in {(e['edge'], e['to']) for e in G.out['monthly_net_sales_trend']}


def test_raw_sql_vq_is_reached_through_its_columns():
    # cohort_retention_90d names no semantic member; its SQL reads columns that members read
    roles = {r['vq']: r['as'] for r in G.usage('pd.ship_to.customer_id')['verified_queries']}
    assert roles.get('cohort_retention_90d') == ['read_by (its column)']
    assert ('reuses', 'customer_first_order') in {(e['edge'], e['to']) for e in G.out['cohort_retention_90d']}


def test_policies_know_which_vqs_they_govern():
    # derived from what each VQ touches; no VQ states a policy
    rls = {r['vq'] for r in G.usage('reps_see_own_region')['verified_queries']}
    assert {'net_sales_by_region', 'customer_contacts', 'cohort_retention_90d', 'days_to_ship_by_carrier'} <= rls
    assert 'days_of_supply_as_of' in rls                 # its units shipped are order lines
    assert {r['vq'] for r in G.usage('mask_contact_email')['verified_queries']} == {'customer_contacts'}
    assert all(r['as'] == ['governs'] for r in G.usage('mask_contact_email')['verified_queries'])


def test_search_finds_vqs_by_paraphrase():
    hits = [h['node'] for h in G.find('Top 10 customers')]
    assert 'top_customers_by_net_sales' in hits


# ------------------------------------------------------------- token sizes
def test_compact_views():
    for vq in VQS.values():
        assert tok(vq.hit()) < 48, vq.name
        assert tok(vq.card()) < 170, (vq.name, tok(vq.card()))
        assert 'SELECT' not in vq.card().upper().split('DETAIL')[0], vq.name
    # the default view is a fraction of the stored VQ
    full = sum(tok(json.dumps(v.model_dump(mode='json', exclude_none=True))) for v in VQS.values())
    cards = sum(tok(v.card()) for v in VQS.values())
    assert cards < full / 3, (cards, full)


# ---------------------------------------------------------------- agent
def ask(**i):
    i.setdefault('principal', 'finance_lead')
    return AG.answer(i)


def test_agent_answers_from_the_matching_vq():
    o = ask(text='net sales by region last fiscal year', measures=['pd.order_lines.net_sales'],
            dims=['pd.ship_to.region'], period='FY2025')
    assert o.kind == 'rows' and o.vq == 'net_sales_by_region' and len(o.rows) == 4
    assert o.provenance['policies_applied'] == []


def test_agent_applies_row_security_from_the_vq():
    o = ask(text='net sales by region', measures=['pd.order_lines.net_sales'], dims=['pd.ship_to.region'],
            period='FY2025', principal='rep_east')
    assert o.kind == 'rows' and [r[0] for r in o.rows] == ['EAST']
    assert o.provenance['policies_applied'] == ['reps_see_own_region']


def test_agent_does_not_serve_a_near_miss():
    o = ask(text='gross sales by region', measures=['pd.order_lines.gross_sales'], dims=['pd.ship_to.region'],
            period='FY2025')
    assert o.kind == 'no_match' and 'net_sales_by_region' in o.notes[0]
    o = ask(text='net sales by bill-to region', measures=['pd.order_lines.net_sales'], dims=['pd.bill_to.region'],
            period='FY2025')
    assert o.vq == 'net_sales_by_chosen_grouping'      # the deprecated bill-to v1 is never served; the grouping VQ is


def test_agent_refuses_what_a_vq_says_to_refuse():
    o = ask(text='on time fill rate by channel', measures=['pd.fill_rate'], dims=['pd.order_lines.channel'],
            period='2026-Q1')
    assert o.kind == 'refused'


def test_agent_asks_when_the_rule_says_ask():
    o = ask(text='net sales by rep', measures=['pd.order_lines.net_sales'], dims=['pd.sales_reps.rep_name'],
            period='2026-Q1')
    assert o.kind == 'ask' and 'rep_credit_means' in o.ask
    o = ask(text='net sales by rep, allocated', measures=['pd.order_lines.net_sales'], dims=['pd.sales_reps.rep_name'],
            period='2026-Q1', picks={'rep_credit_means': 'allocated'})
    assert o.kind == 'rows' and o.vq == 'net_sales_by_rep_allocated'
    o = ask(text='net sales by rep in full', measures=['pd.order_lines.net_sales'], dims=['pd.sales_reps.rep_name'],
            period='2026-Q1', picks={'rep_credit_means': 'full'})
    assert o.kind == 'no_match'                          # the VQ answers allocated only


def test_agent_masks_and_refuses_per_principal():
    o = ask(text='customer contacts', dims=['pd.ship_to.customer_id', 'pd.ship_to.customer_name',
                                            'pd.ship_to.segment', 'pd.ship_to.contact_email'], principal='sales_analyst')
    # "customer" is ambiguous and the rule says ask; this wording is not one the signer read
    assert o.kind == 'ask' and 'customer_means' in o.ask
    o = ask(text='Customer contact list', dims=['pd.ship_to.customer_id', 'pd.ship_to.customer_name',
                                                'pd.ship_to.segment', 'pd.ship_to.contact_email'], principal='sales_analyst')
    assert o.kind == 'rows'              # a signed paraphrase carries the signed meaning
    o = ask(text='Who are the contacts for our customers?', dims=['pd.ship_to.customer_id', 'pd.ship_to.customer_name',
                                                'pd.ship_to.segment', 'pd.ship_to.contact_email'], principal='sales_analyst')
    assert o.kind == 'rows' and all(r[3].startswith('***@') for r in o.rows)
    o = ask(text='customer contacts', dims=['pd.ship_to.customer_id', 'pd.ship_to.customer_name',
                                            'pd.ship_to.segment', 'pd.ship_to.contact_email'], principal='privacy_officer',
            picks={'customer_means': 'ship_to'})
    assert o.kind == 'rows' and not any(r[3].startswith('***@') for r in o.rows)
    o = ask(text='days of supply', measures=['pd.days_of_supply'], dims=[], as_of='2026-06-30', principal='rep_east')
    assert o.kind == 'refused'


def test_top_n_keeps_ties_and_limits():
    o = ask(text='top 3 customers by net sales', measures=['pd.order_lines.net_sales'],
            dims=['pd.ship_to.customer_id', 'pd.ship_to.customer_name'], n=3, period='2026-Q1',
            picks={'customer_means': 'ship_to'})
    assert o.kind == 'rows' and 3 <= len(o.rows) <= 4


# ------------------------------------------------------- source security
from secure_sql import Refused, SourceSecurity  # noqa: E402


def secured_rows(sql, who):
    return CONN.execute(SourceSecurity(RT, who, CONN).secure(sql)).fetchall()


def test_security_is_applied_at_the_source_for_any_sql():
    # a raw read of the customer table, every spelling, sees only the caller's region
    for sql in ('SELECT DISTINCT region FROM dim_customer',
                'SELECT DISTINCT c.region FROM "dim_customer" AS c',
                'SELECT DISTINCT region FROM (SELECT * FROM dim_customer)',
                'WITH x AS (SELECT region FROM dim_customer) SELECT DISTINCT region FROM x'):
        assert secured_rows(sql, 'rep_east') == [('EAST',)], sql
    # facts that belong to a customer are limited through their key
    total = secured_rows('SELECT COUNT(*) FROM fct_order_line', 'rep_east')[0][0]
    east = CONN.execute("SELECT COUNT(*) FROM fct_order_line l JOIN dim_customer c ON c.customer_key = l.ship_to_customer_key "
                        "WHERE c.region = 'EAST'").fetchone()[0]
    assert total == east
    # masks follow the column wherever it is read, SELECT * included
    assert all(r[0].startswith('***@') for r in secured_rows('SELECT contact_email FROM (SELECT * FROM dim_customer)', 'sales_analyst'))
    assert not secured_rows("SELECT 1 FROM dim_customer WHERE contact_email LIKE '***%'", 'privacy_officer')


def test_security_fails_closed():
    for sql, why in (('SELECT * FROM fct_inventory_daily', 'cannot be limited'),
                     ('WITH dim_customer AS (SELECT 1 AS region) SELECT * FROM dim_customer', 'named like the table'),
                     ('SELECT * FROM some_unknown_table', 'not described')):
        with pytest.raises(Refused, match=why):
            SourceSecurity(RT, 'rep_east', CONN).secure(sql)
    # nobody governed: SQL runs as written
    assert SourceSecurity(RT, 'finance_lead', CONN).secure('SELECT * FROM fct_inventory_daily') == 'SELECT * FROM fct_inventory_daily'



def test_agent_asks_back_a_period_it_cannot_read():
    o = ask(text='net sales by region', measures=['pd.order_lines.net_sales'], dims=['pd.ship_to.region'], period='last blue moon')
    assert o.kind == 'ask' and o.ask


def test_a_list_fits_when_fewer_columns_are_asked():
    o = ask(text='Customer contact list', dims=['pd.ship_to.customer_id', 'pd.ship_to.contact_email'], principal='privacy_officer',
            picks={'customer_means': 'ship_to'})
    assert o.kind == 'rows' and o.vq == 'customer_contacts'


def test_access_refusals_are_final_and_others_fall_through():
    # the regional caller is refused stock: no other VQ or the fallback is tried around it
    o = ask(text='How many days of supply do we have?', measures=['pd.days_of_supply'], dims=[], as_of='2026-06-30',
            principal='rep_east')
    assert o.kind == 'refused' and o.notes[0].startswith('ACCESS')


# ---------------------------------------------------------------- gaps closed in round 5
def run(name, who=None, **given):
    return RT.run(VQS[name], given, who)


def test_grouping_the_caller_picks():
    by = {c: run('net_sales_by_chosen_grouping', period='FY2025', by=c) for c in
          ('bill_to.region', 'order_lines.channel', 'month', 'quarter')}
    assert all(o.kind == 'rows' for o in by.values()), {k: o.notes for k, o in by.items()}
    totals = {k: round(sum(r[-1] for r in o.rows), 2) for k, o in by.items()}
    assert len(set(totals.values())) == 1                       # every grouping splits the same total
    assert by['month'].columns == ['by', 'net_sales'] and len(by['month'].rows) == 12
    assert len(by['quarter'].rows) == 4 and len(by['order_lines.channel'].rows) == 3
    assert run('net_sales_by_chosen_grouping', period='FY2025').kind == 'ask'     # no default: the caller picks
    # ship-to region is net_sales_by_region's question: not offered here, so one question has one VQ
    for bad in ('ship_to.region', 'region', 'channel', 'segment', 'week', 'pd.products.category'):
        assert run('net_sales_by_chosen_grouping', period='FY2025', by=bad).kind == 'no_match', bad
    # the agent picks the grouping from the question
    o = ask(text='net sales by channel', measures=['pd.order_lines.net_sales'], dims=['pd.order_lines.channel'], period='FY2025')
    assert o.kind == 'rows' and o.vq == 'net_sales_by_chosen_grouping' and len(o.rows) == 3
    o = ask(text='net sales per quarter', measures=['pd.order_lines.net_sales'], time_grain='quarter', period='FY2025')
    assert o.kind == 'rows' and o.vq == 'net_sales_by_chosen_grouping' and len(o.rows) == 4
    o = ask(text='net sales by region', measures=['pd.order_lines.net_sales'], dims=['pd.ship_to.region'], period='FY2025')
    assert o.vq == 'net_sales_by_region'                          # the exact VQ still wins
    o = ask(text='net sales by segment', measures=['pd.order_lines.net_sales'], dims=['pd.ship_to.segment'], period='FY2025')
    assert o.vq != 'net_sales_by_chosen_grouping'                 # segment is not offered
    # a grouping takes one choice: a dimension AND a time grain is not this VQ's question
    o = ask(text='net sales by channel per quarter', measures=['pd.order_lines.net_sales'],
            dims=['pd.order_lines.channel'], time_grain='quarter', period='FY2025')
    assert o.vq != 'net_sales_by_chosen_grouping' or o.kind != 'rows', o.notes
    # a time grain must be the VQ's own: a monthly trend does not answer "per quarter" or "per week"
    for g in ('quarter', 'week', 'year'):
        o = ask(text=f'net sales per {g}', measures=['pd.order_lines.net_sales'], time_grain=g, period='FY2025')
        assert o.vq != 'monthly_net_sales_trend', (g, o.vq)


def test_grouping_format_rules():
    from canonical_model.verified import VQParameter
    with pytest.raises(Exception, match='offers nothing'):
        VQParameter(name='by', type='grouping')
    with pytest.raises(Exception, match='not time grains'):
        VQParameter(name='by', type='grouping', grains=['span'])
    with pytest.raises(Exception, match='only a grouping offers choices'):
        VQParameter(name='r', type='member', binds='pd.ship_to.region', choices=['pd.ship_to.region'])
    sq = dict(RAW_BY['net_sales_by_chosen_grouping'])
    two = dict(sq, parameters=sq['parameters'] + [{'name': 'by2', 'type': 'grouping', 'grains': ['month']}])
    with pytest.raises(Exception, match='one grouping parameter'):
        type(VQS['net_sales_by_region'])(**{k: v for k, v in two.items() if k not in ('verification', 'stewardship')})
    sqlvq = dict(RAW_BY['days_to_ship_by_carrier'])
    sqlvq['parameters'] = sqlvq['parameters'] + [{'name': 'by', 'type': 'grouping', 'grains': ['month']}]
    with pytest.raises(Exception, match='needs a governed query'):
        type(VQS['net_sales_by_region'])(**{k: v for k, v in sqlvq.items() if k not in ('verification', 'stewardship')})


def test_small_groups_are_hidden():
    from canonical_model.verified import SmallCounts, hide_small
    for period in ('2026-02', '2026-05', '2026-04'):
        o = run('customers_by_region_and_segment', period=period)
        assert o.kind == 'rows' and o.rows and all(r[2] >= 4 for r in o.rows)
        assert any('hidden' in n for n in o.notes)
    o = run('customers_by_region_and_segment', 'rep_east', period='2026-02')
    assert o.rows and all(r[0] == 'EAST' and r[2] >= 4 for r in o.rows)
    # two answers cannot be subtracted: one month at a time, never a span, a quarter or a year
    for period in ('2025-09-01..2026-03-31', '2026-Q1', 'FY2025', 'trailing_3_months', 'mtd'):
        assert run('customers_by_region_and_segment', period=period).kind == 'no_match', period
    # a hidden row cannot be worked out as a group total minus the rest: in every region and every
    # segment that hides a row, at least two rows are hidden
    # (a group of one row is its own total, which other VQs publish anyway: no count is shown for it)
    months = [f'{y}-{m:02d}' for y, m in [(2025, m) for m in range(4, 13)] + [(2026, m) for m in range(1, 6)]]
    for month, who in [(m, w) for m in months for w in (None, 'rep_east')]:
        a, b = resolve_period(month, NOW)  # a month does not depend on today
        full = CONN.execute(f"""SELECT c.region, c.segment FROM fct_order_line l
            JOIN dim_customer c ON c.customer_key = l.ship_to_customer_key
            WHERE l.order_date BETWEEN '{a}' AND '{b}' {"AND c.region = 'EAST'" if who else ''} GROUP BY 1, 2""").fetchall()
        o = run('customers_by_region_and_segment', who, period=month)
        shown = {(r[0], r[1]) for r in o.rows}
        assert shown <= set(full) and all(r[2] >= 4 for r in o.rows), month
        for i in (0, 1):
            for v in {r[i] for r in full}:
                group = [r for r in full if r[i] == v]
                assert len([r for r in group if r not in shown]) != 1 or len(group) == 1, (month, who, v)
    # one small row alone is never hidden alone: the next smallest goes too (no total minus the rest)
    kept, n = hide_small([('E', 'x', 1), ('E', 'y', 9), ('E', 'z', 8), ('W', 'x', 9), ('W', 'y', 9)],
                         ['r', 's', 'n'], SmallCounts(column='n', minimum=3), labels=('r', 's'))
    assert (n, kept) == (5, [])         # hiding E/x forces W/x (segment x), then W/y (region W), then E/y (segment y)
    kept, n = hide_small([('E', 'x', 1), ('E', 'y', 2), ('E', 'z', 9), ('W', 'x', 1), ('W', 'y', 2), ('W', 'z', 9)],
                         ['r', 's', 'n'], SmallCounts(column='n', minimum=3), labels=('r', 's'))
    assert (n, kept) == (4, [('E', 'z', 9), ('W', 'z', 9)])      # two hidden in every region and segment: no cascade
    rows = [('a', 2), ('b', 9), ('c', 5), ('d', 7)]
    kept, n = hide_small(rows, ['k', 'n'], SmallCounts(column='n', minimum=3))
    assert n == 2 and kept == [('b', 9), ('d', 7)]
    kept, n = hide_small([('a', 1), ('b', 2), ('c', 8)], ['k', 'n'], SmallCounts(column='n', minimum=3))
    assert n == 2 and kept == [('c', 8)]
    assert hide_small([('a', 1)], ['k', 'n'], SmallCounts(column='n', minimum=3)) == ([], 1)
    with pytest.raises(Exception, match='greater than or equal'):
        SmallCounts(column='n', minimum=1)                       # hiding singletons only is no protection
    raw = dict(RAW_BY['customers_by_region_and_segment'])
    make = lambda **kw: type(VQS['net_sales_by_region'])(**{k: v for k, v in dict(raw, **kw).items()
                                                            if k not in ('verification', 'stewardship')})
    with pytest.raises(Exception, match='one period of one grain'):
        make(parameters=[{'name': 'period', 'type': 'period', 'default': 'last_full_month'}])
    with pytest.raises(Exception, match='one period of one grain'):
        make(parameters=raw['parameters'] + [{'name': 'seg', 'type': 'member', 'binds': 'pd.ship_to.segment',
                                              'default': 'all', 'multiple': True}])


def test_answer_in_parts():
    o = run('sales_overview', period='FY2025')
    assert o.kind == 'rows' and set(o.parts) == {'by_region', 'top_products'}
    cols, regions = o.parts['by_region']
    assert cols == ['region', 'net_sales'] and len(regions) == 4
    assert round(sum(r[1] for r in regions), 2) == round(o.rows[0][0], 2)     # the parts agree with the total
    assert o.parts['top_products'][0] == ['product_id', 'net_sales'] and len(o.parts['top_products'][1]) == 3
    rep = run('sales_overview', 'rep_east', period='FY2025')                    # every part is secured
    assert [r[0] for r in rep.parts['by_region'][1]] == ['EAST']
    assert round(rep.rows[0][0], 2) == round(rep.parts['by_region'][1][0][1], 2)
    assert 'Step 1 by_region (part)' in VQS['sales_overview'].card()
    bad = dict(RAW_BY['sales_overview'])
    bad['steps'] = [dict(s) for s in bad['steps']]
    bad['steps'][1].pop('result')
    with pytest.raises(Exception, match='state its result'):
        type(VQS['sales_overview'])(**{k: v for k, v in bad.items() if k not in ('verification', 'stewardship')})


def test_columns_from_the_data():
    from canonical_model.verified import Pivot, pivot_rows
    o = run('net_sales_region_by_channel', period='FY2025')
    assert o.kind == 'rows' and o.columns == ['region', 'clinic', 'hospital', 'pharmacy'] and len(o.rows) == 4
    long = CONN.execute("SELECT ROUND(SUM(net_amount_usd), 2) FROM fct_order_line WHERE order_date BETWEEN '2025-04-01' AND '2026-03-31'").fetchone()[0]
    assert round(sum(v for r in o.rows for v in r[1:] if v), 2) == long
    cols, rows = pivot_rows([('E', 'x', 1), ('E', 'y', 2), ('W', 'x', 3)], ['r', 'c', 'v'], Pivot(column='c', value='v'))
    assert cols == ['r', 'x', 'y'] and rows == [('E', 1, 2), ('W', 3, None)]       # a missing cell is empty, not 0
    with pytest.raises(ValueError, match='at most 1'):
        pivot_rows([('E', 'x', 1), ('E', 'y', 2)], ['r', 'c', 'v'], Pivot(column='c', value='v', max_columns=1))


def test_field_rep_keeps_bill_to_rows_of_their_shipments():
    ship = run('net_sales_by_region', 'rep_east', period='FY2025')
    bill = run('net_sales_by_chosen_grouping', 'rep_east', period='FY2025', by='bill_to.region')
    assert round(sum(r[-1] for r in bill.rows), 2) == round(sum(r[-1] for r in ship.rows), 2)
    assert {r[0] for r in bill.rows} > {'EAST'}                  # orders shipped east, billed elsewhere, are kept
    truth = CONN.execute("""SELECT b.region, ROUND(SUM(l.net_amount_usd), 2) FROM fct_order_line l
        JOIN dim_customer s ON s.customer_key = l.ship_to_customer_key JOIN dim_customer b ON b.customer_key = l.bill_to_customer_key
        WHERE s.region = 'EAST' AND l.order_date BETWEEN '2025-04-01' AND '2026-03-31' GROUP BY 1 ORDER BY 1""").fetchall()
    assert sorted((r[0], round(r[1], 2)) for r in bill.rows) == truth
    # raw SQL: the bill-to join keeps the rows; a plain read of the table stays limited
    q = ("SELECT b.region, COUNT(*) FROM fct_order_line l JOIN dim_customer b ON b.customer_key = l.bill_to_customer_key "
         "GROUP BY 1 ORDER BY 1")
    assert secured_rows(q, 'rep_east') == CONN.execute(
        "SELECT b.region, COUNT(*) FROM fct_order_line l JOIN dim_customer s ON s.customer_key = l.ship_to_customer_key "
        "JOIN dim_customer b ON b.customer_key = l.bill_to_customer_key WHERE s.region = 'EAST' GROUP BY 1 ORDER BY 1").fetchall()
    assert secured_rows('SELECT DISTINCT region FROM dim_customer', 'rep_east') == [('EAST',)]
    # a bill-to join cannot be used to read ship-to rows of other regions
    q2 = ("SELECT s.region, COUNT(*) FROM fct_order_line l JOIN dim_customer s ON s.customer_key = l.ship_to_customer_key "
          "JOIN dim_customer b ON b.customer_key = l.bill_to_customer_key GROUP BY 1")
    assert secured_rows(q2, 'rep_east') == [('EAST', CONN.execute(
        "SELECT COUNT(*) FROM fct_order_line l JOIN dim_customer s ON s.customer_key = l.ship_to_customer_key WHERE s.region='EAST'").fetchone()[0])]


def test_signatures_show_who_approved():
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    from cryptography.hazmat.primitives import serialization
    from canonical_model.verified import sign_hashes, verify_signature
    raw = lambda k: k.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    key, junior, other = (Ed25519PrivateKey.generate() for _ in range(3))      # made here, never stored
    ring = {'fl-2026': ('finance_lead', raw(key)), 'jr-2026': ('junior_analyst', raw(junior))}
    vq = VQS['net_sales_by_region']
    v = vq.verification
    good = v.model_copy(update={'signature': sign_hashes(key, 'fl-2026', v, 'certified')})
    assert verify_signature(good, ring, 'certified') is None
    assert 'not trusted' in verify_signature(good, {'someone-else': ring['fl-2026']}, 'certified')
    forged = v.model_copy(update={'signature': sign_hashes(other, 'fl-2026', v, 'certified')})
    assert 'does not match' in verify_signature(forged, ring, 'certified')
    moved = good.model_copy(update={'definitions_hash': '0' * 64})                # hashes swapped after signing
    assert 'does not match' in verify_signature(moved, ring, 'certified')
    # the key must be the named signer's: a junior's key cannot sign as the finance lead
    posing = v.model_copy(update={'signature': sign_hashes(junior, 'jr-2026', v, 'certified')})
    assert "belongs to 'junior_analyst'" in verify_signature(posing, ring, 'certified')
    renamed = good.model_copy(update={'verified_by': good.verified_by.model_copy(
        update={'principal': type(good.verified_by.principal)(ref='junior_analyst')})})
    assert verify_signature(renamed, ring, 'certified') is not None               # signer edited after signing
    redated = good.model_copy(update={'verified_at': good.verified_at.replace(year=good.verified_at.year - 1)})
    assert 'does not match' in verify_signature(redated, ring, 'certified')
    # the status is signed: a deprecated VQ flipped back to certified does not verify
    assert 'does not match' in verify_signature(good, ring, 'deprecated')
    # a malformed value loads (one bad edit never breaks the document) and simply does not verify
    bad = good.model_copy(update={'signature': good.signature.model_copy(update={'value': good.signature.value.upper()[:-2] + 'ZZ'})})
    assert 'does not match' in verify_signature(bad, ring, 'certified')
    # a runtime with a keyring serves only VQs signed by a trusted key
    strict = VQRuntime(DOC, CAT, CONN, keyring=ring)
    assert strict.run(vq, {'period': 'FY2025'}).kind == 'refused'                # signed by hashes only
    signed = vq.model_copy(update={'verification': good})
    strict.vqs = dict(strict.vqs, **{vq.name: signed})
    assert strict.run(signed, {'period': 'FY2025'}).kind == 'rows'
    assert RT.run(vq, {'period': 'FY2025'}).kind == 'rows'                       # no keyring: hashes only, as before


def test_reworded_questions():
    # a signed paraphrase is answered straight away, also when it uses an ambiguous phrase
    for text in ('Customer contact list', 'customer emails', 'Who are the contacts for our customers?'):
        o = ask(text=text, dims=['pd.ship_to.customer_id', 'pd.ship_to.customer_name', 'pd.ship_to.segment',
                                 'pd.ship_to.contact_email'], principal='privacy_officer')
        assert o.kind == 'rows', (text, o.notes)
    # a wording is read whole: sharing an ambiguous phrase with a signed wording is not enough
    C = ['pd.ship_to.customer_id', 'pd.ship_to.customer_name', 'pd.ship_to.segment', 'pd.ship_to.contact_email']
    for text in ('customer contacts', 'billing contacts for each customer we invoice', 'customer contact list for billing'):
        assert ask(text=text, dims=C, principal='privacy_officer').kind == 'ask', text
    for text in ('net sales per rep with full credit to each rep', 'net sales per rep'):
        o = ask(text=text, measures=['pd.order_lines.net_sales'], dims=['pd.sales_reps.rep_name'], period='2026-Q1')
        assert o.kind == 'ask', (text, o.vq)
    # an ambiguous phrase none of the signed wordings uses still asks
    o = ask(text='net sales by rep', measures=['pd.order_lines.net_sales'], dims=['pd.sales_reps.rep_name'], period='2026-Q1')
    assert o.kind == 'ask'
    # paraphrases are signed: adding one takes the VQ out of service until it is signed again
    vq = VQS['net_sales_by_region']
    edited = vq.model_copy(update={'paraphrases': vq.paraphrases + ('Sales by region, gross',)})
    assert not edited.signed_content_current


# ------------------------------------------------- second critic round (regressions)
def test_a_step_named_like_a_table_is_refused_in_any_case():
    mx = CONN.execute('SELECT MAX(customer_key) FROM dim_customer').fetchone()[0]
    for name in ('dim_customer', '"DIM_CUSTOMER"'):
        sql = (f"WITH RECURSIVE n(k) AS (SELECT 1 UNION ALL SELECT k+1 FROM n WHERE k < {mx}), "
               f"{name} AS (SELECT k AS customer_key, 'EAST' AS region FROM n) "
               "SELECT SUM(net_amount_usd) FROM fct_order_line")
        with pytest.raises(Refused, match='named like the table'):
            SourceSecurity(RT, 'rep_east', CONN).secure(sql)


def test_small_groups_answer_finished_months_only():
    vq = VQS['customers_by_region_and_segment']
    mid = VQRuntime(DOC, CAT, CONN, as_of=_dt.date(2026, 5, 14)).run(vq, {'period': '2026-05'}, None)
    assert mid.kind != 'rows' and any('not over' in n for n in mid.notes)
    done = VQRuntime(DOC, CAT, CONN, as_of=_dt.date(2026, 6, 2)).run(vq, {'period': '2026-05'}, None)
    assert done.kind == 'rows'


def _reusing(inner, binds, result):
    from canonical_model.knowledge import VerifiedQuery
    return VerifiedQuery(name='reuser', question='A reused answer?',
                         parameters=[VQS['sales_overview'].parameters[0].model_dump(mode='json', exclude_none=True)],
                         steps=[{'name': 's', 'purpose': 'the inner answer', 'reuse': {'ref': inner}, 'bindings': binds}],
                         result=result)


def test_reuse_cannot_undo_hiding_and_groupings_reuse():
    p = [{'parameter': 'period', 'from_parameter': 'period'}]
    vq = _reusing('customers_by_region_and_segment', p,
                  [{'name': 'region', 'ref': 'pd.ship_to.region'}, {'name': 'segment', 'ref': 'pd.ship_to.segment'},
                   {'name': 'customers', 'meaning': 'customers', 'unit': 'customer', 'adds_up': 'no'},
                   {'name': 'net_sales', 'ref': 'pd.order_lines.net_sales'}])
    o = RT.run(vq, {'period': '2026-02'}, None, check_servable=False)
    assert o.kind != 'rows' and any('hides small groups' in n for n in o.notes)
    for by, n in (('quarter', 4), ('order_lines.channel', None)):
        vq = _reusing('net_sales_by_chosen_grouping', p + [{'parameter': 'by', 'value': by}],
                      [{'name': 'by', 'meaning': 'group'}, {'name': 'net_sales', 'ref': 'pd.order_lines.net_sales'}])
        o = RT.run(vq, {'period': 'FY2025'}, 'rep_east', check_servable=False)
        assert o.kind == 'rows' and o.rows, (by, o.notes)
        assert n is None or len(o.rows) == n


def test_no_graph_fallback_around_hidden_cells():
    from vq_runtime import _secured_answerer
    ag = VQAgent(DOC, CAT, CONN, graph=G, runtime=RT, fallback=_secured_answerer(CAT, CONN))
    o = ag.answer(dict(text='net sales by ship-to region and segment, Feb 1 to Feb 28 2026',
                       measures=['pd.order_lines.net_sales'], dims=['pd.ship_to.region', 'pd.ship_to.segment'],
                       period='2026-02-01..2026-02-28', principal='finance_lead',
                       agent_spec={'concepts': [RT.terms['pd.order_lines.net_sales']],
                                   'group_by': [('pd.ship_to.region', ()), ('pd.ship_to.segment', ())],
                                   'window': ('2026-02-01', '2026-02-28')}))
    kept = {(r[0], r[1]) for r in run('customers_by_region_and_segment', period='2026-02').rows}
    assert o.kind != 'rows' or {(r[0], r[1]) for r in o.rows} <= kept


def test_time_rows_route_to_the_right_vq():
    NS = ['pd.order_lines.net_sales']
    for text in ('Running total of net sales by month this fiscal year', 'Cumulative net sales by month this fiscal year'):
        o = ask(text=text, measures=NS, dims=[], time_grain='month', period='FY2025')
        assert o.vq == 'running_net_sales_fiscal_year', (text, o.vq)
    o = ask(text='How many orders did we get each day, including days with none?',
            measures=['pd.order_lines.order_count'], dims=[], time_grain='day', period='2026-05')
    assert o.kind == 'rows' and o.vq == 'orders_per_day'


def test_bill_to_spellings_all_keep_the_reps_rows():
    want = secured_rows('SELECT ROUND(SUM(l.net_amount_usd),2) FROM fct_order_line l '
                        'JOIN dim_customer b ON b.customer_key = l.bill_to_customer_key', 'rep_east')
    for on in ('b.customer_key = CAST(l.bill_to_customer_key AS INTEGER)', 'b.customer_key IS l.bill_to_customer_key',
               'l.bill_to_customer_key = b.customer_key'):
        sql = f'SELECT ROUND(SUM(l.net_amount_usd),2) FROM fct_order_line l JOIN dim_customer b ON {on}'
        assert secured_rows(sql, 'rep_east') == want, on
    sql = ('SELECT ROUND(SUM(l.net_amount_usd),2) FROM fct_order_line l WHERE EXISTS '
           '(SELECT 1 FROM dim_customer b WHERE b.customer_key = l.bill_to_customer_key)')
    assert secured_rows(sql, 'rep_east') == want


def test_wordings_in_other_scripts_are_read_whole():
    C = ['pd.ship_to.customer_id', 'pd.ship_to.customer_name', 'pd.ship_to.segment', 'pd.ship_to.contact_email']
    for text in ('customer emails (請求先)', 'customer emails — für Rechnungskunden'):
        assert ask(text=text, dims=C, principal='privacy_officer').kind == 'ask', text
    assert ask(text='customer-emails?!', dims=C, principal='privacy_officer').kind == 'rows'
