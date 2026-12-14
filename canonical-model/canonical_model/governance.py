"""Governance: who owns an object, how far it can be trusted, who may see it,
what is promised about it, where its data flows, and what a business term means.

Layering: this module is the lower layer. It imports only ``core``, ``types``,
``stewardship`` and ``sql`` (the Stewardship part itself lives in
``stewardship.py`` and is re-exported here). ``knowledge.py`` (verified
queries, evals, reference documents, routing, concept resolution, provenance,
staleness controls, guidance packs) sits on top of it and of ``semantic``.
Nothing here imports ``semantic`` or ``knowledge``.

Main parts
- ``Stewardship``: the one composed part that carries "metadata as a product"
  on every governed object (owner, lifecycle status, trust tier, freshness
  promise, authorship and approvals, classification, documentation for humans
  and for AI). Objects get it through the one-field trait ``Stewarded``.
- Principals, user attributes and ``AccessPolicy`` with one typed ``rule``
  (row filter bound to user attributes, column mask with a masking method,
  member grant, deny, disclosure mode such as "return SQL only", execution
  rights). Policies combine: any deny wins, every row filter applies (AND),
  the strictest disclosure mode wins (``effective_access``). At answer time
  ``bind_row_filter`` puts the user's attribute values into a filter and
  ``knowledge.answer_access`` applies all of it to one answer.
- ``QualityCheck`` (one typed ``spec`` per check kind, the ``CheckStage`` it
  runs at, severity, thresholds and the ``Criticality`` it guards) and
  ``DataContract``. Freshness and completeness are first-class check kinds;
  ``shift_left_findings`` flags important checks that run too late.
- ``LineageEdge`` (table and column level, with a transformation kind): the
  one edge type of the one lineage graph (``knowledge.lineage_graph`` adds
  the edges implied by model dependencies and copies).
- ``GlossaryTerm``: SKOS-aligned business glossary with links to the semantic
  objects a term means and "not to be confused with" notes;
  ``glossary_findings`` checks labels are unique and ``broader`` has no cycle.
- ``Snapshot`` (a frozen saved copy of a definition, as JSON text) and ``UsageStat``.

Every class docstring ends with an "AI fill-in guidance:" line. That line, plus
the field markers made by ``ai_hint`` (``x-ai-guidance``, ``x-human-approval``,
``x-infer-from``), is the single source for the guidance pack that
``knowledge.guidance_pack`` emits.
"""
from __future__ import annotations

import json
from datetime import date, datetime
from enum import Enum
from typing import Annotated, Any, ClassVar, Iterable, Literal, Union

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from .core import (
    Duration, ExpressionText, Extensions, ModelElement, NamedElement, NoDuplicates, Ref, Sensitivity, StrSet,
    TimeUnit, ValueObject, closed_enum, link,
)
from .types import DataType, StringType, TypeFamily, family_from_v2, family_is_a, from_v2
from .sql import Expression
from .stewardship import (  # noqa: F401  (re-exported: governance.Stewarded etc. stay importable)
    CRITICALITY_RANK, LIFECYCLE_TRANSITIONS, SOURCE_TIER_RANK, TRUSTED_STATUSES, Actor, ActorType, Approval,
    ApprovalDecision, Authorship, Bound, Classification, Criticality, Deprecation, DocLink, Documentation,
    FillInGuidance, FreshnessExpectation, InvalidTransition, IssueSeverity, KnownIssue, Lifecycle, LifecycleEvent,
    LifecycleStatus, Origin, PIICategory, SourceTier, Stewarded, Stewardship, ValidRange, _unique, ai_hint,
    definition_hash, effective_status, freshness_of, migrate_v2_governance, migrate_v3_stewardship, same_actor,
    trust_problems,
)

# ---------------------------------------------------------------------------
# Principals and user attributes


class AttributeValue(ValueObject):
    """A value of a user attribute held by a principal.

    AI fill-in guidance: only for static assignments; dynamic values come from
    the identity provider."""

    kind: Literal["attribute_value"] = "attribute_value"
    attribute: Ref = link("UserAttribute")
    values: tuple[str | int | float | bool, ...] = Field(min_length=1)


class Principal(NamedElement, Stewarded):
    """Someone or something that can own objects or be granted access: a
    user, a group or team, a role, a service account, or an AI agent.
    Groups nest through ``member_of``.

    AI fill-in guidance: import from the identity provider; never create
    users by guessing from names; teams are groups."""

    kind: Literal["principal"] = "principal"
    principal_type: Literal["user", "group", "role", "service", "agent"]
    email: str | None = None
    member_of: Annotated[tuple[Ref, ...], NoDuplicates] = link("Principal", default=(), inverse="members")
    attribute_values: tuple[AttributeValue, ...] = Field(
        default=(), description="Static user-attribute values; usually supplied by the identity provider at query time.")


class UserAttribute(NamedElement):
    """A per-user value used by access rules: region, cost_center,
    allowed_distributor_ids. Bound into a predicate with
    ``Parameter(style=session_variable, name=<this name>, binds=<this>)``.

    AI fill-in guidance: one attribute per question an access rule asks about
    the user; mark ``multiple`` when a user can hold several values."""

    kind: Literal["user_attribute"] = "user_attribute"
    cam_roles: ClassVar[frozenset[str]] = frozenset({"Bindable"})
    data_type: DataType = Field(default_factory=StringType)
    multiple: bool = Field(default=False, description="A user may hold several values (use IN, not =).")
    source: Literal["identity_provider", "session_variable", "lookup_table", "static"] = "identity_provider"
    default: str | int | float | bool | None = Field(default=None, description="Value when the user has none; None denies.")

    @field_validator("data_type", mode="before")
    @classmethod
    def _from_text(cls, v: Any) -> Any:
        """Accept v2 spellings: the bare words "string", "number", "text", and
        v2 ``{family: ...}`` dicts (via ``types.from_v2``). Canonical type text
        such as ``varchar`` or ``int64`` is read by ``types.DataType`` itself."""
        if isinstance(v, str) and v in ("number", "text", "string", "integer", "decimal", "float", "timestamp_tz"):
            return from_v2({"family": {"number": "decimal", "text": "string"}.get(v, v)})
        if isinstance(v, dict) and "family" in v and "kind" not in v:
            return from_v2(v)
        return v


# ---------------------------------------------------------------------------
# Access policies: one typed rule each (replace type code with subclasses)


class MaskStrategyBase(ValueObject):
    """Base class: how a masked value is shown. ``families`` lists the type
    families the strategy works on (checked against the target's type)."""

    cam_base_class: ClassVar[bool] = True
    families: ClassVar[frozenset[TypeFamily] | None] = None  # None: any family

    def accepts(self, family: TypeFamily) -> bool:
        """True when ``family`` lies at or below one of ``families`` in the TYPES family tree."""
        return self.families is None or any(family_is_a(family, f) for f in self.families)

    output: ClassVar[TypeFamily | None] = None  # None: the masked value keeps the input's type

    def output_family(self, family: TypeFamily | None) -> TypeFamily | None:
        """The type family of the masked value: hashing or tokenizing a number
        gives a string, so a query that compares or sums it must know."""
        return self.output if self.output is not None else family


_STRINGISH = frozenset({TypeFamily.string})
_NUMERIC = frozenset({TypeFamily.numeric})
_TEMPORAL = frozenset({TypeFamily.date, TypeFamily.timestamp})


class NullifyMask(MaskStrategyBase):
    """Show NULL. Works on every type.

    AI fill-in guidance: the safe default when nothing else is asked for."""

    kind: Literal["nullify_mask"] = "nullify_mask"


class ConstantMask(MaskStrategyBase):
    """Show a fixed value of the column's type.

    AI fill-in guidance: pick a value that cannot be mistaken for real data."""

    kind: Literal["constant_mask"] = "constant_mask"
    value: str | int | float | bool | date

    def accepts(self, family: TypeFamily) -> bool:
        v = self.value
        if isinstance(v, bool):
            return family_is_a(family, TypeFamily.boolean)
        if isinstance(v, (int, float)):
            return family_is_a(family, TypeFamily.numeric)
        if isinstance(v, date):
            return any(family_is_a(family, f) for f in _TEMPORAL)
        return family_is_a(family, TypeFamily.string)


class RedactMask(MaskStrategyBase):
    """Replace the whole text with a marker such as '***'. Text only.

    AI fill-in guidance: use for free-text fields such as notes."""

    kind: Literal["redact_mask"] = "redact_mask"
    families: ClassVar[frozenset[TypeFamily] | None] = _STRINGISH
    replacement: str = "***"


class PartialMask(MaskStrategyBase):
    """Keep the first and/or last characters, mask the rest. Text only.

    AI fill-in guidance: phone numbers and ids: show_last 4 is common."""

    kind: Literal["partial_mask"] = "partial_mask"
    families: ClassVar[frozenset[TypeFamily] | None] = _STRINGISH
    show_first: int = Field(default=0, ge=0)
    show_last: int = Field(default=0, ge=0)
    mask_char: str = Field(default="*", min_length=1, max_length=1)


class EmailMask(MaskStrategyBase):
    """Mask the local part of an email, optionally keeping the domain.

    AI fill-in guidance: keep_domain helps analysis by organisation."""

    kind: Literal["email_mask"] = "email_mask"
    families: ClassVar[frozenset[TypeFamily] | None] = _STRINGISH
    keep_domain: bool = True


class HashMask(MaskStrategyBase):
    """Replace with a salted hash: joinable, not readable.

    AI fill-in guidance: name the salt secret, never its value."""

    kind: Literal["hash_mask"] = "hash_mask"
    families: ClassVar[frozenset[TypeFamily] | None] = frozenset(
        {TypeFamily.string, TypeFamily.binary, TypeFamily.integer, TypeFamily.identifier})
    output: ClassVar[TypeFamily | None] = TypeFamily.string
    algorithm: Literal["sha256", "sha512", "md5", "hmac_sha256"] = Field(default="sha256", description=(
        "Closed set. md5 is accepted so old policies load, and reported as weak by policy_findings."))
    salt_secret: str | None = Field(default=None, description=(
        "Name of the secret holding the salt (or the HMAC key). Without one, low-variety values such as "
        "phone numbers or tax ids can be recovered by hashing every possible value; policy_findings reports it."))

    @field_validator("salt_secret")
    @classmethod
    def _a_name_not_a_secret(cls, v: str | None) -> str | None:
        """The salt is a secret: store where it lives, never its value."""
        from .engines import looks_like_secret_value
        if v is not None and (why := looks_like_secret_value(v)):
            raise ValueError(f"salt_secret must name a secret, not hold one ({why})")
        return v

    def weaknesses(self) -> list[str]:
        """Why this hash could be reversed, in plain words (empty when it is sound)."""
        out = []
        if self.algorithm == "md5":
            out.append("md5 is broken; use sha256 or hmac_sha256")
        if self.salt_secret is None:
            out.append("no salt: values with few possibilities can be recovered by hashing every candidate")
        return out


class TokenizeMask(MaskStrategyBase):
    """Replace with a reversible token from a vault.

    AI fill-in guidance: only where a token service exists; name it."""

    kind: Literal["tokenize_mask"] = "tokenize_mask"
    families: ClassVar[frozenset[TypeFamily] | None] = frozenset(
        {TypeFamily.string, TypeFamily.integer, TypeFamily.identifier})
    output: ClassVar[TypeFamily | None] = TypeFamily.string
    service: str


class TruncateTimeMask(MaskStrategyBase):
    """Generalise a date or timestamp to a coarser grain (birth date to year).

    AI fill-in guidance: choose the finest grain that is no longer identifying."""

    kind: Literal["truncate_time_mask"] = "truncate_time_mask"
    families: ClassVar[frozenset[TypeFamily] | None] = _TEMPORAL
    to_grain: TimeUnit


class RoundNumberMask(MaskStrategyBase):
    """Generalise a number: round to a multiple (salary to nearest 1,000).

    AI fill-in guidance: pick a multiple that keeps aggregates useful."""

    kind: Literal["round_number_mask"] = "round_number_mask"
    families: ClassVar[frozenset[TypeFamily] | None] = _NUMERIC
    multiple: float = Field(gt=0)


class ExpressionMask(MaskStrategyBase):
    """Any masking expression (vendor masking functions).

    AI fill-in guidance: last resort; prefer a named strategy."""

    kind: Literal["expression_mask"] = "expression_mask"
    expression: ExpressionText


MaskStrategy = Annotated[
    Union[NullifyMask, ConstantMask, RedactMask, PartialMask, EmailMask, HashMask, TokenizeMask,
          TruncateTimeMask, RoundNumberMask, ExpressionMask],
    Field(discriminator="kind"),
]


def walk_models(node: Any) -> Iterable[BaseModel]:
    """Every model object inside ``node`` (depth first), including anonymous ones."""
    if isinstance(node, BaseModel):
        yield node
        for name in type(node).model_fields:
            yield from walk_models(getattr(node, name))
    elif isinstance(node, (tuple, list)):
        for item in node:
            yield from walk_models(item)


def session_variables(expr: Any) -> list[Any]:
    """The session-variable parameters (user attributes) inside an expression."""
    out = []
    for node in walk_models(expr):
        style = getattr(node, "style", None)
        if getattr(node, "kind", None) == "parameter" and getattr(style, "value", None) == "session_variable":
            out.append(node)
    return out


class RowFilterRule(ValueObject):
    """Show only the rows the predicate allows for this user. The predicate
    may bind user attributes with
    ``Parameter(style=session_variable, name=<attribute name>)``; list each
    bound attribute in ``binds``. Session variables are matched to
    ``binds`` exactly: by the parameter's own ``binds`` link, else by its
    name written as the attribute's reference.

    AI fill-in guidance: write the predicate against the governed object's
    fields, compare to the user attribute, and use IN for multi-valued
    attributes."""

    kind: Literal["row_filter_rule"] = "row_filter_rule"
    predicate: Expression | None = None
    source_text: tuple[ExpressionText, ...] = ()
    binds: Annotated[tuple[Ref, ...], NoDuplicates] = link("UserAttribute", default=(), description="User attributes the predicate reads.")

    @model_validator(mode="after")
    def _check(self) -> "RowFilterRule":
        if self.predicate is None and not self.source_text:
            raise ValueError("a row filter needs a predicate or source_text")
        refs = {b.ref for b in self.binds}
        for node in session_variables(self.predicate):
            target = node.binds.ref if node.binds else node.name  # type: ignore[attr-defined]
            if target not in refs:
                raise ValueError(f"session variable {node.name or target!r} is not listed in binds")  # type: ignore[attr-defined]
        return self


class ColumnMaskRule(ValueObject):
    """Mask the values of columns or semantic fields (role ``Maskable``).

    ``target_family`` states the targets' type family so the mask can be
    checked here; ``mask_findings`` checks resolved column types too.

    AI fill-in guidance: one rule per strategy; pick the strategy from the
    PII category (contact: email_mask or partial_mask; government_id:
    hash_mask or nullify_mask; birth date: truncate_time_mask to year)."""

    kind: Literal["column_mask_rule"] = "column_mask_rule"
    targets: Annotated[tuple[Ref, ...], NoDuplicates] = link("Maskable", min_length=1)
    strategy: MaskStrategy
    target_family: TypeFamily | None = None
    field_path: tuple[str, ...] = Field(default=(), description=(
        "For a column holding a struct, VARIANT or JSON document: the path to the field to mask inside it "
        "(('contact', 'email')). Empty: mask the whole value. target_family then states the field's family."))

    @field_validator("target_family", mode="before")
    @classmethod
    def _v2_family(cls, v: Any) -> Any:
        """Accept v2 family names (timestamp_tz, uuid, geography ...)."""
        return family_from_v2(v)

    @model_validator(mode="after")
    def _compatible(self) -> "ColumnMaskRule":
        if not self.targets:
            raise ValueError("a column mask needs at least one target")
        if self.target_family is not None and not self.strategy.accepts(self.target_family):
            raise ValueError(f"mask {self.strategy.kind} does not work on {self.target_family.value} values")
        return self


class MemberGrantRule(ValueObject):
    """Allow only these semantic members (LookML access_grant, Cube member
    access). Anything not listed is hidden for the policy's principals.

    AI fill-in guidance: list members explicitly; prefer granting a
    SemanticView in ``AccessPolicy.applies_to``."""

    kind: Literal["member_grant_rule"] = "member_grant_rule"
    allowed_members: Annotated[tuple[Ref, ...], NoDuplicates] = link("SemanticMember", min_length=1)

    @model_validator(mode="after")
    def _non_empty(self) -> "MemberGrantRule":
        if not self.allowed_members:
            raise ValueError("a member grant needs allowed_members")
        return self


class DenyRule(ValueObject):
    """Deny access to the policy's targets (or only to ``denied_members``).
    Deny overrides every allow.

    AI fill-in guidance: say why in the policy description."""

    kind: Literal["deny_rule"] = "deny_rule"
    denied_members: Annotated[tuple[Ref, ...], NoDuplicates] = link("SemanticMember", default=())


@closed_enum
class DisclosureMode(str, Enum):
    """How much an agent may reveal, from least to most restrictive."""

    full_results = "full_results"
    aggregates_only = "aggregates_only"   # no row-level output; groups below min size suppressed
    sql_only = "sql_only"                 # return the SQL for the user to run under their own rights
    redirect = "redirect"                 # out of scope: send the user to the owning team


DISCLOSURE_ORDER: dict[DisclosureMode, int] = {m: i for i, m in enumerate(DisclosureMode)}


class DisclosureRule(ValueObject):
    """What an answering agent may return for these targets: for restricted
    or PII data the agent returns SQL instead of results (the user runs it
    under their own access), or only aggregates, or redirects to the owner.

    AI fill-in guidance: use sql_only for anything with direct identifiers or
    health data; give a redirect team for out-of-scope domains."""

    kind: Literal["disclosure_rule"] = "disclosure_rule"
    mode: DisclosureMode
    min_group_size: int | None = Field(default=None, ge=1, description="For aggregates_only.")
    redirect_to: Ref | None = link("Principal", default=None, description="For redirect: the owning team.")
    message: str | None = Field(default=None, description="What the agent tells the user.")

    @model_validator(mode="after")
    def _check(self) -> "DisclosureRule":
        if self.mode == DisclosureMode.redirect and self.redirect_to is None:
            raise ValueError("redirect needs redirect_to")
        if self.mode != DisclosureMode.aggregates_only and self.min_group_size is not None:
            raise ValueError("min_group_size only applies to aggregates_only")
        return self


class ExecutionRightsRule(ValueObject):
    """Whose rights a query runs with (Snowflake owner's or caller's rights).

    AI fill-in guidance: caller is the safe default for agents."""

    kind: Literal["execution_rights_rule"] = "execution_rights_rule"
    execute_as: Literal["caller", "owner", "service"] = "caller"
    service_principal: Ref | None = link("Principal", default=None)


PolicyRule = Annotated[
    Union[RowFilterRule, ColumnMaskRule, MemberGrantRule, DenyRule, DisclosureRule, ExecutionRightsRule],
    Field(discriminator="kind"),
]


class AccessPolicy(NamedElement, Stewarded):
    """Who may see what, and how. One policy holds one typed ``rule``.
    ``principals`` are whom it applies to (empty means everyone),
    ``except_principals`` are exempt, ``condition`` narrows when it applies
    (Cube conditions; may bind user attributes). Policies combine
    deny-overrides; the strictest disclosure mode wins (``effective_access``).

    AI fill-in guidance: an AI may draft policies from classification (PII
    -> mask or sql_only), but a person approves every policy before it is
    enabled."""

    kind: Literal["access_policy"] = "access_policy"
    rule: PolicyRule
    applies_to: Annotated[tuple[Ref, ...], NoDuplicates] = link("Securable", default=(), inverse="governed_by")
    principals: Annotated[tuple[Ref, ...], NoDuplicates] = link("Principal", default=())
    except_principals: Annotated[tuple[Ref, ...], NoDuplicates] = link("Principal", default=())
    condition: Expression | None = None
    enabled: bool = True

    @model_validator(mode="after")
    def _check(self) -> "AccessPolicy":
        _unique((r.ref for r in self.applies_to), "applies_to target")
        overlap = {p.ref for p in self.principals} & {p.ref for p in self.except_principals}
        if overlap:
            raise ValueError(f"principals both included and excepted: {sorted(overlap)}")
        needs_targets = isinstance(self.rule, (RowFilterRule, DisclosureRule)) or (
            isinstance(self.rule, DenyRule) and not self.rule.denied_members)
        if needs_targets and not self.applies_to:
            raise ValueError(f"a {self.rule.kind} needs applies_to targets")
        return self


def expand_principals(principal_id: str, principals: Iterable[Principal]) -> frozenset[str]:
    """The principal plus every group it belongs to, transitively (ids and names)."""
    by_key: dict[str, Principal] = {}
    for p in principals:
        by_key[p.name] = p
        if p.id:
            by_key[p.id] = p
    out: set[str] = set()
    stack = [principal_id]
    while stack:
        key = stack.pop()
        if key in out:
            continue
        out.add(key)
        p = by_key.get(key)
        if p is not None:
            out.update(k for k in (p.id, p.name) if k)
            stack.extend(m.ref for m in p.member_of)
    return frozenset(out)


class AccessDecision(BaseModel):
    """Result of combining policies for one principal and some targets.

    How policies combine: any deny wins; EVERY applicable row filter applies
    (they are AND-ed, each narrows the rows; ``row_filter_combine``); every
    applicable mask applies; the strictest disclosure mode wins."""

    model_config = ConfigDict(frozen=True)
    denied: bool
    disclosure: DisclosureMode
    row_filters: tuple[str, ...] = ()      # policy names
    masks: tuple[str, ...] = ()
    conditional: tuple[str, ...] = ()      # applied, but a runtime must evaluate their condition
    redirect_to: str | None = None
    message: str | None = None
    row_filter_combine: Literal["and"] = "and"


def effective_access(principal_id: str, targets: Iterable[str], policies: Iterable[AccessPolicy],
                     principals: Iterable[Principal] = (), *,
                     resolve_target: Any = None) -> AccessDecision:
    """Combine policies: any deny wins, every row filter and mask applies,
    the strictest disclosure mode wins. Restrictions with a ``condition``
    are applied (conservative) and listed as conditional; a runtime
    evaluates them. ``resolve_target(ref, policy)`` turns a policy's target
    reference into the same kind of key as ``targets`` (a catalog path);
    without it the reference text is compared as written."""
    key = resolve_target or (lambda r, _p: r.ref)
    who = expand_principals(principal_id, principals)
    wanted = set(targets)
    denied = False
    mode = DisclosureMode.full_results
    redirect: str | None = None
    filters: list[str] = []
    masks: list[str] = []
    conditional: list[str] = []
    message: str | None = None
    for p in policies:
        if not p.enabled:
            continue
        if p.principals and not who & {r.ref for r in p.principals}:
            continue
        if who & {r.ref for r in p.except_principals}:
            continue
        rule_targets = {key(r, p) for r in p.applies_to}
        if isinstance(p.rule, ColumnMaskRule):
            rule_targets |= {key(r, p) for r in p.rule.targets}
        if isinstance(p.rule, DenyRule):
            rule_targets |= {key(r, p) for r in p.rule.denied_members}
        rule_targets.discard(None)
        if rule_targets and not rule_targets & wanted:
            continue
        if p.condition is not None:
            conditional.append(p.name)
        r = p.rule
        if isinstance(r, DenyRule):
            denied = True
        elif isinstance(r, RowFilterRule):
            filters.append(p.name)
        elif isinstance(r, ColumnMaskRule):
            masks.append(p.name)
        elif isinstance(r, DisclosureRule) and DISCLOSURE_ORDER[r.mode] > DISCLOSURE_ORDER[mode]:
            mode = r.mode
            redirect = r.redirect_to.ref if r.redirect_to else None
            message = r.message
    return AccessDecision(denied=denied, disclosure=mode, row_filters=tuple(filters), masks=tuple(masks),
                          conditional=tuple(conditional), redirect_to=redirect, message=message)


def attribute_values_of(principal_id: str, principals: Iterable[Principal]) -> dict[str, tuple[Any, ...]]:
    """Static user-attribute values a principal holds, its groups' included
    (the principal's own values come first). Keys are the attribute refs as
    written on the principal."""
    who = expand_principals(principal_id, principals)
    out: dict[str, list[Any]] = {}
    for p in sorted(principals, key=lambda p: (p.name != principal_id and p.id != principal_id)):
        if p.name in who or (p.id and p.id in who):
            for av in p.attribute_values:
                vals = out.setdefault(av.attribute.ref, [])
                vals.extend(v for v in av.values if v not in vals)
    return {k: tuple(v) for k, v in out.items()}


class BoundRowFilter(BaseModel):
    """A row filter with the asking user's attribute values put in: the
    predicate to add to the WHERE clause for this user.

    ``deny_all`` is True when the user holds no value (and the attribute has
    no default) for an attribute the filter reads: the user then sees no rows.
    ``predicate`` is the bound expression; ``sql`` is its text when it could
    be rendered."""

    model_config = ConfigDict(frozen=True, arbitrary_types_allowed=True)
    policy: str
    predicate: Any = None
    sql: str | None = None
    deny_all: bool = False
    missing: tuple[str, ...] = ()


def bind_row_filter(policy: AccessPolicy, values: dict[str, tuple[Any, ...]],
                    attributes: Iterable[UserAttribute] = (), resolve: Any = None) -> BoundRowFilter:
    """Put the user's attribute values into a row filter's predicate. Each
    session variable is replaced by a literal (one value) or the value list
    (several values; ``x IN (:region)`` becomes ``x IN ('EAST', 'WEST')``).
    ``values`` is keyed by attribute ref (``attribute_values_of``);
    ``resolve(ref, "UserAttribute")`` may map refs to attribute objects so
    an id and a name of the same attribute match. A missing value uses the
    attribute's ``default``; with no default the filter denies all rows."""
    rule = policy.rule
    if not isinstance(rule, RowFilterRule):
        raise TypeError(f"{policy.name} is not a row filter")
    attrs = {k: a for a in attributes for k in filter(None, (a.name, a.id))}

    def ident(ref: str) -> Any:
        if resolve is not None:
            try:
                return id(resolve(ref, "UserAttribute"))
            except LookupError:
                pass
        a = attrs.get(ref)
        return id(a) if a is not None else ref

    by_ident: dict[Any, tuple[Any, ...]] = {ident(k): v for k, v in values.items()}
    missing: list[str] = []
    if rule.predicate is None:
        return BoundRowFilter(policy=policy.name, sql=" AND ".join(t.text for t in rule.source_text) or None)

    def value_for(param: Any) -> tuple[Any, ...] | None:
        ref = param.binds.ref if param.binds else param.name
        got = by_ident.get(ident(ref))
        if got:
            return got
        attr = attrs.get(ref)
        if attr is None and resolve is not None:
            try:
                attr = resolve(ref, "UserAttribute")
            except LookupError:
                attr = None
        if attr is not None and attr.default is not None:
            return (attr.default,)
        missing.append(ref)
        return None

    def bind(node: Any) -> Any:
        if isinstance(node, BaseModel):
            if getattr(node, "kind", None) == "in" and node.items and any(
                    _is_session_var(i) for i in node.items):  # type: ignore[attr-defined]
                items: list[Any] = []
                for i in node.items:  # type: ignore[attr-defined]
                    if _is_session_var(i):
                        items += [_literal(v) for v in (value_for(i) or ())]
                    else:
                        items.append(bind(i))
                if not items:
                    return _literal(False)
                return node.model_copy(update={"value": bind(node.value), "items": tuple(items)})  # type: ignore[attr-defined]
            if _is_session_var(node):
                got = value_for(node)
                return _literal(got[0]) if got else _literal(None)
            upd = {f: bind(getattr(node, f)) for f in type(node).model_fields}
            return node.model_copy(update=upd)
        if isinstance(node, tuple):
            return tuple(bind(x) for x in node)
        return node

    bound = bind(rule.predicate)
    deny = bool(missing)
    return BoundRowFilter(policy=policy.name, predicate=None if deny else bound,
                          sql="FALSE" if deny else render_predicate(bound), deny_all=deny,
                          missing=tuple(dict.fromkeys(missing)))


def _is_session_var(node: Any) -> bool:
    return getattr(node, "kind", None) == "parameter" and getattr(getattr(node, "style", None), "value", None) == \
        "session_variable"


def _literal(v: Any) -> Any:
    from .sql import Literal_
    if isinstance(v, float):
        return Literal_(value=repr(v), numeric="approximate")
    return Literal_(value=v)


_SQL_OPS = {"eq": "=", "ne": "<>", "neq": "<>", "lt": "<", "lte": "<=", "le": "<=", "gt": ">", "gte": ">=", "ge": ">="}


def render_predicate(expr: Any) -> str | None:
    """Plain SQL text for a simple bound predicate (columns, literals,
    comparisons, IN lists, AND/OR/NOT). None when the expression holds
    anything else; a SQL renderer can then be used instead."""
    k = getattr(expr, "kind", None)
    if k == "literal":
        v = expr.value
        if v is None:
            return "NULL"
        if isinstance(v, bool):
            return "TRUE" if v else "FALSE"
        if isinstance(v, int) or getattr(expr, "numeric", None) is not None:
            return str(v)
        return "'" + str(v).replace("'", "''") + "'"
    if k == "column_ref":
        return ".".join((*expr.qualifier, expr.column))
    if k == "in":
        inner = [render_predicate(i) for i in expr.items]
        left = render_predicate(expr.value)
        if left is None or any(i is None for i in inner) or expr.subquery is not None:
            return None
        return f"{left} IN ({', '.join(inner)})"  # type: ignore[arg-type]
    if k == "comparison":
        op = _SQL_OPS.get(getattr(expr.op, "value", expr.op))
        l, r = render_predicate(expr.left), render_predicate(expr.right)
        return None if op is None or l is None or r is None else f"{l} {op} {r}"
    if k in ("and", "or", "logical"):
        ops = getattr(expr, "operands", None) or getattr(expr, "items", None)
        word = (getattr(getattr(expr, "op", None), "value", None) or k).upper()
        parts = [render_predicate(o) for o in ops or ()]
        return None if not parts or any(p is None for p in parts) else "(" + f" {word} ".join(parts) + ")"  # type: ignore[arg-type]
    if k == "not":
        inner = render_predicate(getattr(expr, "operand", None))
        return None if inner is None else f"NOT ({inner})"
    return None


def policy_findings(policy: AccessPolicy, attributes: Iterable[UserAttribute], resolve: Any = None) -> list[str]:
    """Session variables used by a policy's ``condition`` (and by a row
    filter's predicate) must name declared user attributes, exactly; a hash
    mask must be salted and must not use md5."""
    known = {k for a in attributes for k in filter(None, (a.name, a.id))}
    out = []
    exprs = [policy.condition]
    if isinstance(policy.rule, RowFilterRule):
        exprs.append(policy.rule.predicate)
    for e in exprs:
        for p in session_variables(e):
            ref = p.binds.ref if p.binds else p.name
            ok = ref in known
            if not ok and resolve is not None:
                try:
                    resolve(ref, "UserAttribute")
                    ok = True
                except LookupError:
                    ok = False
            if not ok:
                out.append(f"session variable {ref!r} is not a declared user attribute")
    if isinstance(policy.rule, ColumnMaskRule) and isinstance(policy.rule.strategy, HashMask):
        out += [f"hash mask of {policy.name}: {w}" for w in policy.rule.strategy.weaknesses()]
    return out


# ---------------------------------------------------------------------------
# Data quality checks and contracts (canonical home; ENGINEERING references them)
#
# Shift left, in plain words: test data as early in its journey as possible.
# Data travels source system -> ingestion (landing) -> staging (cleaned copies)
# -> transform (joins, business logic) -> mart (facts and dimensions) ->
# serving (semantic layer, dashboards, the agent). A missing customer_id caught
# when the ERP extract lands costs one rejected file; the same gap caught in
# the board dashboard means a wrong number was already read and maybe acted
# on. So each check says WHERE it runs (``stage``), how bad a failure is
# (``severity``), from how many bad rows it fails (thresholds) and how much
# the guarded asset matters (``criticality``). ``shift_left_findings`` flags
# important checks that only run at the end of the line.


@closed_enum
class CheckStage(str, Enum):
    """Where in the data's journey a check runs, earliest first.

    source_contract: at the producer's boundary, against the promise in a
    DataContract (the ERP team's extract must have these columns).
    ingestion: while loading or right after landing (file arrived, row count,
    schema drift). staging: on cleaned 1:1 copies (keys unique, codes valid).
    transform: on intermediate models (joins did not duplicate rows).
    mart: on business-facing facts and dimensions (net <= gross).
    serving: when people or the agent read it (semantic-layer totals match
    the blessed dashboard). Not the same as ``physical.LayerKind`` (where an
    object lives): source, ingestion and serving are moments, not layers
    ``STAGE_FOR_LAYER`` maps the two."""

    source_contract = "source_contract"
    ingestion = "ingestion"
    staging = "staging"
    transform = "transform"
    mart = "mart"
    serving = "serving"


STAGE_RANK: dict[CheckStage, int] = {st: i + 1 for i, st in enumerate(CheckStage)}
"""1 is the earliest (most shifted-left) stage."""

STAGE_FOR_LAYER: dict[str, CheckStage] = {
    "raw": CheckStage.ingestion, "staging": CheckStage.staging, "snapshot": CheckStage.staging,
    "intermediate": CheckStage.transform, "mart": CheckStage.mart, "semantic": CheckStage.serving,
}
"""Default stage for a check on an object in a ``physical.LayerKind`` layer
(keyed by the layer value so this module does not import ``physical``)."""


class NotNullCheck(ValueObject):
    """Columns must not be NULL.

    AI fill-in guidance: propose for keys and required business fields."""

    kind: Literal["not_null_check"] = "not_null_check"
    columns: tuple[str, ...] = Field(min_length=1)


class UniqueCheck(ValueObject):
    """The column combination is unique (the grain).

    AI fill-in guidance: the columns are the stated grain."""

    kind: Literal["unique_check"] = "unique_check"
    columns: tuple[str, ...] = Field(min_length=1)


class AcceptedValuesCheck(ValueObject):
    """A column only holds listed values.

    AI fill-in guidance: take values from a complete ValueDomain."""

    kind: Literal["accepted_values_check"] = "accepted_values_check"
    column: str
    values: tuple[str | int | float | bool, ...] = Field(min_length=1)
    allow_null: bool = False


class AcceptedRangeCheck(ValueObject):
    """A column's values lie within bounds (enforces a ValidRange).

    AI fill-in guidance: copy bounds from the documented ValidRange."""

    kind: Literal["accepted_range_check"] = "accepted_range_check"
    column: str
    minimum: Bound | None = None
    maximum: Bound | None = None
    inclusive: bool = True

    @model_validator(mode="after")
    def _bounded(self) -> "AcceptedRangeCheck":
        if self.minimum is None and self.maximum is None:
            raise ValueError("a range check needs a minimum or a maximum")
        return self


class RelationshipCheck(ValueObject):
    """Every value of ``column`` exists in ``to_column`` of ``to`` (referential integrity).

    AI fill-in guidance: one per declared foreign key or semantic relationship."""

    kind: Literal["relationship_check"] = "relationship_check"
    column: str
    to: Ref = link("Relation")
    to_column: str


class FreshnessCheck(ValueObject):
    """Freshness, in plain words: is the data recent enough? It looks at the
    newest value of ``timestamp_field`` and compares its age with the limits:
    yesterday's sales should be loaded by 06:00, so warn after 26 hours and
    fail after 36. Stale data gives answers that look right but describe the
    past (a stock-out already fixed, a week's sales missing).

    The limits are the guarded object's freshness promise
    (``Stewardship.freshness``): leave ``expectation`` empty and the check
    enforces that promise, so the numbers live in one place. Write an
    ``expectation`` only for an object that has no promise of its own;
    ``freshness_check_findings`` reports a check whose limits differ from the
    promise.

    AI fill-in guidance: leave expectation empty and put the promise on the
    guarded object's stewardship."""

    kind: Literal["freshness_check"] = "freshness_check"
    expectation: FreshnessExpectation | None = Field(
        default=None, description="Only when the guarded object states no promise of its own.")

    @model_validator(mode="after")
    def _has_limit(self) -> "FreshnessCheck":
        e = self.expectation
        if e is not None and e.warn_after is None and e.error_after is None:
            raise ValueError("a freshness check needs warn_after or error_after")
        if e is not None and e.timestamp_field is None:
            raise ValueError("a freshness check needs the timestamp_field to look at")
        return self

    def limits(self, promise: FreshnessExpectation | None) -> FreshnessExpectation | None:
        """The limits this check enforces: the guarded object's promise, else its own."""
        return promise or self.expectation


class CompletenessCheck(ValueObject):
    """Completeness, in plain words: is everything that should be there
    actually there? Two flavours. ``values``: the share of filled-in values
    in columns is high enough (at least 99.5% of sales lines carry a
    customer_id). ``records``: every expected row or batch arrived (all 42
    distribution centres sent yesterday's stock file; every day of the month
    has invoices). Freshness asks "is it recent?"; completeness asks "is it
    all here?" A table can be fresh and still half empty.

    AI fill-in guidance: values mode for required business fields whose
    nulls are tolerated in small numbers (use not_null when zero is the
    rule); records mode with ``expected_keys_from`` pointing at the master
    list (sites, products) and ``partition_by`` the business date."""

    kind: Literal["completeness_check"] = "completeness_check"
    mode: Literal["values", "records"] = "values"
    columns: tuple[str, ...] = Field(default=(), description="values mode: columns that should be filled in.")
    min_fraction: float = Field(default=1.0, ge=0, le=1, description="Share that must be present (0.995 = 99.5%).")
    expected_keys_from: Ref | None = link("Relation", default=None,
                                          description="records mode: master list of what should arrive.")
    key_columns: tuple[str, ...] = Field(default=(), description="records mode: keys matched against the master list.")
    expected_from_ingestion: Ref | None = link(
        "Ingestion", default=None,
        description="records mode: compare landed rows with the row count the extract (an Ingestion) reported.")
    expected_count: int | None = Field(default=None, ge=1, description="records mode: fixed number expected.")
    partition_by: str | None = Field(default=None, description="Business-date column; completeness per partition.")
    partition_grain: TimeUnit | None = None
    lookback: Duration | None = Field(default=None, description="How many recent partitions to check.")

    @model_validator(mode="after")
    def _shape(self) -> "CompletenessCheck":
        if self.mode == "values" and not self.columns:
            raise ValueError("a values completeness check needs columns")
        if self.mode == "records":
            if (self.expected_keys_from is None and self.expected_count is None and self.partition_by is None
                    and self.expected_from_ingestion is None):
                raise ValueError("a records completeness check needs expected_keys_from, expected_count, "
                                 "expected_from_ingestion or partition_by")
            if self.expected_keys_from is not None and not self.key_columns:
                raise ValueError("expected_keys_from needs key_columns to match on")
        if (self.partition_grain is not None) and self.partition_by is None:
            raise ValueError("partition_grain needs partition_by")
        return self


class RowCountCheck(ValueObject):
    """The row count lies within bounds, or within a tolerance of another relation.

    AI fill-in guidance: bounds from history; compare_to for copies and rollups."""

    kind: Literal["row_count_check"] = "row_count_check"
    minimum: int | None = Field(default=None, ge=0)
    maximum: int | None = Field(default=None, ge=0)
    compare_to: Ref | None = link("Relation", default=None)
    tolerance: float | None = Field(default=None, ge=0, le=1, description="Relative difference allowed with compare_to.")

    @model_validator(mode="after")
    def _check(self) -> "RowCountCheck":
        if self.minimum is None and self.maximum is None and self.compare_to is None:
            raise ValueError("a row count check needs bounds or compare_to")
        if self.minimum is not None and self.maximum is not None and self.minimum > self.maximum:
            raise ValueError("minimum is greater than maximum")
        return self


class CustomSqlCheck(ValueObject):
    """Any SQL; by default it passes when it returns no rows (dbt singular test).

    AI fill-in guidance: write the query to return the offending rows."""

    kind: Literal["custom_sql_check"] = "custom_sql_check"
    sql: ExpressionText
    passes_when: Literal["no_rows", "scalar_true", "scalar_zero"] = "no_rows"


class ExpressionCheck(ValueObject):
    """A row-level predicate that must be true for every row.

    AI fill-in guidance: one business rule per check (net <= gross)."""

    kind: Literal["expression_check"] = "expression_check"
    predicate: Expression


CheckSpec = Annotated[
    Union[NotNullCheck, UniqueCheck, AcceptedValuesCheck, AcceptedRangeCheck, RelationshipCheck, FreshnessCheck,
          CompletenessCheck, RowCountCheck, CustomSqlCheck, ExpressionCheck],
    Field(discriminator="kind"),
]


class FailureThreshold(ValueObject):
    """When failing rows turn a check into warn or error: a count or a
    fraction of rows (dbt warn_if / error_if).

    AI fill-in guidance: start strict (any failure) and loosen with evidence."""

    kind: Literal["failure_threshold"] = "failure_threshold"
    op: Literal["gt", "gte", "eq", "neq"] = "gt"
    value: float = Field(ge=0)
    unit: Literal["rows", "fraction"] = "rows"

    @model_validator(mode="after")
    def _fraction(self) -> "FailureThreshold":
        if self.unit == "fraction" and self.value > 1:
            raise ValueError("a fraction threshold must be within [0, 1]")
        return self


class QualityCheck(NamedElement, Stewarded):
    """A data-quality test on a relation or column: one typed ``spec`` (what
    is tested), the ``stage`` where it runs (shift left: as early as
    possible), a ``severity`` (warn, or error which stops the pipeline step),
    thresholds (from how many bad rows), the ``criticality`` of the asset it
    guards and an optional row filter. Results are observations
    (``knowledge.CheckResult``), not part of the definition.

    Example: "sales lines have a customer_id" runs at ``staging`` with
    severity error, warn above 0.1% missing, error above 0.5%, criticality
    critical because net sales feeds the board pack.

    AI fill-in guidance: propose not_null and unique from the grain,
    relationships from keys, accepted values from complete domains, freshness
    from load cadence, completeness from master lists; place each check at the
    earliest stage where its columns exist; a person sets severity and
    criticality for checks that block pipelines."""

    kind: Literal["quality_check"] = "quality_check"
    target: Ref = link("Testable", inverse="checked_by")
    spec: CheckSpec
    stage: CheckStage = Field(json_schema_extra=ai_hint(
        "Earliest stage where the tested columns exist: source_contract, ingestion, staging, transform, mart, "
        "serving.", infer_from="the layer of the target's schema (STAGE_FOR_LAYER)"))
    severity: Literal["warn", "error"] = "error"
    criticality: Criticality | None = Field(default=None, description=(
        "Criticality of the guarded asset or pipeline; None inherits the target's Stewardship.criticality."))
    warn_when: FailureThreshold | None = None
    error_when: FailureThreshold | None = None
    where: Expression | None = Field(default=None, description="Only rows matching this are checked.")

    @model_validator(mode="after")
    def _thresholds(self) -> "QualityCheck":
        w, e = self.warn_when, self.error_when
        if w is not None and e is not None and w.unit == e.unit and w.value > e.value:
            raise ValueError("warn_when exceeds error_when; the warning must trigger before the error")
        if self.severity == "warn" and e is not None:
            raise ValueError("a warn-severity check cannot have error_when; raise severity to error")
        return self

    def effective_criticality(self, target_stewardship: "Stewardship | None" = None) -> Criticality | None:
        """The check's own criticality, else the guarded asset's."""
        if self.criticality is not None:
            return self.criticality
        return target_stewardship.criticality if target_stewardship is not None else None

    def blocks_downstream(self, target_stewardship: "Stewardship | None" = None) -> bool:
        """True when a failure should stop downstream steps: error severity on a
        critical or high asset."""
        c = self.effective_criticality(target_stewardship)
        return self.severity == "error" and c in (Criticality.critical, Criticality.high)


def shift_left_findings(checks: Iterable[QualityCheck],
                        stewardship_of: Any = None) -> list[str]:
    """Advice for checks that guard important assets too late in the flow.

    ``stewardship_of(ref) -> Stewardship | None`` resolves a target's
    stewardship (optional). A critical or high check that runs only at
    ``serving`` is flagged: by then a wrong number has been read. Structural
    checks (not_null, unique, accepted values, relationships, completeness,
    freshness) on such assets at ``mart`` are flagged too: they belong at
    ingestion or staging, where the columns first appear."""
    structural = {"not_null_check", "unique_check", "accepted_values_check", "relationship_check",
                  "completeness_check", "freshness_check"}
    out: list[str] = []
    for c in checks:
        st = stewardship_of(c.target) if stewardship_of is not None else None
        crit = c.effective_criticality(st)
        if crit not in (Criticality.critical, Criticality.high):
            continue
        if c.stage == CheckStage.serving:
            out.append(f"{c.name}: {crit.value} check runs only at serving; add it at an earlier stage")
        elif c.stage == CheckStage.mart and c.spec.kind in structural:
            out.append(f"{c.name}: {c.spec.kind} on a {crit.value} asset runs at mart; move it to ingestion or staging")
    return out


class ContractColumn(ValueObject):
    """A column a data contract promises (name, type, nullability).

    AI fill-in guidance: copy from the published relation; changes are breaking."""

    kind: Literal["contract_column"] = "contract_column"
    name: str
    data_type: DataType
    nullable: bool = True
    description: str | None = None


class DataContract(NamedElement, Stewarded):
    """A promise by a producer to consumers about a relation: its columns,
    its quality checks (freshness is a FreshnessCheck), how breaches are
    handled and who consumes it.

    AI fill-in guidance: draft from the relation's columns and existing
    checks; the producing team approves; bump ``version`` on any breaking change."""

    kind: Literal["data_contract"] = "data_contract"
    target: Ref = link("Relation", inverse="contracted_by")
    version: str = "1.0.0"
    columns: tuple[ContractColumn, ...] = ()
    checks: tuple[QualityCheck, ...] = ()
    stage: CheckStage = Field(default=CheckStage.source_contract, description=(
        "Boundary where the contract is enforced: source_contract for a producer's promise, transform for a "
        "model contract enforced at build."))
    criticality: Criticality | None = None
    on_breach: Literal["warn", "alert", "block_pipeline", "block_consumers"] = "alert"
    consumers: Annotated[tuple[Ref, ...], NoDuplicates] = link("Principal", default=())
    enforced: bool = False

    @model_validator(mode="after")
    def _check(self) -> "DataContract":
        _unique((c.name for c in self.checks), "check name")
        _unique((c.name for c in self.columns), "contract column")
        for c in self.checks:
            if c.stage != self.stage:
                raise ValueError(f"contract check {c.name} runs at {c.stage.value} but the contract is enforced at "
                                 f"{self.stage.value}; a contract is checked at one boundary")
        if self.enforced and self.on_breach in ("block_pipeline", "block_consumers") and not self.checks:
            raise ValueError("an enforced, blocking contract needs at least one check")
        return self


# ---------------------------------------------------------------------------
# Lineage (canonical; ENGINEERING links pipelines through ``via``)


@closed_enum
class TransformationKind(str, Enum):
    identity = "identity"
    rename = "rename"
    cast = "cast"
    expression = "expression"
    aggregation = "aggregation"
    filter = "filter"
    join = "join"
    union = "union"
    window = "window"
    pivot = "pivot"
    unpivot = "unpivot"
    lookup = "lookup"
    semantic = "semantic"      # a semantic member computed from a column
    unknown = "unknown"


class LineageIdentity(ValueObject):
    """The name OpenLineage (and catalogs that speak it) use for a dataset or
    job: a namespace (where it lives, e.g. ``snowflake://acme.ap-southeast-1``
    or ``airflow://prod``) plus a name (``analytics.marts.fact_order_line``).
    Declaring it lets run events from the orchestrator join the model.
    It lives here so lineage edges can carry it.

    AI fill-in guidance: follow the OpenLineage naming spec for the engine."""

    kind: Literal["lineage_identity"] = "lineage_identity"
    namespace: str = Field(min_length=1)
    name: str = Field(min_length=1)


class OpenLineageFacet(ValueObject):
    """One OpenLineage facet kept on an imported lineage edge, verbatim:
    ``columnLineage``, ``schema``, ``dataQualityMetrics``, ``sql`` ... The
    facet's JSON is vendor data (never interpreted or migrated, like
    ``extensions``); ``schema_url`` says which facet version wrote it.

    AI fill-in guidance: copy facets from the run event as they are; do not
    rebuild them by hand."""

    kind: Literal["open_lineage_facet"] = "open_lineage_facet"
    facet: str = Field(min_length=1, description="Facet key, e.g. columnLineage, schema, dataQualityMetrics.")
    facet_on: Literal["job", "run", "input_dataset", "output_dataset"] = "output_dataset"
    schema_url: str | None = Field(default=None, alias="schemaURL", description="The facet's _schemaURL.")
    content: Extensions = Field(default_factory=Extensions, description="Facet JSON, verbatim.")


class LineageEdge(ModelElement):
    """Data flows from ``source`` to ``target``. Table level when both ends
    are relations, column level when both are columns or fields. A column
    built from two columns is two edges sharing ``via`` and ``expression``.
    Definition ancestry (extends, refinements) is NOT lineage.

    Edges imported from OpenLineage keep their identity: the ``job`` and the
    dataset names (``LineageIdentity``) plus the raw ``facets`` (column
    lineage, schema, data-quality metrics), so later run events join the
    same edge.

    AI fill-in guidance: parse transformation SQL to propose column edges
    (origin parsed); declared edges come from pipeline code; mark guesses
    as inferred; for OpenLineage imports set origin observed and copy job,
    datasets and facets."""

    kind: Literal["lineage_edge"] = "lineage_edge"
    source: Ref = link("LineageNode", inverse="feeds")
    target: Ref = link("LineageNode", inverse="fed_by")
    transformation: TransformationKind = TransformationKind.unknown
    expression: ExpressionText | None = None
    via: Ref | None = link("LineageProcess", default=None,
                           description="Job, model, query or pipeline step that moves the data (ENGINEERING).")
    origin: Literal["declared", "parsed", "inferred", "observed"] = "declared"
    job: LineageIdentity | None = Field(default=None, description="OpenLineage job (namespace, name) that produced the edge.")
    source_dataset: LineageIdentity | None = Field(default=None, description="OpenLineage name of the source dataset.")
    target_dataset: LineageIdentity | None = Field(default=None, description="OpenLineage name of the target dataset.")
    facets: tuple[OpenLineageFacet, ...] = Field(default=(), description="OpenLineage facets kept from the run event.")

    @model_validator(mode="after")
    def _no_self_loop(self) -> "LineageEdge":
        if self.source is not None and self.target is not None and self.source.ref == self.target.ref:
            raise ValueError("a lineage edge cannot point at itself")
        return self


class UsageStat(ModelElement):
    """How much an object was used in a period (an observation).

    AI fill-in guidance: computed from query logs; never typed by hand."""

    kind: Literal["usage_stat"] = "usage_stat"
    target: Ref = link("LineageNode")
    period_start: datetime
    period_end: datetime
    query_count: int = Field(default=0, ge=0)
    distinct_users: int = Field(default=0, ge=0)


class Snapshot(ModelElement):
    """An immutable saved copy of a versioned object's definition,
    stored as canonical JSON text (a dict would be mutable inside a frozen
    model).

    AI fill-in guidance: made by tooling with ``Snapshot.of``; never edited."""

    kind: Literal["snapshot"] = "snapshot"
    target: Ref = link("Versioned")
    version: str
    taken_at: datetime
    content: str = Field(description="The object serialized as JSON at that version.")

    @field_validator("content", mode="before")
    @classmethod
    def _to_text(cls, v: Any) -> Any:
        """Accept a v2 dict and freeze it as sorted JSON."""
        return json.dumps(v, sort_keys=True, default=str) if isinstance(v, dict) else v

    @classmethod
    def of(cls, obj: BaseModel, target: str, version: str, taken_at: datetime) -> "Snapshot":
        return cls(target=target, version=version, taken_at=taken_at,
                   content=json.dumps(obj.model_dump(mode="json", exclude_none=True), sort_keys=True))

    def restore(self, model: type[BaseModel]) -> BaseModel:
        return model.model_validate_json(self.content)


# ---------------------------------------------------------------------------
# Business glossary (SKOS-aligned)


@closed_enum
class MatchKind(str, Enum):
    """How exactly a semantic object implements a term (SKOS mapping relations)."""

    exact = "exact"        # skos:exactMatch: computing this object IS the term
    close = "close"        # skos:closeMatch: usable, with the noted difference
    broader = "broader"    # skos:broadMatch: the object is more general (needs a filter)
    narrower = "narrower"  # skos:narrowMatch: the object is a special case
    related = "related"    # skos:relatedMatch: useful context only


class TermBinding(ValueObject):
    """Links a glossary term to a semantic object it means: a measure,
    dimension, entity, segment or model (role ``GlossaryTarget``).

    AI fill-in guidance: bind exact only when the object computes the term
    with all its exclusions; otherwise close or broader with a note saying
    what differs."""

    kind: Literal["term_binding"] = "term_binding"
    target: Ref = link("GlossaryTarget", inverse="means_term")
    match: MatchKind = MatchKind.exact
    note: str | None = None


class ConfusableTerm(ValueObject):
    """'Not to be confused with': a nearby term and how the two differ.

    AI fill-in guidance: harvest from stakeholder corrections; say the
    difference in one sentence with the deciding factor."""

    kind: Literal["confusable_term"] = "confusable_term"
    term: Ref = link("GlossaryTerm")
    difference: str


class GlossaryTerm(NamedElement, Stewarded):
    """A business concept in plain words, with its synonyms and abbreviations,
    its place among other terms, and the semantic objects that compute it.

    SKOS alignment: name/label = prefLabel, ``synonyms`` = altLabel,
    ``abbreviations`` = altLabel (abbreviation), ``hidden_labels`` =
    hiddenLabel (misspellings, for search only), ``definition`` =
    skos:definition, ``scope_note``, ``examples``, ``broader`` and ``related``
    = semantic relations, ``bindings`` = mapping relations, ``scheme`` =
    inScheme. ``narrower`` is derived from ``broader`` (``narrower_terms``),
    never stored, so the two cannot disagree.

    Concept-to-entity ambiguity is the article's top failure mode, so a term
    states which entity it counts (``counts_entity``), its lookback window
    and its exclusions ("active customer": a pharmacy account with an
    invoiced order in the trailing 90 days, excluding internal and sample
    accounts).

    AI fill-in guidance: an AI may draft definitions and synonyms from docs
    and query logs (documentation_origin ai_drafted), but the definition,
    lookback and exclusions must be approved by the owning team before the
    term is certified."""

    kind: Literal["glossary_term"] = "glossary_term"
    cam_roles: ClassVar[frozenset[str]] = frozenset({"DisambiguationTarget", "KnowledgeSubject"})
    definition: str = Field(json_schema_extra=ai_hint(
        "One or two plain sentences a new employee understands; no formula.", human_approval=True))
    abbreviations: StrSet = ()
    hidden_labels: StrSet = ()
    scheme: str | None = Field(default=None, description="Domain or vocabulary this term belongs to (sales, supply ...).")
    scope_note: str | None = None
    examples: tuple[str, ...] = ()
    broader: Annotated[tuple[Ref, ...], NoDuplicates] = link("GlossaryTerm", default=(), inverse="narrower")
    related: Annotated[tuple[Ref, ...], NoDuplicates] = link("GlossaryTerm", default=())
    bindings: tuple[TermBinding, ...] = ()
    counts_entity: Ref | None = link("Entity", default=None, description="The business thing the term counts or describes.")
    lookback_window: Duration | None = Field(default=None, json_schema_extra=ai_hint(
        "Trailing window the term implies (active = ordered in last 90 days).", human_approval=True))
    exclusions: tuple[str, ...] = Field(default=(), json_schema_extra=ai_hint(
        "Rows or accounts the term leaves out.", human_approval=True))
    not_to_be_confused_with: tuple[ConfusableTerm, ...] = ()

    @model_validator(mode="after")
    def _check(self) -> "GlossaryTerm":
        _unique((s.lower() for s in self.synonyms + self.abbreviations), "synonym or abbreviation")
        own = {self.name, self.id} - {None}
        for r in self.broader + self.related + tuple(c.term for c in self.not_to_be_confused_with):
            if r.ref in own:
                raise ValueError("a term cannot point at itself")
        overlap = {r.ref for r in self.broader} & {r.ref for r in self.related}
        if overlap:
            raise ValueError(f"a term cannot be both broader and related: {sorted(overlap)}")
        _unique((b.target.ref for b in self.bindings), "binding target")
        exact = [b for b in self.bindings if b.match == MatchKind.exact]
        if self.stewardship and self.stewardship.certified and self.bindings and not exact:
            raise ValueError("a certified term with bindings needs at least one exact binding")
        return self


def narrower_terms(term: GlossaryTerm, glossary: Iterable[GlossaryTerm]) -> list[GlossaryTerm]:
    """Terms whose ``broader`` names this term (derived skos:narrower)."""
    keys = {term.name, term.id} - {None}
    return [t for t in glossary if any(b.ref in keys for b in t.broader)]


def related_terms(term: GlossaryTerm, glossary: Iterable[GlossaryTerm]) -> list[GlossaryTerm]:
    """skos:related is symmetric: terms this one names, plus terms naming it."""
    keys = {term.name, term.id} - {None}
    named = {r.ref for r in term.related}
    return [t for t in glossary
            if t is not term and ((({t.name, t.id} - {None}) & named) or any(r.ref in keys for r in t.related))]


def label_key(text: str) -> str:
    """How labels are compared: case-folded, underscores and hyphens as
    spaces, runs of spaces collapsed. "Net_Sales" and "net sales" are one label."""
    return " ".join(text.replace("_", " ").replace("-", " ").casefold().split())


def term_labels(term: GlossaryTerm) -> list[tuple[str, str]]:
    """(kind, label) pairs a term answers to: name, label, synonyms,
    abbreviations and hidden labels."""
    out = [("name", term.name)]
    if term.label:
        out.append(("label", term.label))
    out += [("synonym", x) for x in term.synonyms]
    out += [("abbreviation", x) for x in term.abbreviations]
    out += [("hidden label", x) for x in term.hidden_labels]
    return out


def glossary_findings(glossary: Iterable[GlossaryTerm], resolve: Any = None) -> list[str]:
    """Integrity rules for a glossary (SKOS asks for the first two):

    - one label (name, label, synonym or abbreviation, compared with
      ``label_key``) belongs to one term only within a scheme; otherwise the
      agent cannot know which term a word means;
    - ``broader`` links form no cycle (a term cannot be broader than itself);
    - a deprecated or retired term should not be the broader term of a live one.

    ``resolve(ref, "GlossaryTerm")`` maps refs to terms (exact; ids and
    names). Without it, refs are matched to term names and ids exactly."""
    terms = list(glossary)
    out: list[str] = []
    owners: dict[tuple[str | None, str], list[tuple[str, str]]] = {}
    for t in terms:
        for kind, lab in term_labels(t):
            owners.setdefault((t.scheme, label_key(lab)), []).append((t.name, kind))
    for (scheme, lab), who in sorted(owners.items(), key=lambda kv: (kv[0][0] or "", kv[0][1])):
        names = sorted({n for n, _ in who})
        if len(names) > 1:
            out.append(f"glossary label {lab!r} belongs to several terms"
                       + (f" in scheme {scheme}" if scheme else "") + f": {', '.join(names)}")
    by_key = {k: t for t in terms for k in filter(None, (t.name, t.id))}

    def find(ref: Ref) -> GlossaryTerm | None:
        if resolve is not None:
            try:
                return resolve(ref.ref, "GlossaryTerm")
            except LookupError:
                return None
        return by_key.get(ref.ref)

    reported: set[frozenset[str]] = set()
    for t in terms:
        stack: list[tuple[GlossaryTerm, tuple[str, ...]]] = [(t, (t.name,))]
        while stack:
            cur, path = stack.pop()
            for b in cur.broader:
                nxt = find(b)
                if nxt is None:
                    continue
                if nxt is t:
                    key = frozenset(path)
                    if key not in reported:
                        reported.add(key)
                        out.append(f"glossary broader links form a cycle: {' -> '.join(path + (t.name,))}")
                elif nxt.name not in path and len(path) < 50:
                    stack.append((nxt, path + (nxt.name,)))
        live = effective_status(t, t.stewardship) not in (LifecycleStatus.deprecated, LifecycleStatus.retired)
        for b in t.broader:
            nxt = find(b)
            if live and nxt is not None and nxt.stewardship is not None and effective_status(
                    nxt, nxt.stewardship) in (LifecycleStatus.deprecated, LifecycleStatus.retired):
                out.append(f"term {t.name}: broader term {nxt.name} is {nxt.stewardship.lifecycle.status.value}")
    return out


# ---------------------------------------------------------------------------
# Checks that need resolved objects (the model validators cannot see types)


def mask_findings(rule: ColumnMaskRule, resolve: Any) -> list[str]:
    """Check a mask strategy against the resolved targets' data types.
    ``resolve`` maps a Ref string to the target object (e.g. Catalog.resolve)."""
    out = []
    for t in rule.targets:
        try:
            obj = resolve(t.ref)
        except LookupError:
            out.append(f"{t.ref}: does not resolve")
            continue
        dt = getattr(obj, "data_type", None)
        if dt is not None and not rule.strategy.accepts(dt.family):
            out.append(f"{t.ref}: {rule.strategy.kind} does not work on {dt.family.value}")
    return out


def stewardship_findings(st: Stewardship, principals: Iterable[Principal]) -> list[str]:
    """Cross-checks that need the principal list: owners must exist and not
    be groups, owning teams must be groups, human approvers must be users."""
    by_key: dict[str, Principal] = {}
    for p in principals:
        by_key[p.name] = p
        if p.id:
            by_key[p.id] = p
    out = []

    def kind_of(ref: Ref | None) -> str | None:
        if ref is None:
            return None
        p = by_key.get(ref.ref)
        return p.principal_type if p else "missing"

    if st.owner is not None and kind_of(st.owner) in ("group", "missing"):
        out.append(f"owner {st.owner.ref}: must be an existing user, role or service, not a group")
    if st.owning_team is not None and kind_of(st.owning_team) != "group":
        out.append(f"owning_team {st.owning_team.ref}: must be a group principal")
    for a in st.authorship.approvals:
        if a.by.actor_type == ActorType.human and a.by.principal is not None and kind_of(a.by.principal) != "user":
            out.append(f"approval by {a.by.principal.ref}: a human approver must be a user principal")
    return out
