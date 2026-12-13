import sys
sys.path.insert(0, "/root/rounds/r3/canonical-model")
from canonical_model.parse_sql import parse
from canonical_model import analysis as A, sql as S
def Q(sql, d="postgres"): return parse(sql, d)[0]
def blk(sql, d="postgres"): return Q(sql, d).query
def cq(sql, d="postgres"): return [f.rule for f in A.check_query(Q(sql, d))]
res = []
def chk(pid, desc, got, want):
    ok = got == want
    res.append(ok)
    print(f"{'ok  ' if ok else 'WRONG'} {pid} {desc}: got={got!r} want={want!r}")
# --- check_query
chk("C01","outer aggregate inside subquery WHERE (ISO outer reference, legal in PG)", cq("SELECT (SELECT 1 FROM u WHERE u.x = MAX(t.x)) FROM t"), [])
chk("C02","non-grouped column in aggregating select (must error)", cq("SELECT a, b, SUM(x) FROM t GROUP BY a"), ["Q08?"])
chk("C03","window ORDER BY 1 is a constant, not an ordinal", cq("SELECT RANK() OVER (ORDER BY 1) FROM t"), [])
chk("C04","Oracle nested aggregate with GROUP BY is legal", cq("SELECT MAX(SUM(x)) FROM t GROUP BY a", "oracle"), [])
chk("C05","aggregate in GROUP BY via ROLLUP", cq("SELECT a FROM t GROUP BY ROLLUP(a, SUM(b))"), ["Q01"])
chk("C06","window in QUALIFY is fine", cq("SELECT a FROM t QUALIFY ROW_NUMBER() OVER (ORDER BY a) = 1", "snowflake"), [])
chk("C07","aggregate in ON", cq("SELECT * FROM t JOIN u ON t.a = MAX(u.a)"), ["Q01"])
chk("C08","window function in WHERE", cq("SELECT * FROM t WHERE ROW_NUMBER() OVER () = 1"), ["Q02"])
chk("C09","nested window agg over agg legal", cq("SELECT a, SUM(SUM(x)) OVER () FROM t GROUP BY a"), [])
chk("C10","PERCENTILE_CONT without ordering", cq("SELECT PERCENTILE_CONT(0.5) FROM t"), ["Q04"])
chk("C11","UNION width mismatch", cq("SELECT a, b FROM t UNION ALL SELECT a FROM u"), ["Q05"])
chk("C12","VALUES rows width mismatch", cq("SELECT * FROM (VALUES (1, 2), (3)) v"), ["Q05?"])
chk("C13","WHERE a + 1 non-boolean", cq("SELECT * FROM t WHERE a + 1"), ["Q06"])
chk("C14","ordinal in WHERE", cq("SELECT a FROM t ORDER BY 1"), [])
chk("C15","ORDER BY inside aggregate with constant 1", cq("SELECT string_agg(a, ',' ORDER BY 1) FROM t"), [])
chk("C16","aggregate nested inside aggregate's ORDER BY", cq("SELECT string_agg(a, ',' ORDER BY count(*)) FROM t GROUP BY a"), ["Q03"])
chk("C17","aggregate arg holds subquery with aggregate (legal)", cq("SELECT SUM((SELECT COUNT(*) FROM u)) FROM t"), [])
chk("C18","HAVING without GROUP BY over non-agg col", cq("SELECT a FROM t HAVING COUNT(*) > 1"), ["Q08?"])
chk("C19","window function nested in aggregate (illegal)", cq("SELECT SUM(ROW_NUMBER() OVER ()) FROM t"), ["Q03/Q02"])
chk("C20","GROUPING() in WHERE (illegal)", cq("SELECT a FROM t WHERE GROUPING(a) = 0 GROUP BY ROLLUP(a)"), ["Q01"])
# --- item_kind
def ik(sql, i=0, d="postgres"):
    b = blk(sql, d); return A.item_kind(b.select[i], b)
chk("K01","GROUP BY ordinal -> dimension", ik("SELECT upper(a), count(*) FROM t GROUP BY 1"), "dimension")
chk("K02","GROUP BY alias -> dimension", ik("SELECT upper(a) AS u, count(*) FROM t GROUP BY u"), "dimension")
chk("K03","GROUPING(a)", ik("SELECT GROUPING(a) FROM t GROUP BY ROLLUP(a)"), "aggregate")
chk("K04","a+1 grouped by a", ik("SELECT a + 1 FROM t GROUP BY a"), "row_calculation")
chk("K05","CURRENT_TIMESTAMP keyword is not constant", ik("SELECT CURRENT_TIMESTAMP FROM t"), "row_calculation")
chk("K06","GROUP BY ALL: plain column is a dimension", ik("SELECT a, SUM(x) FROM t GROUP BY ALL", 0, "duckdb"), "dimension")
chk("K07","column grouped via ROLLUP", ik("SELECT a, SUM(x) FROM t GROUP BY ROLLUP(a)"), "dimension")
chk("K08","SELECT DISTINCT a (not aggregating)", ik("SELECT DISTINCT a FROM t"), "dimension")
chk("K09","scalar subquery * 2", ik("SELECT (SELECT max(x) FROM u) * 2 FROM t"), "row_calculation")
chk("K10","count(*) FILTER", ik("SELECT count(*) FILTER (WHERE a > 0) FROM t"), "aggregate")
chk("K11","case on aggregate", ik("SELECT CASE WHEN SUM(x) > 0 THEN 1 END FROM t"), "post_aggregate")
chk("K12","quoted vs unquoted grouping key equality", ik('SELECT "A" FROM t GROUP BY a'), "row_calculation?")
# --- join_keys
def jk(sql, d="postgres"):
    return [(k.left_qualifier, k.left_column, k.right_qualifier, k.right_column, k.origin, k.null_safe) for k in A.join_keys(blk(sql, d))]
chk("J01","chained USING", jk("SELECT * FROM a JOIN b USING (k) JOIN c USING (k)"), [("a","k","b","k","using",False),("a|b","k","c","k","using",False)])
chk("J02","Oracle (+) outer key keeps outerness", jk("SELECT * FROM a, b WHERE a.id = b.id(+)", "oracle"), [("a","id","b","id","where-outer",False)])
chk("J03","self join via aliases", jk("SELECT * FROM t t1 JOIN t t2 ON t1.id = t2.pid"), [("t1","id","t2","pid","on",False)])
chk("J04","key with schema-qualified name", jk("SELECT * FROM s.a JOIN s.b ON s.a.id = s.b.id"), [("s.a","id","s.b","id","on",False)])
chk("J05","NATURAL join has implicit keys", jk("SELECT * FROM a NATURAL JOIN b"), ["<needs catalog: flagged>"])
chk("J06","equality to a constant is not a key", jk("SELECT * FROM a JOIN b ON a.k = b.k AND b.x = 1"), [("a","k","b","k","on",False)])
chk("J07","key inside a nested derived table not reported at top", jk("SELECT * FROM a JOIN (SELECT * FROM b JOIN c ON b.k = c.k) d ON a.k = d.k"), [("a","k","d","k","on",False)])
chk("J08","case-insensitive qualifier", jk("SELECT * FROM a JOIN b ON A.k = B.k"), [("A","k","B","k","on",False)])
# --- output_columns
def oc(sql, d="postgres"): return A.output_columns(Q(sql, d).query)
chk("O01","cast keeps name in PG", oc("SELECT x::int FROM t"), ["x"])
chk("O02","->> has no field name in PG", oc("SELECT j->>'a' FROM t"), [None])
chk("O03","INTERSECT BY NAME? (duckdb union by name)", oc("SELECT a, b FROM t UNION BY NAME SELECT b, c FROM u", "duckdb"), ["a","b","c"])
chk("O04","USING merged column under star", oc("SELECT * FROM a JOIN b USING (k)"), ["*"])
chk("O05","BigQuery struct field", oc("SELECT s.f FROM t", "bigquery"), ["f"])
chk("O06","SELECT AS STRUCT", oc("SELECT AS STRUCT a, b FROM t", "bigquery"), [None])
chk("O07","Spark multi-alias posexplode", oc("SELECT posexplode(m) AS (p, k) FROM t", "spark"), ["p","k"])
pass
# --- is_correlated
def ic(sql, outer, cols=frozenset(), d="postgres"):
    b = blk(sql, d); return A.is_correlated(b, set(outer), frozenset(cols))
chk("R01","qualified outer ref", ic("SELECT 1 FROM u WHERE u.k = t.k", {"t"}), True)
chk("R02","inner alias shadows outer at same level", ic("SELECT 1 FROM u t WHERE t.k = 1", {"t"}), False)
chk("R03","deeper alias reuse, shallow outer ref", ic("SELECT (SELECT 1 FROM v t) FROM u WHERE u.k = t.k", {"t"}), True)
chk("R04","case-insensitive qualifier T vs t", ic("SELECT 1 FROM u WHERE u.k = T.k", {"t"}), True)
chk("R05","table name qualifier vs alias (outer 'orders' aliased o)", ic("SELECT 1 FROM u WHERE u.k = orders.k", {"o"}), False)
chk("R06","lateral sibling ref inside subquery not outer", ic("SELECT 1 FROM u, LATERAL (SELECT * FROM v WHERE v.k = u.k) x", {"t"}), False)
chk("R07","unqualified outer column", ic("SELECT 1 FROM u WHERE k = t_k", {"t"}, {"t_k"}), True)
chk("R08","USING alias j (PG16) from outer", ic("SELECT 1 FROM u WHERE u.k = j.k", {"j"}), True)
# --- normalize / equivalent
def ex(sql, d="postgres"): return Q("SELECT 1 FROM t WHERE " + sql, d).query.where
chk("N01","NOT (a = b) == a <> b", A.equivalent(ex("NOT (a = b)"), ex("a <> b")), True)
chk("N02","case-insensitive unquoted ident", A.equivalent(ex("T.A = 1"), ex("t.a = 1")), True)
chk("N03","a <=> b vs a IS NOT DISTINCT FROM b (mysql vs pg)", A.equivalent(ex("a <=> b", "mysql"), ex("a IS NOT DISTINCT FROM b")), True)
chk("N04","x IN (1) vs x = 1", A.equivalent(ex("x IN (1)"), ex("x = 1")), True)
chk("N05","NOT (x IN (1, 2)) vs x NOT IN (1, 2)", A.equivalent(ex("NOT (x IN (1, 2))"), ex("x NOT IN (1, 2)")), True)
chk("N06","IN list order irrelevant", A.equivalent(ex("x IN (1, 2)"), ex("x IN (2, 1)")), True)
chk("N07","BETWEEN vs >= AND <=", A.equivalent(ex("x BETWEEN 1 AND 2"), ex("x >= 1 AND x <= 2")), True)
chk("N08","AND of OR commutes", A.equivalent(ex("(a = 1 OR b = 2) AND c = 3"), ex("c = 3 AND (b = 2 OR a = 1)")), True)
chk("N09","NOT (a < ALL (...)) must NOT become >=", A.equivalent(ex("NOT (a < ALL (SELECT b FROM u))"), ex("a >= ALL (SELECT b FROM u)")), False)
chk("N10","LIKE ESCAPE differs", A.equivalent(ex("s LIKE 'a!%' ESCAPE '!'"), ex("s LIKE 'a!%'")), False)
chk("N11","double negation NOT NOT", A.equivalent(ex("NOT NOT (a = 1)"), ex("a = 1")), True)
chk("N12","NOT a<>b vs a=b with NULL-safe semantic preserved", A.equivalent(ex("NOT (a <> b)"), ex("a = b")), True)
chk("N13","x = NULL is not x IS NULL", A.equivalent(ex("x = NULL"), ex("x IS NULL")), False)
chk("N14","quoted \"A\" vs unquoted a (PG: different)", A.equivalent(ex('"A" = 1'), ex("a = 1")), False)
chk("N15","1.0 vs 1.00 exact literals equal value", A.equivalent(ex("x = 1.0"), ex("x = 1.00")), True)
print(sum(res), "of", len(res), "as expected")
