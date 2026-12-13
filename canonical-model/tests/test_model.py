"""Model, versioning and facade tests for CAM v3 (FIXER's modules).

Each test states the finding or decision it proves (ids from the round-2
reports and /root/v3/notes/decisions_FIXER.md)."""
import copy
import dataclasses
import json
import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import jsonschema
import pytest
import yaml
from pydantic import ValidationError

from canonical_model import (API_VERSION, MODEL_VERSION, CanonicalDocument, Catalog, MigrationError, dump_document,
                             load_document, migrate)
from canonical_model import facade as F
from canonical_model import semantic as M
from canonical_model import sql as S
from canonical_model import versioning as V

EX = (ROOT / "examples" / "sales.yaml").read_text()
EDGE = (ROOT / "tests" / "fixtures" / "edge_v2.yaml").read_text()


@pytest.fixture(scope="module")
def doc():
    return load_document(EX)


@pytest.fixture(scope="module")
def cat(doc):
    return Catalog(doc)


@pytest.fixture(scope="module")
def edge():
    return Catalog(load_document(EDGE))


# -- example and schema -------------------------------------------------------

def test_versions():
    assert MODEL_VERSION == "4.0.0" and API_VERSION.startswith("3.")


def test_example_is_clean(cat):
    assert cat.check_references() == []          # D2-02 / M2-01: deep check over every link
    assert cat.check_project() == []


def test_round_trip_and_effective_values(doc):
    text = dump_document(doc)
    assert load_document(text) == doc
    data = yaml.safe_load(text)
    assert list(data)[0] == "model_version" and data["model_version"] == MODEL_VERSION   # J6 stamp
    # J6: a value equal to its default is still written (AggregateCall.distinct = false).
    assert "distinct: false" in text


def test_example_matches_json_schema():
    schema = json.loads((ROOT / "canonical-model.schema.json").read_text())
    jsonschema.validate(yaml.safe_load(EX), schema)


def test_every_kind_is_unique_and_present():
    """No two classes share a kind (J1, D2-05), across all FIXER modules."""
    import canonical_model.core as C
    kinds = {}
    for mod in (C, S, M, __import__("canonical_model.functions", fromlist=["x"])):
        for name, cls in vars(mod).items():
            if isinstance(cls, type) and cls.__module__ == mod.__name__ and hasattr(cls, "model_fields") \
                    and "kind" in cls.model_fields and isinstance(cls.model_fields["kind"].default, str):
                kinds.setdefault(cls.model_fields["kind"].default, set()).add(name)
    dup = {k: v for k, v in kinds.items() if len(v) > 1}
    assert not dup, dup


# -- versioning (D2-03, D2-04, J6) ---------------------------------------------

V2_DOC = {
    "model_version": "2.0.0",
    "queries": [{"name": "q", "sql": "select 1", "statements": [{"kind": "select_statement", "query": {
        "kind": "select",
        "select": [{"kind": "expression_item", "value": {"kind": "arithmetic", "op": "add", "operands": [
            {"kind": "column_ref", "column": "a"}, {"kind": "literal", "value": 1}]}}],
        "from_items": [{"kind": "values_ref", "rows": [[{"kind": "literal", "value": 1}]],
                        "alias": {"name": "v", "columns": ["a"]}}],
        "group_by": {"elements": [{"kind": "set", "values": [{"kind": "column_ref", "column": "a"}]}],
                     "with_totals": True},
        "extensions": [{"vendor": "acme", "content": {"kind": "arithmetic", "with_totals": True}}],
    }}]}],
}


def test_v2_to_v3_migration_reshapes_sql():
    new = migrate(copy.deepcopy(V2_DOC), target="3.0.0")
    assert new["model_version"] == "3.0.0"
    assert migrate(copy.deepcopy(V2_DOC))["model_version"] == "4.0.0"
    q = new["queries"][0]["statements"][0]["query"]
    assert q["select"][0]["value"]["kind"] == "operator"                     # D2-25
    assert q["from_items"][0]["kind"] == "derived_table"                     # J1: no ValuesRef
    assert q["from_items"][0]["query"]["kind"] == "values"
    assert q["group_by"]["elements"][0]["kind"] == "grouping_expr"           # S2-08: one-value set
    assert q["group_by"]["modifier"] == "totals"
    doc = CanonicalDocument.model_validate(new)
    assert isinstance(doc.queries[0].statements[0].query.from_items[0], S.DerivedTable)


def test_migration_never_enters_extension_bags():
    new = migrate(copy.deepcopy(V2_DOC))
    bag = new["queries"][0]["statements"][0]["query"]["extensions"][0]["content"]
    assert bag == {"kind": "arithmetic", "with_totals": True}                # D2-04


def test_missing_version_is_rejected_unless_assumed():
    d = copy.deepcopy(V2_DOC)
    del d["model_version"]
    with pytest.raises(MigrationError):
        migrate(d)
    assert migrate(d, assumed_version="2.0.0")["model_version"] == "4.0.0"


def test_v2_semantic_project_migrates_and_keeps_unslotted_data(edge):
    """The round-2 critic's v2 edge project loads; a v2 bridge (model name
    only) becomes explicit hops when one hop is unambiguous (M3-14), and the
    old keys are kept in the cam_v2 bag."""
    raw = migrate(yaml.safe_load(EDGE))
    rels = [r for p in raw["projects"] for r in p.get("relationships", [])]
    bridged = [r for r in rels if isinstance(r.get("bridge"), dict)]
    assert bridged and all(h["model"] == "edge.account_holders" for r in bridged for h in r["bridge"]["hops"])
    assert all(any(e.get("vendor") == "cam_v2" and "keys" in e["content"] for e in r.get("extensions", []))
               for r in bridged)


def test_newer_file_is_rejected():
    with pytest.raises(MigrationError):
        migrate({"model_version": "9.0.0"})


def test_change_rules():
    assert V.required_bump(["add_optional_field", "edit_docs"]) == "minor"
    assert V.required_bump(["add_open_enum_member"]) == "minor"
    assert V.required_bump(["add_closed_enum_member"]) == "major"            # J5
    assert V.required_bump(["change_default"]) == "major"                     # J6


# -- required links, frozen values (D2-01, D2-08) --------------------------------

def test_required_link_has_no_default():
    with pytest.raises(ValidationError):
        M.MeasureInput.model_validate({})


def test_models_are_frozen_and_hold_no_mutable_dicts(doc):
    with pytest.raises(ValidationError):
        doc.projects[0].name = "x"
    for _, obj in Catalog(doc).unstable.objects():
        for k, v in obj:
            assert not isinstance(v, (dict, list, set)), (type(obj).__name__, k)


# -- resolution (J4) -------------------------------------------------------------

def test_deep_reference_check_reports_wrong_role_and_typos(edge):
    rules = {(f.rule, f.message.split(":")[0]) for f in edge.check_references()}
    assert ("REF01", "Grain.custom") in rules                                # 'retail_wek' typo is caught
    bad = yaml.safe_load(EX)
    bad["projects"][0]["models"][0]["primary_entity"] = "sales.orders.revenue"   # a measure, not an entity
    found = Catalog(load_document(yaml.safe_dump(bad))).check_references()
    assert any(f.rule in ("REF01", "REF03") and "primary_entity" in f.message for f in found), found


def test_separate_namespaces_and_exact_paths(cat):
    """J4: a measure and a model may share a name; resolution is exact by
    path and role, never by suffix."""
    assert cat.resolve("sales.orders").__class__.__name__ == "SemanticModel"
    assert cat.resolve("sales.orders.revenue", role="Measure").name == "revenue"
    with pytest.raises(LookupError):
        cat.resolve("orders.revenue", role="Measure")                        # no suffix matching


# -- facade: stable DTOs, additivity, rollups, checks ---------------------------

def test_stable_dtos_are_frozen_keyword_only(cat):
    info = cat.measure("revenue")
    assert dataclasses.is_dataclass(info)
    with pytest.raises(dataclasses.FrozenInstanceError):
        info.name = "x"
    with pytest.raises(TypeError):
        F.ObjectInfo("a", "b")                                               # keyword-only (J7)
    assert "kind" not in {f.name for f in dataclasses.fields(info)}          # no model shape leaks


def test_additivity(cat):
    assert cat.measure("revenue").additivity == "additive"
    assert cat.measure("customers_buying").additivity == "non_additive"
    m = cat.measure("ending_balance")
    assert m.additivity == "semi_additive" and any("snapshot_date" in x for x in m.not_additive_over)
    assert cat.measure("average_order_value").additivity == "non_additive"
    r = cat.measure("revenue_local")
    assert r.additivity == "semi_additive" and any("currency_code" in x for x in r.not_additive_over)
    assert cat.measure("sales").name == "revenue"                            # synonym


def test_ratio_rollup_plan_uses_components(cat):
    plan = cat.rollup_plan("sales.average_order_value")
    assert plan.derivable and {p.split(".")[-1] for p in plan.parts} == {"revenue", "order_count"}   # J3


def _sq(measures, dims, tdim, grain):
    gb = [{"kind": "semantic_ref", "target": d} for d in dims]
    gb.append({"kind": "semantic_ref", "target": tdim, "grain": grain})
    return M.SemanticQuery.model_validate({"measures": [{"kind": "semantic_ref", "target": m} for m in measures],
                                           "group_by": gb})


ROLLUP_CASES = [   # the round-2 semantic critic's seven cases (edge_probe.py item 14)
    (["edge.orders.revenue_usd"], ["edge.orders.status"], "edge.orders.ordered_at", "month", "edge.daily_rollup"),
    (["edge.orders.buyers"], [], "edge.orders.ordered_at", "month", None),          # COUNT DISTINCT: no
    (["edge.orders.buyers"], ["edge.orders.status"], "edge.orders.ordered_at", "day", "edge.daily_rollup"),
    (["edge.orders.avg_discount"], [], "edge.orders.ordered_at", "month", "edge.daily_rollup"),   # sum/count parts
    (["edge.orders.buyers_sketch"], [], "edge.orders.ordered_at", "month", "edge.daily_rollup"),  # HLL merge
    (["edge.aov"], [], "edge.orders.ordered_at", "month", "edge.daily_rollup"),       # both inputs stored
    (["edge.balances.ending_balance"], [], "edge.balances.snapshot_date", "month", None),  # needs account
]


@pytest.mark.parametrize("measures,dims,tdim,grain,expected", ROLLUP_CASES)
def test_aggregate_awareness_seven_cases(edge, measures, dims, tdim, grain, expected):
    choice = edge.choose_rollup(_sq(measures, dims, tdim, grain))
    assert choice.rollup == expected, choice.reasons
    assert choice.canonical_measures == tuple(measures)                      # concepts stay canonical
    if expected is None and "ending_balance" in measures[0]:
        assert any("edge.balances.account" in why for _, why in choice.reasons)


def test_rollup_in_example_is_chosen_and_exact_flag(cat):
    c = cat.choose_rollup(_sq(["sales.orders.revenue"], [], "sales.orders.ordered_at", "month"))
    assert c.rollup == "sales.orders_daily_rollup" and not c.exact_match
    c = cat.choose_rollup(_sq(["sales.orders.revenue"], [], "sales.orders.ordered_at", "hour"))
    assert c.rollup is None                                                  # finer than stored grain


def test_unit_check(cat):
    q = _sq(["sales.orders.revenue_local"], [], "sales.orders.ordered_at", "month")
    assert any(f.rule == "UNIT" for f in cat.check_semantic_query(q))
    q = _sq(["sales.orders.revenue"], [], "sales.orders.ordered_at", "month")
    assert not any(f.rule == "UNIT" for f in cat.check_semantic_query(q))


def test_project_checks_fire(edge):
    """M3-03: relationship refs resolve from their own scope, so members
    reachable through relationships written with bare model names are not
    reported; an unreachable one is."""
    found = edge.check_project()
    assert not any(f.rule == "SEM04" and "edge.addresses.country" in f.message for f in found)
    assert edge._reachable("edge.orders", "edge.addresses")


# -- fallback resolution (KNOWLEDGE routing) -------------------------------------

def test_resolve_concept_tiers(cat):
    r = cat.resolve_concept("revenue")
    assert r.tier == "semantic_layer" and r.candidates[0].path == "sales.orders.revenue"
    r = cat.resolve_concept("orders_daily")      # a rollup table is a copy: never an answer (decision 2)
    assert r.answer is None and all("orders_daily" not in c.path for c in r.candidates)
    r = cat.resolve_concept("account_balances")
    assert r.tier == "transformation_graph" and r.candidates[0].path == "warehouse.analytics.mart.account_balances"
    assert r.tried[:2] == ("semantic_layer", "curated_reference")
    assert cat.resolve_concept("no such thing at all").tier is None


# -- cross-owner integration: ENGINEERING derived artifacts ------------------------

def test_engineering_example_loads_and_derived_artifacts_are_planned():
    """document.py holds warehouses/data_projects; the facade reads DerivedArtifact
    (derived_from + spec) like a pre-aggregation, honours planner_visible, and
    still names the canonical measure (owner ask a)."""
    eng = Catalog(load_document((ROOT / "examples" / "engineering.yaml").read_text()))
    assert eng.check_references() == []
    q = _sq(["distribution.order_lines.net_sales"], ["distribution.order_lines.product_key"],
            "distribution.order_lines.order_date", "quarter")
    c = eng.choose_rollup(q)
    assert c.rollup == "distribution_analytics.rollup_sales_monthly"
    assert c.canonical_measures == ("distribution.order_lines.net_sales",)
    q = _sq(["distribution.order_lines.net_sales"], [], "distribution.order_lines.order_date", "day")
    assert eng.choose_rollup(q).rollup is None            # the daily cache is planner_visible: false
    r = eng.resolve_concept("agg_sales_monthly")
    assert r.candidates and all("agg_sales_monthly" not in c.path for c in r.candidates)
