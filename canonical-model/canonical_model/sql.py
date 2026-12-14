"""The SQL layer: expressions, FROM trees, query expressions and statements.

Three Composite trees live here, and each node has exactly one owner:
- Expression: a value computed per row or per group.
- FromItem: a node of the FROM clause (tables, subqueries, joins, pivots).
- QueryExpression: something that computes rows (SELECT block, set operation, VALUES).
They are mutually recursive. Every node is a ``ValueObject``: nothing refers
to an SQL node by id, and two equal subtrees are equal.

Policy J1 (faithful tree, one spelling per meaning):
- The tree records what was written. Two different texts may stay two
  different trees (``a <> b`` and ``NOT a = b``); ``analysis.normalize`` computes
  the normal form.
- But one meaning written one way has exactly ONE encoding. Removed double
  encodings (decision rows J1-*): IS NOT DISTINCT FROM / ``<=>`` is
  ``Not(IsPredicate(distinct_from))`` (no ``null_safe_eq`` operator); FROM
  VALUES is ``DerivedTable(ValuesQuery)`` (no ValuesRef); UNNEST, FLATTEN,
  explode are ``TableFunctionRef`` calls (no UnnestRef); ``*`` in a select list
  is only ``StarItem``; ``->``/``->>`` are ``PathAccess`` steps (no json
  operators); a one-column grouping set is ``GroupingExpr`` (ExpressionSet
  needs 2+); a ParenthesizedQuery exists only when it carries ORDER BY or LIMIT.
- Validators reject illegal combinations (IN with list and subquery, unary
  minus with two operands, LEFT JOIN without a condition, ...).
- Anything the model cannot type is held, never dropped silently:
  ``OpaqueExpression``, ``OpaqueFromItem``, ``OpaqueQuery``, and the
  ``unmodeled`` fragment list on blocks, FROM items and statements. Each one
  counts as a coverage gap (S2-02, D-OPAQUE).

Derived facts (output columns, item kind, correlation, filter stage, join
keys) are computed in ``analysis.py``, never stored (D-DERIVED).
"""
from __future__ import annotations

import re
import sys
from decimal import Decimal
from enum import Enum
from typing import Annotated, Any, ClassVar, Literal, Union

from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictInt, model_validator

from .core import (
    Duration, ExpressionText, Grain, LocallyNamed, NamedElement, Ref, StrSet, TimeUnit, ValueObject,
    check_native, closed_enum, link, open_enum,
)
from .stewardship import Stewarded
from .types import DataType, TypeBase, literal_type

# ---------------------------------------------------------------------------
# Enumerations


@closed_enum
class ComparisonOp(str, Enum):
    eq = "eq"
    neq = "neq"
    lt = "lt"
    lte = "lte"
    gt = "gt"
    gte = "gte"


@closed_enum
class Quantifier(str, Enum):
    any = "any"   # also SOME
    all = "all"


@closed_enum
class PatternOp(str, Enum):
    like = "like"
    ilike = "ilike"
    similar_to = "similar_to"
    regex = "regex"        # ~, RLIKE, REGEXP
    iregex = "iregex"      # ~*
    glob = "glob"


@closed_enum
class IsTest(str, Enum):
    null = "null"
    true = "true"
    false = "false"
    unknown = "unknown"
    distinct_from = "distinct_from"  # needs `other`; NOT DISTINCT FROM and <=> are Not around it
    json = "json"


@closed_enum
class LogicalOp(str, Enum):
    and_ = "and"
    or_ = "or"
    xor = "xor"


@open_enum
class OperatorOp(str, Enum):
    """Operators that compute a non-boolean value. Arity per member: see OPERATOR_ARITY."""

    add = "add"
    sub = "sub"
    mul = "mul"
    div = "div"
    int_div = "int_div"
    mod = "mod"
    pow = "pow"
    neg = "neg"          # unary minus
    pos = "pos"          # unary plus
    concat = "concat"    # ||
    bit_and = "bit_and"
    bit_or = "bit_or"
    bit_xor = "bit_xor"
    bit_not = "bit_not"
    shift_left = "shift_left"
    shift_right = "shift_right"
    at_time_zone = "at_time_zone"
    collate = "collate"          # unary, with `collation`
    prior = "prior"              # CONNECT BY PRIOR x
    connect_by_root = "connect_by_root"
    other = "other"              # with op_native


OPERATOR_ARITY: dict[OperatorOp, tuple[int, ...]] = {
    **{op: (2,) for op in OperatorOp},
    OperatorOp.neg: (1,), OperatorOp.pos: (1,), OperatorOp.bit_not: (1,), OperatorOp.collate: (1,),
    OperatorOp.prior: (1,), OperatorOp.connect_by_root: (1,), OperatorOp.other: (1, 2),
}


@closed_enum
class ContainmentOp(str, Enum):
    contains = "contains"            # @> (arrays, JSONB, ranges)
    contained_by = "contained_by"    # <@
    array_overlaps = "array_overlaps"   # &&
    period_overlaps = "period_overlaps"  # (a, b) OVERLAPS (c, d)


@closed_enum
class SortDirection(str, Enum):
    asc = "asc"
    desc = "desc"


@closed_enum
class NullsOrder(str, Enum):
    first = "first"
    last = "last"


@closed_enum
class NullTreatment(str, Enum):
    respect = "respect"
    ignore = "ignore"


@closed_enum
class ParameterStyle(str, Enum):
    named = "named"            # :name, @name, $name (see prefix)
    positional = "positional"  # ?
    numbered = "numbered"      # $1
    session_variable = "session_variable"
    template = "template"      # {{ var }}
    pyformat = "pyformat"      # %(name)s
    substitution = "substitution"  # ${name}


@closed_enum
class NumericKind(str, Enum):
    exact = "exact"            # 0.10, 123456789012345678901234.5 (DECIMAL)
    approximate = "approximate"  # 1e400, 1.5E3 (FLOAT)


@open_enum
class PseudoColumnName(str, Enum):
    level = "level"
    rownum = "rownum"
    rowid = "rowid"
    connect_by_isleaf = "connect_by_isleaf"
    connect_by_iscycle = "connect_by_iscycle"
    other = "other"


@closed_enum
class Weekday(str, Enum):
    sunday = "sunday"
    monday = "monday"
    tuesday = "tuesday"
    wednesday = "wednesday"
    thursday = "thursday"
    friday = "friday"
    saturday = "saturday"


@open_enum
class DateField(str, Enum):
    """A date/time field that is not a calendar unit (units are core.TimeUnit,
    the one home of calendar units): EXTRACT(DOW ...), DATE_PART('epoch', ...)."""

    day_of_week = "day_of_week"          # DOW, DAYOFWEEK, WEEKDAY
    iso_day_of_week = "iso_day_of_week"  # ISODOW
    day_of_year = "day_of_year"          # DOY, DAYOFYEAR
    iso_year = "iso_year"                # ISOYEAR
    iso_week = "iso_week"                # ISOWEEK, WEEKISO
    epoch = "epoch"
    timezone = "timezone"
    timezone_hour = "timezone_hour"
    timezone_minute = "timezone_minute"
    julian = "julian"
    other = "other"


# ---------------------------------------------------------------------------
# Unmodeled fragments (S2-02, critic SQL Q3 option b)


class OpaqueFragment(ValueObject):
    """A clause or modifier the model does not type, kept as text. Every
    fragment counts as a coverage gap; frequent ones get promoted to typed slots."""

    kind: Literal["opaque_fragment"] = "opaque_fragment"

    clause: str = Field(description="Where it was written, e.g. settings, hint, option, using_sample.")
    text: str
    reason: str
    dialect: str | None = None


class HasUnmodeled(BaseModel):
    """Mixin: an owner that can keep untyped fragments instead of dropping them."""

    model_config = ConfigDict(frozen=True, extra="forbid", populate_by_name=True)
    unmodeled: tuple[OpaqueFragment, ...] = Field(default=(), description="Fragments held as text; each is a counted gap.")


# ---------------------------------------------------------------------------
# Expressions (Composite)


def _check_quoted(quoted: tuple[bool, ...], parts: int, what: str) -> None:
    if quoted and (len(quoted) != parts or not any(quoted)):
        raise ValueError(f"{what}.quoted is empty or has one flag per name part with at least one True")


class ColumnRef(ValueObject):
    """A column named in SQL: t.col, schema.t.col, or just col.

    Names are kept as written. ``quoted`` records which parts were quoted, so
    a binder can fold unquoted parts per dialect ("Foo" and foo differ in
    PostgreSQL and Snowflake, T16). ``resolved`` is filled when a binder has
    matched the name to a Field."""

    kind: Literal["column_ref"] = "column_ref"
    qualifier: tuple[str, ...] = Field(default=(), description="Table alias or path, outermost first.")
    column: str
    quoted: tuple[bool, ...] = Field(default=(), description="One flag per part (qualifier parts, then column); empty = none quoted.")
    outer_join_marker: bool = Field(default=False, description="Oracle col(+) in WHERE: this side is the optional side (S2-09).")
    resolved: Ref | None = link("Field", inverse="referenced_by", default=None)

    @model_validator(mode="after")
    def _shape(self) -> "ColumnRef":
        _check_quoted(self.quoted, len(self.qualifier) + 1, "ColumnRef")
        return self


class PositionalColumnRef(ValueObject):
    """t.$1: a column by position in a staged file or VALUES (Snowflake). Not a parameter."""

    kind: Literal["positional_column_ref"] = "positional_column_ref"
    qualifier: tuple[str, ...] = ()
    position: int = Field(ge=1)


class PseudoColumn(ValueObject):
    """LEVEL, ROWNUM, CONNECT_BY_ISLEAF: engine-provided values, never bound to a Field (S2-27)."""

    kind: Literal["pseudo_column"] = "pseudo_column"
    name: PseudoColumnName
    name_native: str | None = None

    @model_validator(mode="after")
    def _native(self) -> "PseudoColumn":
        check_native(self.name, self.name_native, "name")
        return self


class AliasRef(ValueObject):
    """A reference to a select-list alias (GROUP BY alias, lateral column
    alias) or, inside a measure formula, to a calculation input alias."""

    kind: Literal["alias_ref"] = "alias_ref"
    alias: str


class OrdinalRef(ValueObject):
    """A reference to a select item by position: ORDER BY 2, GROUP BY 1.
    Only legal in ORDER BY and GROUP BY (checked by analysis.check_query)."""

    kind: Literal["ordinal_ref"] = "ordinal_ref"
    position: int = Field(ge=1)


class LambdaParamRef(ValueObject):
    """A lambda parameter used in the lambda body: the x in x -> x + 1. Never a column (T14)."""

    kind: Literal["lambda_param_ref"] = "lambda_param_ref"
    name: str


class StarRename(ValueObject):
    kind: Literal["star_rename"] = "star_rename"
    old: str
    new: str


@closed_enum
class StarPatternKind(str, Enum):
    like = "like"
    ilike = "ilike"
    regex = "regex"      # DuckDB COLUMNS('re'), BigQuery * EXCEPT by regex


class Star(ValueObject):
    """``*`` or ``t.*`` with column modifiers (EXCLUDE, REPLACE, RENAME,
    ILIKE). Legal only as a StarItem's star or as an aggregate argument
    (COUNT(*)); validators elsewhere reject it as a plain value (F11)."""

    kind: Literal["star"] = "star"
    qualifier: tuple[str, ...] = ()
    except_columns: tuple[ColumnRef, ...] = Field(default=(), description="EXCLUDE / EXCEPT; may be qualified (T18).")
    replace: tuple["NamedArgument", ...] = ()
    rename: tuple[StarRename, ...] = ()
    pattern: str | None = None
    pattern_kind: StarPatternKind | None = None

    @model_validator(mode="after")
    def _pattern(self) -> "Star":
        if (self.pattern is None) != (self.pattern_kind is None):
            raise ValueError("pattern and pattern_kind go together")
        return self


_NUMBER = re.compile(r"[+-]?(\d+\.?\d*|\.\d+)([eE][+-]?\d+)?|[+-]?(inf|infinity|nan)", re.IGNORECASE)


class Literal_(ValueObject):
    """A constant. ``value`` is None only for NULL.

    Numbers keep exactness (S2-04, T02): an integer is an int; any other
    number is its text as written (``"100.00"``, ``"1e400"``) with ``numeric``
    saying exact (DECIMAL) or approximate (FLOAT). A float is never stored.
    Input shorthand: a float given in YAML is read as its shortest decimal
    text. Typed literals such as DATE '2024-01-01' carry ``data_type``."""

    kind: Literal["literal"] = "literal"
    value: StrictBool | StrictInt | str | None
    numeric: NumericKind | None = Field(default=None, description="Set when value is a number written as text.")
    data_type: DataType | None = None

    @model_validator(mode="before")
    @classmethod
    def _float_to_text(cls, data: Any) -> Any:
        if isinstance(data, dict):
            v = data.get("value")
            if isinstance(v, float):
                text = repr(v)
                data = {**data, "value": text,
                        "numeric": data.get("numeric") or ("approximate" if any(c in text for c in "eEn") else "exact")}
            elif isinstance(v, Decimal):
                data = {**data, "value": str(v), "numeric": data.get("numeric") or "exact"}
        return data

    def exact_type(self) -> TypeBase:
        """The literal's type as written (D-INT-TYPES): the declared ``data_type``
        when given, else ``types.literal_type`` of the lexeme, so ``1.10`` is
        decimal(3,2), never a float, and ``42`` is int32."""
        if self.data_type is not None:
            return self.data_type
        v = self.value
        if v is None:
            return literal_type("NULL")
        if isinstance(v, bool):
            return literal_type("TRUE" if v else "FALSE")
        if isinstance(v, int) or self.numeric is not None:
            return literal_type(str(v))
        return literal_type("'" + str(v).replace("'", "''") + "'")

    @model_validator(mode="after")
    def _numeric_text(self) -> "Literal_":
        if self.numeric is not None and not (isinstance(self.value, str) and _NUMBER.fullmatch(self.value)):
            raise ValueError("numeric is only for a number written as text")
        return self


class IntervalLiteral(ValueObject):
    kind: Literal["interval"] = "interval"
    value: "Expression"
    unit: TimeUnit | None = None
    end_unit: TimeUnit | None = Field(default=None, description="INTERVAL '1-2' YEAR TO MONTH")

    @model_validator(mode="after")
    def _units(self) -> "IntervalLiteral":
        if self.end_unit is not None and self.unit is None:
            raise ValueError("end_unit needs unit")
        return self


_NOT_KEYWORDS = frozenset({
    "TRUE", "FALSE", "NULL", "CURRENT_DATE", "CURRENT_TIME", "CURRENT_TIMESTAMP", "LOCALTIME", "LOCALTIMESTAMP",
    "CURRENT_USER", "SESSION_USER", "CURRENT_ROLE", "CURRENT_SCHEMA", "CURRENT_CATALOG", "SYSDATE", "SYSTIMESTAMP",
})


class Keyword(ValueObject):
    """A bare SQL keyword used as an argument: YEAR in EXTRACT(YEAR FROM d),
    BOTH in TRIM(BOTH 'x' FROM s). Never TRUE/FALSE/NULL (Literal_) and never
    a niladic function such as CURRENT_DATE (FunctionCall) (S2-08 E5/E6)."""

    kind: Literal["keyword"] = "keyword"
    word: str

    @model_validator(mode="after")
    def _not_value(self) -> "Keyword":
        if self.word.upper() in _NOT_KEYWORDS:
            raise ValueError(f"{self.word} is a Literal_ or a FunctionCall, not a Keyword")
        return self


class DatePart(ValueObject):
    """The one encoding of a date-part argument (S3-13): MONTH in
    DATEADD(month, 1, d), 'month' in date_trunc('month', ts), WEEK(MONDAY) in
    BigQuery DATE_TRUNC(d, WEEK(MONDAY)), YEAR in EXTRACT(YEAR FROM d).

    Exactly one of ``unit`` (a calendar unit, core.TimeUnit) or ``field`` (a
    non-unit field such as day_of_week or epoch). ``written`` keeps the word as
    written and ``quoted`` says it was a string literal, so the source text
    renders back unchanged (S3-20: 3,119 date parts had changed case)."""

    kind: Literal["date_part"] = "date_part"
    unit: TimeUnit | None = None
    field: DateField | None = None
    field_native: str | None = None
    week_start: Weekday | None = Field(default=None, description="WEEK(MONDAY): the first day of the week.")
    written: str | None = Field(default=None, description="The word as written, case kept: month, MONTH, mm.")
    quoted: bool = Field(default=False, description="Written as a string literal: 'month'.")

    @model_validator(mode="after")
    def _one(self) -> "DatePart":
        if (self.unit is None) == (self.field is None):
            raise ValueError("a date part is exactly one of unit or field")
        if self.field is not None:
            check_native(self.field, self.field_native, "field")
        elif self.field_native:
            raise ValueError("field_native needs field=other")
        if self.week_start is not None and self.unit != TimeUnit.week:
            raise ValueError("week_start is only for unit=week")
        return self


# Words that name a date part, for the one-encoding validators and the parser.
DATE_PART_WORDS: dict[str, tuple[str, str]] = {
    **{u.value: ("unit", u.value) for u in TimeUnit},
    **{w: ("unit", u) for w, u in {
        "years": "year", "yy": "year", "yyyy": "year", "y": "year", "yr": "year", "yrs": "year",
        "months": "month", "mon": "month", "mons": "month", "mm": "month", "mth": "month",
        "days": "day", "dd": "day", "d": "day", "dayofmonth": "day",
        "hours": "hour", "hh": "hour", "hr": "hour", "hrs": "hour", "hh24": "hour",
        "minutes": "minute", "mi": "minute", "min": "minute", "mins": "minute", "n": "minute",
        "seconds": "second", "ss": "second", "s": "second", "sec": "second", "secs": "second",
        "weeks": "week", "wk": "week", "ww": "week", "w": "week",
        "quarters": "quarter", "qq": "quarter", "q": "quarter", "qtr": "quarter",
        "ms": "millisecond", "milliseconds": "millisecond", "msec": "millisecond",
        "us": "microsecond", "microseconds": "microsecond", "usec": "microsecond",
        "ns": "nanosecond", "nanoseconds": "nanosecond", "nsec": "nanosecond",
        "decades": "decade", "centuries": "century", "millennia": "millennium", "millenium": "millennium",
    }.items()},
    **{w: ("field", f) for w, f in {
        "dow": "day_of_week", "dayofweek": "day_of_week", "weekday": "day_of_week", "dw": "day_of_week",
        "isodow": "iso_day_of_week", "dayofweekiso": "iso_day_of_week",
        "doy": "day_of_year", "dayofyear": "day_of_year", "dy": "day_of_year",
        "isoyear": "iso_year", "yearofweekiso": "iso_year",
        "isoweek": "iso_week", "weekiso": "iso_week", "week_iso": "iso_week",
        "epoch": "epoch", "epoch_second": "epoch", "timezone": "timezone", "timezone_hour": "timezone_hour",
        "timezone_minute": "timezone_minute", "julian": "julian",
    }.items()},
}

# Functions whose arguments may be date parts (S3-13): a Keyword or a string
# literal naming a date part is not allowed among their arguments; use DatePart.
DATE_PART_FUNCTIONS = frozenset({
    "date_trunc", "datetrunc", "date_part", "datepart", "datediff", "date_diff", "dateadd", "timestampadd",
    "timestampdiff", "timestamp_trunc", "datetime_trunc", "time_trunc", "timestamp_diff", "datetime_diff",
    "time_diff", "last_day", "time_slice", "extract", "datename", "timestamp_add", "timestamp_sub",
    "datetime_add", "datetime_sub", "date_add", "date_sub", "timediff", "trunc_timestamp",
})


def date_part_word(word: str) -> DatePart | None:
    """A DatePart for a word that names one (unit or field), else None."""
    hit = DATE_PART_WORDS.get(word.lower())
    if hit is None:
        return None
    what, value = hit
    return DatePart(unit=TimeUnit(value)) if what == "unit" else DatePart(field=DateField(value))


class Parameter(ValueObject):
    """A bind or template parameter. ``prefix`` keeps the sigil as written
    (``:``, ``@``, ``$``); ``binds`` links it to a SemanticParameter or a UserAttribute."""

    kind: Literal["parameter"] = "parameter"
    style: ParameterStyle
    name: str | None = None
    position: int | None = Field(default=None, ge=1)
    prefix: str | None = None
    binds: Ref | None = link("Bindable", inverse="bound_by", default=None)

    @model_validator(mode="after")
    def _style(self) -> "Parameter":
        if self.style == ParameterStyle.positional and (self.name or self.position):
            raise ValueError("a positional (?) parameter has no name or number")
        if self.style == ParameterStyle.numbered and self.position is None:
            raise ValueError("a numbered parameter needs position")
        if self.style in (ParameterStyle.named, ParameterStyle.session_variable, ParameterStyle.template,
                          ParameterStyle.pyformat, ParameterStyle.substitution) and not self.name:
            raise ValueError(f"a {self.style.value} parameter needs a name")
        return self


class SemanticRef(ValueObject):
    """A reference from a formula, filter or query to a semantic member.
    Replaces {{ Dimension('order__customer__region') }}, ${CUBE.x}, ${measure}
    and AGG(dataset.metric) text.

    ``via`` names the relationships (or join paths) to walk, so role-playing
    joins stay apart: ship_to vs bill_to (critic semantic J2: relationship
    paths are canonical; dbt entity paths are converted on import)."""

    kind: Literal["semantic_ref"] = "semantic_ref"
    target: Ref = link("SemanticMember", inverse="referenced_in")
    via: tuple[Ref, ...] = link("JoinStep", default=(), description="Relationships or join paths walked to reach the target.")
    grain: Grain | None = Field(default=None, description="Time grain for a time dimension: a TimeUnit or a custom grain.")


class MetricTime(ValueObject):
    """dbt metric_time: the agg_time_dimension of EACH measure in a query,
    aligned on one grain. A project-level virtual time dimension that cannot
    collide with user names (M2-11)."""

    kind: Literal["metric_time"] = "metric_time"
    grain: Grain | None = None


class NamedArgument(ValueObject):
    """name => value, as in FLATTEN(input => x) or STRUCT(a AS x)."""

    kind: Literal["named_argument"] = "named_argument"
    name: str
    value: "Expression"


class Operator(ValueObject):
    """An operator that computes a non-boolean value (D2-25, was Arithmetic).
    Arity is checked per operator. Boolean operators live elsewhere:
    Comparison, Containment, PatternMatch, Logical."""

    kind: Literal["operator"] = "operator"
    op: OperatorOp
    op_native: str | None = Field(default=None, description="For op=other: the operator as written (#>, <->).")
    operands: tuple["Expression", ...] = Field(min_length=1, max_length=2)
    collation: str | None = Field(default=None, description="For op=collate only.")

    @model_validator(mode="after")
    def _arity(self) -> "Operator":
        check_native(self.op, self.op_native, "op")
        if len(self.operands) not in OPERATOR_ARITY[self.op]:
            raise ValueError(f"{self.op.value} takes {OPERATOR_ARITY[self.op]} operands, got {len(self.operands)}")
        if (self.collation is not None) != (self.op == OperatorOp.collate):
            raise ValueError("collation is required for, and only for, op=collate")
        if any(isinstance(o, Star) for o in self.operands):
            raise ValueError("* is not an operand")
        return self


class FunctionCall(ValueObject):
    """A scalar function call. Aggregate and window calls are separate classes
    (D-CALL): an aggregate changes the grain, a window function needs OVER, so
    neither can stand in for a scalar call (Liskov)."""

    kind: Literal["function_call"] = "function_call"
    name: str = Field(description="Function name as written, lower case.")
    schema_path: tuple[str, ...] = Field(default=(), description="For user-defined functions: db.schema.")
    args: tuple["Expression", ...] = ()
    returning: DataType | None = Field(default=None, description="RETURNING type (JSON_VALUE ... RETURNING INT).")
    safe: bool = Field(default=False, description="BigQuery SAFE.f(...): NULL instead of an error (S3-04). "
                       "Snowflake TRY_f stays part of the name.")
    function: Ref | None = link("ScalarFunction", inverse="called_by", default=None)

    @model_validator(mode="after")
    def _one_encoding(self) -> "FunctionCall":
        n = self.name.lower()
        if not self.schema_path and _is_builtin_aggregate(n) and not (n in ("min", "max") and len(self.args) > 1):
            raise ValueError(f"{self.name} is an aggregate: use AggregateCall (one encoding, S3-13)")
        if n in DATE_PART_FUNCTIONS:
            _check_no_date_part_words(self.args, self.name)
        return self


def _is_builtin_aggregate(name: str) -> bool:
    """True for a built-in aggregate name. Read lazily: functions.py imports this module."""
    mod = sys.modules.get(__name__.rsplit(".", 1)[0] + ".functions")
    reg = getattr(mod, "BUILTIN_AGGREGATES", None)
    return bool(reg) and name in reg


def _check_no_date_part_words(args: tuple, fname: str) -> None:
    for a in args:
        word = a.word if isinstance(a, Keyword) else (a.value if isinstance(a, Literal_) and isinstance(a.value, str)
                                                       and a.numeric is None and a.data_type is None else None)
        if word is not None and word.lower() in DATE_PART_WORDS:
            raise ValueError(f"{fname}: the date part {word!r} is a DatePart, not a {a.kind} (S3-13)")


class WindowFunctionCall(ValueObject):
    """A window-only function (ROW_NUMBER, RANK, LAG, FIRST_VALUE, NTILE),
    bound to a WindowFunction. It exists only inside a WindowCall, so RANK()
    without OVER cannot be written (D2-07). IGNORE/RESPECT NULLS is held here
    whether written inside or after the parentheses (T08)."""

    kind: Literal["window_function_call"] = "window_function_call"
    name: str
    args: tuple["Expression", ...] = ()
    null_treatment: NullTreatment | None = None
    from_last: bool = Field(default=False, description="NTH_VALUE(x, n) FROM LAST")
    function: Ref | None = link("WindowFunction", inverse="called_by", default=None)


class HavingExtreme(ValueObject):
    """BigQuery ANY_VALUE(x HAVING MAX y)."""

    kind: Literal["having_extreme"] = "having_extreme"

    extreme: Literal["max", "min"]
    value: "Expression"


class OverflowClause(ValueObject):
    """LISTAGG ... ON OVERFLOW ERROR | TRUNCATE ['...'] WITH|WITHOUT COUNT."""

    kind: Literal["overflow_clause"] = "overflow_clause"

    truncate: bool
    filler: "Expression | None" = None
    with_count: bool = False


class KeepClause(ValueObject):
    """Oracle MAX(x) KEEP (DENSE_RANK FIRST ORDER BY y)."""

    kind: Literal["keep_clause"] = "keep_clause"

    rank: Literal["first", "last"]
    order_by: tuple["SortKey", ...] = Field(min_length=1)


class AggregateCall(ValueObject):
    """An aggregate function applied to a group of rows.

    Covers DISTINCT, FILTER (WHERE ...), ordered input (ARRAY_AGG(x ORDER BY y)),
    WITHIN GROUP for ordered-set and hypothetical-set aggregates, IGNORE NULLS,
    ClickHouse parameters (quantiles(0.5)(x)), BigQuery LIMIT and HAVING MAX,
    separators, LISTAGG overflow and Oracle KEEP."""

    kind: Literal["aggregate_call"] = "aggregate_call"
    name: str
    schema_path: tuple[str, ...] = ()
    args: tuple["Expression", ...] = ()
    distinct: bool = False
    filter: "Expression | None" = Field(default=None, description="FILTER (WHERE ...)")
    order_by: tuple["SortKey", ...] = Field(default=(), description="Ordered input, e.g. ARRAY_AGG(x ORDER BY y)")
    within_group: tuple["SortKey", ...] = Field(default=(), description="WITHIN GROUP (ORDER BY ...)")
    null_treatment: NullTreatment | None = None
    parameters: tuple["Expression", ...] = Field(default=(), description="ClickHouse parametric aggregates: quantiles(0.5, 0.9)(x)")
    limit: "Expression | None" = Field(default=None, description="BigQuery ARRAY_AGG(x LIMIT n)")
    having_extreme: HavingExtreme | None = None
    separator: "Expression | None" = Field(default=None, description="GROUP_CONCAT(x SEPARATOR '; ')")
    on_overflow: OverflowClause | None = None
    keep: KeepClause | None = None
    function: Ref | None = link("AggregateFunction", inverse="called_by", default=None)

    @model_validator(mode="after")
    def _shape(self) -> "AggregateCall":
        if self.order_by and self.within_group:
            raise ValueError("ordered input and WITHIN GROUP are two different forms; use one")
        if any(isinstance(a, Star) for a in self.args) and len(self.args) != 1:
            raise ValueError("* is the only argument when present (COUNT(*))")
        if self.name.lower() in _SEPARATOR_AGGREGATES and len(self.args) == 2 and self.separator is None \
                and not self.schema_path:
            raise ValueError(f"{self.name}(x, sep): the separator goes in `separator` (one encoding, S3-13)")
        return self


_SEPARATOR_AGGREGATES = frozenset({"string_agg", "listagg"})


@closed_enum
class FrameUnit(str, Enum):
    rows = "rows"
    range = "range"
    groups = "groups"


@closed_enum
class FrameBoundKind(str, Enum):
    unbounded_preceding = "unbounded_preceding"
    preceding = "preceding"
    current_row = "current_row"
    following = "following"
    unbounded_following = "unbounded_following"


@closed_enum
class FrameExclusion(str, Enum):
    no_others = "no_others"
    current_row = "current_row"
    group = "group"
    ties = "ties"


class FrameBound(ValueObject):
    kind: Literal["frame_bound"] = "frame_bound"
    bound: FrameBoundKind
    offset: "Expression | None" = Field(default=None, description="For preceding/following: a number or interval.")

    @model_validator(mode="after")
    def _offset(self) -> "FrameBound":
        needs = self.bound in (FrameBoundKind.preceding, FrameBoundKind.following)
        if needs != (self.offset is not None):
            raise ValueError("an offset is required for, and only for, PRECEDING/FOLLOWING bounds")
        return self


class WindowFrame(ValueObject):
    kind: Literal["window_frame"] = "window_frame"
    unit: FrameUnit
    start: FrameBound
    end: FrameBound | None = None
    exclusion: FrameExclusion | None = None


class WindowSpec(ValueObject):
    """A window specification. ``base_window`` names a WINDOW clause entry it
    extends, as in OVER (w ORDER BY x). ``name`` is set only in a WINDOW clause."""

    kind: Literal["window_spec"] = "window_spec"

    name: str | None = Field(default=None, description="Set when defined in a WINDOW clause.")
    base_window: str | None = None
    partition_by: tuple["Expression", ...] = ()
    order_by: tuple["SortKey", ...] = ()
    frame: WindowFrame | None = None


class WindowCall(ValueObject):
    """A function evaluated over a window: f(...) OVER (...).

    Decorator: it wraps a WindowFunctionCall or an AggregateCall and adds the
    window, so SUM(DISTINCT x) FILTER (...) OVER (...) keeps DISTINCT and
    FILTER. A scalar FunctionCall cannot be wrapped (ROUND(x) OVER () is not SQL).
    ``by_reference`` is OVER w (no parentheses): w is used unchanged."""

    kind: Literal["window_call"] = "window_call"
    function: Annotated[Union[WindowFunctionCall, AggregateCall], Field(discriminator="kind")]
    window: WindowSpec
    by_reference: bool = False

    @model_validator(mode="after")
    def _reference(self) -> "WindowCall":
        w = self.window
        if self.by_reference and (not w.base_window or w.partition_by or w.order_by or w.frame or w.name):
            raise ValueError("OVER w (by reference) names a window and adds nothing")
        if w.name is not None:
            raise ValueError("an inline window has no name; named windows live in the WINDOW clause")
        return self


class Comparison(ValueObject):
    """left op right, optionally quantified: x > ALL (subquery)."""

    kind: Literal["comparison"] = "comparison"
    op: ComparisonOp
    left: "Expression"
    right: "Expression"
    quantifier: Quantifier | None = None


class InList(ValueObject):
    """x IN (a, b, c) or x IN (subquery), exactly one of the two. Use Not for NOT IN."""

    kind: Literal["in"] = "in"
    value: "Expression"
    items: tuple["Expression", ...] = ()
    subquery: "QueryExpression | None" = None

    @model_validator(mode="after")
    def _one_source(self) -> "InList":
        if bool(self.items) == (self.subquery is not None):
            raise ValueError("IN needs exactly one of items or subquery")
        return self


class Between(ValueObject):
    kind: Literal["between"] = "between"
    value: "Expression"
    low: "Expression"
    high: "Expression"
    symmetric: bool = False


class PatternMatch(ValueObject):
    kind: Literal["pattern_match"] = "pattern_match"
    op: PatternOp
    value: "Expression"
    pattern: "Expression"
    escape: "Expression | None" = None
    quantifier: Quantifier | None = Field(default=None, description="LIKE ANY ('a%', 'b%')")


class IsPredicate(ValueObject):
    """x IS NULL, x IS TRUE, x IS DISTINCT FROM y. Use Not for IS NOT.
    The one spelling of null-safe equality: Not(IsPredicate(distinct_from)) (J1)."""

    kind: Literal["is"] = "is"
    value: "Expression"
    test: IsTest
    other: "Expression | None" = None

    @model_validator(mode="after")
    def _other(self) -> "IsPredicate":
        if (self.test == IsTest.distinct_from) != (self.other is not None):
            raise ValueError("other is required for, and only for, IS DISTINCT FROM")
        return self


class Containment(ValueObject):
    """A boolean containment or overlap test: a @> b, a <@ b, a && b,
    (s1, e1) OVERLAPS (s2, e2) (T15). Formerly filed under arithmetic."""

    kind: Literal["containment"] = "containment"
    op: ContainmentOp
    left: "Expression"
    right: "Expression"


class Exists(ValueObject):
    kind: Literal["exists"] = "exists"
    subquery: "QueryExpression"


class Logical(ValueObject):
    """AND / OR / XOR over two or more operands, flattened: a AND b AND c is
    one node, so an operand is never a Logical with the same operator."""

    kind: Literal["logical"] = "logical"
    op: LogicalOp
    operands: tuple["Expression", ...] = Field(min_length=2)

    @model_validator(mode="after")
    def _flat(self) -> "Logical":
        if any(isinstance(o, Logical) and o.op == self.op for o in self.operands):
            raise ValueError("nested Logical with the same operator must be flattened")
        return self


class Not(ValueObject):
    """The one way to negate. NOT IN, NOT LIKE, IS NOT NULL, NOT EXISTS,
    NOT BETWEEN and IS NOT DISTINCT FROM are all Not around the positive predicate."""

    kind: Literal["not"] = "not"
    operand: "Expression"


class CaseBranch(ValueObject):
    kind: Literal["case_branch"] = "case_branch"
    when: "Expression"
    then: "Expression"


class Case(ValueObject):
    """CASE. With ``operand`` it is a simple CASE (CASE x WHEN 1 ...)."""

    kind: Literal["case"] = "case"
    operand: "Expression | None" = None
    branches: tuple[CaseBranch, ...] = Field(min_length=1)
    else_: "Expression | None" = Field(default=None, alias="else")


class Cast(ValueObject):
    kind: Literal["cast"] = "cast"
    value: "Expression"
    to: DataType
    safe: bool = Field(default=False, description="TRY_CAST / SAFE_CAST: NULL instead of an error.")
    format: str | None = None

    @model_validator(mode="after")
    def _one_encoding(self) -> "Cast":
        v = self.value
        if isinstance(v, (Literal_, ArrayConstructor, StructConstructor)) and v.data_type is not None \
                and v.data_type == self.to:
            raise ValueError("a typed literal or constructor cast to its own type: keep only data_type (S3-13)")
        return self

    def render_warnings(self, engine_id: str) -> list[str]:
        """Warnings for rendering this cast on one engine: the target type's
        ``NativeMapping`` quality and reasons when it is not exact (lossy,
        emulated, none). Empty when the engine spells the type exactly."""
        from .engines import NoNativeType, engine
        try:
            m = engine(engine_id).to_native(self.to)
        except NoNativeType as exc:
            return [f"CAST to {self.to.render()}: no native type on {engine_id} ({exc})"]
        if m.effective_quality.value == "exact":
            return []
        why = "; ".join(m.reasons) or "no reason recorded"
        return [f"CAST to {self.to.render()} renders as {m.native} on {engine_id}: {m.effective_quality.value} ({why})"]


class SubqueryExpression(ValueObject):
    """A query used as a value: scalar subquery, ARRAY(subquery). Its use in
    IN, EXISTS or a quantified comparison is held by that parent node."""

    kind: Literal["subquery"] = "subquery"
    query: "QueryExpression"
    as_array: bool = False


class RowConstructor(ValueObject):
    """(a, b) or ROW(a, b)."""

    kind: Literal["row"] = "row"
    items: tuple["Expression", ...]


class ArrayConstructor(ValueObject):
    kind: Literal["array"] = "array"
    items: tuple["Expression", ...] = ()
    data_type: DataType | None = Field(default=None, description="Declared type: ARRAY<INT64>[1, 2] (S2-25).")


class StructConstructor(ValueObject):
    kind: Literal["struct"] = "struct"
    fields: tuple["Expression", ...] = Field(default=(), description="NamedArgument for named members.")
    data_type: DataType | None = Field(default=None, description="Declared type: STRUCT<a INT64>(1).")


class MapConstructor(ValueObject):
    kind: Literal["map"] = "map"
    keys: tuple["Expression", ...] = ()
    values: tuple["Expression", ...] = ()

    @model_validator(mode="after")
    def _pairs(self) -> "MapConstructor":
        if len(self.keys) != len(self.values):
            raise ValueError("a map needs one value per key")
        return self


@closed_enum
class PathAccessor(str, Enum):
    dot = "dot"                  # s.f
    bracket = "bracket"          # a[1], m['k']
    colon = "colon"              # v:a (Snowflake)
    arrow = "arrow"              # j->'a' (JSON)
    arrow_text = "arrow_text"    # j->>'a' (JSON, returns text)
    hash_arrow = "hash_arrow"    # j#>'{a,b}'
    hash_arrow_text = "hash_arrow_text"  # j#>>'{a,b}'


class PathStep(ValueObject):
    """One step of a path, with its own accessor so v:a.b[0] keeps each
    step's syntax (S2-11). Exactly one of field, index, slice or wildcard."""

    kind: Literal["path_step"] = "path_step"

    accessor: PathAccessor = PathAccessor.dot
    field: str | None = None
    index: "Expression | None" = None
    extra_indexes: tuple["Expression", ...] = Field(default=(), description="m[a, b]: further keys of ONE subscript.")
    is_slice: bool = False
    slice_start: "Expression | None" = None
    slice_end: "Expression | None" = None
    slice_step: "Expression | None" = None
    wildcard: bool = False
    index_base: Literal[0, 1] | None = Field(default=None, description="OFFSET = 0, ORDINAL = 1; None = dialect default (T06).")
    safe: bool = Field(default=False, description="SAFE_OFFSET, ?. : NULL instead of an error.")

    @model_validator(mode="after")
    def _one(self) -> "PathStep":
        n = sum([self.field is not None, self.index is not None, self.is_slice, self.wildcard])
        if n != 1:
            raise ValueError("a path step is exactly one of field, index, slice or wildcard")
        if not self.is_slice and (self.slice_start or self.slice_end or self.slice_step):
            raise ValueError("slice bounds need is_slice")
        if self.index_base is not None and self.index is None:
            raise ValueError("index_base applies to an index step")
        if self.extra_indexes and self.index is None:
            raise ValueError("extra_indexes follow an index")
        return self


class PathAccess(ValueObject):
    """struct.field, arr[1], map['k'], v:a.b, j->'a'->>'b'."""

    kind: Literal["path"] = "path"
    base: "Expression"
    steps: tuple[PathStep, ...] = Field(min_length=1)


class LambdaParam(ValueObject):
    kind: Literal["lambda_param"] = "lambda_param"
    name: str
    data_type: DataType | None = None


class Lambda(ValueObject):
    """x -> x + 1, used by higher-order functions such as TRANSFORM. The body
    refers to parameters with LambdaParamRef (T14)."""

    kind: Literal["lambda"] = "lambda"
    params: tuple[LambdaParam, ...] = Field(min_length=1)
    body: "Expression"


class OpaqueExpression(ValueObject):
    """Escape hatch: SQL the model does not type. Every use counts as a gap."""

    kind: Literal["opaque"] = "opaque"
    text: str
    dialect: str | None = None
    reason: str


Expression = Annotated[
    Union[
        ColumnRef, PositionalColumnRef, PseudoColumn, AliasRef, OrdinalRef, LambdaParamRef, Star, Literal_,
        IntervalLiteral, Keyword, DatePart, Parameter, SemanticRef, MetricTime, NamedArgument, Operator, FunctionCall,
        AggregateCall, WindowCall, Comparison, InList, Between, PatternMatch, IsPredicate, Containment, Exists,
        Logical, Not, Case, Cast, SubqueryExpression, RowConstructor, ArrayConstructor, StructConstructor,
        MapConstructor, PathAccess, Lambda, OpaqueExpression,
    ],
    Field(discriminator="kind"),
]
"""Any expression. A predicate is an Expression whose result is boolean:
WHERE is_active is a ColumnRef, which is legal (D-PRED)."""

PREDICATE_KINDS = frozenset({"comparison", "in", "between", "pattern_match", "is", "containment", "exists", "logical", "not"})


class SortKey(ValueObject):
    kind: Literal["sort_key"] = "sort_key"
    value: Expression
    direction: SortDirection | None = None
    nulls: NullsOrder | None = None


# ---------------------------------------------------------------------------
# FROM tree (Composite)


class TableAlias(ValueObject):
    """AS alias (col1, col2). The name may be absent when only columns are
    given: UNNEST(x) AS (v), LATERAL VIEW explode(s) AS score (T11)."""

    kind: Literal["table_alias"] = "table_alias"

    name: str | None = None
    columns: tuple[str, ...] = ()

    @model_validator(mode="after")
    def _something(self) -> "TableAlias":
        if self.name is None and not self.columns:
            raise ValueError("an alias has a name, columns, or both")
        return self


@open_enum
class SampleMethod(str, Enum):
    bernoulli = "bernoulli"
    system = "system"
    reservoir = "reservoir"
    block = "block"
    hash = "hash"
    other = "other"


@closed_enum
class SampleUnit(str, Enum):
    percent = "percent"
    rows = "rows"
    fraction = "fraction"
    bucket = "bucket"


class TableSample(ValueObject):
    """TABLESAMPLE / SAMPLE / USING SAMPLE. ``unit`` None means the size was
    written without a unit (dialect default, T09)."""

    kind: Literal["table_sample"] = "table_sample"

    method: SampleMethod | None = None
    method_native: str | None = None
    size: Expression
    unit: SampleUnit | None = None
    bucket_total: Expression | None = Field(default=None, description="BUCKET x OUT OF y")
    bucket_on: Expression | None = None
    seed: Expression | None = None
    offset: Expression | None = Field(default=None, description="ClickHouse SAMPLE 0.1 OFFSET 0.5")

    @model_validator(mode="after")
    def _shape(self) -> "TableSample":
        check_native(self.method, self.method_native, "method") if self.method else None
        if (self.unit == SampleUnit.bucket) != (self.bucket_total is not None):
            raise ValueError("bucket_total is required for, and only for, unit=bucket")
        return self


@closed_enum
class TimeTravelMode(str, Enum):
    as_of_timestamp = "as_of_timestamp"
    as_of_offset = "as_of_offset"  # Snowflake AT (OFFSET => -300): seconds before now
    as_of_version = "as_of_version"
    before = "before"              # Snowflake BEFORE(STATEMENT => ...)
    changes = "changes"            # Snowflake CHANGES
    system_time_all = "system_time_all"
    system_time_between = "system_time_between"
    system_time_from_to = "system_time_from_to"
    system_time_contained_in = "system_time_contained_in"


@closed_enum
class PointKind(str, Enum):
    """What a time-travel point is (S3-15)."""

    timestamp = "timestamp"
    offset = "offset"        # seconds relative to now (Snowflake OFFSET => -60)
    statement = "statement"  # a query id (Snowflake STATEMENT => '...')
    version = "version"      # a table version (Delta VERSION AS OF 3)
    stream = "stream"        # a stream's offset (Snowflake STREAM => 's')


_POINT_KINDS_BY_MODE = {
    TimeTravelMode.as_of_timestamp: {None, PointKind.timestamp},
    TimeTravelMode.as_of_offset: {PointKind.offset},
    TimeTravelMode.as_of_version: {PointKind.version, PointKind.statement, PointKind.stream},
    TimeTravelMode.before: {None, PointKind.timestamp, PointKind.offset, PointKind.statement},
}


class TimeTravel(ValueObject):
    """AS OF / FOR SYSTEM_TIME / AT / BEFORE / CHANGES. ``mode`` (was ``kind``,
    which clashed with the discriminator name, S2-29). ``point_kind`` is typed
    (S3-15): an OFFSET point is seconds, so it has its own mode."""

    kind: Literal["time_travel"] = "time_travel"

    mode: TimeTravelMode
    point: Expression | None = None
    end: Expression | None = None
    point_kind: PointKind | None = None

    @model_validator(mode="before")
    @classmethod
    def _v3(cls, data: Any) -> Any:
        """Tolerant reader for v3 documents: point_kind was free text ("OFFSET")."""
        if isinstance(data, dict) and isinstance(data.get("point_kind"), str):
            pk = data["point_kind"].lower()
            data = {**data, "point_kind": pk}
            if pk == "offset" and data.get("mode") in ("as_of_timestamp", TimeTravelMode.as_of_timestamp):
                data["mode"] = "as_of_offset"
        return data

    @model_validator(mode="after")
    def _kinds(self) -> "TimeTravel":
        allowed = _POINT_KINDS_BY_MODE.get(self.mode)
        if allowed is not None and self.point_kind not in allowed:
            raise ValueError(f"{self.mode.value} takes point_kind in {sorted(str(k and k.value) for k in allowed)}")
        if allowed is None and self.point_kind is not None:
            raise ValueError(f"{self.mode.value} takes no point_kind")
        return self


class TableRef(ValueObject, HasUnmodeled):
    """A named relation used in FROM: a stored table or view, or a CTE in scope.

    The name is kept as written (``path``), or computed (``name_expression``:
    IDENTIFIER(:t)), exactly one. ``resolved`` points at the Relation or CTE it
    binds to, which keeps parsing and binding separate."""

    kind: Literal["table_ref"] = "table_ref"
    path: tuple[str, ...] = Field(default=(), description="catalog.schema.table as written.")
    name_expression: Expression | None = Field(default=None, description="IDENTIFIER(:t), IDENTIFIER('db.t') (S2-02).")
    quoted: tuple[bool, ...] = Field(default=(), description="One flag per path part; empty = none quoted (T16).")
    alias: TableAlias | None = None
    resolved: Ref | None = link("RowSource", inverse="used_in", default=None)
    sample: TableSample | None = None
    time_travel: TimeTravel | None = None
    hints: tuple[str, ...] = ()
    final: bool = Field(default=False, description="ClickHouse FINAL.")
    only: bool = Field(default=False, description="PostgreSQL ONLY (no child tables).")

    @model_validator(mode="after")
    def _name(self) -> "TableRef":
        if bool(self.path) == (self.name_expression is not None):
            raise ValueError("a table reference has exactly one of path or name_expression")
        _check_quoted(self.quoted, len(self.path), "TableRef")
        return self


class StageRef(ValueObject, HasUnmodeled):
    """@stage/path (FILE_FORMAT => ..., PATTERN => ...): Snowflake stages,
    Databricks volumes read as a table (S2-02). Also a file location of COPY /
    LOAD DATA: then ``stage`` holds the URI or path as written."""

    kind: Literal["stage_ref"] = "stage_ref"
    stage: str
    path: str | None = None
    options: tuple[NamedArgument, ...] = ()
    alias: TableAlias | None = None


class DerivedTable(ValueObject, HasUnmodeled):
    """(query) AS alias in FROM, including (VALUES ...) AS t(a, b). LATERAL is a flag, not a subclass."""

    kind: Literal["derived_table"] = "derived_table"
    query: "QueryExpression"
    alias: TableAlias | None = Field(default=None, description="Optional in PostgreSQL 16+.")
    lateral: bool = False


class TableFunctionCall(ValueObject):
    """One call inside a table function reference, bound to a TableFunction."""

    kind: Literal["table_function_call"] = "table_function_call"

    name: str
    schema_path: tuple[str, ...] = ()
    args: tuple[Expression, ...] = ()
    function: Ref | None = link("TableFunction", inverse="called_by", default=None)


@closed_enum
class Ordinality(str, Enum):
    none = "none"
    ordinality = "ordinality"   # WITH ORDINALITY (1-based, last column)
    offset = "offset"           # BigQuery WITH OFFSET (0-based), posexplode position


class JsonBehavior(ValueObject):
    """NULL | ERROR | DEFAULT x ON EMPTY / ON ERROR."""

    kind: Literal["json_behavior"] = "json_behavior"

    action: Literal["null", "error", "default", "empty"]
    default: Expression | None = None

    @model_validator(mode="after")
    def _default(self) -> "JsonBehavior":
        if (self.action == "default") != (self.default is not None):
            raise ValueError("a default value is required for, and only for, action=default")
        return self


class JsonTableColumn(ValueObject):
    """A JSON_TABLE / XMLTABLE output column (S2-15). Separate from DDL ColumnDefinition."""

    kind: Literal["json_table_column"] = "json_table_column"

    name: str | None = None
    data_type: DataType | None = None
    path: str | None = None
    ordinality: bool = False
    exists: bool = False
    format_json: bool = False
    on_empty: JsonBehavior | None = None
    on_error: JsonBehavior | None = None
    nested_path: str | None = None
    nested: tuple["JsonTableColumn", ...] = ()

    @model_validator(mode="after")
    def _shape(self) -> "JsonTableColumn":
        if self.nested and self.nested_path is None:
            raise ValueError("nested columns need nested_path")
        if self.nested_path is None and self.name is None:
            raise ValueError("a column needs a name")
        return self


class TableFunctionRef(ValueObject, HasUnmodeled):
    """A function that returns rows: UNNEST, FLATTEN, explode, posexplode,
    generate_series, JSON_TABLE, TABLE(udtf(...)), read_parquet, ROWS FROM.

    One class for every row generator (critic SQL Q4b): UNNEST is a call to the
    ``unnest`` TableFunction, so TableFunction metadata applies to it.
    ``outer`` keeps rows with empty input (LATERAL VIEW OUTER, LEFT ARRAY JOIN,
    OUTER => TRUE). Distinct kind from the TableFunction definition (S2-10)."""

    kind: Literal["table_function_ref"] = "table_function_ref"
    calls: tuple[TableFunctionCall, ...] = Field(min_length=1, description="One call; several for ROWS FROM (f(), g()).")
    alias: TableAlias | None = None
    lateral: bool = False
    outer: bool = False
    ordinality: Ordinality = Ordinality.none
    ordinality_alias: str | None = None
    table_args: tuple["FromItem", ...] = Field(default=(), description="TABLE(t) arguments, polymorphic table functions.")
    partition_by: tuple[Expression, ...] = Field(default=(), description="TABLE(udtf(x) OVER (PARTITION BY g)) (S2-16).")
    order_by: tuple[SortKey, ...] = ()
    columns: tuple[JsonTableColumn, ...] = Field(default=(), description="JSON_TABLE COLUMNS(...).")

    @model_validator(mode="after")
    def _shape(self) -> "TableFunctionRef":
        if self.ordinality_alias and self.ordinality == Ordinality.none:
            raise ValueError("ordinality_alias needs ordinality")
        return self


@closed_enum
class JoinType(str, Enum):
    inner = "inner"
    left = "left"
    right = "right"
    full = "full"
    cross = "cross"
    left_semi = "left_semi"
    left_anti = "left_anti"
    right_semi = "right_semi"
    right_anti = "right_anti"
    positional = "positional"   # DuckDB POSITIONAL JOIN


@closed_enum
class JoinMatch(str, Enum):
    """How rows match, independent of which unmatched rows are kept. A range
    join is an ordinary condition (BETWEEN), not a stored kind (S2-23)."""

    standard = "standard"
    asof = "asof"


@open_enum
class JoinHint(str, Enum):
    straight = "straight"   # MySQL STRAIGHT_JOIN
    loop = "loop"
    hash = "hash"
    merge = "merge"
    other = "other"


_NEEDS_CONDITION = {JoinType.left, JoinType.right, JoinType.full, JoinType.left_semi, JoinType.left_anti,
                    JoinType.right_semi, JoinType.right_anti}


class JoinedTable(ValueObject, HasUnmodeled):
    """left JOIN right. Both sides are FromItems, so nested joins keep their
    exact shape. A comma in FROM is not a JoinedTable: comma-separated items
    are siblings, and their keys live in WHERE (D-COMMA).

    ``condition`` is ON; ``match_condition`` is the ASOF MATCH_CONDITION, kept
    apart from ON (T12). ``alias`` names a parenthesized join: (a JOIN b) AS j."""

    kind: Literal["joined_table"] = "joined_table"
    join_type: JoinType
    left: "FromItem"
    right: "FromItem"
    condition: Expression | None = Field(default=None, description="ON predicate.")
    match_condition: Expression | None = Field(default=None, description="ASOF MATCH_CONDITION (Snowflake).")
    using: StrSet = Field(default=(), description="USING (a, b): merged columns.")
    using_alias: str | None = Field(default=None, description="USING (...) AS j (PostgreSQL 14+)")
    natural: bool = False
    match: JoinMatch = JoinMatch.standard
    strictness: Literal["any", "all"] | None = Field(default=None, description="ClickHouse ANY/ALL joins.")
    hint: JoinHint | None = None
    hint_native: str | None = None
    alias: TableAlias | None = None

    @model_validator(mode="after")
    def _legal(self) -> "JoinedTable":
        if self.hint is not None:
            check_native(self.hint, self.hint_native, "hint")
        ways = sum([self.condition is not None, bool(self.using), self.natural])
        if ways > 1:
            raise ValueError("ON, USING and NATURAL are alternatives; use one")
        if self.join_type in (JoinType.cross, JoinType.positional) and ways:
            raise ValueError(f"{self.join_type.value} join takes no ON, USING or NATURAL")
        if self.join_type in _NEEDS_CONDITION and not ways and self.match != JoinMatch.asof:
            raise ValueError(f"{self.join_type.value} join needs ON, USING or NATURAL")
        if self.match_condition is not None and self.match != JoinMatch.asof:
            raise ValueError("match_condition is only for ASOF joins")
        if self.match == JoinMatch.asof:
            if self.match_condition is None:
                raise ValueError("an ASOF join keeps its inequality in match_condition (one encoding, S3-13)")
            if self.condition is not None and any(
                    isinstance(c, Comparison) and c.op not in (ComparisonOp.eq, ComparisonOp.neq)
                    for c in _and_terms(self.condition)):
                raise ValueError("an ASOF inequality goes in match_condition, not in ON (one encoding, S3-13)")
        if self.using_alias and not self.using:
            raise ValueError("using_alias needs USING")
        return self


def _and_terms(e: Any) -> list:
    if isinstance(e, Logical) and e.op == LogicalOp.and_:
        return [t for o in e.operands for t in _and_terms(o)]
    return [e]


class FromGroup(ValueObject):
    """(a, b JOIN c): comma-separated siblings inside parentheses (T04)."""

    kind: Literal["from_group"] = "from_group"
    items: tuple["FromItem", ...] = Field(min_length=2)
    alias: TableAlias | None = None


class PivotValue(ValueObject):
    kind: Literal["pivot_value"] = "pivot_value"
    value: Expression
    alias: str | None = None


class PivotAggregate(ValueObject):
    kind: Literal["pivot_aggregate"] = "pivot_aggregate"
    call: AggregateCall
    alias: str | None = None


class PivotRef(ValueObject, HasUnmodeled):
    """source PIVOT (agg FOR col IN (...)). ``values_mode``: an explicit list,
    ANY [ORDER BY ...] (dynamic), or a subquery (S2-28)."""

    kind: Literal["pivot"] = "pivot"
    source: "FromItem"
    aggregates: tuple[PivotAggregate, ...] = Field(min_length=1)
    pivot_columns: tuple[Expression, ...] = Field(min_length=1)
    values_mode: Literal["list", "any", "subquery"] = "list"
    values: tuple[PivotValue, ...] = ()
    values_query: "QueryExpression | None" = None
    any_order_by: tuple[SortKey, ...] = ()
    group_by: tuple[Expression, ...] = ()
    default_on_null: Expression | None = None
    alias: TableAlias | None = None
    statement_form: bool = Field(default=False, description="Surface hint: written as the DuckDB PIVOT statement "
                                 "(PIVOT t ON c USING agg); same meaning as SELECT * FROM t PIVOT (...).")

    @model_validator(mode="after")
    def _values(self) -> "PivotRef":
        if (self.values_mode == "list") != bool(self.values):
            raise ValueError("values are required for, and only for, values_mode=list")
        if (self.values_mode == "subquery") != (self.values_query is not None):
            raise ValueError("values_query is required for, and only for, values_mode=subquery")
        if self.any_order_by and self.values_mode != "any":
            raise ValueError("any_order_by is only for values_mode=any")
        return self


class UnpivotColumnGroup(ValueObject):
    kind: Literal["unpivot_column_group"] = "unpivot_column_group"
    columns: tuple[str, ...] = Field(min_length=1)
    alias: Expression | None = None


class UnpivotRef(ValueObject, HasUnmodeled):
    """source UNPIVOT (value_cols FOR name_cols IN (...)). Columns into rows.
    Oracle allows several name columns: FOR (n1, n2) (S2-28)."""

    kind: Literal["unpivot"] = "unpivot"
    source: "FromItem"
    value_columns: tuple[str, ...] = Field(min_length=1)
    name_columns: tuple[str, ...] = Field(min_length=1)
    sources: tuple[UnpivotColumnGroup, ...] = Field(min_length=1)
    include_nulls: bool = False
    alias: TableAlias | None = None


class PatternVariable(ValueObject):
    kind: Literal["pattern_variable"] = "pattern_variable"
    name: str
    definition: Expression | None = Field(default=None, description="DEFINE predicate; none means always true.")


class SubsetDefinition(ValueObject):
    kind: Literal["subset_definition"] = "subset_definition"
    name: str
    variables: tuple[str, ...] = Field(min_length=1)


class MatchMeasure(ValueObject):
    """One MEASURES entry, with FINAL / RUNNING semantics (S2-28)."""

    kind: Literal["match_measure"] = "match_measure"

    value: Expression
    alias: str
    semantics: Literal["running", "final"] | None = None


class MatchRecognizeRef(ValueObject, HasUnmodeled):
    """Row pattern recognition. PATTERN is kept as text plus the variables (D-MR)."""

    kind: Literal["match_recognize"] = "match_recognize"
    source: "FromItem"
    partition_by: tuple[Expression, ...] = ()
    order_by: tuple[SortKey, ...] = ()
    measures: tuple[MatchMeasure, ...] = ()
    rows_per_match: Literal["one", "all", "all_show_empty", "all_omit_empty", "all_with_unmatched"] = "one"
    after_match: str | None = Field(default=None, description="e.g. SKIP PAST LAST ROW")
    pattern: str
    variables: tuple[PatternVariable, ...] = ()
    subsets: tuple[SubsetDefinition, ...] = ()
    alias: TableAlias | None = None


class OpaqueFromItem(ValueObject):
    """Escape hatch for a FROM item the model does not type. Counts as a gap."""

    kind: Literal["opaque_from_item"] = "opaque_from_item"
    text: str
    dialect: str | None = None
    reason: str
    alias: TableAlias | None = None


FromItem = Annotated[
    Union[TableRef, StageRef, DerivedTable, TableFunctionRef, JoinedTable, FromGroup, PivotRef, UnpivotRef,
          MatchRecognizeRef, OpaqueFromItem],
    Field(discriminator="kind"),
]

# ---------------------------------------------------------------------------
# Select list, grouping, limits


class ExpressionItem(ValueObject):
    """One expression in the select list, with its output name. ``*`` is a StarItem, never this (J1)."""

    kind: Literal["expression_item"] = "expression_item"
    value: Expression
    alias: str | None = None
    alias_columns: tuple[str, ...] = Field(default=(), description="Spark AS (a, b): one generator item, several output names.")

    @model_validator(mode="after")
    def _no_star(self) -> "ExpressionItem":
        if isinstance(self.value, Star):
            raise ValueError("* in a select list is a StarItem")
        if self.alias and self.alias_columns:
            raise ValueError("an item has one alias or several alias_columns, not both")
        return self


class StarItem(ValueObject):
    """* or t.* in the select list. Its columns are known only after binding."""

    kind: Literal["star_item"] = "star_item"
    star: Star


SelectItem = Annotated[Union[ExpressionItem, StarItem], Field(discriminator="kind")]


class GroupingExpr(ValueObject):
    kind: Literal["grouping_expr"] = "grouping_expr"
    value: Expression


class ExpressionSet(ValueObject):
    """(a, b): a parenthesized set of two or more expressions inside ROLLUP,
    CUBE or GROUPING SETS. A one-expression set is a GroupingExpr (S2-08)."""

    kind: Literal["grouping_set"] = "grouping_set"
    values: tuple[Expression, ...] = Field(min_length=2)


RollupElement = Annotated[Union[GroupingExpr, ExpressionSet], Field(discriminator="kind")]


class Rollup(ValueObject):
    """ROLLUP(a, (b, c)). Same element classes as GROUPING SETS (D2-24)."""

    kind: Literal["rollup"] = "rollup"
    elements: tuple[RollupElement, ...] = Field(min_length=1)


class Cube(ValueObject):
    kind: Literal["cube"] = "cube"
    elements: tuple[RollupElement, ...] = Field(min_length=1)


class GroupingSets(ValueObject):
    """GROUPING SETS ((a, b), a, ROLLUP(c), ()). Elements nest."""

    kind: Literal["grouping_sets"] = "grouping_sets"
    elements: tuple["GroupingElement", ...] = Field(min_length=1)


class EmptyGrouping(ValueObject):
    """() : the grand total set."""

    kind: Literal["empty_grouping"] = "empty_grouping"


GroupingElement = Annotated[
    Union[GroupingExpr, Rollup, Cube, GroupingSets, EmptyGrouping, ExpressionSet],
    Field(discriminator="kind"),
]


@closed_enum
class GroupModifier(str, Enum):
    """Trailing GROUP BY modifiers that are not grouping sets. MySQL
    ``WITH ROLLUP`` / ``WITH CUBE`` are a Rollup / Cube element (one encoding,
    S3-13); v3 documents with modifier rollup/cube are rewritten on read."""

    totals = "totals"   # ClickHouse WITH TOTALS: adds a totals row


class GroupBy(ValueObject):
    """GROUP BY. Elements mix freely: a, ROLLUP(b), CUBE(c). MySQL's trailing
    WITH ROLLUP is ROLLUP(a, b) (one encoding, S3-13); ``modifier`` holds
    WITH TOTALS only."""

    kind: Literal["group_by"] = "group_by"

    @model_validator(mode="before")
    @classmethod
    def _v3_modifier(cls, data: Any) -> Any:
        """Tolerant reader: a v3 modifier rollup/cube becomes the element it means."""
        if isinstance(data, dict) and data.get("modifier") in ("rollup", "cube"):
            mod = data["modifier"]
            elems = [e if isinstance(e, dict) else e.model_dump(by_alias=True) for e in data.get("elements", ())]
            plain = [e for e in elems if e.get("kind") in ("grouping_expr", "grouping_set")]
            other = [e for e in elems if e.get("kind") not in ("grouping_expr", "grouping_set")]
            data = {**data, "modifier": None,
                    "elements": other + ([{"kind": mod, "elements": plain}] if plain else [])}
        return data

    all: bool = Field(default=False, description="GROUP BY ALL")
    distinct: bool = Field(default=False, description="GROUP BY DISTINCT (removes duplicate sets)")
    elements: tuple[GroupingElement, ...] = ()
    modifier: GroupModifier | None = None

    @model_validator(mode="after")
    def _all(self) -> "GroupBy":
        if self.all and self.elements:
            raise ValueError("GROUP BY ALL lists no elements")
        if not self.all and not self.elements:
            raise ValueError("GROUP BY needs elements or ALL")
        return self


class RowLimit(ValueObject):
    """LIMIT / OFFSET / FETCH FIRST / TOP. Values are expressions (parameters allowed).
    ``syntax`` is a surface hint only; it never changes meaning."""

    kind: Literal["row_limit"] = "row_limit"

    count: Expression | None = None
    offset: Expression | None = None
    percent: bool = False
    with_ties: bool = False
    syntax: Literal["limit", "fetch", "top"] = "limit"

    @model_validator(mode="after")
    def _something(self) -> "RowLimit":
        if self.count is None and self.offset is None:
            raise ValueError("a row limit needs a count or an offset")
        if (self.percent or self.with_ties) and self.count is None:
            raise ValueError("PERCENT and WITH TIES need a count")
        return self


class LimitBy(ValueObject):
    """ClickHouse LIMIT n [OFFSET m] BY cols: per-group limit, separate from LIMIT (S2-24)."""

    kind: Literal["limit_by"] = "limit_by"

    count: Expression
    offset: Expression | None = None
    by: tuple[Expression, ...] = Field(min_length=1)


class HierarchicalClause(ValueObject):
    """Oracle START WITH ... CONNECT BY [NOCYCLE] PRIOR a = b."""

    kind: Literal["hierarchical_clause"] = "hierarchical_clause"

    start_with: Expression | None = None
    connect_by: Expression
    nocycle: bool = False
    order_siblings_by: tuple[SortKey, ...] = ()


class SearchClause(ValueObject):
    """Recursive CTE: SEARCH DEPTH|BREADTH FIRST BY cols SET seq_col."""

    kind: Literal["search_clause"] = "search_clause"

    order: Literal["depth", "breadth"]
    by: tuple[str, ...] = Field(min_length=1)
    set_column: str


class CycleClause(ValueObject):
    """Recursive CTE: CYCLE cols SET is_cycle [TO v DEFAULT d] USING path."""

    kind: Literal["cycle_clause"] = "cycle_clause"

    columns: tuple[str, ...] = Field(min_length=1)
    mark_column: str
    mark_value: Expression | None = None
    default_value: Expression | None = None
    path_column: str | None = None


class CommonTableExpression(ValueObject, LocallyNamed):
    """WITH name (cols) AS [NOT] MATERIALIZED (body).

    Local to one statement: not a NamedElement, not governed, not
    referenceable from outside its statement (D-REL). A TableRef inside the
    statement binds to it through the RowSource role. The body may be a
    data-modifying statement with RETURNING (PostgreSQL, S2-13)."""

    kind: Literal["common_table_expression"] = "common_table_expression"

    cam_roles: ClassVar[frozenset[str]] = frozenset({"RowSource"})

    name: str
    columns: tuple[str, ...] = ()
    query: "CteBody"
    materialized: bool | None = None
    search: SearchClause | None = None
    cycle: CycleClause | None = None


class WithBinding(ValueObject):
    """ClickHouse scalar WITH: WITH 10 AS n (expression first, then the name)."""

    kind: Literal["with_binding"] = "with_binding"

    name: str
    value: Expression


class WithClause(ValueObject):
    kind: Literal["with_clause"] = "with_clause"
    recursive: bool = False
    ctes: tuple[CommonTableExpression, ...] = ()
    bindings: tuple[WithBinding, ...] = ()

    @model_validator(mode="after")
    def _shape(self) -> "WithClause":
        if not self.ctes and not self.bindings:
            raise ValueError("WITH needs at least one CTE or binding")
        names = [c.name for c in self.ctes] + [b.name for b in self.bindings]
        if len(names) != len(set(n.lower() for n in names)):
            raise ValueError("CTE and binding names must be unique in one WITH")
        if not self.recursive and any(c.search or c.cycle for c in self.ctes):
            raise ValueError("SEARCH and CYCLE need WITH RECURSIVE")
        return self


# ---------------------------------------------------------------------------
# Query expressions (Composite)


class QueryExpressionBase(ValueObject, HasUnmodeled):
    """Base class: what every query expression may carry (D2 missed inheritance)."""

    cam_base_class: ClassVar[bool] = True
    with_: WithClause | None = Field(default=None, alias="with")
    order_by: tuple[SortKey, ...] = ()
    limit: RowLimit | None = None


class Setting(ValueObject):
    """ClickHouse SETTINGS name = value; T-SQL OPTION (...) entries."""

    kind: Literal["setting"] = "setting"

    name: str
    value: Expression


class IntoClause(ValueObject):
    """SELECT ... INTO t: the block creates or fills t (T05). A write, not a read."""

    kind: Literal["into_clause"] = "into_clause"

    target: TableRef
    temporary: bool = False
    unlogged: bool = False


class QueryBlock(QueryExpressionBase):
    """SELECT ... FROM ... WHERE ... GROUP BY ... HAVING ... QUALIFY ...

    Each filter clause is its own slot because each has a different stage;
    analysis.filters() presents them uniformly (D-FILT)."""

    kind: Literal["select"] = "select"
    distinct: bool = False
    distinct_on: tuple[Expression, ...] = ()
    select: tuple[SelectItem, ...] = Field(default=(), description="Empty for PostgreSQL SELECT FROM t, or with implied_star.")
    implied_star: bool = Field(default=False, description="DuckDB FROM t with no SELECT: means SELECT *.")
    into: IntoClause | None = None
    from_items: tuple[FromItem, ...] = Field(default=(), description="Comma-separated items; empty for SELECT 1.")
    sample: TableSample | None = Field(default=None, description="DuckDB USING SAMPLE, after FROM.")
    prewhere: Expression | None = Field(default=None, description="ClickHouse PREWHERE")
    where: Expression | None = None
    group_by: GroupBy | None = None
    having: Expression | None = None
    windows: tuple[WindowSpec, ...] = Field(default=(), description="WINDOW w AS (...): each has a name.")
    qualify: Expression | None = None
    connect_by: HierarchicalClause | None = None
    distribute_by: tuple[Expression, ...] = Field(default=(), description="Hive DISTRIBUTE BY")
    sort_by: tuple[SortKey, ...] = Field(default=(), description="Hive SORT BY: per reducer, not global")
    cluster_by: tuple[Expression, ...] = Field(default=(), description="Hive CLUSTER BY")
    limit_by: LimitBy | None = None
    select_as: Literal["struct", "value"] | None = Field(default=None, description="BigQuery SELECT AS STRUCT|VALUE")
    hints: tuple[str, ...] = Field(default=(), description="Optimizer hints as written: /*+ ... */")
    settings: tuple[Setting, ...] = ()
    output_format: str | None = Field(default=None, description="FOR JSON PATH, FOR XML RAW, FORMAT JSONEachRow")
    locking: str | None = Field(default=None, description="FOR UPDATE [SKIP LOCKED] etc.")

    @model_validator(mode="after")
    def _legal(self) -> "QueryBlock":
        if self.distinct_on and not self.distinct:
            raise ValueError("DISTINCT ON implies distinct=True")
        if any(w.name is None for w in self.windows):
            raise ValueError("every WINDOW clause entry has a name")
        if self.implied_star and self.select:
            raise ValueError("implied_star means there is no select list")
        return self


@closed_enum
class SetOpKind(str, Enum):
    union = "union"
    intersect = "intersect"
    except_ = "except"  # also MINUS


@closed_enum
class ColumnMatching(str, Enum):
    by_position = "by_position"
    by_name = "by_name"            # UNION BY NAME
    corresponding = "corresponding"


class SetOperation(QueryExpressionBase):
    """left UNION [ALL] right, as a binary tree. Precedence is the tree's shape."""

    kind: Literal["set_operation"] = "set_operation"
    op: SetOpKind
    all: bool = False
    left: "QueryExpression"
    right: "QueryExpression"
    matching: ColumnMatching = ColumnMatching.by_position
    match_columns: tuple[str, ...] = Field(default=(), description="CORRESPONDING BY (cols) / BY NAME ON (cols).")
    outer: Literal["left", "full"] | None = Field(default=None, description="BigQuery LEFT|FULL [OUTER] UNION ... BY NAME")
    strict: bool = Field(default=False, description="BigQuery STRICT CORRESPONDING")

    @model_validator(mode="after")
    def _matching(self) -> "SetOperation":
        if self.match_columns and self.matching == ColumnMatching.by_position:
            raise ValueError("match_columns need BY NAME or CORRESPONDING")
        if self.outer and self.matching == ColumnMatching.by_position:
            raise ValueError("LEFT/FULL set operations need BY NAME or CORRESPONDING")
        return self


class ValuesQuery(QueryExpressionBase):
    """A VALUES list used as a query, a set operand or a derived table."""

    kind: Literal["values"] = "values"
    rows: tuple[tuple[Expression, ...], ...] = Field(min_length=1)

    @model_validator(mode="after")
    def _widths(self) -> "ValuesQuery":
        if len({len(r) for r in self.rows}) > 1:
            raise ValueError("every VALUES row has the same width")
        return self


class ParenthesizedQuery(QueryExpressionBase):
    """(q ORDER BY .. LIMIT ..) ORDER BY .. LIMIT ..: outer modifiers over a
    closed query (T04). Exists only when it carries ORDER BY or LIMIT; plain
    parentheses are not stored (precedence is the tree's shape)."""

    kind: Literal["parenthesized_query"] = "parenthesized_query"
    query: "QueryExpression"

    @model_validator(mode="after")
    def _carries(self) -> "ParenthesizedQuery":
        if not self.order_by and self.limit is None:
            raise ValueError("a ParenthesizedQuery carries ORDER BY or LIMIT; otherwise store the inner query")
        return self


class OpaqueQuery(ValueObject):
    """Escape hatch for a query form the model does not type. Counts as a gap."""

    kind: Literal["opaque_query"] = "opaque_query"
    text: str
    dialect: str | None = None
    reason: str


QueryExpression = Annotated[
    Union[QueryBlock, SetOperation, ValuesQuery, ParenthesizedQuery, OpaqueQuery], Field(discriminator="kind")
]

# ---------------------------------------------------------------------------
# Statements


@closed_enum
class ConstraintType(str, Enum):
    primary_key = "primary_key"
    unique = "unique"
    foreign_key = "foreign_key"
    check = "check"
    not_null = "not_null"


class Constraint(ValueObject):
    """A table or column constraint in DDL (T01, S2-14). On a column,
    ``columns`` is empty and means that column."""

    kind: Literal["constraint"] = "constraint"

    constraint_type: ConstraintType
    name: str | None = None
    columns: tuple[str, ...] = ()
    references: TableRef | None = None
    referenced_columns: tuple[str, ...] = ()
    check: Expression | None = None
    enforced: bool | None = None

    @model_validator(mode="after")
    def _shape(self) -> "Constraint":
        if (self.constraint_type == ConstraintType.foreign_key) != (self.references is not None):
            raise ValueError("references is required for, and only for, a foreign key")
        if (self.constraint_type == ConstraintType.check) != (self.check is not None):
            raise ValueError("check is required for, and only for, a check constraint")
        return self


class GeneratedColumn(ValueObject):
    kind: Literal["sql_generated_column"] = "sql_generated_column"
    expression: Expression
    stored: bool = False


class ColumnDefinition(ValueObject):
    """A column in CREATE TABLE. NOT NULL is a Constraint, not a flag (one spelling)."""

    kind: Literal["column_definition"] = "column_definition"

    name: str
    data_type: DataType | None = None
    constraints: tuple[Constraint, ...] = ()
    default: Expression | None = None
    generated: GeneratedColumn | None = None
    identity: bool = False
    collation: str | None = None
    comment: str | None = None


class Assignment(ValueObject):
    """SET col = value, SET s.f = 1 (one path), SET (a, b) = (SELECT ...) (several columns)."""

    kind: Literal["assignment"] = "assignment"

    columns: tuple[tuple[str, ...], ...] = Field(min_length=1, description="Each target is a column path.")
    value: Expression


class PartitionValue(ValueObject):
    """INSERT ... PARTITION (dt = 'x', h): a static value, or None for a dynamic partition column (T03)."""

    kind: Literal["partition_value"] = "partition_value"

    column: str
    value: Expression | None = None


@closed_enum
class MergeMatch(str, Enum):
    matched = "matched"
    not_matched_by_target = "not_matched_by_target"   # WHEN NOT MATCHED [BY TARGET]
    not_matched_by_source = "not_matched_by_source"


@closed_enum
class MergeAction(str, Enum):
    update = "update"
    delete = "delete"
    insert = "insert"
    do_nothing = "do_nothing"


class MergeClause(ValueObject):
    """WHEN [NOT] MATCHED [BY SOURCE|TARGET] [AND cond] THEN action.
    ``all_columns`` is UPDATE SET * / INSERT * (S2-12)."""

    kind: Literal["merge_clause"] = "merge_clause"

    match: MergeMatch
    condition: Expression | None = None
    action: MergeAction
    assignments: tuple[Assignment, ...] = ()
    all_columns: bool = False
    insert_columns: tuple[str, ...] = ()
    insert_values: tuple[Expression, ...] = ()

    @model_validator(mode="after")
    def _legal(self) -> "MergeClause":
        if (self.action == MergeAction.insert) != (self.match == MergeMatch.not_matched_by_target) and \
                self.action != MergeAction.do_nothing:
            raise ValueError("INSERT is the action of, and only of, NOT MATCHED [BY TARGET]")
        if self.action == MergeAction.update and not (self.assignments or self.all_columns):
            raise ValueError("UPDATE needs assignments or SET *")
        if self.all_columns and (self.assignments or self.insert_values):
            raise ValueError("SET * / INSERT * lists nothing else")
        if self.action in (MergeAction.delete, MergeAction.do_nothing) and (self.assignments or self.insert_values):
            raise ValueError(f"{self.action.value} takes no assignments or values")
        return self


class ConflictClause(ValueObject):
    """ON CONFLICT [(cols) | ON CONSTRAINT c] [WHERE ...] DO NOTHING | DO UPDATE SET ... [WHERE ...];
    MySQL ON DUPLICATE KEY UPDATE has no target (S2-12)."""

    kind: Literal["conflict_clause"] = "conflict_clause"

    target_columns: tuple[Expression, ...] = ()
    constraint: str | None = None
    target_where: Expression | None = None
    action: Literal["do_nothing", "update"]
    assignments: tuple[Assignment, ...] = ()
    where: Expression | None = None

    @model_validator(mode="after")
    def _shape(self) -> "ConflictClause":
        if self.target_columns and self.constraint:
            raise ValueError("a conflict target is columns or a constraint, not both")
        if (self.action == "update") != bool(self.assignments):
            raise ValueError("assignments are required for, and only for, DO UPDATE")
        return self


class DirectoryTarget(ValueObject):
    """INSERT OVERWRITE [LOCAL] DIRECTORY 'path'."""

    kind: Literal["directory_target"] = "directory_target"

    path: str
    local: bool = False


class SelectStatement(ValueObject, HasUnmodeled):
    kind: Literal["select_statement"] = "select_statement"
    query: QueryExpression


class InsertStatement(ValueObject, HasUnmodeled):
    """INSERT [OVERWRITE] INTO t [PARTITION (...)] [BY NAME] [(cols)] query |
    DEFAULT VALUES [ON CONFLICT ...] [RETURNING ...]."""

    kind: Literal["insert"] = "insert"
    with_: WithClause | None = Field(default=None, alias="with")
    target: TableRef | None = None
    target_directory: DirectoryTarget | None = None
    columns: tuple[str, ...] = ()
    source: QueryExpression | None = Field(default=None, description="None means DEFAULT VALUES.")
    overwrite: bool = False
    by_name: bool = Field(default=False, description="INSERT INTO t BY NAME (DuckDB, Spark)")
    partition: tuple[PartitionValue, ...] = ()
    replace_where: Expression | None = Field(default=None, description="Databricks INSERT INTO t REPLACE WHERE cond")
    alternative: Literal["replace", "ignore", "abort", "fail", "rollback"] | None = Field(
        default=None, description="INSERT OR REPLACE / INSERT IGNORE / REPLACE INTO.")
    conflict: ConflictClause | None = None
    returning: tuple[SelectItem, ...] = ()

    @model_validator(mode="after")
    def _target(self) -> "InsertStatement":
        if (self.target is None) == (self.target_directory is None):
            raise ValueError("INSERT writes to exactly one of a table or a directory")
        if self.by_name and self.columns:
            raise ValueError("BY NAME lists no columns")
        return self


class UpdateStatement(ValueObject, HasUnmodeled):
    kind: Literal["update"] = "update"
    with_: WithClause | None = Field(default=None, alias="with")
    target: TableRef
    assignments: tuple[Assignment, ...] = Field(min_length=1)
    from_items: tuple[FromItem, ...] = ()
    where: Expression | None = None
    returning: tuple[SelectItem, ...] = ()


class DeleteStatement(ValueObject, HasUnmodeled):
    kind: Literal["delete"] = "delete"
    with_: WithClause | None = Field(default=None, alias="with")
    target: TableRef
    using: tuple[FromItem, ...] = ()
    where: Expression | None = None
    returning: tuple[SelectItem, ...] = ()


class MergeStatement(ValueObject, HasUnmodeled):
    """MERGE INTO target USING source ON ... WHEN ... [RETURNING | OUTPUT ...]."""

    kind: Literal["merge"] = "merge"
    with_: WithClause | None = Field(default=None, alias="with")
    target: TableRef
    source: FromItem
    on: Expression
    clauses: tuple[MergeClause, ...] = Field(min_length=1)
    returning: tuple[SelectItem, ...] = Field(default=(), description="PostgreSQL 17 RETURNING, T-SQL OUTPUT.")


CteBody = Annotated[
    Union[QueryBlock, SetOperation, ValuesQuery, ParenthesizedQuery, OpaqueQuery, InsertStatement,
          UpdateStatement, DeleteStatement, MergeStatement],
    Field(discriminator="kind"),
]


@closed_enum
class CreateKind(str, Enum):
    """What CREATE makes. Mirrors physical.RelationKind's engine-level words
    (table, view, materialized_view, dynamic_table, external_table); the
    layer-level words (mart_table, seed, snapshot...) are not DDL facts."""

    table = "table"
    view = "view"
    materialized_view = "materialized_view"
    dynamic_table = "dynamic_table"      # Snowflake DYNAMIC TABLE, Databricks/BigQuery equivalents
    external_table = "external_table"


class Property(ValueObject):
    """An engine option kept as text: WITH (format = 'parquet'), TBLPROPERTIES,
    OPTIONS(...). ``value`` holds the value only, never the name again (S3-16)."""

    kind: Literal["property"] = "property"

    name: str
    value: str | None = None


@closed_enum
class DdlRefreshMode(str, Enum):
    """Mirrors physical.RefreshMode."""

    full = "full"
    incremental = "incremental"
    auto = "auto"


class DdlRefresh(ValueObject):
    """The refresh clause of CREATE MATERIALIZED VIEW / DYNAMIC TABLE as
    written (S3-16). It mirrors physical.RefreshPolicy: ``analysis.ddl_refresh``
    converts it, so a relation built from this DDL carries one RefreshPolicy.

    ``target_lag``: Snowflake TARGET_LAG = '1 hour' (freshness: the engine keeps
    the result within this staleness). ``downstream``: TARGET_LAG = DOWNSTREAM.
    ``every``: Databricks/BigQuery SCHEDULE EVERY / refresh_interval_minutes.
    ``on_demand``: REFRESH ON DEMAND / auto_refresh = false."""

    kind: Literal["ddl_refresh"] = "ddl_refresh"
    target_lag: Duration | None = None
    downstream: bool = False
    every: Duration | None = None
    cron: str | None = None
    mode: DdlRefreshMode | None = None
    on_demand: bool = False

    @model_validator(mode="after")
    def _shape(self) -> "DdlRefresh":
        if self.downstream and self.target_lag is not None:
            raise ValueError("TARGET_LAG is a duration or DOWNSTREAM, not both")
        if not (self.target_lag or self.downstream or self.every or self.cron or self.mode or self.on_demand):
            raise ValueError("a refresh clause says something")
        return self


class CreateStatement(ValueObject, HasUnmodeled):
    """CREATE [OR REPLACE] [TEMPORARY|TRANSIENT] TABLE|VIEW|MATERIALIZED VIEW
    name [(cols, constraints)] [CLONE src] [AS query]."""

    kind: Literal["create"] = "create"
    object_kind: CreateKind
    target: TableRef
    replace: bool = False
    if_not_exists: bool = False
    temporary: bool = False
    transient: bool = Field(default=False, description="Snowflake TRANSIENT")
    columns: tuple[ColumnDefinition, ...] = ()
    constraints: tuple[Constraint, ...] = Field(default=(), description="Table-level constraints.")
    query: QueryExpression | None = None
    with_data: bool | None = Field(default=None, description="WITH [NO] DATA; None when not written (S3-14).")
    clone_of: TableRef | None = Field(default=None, description="Snowflake/Databricks/BigQuery CLONE: a lineage edge. "
                                      "Its time_travel is the clone point (AT/BEFORE, VERSION AS OF).")
    clone_depth: Literal["shallow", "deep"] | None = Field(default=None, description="Databricks SHALLOW / DEEP CLONE.")
    partition_by: tuple[Expression, ...] = Field(
        default=(), description="PARTITION BY / PARTITIONED BY as written; analysis.ddl_layout converts it to "
                                "physical.PartitionScheme (S3-16).")
    cluster_by: tuple[Expression, ...] = Field(default=(), description="CLUSTER BY keys; physical.Clustering.")
    refresh: DdlRefresh | None = None
    properties: tuple[Property, ...] = ()
    comment: str | None = None

    @model_validator(mode="after")
    def _shape(self) -> "CreateStatement":
        if self.object_kind in (CreateKind.view, CreateKind.materialized_view, CreateKind.dynamic_table) \
                and self.query is None:
            raise ValueError(f"a {self.object_kind.value} needs its query")
        if self.query is not None and self.clone_of is not None:
            raise ValueError("AS query and CLONE are alternatives")
        if self.clone_depth is not None and self.clone_of is None:
            raise ValueError("clone_depth needs clone_of")
        if self.with_data is not None and self.query is None:
            raise ValueError("WITH [NO] DATA needs AS query")
        if self.refresh is not None and self.object_kind not in (CreateKind.materialized_view,
                                                                  CreateKind.dynamic_table):
            raise ValueError("a refresh clause belongs to a materialized view or dynamic table")
        return self


class CopyStatement(ValueObject, HasUnmodeled):
    """COPY INTO / COPY ... FROM / LOAD DATA: the load (or unload) edge of
    lineage (S3-14). Exactly one source and one target; a location is a stage
    or a URI. ``options`` keep FILE_FORMAT, ON_ERROR, CREDENTIALS... as
    name/value text (Property)."""

    kind: Literal["copy"] = "copy"
    target_table: TableRef | None = None
    target_location: StageRef | None = Field(default=None, description="COPY INTO @stage (unload).")
    columns: tuple[str, ...] = ()
    source_table: TableRef | None = None
    source_location: StageRef | None = Field(default=None, description="FROM @stage/path or 's3://...'.")
    source_query: QueryExpression | None = None
    file_format: tuple[Property, ...] = Field(default=(), description="FILE_FORMAT = (TYPE = CSV ...) entries.")
    options: tuple[Property, ...] = ()

    @model_validator(mode="after")
    def _ends(self) -> "CopyStatement":
        if sum(x is not None for x in (self.target_table, self.target_location)) != 1:
            raise ValueError("COPY has exactly one target: a table or a location")
        if sum(x is not None for x in (self.source_table, self.source_location, self.source_query)) != 1:
            raise ValueError("COPY has exactly one source: a table, a location or a query")
        return self


class InsertTarget(ValueObject):
    """One INTO of a multi-table insert: INTO t [(cols)] [VALUES (...)]."""

    kind: Literal["insert_target"] = "insert_target"
    target: TableRef
    columns: tuple[str, ...] = ()
    values: tuple[Expression, ...] = ()


class InsertBranch(ValueObject):
    """WHEN cond THEN INTO ... | ELSE INTO ... | (unconditional) INTO ..."""

    kind: Literal["insert_branch"] = "insert_branch"
    condition: Expression | None = None
    is_else: bool = False
    targets: tuple[InsertTarget, ...] = Field(min_length=1)

    @model_validator(mode="after")
    def _else(self) -> "InsertBranch":
        if self.is_else and self.condition is not None:
            raise ValueError("ELSE has no condition")
        return self


class MultiInsertStatement(ValueObject, HasUnmodeled):
    """Snowflake/Oracle INSERT [OVERWRITE] ALL | FIRST ... SELECT: one source,
    several targets (S3-14). ``first``: only the first matching WHEN fires."""

    kind: Literal["multi_insert"] = "multi_insert"
    with_: WithClause | None = Field(default=None, alias="with")
    first: bool = False
    overwrite: bool = False
    branches: tuple[InsertBranch, ...] = Field(min_length=1)
    source: QueryExpression

    @model_validator(mode="after")
    def _shape(self) -> "MultiInsertStatement":
        conditional = [b.condition is not None or b.is_else for b in self.branches]
        if any(conditional) and not all(conditional):
            raise ValueError("a multi-table insert is all WHEN/ELSE branches or all unconditional INTOs")
        if self.first and not any(conditional):
            raise ValueError("INSERT FIRST needs WHEN branches")
        if sum(b.is_else for b in self.branches) > 1 or any(b.is_else for b in self.branches[:-1]):
            raise ValueError("at most one ELSE, and it comes last")
        return self


class OtherStatement(ValueObject):
    """An in-scope statement the mapper could not type, kept as text. It is a
    coverage GAP (counted by analysis.gaps), unlike OutOfScopeStatement."""

    kind: Literal["other_statement"] = "other_statement"
    text: str
    statement_type: str


@closed_enum
class OutOfScopeKind(str, Enum):
    """Statement families CAM declares out of scope, each with its reason
    (D-STMT, S3 critic §6). They are counted separately from gaps."""

    procedural = "procedural"          # scripting, PL/pgSQL, T-SQL batches, DECLARE/BEGIN/IF/LOOP, CREATE PROCEDURE
    access_control = "access_control"  # GRANT, REVOKE, CREATE/ALTER/DROP USER or ROLE
    session = "session"                # SET, USE, ALTER SESSION, SHOW, DESCRIBE, PRAGMA
    plan_tooling = "plan_tooling"      # EXPLAIN, ANALYZE, PREPARE/EXECUTE/DEALLOCATE, CACHE/UNCACHE
    transaction = "transaction"        # BEGIN, COMMIT, ROLLBACK, SAVEPOINT, LOCK
    administration = "administration"  # ALTER WAREHOUSE, KILL, VACUUM, OPTIMIZE, CREATE INDEX, DROP, TRUNCATE


OUT_OF_SCOPE_REASONS: dict[OutOfScopeKind, str] = {
    OutOfScopeKind.procedural: "control flow, not relational meaning; inner static statements may be parsed separately",
    OutOfScopeKind.access_control: "governance is modeled in governance.py from catalog metadata, not from DDL text",
    OutOfScopeKind.session: "session state, no query meaning",
    OutOfScopeKind.plan_tooling: "plan and statement tooling, no query meaning; a PREPAREd body can be parsed alone",
    OutOfScopeKind.transaction: "transaction control, no query meaning",
    OutOfScopeKind.administration: "engine administration and maintenance; storage layout lives in physical.py, and a refresh run is an operation on an engineering.DerivedArtifact (its schedule/lag is DdlRefresh)",
}


class OutOfScopeStatement(ValueObject):
    """A statement of a family CAM declares out of scope (S3-14), kept as
    text with its kind and reason. NOT a coverage gap."""

    kind: Literal["out_of_scope_statement"] = "out_of_scope_statement"
    category: OutOfScopeKind
    reason: str
    statement_type: str = Field(description="The statement's keyword(s) as written: GRANT, EXPLAIN, SET ...")
    text: str


class SourceSpan(ValueObject):
    """A [start, end) character range of the SQL text. Comments are not
    modeled; their spans are kept so tools can recover them (S3 §6)."""

    kind: Literal["source_span"] = "source_span"
    start: int = Field(ge=0)
    end: int = Field(ge=0)

    @model_validator(mode="after")
    def _order(self) -> "SourceSpan":
        if self.end < self.start:
            raise ValueError("end before start")
        return self


Statement = Annotated[
    Union[SelectStatement, InsertStatement, MultiInsertStatement, UpdateStatement, DeleteStatement, MergeStatement,
          CreateStatement, CopyStatement, OtherStatement, OutOfScopeStatement],
    Field(discriminator="kind"),
]


class Query(NamedElement, Stewarded):
    """A saved, named piece of SQL: one or more statements plus the text.

    AI fill-in guidance: keep ``sql`` verbatim; ``statements`` is the parsed tree."""

    kind: Literal["query"] = "query"
    cam_roles: ClassVar[frozenset[str]] = frozenset({"LineageProcess"})
    dialect: str | None = Field(default=None, description="Dialect name; TYPES' engines registry will make this a reference.")
    sql: str | None = None
    statements: tuple[Statement, ...] = Field(default=(), description="Parsed tree; empty when only the text is known.")
    comments: tuple[SourceSpan, ...] = Field(default=(), description="Where comments stand in ``sql`` (not modeled).")
    source_text: tuple[ExpressionText, ...] = ()

    @model_validator(mode="after")
    def _something(self) -> "Query":
        if not self.statements and not self.sql:
            raise ValueError("a query has its sql text, its parsed statements, or both")
        return self


def _rebuild() -> None:
    ns: dict[str, Any] = dict(globals())
    for obj in list(ns.values()):
        if isinstance(obj, type) and issubclass(obj, BaseModel) and obj.__module__ == __name__:
            obj.model_rebuild(_types_namespace=ns)


_rebuild()
