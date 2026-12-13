exec(open('probe1.py').read().split('run("baseline"')[0])
def agg(d):
    for w in d['warehouses']:
        for mart in w.get('marts', []):
            for a in mart.get('aggregates', []): return a
def m4(d):
    find_proj(d)['derived_artifacts'][0]['spec']['time_grain']='day'
run("artifact grain day vs aggregate role month", m4)
def m5(d):
    agg(d)['measures']=[{'column':'quantity'}]
    find_proj(d)['derived_artifacts'][0]['spec']['measures']=['distribution.order_lines.net_sales']
run("role measures {quantity} vs artifact measures {net_sales}", m5)
def m6(d):
    arts=find_proj(d)['derived_artifacts']
    cache=arts[1]; cache['built_by']='agg_sales_monthly'
    del arts[0]
run("drop the aggregate's DerivedArtifact; unrelated cache built_by same model name", m6)
def m7(d):
    del find_proj(d)['derived_artifacts'][0]
run("drop the aggregate's DerivedArtifact only", m7)
def m8(d):
    a=find_proj(d)['derived_artifacts'][0]; a['derived_from']='distribution.order_lines'
    a['spec']['measures']=['distribution.order_lines.net_sales']
    a['spec']['dimensions']=[]
    a['spec']['grain']='one row per customer per day'
run("grain words say customer/day; spec says month, no dims", m8)
