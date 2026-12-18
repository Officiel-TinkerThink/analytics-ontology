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
from canonical_model.verified import VQTestSuite  # noqa: E402
SUITE = VQTestSuite(**yaml.safe_load(open(HERE / 'vq_tests.yaml')))


def test_test_file_fits_the_vqs():
    assert SUITE.problems(VQS) == []
    assert {c.query for c in SUITE.cases} == set(VQS)          # every VQ is tested


def test_no_results_inside_vqs():
    for raw in RAW['verified_queries']:
        assert 'golden' not in raw and 'rows' not in json.dumps(raw.get('result', {}))


@pytest.mark.parametrize('name', sorted(VQS))
def test_vq_results_still_hold(name):
    vq = VQS[name]
    for g in SUITE.for_query(name):
        given = {b.parameter: b.value for b in g.bindings}
        rt = RT if g.now == RT.as_of else VQRuntime(DOC, CAT, CONN, as_of=g.now)
        o = rt.run(vq, given, g.principal, check_servable=False)
        assert o.kind == 'rows', (name, g.name, o.notes)
        if g.rows is not None:
            got = sorted(tuple(r) for r in o.rows)
            want = sorted(tuple(r) for r in g.rows)
            assert len(got) == len(want), (name, g.name)
            for a, b in zip(got, want):
                for x, y in zip(a, b):
                    if isinstance(y, float):
                        assert abs(x - y) <= (g.tolerance or 1e-6) * max(1, abs(y)), (name, g.name, a, b)
                    else:
                        assert x == y, (name, g.name, a, b)
        else:
            assert len(o.rows) == g.row_count, (name, g.name)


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
    assert o.kind == 'no_match' and o.vq is None       # the deprecated bill-to v1 is never served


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
    assert o.kind == 'ask' and 'customer_means' in o.ask    # "customer" is ambiguous and the rule says ask
    o = ask(text='Customer contact list', dims=['pd.ship_to.customer_id', 'pd.ship_to.customer_name',
                                                'pd.ship_to.segment', 'pd.ship_to.contact_email'], principal='sales_analyst')
    assert o.kind == 'ask'               # a paraphrase is edited freely, so it does not carry the signed meaning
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
