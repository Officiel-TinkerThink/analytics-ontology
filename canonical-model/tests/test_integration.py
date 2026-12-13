"""Integration tests (INTEGRATOR): every example is one CanonicalDocument that
loads, round-trips, matches the exported JSON Schema and passes every
cross-layer check; package-wide invariants are checked by introspection so
classes added later are covered; the 2.x -> 3.0 migration steps of all four
designers run in one chain."""
from __future__ import annotations

import copy
import datetime as dt
import importlib
import inspect
import json
import pathlib
import pkgutil
import sys
import typing

import jsonschema
import pytest
import yaml
from pydantic import BaseModel

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import canonical_model as cm  # noqa: E402
from canonical_model import Catalog, CanonicalDocument, dump_document, load_document, migrate  # noqa: E402
from canonical_model import knowledge as K  # noqa: E402
from canonical_model.core import Ref, evolve, link_meta, plays, role_registry  # noqa: E402
from canonical_model.engineering import check_derived, check_shift_left  # noqa: E402
from canonical_model.dimensional import check_warehouse  # noqa: E402

EX = ROOT / "examples"
EXAMPLES = ["sales.yaml", "engineering.yaml", "knowledge.yaml", "knowledge_observations.yaml"]
DEFINITIONS_OF = {"knowledge_observations.yaml": "knowledge.yaml"}   # observations are checked with their definitions


def _load(name: str) -> CanonicalDocument:
    return load_document((EX / name).read_text())


def _catalog(name: str) -> Catalog:
    if name in DEFINITIONS_OF:
        return Catalog(_load(DEFINITIONS_OF[name]), attachments=[_load(name)])
    return Catalog(_load(name))


@pytest.fixture(scope="module")
def schema() -> dict:
    return json.loads((ROOT / "canonical-model.schema.json").read_text())


# --------------------------------------------------------------------------- examples

@pytest.mark.parametrize("name", EXAMPLES)
def test_example_loads_as_one_document_shape(name):
    raw = yaml.safe_load((EX / name).read_text())
    assert raw["kind"] == "canonical_document" and raw["model_version"] == cm.MODEL_VERSION
    assert isinstance(_load(name), CanonicalDocument)


@pytest.mark.parametrize("name", EXAMPLES)
def test_example_round_trips(name):
    doc = _load(name)
    assert load_document(dump_document(doc)) == doc
    assert CanonicalDocument.model_validate_json(doc.model_dump_json(by_alias=True)) == doc


def _json_safe(data):
    return json.loads(json.dumps(data, default=lambda o: o.isoformat()))


@pytest.mark.parametrize("name", EXAMPLES)
def test_example_matches_exported_schema(name, schema):
    v = jsonschema.Draft202012Validator(schema)
    raw = _json_safe(yaml.safe_load((EX / name).read_text()))
    assert [e.message for e in v.iter_errors(raw)] == []
    dumped = _load(name).model_dump(mode="json", by_alias=True, exclude_none=True)
    assert [e.message for e in v.iter_errors(dumped)] == []


def test_schema_file_is_current(schema):
    import export_schema
    assert export_schema.build_schema() == schema, "run: python3 -I export_schema.py"
    guided = [k for k, d in schema["$defs"].items() if "x-ai-guidance" in d]
    assert {"GlossaryTerm", "DerivedArtifact", "Stewardship", "DecimalType", "Column"} <= set(guided)


@pytest.mark.parametrize("name", EXAMPLES)
def test_deep_reference_check_is_clean(name):
    assert _catalog(name).check_references() == []


@pytest.mark.parametrize("name", EXAMPLES)
def test_every_cross_layer_check_is_clean(name):
    cat = _catalog(name)
    assert cat.check_project() == []          # REF + SEM01..05
    assert cat.check_engineering() == []      # ENG01..06, DRV01..06, ENG08..11, warehouse rules
    assert cat.check_knowledge() == []        # knowledge_findings incl. shift_left_findings
    idx = K.KnowledgeIndex(cat.doc, *cat.attachments)
    assert idx.dangling() == []


def test_engineering_checks_run_through_the_facade_resolver():
    """The same checks called directly with the Catalog resolver (no stand-in index)."""
    doc = _load("engineering.yaml")
    resolve = Catalog(doc).resolver()
    dp, wh = doc.data_projects[0], doc.warehouses[0]
    assert check_derived(dp, resolve, wh) == []
    assert check_shift_left(dp, resolve) == []
    assert [f for f in check_warehouse(wh, resolve) if f.severity == "error"] == []


def test_warehouse_role_and_model_share_a_name():
    """dim_customer is both a DimensionTable role and the TransformationModel
    that builds it: the role in the reference picks the object."""
    resolve = Catalog(_load("engineering.yaml")).resolver()
    role = resolve("dim_customer", "DimensionTable")
    model = resolve("dim_customer", "TransformationModel")
    assert role is not model and plays(role, "DimensionalRole") and plays(model, "DataAsset")
    with pytest.raises(LookupError):
        resolve("no_such_thing", "Dataset")


def test_semantic_model_may_not_bind_to_a_derived_relation():
    doc = _load("engineering.yaml")
    proj = doc.projects[0]
    rollup_rel = doc.data_projects[0].derived_artifacts[0].materialized_as.ref
    m = proj.models[0]
    bad = evolve(m, source={"kind": "relation_source", "relation": rollup_rel})
    bad_doc = evolve(doc, projects=[evolve(proj, models=[bad, *proj.models[1:]])])
    sem05 = [f for f in Catalog(bad_doc).check_project() if f.rule == "SEM05"]
    assert sem05 and "rollup_sales_monthly" in sem05[0].message


def test_engine_profiles_resolve_from_the_registry():
    cat = Catalog(_load("sales.yaml"))
    assert cat.resolve("postgres", "EngineProfile").id == "postgres"
    with pytest.raises(LookupError):
        cat.resolve("no_such_engine", "EngineProfile")


def test_resolve_concept_runs_the_knowledge_chain():
    cat = Catalog(_load("sales.yaml"))
    r = cat.resolve_concept("revenue")
    assert r.tier == "semantic_layer" and r.tried == ("semantic_layer",)
    only_semantic = K.SourceRoutingPolicy(name="semantic_only", steps=(
        K.RoutingStep(tier=K.SourceTier.semantic_layer, instruction="governed members only"),))
    r = cat.resolve_concept("orders_daily", routing=only_semantic)
    assert r.tier is None and r.tried == ("semantic_layer",)
    graph = cat.resolve_concept("account_balances")
    assert graph.tier == "transformation_graph" and graph.answer == "warehouse.analytics.mart.account_balances"
    assert graph.candidates[0].layer == "mart"
    assert cat.resolve_concept("orders_daily").answer is None       # a derived copy is never an answer (decision 2)


def test_definitions_and_observations_stay_in_separate_files():
    assert _load("knowledge_observations.yaml").observation_collections()
    for name in ("sales.yaml", "engineering.yaml", "knowledge.yaml"):
        assert _load(name).observation_collections() == ()


def test_lineage_edge_carries_open_lineage_identity_and_facets():
    from canonical_model.governance import LineageEdge
    e = LineageEdge(source="a", target="b", origin="observed",
                    job={"namespace": "airflow://prod", "name": "daily_sales"},
                    target_dataset={"namespace": "postgres://wh:5432", "name": "analytics.marts.fact_order_line"},
                    facets=[{"facet": "columnLineage", "schemaURL": "https://openlineage.io/spec/facets/1-1-0/x.json",
                             "content": {"fields": {"net_sales": {"inputFields": []}}}}])
    assert e.job.name == "daily_sales" and e.facets[0].schema_url.startswith("https://")
    assert LineageEdge.model_validate(e.model_dump(by_alias=True)) == e


# --------------------------------------------------------------------------- package invariants

def _modules():
    return [importlib.import_module(f"canonical_model.{m.name}") for m in pkgutil.iter_modules(cm.__path__)]


def _classes() -> list[type[BaseModel]]:
    seen: dict[str, type[BaseModel]] = {}
    for mod in _modules():
        for obj in vars(mod).values():
            if inspect.isclass(obj) and issubclass(obj, BaseModel) and obj.__module__.startswith("canonical_model."):
                seen[f"{obj.__module__}.{obj.__qualname__}"] = obj
    return list(seen.values())


def _walk(t):
    yield t
    for a in typing.get_args(t):
        yield from _walk(a)


def _field_classes(cls):
    for f in cls.model_fields.values():
        for t in _walk(f.annotation):
            if inspect.isclass(t) and issubclass(t, BaseModel):
                yield t


# Stored values that are deliberately not discriminated: a Ref and a Grain
# serialize as one string, Extensions/VendorExtension are vendor bags.
_KINDLESS_VALUES = {"Ref", "Grain", "Extensions", "VendorExtension"}


def _stored_classes() -> set[type]:
    """Every class reachable from the saved shapes (documents, engine profiles, format syntaxes)."""
    from canonical_model.engines import EngineProfile
    from canonical_model.formats import FormatSyntax
    todo, seen = [CanonicalDocument, EngineProfile, FormatSyntax], set()
    while todo:
        c = todo.pop()
        if c in seen:
            continue
        seen.add(c)
        todo += [t for t in _field_classes(c) if t not in seen]
    return seen


def test_every_stored_class_has_a_unique_kind():
    stored = _stored_classes()
    missing = sorted(c.__name__ for c in stored if "kind" not in c.model_fields and c.__name__ not in _KINDLESS_VALUES)
    assert missing == [], f"stored classes without a kind: {missing}"
    kinds: dict[str, set[str]] = {}
    for c in _classes():
        if "kind" in c.model_fields and isinstance(c.model_fields["kind"].default, str):
            kinds.setdefault(c.model_fields["kind"].default, set()).add(f"{c.__module__}.{c.__name__}")
    dup = {k: v for k, v in kinds.items() if len(v) > 1}
    assert dup == {}


def test_links_are_declared_and_required_unless_defaulted_to_nothing():
    problems = []
    for c in _classes():
        for name, f in c.model_fields.items():
            meta = link_meta(c, name)
            holds_ref = any(t is Ref for t in _walk(f.annotation))
            if holds_ref and meta is None:
                problems.append(f"{c.__name__}.{name}: a Ref without link() metadata")
            if meta is None or f.is_required():
                continue
            if f.default not in (None, ()):
                problems.append(f"{c.__name__}.{name}: optional link defaults to {f.default!r}")
            if f.default is None and type(None) not in typing.get_args(f.annotation):
                problems.append(f"{c.__name__}.{name}: defaults to None but is not optional")
            if any(getattr(m, "min_length", None) for m in f.metadata):
                problems.append(f"{c.__name__}.{name}: min_length on a link with a default")
    assert problems == []


def test_no_mutable_containers_in_field_types():
    bad = [f"{c.__name__}.{n}: {f.annotation}" for c in _classes() for n, f in c.model_fields.items()
           if any((typing.get_origin(t) or t) in (dict, list, set) for t in _walk(f.annotation))]
    assert bad == []


def test_every_link_target_is_played_by_some_class():
    classes = _classes()
    registry = role_registry(classes)
    names = {c.__name__ for c in classes}
    targets = {link_meta(c, n)["target"] for c in classes for n in c.model_fields if link_meta(c, n)}
    assert sorted(t for t in targets if t not in registry and t not in names) == []
    assert cm.ROLES == {}   # every class declares its own roles (D-INT-ROLES)


# --------------------------------------------------------------------------- 2.x -> 3.0 migration chain

V2 = {
    "model_version": "2.0.0",
    "dialects": [{"name": "pg", "family": "postgres", "supports": ["qualify", "lateral"]}],
    "data_sources": [{"name": "wh", "engine": "postgres", "databases": [{"name": "analytics", "schemas": [{"name": "marts", "relations": [
        {"kind": "table", "name": "dim_customer", "scd_type": 2, "owner": "data_team", "certification": "certified",
         "columns": [{"name": "customer_key", "data_type": {"family": "integer"}},
                     {"name": "credit_limit", "data_type": {"family": "decimal", "precision": 12, "scale": 2}},
                     {"name": "updated_at", "data_type": {"family": "timestamp_tz"}}]}]}]}]}],
    "projects": [{"name": "sales", "models": [], "examples": [
        {"name": "top_customers", "question": "Who are the top customers?", "sql": "select 1",
         "verified_by": "u1", "verified_at": "2025-01-02T00:00:00Z"}]}],
    "user_attributes": [{"name": "region", "data_type": "string"}],
    "principals": [{"name": "data_team", "principal_type": "user"}, {"name": "u1", "principal_type": "user"}],
}


def test_v2_document_migrates_through_every_step():
    report: list[str] = []
    raw = migrate(copy.deepcopy(V2), report=report)
    doc = CanonicalDocument.model_validate(raw)
    rel = doc.data_sources[0].databases[0].schemas[0].relations[0]
    cols = {c.name: c for c in rel.columns}
    assert cols["credit_limit"].data_type.precision == 12 and cols["credit_limit"].data_type.scale == 2
    assert cols["updated_at"].data_type.time_zone.value == "instant"
    assert rel.stewardship is not None and rel.stewardship.owner.ref == "data_team"
    assert rel.stewardship.lifecycle.status.value == "certified"
    assert doc.verified_queries[0].name == "top_customers"
    assert doc.verified_queries[0].verification.verified_by.principal.ref == "u1"
    assert not hasattr(doc.projects[0], "examples")
    assert doc.data_sources[0].engine_profile.ref == "postgres"   # v4: the dialect folds into the engine profile
    assert "dialects" not in CanonicalDocument.model_fields
    wh = next(w for w in doc.warehouses if w.name == "migrated_v2")
    assert any(d.relation.ref.endswith("dim_customer") for d in wh.conformed_dimensions)
    assert report, "lossy or review-worthy mappings are reported"
    assert Catalog(doc).check_references() == []


def test_pre_integration_knowledge_envelopes_still_load():
    report: list[str] = []
    for kind in ("knowledge_document", "observation_log"):
        doc = load_document(yaml.safe_dump({"kind": kind, "model_version": "3.0.0"}), report=report)
        assert isinstance(doc, CanonicalDocument)
    assert len(report) == 2


# --------------------------------------------------------------------------- v4 (COHERENCE)
# One home per fact (decisions 1-8): one rollup rule, scoped resolution, the
# tolerant reader, the v3 -> v4 path, concept resolution and access at answer time.

from canonical_model import QueryRequest  # noqa: E402
from canonical_model.core import enum_policy, open_enum_fields  # noqa: E402
from canonical_model.physical import Schema  # noqa: E402
from canonical_model.versioning import MigrationError  # noqa: E402

R2 = pathlib.Path(__file__).parent / "fixtures" / "legacy" / "v2" / "sales.yaml"
R3 = pathlib.Path(__file__).parent / "fixtures" / "legacy" / "v3"
ROLLUP = "sales.orders_daily_rollup"

_BALANCE_ROLLUP = """
      - name: balances_daily
        artifact_kind: pre_aggregation
        strategy: rollup
        spec:
          grain: one row per day and account
          dimensions: [sales.balances.account]
          time_dimension: sales.balances.snapshot_date
          time_grain: day
          measures: [sales.balances.ending_balance]
        materialized_as: warehouse.analytics.mart.account_balances
"""


def _sales(edit=lambda t: t) -> Catalog:
    return Catalog(load_document(edit((EX / "sales.yaml").read_text())))


def _q(*measures, group_by=(), grain=None, filters=()):
    return QueryRequest(measures=tuple(measures), group_by=tuple(group_by), time_grain=grain, filters=tuple(filters))


def test_one_rollup_rule_answers_by_parts_and_never_exact_distinct():
    cat = _sales()
    month = cat.choose_rollup(_q("sales.orders.revenue", group_by=["sales.orders.status"], grain="month"))
    assert month.rollup == ROLLUP and month.reaggregate == (("sales.orders.revenue", "sum"),)
    exact = cat.choose_rollup(_q("sales.orders.customers_buying", grain="month"))
    assert exact.rollup is None and "DISTINCT" in exact.reasons[0][1]                      # count_distinct is EXACT
    sketch = cat.choose_rollup(_q("sales.orders.buyers_sketch", grain="month"))
    assert sketch.reaggregate[0][1].startswith("merge:")
    aov = cat.choose_rollup(_q("sales.measures.average_order_value", grain="month"))
    assert aov.rollup == ROLLUP and aov.reaggregate[0][1].startswith("recombine:")        # derived by its parts
    unkept = cat.can_answer(ROLLUP, _q("sales.orders.revenue", group_by=["sales.customers.region"], grain="month"))
    assert unkept.rollup is None and "not kept" in unkept.reasons[0][1]
    assert cat.can_answer(ROLLUP, _q("sales.orders.revenue", grain="hour")).rollup is None  # finer than stored


def test_weekly_copy_never_answers_monthly():
    cat = _sales(lambda t: t.replace("          time_grain: day\n          measures: [sales.orders.revenue",
                                      "          time_grain: week\n          measures: [sales.orders.revenue"))
    assert cat.can_answer(ROLLUP, _q("sales.orders.revenue", grain="week")).rollup == ROLLUP
    no = cat.can_answer(ROLLUP, _q("sales.orders.revenue", grain="month"))
    assert no.rollup is None and "roll up" in no.reasons[0][1]


def test_semi_additive_copy_must_keep_the_snapshot_and_within_dims():
    cat = _sales(lambda t: t.replace("    saved_queries:", _BALANCE_ROLLUP.lstrip("\n") + "    saved_queries:", 1))
    ok = cat.can_answer("sales.balances_daily", _q("sales.balances.ending_balance", grain="month"))
    assert ok.rollup == "sales.balances_daily" and "over" in ok.reaggregate[0][1] and "then sum" in ok.reaggregate[0][1]
    assert cat.additivity("sales.balances.ending_balance") == "semi_additive"


def test_formula_with_a_constant_is_additive_only_as_a_multiplier():
    extra = """      - kind: derived_measure
        name: revenue_doubled
        calculation:
          kind: formula
          inputs: [{measure: sales.orders.revenue, alias: r}]
          expression: {kind: operator, op: mul, operands: [{kind: alias_ref, alias: r}, {kind: literal, value: 2}]}
      - kind: derived_measure
        name: revenue_plus_one
        calculation:
          kind: formula
          inputs: [{measure: sales.orders.revenue, alias: r}]
          expression: {kind: operator, op: add, operands: [{kind: alias_ref, alias: r}, {kind: literal, value: 1}]}
"""
    cat = _sales(lambda t: t.replace("    views:", extra + "    views:", 1))
    assert cat.additivity("sales.measures.revenue_doubled") == "additive"
    assert cat.additivity("sales.measures.revenue_plus_one") == "non_additive"


def test_semantic_query_checks_grain_and_path():
    cat = _sales()
    grain = cat.check_semantic_query(_q("sales.orders.revenue", group_by=["sales.orders.ordered_at"], grain="hour"))
    assert any(f.rule == "GRAIN" for f in grain)
    path = cat.check_semantic_query(_q("sales.balances.ending_balance", group_by=["sales.customers.region"]))
    assert any(f.rule == "PATH" for f in path)
    assert not [f for f in cat.check_semantic_query(_q("sales.orders.revenue", group_by=["sales.orders.status"], grain="month"))
                if f.severity == "error"]


def test_no_suffix_or_last_segment_matching():
    cat = _sales()
    for loose in ("revenue", "orders.revenue"):
        with pytest.raises(LookupError):
            cat.resolve(loose)
    assert cat.resolve("sales.orders.revenue").name == "revenue"


def test_v3_paths_are_rewritten_by_the_migration_not_by_the_resolver():
    report: list[str] = []
    doc = load_document(R2.read_text(), report=report)
    assert Catalog(doc).check_all() == []                          # round-2 sales v2: zero findings
    assert any("revenue" in r and "sales.orders.revenue" in r for r in report)


def test_round3_examples_load_through_the_v4_migration():
    for name in ("sales.yaml", "engineering.yaml"):
        doc = load_document((R3 / name).read_text())
        assert doc.model_version == cm.MODEL_VERSION
        rules = {f.rule for f in Catalog(doc).check_all()}
        assert rules <= {"DRV08"}, rules                            # a contract on a copy is now a finding
    assert not hasattr(doc.data_sources[0], "dialect")
    assert "dialects" not in CanonicalDocument.model_fields


def test_contract_on_a_copy_is_a_finding():
    doc = load_document((R3 / "engineering.yaml").read_text())
    assert any(f.rule == "DRV08" for f in Catalog(doc).check_engineering())
    assert not [f for f in _catalog("engineering.yaml").check_engineering() if f.rule == "DRV08"]


def test_newer_minor_version_is_rejected():
    with pytest.raises(MigrationError):
        migrate({"model_version": "4.9.0"})


def test_open_enum_reads_unknown_values_as_other_and_closed_enums_reject():
    s = Schema.model_validate({"name": "gold", "layer": "platinum"})
    assert s.layer.value == "other" and s.layer_native == "platinum"
    with pytest.raises(Exception):
        Schema.model_validate({"name": "gold", "layer": "other"})  # other needs the native spelling
    from canonical_model.sql import JoinedTable
    with pytest.raises(Exception):
        JoinedTable.model_validate({"join_type": "sideways", "left": {"kind": "table_ref", "path": ["a"]},
                                    "right": {"kind": "table_ref", "path": ["b"]}})


_UNMARKED_ELSEWHERE = {"formats.TextEncoding"}                     # reported to TYPES (integration_COHERENCE.md)
_OTHER_LITERAL_ELSEWHERE = {"engines.SecretRef.provider", "stewardship.DocLink.link_kind"}


def test_every_enum_declares_open_or_closed_and_open_fields_keep_native():
    """Decision 5 (J5). A Literal is CLOSED by definition; a Literal with an
    'other' value must keep the native spelling like an open enum does."""
    import enum
    unmarked, no_native, other_literal = [], [], []
    for mod in _modules():
        short = mod.__name__.rsplit(".", 1)[-1]
        for name, obj in vars(mod).items():
            if not inspect.isclass(obj) or obj.__module__ != mod.__name__:
                continue
            if issubclass(obj, enum.Enum) and obj.__name__ != "EnumPolicy" and enum_policy(obj) is None:
                unmarked.append(f"{short}.{name}")
            if issubclass(obj, BaseModel):
                no_native += [f"{short}.{name}.{f}" for f, _e in open_enum_fields(obj) if f"{f}_native" not in obj.model_fields]
                for f, fi in obj.model_fields.items():
                    if "other" in _literal_values(fi.annotation) and f"{f}_native" not in obj.model_fields:
                        other_literal.append(f"{short}.{name}.{f}")
    assert set(unmarked) <= _UNMARKED_ELSEWHERE, unmarked
    assert no_native == []
    assert set(other_literal) <= _OTHER_LITERAL_ELSEWHERE, other_literal


def _literal_values(t) -> set:
    if typing.get_origin(t) is typing.Literal:
        return set(typing.get_args(t))
    out: set = set()
    for a in typing.get_args(t):
        out |= _literal_values(a)
    return out


def test_concept_resolution_reads_rules_glossary_and_access_first():
    cat = _catalog("knowledge.yaml")
    revenue = cat.resolve_concept("revenue")
    assert revenue.answer == "commercial.sales_lines.net_sales" and revenue.via_rule == "revenue_means"
    assert "default" in revenue.statement and any(c.startswith("gross") for c in revenue.clarify)
    customers = cat.resolve_concept("customers")
    assert customers.answer is None and len(customers.clarify) == 2         # ask_user
    assert cat.resolve_concept("GS").answer == "commercial.sales_lines.gross_sales"   # glossary abbreviation
    rep = cat.resolve_concept("net_sales", principal="field_rep_east")
    assert rep.row_filters and "EAST" in rep.row_filters[0]                  # access applied at answer time


def test_concept_resolution_has_one_implementation():
    """Decision 3/7: the facade converts KNOWLEDGE's resolution; it keeps no
    second copy of disambiguation, glossary binding or ranking."""
    from canonical_model import facade
    for gone in ("_disambiguate", "_glossary", "_tier_transformation_graph", "_reference_counts", "_access"):
        assert not hasattr(facade.Catalog, gone)
    assert "resolve_in_catalog" in inspect.getsource(facade.Catalog.resolve_concept)


def test_one_lineage_graph_carries_copies_and_semantic_models():
    """Decision 3 (D3-07): copy edges (derived_from -> the relation storing
    the copy) and semantic-model edges (source relation -> model) are in the
    facade's graph, so KNOWLEDGE's graph is a view of it."""
    cat = _catalog("engineering.yaml")
    vias = {v for _u, _d, v in cat.lineage_graph()}
    assert {"copy", "semantic_model"} <= vias
    kg = K.lineage_graph(cat)
    for up, down, via in cat.lineage_graph():
        if via in ("copy", "semantic_model"):
            assert any(getattr(e.source, "ref", e.source) == up and getattr(e.target, "ref", e.target) == down
                       for e in kg.edges), (up, down)


def test_check_knowledge_keeps_the_producers_rule_codes():
    """KNOWLEDGE's codes and severities reach check_all unchanged (not one KN01)."""
    from canonical_model import facade
    src = inspect.getsource(facade.Catalog.check_knowledge)
    assert "knowledge_finding_records" in src and '"KN01"' not in src


def test_v2_cube_member_masking_becomes_member_targets():
    """M3-01: a v2 column mask on a Cube model with member_masking.includes
    masks those members, not the whole model (which no mask can target)."""
    from canonical_model.versioning import _migrate_access_policies
    doc = {"access_policies": [{"name": "m", "policy_kind": "column_mask", "applies_to": ["cube.orders"],
                                "mask": {"kind": "literal", "value": None},
                                "extensions": {"cube": {"member_masking": {"includes": ["status"]}}}}]}
    rule = _migrate_access_policies(doc)["access_policies"][0]["rule"]
    assert rule["targets"] == ["cube.orders.status"] and rule["strategy"] == {"kind": "nullify_mask"}
