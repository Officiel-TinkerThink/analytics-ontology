"""Plant one conflict at a time in the full instance; the checker must find each.
Run: python -I -m pytest -q test_check_conflicts.py  (or python -I test_check_conflicts.py)"""
import copy, pathlib, sys
import yaml
HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE)); sys.path.insert(0, str(HERE.parent / 'canonical-model'))
from canonical_model import load_document  # noqa: E402
from check_conflicts import Checker  # noqa: E402

BASE = yaml.safe_load(open(HERE / 'pharma_full.yaml'))


def codes(d):
    return {c for c, _, _ in Checker(load_document(yaml.safe_dump(d, sort_keys=False))).run()}


def proj(d):
    return d['projects'][0]


def model(d, name):
    return next(m for m in proj(d)['models'] if m['name'] == name)


def measure(d, mname, name):
    return next(x for x in model(d, mname)['measures'] if x['name'] == name)


def term(d, name):
    return next(t for t in d['glossary'] if t['name'] == name)


def rule(d, name):
    return next(r for r in d['disambiguation_rules'] if r['name'] == name)


def plant(fn):
    d = copy.deepcopy(BASE)
    fn(d)
    return codes(d)


def blocked(fn):
    """The class model itself refuses the planted conflict (it cannot be written)."""
    d = copy.deepcopy(fn.__defaults__ and fn.__defaults__[0] or BASE)
    fn(d)
    try:
        load_document(yaml.safe_dump(d, sort_keys=False))
    except Exception:
        return True
    return False


def test_clean():
    assert codes(copy.deepcopy(BASE)) == set()


def test_k1_member_synonym_against_term():
    assert 'K1' in plant(lambda d: measure(d, 'order_lines', 'gross_sales').setdefault('synonyms', []).append('net sales'))


def test_k1_two_terms_one_phrase():
    assert 'K1' in plant(lambda d: term(d, 'gross_sales').setdefault('synonyms', []).append('net revenue'))


def test_k2_synonym_against_ask_rule():
    assert 'K2' in plant(lambda d: next(f for f in model(d, 'products')['fields'] if f['name'] == 'category')['synonyms'].append('product category'))


def test_k3_same_phrase_two_rules():
    assert 'K3' in plant(lambda d: rule(d, 'quarter_means')['phrases'].append('category'))


def test_k5_vague_exclusion():
    assert 'K5' in plant(lambda d: term(d, 'internal_account').update(definition='Own accounts; excluded from governed customer counts.'))


def test_k5_exclusion_not_applied():
    assert 'K5' in plant(lambda d: term(d, 'internal_account').update(definition='Own accounts; excluded from buying customers.'))


def test_k6_lookback():
    assert 'K6' in plant(lambda d: term(d, 'active_customer')['lookback_window'].update(quantity=60))


def test_k7_origin():
    assert 'K7' in plant(lambda d: proj(d)['calendars'][0]['custom_grains'][0].update(origin='2025-05-01'))


def test_k8_filter_column_not_on_model():
    def f(d):
        pol = next(p for p in d['access_policies'] if p['name'] == 'reps_see_own_region')
        pol['rule']['predicate']['value']['column'] = 'territory_code'
    assert 'K8' in plant(f)


def test_k8_granted_and_excepted_is_blocked_by_the_class_model():
    def f(d):
        pol = next(p for p in d['access_policies'] if p['name'] == 'mask_contact_email')
        pol['principals'] = ['privacy_office']
    assert blocked(f)


def test_k9_usd_on_local():
    assert 'K9' in plant(lambda d: measure(d, 'order_lines', 'net_sales').update(value={'kind': 'column_ref', 'column': 'net_amount_local'}))


def test_k11_measure_label_is_another_terms_word():
    assert 'K11' in plant(lambda d: measure(d, 'returns', 'return_count').update(label='Returns'))


def test_k10_rollup_lineage_grain():
    def f(d):
        e = next(e for e in d['lineage'] if e['target'].endswith('agg_net_sales_monthly.order_month'))
        e['expression']['text'] = "date(order_date, 'weekday 0', '-6 days')"
    assert 'K10' in plant(f)


def test_k10_rollup_two_grains_is_blocked_by_the_class_model():
    assert blocked(lambda d: proj(d)['pre_aggregations'][0]['spec'].update(time_grain='week'))


if __name__ == '__main__':
    fails = 0
    for k, v in list(globals().items()):
        if k.startswith('test_'):
            try:
                v(); print('ok  ', k)
            except AssertionError:
                fails += 1; print('FAIL', k)
            except Exception as e:
                fails += 1; print('ERR ', k, type(e).__name__, str(e)[:200])
    sys.exit(1 if fails else 0)
