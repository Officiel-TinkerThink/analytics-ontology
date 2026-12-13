"""Build a v3-native edge-case document from the migrated round-2 edge file,
using v3 homes (MemberPath.via, unit_field, Bridge with weight, custom grains)
and adding models for the 10 new hard cases. Writes edge3.yaml."""
import yaml, sys
sys.path.insert(0, "/root/rounds/r3/canonical-model")
from canonical_model import load_document, dump_document
d = yaml.safe_load(open("migrated/edge.cam.yaml"))
p = d["projects"][0]
Y = lambda s: yaml.safe_load(s)
models = {m["name"]: m for m in p["models"]}
# v3 homes for r2 gaps
for mem in p["views"][0]["members"]:
    if mem.get("alias") == "ship_country": mem["member"]["via"] = ["edge.ship_to"]
    if mem.get("alias") == "bill_country": mem["member"]["via"] = ["edge.bill_to"]
p["views"][0]["filters"][0]["filter"]["predicate"]["left"]["grain"] = "retail_week"
for m in models["orders"]["measures"]:
    if m["name"] == "revenue_local": m["unit_field"] = "currency_code"
r = next(r for r in p["relationships"] if r["name"] == "accounts_customers")
r.pop("extensions"); r["keys"] = []
r["bridge"] = Y("""
hops:
  - model: edge.account_holders
    enter_keys: [{from_key: {kind: semantic_ref, target: edge.accounts.account}, to_key: {kind: semantic_ref, target: edge.account_holders.account}}]
    exit_keys: [{from_key: {kind: semantic_ref, target: edge.account_holders.customer}, to_key: {kind: semantic_ref, target: edge.customers_scd.customer}}]
weight: {kind: semantic_ref, target: edge.account_holders.ownership_share}
""")
cal = p["calendars"][0]
cal["custom_grains"].append({"name": "fiscal_year_jul", "base": "year", "column": "fy_jul_start"})
# ---- new models for the 10 new cases
p["models"] += Y("""
- name: order_lines_w
  source: {kind: path_source, path: [mart, order_lines]}
  fields:
    - {kind: entity, name: line, entity_type: primary, expression: {kind: column_ref, column: line_id}}
    - {kind: entity, name: customer, entity_type: foreign, expression: {kind: column_ref, column: customer_id}}
    - {kind: time_dimension, name: sold_at, calendar: edge.retail, expression: {kind: column_ref, column: sold_at}}
    - {kind: dimension, name: product, expression: {kind: column_ref, column: product}}
    - {kind: fact, name: price, expression: {kind: column_ref, column: price}}
    - {kind: fact, name: qty, expression: {kind: column_ref, column: qty}}
  measures:
    - {kind: base_measure, name: qty_sum, function: sum, value: {kind: semantic_ref, target: qty}, agg_time_dimension: sold_at}
    - {kind: base_measure, name: price_x_qty, function: sum, value: {kind: operator, op: mul, operands: [{kind: semantic_ref, target: price}, {kind: semantic_ref, target: qty}]}, agg_time_dimension: sold_at}
    - {kind: base_measure, name: sales, function: sum, value: {kind: semantic_ref, target: price}, agg_time_dimension: sold_at}
    - {kind: base_measure, name: active_customers, function: count, distinct: true, value: {kind: semantic_ref, target: customer}, agg_time_dimension: sold_at}
    - {kind: base_measure, name: first_sale, function: min, value: {kind: semantic_ref, target: sold_at}}
- name: cohorts
  source: {kind: path_source, path: [mart, customers]}
  fields:
    - {kind: entity, name: customer, entity_type: primary, expression: {kind: column_ref, column: customer_id}}
    - {kind: dimension, name: cohort_month, dimension_type: categorical, from_measure: edge.order_lines_w.first_sale, per_entity: customer}
- name: budget
  source: {kind: path_source, path: [fin, budget_monthly]}
  fields:
    - {kind: dimension, name: region, expression: {kind: column_ref, column: region}}
    - {kind: time_dimension, name: budget_month, min_grain: month, expression: {kind: column_ref, column: month_start}}
  measures:
    - {kind: base_measure, name: budget_amount, function: sum, value: {kind: column_ref, column: amount}, agg_time_dimension: budget_month}
- name: employees
  source: {kind: path_source, path: [hr, employees]}
  fields:
    - {kind: entity, name: employee, entity_type: primary, expression: {kind: column_ref, column: employee_id}}
    - {kind: entity, name: manager, entity_type: foreign, expression: {kind: column_ref, column: manager_id}}
    - {kind: dimension, name: l1, expression: {kind: column_ref, column: l1}}
    - {kind: dimension, name: l2, expression: {kind: column_ref, column: l2}}
    - {kind: dimension, name: l3, expression: {kind: column_ref, column: l3}}
  hierarchies:
    - {name: org, levels: [{target: edge.employees.l1}, {target: edge.employees.l2}, {target: edge.employees.l3}]}
- name: sessions_src
  source: {kind: path_source, path: [mart, events]}
  fields:
    - {kind: entity, name: user, entity_type: foreign, expression: {kind: column_ref, column: user_id}}
    - {kind: time_dimension, name: ts, expression: {kind: column_ref, column: event_at}}
    - kind: dimension
      name: new_session_flag
      dimension_type: boolean
      source_text: [{text: "event_at - LAG(event_at) OVER (PARTITION BY user_id ORDER BY event_at) > INTERVAL 30 MINUTE", dialect: snowflake}]
""")
p["relationships"] += Y("""
- {name: lines_cohort, from_model: order_lines_w, to_model: cohorts, cardinality: many_to_one, keys: [{from_key: {kind: semantic_ref, target: edge.order_lines_w.customer}, to_key: {kind: semantic_ref, target: edge.cohorts.customer}}]}
- {name: lines_customer, from_model: order_lines_w, to_model: customers_scd, cardinality: many_to_one, keys: [{from_key: {kind: semantic_ref, target: edge.order_lines_w.customer}, to_key: {kind: semantic_ref, target: edge.customers_scd.customer}}]}
""")
p["measures"] += Y("""
- {kind: derived_measure, name: weighted_avg_price, calculation: {kind: ratio, numerator: {measure: edge.order_lines_w.price_x_qty}, denominator: {measure: edge.order_lines_w.qty_sum}}}
- {kind: derived_measure, name: sales_ytd_fiscal, calculation: {kind: cumulative, input: {measure: edge.order_lines_w.sales}, grain_to_date: fiscal_year_jul}}
- {kind: derived_measure, name: sales_plus_fee, calculation: {kind: formula, inputs: [{measure: edge.order_lines_w.sales, alias: s}], expression: {kind: operator, op: add, operands: [{kind: alias_ref, alias: s}, {kind: literal, value: 100}]}}}
- {kind: derived_measure, name: sales_t7d, calculation: {kind: cumulative, input: {measure: edge.order_lines_w.sales}, window: {quantity: 7, grain: day}}}
- {kind: derived_measure, name: budget_vs_actual, calculation: {kind: formula, inputs: [{measure: edge.order_lines_w.sales, alias: a}, {measure: edge.budget.budget_amount, alias: b}], expression: {kind: operator, op: sub, operands: [{kind: alias_ref, alias: a}, {kind: alias_ref, alias: b}]}}}
- {kind: derived_measure, name: cohort_size, calculation: {kind: level_of_detail, input: {measure: edge.order_lines_w.active_customers}, mode: fixed, dimensions: [edge.cohorts.cohort_month]}}
- {kind: derived_measure, name: retention_rate, calculation: {kind: ratio, numerator: {measure: edge.order_lines_w.active_customers}, denominator: {measure: edge.cohort_size}}}
- {kind: derived_measure, name: active_customers_v2, version: "2.0.0", calculation: {kind: formula, inputs: [{measure: edge.order_lines_w.active_customers, alias: a}], expression: {kind: alias_ref, alias: a}}}
- {kind: derived_measure, name: sales_rank, calculation: {kind: window_calculation, input: {measure: edge.order_lines_w.sales}, function: rank, order_by: [{target: {kind: semantic_ref, target: edge.order_lines_w.sales}, direction: desc}]}}
""")
p["pre_aggregations"] += Y("""
- {name: lines_monthly, measures: [edge.order_lines_w.sales, edge.order_lines_w.qty_sum, edge.order_lines_w.price_x_qty], dimensions: [{target: edge.order_lines_w.product}], time_dimension: edge.order_lines_w.sold_at, grain: month}
- {name: lines_daily_product, measures: [edge.order_lines_w.sales], dimensions: [{target: edge.order_lines_w.product}], time_dimension: edge.order_lines_w.sold_at, grain: day}
- {name: balance_by_account_daily, measures: [edge.balances.ending_balance], dimensions: [{target: edge.balances.account}], time_dimension: edge.balances.snapshot_date, grain: day}
""")
doc = load_document(yaml.safe_dump(d))
open("edge3.yaml", "w").write(dump_document(doc))
print("ok")
