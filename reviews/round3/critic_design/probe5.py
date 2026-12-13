exec(open('probe1.py').read().split('run("baseline"')[0])
def m12(d):
    for m in find_proj(d)['models']:
        if m['name']=='agg_sales_monthly': print('  was', m.get('materialization')); m['materialization']={'kind':'view_materialization'}
run("agg model materialized as view but relation is a Table + DerivedArtifact", m12)
