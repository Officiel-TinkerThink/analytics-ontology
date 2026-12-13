exec(open('scen2.py').read().split("def dimc")[0])
def s10a(d):
    dp(d)['ingestions'][0]['checks'].append({'check':'fact_order_line_contract.grain_is_unique','dimension':'uniqueness'})
run('S10a mart check attached to ingestion', s10a)
def s10b(d):
    for c in dp(d)['ingestions'][0]['checks']: c['blocking']=False
    for c in dp(d)['pipelines'][0]['checks']: c['blocking']=False
run('S10b critical ingestion+pipeline with only non-blocking checks', s10b)
def s10c(d):
    d['contracts'][0]['checks'][1]['spec']={'kind':'row_count_check','minimum':1}
run('S10c completeness attachment backed by row_count', s10c)
def s10d(d):
    d['contracts'].append({'name':'erp_source_contract','target':'warehouse.analytics.raw_erp.orders','stage':'source_contract','enforced':True,'on_breach':'block_pipeline',
       'checks':[{'name':'erp_status_valid','target':'warehouse.analytics.raw_erp.orders','stage':'source_contract','criticality':'critical',
                  'spec':{'kind':'accepted_values_check','column':'status','values':['open','shipped','cancelled']}}]})
    dp(d)['ingestions'][0]['checks'].append({'check':'erp_source_contract.erp_status_valid','dimension':'validity'})
run('S10d source_contract stage check on ingestion', s10d)
def s10e(d):
    dp(d)['ingestions'][0]['stewardship']={'criticality':'critical'}
    dp(d)['ingestions'][0]['checks']=[]
    dp(d)['pipelines'][0]['checks']=[]
run('S10e critical ingestion+pipeline with NO checks at all', s10e)
