import sys; sys.path.insert(0,'/root/rounds/r3/canonical-model')
from canonical_model.formats import TemporalPattern, format_syntaxes
S=['snowflake','oracle','postgres','bigquery','duckdb','clickhouse','mysql','spark','dotnet','tsql_convert']
P={
'iso_date':'{year4}-{month2}-{day2}',
'iso_dt_ms':'{year4}-{month2}-{day2}T{hour24_2}:{minute2}:{second2}.{fraction:3}',
'us_dt_us':'{year4}-{month2}-{day2} {hour24_2}:{minute2}:{second2}.{fraction:6}',
'ns':'{hour24_2}:{minute2}:{second2}.{fraction:9}',
'us12':'{month2}/{day2}/{year4} {hour12_2}:{minute2} {ampm}',
'us12_nopad':'{month}/{day}/{year4} {hour12}:{minute2} {ampm}',
'isoweek':'{iso_year4}-W{iso_week2}-{weekday_iso}',
'doy':'{year4}{day_of_year3}',
'quarter':'{year4}-Q{quarter}',
'offset_colon':'{year4}-{month2}-{day2}T{hour24_2}:{minute2}:{second2}{tz_offset_colon}',
'offset_z':'{year4}-{month2}-{day2}T{hour24_2}:{minute2}:{second2}{tz_offset_z_colon}',
'tzname':'{year4}-{month2}-{day2} {hour24_2}:{minute2} {tz_name}',
'tzabbr':'{year4}-{month2}-{day2} {hour24_2}:{minute2} {tz_abbrev}',
'monname':'{day2} {month_name_short} {year4}',
'monfull':'{weekday_name_full}, {month_name_full} {day}, {year4}',
'yy':'{day2}.{month2}.{year2}',
'epoch':'{epoch_seconds}',
'week_sun':'{year4}-{week_sunday2}',
'ordinal':'{month_name_full} {day_ordinal}, {year4}',
'roman':'{day2}-{month_roman}-{year4}',
'era':'{year4} {era}',
'compact':'{year4}{month2}{day2}{hour24_2}{minute2}{second2}',
'frac1':'{hour24_2}:{minute2}:{second2}.{fraction:1}',
'tzcompact':'{hour24_2}{minute2}{tz_offset_compact}',
'julian':'{julian_day}',
'h24nopad':'{hour24}:{minute2}',
'literal_T':'{year4}{month2}{day2}"T"',
}
reg=format_syntaxes()
for k,v in P.items():
    p=TemporalPattern.model_validate(v)
    print('##',k,v)
    for s in S:
        try:
            t=reg.render(p,s); print('   %-12s %-40s %s'%(s,t.text,'; '.join(l.token.value if hasattr(l.token,'value') else str(l.token) for l in t.losses)))
        except Exception as x: print('   %-12s ERR %s'%(s,str(x)[:90]))
# fiscal + locale
p=TemporalPattern.model_validate({'tokens':'FY{fiscal_year4}-Q{fiscal_quarter}','fiscal_year_start_month':7} if False else '{year4}')
p=TemporalPattern(tokens=TemporalPattern.model_validate('FY{fiscal_year4}').tokens, fiscal_year_start_month=7)
print('fiscal', reg.render(p,'snowflake'))
p=TemporalPattern(tokens=TemporalPattern.model_validate('{day2} {month_name_full} {year4}').tokens, locale='de-DE')
for s in ['snowflake','oracle','mysql','bigquery','dotnet']:
    print('locale', s, reg.render(p,s))
