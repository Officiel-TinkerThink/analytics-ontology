import sys, yaml, copy, warnings; warnings.simplefilter("ignore"); sys.path.insert(0, "/root/rounds/r4/canonical-model")
from canonical_model import load_document, Catalog
base = yaml.safe_load(open("/root/rounds/r4/canonical-model/examples/engineering.yaml"))
p = yaml.safe_load(open(sys.argv[1]))
base["data_sources"][0]["databases"][0]["schemas"].append(p["schema"])
base["data_projects"].append(p["data_project"])
base.setdefault("contracts", []).append(p["contract"])
base["projects"].append(p["semantic"])
for k, v in p.get("extra", {}).items(): base.setdefault(k, []).extend(v)
try:
    doc = load_document(yaml.safe_dump(base, sort_keys=False)); cat = Catalog(doc)
    refs = cat.check_references()
    print("LOAD OK; reference findings:", len(refs))
    for r in refs: print("  ", r.rule, r.message[:160])
except Exception as e:
    print("FAIL", str(e)[:3000])
