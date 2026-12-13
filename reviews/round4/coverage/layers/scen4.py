exec(open('scen2.py').read().split("def dimc")[0])
def s7(d):
    wh(d)['storage_architecture']='lakehouse'
    d['data_sources'][0]['engine_profile']='databricks'
    bronze=d['data_sources'][0]['databases'][0]['schemas'][1]['relations']
    bronze.append({'kind':'table','name':'pos_events','columns':[col('event_id','string'),col('payload','variant'),col('_ingested_at','timestamp with local time zone')],
       'storage':{'table_format':'iceberg','file_format':'parquet','table_format_version':'2',
                  'partitioning':{'fields':[{'source':{'kind':'column_ref','column':'_ingested_at'},'transform':'day'},{'source':{'kind':'column_ref','column':'event_id'},'transform':'bucket','parameter':16}]}}})
    for r in d['data_sources'][0]['databases'][0]['schemas'][5]['relations']:
        if r['name']=='fact_order_line': r['storage']['table_format']='delta'; r['storage']['clustering']['method']='liquid'
    dp(d)['source_systems'].append({'name':'pos_stream','system_kind':'event_stream','technology':'kafka'})
    dp(d)['ingestions'].append({'name':'pos_kafka','source_system':'pos_stream',
        'method':{'kind':'stream_ingestion','platform':'kafka','topic':'pos.events','delivery':'at_least_once','message_format':{'format':'avro'},'schema_registry':'confluent','starting_position':'earliest','micro_batch':{'quantity':1,'unit':'minute'}},
        'streams':[{'source_object':'pos.events','target':'wms.pos_events','primary_key':['event_id'],'write':'append'}]})
    dp(d)['models'].append({'name':'silver_pos','layer':'staging','depends_on':['wms.inventory_levels'],
        'materialization':{'kind':'custom_materialization','name':'streaming_table'}})
run('S7 lakehouse iceberg/delta + kafka stream + streaming table', s7)
