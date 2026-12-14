"""The semantic layer: business meaning on top of SQL.

Shape (all compositions unless noted):
SemanticProject
  ├─ SemanticModel (one per dataset: Hex model, dbt semantic model, Cube cube,
  │    LookML view, Snowflake logical table, OSI dataset, Palantir object type)
  │    ├─ Entity / Dimension / TimeDimension / Fact   (row level)
  │    ├─ BaseMeasure / DerivedMeasure                (group level, model-scoped)
  │    ├─ Segment, Hierarchy
  ├─ SemanticRelationship (declared join between two models), JoinPath
  ├─ BaseMeasure / DerivedMeasure                     (project-scoped)
  ├─ SemanticView (Facade: a curated subset for one audience)
  ├─ pre_aggregations (engineering.DerivedArtifact, kind pre_aggregation:
  │    the ONE rollup class, decision 2), SavedQuery, Calendar, SemanticParameter
  └─ user-defined routines (the extension point)

Measures (D-MEAS, J3): two classes only.
- BaseMeasure aggregates rows with one AggregateFunction.
- DerivedMeasure combines other measures after aggregation through one
  pluggable Calculation (Strategy). Each Calculation OWNS its typed inputs
  (MeasureInput objects in named slots: Ratio.numerator, Cumulative.input),
  so no string alias can dangle and each input carries its own filter, time
  offset, fill rule and join path (M2-02).
- A Cumulative / PeriodComparison / LevelOfDetail over a ratio is evaluated
  from the ratio's components by default (``ratio_input="components"``), never
  as a silent sum of ratios (J3).

Identity: every member is a NamedElement; references are exact qualified
paths or ids (J4), resolved by ``facade.Catalog``.

Join paths (critic semantic J2): a reference names the relationships it walks
(``via``), so role-playing joins (ship_to vs bill_to) stay distinct.
"""
from __future__ import annotations

from datetime import date, datetime
from enum import Enum
from typing import Annotated, Any, ClassVar, Literal, Union

from pydantic import Field, StrictBool, StrictInt, model_validator

from .core import (
    ExpressionText, FrozenDict, Grain, GrainDuration, NamedElement, Ref, StrSet, TimeUnit, ValueObject, Versioned,
    closed_enum, link,
)
from .stewardship import Stewarded
from .types import DataType
from .functions import AggregateFunction, ScalarFunction, SemiAdditiveChoice, TableFunction, WindowFunction
from .physical import RefreshPolicy, SharedRefreshPolicy
from .engineering import DerivedArtifact
from .sql import Expression, JoinType, MetricTime, QueryExpression, SemanticRef, SortDirection, SortKey, WindowFrame

# ---------------------------------------------------------------------------
# Shared parts


@closed_enum
class Visibility(str, Enum):
    """Who sees a member (M2-14). Visibility never changes meaning or access
    control (that is AccessPolicy); it changes what is offered.

    prominent: featured first (Snowflake/OSI "key" members, Hex highlights).
    normal: listed and queryable.
    hidden: not listed, still queryable by name (LookML hidden: yes).
    internal: usable inside other definitions (also of other models), not
      queryable by end users (dbt measures not exposed as metrics; Cube
      ``public: false`` / ``shown: false``, which other cubes may still
      reference, M3-16).
    private: usable only inside its own model (no other model may reference it).
    """

    prominent = "prominent"
    normal = "normal"
    hidden = "hidden"
    internal = "internal"
    private = "private"


QUERYABLE = frozenset({Visibility.prominent, Visibility.normal, Visibility.hidden})


class Presentation(ValueObject):
    """How a member is shown. Never changes its meaning."""

    kind: Literal["presentation"] = "presentation"

    format: str | None = Field(default=None, description="Format string or named format: usd, percent_1, 0.00")
    folder: str | None = Field(default=None, description="Group label / folder path, '/' separated.")
    drill_members: tuple[Ref, ...] = link("SemanticMember", default=(), description="Drill-down members.")
    desired_direction: Literal["higher_is_better", "lower_is_better", "neutral"] | None = None
    default_aggregation: Literal["none"] | Ref | None = link(
        "AggregateFunction", default=None, description=(
            "Suggested aggregate for a fact or numeric dimension (OSI, Hex); 'none' = never aggregate (OSI token)."))
    default_sort: SortDirection | None = None
    labels: FrozenDict[str, str] = Field(default=FrozenDict(), description="Localized labels by language tag.")
    currency: str | None = Field(default=None, description="ISO 4217 code for display (Cube format currency).")
    group_labels: StrSet = Field(default=(), description="Non-hierarchical group labels (OSI group_labels, LookML group_label).")


class DomainValue(ValueObject):
    kind: Literal["domain_value"] = "domain_value"
    value: StrictBool | StrictInt | str
    label: str | None = None
    synonyms: StrSet = ()


class EnumDomain(ValueObject):
    """A list of values; ``is_complete`` when it is the full list (Snowflake is_enum)."""

    kind: Literal["enum_domain"] = "enum_domain"
    values: tuple[DomainValue, ...] = Field(min_length=1)
    is_complete: bool = False


class RangeDomain(ValueObject):
    kind: Literal["range_domain"] = "range_domain"
    minimum: StrictInt | str | None = None
    maximum: StrictInt | str | None = None

    @model_validator(mode="after")
    def _bound(self) -> "RangeDomain":
        if self.minimum is None and self.maximum is None:
            raise ValueError("a range domain needs a minimum or a maximum")
        return self


class PatternDomain(ValueObject):
    kind: Literal["pattern_domain"] = "pattern_domain"
    pattern: str


class LookupDomain(ValueObject):
    """Values come from a lookup relation."""

    kind: Literal["lookup_domain"] = "lookup_domain"
    relation: Ref = link("Relation")
    value_column: str
    label_column: str | None = None


class SearchDomain(ValueObject):
    """Values are found through a search service (Snowflake Cortex Search)."""

    kind: Literal["search_domain"] = "search_domain"
    service: str


ValueDomain = Annotated[Union[EnumDomain, RangeDomain, PatternDomain, LookupDomain, SearchDomain],
                        Field(discriminator="kind")]
"""The set of values a field may take: used to ground literals in filters.
A union of shapes instead of one class with a kind and many optional fields
(D2-08: illegal combinations are unrepresentable)."""


class SampleValue(ValueObject):
    kind: Literal["sample_value"] = "sample_value"
    value: StrictBool | StrictInt | str | None
    frequency: float | None = Field(default=None, ge=0, le=1)


# ---------------------------------------------------------------------------
# Row-level members

_MEMBER_ROLES = frozenset({"SemanticMember", "Securable", "GlossaryTarget", "DisambiguationTarget",
                           "KnowledgeSubject", "LineageNode"})


class SemanticField(NamedElement, Stewarded):
    """Base class: a named row-level expression on a SemanticModel.

    ``expression`` is the structured tree; ``source_text`` keeps the vendor
    text (one per dialect or template language). At least one is required
    (a Dimension may instead be defined by ``from_measure``).

    AI fill-in guidance: write ``expression`` with ColumnRefs to the model's
    source columns; keep the vendor's own text in ``source_text``."""

    cam_base_class: ClassVar[bool] = True
    cam_roles: ClassVar[frozenset[str]] = _MEMBER_ROLES | {"SemanticField", "Field", "Maskable"}

    expression: Expression | None = None
    source_text: tuple[ExpressionText, ...] = ()
    data_type: DataType | None = None
    presentation: Presentation | None = None
    visibility: Visibility = Visibility.normal
    value_domain: ValueDomain | None = None
    samples: tuple[SampleValue, ...] = ()
    shared_property: Ref | None = link("SharedProperty", inverse="used_by", default=None)

    def _defined(self) -> bool:
        return self.expression is not None or bool(self.source_text)

    @model_validator(mode="after")
    def _definition(self) -> "SemanticField":
        if not self._defined():
            raise ValueError(f"{type(self).__name__} {self.name!r} needs an expression or source_text")
        return self


@closed_enum
class EntityType(str, Enum):
    primary = "primary"
    unique = "unique"
    foreign = "foreign"
    natural = "natural"


class Entity(SemanticField):
    """A key that identifies a business thing and lets models join.
    ``groupable`` lets the same key be used as a dimension (Cube, Hex)."""

    cam_roles: ClassVar[frozenset[str]] = frozenset({"Groupable"})

    kind: Literal["entity"] = "entity"
    entity_type: EntityType
    groupable: bool = True


@closed_enum
class DimensionType(str, Enum):
    categorical = "categorical"
    boolean = "boolean"
    numeric = "numeric"
    tier = "tier"
    geographic = "geographic"


class Dimension(SemanticField):
    """An attribute to group or filter by.

    Metric as dimension: ``from_measure`` evaluated per ``per_entity`` (Cube
    sub_query, dbt metric filters, LookML derived-table dimensions)."""

    cam_roles: ClassVar[frozenset[str]] = frozenset({"Groupable"})

    kind: Literal["dimension"] = "dimension"
    dimension_type: DimensionType = DimensionType.categorical
    tier_edges: tuple[float, ...] = Field(default=(), description=(
        "Tier dimensions: ascending bin edges over the expression (LookML tiers: 0, 10, 50 gives <0, 0-10, 10-50, 50+)."))
    tier_style: Literal["integer", "relational", "interval", "classic"] = "interval"
    from_measure: Ref | None = link("Measure", default=None)
    per_entity: Ref | None = link("Entity", default=None, description="With from_measure: the entity it is evaluated for.")
    via: tuple[Ref, ...] = link("JoinStep", default=(), description="Join path from per_entity to the measure's model.")

    def _defined(self) -> bool:
        return super()._defined() or self.from_measure is not None

    @model_validator(mode="after")
    def _measure_context(self) -> "Dimension":
        if (self.per_entity is not None or self.via) and self.from_measure is None:
            raise ValueError("per_entity and via apply to a dimension defined from a measure")
        if self.tier_edges and (self.dimension_type != DimensionType.tier
                                or list(self.tier_edges) != sorted(set(self.tier_edges))):
            raise ValueError("tier_edges belong to a tier dimension and ascend strictly")
        return self


class TimeDimension(SemanticField):
    """A date or timestamp attribute that can be truncated to grains.

    A sibling of Dimension, not a subclass: grain and calendar are required
    contracts here (D-TIME). Grains are TimeUnits or custom grains (M2-11)."""

    cam_roles: ClassVar[frozenset[str]] = frozenset({"Groupable"})

    kind: Literal["time_dimension"] = "time_dimension"
    min_grain: Grain = Field(default=Grain(unit=TimeUnit.day), description="Finest grain the data supports.")
    default_grain: Literal["auto"] | Grain | None = Field(
        default=None, description="Suggested grain (OSI default_time_granularity); 'auto' lets the tool choose.")
    allowed_grains: tuple[Grain, ...] = Field(default=(), description="Empty means every grain at or above min_grain.")
    timezone: str | None = Field(default=None, description="IANA zone of stored values; None means naive.")
    calendar: Ref | None = link("Calendar", default=None)
    validity_role: Literal["valid_from", "valid_to"] | None = Field(default=None, description="SCD type 2 validity columns.")


class Fact(SemanticField):
    """A row-level numeric value that measures aggregate, not grouped by
    (Snowflake facts, OSI fields with default_aggregation)."""

    kind: Literal["fact"] = "fact"


SemanticFieldUnion = Annotated[Union[Entity, Dimension, TimeDimension, Fact], Field(discriminator="kind")]

# ---------------------------------------------------------------------------
# Filters


@closed_enum
class FilterStage(str, Enum):
    """When a filter applies, which decides what it can see.

    row: before aggregation (WHERE). group: after aggregation (HAVING).
    window: after window functions (QUALIFY). result: on the final rows."""

    row = "row"
    group = "group"
    window = "window"
    result = "result"


class Filter(ValueObject):
    """A predicate with its stage. If ``stage`` is None it is derived:
    referencing a measure means group, otherwise row."""

    kind: Literal["filter"] = "filter"

    predicate: Expression
    stage: FilterStage | None = None


@closed_enum
class ViewFilterMode(str, Enum):
    always = "always"      # applied, cannot be removed (LookML sql_always_where)
    required = "required"  # user must supply a value (LookML always_filter)
    default = "default"    # applied unless the user changes it


class ViewFilter(ValueObject):
    """A filter a view applies. ``member`` names the member a required or
    default filter is on, so a tool can prompt for it (LookML always_filter,
    M2-23). References in a view resolve in the view, then its base model,
    then the project (M3-17)."""

    kind: Literal["view_filter"] = "view_filter"
    filter: Filter
    mode: ViewFilterMode
    member: Ref | None = link("SemanticMember", default=None, description="The member the user supplies a value for.")
    unless: tuple[Ref, ...] = link("SemanticMember", default=(), description="Not applied when these members are used.")


class Segment(NamedElement, Stewarded):
    """A named, reusable row filter."""

    kind: Literal["segment"] = "segment"

    cam_roles: ClassVar[frozenset[str]] = frozenset({"SemanticMember", "GlossaryTarget", "DisambiguationTarget",
                                                     "KnowledgeSubject", "Securable"})

    predicate: Expression
    source_text: tuple[ExpressionText, ...] = ()
    visibility: Visibility = Visibility.normal


# ---------------------------------------------------------------------------
# Measures


class NonAdditiveSpec(ValueObject):
    """Semi-additivity: along ``dimension`` take the first, last, lowest,
    highest or average value instead of summing (an account balance at period
    end; average inventory over a month). Usually a time
    dimension, but a snapshot or version dimension works too.
    ``within`` names the groupings the choice is made per (per account):
    a pre-aggregation that drops one of them cannot answer (M2-17)."""

    kind: Literal["non_additive_spec"] = "non_additive_spec"

    dimension: Ref = link("Groupable")
    choose: SemiAdditiveChoice = Field(default=SemiAdditiveChoice.last, description=(
        "How to aggregate across ``dimension``: first, last, min, max or average (decision 3: the one "
        "semi-additivity vocabulary, shared with dimensional.FactMeasure.over_time)."))
    within: tuple[Ref, ...] = link("Groupable", default=(), description="Groupings for the choice, e.g. per account.")
    tie_break: tuple[Ref, ...] = link("Groupable", default=(), description="Order among rows with the same dimension value.")
    nulls: Literal["skip", "keep"] = Field(default="skip", description="Skip rows whose value is NULL when choosing.")


class MeasureBase(NamedElement, Stewarded, Versioned):
    """Base class: a value computed for a group of rows.

    ``unit`` is fixed (USD, %, units). ``unit_field`` is a row-varying unit
    (a currency column): such a measure is additive only within one unit, so
    queries must group by the unit field or convert first (M2-06)."""

    cam_base_class: ClassVar[bool] = True
    cam_roles: ClassVar[frozenset[str]] = _MEMBER_ROLES | {"Measure", "DerivationSource", "CanonicalMeasure"}

    data_type: DataType | None = None
    unit: str | None = Field(default=None, description="Currency, %, count of units...; required before certification.")
    unit_field: Ref | None = link("SemanticField", default=None, description="Row-varying unit, e.g. a currency code column.")
    presentation: Presentation | None = None
    visibility: Visibility = Visibility.normal
    source_text: tuple[ExpressionText, ...] = ()

    @model_validator(mode="after")
    def _unit(self) -> "MeasureBase":
        if self.unit is not None and self.unit_field is not None:
            raise ValueError("a measure has a fixed unit or a unit field, not both")
        return self


class BaseMeasure(MeasureBase):
    """Aggregates rows of one model with one aggregate function.

    ``value`` is the row-level argument (None for COUNT(*)); ``params`` are
    constant arguments (0.5 for a percentile). ``filters`` apply to this
    measure's rows only. ``dedupe_by`` is a symmetric-aggregate key: rows
    repeated by a join fan-out are counted once per key value (LookML
    sql_distinct_key). ``fill_nulls_with`` and ``join_to_timespine`` decide
    what a time bucket with no rows shows (M2-12)."""

    kind: Literal["base_measure"] = "base_measure"
    function: Ref = link("AggregateFunction", inverse="used_by_measures")
    value: Expression | None = None
    params: tuple[Expression, ...] = ()
    distinct: bool = False
    order_by: tuple[SortKey, ...] = Field(default=(), description="For ordered-set or order-sensitive aggregates.")
    filters: tuple[Filter, ...] = ()
    agg_time_dimension: Ref | None = link("TimeDimension", default=None,
                                          description="Time dimension for metric_time, cumulation and offsets.")
    non_additive: NonAdditiveSpec | None = None
    dedupe_by: tuple[Ref, ...] = link("SemanticField", default=())
    via: tuple[Ref, ...] = link("JoinStep", default=(), description="Join path to fields of other models used in value.")
    fill_nulls_with: Expression | None = None
    join_to_timespine: bool = False

    @model_validator(mode="after")
    def _legal(self) -> "BaseMeasure":
        if self.dedupe_by and self.distinct:
            raise ValueError("dedupe_by is a symmetric aggregate; DISTINCT already removes duplicates")
        if self.join_to_timespine and self.agg_time_dimension is None:
            raise ValueError("join_to_timespine needs agg_time_dimension")
        return self


class MeasureInput(ValueObject):
    """One input of a calculation: a reference plus the attributes of this use
    (association class). Owned by the Calculation slot it fills."""

    kind: Literal["measure_input"] = "measure_input"

    measure: Ref = link("Measure", inverse="used_as_input")
    alias: str | None = Field(default=None, description="Name used by a Formula expression (AliasRef).")
    filters: tuple[Filter, ...] = ()
    offset: GrainDuration | None = Field(default=None, description="Shift back in time: 1 year, 1 fiscal_quarter.")
    offset_to_grain: Grain | None = Field(default=None, description="Shift to the start of the grain (month to date).")
    fill_nulls_with: Expression | None = None
    join_to_timespine: bool | None = Field(default=None, description="None keeps the measure's own setting.")
    via: tuple[Ref, ...] = link("JoinStep", default=(), description="Join path used for this input only (M2-02).")


class Formula(ValueObject):
    """An expression over input aliases (AliasRef) or SemanticRefs.

    It may hold inline AggregateCalls over row fields: that is how a vendor
    metric written as free SQL (SUM(a)/COUNT(DISTINCT b)) is imported.
    Evaluation rule (M2-15, chasm trap): with ``per_model`` each inline
    aggregate is computed over its own source model at the query grain, then
    the results are combined, never over a joined row set where one model's
    rows repeat. ``joined_rows`` is the explicit opt-in for vendors that do
    evaluate over the join (and is checked for fan-out by the facade)."""

    kind: Literal["formula"] = "formula"
    inputs: tuple[MeasureInput, ...] = ()
    expression: Expression
    inline_aggregate_scope: Literal["per_model", "joined_rows"] = "per_model"

    @model_validator(mode="after")
    def _aliases(self) -> "Formula":
        aliases = [i.alias for i in self.inputs]
        if any(a is None for a in aliases):
            raise ValueError("every formula input needs an alias")
        if len(aliases) != len(set(aliases)):
            raise ValueError("formula input aliases must be unique")
        return self


class Ratio(ValueObject):
    """numerator / denominator, each aggregated separately at the query grain
    and then divided (a ratio of sums, never a sum of ratios)."""

    kind: Literal["ratio"] = "ratio"
    numerator: MeasureInput
    denominator: MeasureInput
    on_zero: Literal["null", "zero", "error"] = "null"


RatioInputRule = Literal["components", "values"]


class Cumulative(ValueObject):
    """Running or windowed total over time: all-time, trailing window
    (7 days, 3 fiscal_periods), or grain-to-date (month to date).

    ``ratio_input``: when the input is a ratio, ``components`` accumulates the
    numerator and denominator separately and divides at the end (a running
    AOV); ``values`` accumulates the ratio values (rarely intended)."""

    kind: Literal["cumulative"] = "cumulative"
    input: MeasureInput
    window: GrainDuration | None = None
    leading: GrainDuration | None = Field(default=None, description="Rolling window also looks forward this much (Cube leading).")
    window_offset: Literal["end", "start"] = Field(
        default="end", description="Rolling window anchored at the end (trailing, default) or start of the period (Cube offset).")
    grain_to_date: Grain | None = None
    period_aggregation: Literal["first", "last", "average"] = "first"
    ratio_input: RatioInputRule = "components"

    @model_validator(mode="after")
    def _one(self) -> "Cumulative":
        if self.window is not None and self.grain_to_date is not None:
            raise ValueError("a cumulative measure has a trailing window or a grain-to-date, not both")
        return self


class PeriodComparison(ValueObject):
    """Compare an input with itself shifted in time: year over year. A
    positive ``offset`` looks BACK (the prior period); a negative offset looks
    forward (Cube time_shift ``next``, M3-22)."""

    kind: Literal["period_comparison"] = "period_comparison"
    input: MeasureInput
    offset: GrainDuration
    comparison: Literal["value", "difference", "ratio", "percent_change"] = "percent_change"
    on_zero: Literal["null", "zero", "error"] = "null"
    ratio_input: RatioInputRule = "components"


class PropertyMatch(ValueObject):
    """A property that must be equal on the base and the conversion event."""

    kind: Literal["property_match"] = "property_match"

    base_field: Ref = link("SemanticField")
    conversion_field: Ref = link("SemanticField")


class Conversion(ValueObject):
    """Share of base events followed by a conversion event for the same entity
    within a window (funnel step)."""

    kind: Literal["conversion"] = "conversion"
    base: MeasureInput
    conversion: MeasureInput
    entity: Ref = link("Entity")
    window: GrainDuration | None = None
    calculation: Literal["conversion_rate", "conversions"] = "conversion_rate"
    constant_properties: tuple[PropertyMatch, ...] = ()


class LevelOfDetail(ValueObject):
    """Evaluate an input at a different grain than the query: FIXED (only
    these dimensions), INCLUDE (query plus these), EXCLUDE (query minus these).
    Cube multi_stage, Tableau LOD, percent of a parent total."""

    kind: Literal["level_of_detail"] = "level_of_detail"
    input: MeasureInput
    mode: Literal["fixed", "include", "exclude"]
    dimensions: tuple[Ref, ...] = link("Groupable", default=())
    reaggregate: Ref | None = link("AggregateFunction", default=None,
                                   description="How to roll the detailed values up to the query grain.")
    ratio_input: RatioInputRule = "components"

    @model_validator(mode="after")
    def _dims(self) -> "LevelOfDetail":
        if self.mode != "fixed" and not self.dimensions:
            raise ValueError("INCLUDE and EXCLUDE name at least one dimension")
        return self


class SemanticSortKey(ValueObject):
    kind: Literal["semantic_sort_key"] = "semantic_sort_key"
    target: Annotated[Union[SemanticRef, MetricTime], Field(discriminator="kind")]
    direction: SortDirection = SortDirection.asc


class WindowCalculation(ValueObject):
    """A window over aggregated results: rank, moving average, share of total,
    running sum across a non-time dimension. ``function`` links a
    WindowFunction or an AggregateFunction (the WindowCapable role)."""

    kind: Literal["window_calculation"] = "window_calculation"
    input: MeasureInput
    function: Ref = link("WindowCapable")
    partition_by: tuple[Ref, ...] = link("Groupable", default=())
    partition_mode: Literal["listed", "all_except_listed"] = Field(
        default="listed", description="all_except_listed: partition by every query dimension except these (Tableau addressing).")
    order_by: tuple[SemanticSortKey, ...] = ()
    frame: WindowFrame | None = None


class TopN(ValueObject):
    """Keep the top ``n`` members of ``by`` ranked by the input and fold the
    rest into one ``other_label`` bucket, so totals still add up (a "top 10
    products plus Other" chart). Evaluated on the canonical rows at the query
    grain, never re-aggregated from a rollup. (Sessionization is not a
    calculation: it is an engineering model with a declared grain, one row per
    session; see DECISIONS D-SEM-SESSION.)"""

    kind: Literal["top_n"] = "top_n"
    input: MeasureInput
    by: Ref = link("Groupable")
    n: int = Field(ge=1)
    direction: SortDirection = SortDirection.desc
    other_label: str | None = Field(default="Other", description="Bucket for the rest; None drops them.")


Calculation = Annotated[
    Union[Formula, Ratio, Cumulative, PeriodComparison, Conversion, LevelOfDetail, WindowCalculation, TopN],
    Field(discriminator="kind"),
]


class DerivedMeasure(MeasureBase):
    """Computed from other measures after aggregation. It cannot be summed
    again across rows; it is recomputed from its inputs at each grain. Its
    inputs live in the calculation (J3); its additivity is derived from them
    (facade.measure_additivity)."""

    kind: Literal["derived_measure"] = "derived_measure"
    calculation: Calculation


Measure = Annotated[Union[BaseMeasure, DerivedMeasure], Field(discriminator="kind")]

# ---------------------------------------------------------------------------
# Models, relationships, structure


class RelationSource(ValueObject):
    """The model reads a stored relation."""

    kind: Literal["relation_source"] = "relation_source"
    relation: Ref = link("Relation", inverse="modeled_by")


class PathSource(ValueObject):
    """The model reads a relation known only by its path (not yet in the catalog)."""

    kind: Literal["path_source"] = "path_source"
    path: tuple[str, ...] = Field(min_length=1)


class SqlSource(ValueObject):
    """The model reads the rows of a SQL query (Cube sql, LookML derived table)."""

    kind: Literal["sql_source"] = "sql_source"
    query: QueryExpression | None = None
    sql: ExpressionText

SourceBinding = Annotated[Union[RelationSource, PathSource, SqlSource], Field(discriminator="kind")]


class MemberPath(ValueObject):
    """A member reached through a join path: the target plus the
    relationships walked (role-playing). A bare string means no path."""

    kind: Literal["member_path"] = "member_path"

    target: Ref = link("SemanticMember")
    via: tuple[Ref, ...] = link("JoinStep", default=())

    @model_validator(mode="before")
    @classmethod
    def _shorthand(cls, data: Any) -> Any:
        return {"target": data} if isinstance(data, str) else data

    @classmethod
    def __get_pydantic_json_schema__(cls, core_schema: Any, handler: Any) -> Any:
        # The JSON Schema admits the string shorthand the validator accepts.
        return {"anyOf": [{"type": "string", "description": "Shorthand: the target path, no join path."},
                          handler(core_schema)]}


class Hierarchy(NamedElement):
    """Ordered drill path: country > region > city (levels), or a recursive
    parent-child hierarchy (an employee's manager; an account's parent
    account) given by ``child`` and ``parent`` keys. ``ragged``: branches have
    different depths (a city with no region)."""

    kind: Literal["hierarchy"] = "hierarchy"

    levels: tuple[MemberPath, ...] = ()
    child: Ref | None = link("SemanticField", default=None, description="Parent-child: the member's own key.")
    parent: Ref | None = link("SemanticField", default=None, description="Parent-child: the key of its parent row.")
    ragged: bool = False

    @model_validator(mode="after")
    def _shape(self) -> "Hierarchy":
        if (self.child is None) != (self.parent is None):
            raise ValueError("a parent-child hierarchy names both child and parent")
        if not self.levels and self.child is None:
            raise ValueError("a hierarchy has levels or a parent-child pair")
        return self


class SemanticModel(NamedElement, Stewarded, Versioned):
    """Business view of one dataset."""

    kind: Literal["semantic_model"] = "semantic_model"

    cam_roles: ClassVar[frozenset[str]] = frozenset({"Securable", "GlossaryTarget", "DisambiguationTarget",
                                                     "KnowledgeSubject", "LineageNode", "DerivationSource"})

    source: SourceBinding
    primary_entity: Ref | None = link("Entity", default=None)
    fields: tuple[SemanticFieldUnion, ...] = Field(default=(), description="Entities, dimensions, time dimensions and facts.")
    measures: tuple[Measure, ...] = ()
    segments: tuple[Segment, ...] = ()
    hierarchies: tuple[Hierarchy, ...] = ()
    filters: tuple[Filter, ...] = Field(default=(), description="Always applied to this model's rows.")
    default_time_dimension: Ref | None = link("TimeDimension", default=None)
    title_field: Ref | None = link("SemanticField", default=None, description="Field that names one row (Palantir title).")
    implements: tuple[Ref, ...] = link("ObjectInterface", default=(), kind="aggregation", inverse="implemented_by")
    access_policies: tuple[Ref, ...] = link("AccessPolicy", default=())
    visibility: Visibility = Visibility.normal


@closed_enum
class RelationshipCardinality(str, Enum):
    many_to_one = "many_to_one"
    one_to_many = "one_to_many"
    one_to_one = "one_to_one"
    many_to_many = "many_to_many"


@closed_enum
class KeyMatch(str, Enum):
    """How one key pair matches (M2-03): each pair has its own rule, so an
    SCD2 join is equality on the key plus a range on validity."""

    equality = "equality"   # from_key = to_key
    asof = "asof"           # nearest to_key before/after from_key
    range = "range"         # to_key <= from_key < range_end


class KeyPair(ValueObject):
    kind: Literal["key_pair"] = "key_pair"
    from_key: Expression
    to_key: Expression
    match: KeyMatch = KeyMatch.equality
    asof_direction: Literal["backward", "forward", "nearest"] | None = None
    range_end: Expression | None = Field(default=None, description="For range: end of the to-side range (valid_to).")
    range_bounds: Literal["[)", "[]", "()", "(]"] | None = None
    null_safe: bool = Field(default=False, description="NULL keys match each other (IS NOT DISTINCT FROM).")

    @model_validator(mode="after")
    def _match(self) -> "KeyPair":
        if (self.asof_direction is not None) and self.match != KeyMatch.asof:
            raise ValueError("asof_direction is only for asof keys")
        if (self.range_end is not None or self.range_bounds is not None) and self.match != KeyMatch.range:
            raise ValueError("range_end and range_bounds are only for range keys")
        if self.match == KeyMatch.range and self.range_end is None:
            raise ValueError("a range key needs range_end (use a null-safe open end for current rows)")
        return self


class BridgeHop(ValueObject):
    """One model on the way through a bridge: rows enter by ``enter_keys`` and
    leave by ``exit_keys`` (expressions on the previous and next model)."""

    kind: Literal["bridge_hop"] = "bridge_hop"

    model: Ref = link("SemanticModel")
    enter_keys: tuple[KeyPair, ...] = Field(min_length=1)
    exit_keys: tuple[KeyPair, ...] = Field(min_length=1)


class Bridge(ValueObject):
    """Resolves a many-to-many relationship through one or more bridge models
    (account <- account_customer -> customer). ``weight`` allocates a measure
    across the bridged rows so totals add up (M2-04)."""

    kind: Literal["bridge"] = "bridge"

    hops: tuple[BridgeHop, ...] = Field(min_length=1)
    weight: Expression | None = Field(default=None, description="Allocation factor per bridged row; weights per from-row sum to 1.")


class SemanticRelationship(NamedElement, Stewarded):
    """A declared join between two SemanticModels, defined once and used by
    many queries (Hex relation, Cube join, LookML join, Snowflake relationship,
    OSI relationship, Palantir link type).

    Each key pair carries its own match rule (equality, asof, range). The
    ``role`` names a role-playing join (ship_to, bill_to); ``from_name`` and
    ``to_name`` are navigation names in each direction."""

    kind: Literal["semantic_relationship"] = "semantic_relationship"

    cam_roles: ClassVar[frozenset[str]] = frozenset({"JoinStep"})

    from_model: Ref = link("SemanticModel", inverse="outgoing")
    to_model: Ref = link("SemanticModel", inverse="incoming")
    cardinality: RelationshipCardinality
    keys: tuple[KeyPair, ...] = ()
    condition: Expression | None = Field(default=None, description="Full join predicate when keys are not enough.")
    join_type: JoinType = JoinType.left
    role: str | None = None
    from_name: str | None = None
    to_name: str | None = None
    is_default: bool = True
    bridge: Bridge | None = None
    source_text: tuple[ExpressionText, ...] = ()
    visibility: Visibility = Visibility.normal

    @model_validator(mode="after")
    def _legal(self) -> "SemanticRelationship":
        if not self.keys and self.condition is None and self.bridge is None:
            raise ValueError("a relationship needs keys, a condition or a bridge")
        if self.bridge is not None and self.cardinality != RelationshipCardinality.many_to_many:
            raise ValueError("a bridge resolves a many_to_many relationship only")
        if self.join_type not in (JoinType.inner, JoinType.left, JoinType.right, JoinType.full):
            raise ValueError("a semantic relationship joins inner, left, right or full")
        return self


class JoinPath(NamedElement):
    """A named path through relationships, for when several paths exist."""

    kind: Literal["join_path"] = "join_path"

    cam_roles: ClassVar[frozenset[str]] = frozenset({"JoinStep"})

    steps: tuple[Ref, ...] = link("SemanticRelationship", min_length=1)


class ExposedMember(ValueObject):
    """A member shown in a view, with local overrides (Cube includes/alias,
    Hex view overrides, LookML fields). ``member`` carries the join path, so a
    view can expose ship_to.region and bill_to.region side by side."""

    kind: Literal["exposed_member"] = "exposed_member"

    member: MemberPath
    alias: str | None = None
    label: str | None = None
    description: str | None = None
    presentation: Presentation | None = None
    visibility: Visibility | None = None


class FieldGroup(ValueObject):
    kind: Literal["field_group"] = "field_group"
    name: str
    members: tuple[str, ...] = Field(default=(), description="Aliases or names of exposed members.")
    subgroups: tuple["FieldGroup", ...] = ()


class SemanticView(NamedElement, Stewarded, Versioned):
    """Facade: a curated set of members from one or more models for one
    audience or use case. ``timezone`` is the reporting zone for time
    grouping; it overrides the calendar's and is overridden by the query's."""

    kind: Literal["semantic_view"] = "semantic_view"

    cam_roles: ClassVar[frozenset[str]] = frozenset({"Securable", "GlossaryTarget", "KnowledgeSubject",
                                                     "DerivationSource"})

    base_model: Ref | None = link("SemanticModel", default=None,
                                  description="Hex view base, LookML explore base. None for Snowflake and OSI.")
    members: tuple[ExposedMember, ...] = ()
    include_all_from: tuple[Ref, ...] = link("SemanticModel", default=(), kind="aggregation")
    exclude: tuple[Ref, ...] = link("SemanticMember", default=())
    groups: tuple[FieldGroup, ...] = ()
    filters: tuple[ViewFilter, ...] = ()
    segments: tuple[Ref, ...] = link("Segment", default=(), kind="aggregation")
    join_paths: tuple[Ref, ...] = link("JoinPath", default=())
    access_policies: tuple[Ref, ...] = link("AccessPolicy", default=())
    timezone: str | None = None
    visibility: Visibility = Visibility.normal


class SemanticParameter(NamedElement):
    """A value supplied at query time (LookML parameter, Cube filter param)."""

    kind: Literal["semantic_parameter"] = "semantic_parameter"

    cam_roles: ClassVar[frozenset[str]] = frozenset({"Bindable"})

    data_type: DataType
    default: Expression | None = None
    allowed_values: tuple[DomainValue, ...] = ()
    multiple: bool = False


_UNIT_NAMES = frozenset(u.value for u in TimeUnit)


class CustomGrain(NamedElement):
    """fiscal_quarter, retail_week: a grain not in TimeUnit (M2-11).

    Either a column of the calendar's time spine holds each period's start
    (dbt custom granularity), or the grain is a fixed interval from an origin
    (``interval`` + ``origin``, Cube custom granularities)."""

    kind: Literal["custom_grain"] = "custom_grain"

    base: TimeUnit = Field(description="The standard grain it is built from.")
    column: str | None = None
    interval: GrainDuration | None = None
    origin: date | datetime | None = None
    offset: GrainDuration | None = None

    @model_validator(mode="after")
    def _shape(self) -> "CustomGrain":
        if self.name in _UNIT_NAMES:
            raise ValueError(f"custom grain {self.name!r} collides with a standard time unit")
        if (self.column is None) == (self.interval is None):
            raise ValueError("a custom grain has a spine column or an interval, exactly one")
        if self.column is not None and (self.origin or self.offset):
            raise ValueError("origin and offset apply to interval grains")
        return self


class Calendar(NamedElement):
    """Fiscal and retail calendars, custom grains and the time spine."""

    kind: Literal["calendar"] = "calendar"

    calendar_kind: Literal["gregorian", "iso", "fiscal", "retail_445", "retail_454", "retail_544"] = "gregorian"
    fiscal_year_start_month: int | None = Field(default=None, ge=1, le=12)
    week_start: Literal["monday", "sunday", "saturday"] = "monday"
    timezone: str | None = None
    spine: Ref | None = link("Relation", default=None, description="Time spine relation: one row per finest grain.")
    spine_column: str | None = None
    custom_grains: tuple[CustomGrain, ...] = ()

    @model_validator(mode="after")
    def _spine(self) -> "Calendar":
        if any(g.column for g in self.custom_grains) and self.spine is None:
            raise ValueError("column-based custom grains need the calendar's spine")
        if self.calendar_kind == "fiscal" and self.fiscal_year_start_month is None:
            raise ValueError("a fiscal calendar needs fiscal_year_start_month")
        return self


# v4 (decision 2): ``PreAggregationSpec`` is REPLACED by
# ``engineering.DerivedArtifact(artifact_kind=pre_aggregation)``, the one rollup
# definition; ``SemanticProject.pre_aggregations`` holds those. v3 files are
# migrated (versioning._v3_to_v4).


GroupTarget = Annotated[Union[SemanticRef, MetricTime], Field(discriminator="kind")]


class SemanticQuery(ValueObject):
    """A request in business terms: measures by dimensions, filtered.
    ``timezone`` is the reporting zone: query > view > calendar > UTC."""

    kind: Literal["semantic_query"] = "semantic_query"

    measures: tuple[SemanticRef, ...] = Field(default=(), description="Empty for a dimension-values query.")
    group_by: tuple[GroupTarget, ...] = Field(default=(), description="Members, with grain for time; or metric_time.")
    filters: tuple[Filter, ...] = ()
    order_by: tuple[SemanticSortKey, ...] = ()
    limit: int | None = Field(default=None, ge=0)
    view: Ref | None = link("SemanticView", default=None)
    timezone: str | None = None
    bridge_mode: Literal["allocate", "distinct", "naive"] = Field(default="allocate", description=(
        "Across a weighted M:N bridge: allocate by the weight (totals add up), count each member's full value "
        "once (distinct), or sum naively (double counts by design). M3-18."))


class Export(ValueObject):
    kind: Literal["export"] = "export"
    name: str
    export_as: Literal["table", "view", "file"] = "table"
    target_path: tuple[str, ...] = ()


class SavedQuery(NamedElement, Stewarded):
    kind: Literal["saved_query"] = "saved_query"
    cam_roles: ClassVar[frozenset[str]] = frozenset({"LineageProcess"})

    query: SemanticQuery
    exports: tuple[Export, ...] = ()
    refresh: RefreshPolicy | None = None


# --- Instance-level ontology constructs (Palantir); distinct from the
# metamodel's own roles.


class SharedProperty(NamedElement):
    """A property type defined once and reused by fields in many models (Flyweight)."""

    kind: Literal["shared_property"] = "shared_property"

    data_type: DataType | None = None


class ObjectInterface(NamedElement):
    """A user-defined interface that several SemanticModels implement."""

    kind: Literal["object_interface"] = "object_interface"

    properties: tuple[Ref, ...] = link("SharedProperty", default=(), kind="aggregation")
    extends: tuple[Ref, ...] = link("ObjectInterface", default=())


class ActionParameter(ValueObject):
    kind: Literal["action_parameter"] = "action_parameter"
    name: str
    data_type: DataType | None = None
    required: bool = True


class ActionType(NamedElement):
    """A governed write-back operation on business objects."""

    kind: Literal["action_type"] = "action_type"

    target_model: Ref | None = link("SemanticModel", default=None)
    parameters: tuple[ActionParameter, ...] = ()
    rules: tuple[str, ...] = ()
    submission_criteria: tuple[Expression, ...] = ()


class SemanticProject(NamedElement, Stewarded, Versioned):
    """Root container: a dbt project, a LookML model, a Cube deployment,
    a Snowflake semantic view, an OSI document, a Hex workspace's models."""

    kind: Literal["semantic_project"] = "semantic_project"

    models: tuple[SemanticModel, ...] = ()
    relationships: tuple[SemanticRelationship, ...] = ()
    measures: tuple[Measure, ...] = Field(default=(), description="Project-scoped measures that span models.")
    views: tuple[SemanticView, ...] = ()
    join_paths: tuple[JoinPath, ...] = ()
    parameters: tuple[SemanticParameter, ...] = ()
    calendars: tuple[Calendar, ...] = ()
    default_calendar: Ref | None = link("Calendar", default=None)
    pre_aggregations: tuple[DerivedArtifact, ...] = Field(default=(), description=(
        "The semantic engine's own rollups: DerivedArtifacts of kind pre_aggregation (decision 2)."))
    refresh_policies: tuple[SharedRefreshPolicy, ...] = Field(default=(), description="Named refresh policies (LookML datagroups).")
    saved_queries: tuple[SavedQuery, ...] = ()
    aggregate_functions: tuple[AggregateFunction, ...] = Field(default=(), description="User-defined or vendor aggregates (extension point).")
    scalar_functions: tuple[ScalarFunction, ...] = ()
    window_functions: tuple[WindowFunction, ...] = ()
    table_functions: tuple[TableFunction, ...] = ()
    shared_properties: tuple[SharedProperty, ...] = ()
    interfaces: tuple[ObjectInterface, ...] = ()
    action_types: tuple[ActionType, ...] = ()


FieldGroup.model_rebuild()


def measure_inputs(calc: Any) -> tuple[MeasureInput, ...]:
    """Every MeasureInput a calculation owns, in slot order."""
    out: list[MeasureInput] = []
    for name in type(calc).model_fields:
        v = getattr(calc, name)
        if isinstance(v, MeasureInput):
            out.append(v)
        elif isinstance(v, tuple):
            out.extend(x for x in v if isinstance(x, MeasureInput))
    return tuple(out)
