"""Checks model.yaml for internal consistency and prints a summary.
Run: python3 -I validate_model.py model.yaml"""
import re, sys, yaml
m = yaml.safe_load(open(sys.argv[1] if len(sys.argv) > 1 else "model.yaml"))
C, I, V = m["classes"], m["interfaces"], m["value_types"]
PRIM = {"string", "text", "integer", "decimal", "boolean", "timestamp", "date"}
CARD = {"1", "0..1", "0..n", "1..n", "2..n", "0..3"}
err = []
def chk_type(t, where):
    t = t.strip()
    r = re.fullmatch(r"ref\((\w+)\)", t)
    if r:
        if r.group(1) not in C: err.append(f"{where}: unknown class {r.group(1)}")
    elif t not in PRIM and t not in V:
        err.append(f"{where}: unknown type {t}")
for n, c in C.items():
    if c.get("extends") and c["extends"] not in C: err.append(f"{n}: extends unknown {c['extends']}")
    for i in c.get("implements", []):
        if i not in I: err.append(f"{n}: implements unknown {i}")
    for pn, p in (c.get("properties") or {}).items():
        chk_type(p["type"], f"{n}.{pn}")
        if p["card"] not in CARD: err.append(f"{n}.{pn}: bad card {p['card']}")
for n, i in I.items():
    for pn, p in (i.get("properties") or {}).items():
        chk_type(p["type"], f"{n}.{pn}")
def parents(n):
    out = []
    while n:
        out.append(n); n = C[n].get("extends")
    return out
for n in C: parents(n)  # detects missing parents above
names = set()
for l in m["links"]:
    for k in ("from", "to"):
        if l[k] not in C: err.append(f"link {l['name']}: unknown {k} {l[k]}")
    if l["kind"] not in V["LinkKind"]: err.append(f"link {l['name']}: bad kind")
    for k in ("card", "source_card"):
        if l[k] not in CARD: err.append(f"link {l['name']}: bad {k} {l[k]}")
    if l["name"] in names: err.append(f"duplicate link {l['name']}")
    names.add(l["name"])
# composition parts may have at most one owner
for l in m["links"]:
    if l["kind"] == "composition" and l["source_card"] not in ("1", "0..1"):
        err.append(f"link {l['name']}: composition part with many owners")
abstract = [n for n, c in C.items() if c.get("abstract")]
rec = [l["name"] for l in m["links"] if l.get("recursive")]
kinds = {}
for l in m["links"]: kinds[l["kind"]] = kinds.get(l["kind"], 0) + 1
print(f"classes {len(C)} (abstract {len(abstract)}), interfaces {len(I)}, value types {len(V)}, links {len(m['links'])} {kinds}, recursive links {len(rec)}")
print(f"rules {len(m['validation_rules'])}, guide steps {len(m['classification_guide'])}, patterns {len(m['patterns'])-1}, adapters {len(m['adapters'])}")
print("errors:", len(err)); [print(" -", e) for e in err]
sys.exit(1 if err else 0)
