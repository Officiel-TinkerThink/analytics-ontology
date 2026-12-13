import sys, copy, yaml, pathlib, traceback
sys.path.insert(0,'/root/rounds/r4/canonical-model')
from canonical_model import Catalog, load_document
BASE=yaml.safe_load(pathlib.Path('/root/rounds/r4/canonical-model/examples/engineering.yaml').read_text())
def run(name, mutate):
    d=copy.deepcopy(BASE)
    try:
        mutate(d)
        doc=load_document(yaml.safe_dump(d, sort_keys=False))
        f=Catalog(doc).check_all()
        print('##',name,'-> LOADED; findings:',len(f))
        for x in f[:12]: print('   ',getattr(x,'code',''),str(getattr(x,'message',x))[:170])
    except Exception as e:
        print('##',name,'-> ERROR', str(e).replace('\n',' | ')[:600])
wh=lambda d:d['warehouses'][0]
dp=lambda d:d['data_projects'][0]
marts=lambda d:d['data_sources'][0]['databases'][0]['schemas'][5]['relations']
run('baseline', lambda d:None)
def rel(d, schema_idx, r): d['data_sources'][0]['databases'][0]['schemas'][schema_idx]['relations'].append(r)
def col(n,t='int64',nn=None):
    c={'name':n,'data_type':t}
    if nn is not None: c['nullable']=nn
    return c
# S1 bus matrix: shipments + returns, matrix omits a dimension actually used
def s1(d):
    rel(d,5,{'kind':'table','name':'fact_shipment','columns':[col('shipment_id',nn=False),col('ship_date_key'),col('product_key'),col('dc_key'),col('ship_to_customer_key'),col('shipped_qty')],
             'keys':[{'name':'pk_fs','key_kind':'primary','columns':['shipment_id','product_key']}]})
    rel(d,5,{'kind':'table','name':'fact_return','columns':[col('return_id',nn=False),col('return_date_key'),col('product_key'),col('ship_to_customer_key'),col('returned_qty'),col('return_reason')],
             'keys':[{'name':'pk_fr','key_kind':'primary','columns':['return_id']}]})
    sc=wh(d)['marts'][1]
    sc['facts'].append({'name':'fact_shipment','relation':'warehouse.analytics.marts.fact_shipment','fact_kind':'transaction','business_process':'shipping',
        'grain':{'statement':'one row per shipment line','columns':['shipment_id','product_key']},
        'dimensions':[{'dimension':'dim_date','foreign_key':['ship_date_key'],'role':'ship_date'},{'dimension':'dim_product','foreign_key':['product_key']},
                      {'dimension':'dim_distribution_center','foreign_key':['dc_key']},{'dimension':'dim_customer','foreign_key':['ship_to_customer_key'],'role':'ship_to'}],
        'degenerate_dimensions':[{'column':'shipment_id'}],'measures':[{'column':'shipped_qty','unit':'units'}]})
    wh(d)['marts'][0]['facts'].append({'name':'fact_return','relation':'warehouse.analytics.marts.fact_return','fact_kind':'transaction','business_process':'returns',
        'grain':{'statement':'one row per return','columns':['return_id']},
        'dimensions':[{'dimension':'dim_date','foreign_key':['return_date_key'],'role':'return_date'},{'dimension':'dim_product','foreign_key':['product_key']},
                      {'dimension':'dim_customer','foreign_key':['ship_to_customer_key']}],
        'degenerate_dimensions':[{'column':'return_id'},{'column':'return_reason'}],'measures':[{'column':'returned_qty'}]})
    rows=wh(d)['bus_matrix']['rows']; rows[-1]['fact']='distribution_dw.sales.fact_return'
    rows.append({'business_process':'shipping','fact':'distribution_dw.supply_chain.fact_shipment','dimensions':['dim_date','dim_product']})  # omits dc + customer
run('S1 bus matrix (shipping row omits dims; return_reason as degenerate)', s1)
# S2 periodic snapshot: semi-additive measure non_additive_across a non-key column; average-over-time intent
def s2(d):
    f=wh(d)['marts'][1]['facts'][0]
    f['measures'][0]['non_additive_across']=['snapshot_date']   # a column, not a key
run('S2a snapshot semi-additive across non-grain column', s2)
def s2b(d):
    f=wh(d)['marts'][1]['facts'][0]
    f['grain']['columns']=['product_key','dc_key']   # snapshot column dropped from grain
run('S2b snapshot without snapshot column in grain', s2b)
def s2c(d):
    f=wh(d)['marts'][1]['facts'][0]
    f['measures'][0]['additivity']='additive'   # quantity_on_hand declared additive on a snapshot
    f['measures'][0].pop('non_additive_across')
run('S2c snapshot balance declared additive (should warn)', s2c)
# S3 accumulating: lag to undefined milestone; milestone column not a declared dimension role
def s3(d):
    f=wh(d)['marts'][1]['facts'][1]
    f['measures'][2]['lag_between']=['shipped','invoiced']
run('S3a lag_between undefined milestone', s3)
def s3b(d):
    f=wh(d)['marts'][1]['facts'][1]
    f['milestones'].append({'name':'invoiced','date_column':'invoiced_date_key','role':'invoiced_date'})
run('S3b milestone column absent from relation & dims', s3b)
def s3c(d):
    f=wh(d)['marts'][1]['facts'][1]
    f['measures'][1]['lag_between']=['shipped','ordered']   # reversed order
run('S3c lag reversed milestone order', s3c)
