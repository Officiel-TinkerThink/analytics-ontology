"""Round-3 edge-case probe: ask the facade every planning question on edge3.yaml."""
import sys; sys.path.insert(0, "/root/rounds/r3/canonical-model")
from canonical_model import load_document, Catalog
from canonical_model.semantic import SemanticQuery
doc = load_document(open("edge3.yaml").read()); cat = Catalog(doc)
E = "edge."
def Q(measures, group=(), filters=()):
    g = []
    for x in group:
        if isinstance(x, tuple): g.append({"kind": "semantic_ref", "target": E + x[0], "grain": x[1]})
        elif x == "metric_time": g.append({"kind": "metric_time", "grain": "month"})
        else: g.append({"kind": "semantic_ref", "target": E + x})
    return SemanticQuery.model_validate({"measures": [{"kind": "semantic_ref", "target": E + m} for m in measures],
                                         "group_by": g, "filters": list(filters)})
def show(title, fn):
    try: r = fn()
    except Exception as e: r = f"EXC {type(e).__name__}: {e}"
    print(f"## {title}\n   {r}")
print("check_project:")
for f in cat.check_project(): print("  ", f.rule, f.severity, f.path, f.message[:160])
for m in ["orders.revenue_local", "orders.revenue_usd", "orders.avg_discount", "orders.buyers", "orders.buyers_sketch",
          "balances.ending_balance", "aov", "net_revenue", "avg_daily_balance", "revenue_t28d", "sales_t7d", "sales_ytd_fiscal",
          "sales_plus_fee", "budget_vs_actual", "weighted_avg_price", "retention_rate", "category_share", "visit_to_purchase",
          "orders.margin_pct_avg", "sales_rank", "revenue_yoy_retail"]:
    show(f"additivity/plan {m}", lambda: (cat.additivity(E + m).value, cat.info(E + m).not_additive_over, cat.rollup_plan(E + m)))
cases = {
 "fanout revenue by line category": (["orders.revenue_usd"], ["line_items.product_category"]),
 "fanout buyers (distinct) by category": (["orders.buyers"], ["line_items.product_category"]),
 "fanout max? (avg_discount) by category": (["orders.avg_discount"], ["line_items.product_category"]),
 "chasm net_revenue by region": (["net_revenue"], ["customers_scd.region"]),
 "chasm two base measures": (["orders.revenue_usd", "returns.refunds"], ["customers_scd.region"]),
 "m:n balance by customer region (bridge, weight)": (["balances.ending_balance"], ["customers_scd.region"]),
 "unit: revenue_local by status": (["orders.revenue_local"], ["orders.status"]),
 "unit: revenue_local by currency": (["orders.revenue_local"], ["orders.status", "orders.currency_code"]),
 "budget_vs_actual by month+region": (["budget_vs_actual"], [("budget.budget_month", "month"), "budget.region"]),
 "budget by week (finer than stored)": (["budget.budget_amount"], [("budget.budget_month", "week")]),
 "budget by day of order time (other model time)": (["budget.budget_amount"], [("order_lines_w.sold_at", "day")]),
 "role-play ship country": (["orders.revenue_usd"], ["addresses.country"]),
 "retention by cohort": (["retention_rate"], ["cohorts.cohort_month", ("order_lines_w.sold_at", "month")]),
}
for t, (ms, g) in cases.items():
    show(f"check_semantic_query {t}", lambda: [(f.rule, f.message[:150]) for f in cat.check_semantic_query(Q(ms, g))])
rq = {
 "revenue by status by month": (["orders.revenue_usd"], ["orders.status", ("orders.ordered_at", "month")]),
 "revenue total by month (drop status)": (["orders.revenue_usd"], [("orders.ordered_at", "month")]),
 "buyers by month": (["orders.buyers"], [("orders.ordered_at", "month")]),
 "buyers_sketch by month": (["orders.buyers_sketch"], [("orders.ordered_at", "month")]),
 "avg_discount by month": (["orders.avg_discount"], [("orders.ordered_at", "month")]),
 "aov by month": (["aov"], [("orders.ordered_at", "month")]),
 "ending_balance by month (no account)": (["balances.ending_balance"], [("balances.snapshot_date", "month")]),
 "ending_balance by account, all time": (["balances.ending_balance"], ["balances.account"]),
 "ending_balance by account by month": (["balances.ending_balance"], ["balances.account", ("balances.snapshot_date", "month")]),
 "revenue by retail_week": (["orders.revenue_usd"], [("orders.ordered_at", "retail_week")]),
 "revenue by week from daily": (["orders.revenue_usd"], [("orders.ordered_at", "week")]),
 "sales_t7d by month (rollup monthly)": (["sales_t7d"], [("order_lines_w.sold_at", "month")]),
 "sales_t7d by day": (["sales_t7d"], [("order_lines_w.sold_at", "day")]),
 "sales_ytd_fiscal by month": (["sales_ytd_fiscal"], [("order_lines_w.sold_at", "month")]),
 "weighted_avg_price by quarter": (["weighted_avg_price"], [("order_lines_w.sold_at", "quarter")]),
 "sales_plus_fee by quarter": (["sales_plus_fee"], [("order_lines_w.sold_at", "quarter")]),
 "sales via metric_time month": (["order_lines_w.sales"], ["metric_time"]),
 "sales total no time": (["order_lines_w.sales"], ["order_lines_w.product"]),
 "sales filtered product=x by quarter": (["order_lines_w.sales"], [("order_lines_w.sold_at", "quarter")]),
}
for t, (ms, g) in rq.items():
    show(f"choose_rollup {t}", lambda: (lambda c: (c.rollup, c.exact_match, c.reasons[-3:]))(cat.choose_rollup(Q(ms, g))))
fq = Q(["order_lines_w.sales"], [("order_lines_w.sold_at", "quarter")],
       [{"predicate": {"kind": "comparison", "op": "eq", "left": {"kind": "semantic_ref", "target": "edge.order_lines_w.product"}, "right": {"kind": "literal", "value": "x"}}}])
show("choose_rollup filtered product", lambda: (lambda c: (c.rollup, c.exact_match))(cat.choose_rollup(fq)))
