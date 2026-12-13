import sys, json, yaml; sys.path.insert(0, "/root/rounds/r4/canonical-model")
import jsonschema
from canonical_model import load_document, dump_document
S=json.load(open('/root/rounds/r4/canonical-model/canonical-model.schema.json'))
V=jsonschema.Draft202012Validator(S)
from pathlib import Path
for f in sorted(Path('/root/rounds/r4/canonical-model/examples').glob('*.yaml')):
    raw=yaml.safe_load(f.read_text())
    errs=list(V.iter_errors(raw))
    d=load_document(f.read_text()); dumped=yaml.safe_load(dump_document(d))
    errs2=list(V.iter_errors(dumped))
    full=json.loads(d.model_dump_json(by_alias=True))
    errs3=list(V.iter_errors(full))
    print(f.name, "raw:",len(errs),"dumped:",len(errs2),"full dump:",len(errs3))
    for e in (errs+errs2+errs3)[:4]: print("   ", list(e.absolute_path)[:8], e.message[:200])
