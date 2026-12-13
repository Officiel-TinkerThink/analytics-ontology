import sys; sys.path.insert(0, "/root/rounds/r4/critic_design")
from common import *
from canonical_model import QueryRequest
d = load("engineering.yaml"); c = Catalog(d)
P="distribution.order_lines."
cases = {
 "month by product": QueryRequest(measures=(P+"net_sales",), group_by=(P+"product_key",), time_grain="month"),
 "quarter": QueryRequest(measures=(P+"net_sales",), time_grain="quarter"),
 "fiscal_quarter": QueryRequest(measures=(P+"net_sales",), time_grain="fiscal_quarter"),
 "week": QueryRequest(measures=(P+"net_sales",), time_grain="week"),
 "day": QueryRequest(measures=(P+"net_sales",), time_grain="day"),
 "month filter product": QueryRequest(measures=(P+"net_sales",), time_grain="month", filters=("product_key = 1",), filter_members=(P+"product_key",)),
 "month filter customer": QueryRequest(measures=(P+"net_sales",), time_grain="month", filters=("x=1",), filter_members=(P+"customer_key",)),
 "units month": QueryRequest(measures=(P+"units_sold",), time_grain="year"),
}
for k,q in cases.items():
    try:
        r = c.choose_rollup(q); print(k, "->", r.rollup, r.exact_match, r.reaggregate, r.reasons[:3])
    except Exception as e: print(k, "ERR", type(e).__name__, e)
print(c.can_answer("rollup_sales_monthly", cases["quarter"]))
