"""Verified queries, the canonical format (model 4.1, additive to 4.0).

A verified query (VQ) is a business question a person answered, checked and
signed, kept so that an answering agent searches it FIRST and reuses the
signed answer instead of composing a new one. ``knowledge.VerifiedQuery``
holds the parts defined here.

Design rule: every fact is stated ONCE. What can be derived is derived:

  stated                                   derived (never stored)
  ---------------------------------------  -----------------------------------------
  question, paraphrases                    the concepts it answers (from the answer)
  description: what it computes, in words  result columns of a governed query
  the answer, ONE of:                      compiled SQL of a governed query
    semantic_query  governed measures by   the plan's SQL (one CTE per step)
                    dimensions (+ filters,   and each step's dependencies
                    order, limit)          shape: top N (a limit parameter),
    sql             one text per dialect     comparison (a comparing period),
                    (logic no governed       to-date (a to-date period value)
                    measure expresses)     units and additivity of governed columns
    steps           a named plan: each     tables and columns read (graph walk)
                    step says its purpose  which access policies apply (hooks)
                    and is a governed      the question to ask for a missing value
                    query, SQL, or reuse   phrase -> concept (glossary, synonyms)
                    of another VQ          links to every node it mentions
  parameters: typed slots                    (graph edges, both ways)
  decisions: the candidate it takes for    staleness (hashes of definitions)
    each disambiguation rule it depends on
  not_for: near misses and where to go
  result: columns of a SQL/plan answer
    (a governed ref, or a meaning + unit +
    whether rows add up); a step marked
    part is also returned, by its name
  small_counts: hide rows under k
  pivot: columns from the data
  (tests: expected rows live in a separate test file, VQTestSuite)
  caveats: what must always be said
  verification: who signed, when, the
    hashes of the content and of every
    definition it relies on, and the
    signer's signature over both

Security is never written in a VQ. The runtime replaces every read of a
physical table with a subquery secured for the caller (row filters and masks
derived from the access policies and relationships), so a VQ never runs with
its signer's rights and cannot forget a filter.

The one hook in SQL:
  {{filter:<param>:<column sql>}}   a member/number parameter as a predicate
                                    (= / <> / >= / <=, IN for several values),
                                    or 1=1 when it defaults to all
A period parameter ``p`` is :p_start and :p_end (or :p_end_excl, the day
after, for timestamps); comparing periods add :p_cmp_start and :p_cmp_end.
A date is :name, a limit :name.
"""
from __future__ import annotations

import calendar
import hashlib
import json
import re
from datetime import date, timedelta
from enum import Enum
from typing import Annotated, Any, ClassVar, Literal, Union

from pydantic import Field, model_validator

from .core import ExpressionText, NamedElement, NoDuplicates, Ref, StrSet, ValueObject, closed_enum, link
from .semantic import SemanticQuery

RefSet = Annotated[tuple[Ref, ...], NoDuplicates]
Scalar = Union[bool, int, float, str]
ParamValue = Union[Scalar, tuple[Scalar, ...]]
_IDENT = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
_PLACEHOLDER = re.compile(r"(?<![:\w]):([A-Za-z_][A-Za-z0-9_]*)\b")
_HOOK = re.compile(r"\{\{(filter):([A-Za-z0-9_.]+):([^}]+)\}\}")
_ANY_HOOK = re.compile(r"\{\{([^}]*)\}\}")


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def placeholders(sql: str) -> set[str]:
    """Named :params in SQL text (not ::casts, not inside quoted strings, not in hooks)."""
    stripped = re.sub(r"'(?:[^']|'')*'", "''", sql)
    return set(_PLACEHOLDER.findall(_ANY_HOOK.sub("", stripped)))


def hooks(sql: str) -> list[tuple[str, str, str]]:
    """(kind, policy or parameter, column sql) for each hook in SQL text."""
    return [(k, p, c.strip()) for k, p, c in _HOOK.findall(sql)]


# ---------------------------------------------------------------------------
# Periods


PERIOD_TOKENS = frozenset({
    "last_full_month", "last_full_quarter", "last_full_year", "last_full_fiscal_year", "last_full_fiscal_quarter",
    "last_full_week", "mtd", "qtd", "ytd", "fytd", "fqtd", "wtd", "today", "yesterday",
})
_TOKEN_GRAIN = {"last_full_month": "month", "last_full_quarter": "quarter", "last_full_year": "year",
                "last_full_fiscal_year": "fiscal_year", "last_full_fiscal_quarter": "fiscal_quarter",
                "last_full_week": "week", "today": "day", "yesterday": "day"}
PERIOD_GRAINS = frozenset({"year", "quarter", "month", "fiscal_year", "fiscal_quarter", "week", "day", "span",
                           "trailing", "to_date"})
# a period parameter that lists no grains takes every whole, finished span; a
# period that runs to today (to_date) is opt-in, as it compares unequal lengths
DEFAULT_PERIOD_GRAINS = PERIOD_GRAINS - {"to_date"}
_PERIOD_RE = re.compile(
    r"^(?:(?P<y>\d{4})(?:-(?P<m>\d{2})|-Q(?P<q>[1-4]))?"
    r"|FY(?P<fy>\d{4})(?:-Q(?P<fq>[1-4]))?"
    r"|(?P<a>\d{4}-\d{2}-\d{2})\.\.(?P<b>\d{4}-\d{2}-\d{2})"
    r"|trailing_(?P<tn>\d{1,2})_(?P<tu>months|days|weeks)"
    r"|(?P<tok>[a-z_]+))$")


def _month_end(y: int, m: int) -> date:
    return date(y, m, calendar.monthrange(y, m)[1])


def _add_months(d: date, n: int) -> date:
    k = d.year * 12 + d.month - 1 + n
    return date(k // 12, k % 12 + 1, 1)


_DAY_RE = re.compile(r"\d{4}-\d{2}-\d{2}")     # one calendar day


def period_grain(value: str) -> str:
    """year, quarter, month, fiscal_year, fiscal_quarter, week, day, span
    (explicit dates), trailing or to_date. Raises on anything else."""
    if _DAY_RE.fullmatch(str(value).strip()):
        return "day"
    m = _PERIOD_RE.match(str(value).strip())
    if not m:
        raise ValueError(f"not a period: {value!r}")
    g = m.groupdict()
    if g["y"]:
        return "month" if g["m"] else "quarter" if g["q"] else "year"
    if g["fy"]:
        return "fiscal_quarter" if g["fq"] else "fiscal_year"
    if g["a"]:
        return "span"
    if g["tn"]:
        return "trailing"
    if g["tok"] not in PERIOD_TOKENS:
        raise ValueError(f"unknown period token {g['tok']!r}")
    return _TOKEN_GRAIN.get(g["tok"], "to_date")


def resolve_period(value: str, now: date, fiscal_start_month: int = 1, week_start: int = 0) -> tuple[date, date]:
    """A period value as (first day, last day), both inclusive. ``now`` is the
    as-of day (last day of complete data); to-date periods end on it. Fiscal
    years are named by their START year (FY2025 starts in 2025); the calendar
    gives the start month and week start."""
    if _DAY_RE.fullmatch(str(value).strip()):
        d = date.fromisoformat(str(value).strip())
        return d, d
    m = _PERIOD_RE.match(str(value).strip())
    if not m:
        raise ValueError(f"not a period: {value!r}")
    g = m.groupdict()
    if g["y"]:
        y = int(g["y"])
        if g["m"]:
            mo = int(g["m"])
            if not 1 <= mo <= 12:
                raise ValueError(f"bad month in {value!r}")
            return date(y, mo, 1), _month_end(y, mo)
        if g["q"]:
            q = int(g["q"])
            return date(y, 3 * q - 2, 1), _month_end(y, 3 * q)
        return date(y, 1, 1), date(y, 12, 31)
    if g["fy"]:
        s = date(int(g["fy"]), fiscal_start_month, 1)
        if g["fq"]:
            s = _add_months(s, 3 * (int(g["fq"]) - 1))
            return s, _add_months(s, 3) - timedelta(days=1)
        return s, _add_months(s, 12) - timedelta(days=1)
    if g["a"]:
        a, b = date.fromisoformat(g["a"]), date.fromisoformat(g["b"])
        if b < a:
            raise ValueError(f"period ends before it starts: {value!r}")
        return a, b
    if g["tn"]:
        n, unit = int(g["tn"]), g["tu"]
        if n < 1:
            raise ValueError("a trailing period needs N >= 1")
        if unit == "months":                       # the N full months ending at the last full month
            e = _month_end(now.year, now.month) if now == _month_end(now.year, now.month) \
                else date(now.year, now.month, 1) - timedelta(days=1)
            return _add_months(date(e.year, e.month, 1), -(n - 1)), e
        span = n if unit == "days" else 7 * n
        return now - timedelta(days=span - 1), now
    tok = g["tok"]
    month1 = date(now.year, now.month, 1)
    q1 = date(now.year, 3 * ((now.month - 1) // 3) + 1, 1)
    fy1 = date(now.year if now.month >= fiscal_start_month else now.year - 1, fiscal_start_month, 1)
    fq1 = _add_months(fy1, 3 * (((now.year * 12 + now.month) - (fy1.year * 12 + fy1.month)) // 3))
    wk1 = now - timedelta(days=(now.weekday() - week_start) % 7)
    table = {
        "today": (now, now), "yesterday": (now - timedelta(days=1), now - timedelta(days=1)),
        "mtd": (month1, now), "qtd": (q1, now), "ytd": (date(now.year, 1, 1), now), "fytd": (fy1, now),
        "fqtd": (fq1, now), "wtd": (wk1, now),
        "last_full_month": _last_full(month1, 1, now),
        "last_full_quarter": _last_full(q1, 3, now),
        "last_full_year": _last_full(date(now.year, 1, 1), 12, now),
        "last_full_fiscal_year": _last_full(fy1, 12, now),
        "last_full_fiscal_quarter": _last_full(fq1, 3, now),
        "last_full_week": (wk1, wk1 + timedelta(days=6)) if now == wk1 + timedelta(days=6)
        else (wk1 - timedelta(days=7), wk1 - timedelta(days=1)),
    }
    if tok not in table:
        raise ValueError(f"unknown period token {tok!r}")
    return table[tok]


def _last_full(start: date, months: int, now: date) -> tuple[date, date]:
    """The latest period of `months` months, from the one starting at
    `start` (which holds `now`), that is complete on `now`: `now` is the
    last day the data covers, so a period ending on it is full."""
    end = _add_months(start, months) - timedelta(days=1)
    if now >= end:
        return start, end
    return _add_months(start, -months), start - timedelta(days=1)


def shift_period(span: tuple[date, date], by: Literal["prior_period", "prior_year"]) -> tuple[date, date]:
    """The comparison span: the same length just before (prior_period; whole
    months shift by months), or the same days a year earlier (prior_year;
    a month end stays a month end)."""
    a, b = span
    if by == "prior_year":
        a2 = date(a.year - 1, a.month, min(a.day, calendar.monthrange(a.year - 1, a.month)[1]))
        b2 = _month_end(b.year - 1, b.month) if b == _month_end(b.year, b.month) else \
            date(b.year - 1, b.month, min(b.day, calendar.monthrange(b.year - 1, b.month)[1]))
        return a2, b2
    if a.day == 1 and b == _month_end(b.year, b.month):
        n = (b.year * 12 + b.month) - (a.year * 12 + a.month) + 1
        return _add_months(a, -n), a - timedelta(days=1)
    n = (b - a).days + 1
    return a - timedelta(days=n), a - timedelta(days=1)


# ---------------------------------------------------------------------------
# Parameters


@closed_enum
class ParamType(str, Enum):
    period = "period"    # a closed span: 2025, FY2025, 2025-Q3, 2026-03, last_full_month, fytd, trailing_3_months...
    date = "date"        # one day: an as-of date
    member = "member"    # a value (or values) of a governed dimension
    number = "number"    # a threshold
    limit = "limit"      # N in "top N": makes the VQ a top-N answer
    boolean = "boolean"
    text = "text"
    grouping = "grouping"  # the caller picks how to group: one of ``choices`` (dimensions) or ``grains`` (time)


# time grains a grouping parameter may offer (a group per day, week, month ...)
GROUPING_GRAINS = frozenset({"day", "week", "month", "quarter", "year", "fiscal_quarter", "fiscal_year"})


class VQParameter(NamedElement):
    """A slot the question fills. One field says required or not: a
    parameter with no ``default`` is required (the agent asks "Which
    <label>?"); ``default: all`` on a member parameter means no filter.

    ``binds``: the dimension a member parameter takes values from (its value
    list is the allowed values), or the time dimension a period or date
    filters. ``grains``: the period grains accepted (none listed: every
    grain but to_date, see ``accepted_grains``); for a grouping, the time
    grains offered. ``choices``: the dimensions a grouping offers; the
    governed query (or every governed step) groups by the one picked, in
    an output column named like the parameter. ``comparison``: the
    period is compared with the prior period or year. ``operator``: how a
    member/number value filters. ``ties``: whether a limit keeps ties.

    AI fill-in guidance: one parameter per slot that varies between
    paraphrases; never hard-code a period people change."""

    kind: Literal["vq_parameter"] = "vq_parameter"
    cam_roles: ClassVar[frozenset[str]] = frozenset({"Bindable"})
    type: ParamType
    binds: Ref | None = link("KnowledgeSubject", default=None, inverse="parameter_of")
    default: ParamValue | None = None
    grains: StrSet = ()
    choices: RefSet = link("KnowledgeSubject", default=(), inverse="choice_in")
    comparison: Literal["prior_period", "prior_year"] | None = None
    multiple: bool = False
    operator: Literal["eq", "not_eq", "gte", "lte"] = "eq"
    minimum: float | None = None
    maximum: float | None = None
    ties: Literal["included", "broken"] | None = None

    @property
    def accepted_grains(self) -> frozenset[str]:
        return frozenset(self.grains) or (DEFAULT_PERIOD_GRAINS if self.type == ParamType.period else frozenset())

    def choice(self, value: Any) -> tuple[str, str] | None:
        """("grain", g) or ("dimension", ref) for a grouping value; a dimension
        is named by its ref or its model and member (ship_to.region): a bare
        member name (region) could mean another model's member, so it is no
        choice. None when the value is not exactly one offered choice."""
        v = str(value)
        if v in self.grains:
            return ("grain", v)
        hits = [r.ref for r in self.choices if r.ref == v or ("." in v and r.ref.endswith("." + v))]
        return ("dimension", hits[0]) if len(hits) == 1 else None

    @property
    def required(self) -> bool:
        return self.default is None

    @property
    def ask(self) -> str:
        return f"Which {self.label or self.name.replace('_', ' ')}?"

    @property
    def sql_names(self) -> tuple[str, ...]:
        if self.type != ParamType.period:
            return (self.name,)
        cmp = (f"{self.name}_cmp_start", f"{self.name}_cmp_end") if self.comparison else ()
        return (f"{self.name}_start", f"{self.name}_end") + cmp

    def check_value(self, value: ParamValue) -> list[str]:
        """Problems with a value for this parameter (empty when fine)."""
        if value == "all" and self.type == ParamType.member:
            return []
        if self.type == ParamType.grouping:
            if isinstance(value, tuple) or self.choice(value) is None:
                offered = sorted(self.grains) + [r.ref for r in self.choices]
                return [f"{self.name}: {value!r} is not one of the groupings offered ({', '.join(offered)})"]
            return []
        if isinstance(value, tuple) and not self.multiple:
            return [f"{self.name} takes one value"]
        out = []
        for v in value if isinstance(value, tuple) else (value,):
            if self.type == ParamType.period:
                try:
                    g = period_grain(str(v))
                except ValueError as e:
                    out.append(str(e))
                    continue
                if g not in self.accepted_grains:
                    out.append(f"{self.name}: a {g} period is not accepted (accepts {', '.join(sorted(self.accepted_grains))})")
            elif self.type == ParamType.date and str(v) not in ("today", "yesterday"):
                try:
                    date.fromisoformat(str(v))
                except ValueError:
                    out.append(f"{self.name}: {v!r} is not a date")
            elif self.type in (ParamType.number, ParamType.limit):
                if isinstance(v, bool) or not isinstance(v, (int, float)) or (
                        self.type == ParamType.limit and not float(v).is_integer()):
                    out.append(f"{self.name}: {v!r} is not a{' whole' if self.type == ParamType.limit else ''} number")
                elif (self.minimum is not None and v < self.minimum) or (self.maximum is not None and v > self.maximum):
                    out.append(f"{self.name}: {v} is outside {self.minimum:g}..{self.maximum:g}")
            elif self.type == ParamType.boolean and not isinstance(v, bool):
                out.append(f"{self.name}: {v!r} is not true/false")
        return out

    @model_validator(mode="after")
    def _check(self) -> "VQParameter":
        t = self.type
        if not _IDENT.fullmatch(self.name):
            raise ValueError(f"parameter name {self.name!r} must be an identifier (it is a SQL placeholder)")
        if set(self.grains) - PERIOD_GRAINS:
            raise ValueError(f"unknown period grains {sorted(set(self.grains) - PERIOD_GRAINS)}")
        if self.grains and t not in (ParamType.period, ParamType.grouping):
            raise ValueError(f"{self.name}: only a period or a grouping lists grains")
        if t == ParamType.grouping:
            if not (self.choices or self.grains):
                raise ValueError(f"grouping {self.name!r} offers nothing: list choices (dimensions) and/or grains")
            if set(self.grains) - GROUPING_GRAINS:
                raise ValueError(f"grouping {self.name!r}: {sorted(set(self.grains) - GROUPING_GRAINS)} are not time grains to group by")
            if self.binds is not None:
                raise ValueError(f"grouping {self.name!r} binds nothing: its choices say what it groups by")
        elif self.choices:
            raise ValueError(f"{self.name}: only a grouping offers choices")
        if self.comparison and t != ParamType.period:
            raise ValueError(f"{self.name}: comparison applies to periods")
        if t == ParamType.member and self.binds is None:
            raise ValueError(f"member parameter {self.name!r} must bind the dimension whose values it takes")
        if self.multiple and t != ParamType.member:
            raise ValueError(f"{self.name}: only member parameters take several values")
        if self.operator != "eq" and t not in (ParamType.member, ParamType.number):
            raise ValueError(f"{self.name}: operator applies to member and number parameters")
        if self.operator in ("gte", "lte") and t == ParamType.member:
            raise ValueError(f"{self.name}: member values compare with eq or not_eq")
        if (self.minimum is not None or self.maximum is not None) and t not in (ParamType.number, ParamType.limit):
            raise ValueError(f"{self.name}: minimum/maximum apply to numbers and limits")
        if (self.ties is not None) != (t == ParamType.limit):
            raise ValueError(f"{self.name}: a limit says whether ties are included or broken; only a limit does")
        if self.default == "all" and t != ParamType.member:
            raise ValueError(f"{self.name}: only a member parameter defaults to all")
        if self.default is not None:
            probs = self.check_value(self.default)
            if probs:
                raise ValueError(f"default of {self.name!r}: {'; '.join(probs)}")
        return self


class ParamBinding(ValueObject):
    """A value for a parameter: a literal, or (in a step that reuses
    another VQ) the value of one of this VQ's parameters."""

    kind: Literal["param_binding"] = "param_binding"
    parameter: str
    value: ParamValue | None = None
    from_parameter: str | None = None

    @model_validator(mode="after")
    def _one(self) -> "ParamBinding":
        if (self.value is None) == (self.from_parameter is None):
            raise ValueError(f"binding for {self.parameter!r}: give a value or from_parameter, exactly one")
        return self


# ---------------------------------------------------------------------------
# Decisions and near misses


class Decision(ValueObject):
    """The candidate this VQ takes for a disambiguation rule ("customer"
    means ship_to here). The rule says what the phrase may mean; the VQ says
    which meaning it answers, once. A question that picks another candidate,
    or none where the rule asks, is not this VQ."""

    kind: Literal["vq_decision"] = "vq_decision"
    rule: Ref = link("DisambiguationRule", inverse="decided_in")
    candidate: str = Field(min_length=1)


class NearMiss(ValueObject):
    """A question that looks like this VQ but must not be answered by it,
    and where to send it: ``instead`` (another VQ or a governed measure) or
    ``do`` (ask, refuse, or leave it to the agent). ``when`` lists governed
    concepts whose presence in the question triggers it; without them the
    phrase is matched in the question text.

    AI fill-in guidance: write one for each way a reader could stretch the
    VQ that the match itself does not already rule out (a different
    grouping or measure is ruled out already)."""

    kind: Literal["near_miss"] = "near_miss"
    phrase: str = Field(min_length=1)
    reason: str = Field(min_length=1)
    when: RefSet = link("KnowledgeSubject", default=(), inverse="warned_in")
    instead: Ref | None = link("KnowledgeSubject", default=None, inverse="redirected_from")
    do: Literal["ask", "refuse", "agent"] | None = None

    @model_validator(mode="after")
    def _one(self) -> "NearMiss":
        if (self.instead is None) == (self.do is None):
            raise ValueError(f"near miss {self.phrase!r}: give instead or do, exactly one")
        return self


# ---------------------------------------------------------------------------
# Result columns (stated only for SQL and plan answers)


class ResultColumn(ValueObject):
    """One output column of a SQL or plan answer, in order. A column that
    carries a governed object names it in ``ref`` and says nothing else (its
    meaning, unit and additivity come from the object). A column with no
    governed object says what it means; if it is a number people might add,
    ``adds_up`` says whether rows can be summed (no for rates, averages,
    distinct counts, ranks and shares; not_over_time for balances). A
    column of time rows says its ``grain`` (one row per month), which a
    governed query shows by itself."""

    kind: Literal["result_column"] = "result_column"
    name: str
    ref: Ref | None = link("KnowledgeSubject", default=None, inverse="output_of")
    meaning: str | None = None
    unit: str | None = None
    unit_from: str | None = Field(default=None, description="The column holding each row's unit (currency_code).")
    adds_up: Literal["yes", "no", "not_over_time"] | None = None
    grain: str | None = Field(default=None, description="For a column of time rows: one row per this grain (month).")
    nullable: bool = False

    @model_validator(mode="after")
    def _check(self) -> "ResultColumn":
        if (self.ref is None) == (self.meaning is None):
            raise ValueError(f"column {self.name!r}: a governed ref or a meaning, exactly one")
        if self.ref is not None and (self.unit or self.unit_from or self.adds_up):
            raise ValueError(f"column {self.name!r}: unit and adds_up come from {self.ref.ref}; do not restate them")
        if self.unit and self.unit_from:
            raise ValueError(f"column {self.name!r}: a fixed unit or unit_from, not both")
        if (self.unit or self.unit_from) and self.adds_up is None:
            raise ValueError(f"column {self.name!r} is a quantity: say whether rows add up")
        if self.grain is not None and (self.grain not in GROUPING_GRAINS or self.adds_up is not None):
            raise ValueError(f"column {self.name!r}: a grain is one of {sorted(GROUPING_GRAINS)}, on a time column")
        return self

    @property
    def is_measure(self) -> bool | None:
        """True/False for a meaning-only column; None when the ref decides."""
        return None if self.ref is not None else self.adds_up is not None


# ---------------------------------------------------------------------------
# Plans


class VQStep(NamedElement):
    """One step of a plan (a complex VQ). ``purpose`` says in plain words
    what it does; ``answers`` is the smaller question it alone answers (so a
    part of a big VQ can be reused). The body is exactly one of a governed
    ``semantic_query``, ``sql`` (reads earlier steps by name, as tables, and
    :params) or ``reuse`` of another VQ. Which steps it reads is derived from
    its SQL; the plan's SQL is one CTE per step, assembled, never stored.

    AI fill-in guidance: one idea per step; reading the purposes in order
    should explain the answer."""

    kind: Literal["vq_step"] = "vq_step"
    purpose: str = Field(min_length=1)
    answers: str | None = None
    semantic_query: SemanticQuery | None = None
    sql: tuple[ExpressionText, ...] = Field(default=(), description="One per dialect.")
    reuse: Ref | None = link("VerifiedQuery", default=None, inverse="reused_in")
    bindings: tuple[ParamBinding, ...] = ()
    recursive: bool = False
    part: bool = Field(default=False, description="Also returned as a named part of the answer.")
    result: tuple["ResultColumn", ...] = Field(default=(), description="Columns of a SQL part, in order.")

    @model_validator(mode="after")
    def _body(self) -> "VQStep":
        if sum((self.semantic_query is not None, bool(self.sql), self.reuse is not None)) != 1:
            raise ValueError(f"step {self.name!r}: give exactly one of semantic_query, sql, reuse")
        if self.bindings and self.reuse is None:
            raise ValueError(f"step {self.name!r}: bindings apply to a reused verified query")
        if self.recursive and not self.sql:
            raise ValueError(f"step {self.name!r}: only a SQL step can be recursive")
        if not _IDENT.fullmatch(self.name):
            raise ValueError(f"step name {self.name!r} must be an identifier (it is a CTE name)")
        if len({e.dialect for e in self.sql}) != len(self.sql):
            raise ValueError(f"step {self.name!r} repeats a dialect")
        if self.result and not (self.part and self.sql):
            raise ValueError(f"step {self.name!r}: only a SQL part states its result (other columns are derived)")
        if self.part and self.sql and not self.result:
            raise ValueError(f"step {self.name!r} is a SQL part: state its result columns")
        return self

    def text(self, dialect: str | None) -> str | None:
        for e in self.sql:
            if e.dialect == dialect or e.dialect is None or dialect is None:
                return e.text
        return None


def step_reads(steps: tuple[VQStep, ...], dialect: str | None = None) -> dict[str, set[str]]:
    """For each step, the earlier steps its SQL reads (derived with sqlglot;
    a semantic or reuse step reads none)."""
    import sqlglot
    from sqlglot import exp
    names = {s.name for s in steps}
    out: dict[str, set[str]] = {}
    for s in steps:
        t = s.text(dialect)
        if t is None:
            out[s.name] = set()
            continue
        tree = sqlglot.parse_one(_HOOK.sub("1=1", _PLACEHOLDER.sub("NULL", t)), read=dialect)
        out[s.name] = ({x.name for x in tree.find_all(exp.Table)} & names) - ({s.name} if s.recursive else set())
    return out


def sql_columns(text: str, schema: dict[str, dict[str, str]], dialect: str | None = None) -> set[tuple[str, str]]:
    """The physical (table, column) pairs a SQL text reads, derived with
    sqlglot against `schema` ({table: {column: type}}). Hooks and
    placeholders are blanked first; CTE names and unknown tables are skipped.
    Used to link a SQL verified query to the columns it reads without storing
    them."""
    import sqlglot
    from sqlglot import exp
    from sqlglot.optimizer.qualify import qualify
    from sqlglot.optimizer.scope import traverse_scope
    blank = _PLACEHOLDER.sub("NULL", _HOOK.sub("1=1", text))
    try:
        tree = qualify(sqlglot.parse_one(blank, read=dialect), schema=schema, dialect=dialect,
                       validate_qualify_columns=False, identify=False)
    except Exception:
        return set()
    out: set[tuple[str, str]] = set()
    for scope in traverse_scope(tree):
        for col in scope.columns:
            src = scope.sources.get(col.table)
            if isinstance(src, exp.Table) and src.name in schema and col.name in schema[src.name]:
                out.add((src.name, col.name))
    return out


def plan_order(steps: tuple[VQStep, ...], dialect: str | None = None) -> list[str]:
    """Steps in dependency order. Raises on repeated names, a step reading a
    later or unknown step, cycles, or more than one final step (the final
    step is the last one listed and nothing reads it)."""
    names = [s.name for s in steps]
    if len(set(names)) != len(names):
        raise ValueError("step names repeat")
    reads = step_reads(steps, dialect)
    pos = {n: i for i, n in enumerate(names)}
    for n, rs in reads.items():
        for r in rs:
            if pos[r] >= pos[n]:
                raise ValueError(f"step {n!r} reads {r!r}, which is not listed before it")
    used = {r for rs in reads.values() for r in rs}
    parts = {s.name for s in steps if s.part}
    unused = [n for n in names[:-1] if n not in used and n not in parts]
    if unused:
        raise ValueError(f"steps {unused} are read by no later step and are not parts; "
                         "a plan has one final step, listed last")
    return names


def assemble_plan_sql(steps: tuple[VQStep, ...], dialect: str | None = None,
                      compiled: dict[str, str] | None = None) -> str:
    """The plan's SQL: one CTE per step, then the final step's SELECT.
    ``compiled`` gives the SQL of semantic and reuse steps (from a compiler)."""
    plan_order(steps, dialect)
    compiled = compiled or {}
    parts = []
    for s in steps:
        t = s.text(dialect) if s.sql else compiled.get(s.name)
        if t is None:
            raise ValueError(f"step {s.name!r} has no SQL for {dialect}: compile it first")
        parts.append((s.name, t.strip()))
    rec = "RECURSIVE " if any(s.recursive for s in steps[:-1]) else ""
    ctes = ",\n".join(f"{n} AS (\n{t}\n)" for n, t in parts[:-1])
    return f"WITH {rec}{ctes}\n{parts[-1][1]}" if ctes else parts[-1][1]


# ---------------------------------------------------------------------------
# Signatures


class Signature(ValueObject):
    """An Ed25519 signature by the signer's key over who signed, when, the
    status signed and both hashes (``signed_message``). The hashes show any
    change; the signature shows WHO approved it. Keys live with the platform
    (a keyring: key_id -> (principal, 32-byte public key)), never in the
    document; ``verify_signature`` checks one. A malformed value is not a
    load error: it simply does not verify."""

    kind: Literal["vq_signature"] = "vq_signature"
    key_id: str = Field(min_length=1)
    value: str = Field(min_length=1, description="64 bytes, hex.")


def signed_message(signer: str, verified_at: Any, status: str, content_hash: str, definitions_hash: str) -> bytes:
    return f"{signer}|{verified_at.isoformat()}|{status}|{content_hash}|{definitions_hash}".encode()


def _signer(verification: Any) -> str:
    p = verification.verified_by.principal
    return getattr(p, "ref", p)


def sign_hashes(private_key: Any, key_id: str, verification: Any, status: str) -> Signature:
    """Sign a verification with an Ed25519 private key (``cryptography``); for signing tools and tests."""
    v = verification
    return Signature(key_id=key_id, value=private_key.sign(
        signed_message(_signer(v), v.verified_at, status, v.content_hash, v.definitions_hash)).hex())


def verify_signature(verification: Any, keyring: dict[str, tuple[str, bytes]], status: str) -> str | None:
    """None when ``verification`` carries a valid signature, by a trusted key
    that belongs to the principal named as signer, over the VQ's current
    ``status``; otherwise why not."""
    sig = getattr(verification, "signature", None)
    if sig is None:
        return "it is not signed"
    if sig.key_id not in keyring:
        return f"its key {sig.key_id!r} is not trusted"
    owner, public = keyring[sig.key_id]
    if owner != _signer(verification):
        return f"its key belongs to {owner!r}, not to the signer {_signer(verification)!r}"
    if not (verification.content_hash and verification.definitions_hash):
        return "it signs no hashes"
    try:
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
        Ed25519PublicKey.from_public_bytes(public).verify(bytes.fromhex(sig.value), signed_message(
            _signer(verification), verification.verified_at, status, verification.content_hash,
            verification.definitions_hash))
    except Exception:                                   # noqa: BLE001 - any failure is not a valid signature
        return "its signature does not match (edited, re-dated, status changed or malformed)"
    return None


# ---------------------------------------------------------------------------
# What happens to the rows: hiding small groups, pivoting


class SmallCounts(ValueObject):
    """Hide rows that describe too few: a row whose ``column`` (a count in
    the result, such as customers) is under ``minimum`` is not returned.
    Wherever a group of rows (all rows, or rows sharing one label value)
    would have exactly one row hidden, its next smallest row is hidden too,
    so a hidden row cannot be worked out as a group total minus the rest.
    The VQ takes no parameter but one period of one grain, so two answers
    cannot be subtracted either (see VerifiedQuery.problems). Another VQ
    that shows the same figures unhidden would still defeat it: keep the
    figures behind one VQ."""

    kind: Literal["vq_small_counts"] = "vq_small_counts"
    column: str
    minimum: int = Field(ge=2)


class Pivot(ValueObject):
    """Turn the rows into a table whose columns come from the data: the
    distinct values of ``column`` become columns (sorted), holding
    ``value``; the other result columns stay as row labels. A result with
    more than ``max_columns`` distinct values is refused (filter first)."""

    kind: Literal["vq_pivot"] = "vq_pivot"
    column: str
    value: str
    max_columns: int = Field(default=12, ge=1, le=100)


def governed_names(sq: Any, grouping: Any = None) -> list[str]:
    """Output column names of a governed query, in the order the compiler
    returns them: dimensions, the grouping picked (named like its
    parameter), the time column (``period``), measures."""
    timed = any(g.kind == "metric_time" or getattr(g, "grain", None) is not None for g in sq.group_by)
    dims = [g.target.ref.rsplit(".", 1)[-1] for g in sq.group_by
            if g.kind != "metric_time" and getattr(g, "grain", None) is None]
    return dims + ([grouping.name] if grouping is not None else []) + (["period"] if timed else []) + \
        [m.target.ref.rsplit(".", 1)[-1] for m in sq.measures]


def hide_small(rows: list[tuple], cols: list[str], rule: SmallCounts,
               labels: tuple[str, ...] = ()) -> tuple[list[tuple], int]:
    """(rows kept, rows hidden) under ``rule`` (see SmallCounts). ``labels``
    are the columns that group rows (the result's dimensions)."""
    low_cols = [c.lower() for c in cols]
    i = low_cols.index(rule.column.lower())
    groups = [list(range(len(rows)))]
    for lab in labels:
        li = low_cols.index(lab.lower())
        by: dict[Any, list[int]] = {}
        for j, r in enumerate(rows):
            by.setdefault(r[li], []).append(j)
        groups += list(by.values())
    hidden = {j for j, r in enumerate(rows) if r[i] is not None and r[i] < rule.minimum}
    grew = bool(hidden)
    while grew:
        grew = False
        for g in groups:
            shown = [j for j in g if j not in hidden]
            if len(g) - len(shown) == 1 and shown:
                hidden.add(min(shown, key=lambda j: (rows[j][i] is None, rows[j][i], j)))
                grew = True
    return [r for j, r in enumerate(rows) if j not in hidden], len(hidden)


def pivot_rows(rows: list[tuple], cols: list[str], rule: Pivot) -> tuple[list[str], list[tuple]]:
    """(columns, rows) after ``rule`` (see Pivot). Raises ValueError when the
    data has more distinct values than ``max_columns``, when two rows fill
    one cell, or when a value would name a column twice. An empty value
    becomes the column ``(none)``."""
    low = [c.lower() for c in cols]
    ci, vi = low.index(rule.column.lower()), low.index(rule.value.lower())
    keys = [j for j in range(len(cols)) if j not in (ci, vi)]
    across = sorted({r[ci] for r in rows}, key=lambda x: (x is None, str(x)))
    if len(across) > rule.max_columns:
        raise ValueError(f"{len(across)} values of {rule.column} to pivot; at most {rule.max_columns}: filter first")
    names = [cols[j] for j in keys] + ["(none)" if a is None else str(a) for a in across]
    if len({n.lower() for n in names}) < len(names):
        raise ValueError(f"values of {rule.column} would name a column twice: {names}")
    table: dict[tuple, dict[Any, Any]] = {}
    for r in rows:
        cells = table.setdefault(tuple(r[j] for j in keys), {})
        if r[ci] in cells:
            raise ValueError(f"two rows for one cell ({r[ci]!r}): the query must give one row per cell")
        cells[r[ci]] = r[vi]
    return names, [k + tuple(cells.get(a) for a in across) for k, cells in table.items()]


# ---------------------------------------------------------------------------
# Tests and fingerprints


class VQTestCase(ValueObject):
    """A test of a verified query, kept OUTSIDE the document (in a test file,
    see ``VQTestSuite``): these parameter values, as of ``now``, for this
    caller, give these rows (in result-column order) or this many. A VQ
    teaches which query answers a question and why; its results change with
    the data, so they are test fixtures, never part of the VQ, its card or
    the graph. Numbers match within ``tolerance`` (relative)."""

    kind: Literal["vq_test_case"] = "vq_test_case"
    query: str = Field(description="Name of the verified query under test.")
    name: str
    bindings: tuple[ParamBinding, ...] = ()
    now: date
    principal: str | None = Field(default=None, description="Caller; None is a reader no policy restricts.")
    part: str | None = Field(default=None, description="The step whose part these rows are; none: the answer.")
    rows: tuple[tuple[Scalar | None, ...], ...] | None = None
    row_count: int | None = Field(default=None, ge=0)
    tolerance: float = Field(default=0.0005, ge=0)

    @model_validator(mode="after")
    def _some(self) -> "VQTestCase":
        if (self.rows is None) == (self.row_count is None):
            raise ValueError(f"test {self.query}/{self.name}: give rows or row_count, exactly one")
        if any(b.from_parameter for b in self.bindings):
            raise ValueError(f"test {self.query}/{self.name}: bindings are literal values")
        return self

    def problems(self, vq: Any) -> list[str]:
        """Why this test does not fit its verified query (empty when it fits)."""
        out, params = [], {p.name: p for p in vq.parameters}
        bound = {b.parameter for b in self.bindings}
        if bound - set(params):
            out.append(f"binds unknown parameters {sorted(bound - set(params))}")
        out += [f"leaves required parameter {p.name!r} unbound" for p in vq.parameters if p.required and p.name not in bound]
        for b in self.bindings:
            if b.parameter in params:
                out += params[b.parameter].check_value(b.value)
        parts = {s.name: s for s in vq.steps if s.part}
        if self.part is not None and self.part not in parts:
            out.append(f"{self.part!r} is not a part of {vq.name}")
        n = None if vq.pivot is not None else vq.width() if self.part is None else \
            (len(parts[self.part].result) or None) if self.part in parts else None
        if n is not None and self.rows is not None and any(len(r) != n for r in self.rows):
            out.append(f"rows must have {n} values")
        return [f"test {self.query}/{self.name}: {m}" for m in out]


class VQTestSuite(ValueObject):
    """The test file for a set of verified queries: one list of cases, each
    naming its query. ``problems(vqs)`` checks every case against the VQs
    (name -> VQ): unknown queries, repeated names, bad bindings, widths."""

    kind: Literal["vq_test_suite"] = "vq_test_suite"
    cases: tuple[VQTestCase, ...] = ()

    def for_query(self, name: str) -> tuple[VQTestCase, ...]:
        return tuple(c for c in self.cases if c.query == name)

    def problems(self, vqs: dict[str, Any]) -> list[str]:
        out = []
        seen = set()
        for c in self.cases:
            if (c.query, c.name) in seen:
                out.append(f"test {c.query}/{c.name} repeats")
            seen.add((c.query, c.name))
            if c.query not in vqs:
                out.append(f"test {c.query}/{c.name}: no verified query {c.query!r}")
            else:
                out += c.problems(vqs[c.query])
        return out


_NOT_MEANING = frozenset({"stewardship", "description", "label", "synonyms", "id", "ai_hint", "documentation",
                          "abbreviations", "hidden_labels", "samples"})


def definition_fingerprint(obj: Any) -> str:
    """sha256 of what a definition MEANS: its dump without labels, docs,
    synonyms and stewardship. Renaming a label does not stale a VQ; changing
    an expression, filter, grain or join does."""
    data = obj.model_dump(mode="json", exclude_none=True) if hasattr(obj, "model_dump") else obj

    def strip(x: Any) -> Any:
        if isinstance(x, dict):
            return {k: strip(v) for k, v in sorted(x.items()) if k not in _NOT_MEANING}
        if isinstance(x, list):
            return [strip(v) for v in x]
        return x
    return sha256_text(json.dumps(strip(data), sort_keys=True, separators=(",", ":")))


def definitions_hash(fingerprints: dict[str, str]) -> str:
    """One hash over the fingerprints of every definition a VQ relies on."""
    return sha256_text(json.dumps(dict(sorted(fingerprints.items())), separators=(",", ":")))


def sql_read_problem(text: str, dialect: str) -> str | None:
    """Why the SQL is not one read, or None. Hooks and parameters parse as values."""
    import sqlglot
    from sqlglot import exp
    try:
        trees = [t for t in sqlglot.parse(_HOOK.sub("1=1", _PLACEHOLDER.sub("NULL", text)), read=dialect) if t is not None]
    except sqlglot.errors.SqlglotError as e:
        return f"does not parse ({str(e).splitlines()[0]})"
    if len(trees) != 1:
        return f"holds {len(trees)} statements"
    t = trees[0]
    if not isinstance(t, (exp.Select, exp.Union, exp.Intersect, exp.Except)) or \
            any(isinstance(n, (exp.Insert, exp.Update, exp.Delete, exp.Create, exp.Drop, exp.Command, exp.Merge))
                for n in t.walk()):
        return "is not a read"
    return None


def vq_dependencies(vq: Any, cat: Any, vqs: dict[str, Any] | None = None) -> dict[str, str]:
    """Fingerprint of every definition a verified query relies on (derived,
    never stored): each governed member it touches (see ``vq_touches``: its
    concepts, bound dimensions, filter members, the members its SQL reads,
    base measures), the relationships between the models it touches, the
    physical tables its SQL reads, the rules it decides (stated or derived),
    the glossary terms bound to what it touches, the calendar when
    it has periods, dates or time grains, and the content of every VQ it
    reuses. A reference that no longer resolves fingerprints as "missing",
    so the hash changes and the VQ reads as stale. ``vqs`` (name -> VQ)
    resolves reused VQs not yet in the catalog, as while a set is signed."""
    out: dict[str, str] = {}
    touched = vq_touches(vq, cat)
    models = set()
    for p in sorted(touched):
        obj = cat.resolve(p)
        if type(obj).__name__ == "SemanticModel":
            models.add(p)
            continue
        out[p] = definition_fingerprint(obj)
    for proj in getattr(cat.doc, "projects", ()):
        for r in getattr(proj, "relationships", ()):
            try:
                a, b = cat.path_of(cat.resolve(r.from_model.ref)), cat.path_of(cat.resolve(r.to_model.ref))
            except LookupError:
                continue
            if a in models and b in models:
                out[cat.path_of(r)] = definition_fingerprint(r)
        if vq.parameters and any(p.type in (ParamType.period, ParamType.date) for p in vq.parameters) or \
                any(getattr(g, "grain", None) is not None for sq in [vq.semantic_query] + [s.semantic_query for s in vq.steps]
                    if sq is not None for g in sq.group_by):
            for c in getattr(proj, "calendars", ()):
                out[f"calendar:{c.name}"] = definition_fingerprint(c)
    idx = catalog_index(cat)
    tables = {t for e in list(vq.sql) + [e for s in vq.steps for e in s.sql]
              for t, _c in sql_columns(e.text, idx["schema"], getattr(e.dialect, "value", e.dialect))}
    for _p, t in cat.unstable.objects():
        if type(t).__name__ in ("Table", "View") and t.name in tables:
            out[f"table:{t.name}"] = definition_fingerprint(t)
    for d in vq.decisions:                    # stated, and below every rule it decides (derived too)
        try:
            cat.resolve(d.rule.ref)
        except LookupError:
            out[d.rule.ref] = "missing"
    try:
        for rname, _c, _s in vq_decisions(vq, cat, vqs=vqs):
            r = cat.resolve(rname)
            out[cat.path_of(r)] = definition_fingerprint(r)
    except LookupError:
        pass
    for _p, t in cat.unstable.objects():      # the glossary terms that name what it touches (agents resolve by them)
        if type(t).__name__ == "GlossaryTerm":
            for b in t.bindings:
                try:
                    if cat.path_of(cat.resolve(b.target.ref)) in touched:
                        out[f"term:{t.name}"] = sha256_text(json.dumps(   # its labels matter here: they are how it is found
                            [t.name, t.label, sorted(t.synonyms), t.model_dump(mode="json")["bindings"]], sort_keys=True))
                except LookupError:
                    continue
    for s in vq.steps:
        if s.reuse is not None:
            try:
                name = s.reuse.ref.split(".")[-1]
                other = vqs[name] if vqs and name in vqs else cat.resolve(s.reuse.ref)
                out[f"vq:{other.name}"] = other.content_hash()
            except LookupError:
                out[f"vq:{s.reuse.ref}"] = "missing"
    return out


# ---------------------------------------------------------------------------
# What a VQ touches and the meanings it picks: derived from the catalog


def _expr_column(obj: Any) -> str | None:
    for f in ("expression", "value"):
        e = getattr(obj, f, None)
        if getattr(e, "kind", None) == "column_ref":
            return e.column
    return None


def catalog_index(cat: Any) -> dict[str, Any]:
    """Cached lookups for reading SQL against the ontology: the physical
    schema, which semantic members read each physical column, and which
    relationships leave from each member (foreign keys)."""
    idx = getattr(cat, "_vq_index", None)
    if idx is not None:
        return idx
    schema: dict[str, dict[str, str]] = {}
    for _p, t in cat.unstable.objects():
        if type(t).__name__ in ("Table", "View"):
            schema.setdefault(t.name, {}).update({c.name: "TEXT" for c in getattr(t, "columns", ())})
    readers: dict[tuple[str, str], set[str]] = {}
    doc = cat.doc
    for proj in getattr(doc, "projects", ()):
        for m in proj.models:
            src = getattr(getattr(m, "source", None), "relation", None)
            if src is None:
                continue
            try:
                table = cat.resolve(src.ref).name
            except LookupError:
                continue
            mp = cat.path_of(m)
            for x in list(getattr(m, "fields", ())) + list(getattr(m, "measures", ())):
                col = _expr_column(x)
                if col:
                    readers.setdefault((table, col), set()).add(f"{mp}.{x.name}")
    leaves: dict[str, set[str]] = {}
    for proj in getattr(doc, "projects", ()):
        for r in getattr(proj, "relationships", ()):
            for k in r.keys:
                try:
                    fk = cat.path_of(cat.resolve(k.from_key.target.ref))
                    leaves.setdefault(fk, set()).add(cat.path_of(cat.resolve(r.to_model.ref)))
                except LookupError:
                    pass
    idx = {"schema": schema, "readers": readers, "leaves": leaves}
    try:
        object.__setattr__(cat, "_vq_index", idx)
    except Exception:
        pass
    return idx


def vq_touches(vq: Any, cat: Any) -> set[str]:
    """Every governed path the VQ relies on, derived: its concepts, the
    dimensions its parameters bind, the members its governed filters name,
    the members whose columns its SQL reads (a column several models read is
    left out as ambiguous), the models of all of these, the models their
    foreign keys lead to, and the base measures of its measures."""
    idx = catalog_index(cat)
    refs: list[str] = []
    c = vq.concepts()
    refs += [r.ref for r in c["measures"] + c["dimensions"] + c["columns"]]
    refs += [p.binds.ref for p in vq.parameters if p.binds is not None]
    stack = [vq.semantic_query] + [s.semantic_query for s in vq.steps]
    while stack:
        n = stack.pop()
        if n is None:
            continue
        if getattr(n, "kind", None) == "semantic_ref":
            refs.append(n.target.ref)
        if hasattr(type(n), "model_fields"):
            for f in type(n).model_fields:
                v = getattr(n, f)
                stack.extend(x for x in (v if isinstance(v, tuple) else (v,)) if hasattr(type(x), "model_fields"))
    out: set[str] = set()
    for r in refs:
        try:
            out.add(cat.path_of(cat.resolve(r)))
        except LookupError:
            pass
    for e in list(vq.sql) + [e for s in vq.steps for e in s.sql]:
        for tc in sql_columns(e.text, idx["schema"], getattr(e.dialect, "value", e.dialect)):
            members = idx["readers"].get(tc, set())
            if len({m.rsplit(".", 1)[0] for m in members}) == 1:
                out |= members
    for p in list(out):
        obj = cat.resolve(p)
        if "measure" in getattr(obj, "kind", ""):
            out |= {cat.path_of(b) for b in cat._base_measures(obj)}
        if "." in p and p.rsplit(".", 1)[0] != p:
            parent = p.rsplit(".", 1)[0]
            try:
                if type(cat.resolve(parent)).__name__ == "SemanticModel":
                    out.add(parent)
            except LookupError:
                pass
        out |= idx["leaves"].get(p, set())
    return out


def _candidate_paths(cat: Any, rule: Any, cand: Any) -> set[str]:
    try:
        t = cat.resolve(cand.target.ref, scope=cat.path_of(rule))
    except LookupError:
        return set()
    if type(t).__name__ == "GlossaryTerm":
        out = set()
        for b in t.bindings or ():
            try:
                out.add(cat.path_of(cat.resolve(b.target.ref)))
            except LookupError:
                pass
        return {x for p in out for x in _conformed(cat, p)}
    return _conformed(cat, cat.path_of(t))


def _conformed(cat: Any, path: str) -> set[str]:
    """A member and its conformed twins: the member of the same name and
    kind on a model directly related to its own (orders.order_date beside
    order_lines.order_date). Picking one picks the meaning of both."""
    out = {path}
    model, _, name = path.rpartition(".")
    try:
        obj = cat.resolve(path)
        cat.resolve(model)
    except LookupError:
        return out
    if not name or type(obj).__name__ in ("SemanticModel",):
        return out
    for pr in getattr(cat.doc, "projects", ()):
        for r in pr.relationships:
            try:
                a, b = cat.path_of(cat.resolve(r.from_model.ref)), cat.path_of(cat.resolve(r.to_model.ref))
            except LookupError:
                continue
            other = b if a == model else a if b == model else None
            if other is None:
                continue
            try:
                twin = cat.resolve(f"{other}.{name}")
            except LookupError:
                continue
            if type(twin) is type(obj):
                out.add(cat.path_of(twin))
    return out


def vq_decisions(vq: Any, cat: Any, _seen: frozenset[str] = frozenset(),
                 vqs: dict[str, Any] | None = None) -> list[tuple[str, str, str]]:
    """The meaning the VQ picks for each disambiguation rule it touches, as
    (rule, candidate, source). source is "derived" (exactly one candidate's
    target is among what the VQ touches), "stated" (in ``decisions``: only
    where its parts cannot show it), or "reused <vq>" (picked by a VQ it
    reuses; ``vqs`` resolves those not yet in the catalog). Never stored
    twice: a stated decision its parts already make is finding VQ04."""
    touched = vq_touches(vq, cat)
    out: dict[str, tuple[str, str]] = {}
    for r in getattr(cat.doc, "disambiguation_rules", ()):
        hits = [c.alias for c in r.candidates if _candidate_paths(cat, r, c) & touched]
        if len(hits) == 1:
            out[r.name] = (hits[0], "derived")
    for d in vq.decisions:
        name = d.rule.ref.split(".")[-1]
        if name not in out:
            out[name] = (d.candidate, "stated")
    for s in vq.steps:
        if s.reuse is None:
            continue
        name = s.reuse.ref.split(".")[-1]
        try:
            inner = vqs[name] if vqs and name in vqs else cat.resolve(s.reuse.ref)
        except LookupError:
            continue
        if inner.name in _seen or inner.name == vq.name:
            continue
        for rule, cand, _src in vq_decisions(inner, cat, _seen | {vq.name}, vqs):
            out.setdefault(rule, (cand, f"reused {inner.name}"))
    return [(k, v[0], v[1]) for k, v in sorted(out.items())]


def vq_alternatives(vq: Any, cat: Any) -> list[tuple[str, str, str]]:
    """Derived near misses: for each meaning the VQ picks, the rule's other
    meanings, as (rule, other candidate, where it points). An agent whose
    question means the other candidate must not use this VQ; it goes to the
    target instead. Stated ``not_for`` holds only near misses no rule makes."""
    rules = {r.name: r for r in getattr(cat.doc, "disambiguation_rules", ())}
    out = []
    for rule, cand, _src in vq_decisions(vq, cat):
        r = rules.get(rule)
        for c in (r.candidates if r else ()):
            if c.alias != cand:
                out.append((rule, c.alias, c.target.ref))
    return out


def _short_ref(t: str) -> str:
    parts = t.split(".")
    return ".".join(parts[-2:]) if len(parts) > 2 else t


def _expr_line(n: Any) -> str:
    """A governed predicate or value as one line of text."""
    k = getattr(n, "kind", None)
    if k == "semantic_ref":
        return _short_ref(n.target.ref) + (f" via {','.join(_short_ref(v.ref) for v in n.via)}" if n.via else "")
    if k == "parameter":
        return f"{n.prefix or ':'}{n.name}"
    if k == "literal" or hasattr(n, "value") and isinstance(getattr(n, "value"), (str, int, float, bool)):
        v = n.value
        return repr(v) if isinstance(v, str) else str(v)
    if k == "between":
        return f"{_expr_line(n.value)} BETWEEN {_expr_line(n.low)} AND {_expr_line(n.high)}"
    if k == "in":
        return f"{_expr_line(n.value)} IN ({', '.join(_expr_line(i) for i in n.items)})"
    if k in ("comparison", "binary_op") or (hasattr(n, "left") and hasattr(n, "right")):
        op = getattr(n, "op", getattr(n, "operator", "?"))
        return f"{_expr_line(n.left)} {getattr(op, 'value', op)} {_expr_line(n.right)}"
    if k == "filter":
        return _expr_line(n.predicate)
    return n.model_dump_json(exclude_defaults=True) if hasattr(n, "model_dump_json") else str(n)


def semantic_line(sq: Any) -> str:
    """A governed query in one line: measures BY groups WHERE filters ...
    (the readable form of its stored structure; nothing new is stated)."""
    if sq is None:
        return ""
    out = ", ".join(_expr_line(m) for m in sq.measures)
    groups = []
    for g in sq.group_by:
        if getattr(g, "kind", None) == "metric_time":
            gr = g.grain
            groups.append("time by " + (gr.custom.ref if getattr(gr, "custom", None) is not None
                                        else str(getattr(gr.unit, "value", gr.unit))))
        else:
            groups.append(_expr_line(g))
    if groups:
        out += " BY " + ", ".join(groups)
    if sq.filters:
        out += " WHERE " + " AND ".join(_expr_line(f) for f in sq.filters)
    if sq.order_by:
        out += " ORDER BY " + ", ".join(f"{_expr_line(k.target)} {getattr(k.direction, 'value', k.direction)}"
                                         for k in sq.order_by)
    if sq.limit is not None:
        out += f" LIMIT {sq.limit}"
    if getattr(sq, "bridge_mode", "allocate") != "allocate":
        out += f"; bridge={sq.bridge_mode}"
    if getattr(sq, "view", None) is not None:
        out += f"; view={sq.view}"
    if getattr(sq, "timezone", None):
        out += f"; timezone={sq.timezone}"
    return out
