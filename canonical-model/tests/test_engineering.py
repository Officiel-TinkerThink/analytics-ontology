"""ENGINEERING tests: dimensional roles, physical relation kinds, data
engineering validators, shift-left checks and derived artifacts, plus the
drug-distribution example (examples/engineering.yaml)."""
from __future__ import annotations

import pathlib
import sys

import pytest
import yaml
from pydantic import ValidationError

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from canonical_model import Catalog, load_document  # noqa: E402
from canonical_model.core import TimeUnit, evolve, plays  # noqa: E402
from canonical_model.dimensional import DimensionTable, FactTable, Warehouse, all_aggregates, check_warehouse  # noqa: E402
from canonical_model.engineering import (  # noqa: E402
    DataProject, DerivedArtifact, IncrementalMaterialization, Ingestion, Pipeline, TransformationModel,
    check_aggregate_roles, check_derived, check_shift_left, derived_relations, relation_kind_of,
)
from canonical_model.governance import DataContract, LineageEdge  # noqa: E402
from canonical_model.physical import (  # noqa: E402
    DataSource, ExternalTable, MaterializedView, RelationKind, Table, View,
)
from canonical_model.semantic import SemanticProject  # noqa: E402
from canonical_model.sql import CommonTableExpression  # noqa: E402

EXAMPLE = ROOT / "examples" / "engineering.yaml"
CLASSES = {"data_sources": DataSource, "contracts": DataContract, "lineage": LineageEdge,
           "warehouses": Warehouse, "data_projects": DataProject, "projects": SemanticProject}


@pytest.fixture(scope="module")
def example() -> dict:
    raw = yaml.safe_load(EXAMPLE.read_text())
    return {k: [CLASSES[k].model_validate(x) for x in v] for k, v in raw.items() if k in CLASSES}


@pytest.fixture(scope="module")
def example_doc():
    return load_document(EXAMPLE.read_text())


def _resolver(ex: dict):
    """The facade's resolver over the whole example document (J4 scoped,
    role-checked): warehouse roles that share a name with the model building
    them resolve by role (D-INT-RESOLVER)."""
    return Catalog(load_document(EXAMPLE.read_text())).resolver()


# --- example ---------------------------------------------------------------

def test_example_validates(example):
    assert {k for k in example} == set(CLASSES)
    dp = example["data_projects"][0]
    assert {a.name for a in dp.derived_artifacts} == {"rollup_sales_monthly", "bi_cache_daily_sales"}


def test_example_integrity_is_clean(example):
    dp, wh = example["data_projects"][0], example["warehouses"][0]
    resolve = _resolver(example)
    assert check_derived(dp, resolve, wh) == []
    assert check_shift_left(dp, resolve) == []


def test_example_relation_kinds(example):
    dp = example["data_projects"][0]
    n = dp.nodes()
    assert relation_kind_of(n["fact_order_line"]) == RelationKind.incremental_model
    assert relation_kind_of(n["int_order_lines_enriched"]) == RelationKind.ephemeral_model
    assert relation_kind_of(n["dim_product"]) == RelationKind.mart_table
    assert relation_kind_of(n["int_fulfillment_events"]) == RelationKind.warehouse_table
    assert relation_kind_of(n["stg_erp__orders"]) == RelationKind.view
    assert relation_kind_of(n["snap_products"]) == RelationKind.snapshot
    assert relation_kind_of(n["seed_distribution_centers"]) == RelationKind.seed
    assert relation_kind_of(dp.sources[0].tables[0]) == RelationKind.source_table
    assert n["fact_order_line"].relation_kind == RelationKind.incremental_model


def test_physical_relation_kinds():
    assert Table(name="t").relation_kind() == RelationKind.warehouse_table
    assert Table(name="t").relation_kind("mart") == RelationKind.mart_table
    assert View(name="v").relation_kind() == RelationKind.view
    assert MaterializedView(name="m").relation_kind() == RelationKind.materialized_view
    dyn = MaterializedView(name="d", refresh={"strategy": "max_staleness", "max_staleness": {"quantity": 5, "unit": "minute"}})
    assert dyn.relation_kind() == RelationKind.dynamic_table
    assert ExternalTable(name="e", location="s3://b/p").relation_kind() == RelationKind.external_table


def test_cte_is_not_a_dataset():
    """D2-06: contracts and bindings target Datasets; a CTE is query-local."""
    assert plays(Table, "Dataset") and plays(TransformationModel, "Dataset")
    assert not plays(CommonTableExpression, "Dataset")
    assert not plays(DerivedArtifact, "Dataset")  # a copy is never bound directly (D-ENG-15)


# --- dimensional validators ------------------------------------------------

def test_accumulating_snapshot_needs_milestones():
    with pytest.raises(ValidationError, match="milestone"):
        FactTable(name="f", relation="r", fact_kind="accumulating_snapshot", business_process="fulfillment",
                  grain={"statement": "one row per order", "columns": ["order_number"]},
                  degenerate_dimensions=[{"column": "order_number"}])


def test_role_playing_needs_role_names():
    with pytest.raises(ValidationError, match="own role name"):
        FactTable(name="f", relation="r", fact_kind="transaction", business_process="orders",
                  grain={"statement": "one row per line", "columns": ["ship_key", "bill_key"]},
                  dimensions=[{"dimension": "dim_customer", "foreign_key": ["ship_key"]},
                              {"dimension": "dim_customer", "foreign_key": ["bill_key"]}])


def test_grain_must_be_declared_keys():
    with pytest.raises(ValidationError, match="grain columns"):
        FactTable(name="f", relation="r", fact_kind="transaction", business_process="orders",
                  grain={"statement": "one row per line", "columns": ["line_id"]})


def test_scd2_needs_validity_columns():
    with pytest.raises(ValidationError, match="valid_from"):
        DimensionTable(name="dim_product", relation="r", entity="product", scd_type="type2",
                       surrogate_key="product_key", natural_key=["product_id"])
    ok = DimensionTable(name="dim_product", relation="r", entity="product", scd_type="type2",
                        surrogate_key="product_key", natural_key=["product_id"],
                        history={"valid_from": "valid_from", "valid_to": "valid_to"})
    assert ok.scd_type.value == "type2"


# --- engineering validators ------------------------------------------------

def test_merge_needs_unique_key():
    with pytest.raises(ValidationError, match="unique_key"):
        IncrementalMaterialization(strategy="merge")
    assert IncrementalMaterialization(strategy="merge", unique_key=["id"]).unique_key == ("id",)


def test_pipeline_must_be_a_dag():
    with pytest.raises(ValidationError, match="cycle"):
        Pipeline(name="p", tasks=[{"name": "a", "upstream": ["b"], "action": {"kind": "run_sql", "sql": {"text": "select 1"}}},
                                  {"name": "b", "upstream": ["a"], "action": {"kind": "run_sql", "sql": {"text": "select 1"}}}])


def test_critical_needs_blocking_freshness_and_completeness(example):
    """L3-18: the critical-data rule is a FINDING (ENG15), so a draft loads."""
    dp = example["data_projects"][0]
    resolve = _resolver(example)
    ing = dp.ingestions[0]
    no_completeness = evolve(ing, checks=[c for c in ing.checks if c.dimension.value != "completeness"])
    not_blocking = evolve(ing, checks=[c.model_copy(update={"blocking": False}) if c.dimension.value == "freshness"
                                       else c for c in ing.checks])
    for bad, word in ((no_completeness, "completeness"), (not_blocking, "freshness")):
        found = [f for f in check_shift_left(evolve(dp, ingestions=[bad, *dp.ingestions[1:]]), resolve)
                 if f.rule == "ENG15"]
        assert found and word in found[0].message
    assert evolve(ing, stewardship={"criticality": "high"}, checks=[]).checks == ()


def test_shift_left_stage_rules(example):
    dp = example["data_projects"][0]
    resolve = _resolver(example)
    ing = dp.ingestions[0]
    late = {"check": "fact_order_line_contract.grain_is_unique", "dimension": "uniqueness"}
    bad = evolve(dp, ingestions=[evolve(ing, checks=[*ing.checks, late]), *dp.ingestions[1:]])
    assert any(f.rule == "ENG10" for f in check_shift_left(bad, resolve))
    stg = dp.nodes()["stg_erp__orders"]
    mart_check = {"check": "fact_order_line_contract.has_rows", "dimension": "completeness"}
    early = {"check": "erp_landing_contract.erp_orders_fresh", "dimension": "freshness"}
    fact = dp.nodes()["fact_order_line"]
    models = [evolve(m, checks=[*m.checks, early]) if m.name == "fact_order_line" else m for m in dp.models]
    assert any(f.rule == "ENG11" for f in check_shift_left(evolve(dp, models=models), resolve))
    assert stg.layer.value == "staging" and fact.layer.value == "mart" and mart_check
    pipe = dp.pipelines[0]
    only_mart = [c for c in pipe.checks if c.check.ref.startswith("fact_")]
    only_mart += [{"check": "fact_order_line_contract.loaded_recently", "dimension": "freshness"},
                  {"check": "fact_order_line_contract.has_rows", "dimension": "completeness"}]
    bad = evolve(dp, pipelines=[evolve(pipe, checks=only_mart), *dp.pipelines[1:]])
    assert any(f.rule == "ENG09" for f in check_shift_left(bad, resolve))
    weak = {"check": "fact_order_line_contract.grain_is_unique", "dimension": "completeness"}
    bad = evolve(dp, models=[evolve(m, checks=[*m.checks, weak]) if m.name == "agg_sales_monthly" else m
                             for m in dp.models])
    assert any(f.rule == "ENG08" for f in check_shift_left(bad, resolve))


def test_duplicate_must_be_deprecated(example):
    m = example["data_projects"][0].nodes()["fact_inventory_daily"]
    with pytest.raises(ValidationError, match="deprecated"):
        evolve(m, duplicate_of="fact_order_line")
    assert evolve(m, duplicate_of="fact_order_line", stewardship={"lifecycle": {"status": "deprecated", "deprecation": {"reason": "superseded by fact_order_line"}}}).duplicate_of.ref == "fact_order_line"


# --- derived artifacts -----------------------------------------------------

ROLLUP = dict(name="r", artifact_kind="rollup", derived_from="distribution.order_lines.net_sales",
              materialized_as="warehouse.analytics.marts.agg_sales_monthly",
              spec={"grain": "one row per month and product", "dimensions": ["distribution.order_lines.product_key"],
                    "time_dimension": "distribution.order_lines.order_date", "time_grain": "month",
                    "measures": ["distribution.order_lines.net_sales"]},
              refresh={"strategy": "scheduled", "cron": "0 6 * * *"},
              consistency={"max_lag_behind_source": {"quantity": 6, "unit": "hour"}})


def test_derived_artifact_needs_derived_from():
    data = {k: v for k, v in ROLLUP.items() if k != "derived_from"}
    with pytest.raises(ValidationError, match="derived_from"):
        DerivedArtifact(**data)
    assert DerivedArtifact(**ROLLUP).derived_from.ref == "distribution.order_lines.net_sales"


@pytest.mark.parametrize("change, msg", [
    ({"spec": {"grain": "g", "dimensions": ["x"]}}, "measures"),
    ({"materialized_as": None}, "materialized_as"),
    ({"refresh": {"strategy": "manual"}}, "manual"),
    ({"consistency": {}}, "max_lag"),
    ({"artifact_kind": "extract", "materialized_as": None}, "location"),
])
def test_derived_artifact_fail_fast(change, msg):
    with pytest.raises(ValidationError, match=msg):
        DerivedArtifact(**{**ROLLUP, **change})


def test_in_memory_cache_needs_no_table():
    cache = DerivedArtifact(**{**ROLLUP, "artifact_kind": "cache", "materialized_as": None})
    assert cache.materialized_as is None


def test_can_answer_is_the_one_planner_rule(example_doc):
    """Decision 2: one rule (Catalog.can_answer) for every copy; weeks never roll up to months."""
    cat = Catalog(example_doc)
    art = "distribution_analytics.rollup_sales_monthly"
    ns, pk = "distribution.order_lines.net_sales", "distribution.order_lines.product_key"
    od = "distribution.order_lines.order_date"
    assert cat.can_answer(art, {"measures": [ns], "group_by": [pk, od], "time_grain": "month"}).rollup == art
    yearly = cat.can_answer(art, {"measures": [ns], "group_by": [od], "time_grain": "year"})
    assert yearly.rollup == art and yearly.reaggregate == ((ns, "sum"),)
    weekly = cat.can_answer(art, {"measures": [ns], "group_by": [od], "time_grain": "week"})
    assert weekly.rollup is None and "roll up" in weekly.reasons[0][1]
    assert cat.can_answer(art, {"measures": ["distribution.order_lines.units_sold"], "group_by": [pk, od],
                                "time_grain": "month"}).rollup == art
    hidden = cat.can_answer("distribution_analytics.bi_cache_daily_sales", {"measures": [ns], "group_by": [od],
                                                                            "time_grain": "day"})
    assert hidden.rollup is None and "planner" in hidden.reasons[0][1]


def test_non_derived_aggregate_is_flagged(example):
    dp, wh = example["data_projects"][0], example["warehouses"][0]
    resolve = _resolver(example)
    assert check_aggregate_roles(wh, resolve) == []
    agg = all_aggregates(wh)[0]
    mart = wh.marts[0]
    bare = evolve(wh, marts=[evolve(mart, aggregates=[evolve(agg, derived=None)]), *wh.marts[1:]])
    assert [f.rule for f in check_aggregate_roles(bare, resolve)] == ["DRV04"]
    assert agg.relation.ref in derived_relations(dp)


def test_derived_from_must_be_canonical_and_live(example):
    dp = example["data_projects"][0]
    resolve = _resolver(example)
    rollup = dp.derived_artifacts[0]
    chained = evolve(rollup, name="r2", derived_from="warehouse.analytics.marts.agg_sales_monthly",
                     materialized_as="warehouse.analytics.marts.fact_order_fulfillment", built_by=None)
    missing = evolve(rollup, name="r3", derived_from="nowhere.measure", materialized_as=None, artifact_kind="cache",
                     built_by=None)
    codes = [f.rule for f in check_derived(evolve(dp, derived_artifacts=[*dp.derived_artifacts, chained, missing]), resolve)]
    assert "DRV03" in codes and "DRV01" in codes


def test_canonical_model_reading_a_copy_warns(example):
    dp = example["data_projects"][0]
    models = [evolve(m, depends_on=[*m.depends_on, "agg_sales_monthly"]) if m.name == "fact_order_fulfillment" else m
              for m in dp.models]
    out = check_derived(evolve(dp, models=models), _resolver(example))
    assert [f.rule for f in out] == ["DRV06"]


def test_warehouse_checks_run_on_example(example):
    """The dimensional catalog checks (grain vs keys, bus matrix) pass on the example."""
    findings = check_warehouse(example["warehouses"][0], _resolver(example))
    assert [f for f in findings if f.severity == "error"] == []
