"""Data engineering: how data gets in, how it is transformed, when it runs,
what it promises, and where it is deployed.

Decision D-ENG-01 (declarative boundary): this module models what pipelines,
ingestions and transformations ARE and PROMISE (definitions, dependencies,
schedules, materializations, freshness and service levels, schema-change
rules, environments), not what happened on each run. Run logs, task
instances, retries taken and infrastructure (clusters, containers, secrets)
belong to the orchestrator and to OpenLineage run events. The one exception
is ``ObservedState``: an optional, latest-only status on an asset or
pipeline (last status and the newest data timestamp), because agents need
"how fresh is this?" for provenance footers. It is a cache, never a history.

Shape (compositions unless noted):
DataProject (a dbt project, SQLMesh project, Dagster code location ...)
  |- SourceSystem          operational systems outside the platform
  |- Ingestion             how data is copied in (batch, CDC, stream, file, API)
  |- Source > SourceTable  declared raw landing tables (dbt sources)
  |- Seed, SnapshotModel, TransformationModel   (assets the project builds)
  |- Exposure              downstream uses (dashboards, ML, apps)
  |- Pipeline > Task       orchestration (DAGs, schedules, triggers)
  '- Environment           dev / ci / staging / prod deployment targets

Tests and contracts are NOT redefined here: assets reference
governance.DataContract, whose QualityChecks hold the tests (D-ENG-07).
Lineage is derived from declared dependencies (``table_lineage``) and
recorded with governance.LineageEdge (D-ENG-08).
"""
from __future__ import annotations

import re
from datetime import date, datetime, time
from enum import Enum
from typing import Annotated, Any, Callable, ClassVar, Literal, Union

from pydantic import Field, model_validator

from .analysis import Finding
from .core import (
    Duration, ExpressionText, FrozenDict, Grain, NamedElement, Ref, StrSet, TimeUnit, ValueObject, Versioned,
    check_native, closed_enum, link, open_enum,
)
from .stewardship import Stewarded
from .stewardship import criticality_of, is_certified, is_deprecated
from .dimensional import SCDColumns, TableGrain, Warehouse, all_aggregates
from .governance import (  # LineageIdentity moved to governance at integration (D-INT-OL)
    STAGE_FOR_LAYER, STAGE_RANK, CheckStage, Criticality, FreshnessExpectation, LineageIdentity,
)
from .physical import (
    FileFormatKind, FileFormatSpec, Index, LayerKind, RefreshMode, RefreshPolicy, RefreshStrategy, RelationKind,
    SharedRefreshPolicy, StorageLayout,
)
from .sql import Expression, QueryExpression

# Roles: every class declares its own ``cam_roles``; the semantic classes declare
# ``DerivationSource`` themselves (the interim ENGINEERING_ROLES table was folded
# into the classes at integration, D-INT-ROLES).


# ---------------------------------------------------------------------------
# Promises shared by assets, pipelines and contracts
# Freshness reuses governance.FreshnessExpectation (KNOWLEDGE owns it; D-ENG-07).


@closed_enum
class ServiceLevelObjective(str, Enum):
    """What a service level promises (Data Contract Specification /
    ODCS service levels). freshness: data at most this old. latency: from
    source change to availability. timeliness: available by a time of day.
    frequency: updated at least this often. availability and completeness:
    a percentage. retention: kept at least this long.

    v4: ``freshness`` is NOT a service level any more (decision 3, one home):
    the freshness promise is the object's ``stewardship.freshness``
    (FreshnessExpectation); v3 freshness service levels are moved there by
    the migration."""

    latency = "latency"
    timeliness = "timeliness"
    frequency = "frequency"
    availability = "availability"
    completeness = "completeness"
    retention = "retention"


_NEEDS_DURATION = {ServiceLevelObjective.latency,
                   ServiceLevelObjective.frequency, ServiceLevelObjective.retention}


class ServiceLevel(ValueObject):
    """One measurable promise to consumers, e.g. "daily marts ready by 06:00
    Asia/Jakarta" (timeliness) or "99.5% of days on time" (availability).

    AI fill-in guidance: one objective per ServiceLevel; give the window over
    which a percentage is measured."""

    kind: Literal["service_level"] = "service_level"
    objective: ServiceLevelObjective
    threshold: Duration | None = None
    available_by: time | None = None
    timezone: str | None = Field(default=None, description="IANA zone for available_by.")
    percentage: float | None = Field(default=None, ge=0, le=100)
    window: Duration | None = Field(default=None, description="Measurement window, e.g. 30 days.")
    description: str | None = None

    @model_validator(mode="after")
    def _shape(self) -> "ServiceLevel":
        o = self.objective
        if o in _NEEDS_DURATION and self.threshold is None:
            raise ValueError(f"{o.value} service level needs a threshold duration")
        if o == ServiceLevelObjective.timeliness and not (self.available_by and self.timezone):
            raise ValueError("timeliness needs available_by and timezone")
        if o in (ServiceLevelObjective.availability, ServiceLevelObjective.completeness) and self.percentage is None:
            raise ValueError(f"{o.value} needs a percentage")
        return self


class RetryPolicy(ValueObject):
    """How a failed task is retried: 3 retries, 5 minutes apart, doubling."""

    kind: Literal["retry_policy"] = "retry_policy"
    retries: int = Field(default=0, ge=0)
    delay: Duration | None = None
    backoff: Literal["fixed", "linear", "exponential"] = "fixed"
    max_delay: Duration | None = None


class ObservedState(ValueObject):
    """The latest known status of an asset or pipeline, kept as a cache for
    display and provenance (the newest data timestamp answers "how fresh?").
    Latest only: run history lives in the orchestrator (D-ENG-01)."""

    kind: Literal["observed_state"] = "observed_state"
    status: Literal["success", "warn", "failed", "running", "skipped", "unknown"] = "unknown"
    observed_at: datetime
    latest_data_at: datetime | None = None
    row_count: int | None = None


class BackfillPolicy(ValueObject):
    """How history is (re)built in slices: from ``earliest``, one
    ``partition_grain`` at a time, reprocessing the last ``lookback`` on every
    run to catch late-arriving data.

    AI fill-in guidance: set lookback to how late data can arrive."""

    kind: Literal["backfill_policy"] = "backfill_policy"
    partition_grain: TimeUnit
    earliest: date | None = None
    lookback: Duration | None = None
    max_partitions_per_run: int | None = Field(default=None, ge=1)
    parallel: bool = False


# ---------------------------------------------------------------------------
# Schema evolution and change policy


@closed_enum
class SchemaChangeKind(str, Enum):
    add_column = "add_column"
    drop_column = "drop_column"
    rename_column = "rename_column"
    widen_type = "widen_type"          # int -> bigint, varchar(10) -> varchar(50)
    narrow_type = "narrow_type"
    change_type = "change_type"        # string -> date
    make_nullable = "make_nullable"
    make_required = "make_required"
    reorder_columns = "reorder_columns"


@closed_enum
class ChangeAction(str, Enum):
    allow = "allow"
    warn = "warn"
    block = "block"
    new_version = "new_version"  # allowed only as a new major version of the asset or contract


@closed_enum
class CompatibilityMode(str, Enum):
    """Schema-registry compatibility (Confluent naming).

    backward: readers on the NEW schema can read data written with the OLD
    one. forward: readers on the OLD schema can read NEW data (downstream
    consumers keep working). full: both. none: no promise."""

    backward = "backward"
    forward = "forward"
    full = "full"
    none = "none"


_BREAKS = {
    CompatibilityMode.backward: {SchemaChangeKind.make_required, SchemaChangeKind.narrow_type,
                                 SchemaChangeKind.change_type, SchemaChangeKind.rename_column},
    CompatibilityMode.forward: {SchemaChangeKind.drop_column, SchemaChangeKind.rename_column, SchemaChangeKind.widen_type,
                                SchemaChangeKind.change_type, SchemaChangeKind.make_nullable},
}
_BREAKS[CompatibilityMode.full] = _BREAKS[CompatibilityMode.backward] | _BREAKS[CompatibilityMode.forward]


class SchemaChangeRule(ValueObject):
    kind: Literal["schema_change_rule"] = "schema_change_rule"
    change: SchemaChangeKind
    action: ChangeAction


@closed_enum
class NewColumnHandling(str, Enum):
    """What a load does with columns the target does not have yet.
    evolve: add them. ignore: drop them. fail: stop the load. rescue: keep
    them in one catch-all column (Databricks Auto Loader _rescued_data)."""

    evolve = "evolve"
    ignore = "ignore"
    fail = "fail"
    rescue = "rescue"


class SchemaEvolutionPolicy(ValueObject):
    """How an asset's schema may change over time and what happens when the
    source changes. Example: forward-compatible, new columns added
    automatically, drops blocked, renames only in a new version.

    AI fill-in guidance: consumer-facing marts are usually forward
    compatible; landing tables usually evolve or rescue."""

    kind: Literal["schema_evolution_policy"] = "schema_evolution_policy"
    compatibility: CompatibilityMode = CompatibilityMode.none
    new_columns: NewColumnHandling = NewColumnHandling.evolve
    rescue_column: str | None = None
    rules: tuple[SchemaChangeRule, ...] = ()

    @model_validator(mode="after")
    def _consistent(self) -> "SchemaEvolutionPolicy":
        changes = [r.change for r in self.rules]
        if len(set(changes)) != len(changes):
            raise ValueError("one rule per schema change kind")
        breaking = _BREAKS.get(self.compatibility, set())
        bad = [r.change.value for r in self.rules if r.action == ChangeAction.allow and r.change in breaking]
        if bad:
            raise ValueError(f"{self.compatibility.value} compatibility cannot allow {bad}")
        if (self.new_columns == NewColumnHandling.rescue) != (self.rescue_column is not None):
            raise ValueError("rescue_column is required for, and only for, new_columns=rescue")
        return self

    def action_for(self, change: SchemaChangeKind) -> ChangeAction:
        """Declared action, else block what the compatibility mode forbids."""
        for r in self.rules:
            if r.change == change:
                return r.action
        return ChangeAction.block if change in _BREAKS.get(self.compatibility, set()) else ChangeAction.allow


# ---------------------------------------------------------------------------
# Shift-left quality (D-ENG-12, D-ENG-13). KNOWLEDGE owns the check itself
# (governance.QualityCheck, with its ``stage``: source_contract, ingestion,
# staging, transform, mart, serving) and the ``Criticality`` vocabulary. Here a
# check is ATTACHED to the ingestion, asset or pipeline that runs it, saying
# what it is evidence of and whether a failure stops the flow.


@closed_enum
class QualityDimension(str, Enum):
    """What a check is evidence of (the classic data-quality dimensions).

    freshness: data is recent enough (newest row not older than N hours).
    completeness: nothing is missing (all expected rows, partitions and
    required values arrived; e.g. today's row count is within 5% of the ERP's).
    validity: values follow the rules (accepted codes, ranges, formats).
    uniqueness: no duplicates at the declared grain. consistency: two places
    agree (rollup totals equal the base fact; FK values exist). accuracy:
    values match the real world or a trusted reference. volume: row count is
    in the expected band. schema: columns and types match the contract."""

    freshness = "freshness"
    completeness = "completeness"
    validity = "validity"
    uniqueness = "uniqueness"
    consistency = "consistency"
    accuracy = "accuracy"
    volume = "volume"
    schema = "schema"


# Which governance check spec kinds can serve as evidence for a dimension
# (used by check_project when the QualityCheck resolves; ENG08).
QUALITY_DIMENSION_SPECS: dict[QualityDimension, frozenset[str]] = {
    QualityDimension.freshness: frozenset({"freshness_check", "custom_sql_check"}),
    QualityDimension.completeness: frozenset({"completeness_check", "row_count_check", "not_null_check",
                                              "custom_sql_check"}),
    QualityDimension.uniqueness: frozenset({"unique_check", "custom_sql_check"}),
    QualityDimension.volume: frozenset({"row_count_check", "custom_sql_check"}),
    QualityDimension.consistency: frozenset({"relationship_check", "row_count_check", "custom_sql_check",
                                             "expression_check"}),
}


class CheckAttachment(ValueObject):
    """Attaches one quality check (defined once, in a DataContract, by
    KNOWLEDGE's QualityCheck, which also says the stage it runs at) to the
    ingestion, asset or pipeline that runs it, saying what it is evidence of
    and whether a failure stops the flow. Example: "erp_orders_complete" is
    attached to the ERP ingestion as completeness evidence and blocks the
    daily pipeline when it fails.

    AI fill-in guidance: attach each check to the EARLIEST step that can see
    the problem (its QualityCheck.stage says which stage that is); make
    freshness and completeness checks on critical data blocking; never copy
    the check's SQL here, reference it."""

    kind: Literal["check_attachment"] = "check_attachment"
    check: Ref = link("QualityCheck", inverse="attached_at")
    dimension: QualityDimension = Field(description="What the check is evidence of; verified against its spec (ENG08).")
    blocking: bool = Field(default=True, description="A failure stops downstream steps (circuit breaker).")


def _attachments_rule(owner: str, criticality: "Criticality | None", checks: tuple[CheckAttachment, ...]) -> None:
    """Local shape rule: one check is attached once. (The critical-data rule
    is a FINDING, ENG15 in ``check_shift_left``, so a draft still loads, L3-18.)"""
    refs = [c.check.ref for c in checks]
    if len(set(refs)) != len(refs):
        raise ValueError(f"{owner}: the same check is attached twice")


def critical_checks_missing(criticality: "Criticality | None", checks: tuple[CheckAttachment, ...]) -> list[str]:
    """Critical data must carry blocking freshness AND completeness checks:
    the dimensions still missing (empty when fine or not critical)."""
    if criticality != Criticality.critical:
        return []
    have = {c.dimension for c in checks if c.blocking}
    return [d.value for d in (QualityDimension.freshness, QualityDimension.completeness) if d not in have]


# ---------------------------------------------------------------------------
# Sources and ingestion


@open_enum
class SystemKind(str, Enum):
    relational_database = "relational_database"
    nosql_database = "nosql_database"
    saas_application = "saas_application"
    api = "api"
    file_store = "file_store"
    event_stream = "event_stream"
    spreadsheet = "spreadsheet"
    mainframe = "mainframe"
    other = "other"


class SourceSystem(NamedElement, Stewarded):
    """An operational system outside the data platform that data comes from:
    an ERP database, a warehouse-management system, a CRM, a payment API, a
    Kafka topic.

    AI fill-in guidance: one per system; reference its TYPES EngineProfile
    when it is a database, and list the objects (tables, endpoints, topics)
    the platform reads."""

    kind: Literal["source_system"] = "source_system"
    system_kind: SystemKind
    system_kind_native: str | None = None
    technology: str | None = Field(default=None, description="postgres, sap_s4, salesforce, kafka ...")
    engine_profile: Ref | None = link("EngineProfile", default=None)
    data_source: Ref | None = link("DataSource", default=None, description="Its physical catalog, when described.")
    objects: tuple[str, ...] = Field(default=(), description="Tables, endpoints or topics offered.")

    @model_validator(mode="after")
    def _native(self) -> "SourceSystem":
        check_native(self.system_kind, self.system_kind_native, "system_kind")
        return self


class BatchExtract(ValueObject):
    """Periodic copy: the whole object each time (full refresh) or only rows
    whose cursor column moved past the last value seen (incremental)."""

    kind: Literal["batch_extract"] = "batch_extract"
    replication: Literal["full_refresh", "incremental"] = "full_refresh"
    cursor_field: str | None = None
    lookback: Duration | None = Field(default=None, description="Re-read this far behind the cursor for late updates.")

    @model_validator(mode="after")
    def _cursor(self) -> "BatchExtract":
        if (self.replication == "incremental") != (self.cursor_field is not None):
            raise ValueError("cursor_field is required for, and only for, incremental extracts")
        return self


@closed_enum
class CaptureMethod(str, Enum):
    """log_based: read the database's change log (Postgres WAL, MySQL binlog,
    Oracle redo) - sees every insert, update and delete, low load on the
    source. query_based: poll with ``WHERE updated_at > last`` - simple, but
    misses hard deletes and intermediate updates. trigger_based: database
    triggers write changes to a shadow table."""

    log_based = "log_based"
    query_based = "query_based"
    trigger_based = "trigger_based"


class ChangeDataCapture(ValueObject):
    """Change data capture (CDC): copy only the changes made in the source,
    as a stream of insert, update and delete events.

    AI fill-in guidance: log-based needs no cursor; query-based needs one and
    cannot see hard deletes."""

    kind: Literal["change_data_capture"] = "change_data_capture"
    capture: CaptureMethod
    cursor_field: str | None = Field(default=None, description="Query-based: the watermark column (updated_at).")
    log_source: str | None = Field(default=None, description="Log-based: wal, binlog, redo, change_tracking ...")
    initial_snapshot: Literal["initial", "never", "when_needed"] = "initial"
    deletes: Literal["hard_delete", "soft_delete", "ignore", "not_detected"] = "soft_delete"
    operation_column: str | None = Field(default=None, description="Column carrying I/U/D on landed rows.")
    sequence_column: str | None = Field(default=None, description="Ordering column (LSN, SCN) for applying changes.")

    @model_validator(mode="after")
    def _capture_rules(self) -> "ChangeDataCapture":
        if self.capture == CaptureMethod.query_based:
            if not self.cursor_field:
                raise ValueError("query-based CDC needs a cursor_field")
            if self.deletes == "hard_delete":
                raise ValueError("query-based CDC cannot detect hard deletes")
            if self.log_source:
                raise ValueError("query-based CDC reads no log")
        elif self.capture == CaptureMethod.log_based and self.cursor_field:
            raise ValueError("log-based CDC reads the change log, not a cursor column")
        return self


@open_enum
class StreamPlatform(str, Enum):
    kafka = "kafka"
    kinesis = "kinesis"
    pubsub = "pubsub"
    event_hubs = "event_hubs"
    pulsar = "pulsar"
    redpanda = "redpanda"
    other = "other"


class StreamIngestion(ValueObject):
    """Continuous ingestion from an event-streaming platform topic. The event
    time, watermark and allowed lateness are the stream's freshness and
    completeness semantics: a window is complete once the watermark passes it."""

    kind: Literal["stream_ingestion"] = "stream_ingestion"
    platform: StreamPlatform
    platform_native: str | None = None
    topic: str
    event_time_field: str | None = Field(default=None, description="Field holding when the event happened.")
    watermark_delay: Duration | None = Field(default=None, description="How far the watermark trails the newest event time.")
    allowed_lateness: Duration | None = Field(default=None, description="Events later than this behind the watermark are dropped or quarantined.")
    dead_letter: str | None = Field(default=None, description="Topic or table receiving records that fail to parse or validate.")
    delivery: Literal["at_most_once", "at_least_once", "exactly_once"] = "at_least_once"
    message_format: FileFormatSpec | None = None
    schema_registry: str | None = Field(default=None, description="Name of the schema registry subject or service.")
    starting_position: Literal["earliest", "latest"] = "latest"
    micro_batch: Duration | None = Field(default=None, description="Trigger interval for micro-batch engines.")

    @model_validator(mode="after")
    def _native(self) -> "StreamIngestion":
        check_native(self.platform, self.platform_native, "platform")
        if (self.watermark_delay or self.allowed_lateness) and not self.event_time_field:
            raise ValueError("a watermark or allowed lateness needs event_time_field")
        return self


class FileDrop(ValueObject):
    """Ingest files that arrive in a storage location (a partner drops CSVs
    into a bucket every night)."""

    kind: Literal["file_drop"] = "file_drop"
    location: Ref = link("StorageLocation", inverse="ingested_by")
    path_pattern: str = Field(description="Glob or regex of file paths: orders/*.csv.gz")
    file_format: FileFormatSpec
    arrival: Literal["event_notification", "polling", "scheduled_scan"] = "scheduled_scan"
    after_load: Literal["keep", "archive", "delete"] = "keep"
    dedupe_by: Literal["file_name", "checksum", "none"] = "file_name"


@open_enum
class ApiAuthKind(str, Enum):
    none = "none"
    api_key = "api_key"
    oauth2 = "oauth2"
    basic = "basic"
    other = "other"


class ApiExtract(ValueObject):
    """Ingest from an HTTP API. Secrets are never stored: only the kind of
    authentication."""

    kind: Literal["api_extract"] = "api_extract"
    endpoint: str
    http_method: Literal["GET", "POST"] = "GET"
    pagination: Literal["none", "offset", "page", "cursor", "link_header", "token"] = "none"
    incremental_parameter: str | None = Field(default=None, description="Query parameter carrying the last cursor value.")
    auth_kind: ApiAuthKind = ApiAuthKind.none
    auth_kind_native: str | None = None
    rate_limit_per_minute: int | None = None
    records_path: str | None = Field(default=None, description="JSON path to the records in a response.")

    @model_validator(mode="after")
    def _native(self) -> "ApiExtract":
        check_native(self.auth_kind, self.auth_kind_native, "auth_kind")
        return self


IngestionMethod = Annotated[Union[BatchExtract, ChangeDataCapture, StreamIngestion, FileDrop, ApiExtract],
                            Field(discriminator="kind")]


@open_enum
class ConnectorTool(str, Enum):
    fivetran = "fivetran"
    airbyte = "airbyte"
    debezium = "debezium"
    kafka_connect = "kafka_connect"
    snowpipe = "snowpipe"
    dlt = "dlt"
    meltano = "meltano"
    stitch = "stitch"
    aws_dms = "aws_dms"
    adf_copy = "adf_copy"
    custom = "custom"
    other = "other"


class Connector(ValueObject):
    """The tool that runs an ingestion (Fivetran, Airbyte, Debezium, dlt ...)."""

    kind: Literal["connector"] = "connector"
    tool: ConnectorTool
    tool_native: str | None = None
    connector_name: str | None = None
    managed: bool = True

    @model_validator(mode="after")
    def _native(self) -> "Connector":
        check_native(self.tool, self.tool_native, "tool")
        return self


@closed_enum
class WriteDisposition(str, Enum):
    """How landed rows are written. append: add every row (keeps all versions
    or events). merge: upsert on the primary key (keeps the latest). replace:
    overwrite the whole target each run."""

    append = "append"
    merge = "merge"
    replace = "replace"


class IngestionStream(ValueObject):
    """One source object copied into one target (a table of the ERP into one
    landing table)."""

    kind: Literal["ingestion_stream"] = "ingestion_stream"
    source_object: str
    target: Ref = link("Dataset", inverse="loaded_by")
    primary_key: tuple[str, ...] = ()
    write: WriteDisposition = WriteDisposition.append
    columns: tuple[str, ...] = Field(default=(), description="Column selection; empty means all.")
    history_mode: bool = Field(default=False, description="Keep every version at landing (SCD2 history, Fivetran history mode).")

    @model_validator(mode="after")
    def _merge_key(self) -> "IngestionStream":
        if self.write == WriteDisposition.merge and not self.primary_key:
            raise ValueError(f"stream {self.source_object!r}: merge needs a primary_key")
        return self


class Ingestion(NamedElement, Stewarded, Versioned):
    """A declared extract-load job: copy these objects from that source system
    into these landing tables, by this method, on this schedule. Example: ERP
    orders and order lines by log-based CDC into raw_erp every 15 minutes.

    AI fill-in guidance: one Ingestion per connector configuration; list one
    stream per source object."""

    kind: Literal["ingestion"] = "ingestion"
    cam_roles: ClassVar[frozenset[str]] = frozenset({"LineageProcess"})
    source_system: Ref = link("SourceSystem", inverse="extracted_by")
    method: IngestionMethod
    connector: Connector | None = None
    streams: tuple[IngestionStream, ...] = Field(min_length=1)
    schedule: Trigger | None = None
    schema_evolution: SchemaEvolutionPolicy | None = None
    service_levels: tuple[ServiceLevel, ...] = ()
    checks: tuple[CheckAttachment, ...] = Field(default=(), description="Checks run as data lands (shift left).")
    lineage_identity: LineageIdentity | None = Field(default=None, description="OpenLineage job name.")
    observed: ObservedState | None = None

    @model_validator(mode="after")
    def _streams(self) -> "Ingestion":
        _attachments_rule(self.name, criticality_of(self), self.checks)
        names = [s.source_object for s in self.streams]
        if len(set(names)) != len(names):
            raise ValueError(f"{self.name}: a source object is ingested twice")
        if isinstance(self.method, ChangeDataCapture) and self.method.deletes == "hard_delete":
            if any(s.write == WriteDisposition.append for s in self.streams):
                raise ValueError(f"{self.name}: hard deletes cannot be applied to append-only streams")
        return self


# ---------------------------------------------------------------------------
# Assets (things the project declares or builds)


class AssetBase(NamedElement, Stewarded, Versioned):
    """Base class: a registered data asset of a project (a source table, seed,
    snapshot or transformation model). It ``produces`` a physical relation,
    may carry a contract, promise service levels and show its latest
    observed state.

    Identity (decision 1): the RELATION an agent queries is the identity
    agents resolve to; the asset is how that relation is built. Search,
    ranking, usage and lineage signals attach to the produced relation, so
    an asset and its relation are never two candidates for one concept.

    Freshness (decision 3): the promise is ``stewardship.freshness`` (one
    FreshnessExpectation per object; a Source's is the default for its
    tables, ``stewardship.freshness_of``).

    Layer (decision 3): derived by ``layer_of`` from the relation's schema and
    the WarehouseLayer listing it. ``layer`` here is only for assets without a
    stored relation (ephemeral models) or schemas no layer lists; ENG12
    reports a declared layer that disagrees with the derived one."""

    cam_base_class: ClassVar[bool] = True
    cam_roles: ClassVar[frozenset[str]] = frozenset(
        {"Dataset", "DataAsset", "DerivationSource", "LineageNode", "KnowledgeSubject", "DisambiguationTarget"})

    produces: Ref | None = link("Relation", default=None, inverse="produced_by",
                                description="The table or view this asset builds or declares (the identity agents query).")
    layer: LayerKind | None = None
    layer_native: str | None = None
    contract: Ref | None = link("DataContract", default=None, inverse="governs_asset")
    service_levels: tuple[ServiceLevel, ...] = ()
    checks: tuple[CheckAttachment, ...] = Field(default=(), description="Quality checks guarding this asset, with their stage.")
    lineage_identity: LineageIdentity | None = Field(default=None, description="OpenLineage dataset name.")
    duplicate_of: Ref | None = link("DerivationSource", default=None, inverse="duplicated_by",
                                    description="A known near-duplicate of this canonical object; must be deprecated.")
    observed: ObservedState | None = None

    @model_validator(mode="after")
    def _asset_checks(self) -> "AssetBase":
        check_native(self.layer, self.layer_native, "layer")
        _attachments_rule(self.name, criticality_of(self), self.checks)
        if self.duplicate_of is not None and not is_deprecated(self):
            raise ValueError(f"{self.name}: a non-derived duplicate of {self.duplicate_of.ref!r} must be deprecated "
                             "(or declared as a DerivedArtifact)")
        return self

    @property
    def relation(self) -> Ref | None:
        """Read-only alias of ``produces`` (the v3 field name), for readers."""
        return self.produces

    @property
    def relation_kind(self) -> "RelationKind":
        return relation_kind_of(self)


class SourceTable(AssetBase):
    """A raw landing table declared as an input of the project (a dbt source
    table): data loaded by an ingestion, read by staging models.

    AI fill-in guidance: set loaded_at_field and stewardship.freshness;
    staging models are the only models that should read it."""

    kind: Literal["source_table"] = "source_table"
    identifier: str | None = Field(default=None, description="Physical table name when it differs from name.")
    loaded_at_field: str | None = None
    layer: LayerKind | None = LayerKind.raw

    @model_validator(mode="after")
    def _one_timestamp(self) -> "SourceTable":
        f = getattr(self.stewardship, "freshness", None)
        if f and f.timestamp_field and self.loaded_at_field and f.timestamp_field != self.loaded_at_field:
            raise ValueError(f"{self.name}: loaded_at_field and freshness.timestamp_field disagree")
        return self


class Source(NamedElement, Stewarded):
    """A group of source tables from one system in one landing schema (a dbt
    ``sources:`` entry)."""

    kind: Literal["source"] = "source"
    system: Ref | None = link("SourceSystem", default=None)
    schema_: Ref | None = link("Schema", default=None, alias="schema")
    loader: str | None = Field(default=None, description="Tool that loads it: fivetran, airbyte ...")
    tables: tuple[SourceTable, ...] = ()


# --- Materializations (Strategy: how a model's result is stored)


class ViewMaterialization(ValueObject):
    """Built as a view: always current, recomputed on every read."""

    kind: Literal["view_materialization"] = "view_materialization"


class TableMaterialization(ValueObject):
    """Rebuilt as a full table on every run."""

    kind: Literal["table_materialization"] = "table_materialization"


@open_enum
class IncrementalStrategy(str, Enum):
    """How an incremental model applies new rows.

    append: insert new rows only (not idempotent: re-runs duplicate).
    merge: upsert on unique_key. delete_insert: delete target rows with the
    incoming keys, then insert. insert_overwrite: replace whole partitions.
    microbatch: process independent time batches by event_time (dbt 1.9)."""

    append = "append"
    merge = "merge"
    delete_insert = "delete_insert"
    insert_overwrite = "insert_overwrite"
    microbatch = "microbatch"
    other = "other"


@closed_enum
class OnSchemaChange(str, Enum):
    """dbt on_schema_change: what an incremental run does when the model's
    columns differ from the existing table."""

    ignore = "ignore"
    fail = "fail"
    append_new_columns = "append_new_columns"
    sync_all_columns = "sync_all_columns"


class IncrementalMaterialization(ValueObject):
    """Built once, then updated with only new or changed rows on each run.

    AI fill-in guidance: merge/delete_insert need a unique_key; partition
    replacement needs partition_by; microbatch needs event_time, batch_size
    and begin. Describe the incremental filter in ``filter``."""

    kind: Literal["incremental_materialization"] = "incremental_materialization"
    strategy: IncrementalStrategy = IncrementalStrategy.append
    strategy_native: str | None = Field(default=None, description="Adapter-specific strategy name when strategy=other.")
    unique_key: tuple[str, ...] = ()
    on_schema_change: OnSchemaChange = OnSchemaChange.ignore
    filter: Expression | None = Field(default=None, description="Rows read on incremental runs (is_incremental() block).")
    incremental_predicates: tuple[Expression, ...] = Field(default=(), description="Extra predicates limiting the target scan.")
    partition_by: tuple[str, ...] = ()
    merge_update_columns: tuple[str, ...] = ()
    merge_exclude_columns: tuple[str, ...] = ()
    event_time: str | None = None
    batch_size: TimeUnit | None = None
    begin: date | None = None
    lookback: int = Field(default=1, ge=0, description="Microbatch: earlier batches reprocessed each run.")

    @model_validator(mode="after")
    def _strategy_rules(self) -> "IncrementalMaterialization":
        s = self.strategy
        check_native(s, self.strategy_native, "strategy")
        if s in (IncrementalStrategy.merge, IncrementalStrategy.delete_insert) and not self.unique_key:
            raise ValueError(f"incremental strategy {s.value} needs a unique_key")
        if s == IncrementalStrategy.append and self.unique_key:
            raise ValueError("append ignores unique_key; use merge or delete_insert to deduplicate")
        if s == IncrementalStrategy.insert_overwrite and not self.partition_by:
            raise ValueError("insert_overwrite replaces partitions: partition_by is required")
        if s == IncrementalStrategy.microbatch:
            if not (self.event_time and self.batch_size and self.begin):
                raise ValueError("microbatch needs event_time, batch_size and begin")
            if self.batch_size not in (TimeUnit.hour, TimeUnit.day, TimeUnit.month, TimeUnit.year):
                raise ValueError("microbatch batch_size is hour, day, month or year")
        elif self.event_time or self.batch_size or self.begin:
            raise ValueError("event_time, batch_size and begin belong to microbatch")
        if self.incremental_predicates and s not in (IncrementalStrategy.merge, IncrementalStrategy.delete_insert):
            raise ValueError("incremental_predicates apply to merge and delete_insert")
        if (self.merge_update_columns or self.merge_exclude_columns) and s != IncrementalStrategy.merge:
            raise ValueError("merge_update_columns / merge_exclude_columns apply to merge only")
        if self.merge_update_columns and self.merge_exclude_columns:
            raise ValueError("merge_update_columns and merge_exclude_columns are exclusive")
        return self


class EphemeralMaterialization(ValueObject):
    """Not stored: inlined as a CTE into the models that use it."""

    kind: Literal["ephemeral_materialization"] = "ephemeral_materialization"


class MaterializedViewMaterialization(ValueObject):
    """Built as an engine materialized view that the engine refreshes."""

    kind: Literal["materialized_view_materialization"] = "materialized_view_materialization"
    refresh: RefreshPolicy | None = None


class DynamicTableMaterialization(ValueObject):
    """Built as a declarative self-refreshing table (Snowflake dynamic table,
    Databricks streaming table): the engine keeps it within ``target_lag``
    of its inputs, or refreshes it when its downstream needs it."""

    kind: Literal["dynamic_table_materialization"] = "dynamic_table_materialization"
    target_lag: Duration | None = None
    downstream: bool = Field(default=False, description="TARGET_LAG = DOWNSTREAM.")
    refresh_mode: RefreshMode = RefreshMode.auto

    @model_validator(mode="after")
    def _lag(self) -> "DynamicTableMaterialization":
        if (self.target_lag is not None) == self.downstream:
            raise ValueError("give exactly one of target_lag or downstream")
        return self


class StreamingTableMaterialization(ValueObject):
    """Built as a table the engine keeps up to date continuously from a stream
    (Databricks streaming table, Flink or Spark Structured Streaming sink,
    Materialize). The minimal v4 shape (decision 9): the event-time column,
    the watermark that says when a window is complete, and how late an event
    may still arrive. Runtime details (checkpoints, triggers) stay in
    extensions.

    AI fill-in guidance: name the event-time column; set watermark_delay to
    the usual delay between an event and its arrival."""

    kind: Literal["streaming_table_materialization"] = "streaming_table_materialization"
    event_time: str = Field(description="Column holding when each event happened.")
    watermark_delay: Duration = Field(description="The watermark trails the newest event time by this much.")
    allowed_lateness: Duration | None = Field(default=None, description="Late events within this are still applied.")
    output_mode: Literal["append", "update", "complete"] = "append"


class CustomMaterialization(ValueObject):
    """A project-defined materialization, by name."""

    kind: Literal["custom_materialization"] = "custom_materialization"
    name: str


Materialization = Annotated[
    Union[ViewMaterialization, TableMaterialization, IncrementalMaterialization, EphemeralMaterialization,
          MaterializedViewMaterialization, DynamicTableMaterialization, StreamingTableMaterialization,
          CustomMaterialization],
    Field(discriminator="kind"),
]


def is_idempotent(m: Any) -> bool | None:
    """Does re-running with the same inputs give the same result? Derived,
    not stored (D-DERIVED). None when unknown (custom)."""
    if isinstance(m, IncrementalMaterialization):
        return m.strategy != IncrementalStrategy.append
    if isinstance(m, CustomMaterialization):
        return None
    return True


@closed_enum
class TransformationOperation(str, Enum):
    """The kinds of work a transformation does (a vocabulary for documenting
    and classifying models; analysis can derive most from parsed SQL).

    select: keep some columns. rename. cast: change types. filter: drop rows.
    deduplicate: keep one row per key. derive: compute new columns. join.
    union: stack rows. aggregate: group and summarise. window: running or
    ranked values. pivot / unpivot: columns <-> rows. flatten: explode nested
    arrays or JSON. sort. lookup: enrich from a reference table. conform:
    standardise codes and units across sources. mask: anonymise or
    pseudonymise. surrogate_key: generate warehouse keys. scd_merge: apply
    history (SCD2). sessionize: group events into sessions. normalize /
    denormalize: split into or combine from related tables."""

    select = "select"
    rename = "rename"
    cast = "cast"
    filter = "filter"
    deduplicate = "deduplicate"
    derive = "derive"
    join = "join"
    union = "union"
    aggregate = "aggregate"
    window = "window"
    pivot = "pivot"
    unpivot = "unpivot"
    flatten = "flatten"
    sort = "sort"
    lookup = "lookup"
    conform = "conform"
    mask = "mask"
    surrogate_key = "surrogate_key"
    scd_merge = "scd_merge"
    sessionize = "sessionize"
    normalize = "normalize"
    denormalize = "denormalize"


class UnitTestInput(ValueObject):
    """Fixture rows standing in for one input of a model under test."""

    kind: Literal["unit_test_input"] = "unit_test_input"
    input: Ref = link("Dataset", description="The upstream the fixture replaces (a model or source table).")
    rows: tuple[FrozenDict[str, Any], ...] = Field(default=(), description="Fixture rows, column -> value.")
    format: Literal["dict", "csv", "sql"] = "dict"
    fixture: str | None = Field(default=None, description="Inline CSV/SQL text or a fixture file name instead of rows.")


class TransformationUnitTest(ValueObject):
    """A dbt unit test: given fixture rows for some inputs, the model must
    return exactly the expected rows. It tests the model's LOGIC on made-up
    data before it is built (shift left), unlike a QualityCheck, which tests
    the real data after it lands."""

    kind: Literal["transformation_unit_test"] = "transformation_unit_test"
    name: str
    given: tuple[UnitTestInput, ...] = Field(min_length=1)
    expect: tuple[FrozenDict[str, Any], ...] = Field(default=(), description="Expected output rows.")
    expect_fixture: str | None = None
    description: str | None = None


class ModelVersion(ValueObject):
    """One version of a versioned model (dbt ``versions:``): the contract
    shape consumers pin to, which is not the SemVer of the definition."""

    kind: Literal["model_version"] = "model_version"
    v: str = Field(min_length=1, description="Version label: 1, 2, 2024_q3.")
    produces: Ref | None = link("Relation", default=None, description="The relation this version writes, if it differs.")
    deprecation_date: date | None = None


class TransformationModel(AssetBase):
    """A transformation that builds one dataset from others (a dbt model,
    SQLMesh model, Dataform table): its code, its upstream datasets and how
    the result is materialized. Example: fct_order_line, incremental merge on
    order_line_id, built from stg_erp__order_lines and dim_product.

    AI fill-in guidance: name by layer (stg_, int_, fct_, dim_); list every
    upstream in depends_on; choose the simplest materialization that meets the
    freshness and cost needs (view, then table, then incremental)."""

    kind: Literal["transformation_model"] = "transformation_model"
    cam_roles: ClassVar[frozenset[str]] = frozenset({"LineageProcess"})
    language: Literal["sql", "python"] = "sql"
    sql: ExpressionText | None = None
    query: QueryExpression | None = None
    depends_on: tuple[Ref, ...] = link("Dataset", default=(), inverse="feeds")
    materialization: Materialization = Field(default_factory=ViewMaterialization)
    operations: tuple[TransformationOperation, ...] = ()
    access: Literal["private", "protected", "public"] = "protected"
    group: str | None = None
    full_refresh_allowed: bool = True
    backfill: BackfillPolicy | None = None
    tags: StrSet = Field(default=(), description="dbt tags, so selectors such as tag:nightly can be checked.")
    versions: tuple[ModelVersion, ...] = Field(default=(), description="dbt model versions.")
    latest_version: str | None = None
    deprecation_date: date | None = None
    unit_tests: tuple[TransformationUnitTest, ...] = ()

    @model_validator(mode="after")
    def _model_rules(self) -> "TransformationModel":
        if isinstance(self.materialization, EphemeralMaterialization):
            if self.produces is not None or self.contract is not None:
                raise ValueError(f"{self.name}: an ephemeral model is not stored, so it produces no relation and has no contract")
        if self.language == "python" and (self.sql or self.query):
            raise ValueError(f"{self.name}: a python model has no SQL")
        # A bare name in depends_on names a node of the same project (scoped, decision 4); a dotted
        # reference names something else, so 'erp.orders' is never this model 'orders'.
        if any(r.ref == self.name for r in self.depends_on):
            raise ValueError(f"{self.name}: a model cannot depend on itself")
        vs = [v.v for v in self.versions]
        if len(set(vs)) != len(vs):
            raise ValueError(f"{self.name}: model versions repeat")
        if self.latest_version is not None and self.latest_version not in vs:
            raise ValueError(f"{self.name}: latest_version {self.latest_version!r} is not one of its versions")
        ut = [u.name for u in self.unit_tests]
        if len(set(ut)) != len(ut):
            raise ValueError(f"{self.name}: unit test names repeat")
        if not self.full_refresh_allowed and not isinstance(self.materialization, IncrementalMaterialization):
            raise ValueError(f"{self.name}: only incremental models can forbid full refresh")
        return self

    @property
    def idempotent(self) -> bool | None:
        return is_idempotent(self.materialization)


class Seed(AssetBase):
    """A small static file kept in the project repository and loaded as a
    table (country codes, a mapping of product categories)."""

    kind: Literal["seed"] = "seed"
    path: str
    file_format: FileFormatSpec = Field(default_factory=lambda: FileFormatSpec(format=FileFormatKind.csv, header=True))


class SnapshotMetaColumns(ValueObject):
    """Column names a snapshot adds (dbt defaults)."""

    kind: Literal["snapshot_meta_columns"] = "snapshot_meta_columns"
    valid_from: str = "dbt_valid_from"
    valid_to: str = "dbt_valid_to"
    scd_id: str = "dbt_scd_id"
    updated_at: str = "dbt_updated_at"
    is_deleted: str = "dbt_is_deleted"


class SnapshotModel(AssetBase):
    """Captures how rows of a mutable source change over time by adding a new
    version row on each change (SCD type 2), e.g. product prices and
    categories. A dbt snapshot.

    AI fill-in guidance: prefer the timestamp strategy when the source has a
    reliable updated_at; otherwise check named columns."""

    kind: Literal["snapshot_model"] = "snapshot_model"
    cam_roles: ClassVar[frozenset[str]] = frozenset({"LineageProcess"})
    source: Ref = link("Dataset", inverse="snapshotted_by")
    unique_key: tuple[str, ...] = Field(min_length=1)
    strategy: Literal["timestamp", "check"] = "timestamp"
    updated_at: str | None = None
    check_columns: tuple[str, ...] = ()
    check_all_columns: bool = False
    hard_deletes: Literal["ignore", "invalidate", "new_record"] = "ignore"
    meta_columns: SnapshotMetaColumns = Field(default_factory=SnapshotMetaColumns)
    valid_to_current: Expression | None = Field(default=None, description="Value for current rows' valid_to; None = NULL.")
    layer: LayerKind | None = LayerKind.snapshot

    @model_validator(mode="after")
    def _strategy(self) -> "SnapshotModel":
        if self.strategy == "timestamp":
            if not self.updated_at:
                raise ValueError(f"{self.name}: the timestamp strategy needs updated_at")
            if self.check_columns or self.check_all_columns:
                raise ValueError(f"{self.name}: check columns belong to the check strategy")
        elif bool(self.check_columns) == self.check_all_columns:
            raise ValueError(f"{self.name}: the check strategy needs check_columns or check_all_columns (one)")
        return self

    def as_scd_columns(self) -> SCDColumns:
        """The SCD2 columns this snapshot produces, for a DimensionTable built on it."""
        m = self.meta_columns
        return SCDColumns(valid_from=m.valid_from, valid_to=m.valid_to, row_hash=m.scd_id,
                          is_deleted=m.is_deleted if self.hard_deletes == "new_record" else None,
                          open_end="null" if self.valid_to_current is None else "max_date")


@open_enum
class ExposureType(str, Enum):
    dashboard = "dashboard"
    notebook = "notebook"
    analysis = "analysis"
    ml = "ml"
    application = "application"
    reverse_etl = "reverse_etl"
    report = "report"
    agent = "agent"
    other = "other"


class Exposure(NamedElement, Stewarded):
    """A downstream use of the project's data that is outside it: a
    dashboard, notebook, ML model or application. Declaring it shows what
    breaks when an upstream model changes."""

    kind: Literal["exposure"] = "exposure"
    exposure_type: ExposureType
    exposure_type_native: str | None = None
    depends_on: tuple[Ref, ...] = link("Dataset", min_length=1, inverse="exposed_by")
    url: str | None = None
    maturity: Literal["low", "medium", "high"] | None = None

    @model_validator(mode="after")
    def _native(self) -> "Exposure":
        check_native(self.exposure_type, self.exposure_type_native, "exposure_type")
        return self


# ---------------------------------------------------------------------------
# Orchestration: triggers, tasks, pipelines

_CRON_MACROS = {"@yearly", "@annually", "@monthly", "@weekly", "@daily", "@midnight", "@hourly"}


class CronSchedule(ValueObject):
    """Run on a cron expression in a time zone: ``0 5 * * *`` = 05:00 daily.
    Fields: minute, hour, day of month, month, day of week."""

    kind: Literal["cron_schedule"] = "cron_schedule"
    cron: str
    timezone: str = "UTC"

    @model_validator(mode="after")
    def _cron(self) -> "CronSchedule":
        c = self.cron.strip()
        if c in _CRON_MACROS:
            return self
        parts = c.split()
        if len(parts) not in (5, 6) or not all(re.fullmatch(r"[0-9*,/\-?LW#A-Za-z]+", p) for p in parts):
            raise ValueError(f"not a cron expression: {self.cron!r}")
        return self


class IntervalSchedule(ValueObject):
    """Run every fixed interval (every 15 minutes) from an anchor time."""

    kind: Literal["interval_schedule"] = "interval_schedule"
    every: Duration
    start_at: datetime | None = None


class EventTrigger(ValueObject):
    """Run when something happens outside the data: a file arrives, a message
    is published, a webhook is called, another pipeline finishes."""

    kind: Literal["event_trigger"] = "event_trigger"
    event: Literal["file_arrival", "message", "webhook", "pipeline_completed"]
    source: str | None = Field(default=None, description="Bucket, topic or endpoint name.")
    pipeline: Ref | None = link("Pipeline", default=None)
    on_status: Literal["success", "failure", "any"] = "success"

    @model_validator(mode="after")
    def _pipeline(self) -> "EventTrigger":
        if (self.event == "pipeline_completed") != (self.pipeline is not None):
            raise ValueError("pipeline is required for, and only for, pipeline_completed triggers")
        return self


class AssetTrigger(ValueObject):
    """Data-aware scheduling: run when upstream datasets are updated (Airflow
    assets/datasets, Dagster declarative automation)."""

    kind: Literal["asset_trigger"] = "asset_trigger"
    assets: tuple[Ref, ...] = link("Dataset", min_length=1, inverse="triggers")
    condition: Literal["any_updated", "all_updated"] = "all_updated"


class ManualTrigger(ValueObject):
    """Run only when someone (or an API call) starts it."""

    kind: Literal["manual_trigger"] = "manual_trigger"


Trigger = Annotated[Union[CronSchedule, IntervalSchedule, EventTrigger, AssetTrigger, ManualTrigger],
                    Field(discriminator="kind")]


# --- Task actions (Command: each task carries one declared command)


class RunIngestion(ValueObject):
    kind: Literal["run_ingestion"] = "run_ingestion"
    ingestion: Ref = link("Ingestion", inverse="run_by")


class BuildAssets(ValueObject):
    """Build (materialize) assets, optionally running their tests: ``dbt build
    --select tag:daily``."""

    kind: Literal["build_assets"] = "build_assets"
    assets: tuple[Ref, ...] = link("Dataset", default=(), inverse="built_by")
    selector: str | None = Field(default=None, description="Selection syntax, e.g. tag:daily+ or path:models/marts.")
    include_tests: bool = True
    full_refresh: bool = False

    @model_validator(mode="after")
    def _what(self) -> "BuildAssets":
        if not self.assets and not self.selector:
            raise ValueError("build_assets needs assets or a selector")
        return self


class RunChecks(ValueObject):
    """Run the quality checks of these contracts (or a selection)."""

    kind: Literal["run_checks"] = "run_checks"
    contracts: tuple[Ref, ...] = link("DataContract", default=())
    selector: str | None = None

    @model_validator(mode="after")
    def _what(self) -> "RunChecks":
        if not self.contracts and not self.selector:
            raise ValueError("run_checks needs contracts or a selector")
        return self


class WaitFor(ValueObject):
    """A sensor: wait until a condition holds, then let downstream tasks run."""

    kind: Literal["wait_for"] = "wait_for"
    until: Literal["assets_fresh", "file_arrived", "time_reached", "external_task"]
    assets: tuple[Ref, ...] = link("Dataset", default=())
    location: Ref | None = link("StorageLocation", default=None)
    at: time | None = None
    external: str | None = Field(default=None, description="Other DAG/task id for external_task.")
    poke_interval: Duration | None = None
    timeout: Duration | None = None

    @model_validator(mode="after")
    def _shape(self) -> "WaitFor":
        need = {"assets_fresh": bool(self.assets), "file_arrived": self.location is not None,
                "time_reached": self.at is not None, "external_task": bool(self.external)}
        if not need[self.until]:
            raise ValueError(f"wait_for {self.until} is missing what to wait for")
        return self


class TriggerPipeline(ValueObject):
    kind: Literal["trigger_pipeline"] = "trigger_pipeline"
    pipeline: Ref = link("Pipeline")
    wait: bool = True


class RunSql(ValueObject):
    kind: Literal["run_sql"] = "run_sql"
    sql: ExpressionText


class RunCommand(ValueObject):
    """An opaque step (a script or container). Declared, but its effect on data
    is unknown to the model: every use is a lineage gap."""

    kind: Literal["run_command"] = "run_command"
    command: str
    image: str | None = None


@open_enum
class NotifyChannel(str, Enum):
    email = "email"
    chat = "chat"
    pager = "pager"
    webhook = "webhook"
    other = "other"


class Notify(ValueObject):
    kind: Literal["notify"] = "notify"
    channel: NotifyChannel
    channel_native: str | None = None
    target: str = Field(description="Name of a channel or group (not a personal address).")

    @model_validator(mode="after")
    def _native(self) -> "Notify":
        check_native(self.channel, self.channel_native, "channel")
        return self


TaskAction = Annotated[Union[RunIngestion, BuildAssets, RunChecks, WaitFor, TriggerPipeline, RunSql, RunCommand, Notify],
                       Field(discriminator="kind")]


class Task(ValueObject):
    """One step of a pipeline: a command plus the steps it waits for, its
    retry rule and when it may run (trigger rule)."""

    kind: Literal["pipeline_task"] = "pipeline_task"
    name: str
    action: TaskAction
    upstream: tuple[str, ...] = Field(default=(), description="Names of tasks in the same pipeline that run first.")
    retry: RetryPolicy | None = None
    timeout: Duration | None = None
    trigger_rule: Literal["all_success", "all_done", "one_success", "one_failed", "none_failed", "all_failed"] = "all_success"


@open_enum
class Orchestrator(str, Enum):
    airflow = "airflow"
    dagster = "dagster"
    prefect = "prefect"
    dbt_cloud = "dbt_cloud"
    azure_data_factory = "azure_data_factory"
    aws_step_functions = "aws_step_functions"
    databricks_workflows = "databricks_workflows"
    snowflake_tasks = "snowflake_tasks"
    github_actions = "github_actions"
    cron = "cron"
    other = "other"


def _cycle(edges: dict[str, tuple[str, ...]]) -> list[str] | None:
    """Return one cycle in a dependency map, or None (depth-first search)."""
    state: dict[str, int] = {}
    stack: list[str] = []

    def visit(n: str) -> list[str] | None:
        state[n] = 1
        stack.append(n)
        for m in edges.get(n, ()):
            if state.get(m) == 1:
                return stack[stack.index(m):] + [m]
            if m not in state and (c := visit(m)):
                return c
        stack.pop()
        state[n] = 2
        return None

    for n in edges:
        if n not in state and (c := visit(n)):
            return c
    return None


class Pipeline(NamedElement, Stewarded, Versioned):
    """A scheduled unit of orchestration (an Airflow DAG, a Dagster job, a dbt
    Cloud job): what runs, in which order, when, and what it promises.

    Two styles: task-centric (``tasks`` with upstream dependencies, Airflow)
    or asset-centric (``asset_selection``: build these datasets, order follows
    their lineage, Dagster). A pipeline may use both.

    AI fill-in guidance: prefer asset selections; add tasks for steps that are
    not assets (sensors, notifications)."""

    kind: Literal["pipeline"] = "pipeline"
    cam_roles: ClassVar[frozenset[str]] = frozenset({"LineageProcess"})
    orchestrator: Orchestrator = Orchestrator.airflow
    orchestrator_native: str | None = None
    triggers: tuple[Trigger, ...] = Field(default=(), description="Empty means manual only.")
    tasks: tuple[Task, ...] = ()
    asset_selection: tuple[Ref, ...] = link("Dataset", default=(), inverse="orchestrated_by")
    selector: str | None = None
    environments: tuple[Ref, ...] = link("Environment", default=())
    default_retry: RetryPolicy | None = None
    max_active_runs: int | None = Field(default=None, ge=1)
    catchup: bool = Field(default=False, description="Run missed intervals since start_date (Airflow catchup).")
    start_date: date | None = None
    partitioned_by: TimeUnit | None = Field(default=None, description="Each run processes one period (Dagster partitions, Airflow data intervals).")
    backfill: BackfillPolicy | None = None
    service_levels: tuple[ServiceLevel, ...] = ()
    checks: tuple[CheckAttachment, ...] = Field(default=(), description="Checks this pipeline runs, each at its stage.")
    lineage_identity: LineageIdentity | None = Field(default=None, description="OpenLineage job name.")
    observed: ObservedState | None = None

    @model_validator(mode="after")
    def _dag(self) -> "Pipeline":
        check_native(self.orchestrator, self.orchestrator_native, "orchestrator")
        _attachments_rule(self.name, criticality_of(self), self.checks)
        if not (self.tasks or self.asset_selection or self.selector):
            raise ValueError(f"{self.name}: a pipeline needs tasks, an asset_selection or a selector")
        names = [t.name for t in self.tasks]
        if len(set(names)) != len(names):
            raise ValueError(f"{self.name}: task names repeat")
        for t in self.tasks:
            unknown = [u for u in t.upstream if u not in names]
            if unknown:
                raise ValueError(f"{self.name}: task {t.name!r} waits for unknown tasks {unknown}")
        cyc = _cycle({t.name: t.upstream for t in self.tasks})
        if cyc:
            raise ValueError(f"{self.name}: tasks form a cycle {' -> '.join(cyc)}; a pipeline must be a DAG")
        if self.catchup and not self.start_date:
            raise ValueError(f"{self.name}: catchup needs a start_date")
        return self


# ---------------------------------------------------------------------------
# Derived physical artifacts (D-ENG-14..16): rollups, caches and extracts that
# exist for cost and speed only. Each one points back to the ONE canonical
# object it is derived from, so an agent that searches a concept finds a single
# governed answer, and the planner may still answer faster from the copy.


@closed_enum
class DerivedArtifactKind(str, Enum):
    """The kinds of speed-up copies, all governed the same way (decision 2:
    this one class is the single home of rollups, aggregate tables,
    pre-aggregations, caches and extracts).

    rollup: a stored summary of canonical measures at a coarser grain
    (monthly net sales by product). aggregate_table: a Kimball aggregate fact
    built from a base fact table (its dimensional role is the thin
    ``AggregateTable`` that points here). materialized_view: an
    engine-maintained stored query used as a cache. pre_aggregation: a
    semantic-layer rollup the semantic engine builds and routes to itself
    (Cube pre-aggregation, LookML aggregate table, AtScale aggregate); it may
    have no table yet, and its home is the model of its measures. cache: a
    result cache in a serving engine (BI extract cache, Cube Store, Redis);
    may have no table at all. extract: a copy exported for another tool (a
    Tableau Hyper or Power BI import, a Parquet export to a partner's bucket)."""

    rollup = "rollup"
    aggregate_table = "aggregate_table"
    materialized_view = "materialized_view"
    pre_aggregation = "pre_aggregation"
    cache = "cache"
    extract = "extract"


_SUMMARIES = {DerivedArtifactKind.rollup, DerivedArtifactKind.aggregate_table, DerivedArtifactKind.pre_aggregation}
_ENGINE_MANAGED = {DerivedArtifactKind.pre_aggregation, DerivedArtifactKind.cache, DerivedArtifactKind.materialized_view}


@open_enum
class PreAggregationStrategy(str, Enum):
    """How a semantic engine builds a pre-aggregation (Cube types): rollup
    (measures by dimensions), original_sql (the model's SQL as is),
    rollup_join (rollups from two sources joined), rollup_lambda (batch
    rollup unioned with fresh rows), export (handed to another store)."""

    rollup = "rollup"
    original_sql = "original_sql"
    rollup_join = "rollup_join"
    rollup_lambda = "rollup_lambda"
    export = "export"
    other = "other"


class KeptMember(ValueObject):
    """A canonical dimension (or column) a derived artifact keeps as a
    group-by key, optionally reached through a join path (role-playing:
    ship-to country vs bill-to country). A bare string means no path."""

    kind: Literal["kept_member"] = "kept_member"
    target: Ref = link("Field")
    via: tuple[Ref, ...] = link("JoinStep", default=())

    @model_validator(mode="before")
    @classmethod
    def _shorthand(cls, data: Any) -> Any:
        return {"target": data} if isinstance(data, str) else data

    @classmethod
    def __get_pydantic_json_schema__(cls, core_schema: Any, handler: Any) -> Any:
        return {"anyOf": [{"type": "string", "description": "Shorthand: the target path, no join path."},
                          handler(core_schema)]}


class DerivationSpec(ValueObject):
    """Exactly how a derived artifact is computed from its canonical source:
    the grain, the dimensions it keeps, the canonical measures it
    pre-computes and the filters it applies. Everything here names canonical
    members, so the artifact can be rebuilt mechanically and the planner can
    tell which questions it can answer (``facade.Catalog.can_answer``, the
    one rule).

    ``measures`` name canonical measures: semantic measures, or, in a
    warehouse with no semantic layer, fact measure COLUMNS (role
    ``CanonicalMeasure``: any Field). A stored DERIVED measure answers only
    itself at exactly this grain; store its components to answer more.

    AI fill-in guidance: list measures by their canonical reference (never
    re-type their formula); keep only dimensions people group by; prefer no
    filters (a filtered rollup answers fewer questions)."""

    kind: Literal["derivation_spec"] = "derivation_spec"
    grain: TableGrain | str = Field(description=(
        "What one row is. A plain string is the statement alone: a copy's rows are identified by its kept "
        "dimensions and time grain by construction. Give a TableGrain to also name the stored key columns."))
    dimensions: tuple[KeptMember, ...] = Field(default=(), description="Canonical dimensions or columns kept as group-by keys.")
    time_dimension: Ref | None = link("Field", default=None, description="The time member rolled up, if any.")
    time_grain: Grain | None = Field(default=None, description="Period one row covers: day, month, fiscal_quarter ...")
    measures: tuple[Ref, ...] = link("CanonicalMeasure", default=(), kind="aggregation",
                                     description="Canonical measures pre-computed; never a re-typed formula.")
    segments: tuple[Ref, ...] = link("Segment", default=(), description="Semantic segments baked in (filters by name).")
    filters: tuple[Expression, ...] = Field(default=(), description="Row filters baked in; each narrows what it can answer.")

    @model_validator(mode="after")
    def _spec(self) -> "DerivationSpec":
        if (self.time_grain is None) != (self.time_dimension is None):
            raise ValueError("time_grain and time_dimension go together")
        g = self.grain
        if self.time_grain is not None and isinstance(g, TableGrain) and g.time_grain is not None and g.time_grain != self.time_grain:
            raise ValueError("grain.time_grain and time_grain disagree; state the period once (time_grain)")
        for what, refs in (("dimensions", [d.target for d in self.dimensions]), ("measures", self.measures)):
            names = [r.ref for r in refs]
            if len(set(names)) != len(names):
                raise ValueError(f"derivation spec lists {what} twice")
        return self


class SourceConsistency(ValueObject):
    """How a derived artifact proves it still agrees with its canonical
    source: it may trail the source by at most ``max_lag_behind_source``
    (RELATIVE to the source; the absolute freshness promise is the source's
    FreshnessExpectation, a different fact), and its measure totals, grouped
    by ``reconcile_by``, must equal the canonical totals within ``tolerance``.
    Example: the monthly rollup is at most 6 hours behind fact_order_line and
    its monthly net sales match the canonical measure to 0.01 %.

    AI fill-in guidance: set the lag from the refresh cadence plus a margin;
    reconcile by the coarsest time grain; attach the governed checks that
    implement the comparison (row_count compare_to, custom SQL)."""

    kind: Literal["source_consistency"] = "source_consistency"
    max_lag_behind_source: Duration | None = Field(default=None, description="Newest data may trail the source by at most this.")
    reconcile_by: tuple[Ref, ...] = link("Field", default=(), description="Group-by for the totals comparison.")
    tolerance: float = Field(default=0.0, ge=0, le=1, description="Relative difference allowed in reconciled totals.")
    checks: tuple[CheckAttachment, ...] = Field(default=(), description="Governed checks that run the comparison.")

    @model_validator(mode="before")
    @classmethod
    def _v3_name(cls, data: Any) -> Any:
        if isinstance(data, dict) and "max_lag" in data:
            data = {**data}
            data.setdefault("max_lag_behind_source", data.pop("max_lag"))
        return data

    @model_validator(mode="after")
    def _something(self) -> "SourceConsistency":
        if self.max_lag_behind_source is None and not self.checks:
            raise ValueError("source consistency needs max_lag_behind_source or at least one check")
        return self


class DerivedArtifact(NamedElement, Stewarded, Versioned):
    """A physical copy kept only for cost and speed (a rollup, aggregate
    table, semantic pre-aggregation, cache, extract or caching materialized
    view), declared with the canonical object it is derived from, how it is
    derived, when it is refreshed and how it is checked against its source.
    THE one home of rollups (decision 2). Example: rollup_sales_monthly is
    derived from the canonical measure net_sales, one row per month and
    product, refreshed daily at 06:00, at most 6 hours behind fact_order_line.

    It deliberately does NOT play the ``Dataset`` role: contracts, semantic
    bindings and dimensional roles point at the canonical object; the copy's
    table is reached only by the planner (``Catalog.choose_rollup``) and by
    consistency checks (DRV08 reports a contract on a copy's table).

    A data project holds warehouse copies (``DataProject.derived_artifacts``);
    a semantic project holds the semantic engine's own pre-aggregations
    (``SemanticProject.pre_aggregations``), whose ``derived_from`` may be left
    out: their home is the model of their measures.

    AI fill-in guidance: create one only when a canonical query is too slow
    or costly; point derived_from at the semantic model, view or measure
    (or the canonical table) it summarises; never give it its own business
    definition."""

    kind: Literal["derived_artifact"] = "derived_artifact"
    cam_roles: ClassVar[frozenset[str]] = frozenset({"DerivedArtifact", "LineageNode"})
    artifact_kind: DerivedArtifactKind
    derived_from: Ref | None = link("DerivationSource", default=None, inverse="derivatives", description=(
        "The canonical semantic model, view, measure or table this copies. Required except for a pre_aggregation."))
    spec: DerivationSpec
    refresh: RefreshPolicy | None = Field(default=None, description="Required except for engine-managed kinds.")
    consistency: SourceConsistency | None = Field(default=None, description="Required for rollups, aggregate tables and extracts.")
    materialized_as: Ref | None = link("Relation", default=None, inverse="materializes",
                                       description="Where the rows are stored; None for an in-memory cache or an unbuilt pre-aggregation.")
    built_by: Ref | None = link("DataAsset", default=None, description="The transformation model that builds it, if any.")
    engine: Ref | None = link("EngineProfile", default=None, description="Serving engine for caches and extracts.")
    location: Ref | None = link("StorageLocation", default=None, description="Extracts: where the files go.")
    file_format: FileFormatSpec | None = None
    storage: StorageLayout | None = None
    strategy: PreAggregationStrategy | None = Field(default=None, description="Pre-aggregations: how the engine builds it.")
    strategy_native: str | None = None
    partition_grain: Grain | None = Field(default=None, description="Pre-aggregations: one partition per period.")
    build_range: tuple[Expression, Expression] | None = Field(default=None, description="Pre-aggregations: build only rows in [start, end).")
    update_window: Duration | None = Field(default=None, description="Pre-aggregations: only partitions this recent are rebuilt.")
    indexes: tuple[Index, ...] = Field(default=(), description="Indexes on the stored copy (Cube pre-aggregation indexes).")
    planner_visible: bool = Field(default=True, description="The planner may answer queries from it (aggregate awareness).")
    consumers: tuple[Ref, ...] = link("Exposure", default=(), description="Named users of an extract or cache.")

    @model_validator(mode="after")
    def _derived(self) -> "DerivedArtifact":
        n, k = self.name, self.artifact_kind
        if self.strategy is not None or self.strategy_native is not None:
            check_native(self.strategy, self.strategy_native, "strategy")
        if self.strategy is not None and k != DerivedArtifactKind.pre_aggregation:
            raise ValueError(f"{n}: strategy belongs to a pre_aggregation")
        if self.derived_from is None and k != DerivedArtifactKind.pre_aggregation:
            raise ValueError(f"{n}: a {k.value} names the canonical object it is derived_from")
        if k in _SUMMARIES and not self.spec.measures and self.strategy != PreAggregationStrategy.original_sql:
            raise ValueError(f"{n}: a {k.value} pre-computes canonical measures; spec.measures is empty")
        if k == DerivedArtifactKind.extract:
            if self.materialized_as is None and self.location is None:
                raise ValueError(f"{n}: an extract needs a location or a materialized_as relation")
        elif k not in _ENGINE_MANAGED and self.materialized_as is None:
            raise ValueError(f"{n}: a {k.value} is stored, so it needs materialized_as")
        if k not in _ENGINE_MANAGED and self.refresh is None:
            raise ValueError(f"{n}: a {k.value} says when it is refreshed (refresh)")
        if k in (DerivedArtifactKind.rollup, DerivedArtifactKind.aggregate_table, DerivedArtifactKind.extract) \
                and self.consistency is None:
            raise ValueError(f"{n}: a {k.value} says how it is checked against its source (consistency)")
        if self.file_format is not None and self.location is None:
            raise ValueError(f"{n}: file_format goes with a file location")
        if self.derived_from is not None and self.materialized_as is not None \
                and self.materialized_as.ref == self.derived_from.ref:
            raise ValueError(f"{n}: an artifact cannot be derived from itself")
        if self.consistency is not None and self.consistency.max_lag_behind_source is not None \
                and self.refresh is not None and self.refresh.strategy == RefreshStrategy.manual:
            raise ValueError(f"{n}: a manual refresh cannot promise a lag behind the source")
        return self


# ---------------------------------------------------------------------------
# Environments and deployment


class DeploymentTarget(ValueObject):
    """Where an environment builds: which engine, database and schema, with
    which compute (dbt profile target)."""

    kind: Literal["deployment_target"] = "deployment_target"
    data_source: Ref = link("DataSource", inverse="target_of")
    database: str | None = None
    schema_: str | None = Field(default=None, alias="schema", description="Target schema, e.g. dbt_alex in dev.")
    schema_naming: str | None = Field(default=None, description="Template for custom schemas: '{target}_{custom}'.")
    compute: str | None = Field(default=None, description="Virtual warehouse, cluster or slot reservation name.")
    threads: int | None = Field(default=None, ge=1)


class EnvironmentVariable(ValueObject):
    """A non-secret setting (secrets are never stored in the model)."""

    kind: Literal["environment_variable"] = "environment_variable"
    name: str
    value: str


class Environment(NamedElement):
    """An isolated place where the project is built and run: development
    (per person), CI (per pull request), staging, production. Changes move
    from one to the next (promotion).

    AI fill-in guidance: production never defers; CI usually defers to
    production and builds only changed models (slim CI)."""

    kind: Literal["environment"] = "environment"
    tier: Literal["development", "ci", "test", "staging", "production"]
    target: DeploymentTarget
    defer_to: Ref | None = link("Environment", default=None, description="Read unbuilt upstream models from here (dbt --defer).")
    promotes_to: Ref | None = link("Environment", default=None)
    publish_strategy: Literal["direct", "write_audit_publish", "blue_green"] = "direct"
    data_scope: Literal["full", "sampled", "empty", "zero_copy_clone"] = "full"
    variables: tuple[EnvironmentVariable, ...] = ()

    @model_validator(mode="after")
    def _env_rules(self) -> "Environment":
        if self.tier == "production" and self.defer_to is not None:
            raise ValueError(f"{self.name}: production builds everything itself and cannot defer")
        if self.tier == "production" and self.promotes_to is not None:
            raise ValueError(f"{self.name}: production is the last environment")
        return self


# ---------------------------------------------------------------------------
# Project


def local_name(ref: Ref, project: str, local: set[str]) -> str | None:
    """Scoped resolution of a reference INSIDE one data project (decision 4):
    a bare name that is a node of the project, or ``<project>.<node>``, names
    that node; anything else (``erp.orders``, another project's model) is not
    local. Never a last-segment match."""
    r = ref.ref
    if r in local:
        return r
    head, _, tail = r.partition(".")
    return tail if head == project and tail in local else None


class DataProject(NamedElement, Stewarded, Versioned):
    """A data engineering project: everything needed to land, transform, test,
    schedule and deploy one body of data (a dbt project plus its ingestion
    and orchestration). Example: distribution_analytics.

    AI fill-in guidance: one per repository; names of sources, seeds,
    snapshots and models are unique within it, as in dbt."""

    kind: Literal["data_project"] = "data_project"
    framework: str | None = Field(default=None, description="dbt, sqlmesh, dataform, dagster ...")
    repository: str | None = None
    source_systems: tuple[SourceSystem, ...] = ()
    ingestions: tuple[Ingestion, ...] = ()
    sources: tuple[Source, ...] = ()
    seeds: tuple[Seed, ...] = ()
    snapshots: tuple[SnapshotModel, ...] = ()
    models: tuple[TransformationModel, ...] = ()
    exposures: tuple[Exposure, ...] = ()
    derived_artifacts: tuple[DerivedArtifact, ...] = Field(default=(), description="Rollups, caches and extracts (D-ENG-14).")
    refresh_policies: tuple[SharedRefreshPolicy, ...] = Field(default=(), description="Named refresh cadences shared by copies.")
    pipelines: tuple[Pipeline, ...] = ()
    environments: tuple[Environment, ...] = ()

    def nodes(self) -> dict[str, AssetBase]:
        """Buildable nodes by name (models, seeds, snapshots)."""
        return {n.name: n for n in (*self.models, *self.seeds, *self.snapshots)}

    @model_validator(mode="after")
    def _project_rules(self) -> "DataProject":
        names = [n.name for n in (*self.models, *self.seeds, *self.snapshots)]
        dupes = sorted({x for x in names if names.count(x) > 1})
        if dupes:
            raise ValueError(f"{self.name}: node names repeat {dupes}")
        local = set(names)
        edges = {m.name: tuple(x for r in m.depends_on if (x := local_name(r, self.name, local)) is not None)
                 for m in self.models}
        edges.update({s.name: (x,) for s in self.snapshots
                      if s.source is not None and (x := local_name(s.source, self.name, local)) is not None})
        cyc = _cycle(edges)
        if cyc:
            raise ValueError(f"{self.name}: models depend on each other in a cycle {' -> '.join(cyc)}")
        envs = [e.name for e in self.environments]
        if len(set(envs)) != len(envs):
            raise ValueError(f"{self.name}: environment names repeat")
        env_names = set(envs)
        promo = {e.name: (x,) for e in self.environments if e.promotes_to is not None
                 and (x := local_name(e.promotes_to, self.name, env_names)) is not None}
        cyc = _cycle(promo)
        if cyc:
            raise ValueError(f"{self.name}: environment promotion loops {' -> '.join(cyc)}")
        if sum(e.tier == "production" for e in self.environments) > 1:
            raise ValueError(f"{self.name}: more than one production environment")
        return self


# ---------------------------------------------------------------------------
# Derived lineage and catalog checks

Resolver = Callable[[Any, str], Any]
RelationLayer = Callable[[Any], "LayerKind | None"]
"""``relation_layer(relation) -> LayerKind | None``: the layer of the schema
holding a relation (the facade derives it from the WarehouseLayer listing the
schema, else ``Schema.layer``)."""


def table_lineage(project: DataProject) -> list[tuple[str, str, str]]:
    """The DECLARED half of the one lineage graph (decision 3): (upstream ref,
    downstream name, via) as written in the project. Unresolved on purpose:
    ``facade.Catalog.lineage_graph`` resolves both ends in the project's scope
    to canonical relation paths and merges these edges with parsed query
    references and stored LineageEdges. Ingestion upstreams outside the
    platform are written ``<source_system>:<object>``."""
    out: list[tuple[str, str, str]] = []
    for ing in project.ingestions:
        out += [(f"{ing.source_system.ref}:{s.source_object}", s.target.ref, "ingestion") for s in ing.streams]
    for s in project.snapshots:
        out.append((s.source.ref, s.name, "snapshot_model"))
    for m in project.models:
        out += [(r.ref, m.name, "transformation_model") for r in m.depends_on]
    for e in project.exposures:
        out += [(r.ref, e.name, "exposure") for r in e.depends_on]
    for d in project.derived_artifacts:
        if d.derived_from is not None:
            out.append((d.derived_from.ref, d.name, "derived_artifact"))
    return out


def _obj(resolve: Resolver, ref: Any, role: str) -> Any:
    try:
        return resolve(ref, role)
    except LookupError:
        return None


def produced_relation(asset: Any, resolve: Resolver) -> Any:
    """The relation an asset produces, resolved (None when it has none or it does not resolve)."""
    ref = getattr(asset, "produces", None)
    return _obj(resolve, ref, "Relation") if ref is not None else None


def layer_of(asset: Any, resolve: Resolver, relation_layer: RelationLayer | None = None) -> LayerKind | None:
    """THE layer of an asset (decision 3, declared once): the layer of the
    schema holding the relation it produces; for a relation-less asset (or a
    schema no layer covers), the asset's own ``layer``."""
    if relation_layer is not None:
        rel = produced_relation(asset, resolve)
        if rel is not None:
            got = relation_layer(rel)
            if got is not None:
                return got
    return getattr(asset, "layer", None)


def _expected_relation_classes(m: Any) -> tuple[str, ...] | None:
    """Relation classes a materialization may write (ENG13)."""
    if isinstance(m, ViewMaterialization):
        return ("View",)
    if isinstance(m, (MaterializedViewMaterialization, DynamicTableMaterialization)):
        return ("MaterializedView",)
    if isinstance(m, (TableMaterialization, IncrementalMaterialization, StreamingTableMaterialization)):
        return ("Table", "ExternalTable")
    return None


def check_project(project: DataProject, resolve: Resolver, warehouse: Warehouse | None = None,
                  relation_layer: RelationLayer | None = None) -> list[Finding]:
    """Rules that need referenced objects (ENG01..ENG06, ENG12, ENG13).
    ENG12: a declared asset layer that disagrees with the layer derived from
    its relation's schema. ENG13: a materialization that disagrees with the
    class of the relation it writes (a view materialization on a Table)."""
    out: list[Finding] = []

    def rel_cols(asset: Any) -> set[str] | None:
        if asset.produces is None:
            return None
        rel = produced_relation(asset, resolve)
        if rel is None:
            out.append(Finding("ENG01", "error", f"{asset.name}: produces {asset.produces.ref!r} does not resolve"))
            return None
        return set(rel.column_names()) if rel.columns else None

    for m in project.models:
        for r in m.depends_on:
            if _obj(resolve, r, "Dataset") is None:
                out.append(Finding("ENG01", "error", f"{m.name}: depends_on {r.ref!r} does not resolve to a Dataset"))
        cols = rel_cols(m)
        mat = m.materialization
        if cols is not None and isinstance(mat, IncrementalMaterialization):
            needed = [*mat.unique_key, *mat.partition_by, *([mat.event_time] if mat.event_time else [])]
            missing = sorted(set(needed) - cols)
            if missing:
                out.append(Finding("ENG04", "error", f"{m.name}: incremental keys {missing} not in its relation"))
        if cols is not None and isinstance(mat, StreamingTableMaterialization) and mat.event_time not in cols:
            out.append(Finding("ENG04", "error", f"{m.name}: event_time {mat.event_time!r} not in its relation"))
        rel = produced_relation(m, resolve)
        want = _expected_relation_classes(mat)
        if rel is not None and want is not None and type(rel).__name__ not in want:
            out.append(Finding("ENG13", "error", f"{m.name}: a {mat.kind} writes {type(rel).__name__} "
                               f"{rel.name}; the relation kind drifted from the materialization"))
    for src in project.sources:
        for t in src.tables:
            cols = rel_cols(t)
            if cols is not None and t.loaded_at_field and t.loaded_at_field not in cols:
                out.append(Finding("ENG06", "error", f"{src.name}.{t.name}: loaded_at_field {t.loaded_at_field!r} not in its relation"))
    for s in project.snapshots:
        cols = rel_cols(s)
        if cols is not None:
            m = s.meta_columns
            missing = sorted(set([*s.unique_key, m.valid_from, m.valid_to]) - cols)
            if missing:
                out.append(Finding("ENG05", "error", f"{s.name}: snapshot columns {missing} not in its relation"))
    if relation_layer is not None:
        for a in (*project.nodes().values(), *(t for src in project.sources for t in src.tables)):
            if "layer" not in a.model_fields_set or a.layer is None:
                continue
            rel = produced_relation(a, resolve)
            derived = relation_layer(rel) if rel is not None else None
            if derived is not None and derived != a.layer:
                out.append(Finding("ENG12", "warning", f"{a.name}: declares layer {a.layer.value} but its relation "
                                   f"sits in a {derived.value} schema; declare the layer once, on the schema's layer"))
    if warehouse is not None and warehouse.layers:
        out += check_layering(project, warehouse, resolve, relation_layer)
    return out


def check_layering(project: DataProject, warehouse: Warehouse, resolve: Resolver,
                   relation_layer: RelationLayer | None = None) -> list[Finding]:
    """ENG03: a model may read only from the layers its warehouse layer
    allows (the cross-layer integrity rule CI enforces). Layers come from
    ``layer_of`` (one home)."""
    out: list[Finding] = []
    by_kind = {l.layer: l for l in warehouse.layers}
    by_name = {l.name: l for l in warehouse.layers}
    for m in project.models:
        mine = layer_of(m, resolve, relation_layer)
        own = by_kind.get(mine) if mine else None
        if own is None:
            continue
        allowed = {by_name[n].layer for n in own.may_read_from}
        for r in m.depends_on:
            up = _obj(resolve, r, "Dataset")
            if up is None:
                continue
            up_layer = layer_of(up, resolve, relation_layer) if isinstance(up, AssetBase) else \
                (relation_layer(up) if relation_layer is not None else None)
            if isinstance(up, SourceTable):
                if not own.reads_sources:
                    out.append(Finding("ENG03", "error", f"{m.name} ({mine.value}) reads source {r.ref}; only staging may"))
            elif up_layer is not None and up_layer != mine and up_layer not in allowed:
                out.append(Finding("ENG03", "error", f"{m.name} ({mine.value}) may not read {r.ref} ({up_layer.value})"))
    return out


# ---------------------------------------------------------------------------
# Relation kinds and derived-artifact integrity (functions: they read several
# objects, so they are not validators of one object)


def relation_kind_of(obj: Any, layer: LayerKind | None = None) -> RelationKind:
    """What a stored or registered relation is (D-PHY-10), derived from its
    class, its materialization and its layer, never typed in. ``layer``
    defaults to the asset's own layer. ENG13 reports a materialization that
    disagrees with the class of the relation it writes."""
    layer = layer or getattr(obj, "layer", None)
    if isinstance(obj, SourceTable):
        return RelationKind.source_table
    if isinstance(obj, Seed):
        return RelationKind.seed
    if isinstance(obj, SnapshotModel):
        return RelationKind.snapshot
    if isinstance(obj, TransformationModel):
        m = obj.materialization
        by_kind = {EphemeralMaterialization: RelationKind.ephemeral_model,
                   IncrementalMaterialization: RelationKind.incremental_model,
                   ViewMaterialization: RelationKind.view,
                   MaterializedViewMaterialization: RelationKind.materialized_view,
                   DynamicTableMaterialization: RelationKind.dynamic_table,
                   StreamingTableMaterialization: RelationKind.streaming_table}
        hit = by_kind.get(type(m))
        if hit is not None:
            return hit
        return RelationKind.mart_table if layer == LayerKind.mart else RelationKind.warehouse_table
    if hasattr(obj, "relation_kind") and callable(obj.relation_kind):
        return obj.relation_kind(layer)
    raise TypeError(f"{type(obj).__name__} is not a stored or registered relation")


def derived_relations(project: DataProject, resolve: Resolver | None = None) -> dict[Any, DerivedArtifact]:
    """Copy relation -> the derived artifact stored there. With ``resolve``
    the keys are object identities (``id(relation)``, exact); without it, the
    references as written. Lets an agent map any copy back to its canonical
    source (``.derived_from``)."""
    if resolve is None:
        return {a.materialized_as.ref: a for a in project.derived_artifacts if a.materialized_as is not None}
    out: dict[Any, DerivedArtifact] = {}
    for a in project.derived_artifacts:
        rel = _obj(resolve, a.materialized_as, "Relation") if a.materialized_as is not None else None
        if rel is not None:
            out[id(rel)] = a
    return out


def check_derived(project: DataProject, resolve: Resolver, warehouse: Warehouse | None = None) -> list[Finding]:
    """Integrity of derived artifacts (DRV01..DRV07): every copy traces to a
    live canonical object, and no copy lives alongside the canonical model as
    an un-derived alternative (the "one governed answer" rule). Every
    comparison is by resolved identity, never by spelling (decision 4).
    DRV04 (aggregate roles) is ``check_aggregate_roles``; DRV08 (a contract on
    a copy's table) is checked by the facade over the whole document."""
    out: list[Finding] = []
    copies = derived_relations(project, resolve)
    for a in project.derived_artifacts:
        src = None
        if a.derived_from is not None:
            src = _obj(resolve, a.derived_from, "DerivationSource")
            if src is None:
                out.append(Finding("DRV01", "error", f"{a.name}: derived_from {a.derived_from.ref!r} does not resolve to a canonical object"))
        if src is not None and is_deprecated(src):
            out.append(Finding("DRV02", "error", f"{a.name}: derived from deprecated {a.derived_from.ref!r}"))
        src_rel = produced_relation(src, resolve) if isinstance(src, AssetBase) else src
        if src is not None and (id(src) in copies or id(src_rel) in copies or isinstance(src, DerivedArtifact)):
            out.append(Finding("DRV03", "error", f"{a.name}: derived from another copy {a.derived_from.ref!r}; derive from the canonical object"))
        if a.built_by is not None:
            b = _obj(resolve, a.built_by, "DataAsset")
            if b is None:
                out.append(Finding("DRV05", "error", f"{a.name}: built_by {a.built_by.ref!r} does not resolve"))
            elif a.materialized_as is not None:
                wrote = produced_relation(b, resolve)
                mat = _obj(resolve, a.materialized_as, "Relation")
                if wrote is None or mat is None or wrote is not mat:
                    out.append(Finding("DRV05", "error", f"{a.name}: built_by {a.built_by.ref!r} does not write {a.materialized_as.ref!r}"))
        for r in a.spec.measures:
            if _obj(resolve, r, "CanonicalMeasure") is None:
                out.append(Finding("DRV07", "error", f"{a.name}: spec measure {r.ref!r} does not resolve to a canonical measure"))
        for d in a.spec.dimensions:
            if _obj(resolve, d.target, "Field") is None:
                out.append(Finding("DRV07", "error", f"{a.name}: kept dimension {d.target.ref!r} does not resolve"))
    builders = {id(rel) for a in project.derived_artifacts if a.built_by is not None
                for b in [_obj(resolve, a.built_by, "DataAsset")] if b is not None
                for rel in [produced_relation(b, resolve)] if rel is not None}
    for m in project.models:
        mine = produced_relation(m, resolve)
        if mine is not None and (id(mine) in copies or id(mine) in builders):
            continue  # the model that builds a copy may read the canonical inputs
        for r in m.depends_on:
            up = _obj(resolve, r, "Dataset")
            rel = produced_relation(up, resolve) if isinstance(up, AssetBase) else up
            hit = copies.get(id(rel)) if rel is not None else None
            if hit is not None:
                out.append(Finding("DRV06", "warning", f"{m.name}: reads the copy {hit.name}; canonical models read canonical inputs"))
    return out


def check_aggregate_roles(warehouse: Warehouse, resolve: Resolver) -> list[Finding]:
    """DRV04: every aggregate role names its DerivedArtifact (the one
    definition of what it stores) and sits on the table that artifact is
    stored in; otherwise it is a non-derived duplicate. Deprecated roles are
    exempt."""
    out: list[Finding] = []
    for agg in all_aggregates(warehouse):
        if is_deprecated(agg):
            continue
        if agg.derived is None:
            out.append(Finding("DRV04", "error", f"aggregate {agg.name}: names no DerivedArtifact; a non-derived "
                               "duplicate must be derived or deprecated"))
            continue
        art = _obj(resolve, agg.derived, "DerivedArtifact")
        if art is None:
            out.append(Finding("DRV04", "error", f"aggregate {agg.name}: derived {agg.derived.ref!r} does not resolve"))
            continue
        role_rel = _obj(resolve, agg.relation, "Dataset")
        role_rel = produced_relation(role_rel, resolve) if isinstance(role_rel, AssetBase) else role_rel
        mat = _obj(resolve, art.materialized_as, "Relation") if art.materialized_as is not None else None
        if role_rel is None or mat is None or role_rel is not mat:
            out.append(Finding("DRV04", "error", f"aggregate {agg.name}: plays {agg.relation.ref!r}, but "
                               f"{art.name} is stored elsewhere"))
    return out


def check_shift_left(project: DataProject, resolve: Resolver, relation_layer: RelationLayer | None = None) -> list[Finding]:
    """Shift-left rules that need the attached QualityChecks resolved.

    ENG08: a check is evidence of its declared dimension (a 'completeness'
    check is a completeness, row count, not-null or SQL check, not a uniqueness test).
    ENG10: an ingestion runs only source_contract or ingestion stage checks.
    ENG11: a check attached to an asset cannot run before the asset exists
    (a mart table cannot be checked at the ingestion stage).
    ENG09: a critical pipeline whose checks all run at mart or serving has
    not shifted left: problems are found after everything was built.
    ENG15: critical data without blocking freshness and completeness checks
    (a finding, so drafts load; an error once the object is certified)."""
    out: list[Finding] = []
    stage_of: dict[str, CheckStage] = {}

    def look(owner: str, c: CheckAttachment) -> Any:
        qc = _obj(resolve, c.check, "QualityCheck")
        if qc is None:
            out.append(Finding("ENG08", "error", f"{owner}: check {c.check.ref!r} does not resolve"))
            return None
        allowed = QUALITY_DIMENSION_SPECS.get(c.dimension)
        spec_kind = getattr(getattr(qc, "spec", None), "kind", None)
        if allowed and spec_kind not in allowed:
            out.append(Finding("ENG08", "warning", f"{owner}: {c.check.ref} is a {spec_kind}, weak evidence of {c.dimension.value}"))
        st = getattr(qc, "stage", None)
        if st is not None:
            stage_of[c.check.ref] = st
        return qc

    def critical(obj: Any) -> None:
        missing = critical_checks_missing(criticality_of(obj), obj.checks)
        if missing:
            out.append(Finding("ENG15", "error" if is_certified(obj) else "warning",
                               f"{obj.name}: critical data needs blocking {' and '.join(missing)} checks"))

    for ing in project.ingestions:
        critical(ing)
        for c in ing.checks:
            look(ing.name, c)
            st = stage_of.get(c.check.ref)
            if st is not None and st not in (CheckStage.source_contract, CheckStage.ingestion):
                out.append(Finding("ENG10", "error", f"{ing.name}: runs {c.check.ref} ({st.value}); an ingestion runs "
                                   "source_contract or ingestion checks only"))
    assets = [*project.nodes().values(), *(t for src in project.sources for t in src.tables)]
    for a in assets:
        critical(a)
        lay = layer_of(a, resolve, relation_layer)
        first = STAGE_FOR_LAYER.get(lay.value) if lay is not None else None
        for c in a.checks:
            look(a.name, c)
            st = stage_of.get(c.check.ref)
            if st is not None and first is not None and STAGE_RANK[st] < STAGE_RANK[first]:
                out.append(Finding("ENG11", "error", f"{a.name}: {c.check.ref} runs at {st.value}, before a "
                                   f"{lay.value} asset exists; attach it upstream"))
    for art in project.derived_artifacts:
        for c in (art.consistency.checks if art.consistency is not None else ()):
            look(art.name, c)
    late = {CheckStage.mart, CheckStage.serving}
    for p in project.pipelines:
        critical(p)
        for c in p.checks:
            look(p.name, c)
        stages = [stage_of.get(c.check.ref) for c in p.checks]
        if criticality_of(p) == Criticality.critical and stages and all(st in late for st in stages):
            out.append(Finding("ENG09", "warning", f"{p.name}: critical pipeline checks only at mart/serving; "
                               "add ingestion or staging checks (shift left)"))
    return out

Ingestion.model_rebuild()
