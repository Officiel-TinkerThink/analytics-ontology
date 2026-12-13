import sys; sys.path.insert(0, "/root/rounds/r2/canonical-model")
from canonical_model import load_document, Catalog
doc = load_document("""
model_version: "2.0.0"
projects:
  - name: p
    models:
      - name: orders
        source: {path: [orders]}
        fields:
          - {kind: entity, name: customer, entity_type: foreign, expression: {kind: column_ref, column: cid}}
        measures:
          - {kind: base_measure, name: rev, function: sum, value: {kind: semantic_ref, target: no_such_field}}
          - {kind: base_measure, name: rev, function: summ}
          - kind: base_measure
            name: bal
            function: sum
            non_additive: [{dimension: nonexistent_time}]
      - name: customers
        source: {path: [customers]}
        fields:
          - {kind: entity, name: customer, entity_type: primary, expression: {kind: column_ref, column: id}}
    measures:
      - kind: derived_measure
        name: r
        inputs: [{measure: ghost_measure, alias: a}]
        calculation: {kind: ratio, numerator: a, denominator: zzz}
    views:
      - name: orders
        members: [{target: ghost_member}]
    relationships:
      - name: rel
        from_model: orders
        to_model: customers
        cardinality: many_to_one
        keys: [{from_key: {kind: semantic_ref, target: customer}, to_key: {kind: semantic_ref, target: customer}}]
""")
c = Catalog(doc)
print("dangling:", c.dangling_refs())
print("resolve p.orders ->", type(c.resolve("p.orders")).__name__)
try: c.resolve("customer")
except LookupError as e: print("ambiguous:", e)
m = doc.projects[0].models[0].measures[1]
print("unknown fn additivity:", c.additivity(m))
