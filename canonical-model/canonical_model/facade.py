"""The interface apps and agents use: a Facade with two tiers (J7).

STABLE tier (versioned by ``API_VERSION``, SemVer; changes are rare and
announced): ``Catalog`` methods that take plain values (strings, the
``QueryRequest`` DTO or a plain mapping) and return small frozen keyword-only
dataclasses (``ObjectInfo``, ``MeasureInfo``, ``RollupPlan``,
``RollupChoice``, ``Finding``, ``Resolution``) or plain strings. No model
class or ``kind`` string goes in or comes out (D3-11): a DTO's ``category``
is the facade's own vocabulary, so the model underneath can change in a
MAJOR model version without breaking callers (anti-corruption layer).

UNSTABLE tier (``Catalog.unstable``): model objects themselves (resolve,
resolver, path_of, aggregate_functions, additivity as an enum, and
``SemanticQuery`` input to the planner), for power users and sibling
modules. No compatibility promise. ``Catalog.resolve`` / ``resolver`` /
``path_of`` remain as deprecated aliases for sibling modules until API 4.

What the facade decides (decision rows in DECISIONS.md):
- J4 resolution: an id, or an exact path tried from the innermost scope
  outwards; at each level the ROLE is checked before a hit is chosen; never a
  suffix or last-segment match (decision 4). Two explicit scope extensions:
  a semantic view also sees its base model (M3-17), and a custom-grain name
  is looked up in the owning project's calendars (M3-09).
- Identity (decision 1): a relation is the identity; an asset stands for the
  relation it ``produces``; a derived copy stands for what it is
  ``derived_from`` (a pre-aggregation: the model of its measures).
- Aggregate awareness (decision 2): ONE rule, ``can_answer``, decides whether
  a derived artifact answers a query; ``choose_rollup`` and the DRV09 check
  use it. It handles filters on kept members only, semi-additive snapshot
  dimensions (with a re-aggregation recipe), exact vs approximate distinct
  counts, derived measures by their stored parts, look-back windows, and the
  ``core.grain_rolls_up`` lattice (weeks never roll up to months).
- Concept resolution (decision 7): disambiguation rules and the glossary are
  read first, stewardship annotations count, then KNOWLEDGE's routing chain
  (semantic layer -> curated references -> lineage + ranking + grain match ->
  raw search). Ranking sees grain (from dimensional roles) and layer (marts
  over raw). Access policies apply at answer time (decision 8).
- Cross-layer checks: ``check_project`` (REF, SEM01-06), ``check_engineering``
  (ENG, DRV, DIM, LIN), ``check_knowledge`` (KN), ``check_all`` (all three).
"""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Callable, Iterable, Iterator, Mapping

from pydantic import BaseModel

from .core import Grain, LocallyNamed, NamedElement, Ref, TimeUnit, grain_rolls_up, iter_children, iter_links, plays
from .document import CanonicalDocument
from .engineering import DerivedArtifact
from .functions import (
    BUILTIN_AGGREGATES, BUILTIN_SCALARS, BUILTIN_TABLE_FUNCTIONS, BUILTIN_WINDOW_FUNCTIONS, SEMI_ADDITIVE_REAGGREGATE,
    Additivity, AggregateFunction, call_additivity, fanout_safe, lookup,
)
from .semantic import (
    QUERYABLE, BaseMeasure, CustomGrain, Cumulative, DerivedMeasure, Dimension, Entity, Fact, Formula,
    LevelOfDetail, MeasureInput, PeriodComparison, Segment, SemanticModel, SemanticProject, SemanticQuery,
    SemanticRelationship, SemanticView, TimeDimension, measure_inputs,
)
from . import governance as G
from . import knowledge as K
from .stewardship import is_certified
from .sql import AggregateCall, AliasRef, Literal_, MetricTime, Operator, OperatorOp, SemanticRef

API_VERSION = "3.0.0"
"""Stable-tier version. 3.0.0 (MAJOR, v4): the stable tier takes and returns
plain values only: ``additivity`` returns a string; ``choose_rollup`` and
``check_semantic_query`` take a ``QueryRequest`` (or mapping); ``resolve``,
``resolver``, ``path_of`` and ``aggregate_functions`` moved to
``Catalog.unstable`` (aliases kept, deprecated); ``Resolution`` gains the
chosen answer, clarification, statement, rule used, owner, lifecycle and
access decision; ``RollupChoice`` gains the re-aggregation recipe;
``RollupPlan`` gains ``must_group``; new ``can_answer`` and ``lineage_graph``.
2.1.0: check_engineering/knowledge/all. 2.0.0: keyword-only DTOs."""


# ---------------------------------------------------------------------------
# Stable tier: request and answer objects (frozen, keyword-only, plain values)


@dataclass(frozen=True, kw_only=True)
class QueryRequest:
    """A semantic query in plain values. ``group_by`` holds member paths (a
    time dimension, or ``metric_time``, takes ``time_grain``: a TimeUnit value
    or a custom grain name). ``filters`` are predicate texts as rendered by
    the model (``governance.render_predicate``); ``filter_members`` the member
    paths the filters read. ``bridge_mode``: allocate | distinct | naive.
    A ``time_grain`` with no time member in ``group_by`` groups by
    ``metric_time`` at that grain."""
    measures: tuple[str, ...] = ()
    group_by: tuple[str, ...] = ()
    time_grain: str | None = None
    filters: tuple[str, ...] = ()
    filter_members: tuple[str, ...] = ()
    bridge_mode: str = "allocate"


@dataclass(frozen=True, kw_only=True)
class ObjectInfo:
    path: str
    name: str
    category: str
    label: str | None = None
    description: str | None = None
    synonyms: tuple[str, ...] = ()
    visibility: str = "normal"
    certified: bool = False


@dataclass(frozen=True, kw_only=True)
class MeasureInfo(ObjectInfo):
    additivity: str = "non_additive"
    not_additive_over: tuple[str, ...] = ()
    unit: str | None = None
    unit_field: str | None = None
    inputs: tuple[str, ...] = ()


@dataclass(frozen=True, kw_only=True)
class RollupPlan:
    """What a stored summary must hold to answer a measure at a coarser grain:
    the stored ``parts``, the members it must KEEP (semi-additive snapshot
    dimension and its ``within`` groupings) and the members the QUERY must
    group by (a row-varying unit)."""
    measure: str
    derivable: bool
    parts: tuple[str, ...] = ()
    must_keep: tuple[str, ...] = ()
    must_group: tuple[str, ...] = ()
    reason: str | None = None


def _answer_note(exact: bool) -> str:
    return "answers as stored" if exact else "answers by re-aggregating the stored rows"


@dataclass(frozen=True, kw_only=True)
class RollupChoice:
    """The planner's choice for one query. ``rollup`` is None when no derived
    artifact answers exactly; the query then runs on the canonical objects.
    ``reaggregate`` says how to get each measure from the stored rows
    (read | sum | recombine:<parts> | merge:<fn> | "<last> over <dim> within
    <dims>, then sum")."""
    rollup: str | None
    exact_match: bool = False
    canonical_measures: tuple[str, ...] = ()
    reasons: tuple[tuple[str, str], ...] = ()
    reaggregate: tuple[tuple[str, str], ...] = ()


@dataclass(frozen=True, kw_only=True)
class Finding:
    rule: str
    severity: str
    message: str
    path: str | None = None


@dataclass(frozen=True, kw_only=True)
class Candidate:
    path: str
    category: str
    score: float = 1.0
    grain_match: str | None = None
    layer: str | None = None
    signals: tuple[tuple[str, float], ...] = ()
    reasons: tuple[str, ...] = ()


@dataclass(frozen=True, kw_only=True)
class Resolution:
    """Answer to "which object means this concept?". ``tier`` is the routing
    step that answered (semantic_layer, curated_reference,
    transformation_graph, raw_search) or None. ``answer`` is the one governed
    object when there is one; ``clarify`` lists the meanings to ask about
    (a disambiguation rule with ask_user); ``statement`` is what the agent
    says about the reading it used; ``via_rule`` the disambiguation rule or
    glossary term applied. Owner and lifecycle describe the answer. With a
    ``principal``: ``disclosure`` (full_results, aggregates_only, sql_only,
    redirect), ``denied``, the bound ``row_filters`` (SQL text) and the
    ``masks`` (policy names) to apply. Raw-search candidates are hints."""
    concept: str
    tier: str | None
    candidates: tuple[Candidate, ...] = ()
    tried: tuple[str, ...] = ()
    answer: str | None = None
    clarify: tuple[str, ...] = ()
    statement: str | None = None
    via_rule: str | None = None
    owner: str | None = None
    lifecycle: str | None = None
    disclosure: str | None = None
    denied: bool = False
    row_filters: tuple[str, ...] = ()
    masks: tuple[str, ...] = ()


# ---------------------------------------------------------------------------
# Index


@dataclass
class _Entry:
    obj: Any
    path: str
    qualified: str
    parents: tuple[Any, ...] = ()
    local_root: str | None = None   # statement path for statement-local names


@dataclass
class _Query:
    """The planner's normalised query (from a QueryRequest or a SemanticQuery)."""
    measures: tuple[str, ...]
    dims: list[str]
    time_member: str | None
    time_grain: Grain | None
    filter_members: set[str]
    filter_texts: set[str]
    bridge_mode: str = "allocate"
    time_by: list[tuple[str, Grain | None]] = field(default_factory=list)


@dataclass
class _Artifact:
    path: str
    obj: Any
    measures: list[str]
    dims: list[str]
    time: str | None
    grain: Grain | None
    filters: list[str]
    segments: list[str]
    visible: bool
    filter_refs: set[str] = field(default_factory=set)   # member paths the baked-in filters read


_CATEGORY = {
    BaseMeasure: "measure", DerivedMeasure: "measure", Dimension: "dimension", TimeDimension: "time_dimension",
    Entity: "entity", Fact: "fact", Segment: "segment", SemanticModel: "model", SemanticView: "view",
    SemanticProject: "project", SemanticRelationship: "relationship", DerivedArtifact: "derived_artifact",
}
_FUNCTION_REGISTRIES = {
    "AggregateFunction": (BUILTIN_AGGREGATES,), "WindowFunction": (BUILTIN_WINDOW_FUNCTIONS,),
    "TableFunction": (BUILTIN_TABLE_FUNCTIONS,), "ScalarFunction": (BUILTIN_SCALARS,),
    "WindowCapable": (BUILTIN_AGGREGATES, BUILTIN_WINDOW_FUNCTIONS),
    "Callable": (BUILTIN_SCALARS, BUILTIN_AGGREGATES, BUILTIN_WINDOW_FUNCTIONS, BUILTIN_TABLE_FUNCTIONS),
}
_METHOD_TIER = {"governed_lookup": "semantic_layer", "reference_lookup": "curated_reference",
                "ranked_lineage": "transformation_graph", "raw_search": "raw_search"}
"""Ranking adjustment by layer (decision 6, M3-10): marts over intermediate
over staging over raw. Added to KNOWLEDGE's score and recorded as the
``layer`` signal. Raw tables stay candidates (they may be the only source)."""


def _category(obj: Any) -> str:
    for cls in type(obj).__mro__:
        if cls in _CATEGORY:
            return _CATEGORY[cls]
    if plays(obj, "Relation"):
        return "relation"
    if type(obj).__name__ == "Column":
        return "column"
    if plays(obj, "DataAsset"):
        return "data_asset"
    return "other"


def _is_derived(obj: Any) -> bool:
    return isinstance(obj, DerivedArtifact)


def _key(ref: Any) -> str:
    return ref.ref if isinstance(ref, Ref) else str(ref)


def _norm(text: str) -> str:
    return " ".join(text.lower().replace("_", " ").split())


def _variants(text: str) -> set[str]:
    """A phrase and its singular: the cheap part of phrase normalisation (the
    full normaliser is deferred, DECISIONS D-V4-PHRASE)."""
    t = _norm(text)
    out = {t}
    if len(t) > 3 and t.endswith("s") and not t.endswith("ss"):
        out.add(t[:-1])
    return out


class Catalog:
    """Index of one CanonicalDocument. ``attachments`` adds top-level objects
    held in other files (an observations document, knowledge objects)."""

    def __init__(self, doc: CanonicalDocument, *, attachments: Iterable[BaseModel] = ()):
        self.doc = doc
        self.attachments = tuple(attachments)
        self._entries: list[_Entry] = []
        self._by_path: dict[str, list[_Entry]] = defaultdict(list)
        self._by_id: dict[str, list[_Entry]] = defaultdict(list)
        self._by_obj: dict[int, _Entry] = {}
        self._holders: list[tuple[Any, str, str | None]] = []   # (node, scope path, local root)
        self._cache: dict[str, Any] = {}
        self._index(doc, "", "", (), None)
        for a in self.attachments:
            self._index(a, "", "", (), None)
        self.unstable = _Unstable(self)

    # -- indexing ---------------------------------------------------------
    def _index(self, node: Any, prefix: str, qprefix: str, parents: tuple[Any, ...], local_root: str | None,
               collection: str | None = None) -> None:
        if not isinstance(node, BaseModel) or isinstance(node, Ref):
            return
        path, qpath = prefix, qprefix
        name = getattr(node, "name", None)
        named = isinstance(node, NamedElement) or (isinstance(node, LocallyNamed) and isinstance(name, str))
        if named:
            path = f"{prefix}.{name}" if prefix else name
            qpath = f"{qprefix}.{collection}.{name}" if (collection and qprefix) else path
            entry = _Entry(node, path, qpath, parents, local_root if isinstance(node, LocallyNamed) else None)
            self._entries.append(entry)
            self._by_obj[id(node)] = entry
            self._by_path[path].append(entry)
            if qpath != path:
                self._by_path[qpath].append(entry)
            if getattr(node, "id", None):
                self._by_id[node.id].append(entry)
        if type(node).__name__ == "Query" and named:
            local_root = path
        self._holders.append((node, path, local_root))
        for fname, child in iter_children(node):
            self._index(child, path, qpath, parents + (node,), local_root, fname)

    def _roots(self) -> tuple[Any, ...]:
        return (self.doc, *self.attachments)

    def _all(self, collection: str) -> list[Any]:
        return [x for r in self._roots() for x in getattr(r, collection, ())]

    # -- resolution (unstable tier; these aliases are deprecated) ----------
    def resolve(self, ref: Ref | str, role: str | None = None, scope: str | None = None) -> Any:
        """UNSTABLE (deprecated alias of ``unstable.resolve``). The object a
        reference names (J4). Raises LookupError when nothing, or more than
        one object of the role, matches."""
        key = _key(ref)
        hits = self._candidates(key, role, scope)
        if not hits and scope is not None:
            hits = self._extended(key, role, scope)
        if len(hits) == 1:
            return hits[0].obj
        if not hits and role == "EngineProfile":   # engine profiles live in the registry, not the document
            from .engines import engine_registry
            try:
                return engine_registry().get(key)
            except KeyError:
                pass
        if not hits and role in _FUNCTION_REGISTRIES:
            extra = tuple(self._user_routines())
            for reg in _FUNCTION_REGISTRIES[role]:
                fn = lookup(reg, key, extra=extra)
                if fn is not None and plays(fn, role):
                    return fn
        raise LookupError(f"{key!r}: {len(hits)} matches" + (f" for role {role}" if role else "")
                          + (f" from scope {scope!r}" if scope else ""))

    def _candidates(self, key: str, role: str | None, scope: str | None) -> list[_Entry]:
        def ok(e: _Entry) -> bool:
            if e.local_root is not None and not (scope or "").startswith(e.local_root):
                return False
            return role is None or plays(e.obj, role)
        if key in self._by_id:
            hits = [e for e in self._by_id[key] if ok(e)]
            if hits:
                return hits
        parts = scope.split(".") if scope else []
        for i in range(len(parts), -1, -1):
            full = ".".join(parts[:i] + [key])
            hits = [e for e in self._by_path.get(full, ()) if ok(e)]
            uniq = list({id(e.obj): e for e in hits}.values())
            if uniq:
                return uniq
        return []

    def _enclosing(self, scope: str, cls: type) -> _Entry | None:
        parts = scope.split(".") if scope else []
        for i in range(len(parts), 0, -1):
            for e in self._by_path.get(".".join(parts[:i]), ()):
                if isinstance(e.obj, cls):
                    return e
        return None

    def _extended(self, key: str, role: str | None, scope: str) -> list[_Entry]:
        """The two explicit scope extensions (decision 4: scoped, never a
        suffix match). A view sees its base model's members (M3-17); a custom
        grain is looked up in the owning project's calendars (all projects'
        from the root); two calendars with the same grain name are ambiguous (M3-09)."""
        view = self._enclosing(scope, SemanticView)
        if view is not None and view.obj.base_model is not None:
            base = self._candidates(view.obj.base_model.ref, "SemanticModel", view.path)
            if len(base) == 1:
                hits = self._candidates(key, role, base[0].path)
                if hits:
                    return hits
        if role == "CustomGrain":
            proj = self._enclosing(scope, SemanticProject)
            projects = [proj.obj] if proj is not None else list(self.doc.projects)
            found: dict[int, _Entry] = {}
            for p in projects:
                for cal in getattr(p, "calendars", ()):
                    ce = self._by_obj.get(id(cal))
                    if ce is None:
                        continue
                    for e in self._by_path.get(f"{ce.path}.{key}", ()):
                        if isinstance(e.obj, CustomGrain):
                            found[id(e.obj)] = e
            return list(found.values())
        return []

    def resolver(self) -> Callable[[Any, str], Any]:
        """UNSTABLE (deprecated alias of ``unstable.resolver``). A ``(ref,
        role) -> object`` function for the engineering and dimensional checks,
        which take bare references: the document root, then each data
        project, warehouse and mart as scope; the ROLE picks the object
        (D-INT-RESOLVER). Raises LookupError on none or several hits."""
        if "resolver" in self._cache:
            return self._cache["resolver"]
        scopes: list[str | None] = [None] + [dp.name for dp in self.doc.data_projects]
        for wh in self.doc.warehouses:
            scopes += [wh.name] + [f"{wh.name}.{m.name}" for m in wh.marts]

        def resolve(ref: Any, role: str) -> Any:
            key = _key(ref)
            seen: dict[int, Any] = {}
            for sc in scopes:
                try:
                    obj = self.resolve(key, role, sc)
                except LookupError:
                    continue
                seen.setdefault(id(obj), obj)
                if sc is None:
                    break   # a root hit is exact: inner scopes cannot override it
            if len(seen) != 1:
                raise LookupError(f"{key!r}: {len(seen)} matches for role {role}")
            return next(iter(seen.values()))
        self._cache["resolver"] = resolve
        return resolve

    def path_of(self, obj: Any) -> str:
        """UNSTABLE (deprecated alias of ``unstable.path_of``)."""
        e = self._by_obj.get(id(obj))
        if e is None:
            raise LookupError("object not in catalog")
        return e.path

    def _user_routines(self) -> Iterator[Any]:
        for p in self.doc.projects:
            yield from p.aggregate_functions
            yield from p.scalar_functions
            yield from p.window_functions
            yield from p.table_functions

    def _ref_path(self, ref: Any, scope: str, role: str | None = None) -> str:
        try:
            return self.path_of(self.resolve(ref, role=role, scope=scope))
        except LookupError:
            return _key(ref)

    def _ref_path_or_none(self, ref: Any, scope: str, role: str | None = None) -> str | None:
        try:
            return self.path_of(self.resolve(ref, role=role, scope=scope))
        except LookupError:
            return None

    def _safe(self, p: Any, role: str | None = None) -> Any:
        try:
            return self.resolve(p, role)
        except LookupError:
            return None

    def _safe_scoped(self, ref: Any, scope: str, role: str | None = None) -> Any:
        try:
            return self.resolve(ref, role=role, scope=scope)
        except LookupError:
            return None

    @staticmethod
    def _safe_obj(resolve: Callable[[Any, str], Any], ref: Any, role: str) -> Any:
        try:
            return resolve(ref, role)
        except LookupError:
            return None

    # -- stewardship, annotation-aware (M3-04) -------------------------------
    def _annotations(self) -> dict[int, Any]:
        if "ann" not in self._cache:
            out: dict[int, Any] = {}
            for r in self._roots():
                for a in getattr(r, "stewardship_annotations", ()):
                    obj = self._safe_scoped(a.target, "")
                    if obj is not None:
                        out[id(obj)] = a.stewardship
            self._cache["ann"] = out
        return self._cache["ann"]

    def _effective(self, obj: Any) -> Any:
        """``obj`` with its annotation's stewardship when it has none inline."""
        st = self._annotations().get(id(obj))
        if st is not None and getattr(obj, "stewardship", None) is None:
            return obj.model_copy(update={"stewardship": st})
        return obj

    def _certified(self, obj: Any) -> bool:
        """Effective certification, one home (KNOWLEDGE's StewardshipBook):
        annotations count, stale approvals do not."""
        return K.view_of(self).book.is_certified(obj)

    # -- stable: reference integrity ---------------------------------------
    def check_references(self) -> list[Finding]:
        """Every Ref held anywhere in the document, checked by exact
        resolution and by role (subclass-aware). Duplicate ids are errors."""
        out = [Finding(rule="REF02", severity="error", message=f"id {k!r} is used by {len(v)} objects")
               for k, v in self._by_id.items() if len(v) > 1]
        for node, scope, fname, r, role, err in self._unresolved():
            try:
                other = self.resolve(r, scope=scope)
                msg = f"{r.ref!r} resolves to a {type(other).__name__}, which does not play {role}"
                rule = "REF03"
            except LookupError:
                msg, rule = str(err), "REF01"
            out.append(Finding(rule=rule, severity="error", message=f"{type(node).__name__}.{fname}: {msg}",
                               path=scope or None))
        return out

    def _unresolved(self) -> Iterator[tuple[Any, str, str, Ref, str, LookupError]]:
        for node, scope, _root in self._holders:
            for fname, meta, r in iter_links(node):
                role = meta["target"]
                try:
                    self.resolve(r, role=role, scope=scope)
                except LookupError as e:
                    yield node, scope, fname, r, role, e

    def dangling_refs(self) -> list[tuple[str, str, str]]:
        """(holder scope, rule, message) for every reference that fails."""
        return [(f.path or "", f.rule, f.message) for f in self.check_references()]

    # -- stable: lookups --------------------------------------------------
    def info(self, ref: str) -> ObjectInfo:
        return self._info(self.resolve(ref))

    def models(self) -> list[ObjectInfo]:
        return [self._info(e.obj) for e in self._entries if isinstance(e.obj, SemanticModel)]

    def members(self, model: str | None = None) -> list[ObjectInfo]:
        """Semantic members, optionally of one model (a path, or a name that
        resolves to exactly one model; never a suffix match)."""
        want = self.path_of(self.resolve(model, "SemanticModel")) if model is not None else None
        out = []
        for e in self._entries:
            if plays(e.obj, "SemanticMember") and not _is_derived(e.obj):
                homes = [self.path_of(p) for p in e.parents if isinstance(p, SemanticModel)]
                if want is None or want in homes:
                    out.append(self._info(e.obj))
        return out

    def measure(self, name: str, domain: str | None = None) -> MeasureInfo:
        """'Give me the revenue measure for this domain': exact name or
        synonym, case-insensitive; ``domain`` (a project or model name) breaks ties."""
        t = name.lower()
        hits = [e for e in self._entries if isinstance(e.obj, (BaseMeasure, DerivedMeasure))
                and (e.obj.name.lower() == t or t in {s.lower() for s in e.obj.synonyms})]
        if domain:
            hits = [e for e in hits if domain in e.path.split(".")]
        if len(hits) != 1:
            raise LookupError(f"measure {name!r}: {len(hits)} matches")
        return self._info(hits[0].obj)  # type: ignore[return-value]

    def search(self, text: str) -> list[ObjectInfo]:
        """Substring search over queryable semantic members (never derived copies)."""
        t = text.lower()
        return [self._info(e.obj) for e in self._entries
                if plays(e.obj, "SemanticMember") and not _is_derived(e.obj)
                and getattr(e.obj, "visibility", None) in QUERYABLE
                and (t in e.obj.name.lower() or any(t in s.lower() for s in e.obj.synonyms)
                     or (e.obj.label and t in e.obj.label.lower()))]

    def _info(self, obj: Any) -> ObjectInfo:
        path = self.path_of(obj)
        common = dict(path=path, name=obj.name, category=_category(obj), label=getattr(obj, "label", None),
                      description=getattr(obj, "description", None), synonyms=tuple(getattr(obj, "synonyms", ())),
                      visibility=getattr(getattr(obj, "visibility", None), "value", "normal"),
                      certified=self._certified(obj))
        if isinstance(obj, (BaseMeasure, DerivedMeasure)):
            add, over = self._additivity(obj)
            inputs = tuple(self._ref_path(i.measure, path, "Measure") for i in measure_inputs(obj.calculation)) \
                if isinstance(obj, DerivedMeasure) else ()
            uf = self._ref_path(obj.unit_field, path) if obj.unit_field else None
            return MeasureInfo(**common, additivity=add.value, not_additive_over=over, unit=obj.unit,
                               unit_field=uf, inputs=inputs)
        return ObjectInfo(**common)

    # -- additivity -----------------------------------------------------------
    def _function(self, m: BaseMeasure) -> AggregateFunction | None:
        return self._agg_fn(m.function, self.path_of(m))

    def _agg_fn(self, name: Any, scope: str) -> AggregateFunction | None:
        try:
            fn = self.resolve(name, role="AggregateFunction", scope=scope)
        except LookupError:
            return None
        return fn if isinstance(fn, AggregateFunction) else None

    def additivity(self, measure: str) -> str:
        """additive | semi_additive | non_additive (a plain string, D3-11)."""
        return self._additivity(self.resolve(measure, role="Measure"))[0].value

    def _additivity(self, m: Any, seen: frozenset[int] = frozenset()) -> tuple[Additivity, tuple[str, ...]]:
        """Additivity and the fields it is NOT additive over. A row-varying
        unit (currency) makes an additive measure semi-additive over the unit
        field (M2-06); a derived measure takes it from its components; a
        formula with a constant term or an inline aggregate is not additive
        (M3-07, M3-08)."""
        if id(m) in seen:
            return Additivity.non_additive, ()
        path = self.path_of(m)
        if isinstance(m, BaseMeasure):
            fn = self._function(m)
            if fn is None:
                return Additivity.non_additive, ()
            a = call_additivity(fn, m.distinct)
            over: list[str] = []
            if a == Additivity.additive and m.non_additive:
                a = Additivity.semi_additive
                over.append(self._ref_path(m.non_additive.dimension, path))
            if a != Additivity.non_additive and m.unit_field is not None:
                a = Additivity.semi_additive
                over.append(self._ref_path(m.unit_field, path))
            return a, tuple(over)
        calc = m.calculation
        if isinstance(calc, Formula) and _linear(calc.expression):
            results = [self._input_additivity(i, path, seen | {id(m)}) for i in calc.inputs]
            if results and all(r[0] == Additivity.additive for r in results) and not any(i.filters for i in calc.inputs):
                return Additivity.additive, ()
            if results and all(r[0] != Additivity.non_additive for r in results):
                return Additivity.semi_additive, tuple(sorted({o for r in results for o in r[1]}))
        return Additivity.non_additive, ()

    def _input_additivity(self, i: MeasureInput, scope: str, seen: frozenset[int]) -> tuple[Additivity, tuple[str, ...]]:
        try:
            return self._additivity(self.resolve(i.measure, role="Measure", scope=scope), seen)
        except LookupError:
            return Additivity.non_additive, ()

    # -- stable: rollup plans --------------------------------------------------
    def rollup_plan(self, measure: str) -> RollupPlan:
        """What a stored summary must hold to re-aggregate ``measure``
        coarser than it was stored (J3: derived measures plan on components)."""
        return self._plan(self.resolve(measure, role="Measure"), frozenset())

    def _plan(self, m: Any, seen: frozenset[int]) -> RollupPlan:
        path = self.path_of(m)
        if id(m) in seen:
            return RollupPlan(measure=path, derivable=False, reason="measure inputs form a cycle")
        if isinstance(m, BaseMeasure):
            fn = self._function(m)
            if fn is None:
                return RollupPlan(measure=path, derivable=False, reason=f"aggregate {m.function.ref!r} is unknown")
            group = (self._ref_path(m.unit_field, path),) if m.unit_field else ()
            keep: list[str] = []
            if m.non_additive:
                keep += [self._ref_path(m.non_additive.dimension, path)]
                keep += [self._ref_path(r, path) for r in m.non_additive.within]
            if m.distinct or (fn.additivity != Additivity.additive and fn.decomposition is None and fn.sketch is None):
                why = ("an exact DISTINCT count cannot be re-aggregated from partial results"
                       if m.distinct or fn.name == "count_distinct" else
                       f"{fn.name} is {fn.additivity.value} and has no decomposition or sketch")
                return RollupPlan(measure=path, derivable=False, must_keep=tuple(keep), must_group=group, reason=why)
            if fn.additivity == Additivity.additive:
                return RollupPlan(measure=path, derivable=True, parts=(path,), must_keep=tuple(keep), must_group=group)
            if fn.decomposition is not None:
                parts = tuple(f"{path}#{p.alias}" for p in fn.decomposition.parts)
                return RollupPlan(measure=path, derivable=True, parts=parts, must_keep=tuple(keep), must_group=group)
            return RollupPlan(measure=path, derivable=True, parts=(f"{path}#sketch",), must_keep=tuple(keep),
                              must_group=group,
                              reason=f"stored as a {fn.sketch.accumulate.ref} sketch, merged with {fn.sketch.merge.ref}")
        calc = m.calculation
        if isinstance(calc, LevelOfDetail) or type(calc).__name__ in ("Conversion", "WindowCalculation"):
            return RollupPlan(measure=path, derivable=False,
                              reason=f"a {type(calc).__name__} is evaluated on the canonical rows")
        if isinstance(calc, Formula) and any(True for _ in _inline_aggregates(calc.expression)):
            return RollupPlan(measure=path, derivable=False,
                              reason="an inline aggregate is evaluated on the canonical rows (lift it into a base "
                                     "measure to plan it, J8)")
        parts: list[str] = []
        keep2: list[str] = []
        group2: list[str] = []
        for i in measure_inputs(calc):
            try:
                sub = self._plan(self.resolve(i.measure, role="Measure", scope=path), seen | {id(m)})
            except LookupError:
                return RollupPlan(measure=path, derivable=False, reason=f"input {i.measure.ref!r} does not resolve")
            if i.filters:
                return RollupPlan(measure=path, derivable=False, reason="an input carries its own filter")
            if not sub.derivable:
                return RollupPlan(measure=path, derivable=False, must_keep=sub.must_keep, must_group=sub.must_group,
                                  reason=f"input {sub.measure}: {sub.reason}")
            parts += [p for p in sub.parts if p not in parts]
            keep2 += [k for k in sub.must_keep if k not in keep2]
            group2 += [k for k in sub.must_group if k not in group2]
        return RollupPlan(measure=path, derivable=True, parts=tuple(parts), must_keep=tuple(keep2),
                          must_group=tuple(group2))

    # -- the ONE "can this copy answer" rule (decision 2) ---------------------
    def _artifacts(self) -> list[_Artifact]:
        if "artifacts" not in self._cache:
            out = []
            for e in self._entries:
                o = e.obj
                if not isinstance(o, DerivedArtifact):
                    continue
                s = o.spec
                out.append(_Artifact(
                    path=e.path, obj=o,
                    measures=[self._ref_path(r, e.path, "CanonicalMeasure") for r in s.measures],
                    dims=[self._kept_key(k, e.path) for k in s.dimensions],
                    time=self._ref_path(s.time_dimension, e.path) if s.time_dimension else None,
                    grain=s.time_grain, filters=[_predicate_text(f) for f in s.filters],
                    segments=[self._ref_path(r, e.path, "Segment") for r in s.segments],
                    visible=o.planner_visible,
                    filter_refs={x for f in s.filters for x in self._semantic_refs(f, e.path)}))
            self._cache["artifacts"] = out
        return self._cache["artifacts"]

    def _kept_key(self, k: Any, scope: str) -> str:
        p = self._ref_path(k.target, scope)
        return p if not k.via else p + "@" + "/".join(self._ref_path(v, scope) for v in k.via)

    def _custom_base(self, ref: Any) -> TimeUnit | None:
        key = _key(ref)
        hits = self._candidates(key, "CustomGrain", None) or self._extended(key, "CustomGrain", "")
        return hits[0].obj.base if len(hits) == 1 else None

    def _rolls(self, stored: Grain | None, asked: Grain | None) -> bool:
        return grain_rolls_up(stored, asked, self._custom_base)

    def _normalise(self, q: Any) -> _Query:
        """QueryRequest | Mapping | SemanticQuery (unstable) -> _Query."""
        if isinstance(q, Mapping):
            q = QueryRequest(**{k: (tuple(v) if isinstance(v, list) else v) for k, v in q.items()})
        dims: list[str] = []
        time_by: list[tuple[str, Grain | None]] = []
        if isinstance(q, SemanticQuery):
            measures = tuple(self._ref_path(r.target, "", "Measure") for r in q.measures)
            for g in q.group_by:
                if isinstance(g, MetricTime):
                    time_by.append(("metric_time", g.grain))
                    continue
                p = self._ref_path(g.target, "")
                obj = self._safe(p)
                if isinstance(obj, TimeDimension):
                    time_by.append((p, g.grain or obj.min_grain))
                else:
                    dims.append(p if not g.via else p + "@" + "/".join(self._ref_path(v, "") for v in g.via))
            fm = {p for f in q.filters for p in self._semantic_refs(f.predicate, "")}
            ft = {_predicate_text(f.predicate) for f in q.filters}
        elif isinstance(q, QueryRequest):
            measures = tuple(self._ref_path(m, "", "Measure") for m in q.measures)
            grain = Grain.model_validate(q.time_grain) if q.time_grain else None
            for g in q.group_by:
                if g == "metric_time":
                    time_by.append(("metric_time", grain))
                    continue
                p = self._ref_path(g, "")
                obj = self._safe(p)
                if isinstance(obj, TimeDimension):
                    time_by.append((p, grain or obj.min_grain))
                else:
                    dims.append(p)
            if grain is not None and not time_by:
                time_by.append(("metric_time", grain))   # a bare time_grain means metric_time at that grain
            fm = {self._ref_path(x, "") for x in q.filter_members}
            ft = {" ".join(t.split()) for t in q.filters}
        else:
            raise TypeError("a query is a QueryRequest, a mapping, or (unstable) a SemanticQuery")
        member, grain = (time_by[0] if time_by else (None, None))
        return _Query(measures=measures, dims=dims, time_member=member, time_grain=grain, filter_members=fm,
                      filter_texts=ft, bridge_mode=q.bridge_mode, time_by=time_by)

    def _semantic_refs(self, expr: Any, scope: str) -> Iterator[str]:
        stack = [expr]
        while stack:
            n = stack.pop()
            if isinstance(n, SemanticRef):
                yield self._ref_path(n.target, scope)
            stack.extend(c for _f, c in iter_children(n))

    def can_answer(self, artifact: str, query: Any) -> RollupChoice:
        """Does the derived artifact at path ``artifact`` answer ``query``
        (QueryRequest or mapping; SemanticQuery on the unstable tier)
        exactly? THE one rule (decision 2). ``rollup`` is the artifact's path
        when it does, else None with the reason."""
        q = self._normalise(query)
        art = next((a for a in self._artifacts() if a.path == artifact), None)
        if art is None:
            raise LookupError(f"{artifact!r} is not a derived artifact")
        why, recipe, exact = self._covers(art, q)
        if why is None:
            return RollupChoice(rollup=art.path, exact_match=exact, canonical_measures=q.measures,
                                reasons=((art.path, _answer_note(exact)),), reaggregate=recipe)
        return RollupChoice(rollup=None, canonical_measures=q.measures, reasons=((art.path, why),))

    def choose_rollup(self, query: Any) -> RollupChoice:
        """Aggregate awareness: pick a derived artifact only when it answers
        ``query`` EXACTLY (``can_answer``); one that needs no re-aggregation
        is preferred. The answer still NAMES the canonical measures."""
        q = self._normalise(query)
        reasons: list[tuple[str, str]] = []
        best: tuple[Any, ...] | None = None
        for a in self._artifacts():
            why, recipe, exact = self._covers(a, q)
            if why is None:
                if best is None or (exact and not best[2]):
                    best = (a, recipe, exact)
            else:
                reasons.append((a.path, why))
        if best is None:
            return RollupChoice(rollup=None, canonical_measures=q.measures, reasons=tuple(reasons))
        a, recipe, exact = best
        return RollupChoice(rollup=a.path, exact_match=exact, canonical_measures=q.measures,
                            reasons=tuple(reasons) + ((a.path, _answer_note(exact)),), reaggregate=recipe)

    def _stored_parts(self, a: _Artifact) -> set[str]:
        out: set[str] = set()
        for s in a.measures:
            obj = self._safe(s, "Measure")
            if isinstance(obj, BaseMeasure):
                plan = self._plan(obj, frozenset())
                if plan.derivable:
                    out |= set(plan.parts)
        return out

    def _covers(self, a: _Artifact, q: _Query) -> tuple[str | None, tuple[tuple[str, str], ...], bool]:
        """(reason it cannot answer or None, re-aggregation recipe, exact grouping)."""
        if not a.visible:
            return "not visible to the planner", (), False
        if any(f not in q.filter_texts for f in a.filters):
            return "bakes in a filter the query does not apply", (), False
        if a.segments:
            return f"bakes in segments {a.segments}", (), False
        kept = set(a.dims) | ({a.time} if a.time else set())
        missing = [x for x in list(q.dims) + sorted(q.filter_members) if x not in kept]
        if missing:
            return f"members not kept: {missing}", (), False
        if len(q.time_by) > 1:
            return "groups by two time members", (), False
        if q.time_member is not None:
            if a.time is None or a.grain is None:
                return "no time dimension stored", (), False
            if q.time_member == "metric_time":
                for m in q.measures:
                    for base in self._base_measures(self._safe(m)):
                        if self._metric_time_of(base) != a.time:
                            return f"metric_time of {self.path_of(base)} is not the stored time dimension", (), False
            elif q.time_member != a.time:
                return f"stores time by {a.time}, query asks {q.time_member}", (), False
            if not self._rolls(a.grain, q.time_grain):
                return f"{_gtext(a.grain)} rows do not roll up exactly to {_gtext(q.time_grain)}", (), False
        exact = (set(q.dims) == set(a.dims)
                 and ((q.time_member is None and a.time is None)
                      or (q.time_member is not None and a.grain == q.time_grain)))
        recipe: list[tuple[str, str]] = []
        stored: set[str] | None = None
        for m in q.measures:
            obj = self._safe(m, "Measure")
            if obj is None:
                return f"{m} does not resolve", (), False
            why = self._lookback(obj, a)
            if why:
                return f"{m}: {why}", (), False
            if exact and m in a.measures:
                recipe.append((m, "read"))
                continue
            plan = self._plan(obj, frozenset())
            if not plan.derivable:
                return f"{m}: {plan.reason}", (), False
            stored = self._stored_parts(a) if stored is None else stored
            lacking = [p for p in plan.parts if p not in stored]
            if lacking:
                return f"{m}: parts not stored: {lacking}", (), False
            lost = [k for k in plan.must_keep if k not in kept]
            if lost:
                return f"{m}: needs {lost} kept (semi-additive)", (), False
            ungrouped = [k for k in plan.must_group if k not in q.dims]
            if ungrouped:
                return f"{m}: needs {ungrouped} grouped (row-varying unit)", (), False
            recipe.append((m, self._recipe(obj, plan, q)))
        return None, tuple(recipe), exact

    def _recipe(self, m: Any, plan: RollupPlan, q: _Query) -> str:
        for base in self._base_measures(m):
            if base.non_additive is not None:
                bp = self.path_of(base)
                dim = self._ref_path(base.non_additive.dimension, bp)
                if dim in q.dims or q.time_member == dim:
                    continue
                choice = base.non_additive.choose.value
                how = SEMI_ADDITIVE_REAGGREGATE.get(choice, choice)
                within = [self._ref_path(r, bp) for r in base.non_additive.within]
                return f"{how} over {dim}" + (f" within {', '.join(within)}" if within else "") + ", then sum"
        if any(p.endswith("#sketch") for p in plan.parts):
            for b in self._base_measures(m):
                fn = self._function(b)
                if fn is not None and fn.sketch is not None:
                    return f"merge:{fn.sketch.merge.ref}"
            return "merge"
        if any("#" in p for p in plan.parts) or isinstance(m, DerivedMeasure):
            return "recombine:" + ",".join(plan.parts)
        return "sum"

    def _lookback(self, m: Any, a: _Artifact, seen: frozenset[int] = frozenset()) -> str | None:
        """Look-back windows (Cumulative windows and grain-to-date, period
        offsets) need the stored time grain to roll up to the window's grain,
        and no baked filter on the time member (it would cut the look-back)."""
        if not isinstance(m, DerivedMeasure) or id(m) in seen:
            return None
        calc = m.calculation
        grains: list[Grain] = []
        if isinstance(calc, Cumulative):
            grains += [d.grain for d in (calc.window, calc.leading) if d is not None]
            if calc.grain_to_date is not None:
                grains.append(calc.grain_to_date)
        if isinstance(calc, PeriodComparison):
            grains.append(calc.offset.grain)
        for i in measure_inputs(calc):
            if i.offset is not None:
                grains.append(i.offset.grain)
            if i.offset_to_grain is not None:
                grains.append(i.offset_to_grain)
        if grains:
            if a.time is None or a.grain is None:
                return "a look-back needs the time dimension stored"
            for g in grains:
                if not self._rolls(a.grain, g):
                    return f"a {_gtext(g)} look-back cannot be built from {_gtext(a.grain)} rows"
            if a.time in a.filter_refs:     # exact member paths, never a name match (decision 4)
                return "a baked-in time filter cuts the look-back window"
        for i in measure_inputs(calc):
            sub = self._safe_scoped(i.measure, self.path_of(m), "Measure")
            why = self._lookback(sub, a, seen | {id(m)}) if sub is not None else None
            if why:
                return why
        return None

    # -- stable: query checks ---------------------------------------------------
    def check_semantic_query(self, query: Any) -> list[Finding]:
        """Warn where a naive SQL plan would give wrong numbers: FANOUT (a
        measure that is not fan-out safe joined across a to-many step; silent
        across a weighted bridge in ``allocate`` mode), CHASM (measures from
        different models), UNIT (a row-varying unit summed across values),
        GRAIN (a time grain finer than the data, or not allowed) and PATH (a
        grouped dimension with no join path from the measure's model)."""
        q = self._normalise(query)
        out: list[Finding] = []
        dim_models = {self._model_of(p.split("@")[0]) for p in q.dims} - {None}
        homes: set[str] = set()
        for member, grain in q.time_by:
            td = self._safe(member) if member != "metric_time" else None
            if isinstance(td, TimeDimension) and grain is not None:
                out += self._grain_findings(member, td, grain)
                dm = self._model_of(member)
                if dm:
                    dim_models.add(dm)
        for mpath in q.measures:
            obj = self._safe(mpath, "Measure")
            for base in self._base_measures(obj):
                bp = self.path_of(base)
                home = self._model_of(bp)
                if home:
                    homes.add(home)
                fn = self._function(base)
                for dm in sorted(dim_models):
                    if not home or home == dm:
                        continue
                    if not self._reachable(home, dm):
                        out.append(Finding(rule="PATH", severity="error", path=bp,
                                           message=f"{dm} has no join path from {home}"))
                        continue
                    many, weighted = self._fans_out(home, dm)
                    if many and not (fn and fanout_safe(fn, base.distinct)) and not (weighted and q.bridge_mode == "allocate"):
                        out.append(Finding(rule="FANOUT", severity="warning", path=bp,
                                           message=f"{bp} is not fan-out safe and {dm} is on a to-many side; "
                                                   "aggregate it before joining"))
                if base.unit_field is not None:
                    uf = self._ref_path(base.unit_field, bp)
                    if uf not in q.dims:
                        out.append(Finding(rule="UNIT", severity="error", path=bp,
                                           message=f"{bp} has a per-row unit {uf}; group by it or convert first"))
                if q.time_member == "metric_time" and q.time_grain is not None:
                    mt = self._metric_time_of(base)
                    td = self._safe(mt) if mt else None
                    if isinstance(td, TimeDimension):
                        out += self._grain_findings(mt, td, q.time_grain)
            for home, agg in self._inline_homes(obj):
                homes.add(home)
                for dm in sorted(dim_models):
                    if agg and home != dm and self._reachable(home, dm) and self._fans_out(home, dm)[0]:
                        out.append(Finding(rule="FANOUT", severity="warning", path=mpath,
                                           message=f"{mpath}: inline {agg} over {home} is evaluated over joined rows "
                                                   f"and {dm} is on a to-many side"))
        if len(homes) > 1:
            out.append(Finding(rule="CHASM", severity="info",
                               message=f"measures come from {sorted(homes)}; evaluate each per model, then join on "
                                       "the grouped dimensions"))
        return out

    def _grain_findings(self, member: str, td: TimeDimension, grain: Grain) -> list[Finding]:
        if not self._rolls(td.min_grain, grain):
            return [Finding(rule="GRAIN", severity="error", path=member,
                            message=f"{member} holds {_gtext(td.min_grain)} data; {_gtext(grain)} is finer or does "
                                    "not roll up from it")]
        if td.allowed_grains and grain not in td.allowed_grains:
            return [Finding(rule="GRAIN", severity="error", path=member,
                            message=f"{_gtext(grain)} is not an allowed grain of {member}")]
        return []

    def _inline_homes(self, m: Any) -> Iterator[tuple[str, str | None]]:
        """(model, aggregate name when evaluated over joined rows and not
        fan-out safe) for each inline aggregate of a formula measure (M3-08)."""
        if isinstance(m, DerivedMeasure) and isinstance(m.calculation, Formula):
            mp = self.path_of(m)
            joined = m.calculation.inline_aggregate_scope == "joined_rows"
            for call in _inline_aggregates(m.calculation.expression):
                fn = self._agg_fn(call.name, mp)
                unsafe = joined and not (fn is not None and fanout_safe(fn, call.distinct))
                for home in {self._model_of(p) for p in self._semantic_refs(call, mp)} - {None}:
                    yield home, (call.name if unsafe else None)

    def _base_measures(self, m: Any, seen: frozenset[int] = frozenset()) -> Iterator[BaseMeasure]:
        if isinstance(m, BaseMeasure):
            yield m
        elif isinstance(m, DerivedMeasure) and id(m) not in seen:
            for i in measure_inputs(m.calculation):
                sub = self._safe_scoped(i.measure, self.path_of(m), "Measure")
                if sub is not None:
                    yield from self._base_measures(sub, seen | {id(m)})

    def _metric_time_of(self, base: BaseMeasure) -> str | None:
        """The time dimension metric_time means for ``base``: its
        agg_time_dimension, else the only time dimension of its model."""
        bp = self.path_of(base)
        if base.agg_time_dimension is not None:
            td = self._safe_scoped(base.agg_time_dimension, bp, "TimeDimension")
            return self.path_of(td) if td is not None else None
        model = self._safe(self._model_of(bp) or "")
        tds = [f for f in getattr(model, "fields", ()) if isinstance(f, TimeDimension)]
        return self.path_of(tds[0]) if len(tds) == 1 else None

    def _model_of(self, path: str) -> str | None:
        obj = self._safe(path)
        if obj is None:
            return None
        if isinstance(obj, SemanticModel):
            return self.path_of(obj)
        e = self._by_obj.get(id(obj))
        for p in reversed(e.parents if e else ()):
            if isinstance(p, SemanticModel):
                return self.path_of(p)
        return None

    def _relationships(self) -> list[tuple[str, str, str, bool]]:
        """(from model, to model, cardinality, weighted bridge) for every
        relationship, each ref resolved from the relationship's own scope (M3-03)."""
        if "rels" not in self._cache:
            self._cache["rels"] = [
                (self._ref_path(e.obj.from_model, e.path, "SemanticModel"),
                 self._ref_path(e.obj.to_model, e.path, "SemanticModel"), e.obj.cardinality.value,
                 e.obj.bridge is not None and e.obj.bridge.weight is not None)
                for e in self._entries if isinstance(e.obj, SemanticRelationship)]
        return self._cache["rels"]

    def _fans_out(self, home: str, other: str) -> tuple[bool, bool]:
        """(crosses a to-many step, every to-many step is a weighted bridge)
        on the walk from ``home`` to ``other``."""
        frontier, seen = [(home, False, True)], {home}
        while frontier:
            node, many, weighted = frontier.pop()
            if node == other:
                return many, many and weighted
            for a, b, card, w in self._relationships():
                for src, dst, to_many in ((a, b, card in ("one_to_many", "many_to_many")),
                                          (b, a, card in ("many_to_one", "many_to_many"))):
                    if src == node and dst not in seen:
                        seen.add(dst)
                        frontier.append((dst, many or to_many, weighted and (not to_many or w)))
        return False, False

    def _reachable(self, a: str, b: str) -> bool:
        seen, stack = {a}, [a]
        while stack:
            n = stack.pop()
            for x, y, _c, _w in self._relationships():
                for s, t in ((x, y), (y, x)):
                    if s == n and t not in seen:
                        seen.add(t)
                        stack.append(t)
        return b in seen

    # -- stable: semantic validation rules --------------------------------------
    def check_project(self) -> list[Finding]:
        """Reference integrity plus semantic rules: SEM01 certified measure
        without a unit; SEM02 measure input cycle; SEM03 relationship from_key
        not on from_model; SEM03b to_key not on to_model; SEM04 view member
        not reachable from the base model; SEM05 a semantic model bound to a
        derived relation; SEM06 semantic and dimensional semi-additivity
        disagree for the same fact column (decision 3)."""
        out = list(self.check_references())
        copies = self._derived_relation_paths()
        for e in self._entries:
            o = e.obj
            if isinstance(o, (BaseMeasure, DerivedMeasure)):
                if self._certified(o) and not (o.unit or o.unit_field):
                    out.append(Finding(rule="SEM01", severity="warning", path=e.path,
                                       message="certified measure without a unit"))
                if isinstance(o, DerivedMeasure) and "cycle" in (self._plan(o, frozenset()).reason or ""):
                    out.append(Finding(rule="SEM02", severity="error", path=e.path, message="measure inputs form a cycle"))
            if isinstance(o, SemanticModel) and getattr(o.source, "relation", None) is not None:
                rel = self._ref_path_or_none(o.source.relation, e.path)
                if rel is not None and rel in copies:
                    out.append(Finding(rule="SEM05", severity="error", path=e.path,
                                       message=f"binds to {rel}, which stores the derived artifact {copies[rel]}; "
                                               "bind to the canonical relation it is derived from"))
            if isinstance(o, SemanticRelationship):
                a = self._ref_path(o.from_model, e.path, "SemanticModel")
                b = self._ref_path(o.to_model, e.path, "SemanticModel")
                for k in o.keys:
                    for p in self._semantic_refs(k.from_key, e.path):
                        if self._model_of(p) not in (a, None):
                            out.append(Finding(rule="SEM03", severity="error", path=e.path,
                                               message=f"from_key {p} is not a member of {a}"))
                    if o.bridge is None:
                        for p in self._semantic_refs(k.to_key, e.path):
                            if self._model_of(p) not in (b, None):
                                out.append(Finding(rule="SEM03b", severity="error", path=e.path,
                                                   message=f"to_key {p} is not a member of {b}"))
            if isinstance(o, SemanticView) and o.base_model is not None:
                base = self._ref_path(o.base_model, e.path, "SemanticModel")
                for mem in o.members:
                    home = self._model_of(self._ref_path(mem.member.target, e.path))
                    if home and home != base and not mem.member.via and not self._reachable(base, home):
                        out.append(Finding(rule="SEM04", severity="error", path=e.path,
                                           message=f"{mem.member.target.ref} is not reachable from {base}"))
        out += self._semi_additive_agreement()
        return out

    def _semi_additive_agreement(self) -> list[Finding]:
        """SEM06: a semantic measure over a fact column and the dimensional
        FactMeasure of that column must agree on semi-additivity and on the
        over-time choice (first/last/min/max/average)."""
        from .dimensional import all_facts
        out: list[Finding] = []
        facts: dict[str, dict[str, Any]] = {}
        resolve = self.resolver()
        for wh in self.doc.warehouses:
            for f in all_facts(wh):
                rel = self._safe_obj(resolve, f.relation, "Dataset")
                if rel is not None and id(rel) in self._by_obj:
                    facts[self.path_of(rel)] = {fm.column: fm for fm in f.measures}
        if not facts:
            return out
        for e in self._entries:
            m = e.obj
            if not isinstance(m, BaseMeasure) or m.value is None:
                continue
            model = next((p for p in reversed(e.parents) if isinstance(p, SemanticModel)), None)
            rel = getattr(getattr(model, "source", None), "relation", None) if model is not None else None
            relp = self._ref_path_or_none(rel, e.path) if rel is not None else None
            fm = facts.get(relp or "", {}).get(_column_name(m.value, self, e.path) or "")
            if fm is None:
                continue
            sem = m.non_additive.choose.value if m.non_additive else None
            dim = getattr(fm.over_time, "value", fm.over_time) or "last" if fm.additivity.value == "semi_additive" else None
            if (sem is None) != (dim is None) or (sem and dim and sem != dim):
                out.append(Finding(rule="SEM06", severity="error", path=e.path,
                                   message=f"semantic semi-additivity ({sem or 'none'}) disagrees with fact measure "
                                           f"{relp}.{fm.column} ({dim or fm.additivity.value})"))
        return out

    def _derived_relation_paths(self) -> dict[str, str]:
        """Relation path -> derived artifact path, for every DerivedArtifact
        that names where it is materialized."""
        out: dict[str, str] = {}
        for e in self._entries:
            m = e.obj.materialized_as if _is_derived(e.obj) else None
            if m is not None:
                p = self._ref_path_or_none(m, e.path)
                if p is not None:
                    out[p] = e.path
        return out

    # -- stable: engineering, knowledge, all -------------------------------------
    def relation_layer(self, relation: Any) -> Any:
        """UNSTABLE helper passed to the engineering checks: the layer of the
        schema holding ``relation`` (the WarehouseLayer listing the schema
        wins, then ``Schema.layer``; decision 3)."""
        if "layers" not in self._cache:
            resolve = self.resolver()
            listed: dict[int, Any] = {}
            for wh in self.doc.warehouses:
                for layer in wh.layers:
                    for s in layer.schemas:
                        obj = self._safe_obj(resolve, s, "Schema")
                        if obj is not None:
                            listed[id(obj)] = layer.layer
            self._cache["layers"] = listed
        e = self._by_obj.get(id(relation))
        if e is None:
            return None
        for p in reversed(e.parents):
            if type(p).__name__ == "Schema":
                return self._cache["layers"].get(id(p), getattr(p, "layer", None))
        return None

    def check_engineering(self) -> list[Finding]:
        """Every cross-layer engineering check, as facade Findings: ENG01-06,
        ENG12-13 (``engineering.check_project``, ENG03 layering when the
        document has one warehouse), DRV01-07 (``check_derived``), DRV04
        (``check_aggregate_roles``), ENG08-11/15 (``check_shift_left``), the
        dimensional rules (``check_warehouse``), and the facade's own: DRV08
        a contract on a copy's table, DRV09 an artifact that cannot answer
        its own declared query (the one rule, ``can_answer``), ENG14 a data
        source whose connection names another engine, LIN01 personal data
        flowing into a relation that declares none (warning only, decision 8)."""
        from . import engineering as E
        from .dimensional import check_warehouse
        resolve = self.resolver()
        layer = self.relation_layer
        wh = self.doc.warehouses[0] if len(self.doc.warehouses) == 1 else None
        out: list[Finding] = []
        for dp in self.doc.data_projects:
            for f in (*E.check_project(dp, resolve, wh, layer), *E.check_derived(dp, resolve, wh),
                      *E.check_shift_left(dp, resolve, layer)):
                out.append(Finding(rule=f.rule, severity=f.severity, message=f.message, path=dp.name))
        for w in self.doc.warehouses:
            out += [Finding(rule=f.rule, severity=f.severity, message=f.message, path=w.name)
                    for f in (*check_warehouse(w, resolve), *E.check_aggregate_roles(w, resolve))]
        copies = self._derived_relation_paths()
        for node, scope, _root in self._holders:
            if type(node).__name__ == "DataContract" and getattr(node, "target", None) is not None:
                p = self._ref_path_or_none(node.target, scope)
                if p in copies:
                    out.append(Finding(rule="DRV08", severity="error", path=scope,
                                       message=f"contract on {p}, the table of derived artifact {copies[p]}; "
                                               "contract the canonical relation instead"))
        for ds in self.doc.data_sources:
            for msg in ds.connection_findings():
                out.append(Finding(rule="ENG14", severity="warning", path=ds.name, message=msg))
        for a in self._artifacts():
            if not a.visible or not a.measures or not all(self._safe(m, "Measure") for m in a.measures):
                continue
            q = _Query(measures=tuple(a.measures), dims=list(a.dims), time_member=a.time, time_grain=a.grain,
                       filter_members=set(), filter_texts=set(a.filters),
                       time_by=[(a.time, a.grain)] if a.time else [])
            why, _r, _x = self._covers(a, q)
            if why is not None:
                out.append(Finding(rule="DRV09", severity="warning", path=a.path,
                                   message=f"cannot answer its own declared grain: {why}"))
        out += self._pii_propagation()
        return out

    def _pii_propagation(self) -> list[Finding]:
        """LIN01 (warning; open trade-off, decision 8): a relation fed by one
        that declares personal data but declares none itself."""
        def pii(obj: Any) -> bool:
            st = getattr(self._effective(obj), "stewardship", None)
            if st is not None and st.classification is not None and st.classification.pii:
                return True
            return any(pii(c) for c in getattr(obj, "columns", ()) if hasattr(c, "stewardship"))
        out, seen = [], set()
        for up, down, _via in self.lineage_graph():
            u, d = self._safe(up), self._safe(down)
            if u is None or d is None or not plays(d, "Relation") or down in seen:
                continue
            if pii(u) and not pii(d):
                seen.add(down)
                out.append(Finding(rule="LIN01", severity="warning", path=down,
                                   message=f"{down} is fed by {up}, which holds personal data, and declares none; "
                                           "classify it or record why the data does not flow"))
        return out

    def check_knowledge(self) -> list[Finding]:
        """KNOWLEDGE's cross-object rules over this document and its attachments."""
        idx = K.KnowledgeIndex(self.doc, *self.attachments)
        out = []
        for root in self._roots():
            if hasattr(root, "stewardship_annotations"):
                out += [Finding(rule=f.rule, severity=str(getattr(f.severity, "value", f.severity)), message=f.message)
                        for f in K.knowledge_finding_records(idx, root)]
        return out

    def check_all(self) -> list[Finding]:
        """Every cross-layer check: ``check_project``, ``check_engineering``
        and ``check_knowledge``."""
        return [*self.check_project(), *self.check_engineering(), *self.check_knowledge()]

    # -- stable: the one lineage graph (decision 3) ------------------------------
    def lineage_graph(self) -> tuple[tuple[str, str, str], ...]:
        """(upstream path, downstream path, via) for every lineage edge: the
        declared project graph (``engineering.table_lineage``) and stored
        LineageEdges, both ends resolved exactly in their own scope and mapped
        to canonical identity (an asset stands for the relation it produces).
        External upstreams stay ``<system>:<object>``. Fan-out in ranking is
        counted on this graph."""
        if "lineage" in self._cache:
            return self._cache["lineage"]
        from .engineering import table_lineage
        edges: list[tuple[str, str, str]] = []
        for dp in self.doc.data_projects:
            for up, down, via in table_lineage(dp):
                edges.append((self._node(up, dp.name), self._node(down, dp.name), via))
        for node, scope, _root in self._holders:
            if type(node).__name__ == "LineageEdge":
                edges.append((self._node(node.source.ref, scope), self._node(node.target.ref, scope), "lineage_edge"))
        for e in self._entries:                  # copies and semantic models (KNOWLEDGE ask 3: one graph)
            obj = e.obj
            if _is_derived(obj) and obj.derived_from is not None and obj.materialized_as is not None:
                src = self._safe_scoped(obj.derived_from.ref, e.path)
                mat = self._safe_scoped(obj.materialized_as.ref, e.path, "Relation")
                if src is not None and mat is not None and id(src) in self._by_obj and id(mat) in self._by_obj:
                    edges.append((self._identity(self._by_obj[id(src)]).path, self._by_obj[id(mat)].path, "copy"))
            elif isinstance(obj, SemanticModel) and getattr(obj.source, "relation", None) is not None:
                rel = self._safe_scoped(getattr(obj.source.relation, "ref", obj.source.relation), e.path, "Relation")
                if rel is not None and id(rel) in self._by_obj:
                    edges.append((self._identity(self._by_obj[id(rel)]).path, e.path, "semantic_model"))
        out = tuple(e for e in dict.fromkeys(edges) if e[0] != e[1])
        self._cache["lineage"] = out
        return out

    def _node(self, ref: str, scope: str) -> str:
        obj = self._safe_scoped(ref, scope)
        e = self._by_obj.get(id(obj)) if obj is not None else None
        return self._identity(e).path if e is not None else ref

    def _identity(self, e: _Entry) -> _Entry:
        """Decision 1: an asset stands for the relation it produces."""
        rel = getattr(e.obj, "produces", None)
        if rel is not None:
            target = self._safe_scoped(rel, e.path, "Relation")
            if target is None:
                target = self._safe_obj(self.resolver(), rel, "Relation")
            if target is not None and id(target) in self._by_obj:
                return self._by_obj[id(target)]
        return e

    # -- stable: concept resolution (decision 7) ---------------------------------
    def resolve_concept(self, concept: str, *, grain: str | None = None, entities: tuple[str, ...] = (),
                        principal: str | None = None, routing: str | None = None, ranking: str | None = None,
                        now: datetime | None = None, asked_grain: Any = None,
                        attributes: Mapping[str, Any] | None = None) -> Resolution:
        """Which object means ``concept``, for this user? ONE implementation
        (decision 3/7): ``knowledge.resolve_in_catalog`` reads disambiguation
        rules, glossary terms and stewardship first, then curated references,
        ranked lineage (grain, layer, trust, the one lineage graph) and raw
        search (hints only); with ``principal`` it applies the access
        policies to the answer (decision 8). This method only converts the
        result to the stable DTO. ``routing``/``ranking`` are policy names
        (policy objects on the unstable tier); the asked grain is ``grain``
        (a time unit or custom grain) and ``entities``, or ``asked_grain``
        (a GrainSpec, unstable)."""
        policy = self._named(routing, "routing_policies") if isinstance(routing, str) else routing
        rank = self._named(ranking, "ranking_policies") if isinstance(ranking, str) else ranking
        if asked_grain is None and (grain or entities):
            asked_grain = K.GrainSpec(entities=tuple(entities),
                                      time_grain=Grain.model_validate(grain) if grain else None)
        res = K.resolve_in_catalog(self, concept, asked_grain=asked_grain, principal=principal,
                                   attributes=attributes, routing=policy, ranking=rank, now=now)
        tried: list[str] = []
        for t in res.trace:
            name = _METHOD_TIER.get(t.method.value, t.method.value)
            if t.outcome != "skipped" and name not in tried:
                tried.append(name)
        gov = res.governed
        tier = None
        if gov is not None and (gov.answer is not None or gov.clarify):
            tier = "semantic_layer"
        elif res.hit is not None:
            tier = _METHOD_TIER.get(res.hit.method.value, res.hit.method.value)
        cands = self._concept_candidates(res)
        if tier is None:
            return Resolution(concept=concept, tier=None, candidates=cands, tried=tuple(tried))
        answer = res.answer
        extra: dict[str, Any] = {}
        if answer is not None:
            obj = self._safe(answer)
            st = getattr(self._effective(obj), "stewardship", None) if obj is not None else None
            if st is not None:
                who = st.owner or st.owning_team
                extra["owner"] = who.ref if who is not None else None
            if obj is not None and hasattr(obj, "stewardship"):
                status = K.view_of(self).book.status(obj)
                extra["lifecycle"] = getattr(status, "value", status)
        acc = res.access
        if acc is not None:
            extra.update(disclosure=getattr(acc.disclosure, "value", acc.disclosure), denied=not acc.allowed,
                         row_filters=tuple(f.sql or "FALSE" for f in acc.row_filters),
                         masks=tuple(sorted({m.policy for m in acc.masks})))
            if not acc.allowed:
                answer = None
        clarify = tuple(f"{o.alias}: {o.when}" if o.when else o.alias for o in (res.clarify or ()))
        via = None
        if gov is not None:
            via = gov.rule or gov.term
        return Resolution(concept=concept, tier=tier, candidates=cands, tried=tuple(tried), answer=answer,
                          clarify=clarify, statement=res.statement, via_rule=via, **extra)

    def _copy_paths(self) -> set[str]:
        """Paths of derived artifacts, the relations and assets that store or
        build them, and the aggregate-table roles that point at them."""
        if "copies" not in self._cache:
            out: set[str] = set()
            for e in self._entries:
                if type(e.obj).__name__ == "AggregateTable":
                    out.add(e.path)               # the thin role that plays a copy's relation
                if _is_derived(e.obj):
                    out.add(e.path)
                    for r in (e.obj.materialized_as, e.obj.built_by):
                        p = self._ref_path_or_none(r, e.path) if r is not None else None
                        if p:
                            out.add(p)
            self._cache["copies"] = out
        return self._cache["copies"]

    def _concept_candidates(self, res: Any) -> tuple[Candidate, ...]:
        """KNOWLEDGE's hit as stable Candidate rows: the governed meanings
        first, then the ranked (or found) objects. Raw-search rows are hints
        (score 0)."""
        out: dict[str, Candidate] = {}
        gov = res.governed
        if gov is not None:
            for o in gov.clarify:
                if o.target and o.target not in out:
                    obj = self._safe(o.target)
                    out[o.target] = Candidate(path=o.target, category=_category(obj), score=1.0,
                                              reasons=(f"meaning {o.alias!r}" + (f" of {gov.rule}" if gov.rule else ""),))
            if gov.answer and gov.answer not in out:
                label = gov.rule or gov.term
                out[gov.answer] = Candidate(path=gov.answer, category=_category(self._safe(gov.answer)), score=1.0,
                                            reasons=(f"{gov.via}: {label}" if label else str(gov.via),))
        hit = res.hit
        copies = self._copy_paths()
        if hit is not None:
            raw = hit.method.value == "raw_search"
            ranked = {c.ref: c for c in hit.candidates}
            for p in list(hit.objects) + [c.ref for c in hit.candidates if c.ref not in hit.objects]:
                if p in out:
                    continue
                rc = ranked.get(p)
                layer = None
                obj = self._safe(p)
                if obj is None and not raw:
                    continue                      # a governed meaning with no bound object (a bare term)
                if any(p == c or p.startswith(c + ".") for c in copies):
                    continue                      # a derived copy is never offered, not even as a hint (decision 2)
                if obj is not None and plays(obj, "Relation"):
                    lk = self.relation_layer(obj)
                    layer = getattr(lk, "value", lk)
                gm = getattr(getattr(rc, "grain", None), "value", getattr(rc, "grain", None)) if rc else None
                out[p] = Candidate(path=p, category=_category(obj), score=0.0 if raw else (rc.score if rc else 1.0),
                                   grain_match=gm, layer=layer, signals=tuple(rc.components) if rc else (),
                                   reasons=(("text match: a hint only",) if raw else tuple(rc.reasons) if rc else ()))
        return tuple(out.values())

    def _named(self, name: str, collection: str) -> Any:
        hits = [p for p in self._all(collection) if name in (p.name, getattr(p, "id", None))]
        if len(hits) != 1:
            raise LookupError(f"{collection}: {name!r} matches {len(hits)}")
        return hits[0]

    def _matches(self, obj: Any, concept: str) -> bool:
        words = [getattr(obj, "name", ""), getattr(obj, "label", None) or ""] + list(getattr(obj, "synonyms", ()))
        want = _variants(concept)
        return any(_variants(w) & want for w in words if w)

def _inline_aggregates(expr: Any) -> Iterator[Any]:
    stack = [expr]
    while stack:
        n = stack.pop()
        if isinstance(n, AggregateCall):
            yield n
            continue
        stack.extend(c for _f, c in iter_children(n))


def _linear(expr: Any) -> bool:
    """True for a formula that is a linear combination of its inputs: + and -
    over inputs, and constants only as a multiplier or divisor (M3-07:
    ``sales + 100`` adds 100 per group, so it is NOT additive)."""
    if isinstance(expr, AliasRef):
        return True
    if not isinstance(expr, Operator):
        return False
    ops = expr.operands
    if expr.op in (OperatorOp.add, OperatorOp.sub, OperatorOp.neg, OperatorOp.pos):
        return all(_linear(o) for o in ops)
    if expr.op == OperatorOp.mul and len(ops) == 2:
        consts = [isinstance(o, Literal_) for o in ops]
        return sum(consts) == 1 and all(c or _linear(o) for c, o in zip(consts, ops))
    if expr.op == OperatorOp.div and len(ops) == 2:
        return _linear(ops[0]) and isinstance(ops[1], Literal_)
    return False


def _predicate_text(expr: Any) -> str:
    try:
        text = G.render_predicate(expr)
    except Exception:   # an expression the renderer does not cover: compare structurally
        text = None
    return " ".join(text.split()) if text else expr.model_dump_json()


def _gtext(g: Grain | None) -> str:
    if g is None:
        return "no grain"
    return g.unit.value if g.unit is not None else g.custom.ref


def _column_name(expr: Any, cat: Catalog, scope: str) -> str | None:
    """The fact column a measure's value reads, when it reads exactly one."""
    if type(expr).__name__ == "ColumnRef":
        path = tuple(getattr(expr, "path", ()) or ())
        return path[-1] if path else getattr(expr, "name", None)
    if isinstance(expr, SemanticRef):
        f = cat._safe_scoped(expr.target, scope)
        if f is not None and getattr(f, "expression", None) is not None:
            return _column_name(f.expression, cat, scope)
        return getattr(f, "name", None)
    return None


class _Unstable:
    """UNSTABLE tier: model objects. No compatibility promise across MAJOR model versions."""

    def __init__(self, cat: Catalog):
        self._cat = cat

    def resolve(self, ref: Ref | str, role: str | None = None, scope: str | None = None) -> Any:
        return self._cat.resolve(ref, role, scope)

    def resolver(self) -> Callable[[Any, str], Any]:
        return self._cat.resolver()

    def path_of(self, obj: Any) -> str:
        return self._cat.path_of(obj)

    def aggregate_functions(self) -> dict[str, AggregateFunction]:
        fns = dict(BUILTIN_AGGREGATES)
        for p in self._cat.doc.projects:
            for f in p.aggregate_functions:
                fns[f.name] = f
        return fns

    def additivity(self, measure: str | BaseMeasure | DerivedMeasure) -> Additivity:
        obj = self._cat.resolve(measure, role="Measure") if isinstance(measure, str) else measure
        return self._cat._additivity(obj)[0]

    def objects(self) -> Iterator[tuple[str, Any]]:
        for e in self._cat._entries:
            yield e.path, e.obj

    def holders(self) -> Iterator[tuple[str, Any]]:
        """Every model node, named or not, with its scope path."""
        for node, scope, _root in self._cat._holders:
            yield scope, node

    def unresolved(self) -> Iterator[tuple[str, Any, str, Ref, str]]:
        """(scope, holder, field, ref, role) for every link that does not resolve."""
        for node, scope, fname, r, role, _e in self._cat._unresolved():
            yield scope, node, fname, r, role
