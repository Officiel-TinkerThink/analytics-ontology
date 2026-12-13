import sys, glob, yaml, warnings; sys.path.insert(0, "/root/rounds/r4/canonical-model")
warnings.simplefilter("ignore")
from canonical_model import load_document, Catalog
import canonical_model as C
print([n for n in dir(C) if not n.startswith("_")][:60])
for f in sorted(glob.glob("/root/rounds/r3/critic_semantic/migrated/*.yaml")) + ["/root/rounds/r3/critic_semantic/edge3_qualified.yaml"]:
    txt = open(f).read()
    try:
        doc = load_document(txt); cat = Catalog(doc)
        refs = cat.check_references()
        print(f.split("/")[-1], "LOAD OK", "ref findings:", len(refs), [f"{r.rule} {r.message[:100]}" for r in refs][:4])
    except Exception as e:
        print(f.split("/")[-1], "FAIL", type(e).__name__, str(e)[:600])
