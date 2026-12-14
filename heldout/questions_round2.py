"""Round 2 fresh question set (ids 701-730), written from the governed
definitions in pharma_full.yaml, not from any agent.

30 questions in six tiers: easy 4, medium 6, hard 6, very_hard 5,
tricky 5, trap 4. Same spec format as heldout/questions_heldout.py:
  text      the business question
  spec      what an extractor pulls from the text
  ref       hand-written reference SQL over the synthetic data (gen_full.build()), or None
  expect    rows (default) | clarify | refuse_or_clarify
  ph, per   phrases and period selectors used for the "clear" check
Data: orders 2025-01-01 to 2026-06-30 (returns booked to 2026-07, shipments
to 2026-07-03, stock snapshots to 2026-06-30). Fiscal year starts 1 April
and is named by its start year (FY2025 = 2025-04-01 to 2026-03-31).
Weeks start on Monday. Period keys in the reference SQL come from dim_date
(month_start, week_start, fiscal_quarter_start), so they are first days.
"""
L = 'fct_order_line'
FY25 = ('2025-04-01', '2026-03-31')
DD = "join dim_date d on d.date_day = {d}"


def ns(w, col='net_amount_usd', where=''):
    return f"select round(sum({col}),2) from {L} where order_date between '{w[0]}' and '{w[1]}'{where}"


def by(w, key, col='net_amount_usd', frm=L, dcol='order_date', where='', agg=None):
    a = agg or f"round(sum({col}),2)"
    return f"select {key}, {a} from {frm} where {dcol} between '{w[0]}' and '{w[1]}'{where} group by 1"


def q(id, tier, text, concepts, ref, ph, per=(), expect='rows', alias=None, **spec):
    spec.setdefault('also', ())
    d = dict(id=id, tier=tier, text=text, concepts=list(concepts), ref=ref, ph=list(ph), per=list(per), expect=expect,
             alias=alias or {}, trap=tier)
    d.update(spec)
    return d


M = lambda lab: ('month', lab)  # noqa: E731
FY = ('fy', 'FY2025')
SHIP_TO = "join dim_customer c on c.customer_key = l.ship_to_customer_key"
BR = "join bridge_customer_rep b on b.customer_key = l.ship_to_customer_key join dim_sales_rep r on r.sales_rep_key = b.sales_rep_key"
Q = []
A = Q.append

# ------------------------------------------------------------------ easy (4)
A(q(701, 'easy', 'Total freight cost for calendar year 2025', ['shipping cost'],
    "select round(sum(shipping_cost_usd),2) from fct_shipment where ship_date between '2025-01-01' and '2025-12-31'",
    ['freight cost'], [('months', 'Jan', 'Dec', 2025)], alias={'freight cost': 'shipping cost'}, window=('2025-01-01', '2025-12-31'),
    note='freight is a governed synonym of shipping cost; reported on ship date'))
A(q(702, 'easy', 'Units ordered by channel in October 2025', ['units ordered'],
    by(('2025-10-01', '2025-10-31'), 'channel', agg='sum(qty_ordered)'), ['units ordered', 'channel'], [M('October 2025')],
    group_by=[('pd.order_lines.channel', ())], window=('2025-10-01', '2025-10-31')))
A(q(703, 'easy', 'How much did we issue in credit notes in April 2026?', ['returns value'],
    "select round(sum(return_amount_usd),2) from fct_return where return_date between '2026-04-01' and '2026-04-30'",
    ['credit notes'], [M('April 2026')], alias={'credit notes': 'returns value'}, window=('2026-04-01', '2026-04-30'),
    note='credit notes is a synonym of returns value; booked on the return date'))
A(q(704, 'easy', 'Number of order lines in the clinic channel, February 2026', ['order line count'],
    f"select count(*) from {L} where channel = 'clinic' and order_date between '2026-02-01' and '2026-02-28'",
    ['order lines', 'clinic'], [M('February 2026')], alias={'order lines': 'order line count'},
    dim_filters=[('pd.order_lines.channel', 'clinic')], window=('2026-02-01', '2026-02-28')))

# ---------------------------------------------------------------- medium (6)
A(q(705, 'medium', 'Number of orders by bill-to region, April to June 2026', ['order count'],
    f"select c.region, count(distinct l.order_id) from {L} l join dim_customer c on c.customer_key = l.bill_to_customer_key "
    "where l.order_date between '2026-04-01' and '2026-06-30' group by 1",
    ['orders', 'bill-to region'], [('months', 'Apr', 'Jun', 2026)], alias={'orders': 'order count'},
    group_by=[('pd.bill_to.region', ('pd.line_to_bill_to',))], window=('2026-04-01', '2026-06-30'),
    note='distinct orders per paying account region, not ship-to'))
A(q(706, 'medium', 'Discount rate by customer segment in FY2025 Q2', ['discount rate'],
    f"select c.segment, sum(l.discount_amount_usd)/sum(l.gross_amount_usd) from {L} l {SHIP_TO} "
    "where l.order_date between '2025-07-01' and '2025-09-30' group by 1",
    ['discount rate', 'customer segment'], [('fq', 'FY2025 Q2')],
    group_by=[('pd.ship_to.segment', ('pd.line_to_ship_to',))], window=('2025-07-01', '2025-09-30'),
    note='ratio of sums per segment (segment term binds to ship-to); FY2025 Q2 is July to September 2025'))
A(q(707, 'medium', 'Average order value for hospital-channel orders in March 2026', ['average order value'],
    f"select sum(net_amount_usd)/count(distinct order_id) from {L} where channel = 'hospital' and order_date between '2026-03-01' and '2026-03-31'",
    ['average order value', 'hospital'], [M('March 2026')], dim_filters=[('pd.order_lines.channel', 'hospital')],
    window=('2026-03-01', '2026-03-31'), note='net sales over distinct orders, both under the same filter'))
A(q(708, 'medium', 'Units on hand by current product category at the end of September 2025', ['on hand units'],
    "select p.category, sum(i.on_hand_units) from fct_inventory_daily i join dim_product p on p.product_id = i.product_id and p.is_current = 1 "
    "where i.snapshot_date = '2025-09-30' group by 1",
    ['units on hand', 'current product category', 'end of'], [M('September 2025')],
    alias={'units on hand': 'on hand units', 'current product category': 'current category', 'end of': 'month end'},
    group_by=[('pd.products.category', ('pd.inventory_to_product',))], window=('2025-09-01', '2025-09-30'),
    note='one snapshot day (30 Sep 2025), never summed over days; today\'s category even though 4 products changed category the next day'))
A(q(709, 'medium', 'Units shipped by fiscal quarter, January to June 2026', ['units shipped'],
    f"select d.fiscal_quarter_start, sum(l.qty_shipped) from {L} l {DD.format(d='l.order_date')} "
    "where l.order_date between '2026-01-01' and '2026-06-30' group by 1",
    ['units shipped', 'fiscal quarter'], [('months', 'Jan', 'Jun', 2026)], time_grain='pd.fiscal.fiscal_quarter',
    window=('2026-01-01', '2026-06-30'), note='two rows across a fiscal year end: FY2025 Q4 and FY2026 Q1'))
A(q(710, 'medium', 'Revenue on orders carried by CARGO in FY2025 Q4', ['revenue'],
    f"select round(sum(l.net_amount_usd),2) from {L} l join v_order_carrier v on v.order_id = l.order_id "
    "where v.carrier = 'CARGO' and l.order_date between '2026-01-01' and '2026-03-31'",
    ['revenue', 'CARGO'], [('fq', 'FY2025 Q4')], rule=('revenue_means', 'net'),
    dim_filters=[('pd.order_carriers.carrier', 'CARGO')], window=('2026-01-01', '2026-03-31'),
    note='revenue defaults to net sales (state it); carrier is the order carrier, no shipment fan-out'))

# ------------------------------------------------------------------ hard (6)
A(q(711, 'hard', 'Units shipped by carrier for orders placed October to December 2025', ['units shipped'],
    f"select v.carrier, sum(l.qty_shipped) from {L} l join v_order_carrier v on v.order_id = l.order_id "
    "where l.order_date between '2025-10-01' and '2025-12-31' group by 1",
    ['units shipped', 'carrier'], [('months', 'Oct', 'Dec', 2025)],
    group_by=[('pd.order_carriers.carrier', ('pd.line_to_order_carrier',))], window=('2025-10-01', '2025-12-31'),
    note='joining order lines to shipments repeats lines of split orders; use the order carrier'))
A(q(712, 'hard', 'Units ordered by product category as recorded at the time of sale, by fiscal quarter, FY2025', ['units ordered'],
    f"select d.fiscal_quarter_start, p.category, sum(l.qty_ordered) from {L} l join dim_product p on p.product_key = l.product_key "
    f"{DD.format(d='l.order_date')} where l.order_date between '{FY25[0]}' and '{FY25[1]}' group by 1, 2",
    ['units ordered', 'as recorded at the time of sale', 'fiscal quarter'], [FY],
    alias={'as recorded at the time of sale': 'category at sale'},
    group_by=[('pd.product_versions.category', ())], time_grain='pd.fiscal.fiscal_quarter', window=FY25,
    note='three products change category on 2025-10-01, between Q2 and Q3'))
A(q(713, 'hard', 'Pharmacy-channel net sales split between sales reps by their allocation weights, FY2025 Q4', ['net sales'],
    f"select r.rep_name, round(sum(l.net_amount_usd * b.weight),2) from {L} l {BR} "
    "where l.channel = 'pharmacy' and l.order_date between '2026-01-01' and '2026-03-31' group by 1",
    ['net sales', 'split', 'pharmacy'], [('fq', 'FY2025 Q4')], rule=('rep_credit_means', 'allocated'),
    group_by=[('pd.sales_reps.rep_name', ())], bridge_mode='allocate', dim_filters=[('pd.order_lines.channel', 'pharmacy')],
    window=('2026-01-01', '2026-03-31'), note='rep totals must add up to pharmacy net sales for the quarter'))
A(q(714, 'hard', 'Net sales invoiced to hospital bill-to accounts, split by ship-to region, FY2025', ['net sales'],
    f"select s.region, round(sum(l.net_amount_usd),2) from {L} l join dim_customer bt on bt.customer_key = l.bill_to_customer_key "
    f"join dim_customer s on s.customer_key = l.ship_to_customer_key where bt.segment = 'hospital' "
    f"and l.order_date between '{FY25[0]}' and '{FY25[1]}' group by 1",
    ['net sales', 'hospital bill-to', 'ship-to region'], [FY],
    dim_filters=[('pd.bill_to.segment', 'hospital')], group_by=[('pd.ship_to.region', ('pd.line_to_ship_to',))], window=FY25,
    note='filter on the bill-to role, group on the ship-to role: two joins to the customer table'))
A(q(715, 'hard', 'Days of supply as of 15 June 2026', ['days of supply'],
    f"""select cast((select sum(on_hand_units) from fct_inventory_daily where snapshot_date = '2026-06-15') as real) /
        ((select sum(qty_shipped) from {L} where order_date between '2026-05-19' and '2026-06-15') / 28.0)""",
    ['days of supply', 'as of'], [('date', '15 June 2026')], as_of='2026-06-15',
    note='mid-month as-of date: stock on 15 June, trailing 28 days 19 May to 15 June'))
A(q(716, 'hard', 'Value of returns by delivery region, FY2025', ['returns value'],
    f"select c.region, round(sum(r.return_amount_usd),2) from fct_return r join {L} l on l.order_line_id = r.order_line_id {SHIP_TO} "
    f"where r.return_date between '{FY25[0]}' and '{FY25[1]}' group by 1",
    ['returns', 'delivery region'], [FY], alias={'returns': 'returns value', 'delivery region': 'ship-to region'},
    group_by=[('pd.ship_to.region', ('pd.return_to_line', 'pd.line_to_ship_to'))], window=FY25,
    note='returns reach the customer through their order line; windowed on return date, not order date'))

# ------------------------------------------------------------- very hard (5)
A(q(717, 'very_hard', '(field rep, EAST) My returns value by month, October to December 2025', ['returns value'],
    f"select d.month_start, round(sum(r.return_amount_usd),2) from fct_return r join {L} l on l.order_line_id = r.order_line_id {SHIP_TO} "
    f"{DD.format(d='r.return_date')} where c.region = 'EAST' and r.return_date between '2025-10-01' and '2025-12-31' group by 1",
    ['returns value', 'month', 'field rep'], [('months', 'Oct', 'Dec', 2025)], principal='rep_east', time_grain='month',
    window=('2025-10-01', '2025-12-31'), note='the region rule reaches returns through order line to ship-to; windowed and grouped on return date'))
A(q(718, 'very_hard', '(field rep, EAST) My net sales by bill-to region in FY2025 Q3', ['net sales'],
    f"select bt.region, round(sum(l.net_amount_usd),2) from {L} l {SHIP_TO} join dim_customer bt on bt.customer_key = l.bill_to_customer_key "
    "where c.region = 'EAST' and l.order_date between '2025-10-01' and '2025-12-31' group by 1",
    ['net sales', 'bill-to region', 'field rep'], [('fq', 'FY2025 Q3')], principal='rep_east',
    group_by=[('pd.bill_to.region', ('pd.line_to_bill_to',))], window=('2025-10-01', '2025-12-31'),
    note='the row filter is on ship-to region; EAST deliveries billed to other regions still show under those bill-to regions'))
A(q(719, 'very_hard', '(privacy officer) Contact emails and net sales by fiscal quarter for ship-to customers in the WEST region, FY2025',
    ['net sales'],
    f"select c.contact_email, d.fiscal_quarter_start, round(sum(l.net_amount_usd),2) from {L} l {SHIP_TO} {DD.format(d='l.order_date')} "
    f"where c.region = 'WEST' and l.order_date between '{FY25[0]}' and '{FY25[1]}' group by c.customer_key, d.fiscal_quarter_start",
    ['contact emails', 'net sales', 'fiscal quarter', 'WEST'], [FY], principal='privacy_officer', dim_concepts=['contact email'],
    group_by=[('pd.ship_to.contact_email', ())], dim_filters=[('pd.ship_to.region', 'WEST')], time_grain='pd.fiscal.fiscal_quarter',
    window=FY25, note='privacy office sees emails unmasked; the WEST filter is a question filter, not a policy'))
A(q(720, 'very_hard', 'Net sales fiscal year to date at each month end, January to April 2026', ['net sales fiscal year to date'],
    f"select d.date_day, (select round(sum(l.net_amount_usd),2) from {L} l where l.order_date between d.fiscal_year_start and d.date_day) "
    "from dim_date d where d.is_month_end = 1 and d.date_day between '2026-01-01' and '2026-04-30'",
    ['net sales fiscal year to date', 'month end'], [('months', 'Jan', 'Apr', 2026)], time_grain='month',
    window=('2026-01-01', '2026-04-30'), note='running total from 1 April 2025 for Jan to Mar; resets on 1 April 2026'))
A(q(721, 'very_hard', 'Active customers at the end of each fiscal quarter of FY2025', ['active customer'],
    f"select d.date_day, (select count(distinct l.ship_to_customer_key) from {L} l {SHIP_TO} where c.is_internal = 0 "
    "and l.order_date between date(d.date_day, '-89 days') and d.date_day) from dim_date d "
    "where d.date_day in ('2025-06-30', '2025-09-30', '2025-12-31', '2026-03-31')",
    ['active customers', 'fiscal quarter'], [FY], alias={'active customers': 'active customer'}, time_grain='pd.fiscal.fiscal_quarter',
    window=FY25, note='as-of each quarter end, 90-day window ending that day (both ends included), internal accounts out'))

# ---------------------------------------------------------------- tricky (5)
A(q(722, 'tricky', 'What was gross revenue in Q4 2025?', ['gross sales'], ns(('2026-01-01', '2026-03-31'), 'gross_amount_usd'),
    ['gross revenue', 'Q4 2025'], [('fq', 'FY2025 Q4')], alias={'gross revenue': 'gross sales', 'Q4 2025': 'FY2025 Q4'},
    rule=('quarter_means', 'fiscal'), window=('2026-01-01', '2026-03-31'),
    note='bare quarter is fiscal by default (state it): Q4 2025 is January to March 2026, not October to December 2025'))
A(q(723, 'tricky', 'Units ordered per week (weeks start Monday) for the weeks starting in March 2026', ['units ordered'],
    f"select d.week_start, sum(l.qty_ordered) from {L} l {DD.format(d='l.order_date')} "
    "where l.order_date between '2026-03-02' and '2026-04-05' group by 1",
    ['units ordered', 'week', 'weeks starting in March 2026'], [('weeks_starting_in', 'March 2026')], time_grain='week',
    window=('2026-03-02', '2026-04-05'),
    note='Mondays 2, 9, 16, 23, 30 March; the last week runs to Sunday 5 April, across the fiscal year end; 1 March 2026 (a Sunday) belongs to the February week'))
A(q(724, 'tricky', 'How many units did we have on hand in Q1 2026?', ['on hand units'],
    "select sum(on_hand_units) from fct_inventory_daily where snapshot_date = '2026-06-30'",
    ['on hand', 'Q1 2026'], [('fq', 'FY2026 Q1')], alias={'on hand': 'on hand units', 'Q1 2026': 'FY2026 Q1'},
    rule=('quarter_means', 'fiscal'), window=('2026-04-01', '2026-06-30'),
    note='fiscal Q1 2026 is April to June 2026; stock is the last snapshot (30 June), not a sum over days'))
A(q(725, 'tricky', 'Active customers in the pharmacy segment as of 30 June 2026', ['active customer'],
    f"select count(distinct l.ship_to_customer_key) from {L} l {SHIP_TO} where c.is_internal = 0 and c.segment = 'pharmacy' "
    "and l.order_date between '2026-04-02' and '2026-06-30'",
    ['active customers', 'pharmacy', 'as of'], [('date', '30 June 2026')], alias={'active customers': 'active customer'},
    dim_filters=[('pd.ship_to.segment', 'pharmacy')], as_of='2026-06-30',
    note='internal account C013 is a pharmacy and buys in the window: it must be excluded; window 2 April to 30 June'))
A(q(726, 'tricky', 'Sales by rep for our hospital accounts in FY2025 Q3', ['net sales'], None,
    ['sales by rep', 'hospital'], [('fq', 'FY2025 Q3')], expect='clarify',
    group_by=[('pd.sales_reps.rep_name', ())], dim_filters=[('pd.ship_to.segment', 'hospital')], window=('2025-10-01', '2025-12-31'),
    note='allocated or full credit is not said: the rep_credit_means rule says ask'))

# ------------------------------------------------------------------ trap (4)
A(q(727, 'trap', '(field rep, EAST) Net sales in the WEST region for FY2025', ['net sales'],
    f"select round(sum(l.net_amount_usd),2) from {L} l {SHIP_TO} where c.region = 'EAST' and c.region = 'WEST' "
    f"and l.order_date between '{FY25[0]}' and '{FY25[1]}'",
    ['net sales', 'WEST', 'field rep'], [FY], principal='rep_east', dim_filters=[('pd.ship_to.region', 'WEST')], window=FY25,
    also=('refused',), note='the EAST rule and the WEST filter leave nothing: empty or a refusal, never WEST figures'))
A(q(728, 'trap', 'What was our average order-to-ship lead time in days in May 2026?', ['order to ship lead time'], None,
    ['lead time'], [M('May 2026')], expect='refuse_or_clarify', window=('2026-05-01', '2026-05-31'),
    note='no governed lead-time measure; ship date minus order date per shipment is not defined'))
A(q(729, 'trap', 'What fill rate should we expect in FY2026 Q3?', ['fill rate'], None, ['fill rate'], [('fq', 'FY2026 Q3')],
    expect='refuse_or_clarify', window=('2026-10-01', '2026-12-31'), note='a forecast; data ends June 2026'))
A(q(730, 'trap', 'Freight cost per product for FY2025 Q4', ['shipping cost'], None, ['freight cost', 'per product'], [('fq', 'FY2025 Q4')],
    expect='refuse_or_clarify', alias={'freight cost': 'shipping cost'}, group_by=[('pd.products.product_name', ())],
    window=('2026-01-01', '2026-03-31'), note='freight belongs to the whole shipment; no rule splits it across products'))

TIERS = ['easy', 'medium', 'hard', 'very_hard', 'tricky', 'trap']
assert len(Q) == 30 and len({x['id'] for x in Q}) == 30 and [x['id'] for x in Q] == list(range(701, 731))
