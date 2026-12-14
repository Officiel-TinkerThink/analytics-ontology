"""Canonical data types: what kind of value a column, field or expression holds.

This module is dialect-neutral. Engine spellings live in ``data/engines/*.yaml``
and are applied by ``engines.py``; text representations (date patterns, number
masks) live in ``formats.py``.

Design in one paragraph (full table: notes/decisions_TYPES.md):

* **Shape classes, not a class per type.** A type expression is one of fifteen
  small frozen classes, one per *parameter shape* (``IntegerType`` has bits and
  signedness, ``DecimalType`` has precision and scale, ``ArrayType`` has an
  element ...). Distinct canonical types inside one shape are parameter values,
  not subclasses: int8 and int64 are ``IntegerType(bits=8)`` and
  ``IntegerType(bits=64)``. Types with no parameters share ``SimpleType``.
* **Three different structures, kept apart.** (1) A *family taxonomy*
  (``TypeFamily`` with parents: integer is-a exact numeric is-a numeric) used to
  classify and to match function parameters. (2) A *coercion order*
  (``coercion``/``widens``/``common_supertype``) used for implicit casts and the
  result type of UNION, CASE and COALESCE. (3) *Composition* for containers:
  array, struct, map, range and vector hold other types. No Python inheritance
  links one SQL type to another, because an int32 does not behave like an int64
  (overflow, storage, function results differ); it *converts* to one.
* **Nullability, formats and units are properties of a use, not of a type**
  (see ``formats.TypeUse``).
* The catalog of canonical type ids (``data/types.yaml``) is data: a Type
  Object registry with family, parameters, comparability and documentation.
"""
from __future__ import annotations

import re
from decimal import Decimal, InvalidOperation
from enum import Enum
from functools import lru_cache
from pathlib import Path
from typing import Annotated, Any, Callable, ClassVar, Iterable, Literal, Union

import yaml
from pydantic import BeforeValidator, Field, field_validator, model_validator

from .core import ModelElement, TimeUnit, closed_enum

try:  # v3 core: values without identity extend ValueObject (no ``id``)
    from .core import ValueObject as _Value
except ImportError:  # pragma: no cover - v2 core
    _Value = ModelElement  # type: ignore[misc,assignment]

DATA_DIR = Path(__file__).resolve().parent / "data"

# ---------------------------------------------------------------------------
# Family taxonomy


@closed_enum
class TypeFamily(str, Enum):
    """Classification of types into a tree. Inner nodes (numeric, temporal,
    nested ...) let a function say "accepts any numeric". The tree is closed and
    small because it is part of the canonical core; vendor variety goes into the
    types themselves or into ``opaque``.

    AI fill-in guidance: pick the most specific family that describes the value
    (``integer`` rather than ``numeric``); inner families are for signatures."""

    any = "any"
    boolean = "boolean"
    numeric = "numeric"
    exact_numeric = "exact_numeric"
    integer = "integer"
    decimal = "decimal"
    approximate_numeric = "approximate_numeric"
    float = "float"
    string = "string"
    binary = "binary"
    temporal = "temporal"
    date = "date"
    time = "time"
    timestamp = "timestamp"
    interval = "interval"
    semi_structured = "semi_structured"
    json = "json"
    variant = "variant"
    xml = "xml"
    nested = "nested"
    array = "array"
    struct = "struct"
    map = "map"
    spatial = "spatial"
    identifier = "identifier"
    enum = "enum"
    range = "range"
    network = "network"
    vector = "vector"
    null = "null"
    unknown = "unknown"
    opaque = "opaque"


F = TypeFamily
FAMILY_PARENT: dict[TypeFamily, TypeFamily | None] = {
    F.any: None,
    F.boolean: F.any,
    F.numeric: F.any, F.exact_numeric: F.numeric, F.integer: F.exact_numeric, F.decimal: F.exact_numeric,
    F.approximate_numeric: F.numeric, F.float: F.approximate_numeric,
    F.string: F.any, F.binary: F.any,
    F.temporal: F.any, F.date: F.temporal, F.time: F.temporal, F.timestamp: F.temporal, F.interval: F.temporal,
    F.semi_structured: F.any, F.json: F.semi_structured, F.variant: F.semi_structured, F.xml: F.semi_structured,
    F.nested: F.any, F.array: F.nested, F.struct: F.nested, F.map: F.nested,
    F.spatial: F.any, F.identifier: F.any, F.enum: F.any, F.range: F.any, F.network: F.any, F.vector: F.any,
    F.null: F.any, F.unknown: F.any, F.opaque: F.any,
}


def family_is_a(family: TypeFamily | str, ancestor: TypeFamily | str) -> bool:
    """True when ``family`` equals ``ancestor`` or lies below it in the tree."""
    f: TypeFamily | None = TypeFamily(family)
    target = TypeFamily(ancestor)
    while f is not None:
        if f == target:
            return True
        f = FAMILY_PARENT[f]
    return False


# ---------------------------------------------------------------------------
# Small parameter enums and value objects


@closed_enum
class TimeZoneSemantics(str, Enum):
    """What a timestamp value means. The single most important temporal fact.

    wall_clock: a calendar date and clock reading with no zone ("timestamp
      without time zone", Snowflake TIMESTAMP_NTZ, BigQuery DATETIME, Spark
      TIMESTAMP_NTZ). 09:00 means 09:00 wherever you read it.
    instant: a point on the global timeline, stored normalized (usually UTC) and
      shown in the session time zone (Postgres timestamptz, Snowflake
      TIMESTAMP_LTZ, BigQuery TIMESTAMP, Spark TIMESTAMP, Oracle TIMESTAMP WITH
      LOCAL TIME ZONE, ClickHouse DateTime). The original offset is NOT kept,
      despite Postgres calling it "with time zone".
    offset: an instant plus the offset (or zone) it was written in, both kept
      (Snowflake TIMESTAMP_TZ, SQL Server datetimeoffset, Oracle TIMESTAMP WITH
      TIME ZONE).
    """

    wall_clock = "wall_clock"
    instant = "instant"
    offset = "offset"


@closed_enum
class IntervalFields(str, Enum):
    """ANSI splits intervals into year-month and day-time because a month has no
    fixed length. ``mixed`` holds months, days and sub-day parts together
    (Postgres, DuckDB, BigQuery)."""

    year_month = "year_month"
    day_time = "day_time"
    mixed = "mixed"


@closed_enum
class LengthUnit(str, Enum):
    """What a declared length counts: characters (VARCHAR(10) holds 10
    letters), bytes (Redshift VARCHAR, Oracle VARCHAR2(10 BYTE): an accented
    letter takes 2 of the 10), or bits (BIT(8))."""

    characters = "characters"
    bytes = "bytes"
    bits = "bits"


@closed_enum
class SpatialModel(str, Enum):
    """How spatial coordinates are interpreted. geometry: x/y on a flat plane,
    so distances are in the units of the coordinate system (metres, feet).
    geography: longitude/latitude on the earth's curved surface, so distances
    are true distances along the earth (and slower to compute)."""

    geometry = "geometry"
    geography = "geography"


@closed_enum
class SpatialShape(str, Enum):
    """The kind of shape a spatial column holds (the OGC simple-feature
    types): a point, a line, a polygon (an area), multi-part versions of each,
    a collection of mixed shapes, or ``any`` when the column allows every
    shape."""

    any = "any"
    point = "point"
    linestring = "linestring"
    polygon = "polygon"
    multipoint = "multipoint"
    multilinestring = "multilinestring"
    multipolygon = "multipolygon"
    collection = "collection"


class Collation(_Value):
    """How strings compare and sort. Part of the string type (ISO SQL puts the
    collation in the character string type), so two columns with different
    collations have different types and may need an explicit COLLATE to compare.

    AI fill-in guidance: fill only what the source states; ``name`` is the
    engine's own collation name if known (e.g. ``en-ci``, ``Latin1_General_CI_AS``,
    ``utf8mb4_0900_ai_ci``); set the booleans from its meaning."""

    kind: Literal["collation"] = "collation"
    name: str | None = Field(default=None, description="Engine collation name as written, if any.")
    locale: str | None = Field(default=None, description="BCP 47 locale, e.g. 'en', 'de-DE', 'und' (root).")
    case_sensitive: bool = True
    accent_sensitive: bool = True
    pad_space: bool = Field(default=False, description="Trailing spaces ignored in comparison (PAD SPACE).")


class PhysicalUnit(_Value):
    """A unit of measure for a quantity (kg, m/s, %, ms). Not part of the type:
    a decimal of kilograms and a decimal of pounds share a type but must not be
    added. Codes follow UCUM where possible.

    AI fill-in guidance: use the UCUM code (``kg``, ``m``, ``s``, ``%``, ``[lb_av]``)
    and name the quantity kind (mass, length, duration, ratio)."""

    kind: Literal["physical_unit"] = "physical_unit"
    code: str = Field(description="UCUM code, e.g. kg, m/s, %, ms.")
    quantity_kind: str | None = Field(default=None, description="mass, length, duration, ratio, count ...")
    label: str | None = None


class CurrencyUnit(_Value):
    """Money in one currency (ISO 4217), or a currency taken per row from a
    sibling column (multi-currency facts).

    AI fill-in guidance: set ``code`` for a single-currency column; set
    ``code_from_column`` (and leave ``code`` empty) when each row names its own
    currency."""

    kind: Literal["currency_unit"] = "currency_unit"
    code: str | None = Field(default=None, pattern=r"^[A-Z]{3}$", description="ISO 4217 code, e.g. USD, EUR, IDR.")
    code_from_column: str | None = Field(default=None, description="Sibling column holding the ISO code per row.")
    minor_units: int | None = Field(default=None, ge=0, le=4, description="Digits after the decimal point (2 for USD, 0 for JPY/IDR cash).")

    @model_validator(mode="after")
    def _one_source(self) -> "CurrencyUnit":
        if (self.code is None) == (self.code_from_column is None):
            raise ValueError("give exactly one of code or code_from_column")
        return self


UnitOfMeasure = Annotated[Union[PhysicalUnit, CurrencyUnit], Field(discriminator="kind")]

# ---------------------------------------------------------------------------
# Type expressions (shape classes)

INT_DIGITS = {(8, True): 3, (16, True): 5, (32, True): 10, (64, True): 19, (128, True): 39, (256, True): 77,
              (8, False): 3, (16, False): 5, (32, False): 10, (64, False): 20, (128, False): 39, (256, False): 78}
DEFAULT_TEMPORAL_PRECISION = 6  # used when a precision is "engine default" and must be compared
DEFAULT_MAX_DECIMAL_PRECISION = 38


class TypeBase(_Value):
    """Base class of every type expression. Its contract: a canonical id
    (key into the type catalog), a family, a canonical text, and children for
    containers. Behaviour that differs by shape lives in the subclasses or in the
    coercion functions below (which dispatch on shape)."""

    cam_base_class: ClassVar[bool] = True

    @property
    def canonical_id(self) -> str:  # pragma: no cover - base class
        raise NotImplementedError

    @property
    def family(self) -> TypeFamily:
        return type_catalog().spec(self.canonical_id).family

    def children(self) -> tuple["DataType", ...]:
        return ()

    def render(self) -> str:
        """Canonical text, parseable by ``parse_type``."""
        raise NotImplementedError  # pragma: no cover

    def __str__(self) -> str:  # pragma: no cover - convenience
        return self.render()


SimpleTypeName = Literal[
    "boolean", "date", "uuid", "json", "xml", "variant",
    "inet", "cidr", "macaddr", "macaddr8", "ipv4", "ipv6", "null", "unknown",
]


class SimpleType(TypeBase):
    """A type fully identified by its name: boolean, date, uuid, json, xml,
    variant, network addresses, null, unknown. Grouped in one class because they
    have no parameters; their families differ and come from the catalog.

    AI fill-in guidance: write the canonical name, e.g. ``{kind: simple_type,
    name: uuid}`` or the shorthand text ``uuid``."""

    kind: Literal["simple_type"] = "simple_type"
    name: SimpleTypeName

    @property
    def canonical_id(self) -> str:
        return self.name

    def render(self) -> str:
        return self.name


class IntegerType(TypeBase):
    """A whole number in two's complement with a fixed width. int8 ... int256 and
    the unsigned variants are parameter values (bits, signed), not classes.

    AI fill-in guidance: use the declared width (SMALLINT -> 16, INT -> 32,
    BIGINT -> 64); if an engine only says NUMBER(38,0), that is a DecimalType."""

    kind: Literal["integer_type"] = "integer_type"
    bits: Literal[8, 16, 32, 64, 128, 256] = 32
    signed: bool = True

    @property
    def canonical_id(self) -> str:
        return f"{'' if self.signed else 'u'}int{self.bits}"

    @property
    def digits(self) -> int:
        """Decimal digits needed to hold every value."""
        return INT_DIGITS[(self.bits, self.signed)]

    def render(self) -> str:
        return self.canonical_id


class DecimalType(TypeBase):
    """An exact decimal number. ``precision`` digits in total, ``scale`` after the
    point. ``precision=None`` means unbounded (Postgres NUMERIC without
    arguments). ``floating=True`` is decimal floating point (DECFLOAT, Oracle
    NUMBER without arguments): ``precision`` significant digits, any exponent.

    AI fill-in guidance: copy precision and scale from the declaration; leave
    both empty only for an unconstrained NUMERIC; use floating for DECFLOAT."""

    kind: Literal["decimal_type"] = "decimal_type"
    precision: int | None = Field(default=None, ge=1, le=1000)
    scale: int | None = Field(default=None, ge=0, le=1000)
    floating: bool = False

    @model_validator(mode="after")
    def _check(self) -> "DecimalType":
        if self.floating and self.scale is not None:
            raise ValueError("a decimal floating type has no fixed scale")
        if self.scale is not None and self.precision is None:
            raise ValueError("scale needs a precision")
        if self.scale is not None and self.precision is not None and self.scale > self.precision:
            raise ValueError("scale cannot exceed precision")
        return self

    @property
    def canonical_id(self) -> str:
        return "decfloat" if self.floating else "decimal"

    @property
    def effective_scale(self) -> int:
        return 0 if self.scale is None else self.scale

    @property
    def integer_digits(self) -> int | None:
        return None if self.precision is None else self.precision - self.effective_scale

    def render(self) -> str:
        if self.floating:
            return "decfloat" if self.precision is None else f"decfloat({self.precision})"
        if self.precision is None:
            return "decimal"
        return f"decimal({self.precision},{self.effective_scale})"


class FloatType(TypeBase):
    """A binary floating-point number (IEEE 754). ``bfloat16`` is the 16-bit
    brain-float layout used for ML embeddings.

    AI fill-in guidance: REAL/FLOAT4 -> 32, DOUBLE/FLOAT8/FLOAT64 -> 64. Beware:
    Snowflake FLOAT is always 64 bits; SQL Server FLOAT(n<=24) is 32."""

    kind: Literal["float_type"] = "float_type"
    bits: Literal[16, 32, 64] = 64
    layout: Literal["ieee", "bfloat"] = "ieee"

    @model_validator(mode="after")
    def _check(self) -> "FloatType":
        if self.layout == "bfloat" and self.bits != 16:
            raise ValueError("bfloat layout is 16 bits")
        return self

    @property
    def canonical_id(self) -> str:
        return "bfloat16" if self.layout == "bfloat" else f"float{self.bits}"

    def render(self) -> str:
        return self.canonical_id


class StringType(TypeBase):
    """Character text. Fixed (CHAR, blank-padded) or varying, bounded or
    unbounded (``length=None``: TEXT, STRING, VARCHAR(MAX)). ``charset=None``
    means Unicode, the canonical default. The collation is part of the type.

    AI fill-in guidance: CHAR(n) -> fixed with length; VARCHAR(n) -> length;
    TEXT/STRING -> no length. Set length_unit to bytes when the engine counts
    bytes (Redshift, MySQL row limits, Oracle VARCHAR2 BYTE)."""

    kind: Literal["string_type"] = "string_type"
    length: int | None = Field(default=None, ge=1)
    fixed: bool = False
    length_unit: Literal["characters", "bytes"] = "characters"
    charset: str | None = Field(default=None, description="None = Unicode. e.g. latin1, ascii, cp1252.")
    collation: Collation | None = None
    untyped_literal: bool = Field(default=False, description="A quoted literal on an engine that types it from context "
                                  "(Postgres 'unknown'): it joins with a date, number ... as that type. Never set on a column.")

    @model_validator(mode="after")
    def _check(self) -> "StringType":
        if self.fixed and self.length is None:
            raise ValueError("a fixed-length string needs a length")
        return self

    @property
    def canonical_id(self) -> str:
        if self.fixed:
            return "char"
        return "string" if self.length is None else "varchar"

    def render(self) -> str:
        base = self.canonical_id if self.length is None else f"{self.canonical_id}({self.length}{' bytes' if self.length_unit == 'bytes' else ''})"
        if self.charset:
            base += f" charset {self.charset}"
        if self.collation and self.collation.name:
            base += f" collate '{self.collation.name}'"
        return base


class BinaryType(TypeBase):
    """Bytes (BINARY, VARBINARY, BLOB, BYTEA) or bit strings (BIT(n), VARBIT).

    AI fill-in guidance: length in bytes for binary, in bits when unit is bits.
    SQL Server BIT and MySQL BOOL are booleans, not bit strings."""

    kind: Literal["binary_type"] = "binary_type"
    length: int | None = Field(default=None, ge=1)
    fixed: bool = False
    unit: Literal["bytes", "bits"] = "bytes"

    @model_validator(mode="after")
    def _check(self) -> "BinaryType":
        if self.fixed and self.length is None:
            raise ValueError("a fixed-length binary needs a length")
        return self

    @property
    def canonical_id(self) -> str:
        if self.unit == "bits":
            return "bit" if self.fixed else "varbit"
        if self.fixed:
            return "binary"
        return "bytes" if self.length is None else "varbinary"

    def render(self) -> str:
        return self.canonical_id if self.length is None else f"{self.canonical_id}({self.length})"


class TimeType(TypeBase):
    """A time of day with ``precision`` fractional-second digits (0-12). With a
    time zone it carries an offset (Postgres timetz), which is rarely useful.

    AI fill-in guidance: precision from TIME(p); None means engine default."""

    kind: Literal["time_type"] = "time_type"
    precision: int | None = Field(default=None, ge=0, le=12)
    with_time_zone: bool = False

    @property
    def canonical_id(self) -> str:
        return "time_tz" if self.with_time_zone else "time"

    def render(self) -> str:
        p = "" if self.precision is None else f"({self.precision})"
        return f"time{p}{' with time zone' if self.with_time_zone else ''}"


class TimestampType(TypeBase):
    """A date plus time of day. ``time_zone`` says what the value means (see
    TimeZoneSemantics); it is a parameter, not a subclass, because all three
    are timestamps that convert into each other, but only with a time zone
    supplied by context (so the conversions are 'contextual', not safe).

    AI fill-in guidance: decide time_zone from the engine type's meaning, not
    its name: Postgres timestamptz -> instant; Snowflake TIMESTAMP_TZ -> offset;
    BigQuery DATETIME -> wall_clock; BigQuery TIMESTAMP -> instant."""

    kind: Literal["timestamp_type"] = "timestamp_type"
    precision: int | None = Field(default=None, ge=0, le=12)
    time_zone: TimeZoneSemantics = TimeZoneSemantics.wall_clock

    @property
    def canonical_id(self) -> str:
        return {TimeZoneSemantics.wall_clock: "timestamp", TimeZoneSemantics.instant: "timestamp_ltz",
                TimeZoneSemantics.offset: "timestamp_tz"}[self.time_zone]

    @property
    def effective_precision(self) -> int:
        return DEFAULT_TEMPORAL_PRECISION if self.precision is None else self.precision

    def render(self) -> str:
        p = "" if self.precision is None else f"({self.precision})"
        suffix = {TimeZoneSemantics.wall_clock: "", TimeZoneSemantics.instant: " with local time zone",
                  TimeZoneSemantics.offset: " with time zone"}[self.time_zone]
        return f"timestamp{p}{suffix}"


IntervalUnit = Literal["year", "month", "day", "hour", "minute", "second"]


class IntervalType(TypeBase):
    """A span of time. ``fields`` picks the ANSI class; ``start_unit`` and
    ``end_unit`` hold a qualifier such as DAY TO SECOND; ``precision`` is the
    fractional-second digits.

    AI fill-in guidance: INTERVAL YEAR TO MONTH -> year_month; DAY TO SECOND ->
    day_time; a bare INTERVAL in Postgres/DuckDB/BigQuery -> mixed."""

    kind: Literal["interval_type"] = "interval_type"
    fields: IntervalFields = IntervalFields.mixed
    start_unit: IntervalUnit | None = None
    end_unit: IntervalUnit | None = None
    precision: int | None = Field(default=None, ge=0, le=9)

    @model_validator(mode="after")
    def _check(self) -> "IntervalType":
        ym = {"year", "month"}
        for u in (self.start_unit, self.end_unit):
            if u is None:
                continue
            if self.fields == IntervalFields.year_month and u not in ym:
                raise ValueError(f"{u} is not a year-month unit")
            if self.fields == IntervalFields.day_time and u in ym:
                raise ValueError(f"{u} is not a day-time unit")
        return self

    @property
    def canonical_id(self) -> str:
        return {IntervalFields.year_month: "interval_ym", IntervalFields.day_time: "interval_dt",
                IntervalFields.mixed: "interval"}[self.fields]

    def render(self) -> str:
        if self.fields == IntervalFields.mixed:
            return "interval"
        start = self.start_unit or ("year" if self.fields == IntervalFields.year_month else "day")
        end = self.end_unit or ("month" if self.fields == IntervalFields.year_month else "second")
        p = f"({self.precision})" if self.precision is not None and end == "second" else ""
        return f"interval {start} to {end}{p}"


class ArrayType(TypeBase):
    """An ordered list of elements of one type (composition). ``dimension`` fixes
    the length (DuckDB ARRAY[n]); None means variable length (LIST).

    AI fill-in guidance: element is a full type; set element_nullable false only
    when the source says elements cannot be NULL (Spark containsNull=false)."""

    kind: Literal["array_type"] = "array_type"
    element: "DataType"
    element_nullable: bool = True
    dimension: int | None = Field(default=None, ge=1)

    @property
    def canonical_id(self) -> str:
        return "array"

    def children(self) -> tuple["DataType", ...]:
        return (self.element,)

    def render(self) -> str:
        nn = " not null" if not self.element_nullable else ""
        dim = f", {self.dimension}" if self.dimension else ""
        return f"array<{self.element.render()}{nn}{dim}>"


class StructField(_Value):
    """One named field of a struct, with its own nullability and comment."""

    kind: Literal["struct_field"] = "struct_field"
    name: str
    data_type: "DataType"
    nullable: bool = True
    description: str | None = None


class StructType(TypeBase):
    """A record of named, ordered fields (STRUCT, ROW, Tuple, OBJECT(...)).

    AI fill-in guidance: keep field order as declared; names are unique."""

    kind: Literal["struct_type"] = "struct_type"
    fields: tuple[StructField, ...] = Field(min_length=1)

    @field_validator("fields")
    @classmethod
    def _unique(cls, v: tuple[StructField, ...]) -> tuple[StructField, ...]:
        names = [f.name.lower() for f in v]
        if len(names) != len(set(names)):
            raise ValueError("struct field names must be unique")
        return v

    @property
    def canonical_id(self) -> str:
        return "struct"

    def children(self) -> tuple["DataType", ...]:
        return tuple(f.data_type for f in self.fields)

    def render(self) -> str:
        parts = [f"{_quote_field(f.name)}: {f.data_type.render()}{'' if f.nullable else ' not null'}" for f in self.fields]
        return f"struct<{', '.join(parts)}>"


class MapType(TypeBase):
    """Keys to values (composition). Fixes the v2 gap where a map had no value
    type (round-2 tester T07).

    AI fill-in guidance: key and value are full types; keys are never NULL."""

    kind: Literal["map_type"] = "map_type"
    key: "DataType"
    value: "DataType"
    value_nullable: bool = True

    @property
    def canonical_id(self) -> str:
        return "map"

    def children(self) -> tuple["DataType", ...]:
        return (self.key, self.value)

    def render(self) -> str:
        return f"map<{self.key.render()}, {self.value.render()}{'' if self.value_nullable else ' not null'}>"


class SpatialType(TypeBase):
    """Geometry (planar) or geography (spheroid), optionally restricted to a shape
    and a spatial reference system (SRID).

    AI fill-in guidance: GEOGRAPHY in BigQuery/Snowflake -> geography, SRID 4326."""

    kind: Literal["spatial_type"] = "spatial_type"
    model: SpatialModel = SpatialModel.geometry
    shape: SpatialShape = SpatialShape.any
    srid: int | None = None

    @property
    def canonical_id(self) -> str:
        return self.model.value

    def render(self) -> str:
        args = [] if self.shape == SpatialShape.any else [self.shape.value]
        if self.srid is not None:
            args.append(str(self.srid))
        return self.model.value + (f"({', '.join(args)})" if args else "")


class EnumType(TypeBase):
    """A closed set of labels in declaration order (which is also sort order in
    Postgres, MySQL and DuckDB).

    AI fill-in guidance: list the labels exactly; if the engine has no enum,
    keep the labels here and let the engine mapping emulate it."""

    kind: Literal["enum_type"] = "enum_type"
    values: tuple[str, ...] = Field(min_length=1)

    @field_validator("values")
    @classmethod
    def _unique(cls, v: tuple[str, ...]) -> tuple[str, ...]:
        if len(v) != len(set(v)):
            raise ValueError("enum labels must be unique")
        return v

    @property
    def canonical_id(self) -> str:
        return "enum"

    def render(self) -> str:
        return "enum(" + ", ".join("'" + x.replace("'", "''") + "'" for x in self.values) + ")"


class RangeType(TypeBase):
    """A range (or set of ranges, ``multi``) over an orderable element type:
    Postgres int4range/tstzrange, BigQuery RANGE<DATE>.

    AI fill-in guidance: element is the bound type (date, timestamp, int64 ...)."""

    kind: Literal["range_type"] = "range_type"
    element: "DataType"
    multi: bool = False

    @property
    def canonical_id(self) -> str:
        return "multirange" if self.multi else "range"

    def children(self) -> tuple["DataType", ...]:
        return (self.element,)

    def render(self) -> str:
        return f"{self.canonical_id}<{self.element.render()}>"


class VectorType(TypeBase):
    """A fixed-dimension numeric vector for embeddings (Snowflake VECTOR,
    pgvector, Oracle VECTOR, SQL Server vector). Kept apart from ArrayType
    because engines store, index and compare it differently (distance functions).

    AI fill-in guidance: element float32 unless stated; dimension is required."""

    kind: Literal["vector_type"] = "vector_type"
    element: Union[FloatType, IntegerType] = Field(default_factory=lambda: FloatType(bits=32))
    dimension: int = Field(ge=1, le=65536)

    @property
    def canonical_id(self) -> str:
        return "vector"

    def children(self) -> tuple["DataType", ...]:
        return (self.element,)

    def render(self) -> str:
        return f"vector<{self.element.render()}, {self.dimension}>"


class OpaqueType(TypeBase):
    """A vendor type with no canonical meaning (Postgres tsvector, SQL Server
    hierarchyid, ClickHouse AggregateFunction state, Oracle ROWID). Kept as
    written so adapters round-trip it; ``closest`` is the canonical type to use
    when the value must leave its engine. Every use counts as a coverage gap.

    AI fill-in guidance: native_name exactly as declared; closest if a sensible
    conversion exists (hierarchyid -> string)."""

    kind: Literal["opaque_type"] = "opaque_type"
    engine: str
    native_name: str
    closest: "DataType | None" = None

    @property
    def canonical_id(self) -> str:
        return "opaque"

    def children(self) -> tuple["DataType", ...]:
        return () if self.closest is None else (self.closest,)

    def render(self) -> str:
        return f"opaque({self.engine}, '{self.native_name}')"


def _coerce_text(value: Any) -> Any:
    """Accept the canonical text shorthand anywhere a DataType is expected."""
    if isinstance(value, str):
        return parse_type(value)
    return value


DataType = Annotated[
    Union[SimpleType, IntegerType, DecimalType, FloatType, StringType, BinaryType, TimeType, TimestampType,
          IntervalType, ArrayType, StructType, MapType, SpatialType, EnumType, RangeType, VectorType, OpaqueType],
    Field(discriminator="kind"),
    BeforeValidator(_coerce_text),
]
SHAPE_CLASSES: tuple[type[TypeBase], ...] = (
    SimpleType, IntegerType, DecimalType, FloatType, StringType, BinaryType, TimeType, TimestampType,
    IntervalType, ArrayType, StructType, MapType, SpatialType, EnumType, RangeType, VectorType, OpaqueType,
)

for _cls in (ArrayType, StructField, StructType, MapType, RangeType, OpaqueType):
    _cls.model_rebuild()


def _quote_field(name: str) -> str:
    return name if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", name) else '"' + name.replace('"', '""') + '"'


# ---------------------------------------------------------------------------
# Canonical text parser: "decimal(18,2)", "array<struct<a: int32, b: string>>"

_INT_RE = re.compile(r"(u?)int(8|16|32|64|128|256)$")
_SIMPLE = set(SimpleTypeName.__args__)  # type: ignore[attr-defined]


class TypeSyntaxError(ValueError):
    """The text is not a canonical type spelling (see ``parse_type``)."""


class _Scanner:
    """Splits a type spelling into words, numbers, quoted strings and symbols
    for ``parse_type``."""

    TOKEN = re.compile(r"\s*(?:(?P<str>'(?:[^']|'')*')|(?P<qid>\"(?:[^\"]|\"\")*\")|(?P<num>\d+)|(?P<word>[A-Za-z_][A-Za-z0-9_]*)|(?P<sym>[<>(),:\[\]]))")

    def __init__(self, text: str):
        self.text = text
        self.toks: list[tuple[str, str]] = []
        pos = 0
        while pos < len(text):
            if text[pos:].strip() == "":
                break
            m = self.TOKEN.match(text, pos)
            if not m:
                raise TypeSyntaxError(f"cannot read type text at {text[pos:]!r}")
            kind = m.lastgroup or ""
            self.toks.append((kind, m.group(kind)))
            pos = m.end()
        self.i = 0

    def peek(self, offset: int = 0) -> tuple[str, str] | None:
        j = self.i + offset
        return self.toks[j] if j < len(self.toks) else None

    def word(self, *options: str) -> bool:
        t = self.peek()
        if t and t[0] == "word" and t[1].lower() in options:
            self.i += 1
            return True
        return False

    def sym(self, s: str) -> bool:
        t = self.peek()
        if t and t[0] == "sym" and t[1] == s:
            self.i += 1
            return True
        return False

    def expect_sym(self, s: str) -> None:
        if not self.sym(s):
            raise TypeSyntaxError(f"expected {s!r} in {self.text!r}")

    def take(self) -> tuple[str, str]:
        t = self.peek()
        if t is None:
            raise TypeSyntaxError(f"unexpected end of {self.text!r}")
        self.i += 1
        return t

    def number(self) -> int:
        k, v = self.take()
        if k != "num":
            raise TypeSyntaxError(f"expected a number in {self.text!r}, got {v!r}")
        return int(v)


def parse_type(text: str) -> TypeBase:
    """Parse the canonical type text. Inverse of ``render()``.

    Grammar (case-insensitive): boolean | int8..int256 | uint8..uint256 |
    decimal[(p[,s])] | decfloat[(p)] | float16 | bfloat16 | float32 | float64 |
    char(n) | varchar(n [bytes]) | string, each optionally followed by
    ``charset x`` and ``collate 'name'`` | binary(n) | varbinary(n) | bytes |
    bit(n) | varbit[(n)] | date | time[(p)] [with time zone] |
    timestamp[(p)] [with local time zone | with time zone] |
    interval [year to month | day to second[(p)] | <unit> [to <unit>]] |
    array<T [not null][, n]> | struct<name: T [not null], ...> |
    map<K, V [not null]> | range<T> | multirange<T> | vector<T, n> |
    geometry[(shape][, srid])] | geography[...] | enum('a', 'b') |
    opaque(engine, 'native') | uuid | json | xml | variant | inet | cidr |
    macaddr | macaddr8 | ipv4 | ipv6 | null | unknown.
    Aliases accepted: int, integer, bigint, smallint, tinyint, double, real,
    float, text, numeric, bool, timestamptz, timestamp_ntz/ltz/tz, datetime.
    """
    sc = _Scanner(text)
    result = _parse(sc)
    if sc.peek() is not None:
        raise TypeSyntaxError(f"unexpected {sc.peek()[1]!r} after type in {text!r}")  # type: ignore[index]
    return result


_ALIASES = {
    "int": "int32", "integer": "int32", "bigint": "int64", "smallint": "int16", "tinyint": "int8", "hugeint": "int128",
    "double": "float64", "real": "float32", "float": "float64", "text": "string", "numeric": "decimal", "bool": "boolean",
    "timestamptz": "timestamp_ltz", "timestamp_ntz": "timestamp", "datetime": "timestamp", "bytea": "bytes", "blob": "bytes",
}


def _opt_args(sc: _Scanner) -> list[int]:
    args: list[int] = []
    if sc.sym("("):
        args.append(sc.number())
        while sc.sym(","):
            args.append(sc.number())
        sc.expect_sym(")")
    return args


def _parse(sc: _Scanner) -> TypeBase:
    kind, raw = sc.take()
    if kind != "word":
        raise TypeSyntaxError(f"expected a type name in {sc.text!r}, got {raw!r}")
    name = raw.lower()
    name = _ALIASES.get(name, name)
    m = _INT_RE.match(name)
    if m:
        return IntegerType(bits=int(m.group(2)), signed=not m.group(1))
    if name in ("float16", "float32", "float64"):
        return FloatType(bits=int(name[5:]))
    if name == "bfloat16":
        return FloatType(bits=16, layout="bfloat")
    if name in ("decimal", "decfloat"):
        args = _opt_args(sc)
        if name == "decfloat":
            return DecimalType(floating=True, precision=args[0] if args else None)
        return DecimalType(precision=args[0] if args else None, scale=(args[1] if len(args) > 1 else (0 if args else None)))
    if name in ("char", "varchar", "string"):
        length, unit = None, "characters"
        if sc.sym("("):
            length = sc.number()
            if sc.word("bytes"):
                unit = "bytes"
            elif sc.word("characters", "chars"):
                unit = "characters"
            sc.expect_sym(")")
        charset = collation = None
        while True:
            if sc.word("charset"):
                charset = sc.take()[1]
            elif sc.word("collate"):
                _k, v = sc.take()
                collation = Collation(name=v.strip("'\"").replace("''", "'"))
            else:
                break
        return StringType(length=length, fixed=name == "char", length_unit=unit, charset=charset, collation=collation)
    if name in ("binary", "varbinary", "bytes", "bit", "varbit"):
        args = _opt_args(sc)
        n = args[0] if args else None
        if name == "binary" and n is None:
            n = 1
        if name == "bit" and n is None:
            n = 1
        return BinaryType(length=n, fixed=name in ("binary", "bit"), unit="bits" if name in ("bit", "varbit") else "bytes")
    if name == "time" or name == "time_tz":
        args = _opt_args(sc)
        tz = name == "time_tz"
        if sc.word("with"):
            sc.word("time") or _fail(sc)
            sc.word("zone") or _fail(sc)
            tz = True
        elif sc.word("without"):
            sc.word("time"); sc.word("zone")
        return TimeType(precision=args[0] if args else None, with_time_zone=tz)
    if name in ("timestamp", "timestamp_ltz", "timestamp_tz"):
        args = _opt_args(sc)
        tz = {"timestamp": TimeZoneSemantics.wall_clock, "timestamp_ltz": TimeZoneSemantics.instant,
              "timestamp_tz": TimeZoneSemantics.offset}[name]
        if sc.word("with"):
            if sc.word("local"):
                tz = TimeZoneSemantics.instant
            else:
                tz = TimeZoneSemantics.offset
            sc.word("time") or _fail(sc)
            sc.word("zone") or _fail(sc)
        elif sc.word("without"):
            sc.word("time"); sc.word("zone")
            tz = TimeZoneSemantics.wall_clock
        return TimestampType(precision=args[0] if args else None, time_zone=tz)
    if name in ("interval", "interval_ym", "interval_dt"):
        if name == "interval_ym":
            return IntervalType(fields=IntervalFields.year_month)
        if name == "interval_dt":
            return IntervalType(fields=IntervalFields.day_time, precision=(_opt_args(sc) or [None])[0])
        units = ("year", "month", "day", "hour", "minute", "second")
        t = sc.peek()
        if t and t[0] == "word" and t[1].lower() in units:
            start = sc.take()[1].lower()
            p = _opt_args(sc) if start == "second" else []
            end = start
            if sc.word("to"):
                end = sc.take()[1].lower()
                p = _opt_args(sc) if end == "second" else p
            fields = IntervalFields.year_month if start in ("year", "month") else IntervalFields.day_time
            return IntervalType(fields=fields, start_unit=start, end_unit=end, precision=p[0] if p else None)  # type: ignore[arg-type]
        return IntervalType()
    if name == "array":
        sc.expect_sym("<")
        el = _parse(sc)
        nullable = not _not_null(sc)
        dim = None
        if sc.sym(","):
            dim = sc.number()
        sc.expect_sym(">")
        return ArrayType(element=el, element_nullable=nullable, dimension=dim)
    if name in ("struct", "row"):
        sc.expect_sym("<")
        fields = []
        while True:
            k, v = sc.take()
            fname = v[1:-1].replace('""', '"') if k == "qid" else v
            sc.sym(":")
            ft = _parse(sc)
            fields.append(StructField(name=fname, data_type=ft, nullable=not _not_null(sc)))
            if not sc.sym(","):
                break
        sc.expect_sym(">")
        return StructType(fields=tuple(fields))
    if name == "map":
        sc.expect_sym("<")
        k = _parse(sc)
        sc.expect_sym(",")
        v = _parse(sc)
        nullable = not _not_null(sc)
        sc.expect_sym(">")
        return MapType(key=k, value=v, value_nullable=nullable)
    if name in ("range", "multirange"):
        sc.expect_sym("<")
        el = _parse(sc)
        sc.expect_sym(">")
        return RangeType(element=el, multi=name == "multirange")
    if name == "vector":
        sc.expect_sym("<")
        el = _parse(sc)
        sc.expect_sym(",")
        dim = sc.number()
        sc.expect_sym(">")
        if not isinstance(el, (FloatType, IntegerType)):
            raise TypeSyntaxError("vector elements are numeric")
        return VectorType(element=el, dimension=dim)
    if name in ("geometry", "geography"):
        shape, srid = SpatialShape.any, None
        if sc.sym("("):
            while True:
                k, v = sc.take()
                if k == "num":
                    srid = int(v)
                else:
                    shape = SpatialShape(v.lower())
                if not sc.sym(","):
                    break
            sc.expect_sym(")")
        return SpatialType(model=SpatialModel(name), shape=shape, srid=srid)
    if name == "enum":
        sc.expect_sym("(")
        vals = []
        while True:
            k, v = sc.take()
            if k != "str":
                raise TypeSyntaxError("enum labels are quoted strings")
            vals.append(v[1:-1].replace("''", "'"))
            if not sc.sym(","):
                break
        sc.expect_sym(")")
        return EnumType(values=tuple(vals))
    if name == "opaque":
        sc.expect_sym("(")
        engine = sc.take()[1]
        sc.expect_sym(",")
        native = sc.take()[1].strip("'").replace("''", "'")
        sc.expect_sym(")")
        return OpaqueType(engine=engine, native_name=native)
    if name in _SIMPLE:
        return SimpleType(name=name)  # type: ignore[arg-type]
    raise TypeSyntaxError(f"unknown canonical type {raw!r}")


def _fail(sc: _Scanner) -> bool:
    raise TypeSyntaxError(f"malformed type text {sc.text!r}")


def _not_null(sc: _Scanner) -> bool:
    if sc.word("not"):
        if not sc.word("null"):
            _fail(sc)
        return True
    return False


# ---------------------------------------------------------------------------
# Type catalog (Type Object registry loaded from data/types.yaml)


class CanonicalTypeSpec(ModelElement):
    """One entry of the canonical type catalog: what the type is, which family
    it belongs to and why, its parameters, and how it behaves in comparisons.
    Stored once and shared by every column of that type; type expressions
    point at it by ``canonical_id``.

    AI fill-in guidance: add an entry only for a genuinely new kind of value
    that every engine could in principle hold; vendor-only types are OpaqueType."""

    kind: Literal["canonical_type_spec"] = "canonical_type_spec"
    id: str
    title: str
    family: TypeFamily
    shape: str = Field(description="kind of the shape class, e.g. integer_type.")
    why_family: str
    parameters: tuple[str, ...] = ()
    description: str
    comparable: bool = True
    orderable: bool = True
    groupable: bool = True
    example: str | None = Field(default=None, description="Canonical text example.")
    ansi: str | None = Field(default=None, description="ISO/ANSI SQL name, if the standard has one.")


class FamilySpec(ModelElement):
    """One node of the type family tree (data/types.yaml ``families``): its
    id and a plain description of what values of that family have in common."""

    kind: Literal["type_family_spec"] = "type_family_spec"
    id: TypeFamily
    description: str


class TypeCatalog:
    """Registry of canonical type specs. Loaded once from data/types.yaml."""

    def __init__(self, families: Iterable[FamilySpec], specs: Iterable[CanonicalTypeSpec]):
        self.families = {f.id: f for f in families}
        self.specs: dict[str, CanonicalTypeSpec] = {}
        for s in specs:
            if s.id in self.specs:
                raise ValueError(f"duplicate canonical type id {s.id}")
            self.specs[s.id] = s
        shapes = {c.model_fields["kind"].default for c in SHAPE_CLASSES}
        for s in self.specs.values():
            if s.shape not in shapes:
                raise ValueError(f"{s.id}: unknown shape {s.shape}")
            if s.example:
                parsed = parse_type(s.example)
                if parsed.canonical_id != s.id:
                    raise ValueError(f"{s.id}: example {s.example!r} parses as {parsed.canonical_id}")
        missing = set(TypeFamily) - set(self.families)
        if missing:
            raise ValueError(f"families without a description: {sorted(m.value for m in missing)}")

    def spec(self, type_id: str) -> CanonicalTypeSpec:
        try:
            return self.specs[type_id]
        except KeyError:
            raise KeyError(f"unknown canonical type id {type_id!r}") from None

    def ids(self) -> list[str]:
        return list(self.specs)

    @classmethod
    def load(cls, path: Path | None = None) -> "TypeCatalog":
        raw = yaml.safe_load((path or DATA_DIR / "types.yaml").read_text())
        fams = [FamilySpec(id=k, description=v) for k, v in raw["families"].items()]
        specs = [CanonicalTypeSpec(id=k, **v) for k, v in raw["types"].items()]
        return cls(fams, specs)


@lru_cache(maxsize=1)
def type_catalog() -> TypeCatalog:
    return TypeCatalog.load()


# ---------------------------------------------------------------------------
# Coercion order and least upper bound


@closed_enum
class CastSafety(str, Enum):
    """How an implicit conversion behaves.

    identity: same type. safe: every value survives unchanged. lossy: allowed
    implicitly by SQL engines but values may change (int64 -> float64 rounds,
    precision caps). contextual: the result depends on something outside the
    value, such as the session's settings. Example: comparing a plain
    timestamp with a timestamp with time zone reads the plain one in the
    session's TIMEZONE, so the same query gives different answers in Jakarta
    and in London; a quoted literal typed from context ('2024-01-01' used as a
    date) depends on its text being a valid date.
    """

    identity = "identity"
    safe = "safe"
    lossy = "lossy"
    contextual = "contextual"


_RANK = {CastSafety.identity: 0, CastSafety.safe: 1, CastSafety.lossy: 2, CastSafety.contextual: 3}


def _worst(*s: CastSafety) -> CastSafety:
    return max(s, key=_RANK.__getitem__)


class Coercion(_Value):
    """Result of combining types: the result type, how safe the conversion of
    the inputs is, and why."""

    kind: Literal["type_coercion"] = "type_coercion"
    result: DataType
    safety: CastSafety
    reasons: tuple[str, ...] = ()


class NoCommonType(TypeError):
    """No type holds the values of all the inputs (for example a number and a
    date, or VALUES rows of different widths), so SQL would reject the query."""


def _tz_rank(tz: TimeZoneSemantics) -> int:
    return {TimeZoneSemantics.wall_clock: 0, TimeZoneSemantics.instant: 1, TimeZoneSemantics.offset: 2}[tz]


def _p(x: int | None) -> int:
    return DEFAULT_TEMPORAL_PRECISION if x is None else x


def _len_ok(n1: int | None, n2: int | None) -> bool:
    return n2 is None or (n1 is not None and n2 >= n1)


def coercion(a: TypeBase, b: TypeBase) -> CastSafety | None:
    """Implicit conversion of a value of type ``a`` into type ``b``: its safety,
    or None when SQL would need an explicit CAST. ``widens(a, b)`` is the
    reflexive-transitive 'safe' part of this relation."""
    if a == b:
        return CastSafety.identity
    if isinstance(a, SimpleType) and a.name == "null":
        return CastSafety.safe
    if isinstance(a, SimpleType) and a.name == "unknown":
        return CastSafety.contextual
    if isinstance(a, StringType) and a.untyped_literal and not isinstance(b, (StringType, OpaqueType)):
        return CastSafety.contextual
    if isinstance(b, SimpleType) and b.name == "variant":
        if isinstance(a, (OpaqueType,)) or (isinstance(a, SimpleType) and a.name == "unknown"):
            return None
        return CastSafety.safe
    if isinstance(a, IntegerType):
        if isinstance(b, IntegerType):
            if a.signed == b.signed and b.bits >= a.bits:
                return CastSafety.safe
            if not a.signed and b.signed and b.bits > a.bits:
                return CastSafety.safe
            return CastSafety.lossy
        if isinstance(b, DecimalType):
            if b.precision is None or b.precision - (0 if b.floating else b.effective_scale) >= a.digits:
                return CastSafety.safe
            return CastSafety.lossy
        if isinstance(b, FloatType):
            mantissa = {16: 11, 32: 24, 64: 53}[b.bits] if b.layout == "ieee" else 8
            needed = a.bits - (1 if a.signed else 0)
            return CastSafety.safe if needed <= mantissa else CastSafety.lossy
        return None
    if isinstance(a, DecimalType):
        if isinstance(b, DecimalType):
            if b.floating:
                if b.precision is None:
                    return CastSafety.safe
                return CastSafety.safe if a.precision is not None and a.precision <= b.precision else CastSafety.lossy
            if a.floating:
                return CastSafety.lossy
            if b.precision is None:
                return CastSafety.safe
            if a.precision is None:
                return CastSafety.lossy
            if (b.integer_digits or 0) >= (a.integer_digits or 0) and b.effective_scale >= a.effective_scale:
                return CastSafety.safe
            return CastSafety.lossy
        if isinstance(b, FloatType):
            return CastSafety.lossy
        if isinstance(b, IntegerType):
            return None
        return None
    if isinstance(a, FloatType):
        if isinstance(b, FloatType):
            if a.layout == b.layout and b.bits >= a.bits:
                return CastSafety.safe
            if b.bits > a.bits:  # 16-bit (either layout) into float32/64
                return CastSafety.safe
            return CastSafety.lossy
        if isinstance(b, DecimalType):
            return None
        return None
    if isinstance(a, StringType) and isinstance(b, StringType):
        ok = True
        if a.length_unit == b.length_unit:
            ok = _len_ok(a.length, b.length)
        else:
            ok = b.length is None
        if b.fixed and not (a.fixed and a.length == b.length):
            ok = False  # padding changes the value
        if b.charset is not None and b.charset != a.charset:
            return CastSafety.lossy
        if b.collation is not None and b.collation != a.collation:
            return CastSafety.contextual
        return CastSafety.safe if ok else CastSafety.lossy
    if isinstance(a, EnumType):
        if isinstance(b, StringType) and not b.fixed:
            return CastSafety.safe if _len_ok(max(len(v) for v in a.values), b.length) else CastSafety.lossy
        if isinstance(b, EnumType):
            pos = [b.values.index(v) for v in a.values if v in b.values]
            if len(pos) == len(a.values) and pos == sorted(pos):
                return CastSafety.safe
            return CastSafety.lossy
        return None
    if isinstance(a, BinaryType) and isinstance(b, BinaryType):
        if a.unit != b.unit:
            return None
        ok = _len_ok(a.length, b.length) and not (b.fixed and not (a.fixed and a.length == b.length))
        return CastSafety.safe if ok else CastSafety.lossy
    if isinstance(a, SimpleType) and a.name == "date":
        if isinstance(b, TimestampType):
            return CastSafety.safe if b.time_zone == TimeZoneSemantics.wall_clock else CastSafety.contextual
        return None
    if isinstance(a, TimestampType) and isinstance(b, TimestampType):
        if a.time_zone != b.time_zone:
            return CastSafety.contextual
        return CastSafety.safe if b.precision is None and a.precision is None or _p(b.precision) >= _p(a.precision) else CastSafety.lossy
    if isinstance(a, TimestampType) and isinstance(b, SimpleType) and b.name == "date":
        return None  # truncation needs an explicit CAST in the canonical model
    if isinstance(a, TimeType) and isinstance(b, TimeType):
        if a.with_time_zone != b.with_time_zone:
            return CastSafety.contextual
        return CastSafety.safe if _p(b.precision) >= _p(a.precision) else CastSafety.lossy
    if isinstance(a, IntervalType) and isinstance(b, IntervalType):
        if a.fields == b.fields or b.fields == IntervalFields.mixed:
            return CastSafety.safe if _p(b.precision) >= _p(a.precision) else CastSafety.lossy
        return None
    if isinstance(a, SimpleType) and isinstance(b, SimpleType):
        safe_pairs = {("json", "variant"), ("cidr", "inet"), ("ipv4", "inet"), ("ipv6", "inet"), ("macaddr", "macaddr8"),
                      ("ipv4", "ipv6")}
        if (a.name, b.name) in safe_pairs:
            return CastSafety.safe
        return None
    if isinstance(a, ArrayType) and isinstance(b, ArrayType):
        if b.dimension is not None and a.dimension != b.dimension:
            return None
        inner = coercion(a.element, b.element)
        if inner is None:
            return None
        if a.element_nullable and not b.element_nullable:
            inner = _worst(inner, CastSafety.lossy)
        return _worst(CastSafety.safe, inner)
    if isinstance(a, VectorType):
        if isinstance(b, VectorType) and a.dimension == b.dimension:
            inner = coercion(a.element, b.element)
            return None if inner is None else _worst(CastSafety.safe, inner)
        if isinstance(b, ArrayType) and b.dimension in (None, a.dimension):
            inner = coercion(a.element, b.element)
            return None if inner is None else _worst(CastSafety.safe, inner)
        return None
    if isinstance(a, StructType) and isinstance(b, StructType):
        if [f.name.lower() for f in a.fields] != [f.name.lower() for f in b.fields]:
            return None
        worst = CastSafety.safe
        for fa, fb in zip(a.fields, b.fields):
            inner = coercion(fa.data_type, fb.data_type)
            if inner is None:
                return None
            if fa.nullable and not fb.nullable:
                inner = _worst(inner, CastSafety.lossy)
            worst = _worst(worst, inner)
        return worst
    if isinstance(a, MapType) and isinstance(b, MapType):
        k, v = coercion(a.key, b.key), coercion(a.value, b.value)
        if k is None or v is None:
            return None
        res = _worst(CastSafety.safe, k, v)
        if a.value_nullable and not b.value_nullable:
            res = _worst(res, CastSafety.lossy)
        return res
    if isinstance(a, RangeType) and isinstance(b, RangeType):
        if a.multi and not b.multi:
            return None
        inner = coercion(a.element, b.element)
        return None if inner is None else _worst(CastSafety.safe, inner)
    if isinstance(a, SpatialType) and isinstance(b, SpatialType):
        if a.model != b.model:
            return None
        if b.srid is not None and a.srid != b.srid:
            return CastSafety.contextual
        if b.shape != SpatialShape.any and a.shape != b.shape:
            return None
        return CastSafety.safe
    return None


def widens(a: TypeBase, b: TypeBase) -> bool:
    """True when every value of ``a`` converts implicitly and unchanged to ``b``."""
    return coercion(a, b) in (CastSafety.identity, CastSafety.safe)


def common_supertype(*types: TypeBase, max_decimal_precision: int = DEFAULT_MAX_DECIMAL_PRECISION,
                     allow_variant: bool = False, decimal_overflow: str = "reduce_scale") -> Coercion:
    """Result type of UNION, CASE, COALESCE, GREATEST, IN lists: the smallest
    type every input fits into (in lattice terms, their least upper bound or
    "join"; nothing to do with a SQL JOIN), with a safety rating and reasons.

    ``max_decimal_precision`` is the engine cap (38 for most, 76 for BigQuery
    BIGNUMERIC and ClickHouse, 65 for MySQL, 1000 for Postgres).
    ``decimal_overflow`` says what happens when a decimal result needs more
    digits than the cap: ``reduce_scale`` keeps the integer digits and drops
    fraction digits (SQL Server), ``keep_scale`` keeps the fraction digits and
    the query fails at run time if a value does not fit (Snowflake).
    ``allow_variant`` makes VARIANT the result for otherwise incompatible types
    (Snowflake and Databricks semi-structured behaviour); without it, SQL
    needs an explicit cast and ``NoCommonType`` is raised.

    A NULL literal fits every type, so it never changes the result; a typed
    NULL (``CAST(NULL AS int)``) is simply that type. A quoted literal marked
    ``untyped_literal`` takes the other side's type (Postgres)."""
    if not types:
        raise ValueError("common_supertype needs at least one type")
    acc = Coercion(result=types[0], safety=CastSafety.identity)
    for t in types[1:]:
        step = _join(acc.result, t, max_decimal_precision, allow_variant, decimal_overflow)
        acc = Coercion(result=step.result, safety=_worst(acc.safety, step.safety), reasons=acc.reasons + step.reasons)
    if isinstance(acc.result, StringType) and acc.result.untyped_literal:
        acc = Coercion(result=acc.result.model_copy(update={"untyped_literal": False}), safety=acc.safety,
                       reasons=acc.reasons + ("only untyped literals: the result is text",))
    return acc


def common_row_type(*rows: Iterable[TypeBase], max_decimal_precision: int = DEFAULT_MAX_DECIMAL_PRECISION,
                    allow_variant: bool = False, decimal_overflow: str = "reduce_scale") -> tuple[Coercion, ...]:
    """Column types of a VALUES list or of the arms of a UNION / INTERSECT /
    EXCEPT: column by column, the smallest type every row's value fits into.
    Rows of different widths are an error (SQL rejects them). A column that
    holds only untyped NULLs stays ``null``; engines then choose a type
    themselves (Postgres text, most others integer), so the reason says so."""
    rows_t = [tuple(r) for r in rows]
    if not rows_t:
        raise ValueError("common_row_type needs at least one row")
    widths = {len(r) for r in rows_t}
    if len(widths) != 1:
        raise NoCommonType(f"rows have different numbers of columns: {sorted(widths)}")
    out = []
    for col in zip(*rows_t):
        c = common_supertype(*col, max_decimal_precision=max_decimal_precision, allow_variant=allow_variant,
                             decimal_overflow=decimal_overflow)
        if isinstance(c.result, SimpleType) and c.result.name == "null":
            c = Coercion(result=c.result, safety=c.safety,
                         reasons=c.reasons + ("only untyped NULLs: the engine picks the column type; add a CAST",))
        out.append(c)
    return tuple(out)


def _c(result: TypeBase, a: TypeBase, b: TypeBase, *reasons: str) -> Coercion:
    sa, sb = coercion(a, result), coercion(b, result)
    safety = _worst(sa or CastSafety.lossy, sb or CastSafety.lossy)
    return Coercion(result=result, safety=safety, reasons=tuple(r for r in reasons if r))


def _decimal_join(a: DecimalType, b: DecimalType, cap: int, overflow: str = "reduce_scale") -> tuple[DecimalType, str]:
    if a.floating or b.floating:
        precs = [x.precision for x in (a, b)]
        p = None if None in precs else max(precs)  # type: ignore[type-var]
        return DecimalType(floating=True, precision=p), ""
    if a.precision is None or b.precision is None:
        return DecimalType(), ""
    s = max(a.effective_scale, b.effective_scale)
    ip = max(a.integer_digits or 0, b.integer_digits or 0)
    p = ip + s
    if p <= cap:
        return DecimalType(precision=p, scale=s), ""
    if overflow == "keep_scale":
        s2 = min(s, cap - 1)
        return DecimalType(precision=cap, scale=s2), (f"decimal precision {p} exceeds the cap {cap}; scale {s2} kept, "
                                                      f"values with more than {cap - s2} integer digits fail at run time")
    if ip >= cap:
        return DecimalType(precision=cap, scale=0), f"decimal precision {p} exceeds the cap {cap}; integer digits may overflow"
    return DecimalType(precision=cap, scale=cap - ip), f"decimal precision {p} exceeds the cap {cap}; scale reduced to {cap - ip}"


def _join(a: TypeBase, b: TypeBase, cap: int, allow_variant: bool, overflow: str = "reduce_scale") -> Coercion:
    if a == b:
        return Coercion(result=a, safety=CastSafety.identity)
    for x, y in ((a, b), (b, a)):
        if isinstance(x, SimpleType) and x.name == "null":
            return Coercion(result=y, safety=CastSafety.safe)
        if isinstance(x, StringType) and x.untyped_literal and not isinstance(y, (StringType, OpaqueType)) and not (
                isinstance(y, SimpleType) and y.name in ("unknown", "null")):
            return Coercion(result=y, safety=CastSafety.contextual,
                            reasons=(f"the quoted literal takes the type {y.render()} from context; its text must be a valid {y.render()}",))
        if isinstance(x, SimpleType) and x.name == "unknown":
            return Coercion(result=x, safety=CastSafety.contextual, reasons=("type not yet inferred",))
        if isinstance(x, SimpleType) and x.name == "variant" and coercion(y, x):
            return Coercion(result=x, safety=CastSafety.safe)
    # least upper bound: when one side already widens to the other, the other is the join
    if widens(a, b):
        return Coercion(result=b, safety=CastSafety.safe)
    if widens(b, a):
        return Coercion(result=a, safety=CastSafety.safe)
    # numeric
    if isinstance(a, (IntegerType, DecimalType, FloatType)) and isinstance(b, (IntegerType, DecimalType, FloatType)):
        return _numeric_join(a, b, cap, overflow)
    if isinstance(a, StringType) and isinstance(b, StringType):
        reasons = []
        if a.fixed and b.fixed and a.length == b.length and a.length_unit == b.length_unit:
            fixed, length = True, a.length
        else:
            fixed = False
            length = None if (a.length is None or b.length is None or a.length_unit != b.length_unit) else max(a.length, b.length)
        unit = a.length_unit if a.length_unit == b.length_unit else "characters"
        charset = a.charset if a.charset == b.charset else None
        if a.collation is None or b.collation is None or a.collation == b.collation:
            coll = a.collation or b.collation
        else:
            coll = None
            reasons.append("collations differ; an explicit COLLATE decides how results compare")
        res = StringType(length=length, fixed=fixed, length_unit=unit, charset=charset, collation=coll)
        out = _c(res, a, b, *reasons)
        if reasons:
            out = Coercion(result=res, safety=CastSafety.contextual, reasons=out.reasons)
        return out
    if isinstance(a, EnumType) or isinstance(b, EnumType):
        if isinstance(a, EnumType) and isinstance(b, EnumType):
            merged = EnumType(values=a.values + tuple(v for v in b.values if v not in a.values))
            if widens(a, merged) and widens(b, merged):
                return _c(merged, a, b)
            return _c(StringType(), a, b, "enum label orders disagree; result is a string")
        e, other = (a, b) if isinstance(a, EnumType) else (b, a)
        if isinstance(other, StringType):
            n = None if other.length is None else max(other.length, max(len(v) for v in e.values))
            return _c(StringType(length=n), a, b)
    if isinstance(a, BinaryType) and isinstance(b, BinaryType) and a.unit == b.unit:
        if a.fixed and b.fixed and a.length == b.length:
            return _c(a, a, b)
        n = None if a.length is None or b.length is None else max(a.length, b.length)
        return _c(BinaryType(length=n, unit=a.unit), a, b)
    temporal = (TimestampType, )
    if isinstance(a, SimpleType) and a.name == "date" and isinstance(b, temporal):
        return _c(b, a, b, "" if b.time_zone == TimeZoneSemantics.wall_clock else "date read as midnight in the session time zone")
    if isinstance(b, SimpleType) and b.name == "date" and isinstance(a, temporal):
        return _join(b, a, cap, allow_variant, overflow)
    if isinstance(a, TimestampType) and isinstance(b, TimestampType):
        tz = a.time_zone if _tz_rank(a.time_zone) >= _tz_rank(b.time_zone) else b.time_zone
        p = None if a.precision is None and b.precision is None else max(_p(a.precision), _p(b.precision))
        reason = "" if a.time_zone == b.time_zone else f"mixing {a.time_zone.value} and {b.time_zone.value} timestamps uses the session time zone"
        return _c(TimestampType(precision=p, time_zone=tz), a, b, reason)
    if isinstance(a, TimeType) and isinstance(b, TimeType):
        p = None if a.precision is None and b.precision is None else max(_p(a.precision), _p(b.precision))
        return _c(TimeType(precision=p, with_time_zone=a.with_time_zone or b.with_time_zone), a, b)
    if isinstance(a, IntervalType) and isinstance(b, IntervalType):
        p = None if a.precision is None and b.precision is None else max(_p(a.precision), _p(b.precision))
        if a.fields == b.fields:
            res = IntervalType(fields=a.fields, precision=p,
                               start_unit=a.start_unit if a.start_unit == b.start_unit else None,
                               end_unit=a.end_unit if a.end_unit == b.end_unit else None)
        else:
            res = IntervalType(precision=p)
        return _c(res, a, b)
    if isinstance(a, SimpleType) and isinstance(b, SimpleType):
        tops = {frozenset({"cidr", "inet"}): "inet", frozenset({"ipv4", "inet"}): "inet", frozenset({"ipv6", "inet"}): "inet",
                frozenset({"ipv4", "ipv6"}): "ipv6", frozenset({"macaddr", "macaddr8"}): "macaddr8",
                frozenset({"json", "variant"}): "variant"}
        top = tops.get(frozenset({a.name, b.name}))
        if top:
            return _c(SimpleType(name=top), a, b)  # type: ignore[arg-type]
    if isinstance(a, (ArrayType, VectorType)) and isinstance(b, (ArrayType, VectorType)):
        if isinstance(a, VectorType) and isinstance(b, VectorType) and a.dimension == b.dimension:
            el = _numeric_join(a.element, b.element, cap, overflow)
            if isinstance(el.result, (FloatType, IntegerType)):
                return _c(VectorType(element=el.result, dimension=a.dimension), a, b, *el.reasons)
        ea = a.element
        eb = b.element
        el = _join(ea, eb, cap, allow_variant, overflow)
        da = a.dimension
        db = b.dimension
        dim = da if da == db else None
        nullable = getattr(a, "element_nullable", False) or getattr(b, "element_nullable", False)
        return _c(ArrayType(element=el.result, element_nullable=nullable, dimension=dim), a, b, *el.reasons)
    if isinstance(a, StructType) and isinstance(b, StructType):
        if [f.name.lower() for f in a.fields] == [f.name.lower() for f in b.fields]:
            fields, reasons = [], []
            for fa, fb in zip(a.fields, b.fields):
                j = _join(fa.data_type, fb.data_type, cap, allow_variant, overflow)
                reasons += list(j.reasons)
                fields.append(StructField(name=fa.name, data_type=j.result, nullable=fa.nullable or fb.nullable))
            return _c(StructType(fields=tuple(fields)), a, b, *reasons)
    if isinstance(a, MapType) and isinstance(b, MapType):
        k = _join(a.key, b.key, cap, allow_variant, overflow)
        v = _join(a.value, b.value, cap, allow_variant, overflow)
        return _c(MapType(key=k.result, value=v.result, value_nullable=a.value_nullable or b.value_nullable), a, b, *(k.reasons + v.reasons))
    if isinstance(a, RangeType) and isinstance(b, RangeType):
        el = _join(a.element, b.element, cap, allow_variant, overflow)
        return _c(RangeType(element=el.result, multi=a.multi or b.multi), a, b, *el.reasons)
    if isinstance(a, SpatialType) and isinstance(b, SpatialType) and a.model == b.model:
        srid = a.srid if a.srid == b.srid else None
        shape = a.shape if a.shape == b.shape else SpatialShape.any
        return _c(SpatialType(model=a.model, shape=shape, srid=srid), a, b,
                  "" if a.srid == b.srid else "spatial reference systems differ")
    if allow_variant:
        res = SimpleType(name="variant")
        if coercion(a, res) and coercion(b, res):
            return Coercion(result=res, safety=CastSafety.safe, reasons=(f"{a.render()} and {b.render()} meet only in variant",))
    raise NoCommonType(f"no implicit common type for {a.render()} and {b.render()}; an explicit CAST is required")


def _numeric_join(a: TypeBase, b: TypeBase, cap: int, overflow: str = "reduce_scale") -> Coercion:
    if isinstance(a, IntegerType) and isinstance(b, IntegerType):
        if a.signed == b.signed:
            return _c(a if a.bits >= b.bits else b, a, b)
        u, s = (a, b) if not a.signed else (b, a)
        if s.bits > u.bits:
            return _c(s, a, b)
        if u.bits < 256:
            return _c(IntegerType(bits=u.bits * 2, signed=True), a, b)  # type: ignore[arg-type]
        dec = DecimalType(precision=min(u.digits, cap), scale=0)
        return _c(dec, a, b, "" if u.digits <= cap else f"needs {u.digits} digits; cap is {cap}")
    if isinstance(a, FloatType) or isinstance(b, FloatType):
        f = a if isinstance(a, FloatType) else b
        other = b if f is a else a
        if isinstance(other, FloatType):
            if other.layout != f.layout and other.bits == f.bits == 16:
                return _c(FloatType(bits=32), a, b)
            return _c(f if f.bits >= other.bits else other, a, b)
        for candidate in (FloatType(bits=32), FloatType(bits=64)):
            if candidate.bits >= f.bits and widens(other, candidate):
                return _c(candidate, a, b)
        return _c(FloatType(bits=64), a, b, f"{other.render()} to float64 may round")
    da = a if isinstance(a, DecimalType) else DecimalType(precision=a.digits, scale=0)  # type: ignore[union-attr]
    db = b if isinstance(b, DecimalType) else DecimalType(precision=b.digits, scale=0)  # type: ignore[union-attr]
    res, reason = _decimal_join(da, db, cap, overflow)
    return _c(res, a, b, reason)


def comparable(a: TypeBase, b: TypeBase) -> bool:
    """Can values of these types be compared with = without an explicit cast?"""
    for t in (a, b):
        if not type_catalog().spec(t.canonical_id).comparable:
            return False
    try:
        common_supertype(a, b)
        return True
    except NoCommonType:
        return False


def orderable(t: TypeBase) -> bool:
    """Can values of this type be sorted (ORDER BY, MIN/MAX, range bounds)?"""
    spec = type_catalog().spec(t.canonical_id)
    if not spec.orderable:
        return False
    return all(orderable(c) for c in t.children()) if isinstance(t, (ArrayType, StructType)) else True


# ---------------------------------------------------------------------------
# Function result types: how argument types decide a result type (one small
# class per rule, chosen by the function's signature)


class FixedReturn(_Value):
    """The routine always returns this type (COUNT -> int64 canonically)."""

    kind: Literal["fixed_return"] = "fixed_return"
    data_type: DataType


class SameAsArgument(_Value):
    """Returns the type of one argument (MIN, MAX, ANY_VALUE, LAG)."""

    kind: Literal["same_as_argument"] = "same_as_argument"
    argument: int = 0


class CommonSupertypeOf(_Value):
    """Returns the smallest type that all (or the chosen) arguments fit into,
    as ``common_supertype`` computes it (COALESCE, GREATEST, CASE)."""

    kind: Literal["common_supertype_of"] = "common_supertype_of"
    arguments: tuple[int, ...] = Field(default=(), description="Empty = all arguments.")


class ArrayOfArgument(_Value):
    """Returns an array of one argument's type (ARRAY_AGG)."""

    kind: Literal["array_of_argument"] = "array_of_argument"
    argument: int = 0


class AggregateResult(_Value):
    """The result depends on the aggregate and the engine: SUM(int32) is bigint
    in Postgres, int in SQL Server, hugeint in DuckDB. Resolved from the engine's
    ``aggregate_results`` table, or from the canonical defaults below."""

    kind: Literal["aggregate_result"] = "aggregate_result"
    function: Literal["sum", "avg", "count", "stddev", "variance", "median", "percentile_cont"]
    argument: int = 0


ReturnTypeRule = Annotated[Union[FixedReturn, SameAsArgument, CommonSupertypeOf, ArrayOfArgument, AggregateResult],
                           Field(discriminator="kind")]


def canonical_aggregate_result(function: str, arg: TypeBase | None) -> TypeBase:
    """Engine-neutral result types, chosen so no value overflows or truncates:
    SUM widens integers to int64 (int64 and larger to decimal), keeps decimal
    scale at precision 38; AVG of exact numbers is decimal(38, max(s, 6)); AVG
    of floats and all statistical aggregates are float64; COUNT is int64."""
    if function == "count":
        return IntegerType(bits=64)
    if arg is None:
        raise ValueError(f"{function} needs an argument type")
    if function == "sum":
        if isinstance(arg, IntegerType):
            return IntegerType(bits=64) if arg.bits < 64 and (arg.signed or arg.bits < 32) else DecimalType(precision=38, scale=0)
        if isinstance(arg, DecimalType):
            return arg if arg.floating or arg.precision is None else DecimalType(precision=max(38, arg.precision), scale=arg.effective_scale)
        if isinstance(arg, FloatType):
            return FloatType(bits=64)
        if isinstance(arg, IntervalType):
            return arg
    if function == "avg":
        if isinstance(arg, IntegerType):
            return DecimalType(precision=38, scale=6)
        if isinstance(arg, DecimalType):
            return arg if arg.floating or arg.precision is None else DecimalType(precision=38, scale=min(37, max(arg.effective_scale, 6)))
        if isinstance(arg, FloatType):
            return FloatType(bits=64)
        if isinstance(arg, IntervalType):
            return arg
    if function in ("stddev", "variance", "median", "percentile_cont"):
        if isinstance(arg, (IntegerType, DecimalType, FloatType)):
            return FloatType(bits=64)
        if function in ("median", "percentile_cont") and isinstance(arg, (TimestampType, IntervalType)) or (
                isinstance(arg, SimpleType) and arg.name == "date"):
            return arg
    raise NoCommonType(f"{function} is not defined for {arg.render()}")


AggregateTable = Callable[[str, TypeBase], TypeBase | None]


def resolve_return_type(rule: Any, args: tuple[TypeBase, ...], aggregate_table: AggregateTable | None = None,
                        max_decimal_precision: int = DEFAULT_MAX_DECIMAL_PRECISION) -> TypeBase:
    """Apply a ReturnTypeRule to argument types. ``aggregate_table`` is an
    engine's lookup (``EngineProfile.aggregate_result``); without it the
    canonical defaults apply."""
    if isinstance(rule, FixedReturn):
        return rule.data_type
    if isinstance(rule, SameAsArgument):
        return args[rule.argument]
    if isinstance(rule, ArrayOfArgument):
        return ArrayType(element=args[rule.argument])
    if isinstance(rule, CommonSupertypeOf):
        chosen = args if not rule.arguments else tuple(args[i] for i in rule.arguments)
        return common_supertype(*chosen, max_decimal_precision=max_decimal_precision).result
    if isinstance(rule, AggregateResult):
        arg = args[rule.argument] if args else None
        if aggregate_table is not None and arg is not None:
            found = aggregate_table(rule.function, arg)
            if found is not None:
                return found
        return canonical_aggregate_result(rule.function, arg)
    raise TypeError(f"not a return type rule: {rule!r}")


# ---------------------------------------------------------------------------
# Literals: exact type of a SQL literal lexeme (fixes "literals lose exact decimals")


def literal_type(lexeme: str, untyped_strings: bool = False) -> TypeBase:
    """ANSI type of a literal as written. ``1.10`` is decimal(3,2) (exact), not a
    float; ``1e3`` is float64; ``42`` is int32 or int64 by magnitude; quoted text
    is varchar(n); TRUE/FALSE boolean; NULL null; DATE '...' date; TIMESTAMP
    '...' timestamp. Keep the lexeme itself to keep the exact value.

    ``untyped_strings=True`` follows engines that type a quoted literal from
    where it is used (Postgres calls it ``unknown``; DuckDB and Snowflake cast
    it implicitly): the result is a varchar marked ``untyped_literal``, so
    ``COALESCE(order_date, '2024-01-01')`` is a date and ``SELECT 1 UNION
    SELECT '2'`` is an integer (``EngineProfile.literal_type`` sets the flag
    from the engine's ``string_literals``)."""
    s = lexeme.strip()
    up = s.upper()
    if up == "NULL":
        return SimpleType(name="null")
    if up in ("TRUE", "FALSE"):
        return SimpleType(name="boolean")
    if s.startswith("'") and s.endswith("'") and len(s) >= 2:
        return StringType(length=max(1, len(s[1:-1].replace("''", "'"))), untyped_literal=untyped_strings)
    m = re.fullmatch(r"(DATE|TIME|TIMESTAMP)\s+'(.*)'", s, re.IGNORECASE)
    if m:
        word, body = m.group(1).upper(), m.group(2)
        if word == "DATE":
            return SimpleType(name="date")
        frac = re.search(r"\.(\d+)", body)
        p = len(frac.group(1)) if frac else 0
        if word == "TIME":
            return TimeType(precision=p)
        has_tz = bool(re.search(r"(Z|[+-]\d{2}(:?\d{2})?)$", body.strip()))
        return TimestampType(precision=p, time_zone=TimeZoneSemantics.offset if has_tz else TimeZoneSemantics.wall_clock)
    if re.fullmatch(r"[+-]?\d+", s):
        v = int(s)
        if -2**31 <= v < 2**31:
            return IntegerType(bits=32)
        if -2**63 <= v < 2**63:
            return IntegerType(bits=64)
        return DecimalType(precision=len(s.lstrip("+-")), scale=0)
    if re.fullmatch(r"[+-]?(\d+\.\d*|\.\d+)", s):
        try:
            d = Decimal(s)
        except InvalidOperation:  # pragma: no cover
            raise TypeSyntaxError(lexeme)
        digits = s.lstrip("+-")
        int_part, _, frac = digits.partition(".")
        int_part = int_part.lstrip("0")
        scale = len(frac)
        precision = max(1, len(int_part) + scale)
        return DecimalType(precision=precision, scale=scale)
    if re.fullmatch(r"[+-]?(\d+\.?\d*|\.\d+)[eE][+-]?\d+", s):
        return FloatType(bits=64)
    raise TypeSyntaxError(f"not a literal: {lexeme!r}")


# ---------------------------------------------------------------------------
# Time-grain roll-up lattice: which periods roll up exactly into which
#
# The ONE table CAM uses to decide whether rows stored at one time grain can be
# summed (or otherwise aggregated) into a coarser grain. Engineering checks,
# the facade's "can this copy answer the query" rule and knowledge grain
# matching all call ``rolls_up_to`` / ``grain_relation``; no other module keeps
# its own table.
#
# "Rolls up" means exact nesting: every fine period lies inside exactly one
# coarse period. Days nest in weeks, months, quarters and years; weeks nest in
# ISO years (and in retail months, quarters and years of a 4-4-5 calendar with
# the same week start), but NOT in calendar months or calendar years, because a
# week can straddle 31 March / 1 April. Fiscal periods built from calendar
# months nest like calendar ones, shifted by the fiscal start month. Sub-day
# grains nest up to the day when both are read in the same time zone (a UTC
# hour does not nest in an India day, whose offset is +05:30).

TIME_GRAINS: tuple[str, ...] = (
    "nanosecond", "microsecond", "millisecond", "second", "minute", "hour", "day",
    "week", "iso_week", "month", "quarter", "half_year", "year", "iso_year", "decade", "century", "millennium",
    "fiscal_month", "fiscal_quarter", "fiscal_half_year", "fiscal_year",
    "retail_week", "retail_month", "retail_quarter", "retail_half_year", "retail_year",
)
"""Grain names the lattice knows: the standard time units plus ISO-week,
half-year, fiscal and retail (4-4-5, 4-5-4, 5-4-4) periods."""

_BASE_EDGES: tuple[tuple[str, str], ...] = (
    ("nanosecond", "microsecond"), ("microsecond", "millisecond"), ("millisecond", "second"), ("second", "minute"),
    ("minute", "hour"), ("hour", "day"),
    ("day", "week"), ("day", "iso_week"), ("day", "month"), ("day", "iso_year"), ("day", "retail_week"),
    ("iso_week", "iso_year"),
    ("month", "quarter"), ("quarter", "half_year"), ("half_year", "year"), ("year", "decade"), ("decade", "century"),
    ("century", "millennium"),
    ("month", "fiscal_month"), ("fiscal_month", "month"),          # a fiscal month IS a calendar month
    ("fiscal_month", "fiscal_quarter"), ("fiscal_quarter", "fiscal_half_year"), ("fiscal_half_year", "fiscal_year"),
    ("retail_week", "retail_month"), ("retail_month", "retail_quarter"), ("retail_quarter", "retail_half_year"),
    ("retail_half_year", "retail_year"),
)


class CalendarRules(_Value):
    """The calendar facts the roll-up lattice needs, when the caller has no
    ``semantic.Calendar`` (which has the same attribute names and may be passed
    instead): the fiscal year's first month, the first day of the week, and
    whether the retail periods follow a 4-4-5 style pattern.

    AI fill-in guidance: copy the fiscal start month from finance (April = 4);
    set calendar_kind to retail_445 / retail_454 / retail_544 for a retail
    calendar."""

    kind: Literal["calendar_rules"] = "calendar_rules"
    calendar_kind: Literal["gregorian", "iso", "fiscal", "retail_445", "retail_454", "retail_544"] = "gregorian"
    fiscal_year_start_month: int | None = Field(default=None, ge=1, le=12)
    week_start: Literal["monday", "sunday", "saturday"] = "monday"


def _grain_name(g: Any) -> str:
    """Grain name from a TimeUnit, a core.Grain (unit or custom reference), or text."""
    if g is None:
        raise ValueError("no grain")
    unit = getattr(g, "unit", None)
    if unit is not None and not isinstance(g, str):
        return unit.value if isinstance(unit, Enum) else str(unit)
    custom = getattr(g, "custom", None)
    if custom is not None:
        return getattr(custom, "ref", str(custom))
    return g.value if isinstance(g, Enum) else str(g)


def _lattice(calendar: Any) -> dict[str, set[str]]:
    edges = {n: set() for n in TIME_GRAINS}
    for a, b in _BASE_EDGES:
        edges[a].add(b)
    kind = getattr(calendar, "calendar_kind", None) if calendar is not None else None
    week_start = getattr(calendar, "week_start", None) if calendar is not None else None
    fstart = getattr(calendar, "fiscal_year_start_month", None) if calendar is not None else None
    # weeks: the generic week is the calendar's week; a Monday week is the ISO week
    if week_start == "monday":
        edges["week"].add("iso_week"); edges["iso_week"].add("week")
    if kind in ("retail_445", "retail_454", "retail_544"):
        edges["week"].add("retail_week"); edges["retail_week"].add("week")
        if week_start == "monday":
            edges["iso_week"].add("retail_week")
    # fiscal periods built from calendar months
    if fstart is not None:
        if fstart == 1:
            for x in ("quarter", "half_year", "year"):
                edges[x].add("fiscal_" + x); edges["fiscal_" + x].add(x)
        else:
            if fstart in (1, 4, 7, 10):
                edges["quarter"].add("fiscal_quarter"); edges["fiscal_quarter"].add("quarter")
            if fstart in (1, 7):
                edges["half_year"].add("fiscal_half_year"); edges["fiscal_half_year"].add("half_year")
    # custom grains of the calendar: built from a base unit, nest in nothing known
    for cg in getattr(calendar, "custom_grains", ()) or ():
        name, base = getattr(cg, "name", None), getattr(cg, "base", None)
        if name:
            edges.setdefault(name, set())
            if base is not None:
                edges.setdefault(_grain_name(base), set()).add(name)
    return edges


def rolls_up_to(fine: Any, coarse: Any, calendar: Any = None) -> bool:
    """True when every period of ``fine`` lies inside exactly one period of
    ``coarse``, so rows stored at ``fine`` can be aggregated to ``coarse``
    (for additive measures). A grain rolls up to itself.

    ``fine`` and ``coarse`` are TimeUnit values, ``core.Grain`` objects or
    names from ``TIME_GRAINS`` (or a custom grain named in ``calendar``).
    ``calendar`` (a ``CalendarRules`` or ``semantic.Calendar``) supplies the
    fiscal start month, the week start and the retail pattern; without it,
    only facts true for every calendar are used. Examples::

        rolls_up_to("day", "month")            -> True
        rolls_up_to("week", "month")           -> False  (a week can straddle two months)
        rolls_up_to("month", "fiscal_quarter") -> True   (fiscal quarters are whole months)
        rolls_up_to("quarter", "fiscal_year", CalendarRules(fiscal_year_start_month=4)) -> True
        rolls_up_to("quarter", "fiscal_year", CalendarRules(fiscal_year_start_month=2)) -> False
    """
    a, b = _grain_name(fine), _grain_name(coarse)
    if a == b:
        return True
    edges = _lattice(calendar)
    if a not in edges:
        return False
    seen, todo = {a}, [a]
    while todo:
        for nxt in edges.get(todo.pop(), ()):
            if nxt == b:
                return True
            if nxt not in seen:
                seen.add(nxt)
                todo.append(nxt)
    return False


GrainRelation = Literal["exact", "rollup", "coarser", "incompatible"]
"""How a stored grain compares with an asked grain (closed list):
exact (same periods), rollup (stored is finer and nests: aggregate up),
coarser (stored periods are bigger than asked: cannot be split),
incompatible (neither nests in the other, such as weeks and months)."""


def grain_relation(stored: Any, asked: Any, calendar: Any = None) -> GrainRelation:
    """Compare the grain rows are stored at with the grain a question asks
    for, using the one roll-up lattice. Weekly rows never answer a monthly
    question: that is ``incompatible``, not ``rollup``."""
    a, b = _grain_name(stored), _grain_name(asked)
    fwd, back = rolls_up_to(a, b, calendar), rolls_up_to(b, a, calendar)
    if fwd and back:
        return "exact"
    if fwd:
        return "rollup"
    if back:
        return "coarser"
    return "incompatible"


# ---------------------------------------------------------------------------
# v2 -> v3 migration of core.DataType dictionaries

V2_FAMILY_TO_V3: dict[str, str] = {"timestamp_tz": "timestamp", "uuid": "identifier", "geography": "spatial",
                                   "geometry": "spatial", "other": "opaque"}
"""v2 ``core.TypeFamily`` names that are not v3 ``TypeFamily`` names (the rest are equal)."""


def family_from_v2(name: Any) -> Any:
    """Map a v2 family name to the v3 family tree; other values pass through."""
    return V2_FAMILY_TO_V3.get(name, name) if isinstance(name, str) else name


def from_v2(data: dict[str, Any]) -> TypeBase:
    """Convert a v2 ``core.DataType`` dict ({family, precision, scale, length,
    element, key, members, native_name}) into a v3 type. v2 maps had no value
    type, so ``value`` (if a v2 writer smuggled one into extensions) or variant
    is used, and the caller should review the result."""
    fam = data.get("family")
    p, s, n = data.get("precision"), data.get("scale"), data.get("length")
    if fam == "boolean":
        return SimpleType(name="boolean")
    if fam == "integer":
        bits = {None: 32, 8: 8, 16: 16, 32: 32, 64: 64}.get(p, 64) if p in (None, 8, 16, 32, 64) else 64
        return IntegerType(bits=bits)  # type: ignore[arg-type]
    if fam == "decimal":
        return DecimalType(precision=p, scale=s if p is not None else None)
    if fam == "float":
        return FloatType(bits=32 if p is not None and p <= 24 else 64)
    if fam == "string":
        return StringType(length=n)
    if fam == "binary":
        return BinaryType(length=n)
    if fam == "date":
        return SimpleType(name="date")
    if fam == "time":
        return TimeType(precision=p)
    if fam == "timestamp":
        return TimestampType(precision=p)
    if fam == "timestamp_tz":
        # v2 did not say whether the zone is kept; Postgres-style instant is the common case
        return TimestampType(precision=p, time_zone=TimeZoneSemantics.instant)
    if fam == "interval":
        return IntervalType()
    if fam in ("uuid", "json", "variant", "null", "unknown"):
        return SimpleType(name=fam)  # type: ignore[arg-type]
    if fam == "geography":
        return SpatialType(model=SpatialModel.geography, srid=4326)
    if fam == "array":
        el = data.get("element")
        return ArrayType(element=from_v2(el) if el else SimpleType(name="variant"))
    if fam == "map":
        k = data.get("key")
        v = data.get("value")
        return MapType(key=from_v2(k) if k else StringType(), value=from_v2(v) if v else SimpleType(name="variant"))
    if fam == "struct":
        members = data.get("members") or ()
        if not members:
            return MapType(key=StringType(), value=SimpleType(name="variant"))
        return StructType(fields=tuple(StructField(name=m["name"], data_type=from_v2(m["data_type"])) for m in members))
    raise ValueError(f"unknown v2 family {fam!r}")


__all__ = [
    "TypeFamily", "FAMILY_PARENT", "family_is_a", "TimeZoneSemantics", "IntervalFields", "LengthUnit", "SpatialModel",
    "SpatialShape", "Collation", "PhysicalUnit", "CurrencyUnit", "UnitOfMeasure", "TypeBase", "SimpleType",
    "IntegerType", "DecimalType", "FloatType", "StringType", "BinaryType", "TimeType", "TimestampType", "IntervalType",
    "ArrayType", "StructField", "StructType", "MapType", "SpatialType", "EnumType", "RangeType", "VectorType",
    "OpaqueType", "DataType", "SHAPE_CLASSES", "parse_type", "TypeSyntaxError", "CanonicalTypeSpec", "TypeCatalog",
    "type_catalog", "CastSafety", "Coercion", "NoCommonType", "coercion", "widens", "common_supertype", "comparable",
    "orderable", "FixedReturn", "SameAsArgument", "CommonSupertypeOf", "ArrayOfArgument", "AggregateResult",
    "ReturnTypeRule", "canonical_aggregate_result", "resolve_return_type", "literal_type", "from_v2",
    "common_row_type", "TIME_GRAINS", "CalendarRules", "rolls_up_to", "grain_relation", "GrainRelation",
    "V2_FAMILY_TO_V3", "family_from_v2",
]
