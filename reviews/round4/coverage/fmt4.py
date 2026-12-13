import sys; sys.path.insert(0, "/root/rounds/r4/canonical-model")
from canonical_model.formats import translate, translate_number_format
T = [
("F1",'YYYY-MM-DD"T"HH24:MI:SS.FF3TZH:TZM',"snowflake","spark"),
("F2","yyyy-MM-dd HH:mm:ss.SSSXXX","spark","postgres"),
("F3","%W %M %e %Y","mysql","snowflake"),
("F4","dddd, MMMM d, yyyy","dotnet","bigquery"),
("F5","IYYY-IW-ID","postgres","snowflake"),
("F6","%F %T","clickhouse","oracle"),
("F7","%Y%j","bigquery","postgres"),
("F8","YYYY-MM-DD HH24:MI:SS.FF6 TZR","oracle","postgres"),
("F9","%-m/%-d/%Y %-I:%M %p","duckdb","dotnet"),
("F10","EEE, dd MMM yyyy HH:mm:ss z","spark","mysql"),
("F11","YYYY-\"Q\"Q","oracle","bigquery"),
("F12",'YYYY-MM-DD"T"HH24:MI:SS.USOF',"postgres","bigquery"),
("F13","MON DD, YYYY HH12:MI AM","snowflake","postgres"),
("F14","112","tsql_convert","postgres"),
("F15","yyyy-MM-dd'T'HH:mm:ss.fffffffK","dotnet","oracle"),
]
for i, s, a, b in T:
    try:
        t = translate(s, a, b)
        print(f"{i:4} {a}->{b}: {s!r} => {t.text!r}  losses={[ (getattr(l.token,'value',l.token), l.severity if hasattr(l,'severity') else '', (l.reason if hasattr(l,'reason') else '')[:60]) for l in t.losses]} req={getattr(t,'requirements',None)}")
    except Exception as x: print(i, "ERR", type(x).__name__, str(x)[:150])
N = [("N1","999G999D99","postgres","snowflake"),("N2","$9,999.00","snowflake","dotnet"),("N3","#,##0.00;(#,##0.00)","dotnet","oracle"),("N4","FM9990.00","oracle","spark")]
for i, s, a, b in N:
    try:
        t = translate_number_format(s, a, b)
        print(f"{i:4} {a}->{b}: {s!r} => {t.text!r} losses={[ (str(getattr(l,'token','')), str(getattr(l,'reason',''))[:60]) for l in t.losses]}")
    except Exception as x: print(i, "ERR", type(x).__name__, str(x)[:150])
