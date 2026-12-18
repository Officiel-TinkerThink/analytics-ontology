"""Verified queries for the synthetic pharma instance, in the canonical format.

Twenty-two VQs from a one-line governed query to multi-step plans, covering:
governed query (semantic), raw SQL, plans (steps), reuse of a signed VQ, a
recursive step, a governed step inside a plan, set difference (EXCEPT),
window functions (running total, share of total, rank with ties), a period
comparison, a to-date measure, an as-of date, top N with ties, several values
for one filter, a masked column, a grouping the caller picks, small groups hidden,
an answer in parts, columns from the data, a decision for each
ask-user rule, near misses, caveats, and a deprecated VQ replaced by a newer one.

``add(doc)`` drafts them, computes their test rows by running them with the
runtime (now = 2026-06-30, a reader no policy restricts, and a field rep where
it matters), hashes the definitions they rely on, and signs them as a
synthetic person (method recomputed). The signature is a test fixture, not a
real sign-off. The test rows go to vq_tests.yaml (a VQTestSuite), never into
the VQs: a VQ says which query answers a question and why, and its results
change with the data.
"""
from __future__ import annotations

import copy
import pathlib
import datetime as dt
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "canonical-model"))
sys.path.insert(0, str(HERE))

NOW = dt.date(2026, 6, 30)
SIGNED_AT = "2026-12-17T09:00:00+00:00"
JOIN_SHIP_TO = "JOIN dim_customer c ON c.customer_key = l.ship_to_customer_key"
PERIOD = {"name": "period", "type": "period", "default": "last_full_month"}   # no grains: every finished span


def ref(t, **kw):
    return {"kind": "semantic_ref", "target": t, **kw}


def prm(name):
    return {"kind": "parameter", "style": "named", "name": name, "prefix": ":"}


def between(col, p):
    return {"predicate": {"kind": "between", "value": ref(col), "low": prm(f"{p}_start"), "high": prm(f"{p}_end")}}


def sql(text):
    return [{"text": " ".join(text.split()), "dialect": "sqlite"}]


def step(name, purpose, text=None, **kw):
    out = {"name": name, "purpose": purpose, **kw}
    if text is not None:
        out["sql"] = sql(text)
    return out


# Each entry: the VQ draft, and its test cases as (name, bindings, principal[, part]).
VQS: list[tuple[dict, list[tuple[str, dict, str | None]]]] = [
    (dict(
        name="net_sales_by_region", question="What were net sales by region?",
        paraphrases=["Revenue by region", "Net sales per region last month"],
        semantic_query={"measures": [ref("pd.order_lines.net_sales")], "group_by": [ref("pd.ship_to.region")],
                        "filters": [between("pd.order_lines.order_date", "period")]},
        parameters=[PERIOD],
        ),
     [("fy2025", {"period": "FY2025"}, None), ("fy2025_rep", {"period": "FY2025"}, "rep_east")]),

    (dict(
        name="net_sales_by_region_v1", question="What were net sales by region?",
        description="First version: grouped by bill-to region. Replaced by net_sales_by_region.",
        sql=sql(f"""SELECT b.region, SUM(l.net_amount_usd) AS net_sales FROM fct_order_line l
                    JOIN dim_customer b ON b.customer_key = l.bill_to_customer_key
                    WHERE l.order_date BETWEEN :period_start AND :period_end GROUP BY b.region"""),
        parameters=[PERIOD],
        result=[{"name": "region", "ref": "pd.bill_to.region"}, {"name": "net_sales", "ref": "pd.order_lines.net_sales"}],
        _status="deprecated", _replaced_by="net_sales_by_region"),
     [("fy2025", {"period": "FY2025"}, None)]),

    (dict(
        name="monthly_net_sales_trend", question="How did net sales trend month by month?",
        paraphrases=["Monthly net sales", "Net sales by month"],
        semantic_query={"measures": [ref("pd.order_lines.net_sales")], "group_by": [{"kind": "metric_time", "grain": "month"}],
                        "filters": [between("pd.order_lines.order_date", "period")]},
        parameters=[dict(PERIOD, default="trailing_12_months", grains=["year", "fiscal_year", "span", "trailing", "quarter"])],
        not_for=[{"phrase": "cumulative", "reason": "this gives each month on its own", "instead": "running_net_sales_fiscal_year"},
                 {"phrase": "running total", "reason": "this gives each month on its own", "instead": "running_net_sales_fiscal_year"}]),
     [("fy2025", {"period": "FY2025"}, None)]),

    (dict(
        name="top_customers_by_net_sales", question="Who were our top customers by net sales?",
        paraphrases=["Top 10 customers", "Biggest customers by revenue"],
        description="Ship-to customers ranked by net sales in a period; customers tied at the cut-off are all kept.",
        sql=sql(f"""WITH s AS (SELECT c.customer_id, c.customer_name, SUM(l.net_amount_usd) AS net_sales
                    FROM fct_order_line l {JOIN_SHIP_TO}
                    WHERE l.order_date BETWEEN :period_start AND :period_end
                    GROUP BY c.customer_id, c.customer_name)
                    SELECT customer_id, customer_name, net_sales, rnk FROM
                    (SELECT *, RANK() OVER (ORDER BY net_sales DESC) AS rnk FROM s)
                    WHERE rnk <= :n ORDER BY rnk, customer_id"""),
        parameters=[PERIOD, {"name": "n", "type": "limit", "default": 10, "minimum": 1, "maximum": 100, "ties": "included"}],
        result=[{"name": "customer_id", "ref": "pd.ship_to.customer_id"}, {"name": "customer_name", "ref": "pd.ship_to.customer_name"},
                {"name": "net_sales", "ref": "pd.order_lines.net_sales"},
                {"name": "rnk", "meaning": "rank by net sales; ties share a rank"}]),
     [("fy2025_top5", {"period": "FY2025", "n": 5}, None)]),

    (dict(
        name="fill_rate_by_channel", question="What was the fill rate by channel?",
        semantic_query={"measures": [ref("pd.fill_rate")], "group_by": [ref("pd.order_lines.channel")],
                        "filters": [between("pd.order_lines.order_date", "period")]},
        parameters=[PERIOD],
        not_for=[{"phrase": "on time", "reason": "fill rate counts units, not delivery timeliness", "do": "refuse"}]),
     [("fy2025", {"period": "FY2025"}, None)]),

    (dict(
        name="aov_by_segment", question="What was the average order value by customer segment?",
        semantic_query={"measures": [ref("pd.average_order_value")], "group_by": [ref("pd.ship_to.segment")],
                        "filters": [between("pd.order_lines.order_date", "period")]},
        parameters=[PERIOD]),
     [("fy2025", {"period": "FY2025"}, None)]),

    (dict(
        name="net_sales_fiscal_ytd", question="What are net sales fiscal year to date?",
        paraphrases=["FYTD net sales", "Net sales so far this fiscal year"],
        semantic_query={"measures": [ref("pd.net_sales_fytd")],
                        "filters": [{"predicate": {"kind": "comparison", "op": "lte", "left": ref("pd.order_lines.order_date"),
                                                   "right": prm("as_of")}}]},
        parameters=[{"name": "as_of", "type": "date", "default": "today"}]),
     [("end_fy2025", {"as_of": "2026-03-31"}, None), ("now", {}, None)]),

    (dict(
        name="net_sales_vs_prior_year_by_channel", question="How did net sales by channel compare with the same period last year?",
        paraphrases=["Year over year net sales by channel", "Net sales by channel vs last year"],
        description="Net sales per channel in a period and in the same days a year earlier, with the change in percent.",
        sql=sql(f"""SELECT l.channel,
                    SUM(CASE WHEN l.order_date BETWEEN :period_start AND :period_end THEN l.net_amount_usd END) AS net_sales,
                    SUM(CASE WHEN l.order_date BETWEEN :period_cmp_start AND :period_cmp_end THEN l.net_amount_usd END) AS net_sales_prior,
                    ROUND(100.0 * (SUM(CASE WHEN l.order_date BETWEEN :period_start AND :period_end THEN l.net_amount_usd END)
                      / SUM(CASE WHEN l.order_date BETWEEN :period_cmp_start AND :period_cmp_end THEN l.net_amount_usd END) - 1), 2) AS change_pct
                    FROM fct_order_line l
                    WHERE (l.order_date BETWEEN :period_start AND :period_end OR l.order_date BETWEEN :period_cmp_start AND :period_cmp_end)
                    GROUP BY l.channel ORDER BY l.channel"""),
        parameters=[dict(PERIOD, comparison="prior_year", grains=["month", "quarter", "fiscal_quarter", "to_date"])],
        result=[{"name": "channel", "ref": "pd.order_lines.channel"}, {"name": "net_sales", "ref": "pd.order_lines.net_sales"},
                {"name": "net_sales_prior", "meaning": "net sales in the same days a year earlier", "unit": "USD", "adds_up": "yes"},
                {"name": "change_pct", "meaning": "change against the year before", "unit": "percent", "adds_up": "no", "nullable": True}],
        caveats=["Data starts 2025-01-01, so periods before 2026 have no prior year."]),
     [("2026q2", {"period": "2026-Q2"}, None)]),

    (dict(
        name="category_share_at_sale", question="What share of net sales came from each product category?",
        description="Net sales per product category as recorded at the time of sale, and its share of the total the caller may see.",
        sql=sql(f"""SELECT pv.category, SUM(l.net_amount_usd) AS net_sales,
                    ROUND(SUM(l.net_amount_usd) / SUM(SUM(l.net_amount_usd)) OVER (), 4) AS share
                    FROM fct_order_line l JOIN dim_product pv ON pv.product_key = l.product_key
                    WHERE l.order_date BETWEEN :period_start AND :period_end
                    GROUP BY pv.category ORDER BY share DESC, pv.category"""),
        parameters=[PERIOD],
        result=[{"name": "category", "ref": "pd.product_versions.category"}, {"name": "net_sales", "ref": "pd.order_lines.net_sales"},
                {"name": "share", "meaning": "share of the net sales the caller may see", "unit": "ratio", "adds_up": "no"}]),
     [("fy2025", {"period": "FY2025"}, None)]),

    (dict(
        name="customer_first_order", question="When did each customer place their first order?",
        description="First order day of each external ship-to customer, up to the as-of date.",
        sql=sql(f"""SELECT c.customer_id, MIN(o.order_date) AS first_order_date
                    FROM fct_order o JOIN dim_customer c ON c.customer_key = o.ship_to_customer_key
                    WHERE o.order_date <= :as_of AND c.is_internal = 0 GROUP BY c.customer_id"""),
        parameters=[{"name": "as_of", "type": "date", "default": "today"}],
        result=[{"name": "customer_id", "ref": "pd.ship_to.customer_id"},
                {"name": "first_order_date", "meaning": "day of the customer's first order"}],
        caveats=["Excludes internal accounts."]),
     [("now", {}, None)]),

    (dict(
        name="cohort_retention_90d", question="What share of each first-order cohort ordered again within 90 days?",
        paraphrases=["90-day repeat rate by cohort", "Customer retention by first order month"],
        description="Customers grouped by the month of their first order; the share that ordered again within 90 days.",
        steps=[step("firsts", "first order day per customer", reuse="customer_first_order",
                    bindings=[{"parameter": "as_of", "from_parameter": "as_of"}]),
               step("final", "share of each monthly cohort with another order within 90 days",
                    f"""SELECT substr(f.first_order_date, 1, 7) AS cohort_month, COUNT(*) AS customers,
                        ROUND(AVG(EXISTS (SELECT 1 FROM fct_order o JOIN dim_customer c ON c.customer_key = o.ship_to_customer_key
                          WHERE c.customer_id = f.customer_id AND o.order_date > f.first_order_date
                          AND o.order_date <= date(f.first_order_date, '+90 days') AND o.order_date <= :as_of)), 4) AS retained_90d
                        FROM firsts f WHERE f.first_order_date <= date(:as_of, '-90 days') GROUP BY 1 ORDER BY 1""")],
        parameters=[{"name": "as_of", "type": "date", "default": "today"}],
        result=[{"name": "cohort_month", "meaning": "month of the first order"},
                {"name": "customers", "meaning": "customers in the cohort", "unit": "customer", "adds_up": "yes"},
                {"name": "retained_90d", "meaning": "share of the cohort with another order within 90 days", "unit": "ratio", "adds_up": "no"}],
        caveats=["Cohorts less than 90 days old are left out.", "Excludes internal accounts."]),
     [("now", {}, None)]),

    (dict(
        name="lapsed_customers", question="Which customers ordered in the previous period but not in this one?",
        paraphrases=["Lapsed customers", "Customers we lost this month"],
        description="External ship-to customers with an order in the prior period and none in the period.",
        steps=[step("before", "customers with an order in the prior period",
                    f"""SELECT DISTINCT c.customer_id FROM fct_order o JOIN dim_customer c ON c.customer_key = o.ship_to_customer_key
                        WHERE o.order_date BETWEEN :period_cmp_start AND :period_cmp_end AND c.is_internal = 0"""),
               step("during", "customers with an order in the period",
                    f"""SELECT DISTINCT c.customer_id FROM fct_order o JOIN dim_customer c ON c.customer_key = o.ship_to_customer_key
                        WHERE o.order_date BETWEEN :period_start AND :period_end AND c.is_internal = 0"""),
               step("final", "customers in the first list and not the second",
                    "SELECT customer_id FROM before EXCEPT SELECT customer_id FROM during ORDER BY customer_id")],
        parameters=[dict(PERIOD, comparison="prior_period", grains=["month", "quarter", "fiscal_quarter"])],
        result=[{"name": "customer_id", "ref": "pd.ship_to.customer_id"}],
        caveats=["Excludes internal accounts."]),
     [("may2026", {"period": "2026-05"}, None)]),

    (dict(
        name="running_net_sales_fiscal_year", question="What is the running total of net sales through the fiscal year?",
        paraphrases=["Cumulative net sales by month this fiscal year"],
        description="Net sales per month and the running total from the start of the fiscal year.",
        sql=sql(f"""SELECT strftime('%Y-%m', l.order_date) AS month, SUM(l.net_amount_usd) AS net_sales,
                    SUM(SUM(l.net_amount_usd)) OVER (ORDER BY strftime('%Y-%m', l.order_date)) AS running_net_sales
                    FROM fct_order_line l
                    WHERE l.order_date BETWEEN :fy_start AND :fy_end GROUP BY 1 ORDER BY 1"""),
        parameters=[{"name": "fy", "label": "fiscal year", "type": "period", "default": "fytd", "grains": ["fiscal_year", "to_date"]}],
        result=[{"name": "month", "meaning": "calendar month", "grain": "month"}, {"name": "net_sales", "ref": "pd.order_lines.net_sales"},
                {"name": "running_net_sales", "meaning": "net sales from the start of the period through the month",
                 "unit": "USD", "adds_up": "no"}]),
     [("fy2025", {"fy": "FY2025"}, None)]),

    (dict(
        name="net_sales_by_rep_allocated", question="What were net sales by sales rep, allocated?",
        paraphrases=["Net sales per rep, split so totals add up"],
        semantic_query={"measures": [ref("pd.order_lines.net_sales")], "group_by": [ref("pd.sales_reps.rep_name")],
                        "filters": [between("pd.order_lines.order_date", "period")], "bridge_mode": "allocate"},
        parameters=[PERIOD],
        decisions=[{"rule": "rep_credit_means", "candidate": "allocated"}]),
     [("2026q2", {"period": "2026-Q2"}, None)]),

    (dict(
        name="days_of_supply_as_of", question="How many days of supply do we have?",
        semantic_query={"measures": [ref("pd.days_of_supply")],
                        "filters": [{"predicate": {"kind": "comparison", "op": "lte", "left": ref("pd.inventory.snapshot_date"),
                                                   "right": prm("as_of")}}]},
        parameters=[{"name": "as_of", "type": "date", "default": "today"}]),
     [("end_fy2025", {"as_of": "2026-03-31"}, None)]),

    (dict(
        name="days_to_ship_by_carrier", question="How many days does it take from order to shipment, by carrier?",
        description="Average days from order date to ship date per carrier, for orders placed in a period. No governed measure exists for this.",
        sql=sql(f"""SELECT s.carrier, ROUND(AVG(julianday(s.ship_date) - julianday(o.order_date)), 2) AS days_to_ship
                    FROM fct_shipment s JOIN fct_order o ON o.order_id = s.order_id
                    WHERE o.order_date BETWEEN :period_start AND :period_end AND {{{{filter:carrier:s.carrier}}}}
                    GROUP BY s.carrier ORDER BY s.carrier"""),
        parameters=[PERIOD, {"name": "carrier", "type": "member", "binds": "pd.shipments.carrier", "default": "all", "multiple": True}],
        result=[{"name": "carrier", "ref": "pd.shipments.carrier"},
                {"name": "days_to_ship", "meaning": "average days from order date to ship date", "unit": "day", "adds_up": "no"}]),
     [("fy2025", {"period": "FY2025"}, None), ("fy2025_two", {"period": "FY2025", "carrier": ["ACME", "BOLT"]}, None)]),

    (dict(
        name="customer_contacts", question="Who are the contacts for our customers?",
        paraphrases=["Customer contact list", "Customer emails"],
        description="External ship-to customers with segment and contact email.",
        sql=sql(f"""SELECT c.customer_id, c.customer_name, c.segment, c.contact_email
                    FROM dim_customer c WHERE c.is_internal = 0 AND {{{{filter:region:c.region}}}} ORDER BY c.customer_id"""),
        parameters=[{"name": "region", "type": "member", "binds": "pd.ship_to.region", "default": "all", "multiple": True}],
        result=[{"name": "customer_id", "ref": "pd.ship_to.customer_id"}, {"name": "customer_name", "ref": "pd.ship_to.customer_name"},
                {"name": "segment", "ref": "pd.ship_to.segment"}, {"name": "contact_email", "ref": "pd.ship_to.contact_email"}]),
     [("west_analyst", {"region": ["WEST"]}, "sales_analyst"), ("west_privacy", {"region": ["WEST"]}, "privacy_officer")]),

    (dict(
        name="orders_per_day", question="How many orders did we get each day, including days with none?",
        description="Orders per calendar day over a short period, with a row for every day.",
        steps=[step("days", "one row per day of the period",
                    "SELECT :period_start AS day UNION ALL SELECT date(day, '+1 day') FROM days WHERE day < :period_end",
                    recursive=True),
               step("final", "count orders on each day, zero when none",
                    f"""SELECT d.day, COUNT(o.order_id) AS orders FROM days d LEFT JOIN
                        fct_order o ON o.order_date = d.day GROUP BY d.day ORDER BY d.day""")],
        parameters=[dict(PERIOD, default="last_full_week", grains=["week", "day", "span", "month"])],
        result=[{"name": "day", "meaning": "calendar day", "grain": "day"}, {"name": "orders", "ref": "pd.order_lines.order_count"}]),
     [("week", {"period": "2026-06-22..2026-06-28"}, None)]),

    (dict(
        name="net_sales_share_by_region", question="What share of net sales did each region bring in?",
        description="Governed net sales per ship-to region, then each region's share of the total the caller may see.",
        steps=[{"name": "regional", "purpose": "governed net sales per ship-to region",
                "semantic_query": {"measures": [ref("pd.order_lines.net_sales")], "group_by": [ref("pd.ship_to.region")],
                                   "filters": [between("pd.order_lines.order_date", "period")]}},
               step("final", "each region's share of the total",
                    "SELECT region, net_sales, ROUND(net_sales / SUM(net_sales) OVER (), 4) AS share FROM regional ORDER BY region")],
        parameters=[PERIOD],
        result=[{"name": "region", "ref": "pd.ship_to.region"}, {"name": "net_sales", "ref": "pd.order_lines.net_sales"},
                {"name": "share", "meaning": "share of the net sales the caller may see", "unit": "ratio", "adds_up": "no"}]),
     [("fy2025", {"period": "FY2025"}, None)]),

    # ---- the caller picks the grouping: a dimension offered, or a time grain
    (dict(
        name="net_sales_by_chosen_grouping", question="What were net sales by channel, bill-to region, month or quarter?",
        paraphrases=["Net sales by channel", "Net sales by bill-to region", "Net sales by quarter"],
        semantic_query={"measures": [ref("pd.order_lines.net_sales")], "group_by": [],
                        "filters": [between("pd.order_lines.order_date", "period")]},
        parameters=[PERIOD, {"name": "by", "type": "grouping",
                             "choices": ["pd.bill_to.region", "pd.order_lines.channel"],
                             "grains": ["month", "quarter"]}],
        not_for=[{"phrase": "cumulative", "reason": "this gives each group on its own", "instead": "running_net_sales_fiscal_year"},
                 {"phrase": "running total", "reason": "this gives each group on its own", "instead": "running_net_sales_fiscal_year"}]),
     [("fy2025_channel", {"period": "FY2025", "by": "order_lines.channel"}, None),
      ("fy2025_quarter", {"period": "FY2025", "by": "quarter"}, None),
      ("fy2025_bill_to_rep", {"period": "FY2025", "by": "bill_to.region"}, "rep_east")]),

    # ---- small groups hidden
    (dict(
        name="customers_by_region_and_segment",
        question="How many customers bought in each region and segment in a month, and for how much?",
        sql=sql(f"""SELECT c.region, c.segment, COUNT(DISTINCT l.ship_to_customer_key) AS customers,
                    SUM(l.net_amount_usd) AS net_sales FROM fct_order_line l {JOIN_SHIP_TO}
                    WHERE l.order_date BETWEEN :period_start AND :period_end
                    GROUP BY c.region, c.segment ORDER BY c.region, c.segment"""),
        parameters=[dict(PERIOD, grains=["month"])],
        result=[{"name": "region", "ref": "pd.ship_to.region"}, {"name": "segment", "ref": "pd.ship_to.segment"},
                {"name": "customers", "meaning": "ship-to customers with an order in the period", "unit": "customer",
                 "adds_up": "no"},
                {"name": "net_sales", "ref": "pd.order_lines.net_sales"}],
        small_counts={"column": "customers", "minimum": 4}),
     [("feb_2026", {"period": "2026-02"}, None), ("feb_2026_rep", {"period": "2026-02"}, "rep_east"),
      ("may_2026", {"period": "2026-05"}, None)]),

    # ---- an answer in several parts
    (dict(
        name="sales_overview", question="Give me a sales overview: net sales by region, the top products and the total.",
        steps=[step("by_region", "net sales per ship-to region", reuse="net_sales_by_region", part=True,
                    bindings=[{"parameter": "period", "from_parameter": "period"}]),
               step("top_products", "the three products with the most net sales",
                    """SELECT product_id, SUM(net_amount_usd) AS net_sales FROM fct_order_line
                       WHERE order_date BETWEEN :period_start AND :period_end
                       GROUP BY product_id ORDER BY net_sales DESC, product_id LIMIT 3""",
                    part=True, result=[{"name": "product_id", "meaning": "product code"},
                                       {"name": "net_sales", "ref": "pd.order_lines.net_sales"}]),
               step("total", "total net sales",
                    "SELECT SUM(net_amount_usd) AS net_sales FROM fct_order_line WHERE order_date BETWEEN :period_start AND :period_end")],
        parameters=[PERIOD],
        result=[{"name": "net_sales", "ref": "pd.order_lines.net_sales"}]),
     [("fy2025", {"period": "FY2025"}, None), ("fy2025_products", {"period": "FY2025"}, None, "top_products")]),

    # ---- columns that come from the data
    (dict(
        name="net_sales_region_by_channel", question="What were net sales for each region, with a column per channel?",
        sql=sql(f"""SELECT c.region, l.channel, SUM(l.net_amount_usd) AS net_sales FROM fct_order_line l {JOIN_SHIP_TO}
                    WHERE l.order_date BETWEEN :period_start AND :period_end
                    GROUP BY c.region, l.channel ORDER BY c.region, l.channel"""),
        parameters=[PERIOD],
        result=[{"name": "region", "ref": "pd.ship_to.region"}, {"name": "channel", "ref": "pd.order_lines.channel"},
                {"name": "net_sales", "ref": "pd.order_lines.net_sales"}],
        pivot={"column": "channel", "value": "net_sales", "max_columns": 6}),
     [("fy2025", {"period": "FY2025"}, None)]),
]


def _stewardship(status: str, replaced_by: str | None = None) -> dict:
    st = {"owner": "finance_lead", "lifecycle": {"status": status},
          "authorship": {"definition_origin": "ai_drafted",
                         "drafted_by": {"actor_type": "ai_agent", "principal": "studio_ai", "model_id": "claude"},
                         "drafted_at": "2026-12-17T08:00:00+00:00",
                         # AI-drafted and certified: the format requires a human approval
                         "approvals": [{"by": {"principal": "finance_lead"}, "at": SIGNED_AT}]}}
    if replaced_by:
        st["lifecycle"]["deprecation"] = {"replaced_by": replaced_by, "reason": "Grouped by bill-to region; the question means ship-to."}
    return st


def _lean(full, lean):
    """``lean`` (a dump without defaults) with the ``kind`` labels of ``full``
    put back: a value stored at its default is left out, a label stays."""
    if isinstance(full, dict) and isinstance(lean, dict):
        out = {k: _lean(full[k], v) for k, v in lean.items()}
        return {"kind": full["kind"], **out} if "kind" in full else out
    if isinstance(full, list) and isinstance(lean, list) and len(full) == len(lean):
        return [_lean(f, x) for f, x in zip(full, lean)]
    return lean


def _compact(model):
    """The model as stored: no defaults, no empty lists, kind labels kept."""
    return _lean(model.model_dump(mode="json", exclude_none=True),
                 model.model_dump(mode="json", exclude_none=True, exclude_defaults=True))


def _round(v):
    return round(v, 6) if isinstance(v, float) else v


def add(doc_dict: dict) -> list[dict]:
    """Draft, hash, sign; append to doc_dict and return the VQ dicts. Runs
    each VQ for its test cases and writes them to vq_tests.yaml."""
    from canonical_model import load_document, Catalog
    from canonical_model.knowledge import VerifiedQuery
    import gen_full
    import yaml
    from vq_runtime import VQRuntime

    base = load_document(yaml.safe_dump({k: v for k, v in doc_dict.items() if k != "verified_queries"}, sort_keys=False))
    cat = Catalog(base)
    conn = gen_full.build()
    built: dict[str, VerifiedQuery] = {}
    rt = VQRuntime(base, cat, conn, as_of=NOW, vqs=built)
    out, tests = [], []
    for spec, cases_spec in VQS:
        spec = copy.deepcopy(spec)
        status = spec.pop("_status", "certified")
        replaced_by = spec.pop("_replaced_by", None)
        draft = VerifiedQuery(**spec)
        built[draft.name] = draft
        for gname, binds, who, *part in cases_spec:
            o = rt.run(draft, binds, who, check_servable=False)
            if o.kind != "rows":
                raise RuntimeError(f"{draft.name}/{gname}: {o.kind} {o.notes}")
            rows = [[_round(v) for v in r] for r in (o.parts[part[0]][1] if part else o.rows)]
            case = {"query": draft.name, "name": gname, "now": NOW.isoformat(), **({"part": part[0]} if part else {}),
                    "bindings": [{"parameter": k, "value": v} for k, v in binds.items()]}
            if who:
                case["principal"] = who
            case.update({"rows": rows} if len(rows) <= 12 else {"row_count": len(rows)})
            tests.append(case)
        verification = {"verified_by": {"principal": "finance_lead", "display_name": "Synthetic finance lead"},
                        "verified_at": SIGNED_AT, "method": "recomputed",
                        "note": "Synthetic sign-off for the test instance: results recomputed on the synthetic data (tests in vq_tests.yaml).",
                        "content_hash": draft.content_hash(), "definitions_hash": rt.definitions_hash(draft)}
        final = VerifiedQuery(**spec, verification=verification, stewardship=_stewardship(status, replaced_by))
        built[final.name] = final
        out.append(_compact(final))
    doc_dict["verified_queries"] = out
    from canonical_model.verified import VQTestSuite
    suite = VQTestSuite(cases=tests)
    problems = suite.problems(built)
    if problems:
        raise RuntimeError("; ".join(problems))
    (pathlib.Path(__file__).resolve().parent / "vq_tests.yaml").write_text(
        "# Test fixtures for the verified queries: expected rows at a fixed date.\n"
        "# Used only by test_vq.py; never part of a VQ, its card or the graph.\n"
        + yaml.safe_dump(_compact(suite), sort_keys=False, width=120))
    return out


if __name__ == "__main__":
    import build_instance as B
    vqs = add(B.doc)
    for v in vqs:
        print(v["name"], v.get("stewardship", {}).get("lifecycle", {}).get("status"))
