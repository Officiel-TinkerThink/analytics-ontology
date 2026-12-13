exec(open('scen.py').read().split("run('baseline'")[0])
exec(open('scen.py').read().split("run('S1 bus")[0].split("run('baseline', lambda d:None)")[1])
def dimc(d): return wh(d)['conformed_dimensions'][3]  # dim_customer
# S4 SCD2 + type6 hybrid on customer
def s4(d):
    c=dimc(d); c['scd_type']='type6'
    c['history']={'valid_from':'valid_from','valid_to':'valid_to','is_current':'is_current'}
    c['durable_key']='customer_id'
    c['attributes']=[{'column':'customer_name','scd_type':'type1'},{'column':'customer_segment','current_value_column':'current_customer_segment'},{'column':'region'}]
run('S4a type6 with current_value_column (columns absent from table)', s4)
def s4b(d):
    c=dimc(d); c['scd_type']='type6'
    c['attributes']=[{'column':'customer_segment'}]
run('S4b type6 without history columns / current value columns', s4b)
def s4c(d):
    c=dimc(d); c['scd_type']='type2'
    c['history']={'valid_from':'valid_from','valid_to':'valid_to','is_current':'is_current'}
    f=wh(d)['marts'][0]['facts'][0]; f['dimensions'][2]['join_mode']='current'
run('S4c fact joins type2 dim in current mode (point-in-time intent lost?)', s4c)
# S5 junk + degenerate
def s5(d):
    rel(d,5,{'kind':'table','name':'dim_order_flags','columns':[col('order_flags_key',nn=False),col('payment_type','string'),col('is_rush','boolean'),col('is_cold_chain','boolean')],
             'keys':[{'name':'pk_flags','key_kind':'primary','columns':['order_flags_key']}]})
    wh(d)['marts'][0]['dimensions'].append({'name':'dim_order_flags','relation':'warehouse.analytics.marts.dim_order_flags','dimension_kind':'junk',
        'surrogate_key':'order_flags_key','natural_key':['payment_type','is_rush','is_cold_chain'],'scd_type':'type1'})
    f=wh(d)['marts'][0]['facts'][0]
    f['dimensions'].append({'dimension':'distribution_dw.sales.dim_order_flags','foreign_key':['order_flags_key']})
run('S5a junk dim; fact FK column order_flags_key missing from fact table', s5)
def s5b(d):
    f=wh(d)['marts'][0]['facts'][0]; f['degenerate_dimensions'].append({'column':'po_number'})
run('S5b degenerate dim column not in table', s5b)
def s5c(d):
    wh(d)['marts'][0]['dimensions'].append({'name':'dim_junk_bad','relation':'warehouse.analytics.marts.dim_sales_rep','dimension_kind':'junk','surrogate_key':'sales_rep_key','scd_type':'type2'})
run('S5c junk dim with scd type2 and entity-like natural key', s5c)
# S6 factless coverage
def s6(d):
    rel(d,5,{'kind':'table','name':'fact_product_coverage','columns':[col('date_key'),col('product_key'),col('customer_key')],
             'keys':[{'name':'pk_cov','key_kind':'primary','columns':['date_key','product_key','customer_key']}]})
    wh(d)['marts'][0]['facts'].append({'name':'fact_product_coverage','relation':'warehouse.analytics.marts.fact_product_coverage','fact_kind':'factless','factless_purpose':'coverage',
        'business_process':'formulary coverage','grain':{'statement':'one row per product eligible for a customer per day','columns':['date_key','product_key','customer_key'],'time_grain':'day'},
        'dimensions':[{'dimension':'dim_date','foreign_key':['date_key']},{'dimension':'dim_product','foreign_key':['product_key']},{'dimension':'dim_customer','foreign_key':['customer_key']}]})
run('S6a factless coverage', s6)
def s6b(d):
    s6(d); wh(d)['marts'][0]['facts'][-1]['measures']=[{'column':'customer_key'}]
run('S6b factless with a measure', s6b)
