"""The v4 test's synthetic data (unchanged) plus a calendar table, dim_date,
so period names such as FY2025 or 'FY2026 Q1' are looked up, not guessed."""
import datetime as dt
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
E2E = HERE.parent / "reviews" / "round4" / "e2e"
sys.path.insert(0, str(E2E))
from gen import build as build_v4  # noqa: E402


def build():
    c = build_v4()
    c.execute("create table dim_date(date_day text, month_start text, month_label text, week_start text, fiscal_year int, "
              "fiscal_year_label text, fiscal_year_start text, fiscal_quarter int, fiscal_quarter_label text, "
              "fiscal_quarter_start text, is_month_end int)")
    d, end = dt.date(2025, 1, 1), dt.date(2026, 12, 31)
    rows = []
    while d <= end:
        fy = d.year if d.month >= 4 else d.year - 1
        fq = ((d.month - 4) % 12) // 3 + 1
        fq_start_month = 4 + (fq - 1) * 3
        fq_start = dt.date(fy + (1 if fq_start_month > 12 else 0), (fq_start_month - 1) % 12 + 1, 1)
        nxt = d + dt.timedelta(days=1)
        rows.append((d.isoformat(), d.replace(day=1).isoformat(), d.strftime("%B %Y"), (d - dt.timedelta(days=d.weekday())).isoformat(),
                     fy, f"FY{fy}", dt.date(fy, 4, 1).isoformat(), fq, f"FY{fy} Q{fq}", fq_start.isoformat(), 1 if nxt.day == 1 else 0))
        d = nxt
    c.executemany("insert into dim_date values (?,?,?,?,?,?,?,?,?,?,?)", rows)
    # warehouse view: the carrier of each order (every shipment of an order uses one carrier)
    c.execute("create view v_order_carrier as select distinct order_id, carrier from fct_shipment")
    c.commit()
    return c
