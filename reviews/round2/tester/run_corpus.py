"""Run the CAM v2 SQL parser over the corpus and the sqlglot stress set.

The corpus files are downloaded data: they are read as JSON and parsed as
text, never executed.

For every item it records: whether sqlglot parsed it; whether CAM built it
clean (zero misfits), with misfits, as out-of-scope statements only, or failed
with a Pydantic validation error; the misfit codes; analysis.check_query
findings; and a JSON round trip of each instance (model_dump -> model_validate).

Usage: python3 -I run_corpus.py [--limit N]
Writes results_corpus.json, results_stress.json and summary.json next to it.
"""
from __future__ import annotations

import argparse
import collections
import json
import re
import sys
import time
import traceback
from typing import Any

sys.path.insert(0, "/root/rounds/r2/canonical-model")
sys.path.insert(0, "/root/rounds/r2/tester")

from pydantic import TypeAdapter, ValidationError  # noqa: E402

from canonical_model import analysis  # noqa: E402
from canonical_model import core as C  # noqa: E402
from canonical_model import sql as S  # noqa: E402
from parse_sql import parse_detailed  # noqa: E402
from render_sql import compare, render, render_expression  # noqa: E402

OUT = "/root/rounds/r2/tester"
INPUTS = {"corpus": "/root/corpus/out/corpus.json", "stress": "/root/corpus/out/stress.json",
          "probes": "/root/rounds/r2/tester/probes.json"}

STATEMENT = TypeAdapter(S.Statement)
EXPRESSION = TypeAdapter(S.Expression)
DATATYPE = TypeAdapter(C.DataType)


def round_trip(obj: Any, adapter: TypeAdapter) -> str | None:
    """None if dump -> validate gives an equal object, else a short reason."""
    try:
        data = obj.model_dump(mode="json", by_alias=True, exclude_defaults=True)
        text = json.dumps(data)
        back = adapter.validate_python(json.loads(text))
    except ValidationError as e:
        return f"validate failed: {e.errors()[0]['loc']} {e.errors()[0]['msg']}"[:300]
    except Exception as e:  # serialization failure
        return f"{type(e).__name__}: {e}"[:300]
    if back != obj:
        return "not equal after round trip"
    return None


def validation_summary(e: ValidationError) -> dict[str, Any]:
    err = e.errors()[0]
    return {"model": e.title, "loc": [str(x) for x in err["loc"]][:8], "msg": err["msg"][:200],
            "count": e.error_count()}


def harness_free(sql: str) -> str:
    """Drop leading test-harness directive lines such as '# execute: true'
    (TPC-DS snapshot files start with them; they are not SQL)."""
    lines = sql.split("\n")
    while lines and re.match(r"\s*#\s*[\w-]+\s*:", lines[0]):
        lines.pop(0)
    return "\n".join(lines)


def run_item(item: dict[str, Any]) -> dict[str, Any]:
    rec: dict[str, Any] = {"source": item["source"], "id": item["id"], "dialect": item["dialect"]}
    try:
        outcome = parse_detailed(harness_free(item["sql"]), item["dialect"])
    except ValidationError as e:
        rec.update(sqlglot_parsed=True, status="validation_error", validation=validation_summary(e),
                   trace=traceback.format_exc(limit=-4)[-1500:])
        return rec
    except Exception as e:
        rec.update(sqlglot_parsed=True, status="mapper_crash", error=f"{type(e).__name__}: {e}"[:300],
                   trace=traceback.format_exc(limit=-4)[-1500:])
        return rec
    if outcome.sqlglot_error:
        rec.update(sqlglot_parsed=False, status="sqlglot_failed", error=outcome.sqlglot_error)
        return rec
    rec["sqlglot_parsed"] = True
    rec["sqlglot_unsupported"] = outcome.sqlglot_unsupported
    stmts, exprs = outcome.statements, outcome.expressions
    rec["statement_kinds"] = [s.kind if not isinstance(s, S.OtherStatement) else f"other:{s.statement_type}"
                              for s in stmts]
    rec["bare_expressions"] = len(exprs)
    rec["misfits"] = [{"code": m.code, "how": m.how, "detail": m.detail, "snippet": m.snippet}
                      for m in outcome.misfits]
    findings = []
    for node in list(stmts) + list(exprs):
        try:
            findings += [f"{f.rule}:{f.message}" for f in analysis.check_query(node)]
        except Exception as e:
            findings.append(f"check_query crashed: {type(e).__name__}: {e}"[:200])
    rec["check_query"] = findings
    modeled = [s for s in stmts if not isinstance(s, S.OtherStatement)]
    other = [s for s in stmts if isinstance(s, S.OtherStatement)]
    if outcome.misfits:
        rec["status"] = "misfit"
    elif not modeled and not exprs:
        rec["status"] = "sqlglot_unsupported" if outcome.sqlglot_unsupported else (
            "out_of_scope" if other else "empty")
    else:
        rec["status"] = "clean"
    if rec["status"] == "clean":
        rt = [round_trip(s, STATEMENT) for s in stmts] + [round_trip(e, DATATYPE if isinstance(e, C.DataType) else EXPRESSION) for e in exprs]
        bad = [r for r in rt if r]
        rec["round_trip"] = "ok" if not bad else bad[0]
        rec["render_diff"] = render_check(outcome, item["dialect"])
    rec["out_of_scope_statements"] = [s.statement_type for s in other]
    return rec


def render_check(outcome: Any, dialect: str | None) -> list[str]:
    """Render each CAM object back to a sqlglot tree and diff it with the original."""
    diffs: list[str] = []
    for tree, obj in outcome.pairs:
        if isinstance(obj, (S.OtherStatement, C.DataType)):
            continue
        try:
            rendered = render(obj, dialect) if obj.kind in STATEMENT_KINDS else render_expression(obj, dialect)
            diffs += compare(tree, rendered)
        except Exception as e:
            diffs.append(f"render failed: {type(e).__name__}: {e}"[:200])
    return diffs


STATEMENT_KINDS = {"select_statement", "insert", "update", "delete", "merge", "create"}


def summarize(results: list[dict[str, Any]]) -> dict[str, Any]:
    by_source: dict[str, collections.Counter] = collections.defaultdict(collections.Counter)
    misfit_items: collections.Counter = collections.Counter()
    misfit_total: collections.Counter = collections.Counter()
    misfit_examples: dict[str, list[str]] = collections.defaultdict(list)
    findings: collections.Counter = collections.Counter()
    for r in results:
        c = by_source[r["source"]]
        c["items"] += 1
        c[r["status"]] += 1
        c["sqlglot_parsed"] += bool(r.get("sqlglot_parsed"))
        if r.get("round_trip") not in (None, "ok"):
            c["round_trip_mismatch"] += 1
        codes = collections.Counter(m["code"] for m in r.get("misfits", []))
        for code, n in codes.items():
            misfit_items[code] += 1
            misfit_total[code] += n
            if len(misfit_examples[code]) < 4:
                misfit_examples[code].append(r["id"])
        for f in set(r.get("check_query", [])):
            findings[f.split(":")[0]] += 1
    return {"by_source": {k: dict(v) for k, v in sorted(by_source.items())},
            "misfit_items": dict(misfit_items.most_common()), "misfit_occurrences": dict(misfit_total),
            "misfit_examples": dict(misfit_examples), "check_query_items": dict(findings)}


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--limit", type=int, default=0)
    args = ap.parse_args()
    summary = {}
    for name, path in INPUTS.items():
        with open(path) as f:
            items = json.load(f)
        if args.limit:
            items = items[: args.limit]
        t0 = time.time()
        results = [run_item(it) for it in items]
        with open(f"{OUT}/results_{name}.json", "w") as f:
            json.dump(results, f, indent=1)
        summary[name] = summarize(results)
        summary[name]["seconds"] = round(time.time() - t0, 1)
        print(name, json.dumps(summary[name]["by_source"], indent=1))
    with open(f"{OUT}/summary.json", "w") as f:
        json.dump(summary, f, indent=1)


if __name__ == "__main__":
    main()
