"""Warehouse modelling: Kimball dimensional models (facts, dimensions,
bridges, aggregates, bus matrix, marts), Data Vault roles, and the warehouse
with its layers.

Decision D-DIM-01 (role composition, Role Object pattern): "fact table" and
"dimension table" are ROLES a stored relation plays in a mart, not
subclasses of ``physical.Table``. A ``FactTable`` here is a modelling object
that *references* a relation (``relation: Ref[Dataset]``) and adds what the
role needs (grain, measures, dimension keys). So:

- the physical Table never changes class when its modelling role changes;
- one relation can play different roles in different marts (an order header
  is a fact in the sales mart and a dimension to order lines elsewhere);
- views, materialized views, external tables and transformation models can
  all play the roles without a FactView/FactExternalTable class explosion;
- the physical layer (DBA concerns) does not depend on the modelling layer.

Subclassing would pass Liskov's substitution test (a FactTable can be used
where a Table is expected) but fails the stronger "is it intrinsic and
permanent?" test: classification by role is contextual and changes over
time. Tags were rejected because a tag cannot carry or validate a grain.

How grain is checked (D-DIM-03), at three levels:
1. locally, by the FactTable validator: every grain column must be one of
   the role's declared keys (dimension foreign keys, degenerate dimensions,
   snapshot date);
2. against the catalog, by ``check_warehouse``: grain columns exist in the
   bound relation, and the relation's primary/unique key (if declared)
   matches the grain;
3. against the data: ``TableGrain.uniqueness_sql`` renders the query that must
   return no rows (a unique-combination test), to be scheduled as a
   QualityCheck.
"""
from __future__ import annotations

from enum import Enum
from typing import Any, Callable, ClassVar, Literal

from pydantic import Field, model_validator

from .analysis import Finding
from .core import (
    Grain, NamedElement, Ref, ValueObject, Versioned, check_native, closed_enum, link, open_enum,
)
from .stewardship import Stewarded
from .functions import Additivity, SemiAdditiveChoice
from .physical import KeyKind, LayerKind, MedallionTier

# ---------------------------------------------------------------------------
# Grain


class TableGrain(ValueObject):
    """The grain of a table: what exactly one row represents. Declared before
    anything else in Kimball design ("one row per order line"), and checkable:
    the listed columns (or semantic entities) must identify a row uniquely.

    AI fill-in guidance: write the plain-words statement first, then list the
    smallest set of columns that makes a row unique; for snapshots include the
    snapshot date and set ``time_grain``."""

    kind: Literal["table_grain"] = "table_grain"
    statement: str = Field(min_length=1, description="Plain words: 'one row per order line'.")
    columns: tuple[str, ...] = Field(default=(), description="Columns of the bound relation that together identify a row.")
    entities: tuple[Ref, ...] = link("Entity", default=(), description="Semantic entities that identify a row, when known.")
    time_grain: Grain | None = Field(default=None, description="Period one row covers (snapshots): day, month, fiscal_week ...")

    @model_validator(mode="after")
    def _identified(self) -> "TableGrain":
        if not self.columns and not self.entities:
            raise ValueError("a grain needs columns or entities, not only a statement")
        if len(set(self.columns)) != len(self.columns):
            raise ValueError("grain columns repeat")
        return self

    def uniqueness_sql(self, relation: str) -> str:
        """The data-level grain test: returns the rows that break the grain."""
        cols = ", ".join(self.columns)
        return f"SELECT {cols}, COUNT(*) AS n FROM {relation} GROUP BY {cols} HAVING COUNT(*) > 1"


# ---------------------------------------------------------------------------
# Role base


class TableRoleBase(NamedElement, Stewarded):
    """Base class: a modelling role one table (or view) plays in a warehouse
    design (Role Object): a Kimball fact, dimension, bridge or aggregate, or a
    Data Vault hub, link or satellite. The relation itself is referenced,
    never copied. v4 name (was ``DimensionalRoleBase``, which misnamed the
    Data Vault roles; the old name stays as an alias).

    AI fill-in guidance: point ``relation`` at the table or view an agent
    queries (decision 1), not at the dbt model that produces it."""

    cam_base_class: ClassVar[bool] = True
    cam_roles: ClassVar[frozenset[str]] = frozenset({"DimensionalRole"})

    relation: Ref = link("Dataset", inverse="plays_role",
                         description="The table, view or transformation model that plays this role.")


DimensionalRoleBase = TableRoleBase
"""v3 name of ``TableRoleBase`` (alias, import stability)."""


# ---------------------------------------------------------------------------
# Facts


@closed_enum
class FactKind(str, Enum):
    """The four Kimball fact table types.

    transaction: one row per event at the moment it happens (an order line).
    periodic_snapshot: one row per thing per period, taken at regular
    intervals (stock on hand per product per day). accumulating_snapshot: one
    row per process instance, updated as it passes milestones (an order going
    ordered -> picked -> shipped -> delivered). factless: records that
    something happened or was eligible, with no numeric measures."""

    transaction = "transaction"
    periodic_snapshot = "periodic_snapshot"
    accumulating_snapshot = "accumulating_snapshot"
    factless = "factless"


@closed_enum
class FactlessPurpose(str, Enum):
    event = "event"        # an event with no measure: a student attended a class
    coverage = "coverage"  # what was eligible: products on promotion per store per day


class FactMeasure(ValueObject):
    """A numeric fact column and how it may be summed. Additive: across all
    dimensions (quantity). Semi-additive: not across some (a stock level must
    not be summed across days). Non-additive: never summed (unit price, a
    ratio); aggregate it differently or store its parts.

    AI fill-in guidance: store additive parts (amount, quantity) rather than
    ratios; mark balances and levels semi-additive across the snapshot date."""

    kind: Literal["fact_measure"] = "fact_measure"
    column: str
    additivity: Additivity = Additivity.additive
    non_additive_across: tuple[str, ...] = Field(
        default=(), description="Fact columns (dimension keys or snapshot date) it must not be summed across.")
    over_time: SemiAdditiveChoice | None = Field(
        default=None, description="Semi-additive only: how to aggregate across non_additive_across "
                                  "(first, last, min, max, average); None means last (closing balance).")
    unit: str | None = None
    lag_between: tuple[str, str] | None = Field(
        default=None, description="Accumulating snapshots: this measure is the lag between two milestones.")

    @model_validator(mode="after")
    def _additivity(self) -> "FactMeasure":
        if (self.additivity == Additivity.semi_additive) != bool(self.non_additive_across):
            raise ValueError(f"measure {self.column!r}: non_additive_across is required for, and only for, semi-additive measures")
        if self.over_time is not None and self.additivity != Additivity.semi_additive:
            raise ValueError(f"measure {self.column!r}: over_time belongs to semi-additive measures")
        return self

    @property
    def semi_additive_choice(self) -> SemiAdditiveChoice | None:
        """How it aggregates across ``non_additive_across`` (derived: None means last)."""
        if self.additivity != Additivity.semi_additive:
            return None
        return self.over_time or SemiAdditiveChoice.last


@closed_enum
class JoinMode(str, Enum):
    """How a fact row finds its dimension row.

    surrogate_key: the fact stores the dimension version's surrogate key,
    captured at load time (Kimball standard; history is already resolved).
    as_of: the fact stores the natural key and joins to the version valid at
    ``as_of_column`` (point-in-time join: key = key AND t in [valid_from, valid_to)).
    current: the fact stores the natural or durable key and joins to the
    current version only."""

    surrogate_key = "surrogate_key"
    as_of = "as_of"
    current = "current"


class DimensionUsage(ValueObject):
    """A fact's link to one dimension through foreign-key columns. When one
    dimension is used several times by the same fact it is role-playing:
    each use gets a role name (ship_to and bill_to on dim_customer;
    order_date and ship_date on dim_date).

    AI fill-in guidance: give every usage a role when the same dimension
    appears twice; use as_of only when the fact holds natural keys."""

    kind: Literal["dimension_usage"] = "dimension_usage"
    dimension: Ref = link("DimensionTable", inverse="used_by")
    foreign_key: tuple[str, ...] = Field(min_length=1, description="Columns on this table that point at the dimension.")
    role: str | None = Field(default=None, description="Role name for role-playing use: ship_to, order_date.")
    join_mode: JoinMode = JoinMode.surrogate_key
    as_of_column: str | None = Field(default=None, description="For as_of: the fact's event time column.")

    @model_validator(mode="after")
    def _as_of(self) -> "DimensionUsage":
        if (self.join_mode == JoinMode.as_of) != (self.as_of_column is not None):
            raise ValueError("as_of_column is required for, and only for, as_of joins")
        return self


class DegenerateDimension(ValueObject):
    """A dimension key kept on the fact with no dimension table behind it,
    because everything about it is already on the fact: an order number or
    invoice number."""

    kind: Literal["degenerate_dimension"] = "degenerate_dimension"
    column: str


class Milestone(ValueObject):
    """One step of a process tracked by an accumulating snapshot, with the
    column that holds its date (empty until the step happens)."""

    kind: Literal["milestone"] = "milestone"
    name: str
    date_column: str
    role: str | None = Field(default=None, description="The DimensionUsage role on the date dimension, if any.")


class FactTable(TableRoleBase):
    """The role of a table that records measurements of a business process at
    a declared grain, with foreign keys to the dimensions that describe them.
    Example: fact_order_line, one row per order line, with quantity and net
    amount, keyed to date, product and customer.

    AI fill-in guidance: pick the business process, declare the grain, then
    the dimensions, then the measures (Kimball's four steps)."""

    kind: Literal["fact_table"] = "fact_table"
    fact_kind: FactKind
    business_process: str = Field(description="The process measured: order taking, inventory, fulfillment.")
    grain: TableGrain
    dimensions: tuple[DimensionUsage, ...] = ()
    degenerate_dimensions: tuple[DegenerateDimension, ...] = ()
    measures: tuple[FactMeasure, ...] = ()
    milestones: tuple[Milestone, ...] = Field(default=(), description="Accumulating snapshots only, in process order.")
    snapshot_period: Grain | None = Field(default=None, description="Periodic snapshots only: day, week, month or a custom grain.")
    snapshot_column: str | None = Field(default=None, description="Periodic snapshots only: the snapshot date column.")
    factless_purpose: FactlessPurpose | None = None

    def key_columns(self) -> set[str]:
        cols = {c for u in self.dimensions for c in u.foreign_key}
        cols |= {d.column for d in self.degenerate_dimensions}
        if self.snapshot_column:
            cols.add(self.snapshot_column)
        return cols

    @model_validator(mode="after")
    def _fact_rules(self) -> "FactTable":
        k, n = self.fact_kind, self.name
        if k == FactKind.accumulating_snapshot:
            if len(self.milestones) < 2:
                raise ValueError(f"{n}: an accumulating snapshot needs at least two milestone date columns")
        elif self.milestones:
            raise ValueError(f"{n}: milestones belong to accumulating snapshots only")
        if k == FactKind.periodic_snapshot:
            if not (self.snapshot_period and self.snapshot_column):
                raise ValueError(f"{n}: a periodic snapshot needs snapshot_period and snapshot_column")
            if self.snapshot_column not in self.grain.columns:
                raise ValueError(f"{n}: the snapshot column must be part of the grain")
        elif self.snapshot_period or self.snapshot_column:
            raise ValueError(f"{n}: snapshot_period/snapshot_column belong to periodic snapshots only")
        if k == FactKind.factless:
            if self.measures:
                raise ValueError(f"{n}: a factless fact table has no measures (count its rows instead)")
        elif self.factless_purpose:
            raise ValueError(f"{n}: factless_purpose belongs to factless fact tables only")
        # role-playing: the same dimension twice needs distinct roles
        seen: dict[str, list[str | None]] = {}
        for u in self.dimensions:
            if u.dimension is not None:
                seen.setdefault(u.dimension.ref, []).append(u.role)
        for dim, roles in seen.items():
            if len(roles) > 1 and (None in roles or len(set(roles)) != len(roles)):
                raise ValueError(f"{n}: {dim} is used {len(roles)} times; each use needs its own role name")
        # a column has one job
        measure_cols = [m.column for m in self.measures]
        if len(set(measure_cols)) != len(measure_cols) or set(measure_cols) & self.key_columns():
            raise ValueError(f"{n}: a column is declared twice or as both a key and a measure")
        missing = [c for c in self.grain.columns if c not in self.key_columns() | {m.date_column for m in self.milestones}]
        if missing:
            raise ValueError(f"{n}: grain columns {missing} are not declared dimension keys, degenerate dimensions or snapshot date")
        milestone_names = {m.name for m in self.milestones}
        for m in self.measures:
            bad = [c for c in m.non_additive_across if c not in self.key_columns()]
            if bad:
                raise ValueError(f"{n}: measure {m.column!r} is non-additive across unknown key columns {bad}")
            if m.lag_between and not set(m.lag_between) <= milestone_names:
                raise ValueError(f"{n}: measure {m.column!r} lags between unknown milestones {m.lag_between}")
            if m.lag_between:
                order = [x.name for x in self.milestones]
                if order.index(m.lag_between[0]) >= order.index(m.lag_between[1]):
                    raise ValueError(f"{n}: measure {m.column!r} lags from {m.lag_between[0]} to an earlier milestone")
        return self


# ---------------------------------------------------------------------------
# Dimensions


@closed_enum
class SCDType(str, Enum):
    """How a dimension attribute handles change (slowly changing dimension).

    type0: never changes (original value kept). type1: overwrite, no history.
    type2: add a new row per change, with validity dates (full history).
    type3: add a column holding the previous value (one step of history).
    type4: move fast-changing attributes to a mini-dimension. type5: type 4
    plus a type-1 pointer from the base dimension to the current mini row.
    type6: types 1+2+3 (history rows plus current-value columns on every row).
    type7: type 2 rows plus a durable key, so facts can join to either the
    historical or the current version."""

    type0 = "type0"
    type1 = "type1"
    type2 = "type2"
    type3 = "type3"
    type4 = "type4"
    type5 = "type5"
    type6 = "type6"
    type7 = "type7"


_HISTORY_TYPES = {SCDType.type2, SCDType.type6, SCDType.type7}


class SCDColumns(ValueObject):
    """The columns that implement row versioning (SCD type 2 and its hybrids).

    AI fill-in guidance: dbt snapshots name them dbt_valid_from, dbt_valid_to
    and dbt_scd_id; use the closed-open convention (valid_to is exclusive)."""

    kind: Literal["scd_columns"] = "scd_columns"
    valid_from: str | None = None
    valid_to: str | None = None
    is_current: str | None = None
    version: str | None = Field(default=None, description="Version number per natural key.")
    row_hash: str | None = Field(default=None, description="Hash of tracked attributes used to detect change.")
    is_deleted: str | None = Field(default=None, description="Soft-delete flag when the source row disappeared.")
    open_end: Literal["null", "max_date"] = Field(default="null", description="How the current row's valid_to is written.")
    interval: Literal["closed_open", "closed_closed"] = "closed_open"


class DimensionAttribute(ValueObject):
    """A descriptive column of a dimension, with its own change rule when it
    differs from the dimension's default SCD type."""

    kind: Literal["dimension_attribute"] = "dimension_attribute"
    column: str
    scd_type: SCDType | None = None
    prior_value_column: str | None = Field(default=None, description="Type 3: the column holding the previous value.")
    current_value_column: str | None = Field(default=None, description="Type 6: the column overwritten with the current value on all rows.")


class DimensionHierarchy(ValueObject):
    """A drill path inside a dimension: category > subcategory > product, or a
    recursive parent-child hierarchy through ``parent_key``."""

    kind: Literal["dimension_hierarchy"] = "dimension_hierarchy"
    name: str
    levels: tuple[str, ...] = Field(default=(), description="Columns, top level first.")
    parent_key: str | None = Field(default=None, description="Recursive hierarchy: column pointing at the parent row.")
    ragged: bool = Field(default=False, description="Branches have different depths.")

    @model_validator(mode="after")
    def _shape(self) -> "DimensionHierarchy":
        if not self.levels and not self.parent_key:
            raise ValueError(f"hierarchy {self.name!r} needs levels or a parent_key")
        return self


@open_enum
class DimensionKind(str, Enum):
    """Kimball dimension table patterns.

    standard: an ordinary dimension. date / time_of_day: calendar dimensions,
    usually conformed and role-played. junk: low-cardinality flags and codes
    combined into one table. mini: rapidly changing attributes split off a
    large dimension (type 4). outrigger: a secondary dimension referenced by a
    dimension (a customer's first-purchase date). shrunken: a conformed
    subset or rollup of a base dimension (month from date, brand from
    product), used by aggregates. audit: describes how fact rows were loaded."""

    standard = "standard"
    date = "date"
    time_of_day = "time_of_day"
    junk = "junk"
    mini = "mini"
    outrigger = "outrigger"
    shrunken = "shrunken"
    audit = "audit"
    other = "other"


_NEEDS_RELATED = {DimensionKind.mini, DimensionKind.outrigger, DimensionKind.shrunken}
_NO_ENTITY = {DimensionKind.junk, DimensionKind.audit, DimensionKind.date, DimensionKind.time_of_day}


class DimensionTable(TableRoleBase):
    """The role of a table that describes the who, what, where and when of
    facts with descriptive attributes, one row per member (or per version of
    a member). Example: dim_product with name, brand and category, keeping
    history of category changes as new rows (SCD type 2).

    A dimension defined on the Warehouse (``conformed_dimensions``) is
    conformed: shared, with the same keys and meaning, by every mart.

    AI fill-in guidance: name the business entity, the surrogate and natural
    keys, the default SCD type, then attributes that differ from it."""

    kind: Literal["dimension_table"] = "dimension_table"
    entity: str | None = Field(default=None, description=(
        "The business entity a member is: product, customer, date. Maps to a semantic entity. Not needed for "
        "junk, audit and date dimensions, which describe no business entity (L3-25)."))
    dimension_kind: DimensionKind = DimensionKind.standard
    dimension_kind_native: str | None = None
    surrogate_key: str | None = Field(default=None, description="Warehouse-generated key, one per row (version).")
    natural_key: tuple[str, ...] = Field(default=(), description="Business key from the source system.")
    durable_key: str | None = Field(default=None, description="Type 7: key stable across versions of one member.")
    scd_type: SCDType = SCDType.type1
    history: SCDColumns | None = None
    attributes: tuple[DimensionAttribute, ...] = ()
    hierarchies: tuple[DimensionHierarchy, ...] = ()
    related_dimension: Ref | None = link("DimensionTable", default=None,
                                         description="Base dimension of a mini or shrunken dimension; parent of an outrigger.")
    mini_dimension: Ref | None = link("DimensionTable", default=None, description="Types 4 and 5: the mini-dimension.")
    unknown_member_key: str | int | None = Field(default=None, description="Key of the 'unknown' row facts use when the value is missing.")
    inferred_member_policy: Literal["unknown_member", "inferred_row", "reject"] | None = Field(
        default=None, description=("Late-arriving facts whose member is not loaded yet: point them at the unknown "
                                   "row, insert an inferred placeholder row updated later, or reject the fact."))

    def scd_types(self) -> set[SCDType]:
        return {self.scd_type} | {a.scd_type for a in self.attributes if a.scd_type}

    def effective_scd_type(self, attribute: DimensionAttribute) -> SCDType:
        """An attribute's change rule: its own, else the dimension's. Under a
        type-6 dimension an attribute without its own rule is type 2 (history
        rows); type 6 (current-value column) applies where requested (L3-25)."""
        if attribute.scd_type is not None:
            return attribute.scd_type
        return SCDType.type2 if self.scd_type == SCDType.type6 else self.scd_type

    @model_validator(mode="after")
    def _dimension_rules(self) -> "DimensionTable":
        n, types = self.name, self.scd_types()
        check_native(self.dimension_kind, self.dimension_kind_native, "dimension_kind")
        if self.entity is None and self.dimension_kind not in _NO_ENTITY:
            raise ValueError(f"{n}: a {self.dimension_kind.value} dimension names the business entity it describes")
        if types & _HISTORY_TYPES:
            h = self.history
            if not (self.surrogate_key and self.natural_key and h and h.valid_from and h.valid_to):
                raise ValueError(f"{n}: SCD types 2/6/7 need surrogate_key, natural_key and history.valid_from/valid_to")
        elif self.history is not None:
            raise ValueError(f"{n}: history columns without an SCD type that keeps history (2, 6 or 7)")
        if SCDType.type7 in types and not self.durable_key:
            raise ValueError(f"{n}: SCD type 7 needs a durable_key")
        if types & {SCDType.type4, SCDType.type5} and self.mini_dimension is None:
            raise ValueError(f"{n}: SCD types 4/5 need a mini_dimension")
        cols = [a.column for a in self.attributes]
        if len(set(cols)) != len(cols):
            raise ValueError(f"{n}: attribute columns repeat")
        for a in self.attributes:
            eff = self.effective_scd_type(a)
            if eff == SCDType.type3 and not a.prior_value_column:
                raise ValueError(f"{n}.{a.column}: SCD type 3 needs a prior_value_column")
            if a.prior_value_column and eff not in (SCDType.type3, SCDType.type6):
                raise ValueError(f"{n}.{a.column}: prior_value_column only for SCD type 3 or 6")
            if eff == SCDType.type6 and not a.current_value_column:
                raise ValueError(f"{n}.{a.column}: SCD type 6 needs a current_value_column")
        if (self.dimension_kind in _NEEDS_RELATED) != (self.related_dimension is not None):
            raise ValueError(f"{n}: related_dimension is required for, and only for, mini, outrigger and shrunken dimensions")
        if self.dimension_kind == DimensionKind.junk and not self.surrogate_key:
            raise ValueError(f"{n}: a junk dimension needs a surrogate key")
        return self


# ---------------------------------------------------------------------------
# Bridges and aggregates


@closed_enum
class BridgeKind(str, Enum):
    """multivalued: resolves a many-to-many link (a customer served by several
    sales reps; a patient with several diagnoses). hierarchy: flattens a
    ragged parent-child hierarchy into ancestor/descendant pairs with a depth."""

    multivalued = "multivalued"
    hierarchy = "hierarchy"


class BridgeTable(TableRoleBase):
    """The role of a table that sits between a fact (or dimension) and a
    dimension when one row relates to many members. A weighting factor
    splits a measure across members so totals still add up (three reps with
    weights 0.5, 0.3, 0.2).

    AI fill-in guidance: include a weighting factor whenever measures will be
    allocated; without one, reports must say they double count by design."""

    kind: Literal["bridge_table"] = "bridge_table"
    bridge_kind: BridgeKind
    group_key: str = Field(description="Column joining to the 'from' side (customer_key; ancestor_key).")
    member_key: str = Field(description="Column joining to the 'to' side (sales_rep_key; descendant_key).")
    from_dimension: Ref | None = link("DimensionTable", default=None,
                                      description="None when the group key comes straight from a fact.")
    to_dimension: Ref = link("DimensionTable", inverse="bridged_by")
    weighting_factor: str | None = Field(default=None, description="Allocation weight column; weights per group sum to 1.")
    depth_column: str | None = Field(default=None, description="Hierarchy bridges: levels between ancestor and descendant.")
    is_leaf_column: str | None = None
    history: SCDColumns | None = Field(default=None, description="Time-variant bridge: when each pairing was valid.")

    @model_validator(mode="after")
    def _bridge_rules(self) -> "BridgeTable":
        if self.group_key == self.member_key:
            raise ValueError(f"{self.name}: group_key and member_key must differ")
        if self.bridge_kind == BridgeKind.hierarchy:
            if not self.depth_column:
                raise ValueError(f"{self.name}: a hierarchy bridge needs a depth_column")
            if self.from_dimension is not None and self.to_dimension is not None and self.from_dimension.ref != self.to_dimension.ref:
                raise ValueError(f"{self.name}: a hierarchy bridge links a dimension to itself")
        elif self.depth_column or self.is_leaf_column:
            raise ValueError(f"{self.name}: depth and leaf columns belong to hierarchy bridges")
        if self.history and not (self.history.valid_from and self.history.valid_to):
            raise ValueError(f"{self.name}: a time-variant bridge needs valid_from and valid_to")
        return self

    def weight_check_sql(self, relation: str) -> str | None:
        """Data-level test: groups whose weights do not sum to 1."""
        if not self.weighting_factor:
            return None
        return (f"SELECT {self.group_key}, SUM({self.weighting_factor}) AS w FROM {relation} "
                f"GROUP BY {self.group_key} HAVING ABS(SUM({self.weighting_factor}) - 1) > 0.0001")


class AggregateTable(TableRoleBase):
    """The role of a table that stores a fact pre-summarised at a coarser
    grain to answer common questions faster (monthly sales by brand).

    A THIN role (decision 2): what it summarises (grain, measures, kept
    dimensions, filters) is declared ONCE, on the engineering
    ``DerivedArtifact`` named by ``derived``; the role adds only how the table
    joins in the star (``dimensions``: foreign keys to conformed or shrunken
    dimensions). An aggregate without its DerivedArtifact is a non-derived
    duplicate: DRV04 reports it unless it is deprecated.

    AI fill-in guidance: declare the DerivedArtifact (kind aggregate_table)
    first, then this role with ``derived`` pointing at it."""

    kind: Literal["aggregate_table"] = "aggregate_table"
    base_fact: Ref = link("FactTable", inverse="aggregated_by")
    derived: Ref | None = link("DerivedArtifact", default=None, inverse="plays_aggregate",
                               description="The DerivedArtifact that defines what this aggregate stores (DRV04 if missing).")
    dimensions: tuple[DimensionUsage, ...] = ()


# ---------------------------------------------------------------------------
# Data Vault roles (another modelling approach, same role pattern)


class HubTable(TableRoleBase):
    """Data Vault hub: the list of unique business keys of one core concept
    (every customer number ever seen), with a hash key, load date and source."""

    kind: Literal["hub_table"] = "hub_table"
    cam_roles: ClassVar[frozenset[str]] = frozenset({"DataVaultParent"})
    business_key: tuple[str, ...] = Field(min_length=1)
    hash_key: str
    load_date: str
    record_source: str


class LinkTable(TableRoleBase):
    """Data Vault link: a relationship between two or more hubs (customer
    placed order), one row per distinct combination of their keys."""

    kind: Literal["link_table"] = "link_table"
    cam_roles: ClassVar[frozenset[str]] = frozenset({"DataVaultParent"})
    hubs: tuple[Ref, ...] = link("HubTable", min_length=2)
    hub_hash_keys: tuple[str, ...] = Field(min_length=2, description="This table's columns holding each hub's hash key, in hub order.")
    hash_key: str
    load_date: str
    record_source: str

    @model_validator(mode="after")
    def _arity(self) -> "LinkTable":
        if self.hubs is not None and len(self.hubs) != len(self.hub_hash_keys):
            raise ValueError(f"{self.name}: one hash key column per hub")
        return self


class SatelliteTable(TableRoleBase):
    """Data Vault satellite: descriptive attributes of a hub or link with full
    history, one row per change, detected by a hash of the attributes."""

    kind: Literal["satellite_table"] = "satellite_table"
    parent: Ref = link("DataVaultParent", inverse="described_by")
    parent_hash_key: str
    load_date: str
    hash_diff: str
    record_source: str
    load_end_date: str | None = None
    attributes: tuple[str, ...] = ()


class DataVaultModel(ValueObject):
    """The raw vault of a warehouse: hubs, links and satellites."""

    kind: Literal["data_vault_model"] = "data_vault_model"
    hubs: tuple[HubTable, ...] = ()
    links: tuple[LinkTable, ...] = ()
    satellites: tuple[SatelliteTable, ...] = ()


# ---------------------------------------------------------------------------
# Marts, bus matrix, warehouse


class DataMart(NamedElement, Stewarded):
    """A subject-area slice of the warehouse for one group of users (sales,
    supply chain): its facts plus local dimensions, bridges and aggregates.
    Conformed dimensions live on the Warehouse and are referenced.

    AI fill-in guidance: one mart per business area; never redefine a
    conformed dimension locally."""

    kind: Literal["data_mart"] = "data_mart"
    subject_area: str | None = None
    schema_: Ref | None = link("Schema", default=None, alias="schema", description="Where the mart's tables live.")
    facts: tuple[FactTable, ...] = ()
    dimensions: tuple[DimensionTable, ...] = Field(default=(), description="Local (non-conformed) dimensions.")
    bridges: tuple[BridgeTable, ...] = ()
    aggregates: tuple[AggregateTable, ...] = ()


class BusMatrixRow(ValueObject):
    """One business process and the conformed dimensions it uses (a row of the
    bus matrix; each listed dimension is a ticked cell)."""

    kind: Literal["bus_matrix_row"] = "bus_matrix_row"
    business_process: str
    fact: Ref | None = link("FactTable", default=None, description="None while the process is planned but not built.")
    dimensions: tuple[Ref, ...] = link("DimensionTable", default=())


class BusMatrix(ValueObject):
    """Kimball's enterprise bus matrix: business processes (rows) against
    conformed dimensions (columns). It is the warehouse plan; once facts
    exist it can be derived (``derive_bus_matrix``) and checked against them."""

    kind: Literal["bus_matrix"] = "bus_matrix"
    rows: tuple[BusMatrixRow, ...] = ()

    @model_validator(mode="after")
    def _unique(self) -> "BusMatrix":
        names = [r.business_process for r in self.rows]
        if len(set(names)) != len(names):
            raise ValueError("bus matrix lists a business process twice")
        return self


class WarehouseLayer(NamedElement):
    """A layer of the warehouse (staging, intermediate, marts; or bronze,
    silver, gold) with the schemas in it and the layers it may read from.
    The read rule is what CI checks to stop marts bypassing staging.

    AI fill-in guidance: staging reads sources only; intermediate reads
    staging; marts read staging and intermediate."""

    kind: Literal["warehouse_layer"] = "warehouse_layer"
    layer: LayerKind
    layer_native: str | None = None
    medallion: MedallionTier | None = None
    schemas: tuple[Ref, ...] = link("Schema", default=())
    may_read_from: tuple[str, ...] = Field(default=(), description="Names of layers this layer may depend on.")
    reads_sources: bool = Field(default=False, description="May read declared sources (raw landing tables) directly.")

    @model_validator(mode="after")
    def _native(self) -> "WarehouseLayer":
        check_native(self.layer, self.layer_native, "layer")
        return self


@open_enum
class ModellingApproach(str, Enum):
    """kimball: dimensional star schemas joined by conformed dimensions.
    inmon: a normalized (3NF) enterprise warehouse feeding dimensional marts.
    data_vault: hubs, links and satellites, then marts on top. one_big_table:
    wide denormalized tables. hybrid: a mix."""

    kimball = "kimball"
    inmon = "inmon"
    data_vault = "data_vault"
    one_big_table = "one_big_table"
    hybrid = "hybrid"
    other = "other"


@closed_enum
class StorageArchitecture(str, Enum):
    """warehouse: managed storage inside the engine. data_lake: files in object
    storage without table transactions. lakehouse: warehouse behaviour (ACID
    tables, SQL, governance) on open table formats in object storage."""

    warehouse = "warehouse"
    data_lake = "data_lake"
    lakehouse = "lakehouse"


class Warehouse(NamedElement, Stewarded, Versioned):
    """The analytical data platform as designed: its layers, conformed
    dimensions, marts, bus matrix and (optionally) raw vault.

    AI fill-in guidance: declare layers and conformed dimensions first;
    marts reference conformed dimensions instead of copying them."""

    kind: Literal["data_warehouse"] = "data_warehouse"
    modelling_approach: ModellingApproach = ModellingApproach.kimball
    modelling_approach_native: str | None = None
    storage_architecture: StorageArchitecture = StorageArchitecture.warehouse
    data_source: Ref | None = link("DataSource", default=None)
    layers: tuple[WarehouseLayer, ...] = ()
    conformed_dimensions: tuple[DimensionTable, ...] = ()
    marts: tuple[DataMart, ...] = ()
    vault: DataVaultModel | None = None
    bus_matrix: BusMatrix | None = None

    @model_validator(mode="after")
    def _warehouse_rules(self) -> "Warehouse":
        check_native(self.modelling_approach, self.modelling_approach_native, "modelling_approach")
        layer_names = [l.name for l in self.layers]
        if len(set(layer_names)) != len(layer_names):
            raise ValueError(f"{self.name}: layer names repeat")
        for l in self.layers:
            unknown = [x for x in l.may_read_from if x not in layer_names]
            if unknown:
                raise ValueError(f"{self.name}: layer {l.name!r} may_read_from unknown layers {unknown}")
        mart_names = [m.name for m in self.marts]
        if len(set(mart_names)) != len(mart_names):
            raise ValueError(f"{self.name}: mart names repeat")
        if self.modelling_approach == ModellingApproach.data_vault and self.vault is None:
            raise ValueError(f"{self.name}: a data_vault warehouse needs a vault")
        return self


# ---------------------------------------------------------------------------
# Derived views and catalog checks (need resolution, so they are functions)

Resolver = Callable[[Any, str], Any]
"""``resolve(ref, role) -> object``, raising LookupError; e.g. a bound
``facade.Catalog.resolve``. Programming to this callable keeps this module
free of the facade (no import cycle)."""


def all_facts(wh: Warehouse) -> list[FactTable]:
    return [f for m in wh.marts for f in m.facts]


def all_aggregates(wh: Warehouse) -> list[AggregateTable]:
    return [a for m in wh.marts for a in m.aggregates]


def all_dimensions(wh: Warehouse) -> list[DimensionTable]:
    return list(wh.conformed_dimensions) + [d for m in wh.marts for d in m.dimensions]


def role_playing(fact: FactTable) -> dict[str, tuple[str, ...]]:
    """Dimensions this fact uses more than once, with their role names (derived)."""
    out: dict[str, list[str]] = {}
    for u in fact.dimensions:
        out.setdefault(u.dimension.ref, []).append(u.role or "")
    return {k: tuple(v) for k, v in out.items() if len(v) > 1}


def derive_bus_matrix(wh: Warehouse, path_of: Callable[[Any], str] | None = None) -> BusMatrix:
    """The bus matrix implied by the facts' dimension usages."""
    rows = []
    for m in wh.marts:
        for f in m.facts:
            dims = tuple(dict.fromkeys(u.dimension.ref for u in f.dimensions))
            fact_ref = path_of(f) if path_of else f"{wh.name}.{m.name}.{f.name}"
            rows.append(BusMatrixRow(business_process=f.business_process, fact=fact_ref, dimensions=dims))
    return BusMatrix(rows=tuple(rows))


def _relation_of(obj: Any, resolve: Resolver) -> Any:
    """Follow a Dataset to the stored relation holding its columns."""
    if obj is None:
        return None
    if hasattr(obj, "column_names"):
        return obj
    target = getattr(obj, "relation", None)
    if target is not None:
        try:
            return _relation_of(resolve(target, "Relation"), resolve)
        except LookupError:
            return None
    return None


def _try(resolve: Resolver, ref: Any, role: str) -> Any:
    try:
        return resolve(ref, role)
    except LookupError:
        return None


def aggregate_grain(agg: AggregateTable, resolve: Resolver) -> TableGrain | None:
    """The grain an aggregate role stores, read from its DerivedArtifact (one home, decision 2)."""
    art = _try(resolve, agg.derived, "DerivedArtifact") if agg.derived is not None else None
    g = getattr(getattr(art, "spec", None), "grain", None)
    return g if isinstance(g, TableGrain) else None


def check_warehouse(wh: Warehouse, resolve: Resolver) -> list[Finding]:
    """Catalog-level rules that need the referenced objects (DIM00..DIM11).
    DIM10: current-version join to a history dimension with no durable key.
    DIM11: a periodic snapshot whose measures are all additive (L3-15)."""
    out: list[Finding] = []

    def need(rel: Any, cols: list[str], what: str, rule: str) -> None:
        if rel is None or not rel.columns:
            return
        missing = sorted(set(c for c in cols if c) - set(rel.column_names()))
        if missing:
            out.append(Finding(rule, "error", f"{what}: columns {missing} not in {rel.name}"))

    for role in list(all_facts(wh)) + all_dimensions(wh) + [b for m in wh.marts for b in m.bridges] + \
            [a for m in wh.marts for a in m.aggregates]:
        target = _try(resolve, role.relation, "Dataset")
        if target is None:
            out.append(Finding("DIM00", "error", f"{role.name}: relation {role.relation.ref!r} does not resolve to a Dataset"))
            continue
        rel = _relation_of(target, resolve)
        if isinstance(role, (FactTable, AggregateTable)):
            grain = role.grain if isinstance(role, FactTable) else aggregate_grain(role, resolve)
            if grain is not None and grain.columns:
                need(rel, list(grain.columns), f"{role.name} grain", "DIM01")
                if rel is not None:
                    keys = [set(k.columns) for k in rel.keys if k.key_kind in (KeyKind.primary, KeyKind.unique)]
                    if keys and set(grain.columns) not in keys:
                        out.append(Finding("DIM02", "warning", f"{role.name}: grain {list(grain.columns)} matches no primary/unique key of {rel.name}"))
            cols = [c for u in role.dimensions for c in u.foreign_key]
            cols += [u.as_of_column for u in role.dimensions if u.as_of_column]
            if isinstance(role, FactTable):
                cols += [m.column for m in role.measures]
                cols += [d.column for d in role.degenerate_dimensions] + [m.date_column for m in role.milestones]
                if role.fact_kind == FactKind.periodic_snapshot and role.measures and all(
                        m.additivity == Additivity.additive for m in role.measures):
                    out.append(Finding("DIM11", "warning", f"{role.name}: a periodic snapshot whose measures are all "
                                       "additive; levels and balances are semi-additive across the snapshot date"))
            need(rel, cols, role.name, "DIM03")
            for u in role.dimensions:
                dim = _try(resolve, u.dimension, "DimensionTable")
                if dim is None:
                    out.append(Finding("DIM00", "error", f"{role.name}: dimension {u.dimension.ref!r} does not resolve"))
                elif u.join_mode == JoinMode.as_of and not (dim.scd_types() & _HISTORY_TYPES):
                    out.append(Finding("DIM05", "error", f"{role.name}: as_of join to {dim.name}, which keeps no history"))
                elif u.join_mode == JoinMode.current and dim.scd_types() & _HISTORY_TYPES and not dim.durable_key:
                    out.append(Finding("DIM10", "warning", f"{role.name}: current join to history dimension {dim.name} "
                                       "without a durable key; facts may match several versions"))
        if isinstance(role, DimensionTable):
            h = role.history
            cols = [role.surrogate_key, role.durable_key, *role.natural_key, *(a.column for a in role.attributes),
                    *(a.prior_value_column for a in role.attributes), *(a.current_value_column for a in role.attributes)]
            if h:
                cols += [h.valid_from, h.valid_to, h.is_current, h.version, h.row_hash, h.is_deleted]
            need(rel, [c for c in cols if c], role.name, "DIM04")
        if isinstance(role, BridgeTable):
            need(rel, [role.group_key, role.member_key, role.weighting_factor, role.depth_column], role.name, "DIM08")
        if isinstance(role, AggregateTable):
            base = _try(resolve, role.base_fact, "FactTable")
            if base is not None:
                base_dims = {u.dimension.ref for u in base.dimensions}
                for u in role.dimensions:
                    dim = _try(resolve, u.dimension, "DimensionTable")
                    shrunk = dim is not None and dim.related_dimension is not None and dim.related_dimension.ref in base_dims
                    if u.dimension.ref not in base_dims and not shrunk:
                        out.append(Finding("DIM07", "error", f"{role.name}: dimension {u.dimension.ref} is not used by base fact {base.name}"))
        if wh.storage_architecture == StorageArchitecture.lakehouse and rel is not None:
            if not (rel.storage and rel.storage.table_format):
                out.append(Finding("DIM09", "warning", f"{role.name}: lakehouse table {rel.name} declares no table format"))
    if wh.bus_matrix:
        declared = {r.business_process: r for r in wh.bus_matrix.rows}
        for f in all_facts(wh):
            row = declared.get(f.business_process)
            if row is None:
                out.append(Finding("DIM06", "warning", f"{f.name}: process {f.business_process!r} missing from the bus matrix"))
                continue
            built = {_try(resolve, u.dimension, "DimensionTable") for u in f.dimensions} - {None}
            planned = {_try(resolve, d, "DimensionTable") for d in row.dimensions} - {None}
            if {id(x) for x in built} != {id(x) for x in planned}:
                out.append(Finding("DIM06", "warning", f"{f.name}: dimensions differ from bus matrix row {f.business_process!r}"))
    return out
