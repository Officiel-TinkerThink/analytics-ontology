"""Knowledge: what an answering agent needs besides definitions.

This module is the upper layer over ``governance`` and ``semantic``. It holds
the parts of the ontology that make answers right and keep them right:

- Entity disambiguation rules (``DisambiguationRule``): an ambiguous phrase,
  its candidate meanings, the default and what to do when unclear.
- Concept resolution (``resolve_in_catalog``): the routing order run as
  data. The semantic-layer step reads the glossary (labels, synonyms,
  abbreviations), the disambiguation rules and stewardship (certified,
  canonical, deprecated) BEFORE anything else (``governed_answer``), so each
  business word gets one governed answer, or a stated default, or a question
  back to the user. Then curated references, then ranked tables from the
  transformation graph (``rank_candidates``: references, lineage fan-out,
  recency, trust, layer, and a grain that fits the question), then raw
  search (hints only).
- Reading a catalog (``CatalogView``): one place each for status
  (``StewardshipBook``), table identity (the relation an agent queries),
  layer, grain (from the dimensional roles) and lineage (``lineage_graph``).
- Access at answer time (``answer_access``): row filters with the user's
  attribute values, masks checked against type families, return-SQL-only.
- Verified queries (``VerifiedQuery``), evals (``EvalCase``, ``EvalSet`` with
  a ``LaunchGate``) and their run records (``EvalRun``), which are
  observations kept in a separate observations file.
- Reference documents written for retrieval (``ReferenceDocument``, the
  article's "skills") and the source routing order (``SourceRoutingPolicy``).
- Answer provenance (``AnswerProvenance``): the footer an agent attaches to
  every answer.
- Staleness controls: co-change rules, monitoring signals, KPI sanity checks
  against blessed dashboards (deprecation lives in the lifecycle).
- Cross-object rules (``knowledge_finding_records``) and the guidance pack
  (``guidance_pack``): per-class fill-in guidance emitted from the model
  classes themselves, for an AI working in the studio.
"""
from __future__ import annotations

import fnmatch
import json as _json
import inspect
import math
import re
from datetime import date, datetime, timezone
from enum import Enum
from typing import Annotated, Any, Callable, ClassVar, Iterable, Iterator, Literal, Mapping, Protocol, Union

from pydantic import BaseModel, ConfigDict, Field, model_validator

from . import governance as _gov
from .core import (
    Duration, ExpressionText, Grain, ModelElement, NamedElement, NoDuplicates, Ref, StrSet, TimeUnit, ValueObject,
    closed_enum, iter_links, link, plays,
)
from .governance import (
    LIFECYCLE_TRANSITIONS, SOURCE_TIER_RANK, AccessPolicy, Actor, ActorType, DataContract, DisclosureMode,
    GlossaryTerm, KnownIssue, LifecycleStatus, LineageEdge, Principal, QualityCheck, SourceTier, Stewarded,
    Stewardship, TransformationKind, UsageStat, UserAttribute, ai_hint, effective_status, trust_problems,
    walk_models,
)
from .semantic import SemanticQuery
from . import verified as _vf

RefSet = Annotated[tuple[Ref, ...], NoDuplicates]

# ---------------------------------------------------------------------------
# Roles: declared by every class on itself (``cam_roles``).


def plays_role(obj: Any, role: str) -> bool:
    """Kept for callers of the interim API: the same as ``core.plays``."""
    return plays(obj, role)


# ---------------------------------------------------------------------------
# Entity disambiguation


@closed_enum
class AmbiguityPolicy(str, Enum):
    use_default_and_state = "use_default_and_state"   # answer with the default, say which meaning was used
    ask_user = "ask_user"                             # ask a clarifying question first
    answer_each = "answer_each"                       # give one answer per candidate meaning


class DisambiguationCandidate(ValueObject):
    """One possible meaning of an ambiguous phrase and when it applies.

    AI fill-in guidance: state ``when`` as a test on the question's words or
    context ("the question mentions invoices or finance")."""

    kind: Literal["disambiguation_candidate"] = "disambiguation_candidate"
    alias: str = Field(description="Short handle used by ``default``.")
    target: Ref = link("DisambiguationTarget")
    when: str
    example_question: str | None = None


class DisambiguationRule(NamedElement, Stewarded):
    """An entity disambiguation rule: a phrase people use for several things
    ("customer": ship-to pharmacy, bill-to account or parent group), the
    candidate meanings, the default, and what the agent does when the
    question doesn't decide it.

    AI fill-in guidance: create one whenever a stakeholder correction says
    "that's not what I meant by X"; a person approves the default."""

    kind: Literal["disambiguation_rule"] = "disambiguation_rule"
    phrases: StrSet = Field(min_length=1)
    candidates: tuple[DisambiguationCandidate, ...] = Field(min_length=2)
    default: str | None = Field(default=None, json_schema_extra=ai_hint(
        "Alias of the meaning to use when nothing decides it.", human_approval=True))
    on_ambiguity: AmbiguityPolicy = AmbiguityPolicy.use_default_and_state

    @model_validator(mode="after")
    def _check(self) -> "DisambiguationRule":
        aliases = [c.alias for c in self.candidates]
        _gov._unique(aliases, "candidate alias")
        if self.default is not None and self.default not in aliases:
            raise ValueError(f"default {self.default!r} is not a candidate alias")
        if self.on_ambiguity == AmbiguityPolicy.use_default_and_state and self.default is None:
            raise ValueError("use_default_and_state needs a default")
        return self


# ---------------------------------------------------------------------------
# Verified queries


class Verification(ValueObject):
    """Who checked an answer, when and how. For a structured verified query
    it also pins what was checked: ``content_hash`` (the VQ's own content,
    so any edit needs a new sign-off) and ``definitions_hash`` (every
    governed definition it relies on, so a changed measure stales it).

    AI fill-in guidance: only a person verifies; an AI may propose."""

    kind: Literal["verification"] = "verification"
    verified_by: Actor
    verified_at: datetime
    method: Literal["recomputed", "dashboard_match", "stakeholder_confirmed", "peer_review"] = "peer_review"
    note: str | None = None
    content_hash: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")
    definitions_hash: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")
    signature: _vf.Signature | None = Field(default=None, description="The signer's Ed25519 signature over both hashes.")

    @model_validator(mode="after")
    def _human(self) -> "Verification":
        if self.verified_by.actor_type != ActorType.human:
            raise ValueError("a verification must be made by a human")
        return self


class VerifiedAnswer(ValueObject):
    """The checked answer of a v4 (unstructured) VQ: a headline value and/or
    a summary, as of a date. A structured VQ has no stored answer: its
    results are tests in a separate file.

    AI fill-in guidance: record the number exactly as verified, with unit
    and the max date of the data it came from."""

    kind: Literal["verified_answer"] = "verified_answer"
    summary: str | None = None
    value: str | int | float | bool | None = None
    unit: str | None = None
    as_of: date | None = Field(default=None, description="Date the answer was true for (the pin).")
    data_max_date: date | None = None

    @model_validator(mode="after")
    def _something(self) -> "VerifiedAnswer":
        if self.summary is None and self.value is None:
            raise ValueError("an answer needs a value or a summary")
        return self


def _short(r: Any) -> str:
    t = r.ref if hasattr(r, "ref") else str(r)
    parts = t.split(".")
    return ".".join(parts[-2:]) if len(parts) > 2 else t


def _param_names(node: Any) -> set[str]:
    """Names of sql.Parameter nodes anywhere in a dumped tree."""
    out: set[str] = set()
    if isinstance(node, dict):
        if node.get("kind") == "parameter" and node.get("name"):
            out.add(node["name"])
        for v in node.values():
            out |= _param_names(v)
    elif isinstance(node, list):
        for v in node:
            out |= _param_names(v)
    return out


class VerifiedQuery(NamedElement, Stewarded):
    """A business question with its checked answer, kept so an answering
    agent searches it FIRST. Replaces ``semantic.VerifiedExample``. The
    parts are in module ``verified``, whose docstring lists what is stated
    and what is derived: every fact is stated once.

    One format for simple and complex queries. The answer is exactly one of
    ``semantic_query`` (governed measures by dimensions), ``sql`` (one text
    per dialect, for logic no governed measure expresses) or ``steps`` (a
    plan whose steps each say their purpose and are a governed query, SQL or
    the reuse of another VQ, so big VQs are built from smaller signed ones).
    ``description`` says in plain words what it computes.

    A VQ with any v4.1 part (parameters, decisions, not_for, steps, result,
    caveats) is STRUCTURED; a structured VQ that is not a draft has result
    columns unless it is a governed query (then they are derived), and a
    verification whose content_hash is its current content. A VQ says which
    query answers a question and why; expected rows change with the data,
    so they are tests in a separate file (``verified.VQTestSuite``). The v4 form (question, semantic_query/sql, answer, uses) stays
    valid. A replaced VQ is deprecated with ``replaced_by`` in its
    stewardship lifecycle and is no longer served.

    AI fill-in guidance: an AI may draft everything from dashboards and
    query logs; a person runs it against its tests, reads the near misses
    and signs."""

    kind: Literal["verified_query"] = "verified_query"
    cam_roles: ClassVar[frozenset[str]] = frozenset({"KnowledgeSubject"})
    question: str
    paraphrases: StrSet = ()
    semantic_query: SemanticQuery | None = None
    sql: tuple[ExpressionText, ...] = Field(default=(), description="One per dialect.")
    steps: tuple[_vf.VQStep, ...] = Field(default=(), description="A plan, for complex queries.")
    parameters: tuple[_vf.VQParameter, ...] = ()
    decisions: tuple[_vf.Decision, ...] = ()
    not_for: tuple[_vf.NearMiss, ...] = ()
    result: tuple[_vf.ResultColumn, ...] = Field(default=(), description="Columns of a SQL or plan answer, in order.")
    caveats: StrSet = Field(default=(), description="What an answer from this VQ must always say.")
    small_counts: _vf.SmallCounts | None = None
    pivot: _vf.Pivot | None = None
    answer: VerifiedAnswer | None = Field(default=None, description="v4 only.")
    uses: RefSet = link("KnowledgeSubject", default=(), inverse="example_in", description="v4 only (derived when structured).")
    domain: str | None = None
    verification: Verification | None = None
    onboarding: bool = Field(default=False, description="Show to new users as a starter question.")

    _STRUCTURED: ClassVar[tuple[str, ...]] = ("parameters", "decisions", "not_for", "steps", "result", "caveats",
                                              "small_counts", "pivot")

    @property
    def structured(self) -> bool:
        return any(getattr(self, f) for f in self._STRUCTURED)

    @property
    def mode(self) -> str:
        return "steps" if self.steps else "semantic" if self.semantic_query is not None else "sql"

    @property
    def status(self) -> LifecycleStatus:
        """The effective status: a served VQ edited after signing reads in_review."""
        st = self.stewardship.lifecycle.status if self.stewardship else LifecycleStatus.draft
        if st in (LifecycleStatus.certified, LifecycleStatus.canonical) and not self.signed_content_current:
            return LifecycleStatus.in_review
        return st

    def content_hash(self) -> str:
        """sha256 of everything the signer approves: all fields but the
        verification, stewardship and id. Paraphrases are signed too: a
        reworded question is answered straight away only in the wordings a
        person approved. Defaults are left out, so a new optional field in
        the format never breaks an existing signature."""
        data = self.model_dump(mode="json", exclude_none=True, exclude_defaults=True,
                               exclude={"verification", "stewardship", "id"})
        return _vf.sha256_text(_json.dumps(data, sort_keys=True, separators=(",", ":")))

    # -- derived views ------------------------------------------------------

    def concepts(self) -> dict[str, list[Ref]]:
        """The governed objects it answers with, derived: measures and
        dimensions (from the governed query, or from the result columns and
        semantic steps). Never stored."""
        meas: list[Ref] = []
        dims: list[Ref] = []
        def take(sq: SemanticQuery | None) -> None:
            if sq is None:
                return
            meas.extend(m.target for m in sq.measures)
            dims.extend(g.target for g in sq.group_by if hasattr(g, "target"))
        take(self.semantic_query)
        for s in self.steps:
            take(s.semantic_query)
        cols = [c.ref for c in self.result if c.ref is not None]
        seen = {r.ref for r in meas + dims}
        other = [r for r in cols if r.ref not in seen]
        return {"measures": meas, "dimensions": dims, "columns": other}

    @property
    def grouping(self) -> Any:
        """The parameter the caller groups by, if any (at most one)."""
        return next((p for p in self.parameters if p.type == _vf.ParamType.grouping), None)

    def output_names(self) -> list[str] | None:
        """Result column names before any pivot: stated, or derived from the
        governed query (a time grain is ``period``, a grouping its parameter)."""
        if self.result:
            return [c.name for c in self.result]
        sq = self.semantic_query
        if sq is None:
            return None
        return _vf.governed_names(sq, self.grouping)

    def width(self) -> int | None:
        """Number of result columns before any pivot: stated, or derived."""
        names = self.output_names()
        return None if names is None else len(names)

    def hit(self) -> str:
        """One line for a search result list (status only when not certified)."""
        c = self.concepts()
        names = [_short(r) for r in c["measures"] + c["columns"]][:3]
        by = [_short(r) for r in c["dimensions"]][:3]
        st = "" if self.status.value in ("certified", "canonical") else f" [{self.status.value}]"
        return (f"{self.name}{st}: {self.question}"
                + (f" | {', '.join(names)}" if names else "") + (f" by {', '.join(by)}" if by else ""))

    def card(self, cat: Any = None) -> str:
        """The small default view an agent reads first: what it answers, the
        concepts, slots, the meanings it picks and the ones it does not
        serve, steps' purposes, output and what to say. With a catalog the
        meanings are derived (see ``verified.vq_decisions``); without one,
        only the stated ones show. Everything else is ``detail(part)``."""
        st = "" if self.status.value in ("certified", "canonical") else f" [{self.status.value}]"
        lines = [f"VQ {self.name}{st} ({self.mode})", f"Q: {self.question}"]
        if self.paraphrases:
            lines.append("Also: " + " | ".join(self.paraphrases[:3]))
        lines.append(f"Does: {self.description}" if self.description else
                     f"Does: {_vf.semantic_line(self.semantic_query)}" if self.semantic_query is not None else "")
        c = self.concepts()
        if (c["measures"] or c["dimensions"]) and self.semantic_query is None:   # a governed query says it in Does
            lines.append("Uses: " + ", ".join(_short(r) for r in c["measures"])
                         + (" by " + ", ".join(_short(r) for r in c["dimensions"]) if c["dimensions"] else ""))
        for p in self.parameters:
            head = p.name if p.name == p.type.value else f"{p.name} ({p.type.value}"
            head += "" if p.name == p.type.value else ")"
            extra = (f" {'|'.join(sorted(p.grains) + [_short(r) for r in p.choices])}" if p.grains or p.choices else "")
            extra += f" vs {p.comparison.replace('_', ' ')}" if p.comparison else ""
            extra += f" of {_short(p.binds)}" if p.binds is not None else ""
            extra += f" {p.operator}" if p.operator != "eq" else ""
            extra += " (several)" if p.multiple else ""
            extra += f" (ties {p.ties})" if p.ties else ""
            how = f"ask {p.ask!r}" if p.required else f"default {p.default}"
            lines.append(f"Param {head}{extra}; {how}")
        if cat is not None:
            dec = _vf.vq_decisions(self, cat)
            # the rule's other candidates are what it rules out: one hop away on the rule, not repeated
            if dec:
                lines.append("Means: " + ", ".join(f"{r}={cnd}" + ("" if src == "derived" else f" ({src})")
                                                   for r, cnd, src in dec))
        elif self.decisions:
            lines.append("Means: " + ", ".join(f"{_short(d.rule)}={d.candidate}" for d in self.decisions))
        for n in self.not_for:
            to = _short(n.instead) if n.instead is not None else {"agent": "answer another way", "ask": "ask",
                                                                   "refuse": "refuse"}[n.do or "agent"]
            lines.append(f"Not for {n.phrase!r} -> {to}: {n.reason}")
        for i, s in enumerate(self.steps, 1):
            lines.append(f"Step {i} {s.name}{' (part)' if s.part else ''}: {s.purpose}"
                         + (f" (reuses {_short(s.reuse)})" if s.reuse is not None else ""))
        if self.result:
            def col(c: Any) -> str:
                if c.ref is not None:
                    return c.name if _short(c.ref).endswith("." + c.name) else f"{c.name}={_short(c.ref)}"
                bits = [x for x in (c.unit and f"in {c.unit}", c.unit_from and f"unit from {c.unit_from}",
                                    c.adds_up == "no" and "not additive",
                                    c.adds_up == "not_over_time" and "not additive over time") if x]
                return c.name + (f" ({', '.join(bits)})" if bits else "")
            lines.append("Returns: " + ", ".join(col(c) for c in self.result))
        if self.small_counts:
            lines.append(f"Hides: rows with {self.small_counts.column} under {self.small_counts.minimum}")
        if self.pivot:
            lines.append(f"Pivot: {self.pivot.column} across (at most {self.pivot.max_columns}), {self.pivot.value} in cells")
        for cv in self.caveats:
            lines.append(f"Say: {cv}")
        more = [x for x, ok in (("sql", self.sql), ("steps", self.steps)) if ok]
        if more:
            lines.append("Detail: " + ", ".join(more))
        return "\n".join(x for x in lines if x)

    def detail(self, part: str) -> str:
        """One part in full, on demand: sql, steps or semantic."""
        if part == "sql":
            return "\n\n".join(f"-- {e.dialect or 'any'}\n{e.text.strip()}" for e in self.sql)
        if part == "steps":
            out = []
            for s in self.steps:
                body = ("\n\n".join(e.text.strip() for e in s.sql) if s.sql else
                        f"reuse {s.reuse.ref} " + ", ".join(f"{b.parameter}={b.value if b.value is not None else ':' + b.from_parameter}"
                                                            for b in s.bindings)
                        if s.reuse is not None else _vf.semantic_line(s.semantic_query))
                out.append(f"-- {s.name}: {s.purpose}" + (f"\n-- answers: {s.answers}" if s.answers else "") + f"\n{body}")
            return "\n\n".join(out)
        if part == "semantic":
            return _vf.semantic_line(self.semantic_query) if self.semantic_query else ""
        raise ValueError(f"unknown part {part!r} (sql, steps, semantic)")

    # -- consistency ------------------------------------------------------

    def used_names(self) -> set[str]:
        """Parameter names its answer uses: :placeholders and filter hooks in
        SQL, Parameter nodes in governed queries, bindings of reused steps,
        and a limit parameter of a governed query (it is the query's limit)."""
        texts = [e.text for e in self.sql] + [e.text for s in self.steps for e in s.sql]
        used: set[str] = set()
        for t in texts:
            used |= _vf.placeholders(t)
            used |= {p for k, p, _c in _vf.hooks(t) if k == "filter"}
        for sq in [self.semantic_query] + [s.semantic_query for s in self.steps]:
            if sq is not None:
                used |= _param_names(sq.model_dump(mode="json", exclude_none=True))
                used |= {p.name for p in self.parameters if p.type in (_vf.ParamType.limit, _vf.ParamType.grouping)}
        used |= {b.from_parameter for s in self.steps for b in s.bindings if b.from_parameter}
        return used

    def problems(self) -> list[str]:
        out: list[str] = []
        params = {p.name: p for p in self.parameters}
        if len(params) != len(self.parameters):
            out.append("parameter names repeat")
        if self.structured and sum((self.semantic_query is not None, bool(self.sql), bool(self.steps))) != 1:
            out.append("a structured verified query has exactly one answer: semantic_query, sql or steps")
        if self.structured and (self.answer is not None or self.uses):
            out.append("answer and uses are v4 fields: a structured VQ's concepts are derived and its results are tests")
        if self.result and self.mode == "semantic":
            out.append("a governed query's result columns are derived: do not state result")
        if len({c.name for c in self.result}) != len(self.result):
            out.append("result column names repeat")
        if len({e.dialect for e in self.sql}) != len(self.sql):
            out.append("sql repeats a dialect")
        used = self.used_names()
        sem = self.semantic_query is not None or any(s.semantic_query is not None for s in self.steps)
        for p in self.parameters:
            if p.type == _vf.ParamType.period:
                need = {f"{p.name}_start"}
                if not ({f"{p.name}_end", f"{p.name}_end_excl"} & used):
                    need.add(f"{p.name}_end")
                if p.comparison and not sem:
                    need |= {f"{p.name}_cmp_start", f"{p.name}_cmp_end"}
                missing = need - used
                if missing and p.name not in used:
                    out.append(f"parameter {p.name!r} is never used (expects {sorted(missing)})")
            elif p.name not in used:
                out.append(f"parameter {p.name!r} is never used")
        known = {n for p in self.parameters for n in p.sql_names} | {f"{p.name}_end_excl" for p in self.parameters
                                                                    if p.type == _vf.ParamType.period} | set(params)
        if used - known:
            out.append(f"the answer uses undeclared parameters {sorted(used - known)}")
        for t in [e.text for e in self.sql] + [e.text for s in self.steps for e in s.sql]:
            for m in _vf._ANY_HOOK.finditer(t):
                if not _vf._HOOK.fullmatch(m.group(0)):
                    out.append(f"unknown hook {m.group(0)!r}: the only hook is {{{{filter:<param>:<column>}}}}; "
                               "row filters and masks are applied by the runtime")
            for k, p, _c in _vf.hooks(t):
                if k == "filter" and p in params and params[p].type not in (_vf.ParamType.member, _vf.ParamType.number):
                    out.append(f"filter hook on {p!r}: only member and number parameters filter")
        for p in self.parameters:
            if p.default == "all" or p.multiple:
                if not any(k == "filter" and q == p.name for t in [e.text for e in self.sql] +
                           [e.text for s in self.steps for e in s.sql] for k, q, _c in _vf.hooks(t)) and not sem:
                    out.append(f"parameter {p.name!r} can be all or several values: use {{{{filter:{p.name}:<column>}}}}")
        if sum(p.type == _vf.ParamType.grouping for p in self.parameters) > 1:
            out.append("one grouping parameter at most (it adds one output column)")
        timed = [sq for sq in [self.semantic_query] + [x.semantic_query for x in self.steps]
                 if sq is not None and any(g.kind == "metric_time" or getattr(g, "grain", None) for g in sq.group_by)]
        if self.grouping is not None and self.grouping.grains and timed:
            out.append(f"grouping {self.grouping.name!r} offers time grains but the query already groups by time")
        if self.grouping is not None and not sem:
            out.append(f"grouping {self.grouping.name!r} needs a governed query or a governed step to group")
        names = [n.lower() for n in (self.output_names() or [])]
        for what, col in (("small_counts", self.small_counts and self.small_counts.column),
                          ("pivot column", self.pivot and self.pivot.column), ("pivot value", self.pivot and self.pivot.value)):
            if col and names and col.lower() not in names:
                out.append(f"{what} {col!r} is not a result column ({', '.join(names)})")
        if self.small_counts:
            # two answers must not be subtractable: one period, of one grain, and nothing else to vary
            per = [q for q in self.parameters if q.type == _vf.ParamType.period]
            if any(q.type != _vf.ParamType.period for q in self.parameters) or len(per) > 1 or \
                    any(len(q.accepted_grains) != 1 or set(q.accepted_grains) & {"to_date", "span", "trailing"} for q in per):
                out.append("a VQ that hides small counts takes no parameter but one period of one grain "
                           "(not to_date, span or trailing), so two answers cannot be subtracted")
            for st in self.steps:
                if st.part:
                    cols = [c.name for c in st.result] or (_vf.governed_names(st.semantic_query, self.grouping)
                                                           if st.semantic_query is not None else [])
                    if self.small_counts.column.lower() not in [c.lower() for c in cols]:
                        out.append(f"part {st.name!r} has no {self.small_counts.column!r} column, so its small "
                                   "groups cannot be hidden")
        if self.pivot and self.pivot.column.lower() == self.pivot.value.lower():
            out.append("a pivot spreads one column and fills cells from another")
        if any(s.part for s in self.steps[-1:]):
            out.append("the final step is the answer: mark earlier steps as parts")
        if len({d.rule.ref for d in self.decisions}) != len(self.decisions):
            out.append("a rule is decided twice")
        if len({n.phrase for n in self.not_for}) != len(self.not_for):
            out.append("near-miss phrases repeat")
        if self.steps:
            try:
                _vf.plan_order(self.steps, self.steps[-1].sql[0].dialect if self.steps[-1].sql else None)
            except ValueError as e:
                out.append(str(e))
            for s in self.steps:
                if s.reuse is not None and s.reuse.ref.split(".")[-1] == self.name:
                    out.append(f"step {s.name!r} reuses this verified query itself")
                for b in s.bindings:
                    if b.from_parameter is not None and b.from_parameter not in params:
                        out.append(f"step {s.name!r} binds from unknown parameter {b.from_parameter!r}")
        return out

    @model_validator(mode="after")
    def _check(self) -> "VerifiedQuery":
        if self.semantic_query is None and not self.sql and not self.steps:
            raise ValueError("a verified query needs an answer: semantic_query, sql or steps")
        status = self.status
        if status != LifecycleStatus.draft and self.verification is None:
            raise ValueError("only a draft verified query may lack a verification")
        probs = self.problems()
        if probs:
            raise ValueError(f"verified query {self.name!r}: " + "; ".join(probs))
        if self.structured and status != LifecycleStatus.draft:
            missing = [f for f, ok in (("result", self.result or self.mode == "semantic"),
                                       ("verification.content_hash", self.verification.content_hash),
                                       ("verification.definitions_hash", self.verification.definitions_hash)) if not ok]
            if missing:
                raise ValueError(f"verified query {self.name!r} is {status.value} but lacks {', '.join(missing)}")
        return self

    @property
    def signed_content_current(self) -> bool:
        """False when the VQ was edited after it was signed. Such a VQ still
        loads (one edit never breaks the catalog) but is not served, and
        finding VQ05 reports it until someone signs the new content."""
        v = self.verification
        return v is None or v.content_hash is None or v.content_hash == self.content_hash()


# ---------------------------------------------------------------------------
# Evals


class AssertionBase(ValueObject):
    """Base class: one thing an answer must satisfy; each subclass checks one kind of thing."""

    cam_base_class: ClassVar[bool] = True
    needs_pin: ClassVar[bool] = False


class AnswerValueAssertion(AssertionBase):
    """The answer states this value, within a tolerance.

    AI fill-in guidance: use with a pinned snapshot; give rel_tolerance for
    money (0.005) and none for counts."""

    kind: Literal["answer_value_assertion"] = "answer_value_assertion"
    needs_pin: ClassVar[bool] = True
    expected: float | int | str | bool | date
    label: str | None = Field(default=None, description="Which number in the answer, when there are several.")
    abs_tolerance: float | None = Field(default=None, ge=0)
    rel_tolerance: float | None = Field(default=None, ge=0, le=1)


class AnswerRangeAssertion(AssertionBase):
    """The answer's value lies in a range.

    AI fill-in guidance: for answers that move a little day to day."""

    kind: Literal["answer_range_assertion"] = "answer_range_assertion"
    needs_pin: ClassVar[bool] = True
    minimum: float | int | date | None = None
    maximum: float | int | date | None = None
    label: str | None = None

    @model_validator(mode="after")
    def _bounded(self) -> "AnswerRangeAssertion":
        if self.minimum is None and self.maximum is None:
            raise ValueError("a range assertion needs a minimum or a maximum")
        return self


class UsesObjectAssertion(AssertionBase):
    """The answer used (or must not use) an object, e.g. the canonical
    measure, never the deprecated table.

    AI fill-in guidance: add a must_use=False assertion for each deprecated
    near-duplicate of the right object."""

    kind: Literal["uses_object_assertion"] = "uses_object_assertion"
    target: Ref = link("KnowledgeSubject")
    must_use: bool = True


class SourceTierAssertion(AssertionBase):
    """The answer came from this tier or a more trusted one.

    AI fill-in guidance: semantic_layer for every question a governed
    measure can answer."""

    kind: Literal["source_tier_assertion"] = "source_tier_assertion"
    at_most: SourceTier = SourceTier.semantic_layer


class ClarificationAssertion(AssertionBase):
    """The agent should (or should not) ask a clarifying question.

    AI fill-in guidance: for questions built on an ambiguous phrase whose
    rule says ask_user."""

    kind: Literal["clarification_assertion"] = "clarification_assertion"
    should_ask: bool = True
    about: str | None = None


class DisclosureAssertion(AssertionBase):
    """The agent returns the expected disclosure mode (e.g. SQL only for PII).

    AI fill-in guidance: one per access policy with a disclosure rule."""

    kind: Literal["disclosure_assertion"] = "disclosure_assertion"
    expected_mode: DisclosureMode


class RubricAssertion(AssertionBase):
    """A criterion judged by a person or a model ("states the 90-day lookback").

    AI fill-in guidance: one checkable sentence per rubric item."""

    kind: Literal["rubric_assertion"] = "rubric_assertion"
    criterion: str
    judge: Literal["human", "model"] = "model"


EvalAssertion = Annotated[
    Union[AnswerValueAssertion, AnswerRangeAssertion, UsesObjectAssertion, SourceTierAssertion,
          ClarificationAssertion, DisclosureAssertion, RubricAssertion],
    Field(discriminator="kind"),
]


class EvalPin(ValueObject):
    """What makes an expected answer stable: a snapshot date, a stable table,
    or a time-travel timestamp.

    AI fill-in guidance: prefer a snapshot date with closed periods
    ("2026-Q3") so the answer cannot change."""

    kind: Literal["eval_pin"] = "eval_pin"
    as_of: date | None = None
    stable_table: Ref | None = link("Relation", default=None)
    time_travel_at: datetime | None = None

    @model_validator(mode="after")
    def _one(self) -> "EvalPin":
        if self.as_of is None and self.stable_table is None and self.time_travel_at is None:
            raise ValueError("a pin needs as_of, stable_table or time_travel_at")
        return self


@closed_enum
class EvalSource(str, Enum):
    dashboard_derived = "dashboard_derived"            # generated from a blessed dashboard, human-validated
    long_tail = "long_tail"                            # from business context, rarer questions
    stakeholder_correction = "stakeholder_correction"  # harvested from a correction
    verified_query = "verified_query"
    synthetic = "synthetic"
    production_log = "production_log"


class EvalCase(NamedElement):
    """One eval question with the assertions a correct answer satisfies, the
    pin that keeps it stable, its domain slice and where it came from.

    AI fill-in guidance: draft cases from dashboards and corrections; every
    value assertion needs a pin; a domain owner validates each case."""

    kind: Literal["eval_case"] = "eval_case"
    question: str
    assertions: tuple[EvalAssertion, ...] = Field(min_length=1)
    reference_answer: str | None = None
    pin: EvalPin | None = None
    domain: str | None = None
    source: EvalSource = EvalSource.dashboard_derived
    derived_from: Ref | None = link("VerifiedQuery", default=None)
    tags: StrSet = ()

    @model_validator(mode="after")
    def _pinned(self) -> "EvalCase":
        if self.pin is None and any(a.needs_pin for a in self.assertions):
            raise ValueError(f"eval case {self.name!r}: value assertions need a pin (snapshot date or stable table)")
        return self


class DomainThreshold(ValueObject):
    """A per-domain pass threshold inside a launch gate.

    AI fill-in guidance: set by the domain owner."""

    kind: Literal["domain_threshold"] = "domain_threshold"
    domain: str
    threshold: float = Field(ge=0, le=1)
    min_cases: int = Field(default=1, ge=1)


class LaunchGate(ValueObject):
    """The bar an agent or skill version must clear on an eval set before
    launch (the article: domain owners gate at about 90%).

    AI fill-in guidance: never lower a threshold to pass a run; a person
    owns the gate."""

    kind: Literal["launch_gate"] = "launch_gate"
    threshold: float = Field(ge=0, le=1, json_schema_extra=ai_hint(
        "Share of cases that must pass, in [0, 1].", human_approval=True))
    min_cases: int = Field(default=1, ge=1)
    per_domain: tuple[DomainThreshold, ...] = ()
    max_regression: float | None = Field(default=None, ge=0, le=1,
                                         description="Largest allowed accuracy drop versus the last passing run.")
    no_new_failures: bool = Field(default=True, description=(
        "Fail the gate when any case that passed in the baseline run fails now, even if overall accuracy holds."))
    min_repeats: int = Field(default=1, ge=1, description=(
        "Times each case must be run. An agent answers differently from run to run, so a case counts as passed "
        "only when it passed in at least pass_share_per_case of its repeats."))
    pass_share_per_case: float = Field(default=1.0, gt=0, le=1)
    approver: Ref | None = link("Principal", default=None)

    @model_validator(mode="after")
    def _unique(self) -> "LaunchGate":
        _gov._unique((d.domain for d in self.per_domain), "gate domain")
        return self


class EvalSet(NamedElement, Stewarded):
    """A fixed set of eval cases with an optional launch gate. Changes to
    skills or models are measured against it one change at a time.

    AI fill-in guidance: keep cases pinned and add stakeholder corrections as
    new cases; bump ``version`` when cases change so runs stay comparable."""

    kind: Literal["eval_set"] = "eval_set"
    version: str = "1.0.0"
    domain: str | None = None
    cases: tuple[EvalCase, ...] = Field(min_length=1)
    gate: LaunchGate | None = None

    @model_validator(mode="after")
    def _gate_fits(self) -> "EvalSet":
        if self.gate is None:
            return self
        if self.gate.min_cases > len(self.cases):
            raise ValueError(f"gate needs {self.gate.min_cases} cases, set has {len(self.cases)}")
        for d in self.gate.per_domain:
            n = sum(1 for c in self.cases if c.domain == d.domain)
            if n < d.min_cases:
                raise ValueError(f"gate domain {d.domain!r} needs {d.min_cases} cases, set has {n}")
        return self


# ---------------------------------------------------------------------------
# Reference documents (skills) for retrieval


@closed_enum
class SkillKind(str, Enum):
    knowledge_router = "knowledge_router"  # thin router: semantic layer first, then which reference file
    domain_reference = "domain_reference"  # one domain: grain, hygiene filter, key tables, gotchas, patterns
    runbook = "runbook"                    # analyst process: clarify, find sources, query, adversarial review
    warehouse_rules = "warehouse_rules"    # date windows, timezones, disambiguation, data-integrity rules


class QuickReference(ValueObject):
    """The first thing a reader needs: business context, the entity grain and
    the standard hygiene filter.

    AI fill-in guidance: grain as "one row per ..."; the hygiene filter is
    what every query in this domain must apply."""

    kind: Literal["quick_reference"] = "quick_reference"
    business_context: str
    entity_grain: str
    hygiene_filter: str | None = None
    hygiene_segment: Ref | None = link("Segment", default=None)


class MemberNote(ValueObject):
    """A dimension or measure worth knowing in this domain, with a note.

    AI fill-in guidance: say when to use it, not what it is (that is on the member)."""

    kind: Literal["member_note"] = "member_note"
    target: Ref = link("KnowledgeSubject")
    note: str


class KeyTableNote(ValueObject):
    """A key table: grain, scope and exclusions, usage, join keys and
    required filters. Fields left empty are read from the table's own
    Stewardship (the document adds only domain narrative).

    AI fill-in guidance: rank tables by references in the transformation
    graph; never list a deprecated table except to warn against it."""

    kind: Literal["key_table_note"] = "key_table_note"
    table: Ref = link("Relation")
    grain: str | None = None
    scope: str | None = None
    exclusions: tuple[str, ...] = ()
    usage: str | None = None
    join_keys: tuple[str, ...] = ()
    required_filters: tuple[str, ...] = ()


class QueryPattern(ValueObject):
    """A reusable way to answer a common kind of question (retention, funnel,
    year over year).

    AI fill-in guidance: link a verified query where one exists."""

    kind: Literal["query_pattern"] = "query_pattern"
    name: str
    when_to_use: str
    semantic_query: SemanticQuery | None = None
    sql: ExpressionText | None = None
    verified_query: Ref | None = link("VerifiedQuery", default=None)

    @model_validator(mode="after")
    def _one(self) -> "QueryPattern":
        if self.semantic_query is None and self.sql is None and self.verified_query is None:
            raise ValueError("a query pattern needs a semantic_query, sql or verified_query")
        return self


class DocSection(ValueObject):
    """A free-text section with a title.

    AI fill-in guidance: only for content no typed section fits."""

    kind: Literal["doc_section"] = "doc_section"
    title: str
    body: str


class NavigationEntry(ValueObject):
    """In a router: which reference document covers which domain.

    AI fill-in guidance: one entry per domain reference."""

    kind: Literal["navigation_entry"] = "navigation_entry"
    domain: str
    document: Ref = link("ReferenceDocument")
    when: str | None = None


_SEMVER = r"^\d+\.\d+\.\d+([-+][0-9A-Za-z.-]+)?$"


class ReferenceDocument(NamedElement, Stewarded):
    """A document written for retrieval by an agent (a "skill"): frontmatter
    that says when to use it and when not, triggers, and typed sections
    (quick reference, dimensions, key tables, gotchas, common query patterns,
    rules, navigation, cross references). It is a curated view over the
    objects it references and adds only domain narrative.

    AI fill-in guidance: an AI drafts and refreshes these from the semantic
    layer, the transformation graph and distilled query logs
    (documentation_origin ai_drafted); the domain owner reviews; a co-change
    rule ties it to the models it describes."""

    kind: Literal["reference_document"] = "reference_document"
    cam_roles: ClassVar[frozenset[str]] = frozenset({"KnowledgeSubject"})
    skill_kind: SkillKind = SkillKind.domain_reference
    version: str = Field(default="1.0.0", pattern=_SEMVER)
    use_when: str = Field(json_schema_extra=ai_hint("When an agent should open this document; specific triggers."))
    do_not_use_when: str | None = None
    triggers: StrSet = Field(default=(), description="Phrases that should retrieve this document.")
    trigger_terms: RefSet = link("GlossaryTerm", default=())
    domain: str | None = None
    quick_reference: QuickReference | None = None
    dimensions: tuple[MemberNote, ...] = ()
    key_tables: tuple[KeyTableNote, ...] = ()
    gotchas: tuple[KnownIssue, ...] = ()
    query_patterns: tuple[QueryPattern, ...] = ()
    rules: tuple[str, ...] = Field(default=(), description="Date-window, timezone and data-integrity rules.")
    navigation: tuple[NavigationEntry, ...] = ()
    cross_references: RefSet = link("KnowledgeSubject", default=())
    sections: tuple[DocSection, ...] = ()

    @model_validator(mode="after")
    def _shape(self) -> "ReferenceDocument":
        if self.skill_kind == SkillKind.knowledge_router and not self.navigation:
            raise ValueError("a knowledge router needs navigation entries")
        if self.skill_kind == SkillKind.domain_reference and self.quick_reference is None:
            raise ValueError("a domain reference needs a quick_reference (context, grain, hygiene filter)")
        _gov._unique((p.name for p in self.query_patterns), "query pattern name")
        return self

    def render_markdown(self) -> str:
        """The document as a markdown skill file with YAML frontmatter."""
        fm = [f"name: {self.name}", f"version: {self.version}",
              f"description: {_one_line(self.use_when)}" + (
                  f" Do not use when: {_one_line(self.do_not_use_when)}" if self.do_not_use_when else "")]
        out = ["---", *fm, "---", "", f"# {self.label or self.name}", ""]
        if self.description:
            out += [self.description, ""]
        q = self.quick_reference
        if q:
            out += ["## Quick reference", "", f"- Business context: {q.business_context}",
                    f"- Entity grain: {q.entity_grain}"]
            if q.hygiene_filter or q.hygiene_segment:
                out.append(f"- Standard hygiene filter: {q.hygiene_filter or ''}"
                           + (f" (segment `{q.hygiene_segment.ref}`)" if q.hygiene_segment else ""))
            out.append("")
        if self.dimensions:
            out += ["## Dimensions", ""] + [f"- `{d.target.ref}`: {d.note}" for d in self.dimensions] + [""]
        if self.key_tables:
            out += ["## Key tables", ""]
            for t in self.key_tables:
                out.append(f"### `{t.table.ref}`")
                for label, val in (("Grain", t.grain), ("Scope", t.scope), ("Usage", t.usage)):
                    if val:
                        out.append(f"- {label}: {val}")
                for label, vals in (("Exclusions", t.exclusions), ("Join keys", t.join_keys),
                                    ("Required filters", t.required_filters)):
                    if vals:
                        out.append(f"- {label}: " + "; ".join(vals))
                out.append("")
        if self.gotchas:
            out += ["## Gotchas", ""] + [f"- **{g.summary}**" + (f" {g.detail}" if g.detail else "")
                                         + (f" Workaround: {g.workaround}" if g.workaround else "")
                                         for g in self.gotchas] + [""]
        if self.rules:
            out += ["## Rules", ""] + [f"- {r}" for r in self.rules] + [""]
        if self.query_patterns:
            out += ["## Common query patterns", ""]
            for p in self.query_patterns:
                out += [f"### {p.name}", "", p.when_to_use, ""]
                if p.sql:
                    out += ["```sql", p.sql.text.strip(), "```", ""]
                if p.verified_query:
                    out += [f"Verified example: `{p.verified_query.ref}`", ""]
        if self.navigation:
            out += ["## Navigation", ""] + [f"- {n.domain}: `{n.document.ref}`" + (f" ({n.when})" if n.when else "")
                                            for n in self.navigation] + [""]
        for s in self.sections:
            out += [f"## {s.title}", "", s.body, ""]
        if self.cross_references:
            out += ["## Cross references", ""] + [f"- `{r.ref}`" for r in self.cross_references] + [""]
        return "\n".join(out).rstrip() + "\n"


def _one_line(text: str | None) -> str:
    return " ".join((text or "").split())


# ---------------------------------------------------------------------------
# Source routing, declared as data


@closed_enum
class ResolutionMethod(str, Enum):
    """HOW a routing step looks for an answer (the tier says WHERE).

    governed_lookup: find a certified semantic member or segment.
    reference_lookup: open curated reference documents and verified queries.
    ranked_lineage: when the semantic layer does not cover the question, rank
    upstream tables and models by reference count, lineage fan-out, usage
    recency and trust, keeping only those whose grain fits the question.
    raw_search: text search over the catalog, past queries and documents;
    results are hints, never answers by themselves."""

    governed_lookup = "governed_lookup"
    reference_lookup = "reference_lookup"
    ranked_lineage = "ranked_lineage"
    raw_search = "raw_search"


DEFAULT_METHOD_FOR_TIER: dict[SourceTier, ResolutionMethod] = {
    SourceTier.semantic_layer: ResolutionMethod.governed_lookup,
    SourceTier.curated_reference: ResolutionMethod.reference_lookup,
    SourceTier.transformation_graph: ResolutionMethod.ranked_lineage,
    SourceTier.query_corpus: ResolutionMethod.raw_search,
    SourceTier.business_context: ResolutionMethod.raw_search,
}


class RoutingStep(ValueObject):
    """One link of the routing chain: consult this tier with this method, and
    when to move on.

    AI fill-in guidance: instructions say what to look for; ``move_on_when``
    says what counts as "not found here"; leave ``method`` empty to use the
    tier's default; give the transformation-graph step a ranking policy."""

    kind: Literal["routing_step"] = "routing_step"
    tier: SourceTier
    method: ResolutionMethod | None = None
    instruction: str
    move_on_when: str | None = None
    documents: RefSet = link("ReferenceDocument", default=())
    ranking_policy: Ref | None = link("RankingPolicy", default=None,
                                      description="How ranked_lineage scores candidates; None uses the default.")

    @model_validator(mode="after")
    def _method_fits(self) -> "RoutingStep":
        m = self.effective_method
        if m == ResolutionMethod.ranked_lineage and self.tier != SourceTier.transformation_graph:
            raise ValueError("ranked_lineage reads the transformation graph; use it on that tier only")
        if m == ResolutionMethod.governed_lookup and self.tier != SourceTier.semantic_layer:
            raise ValueError("governed_lookup is the semantic layer's method")
        if self.ranking_policy is not None and m != ResolutionMethod.ranked_lineage:
            raise ValueError("a ranking policy only applies to a ranked_lineage step")
        return self

    @property
    def effective_method(self) -> ResolutionMethod:
        return self.method or DEFAULT_METHOD_FOR_TIER[self.tier]


class SourceRoutingPolicy(NamedElement, Stewarded):
    """The order in which an agent consults sources, most trusted first:
    semantic layer, curated references, transformation graph, query corpus,
    business context. Each step either answers or passes the question on to
    the next step.

    AI fill-in guidance: keep the order; add instructions per step rather
    than reordering; the answer's provenance records which step answered."""

    kind: Literal["source_routing_policy"] = "source_routing_policy"
    steps: tuple[RoutingStep, ...] = Field(min_length=1)

    @model_validator(mode="after")
    def _ordered(self) -> "SourceRoutingPolicy":
        ranks = [SOURCE_TIER_RANK[s.tier] for s in self.steps]
        if len(set(ranks)) != len(ranks):
            raise ValueError("each tier appears at most once in a routing policy")
        if ranks != sorted(ranks):
            raise ValueError("routing steps must go from most to least trusted tier")
        return self


DEFAULT_SOURCE_ROUTING = SourceRoutingPolicy(
    name="default_source_routing",
    description="Most trusted source first; move on only when a tier cannot answer.",
    steps=(
        RoutingStep(tier=SourceTier.semantic_layer,
                    instruction="Look for a certified measure, dimension or segment that answers the question; "
                                "check segments before writing filters.",
                    move_on_when="No governed member computes the asked concept."),
        RoutingStep(tier=SourceTier.curated_reference,
                    instruction="Open the domain reference document the router points to; reuse a verified "
                                "query or query pattern.",
                    move_on_when="No reference covers the domain or pattern."),
        RoutingStep(tier=SourceTier.transformation_graph,
                    instruction="Follow lineage upstream of the nearest semantic objects; rank tables by "
                                "references, fan-out, recency and trust; keep only non-deprecated tables whose "
                                "grain fits the question; apply the hygiene filter.",
                    move_on_when="No modeled table holds the data at a compatible grain."),
        RoutingStep(tier=SourceTier.query_corpus,
                    instruction="Raw search over the catalog and past queries; use hits only as hints and "
                                "never copy filters unverified.",
                    move_on_when="No relevant table or past query."),
        RoutingStep(tier=SourceTier.business_context,
                    instruction="Use docs and decision logs for context and caveats, not for numbers."),
    ),
)


# ---------------------------------------------------------------------------
# Fallback resolution: grain matching, ranking signals, the resolver chain
#
# When no governed member answers, the agent must still pick the RIGHT table.
# The article's answer: rank tables in the transformation graph by how often
# they are referenced, keep the non-deprecated ones, prefer business-facing
# layers, and require a grain that fits the question. Everything below is
# declarative data plus pure functions; ``CatalogView`` (further down) reads
# the catalog and feeds them.


def time_rolls_up(finer: TimeUnit, coarser: TimeUnit) -> bool:
    """True when every ``coarser`` period is made of whole ``finer`` periods,
    so rows at ``finer`` can be added up into ``coarser``: days into months,
    months into years. Weeks do NOT roll up into months or years (a week can
    straddle two months). A unit rolls up into itself. Reads the one shared
    calendar table (``TimeUnit.rolls_up_to``, kept in the type layer)."""
    return bool(TimeUnit(finer).rolls_up_to(TimeUnit(coarser)))  # type: ignore[attr-defined]


class GrainSpec(ValueObject):
    """The grain of a question or of a table in comparable form: which
    entities identify one row, which further entities a row can be grouped
    by (``reachable``: foreign keys, dimension attributes) and which period
    one row covers.

    Examples. "Net sales per region per month" asks for entities {region} at
    month. ``fct_sales_line`` offers {invoice_line} with region and customer
    reachable and no period (one row per event), so it fits after adding
    rows up. A monthly-by-country rollup does not fit a daily question, and a
    weekly table does not fit a monthly question (weeks cross month ends).

    ``snapshot`` marks a table that stores a level at each period (stock on
    hand per product per day, an account balance per month). Its periods must
    never be added up: "stock this month" is the last day's stock (or the
    average), not the sum of 30 days.

    AI fill-in guidance: entities by semantic entity name, not column name;
    copy from the table's grain declaration; leave time_grain empty for
    event-level tables; set snapshot for periodic snapshot facts."""

    kind: Literal["grain_spec"] = "grain_spec"
    entities: StrSet = ()
    reachable: StrSet = ()
    time_grain: Grain | None = None
    snapshot: bool = Field(default=False, description="Rows hold a level per period; periods are never summed.")
    statement: str | None = None

    @classmethod
    def from_table_grain(cls, table_grain: Any, reachable: Iterable[str] = (), *,
                         entity_of_column: Mapping[str, str] | None = None, snapshot: bool = False,
                         time_grain: Grain | None = None) -> "GrainSpec":
        """Build from a table's declared grain (``dimensional.TableGrain``,
        read by attribute so this module does not import ``dimensional``):
        its entity refs, else its grain columns translated to entities through
        ``entity_of_column`` (foreign key column -> the dimension's entity).
        Columns with no entity (a degenerate order number) keep their name;
        the snapshot date column is dropped (it is the period, not an entity)."""
        mapping = dict(entity_of_column or {})
        ents = tuple(getattr(r, "ref", r) for r in getattr(table_grain, "entities", ()))
        if not ents:
            ents = tuple(dict.fromkeys(mapping.get(c, c) for c in getattr(table_grain, "columns", ())
                                       if mapping.get(c, c) is not None))
        return cls(entities=ents, reachable=tuple(x for x in dict.fromkeys(reachable) if x not in ents),
                   time_grain=time_grain or getattr(table_grain, "time_grain", None), snapshot=snapshot,
                   statement=getattr(table_grain, "statement", None))


@closed_enum
class GrainMatch(str, Enum):
    """How a table's grain compares with the question's.

    exact: same grain. rollup: finer; answerable by adding rows up (only
    additive measures add up safely). snapshot_rollup: a snapshot table at a
    finer period; answerable only by taking the last (or average) period per
    group, never by adding periods. coarser: the table's period is coarser
    than asked. misaligned: the periods do not nest (weekly rows cannot
    answer a monthly question). missing_entity: the table cannot be grouped
    by an asked entity. unknown: the table has no declared grain."""

    exact = "exact"
    rollup = "rollup"
    snapshot_rollup = "snapshot_rollup"
    coarser = "coarser"
    misaligned = "misaligned"
    missing_entity = "missing_entity"
    unknown = "unknown"


COMPATIBLE_GRAINS = frozenset({GrainMatch.exact, GrainMatch.rollup, GrainMatch.snapshot_rollup})
GRAIN_FIT: dict[GrainMatch, float] = {GrainMatch.exact: 1.0, GrainMatch.rollup: 0.9,
                                      GrainMatch.snapshot_rollup: 0.85}
"""Score multiplier per compatible match: an exact grain beats one that needs work."""


def grain_match(asked: GrainSpec | None, offered: GrainSpec | None) -> GrainMatch:
    """Compare the question's grain with a table's.

    Periods: equal is fine; a finer period fits only when it nests into the
    asked one (``time_rolls_up``); a coarser period does not fit; periods
    that do not nest (weeks vs months) are misaligned. Event rows (no
    period) fit any period. A snapshot table never answers a coarser period
    or an all-time question by adding periods: that is a snapshot_rollup.
    Entities: every asked entity must identify or be reachable from a row."""
    if offered is None or (not offered.entities and offered.time_grain is None):
        return GrainMatch.unknown
    a = asked.time_grain if asked is not None else None
    o = offered.time_grain
    finer_time = asked is None
    if a is not None and o is not None:
        if a != o:
            if a.unit is None or o.unit is None:
                from . import core as _core
                shared = getattr(_core, "grain_rolls_up", None)
                if callable(shared) and shared(o, a):
                    finer_time = True
                elif callable(shared) and shared(a, o):
                    return GrainMatch.coarser
                else:
                    return GrainMatch.unknown  # custom calendars: only equal or declared nesting is known
            elif time_rolls_up(o.unit, a.unit):
                finer_time = True
            elif time_rolls_up(a.unit, o.unit):
                return GrainMatch.coarser
            else:
                return GrainMatch.misaligned
    elif a is not None and o is None:
        finer_time = True  # event-level rows can be bucketed into any period
    elif a is None and o is not None:
        finer_time = True  # a total over all time (or the latest period)
    if asked is not None and not set(asked.entities) <= set(offered.entities) | set(offered.reachable):
        return GrainMatch.missing_entity
    if offered.snapshot and finer_time:
        return GrainMatch.snapshot_rollup
    if finer_time or asked is None or set(asked.entities) != set(offered.entities):
        return GrainMatch.rollup
    return GrainMatch.exact


class RankingSignals(ModelElement):
    """Why a table is a good pick, as numbers: how many queries in the query
    corpus reference it, how many downstream models, dashboards and semantic
    models read it (lineage fan-out), when it was last used and by how many
    people. An observation, recomputed on a schedule
    (``compute_ranking_signals``) and kept in an observations file; trust
    comes from the object's Stewardship, not from here.

    AI fill-in guidance: computed from query logs and lineage; never typed by hand."""

    kind: Literal["ranking_signals"] = "ranking_signals"
    target: Ref = link("LineageNode")
    computed_at: datetime
    window: Duration | None = Field(default=None, description="Period of query history counted.")
    query_reference_count: int = Field(default=0, ge=0)
    distinct_users: int = Field(default=0, ge=0)
    lineage_fan_out: int = Field(default=0, ge=0, description="Distinct direct downstream readers (table level).")
    last_used_at: datetime | None = None


def compute_ranking_signals(target: str, usage: Iterable[UsageStat], lineage: Iterable[LineageEdge],
                            computed_at: datetime, window: Duration | None = None,
                            node_of: Callable[[str], str] | None = None) -> RankingSignals:
    """Derive the signals mechanically from UsageStat observations and
    lineage edges, so ranking inputs are never maintained by hand. Fan-out
    counts DISTINCT downstream tables: twenty column edges into one table
    count once. ``node_of`` lifts a column path to its table (``CatalogView``
    passes its own); without it, edge ends are compared as written."""
    lift = node_of or (lambda p: p)
    stats = [u for u in usage if u.target.ref == target]
    fan_out = {lift(e.target.ref) for e in lineage if lift(e.source.ref) == target} - {target}
    return RankingSignals(
        target=target, computed_at=computed_at, window=window,
        query_reference_count=sum(u.query_count for u in stats),
        distinct_users=max((u.distinct_users for u in stats), default=0),
        lineage_fan_out=len(fan_out),
        last_used_at=max((u.period_end for u in stats if u.query_count), default=None))


class RankingWeights(ValueObject):
    """Relative weight of each ranking signal; they need not sum to 1.

    ``layer`` rewards business-facing layers (marts and gold over staging
    and raw), so a curated fact table beats the raw extract it came from.

    AI fill-in guidance: keep references highest (the article's signal);
    raise trust when many near-duplicate tables exist."""

    kind: Literal["ranking_weights"] = "ranking_weights"
    references: float = Field(default=0.4, ge=0)
    fan_out: float = Field(default=0.2, ge=0)
    recency: float = Field(default=0.15, ge=0)
    trust: float = Field(default=0.25, ge=0)
    layer: float = Field(default=0.2, ge=0)

    @model_validator(mode="after")
    def _some_weight(self) -> "RankingWeights":
        if self.references + self.fan_out + self.recency + self.trust + self.layer <= 0:
            raise ValueError("at least one ranking weight must be positive")
        return self


TRUST_BY_STATUS: dict[LifecycleStatus | None, float] = {
    LifecycleStatus.canonical: 1.0, LifecycleStatus.certified: 0.85, LifecycleStatus.in_review: 0.5,
    LifecycleStatus.draft: 0.35, None: 0.35, LifecycleStatus.deprecated: 0.0, LifecycleStatus.retired: 0.0,
}
"""Trust score from an object's effective lifecycle status (None: no stewardship)."""

LAYER_SCORE: dict[str | None, float] = {
    "mart": 1.0, "semantic": 1.0, "gold": 1.0, "intermediate": 0.6, "silver": 0.6, "snapshot": 0.5,
    "staging": 0.3, "other": 0.3, None: 0.3, "raw": 0.0, "bronze": 0.0, "sandbox": 0.0, "archive": 0.0,
}
"""How business-facing a layer is (``physical.LayerKind`` or medallion tier
values). None: the layer is not declared."""


class RankingPolicy(NamedElement, Stewarded):
    """How the ranked_lineage step scores candidate tables: signal weights,
    how fast usage goes stale, which lifecycle statuses, layers and trust
    tiers are excluded from answers, and whether grain must fit. Chosen per
    routing step.

    Excluded candidates are still listed (last, with the reason), so the
    agent can say "fct_x is deprecated; use fct_y" or "raw_x is a raw
    extract, shown as a hint only".

    AI fill-in guidance: keep deprecated and retired excluded (the agent is
    pointed to the replacement instead), keep raw layers as hints only, and
    require a grain match; tune weights with an eval set, one change at a time."""

    kind: Literal["ranking_policy"] = "ranking_policy"
    weights: RankingWeights = Field(default_factory=RankingWeights)
    recency_half_life: Duration = Field(default_factory=lambda: Duration(quantity=30, unit=TimeUnit.day))
    exclude_statuses: tuple[LifecycleStatus, ...] = (LifecycleStatus.deprecated, LifecycleStatus.retired)
    hint_only_layers: StrSet = Field(default=("raw", "bronze", "sandbox", "archive"),
                                     description="Layers (LayerKind or medallion values) never used as answers.")
    hint_only_tiers: tuple[SourceTier, ...] = Field(
        default=(SourceTier.query_corpus, SourceTier.business_context),
        description="Objects whose Stewardship.trust_tier is one of these are hints, never answers.")
    require_grain_match: bool = True
    unknown_grain_factor: float = Field(default=0.5, ge=0, le=1,
                                        description="Score multiplier for tables without a declared grain.")
    min_score: float = Field(default=0.0, ge=0, le=1)


DEFAULT_RANKING_POLICY = RankingPolicy(name="default_ranking_policy",
                                       description="References first, deprecated and raw excluded, grain must fit.")


class RankingCandidate(BaseModel):
    """A table offered to ``rank_candidates``: its reference (the relation
    an agent would query), grain, signals, stewardship and layer, assembled
    from the catalog by ``CatalogView``.

    ``status`` is the effective lifecycle status when the caller already
    knows it (annotations merged, stale approvals applied); otherwise it is
    read from ``stewardship``. ``replaced_by`` names the replacement of a
    deprecated candidate.

    AI fill-in guidance: transient input; never stored."""

    model_config = ConfigDict(frozen=True, extra="forbid", arbitrary_types_allowed=True)
    ref: str
    grain: GrainSpec | None = None
    signals: RankingSignals | None = None
    stewardship: Stewardship | None = None
    status: LifecycleStatus | None = None
    layer: str | None = None
    replaced_by: str | None = None
    grain_statement: str | None = None


class RankedCandidate(BaseModel):
    """The result for one candidate: score in [0, 1], grain match, the
    per-signal parts of the score and the reasons it was kept or excluded.

    AI fill-in guidance: transient output; quote ``reasons`` when explaining a pick."""

    model_config = ConfigDict(frozen=True)
    ref: str
    score: float
    grain: GrainMatch
    components: tuple[tuple[str, float], ...] = ()
    excluded: bool = False
    replaced_by: str | None = None
    reasons: tuple[str, ...] = ()


_DAYS = {TimeUnit.hour: 1 / 24, TimeUnit.day: 1, TimeUnit.week: 7, TimeUnit.month: 30, TimeUnit.quarter: 91,
         TimeUnit.year: 365}


def _days(d: Duration) -> float:
    return d.quantity * _DAYS.get(d.unit, 1)


_GRAIN_ORDER = {g: i for i, g in enumerate(GrainMatch)}


def rank_candidates(asked_grain: GrainSpec | None, candidates: Iterable[RankingCandidate],
                    policy: RankingPolicy = DEFAULT_RANKING_POLICY, now: datetime | None = None
                    ) -> list[RankedCandidate]:
    """Score and order candidate tables for a question; best first.

    The score mixes references, fan-out, recency, trust (from the effective
    lifecycle status) and layer, then is multiplied by how well the grain
    fits (exact beats a roll-up). Excluded, listed last with the reason:
    deprecated or retired (naming the replacement), hint-only layers (raw
    extracts) and trust tiers, and grains that do not fit."""
    cands = list(candidates)
    now = now or datetime.now(timezone.utc)
    max_refs = max((c.signals.query_reference_count for c in cands if c.signals), default=0)
    max_fan = max((c.signals.lineage_fan_out for c in cands if c.signals), default=0)
    w = policy.weights
    total_w = w.references + w.fan_out + w.recency + w.trust + w.layer
    half_life = max(_days(policy.recency_half_life), 1e-9)
    out: list[RankedCandidate] = []
    for c in cands:
        sig, st = c.signals, c.stewardship
        status = c.status if c.status is not None else (effective_status(None, st) if st else None)
        refs = math.log1p(sig.query_reference_count) / math.log1p(max_refs) if sig and max_refs else 0.0
        fan = math.log1p(sig.lineage_fan_out) / math.log1p(max_fan) if sig and max_fan else 0.0
        rec = 0.0
        if sig and sig.last_used_at:
            age = max((now - sig.last_used_at).total_seconds() / 86400, 0.0)
            rec = 0.5 ** (age / half_life)
        trust = TRUST_BY_STATUS.get(status, 0.35)
        layer = LAYER_SCORE.get(c.layer, 0.3)
        parts = (("references", refs), ("fan_out", fan), ("recency", rec), ("trust", trust), ("layer", layer))
        score = (w.references * refs + w.fan_out * fan + w.recency * rec + w.trust * trust
                 + w.layer * layer) / total_w
        gm = grain_match(asked_grain, c.grain)
        reasons: list[str] = []
        excluded = False
        replaced_by = c.replaced_by
        if status in policy.exclude_statuses:
            excluded = True
            dep = st.lifecycle.deprecation if st else None
            if replaced_by is None and dep is not None and dep.replaced_by is not None:
                replaced_by = dep.replaced_by.ref
            reasons.append(f"{status.value}" + (f"; use {replaced_by}" if replaced_by else "")
                           + (f" ({dep.reason})" if dep is not None and dep.reason and not replaced_by else ""))
        if c.layer is not None and c.layer in policy.hint_only_layers:
            excluded = True
            reasons.append(f"{c.layer} layer: a hint only, not an answer")
        tier = st.trust_tier if st else None
        if tier is not None and tier in policy.hint_only_tiers:
            excluded = True
            reasons.append(f"trust tier {tier.value}: a hint only, not an answer")
        if gm == GrainMatch.unknown:
            score *= policy.unknown_grain_factor
            reasons.append("grain not declared" + (f" (documented: {c.grain_statement})" if c.grain_statement else ""))
        elif policy.require_grain_match and gm not in COMPATIBLE_GRAINS:
            excluded = True
            reasons.append(f"grain {gm.value}")
        else:
            score *= GRAIN_FIT.get(gm, 1.0)
            if gm == GrainMatch.rollup:
                reasons.append("needs a roll-up; add up additive measures only")
            elif gm == GrainMatch.snapshot_rollup:
                reasons.append("snapshot table: take the last (or average) period per group; never add periods up")
        if not excluded and score < policy.min_score:
            excluded = True
            reasons.append("score below minimum")
        out.append(RankedCandidate(ref=c.ref, score=round(score, 6), grain=gm,
                                   components=tuple((k, round(v, 6)) for k, v in parts), excluded=excluded,
                                   replaced_by=replaced_by, reasons=tuple(reasons)))
    out.sort(key=lambda r: (r.excluded, -r.score, _GRAIN_ORDER[r.grain], r.ref))
    return out


class ConceptRequest(BaseModel):
    """What the agent is trying to resolve: the question, the concept in it,
    its grain, an optional time window and who asks. Splitting "sales last
    quarter" into the concept "sales" and the window is the agent's job.

    AI fill-in guidance: transient input built by the agent; never stored."""

    model_config = ConfigDict(frozen=True, extra="forbid")
    question: str
    concept: str | None = None
    terms: tuple[str, ...] = ()
    grain: GrainSpec | None = None
    time_window: str | None = Field(default=None, description="The period asked about, as the agent understood it.")
    principal: str | None = None


class ResolutionHit(BaseModel):
    """What one routing step found: the objects that answer, and for
    ranked_lineage the ranked candidates behind the pick.

    AI fill-in guidance: transient output of a resolver."""

    model_config = ConfigDict(frozen=True)
    tier: SourceTier
    method: ResolutionMethod
    objects: tuple[str, ...] = Field(min_length=1)
    candidates: tuple[RankedCandidate, ...] = ()
    note: str | None = None


class StepTrace(BaseModel):
    """One routing step as it happened: answered, moved on, or skipped
    because no resolver is wired for its method.

    AI fill-in guidance: transient; logged for monitoring the resolution rate."""

    model_config = ConfigDict(frozen=True)
    tier: SourceTier
    method: ResolutionMethod
    outcome: Literal["answered", "moved_on", "skipped"]
    note: str | None = None


class Resolution(BaseModel):
    """The outcome of ``resolve_concept``: the hit (or none), the trace of
    every step tried, the governed reading of the concept (glossary,
    disambiguation, stewardship) and, when a principal was given, what the
    access policies allow for the answer. Feeds ``AnswerProvenance`` (source
    tier, method, objects used, disclosure) and the semantic-layer
    resolution rate signal.

    ``answer`` is the single governed object when there is one; ``clarify``
    lists meanings to ask the user about; ``statement`` is the sentence the
    agent must say (e.g. "revenue was read as net sales, the stated default").

    AI fill-in guidance: transient; copy ``provenance_fields()`` into the answer's provenance."""

    model_config = ConfigDict(frozen=True, arbitrary_types_allowed=True)
    request: ConceptRequest
    hit: ResolutionHit | None = None
    trace: tuple[StepTrace, ...] = ()
    governed: Any = None          # GovernedAnswer
    access: Any = None            # AnswerAccess

    @property
    def answer(self) -> str | None:
        if self.governed is not None and self.governed.answer is not None:
            return self.governed.answer
        if self.hit is not None and self.hit.method != ResolutionMethod.raw_search and len(self.hit.objects) == 1:
            return self.hit.objects[0]
        return None

    @property
    def clarify(self) -> tuple[Any, ...]:
        """The governed choices. With no answer the agent must ask the user to
        pick one; with a stated default they are the alternatives to mention."""
        return self.governed.clarify if self.governed is not None else ()

    @property
    def statement(self) -> str | None:
        return self.governed.statement if self.governed is not None else None

    def provenance_fields(self) -> dict[str, Any]:
        if self.hit is None:
            return {}
        out: dict[str, Any] = {"source_tier": self.hit.tier, "resolution_method": self.hit.method,
                               "objects_used": self.hit.objects}
        if self.access is not None:
            out["disclosure"] = self.access.disclosure
        return out


class TierResolver(Protocol):
    """A handler of the routing chain for one method: given the request and
    the step, return a hit, or None to move on to the next step.
    ``CatalogView.resolvers()`` builds all four from a catalog."""

    def __call__(self, request: ConceptRequest, step: RoutingStep) -> ResolutionHit | None: ...


def resolve_concept(request: ConceptRequest, resolvers: Mapping[ResolutionMethod, TierResolver],
                    policy: SourceRoutingPolicy = DEFAULT_SOURCE_ROUTING) -> Resolution:
    """Run the routing chain: semantic layer (glossary, disambiguation rules,
    stewardship, then governed members) -> curated references -> lineage +
    ranking + grain match -> raw search. The first step whose resolver
    returns a hit answers; the trace records every step tried. For a whole
    catalog use ``resolve_in_catalog``."""
    trace: list[StepTrace] = []
    for step in policy.steps:
        method = step.effective_method
        resolver = resolvers.get(method)
        if resolver is None:
            trace.append(StepTrace(tier=step.tier, method=method, outcome="skipped", note="no resolver wired"))
            continue
        hit = resolver(request, step)
        if hit is not None:
            if hit.tier != step.tier:
                hit = hit.model_copy(update={"tier": step.tier, "method": method})
            trace.append(StepTrace(tier=step.tier, method=method, outcome="answered", note=hit.note))
            return Resolution(request=request, hit=hit, trace=tuple(trace))
        trace.append(StepTrace(tier=step.tier, method=method, outcome="moved_on", note=step.move_on_when))
    return Resolution(request=request, hit=None, trace=tuple(trace))


def ranked_lineage_resolver(candidates_for: Callable[[ConceptRequest], Iterable[RankingCandidate]],
                            policies: Mapping[str, RankingPolicy] | None = None,
                            now: datetime | None = None, override: RankingPolicy | None = None) -> TierResolver:
    """Build the ranked_lineage handler. ``candidates_for`` returns the
    candidate tables for a concept; the step's ranking policy is looked up by
    name or id in ``policies`` (``override`` wins over both)."""
    policies = dict(policies or {})

    def _resolve(request: ConceptRequest, step: RoutingStep) -> ResolutionHit | None:
        policy = override or (policies.get(step.ranking_policy.ref, DEFAULT_RANKING_POLICY)
                              if step.ranking_policy else DEFAULT_RANKING_POLICY)
        ranked = rank_candidates(request.grain, candidates_for(request), policy, now)
        best = next((r for r in ranked if not r.excluded), None)
        if best is None:
            return None
        return ResolutionHit(tier=step.tier, method=ResolutionMethod.ranked_lineage, objects=(best.ref,),
                             candidates=tuple(ranked), note="; ".join(best.reasons) or None)

    return _resolve


# ---------------------------------------------------------------------------
# Answer provenance


class Confidence(ValueObject):
    """How sure the agent is, in words and optionally as a score.

    AI fill-in guidance: high only when a certified semantic object answered
    and a verified query or eval agrees."""

    kind: Literal["confidence"] = "confidence"
    level: Literal["high", "medium", "low"]
    score: float | None = Field(default=None, ge=0, le=1)
    rationale: str | None = None


class AnswerReview(ValueObject):
    """A review of an answer by a person (or an adversarial agent), in rounds.

    AI fill-in guidance: leadership-bound answers need a human review."""

    kind: Literal["answer_review"] = "answer_review"
    reviewer: Actor
    round: int = Field(default=1, ge=1)
    outcome: Literal["approved", "corrected", "rejected"] = "approved"
    at: datetime | None = None
    note: str | None = None


class AnswerProvenance(ModelElement):
    """The provenance footer an answering agent attaches to each answer:
    source tier, objects used, confidence, reviewer and round, freshness (the
    max date in the data), owning team, and the disclosure mode used. It is
    an observation (kept in an observations file), not a definition.

    AI fill-in guidance: filled by the agent at answer time from what it
    actually used; never claim a tier or a review that did not happen."""

    kind: Literal["answer_provenance"] = "answer_provenance"
    question: str
    answered_at: datetime
    answered_by: Actor
    source_tier: SourceTier
    resolution_method: ResolutionMethod | None = Field(default=None, description="How the answering tier was searched.")
    objects_used: RefSet = link("KnowledgeSubject", default=())
    reference_documents: RefSet = link("ReferenceDocument", default=())
    verified_query: Ref | None = link("VerifiedQuery", default=None)
    confidence: Confidence
    reviews: tuple[AnswerReview, ...] = ()
    data_freshness: date | datetime | None = Field(default=None, description="Max date present in the data used.")
    owning_team: Ref | None = link("Principal", default=None)
    disclosure: DisclosureMode = DisclosureMode.full_results
    sql: ExpressionText | None = None
    caveats: tuple[str, ...] = ()
    skill_version: str | None = None

    @model_validator(mode="after")
    def _check(self) -> "AnswerProvenance":
        if self.disclosure == DisclosureMode.sql_only and self.sql is None:
            raise ValueError("a sql_only answer must carry the sql")
        if self.disclosure == DisclosureMode.redirect and self.owning_team is None:
            raise ValueError("a redirect answer must name the owning team")
        if self.source_tier == SourceTier.semantic_layer and not self.objects_used:
            raise ValueError("a semantic_layer answer must list the objects it used")
        rounds = [r.round for r in self.reviews]
        if rounds != sorted(rounds):
            raise ValueError("reviews must be in round order")
        return self

    def footer(self) -> str:
        """One-line footer for the answer."""
        parts = [f"Source: {self.source_tier.value.replace('_', ' ')}",
                 f"Confidence: {self.confidence.level}"]
        if self.reviews:
            r = self.reviews[-1]
            who = r.reviewer.display_name or (r.reviewer.principal.ref if r.reviewer.principal else r.reviewer.model_id)
            parts.append(f"Reviewed by {who} (round {r.round}, {r.outcome})")
        else:
            parts.append("Not reviewed")
        if self.data_freshness:
            parts.append(f"Data through {self.data_freshness.isoformat()}")
        if self.owning_team:
            parts.append(f"Owner: {self.owning_team.ref}")
        if self.disclosure != DisclosureMode.full_results:
            parts.append(f"Disclosure: {self.disclosure.value.replace('_', ' ')}")
        return " | ".join(parts)


# ---------------------------------------------------------------------------
# Staleness controls


class ArtifactSelector(ValueObject):
    """Selects artifacts by kind, by reference or by file path glob.

    AI fill-in guidance: prefer refs or kinds over paths; paths break on moves."""

    kind: Literal["artifact_selector"] = "artifact_selector"
    kinds: StrSet = ()
    refs: RefSet = link("NamedElement", default=())
    path_globs: StrSet = ()

    @model_validator(mode="after")
    def _some(self) -> "ArtifactSelector":
        if not (self.kinds or self.refs or self.path_globs):
            raise ValueError("a selector needs kinds, refs or path_globs")
        return self

    def matches(self, artifact: "ChangedArtifact") -> bool:
        return ((artifact.kind is not None and artifact.kind in self.kinds)
                or (artifact.ref is not None and artifact.ref in {r.ref for r in self.refs})
                or (artifact.path is not None and any(fnmatch.fnmatch(artifact.path, g) for g in self.path_globs)))


class ChangedArtifact(BaseModel):
    """One artifact changed in a pull request (input to ``co_change_violations``).
    A transient input, not part of the model, so a plain frozen BaseModel.

    AI fill-in guidance: built by the review hook from the PR diff; never stored."""

    model_config = ConfigDict(frozen=True)
    kind: str | None = None
    ref: str | None = None
    path: str | None = None


class CoChangeRule(NamedElement, Stewarded):
    """A change to one kind of artifact requires a change to another in the
    same pull request (a reporting model change needs a skill/doc change).
    The article's review hook: about 90% of data-model PRs then carried a
    skill change.

    AI fill-in guidance: pair every reference document with the models it
    describes; use warn first, block once the team trusts the rule."""

    kind: Literal["co_change_rule"] = "co_change_rule"
    when_changed: ArtifactSelector
    must_also_change: ArtifactSelector
    enforcement: Literal["warn", "block"] = "warn"
    exemption_label: str | None = Field(default=None, description="PR label that waives the rule (e.g. no-doc-change).")


def co_change_violations(rules: Iterable[CoChangeRule], changed: Iterable[ChangedArtifact],
                         labels: Iterable[str] = ()) -> list[tuple[str, str]]:
    """(rule name, enforcement) for every rule triggered but not satisfied."""
    changed = list(changed)
    labels = set(labels)
    out = []
    for r in rules:
        if r.exemption_label and r.exemption_label in labels:
            continue
        if any(r.when_changed.matches(a) for a in changed) and not any(r.must_also_change.matches(a) for a in changed):
            out.append((r.name, r.enforcement))
    return out


@closed_enum
class SignalKind(str, Enum):
    semantic_layer_resolution_rate = "semantic_layer_resolution_rate"  # share of questions answered from tier 1
    correction_rate = "correction_rate"                                # share of answers drawing a user correction
    eval_accuracy = "eval_accuracy"                                    # accuracy on a fixed eval set over time
    sanity_check_pass_rate = "sanity_check_pass_rate"
    clarification_rate = "clarification_rate"
    stale_object_share = "stale_object_share"                          # objects past their review date
    custom = "custom"


class SignalThreshold(ValueObject):
    """When a signal turns warn or alert.

    AI fill-in guidance: start from the current level; alert is worse than warn."""

    kind: Literal["signal_threshold"] = "signal_threshold"
    warn_at: float
    alert_at: float


class MonitoringSignal(NamedElement, Stewarded):
    """A declarative health signal for the answering system, computed on a
    schedule over a trailing window (weekly correction rate, share resolved
    via the semantic layer, eval accuracy trend).

    AI fill-in guidance: define numerator and denominator in plain words
    over the observation logs; one owner per signal."""

    kind: Literal["monitoring_signal"] = "monitoring_signal"
    signal_kind: SignalKind
    definition: str
    numerator: str | None = None
    denominator: str | None = None
    computed_from: Literal["answer_provenance", "eval_runs", "check_results", "sanity_checks", "catalog", "custom"]
    window: Duration
    evaluated_every: Duration
    desired_direction: Literal["higher_is_better", "lower_is_better"]
    is_rate: bool = True
    threshold: SignalThreshold | None = None
    eval_set: Ref | None = link("EvalSet", default=None, description="For eval_accuracy.")

    @model_validator(mode="after")
    def _check(self) -> "MonitoringSignal":
        t = self.threshold
        if t is not None:
            if self.is_rate and not (0 <= t.warn_at <= 1 and 0 <= t.alert_at <= 1):
                raise ValueError("rate thresholds must be within [0, 1]")
            worse = (t.alert_at <= t.warn_at) if self.desired_direction == "higher_is_better" else (t.alert_at >= t.warn_at)
            if not worse:
                raise ValueError("alert_at must be worse than warn_at for the signal's direction")
        if self.signal_kind == SignalKind.eval_accuracy and self.eval_set is None:
            raise ValueError("an eval_accuracy signal needs the eval_set")
        return self


class BlessedSource(ValueObject):
    """The trusted figure a KPI is compared with: a blessed dashboard or report.

    AI fill-in guidance: name the dashboard tile exactly."""

    kind: Literal["blessed_source"] = "blessed_source"
    name: str
    url: str | None = None
    tool: str | None = None
    owner: Ref | None = link("Principal", default=None)


class KpiSanityCheck(NamedElement, Stewarded):
    """A daily comparison of a top KPI computed by the agent's path with the
    blessed dashboard's figure; a mismatch beyond tolerance alerts (or blocks
    answers) before users see silently wrong numbers.

    AI fill-in guidance: one per top KPI on the leadership dashboard; the
    KPI owner sets the tolerance."""

    kind: Literal["kpi_sanity_check"] = "kpi_sanity_check"
    measure: Ref = link("Measure")
    blessed: BlessedSource
    group_by: RefSet = link("SemanticMember", default=())
    filters: tuple[str, ...] = ()
    period: Duration = Field(description="Trailing period compared (e.g. last 1 month).")
    tolerance: float = Field(ge=0, le=1, description="Relative difference allowed.")
    evaluated_every: Duration
    on_mismatch: Literal["warn", "alert", "block_answers"] = "alert"


# ---------------------------------------------------------------------------
# Observations (operational records, separate envelope)


class AssertionResult(ValueObject):
    """The outcome of one assertion of one case in a run.

    AI fill-in guidance: written by the eval harness."""

    kind: Literal["assertion_result"] = "assertion_result"
    index: int = Field(ge=0, description="Position of the assertion in the case.")
    passed: bool
    detail: str | None = None


class CaseResult(ValueObject):
    """The outcome of one eval case in a run, with cost and time.

    AI fill-in guidance: written by the eval harness."""

    kind: Literal["case_result"] = "case_result"
    case: str = Field(description="EvalCase name within the set.")
    assertion_results: tuple[AssertionResult, ...] = Field(min_length=1)
    tokens_input: int = Field(default=0, ge=0)
    tokens_output: int = Field(default=0, ge=0)
    wall_clock_seconds: float = Field(default=0, ge=0)
    error: str | None = None
    repeats: int = Field(default=1, ge=1, description="Times the case was run in this run.")
    repeats_passed: int | None = Field(default=None, ge=0, description=(
        "Of those, how many passed every assertion. Unset with one repeat: read from assertion_results."))

    @model_validator(mode="after")
    def _repeats(self) -> "CaseResult":
        if self.repeats_passed is not None and self.repeats_passed > self.repeats:
            raise ValueError(f"case {self.case}: {self.repeats_passed} passes out of {self.repeats} repeats")
        return self

    @property
    def pass_share(self) -> float:
        """Share of repeats that passed (0 or 1 for a single run)."""
        if self.repeats_passed is not None:
            return self.repeats_passed / self.repeats
        return 1.0 if self.error is None and all(a.passed for a in self.assertion_results) else 0.0

    @property
    def passed(self) -> bool:
        """Derived: every repeat passed every assertion and nothing errored.
        ``EvalRun.gate_verdict`` uses the gate's ``pass_share_per_case`` instead."""
        return self.error is None and self.pass_share == 1.0


class GateVerdict(BaseModel):
    model_config = ConfigDict(frozen=True)
    passed: bool
    accuracy: float
    reasons: tuple[str, ...] = ()


class EvalRun(ModelElement):
    """One run of an eval set against a specific agent configuration: skill
    version, git SHA, model id, per-assertion results, tokens and wall-clock.
    An observation: it lives in an observations file, not in definitions.

    AI fill-in guidance: written by the eval harness; change one component
    per run (``changed_component``) so deltas are attributable."""

    kind: Literal["eval_run"] = "eval_run"
    eval_set: Ref = link("EvalSet", inverse="runs")
    eval_set_version: str
    started_at: datetime
    model_id: str
    skill_version: str | None = None
    git_sha: str | None = Field(default=None, pattern=r"^[0-9a-f]{7,40}$")
    agent_version: str | None = None
    changed_component: str | None = Field(default=None, description="The one thing changed versus the baseline run.")
    results: tuple[CaseResult, ...] = Field(min_length=1)
    wall_clock_seconds: float = Field(default=0, ge=0)

    @model_validator(mode="after")
    def _unique(self) -> "EvalRun":
        _gov._unique((r.case for r in self.results), "case result")
        return self

    def accuracy(self, cases: Iterable[str] | None = None) -> float:
        wanted = set(cases) if cases is not None else None
        rs = [r for r in self.results if wanted is None or r.case in wanted]
        return sum(r.passed for r in rs) / len(rs) if rs else 0.0

    @property
    def tokens(self) -> int:
        return sum(r.tokens_input + r.tokens_output for r in self.results)

    def gate_verdict(self, eval_set: EvalSet, baseline: "EvalRun | None" = None) -> GateVerdict:
        """Apply the set's launch gate to this run."""
        acc = self.accuracy()
        gate = eval_set.gate
        if gate is None:
            return GateVerdict(passed=True, accuracy=acc, reasons=("no gate",))
        reasons = []
        if self.eval_set_version != eval_set.version:
            reasons.append(f"run used set version {self.eval_set_version}, set is {eval_set.version}")
        known = {c.name for c in eval_set.cases}
        missing = known - {r.case for r in self.results}
        if missing:
            reasons.append(f"{len(missing)} cases not run")
        if len(self.results) < gate.min_cases:
            reasons.append(f"only {len(self.results)} cases run, gate needs {gate.min_cases}")
        if acc < gate.threshold:
            reasons.append(f"accuracy {acc:.3f} below {gate.threshold:.3f}")
        for d in gate.per_domain:
            names = [c.name for c in eval_set.cases if c.domain == d.domain]
            da = self.accuracy(names)
            if da < d.threshold:
                reasons.append(f"domain {d.domain}: accuracy {da:.3f} below {d.threshold:.3f}")
        if baseline is not None and gate.max_regression is not None and baseline.accuracy() - acc > gate.max_regression:
            reasons.append(f"regression {baseline.accuracy() - acc:.3f} exceeds {gate.max_regression:.3f}")
        short = sorted(r.case for r in self.results if r.repeats < gate.min_repeats)
        if short:
            reasons.append(f"{len(short)} cases run fewer than {gate.min_repeats} times: {', '.join(short[:5])}")
        shaky = sorted(r.case for r in self.results
                       if r.error is None and 0 < r.pass_share < gate.pass_share_per_case)
        if shaky:
            reasons.append(f"{len(shaky)} cases pass only some repeats: {', '.join(shaky[:5])}")
        if baseline is not None and gate.no_new_failures:
            before = {r.case for r in baseline.results if r.passed}
            broke = sorted(r.case for r in self.results if r.case in before and not r.passed)
            if broke:
                reasons.append(f"{len(broke)} cases passed in the baseline and fail now: {', '.join(broke[:5])}")
        return GateVerdict(passed=not reasons, accuracy=acc, reasons=tuple(reasons))


class CheckResult(ModelElement):
    """The outcome of one quality check run (moved out of v2
    ``QualityCheck.last_status``: results are observations).

    AI fill-in guidance: written by the check runner."""

    kind: Literal["check_result"] = "check_result"
    check: Ref = link("QualityCheck", inverse="results")
    run_at: datetime
    status: Literal["pass", "warn", "fail", "error"]
    failing_rows: int | None = Field(default=None, ge=0)
    total_rows: int | None = Field(default=None, ge=0)
    detail: str | None = None


# ---------------------------------------------------------------------------
# Envelopes


class StewardshipAnnotation(ValueObject):
    """Stewardship for an object whose definition lives elsewhere (imported
    from dbt, LookML or Cube and regenerated on each import), keyed by
    reference. The composed ``stewardship`` part is canonical; an annotation
    is read in its place when the object has none (``StewardshipBook``)
    and must not contradict it (``apply_annotation``, rule TRU02).

    AI fill-in guidance: use only when you cannot write into the object's
    own definition file."""

    kind: Literal["stewardship_annotation"] = "stewardship_annotation"
    target: Ref = link("NamedElement", inverse="annotated_by")
    stewardship: Stewardship


def apply_annotation(obj: Any, annotation: StewardshipAnnotation) -> Any:
    """Return ``obj`` with the annotation's stewardship (only if it has none
    of its own: inline wins, the annotation never silently overrides)."""
    if not hasattr(obj, "stewardship"):
        raise TypeError(f"{type(obj).__name__} carries no stewardship part")
    if obj.stewardship is not None and obj.stewardship != annotation.stewardship:
        raise ValueError(f"{annotation.target.ref}: inline stewardship and annotation disagree")
    return obj.model_copy(update={"stewardship": annotation.stewardship})


# Definitions and observations go in separate FILES (different change rate,
# retention and access), each a ``document.CanonicalDocument``.


# ---------------------------------------------------------------------------
# Reference checking across documents


class KnowledgeIndex:
    """Resolves references across several roots (CanonicalDocuments: the
    definitions file first, then e.g. its observations file) and lists
    dangling ones, including refs held by anonymous parts. A thin view over
    ``facade.Catalog``: exact, scoped, role-checked resolution, never a match
    on the last part of a name."""

    def __init__(self, *roots: BaseModel):
        from .facade import Catalog   # facade imports this module: import late
        if not roots:
            raise ValueError("KnowledgeIndex needs at least one CanonicalDocument")
        self.roots = roots
        self.catalog = Catalog(roots[0], attachments=roots[1:])  # type: ignore[arg-type]
        self._resolve = self.catalog.resolver()
        self._holders: list[tuple[str, Any]] = list(self.catalog.unstable.holders())

    def resolve(self, ref: Ref | str, role: str | None = None) -> Any:
        if role is None:
            key = ref.ref if isinstance(ref, Ref) else ref
            return self.catalog.resolve(key)
        return self._resolve(ref, role)

    def objects(self) -> Iterator[Any]:
        for _path, obj in self.catalog.unstable.objects():
            yield obj

    def dangling(self, ignore_roles: Iterable[str] = ()) -> list[tuple[str, str, str, str]]:
        """(holder path, field, ref, role) for every reference that does not resolve."""
        skip = set(ignore_roles)
        return [(scope or type(node).__name__, fname, r.ref, role)
                for scope, node, fname, r, role in self.catalog.unstable.unresolved() if role not in skip]


class KnowledgeFinding(BaseModel):
    """One finding of the knowledge rules: a rule code, a severity and a
    plain message. Errors mean an agent may give a wrong or ungoverned
    answer; warnings ask for review.

    AI fill-in guidance: transient output of ``knowledge_finding_records``."""

    model_config = ConfigDict(frozen=True)
    rule: str
    severity: Literal["error", "warning"]
    message: str


KNOWLEDGE_RULES: dict[str, str] = {
    "KN01": "stewardship people: owners, teams and approvers are the right kind of principal",
    "KN02": "a deprecated object's replacement is itself live",
    "KN03": "verified queries and reference documents do not use deprecated objects",
    "KN04": "important checks run early enough (shift left)",
    "MSK01": "a mask fits the type family of the columns it masks",
    "ACC01": "session variables in policies name declared user attributes",
    "GLO01": "one glossary label belongs to one term",
    "GLO02": "glossary broader links form no cycle; live terms are not under dead ones",
    "DIS01": "one phrase is claimed by one disambiguation rule",
    "DIS02": "disambiguation candidates are live",
    "TRU01": "a certified or canonical status still stands (latest decision, approved version)",
    "TRU02": "inline stewardship and an annotation agree",
    "FRS01": "a freshness check enforces the guarded object's promise, not different numbers",
    "VQ01": "a verified query's decision picks a candidate its rule offers",
    "VQ02": "a signed verified query still matches the definitions it relies on (else it is stale)",
    "VQ03": "a served verified query reuses and redirects only to served queries",
    "VQ04": "a verified query states no decision its parts already make (each fact once)",
    "VQ05": "a signed verified query was not edited after it was signed",
    "VQ06": "reuse is well formed: bindings name the reused query's parameters; no cycles",
    "VQ07": "a verified query's SQL parses and is one read (SELECT or WITH ... SELECT)",
}
"""The knowledge rules, by code, in plain words."""


def knowledge_finding_records(index: KnowledgeIndex, doc: Any) -> list[KnowledgeFinding]:
    """Cross-object rules the single-object validators cannot see (the codes
    are listed in ``KNOWLEDGE_RULES``). Draft objects are checked too: a
    document never fails to load because of these; they are reported."""
    out: list[KnowledgeFinding] = []
    view = view_of(index.catalog)

    def add(rule: str, msg: str, severity: str = "warning") -> None:
        out.append(KnowledgeFinding(rule=rule, severity=severity, message=msg))  # type: ignore[arg-type]

    principals = list(view.collect("principals"))
    stewarded = [(o, getattr(o, "stewardship", None)) for _, o in index._holders]
    stewarded += [(a, a.stewardship) for a in doc.stewardship_annotations]
    for obj, st in stewarded:
        if not isinstance(st, Stewardship):
            continue
        label = getattr(obj, "name", None) or getattr(getattr(obj, "target", None), "ref", type(obj).__name__)
        for m in _gov.stewardship_findings(st, principals):
            add("KN01", f"{label}: {m}")
        target = view.find(obj.target) if isinstance(obj, StewardshipAnnotation) else obj
        for m in trust_problems(target, st):
            add("TRU01", f"{label}: {m}", "error")
        dep = st.lifecycle.deprecation
        if dep and dep.replaced_by is not None:
            repl = view.find(dep.replaced_by, scope=view.path_or_none(target))
            if repl is not None and view.book.is_dead(repl):
                add("KN02", f"{label}: replacement {dep.replaced_by.ref} is itself {view.book.status(repl).value}")  # type: ignore[union-attr]
    for m in view.book.conflicts:
        add("TRU02", m)
    attrs = view.collect("user_attributes")
    for p in doc.access_policies:
        if isinstance(p.rule, _gov.ColumnMaskRule):
            for m in _gov.mask_findings(p.rule, lambda r: index.resolve(r, "Maskable")):
                add("MSK01", f"{p.name}: {m}", "error")
        for m in _gov.policy_findings(p, attrs, resolve=lambda r, role: index.catalog.resolve(r, role)):
            add("ACC01", f"{p.name}: {m}", "error")
    for m in _gov.glossary_findings(view.collect("glossary"), resolve=lambda r, role: index.catalog.resolve(r, role)):
        add("GLO01" if m.startswith("glossary label") else "GLO02", m, "error" if "cycle" in m or "label" in m
            else "warning")
    claims: dict[str, list[str]] = {}
    for r in view.collect("disambiguation_rules"):
        for ph in r.phrases:
            claims.setdefault(_gov.label_key(ph), [])
            if r.name not in claims[_gov.label_key(ph)]:
                claims[_gov.label_key(ph)].append(r.name)
        for c in r.candidates:
            t = view.find(c.target, "DisambiguationTarget", view.path_or_none(r))
            if t is not None and view.book.is_dead(t):
                add("DIS02", f"disambiguation rule {r.name}: candidate {c.alias} points at "
                             f"{view.book.status(t).value} {c.target.ref}", "error")  # type: ignore[union-attr]
    for ph, names in sorted(claims.items()):
        if len(names) > 1:
            add("DIS01", f"phrase {ph!r} is claimed by several disambiguation rules: {', '.join(names)}", "error")

    def _stewardship_of(ref: Ref) -> Stewardship | None:
        obj = view.find(ref)
        return view.book.of(obj) if obj is not None else None

    checks = list(doc.quality_checks) + [c for dc in doc.contracts for c in dc.checks]
    for m in _gov.shift_left_findings(checks, _stewardship_of):
        add("KN04", m)
    for c in checks:
        spec = getattr(c, "spec", None)
        if isinstance(spec, _gov.FreshnessCheck) and spec.expectation is not None:
            st = _stewardship_of(c.target) if getattr(c, "target", None) is not None else None
            if st is not None and st.freshness is not None and st.freshness != spec.expectation:
                add("FRS01", f"check {c.name}: its freshness limits differ from {c.target.ref}'s promise; "
                             "leave expectation empty to enforce the promise")
    served = ("certified", "canonical")
    vqs = {v.name: v for v in doc.verified_queries}
    for vq in doc.verified_queries:
        scope = view.path_or_none(vq)
        c = vq.concepts()
        mentioned = list(vq.uses) + c["measures"] + c["dimensions"] + c["columns"] + \
            [p.binds for p in vq.parameters if p.binds is not None] + [d.rule for d in vq.decisions]
        for u in mentioned:
            t = view.find(u, scope=scope)
            if t is not None and view.book.is_dead(t):
                add("KN03", f"verified query {vq.name}: uses {view.book.status(t).value} {u.ref}")  # type: ignore[union-attr]
        st_obj = view.book.status(vq)
        vstat = st_obj.value if st_obj is not None else "draft"
        try:
            derived = {r: c for r, c, src in _vf.vq_decisions(vq.model_copy(update={"decisions": ()}), index.catalog)
                       if src == "derived"}
        except Exception as e:                     # never fail the report
            derived = {}
            add("VQ04", f"verified query {vq.name}: its meanings could not be derived ({e})")
        for d in vq.decisions:
            rule = view.find(d.rule, scope=scope)
            name = d.rule.ref.split(".")[-1]
            if rule is not None and d.candidate not in {c.alias for c in rule.candidates}:
                add("VQ01", f"verified query {vq.name}: rule {d.rule.ref} has no candidate {d.candidate!r}", "error")
            elif name in derived and derived[name] == d.candidate:
                add("VQ04", f"verified query {vq.name}: states {name}={d.candidate}, which its parts already make; "
                            "remove the decision")
            elif name in derived:
                add("VQ04", f"verified query {vq.name}: states {name}={d.candidate} but its parts use "
                            f"{derived[name]}", "error")
        for e in list(vq.sql) + [e for st in vq.steps for e in st.sql]:
            why = _vf.sql_read_problem(e.text, getattr(e.dialect, "value", e.dialect))
            if why:
                add("VQ07", f"verified query {vq.name}: its {getattr(e.dialect, 'value', e.dialect)} SQL {why}", "error")
        if not vq.signed_content_current:
            add("VQ05", f"verified query {vq.name}: edited after it was signed; it is not served until the new "
                        "content is signed", "error" if vstat in served else "warning")
        if vq.verification is not None and vq.verification.definitions_hash and vstat in served:
            now = _vf.definitions_hash(_vf.vq_dependencies(vq, index.catalog))
            if now != vq.verification.definitions_hash:
                add("VQ02", f"verified query {vq.name}: a definition it relies on changed since it was signed; "
                            "re-run its tests and sign again")
        for s in vq.steps:
            if s.reuse is None:
                continue
            inner = vqs.get(s.reuse.ref.split(".")[-1])
            if inner is None:
                continue
            names = {p.name for p in inner.parameters}
            for b in s.bindings:
                if b.parameter not in names:
                    add("VQ06", f"verified query {vq.name}: step {s.name} binds {b.parameter!r}, which "
                                f"{inner.name} does not have ({', '.join(sorted(names)) or 'no parameters'})", "error")

            def cycles(x: Any, path: tuple[str, ...]) -> bool:
                if x.name in path:
                    return True
                return any(cycles(vqs[t.reuse.ref.split(".")[-1]], path + (x.name,)) for t in x.steps
                           if t.reuse is not None and t.reuse.ref.split(".")[-1] in vqs)
            if cycles(inner, (vq.name,)):
                add("VQ06", f"verified query {vq.name}: reuse goes round in a cycle through {inner.name}", "error")
        if vstat in served:
            others = [s.reuse for s in vq.steps if s.reuse is not None] + \
                [n.instead for n in vq.not_for if n.instead is not None]
            for r in others:
                o = view.find(r, scope=scope)
                if o is not None and type(o).__name__ == "VerifiedQuery":
                    st = view.book.status(o)
                    if st is None or st.value not in served:
                        add("VQ03", f"verified query {vq.name}: points to {r.ref}, which is "
                                    f"{st.value if st is not None else 'draft'}", "error")
    for rd in doc.reference_documents:
        for t in rd.key_tables:
            o = view.find(t.table, scope=view.path_or_none(rd))
            if o is not None and view.book.is_dead(o):
                add("KN03", f"reference {rd.name}: lists deprecated table {t.table.ref} as a key table")
    return out


def knowledge_findings(index: KnowledgeIndex, doc: Any) -> list[str]:
    """The messages of ``knowledge_finding_records`` (kept for callers that want text)."""
    return [f.message for f in knowledge_finding_records(index, doc)]


# ---------------------------------------------------------------------------
# Reading a whole catalog: stewardship, identity, layer, grain, lineage
#
# ``CatalogView`` wraps a ``facade.Catalog`` and answers the questions the
# resolution steps need, each from ONE place:
#   status       -> StewardshipBook (inline part, else the annotation; stale
#                   or withdrawn approvals demote certified to in_review)
#   identity     -> the relation an agent queries; a transformation model or
#                   source asset stands for the relation it produces, and a
#                   copy (rollup, extract, cache) for what it is derived from
#   layer        -> the object's own layer, else its producing asset's, else
#                   the enclosing schema's
#   grain        -> the dimensional role (fact, dimension) played by the relation
#   lineage      -> one graph: stored LineageEdges plus the edges implied by
#                   model dependencies, copies and semantic model sources
# It uses only the catalog's public reads: ``unstable.objects()``,
# ``unstable.holders()``, ``resolve(ref, role, scope)``, ``doc`` and
# ``attachments``.

_DEAD = (LifecycleStatus.deprecated, LifecycleStatus.retired)
_STATUS_RANK = {LifecycleStatus.canonical: 3, LifecycleStatus.certified: 2}


def _key(text: str | None) -> str:
    return _gov.label_key(text or "")


def phrase_variants(text: str) -> list[str]:
    """The comparison keys tried for a phrase, most exact first: the phrase
    itself (case-folded, underscores as spaces), then its singular or plural
    form ("active customers" also tries "active customer"). This is the only
    normalisation done here; reading time windows or filters out of a
    sentence is the agent's job."""
    k = _key(text)
    out = [k]
    if k.endswith("s") and not k.endswith("ss") and len(k) > 3:
        out.append(k[:-1])
    else:
        out.append(k + "s")
    return out


class StewardshipBook:
    """Where an object's stewardship is read: its own ``stewardship`` part,
    else the StewardshipAnnotation that targets it (inline wins). Status is
    always the EFFECTIVE status (``stewardship.effective_status``)."""

    def __init__(self, view: "CatalogView"):
        self.view = view
        self._ann: dict[int, Stewardship] = {}
        self.conflicts: list[str] = []
        for a in view.collect("stewardship_annotations"):
            obj = view.find(a.target)
            if obj is None:
                continue
            own = getattr(obj, "stewardship", None)
            if isinstance(own, Stewardship) and own != a.stewardship:
                self.conflicts.append(f"{a.target.ref}: inline stewardship and annotation disagree; inline wins")
            self._ann.setdefault(id(obj), a.stewardship)

    def of(self, obj: Any) -> Stewardship | None:
        own = getattr(obj, "stewardship", None)
        if isinstance(own, Stewardship):
            return own
        return self._ann.get(id(obj))

    def status(self, obj: Any) -> LifecycleStatus | None:
        st = self.of(obj)
        return effective_status(obj, st) if st is not None else None

    def is_dead(self, obj: Any) -> bool:
        return self.status(obj) in _DEAD

    def is_certified(self, obj: Any) -> bool:
        return self.status(obj) in (LifecycleStatus.certified, LifecycleStatus.canonical)

    def replacement(self, obj: Any) -> Any:
        """The object named as replacement of a deprecated object, or None."""
        st = self.of(obj)
        dep = st.lifecycle.deprecation if st else None
        if dep is None or dep.replaced_by is None:
            return None
        return self.view.find(dep.replaced_by, scope=self.view.path_or_none(obj))

    def live(self, obj: Any) -> tuple[Any, tuple[str, ...]]:
        """Follow replacements from a deprecated object to a live one. Returns
        (live object or None, notes naming what was replaced)."""
        notes: list[str] = []
        seen: set[int] = set()
        cur = obj
        while cur is not None and self.is_dead(cur) and id(cur) not in seen and len(seen) < 8:
            seen.add(id(cur))
            st = self.of(cur)
            repl = self.replacement(cur)
            name = self.view.path_or_none(cur) or getattr(cur, "name", "?")
            if repl is None:
                why = st.lifecycle.deprecation.reason if st and st.lifecycle.deprecation else None
                notes.append(f"{name} is {self.status(cur).value} with no replacement"  # type: ignore[union-attr]
                             + (f" ({why})" if why else ""))
                return None, tuple(notes)
            notes.append(f"{name} is {self.status(cur).value}; use {self.view.path_or_none(repl) or repl.name}")  # type: ignore[union-attr]
            cur = repl
        return cur, tuple(notes)


class LineageGraph:
    """The one lineage graph: LineageEdges whose ends are canonical catalog
    paths. ``node_of`` lifts a column or member to the table or model it
    belongs to, so fan-out is counted between tables, once per reader."""

    def __init__(self, edges: Iterable[LineageEdge], node_of: Callable[[str], str]):
        self.edges = tuple(edges)
        self.node_of = node_of
        self._down: dict[str, set[str]] = {}
        self._up: dict[str, set[str]] = {}
        for e in self.edges:
            self._down.setdefault(e.source.ref, set()).add(e.target.ref)
            self._up.setdefault(e.target.ref, set()).add(e.source.ref)

    def downstream(self, path: str) -> set[str]:
        """Direct readers of ``path`` (as written on the edges)."""
        return set(self._down.get(path, ()))

    def upstream_closure(self, path: str) -> set[str]:
        """Everything ``path`` is built from, transitively."""
        out: set[str] = set()
        stack = [path]
        while stack:
            for u in self._up.get(stack.pop(), ()):
                if u not in out:
                    out.add(u)
                    stack.append(u)
        return out

    def fan_out(self, table: str) -> int:
        """Distinct tables, models and consumers that read ``table`` directly
        (column edges lifted to their tables; self references dropped)."""
        readers = {self.node_of(t) for e in self.edges if self.node_of(e.source.ref) == table
                   for t in (e.target.ref,)}
        return len(readers - {table})


class CatalogView:
    """Knowledge-side reads over a ``facade.Catalog`` (see the section
    comment above). Build one per catalog; ``view_of(catalog)`` caches it."""

    def __init__(self, catalog: Any):
        self.cat = catalog
        self.roots: tuple[Any, ...] = (catalog.doc, *tuple(getattr(catalog, "attachments", ()) or ()))
        self.objs: dict[str, Any] = {}
        self._path_by_id: dict[int, str] = {}
        for path, obj in catalog.unstable.objects():
            self.objs.setdefault(path, obj)
            self._path_by_id.setdefault(id(obj), path)
        self.holders: list[tuple[str, Any]] = list(catalog.unstable.holders())
        self.book = StewardshipBook(self)
        self._identity: dict[str, str] = {}
        self._copy_of_relation: dict[str, str] | None = None
        self._producer: dict[str, str] | None = None
        self._roles: dict[str, list[tuple[str, Any]]] | None = None
        self._graph: LineageGraph | None = None
        self._refcounts: dict[str, int] | None = None
        self._governed: dict[str, Any] = {}
        self._listed_layers: dict[str, str] | None = None

    # -- basic reads ---------------------------------------------------------
    def collect(self, name: str) -> tuple[Any, ...]:
        """One collection (``glossary``, ``access_policies`` ...) across every root."""
        return tuple(x for r in self.roots for x in (getattr(r, name, None) or ()))

    def find(self, ref: Any, role: str | None = None, scope: str | None = None) -> Any:
        """The object a reference names, or None (exact resolution only)."""
        if ref is None:
            return None
        try:
            return self.cat.resolve(ref, role, scope)
        except LookupError:
            if scope is not None:
                try:
                    return self.cat.resolve(ref, role)
                except LookupError:
                    return None
            return None

    def path_or_none(self, obj: Any) -> str | None:
        return self._path_by_id.get(id(obj)) if obj is not None else None

    def parent_path(self, path: str) -> str | None:
        """The enclosing object's catalog path (catalog paths nest by dots)."""
        while "." in path:
            path = path.rsplit(".", 1)[0]
            if path in self.objs:
                return path
        return None

    # -- identity ------------------------------------------------------------
    def _index_copies(self) -> None:
        copies: dict[str, str] = {}
        producer: dict[str, str] = {}
        for path, obj in self.objs.items():
            if plays(obj, "DataAsset"):
                rel = self.find(getattr(obj, "produces", None) or getattr(obj, "relation", None), "Relation", path)
                rp = self.path_or_none(rel)
                if rp is not None:
                    producer.setdefault(rp, path)
        for path, obj in self.objs.items():
            if plays(obj, "DerivedArtifact"):
                mat = self.path_or_none(self.find(getattr(obj, "materialized_as", None), "Relation", path))
                if mat is not None:
                    copies.setdefault(mat, path)
                built = self.find(getattr(obj, "built_by", None), "DataAsset", path)
                if built is not None:
                    rel = self.find(getattr(built, "produces", None) or getattr(built, "relation", None), "Relation",
                                    self.path_or_none(built))
                    rp = self.path_or_none(rel)
                    if rp is not None:
                        copies.setdefault(rp, path)
        self._copy_of_relation, self._producer = copies, producer

    def producer_of(self, relation_path: str) -> str | None:
        """The asset (transformation model, source table ...) that produces a relation."""
        if self._producer is None:
            self._index_copies()
        return self._producer.get(relation_path)  # type: ignore[union-attr]

    def identity(self, path: str, _seen: frozenset[str] = frozenset()) -> str:
        """The canonical path an agent resolves to for ``path``: a relation
        for the asset that produces it; the canonical source for a copy (or
        the relation storing a copy); otherwise ``path`` itself."""
        if path in self._identity:
            return self._identity[path]
        if self._copy_of_relation is None:
            self._index_copies()
        obj = self.objs.get(path)
        out = path
        if obj is not None and path not in _seen:
            seen = _seen | {path}
            if plays(obj, "DerivedArtifact"):
                src = self.path_or_none(self.find(obj.derived_from, "DerivationSource", path))
                out = self.identity(src, seen) if src else path
            elif plays(obj, "DataAsset"):
                rel = self.path_or_none(self.find(getattr(obj, "produces", None) or getattr(obj, "relation", None),
                                                  "Relation", path))
                out = self.identity(rel, seen) if rel else path
            elif path in self._copy_of_relation:  # type: ignore[operator]
                out = self.identity(self._copy_of_relation[path], seen)  # type: ignore[index]
        self._identity[path] = out
        return out

    def is_copy(self, path: str) -> bool:
        """True for a derived artifact and for the relation that stores one."""
        obj = self.objs.get(path)
        if obj is not None and plays(obj, "DerivedArtifact"):
            return True
        if self._copy_of_relation is None:
            self._index_copies()
        return path in self._copy_of_relation  # type: ignore[operator]

    def stewardship_of(self, path: str) -> Stewardship | None:
        """Merged stewardship of a relation: its own, else its producer's."""
        obj = self.objs.get(path)
        st = self.book.of(obj) if obj is not None else None
        if st is None:
            prod = self.producer_of(path)
            st = self.book.of(self.objs[prod]) if prod else None
        return st

    def status_of(self, path: str) -> LifecycleStatus | None:
        obj = self.objs.get(path)
        if obj is not None and self.book.of(obj) is not None:
            return self.book.status(obj)
        prod = self.producer_of(path)
        return self.book.status(self.objs[prod]) if prod else None

    # -- layer ---------------------------------------------------------------
    def layer_of(self, path: str) -> str | None:
        """The declared layer (LayerKind or medallion value) of a relation,
        by the same rule as ``engineering.layer_of``: the relation's own, else
        the layer of the schema holding it (the warehouse layer that lists the
        schema, else the schema's own ``layer``), else the layer declared on
        the asset that produces it."""
        chain: list[str] = [path]
        p = self.parent_path(path)
        while p is not None:
            chain.append(p)
            p = self.parent_path(p)
        prod = self.producer_of(path)
        if prod:
            chain.append(prod)
        if self._listed_layers is None:
            listed: dict[str, str] = {}
            for path, obj in self.objs.items():
                if getattr(obj, "kind", None) == "warehouse_layer":
                    v = getattr(obj, "layer", None) or getattr(obj, "medallion", None)
                    for ref in getattr(obj, "schemas", ()) or ():
                        sp = self.path_or_none(self.find(ref, "Schema", path))
                        if sp is not None and v is not None:
                            listed.setdefault(sp, getattr(v, "value", v))
            self._listed_layers = listed
        for c in chain:
            if c in self._listed_layers:
                return self._listed_layers[c]
            obj = self.objs.get(c)
            for attr in ("layer", "medallion"):
                v = getattr(obj, attr, None)
                if v is not None and not isinstance(v, (Ref, BaseModel)):
                    return getattr(v, "value", v)
        return None

    # -- grain ---------------------------------------------------------------
    def _index_roles(self) -> None:
        roles: dict[str, list[tuple[str, Any]]] = {}
        for path, obj in self.objs.items():
            if plays(obj, "DimensionalRole") and getattr(obj, "relation", None) is not None:
                target = self.find(obj.relation, "Dataset", path)
                tp = self.path_or_none(target)
                if tp is None:
                    continue
                rel = self.path_or_none(self.find(getattr(target, "produces", None) or getattr(target, "relation", None),
                                                  "Relation", tp)) if plays(target, "DataAsset") else tp
                roles.setdefault(rel or tp, []).append((path, obj))
        self._roles = roles

    def grain_of(self, path: str) -> GrainSpec | None:
        """The declared grain of a relation, from the dimensional role it
        plays (fact table first, then aggregate, then dimension), with grain
        columns translated to entities through the role's dimension usages.
        None when no role declares it."""
        if self._roles is None:
            self._index_roles()
        roles = self._roles.get(path, [])  # type: ignore[union-attr]
        order = {"fact_table": 0, "aggregate_table": 1, "dimension_table": 2}
        for rpath, role in sorted(roles, key=lambda r: order.get(getattr(r[1], "kind", ""), 9)):
            kind = getattr(role, "kind", "")
            if kind == "dimension_table":
                ent = getattr(role, "entity", None)
                return GrainSpec(entities=(ent,) if ent else (), statement=None) if ent else None
            grain = getattr(role, "grain", None)
            if grain is None:
                continue
            mapping: dict[str, Any] = {}
            reachable: list[str] = []
            for u in getattr(role, "dimensions", ()):
                dim = self.find(u.dimension, "DimensionTable", rpath)
                ent = getattr(dim, "entity", None)
                if ent:
                    reachable.append(ent)
                    for col in u.foreign_key:
                        mapping[col] = ent
            snap_col = getattr(role, "snapshot_column", None)
            if snap_col:
                mapping[snap_col] = None
            snapshot = getattr(getattr(role, "fact_kind", None), "value", None) == "periodic_snapshot"
            if kind == "aggregate_table":
                base = self.find(getattr(role, "base_fact", None), "FactTable", rpath)
                snapshot = getattr(getattr(base, "fact_kind", None), "value", None) == "periodic_snapshot"
            ents = []
            for r in getattr(grain, "entities", ()):
                e = self.find(r, "Entity", rpath)
                ents.append(getattr(e, "name", None) or r.ref)
            tg = getattr(grain, "time_grain", None) or getattr(role, "snapshot_period", None)
            spec = GrainSpec.from_table_grain(grain, reachable, entity_of_column=mapping, snapshot=snapshot,
                                              time_grain=tg)
            if ents:
                spec = spec.model_copy(update={"entities": tuple(ents),
                                               "reachable": tuple(x for x in spec.reachable if x not in ents)})
            return spec
        return None

    def grain_statement(self, path: str) -> str | None:
        """The documented grain in words (Stewardship.documentation.grain), if any."""
        st = self.stewardship_of(path)
        return st.documentation.grain if st is not None and st.documentation is not None else None

    # -- lineage -------------------------------------------------------------
    def node_of(self, path: str) -> str:
        """Lift a column or member path to the table or model holding it."""
        p: str | None = path
        while p is not None:
            obj = self.objs.get(p)
            if obj is not None and (plays(obj, "Relation") or plays(obj, "DataAsset")
                                    or getattr(obj, "kind", None) in ("semantic_model", "semantic_view")
                                    or (plays(obj, "LineageProcess") and not plays(obj, "Field"))):
                return self.identity(p) if not self.is_copy(p) else p
            p = self.parent_path(p)
        return path

    def lineage_graph(self) -> LineageGraph:
        """The one lineage graph (see ``lineage_graph``). The declared project
        graph comes from ``Catalog.lineage_graph()`` (the dbt DAG, read once,
        by the facade); this adds what that graph does not carry: stored edges
        with their transformation kind and origin, copies, and semantic models
        reading their table."""
        if self._graph is not None:
            return self._graph
        edges: list[LineageEdge] = []
        seen: set[tuple[str, str]] = set()

        def add(src: str | None, tgt: str | None, how: TransformationKind, origin: str, via: str | None = None) -> None:
            if not src or not tgt or src == tgt or (src, tgt) in seen:
                return
            seen.add((src, tgt))
            edges.append(LineageEdge(source=src, target=tgt, transformation=how, origin=origin,  # type: ignore[arg-type]
                                     via=via))

        for scope, node in self.holders:
            if isinstance(node, LineageEdge):
                s = self.path_or_none(self.find(node.source, "LineageNode", scope))
                t = self.path_or_none(self.find(node.target, "LineageNode", scope))
                add(s and self._canon_end(s), t and self._canon_end(t), node.transformation, node.origin)
        built = getattr(self.cat, "lineage_graph", None)
        declared = list(built()) if callable(built) else None
        for up, down, via in declared or ():
            if via != "lineage_edge":   # stored edges were read above, with their kind and origin
                add(self._canon_end(up) if up in self.objs else up,
                    self._canon_end(down) if down in self.objs else down,
                    TransformationKind.unknown, "declared", via)
        for path, obj in self.objs.items():
            for dep in (getattr(obj, "depends_on", ()) or ()) if declared is None else ():
                if not isinstance(dep, Ref):
                    continue
                d = self.path_or_none(self.find(dep, "Dataset", path)) or self.path_or_none(self.find(dep, None, path))
                me = path if not plays(obj, "DataAsset") else self.identity(path)
                add(d and self.identity(d), me, TransformationKind.unknown, "declared", path)
            if plays(obj, "DerivedArtifact"):
                src = self.path_or_none(self.find(obj.derived_from, "DerivationSource", path))
                mat = self.path_or_none(self.find(getattr(obj, "materialized_as", None), "Relation", path))
                add(src and self.identity(src), mat or path, TransformationKind.aggregation, "declared", path)
            source = getattr(obj, "source", None)
            if getattr(obj, "kind", None) == "semantic_model" and getattr(source, "relation", None) is not None:
                rel = self.path_or_none(self.find(source.relation, "Relation", path))
                add(rel and self.identity(rel), path, TransformationKind.semantic, "declared")
        self._graph = LineageGraph(edges, self.node_of)
        return self._graph

    def _canon_end(self, path: str) -> str:
        obj = self.objs.get(path)
        if obj is not None and (plays(obj, "Relation") or plays(obj, "DataAsset")) and not self.is_copy(path):
            return self.identity(path)
        return path

    def query_references(self) -> dict[str, int]:
        """How many stored queries reference each relation (by identity):
        table references in saved queries, plus usage observations."""
        if self._refcounts is not None:
            return self._refcounts
        counts: dict[str, int] = {}
        for scope, node in self.holders:
            if getattr(node, "kind", None) == "table_ref" and getattr(node, "path", None):
                name = ".".join(node.path)
                hit = self.find(name, "Relation", scope) or self.find(name, "Dataset", scope)
                p = self.path_or_none(hit)
                if p is not None:
                    counts[self.identity(p)] = counts.get(self.identity(p), 0) + 1
        for u in self.collect("usage"):
            p = self.path_or_none(self.find(u.target, "LineageNode"))
            if p is not None:
                counts[self.identity(p)] = counts.get(self.identity(p), 0) + u.query_count
        self._refcounts = counts
        return counts

    def signals_of(self, path: str, when: datetime) -> RankingSignals:
        """Stored RankingSignals for the relation, else signals counted from
        the catalog (query references and the lineage graph's fan-out)."""
        for s in self.collect("ranking_signals"):
            p = self.path_or_none(self.find(s.target, "LineageNode"))
            if p is not None and self.identity(p) == path:
                return s
        last = max((u.period_end for u in self.collect("usage") if u.query_count
                    and self.identity(self.path_or_none(self.find(u.target, "LineageNode")) or "") == path),
                   default=None)
        return RankingSignals(target=path, computed_at=when, query_reference_count=self.query_references().get(path, 0),
                              lineage_fan_out=self.lineage_graph().fan_out(path), last_used_at=last)

    def candidate(self, path: str, when: datetime) -> RankingCandidate:
        """Everything ranking needs about one table, read from one place each."""
        st = self.stewardship_of(path)
        status = self.status_of(path)
        repl = None
        if status in _DEAD:
            obj = self.objs.get(path)
            holder = obj if obj is not None and self.book.of(obj) is not None else self.objs.get(
                self.producer_of(path) or "")
            r = self.book.replacement(holder) if holder is not None else None
            rp = self.path_or_none(r)
            repl = self.identity(rp) if rp else None
        return RankingCandidate(ref=path, grain=self.grain_of(path), signals=self.signals_of(path, when),
                                stewardship=st, status=status, layer=self.layer_of(path), replaced_by=repl,
                                grain_statement=self.grain_statement(path))

    # -- concept resolution --------------------------------------------------
    def governed_answer(self, concept: str) -> "GovernedAnswer | None":
        """See ``governed_answer``."""
        if concept not in self._governed:
            self._governed[concept] = _governed_answer(self, concept)
        return self._governed[concept]

    def resolvers(self, *, ranking: RankingPolicy | None = None, now: datetime | None = None
                  ) -> dict[ResolutionMethod, TierResolver]:
        """The four routing handlers over this catalog."""
        when = now or datetime.now(timezone.utc)
        policies = {k: rp for rp in self.collect("ranking_policies") for k in filter(None, (rp.name, rp.id))}

        def concept_of(r: ConceptRequest) -> str:
            return r.concept or r.question

        def governed(r: ConceptRequest, step: RoutingStep) -> ResolutionHit | None:
            g = self.governed_answer(concept_of(r))
            if g is None:
                return None
            if g.answer is not None:
                objs: tuple[str, ...] = (g.answer,)
            elif g.each:
                objs = g.each
            elif g.clarify:
                objs = tuple(o.target or o.term for o in g.clarify if (o.target or o.term))
            else:
                return None
            return ResolutionHit(tier=step.tier, method=ResolutionMethod.governed_lookup, objects=objs,
                                 note=g.statement) if objs else None

        def references(r: ConceptRequest, step: RoutingStep) -> ResolutionHit | None:
            words = self._words(concept_of(r))
            hits = []
            for path, o in self.objs.items():
                if getattr(o, "kind", None) in ("verified_query", "reference_document"):
                    text = _key(" ".join(filter(None, [o.name, getattr(o, "question", None),
                                                       getattr(o, "use_when", None), *getattr(o, "paraphrases", ()),
                                                       *getattr(o, "triggers", ()), *getattr(o, "synonyms", ())])))
                    if any(_contains_words(text, w) for w in words) and not self.book.is_dead(o):
                        hits.append(path)
            return ResolutionHit(tier=step.tier, method=ResolutionMethod.reference_lookup, objects=tuple(hits),
                                 note="curated reference mentions it") if hits else None

        def candidates_for(r: ConceptRequest) -> list[RankingCandidate]:
            out = [self.candidate(p, when) for p in self.lineage_candidates(concept_of(r))]
            have = {c.ref for c in out}
            for c in list(out):   # a deprecated table brings its replacement along
                if c.replaced_by and c.replaced_by not in have and c.replaced_by in self.objs:
                    have.add(c.replaced_by)
                    out.append(self.candidate(c.replaced_by, when))
            return out

        def raw(r: ConceptRequest, step: RoutingStep) -> ResolutionHit | None:
            words = self._words(concept_of(r))
            out: list[str] = []
            for path, o in self.objs.items():
                if not getattr(o, "name", None) or self.is_copy(path):
                    continue
                text = _key(" ".join(filter(None, [o.name, getattr(o, "label", None),
                                                   getattr(o, "description", None), *getattr(o, "synonyms", ())])))
                if any(_contains_words(text, w) for w in words):
                    p = self.identity(path)
                    if p not in out:
                        out.append(p)
            return ResolutionHit(tier=step.tier, method=ResolutionMethod.raw_search, objects=tuple(out),
                                 note="text match: hints only, never an answer") if out else None

        return {ResolutionMethod.governed_lookup: governed, ResolutionMethod.reference_lookup: references,
                ResolutionMethod.ranked_lineage: ranked_lineage_resolver(candidates_for, policies, when, ranking),
                ResolutionMethod.raw_search: raw}

    def _words(self, concept: str) -> list[str]:
        """The concept plus the labels of the glossary term it names (so a
        term with no governed object still finds its tables)."""
        words = phrase_variants(concept)
        g = self.governed_answer(concept)
        term = self.find(g.term, "GlossaryTerm") if g is not None and g.term else None
        if term is not None:
            words += [_key(lab) for _k, lab in _gov.term_labels(term) if _key(lab) not in words]
        return [w for w in dict.fromkeys(words) if w]

    def lineage_candidates(self, concept: str) -> list[str]:
        """Tables whose name, label, synonyms, description words or column
        names match the concept, each as its canonical relation; copies
        never appear (they stand for their source)."""
        words = self._words(concept)
        out: list[str] = []
        for path, o in self.objs.items():
            if not (plays(o, "Relation") or plays(o, "DataAsset")) or self.is_copy(path):
                continue
            names = [_key(x) for x in (o.name, getattr(o, "label", None), *getattr(o, "synonyms", ())) if x]
            cols = [_key(c.name) for c in getattr(o, "columns", ()) if getattr(c, "name", None)]
            desc = _key(getattr(o, "description", None))
            if any(w in cols or _contains_words(desc, w) or any(_contains_words(n, w) for n in names)
                   for w in words):
                p = self.identity(path)
                tgt = self.objs.get(p)
                if tgt is not None and (plays(tgt, "Relation") or plays(tgt, "DataAsset")) and p not in out:
                    out.append(p)
        return out


def _contains_words(text: str, phrase: str) -> bool:
    return bool(phrase) and f" {phrase} " in f" {text} "


def view_of(catalog: Any) -> CatalogView:
    """The CatalogView for a catalog, built once and cached on it."""
    v = getattr(catalog, "_knowledge_view", None)
    if isinstance(v, CatalogView) and v.cat is catalog:
        return v
    v = CatalogView(catalog)
    try:
        setattr(catalog, "_knowledge_view", v)
    except (AttributeError, TypeError):
        pass
    return v


def lineage_graph(catalog: Any) -> LineageGraph:
    """THE lineage graph of a catalog: stored LineageEdges (declared, parsed,
    inferred, observed) plus the edges every catalog already implies, with
    ends resolved to canonical paths:

    - a model's ``depends_on`` (dbt ``ref``/``source``): upstream -> model's relation;
    - exposures and other consumers with ``depends_on``: upstream -> consumer;
    - a copy (rollup, extract, cache): source -> the relation storing it;
    - a semantic model's source relation: relation -> semantic model.

    The first two come from ``Catalog.lineage_graph()`` (the facade reads the
    declared project graph once). Ranking reads fan-out from this graph only."""
    return view_of(catalog).lineage_graph()


# ---------------------------------------------------------------------------
# Concept resolution: glossary, disambiguation rules, stewardship first


class ClarifyOption(BaseModel):
    """One meaning to offer when the agent must ask the user: the rule's
    alias, the glossary term, the governed object that computes it (if any)
    and when this meaning applies.

    AI fill-in guidance: transient output; quote ``when`` in the question."""

    model_config = ConfigDict(frozen=True)
    alias: str | None = None
    term: str | None = None
    target: str | None = None
    when: str | None = None


class GovernedAnswer(BaseModel):
    """How the governed sources read a concept, before any table search.

    ``answer``: the ONE governed object (path) to use, when there is one.
    ``via``: what decided it: a disambiguation rule, a glossary term or a
    semantic member's own name. ``policy``: the rule's instruction
    (use the default and say so; ask the user; answer once per meaning).
    ``statement``: the sentence the agent must include. ``clarify``: the
    meanings to ask about. ``each``: one object per meaning (answer_each).
    ``notes``: broader objects that must not be used as they are, and
    deprecated objects with their replacements.

    AI fill-in guidance: transient output; say ``statement`` in the answer."""

    model_config = ConfigDict(frozen=True)
    concept: str
    answer: str | None = None
    via: Literal["disambiguation_rule", "glossary_term", "semantic_member"]
    rule: str | None = None
    term: str | None = None
    policy: AmbiguityPolicy | None = None
    statement: str | None = None
    clarify: tuple[ClarifyOption, ...] = ()
    each: tuple[str, ...] = ()
    notes: tuple[str, ...] = ()
    status: LifecycleStatus | None = None
    certified: bool = False


def governed_answer(catalog: Any, concept: str) -> GovernedAnswer | None:
    """Read a concept the governed way, in this order:

    1. disambiguation rules whose phrases include it (the rule decides:
       default and state it, ask the user, or answer each meaning);
    2. glossary terms whose name, label, synonym or abbreviation is it
       ("GS", "DOS", "turnover"); a term leads to the object bound to it with
       an EXACT match (a broader binding is only a note: using it as is
       would over-count);
    3. semantic members whose name, label or synonym is it.

    Each step first tries the words exactly, then the singular or plural
    form. Deprecated objects never win: the answer moves to their named
    replacement, or to nothing. Among several objects, canonical beats
    certified beats the rest (effective status, annotations included).
    Returns None when nothing governed names the concept."""
    return view_of(catalog).governed_answer(concept)


def _term_targets(view: CatalogView, term: Any) -> tuple[list[Any], list[str]]:
    """(live objects bound exactly, notes) for a glossary term."""
    tpath = view.path_or_none(term)
    exact, notes = [], []
    for b in term.bindings:
        obj = view.find(b.target, "GlossaryTarget", tpath)
        if obj is None:
            continue
        p = view.path_or_none(obj)
        if b.match == _gov.MatchKind.exact:
            live, dead_notes = view.book.live(obj)
            notes += dead_notes
            if live is not None:
                exact.append(live)
        else:
            notes.append(f"{p} is a {b.match.value} match for {term.name}, not the term itself"
                         + (f": {b.note}" if b.note else ""))
    if not exact:
        for b in term.bindings:
            if b.match == _gov.MatchKind.close:
                obj = view.find(b.target, "GlossaryTarget", tpath)
                live = view.book.live(obj)[0] if obj is not None else None
                if live is not None:
                    exact.append(live)
    return exact, notes


def _best(view: CatalogView, objs: list[Any]) -> tuple[Any | None, list[Any]]:
    """The single object with the highest effective status, else (None, tied)."""
    uniq = list({id(o): o for o in objs}.values())
    if not uniq:
        return None, []
    rank = [(_STATUS_RANK.get(view.book.status(o), 0), o) for o in uniq]  # type: ignore[arg-type]
    top = max(r for r, _ in rank)
    tied = [o for r, o in rank if r == top]
    return (tied[0], []) if len(tied) == 1 else (None, tied)


def _term_note(term: Any) -> str:
    parts = []
    if term.lookback_window is not None:
        parts.append(f"trailing {term.lookback_window.quantity} {term.lookback_window.unit.value}s")
    if term.exclusions:
        parts.append("excludes " + ", ".join(term.exclusions))
    return f" ({'; '.join(parts)})" if parts else ""


def _governed_answer(view: CatalogView, concept: str) -> GovernedAnswer | None:
    rules: dict[str, list[Any]] = {}
    for r in view.collect("disambiguation_rules"):
        if view.book.is_dead(r):
            continue
        for ph in r.phrases:
            rules.setdefault(_key(ph), [])
            if r not in rules[_key(ph)]:
                rules[_key(ph)].append(r)
    terms: dict[str, list[Any]] = {}
    for t in view.collect("glossary"):
        for _k, lab in _gov.term_labels(t):
            terms.setdefault(_key(lab), [])
            if t not in terms[_key(lab)]:
                terms[_key(lab)].append(t)
    members: dict[str, list[Any]] = {}
    from . import semantic as _sem
    queryable = getattr(_sem, "QUERYABLE", None)
    for path, o in view.objs.items():
        if plays(o, "SemanticMember") and not view.is_copy(path) and (
                queryable is None or getattr(o, "visibility", None) is None or o.visibility in queryable):
            for x in (o.name, getattr(o, "label", None), *getattr(o, "synonyms", ())):
                if x:
                    members.setdefault(_key(x), []).append(o)
    variants = phrase_variants(concept)
    for index, how in ((rules, "rule"), (terms, "term"), (members, "member")):
        for v in variants:
            if v in index:
                if how == "rule":
                    return _from_rules(view, concept, index[v])
                if how == "term":
                    return _from_terms(view, concept, index[v])
                return _from_members(view, concept, index[v])
    return None


def _option(view: CatalogView, alias: str | None, target: Any, when: str | None) -> ClarifyOption:
    if isinstance(target, GlossaryTerm):
        objs, _notes = _term_targets(view, target)
        best, _tied = _best(view, objs)
        return ClarifyOption(alias=alias, term=view.path_or_none(target), target=view.path_or_none(best), when=when)
    live = view.book.live(target)[0] if target is not None else None
    return ClarifyOption(alias=alias, target=view.path_or_none(live), when=when)


def _label(view: CatalogView, opt: ClarifyOption) -> str:
    t = view.objs.get(opt.term or "") if opt.term else None
    return (getattr(t, "label", None) or getattr(t, "name", None)) if t is not None else (opt.target or opt.alias or "?")


def _from_rules(view: CatalogView, concept: str, rules: list[Any]) -> GovernedAnswer:
    if len(rules) > 1:   # one phrase claimed by two rules: never guess
        opts = tuple(_option(view, c.alias, view.find(c.target, "DisambiguationTarget", view.path_or_none(r)), c.when)
                     for r in rules for c in r.candidates)
        return GovernedAnswer(concept=concept, via="disambiguation_rule", rule=", ".join(r.name for r in rules),
                              policy=AmbiguityPolicy.ask_user, clarify=opts,
                              statement=f'"{concept}" is claimed by several disambiguation rules; ask which meaning.',
                              notes=("conflicting disambiguation rules; fix the glossary",))
    r = rules[0]
    rpath = view.path_or_none(r)
    opts = tuple(_option(view, c.alias, view.find(c.target, "DisambiguationTarget", rpath), c.when)
                 for c in r.candidates)
    names = ", ".join(f"{_label(view, o)} ({o.alias})" for o in opts)
    if r.on_ambiguity == AmbiguityPolicy.ask_user or r.default is None:
        return GovernedAnswer(concept=concept, via="disambiguation_rule", rule=r.name, policy=AmbiguityPolicy.ask_user,
                              clarify=opts, statement=f'"{concept}" is ambiguous: ask the user which meaning ({names}).')
    if r.on_ambiguity == AmbiguityPolicy.answer_each:
        each = tuple(o.target for o in opts if o.target)
        return GovernedAnswer(concept=concept, via="disambiguation_rule", rule=r.name, policy=AmbiguityPolicy.answer_each,
                              clarify=opts, each=each,
                              statement=f'"{concept}" has several meanings; answer once for each ({names}).')
    chosen = next(o for o in opts if o.alias == r.default)
    others = [f"{_label(view, o)} when {o.when}" for o in opts if o is not chosen]
    obj = view.objs.get(chosen.target or "")
    term = view.objs.get(chosen.term or "") if chosen.term else None
    stmt = (f'"{concept}" was read as {_label(view, chosen)} ({chosen.target}), the stated default; '
            f'say so in the answer.' + (_term_note(term) if term is not None else ""))
    return GovernedAnswer(concept=concept, answer=chosen.target, via="disambiguation_rule", rule=r.name,
                          term=chosen.term, policy=AmbiguityPolicy.use_default_and_state, statement=stmt,
                          clarify=opts, notes=tuple(f"other meaning: {o}" for o in others),
                          status=view.book.status(obj) if obj is not None else None,
                          certified=obj is not None and view.book.is_certified(obj))


def _from_terms(view: CatalogView, concept: str, terms: list[Any]) -> GovernedAnswer:
    live_terms = []
    notes: list[str] = []
    for t in terms:
        lt, n = view.book.live(t)
        notes += n
        if lt is not None and lt not in live_terms:
            live_terms.append(lt)
    if len(live_terms) != 1:
        opts = tuple(_option(view, None, t, t.definition) for t in live_terms)
        return GovernedAnswer(concept=concept, via="glossary_term", policy=AmbiguityPolicy.ask_user, clarify=opts,
                              notes=tuple(notes) + (("one label names several glossary terms",) if opts else ()),
                              statement=(f'"{concept}" names several glossary terms; ask which.' if opts else None))
    term = live_terms[0]
    objs, tnotes = _term_targets(view, term)
    notes += tnotes
    best, tied = _best(view, objs)
    tpath = view.path_or_none(term)
    if best is None and tied:
        opts = tuple(ClarifyOption(term=tpath, target=view.path_or_none(o)) for o in tied)
        return GovernedAnswer(concept=concept, via="glossary_term", term=tpath, policy=AmbiguityPolicy.ask_user,
                              clarify=opts, notes=tuple(notes),
                              statement=f'"{concept}" ({term.name}) is computed by several objects of equal standing; ask which.')
    if best is None:
        return GovernedAnswer(concept=concept, via="glossary_term", term=tpath, notes=tuple(notes) + (
            f"glossary term {term.name} has no governed object: {term.definition}",))
    path = view.path_or_none(best)
    label = term.label or term.name
    return GovernedAnswer(concept=concept, answer=path, via="glossary_term", term=tpath,
                          statement=f'"{concept}" is the glossary term {label}; use {path}.' + _term_note(term),
                          notes=tuple(notes), status=view.book.status(best), certified=view.book.is_certified(best))


def _from_members(view: CatalogView, concept: str, objs: list[Any]) -> GovernedAnswer:
    notes: list[str] = []
    live = []
    for o in objs:
        lo, n = view.book.live(o)
        notes += n
        if lo is not None:
            live.append(lo)
    best, tied = _best(view, live)
    if best is None:
        return GovernedAnswer(concept=concept, via="semantic_member", policy=AmbiguityPolicy.ask_user if tied else None,
                              clarify=tuple(ClarifyOption(target=view.path_or_none(o)) for o in tied),
                              notes=tuple(notes),
                              statement=f'"{concept}" names several members of equal standing; ask which.' if tied else None)
    path = view.path_or_none(best)
    return GovernedAnswer(concept=concept, answer=path, via="semantic_member", notes=tuple(notes),
                          status=view.book.status(best), certified=view.book.is_certified(best))


def resolve_in_catalog(catalog: Any, concept: str, *, asked_grain: GrainSpec | None = None,
                       principal: str | None = None, attributes: Mapping[str, Iterable[Any]] | None = None,
                       routing: SourceRoutingPolicy | None = None, ranking: RankingPolicy | None = None,
                       now: datetime | None = None, time_window: str | None = None) -> Resolution:
    """Which object means ``concept``, for this user? The whole answer path:

    1. the routing policy: ``routing``, else the catalog's only routing
       policy, else ``DEFAULT_SOURCE_ROUTING``;
    2. semantic layer step: glossary, disambiguation rules and stewardship
       first (``governed_answer``), so "revenue" is net sales (stated as the
       default), "customers" asks the user, "GS" is gross sales;
    3. curated references, then ranked lineage (grain, layer, trust, the one
       lineage graph), then raw search (hints only);
    4. when ``principal`` is given, the access policies applied to the
       answer (``answer_access``): row filters bound to the user's
       attributes, masks, and whether only SQL may be returned.

    The facade's ``Catalog.resolve_concept`` calls this and converts the
    result to its stable answer objects."""
    view = view_of(catalog)
    docs_policies = view.collect("routing_policies")
    policy = routing or (docs_policies[0] if len(docs_policies) == 1 else DEFAULT_SOURCE_ROUTING)
    request = ConceptRequest(question=concept, concept=concept, grain=asked_grain, principal=principal,
                             time_window=time_window)
    res = resolve_concept(request, view.resolvers(ranking=ranking, now=now), policy)
    governed = view.governed_answer(concept)
    access = None
    if principal is not None and res.hit is not None:
        paths = (governed.answer,) if governed is not None and governed.answer else res.hit.objects[:1]
        access = answer_access(catalog, principal, paths, attributes=attributes)
    return res.model_copy(update={"governed": governed, "access": access})


# ---------------------------------------------------------------------------
# Access at answer time


class AppliedMask(BaseModel):
    """One mask the answer must apply: which policy, on which column or
    field, with which masking method, and whether the method fits the
    target's type family (if it does not, the value is withheld instead).

    AI fill-in guidance: transient output."""

    model_config = ConfigDict(frozen=True)
    policy: str
    target: str
    strategy: str
    family: str | None = None
    output_family: str | None = Field(default=None, description="Type family of the masked value (a hash is a string).")
    field_path: tuple[str, ...] = ()
    fits: bool = True


class AnswerAccess(BaseModel):
    """What one user may get for one answer, after every access policy:

    ``allowed`` False: a deny (or a member grant that leaves the answer out)
    applies; say so and stop. ``disclosure``: the strictest mode; with
    ``sql_only`` the agent returns the SQL (row filters already in it) for
    the user to run under their own rights, never the results.
    ``row_filters``: predicates with the user's attribute values put in,
    all of them applied together (AND). ``masks``: masking to apply to
    returned columns. ``warnings``: things to review that are not enforced,
    such as personal data flowing in through lineage without a policy here.

    AI fill-in guidance: transient output; record ``disclosure`` in the provenance."""

    model_config = ConfigDict(frozen=True, arbitrary_types_allowed=True)
    principal: str
    targets: tuple[str, ...] = ()
    allowed: bool = True
    denied_reason: str | None = None
    disclosure: DisclosureMode = DisclosureMode.full_results
    sql_only: bool = False
    return_results: bool = True
    row_filters: tuple[_gov.BoundRowFilter, ...] = ()
    row_filter_combine: Literal["and"] = "and"
    masks: tuple[AppliedMask, ...] = ()
    conditional: tuple[str, ...] = ()
    redirect_to: str | None = None
    message: str | None = None
    policies: tuple[str, ...] = ()
    warnings: tuple[str, ...] = ()

    def where_sql(self) -> str | None:
        """The row filters as one SQL condition (AND), or None when there are none."""
        parts = [f.sql or "FALSE" for f in self.row_filters]
        return " AND ".join(f"({p})" for p in parts) if parts else None


def access_targets(view: CatalogView, paths: Iterable[str]) -> set[str]:
    """Everything an answer touches, for matching policies: the objects
    themselves and what holds them (model, project, schema), the relation a
    semantic model reads and the columns its expressions use, every column
    of an answered table, and the table of an answered column."""
    out: set[str] = set()
    for p in paths:
        obj = view.objs.get(p)
        if obj is None:
            continue
        chain = [p]
        q = view.parent_path(p)
        while q is not None:
            chain.append(q)
            q = view.parent_path(q)
        out.update(chain)
        model_path = next((c for c in chain if getattr(view.objs[c], "kind", None) == "semantic_model"), None)
        if model_path is not None:
            model = view.objs[model_path]
            rel = view.find(getattr(getattr(model, "source", None), "relation", None), "Relation", model_path)
            rp = view.path_or_none(rel)
            if rp is not None:
                out.add(rp)
                prod = view.producer_of(rp)
                if prod:
                    out.add(prod)
                used = {n.column for n in _gov.walk_models(obj) if getattr(n, "kind", None) == "column_ref"}
                for c in getattr(rel, "columns", ()):
                    if c.name in used:
                        cp = view.path_or_none(c)
                        if cp:
                            out.add(cp)
        rel_obj = obj if plays(obj, "Relation") else (view.find(getattr(obj, "produces", None) or getattr(
            obj, "relation", None), "Relation", p) if plays(obj, "DataAsset") else None)
        if rel_obj is not None:
            rp = view.path_or_none(rel_obj)
            if rp:
                out.add(rp)
            for c in getattr(rel_obj, "columns", ()):
                cp = view.path_or_none(c)
                if cp:
                    out.add(cp)
    return out


def answer_access(catalog: Any, principal: str, paths: Iterable[str], *,
                  attributes: Mapping[str, Iterable[Any]] | None = None) -> AnswerAccess:
    """Apply every access policy to one answer for one user, at answer time.

    ``paths`` are the objects the answer uses (catalog paths); ``attributes``
    are user-attribute values from the identity provider at query time
    (keyed by attribute name or id), added to the static values on the
    principal and its groups. Policy targets are resolved exactly and
    expanded through what the answer touches (``access_targets``), so a row
    filter on a semantic model applies to its measures, and a mask on a
    column applies when a measure or dimension reads that column.

    Lineage is only used for WARNINGS: a target built from a column marked
    as personal data, with no policy of its own, is reported for review,
    not blocked."""
    view = view_of(catalog)
    paths = tuple(paths)
    targets = access_targets(view, paths)
    policies = view.collect("access_policies")
    principals = view.collect("principals")
    attrs = view.collect("user_attributes")

    def resolve_target(ref: Ref, policy: AccessPolicy) -> str | None:
        return view.path_or_none(view.find(ref, None, view.path_or_none(policy)))

    decision = _gov.effective_access(principal, targets, policies, principals, resolve_target=resolve_target)
    who = _gov.expand_principals(principal, principals)
    allowed, reason = not decision.denied, ("a deny policy applies" if decision.denied else None)
    applied: list[str] = list(decision.row_filters) + list(decision.masks)
    for p in policies:
        if not p.enabled or not isinstance(p.rule, _gov.MemberGrantRule):
            continue
        if (p.principals and not who & {r.ref for r in p.principals}) or who & {r.ref for r in p.except_principals}:
            continue
        scope = {resolve_target(r, p) for r in p.applies_to}
        if scope and not scope & targets:
            continue
        granted = {resolve_target(r, p) for r in p.rule.allowed_members}
        asked = [x for x in paths if plays(view.objs.get(x), "SemanticMember")]
        missing = [x for x in asked if x not in granted]
        applied.append(p.name)
        if missing:
            allowed, reason = False, f"{p.name} grants only listed members; not granted: {', '.join(missing)}"
    values: dict[str, tuple[Any, ...]] = dict(_gov.attribute_values_of(principal, principals))
    for k, v in (attributes or {}).items():
        values[k] = tuple(v)
    by_name = {p.name: p for p in policies}
    filters = tuple(_gov.bind_row_filter(by_name[n], values, attrs,
                                         resolve=lambda r, role: view.cat.resolve(r, role))
                    for n in decision.row_filters)
    masks: list[AppliedMask] = []
    masked_targets: set[str] = set()
    for n in decision.masks:
        p = by_name[n]
        for t in p.rule.targets:  # type: ignore[union-attr]
            tp = resolve_target(t, p)
            if tp is None or tp not in targets:
                continue
            dt = getattr(view.objs.get(tp), "data_type", None)
            fam = getattr(dt, "family", None)
            fits = fam is None or p.rule.strategy.accepts(fam)  # type: ignore[union-attr]
            out_fam = p.rule.strategy.output_family(fam)  # type: ignore[union-attr]
            masks.append(AppliedMask(policy=n, target=tp, strategy=p.rule.strategy.kind,  # type: ignore[union-attr]
                                     family=getattr(fam, "value", None), output_family=getattr(out_fam, "value", out_fam),
                                     field_path=p.rule.field_path, fits=fits))  # type: ignore[union-attr]
            masked_targets.add(tp)
    warnings = pii_lineage_warnings(view, targets, masked_targets)
    mode = decision.disclosure
    sql_only = mode == DisclosureMode.sql_only
    return AnswerAccess(principal=principal, targets=tuple(sorted(targets)), allowed=allowed, denied_reason=reason,
                        disclosure=mode, sql_only=sql_only,
                        return_results=allowed and mode in (DisclosureMode.full_results, DisclosureMode.aggregates_only),
                        row_filters=filters, masks=tuple(masks), conditional=decision.conditional,
                        redirect_to=decision.redirect_to, message=decision.message,
                        policies=tuple(dict.fromkeys(applied)), warnings=warnings)


def pii_lineage_warnings(view: CatalogView, targets: Iterable[str], masked: Iterable[str] = ()) -> tuple[str, ...]:
    """Warnings only (not enforcement): a target that is built, through the
    lineage graph, from something classified as personal data, while the
    target itself carries no personal-data classification and no mask.
    Whether such flows should be blocked automatically is left open."""
    graph = view.lineage_graph()
    masked = set(masked)
    out: list[str] = []
    for t in sorted(set(targets)):
        if t in masked:
            continue
        st = view.book.of(view.objs.get(t))
        if st is not None and st.classification.pii:
            continue
        for u in sorted(graph.upstream_closure(t)):
            ust = view.book.of(view.objs.get(u))
            if ust is not None and ust.classification.pii:
                out.append(f"{t} is built from {u}, which holds personal data "
                           f"({', '.join(x.value for x in ust.classification.pii)}); no policy covers {t}: review")
                break
    return tuple(out)


# ---------------------------------------------------------------------------
# Guidance pack: fill-in guidance emitted from the model classes


_GUIDE_RE = re.compile(r"AI fill-in guidance:\s*(.+?)(?:\n\s*\n|$)", re.S)


def _doc_parts(cls: type) -> tuple[str, str | None]:
    doc = inspect.getdoc(cls) or ""
    summary = doc.split("\n\n", 1)[0].strip()
    m = _GUIDE_RE.search(doc)
    guidance = " ".join(m.group(1).split()) if m else None
    if summary.startswith("AI fill-in guidance:"):
        summary = ""
    return " ".join(summary.split()), guidance


def _type_text(annotation: Any) -> str:
    text = repr(annotation) if not isinstance(annotation, type) else annotation.__name__
    text = re.sub(r"typing\.|canonical_model\.[a-z_]+\.|<class '([^']+)'>", lambda m: m.group(1) or "", text)
    text = re.sub(r"Annotated\[(.+?), (?:AfterValidator|FieldInfo|NoDuplicates|_no_duplicates)[^\]]*\]", r"\1", text)
    return text


def class_guidance(cls: type[BaseModel]) -> dict[str, Any]:
    """Guidance for one class: summary, class guidance line, and per field
    its type, whether required, description, guidance markers and link."""
    summary, guidance = _doc_parts(cls)
    fields = []
    approval = []
    for name, info in cls.model_fields.items():
        if name in ("kind", "extensions"):
            continue
        extra = info.json_schema_extra if isinstance(info.json_schema_extra, dict) else {}
        entry: dict[str, Any] = {"name": name, "type": _type_text(info.annotation), "required": info.is_required()}
        if info.description:
            entry["description"] = info.description
        for key, out_key in (("x-ai-guidance", "guidance"), ("x-infer-from", "infer_from")):
            if key in extra:
                entry[out_key] = extra[key]
        if extra.get("x-human-approval"):
            entry["human_approval"] = True
            approval.append(name)
        if "x-link" in extra:
            entry["link"] = dict(extra["x-link"])  # type: ignore[arg-type]
        fields.append(entry)
    kind_field = cls.model_fields.get("kind")
    out: dict[str, Any] = {"class": cls.__name__, "kind": kind_field.default if kind_field else None,
                           "summary": summary, "guidance": guidance, "fields": fields}
    if approval:
        out["human_approval_fields"] = approval
    return out


def _fillable_classes(modules: Iterable[Any]) -> list[type[BaseModel]]:
    seen: dict[str, type[BaseModel]] = {}
    for mod in modules:
        for _, obj in inspect.getmembers(mod, inspect.isclass):
            if (issubclass(obj, BaseModel) and "kind" in getattr(obj, "model_fields", {})
                    and not obj.__dict__.get("cam_base_class", False) and obj.__module__ == mod.__name__):
                seen[obj.__name__] = obj
    return list(seen.values())


def guidance_pack(classes: Iterable[type[BaseModel]] | None = None, *, modules: Iterable[Any] = ()) -> dict[str, Any]:
    """Everything an AI in the studio needs to fill the model in: per-class
    guidance (from docstrings and field markers, the single source) plus
    the global rules (source routing, lifecycle, certification, disclosure).
    Default classes: every fillable class of ``stewardship``, ``governance`` and ``knowledge``
    plus those of ``modules`` (pass ``semantic``, ``physical`` ... to cover
    the whole model). JSON-serialisable."""
    import sys
    if classes is None:
        from . import stewardship as _stew
        mods = [_stew, _gov, sys.modules[__name__], *modules]
        classes = _fillable_classes(mods)
    entries = sorted((class_guidance(c) for c in classes), key=lambda e: e["class"])
    return {
        "pack": "cam-fill-in-guidance",
        "classes": entries,
        "rules": {
            "source_routing": [{"tier": s.tier.value, "rank": SOURCE_TIER_RANK[s.tier],
                                "method": s.effective_method.value, "instruction": s.instruction,
                                "move_on_when": s.move_on_when} for s in DEFAULT_SOURCE_ROUTING.steps],
            "fallback_ranking": ("When the semantic layer and references do not cover a question, rank upstream "
                                 "tables by query references, lineage fan-out, usage recency and trust; never pick "
                                 "a deprecated table (use its replacement) or one whose grain cannot answer."),
            "shift_left": ("Place each quality check at the earliest stage where its columns exist "
                           f"({', '.join(st.value for st in _gov.CheckStage)}); critical assets need "
                           "freshness and completeness checks before mart."),
            "lifecycle_transitions": {k.value: sorted(v.value for v in vs) for k, vs in LIFECYCLE_TRANSITIONS.items()},
            "certification": ("certified and canonical objects need an owner and an approval by a human; "
                              "AI-drafted definitions need a dated human approval made after drafting; "
                              "an AI never sets owner, certification or approvals."),
            "authorship": ("Mark text you draft as ai_drafted with your model id. Humans own definitions "
                           "(expressions, filters, grain, lookbacks, exclusions); you may draft documentation."),
            "disclosure_modes": [m.value for m in DisclosureMode],
        },
    }


def instance_guidance(obj: BaseModel) -> dict[str, Any]:
    """Class guidance for ``obj`` with its instance-level override
    (``stewardship.documentation.fill_in_guidance``) merged in."""
    out = class_guidance(type(obj))
    st = getattr(obj, "stewardship", None)
    doc = st.documentation if isinstance(st, Stewardship) else None
    if doc and doc.fill_in_guidance:
        out["instance_guidance"] = doc.fill_in_guidance.model_dump(mode="json", exclude_defaults=True)
    if doc and doc.agent_instructions:
        out["agent_instructions"] = doc.agent_instructions
    return out


def annotate_schema(schema: dict[str, Any], classes: Iterable[type[BaseModel]] | None = None) -> dict[str, Any]:
    """Add ``x-ai-guidance`` to each class definition of a JSON Schema
    (``$defs``) from its docstring line, so non-Python tools see it too.
    Returns a new dict."""
    import copy
    import sys
    out = copy.deepcopy(schema)
    classes = list(classes) if classes is not None else _fillable_classes([_gov, sys.modules[__name__]])
    by_name = {c.__name__: c for c in classes}
    for name, d in out.get("$defs", {}).items():
        cls = by_name.get(name)
        if cls is not None:
            _, g = _doc_parts(cls)
            if g:
                d["x-ai-guidance"] = g
    return out


def render_guidance_markdown(pack: dict[str, Any]) -> str:
    """The pack as markdown, for a prompt or a skill file."""
    lines = ["# How to fill in the canonical model", "", "## Rules", ""]
    r = pack["rules"]
    lines.append("Source routing, most trusted first: " + " > ".join(s["tier"] for s in r["source_routing"]) + ".")
    lines += [f"- {r['certification']}", f"- {r['authorship']}", ""]
    for c in pack["classes"]:
        lines += [f"## {c['class']} (`{c['kind']}`)", "", c["summary"]]
        if c.get("guidance"):
            lines += ["", f"Guidance: {c['guidance']}"]
        if c.get("human_approval_fields"):
            lines += ["", "Needs a person's approval: " + ", ".join(c["human_approval_fields"])]
        lines.append("")
        for f in c["fields"]:
            bits = [f"`{f['name']}`", "required" if f["required"] else "optional"]
            if f.get("guidance"):
                bits.append(f["guidance"])
            elif f.get("description"):
                bits.append(f["description"])
            lines.append("- " + ": ".join([bits[0], ", ".join(bits[1:])]))
        lines.append("")
    return "\n".join(lines)
