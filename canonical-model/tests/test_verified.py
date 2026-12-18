"""Tests for the canonical verified-query format (verified.py and
knowledge.VerifiedQuery): periods, parameters, near misses, result columns,
plans, tests kept outside the VQ (VQTestSuite), signatures, the no-redundancy rules and card size."""
import pathlib
import sys
from datetime import date, datetime, timezone

import pytest
from pydantic import ValidationError

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from canonical_model import knowledge as K  # noqa: E402
from canonical_model import verified as V  # noqa: E402

T0 = datetime(2026, 7, 1, 8, 0, tzinfo=timezone.utc)
NOW = date(2026, 6, 30)


def certified():
    return {"owner": "u1", "lifecycle": {"status": "certified"},
            "authorship": {"approvals": [{"by": {"principal": "u2"}, "at": T0}]}}


def sign(vq_kwargs, **verif):
    """Build a draft, hash it, and return a certified copy signed over it."""
    draft = K.VerifiedQuery(**vq_kwargs)
    v = {"verified_by": {"principal": "u2"}, "verified_at": T0, "content_hash": draft.content_hash(),
         "definitions_hash": "0" * 64, **verif}
    return K.VerifiedQuery(**vq_kwargs, stewardship=certified(), verification=v)


def ref(t):
    return {"kind": "semantic_ref", "target": t}


def param(name):
    return {"kind": "parameter", "style": "named", "name": name, "prefix": ":"}


def period_filter(p, col="order_date"):
    return {"predicate": {"kind": "between", "value": ref(col), "low": param(f"{p}_start"), "high": param(f"{p}_end")}}


SIMPLE = dict(
    name="net_sales_by_region", question="What were net sales by region?",
    description="Net sales (canonical) per ship-to region for one period, internal accounts included.",
    semantic_query={"measures": [ref("pd.order_lines.net_sales")], "group_by": [ref("pd.ship_to.region")],
                    "filters": [period_filter("period")]},
    parameters=[{"name": "period", "type": "period", "grains": ["year", "quarter", "month", "fiscal_year"],
                 "default": "last_full_month", "binds": "pd.order_lines.order_date"}],
    decisions=[{"rule": "pd.customer_means", "candidate": "ship_to"}],
    not_for=[{"phrase": "gross sales", "reason": "this is net of discounts", "instead": "pd.order_lines.gross_sales"}],
    caveats=["Includes internal accounts."],
)

SQL_TEXT = """SELECT carrier, AVG(julianday(ship_date) - julianday(order_date)) AS days_to_ship
FROM fct_shipment s JOIN fct_order o USING (order_id)
WHERE o.order_date BETWEEN :period_start AND :period_end AND {{filter:carrier:carrier}}
GROUP BY carrier ORDER BY carrier"""

SQLVQ = dict(
    name="days_to_ship_by_carrier", question="How many days from order to shipment, by carrier?",
    sql=[{"text": SQL_TEXT, "dialect": "sqlite"}],
    parameters=[{"name": "period", "type": "period", "grains": ["year", "month", "span"], "default": "last_full_month"},
                {"name": "carrier", "type": "member", "binds": "pd.shipments.carrier", "default": "all", "multiple": True}],
    result=[{"name": "carrier", "ref": "pd.shipments.carrier"},
            {"name": "days_to_ship", "meaning": "average days from order date to ship date", "unit": "day", "adds_up": "no"}],
)
SIMPLE_TEST = {"query": "net_sales_by_region", "name": "fy2025", "bindings": [{"parameter": "period", "value": "FY2025"}],
               "now": NOW, "rows": [["EAST", 1.0], ["WEST", 2.0]]}


# --------------------------------------------------------------------------- periods

@pytest.mark.parametrize("value,expected", [
    ("2025", (date(2025, 1, 1), date(2025, 12, 31))),
    ("2025-Q3", (date(2025, 7, 1), date(2025, 9, 30))),
    ("2026-02", (date(2026, 2, 1), date(2026, 2, 28))),
    ("FY2025", (date(2025, 4, 1), date(2026, 3, 31))),
    ("FY2025-Q4", (date(2026, 1, 1), date(2026, 3, 31))),
    ("fytd", (date(2026, 4, 1), NOW)),
    ("fqtd", (date(2026, 4, 1), NOW)),
    ("last_full_fiscal_year", (date(2025, 4, 1), date(2026, 3, 31))),
    # now is the last day the data covers: a period ending on it is full
    ("last_full_fiscal_quarter", (date(2026, 4, 1), date(2026, 6, 30))),
    ("last_full_month", (date(2026, 6, 1), date(2026, 6, 30))),
    ("last_full_quarter", (date(2026, 4, 1), date(2026, 6, 30))),
    ("trailing_3_months", (date(2026, 4, 1), date(2026, 6, 30))),
    ("trailing_28_days", (date(2026, 6, 3), NOW)),
    ("mtd", (date(2026, 6, 1), NOW)),
    ("2025-03-10..2025-03-12", (date(2025, 3, 10), date(2025, 3, 12))),
])
def test_resolve_period(value, expected):
    assert V.resolve_period(value, NOW, fiscal_start_month=4) == expected


def test_last_full_periods_mid_period():
    d = date(2026, 6, 29)
    assert V.resolve_period("last_full_month", d) == (date(2026, 5, 1), date(2026, 5, 31))
    assert V.resolve_period("last_full_fiscal_quarter", d, fiscal_start_month=4) == (date(2026, 1, 1), date(2026, 3, 31))
    assert V.resolve_period("trailing_3_months", d) == (date(2026, 3, 1), date(2026, 5, 31))
    assert V.resolve_period("last_full_week", date(2026, 6, 28)) == (date(2026, 6, 22), date(2026, 6, 28))


def test_week_periods_follow_the_calendar():
    # 2026-06-30 is a Tuesday; weeks start Monday (0) or Sunday (6)
    assert V.resolve_period("wtd", NOW, week_start=0) == (date(2026, 6, 29), NOW)
    assert V.resolve_period("wtd", NOW, week_start=6) == (date(2026, 6, 28), NOW)
    assert V.resolve_period("last_full_week", NOW, week_start=0) == (date(2026, 6, 22), date(2026, 6, 28))


@pytest.mark.parametrize("bad", ["2025-13", "2025-03-12..2025-03-10", "next_month", "FY25", "trailing_0_days"])
def test_bad_periods_refused(bad):
    with pytest.raises(ValueError):
        V.resolve_period(bad, NOW)


def test_period_grains():
    assert [V.period_grain(x) for x in ("2025", "FY2025", "2025-Q1", "2025-01", "fytd", "today", "trailing_3_months",
                                        "2025-01-01..2025-01-31")] == \
        ["year", "fiscal_year", "quarter", "month", "to_date", "day", "trailing", "span"]


def test_shift_period():
    month = (date(2026, 5, 1), date(2026, 5, 31))
    assert V.shift_period(month, "prior_period") == (date(2026, 4, 1), date(2026, 4, 30))
    assert V.shift_period(month, "prior_year") == (date(2025, 5, 1), date(2025, 5, 31))
    leap = (date(2024, 2, 1), date(2024, 2, 29))
    assert V.shift_period(leap, "prior_year") == (date(2023, 2, 1), date(2023, 2, 28))
    q = (date(2026, 1, 1), date(2026, 3, 31))
    assert V.shift_period(q, "prior_period") == (date(2025, 10, 1), date(2025, 12, 31))
    days = (date(2026, 6, 10), date(2026, 6, 16))
    assert V.shift_period(days, "prior_period") == (date(2026, 6, 3), date(2026, 6, 9))


# --------------------------------------------------------------------------- parameters

def test_parameter_rules():
    P = V.VQParameter
    assert P(name="n", type="limit", default=10, minimum=1, maximum=50, ties="included").sql_names == ("n",)
    p = P(name="period", type="period", grains=["month"], comparison="prior_year")
    assert p.required and p.ask == "Which period?"
    assert p.sql_names == ("period_start", "period_end", "period_cmp_start", "period_cmp_end")
    assert p.check_value("2026-05") == [] and p.check_value("2026") != []
    for bad in [dict(name="r", type="member"),                                # member must bind a dimension
                dict(name="n", type="limit"),                                 # a limit says ties
                dict(name="n", type="number", ties="included"),               # only a limit has ties
                dict(name="x", type="number", grains=["month"]),
                dict(name="x", type="number", default="all"),                 # only members default to all
                dict(name="x", type="date", multiple=True),
                dict(name="r", type="member", binds="d", operator="gte"),
                dict(name="bad name", type="text"),
                dict(name="n", type="limit", ties="broken", default=0, minimum=1, maximum=5)]:
        with pytest.raises(ValidationError):
            P(**bad)
    p = P(name="p", type="period")                                    # no grains listed: every grain but to_date
    assert p.check_value("2026-Q1") == [] and p.check_value("trailing_3_months") == [] and p.check_value("mtd")
    m = P(name="region", type="member", binds="pd.ship_to.region", default="all", multiple=True)
    assert m.check_value(("EAST", "WEST")) == [] and m.check_value("all") == []
    assert P(name="region", type="member", binds="d").check_value(("A", "B")) == ["region takes one value"]


def test_small_parts_state_one_thing():
    with pytest.raises(ValidationError, match="exactly one"):
        V.NearMiss(phrase="x", reason="y")
    with pytest.raises(ValidationError, match="exactly one"):
        V.NearMiss(phrase="x", reason="y", instead="m", do="ask")
    with pytest.raises(ValidationError, match="exactly one"):
        V.ResultColumn(name="c")
    with pytest.raises(ValidationError, match="do not restate"):
        V.ResultColumn(name="c", ref="m", unit="USD")
    with pytest.raises(ValidationError, match="add up"):
        V.ResultColumn(name="c", meaning="m", unit="USD")
    with pytest.raises(ValidationError, match="not both"):
        V.ResultColumn(name="c", meaning="m", unit="USD", unit_from="cur", adds_up="yes")
    with pytest.raises(ValidationError, match="exactly one"):
        V.VQTestCase(query="q", name="g", now=NOW)
    with pytest.raises(ValidationError, match="exactly one"):
        V.ParamBinding(parameter="p")
    with pytest.raises(ValidationError, match="exactly one"):
        V.VQStep(name="s", purpose="p")


# --------------------------------------------------------------------------- plans

def _step(name, sql, **kw):
    return V.VQStep(name=name, purpose=f"{name} step", sql=[{"text": sql}], **kw)


def test_plan_order_and_assembly():
    steps = (_step("firsts", "SELECT customer, MIN(order_date) AS first_day FROM fct_order GROUP BY customer"),
             _step("cohorts", "SELECT substr(first_day,1,7) AS cohort, customer FROM firsts"),
             _step("final", "SELECT cohort, COUNT(*) AS n FROM cohorts c JOIN firsts f USING (customer) GROUP BY cohort"))
    assert V.step_reads(steps) == {"firsts": set(), "cohorts": {"firsts"}, "final": {"cohorts", "firsts"}}
    assert V.plan_order(steps) == ["firsts", "cohorts", "final"]
    sql = V.assemble_plan_sql(steps)
    assert sql.startswith("WITH firsts AS (") and sql.rstrip().endswith("GROUP BY cohort")
    import sqlite3
    con = sqlite3.connect(":memory:")
    con.execute("CREATE TABLE fct_order (customer TEXT, order_date TEXT)")
    con.executemany("INSERT INTO fct_order VALUES (?, ?)", [("a", "2025-01-02"), ("b", "2025-02-03"), ("a", "2025-03-01")])
    assert con.execute(sql).fetchall() == [("2025-01", 1), ("2025-02", 1)]


def test_plan_errors():
    with pytest.raises(ValueError, match="not listed before"):
        V.plan_order((_step("a", "SELECT * FROM b"), _step("b", "SELECT 1 AS x")))
    with pytest.raises(ValueError, match="one final step"):
        V.plan_order((_step("a", "SELECT 1 AS x"), _step("b", "SELECT 2 AS y")))
    with pytest.raises(ValueError, match="repeat"):
        V.plan_order((_step("a", "SELECT 1 AS x"), _step("a", "SELECT * FROM a")))
    # a recursive step reads itself, which is fine
    rec = (_step("days", "SELECT date('2025-01-01') AS d UNION ALL SELECT date(d, '+1 day') FROM days WHERE d < '2025-01-03'",
                 recursive=True), _step("final", "SELECT COUNT(*) AS n FROM days"))
    sql = V.assemble_plan_sql(rec)
    assert sql.startswith("WITH RECURSIVE")
    import sqlite3
    assert sqlite3.connect(":memory:").execute(sql).fetchone() == (3,)
    with pytest.raises(ValueError, match="compile it first"):
        V.assemble_plan_sql((V.VQStep(name="g", purpose="governed", semantic_query={"measures": [ref("m")]}),
                             _step("final", "SELECT * FROM g")))


def test_hooks_and_placeholders():
    t = "SELECT c.e FROM t c WHERE {{filter:region:c.region}} AND x = ':nope' AND d >= :p_start"
    assert V.placeholders(t) == {"p_start"}
    assert V.hooks(t) == [("filter", "region", "c.region")]
    # security is not written in SQL: an access hook is an unknown hook
    assert V.hooks("SELECT 1 WHERE {{rls:reps_region:c.region}}") == []
    assert V.placeholders("SELECT a::int FROM t") == set()


# --------------------------------------------------------------------------- the verified query

def test_simple_governed_vq_signs_and_derives():
    vq = sign(SIMPLE)
    assert vq.structured and vq.mode == "semantic" and vq.width() == 2
    c = vq.concepts()
    assert [r.ref for r in c["measures"]] == ["pd.order_lines.net_sales"]
    assert [r.ref for r in c["dimensions"]] == ["pd.ship_to.region"]
    assert vq.used_names() == {"period_start", "period_end"}


def test_changed_after_signing_loads_but_is_not_current():
    vq = sign(SIMPLE)
    assert vq.signed_content_current
    data = vq.model_dump(mode="json", exclude_none=True)
    data["caveats"] = ["Excludes internal accounts."]
    edited = K.VerifiedQuery(**data)              # one edit never breaks the catalog ...
    assert not edited.signed_content_current      # ... but the VQ is no longer signed (finding VQ05, not served)
    # stewardship and id are outside the hash; paraphrases are signed (they are answered straight away)
    data = vq.model_dump(mode="json", exclude_none=True)
    data["stewardship"]["owner"] = "u3"
    assert K.VerifiedQuery(**data).signed_content_current
    data["paraphrases"] = list(data.get("paraphrases", [])) + ["regional net sales"]
    assert not K.VerifiedQuery(**data).signed_content_current


def test_content_hash_ignores_defaults():
    vq = K.VerifiedQuery(**SIMPLE)
    data = vq.model_dump(mode="json", exclude_none=True)
    data["onboarding"] = False                    # a default written out does not change the hash
    assert K.VerifiedQuery(**data).content_hash() == vq.content_hash()


def test_certified_structured_vq_needs_its_parts():
    unsigned = dict(SIMPLE, stewardship=certified(), verification={"verified_by": {"principal": "u2"}, "verified_at": T0})
    with pytest.raises(ValidationError, match="content_hash"):
        K.VerifiedQuery(**unsigned)
    assert sign(SIMPLE).mode == "semantic"          # results are tests elsewhere, not a part to sign
    sql_no_result = {k: v for k, v in SQLVQ.items() if k != "result"}
    with pytest.raises(ValidationError, match="lacks result"):
        sign(sql_no_result)


def test_no_redundant_fields():
    # a governed query's result is derived: stating it is refused
    with pytest.raises(ValidationError, match="derived"):
        K.VerifiedQuery(**SIMPLE, result=[{"name": "region", "ref": "pd.ship_to.region"}])
    # v4 answer/uses next to structured parts would say the same thing twice
    with pytest.raises(ValidationError, match="v4 fields"):
        K.VerifiedQuery(**SIMPLE, uses=["pd.order_lines.net_sales"])
    # one answer, not two
    with pytest.raises(ValidationError, match="exactly one answer"):
        K.VerifiedQuery(**dict(SIMPLE, sql=[{"text": "SELECT 1"}]))
    # the fields that used to restate others are gone
    for gone in ("match", "intent", "because", "pinned_sql", "verified_against", "security", "presentation",
                 "version", "supersedes", "signed_fingerprint"):
        assert gone not in K.VerifiedQuery.model_fields


def test_sql_vq_parameters_must_match_the_text():
    assert sign(SQLVQ).mode == "sql"
    unused = dict(SQLVQ, parameters=SQLVQ["parameters"] + [{"name": "n", "type": "limit", "default": 5, "ties": "broken"}])
    with pytest.raises(ValidationError, match="never used"):
        K.VerifiedQuery(**unused)
    undeclared = dict(SQLVQ, sql=[{"text": SQL_TEXT + " LIMIT :n", "dialect": "sqlite"}])
    with pytest.raises(ValidationError, match="undeclared"):
        K.VerifiedQuery(**undeclared)
    plain = SQL_TEXT.replace("{{filter:carrier:carrier}}", "carrier = :carrier")
    with pytest.raises(ValidationError, match="filter:carrier"):
        K.VerifiedQuery(**dict(SQLVQ, sql=[{"text": plain, "dialect": "sqlite"}]))
    excl = SQL_TEXT.replace("BETWEEN :period_start AND :period_end", ">= :period_start AND o.order_date < :period_end_excl")
    assert K.VerifiedQuery(**dict(SQLVQ, sql=[{"text": excl, "dialect": "sqlite"}]))


def test_results_are_tests_outside_the_vq():
    assert "golden" not in K.VerifiedQuery.model_fields
    with pytest.raises(ValidationError):                       # a VQ cannot carry results
        K.VerifiedQuery(**SIMPLE, golden=[SIMPLE_TEST])
    vq = K.VerifiedQuery(**SIMPLE)
    assert "golden" not in vq.card() and "fy2025" not in vq.card() and "rows" not in vq.model_dump()
    ok = V.VQTestSuite(cases=[SIMPLE_TEST])
    assert ok.problems({vq.name: vq}) == [] and len(ok.for_query(vq.name)) == 1
    wide = V.VQTestSuite(cases=[dict(SIMPLE_TEST, rows=[["EAST", 1.0, 3]])])
    assert any("2 values" in m for m in wide.problems({vq.name: vq}))
    badp = V.VQTestSuite(cases=[dict(SIMPLE_TEST, bindings=[{"parameter": "period", "value": "2026-W01"}])])
    assert badp.problems({vq.name: vq})
    req = K.VerifiedQuery(**dict(SIMPLE, parameters=[dict(SIMPLE["parameters"][0], default=None)]))
    unbound = V.VQTestSuite(cases=[dict(SIMPLE_TEST, bindings=[])])
    assert any("unbound" in m for m in unbound.problems({req.name: req}))
    assert any("no verified query" in m for m in V.VQTestSuite(cases=[dict(SIMPLE_TEST, query="nope")]).problems({vq.name: vq}))
    rep2 = V.VQTestSuite(cases=[SIMPLE_TEST, SIMPLE_TEST])
    assert any("repeats" in m for m in rep2.problems({vq.name: vq}))


def test_plan_vq_with_reuse():
    plan = dict(
        name="cohort_retention", question="What share of each first-order cohort ordered again?",
        steps=[{"name": "firsts", "purpose": "first order day per customer", "reuse": "pd.customer_first_order",
                "bindings": [{"parameter": "as_of", "from_parameter": "as_of"}]},
               {"name": "final", "purpose": "share of each cohort with a later order",
                "sql": [{"text": "SELECT substr(f.first_day,1,7) AS cohort, AVG(EXISTS (SELECT 1 FROM fct_order o "
                                 "WHERE o.customer = f.customer AND o.order_date > f.first_day)) AS retained FROM firsts f "
                                 "GROUP BY 1 ORDER BY 1"}]}],
        parameters=[{"name": "as_of", "type": "date", "default": "today"}],
        result=[{"name": "cohort", "meaning": "month of the first order"},
                {"name": "retained", "meaning": "share of the cohort that ordered again", "unit": "ratio", "adds_up": "no"}])
    vq = sign(plan)
    assert vq.mode == "steps" and "Step 1 firsts" in vq.card() and "reuses" in vq.card()
    self_reuse = dict(plan, name="customer_first_order")
    with pytest.raises(ValidationError, match="itself"):
        K.VerifiedQuery(**self_reuse)


def test_v4_form_still_valid():
    v4 = K.VerifiedQuery(name="v", question="q", sql=[{"text": "SELECT 1"}],
                         answer={"value": 1}, uses=["m"])
    assert not v4.structured


def test_definition_fingerprint_ignores_labels():
    a = {"name": "m", "label": "Net sales", "expression": "SUM(x)", "stewardship": {"owner": "u1"}}
    b = dict(a, label="Net revenue", stewardship={"owner": "u9"})
    c = dict(a, expression="SUM(y)")
    assert V.definition_fingerprint(a) == V.definition_fingerprint(b) != V.definition_fingerprint(c)
    assert V.definitions_hash({"x": "1", "y": "2"}) == V.definitions_hash({"y": "2", "x": "1"})


def test_card_is_small():
    for kw in (SIMPLE, SQLVQ):
        vq = sign(kw)
        card = vq.card()
        assert ("Detail: " in card) == (kw is SQLVQ)   # a governed query needs no detail: its card says it all
        assert len(vq.hit()) / 4 < 40
        assert ("Detail: " in card) == (kw is SQLVQ)   # a governed query needs no detail
        assert "SELECT" not in card               # the SQL is detail on demand
    assert "carrier" in sign(SQLVQ).detail("sql")
    with pytest.raises(ValueError):
        sign(SIMPLE).detail("pins")


# --------------------------------------------------------------------------- round 5: the gaps closed

GROUPED = dict(
    name="net_sales_by_chosen_grouping", question="What were net sales by channel or month?",
    semantic_query={"measures": [ref("pd.order_lines.net_sales")], "filters": [period_filter("period")]},
    parameters=[{"name": "period", "type": "period", "default": "last_full_month"},
                {"name": "by", "type": "grouping", "choices": ["pd.order_lines.channel", "pd.bill_to.region"],
                 "grains": ["month", "quarter"]}])


def test_grouping_rules():
    vq = K.VerifiedQuery(**GROUPED)
    by = vq.grouping
    assert by.required and vq.output_names() == ["by", "net_sales"]
    assert by.choice("month") == ("grain", "month")
    assert by.choice("order_lines.channel") == ("dimension", "pd.order_lines.channel")
    assert by.choice("channel") is None and by.choice("region") is None      # a bare member could be another model's
    assert by.choice("week") is None
    assert "one of the groupings offered" in by.check_value("ship_to.region")[0]
    with pytest.raises(ValidationError, match="already groups by time"):
        K.VerifiedQuery(**dict(GROUPED, semantic_query=dict(GROUPED["semantic_query"], group_by=[
            {"kind": "semantic_ref", "target": "pd.order_lines.order_date", "grain": {"unit": "month"}}])))
    with pytest.raises(ValidationError):
        V.VQParameter(name="by", type="grouping", choices=["pd.ship_to.region"], binds="pd.ship_to.region")
    with pytest.raises(ValidationError, match="needs a governed query"):
        K.VerifiedQuery(**dict(SQLVQ, parameters=SQLVQ["parameters"] + [{"name": "by", "type": "grouping", "grains": ["month"]}]))


def test_small_counts_and_pivot_rules():
    counted = dict(SQLVQ, result=SQLVQ["result"] + [{"name": "n", "meaning": "orders", "unit": "order", "adds_up": "yes"}])
    with pytest.raises(ValidationError, match="not a result column"):
        K.VerifiedQuery(**dict(SQLVQ, small_counts={"column": "n", "minimum": 3}))
    with pytest.raises(ValidationError, match="one period of one grain"):   # a carrier filter and three grains
        K.VerifiedQuery(**dict(counted, small_counts={"column": "n", "minimum": 3}))
    one = dict(counted, parameters=[{"name": "period", "type": "period", "grains": ["month"]}],
               sql=[{"text": SQL_TEXT.replace(" AND {{filter:carrier:carrier}}", ""), "dialect": "sqlite"}])
    assert K.VerifiedQuery(**dict(one, small_counts={"column": "n", "minimum": 3})).small_counts.minimum == 3
    with pytest.raises(ValidationError, match="not a result column"):
        K.VerifiedQuery(**dict(SQLVQ, pivot={"column": "region", "value": "days_to_ship"}))
    with pytest.raises(ValidationError, match="spreads one column"):
        K.VerifiedQuery(**dict(SQLVQ, pivot={"column": "carrier", "value": "carrier"}))
    cols, rows = V.pivot_rows([("E", None, 1), ("E", "x", 2)], ["r", "c", "v"], V.Pivot(column="c", value="v"))
    assert cols == ["r", "x", "(none)"] and rows == [("E", 2, 1)]
    for bad, why in (([("E", "x", 1), ("E", "x", 2)], "two rows for one cell"),
                     ([("E", "r", 1)], "name a column twice"),
                     ([("E", 1, 1), ("E", "1", 2)], "name a column twice")):
        with pytest.raises(ValueError, match=why):
            V.pivot_rows(bad, ["r", "c", "v"], V.Pivot(column="c", value="v"))
    with pytest.raises(ValueError, match="at most 1"):
        V.pivot_rows([("E", "x", 1), ("E", "y", 2)], ["r", "c", "v"], V.Pivot(column="c", value="v", max_columns=1))


def test_parts_rules():
    steps = [{"name": "a", "purpose": "orders per carrier", "part": True,
              "sql": [{"text": "SELECT carrier, COUNT(*) AS n FROM fct_shipment GROUP BY 1"}],
              "result": [{"name": "carrier", "ref": "pd.shipments.carrier"},
                         {"name": "n", "meaning": "shipments", "unit": "shipment", "adds_up": "yes"}]},
             {"name": "b", "purpose": "all shipments", "sql": [{"text": "SELECT COUNT(*) AS n FROM fct_shipment"}]}]
    plan = dict(name="ship_overview", question="How many shipments, and per carrier?", steps=steps,
                result=[{"name": "n", "meaning": "shipments", "unit": "shipment", "adds_up": "yes"}])
    vq = K.VerifiedQuery(**plan)
    assert "Step 1 a (part)" in vq.card()
    with pytest.raises(ValidationError, match="final step is the answer"):
        K.VerifiedQuery(**dict(plan, steps=[steps[0], dict(steps[1], part=True, result=plan["result"])]))
    with pytest.raises(ValidationError, match="state its result"):
        K.VerifiedQuery(**dict(plan, steps=[{k: v for k, v in steps[0].items() if k != "result"}, steps[1]]))
    with pytest.raises(ValidationError, match="only a SQL part states its result"):
        K.VerifiedQuery(**dict(plan, steps=[dict(steps[0], part=False), steps[1]]))
    case = V.VQTestCase(query="ship_overview", name="x", now=NOW, part="b", row_count=1)
    assert any("not a part" in m for m in case.problems(vq))
    case = V.VQTestCase(query="ship_overview", name="x", now=NOW, part="a", rows=[["UPS"]])
    assert any("must have 2 values" in m for m in case.problems(vq))
