# KNOWLEDGE integration requests (for the lead and other owners)

Files owned: canonical_model/governance.py, canonical_model/knowledge.py, tests/test_knowledge.py,
examples/knowledge.yaml. Test: `cd /root/v3/canonical-model && python3 -I -m pytest -q tests/test_knowledge.py` (41 pass).

## 1. core.py (FIXER): replace the governance mixins
- Remove `Owned`, `Certifiable`, `Classified`, `Tagged`, `Governed` from core. Every class that inherits `Governed`
  inherits `governance.Stewarded` instead (one field `stewardship: Stewardship | None`). D-GOV-PART.
  Import direction: core must not import governance; classes in semantic/physical/dimensional/engineering import
  `Stewarded` from governance (governance imports only core and sql, so there is no cycle).
- `Sensitivity` can stay in core (governance imports it) or move to governance; either works.
- Add `migrate_v2_governance` (governance) to the v2 -> v3 chain in `versioning` (walks every object dict).
- Roles: `knowledge.KNOWLEDGE_ROLES` lists the roles my links target (Maskable, Securable, GlossaryTarget,
  DisambiguationTarget, KnowledgeSubject, Relation, Testable, LineageNode, LineageProcess, SemanticMember, Measure,
  Bindable). Please move these into `cam_roles` on the owning classes (or core ROLES) and then I delete the table.
  New role targets this round: `RankingPolicy` (class name), `Relation` for `CompletenessCheck.expected_keys_from`.

## 2. document.py (FIXER): collections to add to CanonicalDocument
Definitions (from `KnowledgeDocument`): principals, user_attributes, access_policies, glossary,
disambiguation_rules, quality_checks, contracts, lineage, verified_queries, eval_sets, reference_documents,
routing_policies, ranking_policies (new), co_change_rules, monitoring_signals, sanity_checks,
stewardship_annotations.
Observations stay in a separate `ObservationLog` (D-KN-OBS): eval_runs, check_results, answers, usage,
ranking_signals (new). Recommendation: do not merge it into CanonicalDocument; ship it as a sibling document.
After the merge `KnowledgeDocument` can become an alias or be deleted; `KnowledgeIndex` already resolves across
several roots.

## 3. semantic.py (FIXER): remove duplicates
- Remove `semantic.VerifiedExample`; use `knowledge.VerifiedQuery` (question, SemanticQuery and/or SQL, answer,
  verification, uses). Migration: name/question/query -> same fields; add `verification` with origin migrated.
- Remove `semantic.AIContext`; its parts are `Stewardship.documentation`: instructions -> `agent_instructions`,
  examples -> `examples` (refs to VerifiedQuery), descriptions -> `ai_description`. `migrate_v2_governance`
  already does this mapping.
- `certified` flags in the facade read `stewardship.certified` (property; true for certified and canonical).

## 4. facade.py (FIXER): fallback resolution interface (owner ask)
Everything is in `knowledge`; the facade only supplies catalog lookups.
```python
from canonical_model.knowledge import (ConceptRequest, GrainSpec, RankingCandidate, ResolutionMethod,
    Resolution, TierResolver, resolve_concept, ranked_lineage_resolver, DEFAULT_SOURCE_ROUTING)

def resolve_concept(request: ConceptRequest,
                    resolvers: Mapping[ResolutionMethod, TierResolver],
                    policy: SourceRoutingPolicy = DEFAULT_SOURCE_ROUTING) -> Resolution
# TierResolver: (request: ConceptRequest, step: RoutingStep) -> ResolutionHit | None   (None = move on)
def ranked_lineage_resolver(candidates_for: Callable[[ConceptRequest], Iterable[RankingCandidate]],
                            policies: Mapping[str, RankingPolicy] | None = None,
                            now: datetime | None = None) -> TierResolver
def rank_candidates(asked_grain: GrainSpec | None, candidates: Iterable[RankingCandidate],
                    policy: RankingPolicy = DEFAULT_RANKING_POLICY, now=None) -> list[RankedCandidate]
```
Suggested facade method: `Catalog.resolve(question, concept=None, grain=None, principal=None) -> Resolution` that
wires four resolvers:
- governed_lookup: find certified/canonical members (glossary bindings first, then names/synonyms); must apply
  access policies (`governance.effective_access`) before returning.
- reference_lookup: ReferenceDocuments whose triggers match, and VerifiedQueries.
- ranked_lineage: `ranked_lineage_resolver(candidates_for)` where `candidates_for` walks LineageEdges upstream from
  the semantic objects nearest the concept (glossary bindings, model sources) and builds `RankingCandidate(ref,
  grain=GrainSpec.from_table_grain(table_grain, reachable=fk entities), signals=<latest RankingSignals>,
  stewardship=<inline or annotation>)`.
- raw_search: text search over catalog names/descriptions and the query corpus; return hits flagged as hints.
Copy `Resolution.provenance_fields()` into `AnswerProvenance` (source_tier, resolution_method, objects_used).
Aggregate awareness (rollups) stays FIXER's planner rule: the resolver returns the canonical object; the planner
may then choose a derived rollup. Rollups should never be returned as candidates (exclude `derived_from` artifacts
in `candidates_for`), so agents resolve concepts only to canonical objects.

## 5. ENGINEERING
- `QualityCheck` now REQUIRES `stage` (CheckStage: source_contract, ingestion, staging, transform, mart, serving)
  and has optional `criticality` (inherits `Stewardship.criticality` of the target). New spec kind
  `completeness_check`. `DataContract` has `stage` (default source_contract) and its checks must use that stage.
  If engineering.yaml builds checks, add `stage`.
- `governance.STAGE_FOR_LAYER` maps your `LayerKind` values to a default check stage; use it when you generate
  checks for a model.
- Put `criticality` on pipelines/assets through `Stewardship.criticality` (critical/high/medium/low).
- Derived artifacts (rollups, MVs, caches): mark their stewardship `authorship.definition_origin: generated`;
  freshness/consistency checks vs source can be `RowCountCheck(compare_to=..., tolerance=...)` and
  `FreshnessCheck` at stage `serving` or `mart`.
- Add your pipeline/step classes to the `LineageProcess` role (used by `LineageEdge.via`).
- `UsageStat` + `LineageEdge` feed `compute_ranking_signals`; if you model query history, link it there.

## 6. TYPES
- `governance` imports `DataType`, `TypeFamily` from core; switch to types.py when the integrator moves them.
  Mask compatibility (`_STRINGISH`, `_NUMERIC`, `_TEMPORAL`) uses family values string/integer/decimal/float/date/
  timestamp/timestamp_tz; tell me if family names change.

## 7. Known state at hand-off
- tests/test_model.py fails in 5 places from in-progress FIXER work (not governance/knowledge).
- examples/knowledge.yaml context document uses the current semantic shape (`source: {kind: relation_source}`,
  ratio inputs as `{measure: ...}`); if semantic changes again the two context tests skip, not fail.
