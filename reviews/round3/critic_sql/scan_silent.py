import sys, json, re, collections
sys.path.insert(0, "/root/rounds/r3/canonical-model")
from canonical_model.parse_sql import parse_detailed
from canonical_model import analysis as A, sql as S
def hf(sql):
    l = sql.split("\n")
    while l and re.match(r"\s*#\s*[\w-]+\s*:", l[0]): l.pop(0)
    return "\n".join(l)
C = collections.Counter(); EX = collections.defaultdict(list)
def hit(k, it):
    C[k] += 1
    if len(EX[k]) < 3: EX[k].append(it["id"])
for fn in ["corpus", "stress"]:
    for it in json.load(open(f"/root/corpus/out/{fn}.json")):
        sql = hf(it["sql"]); d = it["dialect"]
        o = parse_detailed(sql, d)
        if o.sqlglot_error or o.misfits: continue
        low = sql.lower()
        for s in list(o.statements) + list(o.expressions):
            for n in A.walk(s):
                if isinstance(n, S.WindowSpec):
                    if any(isinstance(k.value, S.OrdinalRef) for k in n.order_by) or any(isinstance(p, S.OrdinalRef) for p in n.partition_by):
                        hit(f"{fn}:window_ordinal", it)
                    if n.frame is not None and not re.search(r"\b(rows|range|groups)\s+(between|unbounded|current|\d)", low):
                        hit(f"{fn}:frame_not_in_text", it)
                if isinstance(n, (S.FunctionCall, S.AggregateCall)):
                    if re.search(r"(^|_)[a-z]_[a-z]_", n.name): hit(f"{fn}:mangled_fn_name", it)
                    if n.name not in low and not n.name.startswith("extract"): hit(f"{fn}:fn_name_not_in_text:{n.name}", it)
                    if any(isinstance(a, S.Keyword) and a.word.lower() == n.name for a in n.args): hit(f"{fn}:name_as_arg", it)
                if isinstance(n, S.TableFunctionCall) and n.name.lower() not in low: hit(f"{fn}:tf_name_not_in_text:{n.name}", it)
                if isinstance(n, S.TableFunctionRef) and n.ordinality == S.Ordinality.ordinality and "ordinality" not in low: hit(f"{fn}:unnest_fake_ordinality", it)
                if isinstance(n, S.ColumnRef) and n.column.upper() in ("LEVEL", "ROWNUM", "ROWID", "CONNECT_BY_ISLEAF") and not n.qualifier: hit(f"{fn}:pseudocolumn_as_column", it)
                if isinstance(n, S.PathStep) and n.accessor == S.PathAccessor.arrow and d == "snowflake": hit(f"{fn}:snowflake_colon_as_arrow", it)
                if isinstance(n, S.Literal_) and isinstance(n.value, str) and n.numeric is None and ("'" + n.value + "'") not in sql and ("'" + n.value.lower() + "'") in low: hit(f"{fn}:string_literal_case_changed", it)
print(json.dumps({k: (v, EX[k]) for k, v in sorted(C.items())}, indent=0))
