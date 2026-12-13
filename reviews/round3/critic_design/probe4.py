exec(open('probe1.py').read().split('run("baseline"')[0])
def m11(d):
    for m in find_proj(d)['models']:
        if m['name']=='stg_erp__orders':
            print('  deps', m['depends_on']); m['name']='orders'
            for k in ('relation',): pass
    for m in find_proj(d)['models']:
        m['depends_on']=['orders' if x.endswith('stg_erp__orders') else x for x in m.get('depends_on',[])]
run("staging model named 'orders' reading source erp.orders", m11)
