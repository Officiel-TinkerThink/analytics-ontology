"""Engines: what a data source *is* and how it spells canonical types.

An ``EngineProfile`` is a data object (one YAML file per engine under
``data/engines/``), not a class per vendor. It carries the SQL dialect, the
type mapping in both directions, capabilities, identifier and NULL-ordering
rules, string comparison and time-zone behaviour, aggregate result types, and
the *names* of connection properties. It never carries secrets: a connection
points at an external secret by reference (``SecretRef``).

Design in brief (full table: notes/decisions_TYPES.md, D-ENG-*):

* Registry of data (``EngineRegistry``) plus a small open enum of well-known ids
  (``WellKnownEngine``). A new engine is a new YAML file or a ``register()``
  call; no code change. ``based_on`` lets a profile inherit another (Spark from
  Databricks) and override parts.
* Type mapping rules are ordered and conditional (``when``); the first rule
  that matches a canonical type wins. Each states a quality: exact, widened,
  emulated, lossy or none. ``none`` names a canonical *fallback* that is mapped
  again (Chain of Responsibility), so every canonical type reaches some native
  type and the caller learns what was lost and why.
* Reading native type text back (``read_native``/``from_native``) tries the
  aliases and exact rules first, then the emulated and lossy rules, and records
  their quality and reason on the reading (``NativeReading``), so SQL Server
  UNIQUEIDENTIFIER reads as uuid "emulated", not as an unknown type. A widened
  rule is read only when it names its reading, because a wider native type
  (SMALLINT) must not read back as the narrower canonical type (int8). A word
  no rule or alias knows stays opaque; nothing guesses a family.
* Facts about engines go out of date. Each profile lists the documentation
  pages it was checked against and when (``verified_against``); facts not
  confirmed from a page are listed in ``unverified``. Re-check them on a
  schedule (``EngineProfile.needs_recheck``).
* Facts that depend on the product version (SQL Server VECTOR only from 2025,
  Databricks GEOMETRY from Runtime 17.1) carry ``since`` on the mapping rule or
  capability; ``EngineProfile.at_version("2025")`` gives the profile as of that
  release.
"""
from __future__ import annotations

import re
from enum import Enum
from functools import lru_cache
from pathlib import Path
from typing import Any, Callable, Iterable, Literal

import yaml
from pydantic import Field, field_validator, model_validator

from datetime import date

from .core import FrozenDict, ModelElement, closed_enum
from .types import (
    DATA_DIR, Coercion, DataType, DecimalType, EnumType, IntegerType, MapType, OpaqueType, SpatialShape, StructType,
    TypeBase, TypeFamily, common_supertype, family_is_a, literal_type, parse_type, type_catalog,
)

try:
    from .core import ValueObject as _Value
except ImportError:  # pragma: no cover
    _Value = ModelElement  # type: ignore[misc,assignment]

ENGINE_DIR = DATA_DIR / "engines"


# ---------------------------------------------------------------------------
# Small enums


@closed_enum
class WellKnownEngine(str, Enum):
    """Ids of the engine profiles shipped with CAM. The enum itself is closed
    (it lists exactly the files in ``data/engines``), but an engine id in a
    document is plain text: any id works once a profile with that id is
    registered, so a new engine is a new YAML file, not a code change."""

    snowflake = "snowflake"
    bigquery = "bigquery"
    postgres = "postgres"
    databricks = "databricks"
    spark = "spark"
    sqlserver = "sqlserver"
    oracle = "oracle"
    mysql = "mysql"
    redshift = "redshift"
    duckdb = "duckdb"
    clickhouse = "clickhouse"


@closed_enum
class MappingQuality(str, Enum):
    """How faithfully a native type holds a canonical type, best first.

    exact: same values and behaviour; reads back as the same canonical type.
    widened: holds every value but is a larger type (int8 -> SMALLINT); reads
      back as the larger canonical type.
    emulated: holds every value in a different kind of type whose behaviour
      differs (boolean as BIT, uuid as CHAR(36), struct as JSON).
    lossy: some values or meaning are lost (nanoseconds truncated, offset dropped,
      range limited).
    none: the engine has no such type; a fallback canonical type is used.

    Read ``NativeMapping.effective_quality`` as well as ``quality``: when a
    fallback is used, or a child type of an array or struct maps badly, the
    values actually stored can be worse off than the outer rule says. For
    example timestamp with time zone on MySQL has quality none (no such type)
    and effective quality lossy (the offset is dropped)."""

    exact = "exact"
    widened = "widened"
    emulated = "emulated"
    lossy = "lossy"
    none = "none"


_Q_RANK = {MappingQuality.exact: 0, MappingQuality.widened: 1, MappingQuality.emulated: 2,
           MappingQuality.lossy: 3, MappingQuality.none: 4}


def worst_quality(*qs: MappingQuality) -> MappingQuality:
    return max(qs, key=_Q_RANK.__getitem__) if qs else MappingQuality.exact


@closed_enum
class StorageModel(str, Enum):
    """How rows are laid out on disk: row by row (good for single-row writes,
    OLTP), column by column (good for scanning a few columns of many rows,
    analytics), or both. Affects cost and speed, never meaning."""

    row = "row"
    columnar = "columnar"
    hybrid = "hybrid"


@closed_enum
class CaseFolding(str, Enum):
    """What happens to an unquoted identifier: folded to upper (Snowflake,
    Oracle), to lower (Postgres, Redshift), or kept and compared
    case-insensitively (BigQuery columns, Databricks, DuckDB, SQL Server under a
    CI collation), or kept and compared case-sensitively (ClickHouse)."""

    upper = "upper"
    lower = "lower"
    insensitive = "insensitive"
    sensitive = "sensitive"


@closed_enum
class NullOrdering(str, Enum):
    """Where NULLs sort when ORDER BY says nothing.

    nulls_high: NULL is larger than every value (last in ASC, first in DESC).
    nulls_low: NULL is smaller (first in ASC, last in DESC).
    nulls_last / nulls_first: same place in both directions."""

    nulls_high = "nulls_high"
    nulls_low = "nulls_low"
    nulls_last = "nulls_last"
    nulls_first = "nulls_first"


@closed_enum
class Capability(str, Enum):
    """SQL features a planner or renderer must know an engine has, such as
    QUALIFY (filter on a window function result) or ASOF joins (match each row
    to the latest earlier row of another table). Closed: a profile may only
    name capabilities listed here, so a typo is caught; adding one is a small
    code change plus a row in every profile."""

    qualify = "qualify"
    pivot = "pivot"
    unpivot = "unpivot"
    lateral_join = "lateral_join"
    asof_join = "asof_join"
    match_recognize = "match_recognize"
    semi_structured_access = "semi_structured_access"
    unnest = "unnest"
    grouping_sets = "grouping_sets"
    rollup = "rollup"
    cube = "cube"
    filter_clause = "filter_clause"
    groups_frame = "groups_frame"
    range_frame_interval = "range_frame_interval"
    window_functions = "window_functions"
    recursive_cte = "recursive_cte"
    merge = "merge"
    time_travel = "time_travel"
    distinct_on = "distinct_on"
    ilike = "ilike"
    nulls_first_last = "nulls_first_last"
    returning = "returning"
    materialized_view = "materialized_view"


@closed_enum
class Support(str, Enum):
    """Whether an engine has a capability: yes, partial (with limits named in
    the note), no, or unknown (the profile does not say). ``unknown`` is not
    ``no``: a planner should treat it as "check before relying on it"."""

    yes = "yes"
    partial = "partial"
    no = "no"
    unknown = "unknown"


def _version_key(v: str | None) -> tuple[int, ...] | None:
    """Comparable key of a product version: '2025' -> (2025,), '17.1' -> (17, 1),
    '23ai' -> (23,). None when the text has no number."""
    if v is None:
        return None
    nums = re.findall(r"\d+", str(v))
    return tuple(int(n) for n in nums) if nums else None


def version_at_least(version: str | None, since: str | None) -> bool:
    """True when ``version`` is ``since`` or later. An unknown profile version
    counts as the newest release (every rule applies)."""
    if since is None:
        return True
    a, b = _version_key(version), _version_key(since)
    if a is None or b is None:
        return True
    return a >= b


# ---------------------------------------------------------------------------
# Template mini-language used by mapping rules
#   {name}          a parameter of the canonical type (precision, scale, length, srid, dimension ...)
#   {name|6}        ... with a default when the parameter is unset
#   {length*4}      ... multiplied (Redshift VARCHAR counts bytes)
#   {element} {key} {value}  a child type, rendered for the same engine
#   {fields}        struct fields, each rendered with the profile's struct_field template
#   {values} / {values_numbered}  enum labels 'a', 'b' / 'a' = 1, 'b' = 2
#   {shape}         spatial shape upper-case (GEOMETRY when any)
#   [ ... ]         optional group: rendered only when every placeholder inside is set

_PH = re.compile(r"\{([a-z_]+)(?:\*(\d+))?(?:\|([^}]*))?\}")
_CHILD = {"element", "key", "value"}


def _param(t: TypeBase, name: str) -> Any:
    if name == "scale" and isinstance(t, DecimalType):
        return t.effective_scale if t.precision is not None else None
    if name == "element_id":
        el = getattr(t, "element", None)
        return el.canonical_id if el is not None else None
    if name == "label_length":
        vals = getattr(t, "values", None)
        return max(1, max(len(v) for v in vals)) if isinstance(vals, tuple) and vals else None
    if name == "value_count":
        vals = getattr(t, "values", None)
        return len(vals) if isinstance(vals, tuple) else None
    if name == "shape":
        sh = getattr(t, "shape", None)
        return None if sh is None else sh.value
    v = getattr(t, name, None)
    if isinstance(v, Enum):
        return v.value
    if isinstance(v, TypeBase):
        return v.render()
    return v


_NOT_WRAPPABLE = {"array", "map", "struct", "json", "variant"}


def render_template(template: str, t: TypeBase, child: Callable[[TypeBase], str],
                    struct_field: str = "{name} {type}", nullable_wrapper: str | None = None) -> str:
    """Fill a mapping template for type ``t``; ``child`` renders child types."""

    def fill(part: str) -> str | None:
        out, pos = [], 0
        for m in _PH.finditer(part):
            out.append(part[pos:m.start()])
            pos = m.end()
            name, mult, default = m.group(1), m.group(2), m.group(3)
            if name in _CHILD:
                c = getattr(t, name, None)
                if c is None:
                    return None
                out.append(child(c))
            elif name == "fields":
                assert isinstance(t, StructType)
                parts = []
                for f in t.fields:
                    ft = child(f.data_type)
                    if nullable_wrapper and f.nullable and f.data_type.canonical_id not in _NOT_WRAPPABLE:
                        ft = nullable_wrapper.format(type=ft)
                    parts.append(struct_field.format(name=_ident(f.name), type=ft))
                out.append(", ".join(parts))
            elif name == "values":
                out.append(", ".join("'" + v.replace("'", "''") + "'" for v in t.values))  # type: ignore[attr-defined]
            elif name == "values_numbered":
                out.append(", ".join(f"'{v}' = {i}" for i, v in enumerate(t.values, 1)))  # type: ignore[attr-defined]
            elif name == "shape":
                v = _param(t, "shape")
                if v is None:
                    return None
                out.append({"any": "GEOMETRY", "collection": "GEOMETRYCOLLECTION"}.get(v, v.upper()))
            else:
                v = _param(t, name)
                if v is None:
                    if default is None:
                        return None
                    v = default
                if mult:
                    v = int(v) * int(mult)
                out.append(str(v))
        out.append(part[pos:])
        return "".join(out)

    # optional groups (not nested)
    def opt(m: re.Match[str]) -> str:
        r = fill(m.group(1))
        return "" if r is None else r

    body = _mark_optional(template)
    while "\x01" in body:
        body = re.sub(r"\x01([^\x01\x02]*)\x02", opt, body)
    r = fill(body)
    if r is None:
        raise ValueError(f"template {template!r} needs a parameter that {t.render()} does not set")
    return r


def _ident(name: str) -> str:
    return name if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", name) else '"' + name.replace('"', '""') + '"'


_COND = re.compile(r"^\s*([a-z_]+)\s*(<=|>=|==|!=|<|>| is not | is )\s*(.+?)\s*$")


def eval_condition(cond: str | None, t: TypeBase) -> bool:
    """Evaluate a rule condition: clauses ``param op value`` joined by ``and``
    and ``or`` (and binds tighter). ``is null`` / ``is not null`` test unset
    parameters; numbers compare numerically, everything else as text."""
    if not cond:
        return True
    for alt in re.split(r"\s+or\s+", cond):
        if all(_clause(c, t) for c in re.split(r"\s+and\s+", alt)):
            return True
    return False


def _clause(clause: str, t: TypeBase) -> bool:
    m = _COND.match(clause)
    if not m:
        raise ValueError(f"bad condition {clause!r}")
    name, op, raw = m.group(1), m.group(2).strip(), m.group(3).strip()
    v = _param(t, name)
    if op in ("is", "is not"):
        if raw != "null":
            raise ValueError(f"only 'is null' / 'is not null' are allowed: {clause!r}")
        return (v is None) == (op == "is")
    if v is None:
        return False
    if isinstance(v, bool) or raw in ("true", "false"):
        res = str(v).lower() == raw
        return res if op == "==" else (not res if op == "!=" else False)
    if isinstance(v, (int, float)) and re.fullmatch(r"-?\d+", raw):
        x = int(raw)
        return {"<=": v <= x, ">=": v >= x, "<": v < x, ">": v > x, "==": v == x, "!=": v != x}[op]
    if op == "==":
        return str(v) == raw
    if op == "!=":
        return str(v) != raw
    raise ValueError(f"cannot compare {name} with {op} in {clause!r}")


# canonical templates used when reading a native type back into canonical text
CANONICAL_TEMPLATES: dict[str, str] = {
    "decimal": "decimal[({precision}[,{scale}])]", "decfloat": "decfloat[({precision})]",
    "char": "char({length})", "varchar": "varchar({length})", "binary": "binary({length})",
    "varbinary": "varbinary({length})", "bit": "bit({length})", "varbit": "varbit[({length})]",
    "time": "time[({precision})]", "time_tz": "time[({precision})] with time zone",
    "timestamp": "timestamp[({precision})]", "timestamp_ltz": "timestamp[({precision})] with local time zone",
    "timestamp_tz": "timestamp[({precision})] with time zone", "interval_ym": "interval year to month",
    "interval_dt": "interval day to second[({precision})]", "array": "array<{element}>",
    "struct": "struct<{fields}>", "map": "map<{key}, {value}>", "geometry": "geometry[({shape}, {srid})]",
    "geography": "geography[({shape}, {srid})]", "enum": "enum({values})", "range": "range<{element}>",
    "multirange": "multirange<{element}>", "vector": "vector<float32, {dimension}>",
}


# ---------------------------------------------------------------------------
# Profile parts


class TypeMappingRule(_Value):
    """One way to spell a canonical type on an engine. Rules for the same
    canonical id are tried in order; the first whose ``when`` holds is used.

    AI fill-in guidance: write ``native`` with placeholders ({precision},
    {scale}, {length}, {element} ...); set quality honestly and give the reason
    for anything but exact; for a type the engine lacks write no ``native`` but
    a ``fallback`` canonical type; add ``reads`` for other native spellings."""

    kind: Literal["type_mapping_rule"] = "type_mapping_rule"
    canonical: str = Field(description="Canonical type id from data/types.yaml.")
    native: str | None = Field(default=None, description="Native spelling template; empty when quality is none.")
    quality: MappingQuality = MappingQuality.exact
    when: str | None = Field(default=None, description="Condition on the canonical type's parameters.")
    reason: str | None = Field(default=None, description="Why the quality is not exact, or a note.")
    fallback: str | None = Field(default=None, description="Canonical type text (may use placeholders) used when the engine has no such type.")
    fallback_quality: MappingQuality = Field(default=MappingQuality.emulated, description="How well the fallback holds the values.")
    canonical_reading: str | None = Field(default=None, description="Canonical template for reading the native spelling back; default from CANONICAL_TEMPLATES.")
    reads: tuple[str, ...] = Field(default=(), description="Other native spellings read as this canonical type.")
    requires: str | None = Field(default=None, description="Extension or edition needed, e.g. PostGIS, pgvector.")
    readable: bool = Field(default=True, description="False when this spelling must not read back as this canonical type "
                           "because another rule's reading is the right one (Oracle SDO_GEOMETRY reads as geometry, not geography).")
    since: str | None = Field(default=None, description="First product version with this spelling, e.g. '2025' or '17.1'; "
                              "the rule is skipped for an older profile version (EngineProfile.at_version).")
    doc: str | None = None

    @model_validator(mode="after")
    def _check(self) -> "TypeMappingRule":
        if self.quality == MappingQuality.none:
            if self.native or not self.fallback:
                raise ValueError(f"{self.canonical}: a 'none' rule has no native spelling and needs a fallback")
        elif not self.native:
            raise ValueError(f"{self.canonical}: rule needs a native spelling (or quality none with a fallback)")
        if self.quality not in (MappingQuality.exact,) and not self.reason:
            raise ValueError(f"{self.canonical}: a {self.quality.value} mapping must say why (reason)")
        return self


class DefaultFallback(_Value):
    """Engine-independent fallback for a canonical type an engine does not list
    (data/type_fallbacks.yaml)."""

    kind: Literal["default_fallback"] = "default_fallback"
    canonical: str
    fallback: str
    quality: MappingQuality = MappingQuality.emulated
    reason: str


class CapabilitySupport(_Value):
    """One row of an engine's capability list: the capability, how well the
    engine supports it, and from which product version (``since``)."""

    kind: Literal["capability_support"] = "capability_support"
    capability: str
    support: Support
    since: str | None = Field(default=None, description="First product version with this support; older versions read as no.")
    note: str | None = None


class DocCheck(_Value):
    """A documentation page an engine profile was checked against, and when.

    ``method`` says how the facts were confirmed: ``fetched`` means the page
    was read on ``checked_on``; ``recalled`` means the facts come from
    knowledge of the page without reading it that day (treat as unverified).

    AI fill-in guidance: add one entry per page you actually opened, with the
    facts it confirmed in ``covers``."""

    kind: Literal["doc_check"] = "doc_check"
    url: str = Field(pattern=r"^https://")
    checked_on: date
    method: Literal["fetched", "recalled"] = "fetched"
    covers: tuple[str, ...] = Field(default=(), description="Facts this page confirmed, in a few words each.")


IdentifierClass = Literal["database", "schema", "table", "column", "other"]
"""Kinds of names whose case rules can differ on one engine (closed list)."""


class IdentifierRules(_Value):
    """How the engine quotes and folds identifiers (names of tables, columns ...).

    ``unquoted_folding`` is the default for every kind of name;
    ``folding_by_class`` overrides it per kind where the engine differs: on
    BigQuery dataset and table names are case-sensitive while column names are
    not; on MySQL table names follow the server setting
    ``lower_case_table_names`` (``depends_on_setting``) while column names are
    case-insensitive.

    AI fill-in guidance: copy from the engine's 'identifiers' docs page; add a
    per-class entry only where the page says that kind of name behaves
    differently."""

    kind: Literal["identifier_rules"] = "identifier_rules"
    quote_start: str = '"'
    quote_end: str = '"'
    unquoted_folding: CaseFolding = CaseFolding.lower
    quoted_case_sensitive: bool = True
    folding_by_class: FrozenDict[str, CaseFolding] = Field(default_factory=FrozenDict,
                                                          description="Per kind of name: database, schema, table, column.")
    depends_on_setting: str | None = Field(default=None, description="Server or session setting that changes the folding, e.g. lower_case_table_names.")
    max_length: int | None = None
    note: str | None = None

    @field_validator("folding_by_class")
    @classmethod
    def _classes(cls, v: Any) -> Any:
        for k in v:
            if k not in ("database", "schema", "table", "column", "other"):
                raise ValueError(f"unknown identifier class {k!r}")
        return v

    def folding_for(self, object_class: str = "column") -> CaseFolding:
        """Case rule for one kind of name (falls back to ``unquoted_folding``)."""
        return self.folding_by_class.get(object_class, self.unquoted_folding)

    def quote(self, name: str) -> str:
        return self.quote_start + name.replace(self.quote_end, self.quote_end * 2) + self.quote_end

    def normalize(self, name: str, quoted: bool = False, object_class: str = "column") -> str:
        """The name the catalog stores for an identifier as written."""
        if quoted:
            return name
        folding = self.folding_for(object_class)
        if folding == CaseFolding.upper:
            return name.upper()
        if folding == CaseFolding.lower:
            return name.lower()
        return name


class StringSemantics(_Value):
    """Default string comparison and storage quirks."""

    kind: Literal["string_semantics"] = "string_semantics"
    case_sensitive: bool = True
    accent_sensitive: bool = True
    trailing_spaces_ignored: bool = False
    empty_string_is_null: bool = False
    default_collation: str | None = None
    note: str | None = None


class TimeZoneBehaviour(_Value):
    """How the engine treats time zones by default."""

    kind: Literal["time_zone_behaviour"] = "time_zone_behaviour"
    session_default: str = Field(description="Default session zone, e.g. 'UTC', 'America/Los_Angeles', 'server OS zone'.")
    session_setting: str | None = Field(default=None, description="Setting that changes it, e.g. TIMEZONE, time_zone.")
    plain_timestamp_means: str = Field(description="Canonical type the bare keyword TIMESTAMP declares.")
    current_timestamp_type: str = Field(description="Canonical type of CURRENT_TIMESTAMP.")
    note: str | None = None


class AggregateResultRule(_Value):
    """Result type of an aggregate for an argument type on this engine.
    ``argument`` is a canonical id, a family, or ``any``; ``when`` is an
    optional condition on the argument's parameters (``precision > 38``);
    ``result`` is canonical text that may use {p} and {s} of a decimal
    argument with + - and min()/max(), or the word ``same`` (the argument's
    type). Rows are tried in order; put specific rows before general ones.

    AI fill-in guidance: read the engine's 'return type' table for SUM/AVG."""

    kind: Literal["aggregate_result_rule"] = "aggregate_result_rule"
    function: str
    argument: str
    when: str | None = None
    result: str
    note: str | None = None


class DialectSettings(_Value):
    """Rendering facts of the engine's SQL dialect."""

    kind: Literal["dialect_settings"] = "dialect_settings"
    sqlglot: str | None = Field(default=None, description="sqlglot dialect name, if any.")
    format_syntax: str | None = Field(default=None, description="Id in data/format_syntaxes.yaml.")
    number_syntax: str | None = Field(default=None, description="Id in formats.NUMBER_SYNTAXES.")
    limit_style: Literal["limit", "top", "fetch_first"] = "limit"
    concat_operator: str | None = "||"
    boolean_literals: bool = True
    struct_field: str = Field(default="{name} {type}", description="How one struct field is written inside a struct type.")
    nullable_wrapper: str | None = Field(default=None, description="ClickHouse: Nullable({type}).")
    transparent_wrappers: tuple[str, ...] = Field(default=(), description="Storage-only wrappers stripped when reading, e.g. LowCardinality({type}).")


_SECRET_NAME = re.compile(r"pass(word|wd|phrase)?|pwd|secret|token|private[_-]?key|api[_-]?key|access[_-]?key|credential|"
                          r"auth[_-]?key|client[_-]?secret|sas|signature|bearer|cookie|session[_-]?key", re.I)
_URL_WITH_PASSWORD = re.compile(r"://[^/@\s:]+:[^/@\s]+@")
_KV_PASSWORD = re.compile(r"(?:^|[;&?\s])(?:password|pwd|pass|secret|token|apikey|api_key|accountkey|sharedaccesskey)\s*=", re.I)
_KEY_LIKE = (
    re.compile(r"-----BEGIN"),                              # PEM private keys and certificates
    re.compile(r"\b(?:AKIA|ASIA)[A-Z0-9]{16}\b"),          # AWS access key ids
    re.compile(r"^(?:sk|pk|rk)[-_](?:live|test|proj)?[-_]?[A-Za-z0-9]{8,}"),  # API keys of the sk-... family
    re.compile(r"^(?:ghp|gho|ghs|ghu|github_pat|xox[abpr]|glpat)[-_]"),     # GitHub, Slack, GitLab tokens
    re.compile(r"^eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\."),           # JSON Web Tokens
    re.compile(r"^AIza[0-9A-Za-z_-]{30,}$"),                 # Google API keys
)


def _entropy(text: str) -> float:
    import math
    counts = {c: text.count(c) for c in set(text)}
    return -sum(n / len(text) * math.log2(n / len(text)) for n in counts.values())


def looks_like_secret_value(value: str) -> str | None:
    """Why ``value`` looks like key material or a credential, or None.

    Catches PEM blocks, cloud and API key formats, JSON Web Tokens, URLs and
    key=value strings with a password, and long random-looking strings
    (high-entropy base64 or hex of 32+ characters with no path separators)."""
    v = value.strip()
    if _URL_WITH_PASSWORD.search(v):
        return "it is a URL with a user name and password in it"
    if _KV_PASSWORD.search(v):
        return "it is a connection string with a password, key or token in it"
    for pat in _KEY_LIKE:
        if pat.search(v):
            return "it has the form of a private key, access key or token"
    if len(v) >= 32 and re.fullmatch(r"[A-Za-z0-9+=_-]+", v) and _entropy(v) > 4.0 and not re.search(r"[/.:]", v):
        return "it is a long random-looking string, like a key"
    return None


class ConnectionPropertySpec(_Value):
    """A non-secret connection setting the engine accepts (account, host,
    warehouse, role, database, http_path ...). Never a password or key."""

    kind: Literal["connection_property_spec"] = "connection_property_spec"
    name: str
    description: str
    required: bool = False
    example: str | None = None

    @field_validator("name")
    @classmethod
    def _not_secret(cls, v: str) -> str:
        if _SECRET_NAME.search(v):
            raise ValueError(f"{v!r} looks like a secret; model it as a SecretRef, not a property")
        return v


_REFERENCE_SHAPE = {
    # provider -> what a reference to it looks like
    "env": re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,127}$"),                       # an environment variable NAME
    "vault": re.compile(r"^[A-Za-z0-9_.-]+(/[A-Za-z0-9_.@-]+)+(#[A-Za-z0-9_.-]+)?$"),  # secret/data/app#field
    "aws_secrets_manager": re.compile(r"^(arn:aws[a-z-]*:secretsmanager:[a-z0-9-]+:\d{12}:secret:[A-Za-z0-9/_+=.@-]+|[A-Za-z0-9/_+=.@-]{1,512})$"),
    "gcp_secret_manager": re.compile(r"^(projects/[A-Za-z0-9-]+/secrets/[A-Za-z0-9_-]+(/versions/[A-Za-z0-9]+)?|[A-Za-z0-9_-]{1,255})$"),
    "azure_key_vault": re.compile(r"^(https://[A-Za-z0-9-]+\.vault\.azure\.net/secrets/[A-Za-z0-9-]+(/[A-Za-z0-9]+)?|[A-Za-z0-9-]{1,127})$"),
    "kubernetes": re.compile(r"^[a-z0-9]([-a-z0-9.]*[a-z0-9])?(/[a-z0-9]([-a-z0-9.]*[a-z0-9])?)?(#[A-Za-z0-9_.-]+)?$"),
    "keychain": re.compile(r"^[A-Za-z0-9_.@/ -]{1,255}$"),
    "other": re.compile(r"^[A-Za-z0-9_./:#@-]{1,512}$"),
}


class SecretRef(_Value):
    """A pointer to a credential kept outside CAM: the NAME of an environment
    variable, a vault path, a secret manager id. CAM never stores the secret
    itself, so the reference is checked: it must have the shape of a name or
    path for its provider, and anything that looks like key material (a PEM
    block, an access key, a token, a password in a URL, a long random string)
    is refused.

    AI fill-in guidance: write where the secret lives, e.g. provider
    ``aws_secrets_manager`` and reference ``prod/warehouse/reader``, or
    provider ``env`` and reference ``WAREHOUSE_PASSWORD`` (the variable's name,
    never its value)."""

    kind: Literal["secret_ref"] = "secret_ref"
    provider: Literal["env", "vault", "aws_secrets_manager", "gcp_secret_manager", "azure_key_vault",
                      "kubernetes", "keychain", "other"]
    reference: str
    auth_method: str | None = Field(default=None, description="password, key_pair, oauth, iam, service_account ...")

    @model_validator(mode="after")
    def _looks_like_reference(self) -> "SecretRef":
        v = self.reference
        why = looks_like_secret_value(v)
        if why:
            raise ValueError(f"a secret reference must name where the secret lives, not hold it: {why}")
        if not _REFERENCE_SHAPE[self.provider].fullmatch(v):
            raise ValueError(f"{v!r} is not a {self.provider} reference (a variable name, path or secret id)")
        return self


class ConnectionSettings(_Value):
    """Connection-level properties of one data source, separate from
    credentials: values for the profile's property specs plus a SecretRef.

    AI fill-in guidance: fill only names the profile lists; put the credential
    location in ``secret``."""

    kind: Literal["connection_settings"] = "connection_settings"
    engine: str | None = Field(default=None, description="Deprecated: the data source names its engine profile once; "
                               "kept only so v3 documents load (the v4 migration removes it).")
    properties: tuple[tuple[str, str], ...] = ()
    secret: SecretRef | None = None
    session_time_zone: str | None = None

    @field_validator("properties")
    @classmethod
    def _no_secrets(cls, v: tuple[tuple[str, str], ...]) -> tuple[tuple[str, str], ...]:
        for k, val in v:
            if _SECRET_NAME.search(k):
                raise ValueError(f"property {k!r} names a credential; put it in a secret store and point at it with secret: SecretRef")
            why = looks_like_secret_value(str(val))
            if why:
                raise ValueError(f"property {k!r} holds a credential ({why}); use secret: SecretRef instead")
        return v

    def check_against(self, profile: "EngineProfile") -> list[str]:
        known = {p.name for p in profile.connection_properties}
        given = {k for k, _ in self.properties}
        problems = [f"unknown property {k}" for k in sorted(given - known)]
        problems += [f"missing required property {p.name}" for p in profile.connection_properties
                     if p.required and p.name not in given]
        return problems


class NativeMapping(_Value):
    """Result of mapping a canonical type to one engine."""

    kind: Literal["native_mapping"] = "native_mapping"
    engine: str
    canonical: str
    native: str
    quality: MappingQuality
    effective_quality: MappingQuality = Field(description="Quality of the values actually stored, after fallbacks and children.")
    fallback_used: str | None = None
    reasons: tuple[str, ...] = ()
    requires: tuple[str, ...] = Field(default=(), description="Extensions or editions the spelling needs (PostGIS, pgvector).")


class NativeReading(_Value):
    """Result of reading a native type spelling back as a canonical type.

    ``quality`` is the quality of the rule the spelling matched: exact for an
    exact rule or alias, otherwise the rule's own quality with its reason, so
    a lossy or emulated column (SQL Server UNIQUEIDENTIFIER as uuid, Snowflake
    CHAR as char without blank padding) keeps its caveat. An unknown spelling
    reads as an opaque type with quality none."""

    kind: Literal["native_reading"] = "native_reading"
    engine: str
    native: str
    data_type: DataType
    quality: MappingQuality = MappingQuality.exact
    reasons: tuple[str, ...] = ()
    requires: tuple[str, ...] = ()
    nullable: bool | None = Field(default=None, description="From a Nullable(...) wrapper (ClickHouse); None when the spelling does not say.")


class NoNativeType(TypeError):
    """The canonical type cannot be written on this engine at all (unknown)."""


# ---------------------------------------------------------------------------
# Engine profile


class EngineProfile(ModelElement):
    """Everything CAM knows about one engine (data source type): its SQL
    dialect (how SQL text is written for it), type mapping both ways,
    capabilities, identifier and NULL-ordering rules, string and time-zone
    behaviour, aggregate result types and the names of connection settings.
    This is the one place an engine is described: a data source names its
    profile once, and rendering choices live in ``dialect``. Loaded from
    ``data/engines/<id>.yaml``; ``based_on`` inherits another profile.

    AI fill-in guidance: one profile per engine product, not per connection;
    connection values go in ConnectionSettings. Cite a doc URL for each part
    and record in ``verified_against`` which pages you actually read."""

    kind: Literal["engine_profile"] = "engine_profile"
    id: str
    title: str
    based_on: str | None = None
    version_tested: str | None = None
    version: str | None = Field(default=None, description="Product version this profile describes by default; rules and "
                                "capabilities with a later ``since`` do not apply. None = the newest release.")
    docs: FrozenDict[str, str] = Field(default_factory=FrozenDict)
    verified_against: tuple[DocCheck, ...] = Field(default=(), description="Documentation pages checked, with dates.")
    unverified: tuple[str, ...] = Field(default=(), description="Facts in this profile not confirmed from a page; check them first.")
    recheck_after_days: int = Field(default=180, ge=1, description="Engine docs change; re-check the profile this often.")
    decimal_overflow: Literal["reduce_scale", "keep_scale"] = Field(
        default="reduce_scale", description="When a decimal result needs more digits than the engine allows: drop fraction "
        "digits and keep integer digits (SQL Server), or keep the scale and fail at run time if a value overflows (Snowflake).")
    string_literals: Literal["contextual", "typed"] = Field(
        default="typed", description="contextual: a quoted literal takes its type from where it is used (Postgres "
        "'unknown', so COALESCE(d, '2024-01-01') is a date); typed: it is always text.")
    dialect: DialectSettings = Field(default_factory=DialectSettings)
    storage_model: StorageModel | None = None
    identifiers: IdentifierRules = Field(default_factory=IdentifierRules)
    null_ordering: NullOrdering = NullOrdering.nulls_high
    strings: StringSemantics = Field(default_factory=StringSemantics)
    time_zone: TimeZoneBehaviour
    max_decimal_precision: int = 38
    type_rules: tuple[TypeMappingRule, ...] = ()
    aliases: FrozenDict[str, str] = Field(default_factory=FrozenDict, description="Native name -> canonical text, read only.")
    capabilities: tuple[CapabilitySupport, ...] = ()
    aggregate_results: tuple[AggregateResultRule, ...] = ()
    connection_properties: tuple[ConnectionPropertySpec, ...] = ()
    notes: tuple[str, ...] = ()

    @field_validator("id")
    @classmethod
    def _id(cls, v: str) -> str:
        if not re.fullmatch(r"[a-z][a-z0-9_]*", v):
            raise ValueError("engine id must be snake_case")
        return v

    @model_validator(mode="after")
    def _check(self) -> "EngineProfile":
        cat = type_catalog()
        for r in self.type_rules:
            cat.spec(r.canonical)
        for k, v in self.aliases.items():
            parse_type(v)
        for c in self.capabilities:
            if c.capability not in Capability.__members__:
                raise ValueError(f"{self.id}: unknown capability {c.capability} (add it to Capability)")
        return self

    # -- capabilities ---------------------------------------------------
    def supports(self, capability: Capability | str) -> Support:
        """Support level of a capability at this profile's version. A
        capability the profile does not list is ``unknown``, not ``no``."""
        cid = capability.value if isinstance(capability, Capability) else capability
        for c in self.capabilities:
            if c.capability == cid:
                return c.support if version_at_least(self.version, c.since) else Support.no
        return Support.unknown

    # -- versions and freshness of the facts ---------------------------------
    def at_version(self, version: str) -> "EngineProfile":
        """This profile as of one product version: rules and capabilities with
        a later ``since`` no longer apply (SQL Server 2022 has no VECTOR)."""
        return self.model_copy(update={"version": version})

    def needs_recheck(self, today: date | None = None) -> bool:
        """True when no documentation check is recorded, or the newest one is
        older than ``recheck_after_days``, or some facts are unverified."""
        if not self.verified_against or self.unverified:
            return True
        newest = max(c.checked_on for c in self.verified_against)
        return ((today or date.today()) - newest).days > self.recheck_after_days

    # -- canonical -> native ---------------------------------------------
    def rules_for(self, canonical_id: str) -> list[TypeMappingRule]:
        return [r for r in self.type_rules if r.canonical == canonical_id and version_at_least(self.version, r.since)]

    def to_native(self, t: TypeBase | str, _depth: int = 0) -> NativeMapping:
        """Spell canonical type ``t`` on this engine, with quality and reasons."""
        if isinstance(t, str):
            t = parse_type(t)
        if _depth > 12:
            raise NoNativeType(f"fallback loop for {t.render()} on {self.id}")
        cid = t.canonical_id
        if cid == "unknown":
            raise NoNativeType("an uninferred (unknown) type cannot be written on any engine")
        if isinstance(t, OpaqueType):
            if t.engine == self.id:
                return NativeMapping(engine=self.id, canonical=cid, native=t.native_name, quality=MappingQuality.exact,
                                     effective_quality=MappingQuality.exact)
            if t.closest is None:
                raise NoNativeType(f"opaque {t.engine} type {t.native_name} has no closest canonical type")
            inner = self.to_native(t.closest, _depth + 1)
            return inner.model_copy(update={"canonical": cid, "quality": MappingQuality.none,
                                            "effective_quality": worst_quality(inner.effective_quality, MappingQuality.lossy),
                                            "fallback_used": t.closest.render(),
                                            "reasons": (f"{t.engine} {t.native_name} has no equivalent; using {t.closest.render()}",) + inner.reasons})
        rule = next((r for r in self.rules_for(cid) if eval_condition(r.when, t)), None)
        if rule is None:
            fb = default_fallbacks().get(cid)
            if fb is None:
                raise NoNativeType(f"{self.id} has no rule and no default fallback for {t.render()}")
            rule = TypeMappingRule(canonical=cid, quality=MappingQuality.none, fallback=fb.fallback,
                                   fallback_quality=fb.quality, reason=f"{self.title} has no {cid} type; {fb.reason}")
        if rule.quality == MappingQuality.none:
            fb_text = render_template(rule.fallback or "", t, lambda c: c.render(), "{name}: {type}")
            inner = self.to_native(parse_type(fb_text), _depth + 1)
            return NativeMapping(engine=self.id, canonical=cid, native=inner.native, quality=MappingQuality.none,
                                 effective_quality=worst_quality(rule.fallback_quality, inner.effective_quality),
                                 fallback_used=fb_text, reasons=(rule.reason or "",) + inner.reasons, requires=inner.requires)
        child_maps: list[NativeMapping] = []

        def child(c: TypeBase) -> str:
            m = self.to_native(c, _depth + 1)
            child_maps.append(m)
            return m.native

        native = render_template(rule.native or "", t, child, self.dialect.struct_field, self.dialect.nullable_wrapper)
        reasons = ((rule.reason,) if rule.reason and rule.quality != MappingQuality.exact else ()) + tuple(
            r for m in child_maps for r in m.reasons)
        eff = worst_quality(rule.quality, *(m.effective_quality for m in child_maps))
        requires = tuple(dict.fromkeys(((rule.requires,) if rule.requires else ()) + tuple(x for m in child_maps for x in m.requires)))
        return NativeMapping(engine=self.id, canonical=cid, native=native, quality=rule.quality,
                             effective_quality=eff, reasons=reasons, requires=requires)

    # -- native -> canonical ---------------------------------------------
    def from_native(self, text: str) -> TypeBase:
        """Read a native type spelling as a canonical type. Unknown spellings
        become OpaqueType(engine, text), so nothing is silently re-interpreted.
        ``read_native`` also returns the quality and reasons of the reading."""
        return self.read_native(text).data_type

    def read_column_type(self, text: str) -> tuple[TypeBase, bool | None]:
        """Like from_native, also returning nullability when the spelling
        carries it (ClickHouse Nullable(...)); None when it does not say."""
        r = self.read_native(text)
        return r.data_type, r.nullable

    def read_native(self, text: str) -> NativeReading:
        """Read a native type spelling: canonical type, quality, reasons,
        required extensions and nullability. Order: aliases and exact rules;
        then emulated and lossy rules (their caveat is kept on the reading);
        then widened rules that name their reading. A spelling that matches a
        rule's template but breaks its limits (Snowflake NUMBER(39,0)) reads as
        opaque with the nearest canonical type and the broken limit as reason."""
        s = " ".join(text.strip().split())
        for wrapper in self.dialect.transparent_wrappers + ((self.dialect.nullable_wrapper,) if self.dialect.nullable_wrapper else ()):
            pre, post = wrapper.split("{type}")
            if s.upper().startswith(pre.upper()) and s.endswith(post) and _balanced(s[len(pre):len(s) - len(post)]):
                inner = self.read_native(s[len(pre):len(s) - len(post)])
                if wrapper == self.dialect.nullable_wrapper:
                    return inner.model_copy(update={"native": s, "nullable": True})
                return inner.model_copy(update={"native": s})
        return self._read(s)

    def _read(self, s: str) -> NativeReading:
        up = s.upper()
        for name, canon in self.aliases.items():
            if name.upper() == up:
                return NativeReading(engine=self.id, native=s, data_type=parse_type(canon))
        broken: list[tuple[TypeBase, str]] = []
        for rule, template, canon_t in self._read_templates():
            got = _match_template(template, s, self)
            if got is None:
                continue
            values, children = got
            canon = canon_t or CANONICAL_TEMPLATES.get(rule.canonical, rule.canonical)
            text = _fill_canonical(canon, values, children)
            if text is None:
                continue
            try:
                t = parse_type(text)
            except Exception:
                continue
            if rule.when and not _reads_within(rule, t):
                broken.append((t, f"{s} is outside {self.title}'s limits for this type ({rule.when})"))
                continue
            q = rule.quality
            reasons = (rule.reason,) if rule.reason and q != MappingQuality.exact else ()
            return NativeReading(engine=self.id, native=s, data_type=t, quality=q, reasons=reasons,
                                 requires=(rule.requires,) if rule.requires else ())
        if broken:
            t, why = broken[0]
            return NativeReading(engine=self.id, native=s, data_type=OpaqueType(engine=self.id, native_name=s, closest=t),
                                 quality=MappingQuality.none, reasons=(why,))
        return NativeReading(engine=self.id, native=s, data_type=OpaqueType(engine=self.id, native_name=s),
                             quality=MappingQuality.none, reasons=(f"{s} is not a type CAM knows on {self.title}",))

    def _read_templates(self) -> list[tuple[TypeMappingRule, str, str | None]]:
        exact, other, widened = [], [], []
        for r in self.type_rules:
            if not version_at_least(self.version, r.since) or not r.readable:
                continue
            if r.native and r.quality == MappingQuality.exact:
                exact.append((r, r.native, r.canonical_reading))
            elif r.native and r.quality in (MappingQuality.emulated, MappingQuality.lossy):
                other.append((r, r.native, r.canonical_reading))
            elif r.native and r.quality == MappingQuality.widened and r.canonical_reading:
                widened.append((r, r.native, r.canonical_reading))
            for alt in r.reads:  # extra spellings read as the rule reads
                (exact if r.quality == MappingQuality.exact else other).append((r, alt, r.canonical_reading))
        return exact + other + widened

    # -- aggregates ------------------------------------------------------
    def aggregate_result(self, function: str, arg: TypeBase) -> TypeBase | None:
        """Engine-specific result type of an aggregate (types.AggregateTable)."""
        for r in self.aggregate_results:
            if r.function != function:
                continue
            if r.argument == "any" or r.argument == arg.canonical_id or (
                    r.argument in TypeFamily.__members__ and family_is_a(arg.family, r.argument)):
                if r.when and not eval_condition(r.when, arg):
                    continue
                if r.result == "same":
                    return arg
                return parse_type(_arith(r.result, arg, self.max_decimal_precision))
        return None

    # -- typing expressions with this engine's rules ------------------------
    def literal_type(self, lexeme: str) -> TypeBase:
        """Type of a SQL literal on this engine: a quoted string is an untyped
        literal where the engine types strings from context (Postgres)."""
        return literal_type(lexeme, untyped_strings=self.string_literals == "contextual")

    def common_supertype(self, *types: TypeBase, allow_variant: bool = False) -> Coercion:
        """Result type of UNION, CASE, COALESCE on this engine: its decimal cap
        and its rule for decimal results that need too many digits."""
        return common_supertype(*types, max_decimal_precision=self.max_decimal_precision, allow_variant=allow_variant,
                                decimal_overflow=self.decimal_overflow)


def _reads_within(rule: TypeMappingRule, t: TypeBase) -> bool:
    try:
        return eval_condition(rule.when, t)
    except ValueError:
        return True


def _arith(text: str, arg: TypeBase, cap: int) -> str:
    p = getattr(arg, "precision", None) or cap
    s = arg.effective_scale if isinstance(arg, DecimalType) else 0

    def ev(m: re.Match[str]) -> str:
        expr = m.group(1)
        if not re.fullmatch(r"[ps0-9+\-, ()minax]+", expr):
            raise ValueError(f"bad aggregate result expression {expr!r}")
        val = eval(expr, {"__builtins__": {}}, {"p": p, "s": s, "min": min, "max": max})  # noqa: S307 - validated above
        return str(val)

    out = re.sub(r"\{([^}]*)\}", ev, text)
    m = re.fullmatch(r"decimal\((\d+),(\d+)\)", out)
    if m and int(m.group(1)) > cap:
        out = f"decimal({cap},{min(int(m.group(2)), cap)})"
    return out


def _balanced(s: str) -> bool:
    depth = 0
    for ch in s:
        if ch in "(<[":
            depth += 1
        elif ch in ")>]":
            depth -= 1
            if depth < 0:
                return False
    return depth == 0


def _split_top(s: str, sep: str = ",") -> list[str]:
    parts, depth, cur, quote = [], 0, [], None
    for ch in s:
        if quote:
            cur.append(ch)
            if ch == quote:
                quote = None
            continue
        if ch in "'\"`":
            quote = ch
        elif ch in "(<[":
            depth += 1
        elif ch in ")>]":
            depth -= 1
        if ch == sep and depth == 0:
            parts.append("".join(cur).strip())
            cur = []
        else:
            cur.append(ch)
    parts.append("".join(cur).strip())
    return [p for p in parts if p]


_OPT = re.compile(r"\[([^\[\]{\x01\x02][^\[\]]*)\]")  # optional group: content does not start with '{'


def _mark_optional(template: str) -> str:
    """Replace optional groups [..] with \x01..\x02 (innermost first). A
    bracket whose content starts with '{' or is empty is literal text
    (Postgres ``{element}[]``, DuckDB ``{element}[{dimension}]``)."""
    prev = None
    while prev != template:
        prev = template
        template = _OPT.sub(lambda m: "\x01" + m.group(1) + "\x02" if "{" in m.group(1) else m.group(0), template)
    return template


def _template_regex(template: str) -> str:
    t = _mark_optional(template.replace("{key}, {value}", "{kv}").replace("{key},{value}", "{kv}"))
    out, pos = [], 0
    token = re.compile(r"\{([a-z_]+)(?:\*\d+)?(?:\|[^}]*)?\}|\x01|\x02")
    for m in token.finditer(t):
        out.append(_lit(t[pos:m.start()]))
        pos = m.end()
        if m.group(0) == "\x01":
            out.append("(?:")
        elif m.group(0) == "\x02":
            out.append(")?")
        else:
            name = m.group(1)
            if name in ("element", "key", "value", "kv", "fields", "values", "values_numbered"):
                out.append(f"(?P<{name}>.+)")
            elif name == "shape":
                # only real shape words: a bare unknown word (MySQL YEAR) must not read as geometry
                out.append("(?P<shape>(?i:GEOMETRYCOLLECTION|GEOMETRY|" + "|".join(
                    sh.value for sh in SpatialShape if sh.value not in ("any", "collection")) + "))")
            elif name == "zone":
                out.append(f"(?P<{name}>[A-Za-z]+)")
            else:
                out.append(f"(?P<{name}>\\d+)")
    out.append(_lit(t[pos:]))
    return "".join(out)


def _lit(s: str) -> str:
    return "".join(r"\s*" if ch == " " else re.escape(ch) for ch in s)


def _match_template(template: str, s: str, prof: EngineProfile) -> tuple[dict[str, str], dict[str, str]] | None:
    if "{length*" in template:
        return None  # scaled lengths cannot be read back exactly
    m = re.fullmatch(_template_regex(template), s, re.IGNORECASE)
    if not m:
        return None
    values: dict[str, str] = {}
    children: dict[str, str] = {}
    for name, val in m.groupdict().items():
        if val is None:
            continue
        if name in ("element", "key", "value"):
            if not _balanced(val):
                return None
            children[name] = prof.from_native(val).render()
        elif name == "kv":
            parts = _split_top(val)
            if len(parts) != 2:
                return None
            children["key"] = prof.from_native(parts[0]).render()
            children["value"] = prof.from_native(parts[1]).render()
        elif name == "fields":
            fields = []
            for part in _split_top(val):
                fm = re.fullmatch(r'("[^"]+"|`[^`]+`|[A-Za-z_][A-Za-z0-9_]*)\s*:?\s+(.+)|("[^"]+"|`[^`]+`|[A-Za-z_][A-Za-z0-9_]*)\s*:\s*(.+)', part)
                if not fm:
                    return None
                name_, typ = (fm.group(1), fm.group(2)) if fm.group(1) else (fm.group(3), fm.group(4))
                name_ = name_.strip('"`')
                ftype, fnull = prof.read_column_type(typ)
                nn = " not null" if prof.dialect.nullable_wrapper and not fnull else ""
                fields.append(f"{_ident(name_)}: {ftype.render()}{nn}")
            children["fields"] = ", ".join(fields)
        elif name in ("values", "values_numbered"):
            labels = re.findall(r"'((?:[^']|'')*)'", val)
            children["values"] = ", ".join("'" + x + "'" for x in labels)
        elif name == "shape":
            values["shape"] = {"GEOMETRY": "any", "GEOMETRYCOLLECTION": "collection"}.get(val.upper(), val.lower())
        else:
            values[name] = val
    return values, children


def _fill_canonical(template: str, values: dict[str, str], children: dict[str, str]) -> str | None:
    allv = {**values, **children}

    def fill(part: str) -> str | None:
        missing = False

        def sub(m: re.Match[str]) -> str:
            nonlocal missing
            v = allv.get(m.group(1))
            if v is None:
                missing = True
                return ""
            return v

        r = re.sub(r"\{([a-z_]+)\}", sub, part)
        return None if missing else r

    body = _mark_optional(template)
    while "\x01" in body:
        body = re.sub(r"\x01([^\x01\x02]*)\x02", lambda m: fill(m.group(1)) or "", body)
    return fill(body)


# ---------------------------------------------------------------------------
# Registry


@lru_cache(maxsize=1)
def default_fallbacks() -> dict[str, DefaultFallback]:
    raw = yaml.safe_load((DATA_DIR / "type_fallbacks.yaml").read_text())
    out = {}
    for cid, v in raw["fallbacks"].items():
        type_catalog().spec(cid)
        out[cid] = DefaultFallback(canonical=cid, **v)
    return out


def _deep_merge(base: dict, over: dict) -> dict:
    out = dict(base)
    for k, v in over.items():
        if isinstance(v, dict) and isinstance(out.get(k), dict) and k not in ("types", "aliases"):
            out[k] = _deep_merge(out[k], v)
        elif k in ("types", "aliases") and isinstance(out.get(k), dict):
            out[k] = {**out[k], **v}
        else:
            out[k] = v
    return out


def _profile_from_raw(raw: dict) -> EngineProfile:
    raw = dict(raw)
    rules: list[TypeMappingRule] = []
    for cid, spec in (raw.pop("types", None) or {}).items():
        items = spec if isinstance(spec, list) else [spec]
        for it in items:
            rules.append(TypeMappingRule(canonical=cid, **({"native": it} if isinstance(it, str) else it)))
    caps = []
    for cap, v in (raw.pop("capabilities", None) or {}).items():
        if isinstance(v, bool):  # YAML 1.1 reads yes/no as booleans
            v = "yes" if v else "no"
        if isinstance(v, dict) and isinstance(v.get("support"), bool):
            v = {**v, "support": "yes" if v["support"] else "no"}
        caps.append(CapabilitySupport(capability=cap, **({"support": v} if isinstance(v, str) else v)))
    aggs = [AggregateResultRule(**a) for a in raw.pop("aggregate_results", None) or ()]
    props = [ConnectionPropertySpec(**p) for p in raw.pop("connection_properties", None) or ()]
    return EngineProfile(type_rules=tuple(rules), capabilities=tuple(caps), aggregate_results=tuple(aggs),
                         connection_properties=tuple(props), **raw)


class EngineRegistry:
    """Registry (Type Object pattern) of engine profiles by id. Loads every
    ``data/engines/*.yaml``; ``register`` adds a profile at run time."""

    def __init__(self, raw_profiles: dict[str, dict]):
        self._raw = raw_profiles
        self._profiles: dict[str, EngineProfile] = {}
        for eid in raw_profiles:
            self._profiles[eid] = _profile_from_raw(self._resolved(eid, ()))

    def _resolved(self, eid: str, seen: tuple[str, ...]) -> dict:
        if eid in seen:
            raise ValueError(f"based_on cycle: {seen + (eid,)}")
        raw = self._raw[eid]
        base = raw.get("based_on")
        if not base:
            return raw
        parent = {k: v for k, v in self._resolved(base, seen + (eid,)).items() if k not in ("id", "title", "docs", "notes", "based_on", "version",
                                                                             "version_tested", "verified_against", "unverified")}
        return _deep_merge(parent, raw)

    @classmethod
    def load(cls, directory: Path | None = None) -> "EngineRegistry":
        d = directory or ENGINE_DIR
        raw: dict[str, dict] = {}
        for p in sorted(d.glob("*.yaml")):
            data = yaml.safe_load(p.read_text())
            if data["id"] != p.stem:
                raise ValueError(f"{p.name}: id {data['id']} must match the file name")
            raw[data["id"]] = data
        return cls(raw)

    def register(self, profile: EngineProfile) -> None:
        self._profiles[profile.id] = profile

    def get(self, engine_id: str | WellKnownEngine) -> EngineProfile:
        eid = engine_id.value if isinstance(engine_id, WellKnownEngine) else engine_id
        try:
            return self._profiles[eid]
        except KeyError:
            raise KeyError(f"no engine profile {eid!r}; known: {sorted(self._profiles)}") from None

    def ids(self) -> list[str]:
        return list(self._profiles)

    def __iter__(self) -> Iterable[EngineProfile]:  # type: ignore[override]
        return iter(self._profiles.values())


@lru_cache(maxsize=1)
def engine_registry() -> EngineRegistry:
    return EngineRegistry.load()


def engine(engine_id: str) -> EngineProfile:
    return engine_registry().get(engine_id)


def translate_type(text: str, source: str, target: str) -> NativeMapping:
    """Native type of one engine -> native type of another, via canonical."""
    t = engine(source).from_native(text)
    return engine(target).to_native(t)


def type_matrix(engines: Iterable[str] | None = None) -> list[dict[str, Any]]:
    """Rows of the canonical type x engine matrix (notes/types_matrix.md)."""
    from .types import parse_type as _pt
    samples = SAMPLE_TYPES
    rows = []
    for cid, text in samples.items():
        row: dict[str, Any] = {"canonical": cid, "sample": text}
        for eid in engines or engine_registry().ids():
            try:
                row[eid] = engine(eid).to_native(_pt(text))
            except NoNativeType as e:
                row[eid] = str(e)
        rows.append(row)
    return rows


_ABBR = {MappingQuality.exact: "exact", MappingQuality.widened: "widened", MappingQuality.emulated: "emulated",
         MappingQuality.lossy: "lossy", MappingQuality.none: "none"}


def matrix_markdown(engines: Iterable[str] | None = None) -> str:
    """Render notes/types_matrix.md: one row per canonical type, one column per
    engine; each cell is the native spelling and its quality, with the reason
    listed under the table."""
    eids = list(engines or engine_registry().ids())
    lines = ["# Canonical type x engine matrix (generated by canonical_model.engines.matrix_markdown)", "",
             "Cell = native spelling for the sample type, then quality: **exact** (same values and behaviour, reads back the same), "
             "**widened** (holds every value in a larger type), **emulated** (holds every value, behaviour differs), "
             "**lossy** (values or meaning lost), **none** (no such type: the fallback named after the arrow is used; "
             "its effective quality follows in brackets). Reasons per cell are listed after the table.", "",
             "| canonical (sample) | " + " | ".join(eids) + " |", "|---|" + "---|" * len(eids)]
    notes: list[str] = []
    for row in type_matrix(eids):
        cells = []
        for eid in eids:
            m = row[eid]
            if isinstance(m, str):
                cells.append("n/a")
                continue
            q = _ABBR[m.quality]
            cell = f"`{m.native}` {q}"
            if m.quality == MappingQuality.none:
                cell = f"none -> `{m.fallback_used}` = `{m.native}` [{m.effective_quality.value}]"
            elif m.effective_quality != m.quality:
                cell += f" [{m.effective_quality.value}]"
            cells.append(cell.replace("|", "\\|"))
            if m.reasons:
                notes.append(f"- {row['canonical']} / {eid}: " + "; ".join(dict.fromkeys(m.reasons)))
        lines.append(f"| {row['canonical']} (`{row['sample']}`) | " + " | ".join(cells) + " |")
    lines += ["", "Cells marked n/a: an opaque type of another engine without a `closest` canonical type cannot be written.", "",
              "## Reasons", ""] + notes
    return "\n".join(lines) + "\n"


# A representative instance per canonical id, used by the matrix and tests.
SAMPLE_TYPES: dict[str, str] = {
    "boolean": "boolean", "int8": "int8", "int16": "int16", "int32": "int32", "int64": "int64",
    "int128": "int128", "int256": "int256", "uint8": "uint8", "uint16": "uint16", "uint32": "uint32",
    "uint64": "uint64", "uint128": "uint128", "uint256": "uint256", "decimal": "decimal(18,4)",
    "decfloat": "decfloat", "float16": "float16", "bfloat16": "bfloat16", "float32": "float32",
    "float64": "float64", "char": "char(10)", "varchar": "varchar(200)", "string": "string",
    "binary": "binary(16)", "varbinary": "varbinary(256)", "bytes": "bytes", "bit": "bit(8)",
    "varbit": "varbit(64)", "date": "date", "time": "time(3)", "time_tz": "time(3) with time zone",
    "timestamp": "timestamp(3)", "timestamp_ltz": "timestamp(3) with local time zone",
    "timestamp_tz": "timestamp(3) with time zone", "interval_ym": "interval year to month",
    "interval_dt": "interval day to second(6)", "interval": "interval", "uuid": "uuid", "json": "json",
    "xml": "xml", "variant": "variant", "array": "array<int32 not null>", "struct": "struct<a: int32, b: string>",
    "map": "map<string, int64>", "geometry": "geometry(point, 4326)", "geography": "geography(4326)",
    "enum": "enum('low', 'high')", "range": "range<date>", "multirange": "multirange<date>",
    "vector": "vector<float32, 768>", "inet": "inet", "cidr": "cidr", "macaddr": "macaddr",
    "macaddr8": "macaddr8", "ipv4": "ipv4", "ipv6": "ipv6", "null": "null",
    "opaque": "opaque(postgres, 'tsvector')",
}


__all__ = [
    "WellKnownEngine", "MappingQuality", "worst_quality", "StorageModel", "CaseFolding", "NullOrdering",
    "Capability", "Support", "TypeMappingRule", "DefaultFallback", "CapabilitySupport", "IdentifierRules",
    "StringSemantics", "TimeZoneBehaviour", "AggregateResultRule", "DialectSettings", "ConnectionPropertySpec",
    "SecretRef", "ConnectionSettings", "NativeMapping", "NativeReading", "NoNativeType", "EngineProfile", "EngineRegistry",
    "DocCheck", "IdentifierClass", "looks_like_secret_value", "version_at_least",
    "engine_registry", "engine", "translate_type", "type_matrix", "render_template", "eval_condition",
    "default_fallbacks", "SAMPLE_TYPES", "CANONICAL_TEMPLATES", "matrix_markdown",
]
