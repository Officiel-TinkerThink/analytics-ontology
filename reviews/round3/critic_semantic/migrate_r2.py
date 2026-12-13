"""Step 1a: migrate each round-2 CAM v2 vendor file to v3 (with shim when the
plain migration fails) and run the facade's checks."""
import sys, pathlib, yaml
sys.path.insert(0, "/root/rounds/r3/canonical-model"); sys.path.insert(0, "/root/rounds/r3/critic_semantic")
from canonical_model import load_document, Catalog, dump_document
import shim
SRC = pathlib.Path("/root/rounds/r2/critic_semantic")
OUT = pathlib.Path("/root/rounds/r3/critic_semantic/migrated"); OUT.mkdir(exist_ok=True)
for f in sorted(SRC.glob("*.cam.yaml")):
    print("=" * 20, f.name)
    rep = []
    try:
        doc = load_document(f.read_text(), report=rep); how = "plain"
    except Exception as e:
        n = str(e).splitlines()[0]
        rep = []
        try:
            doc = load_document(yaml.safe_dump(shim.apply(yaml.safe_load(f.read_text()))), report=rep); how = f"shim ({n})"
        except Exception as e2:
            print("  FAIL even with shim:", str(e2)[:900]); continue
    print("  loaded:", how)
    for r in rep: print("  note:", r)
    (OUT / f.name).write_text(dump_document(doc))
    cat = Catalog(doc)
    for x in cat.check_all():
        print(f"  {x.rule} {x.severity} {x.path}: {x.message[:220]}")
