import sys, yaml, copy, warnings; warnings.simplefilter("ignore"); sys.path.insert(0, "/root/rounds/r4/canonical-model")
from canonical_model import load_document, Catalog
exec(open("retr4.py").read().split("probes = {")[0].split("from canonical_model import load_document, Catalog")[1])
probes = {
 "cube pre-agg refresh_key (v4 spelling)": lambda d: P(d)["pre_aggregations"][0].update(Y("{refresh: {strategy: scheduled, every: {quantity: 1, unit: hour}, check_sql: 'SELECT max(updated_at) FROM orders'}}")),
 "cube pre-agg build_range": lambda d: P(d)["pre_aggregations"][0].update(Y("{build_range: {start: '2025-01-01'}}")),
 "lookml tier (tier_edges)": lambda d: field(d, "addresses", Y("{kind: dimension, name: l_tier, dimension_type: tier, expression: {kind: column_ref, column: x}, tier_edges: [0, 10, 100]}")),
 "lookml datagroup (policy)": lambda d: P(d).setdefault("refresh_policies", []).append(Y("{name: nightly, policy: {strategy: scheduled, cron: '0 2 * * *', check_sql: 'SELECT max(id) FROM etl_log'}}")),
 "palantir parent-child (child/parent)": lambda d: M(d, "employees")["hierarchies"].append(Y("{name: mgr, child: edge.employees.employee, parent: edge.employees.manager, ragged: true}")),
 "snowflake view-level fact": lambda d: P(d)["views"][0].update(fields=[Y("{kind: fact, name: vf, expression: {kind: column_ref, column: x}}")]),
 "snowflake fact LOD (as derived measure LOD)": lambda d: P(d)["measures"].append(Y("{kind: derived_measure, name: s_lod, calculation: {kind: level_of_detail, input: {measure: edge.orders.revenue_usd}, mode: fixed, dimensions: [edge.orders.customer]}}")),
 "metric versioning effective dates": lambda d: P(d)["measures"][-1].update(effective_from="2026-07-01"),
}
for name, fn in probes.items():
    d = copy.deepcopy(BASE); fn(d)
    try:
        doc = load_document(yaml.safe_dump(d)); cat = Catalog(doc)
        bad = [f"{f.rule} {f.message[:90]}" for f in cat.check_references() if "sales_ytd_fiscal" not in f.message]
        r = "OK" if not bad else "REF: " + bad[0]
    except Exception as e:
        r = "NO HOME: " + " / ".join(l.strip()[:70] for l in str(e).splitlines()[1:3])
    print(f"{name:46} {r}")
