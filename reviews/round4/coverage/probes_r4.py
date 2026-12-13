import sys, json, collections
sys.path.insert(0, "/root/rounds/r4/coverage")
import h4
P = [
("N01","teradata","SELECT a, b FROM t QUALIFY ROW_NUMBER() OVER (PARTITION BY a ORDER BY b DESC) = 1"),
("N02","teradata","SELECT * FROM t SAMPLE 100"),
("N03","teradata","SELECT * FROM t SAMPLE .25, .25"),
("N04","teradata","SEL a FROM t WHERE b = 1"),
("N05","teradata","SELECT TOP 10 WITH TIES a FROM t ORDER BY a"),
("N06","trino","SELECT u.x, u.n FROM t CROSS JOIN UNNEST(arr) WITH ORDINALITY AS u(x, n)"),
("N07","trino","SELECT transform(arr, x -> x + 1), filter(arr, x -> x > 0), reduce(arr, 0, (s, x) -> s + x, s -> s) FROM t"),
("N08","trino","SELECT u.k, u.v FROM t CROSS JOIN UNNEST(m) AS u(k, v)"),
("N09","presto","SELECT approx_percentile(x, 0.5), array_agg(x ORDER BY y) FROM t"),
("N10","trino","SELECT * FROM TABLE(exclude_columns(input => TABLE(t), columns => DESCRIPTOR(a)))"),
("N11","oracle","SELECT y, s FROM t MODEL DIMENSION BY (y) MEASURES (s) RULES (s[2025] = s[2024] * 1.1)"),
("N12","tsql","SELECT * FROM t FOR SYSTEM_TIME AS OF '2024-01-01'"),
("N13","tsql","SELECT * FROM t FOR SYSTEM_TIME BETWEEN '2024-01-01' AND '2024-02-01'"),
("N14","tsql","SELECT * FROM t FOR SYSTEM_TIME ALL"),
("N15","mysql","SELECT jt.id FROM t, JSON_TABLE(t.doc, '$[*]' COLUMNS (id INT PATH '$.id')) AS jt"),
("N16","postgres","SELECT e.v, e.n FROM t, LATERAL jsonb_array_elements(t.j) WITH ORDINALITY AS e(v, n)"),
("N17","postgres","SELECT * FROM ROWS FROM (generate_series(1, 3), unnest(ARRAY['a', 'b'])) WITH ORDINALITY AS r(a, b, n)"),
("N18","postgres","SELECT SUM(x) OVER (ORDER BY d ROWS BETWEEN 1 PRECEDING AND 1 FOLLOWING EXCLUDE CURRENT ROW) FROM t"),
("N19","postgres","SELECT SUM(x) OVER (ORDER BY d GROUPS BETWEEN 1 PRECEDING AND CURRENT ROW EXCLUDE TIES) FROM t"),
("N20","duckdb","SELECT a, b, SUM(x) FROM t GROUP BY ALL"),
("N21","databricks","SELECT a, SUM(x) AS s FROM t GROUP BY ALL ORDER BY ALL"),
("N22","duckdb","SELECT * EXCLUDE (a) FROM t"),
("N23","duckdb","SELECT * REPLACE (b * 2 AS b) FROM t"),
("N24","snowflake","SELECT * RENAME (a AS x) FROM t"),
("N25","bigquery","SELECT * EXCEPT (a) REPLACE (b + 1 AS b) FROM t"),
("N26","bigquery","SELECT a FROM t WINDOW w AS (PARTITION BY g ORDER BY d) QUALIFY ROW_NUMBER() OVER w = 1"),
("N27","postgres","WITH RECURSIVE g(id, p) AS (SELECT id, parent FROM n UNION ALL SELECT n.id, n.parent FROM n JOIN g ON n.parent = g.id) CYCLE id SET is_cycle USING path SELECT * FROM g"),
("N28","postgres","WITH RECURSIVE g(id, p) AS (SELECT id, parent FROM n UNION ALL SELECT n.id, n.parent FROM n JOIN g ON n.parent = g.id) SEARCH DEPTH FIRST BY id SET ord SELECT * FROM g ORDER BY ord"),
("N29","tsql","MERGE t USING s ON t.id = s.id WHEN MATCHED AND s.d = 1 THEN DELETE WHEN MATCHED THEN UPDATE SET v = s.v WHEN NOT MATCHED BY TARGET THEN INSERT (id, v) VALUES (s.id, s.v) WHEN NOT MATCHED BY SOURCE THEN DELETE OUTPUT $action, inserted.id;"),
("N30","postgres","MERGE INTO t USING s ON t.id = s.id WHEN MATCHED THEN UPDATE SET v = s.v WHEN NOT MATCHED BY SOURCE THEN DELETE RETURNING merge_action(), t.*"),
("N31","postgres","BEGIN; INSERT INTO t VALUES (1); UPDATE u SET a = 1; COMMIT"),
("N32","snowflake","BEGIN TRANSACTION; DELETE FROM t WHERE a = 1; ROLLBACK"),
("N33","tsql","BEGIN TRAN; UPDATE t SET a = 1; SAVE TRANSACTION s1; ROLLBACK TRANSACTION s1; COMMIT"),
("N34","bigquery","SELECT * FROM t FOR SYSTEM_TIME AS OF TIMESTAMP_SUB(CURRENT_TIMESTAMP(), INTERVAL 1 HOUR)"),
("N35","bigquery","SELECT x, pos FROM UNNEST([1, 2, 3]) AS x WITH OFFSET AS pos"),
("N36","snowflake","SELECT f.value FROM t, LATERAL FLATTEN(input => t.v, path => 'a', outer => TRUE) f"),
("N37","postgres","SELECT DISTINCT ON (a) a, b FROM t ORDER BY a, b DESC"),
("N38","duckdb","SELECT * FROM t ASOF JOIN u ON t.k = u.k AND t.ts >= u.ts"),
("N39","duckdb","SELECT list_transform(l, x -> x * 2), list_filter(l, x -> x > 1) FROM t"),
("N40","spark","SELECT transform(arr, (x, i) -> x + i), aggregate(arr, 0, (acc, x) -> acc + x) FROM t"),
("N41","clickhouse","SELECT arrayMap(x -> x * 2, arr) FROM t"),
("N42","mysql","SELECT * FROM t1 NATURAL LEFT JOIN t2"),
("N43","mysql","INSERT INTO t (a) VALUES (1) ON DUPLICATE KEY UPDATE a = VALUES(a) + 1"),
("N44","oracle","SELECT a FROM t ORDER BY a FETCH FIRST 10 PERCENT ROWS ONLY"),
("N45","oracle","SELECT * FROM t AS OF TIMESTAMP SYSTIMESTAMP - INTERVAL '1' HOUR"),
("N46","postgres","SELECT json_agg(x ORDER BY y) FILTER (WHERE z) FROM t"),
("N47","bigquery","SELECT * FROM t PIVOT (SUM(s) FOR q IN ('Q1', 'Q2'))"),
("N48","snowflake","SELECT ARRAY_AGG(DISTINCT x) WITHIN GROUP (ORDER BY x) FROM t"),
("N49","postgres","SELECT * FROM t WHERE (a, b) IN (SELECT a, b FROM u) AND (a, b) > (1, 2)"),
("N50","tsql","SELECT TOP (10) PERCENT WITH TIES a FROM t ORDER BY a"),
("N51","snowflake","SELECT CONDITIONAL_TRUE_EVENT(x > 0) OVER (ORDER BY d) FROM t"),
("N52","postgres","SELECT * FROM t WHERE ts <@ tstzrange(now() - interval '1 day', now())"),
("N53","tsql","CREATE TABLE t (id INT PRIMARY KEY, vf DATETIME2 GENERATED ALWAYS AS ROW START, vt DATETIME2 GENERATED ALWAYS AS ROW END, PERIOD FOR SYSTEM_TIME (vf, vt)) WITH (SYSTEM_VERSIONING = ON (HISTORY_TABLE = dbo.t_hist))"),
("N54","trino","SELECT * FROM t FOR TIMESTAMP AS OF TIMESTAMP '2024-01-01 00:00:00 UTC'"),
("N55","trino","SELECT * FROM t FOR VERSION AS OF 123"),
("N56","postgres","INSERT INTO t (id, v) VALUES (1, 2) ON CONFLICT ON CONSTRAINT t_pk DO UPDATE SET v = excluded.v WHERE t.v < excluded.v"),
("N57","sqlite","INSERT INTO t (id, v) VALUES (1, 2) ON CONFLICT (id) DO UPDATE SET v = excluded.v RETURNING id"),
("N58","duckdb","SELECT * FROM read_parquet('s3://b/*.parquet', hive_partitioning = true)"),
("N59","snowflake","SELECT a FROM t QUALIFY COUNT(*) OVER (PARTITION BY a) > 1"),
("N60","postgres","SELECT * FROM t WHERE x IS DISTINCT FROM y AND z IS NOT TRUE"),
]
if __name__ == "__main__":
    out = open("out_r4new.txt", "w"); res = []
    for pid, d, sql in P:
        try: line, r = h4.run(pid, d, sql, show=1400)
        except Exception as e: line, r = f"== {pid} CRASH {type(e).__name__} {e}\n", {"id": pid, "status": "crash"}
        out.write(line); res.append(r)
    json.dump(res, open("r4new.json", "w"), indent=0)
    for r in res:
        print(r["id"], r.get("status",""), r.get("misfits",""), r.get("other",""), r.get("oos",""), r.get("rt","")[:150], r.get("faith",""), r.get("cq",""))
