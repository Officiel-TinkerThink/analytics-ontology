"""Synthetic pharma-distributor data in an in-memory sqlite DB (no real data)."""
import sqlite3, random, datetime as dt

def build():
    rnd = random.Random(42)
    c = sqlite3.connect(':memory:')
    x = c.execute
    x("create table dim_customer(customer_key int, customer_id text, customer_name text, region text, segment text, is_internal int, contact_email text)")
    x("create table dim_product(product_key int, product_id text, product_name text, category text, valid_from text, valid_to text, is_current int)")
    x("create table dim_sales_rep(sales_rep_key int, rep_name text)")
    x("create table bridge_customer_rep(customer_key int, sales_rep_key int, weight real)")
    x("create table fct_order(order_id int, order_date text, ship_to_customer_key int, bill_to_customer_key int)")
    x("create table fct_order_line(order_line_id int, order_id int, order_date text, product_key int, product_id text, ship_to_customer_key int, bill_to_customer_key int, channel text, currency_code text, qty_ordered int, qty_shipped int, gross_amount_usd real, discount_amount_usd real, net_amount_usd real, net_amount_local real)")
    x("create table fct_shipment(shipment_id int, order_id int, ship_date text, carrier text, shipping_cost_usd real)")
    x("create table fct_return(return_id int, order_line_id int, return_date text, return_amount_usd real)")
    x("create table fct_inventory_daily(snapshot_date text, product_id text, on_hand_units int)")
    regions = ['EAST', 'WEST', 'NORTH', 'SOUTH']
    domains = ['pharmacare.test', 'medshop.test', 'clinicnet.test', 'hosp.test']
    for k in range(1, 41):
        x("insert into dim_customer values (?,?,?,?,?,?,?)", (k, f'C{k:03d}', f'Customer {k}', regions[k % 4],
          ['hospital', 'pharmacy', 'clinic'][k % 3], 1 if k in (13, 26, 39) else 0, f'buyer{k}@{domains[k % 4]}'))
    cats = ['analgesic', 'antibiotic', 'cardio', 'oncology']
    pk = 0; versions = {}
    for p in range(1, 13):
        pid = f'P{p:02d}'; cat0 = cats[p % 4]
        if p % 3 == 0:   # category changed on 2025-10-01 (SCD2)
            pk += 1; x("insert into dim_product values (?,?,?,?,?,?,?)", (pk, pid, f'Product {p}', cat0, '2024-01-01', '2025-09-30', 0)); versions.setdefault(pid, []).append((pk, '2024-01-01', '2025-09-30'))
            pk += 1; x("insert into dim_product values (?,?,?,?,?,?,?)", (pk, pid, f'Product {p}', cats[(p + 1) % 4], '2025-10-01', '9999-12-31', 1)); versions[pid].append((pk, '2025-10-01', '9999-12-31'))
        else:
            pk += 1; x("insert into dim_product values (?,?,?,?,?,?,?)", (pk, pid, f'Product {p}', cat0, '2024-01-01', '9999-12-31', 1)); versions.setdefault(pid, []).append((pk, '2024-01-01', '9999-12-31'))
    for r in range(1, 7):
        x("insert into dim_sales_rep values (?,?)", (r, f'Rep {r}'))
    for k in range(1, 41):
        if k % 2:
            x("insert into bridge_customer_rep values (?,?,?)", (k, 1 + k % 6, 1.0))
        else:
            x("insert into bridge_customer_rep values (?,?,?)", (k, 1 + k % 6, 0.6))
            x("insert into bridge_customer_rep values (?,?,?)", (k, 1 + (k + 3) % 6, 0.4))
    eur_rate = {}
    d0 = dt.date(2025, 1, 1); d1 = dt.date(2026, 6, 30)
    m = d0
    while m <= d1:
        eur_rate[m.strftime('%Y-%m')] = round(1.05 + 0.01 * ((m.month * 7) % 5), 4)
        m = (m.replace(day=28) + dt.timedelta(days=4)).replace(day=1)
    ol = 0; sh = 0; rt = 0; oid = 0
    day = d0
    shipped_by_day = {}
    while day <= d1:
        for _ in range(rnd.randint(1, 5)):
            oid += 1
            st = rnd.randint(1, 40)
            bt = st if rnd.random() < 0.7 else 1 + (st + 10) % 40
            cur = 'EUR' if st % 10 in (2, 5, 8) else 'USD'
            ch = ['hospital', 'pharmacy', 'clinic'][st % 3]
            x("insert into fct_order values (?,?,?,?)", (oid, day.isoformat(), st, bt))
            for _l in range(rnd.randint(1, 4)):
                ol += 1
                pid = f'P{rnd.randint(1, 12):02d}'
                vkey = next(v[0] for v in versions[pid] if v[1] <= day.isoformat() <= v[2])
                q = rnd.choice([5, 10, 20, 50, 100, 200])
                qs = q if rnd.random() < 0.8 else rnd.randint(0, q)
                price = 3 + int(pid[1:]) * 1.5
                gross = round(q * price, 2); disc = round(gross * rnd.choice([0, 0, 0.05, 0.1]), 2); net = round(gross - disc, 2)
                rate = eur_rate[day.strftime('%Y-%m')] if cur == 'EUR' else 1.0
                local = round(net / rate, 2)
                x("insert into fct_order_line values (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", (ol, oid, day.isoformat(), vkey, pid, st, bt, ch, cur, q, qs, gross, disc, net, local))
                shipped_by_day[day] = shipped_by_day.get(day, 0) + qs
                if rnd.random() < 0.05:
                    rt += 1
                    x("insert into fct_return values (?,?,?,?)", (rt, ol, (day + dt.timedelta(days=rnd.randint(3, 20))).isoformat(), round(net * rnd.choice([0.2, 0.5, 1.0]), 2)))
            carrier = ['ACME', 'BOLT', 'CARGO'][oid % 3]
            for _s in range(1 if rnd.random() < 0.75 else 2):
                sh += 1
                x("insert into fct_shipment values (?,?,?,?,?)", (sh, oid, (day + dt.timedelta(days=rnd.randint(0, 3))).isoformat(), carrier, round(rnd.uniform(5, 40), 2)))
        day += dt.timedelta(days=1)
    day = d0
    while day <= d1:
        for p in range(1, 13):
            x("insert into fct_inventory_daily values (?,?,?)", (day.isoformat(), f'P{p:02d}', 500 + ((day.toordinal() * 37 + p * 101) % 900)))
        day += dt.timedelta(days=1)
    # derived physical copies, built from the canonical fact as the pipeline would
    x("""create table agg_net_sales_monthly as select strftime('%Y-%m-01', order_date) order_month, channel,
         round(sum(net_amount_usd),2) net_sales_usd, sum(qty_ordered) qty_ordered, sum(qty_shipped) qty_shipped
         from fct_order_line group by 1,2""")
    x("""create table gold_customer_monthly_activity as select ship_to_customer_key customer_key, strftime('%Y-%m-01', order_date) activity_month,
         count(distinct order_id) order_frequency, round(sum(net_amount_usd),2) net_sales_usd from fct_order_line group by 1,2""")
    x("""create table gold_region_monthly as select c.region, strftime('%Y-%m-01', l.order_date) activity_month,
         count(distinct l.order_id) order_frequency, round(sum(l.net_amount_usd),2) net_sales_usd
         from fct_order_line l join dim_customer c on c.customer_key = l.ship_to_customer_key group by 1,2""")
    x("""create table legacy_customer_activity as select o.ship_to_customer_key customer_key, strftime('%Y-%m-01', o.order_date) activity_month,
         count(s.shipment_id) order_frequency from fct_order o join fct_shipment s on s.order_id = o.order_id group by 1,2""")
    c.commit()
    return c

if __name__ == '__main__':
    c = build()
    for t in ['dim_customer','dim_product','fct_order','fct_order_line','fct_shipment','fct_return','fct_inventory_daily','agg_net_sales_monthly','gold_customer_monthly_activity']:
        print(t, c.execute(f'select count(*) from {t}').fetchone())
