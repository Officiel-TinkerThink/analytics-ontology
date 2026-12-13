import sys, json, re, collections, time, traceback
sys.path.insert(0, "/root/rounds/r3/canonical-model")
from canonical_model import analysis as A, sql as S
from canonical_model.parse_sql import parse_detailed
from pydantic import TypeAdapter
ST = TypeAdapter(S.Statement)
def hf(sql):
    l = sql.split("\n")
    while l and re.match(r"\s*#\s*[\w-]+\s*:", l[0]): l.pop(0)
    return "\n".join(l)
res = {}
for name in ["corpus", "stress"]:
    items = json.load(open(f"/root/corpus/out/{name}.json"))
    status = collections.Counter(); codes = collections.Counter(); ex = collections.defaultdict(list)
    per = []; cq = collections.Counter(); rtfail = []
    for it in items:
        try:
            o = parse_detailed(hf(it["sql"]), it["dialect"])
        except Exception as e:
            status["crash"] += 1; per.append((it["id"], "crash", str(e)[:100])); continue
        if o.sqlglot_error: st = "sqlglot_failed"
        elif o.misfits: st = "misfit"
        else:
            modeled = [s for s in o.statements if not isinstance(s, S.OtherStatement)]
            st = "clean" if (modeled or o.expressions) else "out_of_scope"
        for s in o.statements:
            try:
                for f in A.check_query(s): cq[f.code if hasattr(f,'code') else str(f)[:20]] += 1
            except Exception as e: cq["CRASH "+type(e).__name__] += 1
            if st=="clean" and not isinstance(s, S.OtherStatement):
                try:
                    if ST.validate_json(s.model_dump_json(by_alias=True)) != s: rtfail.append(it["id"])
                except Exception as e: rtfail.append((it["id"], str(e)[:80]))
        status[st] += 1
        for m in o.misfits:
            codes[m.code] += 1
            if len(ex[m.code]) < 3: ex[m.code].append((it["id"], it["dialect"], m.how, m.detail[:80], m.snippet[:100]))
        per.append((it["id"], st, sorted({m.code for m in o.misfits})))
    res[name] = dict(items=len(items), status=dict(status), codes=dict(codes.most_common()), examples=ex, check_query=dict(cq.most_common()), rtfail=rtfail[:20], n_rtfail=len(rtfail))
    json.dump(per, open(f"/root/rounds/r3/critic_sql/per_{name}.json","w"))
json.dump(res, open("/root/rounds/r3/critic_sql/coverage.json","w"), indent=1, default=str)
for n,r in res.items():
    print(n, r["items"], r["status"], "rtfail", r["n_rtfail"]); print(" codes", r["codes"]); print(" cq", r["check_query"])
