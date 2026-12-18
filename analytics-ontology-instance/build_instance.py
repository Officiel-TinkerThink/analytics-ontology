"""Builds pharma_full.yaml: the full, explicit instance of the v4 canonical
model for the synthetic pharmaceutical distributor used in the e2e test.

Goal: nothing an answering agent needs is left to a guess. Every table and
column is described and typed (with units), every key is declared, every
column is reachable from a semantic member, every business word is a glossary
term bound to the object it means, every known ambiguity has a rule, every
physical copy says which stored column holds which canonical member (column
level lineage), and every access rule names the models it guards.

Value lists and row counts are read from the synthetic data itself, so they
are facts, not hand-typed guesses. The v4 classes are unchanged; where an
idea could not be said with them it is logged in GAPS (printed at the end)."""
from __future__ import annotations

import sys
from pathlib import Path

import yaml

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from gen_full import build  # noqa: E402

conn = build()
T = "warehouse.dw.mart."
USD = {"kind": "currency_unit", "code": "USD", "minor_units": 2}
LOCAL = {"kind": "currency_unit", "code_from_column": "currency_code", "minor_units": 2}
USD_M = "USD"   # a measure's unit is a plain string in v4 (a column's is a typed unit): logged as a gap
UNITS = {"kind": "physical_unit", "code": "{unit}", "quantity_kind": "count", "label": "units"}
GAPS: list[str] = [
    "UNIT-TYPES: a column's unit is a typed UnitOfMeasure (currency, UCUM) but a measure's unit is a plain string; the two cannot be compared mechanically.",
    "FACADE-RLS-PATH: a row filter on a dimension model (ship-to region) is not applied to facts that reach it through a join; "
    "writing the same rule on the fact with a semantic_ref to the joined member validates, but the facade then renders it as FALSE "
    "(deny all). The graph agent applies it by walking default joins from the fact to the policy's model.",
    "GLOSSARY-PHYSICAL: a glossary term cannot bind to a physical column; order frequency exists only as a column of certified "
    "gold tables, so the term is reached through the fallback ranking and the column lineage edges instead.",
    "BRIDGE-MODE: allocate vs full credit through a weighted bridge is a query option; a glossary term cannot bind to a relationship or to a mode, only to a member (bound to rep_name with a note).",
]


def distinct(table, column):
    return [r[0] for r in conn.execute(f"select distinct {column} from {table} where {column} is not null order by 1")]


def count(table):
    return conn.execute(f"select count(*) from {table}").fetchone()[0]


def c(name, dtype, desc, *, nullable=True, unit=None, synonyms=()):
    out = {"name": name, "data_type": dtype, "nullable": nullable, "description": desc}
    if unit:
        out["unit"] = unit
    if synonyms:
        out["synonyms"] = list(synonyms)
    return out


def pk(table, *cols):
    return {"name": f"pk_{table}", "key_kind": "primary", "columns": list(cols), "enforced": False, "rely": True}


def fk(name, cols, ref_table, ref_cols):
    return {"name": name, "key_kind": "foreign", "columns": list(cols), "referenced_relation": T + ref_table,
            "referenced_columns": list(ref_cols), "enforced": False, "rely": True}


def table(name, desc, columns, keys=(), synonyms=()):
    out = {"kind": "table", "name": name, "description": desc, "columns": columns, "keys": list(keys),
           "row_count_estimate": count(name)}
    if synonyms:
        out["synonyms"] = list(synonyms)
    return out


def enum(values, labels=None):
    return {"kind": "enum_domain", "is_complete": True,
            "values": [{"value": v, **({"label": labels[v]} if labels and v in labels else {})} for v in values]}


def cref(col):
    return {"kind": "column_ref", "column": col}


def sref(target):
    return {"kind": "semantic_ref", "target": target}


def lit(v):
    return {"kind": "literal", "value": v}


def eq(left, right):
    return {"kind": "comparison", "op": "eq", "left": left, "right": right}


def dim(name, col, desc, *, dtype=None, domain=None, synonyms=(), label=None, dimension_type=None, samples=None, **kw):
    out = {"kind": "dimension", "name": name, "description": desc, "expression": cref(col)}
    if label:
        out["label"] = label
    if dtype:
        out["data_type"] = dtype
    if domain:
        out["value_domain"] = domain
    if synonyms:
        out["synonyms"] = list(synonyms)
    if dimension_type:
        out["dimension_type"] = dimension_type
    if samples:
        out["samples"] = [{"value": s} for s in samples]
    out.update(kw)
    return out


def ent(name, col, etype, desc, **kw):
    return {"kind": "entity", "name": name, "entity_type": etype, "description": desc, "expression": cref(col), **kw}


def tdim(name, col, desc, **kw):
    return {"kind": "time_dimension", "name": name, "description": desc, "expression": cref(col), "min_grain": "day",
            "calendar": "pd.fiscal", **kw}


def base(name, label, desc, fn, col, unit, *, distinct_=False, synonyms=(), **kw):
    out = {"kind": "base_measure", "name": name, "label": label, "description": desc, "function": fn,
           "value": cref(col), "unit": unit}
    if distinct_:
        out["distinct"] = True
    if synonyms:
        out["synonyms"] = list(synonyms)
    out.update(kw)
    return out


def keypair(a, b):
    return {"from_key": sref(a), "to_key": sref(b)}


# ---------------------------------------------------------------------------
# 1. Physical layer: every table, every column, every key

REG = distinct("dim_customer", "region")
SEG = distinct("dim_customer", "segment")
CHN = distinct("fct_order_line", "channel")
CUR = distinct("fct_order_line", "currency_code")
CAT = distinct("dim_product", "category")
CAR = distinct("fct_shipment", "carrier")

relations = [
    table("dim_date", "Calendar spine: one row per day from 2025-01-01 to 2026-12-31, with the calendar month, the Monday "
          "week, and the company's fiscal year and quarter (fiscal years start on 1 April and are named by the calendar "
          "year they start in: FY2025 runs 2025-04-01 to 2026-03-31).", [
        c("date_day", "date", "The day. Primary key.", nullable=False),
        c("month_start", "date", "First day of the calendar month the day falls in."),
        c("month_label", "string", "Calendar month as people write it, e.g. 'May 2026'."),
        c("week_start", "date", "Monday that starts the week the day falls in (weeks run Monday to Sunday)."),
        c("fiscal_year", "int32", "Fiscal year number: the calendar year the fiscal year starts in (2025 for 2025-04-01 to 2026-03-31)."),
        c("fiscal_year_label", "string", "Fiscal year name: 'FY' and the fiscal year number, e.g. 'FY2025'."),
        c("fiscal_year_start", "date", "First day of the fiscal year (always 1 April)."),
        c("fiscal_quarter", "int32", "Fiscal quarter number 1 to 4 (Q1 is April to June)."),
        c("fiscal_quarter_label", "string", "Fiscal quarter name, e.g. 'FY2026 Q1' for April to June 2026."),
        c("fiscal_quarter_start", "date", "First day of the fiscal quarter."),
        c("is_month_end", "boolean", "True on the last day of a calendar month (the day month-end balances are read)."),
    ], [pk("dim_date", "date_day")], synonyms=["calendar", "date dimension"]),
    table("dim_customer", "One row per customer account (hospital, pharmacy or clinic). The same account can receive goods "
          "(ship-to role) and pay invoices (bill-to role); facts name both roles separately.", [
        c("customer_key", "int64", "Surrogate key of the customer account. Primary key.", nullable=False),
        c("customer_id", "string", "Business identifier of the account, e.g. 'C007'. Natural key."),
        c("customer_name", "string", "Display name of the account."),
        c("region", "string", f"Sales region the account belongs to. One of {', '.join(REG)}.", synonyms=["sales region", "territory"]),
        c("segment", "string", f"Kind of account. One of {', '.join(SEG)}.", synonyms=["customer type"]),
        c("is_internal", "boolean", "True for the company's own internal accounts (3 accounts); they are excluded from active customers; buying customers and every sales total include them."),
        c("contact_email", "string", "Buyer contact email. Personal data: masked to its domain for everyone except the privacy office."),
    ], [pk("dim_customer", "customer_key")], synonyms=["customers", "accounts"]),
    table("dim_product", "Product history, slowly changing (type 2): one row per product per version. Four products "
          "(P03, P06, P09 and P12) changed category on 2025-10-01, so they have two versions. product_key identifies a version; product_id "
          "identifies the product.", [
        c("product_key", "int64", "Surrogate key of one product version. Primary key. Order lines store the version valid on the order date.", nullable=False),
        c("product_id", "string", "Business identifier of the product, e.g. 'P03'. Same for every version."),
        c("product_name", "string", "Display name of the product."),
        c("category", "string", f"Therapeutic category of this version. One of {', '.join(CAT)}."),
        c("valid_from", "date", "First day this version was valid."),
        c("valid_to", "date", "Last day this version was valid; 9999-12-31 for the current version."),
        c("is_current", "boolean", "True for the version valid today (one per product)."),
    ], [pk("dim_product", "product_key")], synonyms=["products"]),
    table("dim_sales_rep", "One row per sales representative.", [
        c("sales_rep_key", "int64", "Surrogate key of the sales rep. Primary key.", nullable=False),
        c("rep_name", "string", "Display name of the sales rep, e.g. 'Rep 3'."),
    ], [pk("dim_sales_rep", "sales_rep_key")], synonyms=["reps", "sales representatives"]),
    table("bridge_customer_rep", "Which sales reps serve which customer account, with each rep's share of the account's "
          "sales. Shares for one account add up to 1 (half the accounts have one rep at 1.0, the others two reps at 0.6 and 0.4).", [
        c("customer_key", "int64", "The customer account (ship-to). Part of the primary key.", nullable=False),
        c("sales_rep_key", "int64", "The sales rep. Part of the primary key.", nullable=False),
        c("weight", "decimal(5,4)", "The rep's share of the account's sales, between 0 and 1; shares per account sum to 1."),
    ], [pk("bridge_customer_rep", "customer_key", "sales_rep_key"),
        fk("fk_bridge_customer", ["customer_key"], "dim_customer", ["customer_key"]),
        fk("fk_bridge_rep", ["sales_rep_key"], "dim_sales_rep", ["sales_rep_key"])]),
    table("fct_order", "One row per order (the header).", [
        c("order_id", "int64", "Order number. Primary key.", nullable=False),
        c("order_date", "date", "Day the order was placed."),
        c("ship_to_customer_key", "int64", "Account the goods go to."),
        c("bill_to_customer_key", "int64", "Account that pays the invoice."),
    ], [pk("fct_order", "order_id"),
        fk("fk_order_ship_to", ["ship_to_customer_key"], "dim_customer", ["customer_key"]),
        fk("fk_order_bill_to", ["bill_to_customer_key"], "dim_customer", ["customer_key"])], synonyms=["orders"]),
    table("fct_order_line", "One row per order line: the canonical sales fact. Amounts are converted to US dollars at the "
          "month's rate (columns ending _usd); net_amount_local keeps the order's own currency.", [
        c("order_line_id", "int64", "Order line number. Primary key.", nullable=False),
        c("order_id", "int64", "The order this line belongs to."),
        c("order_date", "date", "Day the order was placed. The date sales are reported on."),
        c("product_key", "int64", "Product version valid on the order date (for category as recorded at the time of sale)."),
        c("product_id", "string", "Product (any version; join to the current version for today's category)."),
        c("ship_to_customer_key", "int64", "Account the goods go to (ship-to role)."),
        c("bill_to_customer_key", "int64", "Account that pays (bill-to role)."),
        c("channel", "string", f"Sales channel. One of {', '.join(CHN)}."),
        c("currency_code", "string", f"ISO currency of the order. One of {', '.join(CUR)}."),
        c("qty_ordered", "int64", "Units ordered on the line.", unit=UNITS),
        c("qty_shipped", "int64", "Units shipped against the line (can be less than ordered).", unit=UNITS),
        c("gross_amount_usd", "decimal(18,2)", "Line value at list price before discounts, in USD.", unit=USD),
        c("discount_amount_usd", "decimal(18,2)", "Invoice discount on the line, in USD.", unit=USD),
        c("net_amount_usd", "decimal(18,2)", "Gross amount minus discount, in USD. The basis of net sales (revenue).", unit=USD),
        c("net_amount_local", "decimal(18,2)", "Net amount in the order's own currency (see currency_code). Never add across currencies.", unit=LOCAL),
    ], [pk("fct_order_line", "order_line_id"),
        fk("fk_line_order", ["order_id"], "fct_order", ["order_id"]),
        fk("fk_line_product_version", ["product_key"], "dim_product", ["product_key"]),
        fk("fk_line_ship_to", ["ship_to_customer_key"], "dim_customer", ["customer_key"]),
        fk("fk_line_bill_to", ["bill_to_customer_key"], "dim_customer", ["customer_key"]),
        fk("fk_line_date", ["order_date"], "dim_date", ["date_day"])], synonyms=["order lines", "sales lines"]),
    table("fct_shipment", "One row per shipment. An order usually ships once but about a quarter ship in two parts, so "
          "joining shipments to order lines repeats the lines (fan-out).", [
        c("shipment_id", "int64", "Shipment number. Primary key.", nullable=False),
        c("order_id", "int64", "The order shipped."),
        c("ship_date", "date", "Day the shipment left (0 to 3 days after the order)."),
        c("carrier", "string", f"Carrier that moved the shipment. One of {', '.join(CAR)}; every shipment of an order uses the same carrier."),
        c("shipping_cost_usd", "decimal(18,2)", "Freight cost of the shipment, in USD.", unit=USD),
    ], [pk("fct_shipment", "shipment_id"), fk("fk_shipment_order", ["order_id"], "fct_order", ["order_id"])], synonyms=["shipments", "deliveries"]),
    {"kind": "view", "name": "v_order_carrier", "description": "One row per order: the carrier that moved it. Every shipment "
     "of an order uses the same carrier, so this is a property of the order, and order lines join to it without fan-out.",
     "definition_sql": "select distinct order_id, carrier from fct_shipment",
     "columns": [c("order_id", "int64", "The order. Unique in this view.", nullable=False),
                 c("carrier", "string", f"Carrier of the order. One of {', '.join(CAR)}.")],
     "keys": [pk("v_order_carrier", "order_id"), fk("fk_order_carrier_order", ["order_id"], "fct_order", ["order_id"])]},
    table("fct_return", "One row per customer return against an order line.", [
        c("return_id", "int64", "Return number. Primary key.", nullable=False),
        c("order_line_id", "int64", "The order line returned against."),
        c("return_date", "date", "Day the return was booked."),
        c("return_amount_usd", "decimal(18,2)", "Value credited back, in USD.", unit=USD),
    ], [pk("fct_return", "return_id"), fk("fk_return_line", ["order_line_id"], "fct_order_line", ["order_line_id"])], synonyms=["returns"]),
    table("fct_inventory_daily", "Daily stock snapshot: one row per product per day with units on hand at the end of the "
          "day. Semi-additive: add across products, never across days.", [
        c("snapshot_date", "date", "Day of the snapshot (stock at the end of that day). Part of the primary key.", nullable=False),
        c("product_id", "string", "Product. Part of the primary key.", nullable=False),
        c("on_hand_units", "int64", "Units in stock at the end of the day.", unit=UNITS),
    ], [pk("fct_inventory_daily", "snapshot_date", "product_id"),
        fk("fk_inventory_date", ["snapshot_date"], "dim_date", ["date_day"])], synonyms=["stock", "inventory"]),
    table("agg_net_sales_monthly", "Physical copy for speed: net sales and units by calendar month and channel, built "
          "daily from fct_order_line. Not a definition: every column is a canonical member, see the lineage edges.", [
        c("order_month", "date", "Calendar month (first day) of order_date. Holds pd.order_lines.order_date at month grain."),
        c("channel", "string", "Holds pd.order_lines.channel."),
        c("net_sales_usd", "decimal(18,2)", "Holds pd.order_lines.net_sales for the month and channel.", unit=USD),
        c("qty_ordered", "int64", "Holds pd.order_lines.units_ordered for the month and channel.", unit=UNITS),
        c("qty_shipped", "int64", "Holds pd.order_lines.units_shipped for the month and channel.", unit=UNITS),
    ], [pk("agg_net_sales_monthly", "order_month", "channel")]),
    table("gold_customer_monthly_activity", "Certified: one row per ship-to customer per calendar month with order "
          "frequency (distinct orders) and net sales.", [
        c("customer_key", "int64", "Ship-to customer account.", nullable=False),
        c("activity_month", "date", "Calendar month (first day).", nullable=False),
        c("order_frequency", "int64", "Distinct orders the customer placed in the month."),
        c("net_sales_usd", "decimal(18,2)", "Net sales to the customer in the month, USD.", unit=USD),
    ], [pk("gold_customer_monthly_activity", "customer_key", "activity_month"),
        fk("fk_gcma_customer", ["customer_key"], "dim_customer", ["customer_key"])]),
    table("gold_region_monthly", "Certified: one row per region per calendar month with order frequency and net sales "
          "(region of the ship-to customer).", [
        c("region", "string", "Ship-to region.", nullable=False),
        c("activity_month", "date", "Calendar month (first day).", nullable=False),
        c("order_frequency", "int64", "Distinct orders placed by the region's customers in the month."),
        c("net_sales_usd", "decimal(18,2)", "Net sales to the region in the month, USD.", unit=USD),
    ], [pk("gold_region_monthly", "region", "activity_month")]),
    table("legacy_customer_activity", "Deprecated. Old extract that counted shipments as orders, so split shipments "
          "count twice. Use gold_customer_monthly_activity.", [
        c("customer_key", "int64", "Ship-to customer account."),
        c("activity_month", "date", "Calendar month (first day)."),
        c("order_frequency", "int64", "Shipments in the month (NOT distinct orders: double counts split orders)."),
    ], [pk("legacy_customer_activity", "customer_key", "activity_month"), fk("fk_legacy_customer", ["customer_key"], "dim_customer", ["customer_key"])]),
]

# ---------------------------------------------------------------------------
# 2. Semantic layer: every column reachable from a member

LBL = {"EAST": "East", "WEST": "West", "NORTH": "North", "SOUTH": "South"}
order_lines_fields = [
    ent("order_line", "order_line_id", "primary", "One order line."),
    ent("order", "order_id", "foreign", "The order the line belongs to."),
    ent("ship_to_customer", "ship_to_customer_key", "foreign", "Account the goods go to."),
    ent("bill_to_customer", "bill_to_customer_key", "foreign", "Account that pays."),
    ent("product_version", "product_key", "foreign", "Product version valid on the order date."),
    ent("product", "product_id", "foreign", "The product, any version."),
    ent("order_day", "order_date", "foreign", "The order date as a key into the calendar.", groupable=False),
    tdim("order_date", "order_date", "Day the order was placed. Sales, units, fill rate and customer counts are reported on this date.",
         synonyms=["order day", "sales date", "booking date"]),
    dim("channel", "channel", "Sales channel of the line.", domain=enum(CHN), synonyms=["sales channel"]),
    dim("currency_code", "currency_code", "ISO currency the order was placed in.", domain=enum(CUR), synonyms=["currency", "order currency"]),
]
order_lines_measures = [
    base("gross_sales", "Gross sales", "Line value at list price before discounts, in USD.", "sum", "gross_amount_usd", USD_M,
         synonyms=["gross revenue", "list value"], agg_time_dimension="pd.order_lines.order_date"),
    base("discount_amount", "Discount", "Invoice discounts given, in USD.", "sum", "discount_amount_usd", USD_M,
         synonyms=["discounts"], agg_time_dimension="pd.order_lines.order_date"),
    base("net_sales", "Net sales", "Invoiced value after discounts, converted to USD at the monthly rate. Finance's revenue. "
         "Summed across currencies safely because it is in USD.", "sum", "net_amount_usd", USD_M,
         synonyms=["net revenue"], agg_time_dimension="pd.order_lines.order_date"),
    base("net_sales_local", "Net sales in local currency", "Net sales in each order's own currency; never summed across "
         "currencies, so always grouped by currency_code.", "sum", "net_amount_local", None,
         unit_field="pd.order_lines.currency_code", agg_time_dimension="pd.order_lines.order_date"),
    base("units_ordered", "Units ordered", "Units ordered.", "sum", "qty_ordered", "units", synonyms=["ordered quantity"],
         agg_time_dimension="pd.order_lines.order_date"),
    base("units_shipped", "Units shipped", "Units shipped against order lines, reported on the order date.", "sum",
         "qty_shipped", "units", synonyms=["shipped quantity"], agg_time_dimension="pd.order_lines.order_date"),
    base("order_count", "Order count", "Distinct orders.", "count", "order_id", "orders", distinct_=True,
         synonyms=["number of orders"], agg_time_dimension="pd.order_lines.order_date"),
    base("order_line_count", "Order line count", "Order lines.", "count", "order_line_id", "lines",
         agg_time_dimension="pd.order_lines.order_date"),
    base("billed_customers", "Billed customers", "Distinct bill-to accounts invoiced for at least one order line in the "
         "period (internal accounts included).", "count", "bill_to_customer_key", "customers", distinct_=True,
         agg_time_dimension="pd.order_lines.order_date"),
    base("buying_customers", "Buying customers", "Distinct ship-to accounts with at least one order line in the period "
         "(internal accounts included; see active customers for the governed customer count).", "count",
         "ship_to_customer_key", "customers", distinct_=True, synonyms=["customers who bought", "purchasing customers"],
         agg_time_dimension="pd.order_lines.order_date"),
]
for m in order_lines_measures:
    if m["unit"] is None:
        del m["unit"]

customer_fields = lambda role: [  # noqa: E731
    ent("customer", "customer_key", "primary", f"The account in its {role} role."),
    ent("customer_id", "customer_id", "natural", "Business identifier of the account, e.g. C007.", groupable=True),
    dim("region", "region", f"Sales region of the {role} account.", domain=enum(REG, LBL), synonyms=[f"{role} region", "territory"],
        dimension_type="geographic"),
    dim("segment", "segment", f"Kind of {role} account.", domain=enum(SEG), synonyms=["customer type", "account type"]),
    dim("customer_name", "customer_name", f"Name of the {role} account, e.g. 'Customer 7'.", synonyms=["account name"],
        value_domain={"kind": "lookup_domain", "relation": T + "dim_customer", "value_column": "customer_name"}),
    dim("is_internal", "is_internal", "True for the company's own internal accounts.", dimension_type="boolean",
        domain=enum([True, False])),
    dim("contact_email", "contact_email", "Buyer contact email (personal data, masked).",
        value_domain={"kind": "pattern_domain", "pattern": "^[^@]+@[^@]+$"},
        stewardship={"classification": {"sensitivity": "restricted", "pii": ["contact"]}}),
]

models = [
    {"name": "order_lines", "label": "Order lines", "description": "Canonical sales model on the order-line fact; binds the fact table, never a rollup.",
     "source": {"kind": "relation_source", "relation": T + "fct_order_line"}, "primary_entity": "pd.order_lines.order_line",
     "default_time_dimension": "pd.order_lines.order_date", "fields": order_lines_fields, "measures": order_lines_measures},
    {"name": "orders", "label": "Orders", "description": "Order headers.", "source": {"kind": "relation_source", "relation": T + "fct_order"},
     "primary_entity": "pd.orders.order", "fields": [
        ent("order", "order_id", "primary", "One order."),
        ent("ship_to_customer", "ship_to_customer_key", "foreign", "Account the goods go to."),
        ent("bill_to_customer", "bill_to_customer_key", "foreign", "Account that pays."),
        tdim("order_date", "order_date", "Day the order was placed.")]},
    {"name": "shipments", "label": "Shipments", "description": "Shipments; an order may ship in parts.",
     "source": {"kind": "relation_source", "relation": T + "fct_shipment"}, "primary_entity": "pd.shipments.shipment",
     "default_time_dimension": "pd.shipments.ship_date", "fields": [
        ent("shipment", "shipment_id", "primary", "One shipment."),
        ent("order", "order_id", "foreign", "The order shipped."),
        tdim("ship_date", "ship_date", "Day the shipment left. Shipping cost is reported on this date.", synonyms=["shipping date", "dispatch date"]),
        dim("carrier", "carrier", "Carrier that moved the shipment; one carrier per order.", domain=enum(CAR), synonyms=["shipper", "logistics provider"])],
     "measures": [
        base("shipping_cost", "Shipping cost", "Freight cost, in USD, on the ship date.", "sum", "shipping_cost_usd", USD_M,
             synonyms=["freight cost", "freight"], agg_time_dimension="pd.shipments.ship_date"),
        base("shipment_count", "Shipment count", "Number of shipments.", "count", "shipment_id", "shipments",
             agg_time_dimension="pd.shipments.ship_date")]},
    {"name": "order_carriers", "label": "Order carrier", "description": "The carrier of each order (one per order). Use it to "
     "split order or order-line measures by carrier; shipment measures use the shipment's own carrier.",
     "source": {"kind": "relation_source", "relation": T + "v_order_carrier"}, "primary_entity": "pd.order_carriers.order",
     "fields": [ent("order", "order_id", "primary", "One order."),
                dim("carrier", "carrier", "Carrier of the order.", domain=enum(CAR), label="Order carrier")]},
    {"name": "returns", "label": "Returns", "description": "Customer returns against order lines.",
     "source": {"kind": "relation_source", "relation": T + "fct_return"}, "primary_entity": "pd.returns.return",
     "default_time_dimension": "pd.returns.return_date", "fields": [
        ent("return", "return_id", "primary", "One return."),
        ent("order_line", "order_line_id", "foreign", "The order line returned against."),
        tdim("return_date", "return_date", "Day the return was booked.")],
     "measures": [
        base("returns_value", "Returns value", "Value credited back to customers, in USD, on the return date.", "sum",
             "return_amount_usd", USD_M, synonyms=["returns", "credit notes"], agg_time_dimension="pd.returns.return_date"),
        base("return_count", "Return count", "Number of returns.", "count", "return_id", "returns",
             agg_time_dimension="pd.returns.return_date")]},
    {"name": "inventory", "label": "Inventory", "description": "Daily stock snapshot per product.",
     "source": {"kind": "relation_source", "relation": T + "fct_inventory_daily"},
     "default_time_dimension": "pd.inventory.snapshot_date", "fields": [
        ent("product", "product_id", "foreign", "The product in stock."),
        ent("snapshot_day", "snapshot_date", "foreign", "The snapshot date as a key into the calendar.", groupable=False),
        tdim("snapshot_date", "snapshot_date", "Day of the snapshot (stock at the end of the day).", synonyms=["stock date"])],
     "measures": [
        base("on_hand_units", "Units on hand", "Units in stock at the end of the period: the LAST snapshot day in the "
             "period, summed over products (month-end stock for a month).", "sum", "on_hand_units", "units",
             synonyms=["stock on hand", "inventory units", "closing stock"],
             non_additive={"dimension": "pd.inventory.snapshot_date", "choose": "last"}),
        base("avg_on_hand_units", "Average units on hand", "Average daily stock over the period: sum over products per "
             "day, then the average over days.", "sum", "on_hand_units", "units", synonyms=["average stock", "average daily stock"],
             non_additive={"dimension": "pd.inventory.snapshot_date", "choose": "average"})]},
    {"name": "ship_to", "label": "Ship-to customers", "description": "Customer accounts in the ship-to role (who receives goods). "
     "Default role for sales by customer or region.", "source": {"kind": "relation_source", "relation": T + "dim_customer"},
     "primary_entity": "pd.ship_to.customer", "fields": customer_fields("ship-to"),
     "segments": [
        {"name": "external_customers", "label": "External customers", "description": "Accounts that are not internal.",
         "predicate": eq(cref("is_internal"), lit(False))},
        {"name": "internal_customers", "label": "Internal accounts", "description": "The company's own accounts.",
         "predicate": eq(cref("is_internal"), lit(True))}]},
    {"name": "bill_to", "label": "Bill-to customers", "description": "Customer accounts in the bill-to role (who pays).",
     "source": {"kind": "relation_source", "relation": T + "dim_customer"}, "primary_entity": "pd.bill_to.customer",
     "fields": customer_fields("bill-to")},
    {"name": "product_versions", "label": "Product versions", "description": "Product history (type 2): the version valid on the order date. "
     "Use for category AS RECORDED AT THE TIME OF SALE.", "source": {"kind": "relation_source", "relation": T + "dim_product"},
     "primary_entity": "pd.product_versions.product_version", "fields": [
        ent("product_version", "product_key", "primary", "One product version."),
        ent("product", "product_id", "foreign", "The product."),
        dim("category", "category", "Category the product had when the version was valid (as recorded at the time of sale).",
            domain=enum(CAT), synonyms=["category at time of sale", "historical category"]),
        dim("product_name", "product_name", "Product name.", samples=["Product 1", "Product 12"]),
        {"kind": "time_dimension", "name": "valid_from", "validity_role": "valid_from", "expression": cref("valid_from"), "description": "Version valid from."},
        {"kind": "time_dimension", "name": "valid_to", "validity_role": "valid_to", "expression": cref("valid_to"), "description": "Version valid to."},
        dim("is_current", "is_current", "True for today's version.", dimension_type="boolean", domain=enum([True, False]))]},
    {"name": "products", "label": "Products", "description": "Current product attributes, one row per product. Use for "
     "TODAY'S category.", "source": {"kind": "relation_source", "relation": T + "dim_product"}, "primary_entity": "pd.products.product",
     "filters": [{"predicate": eq(cref("is_current"), lit(True))}],
     "fields": [
        ent("product", "product_id", "primary", "One product."),
        dim("category", "category", "Today's category of the product.", domain=enum(CAT), synonyms=["current category"]),
        dim("product_name", "product_name", "Product name.", synonyms=["product"], samples=["Product 1", "Product 12"])]},
    {"name": "sales_reps", "label": "Sales reps", "description": "Sales representatives.",
     "source": {"kind": "relation_source", "relation": T + "dim_sales_rep"}, "primary_entity": "pd.sales_reps.sales_rep",
     "fields": [ent("sales_rep", "sales_rep_key", "primary", "One sales rep."),
                dim("rep_name", "rep_name", "Name of the sales rep.", synonyms=["sales rep", "rep", "account manager"],
                    domain=enum(distinct("dim_sales_rep", "rep_name")))]},
    {"name": "customer_reps", "label": "Customer to rep assignment", "description": "Bridge: reps serving each account, with weights.",
     "source": {"kind": "relation_source", "relation": T + "bridge_customer_rep"}, "visibility": "internal",
     "fields": [ent("customer", "customer_key", "foreign", "The account."), ent("sales_rep", "sales_rep_key", "foreign", "The rep."),
                dim("weight", "weight", "Rep's share of the account's sales; shares per account sum to 1.", dimension_type="numeric")]},
    {"name": "dates", "label": "Calendar", "description": "The calendar spine with calendar months, Monday weeks and fiscal periods.",
     "source": {"kind": "relation_source", "relation": T + "dim_date"}, "primary_entity": "pd.dates.date",
     "fields": [
        ent("date", "date_day", "primary", "One day.", groupable=False),
        tdim("date_day", "date_day", "The day."),
        tdim("month_start", "month_start", "First day of the calendar month.", min_grain="month"),
        dim("month_label", "month_label", "Calendar month as written, e.g. 'May 2026'.",
            value_domain={"kind": "lookup_domain", "relation": T + "dim_date", "value_column": "month_label"}),
        tdim("week_start", "week_start", "Monday starting the week.", min_grain="week"),
        dim("fiscal_year", "fiscal_year", "Fiscal year number (start year).", dimension_type="numeric"),
        dim("fiscal_year_label", "fiscal_year_label", "Fiscal year name, e.g. FY2025 (1 Apr 2025 to 31 Mar 2026).",
            synonyms=["FY", "fiscal year"], value_domain={"kind": "lookup_domain", "relation": T + "dim_date", "value_column": "fiscal_year_label"}),
        tdim("fiscal_year_start", "fiscal_year_start", "First day of the fiscal year.", min_grain="month"),
        dim("fiscal_quarter", "fiscal_quarter", "Fiscal quarter number 1 to 4.", dimension_type="numeric"),
        dim("fiscal_quarter_label", "fiscal_quarter_label", "Fiscal quarter name, e.g. FY2026 Q1 (April to June 2026).",
            synonyms=["fiscal quarter", "FQ"], value_domain={"kind": "lookup_domain", "relation": T + "dim_date", "value_column": "fiscal_quarter_label"}),
        tdim("fiscal_quarter_start", "fiscal_quarter_start", "First day of the fiscal quarter.", min_grain="month"),
        dim("is_month_end", "is_month_end", "True on the last day of a calendar month.", dimension_type="boolean", domain=enum([True, False]),
            synonyms=["month end", "end of month"])]},
]

relationships = [
    {"name": "line_to_ship_to", "description": "Order line to the account the goods went to. Default customer role for sales.",
     "from_model": "pd.order_lines", "to_model": "pd.ship_to", "cardinality": "many_to_one", "role": "ship_to", "is_default": True,
     "keys": [keypair("pd.order_lines.ship_to_customer", "pd.ship_to.customer")]},
    {"name": "line_to_bill_to", "description": "Order line to the account that paid.", "from_model": "pd.order_lines",
     "to_model": "pd.bill_to", "cardinality": "many_to_one", "role": "bill_to",
     "keys": [keypair("pd.order_lines.bill_to_customer", "pd.bill_to.customer")]},
    {"name": "line_to_product_version", "description": "Order line to the product version valid on the order date (category at the time of sale).",
     "from_model": "pd.order_lines", "to_model": "pd.product_versions", "cardinality": "many_to_one",
     "keys": [keypair("pd.order_lines.product_version", "pd.product_versions.product_version")]},
    {"name": "line_to_product", "description": "Order line to the product's current attributes (today's category).",
     "from_model": "pd.order_lines", "to_model": "pd.products", "cardinality": "many_to_one",
     "keys": [keypair("pd.order_lines.product", "pd.products.product")]},
    {"name": "order_to_ship_to", "description": "Order header to the account the goods go to (one per order). The path "
     "shipments use to reach ship-to customers.", "from_model": "pd.orders", "to_model": "pd.ship_to", "cardinality": "many_to_one",
     "role": "ship_to", "is_default": True, "keys": [keypair("pd.orders.ship_to_customer", "pd.ship_to.customer")]},
    {"name": "order_to_bill_to", "description": "Order header to the account that pays (one per order).", "from_model": "pd.orders",
     "to_model": "pd.bill_to", "cardinality": "many_to_one", "role": "bill_to",
     "keys": [keypair("pd.orders.bill_to_customer", "pd.bill_to.customer")]},
    {"name": "line_to_order", "description": "Order line to its order header.", "from_model": "pd.order_lines", "to_model": "pd.orders",
     "cardinality": "many_to_one", "keys": [keypair("pd.order_lines.order", "pd.orders.order")]},
    {"name": "line_to_order_carrier", "description": "Order line to its order's carrier (one per order): no fan-out.",
     "from_model": "pd.order_lines", "to_model": "pd.order_carriers", "cardinality": "many_to_one",
     "keys": [keypair("pd.order_lines.order", "pd.order_carriers.order")]},
    {"name": "order_to_shipments", "description": "Order to its shipments (one or two): joining repeats order lines.",
     "from_model": "pd.orders", "to_model": "pd.shipments", "cardinality": "one_to_many",
     "keys": [keypair("pd.orders.order", "pd.shipments.order")]},
    {"name": "return_to_line", "description": "Return to the order line returned against.", "from_model": "pd.returns",
     "to_model": "pd.order_lines", "cardinality": "many_to_one", "keys": [keypair("pd.returns.order_line", "pd.order_lines.order_line")]},
    {"name": "inventory_to_product", "description": "Stock snapshot to the product's current attributes.", "from_model": "pd.inventory",
     "to_model": "pd.products", "cardinality": "many_to_one", "keys": [keypair("pd.inventory.product", "pd.products.product")]},
    {"name": "line_to_order_date", "description": "Order line to the calendar day of its order date (fiscal periods, weeks).",
     "from_model": "pd.order_lines", "to_model": "pd.dates", "cardinality": "many_to_one",
     "keys": [keypair("pd.order_lines.order_day", "pd.dates.date")]},
    {"name": "inventory_to_date", "description": "Stock snapshot to its calendar day (month ends).", "from_model": "pd.inventory",
     "to_model": "pd.dates", "cardinality": "many_to_one", "keys": [keypair("pd.inventory.snapshot_day", "pd.dates.date")]},
    {"name": "ship_to_reps", "description": "Accounts to the reps serving them, through the weighted bridge. Allocate by weight "
     "for credit that adds up; count each rep's accounts in full for credit without split.",
     "from_model": "pd.ship_to", "to_model": "pd.sales_reps", "cardinality": "many_to_many",
     "bridge": {"hops": [{"model": "pd.customer_reps",
                          "enter_keys": [keypair("pd.ship_to.customer", "pd.customer_reps.customer")],
                          "exit_keys": [keypair("pd.customer_reps.sales_rep", "pd.sales_reps.sales_rep")]}],
                "weight": cref("weight")}},
]

derived = [
    {"kind": "derived_measure", "name": "fill_rate", "label": "Fill rate", "unit": "ratio",
     "description": "Units shipped over units ordered: a ratio of the two sums, never an average of line ratios.",
     "synonyms": ["service level", "line fill rate"],
     "calculation": {"kind": "ratio", "numerator": {"measure": "pd.order_lines.units_shipped"}, "denominator": {"measure": "pd.order_lines.units_ordered"}}},
    {"kind": "derived_measure", "name": "net_sales_fytd", "label": "Net sales fiscal year to date", "unit": USD_M,
     "description": "Net sales from the first day of the fiscal year (1 April) up to and including the as-of date.",
     "synonyms": ["fytd net sales", "net sales ytd", "year to date net sales"],
     "calculation": {"kind": "cumulative", "input": {"measure": "pd.order_lines.net_sales"}, "grain_to_date": "pd.fiscal.fiscal_year"}},
    {"kind": "derived_measure", "name": "units_shipped_28d", "label": "Units shipped, trailing 28 days", "unit": "units",
     "description": "Units shipped in the 28 days ending on the as-of date (both ends included).",
     "calculation": {"kind": "cumulative", "input": {"measure": "pd.order_lines.units_shipped"}, "window": {"quantity": 28, "grain": "day"}}},
    {"kind": "derived_measure", "name": "days_of_supply", "label": "Days of supply", "unit": "days", "data_type": "float64",
     "description": "Units on hand on the as-of date divided by average daily units shipped over the trailing 28 days. "
     "A real number: the division is never integer division.", "synonyms": ["DOS", "stock cover", "days of cover"],
     "calculation": {"kind": "formula",
                     "inputs": [{"measure": "pd.inventory.on_hand_units", "alias": "on_hand"},
                                {"measure": "pd.measures.units_shipped_28d", "alias": "shipped_28d"}],
                     "expression": {"kind": "operator", "op": "div", "operands": [
                         {"kind": "alias_ref", "alias": "on_hand"},
                         {"kind": "operator", "op": "div", "operands": [{"kind": "alias_ref", "alias": "shipped_28d"}, lit(28.0)]}]}}},
    {"kind": "derived_measure", "name": "active_customers", "label": "Active customers", "unit": "customers",
     "description": "Distinct non-internal ship-to accounts with an order in the 90 days ending on the as-of date (both ends included).",
     "synonyms": ["active accounts"],
     "calculation": {"kind": "cumulative", "window": {"quantity": 90, "grain": "day"},
                     "input": {"measure": "pd.order_lines.buying_customers",
                               "filters": [{"predicate": eq(sref("pd.ship_to.is_internal"), lit(False))}]}}},
    {"kind": "derived_measure", "name": "average_order_value", "label": "Average order value", "unit": USD_M,
     "description": "Net sales divided by distinct orders.", "synonyms": ["AOV"],
     "calculation": {"kind": "ratio", "numerator": {"measure": "pd.order_lines.net_sales"}, "denominator": {"measure": "pd.order_lines.order_count"}}},
    {"kind": "derived_measure", "name": "discount_rate", "label": "Discount rate", "unit": "ratio",
     "description": "Discounts divided by gross sales.",
     "calculation": {"kind": "ratio", "numerator": {"measure": "pd.order_lines.discount_amount"}, "denominator": {"measure": "pd.order_lines.gross_sales"}}},
]

pre_aggs = [{
    "name": "net_sales_monthly_rollup", "description": "Monthly net sales and units by channel. A copy kept for speed, not a definition. "
    "Stored columns: order_month = order_date at month grain; channel = channel; net_sales_usd = net_sales; "
    "qty_ordered = units_ordered; qty_shipped = units_shipped (declared as column lineage edges).",
    "artifact_kind": "aggregate_table", "derived_from": "pd.order_lines.net_sales", "materialized_as": T + "agg_net_sales_monthly",
    "spec": {"grain": {"statement": "one row per calendar month and channel", "columns": ["order_month", "channel"], "time_grain": "month"},
             "dimensions": ["pd.order_lines.channel"], "time_dimension": "pd.order_lines.order_date", "time_grain": "month",
             "measures": ["pd.order_lines.net_sales", "pd.order_lines.units_ordered", "pd.order_lines.units_shipped"]},
    "refresh": {"strategy": "scheduled", "cron": "0 6 * * *"},
    "consistency": {"max_lag_behind_source": {"quantity": 6, "unit": "hour"}, "reconcile_by": ["pd.order_lines.order_date"], "tolerance": 0.0001},
}]


def le(src, tgt, kind, expr=None, via=None):
    out = {"kind": "lineage_edge", "source": src, "target": tgt, "transformation": kind, "origin": "declared"}
    if expr:
        out["expression"] = {"text": expr, "dialect": "sqlite"}
    if via:
        out["via"] = via
    return out


A, GC, GR, LG, OL = T + "agg_net_sales_monthly.", T + "gold_customer_monthly_activity.", T + "gold_region_monthly.", \
    T + "legacy_customer_activity.", T + "fct_order_line."
lineage = [
    le(OL + "order_date", A + "order_month", "expression", "strftime('%Y-%m-01', order_date)"),
    le(OL + "channel", A + "channel", "identity"),
    le(OL + "net_amount_usd", A + "net_sales_usd", "aggregation", "round(sum(net_amount_usd), 2)"),
    le(OL + "qty_ordered", A + "qty_ordered", "aggregation", "sum(qty_ordered)"),
    le(OL + "qty_shipped", A + "qty_shipped", "aggregation", "sum(qty_shipped)"),
    le(OL + "ship_to_customer_key", GC + "customer_key", "rename"),
    le(OL + "order_date", GC + "activity_month", "expression", "strftime('%Y-%m-01', order_date)"),
    le(OL + "order_id", GC + "order_frequency", "aggregation", "count(distinct order_id)"),
    le(OL + "net_amount_usd", GC + "net_sales_usd", "aggregation", "round(sum(net_amount_usd), 2)"),
    le(T + "dim_customer.region", GR + "region", "join"),
    le(OL + "order_date", GR + "activity_month", "expression", "strftime('%Y-%m-01', order_date)"),
    le(OL + "order_id", GR + "order_frequency", "aggregation", "count(distinct order_id)"),
    le(OL + "net_amount_usd", GR + "net_sales_usd", "aggregation", "round(sum(net_amount_usd), 2)"),
    le(T + "fct_order.ship_to_customer_key", LG + "customer_key", "rename"),
    le(T + "fct_order.order_date", LG + "activity_month", "expression", "strftime('%Y-%m-01', order_date)"),
    le(T + "fct_shipment.order_id", T + "v_order_carrier.order_id", "identity"),
    le(T + "fct_shipment.carrier", T + "v_order_carrier.carrier", "identity"),
    le(T + "fct_shipment.shipment_id", LG + "order_frequency", "aggregation", "count(shipment_id)  -- counts shipments, not orders"),
]
# The same mapping one level up: which canonical MEMBER each stored rollup column holds.
member_lineage = [
    ("pd.order_lines.order_date", A + "order_month", "expression", "strftime('%Y-%m-01', order_date)"),
    ("pd.order_lines.channel", A + "channel", "identity", None),
    ("pd.order_lines.net_sales", A + "net_sales_usd", "aggregation", "round(sum(net_amount_usd), 2)"),
    ("pd.order_lines.units_ordered", A + "qty_ordered", "aggregation", "sum(qty_ordered)"),
    ("pd.order_lines.units_shipped", A + "qty_shipped", "aggregation", "sum(qty_shipped)"),
]
lineage += [le(s, t, "semantic", e) for s, t, k, e in member_lineage]

# ---------------------------------------------------------------------------
# 3. Governance: principals, access, stewardship

principals = [
    {"kind": "principal", "name": "finance_lead", "principal_type": "user", "member_of": ["commercial_finance"], "description": "Owns the finance definitions."},
    {"kind": "principal", "name": "sales_analyst", "principal_type": "user", "member_of": ["sales_ops"], "description": "Analyst in sales operations."},
    {"kind": "principal", "name": "rep_east", "principal_type": "user", "member_of": ["field_reps"], "description": "Field rep for the EAST region.",
     "attribute_values": [{"attribute": "sales_region", "values": ["EAST"]}]},
    {"kind": "principal", "name": "privacy_officer", "principal_type": "user", "member_of": ["privacy_office"]},
    {"kind": "principal", "name": "commercial_finance", "principal_type": "group"},
    {"kind": "principal", "name": "sales_ops", "principal_type": "group"},
    {"kind": "principal", "name": "field_reps", "principal_type": "group", "description": "Field sales reps; see only their own regions."},
    {"kind": "principal", "name": "privacy_office", "principal_type": "group"},
    {"kind": "principal", "name": "studio_ai", "principal_type": "agent"},
]
region_in = {"kind": "in", "value": cref("region"),
             "items": [{"kind": "parameter", "style": "session_variable", "name": "sales_region", "binds": "sales_region"}]}
access = [
    {"name": "reps_see_own_region", "description": "Field reps see only ship-to customers in their regions, and so only the "
     "facts that reach those customers through default relationships without fan-out: order lines (line_to_ship_to), "
     "returns (return_to_line, then line_to_ship_to) and shipments (to their order, then order_to_ship_to). A fact with no "
     "such path, such as stock, is refused to field reps: the rule cannot be checked on it.",
     "principals": ["field_reps"], "applies_to": ["pd.ship_to"],
     "rule": {"kind": "row_filter_rule", "binds": ["sales_region"], "predicate": region_in}},
    {"name": "mask_contact_email", "description": "Contact emails are personal data; only the domain is shown (as ***@domain) "
     "except to the privacy office.", "except_principals": ["privacy_office"],
     "rule": {"kind": "column_mask_rule", "targets": [T + "dim_customer.contact_email", "pd.ship_to.contact_email", "pd.bill_to.contact_email"],
              "strategy": {"kind": "expression_mask", "expression": {
                  "text": "'***' || substr(contact_email, instr(contact_email, '@'))", "dialect": "sqlite"}},
              "target_family": "string"}},
]

# ---------------------------------------------------------------------------
# 4. Glossary: every business word bound to the object it means


def term(name, label, definition, *, binds=(), match="exact", synonyms=(), abbreviations=(), broader=(), related=(),
         examples=(), scope_note=None, confused=(), exclusions=(), lookback=None, owner="finance_lead", status="in_review",
         scheme="sales", counts=None):
    out = {"kind": "glossary_term", "name": name, "label": label, "definition": definition, "scheme": scheme}
    if binds:
        out["bindings"] = [b if isinstance(b, dict) else {"target": b, "match": match} for b in binds]
    for k, v in (("synonyms", synonyms), ("abbreviations", abbreviations), ("broader", broader), ("related", related),
                 ("examples", examples), ("exclusions", exclusions)):
        if v:
            out[k] = list(v)
    if scope_note:
        out["scope_note"] = scope_note
    if confused:
        out["not_to_be_confused_with"] = [{"term": t, "difference": d} for t, d in confused]
    if lookback:
        out["lookback_window"] = lookback
    if counts:
        out["counts_entity"] = counts
    st = {"owner": owner, "lifecycle": {"status": status},
          "authorship": {"definition_origin": "ai_drafted", "documentation_origin": "ai_drafted",
                         "drafted_by": {"actor_type": "ai_agent", "principal": "studio_ai", "model_id": "claude"},
                         "drafted_at": "2026-12-13T18:00:00+00:00"}}
    if status == "certified":   # only definitions a human approved in the v4 instance stay certified
        st["authorship"] = {"definition_origin": "human", "documentation_origin": "ai_drafted",
                            "drafted_by": {"actor_type": "ai_agent", "principal": "studio_ai", "model_id": "claude"},
                            "drafted_at": "2026-12-01T08:00:00+00:00",
                            "approvals": [{"by": {"principal": "finance_lead"}, "at": "2026-12-02T09:00:00+00:00"}]}
    out["stewardship"] = st
    return out


glossary = [
    term("revenue", "Revenue", "An umbrella word for sales value. In finance reporting it means net sales.",
         synonyms=["sales", "turnover", "sales value"], scope_note="Never answer revenue without saying which measure was used."),
    term("gross_sales", "Gross sales", "Invoiced value at list price before discounts, in USD. No sales measure subtracts returns; returns have their own measure.",
         binds=["pd.order_lines.gross_sales"], broader=["revenue"], synonyms=["gross revenue"],
         confused=[("net_sales", "Net sales subtract discounts.")]),
    term("discount", "Discount", "Invoice discounts given on order lines, in USD.", binds=["pd.order_lines.discount_amount"],
         related=["gross_sales", "net_sales"], synonyms=["discounts", "rebate on invoice"]),
    term("discount_rate", "Discount rate", "Discounts as a share of gross sales.", binds=["pd.measures.discount_rate"], related=["discount"]),
    term("net_sales", "Net sales", "Gross sales minus invoice discounts, in US dollars. The figure finance reports as revenue. "
         "In USD, so it adds up across currencies.", binds=["pd.order_lines.net_sales"], broader=["revenue"],
         synonyms=["net revenue", "total net sales", "net sales in USD", "net sales across all currencies"],
         exclusions=["returns are reported separately"], status="certified",
         confused=[("gross_sales", "Gross sales are before discounts."), ("net_sales_local", "Local-currency net sales cannot be added across currencies.")]),
    term("net_sales_local", "Net sales in local currency", "Net sales in each order's own currency, one figure per currency.",
         binds=["pd.order_lines.net_sales_local"], broader=["net_sales"], synonyms=["local currency net sales", "net sales in local currency"],
         scope_note="Always grouped by currency; never one total."),
    term("currency", "Currency", "The ISO currency an order was placed in (USD or EUR).", binds=["pd.order_lines.currency_code"],
         synonyms=["order currency", "local currency"]),
    term("net_sales_fytd", "Net sales fiscal year to date", "Net sales from 1 April (fiscal year start) up to and including the as-of date.",
         binds=["pd.measures.net_sales_fytd"], broader=["net_sales"], synonyms=["net sales fiscal year to date", "FYTD net sales"],
         abbreviations=["FYTD"], related=["fiscal_year"]),
    term("returns", "Returns", "Value credited back to customers for returned goods, on the return date.",
         binds=["pd.returns.returns_value"], synonyms=["returns value", "credit notes"], related=["net_sales"]),
    term("order", "Order", "A customer's order: one header with one or more order lines.", binds=["pd.orders"],
         synonyms=["orders", "purchase order"], related=["order_line"]),
    term("order_line", "Order line", "One product on an order with its quantity and value; the grain of the sales fact.",
         binds=["pd.order_lines"], synonyms=["order lines", "line"]),
    term("order_line_count", "Number of order lines", "Order lines in the period.", binds=["pd.order_lines.order_line_count"], synonyms=["lines"]),
    term("shipment_count", "Number of shipments", "Shipments that left in the period (on ship date).", binds=["pd.shipments.shipment_count"]),
    term("return_count", "Number of returns", "Returns booked in the period (on return date).", binds=["pd.returns.return_count"]),
    term("units_shipped_28d", "Units shipped in the trailing 28 days", "Units shipped in the 28 days ending on the as-of date.",
         binds=["pd.measures.units_shipped_28d"], broader=["units_shipped"], lookback={"quantity": 28, "unit": "day"}),
    term("average_order_value", "Average order value", "Net sales divided by the number of orders.", binds=["pd.measures.average_order_value"],
         abbreviations=["AOV"]),
    term("order_count", "Number of orders", "Distinct orders placed in the period.", binds=["pd.order_lines.order_count"],
         synonyms=["orders placed", "number of orders"]),
    term("order_frequency", "Order frequency", "Number of distinct orders a ship-to customer (or region) places in a calendar month. "
         "Kept in the certified monthly activity tables; the deprecated legacy table counted shipments instead.",
         related=["order_count"],
         scope_note="No governed measure: read it from the certified gold tables (customer or region per month), never from "
                    "the deprecated legacy table. A glossary term cannot bind a physical column yet (class model gap)."),
    term("units_ordered", "Units ordered", "Units customers ordered.", binds=["pd.order_lines.units_ordered"], synonyms=["ordered units", "quantity ordered"]),
    term("units_shipped", "Units shipped", "Units shipped against order lines, reported on the order date.",
         binds=["pd.order_lines.units_shipped"], synonyms=["shipped units", "quantity shipped"]),
    term("fill_rate", "Fill rate", "The share of ordered units that were shipped: total units shipped divided by total units "
         "ordered over the order lines in the period.", binds=["pd.measures.fill_rate"], synonyms=["service level"],
         related=["units_ordered", "units_shipped"], examples=["Fill rate for FY2025 = sum(units shipped) / sum(units ordered) over FY2025 order lines"]),
    term("shipment", "Shipment", "One physical delivery of (part of) an order. An order may ship in two parts.", binds=["pd.shipments"],
         synonyms=["shipments", "delivery"]),
    term("carrier", "Carrier", "The logistics company that moved a shipment; all shipments of an order use the same carrier.",
         binds=[{"target": "pd.order_carriers.carrier", "match": "exact", "note": "per order: for order and order-line measures"},
                {"target": "pd.shipments.carrier", "match": "exact", "note": "per shipment: for shipment measures"}],
         synonyms=["shipper"],
         scope_note="Sales by carrier: credit each order's net sales once to its carrier, never once per shipment."),
    term("shipping_cost", "Shipping cost", "Freight paid for shipments, in USD, reported on the ship date.",
         binds=["pd.shipments.shipping_cost"], synonyms=["freight cost", "freight"], scope_note="Reported on ship date, sales on order date: combine per period, each on its own date. It belongs to the "
         "whole shipment: there is no rule to split it across order lines or products, so shipping cost by order line or by "
         "product is not answerable."),
    term("inventory", "Inventory", "Stock held, snapshot daily per product.", binds=["pd.inventory"], synonyms=["stock"]),
    term("on_hand_units", "Units on hand", "Units in stock at the end of a period: the last day's snapshot, summed over products.",
         binds=["pd.inventory.on_hand_units"], broader=["inventory"], synonyms=["units on hand", "stock on hand", "month-end units on hand", "closing stock"],
         confused=[("average_on_hand", "Average on hand averages the daily totals over the period.")]),
    term("average_on_hand", "Average daily units on hand", "Average over the days of the period of the daily total units in stock.",
         binds=["pd.inventory.avg_on_hand_units"], broader=["inventory"], synonyms=["average daily units on hand", "average stock"]),
    term("days_of_supply", "Days of supply", "How many days current stock lasts at the average daily units shipped over the "
         "trailing 28 days: units on hand on the as-of date divided by (units shipped in the 28 days ending that day / 28). "
         "Units shipped are reported on the order date, so the 28 days are order dates.",
         binds=["pd.measures.days_of_supply"], abbreviations=["DOS"], lookback={"quantity": 28, "unit": "day"},
         synonyms=["stock cover", "days of cover"]),
    term("customer", "Customer", "A customer account (hospital, pharmacy or clinic). Every sale has two customer roles: ship-to "
         "(receives goods) and bill-to (pays).", synonyms=["customers", "account", "accounts", "client"],
         scope_note="'How many customers' alone is ambiguous (which role, active or ever): ask. Sales BY customer default to ship-to.",
         related=["ship_to_customer", "bill_to_customer", "active_customer"]),
    term("ship_to_customer", "Ship-to customer", "The account goods are delivered to; the default role for sales by customer or region.",
         binds=["pd.ship_to"], broader=["customer"], synonyms=["ship-to", "ship to", "delivery customer", "receiving account"]),
    term("bill_to_customer", "Bill-to customer", "The account that pays the invoice.", binds=["pd.bill_to"], broader=["customer"],
         synonyms=["bill-to", "bill to", "paying customer", "payer"]),
    term("ship_to_region", "Ship-to region", "Sales region of the account goods went to.", binds=["pd.ship_to.region"],
         synonyms=["ship-to region", "region served", "delivery region"], related=["region"]),
    term("bill_to_region", "Bill-to region", "Sales region of the account that paid.", binds=["pd.bill_to.region"],
         synonyms=["bill-to region", "billing region"], related=["region"]),
    term("region", "Region", f"Sales region: {', '.join(REG)}. A sale's region is its ship-to customer's region unless the question says bill-to.",
         binds=[{"target": "pd.ship_to.region", "match": "exact", "note": "default role"}], synonyms=["sales region", "territory"]),
    term("customer_segment", "Customer segment", f"Kind of account: {', '.join(SEG)}.", binds=["pd.ship_to.segment"], synonyms=["segment", "customer type"]),
    term("internal_account", "Internal account", "The company's own accounts (3). They are excluded from active customers; "
         "buying customers and every sales total include them.",
         binds=["pd.ship_to.internal_customers"], synonyms=["internal customer", "internal accounts"]),
    term("billed_customer", "Billed customer", "A bill-to account invoiced for at least one order line in the period, internal accounts included.",
         binds=["pd.order_lines.billed_customers"], broader=["customer"], synonyms=["invoiced accounts", "billed accounts", "bill-to customer count"],
         confused=[("buying_customer", "Buying customers count ship-to accounts: the accounts the goods go to.")]),
    term("buying_customer", "Buying customer", "A ship-to account with at least one order line in the period, internal accounts included.",
         binds=["pd.order_lines.buying_customers"], broader=["customer"], synonyms=["customers who bought", "distinct customers who bought", "purchasing customer"],
         confused=[("active_customer", "Active customers exclude internal accounts and use a 90-day window ending on the as-of date.")]),
    term("active_customer", "Active customer", "A non-internal ship-to account with at least one order in the 90 days ending on the as-of date.",
         binds=["pd.measures.active_customers"], broader=["customer"], lookback={"quantity": 90, "unit": "day"},
         exclusions=["internal accounts"], synonyms=["active customers", "active accounts"]),
    term("contact_email", "Contact email", "Buyer's email at the customer account. Personal data, shown masked to its domain.",
         binds=[{"target": "pd.ship_to.contact_email", "match": "exact", "note": "default: the account the goods go to"},
                {"target": "pd.bill_to.contact_email", "match": "exact", "note": "the account that pays"}],
         synonyms=["email", "contact emails", "buyer email"], scheme="privacy",
         scope_note="Masked to its domain for both roles except for the privacy office."),
    term("channel", "Channel", f"Sales channel: {', '.join(CHN)}.", binds=["pd.order_lines.channel"], synonyms=["sales channel"]),
    term("product_name", "Product name", "The product's name; it is the same in every version of the product.",
         binds=["pd.products.product_name"], synonyms=["product names"]),
    term("product", "Product", "A product the company sells; it can change category over time.", binds=["pd.products"], synonyms=["products", "item", "SKU"]),
    term("product_category", "Product category", f"Therapeutic category of a product: {', '.join(CAT)}. Four products (P03, P06, "
         "P09 and P12) changed category on 2025-10-01, so ask or say whether today's or the one recorded at the time of sale.",
         synonyms=["category", "therapeutic area"], related=["current_category", "category_at_sale"]),
    term("current_category", "Current product category", "The category a product has today.", binds=["pd.products.category"],
         broader=["product_category"], synonyms=["current product category", "today's category", "current category"]),
    term("category_at_sale", "Category at time of sale", "The category the product had on the order date.",
         binds=["pd.product_versions.category"], broader=["product_category"],
         synonyms=["product category as recorded at the time of sale", "category as recorded", "historical category", "category at time of sale"]),
    term("sales_rep", "Sales rep", "A sales representative serving customer accounts.", binds=["pd.sales_reps.rep_name"],
         synonyms=["rep", "reps", "sales representative", "account manager"]),
    term("allocated_rep_credit", "Allocated rep credit", "Net sales split between the reps serving an account by their weights; "
         "totals across reps equal company net sales.", binds=[{"target": "pd.sales_reps.rep_name", "match": "close", "note": "through pd.ship_to_reps with bridge mode allocate"}],
         broader=["sales_rep"], synonyms=["allocated to sales reps", "sales allocated to reps", "split credit"]),
    term("full_rep_credit", "Full rep credit", "Each rep serving an account is credited with all of its net sales (no split); "
         "totals across reps exceed company net sales.", binds=[{"target": "pd.sales_reps.rep_name", "match": "close", "note": "through pd.ship_to_reps with bridge mode distinct"}],
         broader=["sales_rep"], synonyms=["credited in full", "no split", "full credit"]),
    term("order_date", "Order date", "The day an order was placed. The date sales, units and customer counts are reported on.",
         binds=["pd.order_lines.order_date"], synonyms=["sales date", "booking date"], scheme="time"),
    term("ship_date", "Ship date", "The day a shipment left; shipping cost is reported on it.", binds=["pd.shipments.ship_date"], scheme="time"),
    term("month", "Month", "A calendar month (1st to last day). Not a fiscal period.", binds=["pd.dates.month_start"],
         synonyms=["calendar month", "by month", "monthly"], scheme="time",
         examples=["May 2026 = 2026-05-01 to 2026-05-31", "Jan-Mar 2026 = 2026-01-01 to 2026-03-31"]),
    term("week", "Week", "A week from Monday to Sunday, named by its Monday.", binds=["pd.dates.week_start"],
         synonyms=["weekly", "by week", "week (monday start)", "monday start"], scheme="time",
         scope_note="'Weeks starting in May' means weeks whose Monday is in May."),
    term("fiscal_year", "Fiscal year", "The company's financial year, 1 April to 31 March, named by the calendar year it starts in: "
         "FY2025 = 2025-04-01 to 2026-03-31.", binds=["pd.dates.fiscal_year_label"], abbreviations=["FY"],
         synonyms=["financial year", "by fiscal year"], scheme="time", examples=["FY2025 = 2025-04-01 to 2026-03-31", "FY2026 = 2026-04-01 to 2027-03-31"]),
    term("fiscal_quarter", "Fiscal quarter", "A quarter of the fiscal year: Q1 April to June, Q2 July to September, Q3 October "
         "to December, Q4 January to March.", binds=["pd.dates.fiscal_quarter_label"], abbreviations=["FQ"],
         synonyms=["quarter", "by fiscal quarter"], scheme="time", examples=["FY2026 Q1 = 2026-04-01 to 2026-06-30"]),
    term("calendar_quarter", "Calendar quarter", "Three calendar months: Q1 January to March, Q2 April to June, Q3 July to "
         "September, Q4 October to December, named by the calendar year. Used only when the question says calendar quarter; "
         "a bare quarter is fiscal.", synonyms=["calendar quarter"], scheme="time",
         examples=["calendar Q4 2025 = 2025-10-01 to 2025-12-31"], related=["fiscal_quarter"]),
    term("month_end", "Month end", "The last day of a calendar month; month-end stock is the snapshot on that day.",
         binds=["pd.dates.is_month_end"], synonyms=["end of month", "month-end", "at the end of"], scheme="time"),
    term("as_of_date", "As-of date", "The day a point-in-time or trailing figure is taken on; trailing windows end on it, both ends included.",
         synonyms=["as of", "as at"], scheme="time"),
    term("date_range", "Date range", "A from-to range of days; both the first and the last day are included.",
         synonyms=["from to", "between", "to"], scheme="time"),
]

disambiguation = [
    {"kind": "disambiguation_rule", "name": "revenue_means", "phrases": ["revenue", "sales", "turnover"],
     "candidates": [{"alias": "net", "target": "net_sales", "when": "By default and whenever the question is about finance."},
                    {"alias": "gross", "target": "gross_sales", "when": "The question says gross or before discounts."}],
     "default": "net", "on_ambiguity": "use_default_and_state"},
    {"kind": "disambiguation_rule", "name": "customer_means", "description": "The bare word customer(s). A longer phrase "
     "owned by another rule or term wins: 'our customers' (customer_sales_role), 'customers who bought' (buying customer), "
     "'active customers' (active customer).", "phrases": ["customer", "customers"],
     "candidates": [{"alias": "ship_to", "target": "pd.ship_to", "when": "The question is about deliveries, regions served, activity or sales by customer."},
                    {"alias": "bill_to", "target": "pd.bill_to", "when": "The question is about invoicing, credit or payment."}],
     "on_ambiguity": "ask_user"},
    {"kind": "disambiguation_rule", "name": "customer_sales_role", "description": "Sales or attributes OF customers default to the ship-to role.",
     "phrases": ["our customers", "net sales of our customers", "sales by customer", "customer sales"],
     "candidates": [{"alias": "ship_to", "target": "ship_to_customer", "when": "By default for sales by customer."},
                    {"alias": "bill_to", "target": "bill_to_customer", "when": "The question says billed, invoiced or paying."}],
     "default": "ship_to", "on_ambiguity": "use_default_and_state"},
    {"kind": "disambiguation_rule", "name": "category_means", "phrases": ["category", "product category"],
     "candidates": [{"alias": "current", "target": "current_category", "when": "The question says current, today or now."},
                    {"alias": "at_sale", "target": "category_at_sale", "when": "The question says at the time of sale, as recorded or historical."}],
     "on_ambiguity": "ask_user"},
    {"kind": "disambiguation_rule", "name": "rep_credit_means", "phrases": ["sales by rep", "rep sales", "net sales per rep"],
     "candidates": [{"alias": "allocated", "target": "allocated_rep_credit", "when": "The question says allocated, split, or totals must add up."},
                    {"alias": "full", "target": "full_rep_credit", "when": "The question says in full, no split, or credited."}],
     "on_ambiguity": "ask_user"},
    {"kind": "disambiguation_rule", "name": "sales_date_means", "description": "Which date sales are reported on.",
     "phrases": ["date", "when", "in the month"],
     "candidates": [{"alias": "order", "target": "order_date", "when": "By default for sales, units, fill rate and customers."},
                    {"alias": "ship", "target": "ship_date", "when": "Shipping cost and shipment counts."}],
     "default": "order", "on_ambiguity": "use_default_and_state"},
    {"kind": "disambiguation_rule", "name": "quarter_means", "phrases": ["quarter", "Q1", "Q2", "Q3", "Q4"],
     "candidates": [{"alias": "fiscal", "target": "fiscal_quarter", "when": "By default: the company reports in fiscal quarters."},
                    {"alias": "calendar", "target": "calendar_quarter", "when": "The question says calendar quarter (January to March, and so on)."}],
     "default": "fiscal", "on_ambiguity": "use_default_and_state"},
]

stewardship = [
    {"target": T + "legacy_customer_activity", "stewardship": {"owner": "finance_lead", "lifecycle": {
        "status": "deprecated", "deprecation": {"replaced_by": T + "gold_customer_monthly_activity", "reason": "Double counts split orders."}}}},
    {"target": T + "gold_customer_monthly_activity", "stewardship": {"owner": "finance_lead", "lifecycle": {"status": "certified"},
                                                                    "authorship": {"approvals": [{"by": {"principal": "finance_lead"}, "at": "2026-11-01T09:00:00+00:00"}]}}},
    {"target": T + "gold_region_monthly", "stewardship": {"owner": "finance_lead", "lifecycle": {"status": "certified"},
                                                         "authorship": {"approvals": [{"by": {"principal": "finance_lead"}, "at": "2026-11-01T09:00:00+00:00"}]}}},
    {"target": "pd.order_lines.net_sales", "stewardship": {"owner": "finance_lead", "lifecycle": {"status": "canonical"},
                                                          "authorship": {"definition_origin": "human", "approvals": [{"by": {"principal": "finance_lead"}, "at": "2026-12-02T09:00:00+00:00"}]}}},
]

doc = {
    "kind": "canonical_document",
    "model_version": "4.0.0",
    "data_sources": [{"name": "warehouse", "engine_profile": "duckdb", "description": "Synthetic warehouse. The test copy runs in SQLite.",
                      "databases": [{"name": "dw", "schemas": [{"name": "mart", "layer": "mart", "relations": relations}]}]}],
    "principals": principals,
    "user_attributes": [{"name": "sales_region", "multiple": True, "data_type": "string", "description": "Regions a field rep covers."}],
    "access_policies": access,
    "projects": [{
        "name": "pd", "description": "Commercial analytics for a synthetic pharmaceutical distributor.",
        "calendars": [{"name": "fiscal", "calendar_kind": "fiscal", "fiscal_year_start_month": 4, "week_start": "monday",
                       "timezone": "UTC", "spine": T + "dim_date", "spine_column": "date_day",
                       "custom_grains": [
                           {"name": "fiscal_year", "label": "Fiscal year", "description": "1 April to 31 March, named by the start year (FY2025 starts 2025-04-01).",
                            "base": "month", "interval": {"quantity": 12, "grain": "month"}, "origin": "2025-04-01"},
                           {"name": "fiscal_quarter", "label": "Fiscal quarter", "description": "Three months from April, July, October, January.",
                            "base": "month", "interval": {"quantity": 3, "grain": "month"}, "origin": "2025-04-01"}]}],
        "default_calendar": "pd.fiscal",
        "models": models, "relationships": relationships, "measures": derived, "pre_aggregations": pre_aggs}],
    "lineage": lineage,
    "warehouses": [{
        "name": "pd_dw", "modelling_approach": "kimball", "data_source": "warehouse",
        "layers": [{"name": "marts", "layer": "mart", "medallion": "gold", "schemas": [T[:-1]]}],
        "conformed_dimensions": [
            {"name": "dim_customer", "relation": T + "dim_customer", "entity": "customer", "surrogate_key": "customer_key", "natural_key": ["customer_id"], "scd_type": "type1"},
            {"name": "dim_product", "relation": T + "dim_product", "entity": "product", "surrogate_key": "product_key", "natural_key": ["product_id"],
             "scd_type": "type2", "history": {"valid_from": "valid_from", "valid_to": "valid_to", "is_current": "is_current"}},
            {"name": "dim_date", "relation": T + "dim_date", "entity": "date", "surrogate_key": "date_day", "scd_type": "type0"},
            {"name": "dim_region", "relation": T + "dim_customer", "entity": "region", "surrogate_key": "customer_key", "scd_type": "type0"}],
        "marts": [{"name": "sales", "schema": T[:-1], "facts": [
            {"name": "fct_order_line", "relation": T + "fct_order_line", "fact_kind": "transaction", "business_process": "order taking",
             "grain": {"statement": "one row per order line", "columns": ["order_line_id"]}, "degenerate_dimensions": [{"column": "order_line_id"}],
             "dimensions": [{"dimension": "dim_customer", "foreign_key": ["ship_to_customer_key"], "role": "ship_to"},
                            {"dimension": "dim_customer", "foreign_key": ["bill_to_customer_key"], "role": "bill_to"},
                            {"dimension": "dim_product", "foreign_key": ["product_key"]},
                            {"dimension": "dim_date", "foreign_key": ["order_date"], "role": "order_date"}]},
            {"name": "gold_customer_monthly_activity", "relation": T + "gold_customer_monthly_activity", "fact_kind": "periodic_snapshot",
             "business_process": "customer activity", "grain": {"statement": "one row per customer per month", "columns": ["customer_key", "activity_month"], "time_grain": "month"},
             "snapshot_period": "month", "snapshot_column": "activity_month", "dimensions": [{"dimension": "dim_customer", "foreign_key": ["customer_key"]}]},
            {"name": "gold_region_monthly", "relation": T + "gold_region_monthly", "fact_kind": "periodic_snapshot", "business_process": "region activity",
             "grain": {"statement": "one row per region per month", "columns": ["region", "activity_month"], "time_grain": "month"},
             "snapshot_period": "month", "snapshot_column": "activity_month", "dimensions": [{"dimension": "dim_region", "foreign_key": ["region"]}]},
            {"name": "legacy_customer_activity", "relation": T + "legacy_customer_activity", "fact_kind": "periodic_snapshot", "business_process": "customer activity",
             "grain": {"statement": "one row per customer per month", "columns": ["customer_key", "activity_month"], "time_grain": "month"},
             "snapshot_period": "month", "snapshot_column": "activity_month", "dimensions": [{"dimension": "dim_customer", "foreign_key": ["customer_key"]}]}]}]}],
    "usage": [
        {"target": T + "legacy_customer_activity", "period_start": "2026-05-01T00:00:00+00:00", "period_end": "2026-05-31T00:00:00+00:00", "query_count": 900, "distinct_users": 40},
        {"target": T + "gold_customer_monthly_activity", "period_start": "2026-05-01T00:00:00+00:00", "period_end": "2026-05-31T00:00:00+00:00", "query_count": 120, "distinct_users": 12},
        {"target": T + "gold_region_monthly", "period_start": "2026-05-01T00:00:00+00:00", "period_end": "2026-05-31T00:00:00+00:00", "query_count": 300, "distinct_users": 25}],
    "glossary": glossary,
    "disambiguation_rules": disambiguation,
    "ranking_policies": [{"kind": "ranking_policy", "name": "pd_ranking", "weights": {"references": 0.45, "fan_out": 0.15, "recency": 0.1, "trust": 0.3},
                          "require_grain_match": True}],
    "stewardship_annotations": stewardship,
}

if __name__ == "__main__":
    import build_vqs
    build_vqs.add(doc)          # verified queries: test rows computed (vq_tests.yaml), definitions hashed, signed (synthetic)
    out = HERE / "pharma_full.yaml"
    header = ("# Full explicit instance of the v4 canonical model: synthetic pharmaceutical distributor.\n"
              "# Generated by build_instance.py from the synthetic data (value lists and row counts are read, not typed).\n")
    out.write_text(header + yaml.safe_dump(doc, sort_keys=False, width=140, allow_unicode=True))
    print("wrote", out, out.stat().st_size, "bytes")
    for g in GAPS:
        print("GAP", g)
