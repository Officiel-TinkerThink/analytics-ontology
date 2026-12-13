exec(open('probe1.py').read().split('run("baseline"')[0])
p=lambda d: find_proj(d)
def show(d):
    for m in p(d)['models'][:8]: print(m['name'], m.get('layer'), m.get('relation'))
show(base)
def m9(d):
    for m in p(d)['models']:
        if m['name']=='agg_sales_monthly': m['layer']='staging'
run("agg model layer=staging writing into marts schema", m9)
def m10(d):
    for m in p(d)['models']:
        if m['name']=='agg_sales_monthly': m['layer']='raw'
run("agg model layer=raw", m10)
