import sys; sys.path.insert(0, "/root/rounds/r4/critic_design")
from common import *
add = """
      - name: inventory
        source: {kind: relation_source, relation: warehouse.analytics.marts.fact_inventory_daily}
        fields:
          - {kind: time_dimension, name: snapshot_date, min_grain: day, expression: {kind: column_ref, column: snapshot_date_key}}
        measures:
          - {kind: base_measure, name: on_hand, function: sum, value: {kind: column_ref, column: quantity_on_hand}, agg_time_dimension: snapshot_date}
"""
text=(EX/"engineering.yaml").read_text()
i=text.index("\ncontracts:")
d=load_document(text[:i]+add.rstrip("\n")+text[i:])
print(findings(d))
c=Catalog(d)
from canonical_model import QueryRequest
print(c.additivity("distribution.inventory.on_hand"))
r=c.resolve_concept("inventory on hand"); print(r.tier, r.answer)
