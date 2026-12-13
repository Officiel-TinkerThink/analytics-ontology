"""Build CAM v2 instances for each SQL construct. Run: python3 -I probe_constructs.py"""
import sys; sys.path.insert(0, "/root/rounds/r2/critic_sql")
from h import *
import sqlglot

def P(label, verdict, sql, dialect, adapter, d, note=""):
    try:
        sqlglot.parse_one(sql, read=dialect); p = "parse=ok "
    except Exception as e:
        p = "parse=ERR"
    print(f"[{p}] ", end="")
    return fits(label, verdict, adapter, d, note)

T = tbl("t", alias="t"); U = tbl("u", alias="u")

# --- correlated subqueries
cs = sel(item(agg("max", col("u", "y"))), from_items=[U], where=cmp("eq", col("u", "k"), col("t", "k")))
P("C01", "exact", "SELECT a, (SELECT max(u.y) FROM u WHERE u.k = t.k) FROM t", "postgres", QE,
  sel(item(col("a")), item(subq(cs)), from_items=[T]), "correlated scalar subquery in SELECT")
P("C02", "exact", "SELECT a FROM t WHERE EXISTS (SELECT 1 FROM u WHERE u.k=t.k) AND t.x > (SELECT avg(y) FROM u WHERE u.k=t.k)", "postgres", QE,
  sel(item(col("a")), from_items=[T], where=AND(exists(sel(item(lit(1)), from_items=[U], where=cmp("eq", col("u","k"), col("t","k")))),
      cmp("gt", col("t","x"), subq(cs)))), "WHERE EXISTS + scalar")
P("C03", "exact", "SELECT a FROM t GROUP BY a HAVING count(*) > (SELECT count(*) FROM u WHERE u.k = t.a)", "postgres", QE,
  sel(item(col("a")), from_items=[T], group_by={"elements":[{"kind":"expr","value":col("a")}]},
      having=cmp("gt", agg("count", {"kind":"star"}), subq(sel(item(agg("count",{"kind":"star"})), from_items=[U], where=cmp("eq",col("u","k"),col("t","a")))))), "HAVING correlated")
P("C04", "exact", "SELECT * FROM t JOIN u ON u.k = t.k AND u.v > (SELECT avg(v) FROM u u2 WHERE u2.k = t.k)", "postgres", QE,
  sel(star(), from_items=[join("inner", T, U, AND(cmp("eq",col("u","k"),col("t","k")), cmp("gt", col("u","v"), subq(sel(item(agg("avg",col("v"))), from_items=[tbl("u",alias="u2")], where=cmp("eq",col("u2","k"),col("t","k")))))))]), "ON correlated")

# --- LATERAL
P("L01", "exact", "SELECT * FROM t, LATERAL (SELECT * FROM u WHERE u.k = t.k ORDER BY u.v DESC LIMIT 3) s", "postgres", QE,
  sel(star(), from_items=[T, {"kind":"derived_table","lateral":True,"alias":{"name":"s"},
      "query": sel(star(), from_items=[U], where=cmp("eq",col("u","k"),col("t","k")), order_by=[sk(col("u","v"),direction="desc")], limit={"count":lit(3)})}]))
P("L02", "exact", "SELECT * FROM t CROSS JOIN LATERAL UNNEST(t.arr) WITH ORDINALITY AS x(v, i)", "postgres", QE,
  sel(star(), from_items=[join("cross", T, {"kind":"unnest","values":[col("t","arr")],"with_ordinality":True,"alias":{"name":"x","columns":["v","i"]}})]))
P("L03", "exact", "SELECT * FROM t, LATERAL generate_series(1, t.n) AS g(i)", "postgres", QE,
  sel(star(), from_items=[T, {"kind":"table_function","lateral":True,"call":fn("generate_series",lit(1),col("t","n")),"alias":{"name":"g","columns":["i"]}}]))
P("L04", "loss", "SELECT * FROM t LEFT JOIN LATERAL (SELECT 1 AS x) s ON TRUE", "postgres", QE,
  sel(star(), from_items=[join("left", T, {"kind":"derived_table","lateral":True,"query":sel(item(lit(1),"x")),"alias":{"name":"s"}}, lit(True))]),
  "fits; but OUTER APPLY may be encoded with condition=None OR lit(True): two encodings")

# --- recursive CTE
rec = {"recursive": True, "ctes": [{"name":"r","columns":["id","p"],
  "query":{"kind":"set_operation","op":"union","all":True,
     "left": sel(item(col("id")), item(col("parent")), from_items=[tbl("tree")], where={"kind":"is","value":col("parent"),"test":"null"}),
     "right": sel(item(col("t","id")), item(col("t","parent")), from_items=[join("inner", tbl("tree",alias="t"), tbl("r"), cmp("eq",col("t","parent"),col("r","id")))])},
  "search":{"order":"depth","by":["id"],"set_column":"ord"},
  "cycle":{"columns":["id"],"mark_column":"is_cycle","path_column":"path"}}]}
P("R01", "exact", "WITH RECURSIVE r(id,p) AS (SELECT id, parent FROM tree WHERE parent IS NULL UNION ALL SELECT t.id, t.parent FROM tree t JOIN r ON t.parent = r.id) SEARCH DEPTH FIRST BY id SET ord CYCLE id SET is_cycle USING path SELECT * FROM r", "postgres", QE,
  sel(star(), from_items=[tbl("r")], **{"with": rec}))
mut = {"recursive": True, "ctes":[
  {"name":"even","query":{"kind":"set_operation","op":"union","all":True,"left":sel(item(lit(0),"n")),"right":sel(item(ar("add",col("n"),lit(1))), from_items=[tbl("odd")], where=cmp("lt",col("n"),lit(10)))}},
  {"name":"odd","query":sel(item(ar("add",col("n"),lit(1)),"n"), from_items=[tbl("even")])}]}
P("R02", "exact", "WITH RECURSIVE even AS (SELECT 0 AS n UNION ALL SELECT n+1 FROM odd WHERE n<10), odd AS (SELECT n+1 AS n FROM even) SELECT * FROM even", "postgres", QE,
  sel(star(), from_items=[tbl("even")], **{"with": mut}), "mutual recursion: structure fits (engines vary)")
P("R03", "nofit", "WITH d AS (DELETE FROM t WHERE x < 0 RETURNING *) SELECT count(*) FROM d", "postgres", QE,
  sel(item(agg("count",{"kind":"star"})), from_items=[tbl("d")], **{"with":{"ctes":[{"name":"d","query":{"kind":"delete","target":tbl("t"),"where":cmp("lt",col("x"),lit(0))}}]}}),
  "data-modifying CTE: CTE.query must be a QueryExpression (S16 part still open)")
P("R04", "nofit", "WITH 10 AS n SELECT n FROM t", "clickhouse", QE,
  sel(item(col("n")), from_items=[T], **{"with":{"ctes":[{"name":"n","query":lit(10)}]}}), "ClickHouse scalar WITH expr AS name")

# --- joins
P("J01", "exact", "SELECT * FROM a LEFT JOIN (b JOIN c ON b.id = c.bid) ON a.id = b.aid", "postgres", QE,
  sel(star(), from_items=[join("left", tbl("a"), join("inner", tbl("b"), tbl("c"), cmp("eq",col("b","id"),col("c","bid"))), cmp("eq",col("a","id"),col("b","aid")))]))
P("J02", "nofit", "SELECT j.id FROM (a JOIN b USING (id)) AS j", "postgres", QE,
  sel(item(col("j","id")), from_items=[{**join("inner", tbl("a"), tbl("b"), using=["id"]), "alias":{"name":"j"}}]), "alias on a parenthesized join: JoinedTable has no alias")
P("J03", "loss", "SELECT id FROM a FULL JOIN b USING (id)", "postgres", QE,
  sel(item(col("id")), from_items=[join("full", tbl("a"), tbl("b"), using=["id"])]), "merged COALESCE column has no node; ColumnRef id can't resolve to it")
P("J04", "exact", "SELECT * FROM a NATURAL LEFT JOIN b", "postgres", QE,
  sel(star(), from_items=[join("left", tbl("a"), tbl("b"), natural=True)]))
P("J05", "invalid-accepted", "-- NATURAL JOIN b USING (x) ON ... (illegal)", "postgres", QE,
  sel(star(), from_items=[join("inner", tbl("a"), tbl("b"), cmp("eq",col("a","x"),col("b","x")), natural=True, using=["x"])]), "accepts natural+using+on together")
P("J06", "exact", "SELECT * FROM a LEFT SEMI JOIN b ON a.k = b.k", "spark", QE,
  sel(star(), from_items=[join("left_semi", tbl("a"), tbl("b"), cmp("eq",col("a","k"),col("b","k")))]))
P("J07", "exact", "SELECT * FROM a WHERE a.k NOT IN (SELECT k FROM b)", "postgres", QE,
  sel(star(), from_items=[tbl("a")], where=NOT({"kind":"in","value":col("a","k"),"subquery":sel(item(col("k")), from_items=[tbl("b")])})))
P("J08", "loss", "SELECT * FROM trades t ASOF JOIN quotes q MATCH_CONDITION (t.ts >= q.ts) ON t.sym = q.sym", "snowflake", QE,
  sel(star(), from_items=[join("inner", tbl("trades",alias="t"), tbl("quotes",alias="q"), AND(cmp("gte",col("t","ts"),col("q","ts")), cmp("eq",col("t","sym"),col("q","sym"))), match="asof")]),
  "MATCH_CONDITION and ON share one slot; must AND them")
P("J09", "exact", "SELECT * FROM trades t ASOF LEFT JOIN quotes q ON t.sym = q.sym AND t.ts >= q.ts", "duckdb", QE,
  sel(star(), from_items=[join("left", tbl("trades",alias="t"), tbl("quotes",alias="q"), AND(cmp("eq",col("t","sym"),col("q","sym")), cmp("gte",col("t","ts"),col("q","ts"))), match="asof")]))
P("J10", "noncanon", "SELECT * FROM a JOIN b ON a.ts BETWEEN b.s AND b.e", "postgres", QE,
  sel(star(), from_items=[join("inner", tbl("a"), tbl("b"), {"kind":"between","value":col("a","ts"),"low":col("b","s"),"high":col("b","e")}, match="range")]),
  "match=range vs match=equality both valid for identical SQL (stored derived fact)")
P("J11", "exact", "SELECT * FROM t ANY LEFT JOIN u USING (k)", "clickhouse", QE,
  sel(star(), from_items=[join("left", T, U, using=["k"], strictness="any")]))
P("J12", "nofit", "SELECT * FROM a, b WHERE a.id = b.id(+)", "oracle", QE,
  sel(star(), from_items=[tbl("a"), tbl("b")], where=cmp("eq", col("a","id"), col("b","id"))),
  "Oracle (+) lives on a column in WHERE; outer_marker is on JoinedTable, which a comma join does not have")
P("J13", "exact", "SELECT * FROM t CROSS APPLY dbo.fn(t.id) f", "tsql", QE,
  sel(star(), from_items=[join("cross", T, {"kind":"table_function","lateral":True,"call":{**fn("fn",col("t","id")),"schema_path":["dbo"]},"alias":{"name":"f"}})]))
P("J14", "exact", "SELECT * FROM a POSITIONAL JOIN b", "duckdb", QE, sel(star(), from_items=[join("positional", tbl("a"), tbl("b"))]))

# --- grouping
gs = {"elements":[{"kind":"expr","value":col("a")},{"kind":"rollup","elements":[[col("b")],[col("c"),col("d")]]},{"kind":"cube","elements":[[col("e")]]},
      {"kind":"grouping_sets","elements":[{"kind":"set","values":[col("f"),col("g")]},{"kind":"rollup","elements":[[col("h")]]},{"kind":"empty"}]}]}
P("G01", "exact", "SELECT a, GROUPING(b), GROUPING_ID(b,c), sum(x) FROM t GROUP BY a, ROLLUP(b,(c,d)), CUBE(e), GROUPING SETS ((f,g), ROLLUP(h), ())", "postgres", QE,
  sel(item(col("a")), item(fn("grouping",col("b"))), item(fn("grouping_id",col("b"),col("c"))), item(agg("sum",col("x"))), from_items=[T], group_by=gs))
P("G02", "noncanon", "GROUP BY GROUPING SETS (a, (a))", "postgres", QE,
  sel(item(col("a")), from_items=[T], group_by={"elements":[{"kind":"grouping_sets","elements":[{"kind":"expr","value":col("a")},{"kind":"set","values":[col("a")]}]}]}),
  "single-column set: GroupingExpr or ExpressionSet")
P("G03", "loss", "SELECT a, b, sum(x) FROM t GROUP BY a, b WITH ROLLUP", "mysql", QE,
  sel(item(col("a")), item(col("b")), item(agg("sum",col("x"))), from_items=[T], group_by={"elements":[{"kind":"expr","value":col("a")},{"kind":"expr","value":col("b")}],"with_totals":True}),
  "with_totals conflates MySQL WITH ROLLUP (all subtotals) and ClickHouse WITH TOTALS (one totals row); ClickHouse WITH CUBE has no slot")

# --- aggregates
P("A01", "exact", "SELECT count(*) FILTER (WHERE x>0), sum(x) FILTER (WHERE y) OVER (PARTITION BY g) FROM t", "postgres", QE,
  sel(item(agg("count",{"kind":"star"},filter=cmp("gt",col("x"),lit(0)))), item(win(agg("sum",col("x"),filter=col("y")), partition_by=[col("g")])), from_items=[T]))
P("A02", "exact", "SELECT percentile_cont(0.5) WITHIN GROUP (ORDER BY x), rank(5) WITHIN GROUP (ORDER BY x), mode() WITHIN GROUP (ORDER BY y) FROM t", "postgres", QE,
  sel(item(agg("percentile_cont",lit(0.5),within_group=[sk(col("x"))])), item(agg("rank",lit(5),within_group=[sk(col("x"))])), item(agg("mode",within_group=[sk(col("y"))])), from_items=[T]))
P("A03", "nofit", "SELECT ARRAY_AGG(x IGNORE NULLS ORDER BY y LIMIT 10) FROM t", "bigquery", QE,
  sel(item(agg("array_agg",col("x"),null_treatment="ignore",order_by=[sk(col("y"))])), from_items=[T]), "inner LIMIT has no slot")
P("A04", "nofit", "SELECT quantiles(0.5, 0.9)(x) FROM t", "clickhouse", QE,
  sel(item(agg("quantiles",col("x"))), from_items=[T]), "parametric aggregate: parameter list (0.5, 0.9) has no slot distinct from args")
P("A05", "nofit", "SELECT LISTAGG(x, ',') WITHIN GROUP (ORDER BY x) ON OVERFLOW TRUNCATE '...' WITH COUNT FROM t", "oracle", QE,
  sel(item(agg("listagg",col("x"),lit(","),within_group=[sk(col("x"))])), from_items=[T]), "ON OVERFLOW lost")
P("A06", "nofit", "SELECT ANY_VALUE(name HAVING MAX amount) FROM t", "bigquery", QE,
  sel(item(agg("any_value",col("name"))), from_items=[T]), "HAVING MAX/MIN modifier lost")

# --- windows
P("W01", "exact", "SELECT sum(x) OVER w2 FROM t WINDOW w1 AS (PARTITION BY a), w2 AS (w1 ORDER BY b RANGE BETWEEN INTERVAL '7' DAY PRECEDING AND CURRENT ROW EXCLUDE TIES)", "postgres", QE,
  sel(item(win(agg("sum",col("x")), base_window="w2")), from_items=[T], windows=[{"name":"w1","partition_by":[col("a")]},
      {"name":"w2","base_window":"w1","order_by":[sk(col("b"))],"frame":{"unit":"range","start":{"bound":"preceding","offset":{"kind":"interval","value":lit("7"),"unit":"day"}},"end":{"bound":"current_row"},"exclusion":"ties"}}]))
P("W02", "loss", "SELECT LAST_VALUE(x IGNORE NULLS) OVER (ORDER BY d), LAG(x) IGNORE NULLS OVER (ORDER BY d) FROM t", "snowflake", QE,
  sel(item(win(fn("last_value",col("x")), order_by=[sk(col("d"))])), item(win(fn("lag",col("x")), order_by=[sk(col("d"))])), from_items=[T]),
  "IGNORE NULLS has no slot on FunctionCall/WindowCall (only on AggregateCall)")
P("W03", "exact", "SELECT a, sum(sum(x)) OVER () / sum(x) FROM t GROUP BY a", "postgres", QE,
  sel(item(col("a")), item(ar("div", win(agg("sum",agg("sum",col("x")))), agg("sum",col("x")))), from_items=[T], group_by={"elements":[{"kind":"expr","value":col("a")}]}))
P("W04", "loss", "SELECT count(*) OVER w FROM t WINDOW w AS (ORDER BY x ROWS 2 PRECEDING) -- OVER w vs OVER (w)", "postgres", QE,
  sel(item(win(agg("count",{"kind":"star"}), base_window="w")), from_items=[T], windows=[{"name":"w","order_by":[sk(col("x"))],"frame":{"unit":"rows","start":{"bound":"preceding","offset":lit(2)}}}]),
  "OVER w and OVER (w) collapse; ISO forbids OVER (w) when w has a frame")
P("W05", "exact", "SELECT a FROM t QUALIFY row_number() OVER (PARTITION BY a ORDER BY b DESC NULLS LAST) = 1", "snowflake", QE,
  sel(item(col("a")), from_items=[T], qualify=cmp("eq", win(fn("row_number"), partition_by=[col("a")], order_by=[sk(col("b"),direction="desc",nulls="last")]), lit(1))))
P("W06", "exact", "SELECT DISTINCT ON (a) a, b FROM t ORDER BY a, b DESC", "postgres", QE,
  sel(item(col("a")), item(col("b")), from_items=[T], distinct=True, distinct_on=[col("a")], order_by=[sk(col("a")), sk(col("b"),direction="desc")]))
P("W07", "exact", "SELECT sum(x) OVER (ORDER BY d GROUPS BETWEEN 1 PRECEDING AND 1 FOLLOWING EXCLUDE CURRENT ROW) FROM t", "postgres", QE,
  sel(item(win(agg("sum",col("x")), order_by=[sk(col("d"))], frame={"unit":"groups","start":{"bound":"preceding","offset":lit(1)},"end":{"bound":"following","offset":lit(1)},"exclusion":"current_row"})), from_items=[T]))

# --- pivot
P("V01", "exact", "SELECT * FROM t PIVOT (SUM(amt) AS s, COUNT(*) AS c FOR m IN ('JAN' AS jan, 'FEB' AS feb)) AS p", "bigquery", QE,
  sel(star(), from_items=[{"kind":"pivot","source":T,"aggregates":[{"call":agg("sum",col("amt")),"alias":"s"},{"call":agg("count",{"kind":"star"}),"alias":"c"}],
    "pivot_columns":[col("m")],"values":[{"value":lit("JAN"),"alias":"jan"},{"value":lit("FEB"),"alias":"feb"}],"alias":{"name":"p"}}]))
P("V02", "loss", "SELECT * FROM t PIVOT (SUM(amt) FOR m IN (ANY ORDER BY m DESC)) DEFAULT ON NULL (0)", "snowflake", QE,
  sel(star(), from_items=[{"kind":"pivot","source":T,"aggregates":[{"call":agg("sum",col("amt"))}],"pivot_columns":[col("m")],"default_on_null":lit(0)}]),
  "ANY ORDER BY lost; ANY and IN (SELECT ...) have no explicit form (empty values = ANY)")
P("V03", "loss", "SELECT * FROM t UNPIVOT ((v1, v2) FOR (n1, n2) IN ((a, b) AS ('x','y'), (c, d) AS ('z','w')))", "oracle", QE,
  sel(star(), from_items=[{"kind":"unpivot","source":T,"value_columns":["v1","v2"],"name_column":"n1","sources":[{"columns":["a","b"],"alias":{"kind":"row","items":[lit("x"),lit("y")]}},{"columns":["c","d"],"alias":{"kind":"row","items":[lit("z"),lit("w")]}}]}]),
  "name_column is one string: multi-column FOR (n1, n2) lost")
P("V04", "nofit", "UNPIVOT t ON COLUMNS(* EXCLUDE (id)) INTO NAME k VALUE v", "duckdb", QE,
  sel(star(), from_items=[{"kind":"unpivot","source":T,"value_columns":["v"],"name_column":"k","sources":[{"columns":["*"]}]}]), "column pattern can't be a source; hack '*' string")

# --- match_recognize
P("M01", "loss", "SELECT * FROM t MATCH_RECOGNIZE (PARTITION BY s ORDER BY d MEASURES FINAL LAST(B.d) AS ed, MATCH_NUMBER() AS mn ONE ROW PER MATCH AFTER MATCH SKIP PAST LAST ROW PATTERN (A B+) DEFINE B AS price < PREV(price))", "snowflake", QE,
  sel(star(), from_items=[{"kind":"match_recognize","source":T,"partition_by":[col("s")],"order_by":[sk(col("d"))],
     "measures":[item(fn("last",col("B","d")),"ed"), item(fn("match_number"),"mn")],"after_match":"SKIP PAST LAST ROW","pattern":"A B+",
     "variables":[{"name":"A"},{"name":"B","definition":cmp("lt",col("price"),fn("prev",col("price")))}]}]), "FINAL/RUNNING semantics lost")

# --- time travel, sample, values
P("T01", "exact", "SELECT * FROM t FOR SYSTEM_TIME AS OF TIMESTAMP_SUB(CURRENT_TIMESTAMP(), INTERVAL 1 HOUR)", "bigquery", QE,
  sel(star(), from_items=[tbl("t", time_travel={"kind":"as_of_timestamp","point":fn("timestamp_sub",fn("current_timestamp"),{"kind":"interval","value":lit(1),"unit":"hour"})})]))
P("T02", "loss", "SELECT * FROM t CHANGES (INFORMATION => APPEND_ONLY) AT (OFFSET => -3600) END (TIMESTAMP => '2024-01-01'::timestamp)", "snowflake", QE,
  sel(star(), from_items=[tbl("t", time_travel={"kind":"changes","point":lit(-3600),"point_kind":"OFFSET","end":lit("2024-01-01")})]),
  "INFORMATION mode lost; one point_kind for both AT and END")
P("T03", "exact", "SELECT * FROM t TABLESAMPLE BERNOULLI (10) REPEATABLE (42)", "postgres", QE,
  sel(star(), from_items=[tbl("t", sample={"method":"bernoulli","size":lit(10),"seed":lit(42)})]))
P("T04", "nofit", "SELECT * FROM t SAMPLE 0.1 OFFSET 0.5", "clickhouse", QE,
  sel(star(), from_items=[tbl("t", sample={"size":lit(0.1),"unit":"fraction"})]), "sample OFFSET lost")
P("T05", "nofit", "SELECT * FROM a JOIN b USING (k) USING SAMPLE 10%", "duckdb", QE,
  sel(star(), from_items=[join("inner",tbl("a"),tbl("b"),using=["k"])]), "query-level USING SAMPLE (after joins) has no slot")
P("T06", "noncanon", "SELECT * FROM (VALUES (1,'a'),(2,'b')) AS v(id, name)", "postgres", QE,
  sel(star(), from_items=[{"kind":"values_ref","rows":[[lit(1),lit("a")],[lit(2),lit("b")]],"alias":{"name":"v","columns":["id","name"]}}]),
  "ValuesRef ... also DerivedTable(ValuesQuery) validates for the same SQL")
P("T07", "exact", "VALUES (1),(2) ORDER BY 1 LIMIT 1", "postgres", QE,
  {"kind":"values","rows":[[lit(1)],[lit(2)]],"order_by":[sk({"kind":"ordinal_ref","position":1})],"limit":{"count":lit(1)}})

# --- set ops
P("O01", "exact", "SELECT a FROM t UNION ALL SELECT a FROM u ORDER BY 1 LIMIT 5", "postgres", QE,
  {"kind":"set_operation","op":"union","all":True,"left":sel(item(col("a")),from_items=[T]),"right":sel(item(col("a")),from_items=[U]),"order_by":[sk({"kind":"ordinal_ref","position":1})],"limit":{"count":lit(5)}})
P("O02", "loss", "SELECT * FROM t LEFT UNION ALL BY NAME SELECT * FROM u", "bigquery", QE,
  {"kind":"set_operation","op":"union","all":True,"outer":True,"matching":"by_name","left":sel(star(),from_items=[T]),"right":sel(star(),from_items=[U])},
  "outer:bool can't tell LEFT from FULL; BY NAME ON (cols) and STRICT CORRESPONDING lost")
P("O03", "exact", "SELECT * FROM t EXCEPT CORRESPONDING BY (a, b) SELECT * FROM u", "postgres", QE,
  {"kind":"set_operation","op":"except","matching":"corresponding","corresponding_columns":["a","b"],"left":sel(star(),from_items=[T]),"right":sel(star(),from_items=[U])})

# --- limits
P("Lm1", "exact", "SELECT TOP (@n) PERCENT WITH TIES a FROM t ORDER BY a", "tsql", QE,
  sel(item(col("a")), from_items=[T], order_by=[sk(col("a"))], limit={"count":{"kind":"parameter","style":"named","name":"n"},"percent":True,"with_ties":True,"syntax":"top"}))
P("Lm2", "exact", "SELECT a FROM t ORDER BY a OFFSET 10 ROWS FETCH NEXT ? ROWS WITH TIES", "postgres", QE,
  sel(item(col("a")), from_items=[T], order_by=[sk(col("a"))], limit={"count":{"kind":"parameter","style":"positional","position":1},"offset":lit(10),"with_ties":True,"syntax":"fetch"}))
P("Lm3", "nofit", "SELECT * FROM t ORDER BY ts DESC LIMIT 2 BY user_id LIMIT 10", "clickhouse", QE,
  sel(star(), from_items=[T], order_by=[sk(col("ts"),direction="desc")], limit={"count":lit(2),"limit_by":[col("user_id")]}), "LIMIT n BY plus overall LIMIT need two counts; RowLimit has one")

# --- nulls, case, casts, literals
P("N01", "noncanon", "a IS NOT DISTINCT FROM b  vs  a <=> b", "mysql", EX,
  cmp("null_safe_eq", col("a"), col("b")), "also NOT(IsPredicate distinct_from): two encodings of the same predicate")
P("N02", "exact", "CASE status WHEN 'A' THEN 1 ELSE 0 END; CASE WHEN x IS NULL THEN COALESCE(y, NULLIF(z, 0)) END", "postgres", EX,
  {"kind":"case","operand":col("status"),"branches":[{"when":lit("A"),"then":lit(1)}],"else":lit(0)})
dec = fits("N03", "loss", EX, lit(0.1), "decimal literal 0.10 stored as float")
print("       N03 json:", EX.dump_json(dec), " 123456789012345678.123 ->", EX.dump_json(EX.validate_python(lit(123456789012345678.123))))
P("N04", "exact", "CAST(x AS DECIMAL(10,2)), TRY_CAST(y AS INT), DATE '2024-01-01', TIMESTAMP WITH TIME ZONE '2024-01-01 00:00+02'", "postgres", EX,
  {"kind":"cast","value":col("x"),"to":{"family":"decimal","precision":10,"scale":2}})
P("N05", "exact", "d + INTERVAL '1-2' YEAR TO MONTH", "postgres", EX, ar("add", col("d"), {"kind":"interval","value":lit("1-2"),"unit":"year","end_unit":"month"}))
P("N06", "nofit", "INTERVAL 5 NANOSECOND / EXTRACT(EPOCH FROM d) / DATE_TRUNC('isoweek', d)", "duckdb", EX,
  {"kind":"interval","value":lit(5),"unit":"nanosecond"}, "TimeUnit lacks nanosecond, epoch, isoweek, decade...")
P("N07", "exact", "ts AT TIME ZONE 'UTC', CONVERT_TIMEZONE('UTC','America/NY', ts)", "postgres", EX, ar("at_time_zone", col("ts"), lit("UTC")))
P("N08", "exact", "name COLLATE \"C\"", "postgres", EX, ar("collate", col("name"), collation='"C"'))

# --- semi-structured
P("S01", "noncanon", "v:a.b[0]::string", "snowflake", EX,
  {"kind":"cast","value":{"kind":"path","base":col("v"),"syntax":"colon","steps":[{"field":"a"},{"field":"b"},{"index":lit(0)}]},"to":{"family":"string"}},
  "one syntax tag for colon+dot+bracket steps; nested PathAccess also valid")
P("S02", "loss", "j->'a'->>'b'", "postgres", EX,
  {"kind":"path","base":col("j"),"syntax":"json_path","steps":[{"field":"a"},{"field":"b"}]},
  "PathAccess (the docstring's own example) cannot mark last step as ->> (text); Arithmetic json_get/json_get_text is a 2nd encoding")
P("S03", "loss", "SELECT * FROM JSON_TABLE(doc, '$.items[*]' COLUMNS (rn FOR ORDINALITY, id INT PATH '$.id' NULL ON ERROR, NESTED PATH '$.tags[*]' COLUMNS (tag TEXT PATH '$')))", "mysql", QE,
  sel(star(), from_items=[{"kind":"table_function","call":fn("json_table",col("doc"),lit("$.items[*]")),"columns":[{"name":"rn"},{"name":"id","data_type":{"family":"integer"},"path":"$.id"},{"name":"tag","path":"$"}]}]),
  "FOR ORDINALITY, ON ERROR/EMPTY, NESTED PATH lost")
P("S04", "exact", "SELECT f.value FROM t, LATERAL FLATTEN(input => t.v:items, outer => TRUE) f", "snowflake", QE,
  sel(item(col("f","value")), from_items=[T, {"kind":"table_function","lateral":True,"call":fn("flatten",{"kind":"named_argument","name":"input","value":{"kind":"path","base":col("t","v"),"syntax":"colon","steps":[{"field":"items"}]}},{"kind":"named_argument","name":"outer","value":lit(True)}),"alias":{"name":"f"}}]))
P("S05", "nofit", "SELECT arr[2:3], [x*2 FOR x IN l IF x>1] FROM t", "duckdb", EX,
  {"kind":"path","base":col("arr"),"syntax":"bracket","steps":[{"index":lit(2)}]}, "array slice has no slot; list comprehension none")
P("S06", "loss", "SELECT STRUCT<a INT64, b STRING>(1, 'x'), ARRAY<INT64>[1,2], MAP {'k': 1}, TRANSFORM(arr, (x, i) -> x + i)", "bigquery", EX,
  {"kind":"struct","fields":[lit(1),lit("x")]}, "typed constructors: declared type lost")

# --- parameters, identifiers, stages
P("P01", "loss", "SELECT * FROM t WHERE a = :a AND b = @b AND c = $c AND d = %(d)s AND e = ${e}", "snowflake", EX,
  cmp("eq", col("a"), {"kind":"parameter","style":"named","name":"a"}), ":a @b $c all 'named' (prefix lost); %(d)s and ${e} have no style")
P("P02", "nofit", "SELECT * FROM IDENTIFIER(:tbl)", "snowflake", QE,
  sel(star(), from_items=[tbl(":tbl")]), "TableRef.path is strings only: a parameterised table name has no slot")
P("P03", "nofit", "SELECT t.$1, t.$2 FROM @stage/path/ (FILE_FORMAT => 'csv', PATTERN => '.*gz') t", "snowflake", QE,
  sel(item(col("t","$1")), from_items=[tbl("@stage/path/", alias="t")]), "stage location and its options; $1 is a positional column, not a parameter")

# --- statements
mrg = {"kind":"merge","target":tbl("t",alias="tg"),"source":tbl("s",alias="sr"),"on":cmp("eq",col("tg","id"),col("sr","id")),
  "clauses":[{"matched":True,"condition":col("sr","del"),"action":"delete"},
             {"matched":True,"action":"update","assignments":[{"column":["v"],"value":col("sr","v")}]},
             {"matched":False,"action":"insert","insert_columns":["id","v"],"insert_values":[col("sr","id"),col("sr","v")]},
             {"matched":False,"by_source":True,"action":"delete"}]}
P("D01", "exact", "MERGE INTO t tg USING s sr ON tg.id=sr.id WHEN MATCHED AND sr.del THEN DELETE WHEN MATCHED THEN UPDATE SET v=sr.v WHEN NOT MATCHED THEN INSERT (id,v) VALUES (sr.id,sr.v) WHEN NOT MATCHED BY SOURCE THEN DELETE", "tsql", ST, mrg)
P("D02", "nofit", "MERGE INTO t USING s ON t.id=s.id WHEN MATCHED THEN UPDATE SET * WHEN NOT MATCHED THEN INSERT *", "databricks", ST,
  {**mrg, "clauses":[{"matched":True,"action":"update"},{"matched":False,"action":"insert"}]}, "UPDATE SET * / INSERT * have no slot (empty lists look like 'nothing')")
P("D03", "invalid-accepted", "WHEN MATCHED BY SOURCE (not SQL)", "tsql", ST, {**mrg, "clauses":[{"matched":True,"by_source":True,"action":"insert"}]}, "matched+by_source and matched+insert accepted")
P("D04", "loss", "INSERT INTO t (a,b) VALUES (1,2) ON CONFLICT ON CONSTRAINT t_pk DO UPDATE SET b = EXCLUDED.b WHERE t.b < EXCLUDED.b", "postgres", ST,
  {"kind":"insert","target":tbl("t"),"columns":["a","b"],"source":{"kind":"values","rows":[[lit(1),lit(2)]]},"conflict_target":["t_pk"],
   "on_conflict":[{"matched":True,"action":"update","assignments":[{"column":["b"],"value":col("excluded","b")}],"condition":cmp("lt",col("t","b"),col("excluded","b"))}]},
  "constraint name vs column list indistinguishable; conflict target index expression/WHERE lost")
P("D05", "loss", "INSERT OVERWRITE TABLE t PARTITION (dt='2024-01-01') SELECT a, b FROM s", "spark", ST,
  {"kind":"insert","target":tbl("t"),"overwrite":True,"source":sel(item(col("a")),item(col("b")),from_items=[tbl("s")])}, "static partition spec lost")
P("D06", "exact", "CREATE OR REPLACE TABLE x AS SELECT * FROM t", "snowflake", ST,
  {"kind":"create","object_kind":"table","target":tbl("x"),"replace":True,"query":sel(star(),from_items=[T])})
P("D07", "loss", "CREATE TABLE x (id INT PRIMARY KEY, amt NUMERIC CHECK (amt>0), net NUMERIC GENERATED ALWAYS AS (amt*0.9) STORED)", "postgres", ST,
  {"kind":"create","object_kind":"table","target":tbl("x"),"columns":[{"name":"id","data_type":{"family":"integer"}},{"name":"amt"},{"name":"net"}]},
  "keys, checks, generated expressions lost (physical.Column has 'generated', CreateStatement doesn't)")
P("D08", "nofit", "CREATE TEMPORARY VIEW v AS SELECT 1", "spark", ST,
  {"kind":"create","object_kind":"view","target":tbl("v"),"query":sel(item(lit(1)))}, "CreateKind mixes 'temporary' with object kind: temp view impossible")
P("D09", "exact", "UPDATE t SET v = s.v FROM s WHERE t.id = s.id", "postgres", ST,
  {"kind":"update","target":tbl("t"),"assignments":[{"column":["v"],"value":col("s","v")}],"from_items":[tbl("s")],"where":cmp("eq",col("t","id"),col("s","id"))})
P("D10", "nofit", "UPDATE t SET (a, b) = (SELECT x, y FROM s WHERE s.id = t.id)", "postgres", ST,
  {"kind":"update","target":tbl("t"),"assignments":[{"column":["a","b"],"value":subq(sel(item(col("x")),item(col("y")),from_items=[tbl("s")]))}]},
  "Assignment.column is ambiguous: a path (t.a / s.f) or a column list?")
P("D11", "nofit", "UPDATE t JOIN s ON t.id = s.id SET t.v = s.v", "mysql", ST,
  {"kind":"update","target":tbl("t"),"assignments":[{"column":["t","v"],"value":col("s","v")}],"from_items":[tbl("s")]}, "multi-table UPDATE: target must be a TableRef")
P("D12", "exact", "DELETE FROM t USING s WHERE t.id = s.id RETURNING t.*", "postgres", ST,
  {"kind":"delete","target":tbl("t"),"using":[tbl("s")],"where":cmp("eq",col("t","id"),col("s","id")),"returning":[star(qualifier=["t"])]})
P("D13", "nofit", "INSERT ALL WHEN a>0 THEN INTO p VALUES (a) ELSE INTO n VALUES (a) SELECT a FROM t", "snowflake", ST,
  {"kind":"insert","target":tbl("p"),"source":sel(item(col("a")),from_items=[T])}, "multi-table conditional INSERT")

# --- CONNECT BY
P("K01", "loss", "SELECT id, LEVEL, SYS_CONNECT_BY_PATH(name,'/'), CONNECT_BY_ROOT name FROM emp START WITH mgr IS NULL CONNECT BY NOCYCLE PRIOR id = mgr ORDER SIBLINGS BY name", "oracle", QE,
  sel(item(col("id")), item(col("level")), item(fn("sys_connect_by_path",col("name"),lit("/"))), item(ar("connect_by_root",col("name"))), from_items=[tbl("emp")],
      connect_by={"start_with":{"kind":"is","value":col("mgr"),"test":"null"},"connect_by":cmp("eq",ar("prior",col("id")),col("mgr")),"nocycle":True,"order_siblings_by":[sk(col("name"))]}),
  "LEVEL / CONNECT_BY_ISLEAF / ROWNUM become ColumnRefs a binder will try to resolve to a Field")

# --- dialect oddities
P("X01", "noncanon", "SELECT * FROM t LEFT ARRAY JOIN arr AS a", "clickhouse", QE,
  sel(star(), from_items=[T, {"kind":"unnest","values":[col("arr")],"alias":{"name":"a"},"outer":True}]),
  "also JoinedTable(left, t, UnnestRef) or comma+UnnestRef(outer): several encodings")
P("X02", "exact", "SELECT a FROM t PREWHERE b = 1 WHERE c > 0", "clickhouse", QE, sel(item(col("a")), from_items=[tbl("t",final=True)], prewhere=cmp("eq",col("b"),lit(1)), where=cmp("gt",col("c"),lit(0))))
P("X03", "exact", "SELECT AS STRUCT 1 AS a, 2 AS b", "bigquery", QE, sel(item(lit(1),"a"), item(lit(2),"b"), select_as="struct"))
P("X04", "loss", "SELECT x, off FROM t, UNNEST(t.arr) AS x WITH OFFSET", "bigquery", QE,
  sel(item(col("x")), from_items=[T, {"kind":"unnest","values":[col("t","arr")],"alias":{"name":"x"},"offset_alias":"offset"}]),
  "WITH OFFSET without AS needs an invented alias; 0-based OFFSET vs 1-based ORDINALITY only implied")
P("X05", "nofit", "SELECT * FROM t LATERAL VIEW OUTER posexplode(arr) e AS pos, v", "spark", QE,
  sel(star(), from_items=[T, {"kind":"table_function","lateral":True,"call":fn("posexplode",col("arr")),"alias":{"name":"e","columns":["pos","v"]}}]),
  "TableFunctionRef has no outer; UnnestRef has outer but no generator name: one of the two is lost")
P("X06", "exact", "SELECT * EXCLUDE (a) RENAME (b AS c) REPLACE (d*2 AS d) FROM t", "snowflake", QE,
  sel(star(except_columns=["a"], rename=[["b","c"]], replace=[{"kind":"named_argument","name":"d","value":ar("mul",col("d"),lit(2))}]), from_items=[T]))
P("X07", "noncanon", "SELECT * FROM t", "postgres", QE, sel(item({"kind":"star"}), from_items=[T]), "ExpressionItem(Star) validates as well as StarItem")
P("X08", "nofit", "SELECT * FROM TABLE(my_udtf(t.x) OVER (PARTITION BY t.g ORDER BY t.d))", "snowflake", QE,
  sel(star(), from_items=[T, {"kind":"table_function","call":fn("my_udtf",col("t","x"))}]), "UDTF OVER (PARTITION BY/ORDER BY) lost")
P("X09", "loss", "SELECT max(COLUMNS('^amt_')) FROM t", "duckdb", QE, sel(item(agg("max",{"kind":"star","like_pattern":"^amt_"})), from_items=[T]), "regex vs ILIKE kind lost")
P("X10", "noncanon", "FROM t   (DuckDB: SELECT *)   vs   SELECT FROM t (PG: zero columns)", "duckdb", QE, sel(from_items=[T]), "both map to select=()")
P("X11", "exact", "SELECT * FROM t FOR UPDATE SKIP LOCKED", "postgres", QE, sel(star(), from_items=[T], locking="FOR UPDATE SKIP LOCKED"))
