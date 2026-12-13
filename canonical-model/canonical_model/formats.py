"""Formats: how a typed value is written as text (or as a number), and back.

Verdict on the lead's view (decision D-FMT-01): **a format is a representation
of a value, not a kind of value**, so formats are not subtypes. "2024-03-05"
and "05/03/2024" are the same date; a column of dates does not become a
different type because a CSV wrote it differently, and the same column may be
parsed with one pattern and displayed with another. So a format composes onto
a *type use* (``TypeUse``: column, field, measure) as two interchangeable
pieces: a parse format (text -> value) and a display format (value -> text).
The engine-neutral pattern is a sequence of tokens (``Year4``,
``Literal('-')``, ``Month2`` ...); each engine's syntax is a separate table that
spells those tokens its own way, so adding an engine means adding a table, not
changing the pattern.

Engine syntaxes are data in ``data/format_syntaxes.yaml``; the token
vocabulary with examples and fallbacks is ``data/format_tokens.yaml``.
``translate()`` converts a pattern between syntaxes and reports every loss.
"""
from __future__ import annotations

import re
from enum import Enum
from functools import lru_cache
from pathlib import Path
from typing import Annotated, Any, ClassVar, Iterable, Literal, Union

import yaml
from pydantic import BeforeValidator, Field, field_validator, model_validator

from .core import FrozenDict, ModelElement, closed_enum
from .types import (
    DATA_DIR, BinaryType, DataType, DecimalType, FloatType, IntegerType, SimpleType, StringType, TimestampType,
    TimeType, TimeZoneSemantics, TypeBase, UnitOfMeasure,
)

try:
    from .core import ValueObject as _Value
except ImportError:  # pragma: no cover
    _Value = ModelElement  # type: ignore[misc,assignment]


# ---------------------------------------------------------------------------
# Token vocabulary


@closed_enum
class TokenId(str, Enum):
    """Canonical temporal format tokens. Each is one field of a date or time as
    it appears in text. Width and padding are part of the token (Month2 is
    zero-padded '03', Month is '3') because engines spell them differently.
    Fractional seconds carry a digit count instead (``fraction`` + digits).
    Closed: data/format_tokens.yaml must describe every member, so a new token
    is a code change plus a catalog entry (and a spelling per syntax)."""

    literal = "literal"
    # year and era
    year4 = "year4"
    year2 = "year2"
    iso_year4 = "iso_year4"
    iso_year2 = "iso_year2"
    century = "century"
    era = "era"
    # quarter, month, week
    quarter = "quarter"
    month2 = "month2"
    month = "month"
    month_name_short = "month_name_short"
    month_name_full = "month_name_full"
    month_name_full_padded = "month_name_full_padded"
    month_roman = "month_roman"
    iso_week2 = "iso_week2"
    iso_week = "iso_week"
    week_sunday2 = "week_sunday2"
    week_monday2 = "week_monday2"
    week_of_year_jan1 = "week_of_year_jan1"
    week_of_month = "week_of_month"
    # day
    day2 = "day2"
    day = "day"
    day_space = "day_space"
    day_ordinal = "day_ordinal"
    ordinal_suffix = "ordinal_suffix"
    day_of_year3 = "day_of_year3"
    day_of_year = "day_of_year"
    weekday_iso = "weekday_iso"
    weekday_sun0 = "weekday_sun0"
    weekday_sun1 = "weekday_sun1"
    weekday_name_short = "weekday_name_short"
    weekday_name_full = "weekday_name_full"
    weekday_name_full_padded = "weekday_name_full_padded"
    julian_day = "julian_day"
    # time
    hour24_2 = "hour24_2"
    hour24 = "hour24"
    hour24_space = "hour24_space"
    hour12_2 = "hour12_2"
    hour12 = "hour12"
    hour12_space = "hour12_space"
    minute2 = "minute2"
    minute = "minute"
    second2 = "second2"
    second = "second"
    fraction = "fraction"
    ampm = "ampm"
    seconds_of_day = "seconds_of_day"
    # zone
    tz_offset_colon = "tz_offset_colon"
    tz_offset_compact = "tz_offset_compact"
    tz_offset_hours = "tz_offset_hours"
    tz_offset_z_colon = "tz_offset_z_colon"
    tz_offset_z_compact = "tz_offset_z_compact"
    tz_offset_minimal = "tz_offset_minimal"
    tz_hours = "tz_hours"
    tz_minutes = "tz_minutes"
    tz_name = "tz_name"
    tz_abbrev = "tz_abbrev"
    # epoch and fiscal
    epoch_seconds = "epoch_seconds"
    fiscal_year4 = "fiscal_year4"
    fiscal_quarter = "fiscal_quarter"
    fiscal_period2 = "fiscal_period2"


CASED_TOKENS = frozenset({
    TokenId.month_name_short, TokenId.month_name_full, TokenId.month_name_full_padded, TokenId.month_roman,
    TokenId.weekday_name_short, TokenId.weekday_name_full, TokenId.weekday_name_full_padded, TokenId.ampm, TokenId.era,
    TokenId.ordinal_suffix,
})
DEFAULT_CASE = {TokenId.ampm: "upper", TokenId.month_roman: "upper", TokenId.era: "upper", TokenId.ordinal_suffix: "upper"}
NAME_TOKENS = frozenset({
    TokenId.month_name_short, TokenId.month_name_full, TokenId.month_name_full_padded,
    TokenId.weekday_name_short, TokenId.weekday_name_full, TokenId.weekday_name_full_padded,
    TokenId.day_ordinal, TokenId.ordinal_suffix,
})
"""Tokens written as words of a language (month and day names, English
ordinal suffixes); their language is the pattern's ``locale``."""
LetterCase = Literal["title", "upper", "lower"]

TIME_TOKENS = frozenset({TokenId.hour24_2, TokenId.hour24, TokenId.hour24_space, TokenId.hour12_2, TokenId.hour12,
                         TokenId.hour12_space, TokenId.minute2, TokenId.minute, TokenId.second2, TokenId.second,
                         TokenId.fraction, TokenId.ampm, TokenId.seconds_of_day})
ZONE_TOKENS = frozenset({TokenId.tz_offset_colon, TokenId.tz_offset_compact, TokenId.tz_offset_hours,
                         TokenId.tz_offset_z_colon, TokenId.tz_offset_z_compact, TokenId.tz_offset_minimal,
                         TokenId.tz_hours, TokenId.tz_minutes, TokenId.tz_name, TokenId.tz_abbrev})
DATE_TOKENS = frozenset(set(TokenId) - TIME_TOKENS - ZONE_TOKENS - {TokenId.literal, TokenId.epoch_seconds})


class FormatToken(_Value):
    """One element of a temporal pattern: a field token, or literal text.

    AI fill-in guidance: use ``literal`` with ``text`` for separators;
    ``fraction`` with ``digits`` (1-9); ``letter_case`` only for names and AM/PM
    when the case matters (JAN vs Jan)."""

    kind: Literal["format_token"] = "format_token"
    token: TokenId
    digits: int | None = Field(default=None, ge=1, le=9)
    text: str | None = None
    letter_case: LetterCase | None = None

    @model_validator(mode="after")
    def _check(self) -> "FormatToken":
        if (self.token == TokenId.literal) != (self.text is not None):
            raise ValueError("text is required for literal tokens and only for them")
        if (self.token == TokenId.fraction) != (self.digits is not None):
            raise ValueError("digits is required for fraction tokens and only for them")
        if self.letter_case is not None and self.token not in CASED_TOKENS:
            raise ValueError(f"{self.token.value} has no letter case")
        return self

    @property
    def base_key(self) -> str:
        return f"fraction{self.digits}" if self.token == TokenId.fraction else self.token.value

    @property
    def case(self) -> LetterCase:
        return self.letter_case or DEFAULT_CASE.get(self.token, "title")  # type: ignore[return-value]

    @property
    def key(self) -> str:
        """Lookup key in syntax tables: ``fraction3``, ``month_name_short@upper``."""
        if self.token in CASED_TOKENS and self.case != DEFAULT_CASE.get(self.token, "title"):
            return f"{self.base_key}@{self.case}"
        return self.base_key

    def canonical(self) -> str:
        if self.token == TokenId.literal:
            return (self.text or "").replace("{", "{{").replace("}", "}}")
        inner = self.token.value + (f":{self.digits}" if self.digits else "")
        if self.letter_case and self.key != self.base_key:
            inner += f":{self.case}"
        return "{" + inner + "}"


def token_from_key(key: str) -> FormatToken:
    base, _, case = key.partition("@")
    m = re.fullmatch(r"fraction(\d)", base)
    if m:
        return FormatToken(token=TokenId.fraction, digits=int(m.group(1)))
    tok = TokenId(base)
    return FormatToken(token=tok, letter_case=case or None)  # type: ignore[arg-type]


def lit(text: str) -> FormatToken:
    return FormatToken(token=TokenId.literal, text=text)


def _parse_canonical_pattern(text: str) -> tuple[FormatToken, ...]:
    out: list[FormatToken] = []
    buf = ""
    i = 0
    while i < len(text):
        c = text[i]
        if c == "{" and text.startswith("{{", i):
            buf += "{"; i += 2; continue
        if c == "}" and text.startswith("}}", i):
            buf += "}"; i += 2; continue
        if c == "{":
            j = text.index("}", i)
            if buf:
                out.append(lit(buf)); buf = ""
            parts = text[i + 1:j].split(":")
            tok = TokenId(parts[0])
            digits = case = None
            for p in parts[1:]:
                if p.isdigit():
                    digits = int(p)
                else:
                    case = p
            out.append(FormatToken(token=tok, digits=digits, letter_case=case))  # type: ignore[arg-type]
            i = j + 1
            continue
        buf += c
        i += 1
    if buf:
        out.append(lit(buf))
    return _merge_literals(out)


def _merge_literals(tokens: Iterable[FormatToken]) -> tuple[FormatToken, ...]:
    out: list[FormatToken] = []
    for t in tokens:
        if t.token == TokenId.literal and out and out[-1].token == TokenId.literal:
            out[-1] = lit((out[-1].text or "") + (t.text or ""))
        else:
            out.append(t)
    return tuple(out)


def _pattern_from_text(value: Any) -> Any:
    return _pattern_input(value)


def _pattern_input(value: Any) -> Any:
    """Accept canonical text, a dict with ``text`` (plus locale or fiscal start
    month), or tokens; and make the language of names explicit: a pattern with
    month or day names and no locale is English (``en``), written out."""
    if isinstance(value, str):
        value = {"kind": "temporal_pattern", "tokens": _parse_canonical_pattern(value)}
    elif isinstance(value, dict) and "text" in value and "tokens" not in value:
        text = value["text"]
        value = {k: v for k, v in value.items() if k != "text"}
        value["tokens"] = _parse_canonical_pattern(text)
    if isinstance(value, dict) and value.get("locale") is None:
        toks = value.get("tokens") or ()
        names = False
        for t in toks:
            tid = t.token if isinstance(t, FormatToken) else (t.get("token") if isinstance(t, dict) else None)
            if tid is not None and TokenId(tid) in NAME_TOKENS:
                names = True
                break
        if names:
            value = {**value, "locale": "en"}
    return value


class TemporalPattern(_Value):
    """A dialect-neutral date/time pattern: a sequence of tokens. The canonical
    text writes tokens in braces: ``{year4}-{month2}-{day2}T{hour24_2}:{minute2}``.
    A fraction of a second takes its digit count after a colon
    (``{second2}.{fraction:3}`` for milliseconds); a name's letter case too
    (``{month_name_short:upper}`` for MAR).

    The language of month and day names is part of the pattern (``locale``):
    a pattern with names and no locale is English and says so (``en``).
    Rendering for an engine reports a loss when the engine cannot write that
    language, and lists the session setting or call argument it needs
    (``Translation.requirements``, ``format_call``).

    AI fill-in guidance: write the canonical text, or ``{text: ..., locale:
    de-DE}`` when names are German, or translate an engine pattern with
    ``TemporalPattern.from_syntax(text, syntax)``; set
    ``fiscal_year_start_month`` when fiscal tokens appear."""

    kind: Literal["temporal_pattern"] = "temporal_pattern"
    tokens: tuple[FormatToken, ...] = Field(min_length=1)
    locale: str | None = Field(default=None, description="BCP 47 locale for names, e.g. 'en', 'de-DE', 'id-ID'.")
    fiscal_year_start_month: int | None = Field(default=None, ge=1, le=12)

    @model_validator(mode="before")
    @classmethod
    def _text(cls, value: Any) -> Any:
        return _pattern_input(value)

    @model_validator(mode="after")
    def _check(self) -> "TemporalPattern":
        fiscal = {TokenId.fiscal_year4, TokenId.fiscal_quarter, TokenId.fiscal_period2}
        if any(t.token in fiscal for t in self.tokens) and self.fiscal_year_start_month is None:
            raise ValueError("fiscal tokens need fiscal_year_start_month")
        return self

    def canonical(self) -> str:
        return "".join(t.canonical() for t in self.tokens)

    @property
    def has_date(self) -> bool:
        return any(t.token in DATE_TOKENS or t.token == TokenId.epoch_seconds for t in self.tokens)

    @property
    def has_time(self) -> bool:
        return any(t.token in TIME_TOKENS or t.token == TokenId.epoch_seconds for t in self.tokens)

    @property
    def has_zone(self) -> bool:
        return any(t.token in ZONE_TOKENS or t.token == TokenId.epoch_seconds for t in self.tokens)

    @classmethod
    def from_syntax(cls, text: str, syntax: str) -> "TemporalPattern":
        return format_syntaxes().parse(text, syntax)

    def render(self, syntax: str, strict: bool = False) -> "Translation":
        return format_syntaxes().render(self, syntax, strict=strict)


class EpochFormat(_Value):
    """A timestamp written as a number counted from an epoch: Unix seconds,
    milliseconds, microseconds or nanoseconds; Excel serial days; Julian days;
    .NET ticks; Windows FILETIME.

    AI fill-in guidance: pick the unit from the magnitude (10 digits seconds,
    13 milliseconds, 16 microseconds, 19 nanoseconds for current dates)."""

    kind: Literal["epoch_format"] = "epoch_format"
    unit: Literal["days", "seconds", "milliseconds", "microseconds", "nanoseconds", "ticks_100ns"] = "seconds"
    epoch: Literal["unix", "excel_1900", "excel_1904", "julian", "dotnet", "windows_filetime"] = "unix"
    fractional: bool = Field(default=False, description="The number may carry a fraction (Excel times, 1.5 seconds).")

    @model_validator(mode="after")
    def _check(self) -> "EpochFormat":
        expected = {"excel_1900": "days", "excel_1904": "days", "julian": "days", "dotnet": "ticks_100ns",
                    "windows_filetime": "ticks_100ns"}
        if self.epoch in expected and self.unit != expected[self.epoch]:
            raise ValueError(f"{self.epoch} counts {expected[self.epoch]}")
        return self

    EPOCH_DATES: ClassVar[dict[str, str]] = {
        "unix": "1970-01-01T00:00:00Z", "excel_1900": "1899-12-30", "excel_1904": "1904-01-01",
        "julian": "-4713-11-24T12:00:00Z (proleptic Gregorian)", "dotnet": "0001-01-01T00:00:00",
        "windows_filetime": "1601-01-01T00:00:00Z",
    }


class CurrencyDisplay(_Value):
    """How a currency appears in a number format."""

    kind: Literal["currency_display"] = "currency_display"
    symbol: str | None = Field(default=None, description="e.g. $, €, Rp")
    code: str | None = Field(default=None, pattern=r"^[A-Z]{3}$")
    position: Literal["prefix", "suffix"] = "prefix"
    space: bool = False


class NumericFormat(_Value):
    """How a number is written: separators, grouping (3 or Indian 3;2), digits,
    sign style, currency, percent and scientific notation.

    AI fill-in guidance: describe what the text looks like: '1.234,50 €' is
    decimal_separator ',' group_separator '.', fraction_digits 2, currency suffix
    '€' with a space. Use ``locale`` when separators come from a locale."""

    kind: Literal["numeric_format"] = "numeric_format"
    style: Literal["decimal", "percent", "scientific", "currency"] = "decimal"
    decimal_separator: str = "."
    group_separator: str = ","
    grouping: tuple[int, ...] = Field(default=(), description="() none, (3,) thousands, (3, 2) Indian lakh/crore.")
    min_integer_digits: int = Field(default=1, ge=0)
    max_integer_digits: int = Field(default=15, ge=1, description="Width of fixed masks (Oracle-style '9' count).")
    fraction_digits: int = Field(default=0, ge=0, le=38)
    trim_trailing_zeros: bool = False
    negative: Literal["minus", "parentheses", "trailing_minus", "angle_brackets"] = "minus"
    plus_sign: bool = False
    currency: CurrencyDisplay | None = None
    exponent_digits: int | None = Field(default=None, ge=1, le=4)
    locale: str | None = None

    @model_validator(mode="after")
    def _check(self) -> "NumericFormat":
        if self.style == "currency" and self.currency is None:
            raise ValueError("currency style needs a currency display")
        if self.style == "scientific" and self.exponent_digits is None:
            object.__setattr__(self, "exponent_digits", 2)
        if self.decimal_separator == self.group_separator and self.grouping:
            raise ValueError("decimal and group separators must differ")
        return self


class BooleanFormat(_Value):
    """How TRUE and FALSE are written in text, plus extra spellings accepted
    when parsing.

    AI fill-in guidance: true_text/false_text are what is written; list other
    accepted spellings (Y/N, 1/0) under accept_true/accept_false."""

    kind: Literal["boolean_format"] = "boolean_format"
    true_text: str = "true"
    false_text: str = "false"
    accept_true: tuple[str, ...] = ()
    accept_false: tuple[str, ...] = ()
    case_sensitive: bool = False

    @model_validator(mode="after")
    def _check(self) -> "BooleanFormat":
        t = {self.true_text, *self.accept_true}
        f = {self.false_text, *self.accept_false}
        if not self.case_sensitive:
            t = {x.lower() for x in t}
            f = {x.lower() for x in f}
        if t & f:
            raise ValueError("a text cannot mean both true and false")
        return self

    def all_true(self) -> set[str]:
        return {x if self.case_sensitive else x.lower() for x in (self.true_text, *self.accept_true)}

    def all_false(self) -> set[str]:
        return {x if self.case_sensitive else x.lower() for x in (self.false_text, *self.accept_false)}


BOOLEAN_PRESETS = {
    "true_false": BooleanFormat(),
    "t_f": BooleanFormat(true_text="t", false_text="f"),
    "one_zero": BooleanFormat(true_text="1", false_text="0"),
    "yes_no": BooleanFormat(true_text="yes", false_text="no"),
    "y_n": BooleanFormat(true_text="Y", false_text="N"),
    "on_off": BooleanFormat(true_text="on", false_text="off"),
}


class BinaryFormat(_Value):
    """How bytes are written as text (hex, base64 ...)."""

    kind: Literal["binary_format"] = "binary_format"
    encoding: Literal["hex", "base64", "base64url", "utf8", "escape"] = "hex"
    uppercase: bool = Field(default=False, description="Hex digits in upper case.")
    prefix: str | None = Field(default=None, description="e.g. '0x' or '\\x'.")


class TextEncoding(str, Enum):
    """Character encodings for bytes that hold text (source files, BINARY ->
    string). Canonical strings are Unicode; the encoding says how to decode."""

    utf8 = "utf8"
    utf8_bom = "utf8_bom"
    utf16le = "utf16le"
    utf16be = "utf16be"
    utf32 = "utf32"
    latin1 = "latin1"
    cp1252 = "cp1252"
    ascii = "ascii"
    ebcdic_cp037 = "ebcdic_cp037"
    gb18030 = "gb18030"
    shift_jis = "shift_jis"


Format = Annotated[Union[TemporalPattern, EpochFormat, NumericFormat, BooleanFormat, BinaryFormat],
                   Field(discriminator="kind")]


class NativeFormatText(_Value):
    """A format exactly as an engine or file spec wrote it, kept for round trips
    (like ExpressionText for expressions)."""

    kind: Literal["native_format_text"] = "native_format_text"
    syntax: str = Field(description="Format syntax id from data/format_syntaxes.yaml, e.g. snowflake, spark, dotnet.")
    text: str
    role: Literal["parse", "display"] = "parse"


class FormatBinding(_Value):
    """The formats attached to one use of a type: how text is parsed into the
    value (``parse``) and how the value is shown (``display``), which strings
    mean NULL, and the text encoding. Parse and display are separate because a
    source often stores 'MM/DD/YYYY' while reports show ISO dates.

    AI fill-in guidance: fill parse from the source system (file spec, staging
    SQL); fill display from the BI layer; keep the original spellings in
    ``native``."""

    kind: Literal["format_binding"] = "format_binding"
    parse: Format | None = None
    display: Format | None = None
    null_markers: tuple[str, ...] = Field(default=(), description="Texts read as NULL, e.g. '', 'NULL', 'N/A', '\\N'.")
    encoding: TextEncoding | None = None
    native: tuple[NativeFormatText, ...] = ()


def _formats_fit(fmt: Any, dt: TypeBase) -> str | None:
    """Explain why a format does not fit a type, or None when it fits."""
    if fmt is None:
        return None
    temporal = isinstance(dt, (TimestampType, TimeType)) or (isinstance(dt, SimpleType) and dt.name == "date")
    if isinstance(fmt, TemporalPattern):
        if not temporal:
            return f"a date/time pattern does not fit {dt.render()}"
        if isinstance(dt, SimpleType) and fmt.has_time and not fmt.has_date:
            return "a time-only pattern cannot produce a date"
        if isinstance(dt, TimeType) and fmt.has_date and not fmt.has_time:
            return "a date-only pattern cannot produce a time"
        return None
    if isinstance(fmt, EpochFormat):
        return None if temporal else f"an epoch format does not fit {dt.render()}"
    if isinstance(fmt, NumericFormat):
        return None if isinstance(dt, (IntegerType, DecimalType, FloatType)) else f"a number format does not fit {dt.render()}"
    if isinstance(fmt, BooleanFormat):
        return None if isinstance(dt, SimpleType) and dt.name == "boolean" else f"a boolean format does not fit {dt.render()}"
    if isinstance(fmt, BinaryFormat):
        return None if isinstance(dt, (BinaryType, SimpleType)) and (not isinstance(dt, SimpleType) or dt.name == "uuid") else f"a binary format does not fit {dt.render()}"
    return None


class TypeUse(_Value):
    """A type as used by one column, field, parameter or measure: the value type
    plus what belongs to the use and not to the type: nullability, formats and
    unit of measure (Decorator by composition). Two columns can share a
    DataType and differ in all three.

    AI fill-in guidance: data_type first; nullable from NOT NULL; formats only
    when a text representation is known; unit for quantities and money."""

    kind: Literal["type_use"] = "type_use"
    data_type: DataType
    nullable: bool = True
    formats: FormatBinding | None = None
    unit: UnitOfMeasure | None = None

    @model_validator(mode="after")
    def _check(self) -> "TypeUse":
        if self.formats:
            for fmt in (self.formats.parse, self.formats.display):
                problem = _formats_fit(fmt, self.data_type)
                if problem:
                    raise ValueError(problem)
        if self.unit is not None and not isinstance(self.data_type, (IntegerType, DecimalType, FloatType)):
            raise ValueError("a unit of measure applies to numeric types only")
        return self

    def warnings(self) -> list[str]:
        """Advice that does not make the use invalid."""
        out = []
        dt = self.data_type
        if self.formats and isinstance(self.formats.parse, TemporalPattern) and isinstance(dt, TimestampType):
            if dt.time_zone != TimeZoneSemantics.wall_clock and not self.formats.parse.has_zone:
                out.append("parse pattern has no zone; values are read in the session time zone")
            if dt.time_zone == TimeZoneSemantics.wall_clock and self.formats.parse.has_zone:
                out.append("parse pattern has a zone but the type keeps none; the offset is dropped")
        if self.unit is not None and isinstance(dt, FloatType):
            out.append("money or measured quantities in binary floats round; prefer decimal")
        return out


# ---------------------------------------------------------------------------
# Token catalog and syntax registry (data)


class TokenSpec(_Value):
    """Catalog entry for a token: what it means, an example, fallbacks."""

    kind: Literal["format_token_spec"] = "format_token_spec"
    key: str
    category: Literal["literal", "year", "quarter", "month", "week", "day", "time", "fraction", "zone", "epoch", "fiscal"]
    description: str
    example: str | None = Field(default=None, description="Output for 2024-03-05 14:07:09.123456789 +05:30 (Asia/Kolkata).")
    fallbacks: tuple[str, ...] = Field(default=(), description="Close substitutes, tried in order, when a syntax lacks this token.")
    unpadded: str | None = Field(default=None, description="Token key of the unpadded form (Oracle/Postgres FM).")


class StyleCode(_Value):
    """A numbered style of an engine that formats dates by code instead of by
    pattern (SQL Server CONVERT style 23 is yyyy-mm-dd), with the pattern the
    code stands for."""

    kind: Literal["format_style_code"] = "format_style_code"
    code: str
    pattern: TemporalPattern
    note: str | None = None


class EngineFormatUse(_Value):
    """How one engine uses a syntax: which roles and the call templates."""

    kind: Literal["engine_format_use"] = "engine_format_use"
    engine: str
    roles: tuple[Literal["format", "parse"], ...] = ("format", "parse")
    default: bool = True
    format_call: str | None = Field(default=None, description="Template with {value} and {pattern}.")
    parse_timestamp_call: str | None = None
    parse_date_call: str | None = None


class ApproximateSpelling(_Value):
    """A spelling that only roughly matches canonical tokens, so using it is
    always reported as an approximate loss. ``direction`` says whether it is
    used when reading engine text (parse), when writing it (render) or both.
    Examples: Oracle ``RR`` (two-digit year whose century Oracle picks with
    its own window) reads as ``{year2}``; BigQuery ``%E*S`` (seconds with as
    many fraction digits as needed) reads as ``{second2}.{fraction:9}``."""

    kind: Literal["approximate_spelling"] = "approximate_spelling"
    canonical: str
    spelling: str
    direction: Literal["parse", "render", "both"] = "both"
    reason: str


class FormatSyntax(_Value):
    """One engine pattern language: how each token is spelled, how literals are
    quoted, and which engines use it.

    AI fill-in guidance: add a syntax by listing spellings for every token the
    engine documents (first spelling is the one rendered, others parse only),
    quoting rules, and the doc URL. Tokens without a spelling are reported as
    losses automatically."""

    kind: Literal["format_syntax"] = "format_syntax"
    id: str
    title: str
    style: Literal["picture", "percent", "style_codes"]
    doc: str
    engines: tuple[EngineFormatUse, ...] = ()
    case_insensitive: bool = False
    case_carries_letter_case: bool = Field(default=False, description="MON -> JAN, Mon -> Jan (Oracle, Postgres).")
    literal_quote: str | None = None
    escape_char: str | None = None
    passthrough: str = Field(default="", description="Characters allowed unquoted as literals (picture style).")
    passthrough_non_letters: bool = False
    fill_mode: Literal["none", "prefix", "toggle"] = "none"
    fill_mode_marker: str = "FM"
    single_char_prefix: str | None = Field(default=None, description=".NET: a one-letter custom pattern needs a '%' prefix.")
    unknown_letters: Literal["error", "literal"] = Field(default="error", description="Unquoted letters that are not elements: rejected (Oracle) or copied (Postgres).")
    locale_names: bool = Field(default=False, description="Can render month/day names in another language (derived from locale_mode).")
    locale_mode: Literal["none", "prefix", "argument", "session"] = Field(
        default="none", description="How names get a language: none (English only), prefix (Postgres TM before the "
        "element, language from lc_time), argument (Oracle NLS_DATE_LANGUAGE, SQL Server culture), session (MySQL lc_time_names).")
    locale_prefix: str | None = Field(default=None, description="Element prefix that switches names to the session language (TM).")
    locale_setting: str | None = Field(default=None, description="Session setting holding the language (lc_time, lc_time_names).")
    locale_argument: str | None = Field(default=None, description="Call argument template, with {language} or {culture}.")
    approximations: tuple[ApproximateSpelling, ...] = Field(default=(), description="Spellings that match only roughly; always reported.")
    spellings: FrozenDict[str, str | tuple[str, ...]] = Field(default_factory=FrozenDict)
    compounds: tuple[tuple[str, str], ...] = Field(default=(), description="(canonical token sequence, spelling) pairs, used both ways.")
    composites: tuple[tuple[str, str], ...] = Field(default=(), description="Parse-only shorthands such as %F or %T.")
    styles: tuple[StyleCode, ...] = ()
    notes: tuple[str, ...] = ()

    def spelling_table(self) -> dict[str, list[str]]:
        table = {k: ([v] if isinstance(v, str) else list(v)) for k, v in self.spellings.items()}
        if self.case_carries_letter_case:
            for tok in CASED_TOKENS:
                if tok.value in table:
                    for case in ("upper", "lower", "title"):
                        key = f"{tok.value}@{case}"
                        if key not in table and case != DEFAULT_CASE.get(tok, "title"):
                            table[key] = [_apply_case(s, case, self.fill_mode_marker) for s in table[tok.value]]
        return table


def _apply_case(spelling: str, case: str, marker: str) -> str:
    prefix = ""
    if marker and spelling.upper().startswith(marker):
        prefix, spelling = spelling[:len(marker)], spelling[len(marker):]
    if case == "upper":
        return prefix + spelling.upper()
    if case == "lower":
        return prefix + spelling.lower()
    return prefix + spelling[:1].upper() + spelling[1:].lower()


def _detect_case(spelling: str, marker: str) -> LetterCase:
    s = spelling[len(marker):] if marker and spelling.upper().startswith(marker) else spelling
    letters = "".join(c for c in s if c.isalpha())
    if letters.isupper():
        return "upper"
    if letters.islower():
        return "lower"
    return "title"


class FormatLoss(_Value):
    """One thing a translation could not carry over exactly."""

    kind: Literal["format_loss"] = "format_loss"
    token: str
    severity: Literal["approximate", "unsupported", "unparsed"]
    reason: str
    replacement: str | None = None


class Translation(_Value):
    """Result of rendering or translating a pattern, with every loss listed,
    and what the engine needs besides the pattern text: ``requirements`` are
    session settings to make first (``SET lc_time_names = 'de_DE'``);
    ``locale_argument`` is the extra call argument ``format_call`` adds
    (``'NLS_DATE_LANGUAGE = GERMAN'``)."""

    kind: Literal["format_translation"] = "format_translation"
    text: str
    target: str
    losses: tuple[FormatLoss, ...] = ()
    requirements: tuple[str, ...] = ()
    locale_argument: str | None = None

    @property
    def exact(self) -> bool:
        return not self.losses


class FormatTranslationError(ValueError):
    """A format cannot be written for the target engine without losing
    something; ``losses`` lists what (raised only when strict=True)."""

    def __init__(self, message: str, losses: tuple[FormatLoss, ...] = ()):
        super().__init__(message)
        self.losses = losses


class FormatSyntaxRegistry:
    """Registry of token specs, syntaxes and presets loaded from data files.
    Parses engine pattern text into canonical patterns and renders them back."""

    def __init__(self, tokens: Iterable[TokenSpec], syntaxes: Iterable[FormatSyntax], presets: dict[str, TemporalPattern]):
        self.tokens = {t.key: t for t in tokens}
        self.syntaxes: dict[str, FormatSyntax] = {}
        for s in syntaxes:
            if s.id in self.syntaxes:
                raise ValueError(f"duplicate syntax {s.id}")
            self.syntaxes[s.id] = s
        self.presets = presets
        self._tables = {sid: s.spelling_table() for sid, s in self.syntaxes.items()}
        self._validate()

    # -- validation -----------------------------------------------------
    def _validate(self) -> None:
        expected = {t.value for t in TokenId if t not in (TokenId.literal, TokenId.fraction)} | {f"fraction{i}" for i in range(1, 10)}
        missing = expected - set(self.tokens)
        if missing:
            raise ValueError(f"format_tokens.yaml lacks {sorted(missing)}")
        for key, spec in self.tokens.items():
            for fb in spec.fallbacks + ((spec.unpadded,) if spec.unpadded else ()):
                base = fb.split("@")[0]
                if base not in self.tokens:
                    raise ValueError(f"token {key}: unknown fallback {fb}")
        for sid, table in self._tables.items():
            for key in table:
                token_from_key(key)  # raises on unknown keys
            seen: dict[str, str] = {}
            syn = self.syntaxes[sid]
            for key, spells in table.items():
                for sp in spells:
                    norm = sp.upper() if syn.case_insensitive else sp
                    if norm in seen and seen[norm] != key and not syn.case_carries_letter_case:
                        raise ValueError(f"syntax {sid}: spelling {sp!r} used by {seen[norm]} and {key}")
                    seen.setdefault(norm, key)

    # -- lookup ---------------------------------------------------------
    def get(self, syntax_or_engine: str, role: str = "format") -> FormatSyntax:
        if syntax_or_engine in self.syntaxes:
            return self.syntaxes[syntax_or_engine]
        for s in self.syntaxes.values():
            for use in s.engines:
                if use.engine == syntax_or_engine and use.default and role in use.roles:
                    return s
        raise KeyError(f"no format syntax for {syntax_or_engine!r} (role {role})")

    def preset(self, name: str) -> TemporalPattern:
        return self.presets[name]

    # -- parsing --------------------------------------------------------
    def parse(self, text: str, syntax: str) -> TemporalPattern:
        pattern, losses = self.parse_with_losses(text, syntax)
        if any(l.severity == "unparsed" for l in losses):
            raise FormatTranslationError(f"cannot read {text!r} as {syntax}: " + "; ".join(l.reason for l in losses), losses)
        return pattern

    def parse_with_losses(self, text: str, syntax: str) -> tuple[TemporalPattern, tuple[FormatLoss, ...]]:
        syn = self.get(syntax, role="parse")
        if syn.style == "style_codes":
            for st in syn.styles:
                if st.code == text.strip():
                    return st.pattern, ()
            raise FormatTranslationError(f"unknown {syn.id} style code {text!r}")
        table = self._tables[syn.id]
        reverse: list[tuple[str, str]] = []
        for key, spells in table.items():
            for sp in spells:
                reverse.append((sp, key))
        for seq, sp in syn.compounds + syn.composites:
            reverse.append((sp, "compound:" + seq))
        for k, ap in enumerate(syn.approximations):
            if ap.direction in ("parse", "both"):
                reverse.append((ap.spelling, f"approx:{k}"))
        reverse.sort(key=lambda kv: -len(kv[0]))
        tokens: list[FormatToken] = []
        losses: list[FormatLoss] = []
        fill = False
        prefix_fill = False
        i = 0
        n = len(text)
        while i < n:
            c = text[i]
            if syn.style == "percent" and c == "%" and text.startswith("%%", i):
                tokens.append(lit("%")); i += 2; continue
            if syn.literal_quote and c in syn.literal_quote:
                q = c
                j = i + 1
                buf = ""
                while j < n:
                    if text[j] == q:
                        if q == "'" and j + 1 < n and text[j + 1] == q:
                            buf += q; j += 2; continue
                        break
                    buf += text[j]; j += 1
                if j == i + 1 and q == "'" and syn.style == "picture" and j < n and text[j] == q:
                    tokens.append(lit("'")); i = j + 1; continue
                tokens.append(lit(buf)); i = j + 1; continue
            if syn.escape_char and c == syn.escape_char and i + 1 < n:
                tokens.append(lit(text[i + 1])); i += 2; continue
            if syn.fill_mode != "none" and text[i:i + len(syn.fill_mode_marker)].upper() == syn.fill_mode_marker:
                if syn.fill_mode == "toggle":
                    fill = not fill
                else:
                    prefix_fill = True
                i += len(syn.fill_mode_marker)
                continue
            match = None
            for sp, key in reverse:
                seg = text[i:i + len(sp)]
                if (seg.upper() == sp.upper()) if syn.case_insensitive else (seg == sp):
                    match = (sp, key, seg)
                    break
            if match:
                sp, key, seg = match
                if key.startswith("compound:"):
                    tokens.extend(_parse_canonical_pattern(key[len("compound:"):]))
                elif key.startswith("approx:"):
                    ap = syn.approximations[int(key[len("approx:"):])]
                    tokens.extend(_parse_canonical_pattern(ap.canonical))
                    losses.append(FormatLoss(token=seg, severity="approximate", replacement=ap.canonical, reason=f"{syn.id} {seg}: {ap.reason}"))
                else:
                    tok = token_from_key(key)
                    if syn.case_carries_letter_case and tok.token in CASED_TOKENS:
                        case = _detect_case(seg, syn.fill_mode_marker)
                        tok = FormatToken(token=tok.token, letter_case=None if case == DEFAULT_CASE.get(tok.token, "title") else case)
                    if fill or prefix_fill:
                        spec = self.tokens.get(tok.base_key)
                        if spec and spec.unpadded:
                            un = token_from_key(spec.unpadded)
                            tok = FormatToken(token=un.token, letter_case=tok.letter_case if un.token in CASED_TOKENS else None,
                                              digits=un.digits)
                    tokens.append(tok)
                prefix_fill = False
                i += len(sp)
                continue
            if syn.style == "percent":
                if c == "%":
                    m = re.match(r"%[-_0^#]?(E\d|E\*|O)?.", text[i:])
                    directive = m.group(0) if m else text[i:i + 2]
                    losses.append(FormatLoss(token=directive, severity="unparsed", reason=f"{syn.id} has no directive {directive!r} in the catalog"))
                    tokens.append(lit(directive))
                    i += len(directive)
                    continue
                tokens.append(lit(c)); i += 1; continue
            # picture style, unmatched character
            if not c.isalpha() or syn.unknown_letters == "literal":
                tokens.append(lit(c)); i += 1; continue
            losses.append(FormatLoss(token=c, severity="unparsed", reason=f"{syn.id}: {c!r} is not a known pattern letter and is not quoted"))
            tokens.append(lit(c)); i += 1
        if not tokens:
            raise FormatTranslationError("empty pattern")
        return TemporalPattern(tokens=_normalize_tokens(_merge_literals(tokens))), tuple(losses)

    # -- rendering ------------------------------------------------------
    def render(self, pattern: TemporalPattern, syntax: str, strict: bool = False) -> Translation:
        syn = self.get(syntax, role="format")
        losses: list[FormatLoss] = []
        if syn.style == "style_codes":
            for st in syn.styles:
                if st.pattern.tokens == pattern.tokens:
                    return Translation(text=st.code, target=syn.id)
            loss = FormatLoss(token=pattern.canonical(), severity="unsupported",
                              reason=f"no {syn.id} style code produces this pattern; use FORMAT() with a .NET pattern instead")
            if strict:
                raise FormatTranslationError(loss.reason, (loss,))
            return Translation(text="", target=syn.id, losses=(loss,))
        table = self._tables[syn.id]
        out: list[str] = []
        toks = list(pattern.tokens)
        names = any(t.token in NAME_TOKENS for t in toks)
        locale = pattern.locale or "en"
        english = locale.lower().split("-")[0].split("_")[0] == "en"
        prefix = syn.locale_prefix if (names and not english and syn.locale_mode == "prefix") else None
        i = 0
        while i < len(toks):
            # compounds (BigQuery %E3S = seconds + '.' + 3 fraction digits)
            hit = False
            for seq, sp in syn.compounds:
                seq_toks = _parse_canonical_pattern(seq)
                if tuple(toks[i:i + len(seq_toks)]) == seq_toks:
                    out.append(sp); i += len(seq_toks); hit = True
                    break
            if hit:
                continue
            for ap in syn.approximations:
                if ap.direction not in ("render", "both"):
                    continue
                seq_toks = _parse_canonical_pattern(ap.canonical)
                if tuple(toks[i:i + len(seq_toks)]) == seq_toks:
                    out.append(ap.spelling); i += len(seq_toks); hit = True
                    losses.append(FormatLoss(token=ap.canonical, severity="approximate", replacement=ap.spelling,
                                             reason=f"{syn.id} {ap.spelling}: {ap.reason}"))
                    break
            if hit:
                continue
            t = toks[i]
            i += 1
            if t.token == TokenId.literal:
                out.append(self._quote(syn, t.text or ""))
                continue
            spelled = self._spell(syn, table, t, losses)
            if spelled is not None:
                if prefix and t.token in NAME_TOKENS and t.token not in (TokenId.ordinal_suffix, TokenId.day_ordinal):
                    spelled = prefix + spelled
                out.append(spelled)
        requirements: list[str] = []
        locale_argument: str | None = None
        if names:
            lang = locale.replace("_", "-").split("-")[0].lower()
            if any(t.token in (TokenId.ordinal_suffix, TokenId.day_ordinal) for t in toks) and not english:
                losses.append(FormatLoss(token="ordinal_suffix", severity="approximate",
                                         reason=f"ordinal suffixes (st, nd, rd, th) are English on every engine; locale {locale} is not applied to them"))
            if syn.locale_mode == "none":
                if not english:
                    losses.append(FormatLoss(token="locale", severity="approximate",
                                             reason=f"{syn.id} writes month and day names in English only; locale {locale} is lost"))
            elif syn.locale_mode == "prefix":
                if not english:
                    requirements.append(f"SET {syn.locale_setting} = '{_posix_locale(locale)}' (a locale installed on the server)")
            elif syn.locale_mode == "session":
                requirements.append(f"SET {syn.locale_setting} = '{_posix_locale(locale, encoding=False)}'"
                                    + ("" if not english else " (the default; set it if the session may differ)"))
            elif syn.locale_mode == "argument" and syn.locale_argument:
                if "{language}" in syn.locale_argument:
                    language = ORACLE_LANGUAGES.get(lang)
                    if language is None:
                        losses.append(FormatLoss(token="locale", severity="unsupported",
                                                 reason=f"no {syn.id} language name known for locale {locale}; names follow the session"))
                    else:
                        locale_argument = syn.locale_argument.format(language=language)
                else:
                    locale_argument = syn.locale_argument.format(culture=locale)
        text = "".join(out)
        if syn.single_char_prefix and len(text) == 1:
            text = syn.single_char_prefix + text
        if strict and losses:
            raise FormatTranslationError("; ".join(l.reason for l in losses), tuple(losses))
        return Translation(text=text, target=syn.id, losses=tuple(losses), requirements=tuple(requirements),
                           locale_argument=locale_argument)

    def _spell(self, syn: FormatSyntax, table: dict[str, list[str]], t: FormatToken, losses: list[FormatLoss]) -> str | None:
        if t.key in table:
            return table[t.key][0]
        # fill mode: unpadded token = marker + padded spelling
        if syn.fill_mode != "none":
            for padded, spec in self.tokens.items():
                if spec.unpadded == t.base_key and (padded if t.key == t.base_key else f"{padded}@{t.case}") in table:
                    sp = table[padded if t.key == t.base_key else f"{padded}@{t.case}"][0]
                    m = syn.fill_mode_marker
                    return f"{m}{sp}{m}" if syn.fill_mode == "toggle" else f"{m}{sp}"
        if t.key != t.base_key and t.base_key in table:
            losses.append(FormatLoss(token=t.key, severity="approximate", replacement=t.base_key,
                                     reason=f"{syn.id} cannot choose the letter case of {t.base_key}; written as {table[t.base_key][0]}"))
            return table[t.base_key][0]
        spec = self.tokens.get(t.base_key)
        for fb in (spec.fallbacks if spec else ()):
            fb_tok = token_from_key(fb)
            if fb_tok.key in table or fb_tok.base_key in table:
                sp = table.get(fb_tok.key, table.get(fb_tok.base_key))[0]  # type: ignore[index]
                losses.append(FormatLoss(token=t.key, severity="approximate", replacement=fb,
                                         reason=f"{syn.id} has no {t.key}; nearest is {fb} ({sp})"))
                return sp
        losses.append(FormatLoss(token=t.key, severity="unsupported",
                                 reason=f"{syn.id} cannot express {t.key}" + (f" ({spec.description})" if spec else "")
                                 + "; compute it with an expression or format it outside the engine"))
        return None

    def _quote(self, syn: FormatSyntax, text: str) -> str:
        if syn.style == "percent":
            return text.replace("%", "%%")
        if all((not ch.isalpha()) and (ch in syn.passthrough or syn.passthrough_non_letters) and ch != syn.literal_quote
               and ch != syn.escape_char for ch in text):
            return text
        q = (syn.literal_quote or '"')[0]
        if q == "'":
            return "'" + text.replace("'", "''") + "'"
        return q + text + q

    @classmethod
    def load(cls, data_dir: Path | None = None) -> "FormatSyntaxRegistry":
        d = data_dir or DATA_DIR
        tok_raw = yaml.safe_load((d / "format_tokens.yaml").read_text())
        tokens = [TokenSpec(key=k, **v) for k, v in tok_raw["tokens"].items()]
        presets = {k: TemporalPattern.model_validate(v) for k, v in tok_raw["presets"].items()}
        syn_raw = yaml.safe_load((d / "format_syntaxes.yaml").read_text())
        resolved: dict[str, dict] = {}

        def resolve(sid: str) -> dict:
            if sid in resolved:
                return resolved[sid]
            spec = dict(syn_raw["syntaxes"][sid])
            base_id = spec.pop("based_on", None)
            remove = spec.pop("remove", [])
            if base_id:
                base = {k: v for k, v in resolve(base_id).items() if k not in ("engines", "doc", "title", "notes")}
                merged = {**base, **{k: v for k, v in spec.items() if k != "spellings"}}
                sp = {**base.get("spellings", {}), **spec.get("spellings", {})}
                for r in remove:
                    sp.pop(r, None)
                merged["spellings"] = sp
                spec = merged
            resolved[sid] = spec
            return spec

        syntaxes = []
        for sid in syn_raw["syntaxes"]:
            spec = dict(resolve(sid))
            spec["approximations"] = tuple(ApproximateSpelling(**a) for a in spec.get("approximations", None) or ())
            spec["locale_names"] = spec.get("locale_mode", "none") != "none"
            styles = [StyleCode(code=str(k), **({"pattern": v} if isinstance(v, str) else v)) for k, v in (spec.pop("styles", None) or {}).items()]
            compounds = tuple((a, b) for a, b in (spec.pop("compounds", None) or {}).items())
            composites = tuple((a, b) for a, b in (spec.pop("composites", None) or {}).items())
            syntaxes.append(FormatSyntax(id=sid, styles=tuple(styles), compounds=compounds, composites=composites, **spec))
        return cls(tokens, syntaxes, presets)


@lru_cache(maxsize=1)
def format_syntaxes() -> FormatSyntaxRegistry:
    return FormatSyntaxRegistry.load()


def translate(text: str, source: str, target: str, strict: bool = False) -> Translation:
    """Translate a temporal pattern from one syntax (or engine) to another, e.g.
    ``translate('YYYY-MM-DD HH24:MI:SS', 'snowflake', 'bigquery')`` ->
    ``%Y-%m-%d %H:%M:%S``. Every token the target cannot express exactly is
    listed in ``losses``; ``strict=True`` raises instead."""
    reg = format_syntaxes()
    pattern, parse_losses = reg.parse_with_losses(text, source)
    result = reg.render(pattern, target, strict=strict)
    if parse_losses:
        result = Translation(text=result.text, target=result.target, losses=parse_losses + result.losses)
        if strict:
            raise FormatTranslationError("; ".join(l.reason for l in result.losses), result.losses)
    return result


def format_call(engine: str, value_sql: str, pattern: TemporalPattern, role: str = "format", target: str = "timestamp") -> Translation:
    """SQL that formats (or parses) a value with a pattern on one engine, e.g.
    ``FORMAT_TIMESTAMP('%Y-%m-%d', ts)`` on BigQuery."""
    reg = format_syntaxes()
    syn = reg.get(engine, role=role)
    use = next(u for u in syn.engines if u.engine == engine or engine == syn.id)
    tr = reg.render(pattern, syn.id)
    template = use.format_call if role == "format" else (use.parse_date_call if target == "date" and use.parse_date_call else use.parse_timestamp_call)
    if template is None:
        raise FormatTranslationError(f"{engine} has no {role} call for {syn.id}")
    lit_pattern = tr.text if syn.style == "style_codes" else "'" + tr.text.replace("'", "''") + "'"
    locale_arg = ", " + tr.locale_argument if tr.locale_argument else ""
    if "{culture}" in template:  # SQL Server FORMAT always takes a culture: name it explicitly
        culture = tr.locale_argument or "'en-US'"
        sql = template.format(value=value_sql, pattern=lit_pattern, culture=culture)
    else:
        sql = template.format(value=value_sql, pattern=lit_pattern, locale_arg=locale_arg) if "{locale_arg}" in template else \
            template.format(value=value_sql, pattern=lit_pattern)
        if tr.locale_argument and "{locale_arg}" not in template:
            tr = tr.model_copy(update={"losses": tr.losses + (FormatLoss(
                token="locale", severity="unsupported", reason=f"the {engine} call has no place for the language argument"),)})
    return Translation(text=sql, target=syn.id, losses=tr.losses, requirements=tr.requirements, locale_argument=tr.locale_argument)


ORACLE_LANGUAGES = {
    "en": "AMERICAN", "de": "GERMAN", "fr": "FRENCH", "es": "SPANISH", "it": "ITALIAN", "nl": "DUTCH", "pt": "PORTUGUESE",
    "id": "INDONESIAN", "ms": "MALAY", "ja": "JAPANESE", "zh": "SIMPLIFIED CHINESE", "ko": "KOREAN", "ru": "RUSSIAN",
    "sv": "SWEDISH", "da": "DANISH", "fi": "FINNISH", "no": "NORWEGIAN", "pl": "POLISH", "tr": "TURKISH", "ar": "ARABIC",
    "th": "THAI", "cs": "CZECH", "hu": "HUNGARIAN", "el": "GREEK", "he": "HEBREW", "vi": "VIETNAMESE",
}
"""BCP 47 language -> Oracle NLS_DATE_LANGUAGE name (the common ones)."""


def _posix_locale(locale: str, encoding: bool = True) -> str:
    """'de-DE' -> 'de_DE.UTF-8' (Postgres lc_time) or 'de_DE' (MySQL lc_time_names)."""
    parts = locale.replace("-", "_").split("_")
    base = parts[0].lower() + ("_" + parts[1].upper() if len(parts) > 1 else "")
    return base + (".UTF-8" if encoding and len(parts) > 1 else "")


def _normalize_tokens(tokens: tuple[FormatToken, ...]) -> tuple[FormatToken, ...]:
    """Merge token pairs that mean one canonical token: an unpadded day
    followed by a lower-case ordinal suffix (Postgres FMDDth, Oracle
    FMDDthFM) is ``{day_ordinal}`` ('5th')."""
    out: list[FormatToken] = []
    for t in tokens:
        if (t.token == TokenId.ordinal_suffix and t.case == "lower" and out and out[-1].token == TokenId.day):
            out[-1] = FormatToken(token=TokenId.day_ordinal)
            continue
        out.append(t)
    return tuple(out)


# ---------------------------------------------------------------------------
# Number formats: render and parse engine number masks

NUMBER_SYNTAXES = {
    "oracle_number": "Oracle/Postgres/Redshift TO_CHAR number masks (9, 0, G, D, S, MI, PR, L, EEEE, FM)",
    "snowflake_number": "Snowflake SQL format models (9, 0, G, D, S, MI, $, EE, FM)",
    "dotnet_number": ".NET custom numeric format strings used by SQL Server FORMAT (#, 0, ',', '.', %, E+00, sections)",
    "java_decimal": "java.text.DecimalFormat patterns used by Spark/Databricks format_number",
    "printf": "printf-style used by BigQuery FORMAT and DuckDB printf (%'.2f, %e, %+)",
    "mysql_format": "MySQL FORMAT(x, d[, locale]): grouping and decimals only",
}
ENGINE_NUMBER_SYNTAX = {
    "snowflake": "snowflake_number", "oracle": "oracle_number", "postgres": "oracle_number", "redshift": "oracle_number",
    "sqlserver": "dotnet_number", "databricks": "java_decimal", "spark": "java_decimal", "bigquery": "printf",
    "duckdb": "printf", "mysql": "mysql_format",
}


def render_number_format(fmt: NumericFormat, syntax: str, strict: bool = False) -> Translation:
    """Render a NumericFormat into an engine's number mask, listing losses.
    ``syntax`` is a number syntax id or an engine id (ClickHouse has none)."""
    syn = ENGINE_NUMBER_SYNTAX.get(syntax, syntax)
    losses: list[FormatLoss] = []

    def lose(what: str, why: str, severity: str = "unsupported") -> None:
        losses.append(FormatLoss(token=what, severity=severity, reason=why))  # type: ignore[arg-type]

    if syn not in NUMBER_SYNTAXES:
        lose("number_format", f"{syntax} has no number format function; format with arithmetic and string functions")
        if strict:
            raise FormatTranslationError(losses[0].reason, tuple(losses))
        return Translation(text="", target=syntax, losses=tuple(losses))
    std_seps = fmt.decimal_separator == "." and fmt.group_separator == ","
    if syn in ("oracle_number", "snowflake_number"):
        g, d = (",", ".") if std_seps and fmt.locale is None else ("G", "D")
        if not std_seps and fmt.locale is None:
            lose("separators", "custom separators come from the session locale (NLS_NUMERIC_CHARACTERS / lc_numeric) in masks", "approximate")
        digits = ["9"] * fmt.max_integer_digits
        for k in range(1, fmt.min_integer_digits + 1):
            digits[-k] = "0"
        int_part = ""
        if fmt.grouping:
            sizes = list(fmt.grouping)
            pos, gi, count = 0, 0, 0
            chunks: list[str] = []
            for ch in reversed(digits):
                if count == sizes[min(gi, len(sizes) - 1)]:
                    chunks.append(g); count = 0; gi += 1
                chunks.append(ch); count += 1
            int_part = "".join(reversed(chunks))
        else:
            int_part = "".join(digits)
        mask = int_part
        if fmt.fraction_digits:
            mask += d + ("9" if fmt.trim_trailing_zeros else "0") * fmt.fraction_digits
        if fmt.style == "scientific":
            mask = "9" + (d + "0" * fmt.fraction_digits if fmt.fraction_digits else "") + ("EEEE" if syn == "oracle_number" else "EE")
        if fmt.style == "percent":
            lose("percent", f"{syn} has no percent element; multiply by 100 and append '%'")
        if fmt.currency:
            if syn == "snowflake_number":
                if fmt.currency.symbol == "$":
                    sym = "$"
                else:
                    sym = ""
                    lose("currency", "Snowflake masks only know '$'; concatenate other symbols")
            else:
                sym = "L" if fmt.currency.symbol else "C"
                if fmt.currency.symbol and fmt.currency.symbol != "$":
                    lose("currency", "L prints the session's local currency symbol (NLS_CURRENCY / lc_monetary), not a fixed one", "approximate")
            mask = (sym + mask) if fmt.currency.position == "prefix" else (mask + sym)
        if fmt.negative == "trailing_minus":
            mask += "MI"
        elif fmt.negative in ("angle_brackets", "parentheses"):
            if syn == "snowflake_number":
                lose("negative", "Snowflake masks have no PR element")
            else:
                mask += "PR"
                if fmt.negative == "parentheses":
                    lose("negative", "PR writes <123>, not (123)", "approximate")
        if fmt.plus_sign:
            mask = "S" + mask
        text = "FM" + mask  # FM: no leading blanks or zeros beyond the mask
    elif syn in ("dotnet_number", "java_decimal"):
        int_digits = "0" * max(fmt.min_integer_digits, 1 if fmt.min_integer_digits else 0) or "#"
        if fmt.grouping:
            size = fmt.grouping[0]
            if len(fmt.grouping) > 1 and len(set(fmt.grouping)) > 1:
                if syn == "java_decimal":
                    lose("grouping", "DecimalFormat supports one group size; Indian grouping is lost")
                else:
                    lose("grouping", ".NET uses the culture's group sizes (en-IN) for Indian grouping", "approximate")
            body = "#," + "#" * max(0, size - len(int_digits)) + int_digits if len(int_digits) <= size else "#," + int_digits
        else:
            body = int_digits
        if fmt.fraction_digits:
            body += "." + ("#" if fmt.trim_trailing_zeros else "0") * fmt.fraction_digits
        if fmt.style == "percent":
            body += "%"
        if fmt.style == "scientific":
            body = "0" + ("." + "0" * fmt.fraction_digits if fmt.fraction_digits else "") + ("E+" if syn == "dotnet_number" else "E") + "0" * (fmt.exponent_digits or 2)
        if fmt.currency:
            sym = fmt.currency.symbol or fmt.currency.code or ""
            sym_lit = "'" + sym + "'" if syn == "dotnet_number" else ("'" + sym + "'" if any(c.isalnum() for c in sym) else sym)
            space = " " if fmt.currency.space else ""
            body = (sym_lit + space + body) if fmt.currency.position == "prefix" else (body + space + sym_lit)
        if fmt.plus_sign:
            body = "+" + body
        if fmt.negative == "parentheses":
            body = f"{body};({body.lstrip('+')})"
        elif fmt.negative == "trailing_minus":
            body = f"{body};{body.lstrip('+')}-"
        elif fmt.negative == "angle_brackets":
            body = f"{body};<{body.lstrip('+')}>"
        if not std_seps:
            lose("separators", f"{syn} patterns always use ',' and '.'; the culture/locale decides the printed characters", "approximate")
        text = body
    elif syn == "printf":
        flags = ("'" if fmt.grouping else "") + ("+" if fmt.plus_sign else "")
        if fmt.style == "scientific":
            text = f"%{flags.replace(chr(39), '')}.{fmt.fraction_digits}e"
        else:
            text = f"%{flags}.{fmt.fraction_digits}f"
        if fmt.grouping and len(set(fmt.grouping)) > 1:
            lose("grouping", "printf groups by thousands only")
        if fmt.style == "percent":
            text = text + "%%"
            lose("percent", "printf does not scale by 100; multiply first", "approximate")
        if fmt.currency:
            sym = (fmt.currency.symbol or fmt.currency.code or "").replace("%", "%%")
            text = (sym + text) if fmt.currency.position == "prefix" else (text + sym)
        if fmt.negative != "minus":
            lose("negative", "printf writes negatives with a leading minus only")
        if not std_seps:
            lose("separators", "printf uses '.' and ','", "unsupported")
        if fmt.min_integer_digits > 1:
            lose("min_integer_digits", "zero padding of the integer part is not expressed", "approximate")
    else:  # mysql_format
        text = f"FORMAT({{value}}, {fmt.fraction_digits}" + (f", '{fmt.locale}'" if fmt.locale else "") + ")"
        if not fmt.grouping:
            lose("grouping", "MySQL FORMAT always groups thousands", "approximate")
        for what, cond in (("currency", fmt.currency), ("percent", fmt.style == "percent"), ("scientific", fmt.style == "scientific"),
                           ("negative", fmt.negative != "minus"), ("plus_sign", fmt.plus_sign)):
            if cond:
                lose(what, f"MySQL FORMAT cannot express {what}")
        if not std_seps and not fmt.locale:
            lose("separators", "MySQL FORMAT takes separators from a locale argument", "approximate")
    if strict and losses:
        raise FormatTranslationError("; ".join(l.reason for l in losses), tuple(losses))
    return Translation(text=text, target=syn, losses=tuple(losses))


def parse_number_format(text: str, syntax: str) -> NumericFormat:
    """Read an engine number mask into a NumericFormat (the common subset).
    ``parse_number_format_with_losses`` also lists what the mask says that a
    NumericFormat cannot hold."""
    return parse_number_format_with_losses(text, syntax)[0]


_ORACLE_MASK_ELEMENTS = {
    "V": "V multiplies the value by 10 to the number of 9s after it",
    "X": "X writes the value in hexadecimal",
    "RN": "RN writes the value in Roman numerals",
    "B": "B writes blanks for a zero value",
    "U": "U writes the dual currency symbol (NLS_DUAL_CURRENCY)",
    "TM": "TM writes the minimum text (text-minimum notation)",
    "TH": "TH adds an English ordinal suffix",
}


def parse_number_format_with_losses(text: str, syntax: str) -> tuple[NumericFormat, tuple[FormatLoss, ...]]:
    """Read an engine number mask into a NumericFormat plus the losses: mask
    elements a NumericFormat cannot represent (Oracle V, X, RN, B, U, TM) and
    elements whose output depends on the session (Oracle L, G and D)."""
    syn = ENGINE_NUMBER_SYNTAX.get(syntax, syntax)
    losses: list[FormatLoss] = []
    if syn in ("oracle_number", "snowflake_number"):
        s = text.upper()
        trim = s.startswith("FM")
        s = s[2:] if trim else s
        for el, why in _ORACLE_MASK_ELEMENTS.items():
            if el in s:
                losses.append(FormatLoss(token=el, severity="unsupported", reason=f"{syn}: {why}; not representable"))
                s = s.replace(el, "")
        if "L" in s or "G" in s or "D" in s:
            losses.append(FormatLoss(token="L/G/D", severity="approximate",
                                     reason=f"{syn}: L, G and D print the session's currency symbol and separators (NLS_CURRENCY, NLS_NUMERIC_CHARACTERS / lc_monetary, lc_numeric)"))
        plus = s.startswith("S")
        s = s[1:] if plus else s
        negative = "minus"
        if s.endswith("MI"):
            negative, s = "trailing_minus", s[:-2]
        elif s.endswith("PR"):
            negative, s = "angle_brackets", s[:-2]
        currency = None
        for sym in ("L", "$", "C"):
            if s.startswith(sym):
                currency = CurrencyDisplay(symbol="$" if sym == "$" else ("¤" if sym == "L" else None), code="XXX" if sym == "C" else None)
                s = s[1:]
            elif s.endswith(sym) and sym != "C":
                currency = CurrencyDisplay(symbol="$" if sym == "$" else "¤", position="suffix")
                s = s[:-1]
        sci = s.endswith("EEEE") or s.endswith("EE")
        s = re.sub(r"E+$", "", s)
        dec = "D" if "D" in s else "."
        int_part, _, frac = s.partition(dec)
        groups = [len(x) for x in re.split(r"[G,]", int_part)]
        grouping: tuple[int, ...] = ()
        if len(groups) > 1:
            sizes = list(reversed(groups[1:]))
            grouping = (sizes[0],) if len(set(sizes)) == 1 else tuple(dict.fromkeys(sizes))
        digits = re.sub(r"[G,]", "", int_part)
        # A 9 after the decimal point prints trailing zeros (1.5 -> 1.50) unless fill
        # mode (FM) is on; a 0 always prints its digit. So only 9s after the last 0 can
        # be trimmed. A NumericFormat has one switch for all fraction digits, so a mask
        # mixing a forced 0 with later 9s (FM9.09) is reported as approximate.
        trim_fraction = trim and frac.endswith("9")
        if trim_fraction and "0" in frac:
            losses.append(FormatLoss(token=frac, severity="approximate",
                                     reason=f"{syn}: fraction mask {frac!r} keeps {frac.rindex('0') + 1} digit(s) and trims the rest; read as trimming them all"))
        return NumericFormat(
            style="scientific" if sci else ("currency" if currency else "decimal"),
            grouping=grouping, max_integer_digits=max(1, len(digits)), min_integer_digits=digits.count("0"),
            fraction_digits=len(frac), trim_trailing_zeros=trim_fraction,
            negative=negative, plus_sign=plus, currency=currency, exponent_digits=2 if sci else None,  # type: ignore[arg-type]
        ), tuple(losses)
    if syn in ("dotnet_number", "java_decimal"):
        pos, _, neg = text.partition(";")
        negative = "minus"
        if neg.startswith("(") and neg.endswith(")"):
            negative = "parentheses"
        elif neg.endswith("-"):
            negative = "trailing_minus"
        elif neg.startswith("<"):
            negative = "angle_brackets"
        currency = None
        m = re.search(r"'([^']*)'|([$€£¥¤])", pos)
        if m:
            sym = m.group(1) or m.group(2)
            core_start = re.search(r"[#0]", pos)
            position = "prefix" if core_start and m.start() < core_start.start() else "suffix"
            currency = CurrencyDisplay(symbol=sym, position=position, space=" " in pos)  # type: ignore[arg-type]
            pos = pos.replace(m.group(0), "").strip()
        plus = pos.startswith("+")
        pos = pos.lstrip("+")
        percent = pos.endswith("%")
        pos = pos.rstrip("%")
        sci = "E" in pos
        mant = pos.split("E")[0]
        int_part, _, frac = mant.partition(".")
        grouping = ()
        if "," in int_part:
            grouping = (len(int_part.split(",")[-1]),)
        return NumericFormat(
            style="scientific" if sci else ("percent" if percent else ("currency" if currency else "decimal")),
            grouping=grouping, min_integer_digits=int_part.count("0"), fraction_digits=len(frac),
            trim_trailing_zeros=frac.endswith("#"), negative=negative, plus_sign=plus,  # type: ignore[arg-type]
            currency=currency, exponent_digits=len(pos.split("E")[1].lstrip("+-")) if sci else None,
        ), tuple(losses)
    raise FormatTranslationError(f"cannot parse number masks of {syntax}")


def translate_number_format(text: str, source: str, target: str, strict: bool = False) -> Translation:
    """Translate a number mask between engines, listing losses (those of
    reading the source mask first)."""
    fmt, parse_losses = parse_number_format_with_losses(text, source)
    out = render_number_format(fmt, target, strict=strict)
    if parse_losses:
        out = Translation(text=out.text, target=out.target, losses=parse_losses + out.losses)
        if strict:
            raise FormatTranslationError("; ".join(l.reason for l in out.losses), out.losses)
    return out


def boolean_cast_losses(fmt: BooleanFormat, accepted_true: Iterable[str], accepted_false: Iterable[str],
                        engine: str) -> tuple[FormatLoss, ...]:
    """Which texts of a boolean format an engine's CAST(text AS BOOLEAN) would
    not accept (so a CASE expression is needed)."""
    t = {x.lower() for x in accepted_true}
    f = {x.lower() for x in accepted_false}
    out = []
    for x in sorted(fmt.all_true()):
        if x.lower() not in t:
            out.append(FormatLoss(token=x, severity="unsupported", reason=f"{engine} does not cast {x!r} to TRUE; use CASE"))
    for x in sorted(fmt.all_false()):
        if x.lower() not in f:
            out.append(FormatLoss(token=x, severity="unsupported", reason=f"{engine} does not cast {x!r} to FALSE; use CASE"))
    return tuple(out)


__all__ = [
    "TokenId", "FormatToken", "lit", "TemporalPattern", "NAME_TOKENS", "ApproximateSpelling", "ORACLE_LANGUAGES",
    "parse_number_format_with_losses", "EpochFormat", "CurrencyDisplay", "NumericFormat",
    "BooleanFormat", "BOOLEAN_PRESETS", "BinaryFormat", "TextEncoding", "Format", "NativeFormatText", "FormatBinding",
    "TypeUse", "TokenSpec", "StyleCode", "EngineFormatUse", "FormatSyntax", "FormatLoss", "Translation",
    "FormatTranslationError", "FormatSyntaxRegistry", "format_syntaxes", "translate", "format_call",
    "NUMBER_SYNTAXES", "ENGINE_NUMBER_SYNTAX", "render_number_format", "parse_number_format",
    "translate_number_format", "boolean_cast_losses",
]
