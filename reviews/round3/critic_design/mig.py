import sys
sys.path.insert(0, '/root/rounds/r3/canonical-model')
from canonical_model import versioning, facade
from canonical_model.versioning import load_document, dump_document
text = open(sys.argv[1]).read()
rep=[]
try:
    doc = load_document(text, report=rep)
except Exception as e:
    print("LOAD FAIL:", type(e).__name__, str(e)[:3000]); sys.exit()
print("loaded; report:", len(rep)); [print("  ", r) for r in rep[:20]]
d2 = load_document(dump_document(doc))
print("roundtrip equal:", d2 == doc)
cat = facade.Catalog(doc)
fs = cat.check_all()
print("findings", len(fs)); [print("  ", f) for f in fs[:25]]
