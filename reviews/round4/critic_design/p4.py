import sys; sys.path.insert(0, "/root/rounds/r4/critic_design")
from common import *
import dataclasses
for ex in ["engineering.yaml","knowledge.yaml","sales.yaml"]:
    d = load(ex); c = Catalog(d)
    print(ex, "findings:", len(c.check_all()))
    for q in ["net sales","orders","revenue","inventory","customers","order lines","fact_order_line"]:
        try:
            r = c.resolve_concept(q)
            dd = dataclasses.asdict(r)
            print("  ", q, "->", {k: dd[k] for k in dd if k in ("answer","status","rule","chosen","clarification","tier","kind")} or dd)
            print("     cands:", [ (x.get('path') or x.get('name'), x.get('category')) for x in dd.get('candidates',[])][:5])
        except Exception as e:
            print("  ", q, "ERR", type(e).__name__, e)
