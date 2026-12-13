import sys
import pathlib
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent / 'canonical-model'))
from canonical_model import load_document, Catalog
p = sys.argv[1]
doc = load_document(open(p).read())
cat = Catalog(doc)
fs = cat.check_all()
from collections import Counter
print(Counter(f.severity for f in fs))
for f in fs:
    if f.severity in ('error','warning'): print(f.severity, f.rule, f.path, '|', f.message[:200])
