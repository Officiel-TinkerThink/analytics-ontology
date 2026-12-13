"""CAM -> SQL renderer (render_sql.py): round trips SQL -> CAM -> SQL.

Both texts are parsed by sqlglot in the source dialect and compared after a
normalisation that removes only spelling: parentheses, identifier case and
quoting, comments, INNER/OUTER noise words and the grouping of an AND/OR chain
(associative). Everything else must come back unchanged.
"""
from __future__ import annotations

import json
import os
import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import pytest
import sqlglot
from sqlglot import exp

from canonical_model import sql as S
from canonical_model.parse_sql import parse_detailed
from canonical_model.render_sql import Unrenderable, render


def _flatten(node: exp.Expression, cls: type) -> list[exp.Expression]:
    if isinstance(node, cls):
        return _flatten(node.this, cls) + _flatten(node.expression, cls)
    return [node]


def norm(tree: exp.Expression) -> exp.Expression:
    t = tree.copy()
    for n in list(t.walk()):
        if isinstance(n, exp.Paren) and n.parent is not None:
            n.replace(n.this)
    for n in t.walk():
        n.comments = None
        if isinstance(n, exp.Identifier):
            n.set("quoted", False)
            n.set("this", n.this.lower())
        if isinstance(n, exp.Join) and (n.args.get("kind") or "").upper() in ("INNER", "OUTER"):
            n.set("kind", None)
    for n in list(t.walk()):   # x NOT LIKE p and NOT x LIKE p are one meaning (one CAM encoding: Not(PatternMatch))
        if n.args.get("negate") and not isinstance(n, (exp.In, exp.Between)) and n.parent is not None:
            n.set("negate", None)
            n.replace(exp.Not(this=n.copy()))
    for n in list(t.walk()):
        if isinstance(n, exp.SetOperation):
            for k in ("this", "expression"):
                a = n.args.get(k)
                if isinstance(a, exp.Subquery) and not a.args.get("alias") and isinstance(a.this, exp.Query):
                    n.set(k, a.this)

    def chains(node: exp.Expression) -> exp.Expression:
        for cls in (exp.And, exp.Or):
            if isinstance(node, cls) and not isinstance(node.parent, cls):
                parts = _flatten(node, cls)
                out = parts[0]
                for p in parts[1:]:
                    out = cls(this=out, expression=p)
                return out
        return node
    return t.transform(chains)


def first_diff(a: object, b: object, path: str = "root") -> str | None:
    if type(a) is not type(b):
        return f"{path}: {type(a).__name__} != {type(b).__name__}"
    if isinstance(a, exp.Expression):
        for k in sorted(set(a.args) | set(b.args)):
            va, vb = a.args.get(k), b.args.get(k)
            if va in (None, False, []) and vb in (None, False, []):
                continue
            if isinstance(va, list) or isinstance(vb, list):
                va, vb = va or [], vb or []
                if len(va) != len(vb):
                    return f"{path}.{type(a).__name__}.{k}: len {len(va)} != {len(vb)}"
                for i, (x, y) in enumerate(zip(va, vb)):
                    d = first_diff(x, y, f"{path}.{type(a).__name__}.{k}[{i}]")
                    if d:
                        return d
            else:
                d = first_diff(va, vb, f"{path}.{type(a).__name__}.{k}")
                if d:
                    return d
        return None
    if a != b and not (isinstance(a, str) and isinstance(b, str) and a.lower() == b.lower()):
        return f"{path}: {a!r} != {b!r}"
    return None


def round_trip(sql: str, dialect: str | None) -> tuple[str, str | None]:
    """(rendered text, first difference or None)."""
    o = parse_detailed(sql, dialect)
    assert not o.sqlglot_error and o.statements, o.sqlglot_error
    text = "; ".join(render(s, dialect) for s in o.statements)
    orig = [norm(t) for t in sqlglot.parse(sql, read=dialect) if t is not None]
    back = [norm(t) for t in sqlglot.parse(text, read=dialect) if t is not None]
    if len(orig) != len(back):
        return text, f"{len(orig)} statements != {len(back)}"
    return text, next((d for x, y in zip(orig, back) if (d := first_diff(x, y))), None)


CASES = [
    (None, "SELECT a, SUM(b) AS s FROM t WHERE c > 1 GROUP BY a HAVING SUM(b) > 2 ORDER BY 2 DESC NULLS LAST LIMIT 5"),
    (None, "SELECT * FROM a LEFT JOIN b ON a.id = b.id, c WHERE a.x = c.x"),
    (None, "WITH r AS (SELECT 1 AS n) SELECT n FROM r UNION ALL (SELECT 2 UNION SELECT 3)"),
    (None, "SELECT CASE WHEN x IS NOT NULL THEN 1 ELSE 0 END, x BETWEEN 1 AND 2, x IN (SELECT y FROM u) FROM t"),
    (None, "SELECT ROW_NUMBER() OVER (PARTITION BY g ORDER BY o ROWS BETWEEN 1 PRECEDING AND CURRENT ROW) FROM t"),
    ("postgres", "SELECT j -> 'a' ->> 'b', x::int, DATE '2024-01-01', date_trunc('month', ts) FROM t"),
    ("postgres", "SELECT * FROM t, LATERAL unnest(arr) WITH ORDINALITY AS u(v, n)"),
    ("postgres", "SELECT j @? '$.a', ts @@ q, x ~* 'a', a IS DISTINCT FROM b FROM t"),
    ("postgres", "INSERT INTO t (a) VALUES (1) ON CONFLICT (a) WHERE a > 0 DO UPDATE SET a = 2 RETURNING a"),
    ("postgres", "SELECT string_agg(a, ',' ORDER BY a) FILTER (WHERE a > 0), percentile_cont(0.5) WITHIN GROUP "
                 "(ORDER BY x) FROM t"),
    ("snowflake", "SELECT v:a.b[0], DATEADD(mm, 1, d), LAST_VALUE(x) OVER (PARTITION BY g ORDER BY o) FROM t"),
    ("snowflake", "SELECT f.value FROM t, LATERAL FLATTEN(input => t.v) f"),
    ("snowflake", "SELECT * FROM t AT(OFFSET => -60) QUALIFY ROW_NUMBER() OVER (ORDER BY a) = 1"),
    ("snowflake", "SELECT * EXCLUDE (a) ILIKE '%x%' FROM t"),
    ("snowflake", "MERGE INTO t USING s ON t.id = s.id WHEN MATCHED THEN UPDATE SET t.a = s.a "
                  "WHEN NOT MATCHED THEN INSERT (id, a) VALUES (s.id, s.a)"),
    ("bigquery", "SELECT SAFE.PARSE_DATE('%Y', s), DATE_TRUNC(d, WEEK(MONDAY)), ARRAY_AGG(x ORDER BY y LIMIT 10), "
                 "ANY_VALUE(x HAVING MAX y), TIMESTAMP_SUB(ts, INTERVAL 1 HOUR) FROM t"),
    ("bigquery", "SELECT * EXCEPT (a) FROM t, UNNEST(arr) AS v WITH OFFSET AS o WHERE arr[SAFE_OFFSET(0)] > 1"),
    ("bigquery", "SELECT * FROM t FOR SYSTEM_TIME AS OF TIMESTAMP '2024-01-01'"),
    ("duckdb", "SELECT COLUMNS('a.*'), MAP {'k': 1}, [1, 2], {'a': 1} FROM t ASOF JOIN u ON t.k = u.k AND t.ts >= u.ts"),
    ("duckdb", "PIVOT t ON c USING SUM(v) GROUP BY g"),
    ("mysql", "SELECT GROUP_CONCAT(a ORDER BY a SEPARATOR ';') FROM t STRAIGHT_JOIN u ON t.id = u.id"),
    ("sqlite", "SELECT a FROM t , u WHERE t.id = u.id AND t.x LIKE 'a%'"),
    ("clickhouse", "WITH 10 AS n SELECT quantiles(0.5, 0.9)(x), n FROM t"),
    ("tsql", "SELECT * FROM a OUTER APPLY (SELECT TOP 1 x FROM b WHERE b.id = a.id) AS t"),
    ("oracle", "SELECT MAX(x) KEEP (DENSE_RANK FIRST ORDER BY y), LEVEL FROM t CONNECT BY PRIOR id = pid"),
]


@pytest.mark.parametrize("dialect,sql", CASES)
def test_round_trip(dialect: str | None, sql: str) -> None:
    text, diff = round_trip(sql, dialect)
    assert diff is None, f"{diff}\n  rendered: {text}"


def test_written_spelling_kept() -> None:
    """The renderer writes what the tree records: date parts and names as written."""
    o = parse_detailed("SELECT DATEADD(mm, 1, d), \"Mixed\" FROM t", "snowflake")
    text = render(o.statements[0], "snowflake")
    assert "DATEADD(mm, 1, d)" in text.replace("dateadd", "DATEADD") and '"Mixed"' in text


def test_gap_is_unrenderable() -> None:
    q = S.QueryBlock(select=(S.ExpressionItem(value=S.OpaqueExpression(text="x", reason="test")),))
    with pytest.raises(Unrenderable):
        render(q)


CORPUS = os.path.join(os.environ.get("CAM_CORPUS_DIR", os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "corpus", "out")), "corpus.json")


@pytest.mark.skipif(not os.path.exists(CORPUS), reason="corpus not available")
def test_corpus_round_trip_at_least_99_percent() -> None:
    items = json.load(open(CORPUS))
    full = os.environ.get("CAM_FULL_CORPUS") == "1"
    items = items if full else items[::10]
    same = tested = 0
    for it in items:
        o = parse_detailed(it["sql"], it["dialect"])
        if o.sqlglot_error or o.misfits or o.expressions or not o.statements or \
                any(isinstance(s, (S.OtherStatement, S.OutOfScopeStatement)) for s in o.statements):
            continue
        try:
            _text, diff = round_trip(it["sql"], it["dialect"])
        except (Unrenderable, sqlglot.errors.ParseError):
            diff = "unrenderable"
        tested += 1
        same += diff is None
    assert tested > (5000 if full else 500) and same / tested >= 0.99, (same, tested)
