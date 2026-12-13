import sys, dataclasses; sys.path.insert(0, "/root/rounds/r4/canonical-model")
from pathlib import Path
from canonical_model import load_document, Catalog, dump_document
for f in sorted(Path('/root/rounds/r3/canonical-model/examples').glob('*.yaml')):
    rep=[]
    try:
        d=load_document(f.read_text(), report=rep) 
    except TypeError:
        d=load_document(f.read_text())
    except Exception as e:
        print(f.name, "LOAD FAIL", type(e).__name__, str(e)[:300]); continue
    fs=Catalog(d).check_all()
    print(f.name, "report", len(rep), "findings", len(fs), [ (x.rule,x.severity) for x in fs][:12])
    for x in fs[:6]: print("    ", x.rule, x.message[:160])
    # round trip idempotent
    d2=load_document(dump_document(d)); print("   roundtrip equal:", d2==d)
