"""Synthetic positive/negative cases showing each computed rule fires. Usage: python3 -I rule_selftest.py"""
import importlib.util, sqlglot, json, os
spec = importlib.util.spec_from_file_location("ig", os.path.join(os.path.dirname(os.path.abspath(__file__)), "instgraph.py"))
ig = importlib.util.module_from_spec(spec); spec.loader.exec_module(ig)
CASES = [
 ("V01", "SELECT a FROM t WHERE SUM(b) > 1 GROUP BY a", True), ("V01", "SELECT a FROM t WHERE b > 1", False),
 ("V02", "SELECT a, COUNT(*) FROM t GROUP BY a HAVING a > 1", True), ("V02", "SELECT a FROM t GROUP BY a HAVING COUNT(*) > 1", False),
 ("V03", "SELECT a FROM t QUALIFY a > 1", True), ("V03", "SELECT a FROM t QUALIFY ROW_NUMBER() OVER (ORDER BY a) = 1", False),
 ("V04", "SELECT a, b, COUNT(*) FROM t GROUP BY a", True), ("V04", "SELECT a, COUNT(*) FROM t GROUP BY 1", False),
 ("V05", "SELECT * FROM a, b", True), ("V05", "SELECT * FROM a, b WHERE a.k = b.k", False),
 ("V08", "SELECT * FROM t, t", True), ("V08", "SELECT * FROM t AS x JOIN t AS y ON x.p = y.id", False),
 ("V18", "SELECT a, b FROM t UNION SELECT a FROM u", True), ("V18", "SELECT a FROM t UNION SELECT a FROM u", False),
]
res = []
for rid, sql, expect in CASES:
    d = ig.Decomposer({"id": "selftest", "source": "selftest", "dialect": "duckdb", "sql": sql})
    d.run(sqlglot.parse_one(sql, read="duckdb"))
    fired = any(r["rule"] == rid for r in d.g.rules)
    res.append({"rule": rid, "sql": sql, "expected": expect, "fired": fired, "ok": fired == expect})
    print(("OK  " if fired == expect else "FAIL"), rid, "fires" if fired else "silent", "|", sql)
json.dump(res, open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "rule_selftest.json"), "w"), indent=1)
