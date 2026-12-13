import sys, pathlib; sys.path.insert(0, "/root/rounds/r2/canonical-model")
from canonical_model import load_document, Catalog
import yaml
d = yaml.safe_load(pathlib.Path("lookml.cam.yaml").read_text())
d["projects"][0]["join_paths"].append({"name": "via_customers", "steps": ["customers"]})
d["projects"][0]["models"][0]["primary_entity"] = "no_such_entity"
doc = load_document(yaml.safe_dump(d)); c = Catalog(doc)
print("dangling after adding JoinPath step 'customers' + bad primary_entity:", c.dangling_refs())
try: print(type(c.resolve("ecommerce.customers", role="SemanticRelationship")).__name__)
except LookupError as e: print("relationship 'customers' unreachable by path:", e)
# derived measure with a Formula over additive inputs
print("rev - cost additivity:", c.additivity(next(m for m in doc.projects[0].models[0].measures if m.name=="aov")))
