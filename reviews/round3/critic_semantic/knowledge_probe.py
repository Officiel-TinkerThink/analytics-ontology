"""Step 4: resolve_concept on ambiguous terms against examples/knowledge.yaml."""
import sys; sys.path.insert(0, "/root/rounds/r3/canonical-model")
from datetime import datetime, timezone
from canonical_model import load_document, Catalog
from canonical_model import knowledge as K
doc = load_document(open("/root/rounds/r3/canonical-model/examples/knowledge.yaml").read())
cat = Catalog(doc)
print("routing policies:", [p.name for p in doc.routing_policies], "ranking:", [p.name for p in doc.ranking_policies])
now = datetime(2026, 12, 12, tzinfo=timezone.utc)
for c in ["revenue", "net sales", "net_sales", "sales", "active customers", "active customer", "active_customers",
          "customers", "sales last quarter", "turnover", "GS", "net revenue", "fill rate", "days of supply", "DOS",
          "inventory", "legacy sales", "amount", "customer email"]:
    r = cat.resolve_concept(c, now=now)
    print(f"{c!r:24} tier={r.tier} tried={r.tried} -> {[ (x.path, round(x.score,2), x.reasons[:1]) for x in r.candidates][:4]}")
print()
print("findings:", [(f.rule, f.message[:120]) for f in cat.check_knowledge()][:12])
# disambiguation API?
print([n for n in dir(K) if "disamb" in n.lower() or "glossary" in n.lower() or "term" in n.lower()])
