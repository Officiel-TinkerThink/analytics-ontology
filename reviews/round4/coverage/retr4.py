"""Step 1b: re-translate each vendor's round-2 losses directly into v3 homes.
Each probe patches a v3 base document with the v3-native form of one vendor
construct and validates it (load + deep reference check). OK = clean home."""
import sys, yaml, copy; sys.path.insert(0, "/root/rounds/r4/canonical-model")
from canonical_model import load_document, Catalog
BASE = yaml.safe_load(open("/root/rounds/r3/critic_semantic/edge3_qualified.yaml"))
for _m in BASE["projects"][0]["measures"]:
    if _m["name"] == "sales_ytd_fiscal": _m["calculation"]["grain_to_date"] = "edge.retail.fiscal_year_jul"
Y = yaml.safe_load
def P(d): return d["projects"][0]
def M(d, n): return [m for m in P(d)["models"] if m["name"] == n][0]
def field(d, model, f): M(d, model)["fields"].append(f)
def meas(d, model, m): M(d, model)["measures"].append(m)
probes = {
 "hex internal measure": lambda d: meas(d, "orders", Y("{kind: base_measure, name: h_int, function: sum, value: {kind: semantic_ref, target: amount}, visibility: internal}")),
 "hex private measure": lambda d: meas(d, "orders", Y("{kind: base_measure, name: h_priv, function: sum, value: {kind: semantic_ref, target: amount}, visibility: private}")),
 "hex relation visibility": lambda d: P(d)["relationships"][0].update(visibility="internal"),
 "hex/cube/lookml role-play via": lambda d: P(d)["views"][0]["members"].append(Y("{member: {target: edge.addresses.country, via: [edge.bill_to]}, alias: bill_c2}")),
 "mf fill_nulls/join_to_timespine on simple metric": lambda d: meas(d, "orders", Y("{kind: base_measure, name: mf_fill, function: sum, value: {kind: semantic_ref, target: amount}, fill_nulls_with: {kind: literal, value: 0}, join_to_timespine: true, agg_time_dimension: edge.orders.ordered_at}")),
 "mf offset_to_grain custom": lambda d: P(d)["measures"].append(Y("{kind: derived_measure, name: mf_fq, calculation: {kind: formula, inputs: [{measure: edge.orders.revenue_usd, alias: r, offset_to_grain: edge.retail.fiscal_year}], expression: {kind: alias_ref, alias: r}}}")),
 "mf metric_time in saved query": lambda d: P(d).setdefault("saved_queries", []).append(Y("{name: sq_mt, query: {measures: [{kind: semantic_ref, target: edge.orders.revenue_usd}, {kind: semantic_ref, target: edge.order_lines_w.sales}], group_by: [{kind: metric_time, grain: month}]}}")),
 "mf sum_boolean": lambda d: meas(d, "orders", Y("{kind: base_measure, name: mf_sb, function: sum_boolean, value: {kind: semantic_ref, target: amount}}")),
 "cube interval grain": lambda d: P(d)["calendars"][0]["custom_grains"].append(Y("{name: fortnight, base: week, interval: {quantity: 2, grain: week}, origin: 2026-01-05}")),
 "cube rolling leading/offset": lambda d: P(d)["measures"].append(Y("{kind: derived_measure, name: c_lead, calculation: {kind: cumulative, input: {measure: edge.orders.revenue_usd}, window: {quantity: 7, grain: day}, leading: {quantity: 3, grain: day}}}")),
 "cube time_shift next": lambda d: P(d)["measures"].append(Y("{kind: derived_measure, name: c_next, calculation: {kind: period_comparison, input: {measure: edge.orders.revenue_usd}, offset: {quantity: -1, grain: year}, comparison: value}}")),
 "cube geo dimension": lambda d: field(d, "addresses", Y("{kind: dimension, name: geo, dimension_type: geographic, expression: {kind: column_ref, column: latlon}}")),
 "cube order -> default_sort": lambda d: field(d, "addresses", Y("{kind: dimension, name: c_ord, expression: {kind: column_ref, column: x}, presentation: {default_sort: desc}}")),
 "cube currency presentation": lambda d: field(d, "addresses", Y("{kind: dimension, name: c_cur, expression: {kind: column_ref, column: x}, presentation: {currency: EUR}}")),
 "cube pre-agg refresh_key + build_range": lambda d: P(d)["pre_aggregations"][0].update(Y("{refresh: {strategy: periodic, every: {quantity: 1, unit: hour}}, build_range: {start: '2025-01-01'}}")),
 "cube access condition + member mask": lambda d: d.setdefault("access_policies", []).append(Y("{name: c_mask, applies_to: [edge.orders], condition: {kind: comparison, op: eq, left: {kind: parameter, style: session_variable, name: is_employee}, right: {kind: literal, value: false}}, rule: {kind: column_mask_rule, targets: [edge.orders.status], strategy: {kind: nullify_mask}}}")),
 "lookml access_grant (deny + condition)": lambda d: d.setdefault("access_policies", []).append(Y("{name: l_grant, applies_to: [edge.addresses], condition: {kind: not, operand: {kind: in, value: {kind: parameter, style: session_variable, name: department}, items: [{kind: literal, value: finance}]}}, rule: {kind: deny_rule, denied_members: [edge.addresses.country]}}")),
 "lookml always_filter member": lambda d: P(d)["views"][0]["filters"].append(Y("{mode: required, member: edge.orders.status, filter: {predicate: {kind: comparison, op: eq, left: {kind: semantic_ref, target: edge.orders.status}, right: {kind: literal, value: open}}}}")),
 "lookml timeframes -> allowed_grains": lambda d: field(d, "budget", Y("{kind: time_dimension, name: l_tf, allowed_grains: [month, quarter, year], expression: {kind: column_ref, column: m}}")),
 "lookml tier dimension bins": lambda d: field(d, "addresses", Y("{kind: dimension, name: l_tier, dimension_type: tier, expression: {kind: column_ref, column: x}, tiers: [0, 10, 100]}")),
 "lookml datagroup as named refresh": lambda d: P(d).setdefault("refresh_policies", []).append(Y("{name: nightly, strategy: sql_trigger}")),
 "snowflake execute_as": lambda d: d.setdefault("access_policies", []).append(Y("{name: s_exec, rule: {kind: execution_rights_rule, execute_as: caller}}")),
 "snowflake using_relationships -> via": lambda d: meas(d, "orders", Y("{kind: base_measure, name: s_via, function: sum, value: {kind: semantic_ref, target: edge.addresses.country}, via: [edge.bill_to]}")),
 "snowflake PARTITION BY EXCLUDING": lambda d: P(d)["measures"].append(Y("{kind: derived_measure, name: s_pbe, calculation: {kind: window_calculation, input: {measure: edge.orders.revenue_usd}, function: sum, partition_by: [edge.orders.status], partition_mode: all_except_listed}}")),
 "snowflake view-level fact": lambda d: P(d)["views"][0].update(fields=[Y("{kind: fact, name: vf, expression: {kind: column_ref, column: x}}")]),
 "snowflake fact LOD": lambda d: field(d, "orders", Y("{kind: fact, name: s_lod, expression: {kind: column_ref, column: x}, level_of_detail: {mode: fixed, dimensions: [edge.orders.customer]}}")),
 "osi default_aggregation none": lambda d: field(d, "addresses", Y("{kind: dimension, name: o_none, expression: {kind: column_ref, column: x}, presentation: {default_aggregation: none}}")),
 "osi default_time_granularity auto": lambda d: field(d, "budget", Y("{kind: time_dimension, name: o_auto, default_grain: auto, expression: {kind: column_ref, column: m}}")),
 "osi group_labels (non-hierarchical)": lambda d: field(d, "addresses", Y("{kind: dimension, name: o_gl, expression: {kind: column_ref, column: x}, presentation: {group_labels: [Revenue, Financial Metrics]}}")),
 "osi repeated vendor_name": lambda d: field(d, "addresses", Y("{kind: dimension, name: o_ext, expression: {kind: column_ref, column: x}, extensions: [{vendor: acme, content: {a: 1}}, {vendor: acme, content: {b: 2}}]}")),
 "palantir prominent": lambda d: field(d, "addresses", Y("{kind: dimension, name: p_prom, expression: {kind: column_ref, column: x}, visibility: prominent}")),
 "palantir link side names": lambda d: P(d)["relationships"][0].update(from_name="lines", to_name="order"),
 "palantir m:n bridge": lambda d: None,
 "palantir property marking (mask on field)": lambda d: d.setdefault("access_policies", []).append(Y("{name: p_mark, applies_to: [edge.orders], rule: {kind: column_mask_rule, targets: [edge.orders.amount], strategy: {kind: nullify_mask}}}")),
 "palantir title key": lambda d: M(d, "addresses").update(title_field="edge.addresses.country"),
 "palantir ragged/parent-child hierarchy": lambda d: M(d, "employees")["hierarchies"].append(Y("{name: mgr, parent_child: {parent: edge.employees.manager, child: edge.employees.employee}}")),
 "metric versioning effective dates": lambda d: P(d)["measures"][-1].update(effective_from="2026-07-01"),
}
res = {}
for name, fn in probes.items():
    d = copy.deepcopy(BASE); fn(d)
    try:
        doc = load_document(yaml.safe_dump(d)); cat = Catalog(doc)
        bad = [f"{f.rule} {f.message[:90]}" for f in cat.check_references()]
        bad = [b for b in bad if "sales_ytd_fiscal" not in b]
        res[name] = "OK" if not bad else "REF: " + bad[0]
    except Exception as e:
        res[name] = "NO HOME: " + str(e).splitlines()[1].strip()[:60] + " / " + str(e).splitlines()[2].strip()[:70]
for k, v in res.items(): print(f"{k:48} {v}")
