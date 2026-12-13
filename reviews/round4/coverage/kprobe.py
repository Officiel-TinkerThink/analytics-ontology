import sys, yaml, warnings; warnings.simplefilter("ignore"); sys.path.insert(0, "/root/rounds/r4/canonical-model")
from canonical_model import load_document, Catalog
doc = load_document(open("/root/rounds/r4/canonical-model/examples/engineering.yaml").read())
cat = Catalog(doc)
for q in [("net sales", None), ("net sales", "month"), ("net_sales", "day"), ("inventory", "day"), ("units sold", "quarter")]:
    try:
        r = cat.resolve_concept(q[0], grain=q[1])
        d = r.model_dump(exclude_none=True) if hasattr(r, "model_dump") else r
        print(q, "->", str(d)[:420])
    except Exception as e: print(q, "ERR", type(e).__name__, str(e)[:200])
print("rollup_plan:", str(cat.rollup_plan("distribution.order_lines.net_sales"))[:400])
print("check_all:", [f"{f.rule}:{f.message[:80]}" for f in cat.check_all()][:8])
