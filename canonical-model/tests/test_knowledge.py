"""Tests for governance.py and knowledge.py: validators, helpers and the example."""
import inspect
import json
import pathlib
import sys
from datetime import date, datetime, timezone

import pytest
import yaml
from pydantic import ValidationError

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from canonical_model import governance as G  # noqa: E402
from canonical_model import knowledge as K  # noqa: E402

EXAMPLE = ROOT / "examples" / "knowledge.yaml"
OBSERVATIONS = ROOT / "examples" / "knowledge_observations.yaml"
T0 = datetime(2026, 10, 1, 8, 0, tzinfo=timezone.utc)
T1 = datetime(2026, 10, 2, 8, 0, tzinfo=timezone.utc)


def _load(path):
    from canonical_model import load_document
    return load_document(path.read_text())


@pytest.fixture(scope="module")
def example():
    """The definitions file and the observations file: two CanonicalDocuments
    (D-INT-ENVELOPE); the definitions file also holds the warehouse and
    semantic context."""
    kd = _load(EXAMPLE)
    ol = _load(OBSERVATIONS)
    return kd, kd, ol


@pytest.fixture(scope="module")
def catalog_doc(example):
    """The warehouse and semantic context: the definitions document itself."""
    return example[0]


def human(p="u1"):
    return {"principal": p}


def certified(**kw):
    base = {"owner": "u1", "lifecycle": {"status": "certified"},
            "authorship": {"approvals": [{"by": human("u2"), "at": T1}]}}
    base.update(kw)
    return base


# --------------------------------------------------------------------------- example

def test_example_documents_validate(example):
    _, kd, ol = example
    assert {t.name for t in kd.glossary} >= {"revenue", "gross_sales", "net_sales", "active_customer",
                                              "fill_rate", "days_of_supply"}
    assert len(ol.eval_runs) == 1 and len(ol.answers) == 3


def test_example_refs_resolve_and_rules_hold(example, catalog_doc):
    _, kd, ol = example
    idx = K.KnowledgeIndex(kd, ol)
    assert idx.dangling() == []
    assert K.knowledge_findings(idx, kd) == []
    # masks checked against resolved column types
    mask_policy = next(p for p in kd.access_policies if p.name == "mask_customer_contact_email")
    assert G.mask_findings(mask_policy.rule, lambda r: idx.resolve(r, "Maskable")) == []


def test_example_round_trips(example):
    _, kd, ol = example
    from canonical_model.document import CanonicalDocument
    assert CanonicalDocument.model_validate(kd.model_dump(mode="json", exclude_none=True)) == kd
    assert CanonicalDocument.model_validate_json(ol.model_dump_json()) == ol
    assert ol.observation_collections() and not kd.observation_collections()


def test_example_gate_and_footer(example):
    _, kd, ol = example
    run, es = ol.eval_runs[0], kd.eval_sets[0]
    assert run.gate_verdict(es).passed and run.accuracy() == 1.0
    assert run.tokens > 0
    failing = run.model_copy(update={"results": tuple(
        r.model_copy(update={"assertion_results": (K.AssertionResult(index=0, passed=False),)})
        if r.case == "fill_rate_october" else r for r in run.results)})
    verdict = failing.gate_verdict(es, baseline=run)
    assert not verdict.passed
    assert any("supply" in r for r in verdict.reasons) and any("regression" in r for r in verdict.reasons)
    footer = ol.answers[0].footer()
    assert "semantic layer" in footer and "round 2" in footer and "2026-09-30" in footer


def test_example_has_required_showcases(example):
    _, kd, _ = example
    ann = {a.target.ref: a.stewardship for a in kd.stewardship_annotations}
    assert ann["ms_net_sales"].certified
    assert ann["t_sales_daily_legacy"].lifecycle.deprecation.replaced_by.ref == "t_fct_sales_line"
    kinds = {type(p.rule).__name__ for p in kd.access_policies}
    assert {"ColumnMaskRule", "DisclosureRule", "RowFilterRule"} <= kinds
    md = next(r for r in kd.reference_documents if r.name == "sales_reference").render_markdown()
    assert md.startswith("---\nname: sales_reference\nversion: 2.3.0\n")
    for heading in ("## Quick reference", "## Key tables", "## Gotchas", "## Common query patterns"):
        assert heading in md


def test_example_access_decisions(example):
    _, kd, _ = example
    pols, people = kd.access_policies, kd.principals
    rep = G.effective_access("u_field_rep", ["m_sales_lines"], pols, people)
    assert rep.row_filters == ("field_reps_see_own_regions",) and not rep.denied
    analyst = G.effective_access("u_sales_analyst", ["c_tax_id", "c_contact_email"], pols, people)
    assert analyst.disclosure == G.DisclosureMode.sql_only
    assert analyst.masks == ("mask_customer_contact_email",)
    privacy = G.effective_access("p_officer", ["c_contact_email"], pols,
                                 people + (G.Principal(name="p_officer", principal_type="user",
                                                       member_of=["g_privacy_office"]),))
    assert privacy.masks == ()
    deny = G.AccessPolicy(name="no_agents", principals=["a_analytics_agent"], applies_to=["t_dim_customer"],
                          rule={"kind": "deny_rule"})
    assert G.effective_access("a_analytics_agent", ["t_dim_customer"], (*pols, deny), people).denied


# --------------------------------------------------------------------------- stewardship

def test_deprecated_requires_replacement_or_reason():
    with pytest.raises(ValidationError, match="replaced_by reference or a reason"):
        G.Deprecation()
    with pytest.raises(ValidationError, match="requires a deprecation"):
        G.Lifecycle(status="deprecated")
    assert G.Deprecation(reason="superseded").reason
    assert G.Deprecation(replaced_by="t_new").replaced_by.ref == "t_new"
    with pytest.raises(ValidationError, match="sunset_on is before"):
        G.Deprecation(reason="x", announced_on=date(2026, 5, 1), sunset_on=date(2026, 4, 1))


def test_certified_requires_owner_and_human_approver():
    assert G.Stewardship(**certified()).certified
    with pytest.raises(ValidationError, match="needs an owner"):
        G.Stewardship(**certified(owner=None))
    with pytest.raises(ValidationError, match="approval by a human"):
        G.Stewardship(**certified(authorship={}))
    ai_only = {"approvals": [{"by": {"actor_type": "ai_agent", "model_id": "m"}, "at": T1}]}
    with pytest.raises(ValidationError, match="approval by a human"):
        G.Stewardship(**certified(authorship=ai_only))
    rejected = {"approvals": [{"by": human(), "decision": "rejected"}]}
    with pytest.raises(ValidationError, match="approval by a human"):
        G.Stewardship(**certified(lifecycle={"status": "canonical"}, authorship=rejected))


def test_ai_drafted_definition_needs_later_human_approval():
    drafted = {"definition_origin": "ai_drafted", "drafted_by": {"actor_type": "ai_agent", "model_id": "m"},
               "drafted_at": T1}
    with pytest.raises(ValidationError, match="after it was drafted"):
        G.Stewardship(**certified(authorship={**drafted, "approvals": [{"by": human(), "at": T0}]}))
    with pytest.raises(ValidationError, match="recorded, dated"):
        G.Stewardship(**certified(authorship={**drafted, "approvals": [{"by": human()}]}))
    ok = G.Stewardship(**certified(authorship={**drafted, "approvals": [{"by": human(), "at": T1}]}))
    assert ok.authorship.human_approval() is not None
    # AI-drafted documentation alone is fine once a human approved
    assert G.Stewardship(**certified(authorship={"documentation_origin": "ai_drafted",
                                                 "approvals": [{"by": human(), "at": T0}]})).certified


def test_lifecycle_state_machine():
    lc = G.Lifecycle()
    lc = lc.transition(G.LifecycleStatus.in_review, at=T0)
    lc = lc.transition(G.LifecycleStatus.certified, at=T1)
    with pytest.raises(G.InvalidTransition):
        lc.transition(G.LifecycleStatus.draft, at=T1)
    with pytest.raises(ValidationError):
        lc.transition(G.LifecycleStatus.deprecated, at=T1)  # needs a deprecation
    dep = lc.transition(G.LifecycleStatus.deprecated, at=T1, deprecation=G.Deprecation(reason="old"))
    retired = dep.transition(G.LifecycleStatus.retired, at=T1)
    assert retired.deprecation.reason == "old" and len(retired.history) == 4
    with pytest.raises(ValidationError, match="cannot move from draft to certified"):
        G.Lifecycle(status="certified", history=[{"from_status": "draft", "to_status": "certified", "at": T0}])
    with pytest.raises(ValidationError, match="not a chain"):
        G.Lifecycle(status="certified", history=[
            {"from_status": "draft", "to_status": "in_review", "at": T0},
            {"from_status": "draft", "to_status": "in_review", "at": T0}])
    with pytest.raises(ValidationError, match="only allowed on deprecated"):
        G.Lifecycle(status="draft", deprecation={"reason": "x"})


def test_classification_rules():
    with pytest.raises(ValidationError, match="confidential or restricted"):
        G.Classification(pii=["contact"], sensitivity="internal")
    assert G.Classification(pii=["quasi_identifier"], sensitivity="internal")
    with pytest.raises(ValidationError):
        G.Classification(tags=["a", "a"])


def test_actor_must_be_identified():
    with pytest.raises(ValidationError):
        G.Actor()
    with pytest.raises(ValidationError):
        G.Actor(actor_type="ai_agent", display_name="bot")


def test_stewardship_findings_check_principal_types(example):
    _, kd, _ = example
    bad = G.Stewardship(**certified(owner="g_commercial_finance", owning_team="u_finance_lead",
                                    authorship={"approvals": [{"by": human("a_analytics_agent"), "at": T1}]}))
    msgs = G.stewardship_findings(bad, kd.principals)
    assert len(msgs) == 3


def test_v2_migration_mapping():
    m = G.migrate_v2_governance({"name": "rev", "owner": "u1", "certification": "certified",
                                 "sensitivity": "internal", "tags": ["kpi"],
                                 "ai_context": {"instructions": "say net", "examples": ["vq1"]}})
    st = G.Stewardship.model_validate(m["stewardship"])
    assert st.certified and st.authorship.approvals[0].evidence == "migrated"
    assert st.classification.tags == ("kpi",) and st.documentation.examples[0].ref == "vq1"
    assert "owner" not in m and "certification" not in m
    no_owner = G.Stewardship.model_validate(G.migrate_v2_governance({"certification": "certified"})["stewardship"])
    assert no_owner.lifecycle.status == G.LifecycleStatus.in_review
    dep = G.Stewardship.model_validate(G.migrate_v2_governance({"certification": "deprecated"})["stewardship"])
    assert dep.lifecycle.deprecation.reason
    assert G.migrate_v2_governance({"name": "x"}) == {"name": "x"}
    # a migrated approval cannot certify an AI-drafted definition
    with pytest.raises(ValidationError):
        G.Stewardship.model_validate({**m["stewardship"], "authorship": {
            **m["stewardship"]["authorship"], "definition_origin": "ai_drafted"}})


# --------------------------------------------------------------------------- access

def test_mask_strategy_must_fit_type_family():
    with pytest.raises(ValidationError, match="does not work on integer"):
        G.ColumnMaskRule(targets=["c1"], strategy={"kind": "partial_mask", "show_last": 4}, target_family="integer")
    with pytest.raises(ValidationError, match="does not work on string"):
        G.ColumnMaskRule(targets=["c1"], strategy={"kind": "truncate_time_mask", "to_grain": "year"},
                         target_family="string")
    with pytest.raises(ValidationError, match="does not work on string"):
        G.ColumnMaskRule(targets=["c1"], strategy={"kind": "constant_mask", "value": 0}, target_family="string")
    assert G.ColumnMaskRule(targets=["c1"], strategy={"kind": "nullify_mask"}, target_family="geography")
    assert G.ColumnMaskRule(targets=["c1"], strategy={"kind": "hash_mask"}, target_family="uuid")
    with pytest.raises(ValidationError):
        G.ColumnMaskRule(targets=[], strategy={"kind": "nullify_mask"})


def test_mask_findings_use_resolved_types():
    rule = G.ColumnMaskRule(targets=["amount", "email"], strategy={"kind": "email_mask"})
    from canonical_model.types import parse_type
    objs = {"amount": type("C", (), {"data_type": parse_type("decimal(18,2)")})(),
            "email": type("C", (), {"data_type": parse_type("string")})()}
    assert G.mask_findings(rule, objs.__getitem__) == ["amount: email_mask does not work on decimal"]


def test_row_filter_must_list_bound_attributes():
    pred = {"kind": "comparison", "op": "eq", "left": {"kind": "column_ref", "column": "region"},
            "right": {"kind": "parameter", "style": "session_variable", "name": "region"}}
    with pytest.raises(ValidationError, match="not listed in binds"):
        G.RowFilterRule(predicate=pred)
    assert G.RowFilterRule(predicate=pred, binds=["region"])
    with pytest.raises(ValidationError, match="predicate or source_text"):
        G.RowFilterRule()


def test_policy_shape_rules():
    with pytest.raises(ValidationError, match="needs applies_to"):
        G.AccessPolicy(name="p", rule={"kind": "disclosure_rule", "mode": "sql_only"})
    with pytest.raises(ValidationError, match="redirect needs redirect_to"):
        G.DisclosureRule(mode="redirect")
    with pytest.raises(ValidationError, match="both included and excepted"):
        G.AccessPolicy(name="p", principals=["g"], except_principals=["g"], applies_to=["t"],
                       rule={"kind": "disclosure_rule", "mode": "aggregates_only", "min_group_size": 5})
    with pytest.raises(ValidationError):
        G.MemberGrantRule(allowed_members=[])


# --------------------------------------------------------------------------- quality, lineage, glossary

def test_quality_check_specs():
    with pytest.raises(ValidationError, match="within \\[0, 1\\]"):
        G.FailureThreshold(value=2, unit="fraction")
    with pytest.raises(ValidationError, match="timestamp_field"):
        G.FreshnessCheck(expectation={"warn_after": {"quantity": 1, "unit": "day"}})
    with pytest.raises(ValidationError, match="bounds or compare_to"):
        G.RowCountCheck()
    # NamedElement tuples are name-checked by core ("used twice"); contracts add their own check.
    with pytest.raises(ValidationError, match="used twice|duplicate check name"):
        G.DataContract(name="c", target="t", checks=[
            {"name": "a", "target": "t", "stage": "source_contract", "spec": {"kind": "not_null_check", "columns": ["x"]}},
            {"name": "a", "target": "t", "stage": "source_contract", "spec": {"kind": "unique_check", "columns": ["x"]}}])
    with pytest.raises(ValidationError, match="stage"):
        G.QualityCheck(name="q", target="t", spec={"kind": "not_null_check", "columns": ["x"]})  # stage is required
    with pytest.raises(ValidationError, match="one boundary"):
        G.DataContract(name="c", target="t", checks=[
            {"name": "a", "target": "t", "stage": "mart", "spec": {"kind": "not_null_check", "columns": ["x"]}}])
    with pytest.raises(ValidationError, match="trigger before the error"):
        G.QualityCheck(name="q", target="t", stage="staging", spec={"kind": "not_null_check", "columns": ["x"]},
                       warn_when={"value": 10}, error_when={"value": 5})
    with pytest.raises(ValidationError, match="cannot have error_when"):
        G.QualityCheck(name="q", target="t", stage="staging", severity="warn",
                       spec={"kind": "not_null_check", "columns": ["x"]}, error_when={"value": 5})


def test_completeness_and_range_bounds():
    with pytest.raises(ValidationError, match="needs columns"):
        G.CompletenessCheck(mode="values")
    with pytest.raises(ValidationError, match="expected_keys_from, expected_count"):
        G.CompletenessCheck(mode="records")
    with pytest.raises(ValidationError, match="key_columns"):
        G.CompletenessCheck(mode="records", expected_keys_from="t_dim_product")
    with pytest.raises(ValidationError):
        G.CompletenessCheck(columns=["x"], min_fraction=1.5)
    # dates survive a JSON round trip as dates (left-to-right union)
    vr = G.ValidRange.model_validate_json(G.ValidRange(minimum=date(2019, 1, 1)).model_dump_json())
    assert vr.minimum == date(2019, 1, 1)
    assert G.ValidRange(minimum="A", maximum="Z").minimum == "A"


def test_shift_left_findings_and_criticality():
    st = G.Stewardship(criticality="critical")
    late = G.QualityCheck(name="late", target="t", stage="serving", spec={"kind": "not_null_check", "columns": ["x"]})
    mart = G.QualityCheck(name="mart", target="t", stage="mart", spec={"kind": "unique_check", "columns": ["x"]})
    early = G.QualityCheck(name="early", target="t", stage="staging", spec={"kind": "unique_check", "columns": ["x"]})
    low = G.QualityCheck(name="low", target="t", stage="serving", criticality="low",
                         spec={"kind": "not_null_check", "columns": ["x"]})
    found = G.shift_left_findings([late, mart, early, low], lambda r: st)
    assert [f.split(":")[0] for f in found] == ["late", "mart"]
    assert G.shift_left_findings([late]) == []  # criticality unknown without the asset's stewardship
    assert early.blocks_downstream(st) and not low.blocks_downstream(st)
    assert G.STAGE_RANK[G.CheckStage.source_contract] < G.STAGE_RANK[G.CheckStage.serving]
    assert G.STAGE_FOR_LAYER["staging"] is G.CheckStage.staging


def test_lineage_and_snapshot():
    with pytest.raises(ValidationError, match="itself"):
        G.LineageEdge(source="a", target="a")
    snap = G.Snapshot(target="m", version="1.0.0", taken_at=T0, content={"b": 1, "a": [1, 2]})
    assert snap.content == '{"a": [1, 2], "b": 1}'
    hash(snap)  # immutable and hashable
    term = G.GlossaryTerm(name="t", definition="d")
    assert G.Snapshot.of(term, "t", "1", T0).restore(G.GlossaryTerm) == term


def test_glossary_rules(example):
    _, kd, _ = example
    gl = kd.glossary
    rev = next(t for t in gl if t.name == "revenue")
    assert {t.name for t in G.narrower_terms(rev, gl)} == {"gross_sales", "net_sales"}
    active = next(t for t in gl if t.name == "active_customer")
    reg = next(t for t in gl if t.name == "registered_customer")
    assert [t.name for t in G.related_terms(reg, gl)] == ["active_customer"]
    assert active.lookback_window.quantity == 90
    with pytest.raises(ValidationError, match="itself"):
        G.GlossaryTerm(name="x", definition="d", broader=["x"])
    with pytest.raises(ValidationError, match="exact binding"):
        G.GlossaryTerm(name="x", definition="d", bindings=[{"target": "m", "match": "close"}],
                       stewardship=certified())
    with pytest.raises(ValidationError, match="duplicate synonym"):
        G.GlossaryTerm(name="x", definition="d", synonyms=["NS"], abbreviations=["ns"])


# --------------------------------------------------------------------------- knowledge

def test_eval_gate_thresholds_in_unit_interval():
    for bad in (-0.1, 1.5):
        with pytest.raises(ValidationError):
            K.LaunchGate(threshold=bad)
        with pytest.raises(ValidationError):
            K.DomainThreshold(domain="d", threshold=bad)
    assert K.LaunchGate(threshold=0.9).threshold == 0.9
    case = {"name": "c", "question": "q", "assertions": [{"kind": "rubric_assertion", "criterion": "x"}]}
    with pytest.raises(ValidationError, match="gate needs 3 cases"):
        K.EvalSet(name="s", cases=[case], gate={"threshold": 0.9, "min_cases": 3})
    with pytest.raises(ValidationError, match="domain 'x' needs"):
        K.EvalSet(name="s", cases=[case], gate={"threshold": 0.9, "per_domain": [{"domain": "x", "threshold": 0.5}]})


def test_value_assertions_need_a_pin():
    with pytest.raises(ValidationError, match="need a pin"):
        K.EvalCase(name="c", question="q", assertions=[{"kind": "answer_value_assertion", "expected": 3}])
    assert K.EvalCase(name="c", question="q", pin={"as_of": date(2026, 9, 30)},
                      assertions=[{"kind": "answer_value_assertion", "expected": 3}])
    with pytest.raises(ValidationError):
        K.EvalPin()
    with pytest.raises(ValidationError):
        K.EvalCase(name="c", question="q", assertions=[])


def test_verified_query_rules():
    sq = {"measures": [{"kind": "semantic_ref", "target": "m"}]}
    assert K.VerifiedQuery(name="v", question="q", semantic_query=sq)  # draft candidate
    with pytest.raises(ValidationError, match="semantic_query or sql"):
        K.VerifiedQuery(name="v", question="q")
    with pytest.raises(ValidationError, match="lack a verification"):
        K.VerifiedQuery(name="v", question="q", semantic_query=sq, stewardship=certified())
    with pytest.raises(ValidationError, match="made by a human"):
        K.Verification(verified_by={"actor_type": "ai_agent", "model_id": "m"}, verified_at=T0)


def test_provenance_rules():
    base = {"question": "q", "answered_at": T0, "answered_by": {"actor_type": "ai_agent", "model_id": "m"},
            "source_tier": "transformation_graph", "confidence": {"level": "low"}}
    with pytest.raises(ValidationError, match="must carry the sql"):
        K.AnswerProvenance(**base, disclosure="sql_only")
    with pytest.raises(ValidationError, match="owning team"):
        K.AnswerProvenance(**base, disclosure="redirect")
    with pytest.raises(ValidationError, match="objects it used"):
        K.AnswerProvenance(**{**base, "source_tier": "semantic_layer"})
    with pytest.raises(ValidationError):
        K.Confidence(level="high", score=1.2)
    assert "Not reviewed" in K.AnswerProvenance(**base).footer()


def test_routing_order_and_disambiguation():
    assert [s.tier for s in K.DEFAULT_SOURCE_ROUTING.steps] == list(G.SourceTier)
    with pytest.raises(ValidationError, match="most to least trusted"):
        K.SourceRoutingPolicy(name="r", steps=[{"tier": "query_corpus", "instruction": "a"},
                                               {"tier": "semantic_layer", "instruction": "b"}])
    cands = [{"alias": "a", "target": "t1", "when": "x"}, {"alias": "b", "target": "t2", "when": "y"}]
    with pytest.raises(ValidationError, match="not a candidate alias"):
        K.DisambiguationRule(name="d", phrases=["p"], candidates=cands, default="z")
    with pytest.raises(ValidationError, match="needs a default"):
        K.DisambiguationRule(name="d", phrases=["p"], candidates=cands)
    assert K.DisambiguationRule(name="d", phrases=["p"], candidates=cands, on_ambiguity="ask_user")


def test_staleness_controls(example):
    _, kd, _ = example
    rules = kd.co_change_rules
    changed = [K.ChangedArtifact(ref="m_sales_lines")]
    assert K.co_change_violations(rules, changed) == [("sales_model_needs_reference_update", "warn")]
    assert K.co_change_violations(rules, changed + [K.ChangedArtifact(ref="rd_sales")]) == []
    assert K.co_change_violations(rules, changed, labels=["no-doc-change"]) == []
    with pytest.raises(ValidationError, match="worse than warn_at"):
        K.MonitoringSignal(name="s", signal_kind="correction_rate", definition="d", computed_from="answer_provenance",
                           window={"quantity": 7, "unit": "day"}, evaluated_every={"quantity": 7, "unit": "day"},
                           desired_direction="lower_is_better", threshold={"warn_at": 0.1, "alert_at": 0.05})
    with pytest.raises(ValidationError):
        K.KpiSanityCheck(name="k", measure="m", blessed={"name": "b"}, period={"quantity": 1, "unit": "month"},
                         tolerance=2, evaluated_every={"quantity": 1, "unit": "day"})


def test_findings_flag_deprecated_use(example, catalog_doc):
    _, kd, ol = example
    rd = next(r for r in kd.reference_documents if r.name == "sales_reference")
    bad_rd = rd.model_copy(update={"key_tables": rd.key_tables + (K.KeyTableNote(table="t_sales_daily_legacy"),)})
    bad = kd.model_copy(update={"reference_documents": (kd.reference_documents[0], bad_rd)})
    idx = K.KnowledgeIndex(bad, ol)
    assert any("deprecated table t_sales_daily_legacy" in f for f in K.knowledge_findings(idx, bad))


def test_reference_document_shapes():
    with pytest.raises(ValidationError, match="router needs navigation"):
        K.ReferenceDocument(name="r", skill_kind="knowledge_router", use_when="x")
    with pytest.raises(ValidationError, match="quick_reference"):
        K.ReferenceDocument(name="r", use_when="x")
    with pytest.raises(ValidationError):
        K.ReferenceDocument(name="r", skill_kind="runbook", use_when="x", version="v1")


def test_annotation_merge():
    term = G.GlossaryTerm(name="t", definition="d")
    ann = K.StewardshipAnnotation(target="t", stewardship={"owner": "u1"})
    assert K.apply_annotation(term, ann).stewardship.owner.ref == "u1"
    other = term.model_copy(update={"stewardship": G.Stewardship(owner="u2")})
    with pytest.raises(ValueError, match="disagree"):
        K.apply_annotation(other, ann)


# --------------------------------------------------------------------------- guidance

def _fillable(mod):
    return [c for _, c in inspect.getmembers(mod, inspect.isclass)
            if c.__module__ == mod.__name__ and "kind" in getattr(c, "model_fields", {})
            and not c.__dict__.get("cam_base_class", False)]


def test_every_class_has_docstring_and_guidance_line():
    for mod in (G, K):
        for cls in _fillable(mod):
            summary, guidance = K._doc_parts(cls)
            assert summary, f"{cls.__name__} lacks a plain-words summary"
            assert guidance, f"{cls.__name__} lacks an 'AI fill-in guidance' line"


def test_kinds_are_unique():
    kinds = [c.model_fields["kind"].default for mod in (G, K) for c in _fillable(mod)]
    assert len(kinds) == len(set(kinds))


def test_guidance_pack(example):
    pack = K.guidance_pack()
    json.dumps(pack)  # serialisable
    by = {c["class"]: c for c in pack["classes"]}
    gt = by["GlossaryTerm"]
    assert gt["kind"] == "glossary_term" and "definition" in gt["human_approval_fields"]
    assert "lookback_window" in gt["human_approval_fields"]
    assert any(f["name"] == "counts_entity" and f["link"]["target"] == "Entity" for f in gt["fields"])
    assert pack["rules"]["source_routing"][0]["tier"] == "semantic_layer"
    assert "Stewardship" in by and "AnswerProvenance" in by
    md = K.render_guidance_markdown(pack)
    assert "## GlossaryTerm (`glossary_term`)" in md
    _, kd, _ = example
    ann = {a.target.ref: a.stewardship for a in kd.stewardship_annotations}["ms_net_sales"]
    term = G.GlossaryTerm(name="n", definition="d", stewardship=ann)
    ig = K.instance_guidance(term)
    assert "human_approval" in ig["instance_guidance"] and ig["agent_instructions"]


def test_annotate_schema_adds_guidance():
    from canonical_model.document import CanonicalDocument
    schema = CanonicalDocument.model_json_schema()
    out = K.annotate_schema(schema)
    assert "x-ai-guidance" in out["$defs"]["GlossaryTerm"]
    assert "x-ai-guidance" not in schema["$defs"]["GlossaryTerm"]  # input untouched
    assert out["$defs"]["GlossaryTerm"]["properties"]["definition"]["x-human-approval"] is True


# --------------------------------------------------------------------------- fallback resolution

def _gs(entities=(), reachable=(), time=None):
    return K.GrainSpec(entities=entities, reachable=reachable, time_grain=time)


def test_grain_match():
    line = _gs(["invoice_line"], ["customer", "region", "product"])
    assert K.grain_match(_gs(["customer"], time="day"), line) is K.GrainMatch.rollup
    assert K.grain_match(_gs(["customer"], time="day"), _gs(["customer"], time="day")) is K.GrainMatch.exact
    assert K.grain_match(_gs(["region"], time="day"), _gs(["region"], time="month")) is K.GrainMatch.coarser
    assert K.grain_match(_gs(["warehouse"]), line) is K.GrainMatch.missing_entity
    assert K.grain_match(_gs(["customer"]), None) is K.GrainMatch.unknown
    tg = type("TG", (), {"entities": (), "columns": ("product_id", "snapshot_date"), "time_grain": None,
                         "statement": "one row per product per day"})()
    assert K.GrainSpec.from_table_grain(tg, ["product_id", "category"]).reachable == ("category",)


def test_rank_candidates_prefers_referenced_certified_and_skips_deprecated(example):
    _, kd, ol = example
    ann = {a.target.ref: a.stewardship for a in kd.stewardship_annotations}
    sig = {s.target.ref: s for s in ol.ranking_signals}
    policy = next(p for p in kd.ranking_policies if p.name == "commercial_ranking")
    cands = [
        K.RankingCandidate(ref="t_fct_sales_line", grain=_gs(["invoice_line"], ["customer", "region"]),
                           signals=sig["t_fct_sales_line"], stewardship=ann["t_fct_sales_line"]),
        K.RankingCandidate(ref="t_sales_daily_legacy", grain=_gs(["region"], time="day"),
                           signals=sig["t_sales_daily_legacy"], stewardship=ann["t_sales_daily_legacy"]),
        K.RankingCandidate(ref="t_unknown_grain"),
        K.RankingCandidate(ref="t_monthly", grain=_gs(["customer"], time="month")),
    ]
    now = datetime(2026, 12, 1, tzinfo=timezone.utc)
    ranked = K.rank_candidates(_gs(["customer"], time="day"), cands, policy, now)
    assert ranked[0].ref == "t_fct_sales_line" and not ranked[0].excluded and ranked[0].grain is K.GrainMatch.rollup
    legacy = next(r for r in ranked if r.ref == "t_sales_daily_legacy")
    assert legacy.excluded and legacy.replaced_by == "t_fct_sales_line"
    assert next(r for r in ranked if r.ref == "t_monthly").excluded  # coarser grain
    unknown = next(r for r in ranked if r.ref == "t_unknown_grain")
    assert not unknown.excluded and unknown.score < ranked[0].score
    assert [r.excluded for r in ranked] == sorted(r.excluded for r in ranked)


def test_compute_ranking_signals():
    usage = [G.UsageStat(target="t", period_start=T0, period_end=T1, query_count=5, distinct_users=2),
             G.UsageStat(target="u", period_start=T0, period_end=T1, query_count=9)]
    lineage = [G.LineageEdge(source="t", target="m1"), G.LineageEdge(source="t", target="m2"),
               G.LineageEdge(source="x", target="t")]
    sig = K.compute_ranking_signals("t", usage, lineage, T1)
    assert (sig.query_reference_count, sig.distinct_users, sig.lineage_fan_out, sig.last_used_at) == (5, 2, 2, T1)


def test_resolve_concept_chain_and_provenance():
    req = K.ConceptRequest(question="units shipped per customer yesterday", concept="shipped_units",
                           grain=_gs(["customer"], time="day"))
    calls = []

    def semantic(request, step):
        calls.append(step.tier)
        return None  # not covered by the semantic layer

    cands = [K.RankingCandidate(ref="t_fct_sales_line", grain=_gs(["invoice_line"], ["customer"]))]
    resolvers = {K.ResolutionMethod.governed_lookup: semantic,
                 K.ResolutionMethod.ranked_lineage: K.ranked_lineage_resolver(lambda r: cands)}
    res = K.resolve_concept(req, resolvers)
    assert res.hit.tier is G.SourceTier.transformation_graph and res.hit.objects == ("t_fct_sales_line",)
    assert [t.outcome for t in res.trace] == ["moved_on", "skipped", "answered"]
    prov = K.AnswerProvenance(question=req.question, answered_at=T1, answered_by={"actor_type": "ai_agent", "model_id": "m"},
                              confidence={"level": "medium"}, **res.provenance_fields())
    assert prov.resolution_method is K.ResolutionMethod.ranked_lineage
    nothing = K.resolve_concept(req, {K.ResolutionMethod.governed_lookup: semantic})
    assert nothing.hit is None and len(nothing.trace) == len(K.DEFAULT_SOURCE_ROUTING.steps)
    # owner's order, as data: semantic -> references -> lineage+ranking -> raw search
    assert [s.effective_method.value for s in K.DEFAULT_SOURCE_ROUTING.steps][:4] == [
        "governed_lookup", "reference_lookup", "ranked_lineage", "raw_search"]


def test_routing_step_method_rules():
    with pytest.raises(ValidationError, match="transformation graph"):
        K.RoutingStep(tier="semantic_layer", method="ranked_lineage", instruction="x")
    with pytest.raises(ValidationError, match="ranking policy"):
        K.RoutingStep(tier="curated_reference", instruction="x", ranking_policy="rp")


# --------------------------------------------------------------------------- v4: concept resolution in a catalog

ENGINEERING = ROOT / "examples" / "engineering.yaml"
NOW = datetime(2026, 12, 12, tzinfo=timezone.utc)


def _doc_from(path, change=None):
    """Load an example, optionally changing its YAML data first."""
    from canonical_model import load_document
    data = yaml.safe_load(path.read_text())
    if change is not None:
        change(data)
    return load_document(yaml.safe_dump(data, sort_keys=False))


@pytest.fixture(scope="module")
def kcat(example):
    from canonical_model import Catalog
    return Catalog(example[0])


@pytest.fixture(scope="module")
def ecat():
    from canonical_model import Catalog
    return Catalog(_doc_from(ENGINEERING))


@pytest.mark.parametrize("phrase", ["revenue", "sales", "turnover", "Revenue", "net revenue", "net sales"])
def test_revenue_words_give_net_sales_as_the_stated_default(kcat, phrase):
    r = K.resolve_in_catalog(kcat, phrase, now=NOW)
    assert r.answer == "commercial.sales_lines.net_sales"
    assert r.hit.tier is G.SourceTier.semantic_layer
    if phrase.lower() in ("revenue", "sales", "turnover"):
        assert r.governed.rule == "revenue_means" and "default" in r.statement
        assert "commercial.sales_lines.gross_sales" in {o.target for o in r.clarify}  # the alternative to mention


def test_active_customers_gives_the_certified_90_day_segment(kcat):
    r = K.resolve_in_catalog(kcat, "active customers", now=NOW)
    assert r.answer.endswith("active_customer_90d") and r.governed.certified


def test_customers_asks_the_user(kcat):
    r = K.resolve_in_catalog(kcat, "customers", now=NOW)
    assert r.answer is None and len(r.clarify) == 2 and r.governed.policy == "ask_user"


@pytest.mark.parametrize("phrase,want", [("GS", "commercial.sales_lines.gross_sales"),
                                         ("DOS", "commercial.inventory.days_of_supply")])
def test_abbreviations_resolve_through_the_glossary(kcat, phrase, want):
    assert K.resolve_in_catalog(kcat, phrase, now=NOW).answer == want


def test_deprecated_tables_never_win_and_name_their_replacement(kcat):
    r = K.resolve_in_catalog(kcat, "amount", now=NOW)
    assert r.answer == "warehouse.analytics.marts.fct_sales_line"
    legacy = next(c for c in r.hit.candidates if c.ref.endswith("sales_daily_legacy"))
    assert legacy.excluded and legacy.replaced_by == "warehouse.analytics.marts.fct_sales_line"


def test_no_answer_is_better_than_a_guess(kcat):
    r = K.resolve_in_catalog(kcat, "sales last quarter", now=NOW)
    assert r.hit is None


def test_status_is_read_in_one_place(kcat):
    v = K.view_of(kcat)
    net = kcat.resolve("commercial.sales_lines.net_sales")
    assert v.book.status(net) == G.effective_status(net, v.book.of(net))
    assert v.book.is_certified(net)


def test_two_rules_claiming_one_phrase_ask_the_user_and_raise_a_finding(example):
    def change(d):
        d["disambiguation_rules"].append({
            "kind": "disambiguation_rule", "id": "dr_turnover", "name": "turnover_means",
            "phrases": ["turnover"], "candidates": [
                {"alias": "gross", "target": "gt_gross_sales", "when": "Always."},
                {"alias": "net", "target": "gt_net_sales", "when": "Never."}],
            "default": "gross", "on_ambiguity": "use_default_and_state"})
    from canonical_model import Catalog
    doc = _doc_from(EXAMPLE, change)
    r = K.resolve_in_catalog(Catalog(doc), "turnover", now=NOW)
    assert r.answer is None and r.clarify
    recs = K.knowledge_finding_records(K.KnowledgeIndex(doc, example[2]), doc)
    assert any(f.rule == "DIS01" and "turnover" in f.message for f in recs)


# --------------------------------------------------------------------------- v4: grain end to end

def test_weekly_never_answers_monthly():
    assert K.grain_match(_gs(time="month"), _gs(time="week")) is K.GrainMatch.misaligned
    assert K.grain_match(_gs(time="month"), _gs(time="day")) is K.GrainMatch.rollup
    assert K.grain_match(_gs(time="week"), _gs(time="day")) is K.GrainMatch.rollup
    assert not K.time_rolls_up("week", "month") and K.time_rolls_up("day", "week")


def test_snapshot_tables_never_add_periods_up():
    daily_stock = K.GrainSpec(entities=("product",), time_grain="day", snapshot=True)
    assert K.grain_match(_gs(["product"]), daily_stock) is K.GrainMatch.snapshot_rollup
    assert K.grain_match(_gs(["product"], time="month"), daily_stock) is K.GrainMatch.snapshot_rollup
    assert K.grain_match(_gs(["product"], time="day"), daily_stock) is K.GrainMatch.exact


def test_declared_fact_grain_reaches_ranking(ecat):
    v = K.view_of(ecat)
    inv = v.grain_of("warehouse.analytics.marts.fact_inventory_daily")
    assert inv.snapshot and inv.time_grain.unit.value == "day" and set(inv.entities) == {"product", "distribution_center"}
    lines = v.grain_of("warehouse.analytics.marts.fact_order_line")
    assert {"product", "customer"} <= set(lines.reachable)
    r = K.resolve_in_catalog(ecat, "quantity_on_hand", asked_grain=K.GrainSpec(entities=("product",), time_grain="month"))
    assert r.answer == "warehouse.analytics.marts.fact_inventory_daily"
    assert r.hit.candidates[0].grain is K.GrainMatch.snapshot_rollup


def test_ranking_prefers_marts_and_keeps_raw_as_a_hint(ecat):
    r = K.resolve_in_catalog(ecat, "order lines")
    assert r.answer == "warehouse.analytics.marts.fact_order_line"
    raw = next(c for c in r.hit.candidates if ".raw_erp." in c.ref)
    assert raw.excluded and any("raw" in x for x in raw.reasons)
    scores = {c.ref: c.score for c in r.hit.candidates}
    stg = next(k for k in scores if ".staging." in k)
    assert scores["warehouse.analytics.marts.fact_order_line"] > scores[stg]


def test_trust_tier_hint_only_is_read_by_ranking():
    policy = K.RankingPolicy(name="p")
    hint = K.RankingCandidate(ref="t_hint", grain=_gs(["customer"]),
                              stewardship=G.Stewardship(trust_tier="query_corpus"))
    plain = K.RankingCandidate(ref="t_plain", grain=_gs(["customer"]))
    ranked = K.rank_candidates(_gs(["customer"]), [hint, plain], policy, NOW)
    assert ranked[0].ref == "t_plain" and next(r for r in ranked if r.ref == "t_hint").excluded


def test_a_transformation_model_and_its_relation_are_one_candidate(ecat):
    v = K.view_of(ecat)
    r = K.resolve_in_catalog(ecat, "order lines")
    refs = [c.ref for c in r.hit.candidates]
    assert len(refs) == len(set(refs))
    assert not any(v.is_copy(x) for x in refs)


def test_lineage_fan_out_counts_distinct_readers():
    lineage = [G.LineageEdge(source="t", target="m1"), G.LineageEdge(source="t", target="m1"),
               G.LineageEdge(source="t", target="m2")]
    assert K.compute_ranking_signals("t", [], lineage, T1).lineage_fan_out == 2


def test_one_lineage_graph_includes_transformation_dependencies(ecat):
    g = K.lineage_graph(ecat)
    assert g is K.view_of(ecat).lineage_graph() and len(g.edges) > 10
    assert g.fan_out("warehouse.analytics.raw_erp.order_lines") >= 1


# --------------------------------------------------------------------------- v4: governance

def test_no_self_approval():
    me = {"principal": "u1"}
    with pytest.raises(ValidationError, match="no self-approval"):
        G.Stewardship(owner="u1", lifecycle={"status": "certified"},
                      authorship={"drafted_by": me, "drafted_at": T0, "approvals": [{"by": me, "at": T1}]})


def test_a_later_rejection_removes_certification():
    st = G.Stewardship(**certified(authorship={"approvals": [
        {"by": human("u2"), "at": T0, "round": 1},
        {"by": human("u3"), "at": T1, "round": 2, "decision": "rejected"}]}))
    assert not st.certified and G.effective_status(None, st).value == "in_review"


def test_approvals_are_tied_to_a_definition_version_and_hash():
    term = G.GlossaryTerm(name="x", definition="first wording")
    h = G.definition_hash(term)
    good = G.Stewardship(**certified(authorship={"approvals": [{"by": human("u2"), "at": T1, "definition_hash": h}]}))
    assert not G.trust_problems(term, good)
    changed = term.model_copy(update={"definition": "second wording"})
    assert G.trust_problems(changed, good) and G.effective_status(changed, good).value == "in_review"


def test_glossary_duplicate_labels_and_broader_cycles_are_findings():
    a = G.GlossaryTerm(name="a", definition="d", synonyms=["Turn Over"], broader=["b"])
    b = G.GlossaryTerm(name="b", definition="d", synonyms=["turn_over"], broader=["a"])
    codes = " ".join(G.glossary_findings([a, b]))
    assert "turn over" in codes.lower() and "cycle" in codes.lower()


def test_undeclared_user_attribute_in_a_policy_is_a_finding():
    pol = G.AccessPolicy(name="p", applies_to=["m"], rule={"kind": "row_filter_rule", "binds": ["ua_missing"], "predicate": {
        "kind": "comparison", "op": "eq", "left": {"kind": "column_ref", "column": "region"},
        "right": {"kind": "parameter", "style": "session_variable", "name": "region", "binds": "ua_missing"}}})
    assert G.policy_findings(pol, attributes=[])


def test_answer_time_access(kcat):
    rep = K.answer_access(kcat, "field_rep_east", ["commercial.sales_lines.net_sales"])
    assert rep.allowed and rep.row_filters[0].sql == "region IN ('EAST')" and rep.where_sql() == "(region IN ('EAST'))"
    nobody = K.answer_access(kcat, "field_rep_east", ["commercial.sales_lines.net_sales"], attributes={"ua_region": []})
    assert nobody.row_filters[0].deny_all and nobody.row_filters[0].sql == "FALSE"
    mask = K.answer_access(kcat, "sales_analyst", ["commercial.sales_lines.customer_email"])
    assert mask.masks and mask.masks[0].fits and mask.masks[0].family == "string"
    privacy = K.answer_access(kcat, "sales_analyst", ["warehouse.analytics.marts.dim_customer.tax_id"])
    assert privacy.sql_only and not privacy.return_results and privacy.message


def test_resolution_carries_access(kcat):
    r = K.resolve_in_catalog(kcat, "net sales", principal="field_rep_east", now=NOW)
    assert r.access is not None and r.access.row_filters


def test_v3_freshness_moves_to_stewardship():
    old = {"owner": "u1", "documentation": {"grain": "g", "freshness": {"warn_after": {"quantity": 1, "unit": "day"}}}}
    new = G.migrate_v3_stewardship(old)
    assert "freshness" in new and "freshness" not in new["documentation"]
    assert G.migrate_v3_stewardship(new) == new
    assert G.Stewardship(**old).freshness is not None


def test_docstrings_teach_in_plain_words():
    import re
    from canonical_model import stewardship as S
    bad = re.compile(r"\b(?:[MLD][1-4]-\d\d|D-[A-Z]+-[A-Z]+|decision \d)\b|\b(?:Strategy|Memento|Visitor) pattern")
    for mod in (G, K, S):
        for name, obj in inspect.getmembers(mod):
            if getattr(obj, "__module__", None) != mod.__name__:
                continue
            doc = inspect.getdoc(obj) or ""
            assert not bad.search(doc), f"{mod.__name__}.{name}: {bad.search(doc).group(0)}"
        assert not bad.search(mod.__doc__ or ""), mod.__name__


def test_hash_masks_report_weakness_and_their_output_type():
    weak = G.AccessPolicy(name="p", rule={"kind": "column_mask_rule", "targets": ["c"],
                                          "strategy": {"kind": "hash_mask", "algorithm": "md5"}})
    found = " ".join(G.policy_findings(weak, attributes=[]))
    assert "md5" in found and "salt" in found
    sound = G.HashMask(algorithm="hmac_sha256", salt_secret="pii_salt")
    assert not sound.weaknesses()
    with pytest.raises(ValidationError, match="must name a secret"):
        G.HashMask(salt_secret="AKIAIOSFODNN7EXAMPLE")
    assert sound.output_family(G.TypeFamily.integer) is G.TypeFamily.string
    assert G.NullifyMask().output_family(G.TypeFamily.integer) is G.TypeFamily.integer
    nested = G.ColumnMaskRule(targets=["c"], strategy={"kind": "nullify_mask"}, field_path=("contact", "email"))
    assert nested.field_path == ("contact", "email")


def _run(results, **kw):
    return K.EvalRun(eval_set="s", eval_set_version="1.0.0", started_at=T1, model_id="m", results=results, **kw)


def _case(name, ok=True, **kw):
    return K.CaseResult(case=name, assertion_results=[{"index": 0, "passed": ok}], **kw)


def test_launch_gate_blocks_new_failures_and_flaky_cases():
    cases = [{"name": n, "question": "q", "assertions": [{"kind": "disclosure_assertion", "expected_mode": "full_results"}]}
             for n in "abc"]
    es = K.EvalSet(name="s", cases=cases, gate={"threshold": 0.5, "min_repeats": 3, "pass_share_per_case": 1.0})
    base = _run([_case("a", repeats=3), _case("b", repeats=3), _case("c", False, repeats=3)])
    now = _run([_case("a", repeats=3), _case("b", False, repeats=3), _case("c", repeats=3, repeats_passed=2)])
    v = now.gate_verdict(es, base)
    text = " ".join(v.reasons)
    assert not v.passed and "baseline and fail now: b" in text and "only some repeats: c" in text
    once = _run([_case("a"), _case("b"), _case("c")])
    assert "fewer than 3 times" in " ".join(once.gate_verdict(es).reasons)
