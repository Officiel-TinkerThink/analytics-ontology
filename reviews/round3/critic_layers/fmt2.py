import sys; sys.path.insert(0,'/root/rounds/r3/canonical-model')
from canonical_model.formats import _parse_canonical_pattern as PC, TemporalPattern, format_syntaxes, EpochFormat, translate, NumericFormat, translate_number_format, parse_number_format, render_number_format
reg=format_syntaxes()
p=TemporalPattern.model_validate({'tokens':PC('FY{fiscal_year4}-Q{fiscal_quarter}'),'fiscal_year_start_month':7})
for s in ['snowflake','bigquery']: print('fiscal',s,reg.render(p,s).text, [l.reason for l in reg.render(p,s).losses][:1])
p=TemporalPattern.model_validate({'tokens':PC('{day2} {month_name_full} {year4}'),'locale':'de-DE'})
for s in ['snowflake','oracle','mysql','bigquery','dotnet','postgres']:
    r=reg.render(p,s); print('locale',s,r.text,[l.reason for l in r.losses])
print(EpochFormat.model_fields.keys())
for src,tgt,t in [('oracle','mysql','DD-MON-RR'),('oracle','snowflake','YYYY-MM-DD"T"HH24:MI:SS.FF3TZH:TZM'),('mysql','oracle','%Y-%m-%d %H:%i:%s'),('spark','bigquery',"yyyy-MM-dd'T'HH:mm:ss.SSSXXX"),('postgres','spark','IYYY-IW'),('dotnet','oracle','dd/MM/yyyy hh:mm:ss tt'),('bigquery','snowflake','%Y-%m-%dT%H:%M:%E*S%Ez'),('spark','mysql','EEE, d MMM yyyy HH:mm:ss Z'),('snowflake','postgres','DD/MM/YYYY HH12:MI:SS PM'),('oracle','postgres','YYYY-MM-DD HH24:MI:SS.FF9 TZR'),('mysql','spark','%W %M %D %Y'),('postgres','oracle','YYYY-MM-DD HH24:MI:SS.MS'),('spark','dotnet','yyyy-MM-dd HH:mm:ss.SSSSSSSSS'),('clickhouse','duckdb','%Y-%m-%d %H:%i:%S'),('oracle','spark','DD-MON-YYYY HH.MI.SSXFF AM'),('postgres','bigquery','FMDay, DDth Month YYYY')]:
    try:
        r=translate(t,src,tgt); print('%s->%s %r => %r %s'%(src,tgt,t,r.text,[l.token for l in r.losses]))
    except Exception as x: print('%s->%s %r ERR %s'%(src,tgt,t,str(x)[:120]))
# numbers
for src,tgt,t in [('oracle_number','dotnet_number','FM999G999G990D00'),('oracle_number','printf','S9999.99'),('oracle_number','java_decimal','L999G999D99PR'),('dotnet_number','oracle_number','#,##0.00;(#,##0.00)'),('oracle_number','snowflake_number','9.99EEEE'),('dotnet_number','printf','0.00%'),('java_decimal','oracle_number','#,##0.###'),('oracle_number','mysql_format','999G999D99')]:
    try:
        r=translate_number_format(t,src,tgt); print('NUM %s->%s %r => %r %s'%(src,tgt,t,r.text,[(l.reason[:70]) for l in r.losses]))
    except Exception as x: print('NUM %s->%s %r ERR %s'%(src,tgt,t,str(x)[:120]))
