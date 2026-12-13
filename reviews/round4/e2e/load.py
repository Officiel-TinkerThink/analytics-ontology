import sys
import pathlib
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[3] / 'canonical-model'))
from canonical_model import load_document, Catalog
doc = load_document(open(pathlib.Path(__file__).resolve().parent / 'pharma.yaml').read())
cat = Catalog(doc)
if __name__ == '__main__':
    for f in cat.check_all(): print(f.severity, f.rule, f.path, '|', f.message[:220])
