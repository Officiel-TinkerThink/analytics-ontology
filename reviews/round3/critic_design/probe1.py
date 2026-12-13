import sys, copy, yaml
sys.path.insert(0, '/root/rounds/r3/canonical-model')
from canonical_model import facade, engineering, dimensional
from canonical_model.versioning import load_document
base = yaml.safe_load(open('/root/rounds/r3/canonical-model/examples/engineering.yaml'))
def run(label, mutate):
    d = copy.deepcopy(base); mutate(d)
    try:
        doc = load_document(yaml.safe_dump(d))
    except Exception as e:
        print(label, "-> REJECTED:", " | ".join(str(e).splitlines()[:3])[:300]); return
    fs = facade.Catalog(doc).check_all()
    print(label, "->", len(fs), "findings", [(f.rule, f.message[:110]) for f in fs][:4])
def find_proj(d): return d['data_projects'][0]
run("baseline", lambda d: None)
# 1 derived_from net_sales but spec measure from a different model
def m1(d):
    a = find_proj(d)['derived_artifacts'][0]; a['derived_from']='distribution.order_lines.net_sales'
    a['spec']['measures']=[x for x in a['spec']['measures']]
    # point dims to unrelated
run("baseline-again", m1)
# 2 equivalent spelling of materialized_as relation (DRV04)
def m2(d):
    a = find_proj(d)['derived_artifacts'][0]; a['materialized_as']='analytics.marts.agg_sales_monthly'
run("materialized_as shorter path", m2)
# 3 remove built_by and materialized_as rename ; check DRV04 suffix match
def m3(d):
    a = find_proj(d)['derived_artifacts'][0]
    a['materialized_as']='warehouse.analytics.marts.some_other_table'
run("materialized_as points elsewhere", m3)
