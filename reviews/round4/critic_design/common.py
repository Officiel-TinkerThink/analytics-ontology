import sys; sys.path.insert(0, "/root/rounds/r4/canonical-model")
import dataclasses
from pathlib import Path
from canonical_model import load_document, dump_document, Catalog
EX = Path("/root/rounds/r4/canonical-model/examples")
def load(name, edit=None):
    text = (EX/name).read_text()
    if edit:
        for a,b in edit:
            assert a in text, a
            text = text.replace(a,b,1)
    return load_document(text)
def findings(doc):
    return [dataclasses.astuple(f) for f in Catalog(doc).check_all()]
