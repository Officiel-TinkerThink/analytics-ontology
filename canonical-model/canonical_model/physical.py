"""The physical layer: where and how data is stored.

DataSource > Database > Schema > StoredRelation > Column is a chain of
compositions (each part has one owner and is deleted with it).

Decision D-REL (kept from v2): ``Relation`` is the base class "named thing with
a row type that lives in the catalog". Query-local row sources (CTEs, derived
tables) are not Relations. v3 (D-PHY-01) adds the narrower ``Dataset`` role
for references that must survive outside one statement (contracts, semantic
bindings, dimensional roles): it holds stored relations and registered
engineering assets, never a CTE.

Decision D-PHY-02: everything about *how* rows are laid out (row or columnar
storage, file and table format, partitioning, clustering, distribution,
compression, retention) sits in one optional ``StorageLayout`` part. It
changes cost and speed, never meaning, so the logical relation (columns,
keys, checks) stays independent of it (Bridge pattern: the relation side and the storage side vary independently).
"""
from __future__ import annotations

from enum import Enum
from typing import Annotated, Any, ClassVar, Literal, Union

from pydantic import Field, field_validator, model_validator

from .core import (
    Duration, NamedElement, Ref, ValueObject, Versioned, check_native, closed_enum, link, open_enum,
)
from .stewardship import Stewarded
from .engines import ConnectionSettings, StorageModel, engine_registry  # noqa: F401  (StorageModel re-exported)
from .formats import FormatBinding, TypeUse
from .types import DataType, UnitOfMeasure
from .sql import Expression, QueryExpression


# Decision 3 (one home for the engine): the v3 ``Dialect`` class is folded into
# the engine profile. A DataSource names its engine ONCE, by ``engine_profile``
# (the TYPES EngineProfile id); capabilities, identifier rules and rendering come
# from that profile. v3 dialects are migrated (versioning._v3_to_v4).


# ---------------------------------------------------------------------------
# Layers (where in the flow a schema sits)


@open_enum
class LayerKind(str, Enum):
    """The stage of the data flow a schema or model belongs to (dbt naming).

    raw: data as landed from a source. staging: cleaned 1:1 copies of sources
    (renamed, cast, deduplicated). intermediate: reusable joins and logic.
    mart: business-facing facts and dimensions. semantic: the semantic layer's
    own objects. snapshot: SCD2 history captured from sources. sandbox: personal
    or exploratory space. archive: kept for history, not for use."""

    raw = "raw"
    staging = "staging"
    intermediate = "intermediate"
    mart = "mart"
    semantic = "semantic"
    snapshot = "snapshot"
    sandbox = "sandbox"
    archive = "archive"
    other = "other"


@closed_enum
class MedallionTier(str, Enum):
    """The medallion naming of the same idea (Databricks): bronze = raw as
    landed, silver = cleaned and conformed, gold = business-ready aggregates
    and marts. Orthogonal to LayerKind so both vocabularies can be mapped."""

    bronze = "bronze"
    silver = "silver"
    gold = "gold"


# ---------------------------------------------------------------------------
# Columns


@closed_enum
class ColumnStorage(str, Enum):
    stored = "stored"    # computed on write and kept on disk
    virtual = "virtual"  # computed on every read


class GeneratedColumn(ValueObject):
    """How a computed (generated) column gets its value: ``GENERATED ALWAYS
    AS (amount * 0.9) STORED``.

    AI fill-in guidance: fill only when the engine computes the column itself;
    a column computed by a transformation model is an ordinary column."""

    kind: Literal["generated_column"] = "generated_column"
    expression: Expression
    storage: ColumnStorage = ColumnStorage.stored


class IdentityColumn(ValueObject):
    """An auto-numbering column: ``GENERATED ALWAYS AS IDENTITY``, SERIAL,
    AUTOINCREMENT. Typical for surrogate keys built inside the database."""

    kind: Literal["identity_column"] = "identity_column"
    start: int = 1
    increment: int = 1
    always: bool = Field(default=True, description="ALWAYS (user may not supply values) vs BY DEFAULT.")
    ordered: bool | None = Field(default=None, description="Snowflake ORDER/NOORDER: whether values follow insert order.")

    @model_validator(mode="after")
    def _non_zero(self) -> "IdentityColumn":
        if self.increment == 0:
            raise ValueError("identity increment must not be 0")
        return self


class Column(NamedElement, Stewarded):
    """A stored column: one named, typed slot every row of a relation has.
    Example: ``orders.amount NUMBER(12,2) NOT NULL``.

    A column gets its value in at most one way besides an insert: a default,
    a generation expression, or an identity sequence.

    The column's *type use* (D-INT-TYPES) is ``data_type`` + ``nullable`` +
    ``formats`` + ``unit``, exactly ``formats.TypeUse``; the four stay flat
    fields (they mirror DDL) and ``type_use`` composes them, so the TypeUse
    rules (a unit only on numbers, formats that fit the type) apply here too.

    AI fill-in guidance: map the engine's type with
    ``engines.engine(id).read_column_type(text)`` (canonical text such as
    ``decimal(12,2)`` is accepted); nullable from NOT NULL; ``formats.parse``
    only for text columns parsed into dates or numbers (CSV, JSON); ``unit``
    for money and quantities; leave ``default``/``generated``/``identity``
    empty unless the DDL says so."""

    kind: Literal["column"] = "column"
    cam_roles: ClassVar[frozenset[str]] = frozenset(
        {"Field", "Securable", "Testable", "LineageNode", "Maskable", "KnowledgeSubject", "CanonicalMeasure"})
    data_type: DataType
    nullable: bool = True
    formats: FormatBinding | None = Field(default=None, description="Text representation(s): parse pattern of a source file, display format.")
    unit: UnitOfMeasure | None = Field(default=None, description="Unit of measure or currency for numeric columns.")
    default: Expression | None = None
    generated: GeneratedColumn | None = Field(default=None, description="Computed column (engine-generated).")
    identity: IdentityColumn | None = None
    collation: str | None = Field(default=None, description="e.g. en-ci, und-ci, C.")
    encoding: str | None = Field(default=None, description="Column compression/encoding as the engine names it: az64, zstd, Delta(ZSTD).")
    comment: str | None = Field(default=None, description="The COMMENT as stored in the engine (description is the curated text).")

    @field_validator("generated", mode="before")
    @classmethod
    def _bare_expression(cls, value: Any) -> Any:
        """v2 stored a bare Expression here; wrap it (stored by default)."""
        if isinstance(value, dict) and value.get("kind") not in (None, "generated_column"):
            return {"expression": value}
        return value

    @model_validator(mode="after")
    def _one_value_source(self) -> "Column":
        given = [n for n in ("default", "generated", "identity") if getattr(self, n) is not None]
        if len(given) > 1:
            raise ValueError(f"column {self.name!r}: {', '.join(given)} are mutually exclusive")
        if self.formats is not None or self.unit is not None:
            self.type_use  # noqa: B018  (validates the TypeUse rules)
        return self

    @property
    def type_use(self) -> TypeUse:
        """The column's type use: type, nullability, formats and unit together."""
        return TypeUse(data_type=self.data_type, nullable=self.nullable, formats=self.formats, unit=self.unit)


# ---------------------------------------------------------------------------
# Constraints


@closed_enum
class KeyKind(str, Enum):
    primary = "primary"
    unique = "unique"
    foreign = "foreign"


@closed_enum
class ReferentialAction(str, Enum):
    no_action = "no_action"
    restrict = "restrict"
    cascade = "cascade"
    set_null = "set_null"
    set_default = "set_default"


class KeyConstraint(NamedElement):
    """A primary, unique or foreign key on a relation. Example: primary key
    ``(order_id)``; foreign key ``(customer_id)`` referencing ``customers``.

    Warehouses often declare keys without enforcing them (``enforced=False``);
    ``rely=True`` says the optimizer may still trust them (join elimination).

    AI fill-in guidance: inline keys without a name get ``pk_<table>``,
    ``uq_<table>_<cols>`` or ``fk_<table>_<cols>``."""

    kind: Literal["key_constraint"] = "key_constraint"
    key_kind: KeyKind
    columns: tuple[str, ...] = Field(min_length=1, description="Column names of the owning relation, in key order.")
    references: Ref | None = link("KeyConstraint", inverse="referenced_by", default=None,
                                  description="For foreign keys: the referenced primary or unique key.")
    referenced_relation: Ref | None = link("Relation", default=None,
                                           description="For foreign keys whose target key is not declared.")
    referenced_columns: tuple[str, ...] = ()
    on_delete: ReferentialAction | None = None
    on_update: ReferentialAction | None = None
    enforced: bool = Field(default=False, description="Many warehouses declare keys without enforcing them.")
    rely: bool = Field(default=False, description="Optimizer may trust the key even if not enforced (RELY).")
    deferrable: bool = False

    @model_validator(mode="after")
    def _foreign_shape(self) -> "KeyConstraint":
        if self.key_kind == KeyKind.foreign:
            if self.references is None and self.referenced_relation is None:
                raise ValueError(f"foreign key {self.name!r} needs references or referenced_relation")
            if self.referenced_columns and len(self.referenced_columns) != len(self.columns):
                raise ValueError(f"foreign key {self.name!r}: referenced_columns must match columns in length")
        elif self.references or self.referenced_relation or self.referenced_columns or self.on_delete or self.on_update:
            raise ValueError(f"{self.key_kind.value} key {self.name!r} cannot reference another relation")
        return self


class CheckConstraint(NamedElement):
    """A rule every row must satisfy: ``CHECK (quantity > 0)``."""

    kind: Literal["check_constraint"] = "check_constraint"
    predicate: Expression
    enforced: bool | None = Field(default=None, description="None: the engine's default.")


@open_enum
class IndexMethod(str, Enum):
    btree = "btree"
    hash = "hash"
    gin = "gin"
    gist = "gist"
    brin = "brin"
    bitmap = "bitmap"
    columnstore = "columnstore"
    full_text = "full_text"
    spatial = "spatial"
    vector = "vector"
    search_optimization = "search_optimization"
    bloom_filter = "bloom_filter"
    other = "other"


class Index(NamedElement):
    """An auxiliary structure that finds rows faster without changing results.
    Typical for row stores (B-tree on ``customer_id``); columnar warehouses
    mostly use clustering and pruning instead."""

    kind: Literal["index"] = "index"
    keys: tuple[Expression, ...] = Field(min_length=1)
    method: IndexMethod = IndexMethod.btree
    method_native: str | None = None
    unique: bool = False
    where: Expression | None = Field(default=None, description="Partial index predicate.")
    include: tuple[str, ...] = Field(default=(), description="Covering columns stored in the index.")
    clustered: bool = False

    @model_validator(mode="after")
    def _native(self) -> "Index":
        check_native(self.method, self.method_native, "method")
        return self


# ---------------------------------------------------------------------------
# Storage layout (cost and speed, never meaning)


# ``StorageModel`` (row / columnar / hybrid) is ``engines.StorageModel``, re-exported here: one enum (D3-16).


@open_enum
class FileFormatKind(str, Enum):
    parquet = "parquet"
    orc = "orc"
    avro = "avro"
    csv = "csv"
    tsv = "tsv"
    json = "json"
    json_lines = "json_lines"
    xml = "xml"
    text = "text"
    arrow = "arrow"
    excel = "excel"
    protobuf = "protobuf"
    other = "other"


_DELIMITED = {FileFormatKind.csv, FileFormatKind.tsv, FileFormatKind.text}


@open_enum
class CompressionCodec(str, Enum):
    none = "none"
    snappy = "snappy"
    gzip = "gzip"
    zstd = "zstd"
    lz4 = "lz4"
    brotli = "brotli"
    lzo = "lzo"
    deflate = "deflate"
    bzip2 = "bzip2"
    xz = "xz"
    other = "other"


class Compression(ValueObject):
    """A compression codec and optional level: zstd level 3."""

    kind: Literal["compression"] = "compression"
    codec: CompressionCodec
    codec_native: str | None = None
    level: int | None = None

    @model_validator(mode="after")
    def _native(self) -> "Compression":
        check_native(self.codec, self.codec_native, "codec")
        return self


class FileFormatSpec(ValueObject):
    """How a file encodes rows. Example: CSV with header, ``;`` delimiter,
    UTF-8, gzip; or Parquet with snappy compression.

    Text-format value formats (``date_format``) are plain strings for now;
    TYPES' format codecs will replace them (see integration note).

    AI fill-in guidance: set only the options that differ from the format's
    defaults."""

    kind: Literal["file_format"] = "file_format"
    format: FileFormatKind
    format_native: str | None = None
    compression: Compression | None = None
    delimiter: str | None = None
    quote: str | None = None
    escape: str | None = None
    header: bool | None = None
    skip_rows: int | None = Field(default=None, ge=0)
    encoding: str | None = Field(default=None, description="Character set, e.g. UTF-8.")
    null_values: tuple[str, ...] = ()
    date_format: str | None = None
    timestamp_format: str | None = None
    multiline: bool | None = Field(default=None, description="JSON: one document spans lines.")

    @model_validator(mode="after")
    def _options_fit(self) -> "FileFormatSpec":
        check_native(self.format, self.format_native, "format")
        if self.format not in _DELIMITED and (self.delimiter or self.header is not None or self.skip_rows):
            raise ValueError(f"delimiter/header/skip_rows apply only to delimited text, not {self.format.value}")
        return self


@open_enum
class TableFormatKind(str, Enum):
    """An open table format: a metadata layer over data files that adds
    transactions, snapshots (time travel) and schema evolution. ``hive`` is a
    plain directory of files with no transaction log; ``native`` is the
    engine's own proprietary storage."""

    delta = "delta"
    iceberg = "iceberg"
    hudi = "hudi"
    paimon = "paimon"
    hive = "hive"
    native = "native"
    other = "other"


_TABLE_FORMAT_FILES: dict[TableFormatKind, frozenset[FileFormatKind]] = {
    TableFormatKind.delta: frozenset({FileFormatKind.parquet}),
    TableFormatKind.iceberg: frozenset({FileFormatKind.parquet, FileFormatKind.orc, FileFormatKind.avro}),
    TableFormatKind.hudi: frozenset({FileFormatKind.parquet, FileFormatKind.orc}),
    TableFormatKind.paimon: frozenset({FileFormatKind.parquet, FileFormatKind.orc, FileFormatKind.avro}),
}


@open_enum
class PartitionTransform(str, Enum):
    """How a partition value is derived from a column.

    identity: the value itself (Hive ``dt=2026-01-01``). year/month/day/hour:
    truncate a timestamp (BigQuery time-unit, Iceberg). bucket: hash into N
    buckets. truncate: first W characters, or values rounded to W. range,
    list, hash: declarative partitioning of the whole key (Postgres, Oracle).
    ingestion_time: the load time, not a column (BigQuery _PARTITIONTIME)."""

    identity = "identity"
    year = "year"
    month = "month"
    day = "day"
    hour = "hour"
    bucket = "bucket"
    truncate = "truncate"
    range = "range"
    list = "list"
    hash = "hash"
    ingestion_time = "ingestion_time"
    other = "other"


_DECLARATIVE = {PartitionTransform.range, PartitionTransform.list, PartitionTransform.hash}


class PartitionField(ValueObject):
    """One part of a partition key: a column (or expression) plus a transform."""

    kind: Literal["partition_field"] = "partition_field"
    source: Expression | None = Field(default=None, description="Column or expression; None only for ingestion_time.")
    transform: PartitionTransform = PartitionTransform.identity
    transform_native: str | None = None
    parameter: int | None = Field(default=None, description="Bucket count or truncate width.")

    @model_validator(mode="after")
    def _shape(self) -> "PartitionField":
        check_native(self.transform, self.transform_native, "transform")
        if self.transform in (PartitionTransform.bucket, PartitionTransform.truncate) and not self.parameter:
            raise ValueError(f"{self.transform.value} partitioning needs a parameter")
        if (self.source is None) != (self.transform == PartitionTransform.ingestion_time):
            raise ValueError("source is required, except for ingestion_time partitioning, which takes none")
        return self


class PartitionScheme(ValueObject):
    """How a table is split into separately stored parts so queries can skip
    the parts they do not need (partition pruning). Example: daily partitions
    on ``order_date``. ``sub_partitioning`` nests a second scheme inside each
    partition (composite partitioning)."""

    kind: Literal["partition_scheme"] = "partition_scheme"
    fields: tuple[PartitionField, ...] = Field(min_length=1)
    sub_partitioning: PartitionScheme | None = None
    require_partition_filter: bool = Field(default=False, description="Queries must filter on the partition key.")
    expiration: Duration | None = Field(default=None, description="Partitions older than this are dropped.")

    @model_validator(mode="after")
    def _declarative_uniform(self) -> "PartitionScheme":
        decl = {f.transform for f in self.fields if f.transform in _DECLARATIVE}
        if decl and (len(decl) > 1 or any(f.transform not in _DECLARATIVE for f in self.fields)):
            raise ValueError("range, list and hash partition the whole key: all fields must use the same one")
        return self


@open_enum
class ClusteringMethod(str, Enum):
    """How rows with similar key values are co-located so scans skip blocks.

    linear (= compound sort key): sorted by the keys in order. interleaved:
    equal weight to each key (Redshift). z_order / hilbert: space-filling
    curves (Delta, Iceberg). liquid: incremental adaptive clustering (Delta).
    automatic: the engine picks and maintains keys."""

    linear = "linear"
    interleaved = "interleaved"
    z_order = "z_order"
    hilbert = "hilbert"
    liquid = "liquid"
    automatic = "automatic"
    other = "other"


class Clustering(ValueObject):
    """Clustering or sort keys: Snowflake CLUSTER BY, BigQuery clustering,
    Redshift SORTKEY, ClickHouse ORDER BY, Delta ZORDER."""

    kind: Literal["clustering"] = "clustering"
    keys: tuple[Expression, ...] = ()
    method: ClusteringMethod = ClusteringMethod.linear
    method_native: str | None = None

    @model_validator(mode="after")
    def _keys(self) -> "Clustering":
        check_native(self.method, self.method_native, "method")
        if self.method != ClusteringMethod.automatic and not self.keys:
            raise ValueError(f"{self.method.value} clustering needs keys")
        return self


@closed_enum
class DistributionStyle(str, Enum):
    """How rows are spread across the nodes of an MPP engine.

    auto: engine decides. even (round robin): spread evenly. key (hash): rows
    with the same key on the same node, so joins on it need no shuffle.
    all (replicated): a full copy on every node, for small dimensions."""

    auto = "auto"
    even = "even"
    key = "key"
    all = "all"


class Distribution(ValueObject):
    """How an MPP engine spreads a table's rows across nodes (Redshift
    DISTSTYLE, Synapse DISTRIBUTION, Greenplum DISTRIBUTED BY)."""

    kind: Literal["distribution"] = "distribution"
    style: DistributionStyle
    keys: tuple[str, ...] = ()

    @model_validator(mode="after")
    def _keys(self) -> "Distribution":
        if (self.style == DistributionStyle.key) != bool(self.keys):
            raise ValueError("key distribution needs keys; other styles take none")
        return self


class Retention(ValueObject):
    """How long data and its history are kept.

    data_retention: rows or partitions older than this are deleted (TTL).
    time_travel: how far back earlier versions can be queried (AT/BEFORE,
    VERSION AS OF). fail_safe: extra recovery window run by the vendor, not
    queryable. min_snapshots: snapshots a table format keeps regardless of age."""

    kind: Literal["retention"] = "retention"
    data_retention: Duration | None = None
    time_travel: Duration | None = None
    fail_safe: Duration | None = None
    min_snapshots: int | None = Field(default=None, ge=0)


class StorageProperty(ValueObject):
    """An engine option kept as text (tuple, not dict: frozen and ordered)."""

    kind: Literal["storage_property"] = "storage_property"
    key: str
    value: str


class StorageLayout(ValueObject):
    """How and where a relation's rows are physically stored. Changes cost and
    speed, never results. Example: an Iceberg table of Parquet files in S3,
    partitioned by day of ``order_date`` and clustered by ``customer_id``.

    AI fill-in guidance: leave a field empty when the engine default applies;
    the engine's default storage model comes from its EngineProfile."""

    kind: Literal["storage_layout"] = "storage_layout"
    storage_model: StorageModel | None = None
    location: str | None = Field(default=None, description="URI of the data files (lakehouse and external tables).")
    storage_location: Ref | None = link("StorageLocation", default=None)
    file_format: FileFormatSpec | None = None
    table_format: TableFormatKind | None = None
    table_format_native: str | None = None
    table_format_version: str | None = None
    compression: Compression | None = None
    partitioning: PartitionScheme | None = None
    clustering: Clustering | None = None
    distribution: Distribution | None = None
    retention: Retention | None = None
    properties: tuple[StorageProperty, ...] = ()

    @field_validator("file_format", mode="before")
    @classmethod
    def _format_name(cls, value: Any) -> Any:
        return {"format": value} if isinstance(value, str) else value

    @model_validator(mode="after")
    def _formats_fit(self) -> "StorageLayout":
        check_native(self.table_format, self.table_format_native, "table_format")
        allowed = _TABLE_FORMAT_FILES.get(self.table_format) if self.table_format else None
        if allowed and self.file_format and self.file_format.format not in allowed:
            raise ValueError(f"{self.table_format.value} tables store {sorted(f.value for f in allowed)}, "
                             f"not {self.file_format.format.value}")
        return self


# ---------------------------------------------------------------------------
# Refresh (materialized views, dynamic tables, pre-aggregations)


@closed_enum
class RefreshStrategy(str, Enum):
    """When a stored result is recomputed. scheduled: on a cron or every N
    (Cube ``every`` without a cron is ``scheduled`` + ``every``).
    max_staleness: the engine keeps it within a lag (Snowflake TARGET_LAG) -
    a refresh MECHANISM, not the freshness promise (that is the asset's one
    FreshnessExpectation). shared: follow a named SharedRefreshPolicy (LookML
    datagroup), given in ``uses``."""

    manual = "manual"
    scheduled = "scheduled"
    on_upstream_change = "on_upstream_change"  # Observer: subscribes to upstream lineage
    incremental = "incremental"
    max_staleness = "max_staleness"            # Snowflake dynamic table TARGET_LAG, BigQuery max_staleness
    continuous = "continuous"                  # streaming: processed as events arrive
    shared = "shared"                          # a named SharedRefreshPolicy (LookML datagroup)


class RefreshPolicy(ValueObject):
    """When a derived, stored result is recomputed."""

    kind: Literal["refresh_policy"] = "refresh_policy"
    strategy: RefreshStrategy
    every: Duration | None = None
    cron: str | None = None
    max_staleness: Duration | None = None
    check_sql: str | None = Field(default=None, description="Cube refresh_key sql / LookML datagroup sql_trigger.")
    uses: Ref | None = link("SharedRefreshPolicy", default=None, description="strategy=shared: the named policy.")

    @model_validator(mode="after")
    def _shared(self) -> "RefreshPolicy":
        if (self.strategy == RefreshStrategy.shared) != (self.uses is not None):
            raise ValueError("strategy=shared goes with uses (a SharedRefreshPolicy), and only with it")
        return self


class SharedRefreshPolicy(NamedElement):
    """A named refresh policy several stored results share, so they refresh
    together (LookML datagroup, a dbt Cloud job cadence). Referenced through
    ``RefreshPolicy(strategy=shared, uses=...)``."""

    kind: Literal["shared_refresh_policy"] = "shared_refresh_policy"
    policy: RefreshPolicy


@closed_enum
class RefreshMode(str, Enum):
    full = "full"
    incremental = "incremental"
    auto = "auto"


# ---------------------------------------------------------------------------
# Relation kinds (D-PHY-10): the one answer to "what is this relation?"


@closed_enum
class RelationKind(str, Enum):
    """What a stored or registered relation IS, as one word an agent or a
    person can rely on. It is DERIVED, never typed in (D-PHY-10): from the
    class (what the engine stores), the engineering materialization (how a
    model is built) and the layer (where it sits). Deriving it means it can
    never contradict those facts.

    warehouse_table: an ordinary stored table outside the marts (landing,
    staging, intermediate). mart_table: a stored table in the business-facing
    mart layer. view: a stored query run on every read. materialized_view: a
    stored query whose result is kept and refreshed by the engine.
    dynamic_table: a materialized view the engine keeps within a target lag
    (Snowflake dynamic table, BigQuery max_staleness). external_table: files
    outside the engine, read in place. source_table: a raw landing table
    declared as a project input (dbt source). snapshot: SCD2 history captured
    from a mutable source (dbt snapshot; NOT a BigQuery "table snapshot",
    which is a clone). seed: a small CSV kept in the repository and loaded.
    incremental_model: a model updated with only new or changed rows.
    ephemeral_model: a model never stored, inlined as a CTE where used.
    streaming_table: a table kept up to date continuously from a stream, with
    an event-time watermark (Databricks streaming table, Flink sink table)."""

    warehouse_table = "warehouse_table"
    mart_table = "mart_table"
    view = "view"
    materialized_view = "materialized_view"
    dynamic_table = "dynamic_table"
    external_table = "external_table"
    source_table = "source_table"
    snapshot = "snapshot"
    seed = "seed"
    incremental_model = "incremental_model"
    ephemeral_model = "ephemeral_model"
    streaming_table = "streaming_table"


# ---------------------------------------------------------------------------
# Stored relations


class CatalogRelationBase(NamedElement, Stewarded, Versioned):
    """Base class: a relation that lives in the catalog (has a row type and an
    identity outside any one statement): stored tables, and views, which store
    only their query. v4 name (was ``StoredRelationBase``, which misdescribed
    views; the old name stays as an alias).

    AI fill-in guidance: declare columns and keys from the DDL; put every
    layout option in ``storage``. Modelling roles (fact, dimension, SCD type)
    are NOT set here: they live in dimensional.py and reference this relation."""

    cam_base_class: ClassVar[bool] = True
    cam_roles: ClassVar[frozenset[str]] = frozenset(
        {"Relation", "Dataset", "RowSource", "Securable", "Testable", "LineageNode", "DerivationSource",
         "DisambiguationTarget", "KnowledgeSubject"})

    columns: tuple[Column, ...] = Field(default=(), description="0..n: some sources declare no columns (OSI).")
    keys: tuple[KeyConstraint, ...] = ()
    checks: tuple[CheckConstraint, ...] = ()
    indexes: tuple[Index, ...] = ()
    storage: StorageLayout | None = None
    row_count_estimate: int | None = None
    size_bytes_estimate: int | None = None

    def column_names(self) -> tuple[str, ...]:
        return tuple(c.name for c in self.columns)

    def relation_kind(self, layer: "LayerKind | None" = None) -> RelationKind:
        """What this relation is (D-PHY-10). ``layer`` is the layer of the
        schema that holds it (a table in a mart schema is a mart_table)."""
        return RelationKind.mart_table if layer == LayerKind.mart else RelationKind.warehouse_table

    @model_validator(mode="after")
    def _consistent(self) -> "CatalogRelationBase":
        names = [c.name for c in self.columns]
        if len(names) != len(set(names)):
            raise ValueError(f"{self.name!r}: duplicate column names")
        if sum(k.key_kind == KeyKind.primary for k in self.keys) > 1:
            raise ValueError(f"{self.name!r}: at most one primary key")
        if names:
            known = set(names)
            for k in self.keys:
                missing = [c for c in k.columns if c not in known]
                if missing:
                    raise ValueError(f"{self.name!r}: key {k.name!r} names unknown columns {missing}")
        return self


StoredRelationBase = CatalogRelationBase
"""v3 name of ``CatalogRelationBase`` (alias, import stability)."""


@closed_enum
class CloneKind(str, Enum):
    zero_copy = "zero_copy"  # Snowflake CLONE: shares storage until changed
    shallow = "shallow"      # Delta SHALLOW CLONE: metadata only
    deep = "deep"            # Delta DEEP CLONE: copies data files
    snapshot = "snapshot"    # BigQuery table snapshot: read-only point in time


class Table(CatalogRelationBase):
    """A stored table whose rows are written by inserts or loads.

    ``temporary``: lives for one session. ``transient``: kept but without the
    vendor's fail-safe recovery. ``system_versioned``: the engine keeps row
    history and answers ``FOR SYSTEM_TIME AS OF`` (SQL:2011 temporal tables).
    ``cloned_from`` records a clone's origin, which matters for lineage."""

    kind: Literal["table"] = "table"
    temporary: bool = False
    transient: bool = False
    system_versioned: bool = Field(default=False, description="Supports FOR SYSTEM_TIME / time travel.")
    history_table: str | None = Field(default=None, description="Name of the system-versioning history table.")
    cloned_from: Ref | None = link("Relation", default=None, inverse="clones")
    clone_kind: CloneKind | None = None

    @model_validator(mode="after")
    def _table_rules(self) -> "Table":
        if self.temporary and self.transient:
            raise ValueError(f"{self.name!r}: temporary and transient are exclusive")
        if (self.cloned_from is None) != (self.clone_kind is None):
            raise ValueError(f"{self.name!r}: cloned_from and clone_kind go together")
        if self.history_table and not self.system_versioned:
            raise ValueError(f"{self.name!r}: history_table needs system_versioned")
        return self


class View(CatalogRelationBase):
    """A stored query that runs each time it is read. ``secure`` hides the
    definition and blocks optimizations that could leak rows."""

    kind: Literal["view"] = "view"
    cam_roles: ClassVar[frozenset[str]] = frozenset({"LineageProcess"})
    definition_sql: str | None = None
    query: QueryExpression | None = None
    secure: bool = False

    def relation_kind(self, layer: "LayerKind | None" = None) -> RelationKind:
        return RelationKind.view


class MaterializedView(CatalogRelationBase):
    """A stored query whose result is kept and refreshed. A Snowflake dynamic
    table is a MaterializedView with ``refresh.strategy = max_staleness``
    (TARGET_LAG) and a ``refresh_mode`` (D-PHY-06)."""

    kind: Literal["materialized_view"] = "materialized_view"
    cam_roles: ClassVar[frozenset[str]] = frozenset({"LineageProcess"})
    definition_sql: str | None = None
    query: QueryExpression | None = None
    refresh: RefreshPolicy | None = None
    refresh_mode: RefreshMode | None = None

    def relation_kind(self, layer: "LayerKind | None" = None) -> RelationKind:
        if self.refresh is not None and self.refresh.strategy == RefreshStrategy.max_staleness:
            return RelationKind.dynamic_table
        return RelationKind.materialized_view


class ExternalTable(CatalogRelationBase):
    """A table whose files live outside the engine, which only reads them
    (Snowflake external table, BigQuery external table, Hive external)."""

    kind: Literal["external_table"] = "external_table"
    location: str
    file_format: FileFormatSpec | None = None

    def relation_kind(self, layer: "LayerKind | None" = None) -> RelationKind:
        return RelationKind.external_table

    @field_validator("file_format", mode="before")
    @classmethod
    def _format_name(cls, value: Any) -> Any:
        """v2 stored the format as a bare string."""
        return {"format": value} if isinstance(value, str) else value


StoredRelation = Annotated[Union[Table, View, MaterializedView, ExternalTable], Field(discriminator="kind")]


# ---------------------------------------------------------------------------
# Containers


@open_enum
class StorageProvider(str, Enum):
    s3 = "s3"
    gcs = "gcs"
    azure_blob = "azure_blob"
    adls = "adls"
    hdfs = "hdfs"
    local = "local"
    sftp = "sftp"
    snowflake_stage = "snowflake_stage"
    databricks_volume = "databricks_volume"
    other = "other"


class StorageLocation(NamedElement, Stewarded):
    """A named place where files live: an S3 prefix, a Snowflake stage, a
    Databricks volume. File drops land here and external tables read from it.

    AI fill-in guidance: never put credentials here; name the integration that
    holds them in ``extensions``."""

    kind: Literal["storage_location"] = "storage_location"
    uri: str
    provider: StorageProvider
    provider_native: str | None = None
    default_file_format: FileFormatSpec | None = None

    @model_validator(mode="after")
    def _native(self) -> "StorageLocation":
        check_native(self.provider, self.provider_native, "provider")
        return self


class Schema(NamedElement, Stewarded):
    """A namespace that groups relations inside a database. Also called a
    namespace (Iceberg) or dataset (BigQuery). The medallion tier (bronze,
    silver, gold) is declared on the WarehouseLayer that lists the schema."""

    kind: Literal["schema"] = "schema"
    layer: LayerKind | None = Field(default=None, description=(
        "Layer of a schema that no WarehouseLayer lists. When a WarehouseLayer lists this schema, the layer is "
        "declared THERE and this must be empty or equal (ENG12)."))
    layer_native: str | None = None
    relations: tuple[StoredRelation, ...] = ()

    @model_validator(mode="after")
    def _native(self) -> "Schema":
        check_native(self.layer, self.layer_native, "layer")
        return self


class Database(NamedElement, Stewarded):
    """The top namespace inside an engine. Also called a catalog (Unity
    Catalog, Iceberg, Trino) or project (BigQuery)."""

    kind: Literal["database"] = "database"
    schemas: tuple[Schema, ...] = ()
    registered_in: Ref | None = link("MetadataCatalog", default=None, inverse="registers")


@closed_enum
class CatalogRole(str, Enum):
    technical = "technical"  # engines look tables up here (metastore)
    discovery = "discovery"  # people search, document and govern here


@open_enum
class MetadataCatalogKind(str, Enum):
    hive_metastore = "hive_metastore"
    glue = "glue"
    unity = "unity"
    polaris = "polaris"
    nessie = "nessie"
    iceberg_rest = "iceberg_rest"
    snowflake_horizon = "snowflake_horizon"
    bigquery = "bigquery"
    dataplex = "dataplex"
    purview = "purview"
    datahub = "datahub"
    openmetadata = "openmetadata"
    atlan = "atlan"
    collibra = "collibra"
    dbt_catalog = "dbt_catalog"
    other = "other"


class MetadataCatalog(NamedElement, Stewarded):
    """A service that registers datasets so engines can find them (technical
    catalog / metastore: Glue, Unity, Iceberg REST) or so people can find and
    govern them (discovery catalog: DataHub, Atlan). In a lakehouse several
    engines share one technical catalog."""

    kind: Literal["metadata_catalog"] = "metadata_catalog"
    catalog_kind: MetadataCatalogKind
    catalog_kind_native: str | None = None
    catalog_role: CatalogRole = CatalogRole.technical
    uri: str | None = None

    @model_validator(mode="after")
    def _native(self) -> "MetadataCatalog":
        check_native(self.catalog_kind, self.catalog_kind_native, "catalog_kind")
        return self


class DataSource(NamedElement, Stewarded):
    """A connection to an engine (warehouse, lakehouse, operational database).

    The engine is named ONCE, by ``engine_profile`` (decision 3): the TYPES
    EngineProfile id (snowflake, postgres, oracle ...), written as a plain
    string. Capabilities, type mappings, identifier rules and SQL rendering
    all come from that profile.

    AI fill-in guidance: set ``engine_profile``; put account/host/warehouse in
    ``connection.properties`` and only a SecretRef for the credential."""

    kind: Literal["data_source"] = "data_source"
    engine_profile: Ref = link("EngineProfile", inverse="used_by",
                               description="REQUIRED: the engine profile id, e.g. snowflake, postgres.")
    connection: ConnectionSettings | None = Field(
        default=None, description="Non-secret connection properties plus a SecretRef; never a password (D-INT-TYPES).")

    def profile(self) -> Any:
        """The engines.EngineProfile of this source, or None when the id is not registered."""
        reg = engine_registry()
        eid = self.engine_profile.ref
        return reg.get(eid) if eid in reg.ids() else None

    def connection_findings(self) -> list[str]:
        """Connection properties the profile does not know, or required ones
        missing, and a connection that names another engine (one engine per source)."""
        prof = self.profile()
        out = self.connection.check_against(prof) if (prof is not None and self.connection is not None) else []
        other = getattr(self.connection, "engine", None) if self.connection is not None else None
        if other and other != self.engine_profile.ref:
            out.append(f"connection.engine {other!r} disagrees with engine_profile {self.engine_profile.ref!r}")
        return out

    databases: tuple[Database, ...] = ()
    storage_locations: tuple[StorageLocation, ...] = ()


# ---------------------------------------------------------------------------
# Migration helper for the v2 -> v3 physical shapes (called by versioning.py)

_V2_METHOD = {"range": "range", "list": "list", "hash": "hash", "cluster": "bucket"}


def upgrade_v2_relation(rel: dict[str, Any]) -> tuple[dict[str, Any], str | None]:
    """Rewrite one v2 stored-relation dict to the v3 shape.

    Moves ``partitioning`` and ``clustering`` into ``storage`` (v2
    PartitionScheme(method, keys, granularity) becomes PartitionFields) and
    removes ``scd_type``, which is returned so the caller can attach it to a
    DimensionTable role (dimensional.py). Returns (new dict, scd_type or None).
    ``Column.generated`` and ``ExternalTable.file_format`` need no migration:
    their v2 shapes are accepted and wrapped on load."""
    rel = dict(rel)
    scd = rel.pop("scd_type", None)
    storage = dict(rel.get("storage") or {})
    part = rel.pop("partitioning", None)
    if part:
        method = part.get("method", "range")
        if method == "time_unit":
            transform = (part.get("granularity") or "day").lower()
            transform = transform if transform in ("year", "month", "day", "hour") else "day"
        else:
            transform = _V2_METHOD.get(method, "identity")
        fields = [{"source": k, "transform": transform, **({"parameter": 16} if transform == "bucket" else {})}
                  for k in part.get("keys", [])]
        storage["partitioning"] = {"fields": fields}
    clus = rel.pop("clustering", None)
    if clus:
        storage["clustering"] = {"keys": clus}
    if storage:
        rel["storage"] = storage
    return rel, scd


PartitionScheme.model_rebuild()
