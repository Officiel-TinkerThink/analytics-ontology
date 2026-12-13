import sys; sys.path.insert(0, "/root/rounds/r4/critic_design")
from common import *
import collections
for ex in ["engineering.yaml","knowledge.yaml","sales.yaml"]:
    d=load(ex); c=Catalog(d); g=c.lineage_graph()
    kinds=collections.Counter(k for _,_,k in g)
    nodes={x for a,b,_ in g for x in (a,b)}
    bad=[]
    for n in nodes:
        try: c.unstable.resolve(n)
        except LookupError as e: bad.append(n)
    print(ex, len(g), dict(kinds), "unresolvable nodes:", bad[:10])
