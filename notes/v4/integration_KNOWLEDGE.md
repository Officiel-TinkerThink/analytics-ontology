# KNOWLEDGE integration notes, CAM v4 (governance.py, knowledge.py, stewardship.py)

State: `python3 -I -m pytest -q tests/test_knowledge.py` gives 74 passed against the live v4 package.
The examples `knowledge.yaml` and `knowledge_observations.yaml` are v4 native (`model_version: 4.0.0`,
`engine_profile`, freshness in `stewardship.freshness`, `ms_net_sales` has `unit: IDR`).

## 1. Functions the facade should call (exact signatures)

Concept resolution (decision 7): one entry point that already reads glossary, disambiguation rules and
stewardship first, then curated references, ranked lineage (grain, layer, trust, the one lineage graph), raw search.

```python
knowledge.resolve_in_catalog(catalog, concept: str, *, asked_grain: GrainSpec | None = None,
    principal: str | None = None, attributes: Mapping[str, Iterable[Any]] | None = None,
    routing: SourceRoutingPolicy | None = None, ranking: RankingPolicy | None = None,
    now: datetime | None = None, time_window: str | None = None) -> knowledge.Resolution
```
`Resolution` fields/properties to map into the facade DTO:
- `.hit` (tier, method, objects, candidates: RankedCandidate with score, grain, excluded, reasons, replaced_by), `.trace`
- `.answer` -> the ONE governed path or None; `.clarify` -> ClarifyOption(alias, term, target, when)
  (no answer: ask the user; with an answer: the alternatives to mention); `.statement` -> sentence the agent must say
- `.governed` -> GovernedAnswer(via, rule, term, policy, notes, status, certified)
- `.access` -> AnswerAccess when `principal` was given (see below)
- `.provenance_fields()` -> kwargs for `AnswerProvenance` (adds `disclosure`)

```python
knowledge.governed_answer(catalog, concept: str) -> GovernedAnswer | None     # governed step only
knowledge.answer_access(catalog, principal: str, paths: Iterable[str], *,
    attributes: Mapping[str, Iterable[Any]] | None = None) -> AnswerAccess
```
`AnswerAccess`: allowed, denied_reason, disclosure, sql_only, return_results, row_filters
(tuple[governance.BoundRowFilter(policy, predicate, sql, deny_all, missing)]), row_filter_combine="and",
masks (AppliedMask: policy, target, strategy, family, output_family, field_path, fits), conditional,
redirect_to, message, policies, warnings (lineage PII: warning only, decision 8); `.where_sql()`.
Targets are expanded (member -> model -> relation -> columns; project/schema holders), member grants handled.

Status, one place:
```python
knowledge.view_of(catalog).book.status(obj) -> LifecycleStatus   # effective: annotations included, stale approvals demoted
knowledge.view_of(catalog).book.is_certified(obj) -> bool
stewardship.effective_status(obj, st=None) -> LifecycleStatus     # when the Stewardship part is already in hand
stewardship.is_certified(obj) -> bool                             # inline part only (no annotations)
stewardship.trust_problems(obj, st=None) -> list[str]
```
Lineage and findings:
```python
knowledge.lineage_graph(catalog) -> LineageGraph    # .edges, .downstream(p), .upstream_closure(p), .fan_out(p)
knowledge.knowledge_finding_records(index: KnowledgeIndex, doc) -> list[KnowledgeFinding(rule, severity, message)]
governance.effective_access(principal_id, targets, policies, principals=(), *, resolve_target=None) -> AccessDecision
governance.bind_row_filter(policy, values, attributes=(), resolve=None) -> BoundRowFilter
governance.attribute_values_of(principal_id, principals) -> dict[str, tuple]
stewardship.migrate_v3_stewardship(d: dict) -> dict   # already called by versioning: thank you
```
Finding codes (severity in the record): KN01-KN04, MSK01, ACC01 (undeclared session variable; weak hash
mask), GLO01 (duplicate label), GLO02 (broader cycle / live term under a dead one), DIS01 (phrase claimed by two
rules), DIS02, TRU01 (latest decision not approved), TRU02 (approved version/hash differs), FRS01.

## 2. Asks for COHERENCE (facade.py; I did not edit it)

1. **Two implementations of concept resolution.** `Catalog.resolve_concept` (facade.py ~1325-1480) re-implements
   disambiguation, glossary binding, `_answer`, `_access`, `_grain_specs`, `_reference_counts` and the
   transformation-graph tier. `knowledge.resolve_in_catalog` does the same and more (deprecated objects hand over to
   their replacement, two rules on one phrase force ask_user, broader bindings become notes, annotations and stale
   approvals read through `book.status`, grain from FactTable/AggregateTable/DimensionTable roles with
   snapshot flag, layer from WarehouseLayer listings, trust tier hint-only, copies excluded). Please make
   `Catalog.resolve_concept` call `resolve_in_catalog` and convert `Resolution` to the facade DTO (fields listed
   above), and delete the facade copies. Lead to decide if you disagree: one of the two must go (decision 3).
2. `_access` builds row filter text as `bound.sql or name` and drops masks' fit/type; use `answer_access` (it binds
   attributes, gives deny_all -> "FALSE", `sql_only`, masks with family fit and output family, member grants).
3. Lineage: `knowledge.lineage_graph(catalog)` now starts from `Catalog.lineage_graph()` (your declared project
   graph, via != "lineage_edge"), and adds stored edges with their transformation/origin, DerivedArtifact
   derived_from -> materialized_as, and semantic model source relation -> model. If you add the last two edge kinds
   to `Catalog.lineage_graph()`, my graph becomes a pure view. `Catalog.lineage_graph()` must never call
   `knowledge.lineage_graph` (it would recurse).
4. `_info`/`_certified`: read `view_of(self).book.is_certified(obj)` so annotations and stale approvals count.
5. `test_integration.py::test_example_matches_exported_schema[knowledge*]` fails only because
   `canonical-model.schema.json` is stale (`engine` vs `engine_profile`): please regenerate.

## 3. Shared tables I now read instead of keeping copies
- Time roll-up: `knowledge.time_rolls_up` calls `TimeUnit.rolls_up_to` (-> `types.rolls_up_to`); my own table is
  gone. Custom grains in `grain_match` go through `core.grain_rolls_up`.
- Layer: same rule as `engineering.layer_of` (WarehouseLayer listing the schema, else Schema.layer, else the
  producing asset's layer).
- Freshness: one home, `Stewardship.freshness` (engineering agrees); `stewardship.freshness_of(obj, parent)`.
- HashMask.salt_secret is checked with `engines.looks_like_secret_value` (TYPES' ask).
