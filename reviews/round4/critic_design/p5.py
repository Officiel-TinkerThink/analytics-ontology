import sys; sys.path.insert(0, "/root/rounds/r4/critic_design")
from common import *
import dataclasses
y = """
kind: canonical_document
model_version: "4.0.0"
data_sources:
  - name: wh
    engine_profile: postgres
    databases:
      - name: db
        schemas:
          - name: a
            relations: [{kind: table, name: stg_orders}, {kind: table, name: fct}]
          - name: b
            relations: [{kind: table, name: stg_orders}, {kind: table, name: dim_x}]
data_projects:
  - name: proj_a
    models:
      - {name: stg_orders, produces: wh.db.a.stg_orders}
      - {name: fct, produces: wh.db.a.fct, depends_on: [stg_orders, dim_x]}
  - name: proj_b
    models:
      - {name: stg_orders, produces: wh.db.b.stg_orders}
      - {name: dim_x, produces: wh.db.b.dim_x}
"""
from canonical_model import load_document
d = load_document(y)
c = Catalog(d)
for f in c.check_all(): print(dataclasses.astuple(f))
r = c.unstable.resolver()
for k in ["stg_orders","dim_x"]:
    try: print(k, "->", c.unstable.path_of(r(k, "DataAsset")))
    except Exception as e: print(k, "ERR", e)
print([e for e in c.lineage_graph()])
