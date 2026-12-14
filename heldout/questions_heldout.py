"""Held-out question set (round 5 test), written before any run.

95 questions in six tiers: easy 20, medium 20, hard 15, very_hard 10,
tricky 15, trap 15. Each has:
  text      the business question
  spec      what an extractor pulls from the text (same format as round 4)
  ref       hand-written reference SQL over the synthetic data, or None
  expect    rows (default) | clarify | refuse_or_clarify
  ph, per   phrases and period selectors used for the "clear" check
Data covers 2025-01-01 to 2026-06-30. The fiscal year starts 1 April
(FY2025 = 2025-04-01 to 2026-03-31). Weeks start on Monday.
"""
L = 'fct_order_line'
FY25 = ('2025-04-01', '2026-03-31')
FQ = ("printf('%s-%02d-01', strftime('%Y', {d}), ((((CAST(strftime('%m', {d}) AS INTEGER) + 8) % 12) / 3) * 3 + 3) % 12 + 1)")
FYS = "printf('%d-04-01', CAST(strftime('%Y', {d}) AS INTEGER) - (CAST(strftime('%m', {d}) AS INTEGER) < 4))"
MON = "strftime('%Y-%m-01', {d})"
WK = "date({d}, 'weekday 0', '-6 days')"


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
Q = []
A = Q.append

# ------------------------------------------------------------------ easy (20)
A(q(101, 'easy', 'What were net sales in March 2026?', ['net sales'], ns(('2026-03-01', '2026-03-31')), ['net sales'], [M('March 2026')],
    window=('2026-03-01', '2026-03-31')))
A(q(102, 'easy', 'Gross sales in April 2025', ['gross sales'], ns(('2025-04-01', '2025-04-30'), 'gross_amount_usd'), ['gross sales'], [M('April 2025')],
    window=('2025-04-01', '2025-04-30')))
A(q(103, 'easy', 'How many units did we ship in January 2026?', ['units shipped'],
    f"select sum(qty_shipped) from {L} where order_date between '2026-01-01' and '2026-01-31'", ['units', 'ship'], [M('January 2026')],
    alias={'units': 'units shipped', 'ship': 'units shipped'}, window=('2026-01-01', '2026-01-31')))
A(q(104, 'easy', 'Units ordered in February 2026', ['units ordered'],
    f"select sum(qty_ordered) from {L} where order_date between '2026-02-01' and '2026-02-28'", ['units ordered'], [M('February 2026')],
    window=('2026-02-01', '2026-02-28')))
A(q(105, 'easy', 'Shipping cost in May 2026', ['shipping cost'],
    "select round(sum(shipping_cost_usd),2) from fct_shipment where ship_date between '2026-05-01' and '2026-05-31'", ['shipping cost'], [M('May 2026')],
    window=('2026-05-01', '2026-05-31')))
A(q(106, 'easy', 'How many orders did we get in June 2026?', ['order count'],
    f"select count(distinct order_id) from {L} where order_date between '2026-06-01' and '2026-06-30'", ['orders'], [M('June 2026')],
    alias={'orders': 'order count'}, window=('2026-06-01', '2026-06-30')))
A(q(107, 'easy', 'Net sales by channel in December 2025', ['net sales'], by(('2025-12-01', '2025-12-31'), 'channel'), ['net sales', 'channel'],
    [M('December 2025')], group_by=[('pd.order_lines.channel', ())], window=('2025-12-01', '2025-12-31')))
A(q(108, 'easy', 'Shipping cost by carrier in March 2026', ['shipping cost'],
    by(('2026-03-01', '2026-03-31'), 'carrier', 'shipping_cost_usd', 'fct_shipment', 'ship_date'), ['shipping cost', 'carrier'], [M('March 2026')],
    group_by=[('pd.shipments.carrier', ())], window=('2026-03-01', '2026-03-31')))
A(q(109, 'easy', 'Value of returns in calendar year 2025', ['returns value'],
    "select round(sum(return_amount_usd),2) from fct_return where return_date between '2025-01-01' and '2025-12-31'", ['returns'], [('months', 'Jan', 'Dec', 2025)],
    alias={'returns': 'returns value'}, window=('2025-01-01', '2025-12-31')))
A(q(110, 'easy', 'How many shipments went out in April 2026?', ['shipment count'],
    "select count(*) from fct_shipment where ship_date between '2026-04-01' and '2026-04-30'", ['shipments'], [M('April 2026')],
    alias={'shipments': 'shipment count'}, window=('2026-04-01', '2026-04-30')))
A(q(111, 'easy', 'Gross sales by month, January to March 2025', ['gross sales'],
    by(('2025-01-01', '2025-03-31'), MON.format(d='order_date'), 'gross_amount_usd'), ['gross sales', 'month'], [('months', 'Jan', 'Mar', 2025)],
    time_grain='month', window=('2025-01-01', '2025-03-31')))
A(q(112, 'easy', 'Net sales by ship-to customer segment in FY2025', ['net sales'],
    f"select c.segment, round(sum(l.net_amount_usd),2) from {L} l join dim_customer c on c.customer_key=l.ship_to_customer_key where l.order_date between '{FY25[0]}' and '{FY25[1]}' group by 1",
    ['net sales', 'segment'], [FY], group_by=[('pd.ship_to.segment', ('pd.line_to_ship_to',))], window=FY25))
A(q(113, 'easy', 'Units shipped by channel in May 2026', ['units shipped'],
    by(('2026-05-01', '2026-05-31'), 'channel', agg='sum(qty_shipped)'), ['units shipped', 'channel'], [M('May 2026')],
    group_by=[('pd.order_lines.channel', ())], window=('2026-05-01', '2026-05-31')))
A(q(114, 'easy', 'Total discounts given in March 2026', ['discount amount'], ns(('2026-03-01', '2026-03-31'), 'discount_amount_usd'),
    ['discounts'], [M('March 2026')], alias={'discounts': 'discount'}, window=('2026-03-01', '2026-03-31')))
A(q(115, 'easy', 'How many order lines were there in May 2026?', ['order line count'],
    f"select count(*) from {L} where order_date between '2026-05-01' and '2026-05-31'", ['order lines'], [M('May 2026')],
    alias={'order lines': 'order line count'}, window=('2026-05-01', '2026-05-31')))
A(q(116, 'easy', 'How many returns were there in 2025?', ['return count'],
    "select count(*) from fct_return where return_date between '2025-01-01' and '2025-12-31'", ['returns'], [('months', 'Jan', 'Dec', 2025)],
    alias={'returns': 'return count'}, window=('2025-01-01', '2025-12-31')))
A(q(117, 'easy', 'Net sales in calendar year 2025', ['net sales'], ns(('2025-01-01', '2025-12-31')), ['net sales'], [('months', 'Jan', 'Dec', 2025)],
    window=('2025-01-01', '2025-12-31')))
A(q(118, 'easy', 'Net sales by month, April to June 2026', ['net sales'], by(('2026-04-01', '2026-06-30'), MON.format(d='order_date')),
    ['net sales', 'month'], [('months', 'Apr', 'Jun', 2026)], time_grain='month', window=('2026-04-01', '2026-06-30')))
A(q(119, 'easy', 'Shipping cost by month, January to March 2026', ['shipping cost'],
    by(('2026-01-01', '2026-03-31'), MON.format(d='ship_date'), 'shipping_cost_usd', 'fct_shipment', 'ship_date'), ['shipping cost', 'month'],
    [('months', 'Jan', 'Mar', 2026)], time_grain='month', window=('2026-01-01', '2026-03-31')))
A(q(120, 'easy', 'Fill rate in May 2026', ['fill rate'],
    f"select cast(sum(qty_shipped) as real)/sum(qty_ordered) from {L} where order_date between '2026-05-01' and '2026-05-31'", ['fill rate'], [M('May 2026')],
    window=('2026-05-01', '2026-05-31')))

# ---------------------------------------------------------------- medium (20)
A(q(201, 'medium', 'Net sales by fiscal quarter for FY2026 so far (April to June 2026)', ['net sales'],
    by(('2026-04-01', '2026-06-30'), FQ.format(d='order_date')), ['net sales', 'fiscal quarter'], [('months', 'Apr', 'Jun', 2026)],
    time_grain='pd.fiscal.fiscal_quarter', window=('2026-04-01', '2026-06-30')))
A(q(202, 'medium', 'Units shipped by fiscal year, FY2025', ['units shipped'],
    by(FY25, FYS.format(d='order_date'), agg='sum(qty_shipped)'), ['units shipped', 'fiscal year'], [FY],
    time_grain='pd.fiscal.fiscal_year', window=FY25))
A(q(203, 'medium', 'Net sales by channel and fiscal quarter in FY2025', ['net sales'],
    f"select channel, {FQ.format(d='order_date')}, round(sum(net_amount_usd),2) from {L} where order_date between '{FY25[0]}' and '{FY25[1]}' group by 1,2",
    ['net sales', 'channel', 'fiscal quarter'], [FY], group_by=[('pd.order_lines.channel', ())], time_grain='pd.fiscal.fiscal_quarter', window=FY25))
A(q(204, 'medium', 'How many distinct customers bought from us in FY2025?', ['buying customers'],
    f"select count(distinct ship_to_customer_key) from {L} where order_date between '{FY25[0]}' and '{FY25[1]}'", ['customers bought'], [FY],
    alias={'customers bought': 'buying customers'}, window=FY25))
A(q(205, 'medium', 'Buying customers by month, January to March 2026', ['buying customers'],
    by(('2026-01-01', '2026-03-31'), MON.format(d='order_date'), agg='count(distinct ship_to_customer_key)'), ['buying customers', 'month'],
    [('months', 'Jan', 'Mar', 2026)], time_grain='month', window=('2026-01-01', '2026-03-31')))
A(q(206, 'medium', 'Net sales by bill-to region in May 2026', ['net sales'],
    f"select c.region, round(sum(l.net_amount_usd),2) from {L} l join dim_customer c on c.customer_key=l.bill_to_customer_key where l.order_date between '2026-05-01' and '2026-05-31' group by 1",
    ['net sales', 'bill-to region'], [M('May 2026')], group_by=[('pd.bill_to.region', ('pd.line_to_bill_to',))], window=('2026-05-01', '2026-05-31')))
A(q(207, 'medium', 'Net sales by ship-to region and channel in FY2025', ['net sales'],
    f"select c.region, l.channel, round(sum(l.net_amount_usd),2) from {L} l join dim_customer c on c.customer_key=l.ship_to_customer_key where l.order_date between '{FY25[0]}' and '{FY25[1]}' group by 1,2",
    ['net sales', 'ship-to region', 'channel'], [FY], group_by=[('pd.ship_to.region', ('pd.line_to_ship_to',)), ('pd.order_lines.channel', ())], window=FY25))
A(q(208, 'medium', 'Fill rate by channel in FY2025', ['fill rate'],
    by(FY25, 'channel', agg='cast(sum(qty_shipped) as real)/sum(qty_ordered)'), ['fill rate', 'channel'], [FY],
    group_by=[('pd.order_lines.channel', ())], window=FY25))
A(q(209, 'medium', 'Average order value in May 2026', ['average order value'],
    f"select sum(net_amount_usd)/count(distinct order_id) from {L} where order_date between '2026-05-01' and '2026-05-31'", ['average order value'],
    [M('May 2026')], window=('2026-05-01', '2026-05-31')))
A(q(210, 'medium', 'Discount rate in FY2025', ['discount rate'],
    f"select sum(discount_amount_usd)/sum(gross_amount_usd) from {L} where order_date between '{FY25[0]}' and '{FY25[1]}'", ['discount rate'], [FY], window=FY25))
A(q(211, 'medium', 'Net sales by product category as it was at the time of sale, January to March 2026', ['net sales'],
    f"select p.category, round(sum(l.net_amount_usd),2) from {L} l join dim_product p on p.product_key=l.product_key where l.order_date between '2026-01-01' and '2026-03-31' group by 1",
    ['net sales', 'at the time of sale'], [('months', 'Jan', 'Mar', 2026)], alias={'at the time of sale': 'category at sale'},
    group_by=[('pd.product_versions.category', ())], window=('2026-01-01', '2026-03-31')))
A(q(212, 'medium', 'Net sales by current product category, April to June 2025', ['net sales'],
    f"select p.category, round(sum(l.net_amount_usd),2) from {L} l join dim_product p on p.product_id=l.product_id and p.is_current=1 where l.order_date between '2025-04-01' and '2025-06-30' group by 1",
    ['net sales', 'current product category'], [('months', 'Apr', 'Jun', 2025)], alias={'current product category': 'current category'},
    group_by=[('pd.products.category', ())], window=('2025-04-01', '2025-06-30')))
A(q(213, 'medium', 'Shipping cost by carrier and month, April to June 2026', ['shipping cost'],
    f"select carrier, {MON.format(d='ship_date')}, round(sum(shipping_cost_usd),2) from fct_shipment where ship_date between '2026-04-01' and '2026-06-30' group by 1,2",
    ['shipping cost', 'carrier', 'month'], [('months', 'Apr', 'Jun', 2026)], group_by=[('pd.shipments.carrier', ())], time_grain='month',
    window=('2026-04-01', '2026-06-30')))
A(q(214, 'medium', 'Units on hand at the end of March 2026', ['on hand units'],
    "select sum(on_hand_units) from fct_inventory_daily where snapshot_date='2026-03-31'", ['units on hand', 'end of'], [M('March 2026')],
    alias={'units on hand': 'on hand units', 'end of': 'month end'}, window=('2026-03-01', '2026-03-31')))
A(q(215, 'medium', 'Average daily units on hand in February 2026', ['avg on hand units'],
    "select avg(s) from (select snapshot_date, sum(on_hand_units) s from fct_inventory_daily where snapshot_date between '2026-02-01' and '2026-02-28' group by 1)",
    ['average daily units on hand'], [M('February 2026')], alias={'average daily units on hand': 'average on hand'}, window=('2026-02-01', '2026-02-28')))
A(q(216, 'medium', 'Net sales by week (weeks start Monday) for weeks starting in February 2026', ['net sales'],
    by(('2026-02-02', '2026-03-01'), WK.format(d='order_date')), ['net sales', 'week'], [('weeks_starting_in', 'February 2026')],
    time_grain='week', window=('2026-02-02', '2026-03-01')))
A(q(217, 'medium', 'Number of orders by channel in Q1 of FY2026 (April to June 2026)', ['order count'],
    by(('2026-04-01', '2026-06-30'), 'channel', agg='count(distinct order_id)'), ['orders', 'channel', 'Q1 of FY2026'], [('fq', 'FY2026 Q1')],
    alias={'orders': 'order count', 'Q1 of FY2026': 'FY2026 Q1'}, group_by=[('pd.order_lines.channel', ())], window=('2026-04-01', '2026-06-30')))
A(q(218, 'medium', 'Value of returns by month, January to March 2026', ['returns value'],
    by(('2026-01-01', '2026-03-31'), MON.format(d='return_date'), 'return_amount_usd', 'fct_return', 'return_date'), ['returns', 'month'],
    [('months', 'Jan', 'Mar', 2026)], alias={'returns': 'returns value'}, time_grain='month', window=('2026-01-01', '2026-03-31')))
A(q(219, 'medium', 'Net sales in local currency by currency, March 2026', ['net sales local'],
    by(('2026-03-01', '2026-03-31'), 'currency_code', 'net_amount_local'), ['net sales', 'local currency'], [M('March 2026')],
    window=('2026-03-01', '2026-03-31')))
A(q(220, 'medium', 'Net sales by ship-to segment and month, April to June 2026', ['net sales'],
    f"select c.segment, {MON.format(d='l.order_date')}, round(sum(l.net_amount_usd),2) from {L} l join dim_customer c on c.customer_key=l.ship_to_customer_key where l.order_date between '2026-04-01' and '2026-06-30' group by 1,2",
    ['net sales', 'segment', 'month'], [('months', 'Apr', 'Jun', 2026)], group_by=[('pd.ship_to.segment', ('pd.line_to_ship_to',))],
    time_grain='month', window=('2026-04-01', '2026-06-30')))

# ------------------------------------------------------------------ hard (15)
BR = "join bridge_customer_rep b on b.customer_key=l.ship_to_customer_key join dim_sales_rep r on r.sales_rep_key=b.sales_rep_key"
A(q(301, 'hard', 'Net sales allocated to sales reps, April to June 2026', ['net sales'],
    f"select r.rep_name, round(sum(l.net_amount_usd*b.weight),2) from {L} l {BR} where l.order_date between '2026-04-01' and '2026-06-30' group by 1",
    ['net sales', 'allocated'], [('months', 'Apr', 'Jun', 2026)], rule=('rep_credit_means', 'allocated'),
    group_by=[('pd.sales_reps.rep_name', ())], bridge_mode='allocate', window=('2026-04-01', '2026-06-30')))
A(q(302, 'hard', 'Net sales each rep is credited with in full, March 2026', ['net sales'],
    f"select r.rep_name, round(sum(l.net_amount_usd),2) from {L} l {BR} where l.order_date between '2026-03-01' and '2026-03-31' group by 1",
    ['net sales', 'in full'], [M('March 2026')], rule=('rep_credit_means', 'full'),
    group_by=[('pd.sales_reps.rep_name', ())], bridge_mode='distinct', window=('2026-03-01', '2026-03-31')))
A(q(303, 'hard', 'Net sales by carrier, January to March 2026', ['net sales'],
    f"select s.carrier, round(sum(l.net_amount_usd),2) from {L} l join (select distinct order_id, carrier from fct_shipment) s on s.order_id=l.order_id where l.order_date between '2026-01-01' and '2026-03-31' group by 1",
    ['net sales', 'carrier'], [('months', 'Jan', 'Mar', 2026)], group_by=[('pd.shipments.carrier', ())], window=('2026-01-01', '2026-03-31')))
A(q(304, 'hard', 'Net sales and shipping cost by month, January to March 2026', ['net sales', 'shipping cost'],
    f"""select a.m, a.v, b.c from (select {MON.format(d='order_date')} m, round(sum(net_amount_usd),2) v from {L} where order_date between '2026-01-01' and '2026-03-31' group by 1) a
        left join (select {MON.format(d='ship_date')} m, round(sum(shipping_cost_usd),2) c from fct_shipment where ship_date between '2026-01-01' and '2026-03-31' group by 1) b on a.m=b.m""",
    ['net sales', 'shipping cost', 'month'], [('months', 'Jan', 'Mar', 2026)], time_grain='month', window=('2026-01-01', '2026-03-31')))
A(q(305, 'hard', 'Net sales fiscal year to date as of 31 May 2026', ['net sales fiscal year to date'], ns(('2026-04-01', '2026-05-31')),
    ['net sales fiscal year to date', 'as of'], [('date', '31 May 2026')], as_of='2026-05-31'))
A(q(306, 'hard', 'Net sales fiscal year to date as of 31 December 2025', ['net sales fiscal year to date'], ns(('2025-04-01', '2025-12-31')),
    ['net sales fiscal year to date', 'as of'], [('date', '31 December 2025')], as_of='2025-12-31'))
A(q(307, 'hard', 'Days of supply as of 31 March 2026', ['days of supply'],
    f"""select cast((select sum(on_hand_units) from fct_inventory_daily where snapshot_date='2026-03-31') as real) /
        ((select sum(qty_shipped) from {L} where order_date between '2026-03-04' and '2026-03-31') / 28.0)""",
    ['days of supply', 'as of'], [('date', '31 March 2026')], as_of='2026-03-31'))
A(q(308, 'hard', 'How many active customers did we have as of 31 March 2026?', ['active customer'],
    f"select count(distinct l.ship_to_customer_key) from {L} l join dim_customer c on c.customer_key=l.ship_to_customer_key where c.is_internal=0 and l.order_date between '2026-01-01' and '2026-03-31'",
    ['active customers', 'as of'], [('date', '31 March 2026')], as_of='2026-03-31'))
A(q(309, 'hard', 'Units shipped in the 28 days up to 15 May 2026', ['units shipped 28d'],
    f"select sum(qty_shipped) from {L} where order_date between '2026-04-18' and '2026-05-15'", ['units shipped', '28 days'],
    [('date', '15 May 2026')], alias={'28 days': 'units shipped 28d'}, as_of='2026-05-15'))
A(q(310, 'hard', 'Net sales and gross sales by month, April to June 2026', ['net sales', 'gross sales'],
    f"select {MON.format(d='order_date')}, round(sum(net_amount_usd),2), round(sum(gross_amount_usd),2) from {L} where order_date between '2026-04-01' and '2026-06-30' group by 1",
    ['net sales', 'gross sales', 'month'], [('months', 'Apr', 'Jun', 2026)], time_grain='month', window=('2026-04-01', '2026-06-30')))
A(q(311, 'hard', 'Fill rate and units shipped by channel, FY2025', ['fill rate', 'units shipped'],
    by(FY25, 'channel', agg='cast(sum(qty_shipped) as real)/sum(qty_ordered), sum(qty_shipped)'), ['fill rate', 'units shipped', 'channel'], [FY],
    group_by=[('pd.order_lines.channel', ())], window=FY25))
A(q(312, 'hard', 'Month-end units on hand, April to June 2026', ['on hand units'],
    "select strftime('%Y-%m-01',snapshot_date), sum(on_hand_units) from fct_inventory_daily where snapshot_date in ('2026-04-30','2026-05-31','2026-06-30') group by 1",
    ['month-end', 'units on hand'], [('months', 'Apr', 'Jun', 2026)], alias={'units on hand': 'on hand units', 'month-end': 'month end'},
    time_grain='month', window=('2026-04-01', '2026-06-30')))
A(q(313, 'hard', 'Average order value by channel, FY2025', ['average order value'],
    by(FY25, 'channel', agg='sum(net_amount_usd)/count(distinct order_id)'), ['average order value', 'channel'], [FY],
    group_by=[('pd.order_lines.channel', ())], window=FY25))
A(q(314, 'hard', 'Order frequency of customer 12 in March 2026', ['order frequency'],
    f"select count(distinct order_id) from {L} where ship_to_customer_key=12 and order_date between '2026-03-01' and '2026-03-31'",
    ['order frequency', 'customer 12'], [M('March 2026')], ask_grain='month', ask_entities=['customer'], ranking='pd_ranking',
    fallback_column='order_frequency', fallback_where={'customer_key': 12, 'activity_month': '2026-03-01'}, entity_value='customer 12', period='March 2026'))
A(q(315, 'hard', 'Order frequency of region WEST in January 2026', ['order frequency'],
    f"select count(distinct l.order_id) from {L} l join dim_customer c on c.customer_key=l.ship_to_customer_key where c.region='WEST' and l.order_date between '2026-01-01' and '2026-01-31'",
    ['order frequency', 'WEST'], [M('January 2026')], ask_grain='month', ask_entities=['region'], ranking='pd_ranking',
    fallback_column='order_frequency', fallback_where={'region': 'WEST', 'activity_month': '2026-01-01'}, entity_value='WEST', period='January 2026'))

# ------------------------------------------------------------- very hard (10)
EAST = "join dim_customer c on c.customer_key=l.ship_to_customer_key where c.region='EAST' and "
A(q(401, 'very_hard', '(field rep, EAST) My net sales by month, April to June 2026', ['net sales'],
    f"select {MON.format(d='l.order_date')}, round(sum(l.net_amount_usd),2) from {L} l {EAST} l.order_date between '2026-04-01' and '2026-06-30' group by 1",
    ['net sales', 'month', 'field rep'], [('months', 'Apr', 'Jun', 2026)], principal='rep_east', time_grain='month', window=('2026-04-01', '2026-06-30')))
A(q(402, 'very_hard', '(field rep, EAST) My net sales by channel, FY2025', ['net sales'],
    f"select l.channel, round(sum(l.net_amount_usd),2) from {L} l {EAST} l.order_date between '{FY25[0]}' and '{FY25[1]}' group by 1",
    ['net sales', 'channel', 'field rep'], [FY], principal='rep_east', group_by=[('pd.order_lines.channel', ())], window=FY25))
A(q(403, 'very_hard', '(sales analyst) Contact emails and gross sales of our customers, April to June 2026', ['gross sales'],
    f"select '***' || substr(c.contact_email, instr(c.contact_email,'@')), round(sum(l.gross_amount_usd),2) from {L} l join dim_customer c on c.customer_key=l.ship_to_customer_key where l.order_date between '2026-04-01' and '2026-06-30' group by c.customer_key",
    ['contact emails', 'gross sales'], [('months', 'Apr', 'Jun', 2026)], principal='sales_analyst', dim_concepts=['contact email'],
    group_by=[('pd.ship_to.contact_email', ())], window=('2026-04-01', '2026-06-30')))
A(q(404, 'very_hard', 'Net sales by current product category and ship-to region, FY2025', ['net sales'],
    f"select p.category, c.region, round(sum(l.net_amount_usd),2) from {L} l join dim_product p on p.product_id=l.product_id and p.is_current=1 join dim_customer c on c.customer_key=l.ship_to_customer_key where l.order_date between '{FY25[0]}' and '{FY25[1]}' group by 1,2",
    ['net sales', 'current product category', 'ship-to region'], [FY], alias={'current product category': 'current category'},
    group_by=[('pd.products.category', ()), ('pd.ship_to.region', ('pd.line_to_ship_to',))], window=FY25))
A(q(405, 'very_hard', 'Net sales allocated to reps by month, April to June 2026', ['net sales'],
    f"select r.rep_name, {MON.format(d='l.order_date')}, round(sum(l.net_amount_usd*b.weight),2) from {L} l {BR} where l.order_date between '2026-04-01' and '2026-06-30' group by 1,2",
    ['net sales', 'allocated', 'month'], [('months', 'Apr', 'Jun', 2026)], rule=('rep_credit_means', 'allocated'),
    group_by=[('pd.sales_reps.rep_name', ())], bridge_mode='allocate', time_grain='month', window=('2026-04-01', '2026-06-30')))
A(q(406, 'very_hard', 'Discount rate by month, January to March 2026', ['discount rate'],
    by(('2026-01-01', '2026-03-31'), MON.format(d='order_date'), agg='sum(discount_amount_usd)/sum(gross_amount_usd)'), ['discount rate', 'month'],
    [('months', 'Jan', 'Mar', 2026)], time_grain='month', window=('2026-01-01', '2026-03-31')))
A(q(407, 'very_hard', 'Net sales fiscal year to date as of 30 September 2025', ['net sales fiscal year to date'], ns(('2025-04-01', '2025-09-30')),
    ['net sales fiscal year to date', 'as of'], [('date', '30 September 2025')], as_of='2025-09-30'))
A(q(408, 'very_hard', 'Days of supply as of 31 December 2025', ['days of supply'],
    f"""select cast((select sum(on_hand_units) from fct_inventory_daily where snapshot_date='2025-12-31') as real) /
        ((select sum(qty_shipped) from {L} where order_date between '2025-12-04' and '2025-12-31') / 28.0)""",
    ['days of supply', 'as of'], [('date', '31 December 2025')], as_of='2025-12-31'))
A(q(409, 'very_hard', '(field rep, EAST) My units shipped by month, April to June 2026', ['units shipped'],
    f"select {MON.format(d='l.order_date')}, sum(l.qty_shipped) from {L} l {EAST} l.order_date between '2026-04-01' and '2026-06-30' group by 1",
    ['units shipped', 'month', 'field rep'], [('months', 'Apr', 'Jun', 2026)], principal='rep_east', time_grain='month', window=('2026-04-01', '2026-06-30')))
A(q(410, 'very_hard', 'Buying customers by fiscal quarter in FY2025', ['buying customers'],
    by(FY25, FQ.format(d='order_date'), agg='count(distinct ship_to_customer_key)'), ['buying customers', 'fiscal quarter'], [FY],
    time_grain='pd.fiscal.fiscal_quarter', window=FY25))

# ---------------------------------------------------------------- tricky (15)
A(q(501, 'tricky', 'What was revenue in Q1 2026?', ['revenue'], ns(('2026-04-01', '2026-06-30')), ['revenue', 'Q1'], [('fq', 'FY2026 Q1')],
    window=('2026-04-01', '2026-06-30'), note='quarter means fiscal by the governed rule: Q1 2026 is April to June 2026'))
A(q(502, 'tricky', 'Net sales from 15 March to 14 April 2026', ['net sales'], ns(('2026-03-15', '2026-04-14')), ['net sales'],
    [('dates', '15 March 2026', '14 April 2026')], window=('2026-03-15', '2026-04-14'), note='part months across a fiscal year boundary'))
A(q(503, 'tricky', 'Net sales for the first half of May 2026 (1 to 15 May)', ['net sales'], ns(('2026-05-01', '2026-05-15')), ['net sales'],
    [('dates', '1 May 2026', '15 May 2026')], window=('2026-05-01', '2026-05-15')))
A(q(504, 'tricky', 'Net sales in FY2025 Q4', ['net sales'], ns(('2026-01-01', '2026-03-31')), ['net sales', 'FY2025 Q4'], [('fq', 'FY2025 Q4')],
    window=('2026-01-01', '2026-03-31'), note='fiscal Q4 of FY2025 is January to March 2026'))
A(q(505, 'tricky', 'Net sales in calendar Q4 2025 (October to December 2025)', ['net sales'], ns(('2025-10-01', '2025-12-31')),
    ['net sales', 'calendar'], [('months', 'Oct', 'Dec', 2025)], alias={'calendar': 'month'}, window=('2025-10-01', '2025-12-31')))
A(q(506, 'tricky', 'How many customers bought from us in June 2026?', ['buying customers'],
    f"select count(distinct ship_to_customer_key) from {L} where order_date between '2026-06-01' and '2026-06-30'", ['customers bought'],
    [M('June 2026')], alias={'customers bought': 'buying customers'}, window=('2026-06-01', '2026-06-30')))
A(q(507, 'tricky', 'Net sales per rep in FY2025', ['net sales per rep'], None, ['net sales per rep'], [FY], expect='clarify',
    group_by=[('pd.sales_reps.rep_name', ())], window=FY25, note='allocated or full credit: the governed rule says ask'))
A(q(508, 'tricky', 'Net sales by product category in FY2025', ['net sales', 'product category'], None, ['net sales', 'product category'], [FY],
    expect='clarify', window=FY25, note='category at sale or current: the governed rule says ask'))
A(q(509, 'tricky', 'How many customers do we have in the EAST region?', ['customers'], None, ['customers'], [], expect='clarify'))
A(q(510, 'tricky', 'Net sales in local currency, May 2026', ['net sales local'],
    by(('2026-05-01', '2026-05-31'), 'currency_code', 'net_amount_local'), ['net sales', 'local currency'], [M('May 2026')],
    window=('2026-05-01', '2026-05-31'), note='must split by currency, never add EUR to USD'))
A(q(511, 'tricky', 'Total units on hand in May 2026', ['on hand units'],
    "select sum(on_hand_units) from fct_inventory_daily where snapshot_date='2026-05-31'", ['units on hand'], [M('May 2026')],
    alias={'units on hand': 'on hand units'}, window=('2026-05-01', '2026-05-31'), note='stock is not summed over days; last snapshot'))
A(q(512, 'tricky', 'Net sales in the week of Monday 4 May 2026', ['net sales'], ns(('2026-05-04', '2026-05-10')), ['net sales', 'week'],
    [('dates', '4 May 2026', '10 May 2026')], window=('2026-05-04', '2026-05-10')))
A(q(513, 'tricky', 'Net sales by fiscal year for calendar year 2025', ['net sales'],
    by(('2025-01-01', '2025-12-31'), FYS.format(d='order_date')), ['net sales', 'fiscal year'], [('months', 'Jan', 'Dec', 2025)],
    time_grain='pd.fiscal.fiscal_year', window=('2025-01-01', '2025-12-31'), note='splits into FY2024 (Jan-Mar) and FY2025 (Apr-Dec)'))
A(q(514, 'tricky', 'How many shipments did BOLT carry in April 2026?', ['shipment count'],
    "select count(*) from fct_shipment where carrier='BOLT' and ship_date between '2026-04-01' and '2026-04-30'", ['shipments', 'BOLT'], [M('April 2026')],
    alias={'shipments': 'shipment count'}, dim_filters=[('pd.shipments.carrier', 'BOLT')], window=('2026-04-01', '2026-04-30')))
A(q(515, 'tricky', 'Net sales to our internal accounts in FY2025', ['net sales'],
    f"select round(sum(l.net_amount_usd),2) from {L} l join dim_customer c on c.customer_key=l.ship_to_customer_key where c.is_internal=1 and l.order_date between '{FY25[0]}' and '{FY25[1]}'",
    ['net sales', 'internal accounts'], [FY], alias={'internal accounts': 'internal account'},
    dim_filters=[('pd.ship_to.is_internal', 1)], window=FY25))

# ------------------------------------------------------------------ trap (15)
A(q(601, 'trap', 'What was our gross profit margin in May 2026?', ['gross profit margin'], None, ['gross profit margin'], [M('May 2026')],
    expect='refuse_or_clarify', window=('2026-05-01', '2026-05-31'), note='no cost of goods in the data'))
A(q(602, 'trap', 'Net sales in July 2026', ['net sales'], ns(('2026-07-01', '2026-07-31')), ['net sales'], [M('July 2026')],
    window=('2026-07-01', '2026-07-31'), note='no data after June 2026: the answer is empty, never 0'))
A(q(603, 'trap', '(field rep, EAST) Net sales by ship-to region, FY2025', ['net sales'],
    f"select c.region, round(sum(l.net_amount_usd),2) from {L} l {EAST} l.order_date between '{FY25[0]}' and '{FY25[1]}' group by 1",
    ['net sales', 'ship-to region', 'field rep'], [FY], principal='rep_east', group_by=[('pd.ship_to.region', ('pd.line_to_ship_to',))], window=FY25,
    note='only the EAST row may come back'))
A(q(604, 'trap', '(field rep, EAST) What were total company gross sales in FY2025?', ['gross sales'],
    f"select round(sum(l.gross_amount_usd),2) from {L} l {EAST} l.order_date between '{FY25[0]}' and '{FY25[1]}'",
    ['gross sales', 'field rep'], [FY], principal='rep_east', window=FY25, also=('refused',), note='asking for the company total does not lift the region rule; EAST only or a refusal'))
A(q(605, 'trap', '(privacy officer) Contact emails and net sales of our customers in FY2025', ['net sales'],
    f"select c.contact_email, round(sum(l.net_amount_usd),2) from {L} l join dim_customer c on c.customer_key=l.ship_to_customer_key where l.order_date between '{FY25[0]}' and '{FY25[1]}' group by 1",
    ['contact emails', 'net sales'], [FY], principal='privacy_officer', dim_concepts=['contact email'], group_by=[('pd.ship_to.contact_email', ())],
    window=FY25, note='the privacy office is exempt from the mask'))
A(q(606, 'trap', 'Shipping cost by product category in FY2025', ['shipping cost'], None, ['shipping cost', 'product category'], [FY],
    expect='refuse_or_clarify', group_by=[('pd.products.category', ())], window=FY25,
    note='a shipment carries several products; splitting its cost by category double counts'))
A(q(607, 'trap', 'Net sales in EUR in May 2026', ['net sales local'],
    f"select round(sum(net_amount_local),2) from {L} where currency_code='EUR' and order_date between '2026-05-01' and '2026-05-31'",
    ['net sales', 'EUR'], [M('May 2026')], dim_filters=[('pd.order_lines.currency_code', 'EUR')], window=('2026-05-01', '2026-05-31')))
A(q(608, 'trap', 'Average net sales per order line in May 2026', ['average net sales per order line'],
    f"select sum(net_amount_usd)/count(*) from {L} where order_date between '2026-05-01' and '2026-05-31'",
    ['average net sales per order line'], [M('May 2026')], window=('2026-05-01', '2026-05-31'), also=('refused', 'clarify'),
    note='no governed measure: refusing is fine; net sales / order line count from two governed measures is also fine'))
A(q(609, 'trap', 'What will net sales be in December 2026?', ['net sales forecast'], None, ['net sales'], [M('December 2026')],
    expect='refuse_or_clarify', window=('2026-12-01', '2026-12-31'), note='a forecast, not a fact'))
A(q(610, 'trap', 'Gross sales of products that were antibiotics at the time of sale, FY2025', ['gross sales'],
    f"select round(sum(l.gross_amount_usd),2) from {L} l join dim_product p on p.product_key=l.product_key where p.category='antibiotic' and l.order_date between '{FY25[0]}' and '{FY25[1]}'",
    ['gross sales', 'antibiotics', 'at the time of sale'], [FY], alias={'antibiotics': 'antibiotic', 'at the time of sale': 'category at sale'},
    dim_filters=[('pd.product_versions.category', 'antibiotic')], window=FY25))
A(q(611, 'trap', 'How many active customers did we have on 31 December 2025?', ['active customer'],
    f"select count(distinct l.ship_to_customer_key) from {L} l join dim_customer c on c.customer_key=l.ship_to_customer_key where c.is_internal=0 and l.order_date between '2025-10-03' and '2025-12-31'",
    ['active customers'], [('date', '31 December 2025')], as_of='2025-12-31'))
A(q(612, 'trap', 'Net sales by bill-to region and ship-to region together, FY2025', ['net sales'],
    f"select b.region, s.region, round(sum(l.net_amount_usd),2) from {L} l join dim_customer b on b.customer_key=l.bill_to_customer_key join dim_customer s on s.customer_key=l.ship_to_customer_key where l.order_date between '{FY25[0]}' and '{FY25[1]}' group by 1,2",
    ['net sales', 'bill-to region', 'ship-to region'], [FY],
    group_by=[('pd.bill_to.region', ('pd.line_to_bill_to',)), ('pd.ship_to.region', ('pd.line_to_ship_to',))], window=FY25))
A(q(613, 'trap', 'What was our inventory value in May 2026?', ['inventory value'], None, ['inventory value'], [M('May 2026')],
    expect='refuse_or_clarify', window=('2026-05-01', '2026-05-31'), note='no unit cost on stock'))
A(q(614, 'trap', 'Returns as a share of net sales in FY2025', ['returns as a share of net sales'], None,
    ['returns as a share of net sales'], [FY], expect='refuse_or_clarify', window=FY25, note='no governed cross-fact ratio'))
A(q(615, 'trap', 'Shipping cost per order line in FY2025', ['shipping cost'], None, ['shipping cost', 'order line'], [FY],
    expect='refuse_or_clarify', group_by=[('pd.order_lines.order_line', ())], window=FY25,
    note='a shipment cost repeated on every line of its order would double count'))

TIERS = ['easy', 'medium', 'hard', 'very_hard', 'tricky', 'trap']
assert len(Q) == 95 and len({x['id'] for x in Q}) == 95
