import sys; sys.path.insert(0, "/root/rounds/r4/canonical-model")
from canonical_model.engines import engine
from canonical_model.types import parse_type
C = [("postgres","time(6) with time zone"),("bigquery","array<array<int64>>"),("oracle","boolean"),
("clickhouse","decimal(40,2)"),("redshift","timestamp(9) with time zone"),("sqlserver","varchar(10000)"),
("mysql","timestamp(9)"),("bigquery","decimal(38,10)"),("bigquery","decimal(30,2)"),("duckdb","uint64"),("postgres","uint64"),
("snowflake","interval day to second"),("oracle","int64"),("databricks","timestamp(6)"),("redshift","array<int32>"),
("mysql","uuid"),("oracle","varchar(5000)"),("duckdb","decimal(40,2)"),("bigquery","timestamp(9)"),("clickhouse","timestamp(9) with time zone"),
("sqlserver","time(7)"),("postgres","float32"),("mysql","varchar(70000)"),("spark","int128"),("clickhouse","enum('a','b')")]
for e, t in C:
    try:
        m = engine(e).to_native(parse_type(t))
        print(f"{e:11} {t:30} -> {m.native!s:32} {m.quality.value if hasattr(m.quality,'value') else m.quality:9} {'; '.join(getattr(m,'reasons',()) or ())[:90]} req={getattr(m,'requires',None)}")
    except Exception as x: print(f"{e:11} {t:30} ERR {type(x).__name__}: {str(x)[:100]}")
