"""Stewardship: the one composed metadata part every governed object carries.

Kept apart from ``governance`` so that every layer,
including ``sql`` (a saved ``Query`` is governed), can compose it without an
import cycle: this module imports only ``core``. ``governance`` re-exports every
name here, so ``governance.Stewarded`` and ``governance.Stewardship`` keep working.

Contents: source tiers (the trust vocabulary), the lifecycle (which states
an object can be in and which moves between them are allowed), authorship and
approvals, classification, documentation for humans and AI, the freshness
promise, criticality, the ``Stewardship`` part, the one-field trait
``Stewarded`` that replaces the v2 mixins Owned/Certifiable/Classified/Tagged/
Governed, and the migration helpers (``migrate_v2_governance``,
``migrate_v3_stewardship``).

Trust is read in ONE place: ``effective_status(obj, stewardship)``. A status
of certified or canonical only counts while the latest human review decision
is an approval by someone other than the drafter and that approval still
matches the definition (its version and content hash).
"""
from __future__ import annotations

import hashlib
import json
from datetime import date, datetime
from enum import Enum
from typing import Annotated, Any, Iterable, Literal, Union

from pydantic import BaseModel, ConfigDict, Field, model_validator

from .core import Duration, Ref, Sensitivity, StrSet, ValueObject, closed_enum, link

# ---------------------------------------------------------------------------
# Small helpers


def ai_hint(guidance: str | None = None, *, human_approval: bool = False,
            infer_from: str | None = None) -> dict[str, Any]:
    """Field-level guidance markers for ``Field(json_schema_extra=...)``.

    ``x-ai-guidance``: how to fill the field. ``x-human-approval``: a person
    must approve the value before the object can be certified.
    ``x-infer-from``: where an AI can look in the warehouse to propose a value."""
    out: dict[str, Any] = {}
    if guidance:
        out["x-ai-guidance"] = guidance
    if human_approval:
        out["x-human-approval"] = True
    if infer_from:
        out["x-infer-from"] = infer_from
    return out


Bound = Annotated[Union[int, float, date, str], Field(union_mode="left_to_right")]
"""A range bound: number, date or text. Tried left to right so a JSON date
string reads back as a ``date`` (smart mode would keep it a ``str`` and break
round trips)."""


def _unique(values: Iterable[Any], what: str) -> None:
    seen: set[Any] = set()
    for v in values:
        if v in seen:
            raise ValueError(f"duplicate {what}: {v!r}")
        seen.add(v)


# ---------------------------------------------------------------------------
# Source tiers: one ranked vocabulary for object trust, routing and provenance


@closed_enum
class SourceTier(str, Enum):
    """Where knowledge comes from, ranked from most to least trusted.

    The same vocabulary is used three ways: the trust tier of an object (read
    by fallback ranking: tables marked query_corpus or business_context are
    hints, never answers), the order in which an agent consults sources
    (``knowledge.SourceRoutingPolicy``) and the tier an answer came from
    (``knowledge.AnswerProvenance``).
    """

    semantic_layer = "semantic_layer"              # compiled, governed measures and dimensions
    curated_reference = "curated_reference"        # reviewed reference documents and skills, verified queries
    transformation_graph = "transformation_graph"  # dbt-style models and lineage: ranked tables, shared grain
    query_corpus = "query_corpus"                  # past queries, only useful once distilled
    business_context = "business_context"          # docs, roadmaps, decision logs, org knowledge


SOURCE_TIER_RANK: dict[SourceTier, int] = {t: i + 1 for i, t in enumerate(SourceTier)}
"""1 is the most trusted tier. Derived from the enum order, so it cannot drift."""


# ---------------------------------------------------------------------------
# Stewardship part: lifecycle


@closed_enum
class LifecycleStatus(str, Enum):
    """Where an object stands. Allowed moves are listed in ``LIFECYCLE_TRANSITIONS``.

    certified: reviewed and approved; safe to use. canonical: certified AND the
    one designated source for its concept (near-duplicates should be
    deprecated in its favour). deprecated: still works, do not use for new
    work, has a replacement or a reason. retired: gone, kept for history."""

    draft = "draft"
    in_review = "in_review"
    certified = "certified"
    canonical = "canonical"
    deprecated = "deprecated"
    retired = "retired"


LIFECYCLE_TRANSITIONS: dict[LifecycleStatus, frozenset[LifecycleStatus]] = {
    LifecycleStatus.draft: frozenset({LifecycleStatus.in_review, LifecycleStatus.retired}),
    LifecycleStatus.in_review: frozenset({LifecycleStatus.draft, LifecycleStatus.certified}),
    LifecycleStatus.certified: frozenset({LifecycleStatus.canonical, LifecycleStatus.in_review,
                                          LifecycleStatus.deprecated}),
    LifecycleStatus.canonical: frozenset({LifecycleStatus.certified, LifecycleStatus.deprecated}),
    LifecycleStatus.deprecated: frozenset({LifecycleStatus.in_review, LifecycleStatus.retired}),
    LifecycleStatus.retired: frozenset(),
}

TRUSTED_STATUSES = frozenset({LifecycleStatus.certified, LifecycleStatus.canonical})


class InvalidTransition(ValueError):
    def __init__(self, current: LifecycleStatus, target: LifecycleStatus):
        super().__init__(f"lifecycle cannot move from {current.value} to {target.value}; "
                         f"allowed: {sorted(s.value for s in LIFECYCLE_TRANSITIONS[current])}")


@closed_enum
class ActorType(str, Enum):
    human = "human"
    ai_agent = "ai_agent"
    service = "service"


class Actor(ValueObject):
    """Who did something: a person, an AI agent (with its model id) or a
    service account.

    AI fill-in guidance: point ``principal`` at a Principal when one exists;
    for an AI agent always record ``model_id``. Never record an AI as human."""

    kind: Literal["actor"] = "actor"
    actor_type: ActorType = ActorType.human
    principal: Ref | None = link("Principal", default=None)
    display_name: str | None = None
    model_id: str | None = Field(default=None, description="For ai_agent: the model id that acted.")

    @model_validator(mode="after")
    def _identified(self) -> "Actor":
        if self.principal is None and not self.display_name and not self.model_id:
            raise ValueError("an Actor needs a principal, a display_name or a model_id")
        if self.actor_type == ActorType.ai_agent and not (self.model_id or self.principal):
            raise ValueError("an ai_agent Actor needs a model_id or a principal")
        return self


class LifecycleEvent(ValueObject):
    """One recorded move between lifecycle statuses (an audit entry).

    AI fill-in guidance: written by tooling when a status changes; do not
    invent past events."""

    kind: Literal["lifecycle_event"] = "lifecycle_event"
    from_status: LifecycleStatus
    to_status: LifecycleStatus
    at: datetime
    by: Actor | None = None
    note: str | None = None


class Deprecation(ValueObject):
    """Why an object is deprecated, what replaces it and when it goes away.

    AI fill-in guidance: always prefer naming a replacement; if there is none,
    say why in ``reason``. A person approves the sunset date."""

    kind: Literal["deprecation"] = "deprecation"
    replaced_by: Ref | None = link("NamedElement", default=None, description="The object to use instead.")
    reason: str | None = None
    announced_on: date | None = None
    sunset_on: date | None = Field(default=None, json_schema_extra=ai_hint(
        "Date after which the object is retired.", human_approval=True))
    migration_note: str | None = Field(default=None, description="How to move from the old object to the replacement.")

    @model_validator(mode="after")
    def _replacement_or_reason(self) -> "Deprecation":
        if self.replaced_by is None and not (self.reason and self.reason.strip()):
            raise ValueError("a deprecation needs a replaced_by reference or a reason")
        if self.announced_on and self.sunset_on and self.sunset_on < self.announced_on:
            raise ValueError("sunset_on is before announced_on")
        return self


class Lifecycle(ValueObject):
    """Where an object stands: draft, in review, certified, canonical,
    deprecated or retired, with the audit trail of moves and the review
    cadence that drives scheduled pruning.

    AI fill-in guidance: new or AI-drafted objects start as draft; only a
    person moves an object to certified or canonical. Use ``transition`` to
    move, never edit ``status`` by hand. Read trust through
    ``effective_status``: a certified status whose approval was later
    rejected, or whose definition changed since approval, does not count."""

    kind: Literal["lifecycle"] = "lifecycle"
    status: LifecycleStatus = LifecycleStatus.draft
    deprecation: Deprecation | None = None
    history: tuple[LifecycleEvent, ...] = ()
    review_every: Duration | None = Field(default=None, description="Re-review cadence; overdue objects are pruning candidates.")
    last_reviewed_on: date | None = None

    @model_validator(mode="after")
    def _consistent(self) -> "Lifecycle":
        if self.status == LifecycleStatus.deprecated and self.deprecation is None:
            raise ValueError("status deprecated requires a deprecation (replacement or reason)")
        if self.deprecation is not None and self.status not in (LifecycleStatus.deprecated, LifecycleStatus.retired):
            raise ValueError("a deprecation is only allowed on deprecated or retired objects")
        prev: LifecycleStatus | None = None
        for ev in self.history:
            if ev.to_status not in LIFECYCLE_TRANSITIONS[ev.from_status]:
                raise InvalidTransition(ev.from_status, ev.to_status)
            if prev is not None and ev.from_status != prev:
                raise ValueError(f"history is not a chain: {prev.value} then an event from {ev.from_status.value}")
            prev = ev.to_status
        if prev is not None and prev != self.status:
            raise ValueError(f"last history event ends at {prev.value} but status is {self.status.value}")
        return self

    def transition(self, to: LifecycleStatus, *, at: datetime, by: Actor | None = None, note: str | None = None,
                   deprecation: Deprecation | None = None) -> "Lifecycle":
        """Return a new Lifecycle moved to ``to`` (frozen objects are never
        edited in place). ``to`` may be given as text ("certified")."""
        to = LifecycleStatus(to)
        if to not in LIFECYCLE_TRANSITIONS[self.status]:
            raise InvalidTransition(self.status, to)
        event = LifecycleEvent(from_status=self.status, to_status=to, at=at, by=by, note=note)
        keep_dep = deprecation or (self.deprecation if to == LifecycleStatus.retired else None)
        return Lifecycle(status=to, deprecation=keep_dep, history=self.history + (event,),
                         review_every=self.review_every, last_reviewed_on=self.last_reviewed_on)


# ---------------------------------------------------------------------------
# Stewardship part: authorship and approval


@closed_enum
class Origin(str, Enum):
    """Who wrote a piece of content."""

    human = "human"
    ai_drafted = "ai_drafted"
    imported = "imported"        # came from a vendor file (dbt, LookML, Cube ...)
    generated = "generated"      # derived mechanically, e.g. a rollup from a canonical model


@closed_enum
class ApprovalDecision(str, Enum):
    approved = "approved"
    changes_requested = "changes_requested"
    rejected = "rejected"


class Approval(ValueObject):
    """One review decision on an object, in a numbered review round.

    A decision is about one version of the definition: ``definition_version``
    (the object's ``version`` at review time) and/or ``definition_hash``
    (``definition_hash(obj)`` at review time). When the definition changes
    afterwards the approval is stale and the object is no longer trusted
    until someone reviews it again.

    AI fill-in guidance: an AI may record that it reviewed (actor_type
    ai_agent), but only a human approval counts toward certification, and
    never one by the person who drafted the definition. Tooling fills
    ``definition_hash``. ``evidence: migrated`` marks approvals carried over
    from v2 files."""

    kind: Literal["approval"] = "approval"
    by: Actor
    at: datetime | None = None
    decision: ApprovalDecision = ApprovalDecision.approved
    round: int = Field(default=1, ge=1)
    note: str | None = None
    evidence: Literal["recorded", "migrated"] = "recorded"
    definition_version: str | None = Field(default=None, description="The object's version this decision reviewed.")
    definition_hash: str | None = Field(default=None, description="definition_hash() of the object when reviewed.")


class Authorship(ValueObject):
    """Who wrote the definition and who wrote the documentation, and the
    approvals they received. Definitions are human-owned; an AI may draft
    documentation (the article found AI-written metric definitions net
    negative, AI-drafted docs helpful).

    AI fill-in guidance: when you draft text, set the matching origin to
    ai_drafted and fill ``drafted_by`` with your model id; leave approvals to
    people."""

    kind: Literal["authorship"] = "authorship"
    definition_origin: Origin = Field(default=Origin.human, json_schema_extra=ai_hint(
        "Who wrote the logic (expression, filters, grain).", human_approval=True))
    documentation_origin: Origin = Origin.human
    drafted_by: Actor | None = None
    drafted_at: datetime | None = None
    approvals: tuple[Approval, ...] = ()

    def is_drafter(self, actor: Actor) -> bool:
        """True when ``actor`` is the person or agent recorded as the drafter."""
        return self.drafted_by is not None and same_actor(self.drafted_by, actor)

    def human_decisions(self) -> list[Approval]:
        """Decisions by humans other than the drafter, oldest first (by round,
        then by date, then in the order written). Self-approvals never count."""
        hits = [(a.round, a.at.timestamp() if a.at else float("-inf"), i, a)
                for i, a in enumerate(self.approvals)
                if a.by.actor_type == ActorType.human and not self.is_drafter(a.by)]
        return [a for *_k, a in sorted(hits, key=lambda t: t[:3])]

    def human_approval(self) -> Approval | None:
        """The latest approving decision by a human other than the drafter."""
        hits = [a for a in self.human_decisions() if a.decision == ApprovalDecision.approved]
        return hits[-1] if hits else None

    def standing_decision(self) -> Approval | None:
        """The latest human decision: the one that counts now. A rejection
        or a change request after an approval withdraws the approval."""
        decisions = self.human_decisions()
        return decisions[-1] if decisions else None


def same_actor(a: Actor, b: Actor) -> bool:
    """Two actor records name the same person or agent (by principal, else by
    display name, else by model id)."""
    if a.principal is not None and b.principal is not None:
        return a.principal.ref == b.principal.ref
    if a.display_name and b.display_name:
        return a.display_name == b.display_name
    return a.model_id is not None and a.model_id == b.model_id


# ---------------------------------------------------------------------------
# Stewardship part: classification


@closed_enum
class PIICategory(str, Enum):
    """What kind of personal data a field holds (if any)."""

    direct_identifier = "direct_identifier"    # name, customer number tied to a person
    contact = "contact"                        # email, phone, address
    government_id = "government_id"            # national id, tax id, licence numbers
    financial_account = "financial_account"    # bank or card numbers
    health = "health"                          # prescriptions, diagnoses
    location = "location"                      # precise geolocation
    quasi_identifier = "quasi_identifier"      # birth date, postcode: identifying in combination
    online_identifier = "online_identifier"    # IP, device id, cookie


_SENSITIVITY_ORDER = {Sensitivity.public: 0, Sensitivity.internal: 1, Sensitivity.confidential: 2,
                      Sensitivity.restricted: 3}


class Classification(ValueObject):
    """How sensitive an object is, what personal data it holds, and free tags.

    AI fill-in guidance: infer PII categories from column names, samples and
    types (emails, phone patterns, ids), but a person confirms them; when in
    doubt pick the stricter sensitivity."""

    kind: Literal["classification"] = "classification"
    sensitivity: Sensitivity | None = None
    pii: tuple[PIICategory, ...] = Field(default=(), json_schema_extra=ai_hint(
        "Personal-data categories held.", human_approval=True,
        infer_from="column names, sampled values, regex profiling (email, phone), data type"))
    tags: StrSet = ()

    @model_validator(mode="after")
    def _check(self) -> "Classification":
        _unique(self.pii, "pii category")
        _unique(self.tags, "tag")
        strong = [p for p in self.pii if p != PIICategory.quasi_identifier]
        if strong and (self.sensitivity is None or _SENSITIVITY_ORDER[self.sensitivity] < 2):
            raise ValueError("personal data other than quasi-identifiers needs sensitivity confidential or restricted")
        return self


# ---------------------------------------------------------------------------
# Stewardship part: documentation for humans and for AI


class FillInGuidance(ValueObject):
    """How a person or an AI in the studio should fill an element: what to
    fill, where to infer it from, which fields need a person's approval,
    examples and things to avoid. Used at class level (emitted by
    ``knowledge.guidance_pack``) and per instance (overrides).

    AI fill-in guidance: write instructions as imperatives a new analyst could
    follow; name specific warehouse signals in ``infer_from``."""

    kind: Literal["fill_in_guidance"] = "fill_in_guidance"
    fill: str = Field(description="What to fill, in one or two sentences.")
    infer_from: tuple[str, ...] = ()
    human_approval: tuple[str, ...] = Field(default=(), description="Field names a person must approve.")
    examples: tuple[str, ...] = ()
    avoid: tuple[str, ...] = ()


class ValidRange(ValueObject):
    """The plausible range of a value or of the data's coverage (fill rate
    0 to 1; orders exist from 2019-01-01). An expectation for readers; enforce
    it with a QualityCheck of kind accepted_range_check.

    AI fill-in guidance: profile min and max, round to meaningful bounds, and
    say in ``note`` why values outside are wrong."""

    kind: Literal["valid_range"] = "valid_range"
    field: str | None = Field(default=None, description="Field it applies to; None means the object itself.")
    minimum: Bound | None = None
    maximum: Bound | None = None
    unit: str | None = None
    note: str | None = None

    @model_validator(mode="after")
    def _bounded(self) -> "ValidRange":
        if self.minimum is None and self.maximum is None:
            raise ValueError("a valid range needs a minimum or a maximum")
        lo, hi = self.minimum, self.maximum
        if lo is not None and hi is not None:
            comparable = (isinstance(lo, (int, float)) and isinstance(hi, (int, float))) or type(lo) is type(hi)
            if comparable and lo > hi:  # type: ignore[operator]
                raise ValueError("minimum is greater than maximum")
        return self


@closed_enum
class IssueSeverity(str, Enum):
    info = "info"
    caution = "caution"
    wrong_results = "wrong_results"


class KnownIssue(ValueObject):
    """A gotcha or known issue: something that silently gives wrong answers if
    you don't know it (double counting after a join, a timezone shift, a
    backfill gap).

    AI fill-in guidance: harvest from stakeholder corrections and review
    comments; state the symptom, the cause and the workaround."""

    kind: Literal["known_issue"] = "known_issue"
    summary: str
    detail: str | None = None
    severity: IssueSeverity = IssueSeverity.caution
    workaround: str | None = None
    since: date | None = None
    tracked_in: str | None = Field(default=None, description="Ticket or doc URL.")


class FreshnessExpectation(ValueObject):
    """The freshness promise: how recent the data is expected to be (loaded
    every N; late after N; stale after N). The ONE type for this fact.

    Where it lives: on the object's own ``Stewardship.freshness`` (one home
    per object). A source's promise is the default for its tables
    (``freshness_of(obj, parent)``). A ``governance.FreshnessCheck`` enforces
    the promise of the object it guards instead of restating it. Measured
    freshness (the newest row actually seen) is an observation, not a promise,
    and the lag a copy may trail its source by is a different fact again.

    AI fill-in guidance: infer the cadence from load timestamps and scheduler
    metadata; a person confirms the promise."""

    kind: Literal["freshness_expectation"] = "freshness_expectation"
    expected_every: Duration | None = None
    warn_after: Duration | None = None
    error_after: Duration | None = None
    timestamp_field: str | None = Field(default=None, description="Column that holds the load or event time.")
    timezone: str | None = None


class DocLink(ValueObject):
    """A link to a document about the object (runbook, dashboard, spec,
    decision log, ticket).

    AI fill-in guidance: link only documents you have read; prefer stable URLs."""

    kind: Literal["doc_link"] = "doc_link"
    title: str
    url: str
    link_kind: Literal["runbook", "dashboard", "spec", "decision_log", "ticket", "reference", "other"] = "reference"


class Documentation(ValueObject):
    """Knowledge about an object, for humans and for AI retrieval.

    ``NamedElement.description`` stays the short human description.
    ``ai_description`` is written for retrieval: when to use the object, its
    grain, what it is NOT. ``agent_instructions`` replaces v2
    ``AIContext.instructions``. The freshness promise is not documentation:
    it moved to ``Stewardship.freshness`` (v3 files are moved automatically).

    AI fill-in guidance: an AI may draft every field here (mark
    ``Authorship.documentation_origin = ai_drafted``); exclusions and valid
    ranges come from the definition's filters and profiling."""

    kind: Literal["documentation"] = "documentation"
    ai_description: str | None = Field(default=None, json_schema_extra=ai_hint(
        "Retrieval text: when to use, grain, what it is not, common synonyms."))
    grain: str | None = Field(default=None, description="One row per ... (for relations and models).")
    agent_instructions: str | None = None
    valid_ranges: tuple[ValidRange, ...] = ()
    exclusions: tuple[str, ...] = Field(default=(), description="What is deliberately left out (test accounts, returns ...).")
    known_issues: tuple[KnownIssue, ...] = ()
    links: tuple[DocLink, ...] = ()
    examples: tuple[Ref, ...] = link("VerifiedQuery", default=(), description="Verified queries that use this object.")
    fill_in_guidance: FillInGuidance | None = Field(default=None, description="Instance-level override of the class guidance.")


# ---------------------------------------------------------------------------
# The composed part


@closed_enum
class Criticality(str, Enum):
    """How much damage bad or late data in an asset or pipeline does, in
    plain words. critical: wrong numbers reach leadership, regulators,
    customers or money movements (net sales in the board pack, controlled-drug
    stock); stop the line. high: a team's daily decisions depend on it
    (replenishment orders, fill-rate dashboard). medium: routine reporting;
    a day late is annoying. low: exploration and sandboxes.

    Declared on the asset (``Stewardship.criticality``) and inherited by the
    QualityChecks that guard it unless a check states its own."""

    critical = "critical"
    high = "high"
    medium = "medium"
    low = "low"


CRITICALITY_RANK: dict[Criticality, int] = {c: i + 1 for i, c in enumerate(Criticality)}
"""1 is the most critical. Derived from the enum order."""


class Stewardship(ValueObject):
    """Metadata as a product: who is accountable for an object, where it is in
    its lifecycle, how far it can be trusted, who wrote and approved it, how
    sensitive it is, and what people and AI need to know to use it.

    One part composed into every governed object (field ``stewardship``),
    replacing the v2 mixins Owned, Certifiable, Classified and Tagged. Keeping
    it a part means certifying or re-documenting an object never changes its
    definition (its ``version`` and Snapshots stay put) and every governed
    class gets the same capability through one field.

    AI fill-in guidance: an AI may propose owner, steward, classification and
    documentation from the warehouse (object owners in information_schema,
    commit authors, query logs), but owner, certification and approvals are
    set by people."""

    kind: Literal["stewardship"] = "stewardship"
    owner: Ref | None = link("Principal", inverse="owns", default=None,
                             description="Accountable person; required for certified and canonical.")
    owning_team: Ref | None = link("Principal", default=None, description="Team (a group Principal) that owns it.")
    steward: Ref | None = link("Principal", default=None, description="Person who maintains its metadata day to day.")
    lifecycle: Lifecycle = Field(default_factory=Lifecycle)
    trust_tier: SourceTier | None = Field(default=None, json_schema_extra=ai_hint(
        "Which source tier this object belongs to: semantic_layer for governed measures/dimensions, "
        "transformation_graph for warehouse models, curated_reference for reviewed docs; query_corpus or "
        "business_context marks a table that may be shown as a hint but never used as an answer."))
    freshness: FreshnessExpectation | None = Field(default=None, description=(
        "The freshness promise for this object (its one home); checks enforce it, readers call freshness_of()."))
    criticality: Criticality | None = Field(default=None, json_schema_extra=ai_hint(
        "How much harm bad or late data here does (critical, high, medium, low); a person confirms.",
        infer_from="downstream consumers in lineage: board packs, finance close, regulatory reports"))
    authorship: Authorship = Field(default_factory=Authorship)
    classification: Classification = Field(default_factory=Classification)
    documentation: Documentation | None = None

    @model_validator(mode="before")
    @classmethod
    def _freshness_moved(cls, data: Any) -> Any:
        """Tolerant reader: a v3 file kept the promise in documentation.freshness."""
        return migrate_v3_stewardship(data) if isinstance(data, dict) else data

    @model_validator(mode="after")
    def _trusted_needs_people(self) -> "Stewardship":
        status = self.lifecycle.status
        if status in TRUSTED_STATUSES:
            if self.owner is None:
                raise ValueError(f"a {status.value} object needs an owner")
            approval = self.authorship.human_approval()
            if approval is None:
                selfish = any(self.authorship.is_drafter(a.by) for a in self.authorship.approvals)
                raise ValueError(f"a {status.value} object needs an approval by a human"
                                 + (" other than its drafter (no self-approval)" if selfish else ""))
            if self.authorship.definition_origin == Origin.ai_drafted:
                if approval.evidence != "recorded" or approval.at is None:
                    raise ValueError("an AI-drafted definition needs a recorded, dated human approval")
                if self.authorship.drafted_at and approval.at < self.authorship.drafted_at:
                    raise ValueError("an AI-drafted definition needs a human approval made after it was drafted")
        return self

    @property
    def certified(self) -> bool:
        """True for a certified or canonical status whose latest human
        decision is still an approval. Does not see the definition itself;
        ``effective_status(obj)`` also checks that the approval is not stale."""
        return effective_status(None, self) in TRUSTED_STATUSES


class Stewarded(BaseModel):
    """Trait: the object carries one Stewardship part. The integrator puts this
    where v2 used ``Governed``."""

    model_config = ConfigDict(frozen=True, extra="forbid")
    stewardship: Stewardship | None = None


def migrate_v2_governance(d: dict[str, Any]) -> dict[str, Any]:
    """Rewrite one v2 object dict (Governed mixin fields) into the v3 shape.

    owner -> stewardship.owner; certification -> stewardship.lifecycle.status;
    sensitivity, tags -> stewardship.classification; ai_context.instructions ->
    stewardship.documentation.agent_instructions; ai_context.examples ->
    stewardship.documentation.examples. v2 recorded no approver, so a v2
    certified object with an owner gets an Approval by that owner marked
    ``evidence: migrated`` (honest: we assume the owner certified it); one with
    no owner falls back to in_review. v2 deprecated objects get the reason
    "deprecated in v2; no reason recorded". Pure function on plain dicts so
    ``versioning`` can chain it. Not recursive: the caller walks the tree."""
    keys = {"owner", "certification", "sensitivity", "tags", "ai_context"}
    if not keys & d.keys():
        return d
    d = dict(d)
    st: dict[str, Any] = dict(d.pop("stewardship", None) or {})
    owner = d.pop("owner", None)
    if owner is not None:
        st["owner"] = owner
    cert = d.pop("certification", None)
    if cert is not None and cert != "draft":
        if cert == "certified":
            if owner is not None:
                st["lifecycle"] = {"status": "certified"}
                st.setdefault("authorship", {})["approvals"] = [{
                    "by": {"actor_type": "human", "principal": owner}, "evidence": "migrated",
                    "note": "v2 certification; approver not recorded, assumed to be the owner"}]
            else:
                st["lifecycle"] = {"status": "in_review"}
        elif cert == "deprecated":
            st["lifecycle"] = {"status": "deprecated",
                               "deprecation": {"reason": "deprecated in v2; no reason recorded"}}
        else:
            st["lifecycle"] = {"status": cert}
    cls: dict[str, Any] = {}
    if d.get("sensitivity") is not None:
        cls["sensitivity"] = d["sensitivity"]
    d.pop("sensitivity", None)
    if d.get("tags"):
        cls["tags"] = d["tags"]
    d.pop("tags", None)
    if cls:
        st["classification"] = cls
    ai = d.pop("ai_context", None)
    if ai:
        doc: dict[str, Any] = {}
        if ai.get("instructions"):
            doc["agent_instructions"] = ai["instructions"]
        if ai.get("examples"):
            doc["examples"] = ai["examples"]
        if doc:
            st["documentation"] = doc
    if st:
        d["stewardship"] = st
    return d


def migrate_v3_stewardship(d: dict[str, Any]) -> dict[str, Any]:
    """Rewrite one v3 ``stewardship`` dict into the v4 shape: the freshness
    promise moves from ``documentation.freshness`` to ``freshness``. Pure and
    idempotent, so ``versioning`` can chain it and the model can run it as a
    tolerant reader."""
    doc = d.get("documentation")
    if not isinstance(doc, dict) or "freshness" not in doc:
        return d
    d, doc = dict(d), dict(doc)
    moved = doc.pop("freshness")
    if moved is not None:
        if d.get("freshness") not in (None, moved):
            raise ValueError("stewardship.freshness and documentation.freshness disagree")
        d["freshness"] = moved
    d["documentation"] = doc
    return d


# ---------------------------------------------------------------------------
# Readers used by other layers: the ONE place that knows where status,
# criticality, trust and freshness live on a governed object.


def definition_hash(obj: Any) -> str:
    """A short content hash of an object's definition: everything except its
    stewardship part, so certifying or documenting it does not change the
    hash, but editing its logic does. Record it on an Approval."""
    if hasattr(obj, "model_dump"):
        data = obj.model_dump(mode="json", exclude_none=True, exclude={"stewardship"})
    else:
        data = obj
    text = json.dumps(data, sort_keys=True, default=str)
    return hashlib.sha256(text.encode()).hexdigest()[:16]


def trust_problems(obj: Any, st: Stewardship | None = None) -> list[str]:
    """Why a certified or canonical status does not count right now: the
    latest human decision is not an approval, or the approval was for another
    version or content of the definition. Empty when the status stands."""
    st = st if st is not None else stewardship_of(obj)
    if st is None or st.lifecycle.status not in TRUSTED_STATUSES:
        return []
    out: list[str] = []
    standing = st.authorship.standing_decision()
    if standing is not None and standing.decision != ApprovalDecision.approved:
        out.append(f"latest review decision is {standing.decision.value}; certification withdrawn")
    if obj is not None and getattr(obj, "signed_content_current", True) is False:
        out.append("edited after it was signed")
    approval = st.authorship.human_approval()
    if approval is not None and obj is not None:
        version = getattr(obj, "version", None)
        if approval.definition_version is not None and approval.definition_version != version:
            out.append(f"approved version {approval.definition_version} but the definition is now {version}")
        if approval.definition_hash is not None and approval.definition_hash != definition_hash(obj):
            out.append("the definition changed after it was approved")
    return out


def effective_status(obj: Any, st: Stewardship | None = None) -> LifecycleStatus:
    """THE trust reader. The declared status, except that certified or
    canonical falls back to in_review while ``trust_problems`` lists a
    reason. ``st`` defaults to the object's own part (pass the merged part
    when the stewardship comes from an annotation); no part means draft."""
    st = st if st is not None else stewardship_of(obj)
    if st is None:
        return LifecycleStatus.draft
    if st.lifecycle.status in TRUSTED_STATUSES and trust_problems(obj, st):
        return LifecycleStatus.in_review
    return st.lifecycle.status


def freshness_of(obj: Any, parent: Any = None) -> FreshnessExpectation | None:
    """The freshness promise of ``obj``: its own ``Stewardship.freshness``,
    else its parent's (a source's promise is the default for its tables),
    else None."""
    for o in (obj, parent):
        st = stewardship_of(o)
        if st is not None and st.freshness is not None:
            return st.freshness
    return None


def stewardship_of(obj: Any) -> Stewardship | None:
    """The object's inline Stewardship part, or None (annotations are merged
    by ``knowledge.StewardshipBook``)."""
    st = getattr(obj, "stewardship", None)
    return st if isinstance(st, Stewardship) else None


def lifecycle_status_of(obj: Any) -> LifecycleStatus:
    """Effective lifecycle status of a governed object (see ``effective_status``)."""
    return effective_status(obj)


def is_deprecated(obj: Any) -> bool:
    """True for deprecated and retired objects (do not use for new work)."""
    return lifecycle_status_of(obj) in (LifecycleStatus.deprecated, LifecycleStatus.retired)


def is_certified(obj: Any) -> bool:
    """True for certified and canonical objects whose approval still stands."""
    return lifecycle_status_of(obj) in TRUSTED_STATUSES


def criticality_of(obj: Any) -> Criticality | None:
    """Declared criticality of an asset, pipeline or ingestion (Stewardship.criticality)."""
    st = stewardship_of(obj)
    return st.criticality if st is not None else None
