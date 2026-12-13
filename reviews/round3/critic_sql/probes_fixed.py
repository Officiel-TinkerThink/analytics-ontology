import sys
sys.path.insert(0, "/root/rounds/r3/critic_sql")
from harness import run
P = [
("F03a","snowflake","SELECT LAST_VALUE(x IGNORE NULLS) OVER (ORDER BY d), LAG(x) IGNORE NULLS OVER (ORDER BY d) FROM t"),
("F03b","postgres","SELECT sum(x) OVER w, sum(x) OVER (w) FROM t WINDOW w AS (ORDER BY d)"),
("F06","spark","SELECT * FROM a JOIN b ON a.k <=> b.k"),
("F11","snowflake","SELECT v:a.b[0]::string, v:\"Weird Key\" FROM t"),
("F11b","postgres","SELECT j->'a'->>'b', j#>>'{a,b}', arr[2:3] FROM t"),
("F13","postgres","WITH d AS (DELETE FROM t WHERE x < 0 RETURNING *) SELECT count(*) FROM d"),
("F15","oracle","SELECT * FROM JSON_TABLE(doc, '$.items[*]' COLUMNS (rn FOR ORDINALITY, id NUMBER PATH '$.id'))"),
("F22","postgres","SELECT j.id FROM (a JOIN b USING (id)) AS j"),
("F24","clickhouse","SELECT a, count() FROM t GROUP BY a WITH TOTALS"),
("F24b","mysql","SELECT a, b, sum(x) FROM t GROUP BY a, b WITH ROLLUP"),
("F27","oracle","SELECT LEVEL, ROWNUM, CONNECT_BY_ISLEAF, SYS_CONNECT_BY_PATH(name, '/') FROM t START WITH pid IS NULL CONNECT BY NOCYCLE PRIOR id = pid ORDER SIBLINGS BY name"),
("F28a","duckdb","SELECT COLUMNS('a.*') FROM t"),
("F28b","snowflake","SELECT * ILIKE '%id' FROM t"),
("F28c","bigquery","SELECT a FROM t LEFT UNION ALL BY NAME SELECT a, b FROM u"),
("F28d","postgres","SELECT * FROM t WHERE a = $1 AND b = :b"),
("F28e","tsql","SELECT * FROM t WHERE a = @a"),
("F28f","duckdb","FROM t"),
("F28g","postgres","SELECT FROM t"),
("F28h","oracle","SELECT * FROM t MATCH_RECOGNIZE (PARTITION BY s ORDER BY d MEASURES FINAL LAST(A.p) AS lp ONE ROW PER MATCH AFTER MATCH SKIP PAST LAST ROW PATTERN (A B+) DEFINE B AS B.p > PREV(B.p))"),
("F12","postgres","INSERT INTO t (a, b) VALUES (1, 2) ON CONFLICT (a) WHERE a > 0 DO NOTHING RETURNING a"),
("F12b","duckdb","INSERT INTO t BY NAME SELECT 1 AS b, 2 AS a"),
("F14","postgres","SELECT a, b FROM t WHERE (a, b) IN ((1, 2), (3, 4))"),
("F17","postgres","SELECT * FROM t1 JOIN t2 USING (k) AS j WHERE j.k > 0"),
("F20","snowflake","SELECT * FROM t1 RIGHT OUTER JOIN t2 ON t1.a = t2.a FULL JOIN t3 ON TRUE"),
("F21","postgres","SELECT * FROM t WHERE tsrange(a, b) && tsrange(c, d) AND (a, b) OVERLAPS (c, d) AND arr @> ARRAY[1]"),
("F23","duckdb","SELECT * FROM trades ASOF LEFT JOIN quotes ON trades.sym = quotes.sym AND trades.ts >= quotes.ts"),
("F25","postgres","SELECT x FROM t WHERE x = ANY (SELECT y FROM u) AND x > ALL (SELECT y FROM u) AND x LIKE ANY (ARRAY['a%', 'b%'])"),
("F26","oracle","SELECT MAX(sal) KEEP (DENSE_RANK FIRST ORDER BY hire) FROM emp"),
("F29","mysql","SELECT * FROM t1, t2 STRAIGHT_JOIN t3 ON t2.a = t3.a"),
]
for p in P:
    print(run(*p, show=1300), end="")
