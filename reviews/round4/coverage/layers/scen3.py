exec(open('scen2.py').read().split("run('S4a")[0])
def s4(d):
    c=dimc(d); c['scd_type']='type6'
    c['history']={'valid_from':'valid_from','valid_to':'valid_to','is_current':'is_current'}
    c['attributes']=[{'column':'customer_name','scd_type':'type1'},{'column':'customer_segment','current_value_column':'current_customer_segment'},{'column':'region','scd_type':'type2'}]
run('S4a2 type6 per-attribute', s4)
def s5(d):
    rel(d,5,{'kind':'table','name':'dim_order_flags','columns':[col('order_flags_key',nn=False),col('payment_type','string'),col('is_rush','boolean')],
             'keys':[{'name':'pk_flags','key_kind':'primary','columns':['order_flags_key']}]})
    wh(d)['marts'][0]['dimensions'].append({'name':'dim_order_flags','entity':'order_flags','relation':'warehouse.analytics.marts.dim_order_flags','dimension_kind':'junk',
        'surrogate_key':'order_flags_key','natural_key':['payment_type','is_rush'],'scd_type':'type2','history':{'valid_from':'payment_type','valid_to':'is_rush'}})
    f=wh(d)['marts'][0]['facts'][0]
    f['dimensions'].append({'dimension':'distribution_dw.sales.dim_order_flags','foreign_key':['order_flags_key']})
run('S5a2 junk dim type2 w/ nonsense history; FK missing in fact', s5)
