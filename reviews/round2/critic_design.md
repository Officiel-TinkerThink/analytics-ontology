# Round 2 design critique: CAM v2 (canonical-model 2.0.0)

I read every module, DECISIONS.md, the schema, the example and the tests, and checked claims by running code (probe scripts in /tmp/crit). The 7 tests pass, but several pass without proving what they claim.

**Headline.** v2 is a real improvement: 13 of the 28 round-1 findings are fixed, 14 partly, 1 open. The class shape is right. The risk has moved to the parts that guard it: required links, integrity checks, resolution, immutability, versioning and the facade. Each looks finished but is not enforced.

---

## 1. Inheritance audit

There are 57 subclass edges. Edges that need the same verdict are grouped.

| Edge | Verdict | Reason |
|---|---|---|
| ModelElement ← BaseModel | **change** | `id` on the root gives value objects (`DataType`, `Duration`, `SortKey`) identity: two equal DataTypes with different ids compare unequal (D2-08). |
| NamedElement ← ModelElement | keep | A true is-a. This fixes r1 D01. |
| Ref ← BaseModel, Generic[T_co] | keep, tighten | `extra=ignore` accepts `Ref(ref="x", foo=1)`; T is never bound (D2-23). |
| Owned, Certifiable, Classified, Tagged ← BaseModel | doubtful | Fine as mixins, but mutable with `extra=ignore` when used alone. Give them the root config. |
| Governed ← Owned + Certifiable + Classified + Tagged | keep / judgement | Every user takes all four parts, so the split is never used (D2-19, J2). |
| Versioned ← BaseModel | keep | |
| Routine ← NamedElement | keep | Minimal contract. Abstractness is not enforced (`Routine(name="x")` validates). |
| Scalar/Aggregate/Window/TableFunction ← Routine | keep | Pass Liskov: the base promises only name and signature. |
| Query, Dialect ← NamedElement | keep | `Query` should also take Owned and Certifiable (D2-19). |
| KeyConstraint, CheckConstraint ← NamedElement | **change** | Most constraints are unnamed; a required name forces invented ones, the problem D-NAME removed. Use ModelElement with an optional `name`. |
| StoredRelationBase ← NamedElement + Governed + Versioned | keep | The docstrings call it "Relation"; align the name. |
| Table, MaterializedView, ExternalTable ← StoredRelationBase | keep | |
| View ← StoredRelationBase | doubtful | Inherits `partitioning`, `clustering`, `row_count_estimate`, which it cannot honour (Liskov smell). Move them to a `Storage` part on Table, MaterializedView and ExternalTable. |
| Schema, Database, DataSource, Column ← NamedElement + Governed | keep | |
| SemanticField ← NamedElement + Governed | keep | `SemanticField(name="x")` validates and dumps without a `kind`, so it cannot be read back. |
| Entity, Dimension, TimeDimension ← SemanticField | keep | D-TIME holds: a grain is a stronger precondition. Needs a `Groupable` role (D2-06). |
| Fact ← SemanticField | doubtful | Adds only a `kind` and overlaps a numeric Dimension with `default_aggregation`. Document what separates the two. |
| MeasureBase ← NamedElement + Governed + Versioned | keep | |
| BaseMeasure ← MeasureBase | keep | |
| DerivedMeasure ← MeasureBase | keep, move fields | Inherited `filters` are row filters on a BaseMeasure and undefined on a DerivedMeasure; `agg_time_dimension` is r1 D27, still open. Move both to BaseMeasure. |
| Segment, SemanticRelationship, SavedQuery ← NamedElement + Governed | keep | |
| SemanticModel, SemanticView, SemanticProject ← NamedElement + Governed + Versioned | keep | |
| Hierarchy, JoinPath, SemanticParameter, Calendar, PreAggregationSpec, VerifiedExample, SharedProperty, ObjectInterface, ActionType ← NamedElement | keep | |
| Principal, UserAttribute, QualityCheck, DataContract ← NamedElement | keep | |
| AccessPolicy, GlossaryTerm ← NamedElement | change | Need an owner; terms are certified. Add `Owned`, `Certifiable`. |
| CommonTableExpression ← ModelElement | keep, formalise | Correctly not a NamedElement, but `Catalog._index` special-cases it by class-name string. Name the concept (`LocallyNamed`). |
| MeasureInfo ← MemberInfo (dataclass) | keep, fix | True is-a; positional inheritance freezes API field order. Use `kw_only=True`. |
| Visitor ← Generic[R_co] | keep | (D2-17) |

**Missed inheritance.** `QueryBlock`, `SetOperation` and `ValuesQuery` each repeat `with_`, `order_by` and `limit`. An abstract `QueryExpressionBase` is a true is-a here.

---

## 2. Findings

### Critical

**D2-01 (critical). No association is required: `link()` defaults every Ref to None.**
`link(..., default=None)` turns `function: Ref = link(...)` into an optional field. 0 of the 95 links are required. `BaseMeasure(name="m")` with no function validates, and so do `SemanticRef()`, `LineageEdge()` and `SemanticRelationship` without models. `min_length=1` on `Hierarchy.levels` and `JoinPath.steps` is ignored too, because pydantic does not validate defaults, so `Hierarchy(name="h").levels == ()`. The schema has `minItems: 1` with `default: []`. This breaks the design-by-contract that the cardinalities claim.
```python
_REQUIRED = ...
def link(target: str, *, kind="association", inverse=None, default: Any = _REQUIRED, **kw):
    meta = {"kind": kind, "target": target} | ({"inverse": inverse} if inverse else {})
    return Field(default, json_schema_extra={"x-link": meta}, **kw)   # ... means required
# optional links then say so explicitly:
owner: Ref | None = link("Principal", inverse="owns", default=None)
levels: tuple[Ref, ...] = link("Groupable", min_length=1)            # no default, so required
```

**D2-02 (critical). The integrity check skips most refs, and role checks compare class names.**
`Catalog.dangling_refs` loops over `_entries`, which holds only NamedElements and CTEs. Refs held by anonymous nodes are never checked: `SemanticRef.target`, `ColumnRef.resolved`, `TableRef.resolved`, `MeasureInput.measure`, `ExposedMember.target`, `NonAdditiveSpec.dimension` and `SourceBinding.relation`. I put five broken refs into sales.yaml and `dangling_refs()` returned `[]`, so `test_example_loads_and_resolves` passes vacuously. `resolve(role=...)` tests `type(obj).__name__ in ROLES[role]`. As a result `Snapshot.target` (role `NamedElement`) can never resolve, and any future subclass (say `IcebergTable(Table)`) fails every role check that names `Table`. That makes Liskov substitution fail at runtime, and the hand-written ROLES table means every new class needs an edit there, which breaks Open/Closed.
```python
class ModelElement(BaseModel):
    roles: ClassVar[frozenset[str]] = frozenset()       # declared on the class, inherited
class Table(StoredRelationBase):
    roles: ClassVar[frozenset[str]] = frozenset({"Relation", "RowSource", "Securable", "Testable", "LineageNode"})

def plays(obj: object, role: str) -> bool:
    return role in getattr(type(obj), "roles", ()) or any(c.__name__ == role for c in type(obj).__mro__)

def dangling_refs(self):                                 # walk every node, not only named ones
    for holder_path, node in self._walk_with_scope(self.doc):
        for fname, link_meta, ref in iter_links(node): ...
```

**D2-03 (critical). Defaults are not written, so changing a default changes what stored documents mean, and the SemVer rules don't cover it.**
`dump_document(..., exclude_defaults=True)` omits `join_type: left`, `certification: draft`, `groupable: true`, `nullable: true` and every other default, so changing a default in a "MINOR" release silently re-means every saved file. The rules also miss these breaking changes: a value added to a closed enum/`Literal` or a class added to a union (breaks exhaustive Visitors and adapters); widening a cardinality; changing a Ref's target role or a role's members; adding or tightening a validator; renaming a `kind`; changing resolution rules (D2-13); making a required field optional. There is no forward-compatibility policy: a 2.3.0 document in a 2.0 library fails with a raw `ValidationError`.
```python
# versioning.py
MAJOR_IF = ("remove/rename class, field or kind", "change any default", "widen or narrow cardinality",
            "change a Ref target role or a role's members", "add or tighten a validator",
            "add a member to a CLOSED enum or union", "change reference resolution")
class EnumPolicy(str, Enum): closed = "closed"; open = "open"   # declared on every enum
def load_document(text):
    raw = yaml.safe_load(text) or {}
    v = raw.get("model_version") or _fail("model_version is required")
    if parse_version(v)[:2] > parse_version(MODEL_VERSION)[:2]:
        raise IncompatibleVersion(v, MODEL_VERSION)
```

### Major

**D2-04 (major). Migrations work on untyped dicts and corrupt extension data, and a missing version means 1.0.0.**
`_v1_to_v2` is applied to every dict, so it renames `metrics`, removes `negated` and renames `view_base` inside vendor `extensions` bags too. I tested `{'metrics':[1],'negated':True,'view_base':'z'}`, which came back as `{'measures':[1],'base_model':'z'}`. That breaks D-EXT's must-preserve rule. A document without `model_version` is treated as 1.0.0 and rewritten, even though the schema's default says 2.0.0. Steps are chosen by MAJOR only, so a MINOR deprecation can never ship a rewrite.
```python
def _walk_dicts(obj, fn, *, skip_keys=frozenset({"extensions", "content", "properties"})):
    if isinstance(obj, dict):
        obj = fn(obj)
        return {k: (v if k in skip_keys else _walk_dicts(v, fn, skip_keys=skip_keys)) for k, v in obj.items()}
    ...
MIGRATIONS: dict[tuple[str, str], Migration]   # keyed on (from, to) full versions; chain by graph search
```

**D2-05 (major). The facade does not decouple anything.**
Model types leak through the public API: `Catalog.doc` is public, the constructor needs a `CanonicalDocument`, `resolve()` returns model objects, `additivity()` and `path_of()` take them, and `aggregate_functions()` returns `AggregateFunction`s. `MemberInfo.kind` passes on model discriminators. Paths encode containment (`warehouse.analytics.mart.orders`), so moving measures or adding a level changes API answers. Positional dataclass inheritance means `MemberInfo` can never gain a field without a default. `API_VERSION` is tied to no model range and has no contract tests. (This is an Open Host Service, not an anti-corruption layer.)
```python
class MemberKind(str, Enum):            # owned by the API, mapped from model kinds
    dimension = "dimension"; time_dimension = "time_dimension"; entity = "entity"; measure = "measure"
@dataclass(frozen=True, kw_only=True)
class MemberInfo:
    handle: str                          # stable id, not the containment path
    name: str; kind: MemberKind; label: str | None = None
class Catalog:
    SUPPORTED_MODEL = ">=2.0,<3.0"
    @classmethod
    def from_text(cls, text: str) -> "Catalog": ...
    def __init__(self, doc): self._doc = doc          # private
    def additivity(self, measure_handle: str) -> Additivity: ...
# tests/test_api_contract.py pins API 1.x answers on frozen fixtures.
```

**D2-06 (major). Ref target roles are too wide. RowSource brings back the CTE leak that D-REL closed.**
D-REL says a CTE cannot be referenced from outside its statement, yet `DataContract.target`, `SourceBinding.relation`, `Calendar.spine`, `ValueDomain.lookup` and `PreAggregationSpec.materialized_as` target `RowSource`, which includes CTEs. The `Relation` role is never used (nor `Bindable`, `SemanticQueryAnswerer`). `SemanticMember` lets a measure be a hierarchy level, LOD dimension, window partition or drill member: a `Groupable` role is missing, and since `Entity.groupable` is a flag it cannot be a class set. `Parameter.binds` targets only `SemanticParameter`, though UserAttributes are bound the same way.
```python
dimension_like = {"Dimension", "TimeDimension", "Entity"}
ROLES["Groupable"] = RoleSpec(classes=dimension_like, where=lambda o: getattr(o, "groupable", True))
target: Ref = link("Relation", inverse="contracted_by")          # DataContract, SourceBinding, Calendar.spine ...
levels: tuple[Ref, ...] = link("Groupable", min_length=1)        # Hierarchy, LOD, WindowCalculation, PreAgg.dimensions
binds: Ref | None = link("Bindable", inverse="bound_by", default=None)
```

**D2-07 (major). Window functions can be neither bound nor represented correctly.**
`WindowCall.function` is `FunctionCall | AggregateCall`. That admits `ROUND(x) OVER (...)`, which is invalid SQL. RANK and LAG have to be FunctionCalls, whose `function` link targets `ScalarFunction`, so a `WindowFunction` definition can never be bound. `FunctionCall` has no `null_treatment`, so `FIRST_VALUE(x IGNORE NULLS)` cannot be expressed. The example's `rank()` is exactly this case.
```python
class WindowFunctionCall(ModelElement):
    kind: Literal["window_function_call"] = "window_function_call"
    name: str
    args: tuple["Expression", ...] = ()
    null_treatment: NullTreatment | None = None
    function: Ref | None = link("WindowFunction", inverse="called_by", default=None)
class WindowCall(ModelElement):
    function: Annotated[Union[WindowFunctionCall, AggregateCall], Field(discriminator="kind")]
```

**D2-08 (major). Immutability leaks (D-IMM).**
- The `dict` fields (`extensions`, `dialect_names`, `implementations`, `CreateStatement.properties` and `Snapshot.content`) can be changed in place. I ran `BUILTIN_AGGREGATES["sum"].dialect_names["evil"] = "x"` and the change stuck. So the shared Flyweight can be corrupted globally, and `hash()` raises `TypeError`, which rules out interning.
- `model_copy(update=...)`, the edit path that D-IMM recommends, skips validation: `ColumnRef.model_copy(update={"column": 42, "qualifier": "notatuple"})` succeeds.
- The mixins are mutable (see the table).
```python
FrozenMap = Annotated[tuple[tuple[str, str], ...], ...]   # or a MappingProxy type with a validator
def evolve(obj: M, **changes) -> M:
    """The one supported edit: copy with changes and revalidate."""
    return type(obj).model_validate({**obj.model_dump(by_alias=True), **changes})
class ValueObject(BaseModel):            # no id; for DataType, Duration, SortKey, literals
    model_config = ConfigDict(frozen=True, extra="forbid")
```

**D2-09 (major). Type codes with conditional fields, and no invariants.**
`Calculation` is a tagged union, but elsewhere the model uses a type code plus optional fields (refactoring.guru: *Replace Type Code with Subclasses*), with no validators: `ValueDomain.domain_kind` (values / min-max / pattern / lookup / service), `AccessPolicy.policy_kind`, `RefreshPolicy.strategy`, `SourceBinding` (one of relation, path, sql), `InList` (both empty and both set validate), `IsPredicate.other`, `Arithmetic` (`neg` takes two operands; `collation` only for collate), `JoinedTable` (`natural`/`using`/`condition`), and `SemanticField`'s unenforced "expression or source_text is required".
```python
class EnumDomain(ModelElement):   kind: Literal["enum"] = "enum";   values: tuple[DomainValue, ...] = Field(min_length=1); is_complete: bool = False
class RangeDomain(ModelElement):  kind: Literal["range"] = "range"; minimum: str | int | float | None = None; maximum: str | int | float | None = None
class LookupDomain(ModelElement): kind: Literal["reference"] = "reference"; lookup: Ref = link("Relation")
ValueDomain = Annotated[Union[EnumDomain, RangeDomain, LookupDomain, PatternDomain, SearchDomain], Field(discriminator="kind")]

class InList(ModelElement):
    @model_validator(mode="after")
    def _one_source(self):
        if bool(self.items) == (self.subquery is not None):
            raise ValueError("exactly one of items or subquery")
        return self
```

**D2-10 (major). Calculations name their inputs by unchecked strings, so arity is not structural.**
`Ratio(numerator="nope")` validates. `Cumulative` accepts a DerivedMeasure with three inputs and an alias that does not exist. The Strategy holds string pointers into its context's `inputs` tuple. That is a hidden association with no integrity. See judgement call J3.

**D2-11 (major). Composing calculations quietly breaks D-RATIO, and D-FREE breaks the DerivedMeasure contract.**
The example's `aov_running` is "Cumulative over the AOV ratio measure". As modelled it means a running total of per-period ratios, which is the sum of ratios that D-RATIO forbids. The correct meaning is cumulative(revenue) / cumulative(count), and nothing in the model says which one applies. D-FREE puts inline `AggregateCall`s over row fields into a `DerivedMeasure`. That contradicts its docstring ("computed from other measures after aggregation"). A project-scoped one has no model whose rows the ColumnRefs bind to. And `Catalog.additivity` reports `SUM(a)+SUM(b)` as non_additive.
```python
class Cumulative(ModelElement):
    ...
    distribute_over_ratio: bool = Field(True, description="Cumulate a Ratio input's numerator and denominator, then divide.")
# normalizer rule N1 (mandatory on import): lift inline aggregates into BaseMeasures on the model that owns
# their columns; keep the vendor text in source_text, so D-FREE stays lossless.
```

**D2-12 (major). Aggregate facts cannot express what they claim.**
`decomposes_into: tuple[Ref, ...]` lists functions, not a formula. AVG = SUM / COUNT loses the division, and STDDEV is listed as (sum, count), which is wrong: it needs the sum of squares as well. `Additivity.semi_additive` is a property of a measure along one dimension, not of a function, and no built-in uses it. `Catalog.aggregate_functions()` merges every project's aggregates by bare name, so the last one wins. `check_query` Q04 reads only `BUILTIN_AGGREGATES`, so user aggregates (the declared extension point) are ignored: an Open/Closed violation. Built-in refs are resolved by a special case, not by the catalog.
```python
class DecompositionPart(ModelElement):
    alias: str
    function: Ref = link("AggregateFunction")
    argument: Expression | None = None          # e.g. x * x for the sum of squares
class AggregateFunction(Routine):
    decomposition: tuple[DecompositionPart, ...] = ()
    recombine: Expression | None = None         # e.g. sqrt(ss/n - (s/n)^2)
    additivity: Literal["additive", "non_additive"]
```

**D2-13 (major). Reference resolution is fragile under ordinary content changes.**
Ids and paths share one key space, and duplicates are dropped silently by `setdefault`, with the first entry winning. Neither ids nor sibling names are checked for uniqueness. The last fallback is a match on a unique suffix. So adding an unrelated object, such as a second model with an entity called `customer`, makes existing refs ambiguous: `resolve("customer")` now gives 2 matches. A content change then breaks documents that used to be valid, which SemVer cannot even classify. The role filter runs after the first hit is chosen, so a wrong-role exact hit hides a right-role scoped one.
```python
# canonical documents: exact id, or an exact path relative to a lexical scope; no suffix search.
# adapters may suffix-match while importing, then rewrite to exact paths.
@model_validator(mode="after")
def _unique_names(self):                         # on every container
    names = [m.name for m in self.fields] + [m.name for m in self.measures]
    if len(names) != len(set(names)): raise ValueError("names must be unique within their owner")
    return self
```

**D2-14 (major). The JSON Schema loses the design, so D-REP overstates what it delivers.**
The exported `$defs` hold no `SemanticField`, `MeasureBase`, `Routine` or `StoredRelationBase` and no roles. Every `x-link.target` that names a role or an abstract class points at nothing in the schema. None of the invariants (the validators) are exported. A consumer in another language gets flat records and opaque strings. Export a metamodel next to the schema.
```python
schema["x-classes"] = {c.__name__: {"abstract": is_abstract(c), "bases": [b.__name__ for b in c.__bases__],
                                    "roles": sorted(c.roles)} for c in all_classes()}
schema["x-roles"] = {r: sorted(spec.classes) for r, spec in ROLES.items()}
```

**D2-15 (major). Tuples are used as sets.**
`tags`, `synonyms`, `supports`, `Star.except_columns`, `SemanticView.exclude`, `include_all_from`, `segments`, `access_policies`, `AccessPolicy.applies_to`/`principals` and `GlossaryTerm.defines` have no meaningful order. With tuples, two equal documents compare unequal and duplicates are allowed (`tags=("a","a")` validates). D-ORD ("tuple order is the SQL order") does not apply to these fields.
```python
SetOf = Annotated[frozenset[str], Field(json_schema_extra={"uniqueItems": True})]
tags: SetOf = frozenset()
# serializer writes sorted(...) so documents stay canonical and diffable
```

### Minor

**D2-16 (minor). Choices made silently through `str` and over-wide types.**
- Grains are strings in four places (`min_grain`, `default_grain`, `SemanticRef.grain`, `PreAggregationSpec.grain`): use `TimeUnit | Ref(CustomGrain)`.
- Should be Refs or existing types: `WindowCalculation.function`, `Presentation.default_aggregation` (Routine), `DataContract.freshness_*` (`Duration`), `UserAttribute.data_type` (`DataType`), `Query.dialect`, `ExpressionText.dialect` (`Dialect`).
- Derivable but stored (D-DERIVED): `SemanticModel.primary_entity`, `Routine.builtin`, `AggregateFunction.approximate`.
- `Literal_.value: float` loses decimal exactness (SQL `0.1` is DECIMAL); store `text` plus a family. `empty_input_result="null"` is a string for None.
- Typed `Expression` where the docstring says SemanticRef: `SemanticQuery.measures`, `SemanticSortKey.target`, `KeyPair`.
- Anonymous pairs should be classes: `Star.rename`, `MatchRecognizeRef.subsets`, `Conversion.constant_properties` (its Refs carry no link metadata, so no check sees them).

**D2-17 (minor). `kind` and the Visitor.** `TableFunctionRef` and `TableFunction` share `kind="table_function"`, so `visit_table_function` gets both. `TimeTravel.kind` is a domain enum and falls to `generic_visit`. The record says "kind on every concrete class"; the code puts kind only in polymorphic slots, which is the better rule, so correct the record. Dispatch is by reflection, not GoF double dispatch. Fix: a test that kinds are unique; rename to `travel_kind`.

**D2-18 (minor). The canonical form has more than one spelling.** `a <> b` equals `Not(a = b)`. `null_safe_eq` equals `Not(IS DISTINCT FROM)`. `x = ANY(subquery)` equals `x IN (subquery)`. This is the same tension as between D-NOT and D-COMMA. See J1.

**D2-19 (minor). Governance is split up but applied as one block.**
No class takes only part of Governed. `AccessPolicy`, `GlossaryTerm` and `Query` take none of it. `CERTIFICATION_TRANSITIONS` is a table that nothing enforces, so "State" names a pattern that isn't applied. `Snapshot.content: dict` is untyped, and `Snapshot.target` cannot resolve (D2-02).
```python
def certify(obj: G, to: CertificationStatus) -> G:
    if to not in CERTIFICATION_TRANSITIONS[obj.certification]: raise InvalidTransition(obj.certification, to)
    return evolve(obj, certification=to)
```

**D2-20 (minor). The escape hatches cover only part of the model.**
`OpaqueExpression` exists only in the Expression tree, so vendor FROM or query syntax pushes the whole statement into `OtherStatement`. `extensions` exist only on NamedElements, so vendor data on a `KeyPair`, a `MeasureInput` or a `Filter` is lost on a round trip. That contradicts D-EXT.
```python
class OpaqueFromItem(ModelElement): kind: Literal["opaque_from"] = "opaque_from"; text: str; reason: str
class ModelElement(BaseModel):
    extensions: dict[str, Extensions] = {}       # move from NamedElement (as a frozen map, D2-08)
```

**D2-21 (minor). Physical-layer placement.** User-defined functions live in `SemanticProject` and not in `Schema`, even though `FunctionCall.schema_path` says they are physical. View and MaterializedView repeat `definition_sql` and `query`, which is r1 D03's "HasQueryBody" point. Fix: add a `QueryDefined` mixin, and give `Schema` the `functions` field.

**D2-22 (minor). Link metadata is inconsistent.** No rule says when a link is aggregation rather than association (7 are, including `implements`, which is not whole-part): drop aggregation or define it. 44 of 95 links have no inverse. The binding slot has four names (`resolved`, `function`, `target`, `binds`); pick one.

**D2-23 (minor). Variance claims.** Ref covariance: the reasoning is right for a read-only reference, but no field is written `Ref[X]`, so T is a phantom (r1 D08 again), and at runtime `isinstance(Ref[Table](...), Ref[StoredRelationBase])` is False; the real check is the name-set role (D2-02). Visitor: correctly covariant in R; the claimed contravariance in the node type is not encoded (`visit(node: Any)`). "Tuples are covariant" is correct; the `dict` fields are invariant and mutable (D2-08). Fix: write `Ref[Table]`-style annotations, or drop the Generic and keep only `link(target)`, saying so plainly.

**D2-24 (minor). Grouping.** `GroupBy.with_totals` folds together ClickHouse `WITH TOTALS`, which adds a totals row, and MySQL `WITH ROLLUP`, which is a rollup over every element. They are different operations, so model them as two fields. `Rollup` writes `(b, c)` as an anonymous tuple, while `GroupingSets` uses `ExpressionSet` for the same thing. Use one representation.

**D2-25 (minor). `Arithmetic` holds operators that aren't arithmetic.** The docstring says "not a truth value". But `contains`, `contained_by` and `overlaps` return booleans, and `prior`, `connect_by_root` and `collate` are not arithmetic. Rename the class `Operator` and enforce arity per operator (`neg` takes one operand).

---

## 3. DECISIONS.md audit

Sound as written: D-FROM, D-LAT, D-QUANT, D-WIN, D-STMT, D-MR, D-ORD, D-SREL, D-PROJ, D-PAL, D-DIST, D-VIEW, D-SEMI, D-GRP.

| ID | Verdict |
|---|---|
| D-REP | Overstated: abstract classes can be instantiated, and the JSON Schema drops inheritance, roles and invariants (D2-14). Fair to LinkML. |
| D-IMM | Right reasoning, leaky implementation (D2-08). Mementos are dicts, not "free". |
| D-OWN | Right for documents. No association/aggregation rule (D2-22); id uniqueness unchecked. |
| D-KIND | Text wrong; kinds collide (D2-17). |
| D-ROLE | Right intent; implemented as a hand-kept name table that ignores subclasses, with unused and too-wide roles (D2-02, D2-06). Missing alternative: roles declared on classes. |
| D-NAME | Right; KeyConstraint/CheckConstraint break it; no local-name concept. |
| D-DERIVED | Mostly done; `primary_entity`, `builtin`, `approximate` and optional `Filter.stage` still stored. |
| D-REF | Under-specified (D2-13). |
| D-COMMA vs D-NOT | Each sound; together an undeclared policy conflict (J1). |
| D-REL | Right; undone by RowSource (D2-06). |
| D-PRED | Sound; Q06 weak (allows 0/1 and arithmetic). |
| D-CALL | Sound for aggregates; misses window functions (D2-07). "Decorator" is doubtful: an aggregate and its windowed form have different contracts. |
| D-FILT | Two stage vocabularies (`FilterStage` vs `StagedFilter.stage: str`); merge into one enum. |
| D-OPAQUE | Covers one of three trees (D2-20). |
| D-FN | Sound; UDF placement undocumented (D2-21). |
| D-AGG | Right choice; weak decomposition, global merge, rules ignore it (D2-12). |
| D-MEAS (user) | Defensible. Missing alternative: Calculations own typed inputs (J3). Composition semantics undefined (D2-11). |
| D-FREE | Contradicts DerivedMeasure (D2-11); lifting should be mandatory. |
| D-RATIO | Right; not preserved under composition. |
| D-TIME, D-ENT | Defensible; both need the `Groupable` role. |
| D-SREF | Sound; `grain` and `entity_path` are strings. |
| D-EXT | NamedElement-only, and migrations corrupt it (D2-04, D2-20). |
| D-FACADE (user) | Right intent; does not decouple (D2-05). |
| D-SEMVER (user) | Rules incomplete; hidden dependence on defaults (D2-03, D2-04). |

**Undocumented decisions:** dumping without defaults; required vs optional links; tuples as sets; numeric literal typing; association vs aggregation; type-code classes; UDF ownership; NamedElement-only extensions; Governed placement; resolution fallback order.

---

## 4. Round-1 status

| r1 | Status | Note |
|---|---|---|
| D01 root name | Fixed | Small residue: KeyConstraint names. |
| D02 OutputColumn | Partly | The ownership conflict is gone. Query row types are names only, and ColumnRef cannot bind to CTE or derived columns. |
| D03 CTE as Relation | Partly | The classes and LATERAL are fixed. RowSource re-opens it (D2-06). |
| D04 FROM tree | Fixed | |
| D05 semantic joins | Fixed | |
| D06 semantic refs | Fixed | But `target` is optional (D2-01). |
| D07 predicates and NOT | Partly | Spellings remain (D2-18). |
| D08 variance | Open | Ref's T is still a phantom; contravariance not encoded (D2-23). |
| D09 Decorator | Fixed | |
| D10 Proxy | Fixed | `SemanticQueryAnswerer` is still unused. |
| D11 Bridge | Partly | Dialect is a class, but four dialect fields are still strings, and there is no renderer. |
| D12 interfaces | Partly | D2-02, D2-06. |
| D13 Governed size | Fixed | The split is unused (D2-19). |
| D14 filters | Partly | Two stage vocabularies. |
| D15 owner counts | Fixed | Fixed by nesting. |
| D16 WindowCall | Partly | D2-07. |
| D17 Strategy | Fixed | Decomposition is weak (D2-12). |
| D18 derived duplicates | Partly | D2-16. |
| D19 inverses | Partly | 51 of 95 links. |
| D20 containers | Fixed | |
| D21 Flyweight and DataType | Fixed | |
| D22 strings to enums | Partly | D2-16. |
| D23 patterns | Partly | State is not enforced; Memento cannot resolve; Abstract Factory and `derived_from` are missing. |
| D24 Entity and Dimension | Fixed | Fixed in a different way, which the record documents. |
| D25 ordering | Fixed | |
| D26 Visitor and Builder | Partly | Reflective Visitor; no Builder. |
| D27 card choices | Partly | `agg_time_dimension` is still on MeasureBase. |
| D28 naming | Partly | The binding slot has four names. |

Totals: 13 fixed, 14 partly fixed, 1 open (D08).

---

## 5. Judgement calls for the owner

**J1. Is the SQL tree a faithful record or a normal form?** (a) Faithful up to what a printer can reproduce; canonical forms computed in `analysis`. Lossless, two spellings stay. (b) Normal form at parse time, `source_text` for round trips; one spelling, but more adapter work and D-COMMA reversed. (c) Today's mix, inconsistent. *Recommend (a)*, written down as policy; D-NOT can stay.

**J2. Governance as mixin fields or a separate part?** (a) Keep mixins: flat YAML like dbt `meta`. (b) `stewardship: Stewardship | None`: single responsibility, and a definition's `version` and Snapshot don't change on certification. (c) External records keyed by Ref, like AccessPolicy. *Recommend (b)* for owner and certification, keeping tags and sensitivity inline. It is MAJOR, so decide now.

**J3. Calculation inputs (refines user decision D-MEAS; two classes stay).** (a) Today's string aliases plus a validator. (b) Each Calculation owns typed MeasureInputs: `Ratio(numerator: MeasureInput, denominator: MeasureInput)`, `Cumulative(input: MeasureInput)`, `Formula(inputs: tuple[MeasureInput, ...])`, so arity is structural. (c) As (b), with `inputs` derived. *Recommend (b).*

**J4. Reference resolution.** (a) Exact id or path with lexical scope. (b) Id-only canonical form; paths only in adapters. (c) Today's suffix fallback. *Recommend (a)*, with suffix matching allowed only during import.

**J5. Closed vs open enums under SemVer.** (a) Every addition is MAJOR: safe, churny. (b) Each enum declared open or closed; open ones carry `other` plus raw text, and consumers need a default branch. (c) Every addition MINOR (today): breaks exhaustive consumers. *Recommend (b)*: SQL operators closed; dialect, aggregate-kind and vendor enums open.

**J6. Dump format.** (a) Write scalar defaults, omitting only None and empty collections: files keep their meaning, at some length. (b) Stay compact, make every default change MAJOR with a migration that writes the old default. *Recommend (a).*

**J7. Facade surface.** (a) DTOs only, with stable handles. (b) Two tiers: stable DTOs plus an explicitly unstable `Catalog.model` tier returning model objects. *Recommend (b)*: agents will need raw SQL trees, and the boundary becomes explicit instead of leaky.
