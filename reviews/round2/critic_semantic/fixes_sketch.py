"""Sketches of the proposed fixes, written against the v2 classes so they import and validate.
Not a patch: the owner decides. Run: python3 -I fixes_sketch.py"""
import sys; sys.path.insert(0, "/root/rounds/r2/canonical-model")
from enum import Enum
from typing import Literal
from pydantic import Field, model_validator
from canonical_model.core import ModelElement, NamedElement, Ref, TimeUnit, link
from canonical_model.functions import AggregateFunction, Additivity
from canonical_model.sql import Expression, JoinMatch
from canonical_model import semantic as S

# M2-04 / J2: exposure and pre-aggregation members carry the join path.
class MemberPath(ModelElement):
    target: Ref = link("SemanticMember", kind="aggregation", inverse="exposed_in")
    via: tuple[Ref, ...] = link("SemanticRelationship", default=(), description="Relationships walked from the view base; empty = default path.")

class ExposedMember(MemberPath):
    alias: str | None = None
    label: str | None = None
    description: str | None = None
    presentation: S.Presentation | None = None

# M2-05: match per key pair (SCD2 range, Snowflake asof per column).
class KeyPair(ModelElement):
    from_key: Expression
    to_key: Expression
    match: JoinMatch = JoinMatch.equality
    range_end: Expression | None = Field(default=None, description="match=range: end of the to-side interval.")
    range_bounds: Literal["[)", "[]", "()", "(]"] = "[)"

# M2-07 / M2-08: decomposition with argument transforms; duplicate sensitivity.
class DecompositionPart(ModelElement):
    function: Ref = link("AggregateFunction")
    argument: Literal["value", "value_squared", "one_if_not_null", "sketch"] = "value"

class AggregateFunctionV21(AggregateFunction):
    duplicate_insensitive: bool = Field(default=False, description="MIN, MAX, COUNT DISTINCT, BOOL_AND: safe under fan-out.")
    parts: tuple[DecompositionPart, ...] = ()
    combine: str | None = Field(default=None, description="Formula over part aliases p0, p1...: 'p0 / p1'.")

STDDEV_SAMP = AggregateFunctionV21(name="stddev", additivity=Additivity.non_additive,
    parts=(DecompositionPart(function=Ref(ref="sum"), argument="value_squared"),
           DecompositionPart(function=Ref(ref="sum")),
           DecompositionPart(function=Ref(ref="count"), argument="one_if_not_null")),
    combine="sqrt((p0 - p1*p1/p2) / (p2 - 1))")
AVG = AggregateFunctionV21(name="avg", additivity=Additivity.non_additive,
    parts=(DecompositionPart(function=Ref(ref="sum")), DecompositionPart(function=Ref(ref="count"), argument="one_if_not_null")),
    combine="p0 / p1")
APPROX_CD = AggregateFunctionV21(name="approx_count_distinct", additivity=Additivity.non_additive, approximate=True,
    duplicate_insensitive=True, parts=(DecompositionPart(function=Ref(ref="hll_merge"), argument="sketch"),), combine="hll_estimate(p0)")

# M2-09: visibility.
class Visibility(str, Enum):
    prominent = "prominent"   # Palantir
    normal = "normal"
    hidden = "hidden"         # listed nowhere, still queryable (OSI hidden, LookML hidden)
    internal = "internal"     # referable in definitions, not queryable (Snowflake private_access, Cube public:false, Hex internal)
    private = "private"       # not referable outside its model (Hex private)

# M2-10: grains are names validated against TimeUnit or a calendar's custom grains.
GrainName = str
class GrainDuration(ModelElement):
    quantity: int
    grain: GrainName = Field(description="TimeUnit value or a CustomGrain name: 1 fiscal_year, 52 week.")

class CustomGrain(ModelElement):
    name: str
    base: TimeUnit
    column: str | None = None
    interval: GrainDuration | None = None
    offset: GrainDuration | None = None
    origin: str | None = None
    @model_validator(mode="after")
    def _one_way(self):
        if (self.column is None) == (self.interval is None):
            raise ValueError("a custom grain is a spine column or an interval, exactly one")
        return self

# M2-06 / J6: units that vary by row; non-additivity over any field.
class NonAdditiveSpec(ModelElement):
    dimension: Ref = link("SemanticField")
    choose: Literal["first", "last"] = "last"
    within: tuple[Ref, ...] = link("Entity", default=())
    nulls: Literal["first", "last"] | None = None

class MeasureUnits(ModelElement):
    unit: str | None = None
    unit_field: Ref | None = link("SemanticField", description="Row-level unit (currency_code); summing across different values is refused.")

# M2-12: measure-level time-spine options and join path.
class MeasureOptions(ModelElement):
    fill_nulls_with: Expression | None = None
    join_to_timespine: bool = False
    join_path: Ref | None = link("JoinPath", description="Snowflake using_relationships.")

# M2-13: access.
class AccessPolicyV21(ModelElement):
    applies_to: tuple[Ref, ...] = link("Securable", default=())   # Securable role gains Entity, Dimension, TimeDimension, Fact, BaseMeasure, DerivedMeasure
    condition: Expression | None = Field(default=None, description="When the policy applies (Cube conditions).")
    allowed_members: tuple[Ref, ...] = link("SemanticMember", default=())
    denied_members: tuple[Ref, ...] = link("SemanticMember", default=())
    execute_as: Literal["owner", "caller"] | None = None
    combine: Literal["permissive", "restrictive"] = "restrictive"

# M2-17: bridge with both hops and an allocation weight.
class Bridge(ModelElement):
    model: Ref = link("SemanticModel")
    from_keys: tuple[KeyPair, ...] = Field(min_length=1)
    to_keys: tuple[KeyPair, ...] = Field(min_length=1)
    weight: Expression | None = Field(default=None, description="Allocation factor (ownership share); None = no allocation, distinct semantics.")

# M2-20: extensions as an ordered list.
class VendorExtension(ModelElement):
    vendor: str
    data: dict = Field(default_factory=dict, description="Any JSON, preserved verbatim.")

if __name__ == "__main__":
    print(STDDEV_SAMP.combine, "|", AVG.combine, "|", APPROX_CD.parts[0].function.ref)
    try:
        CustomGrain(name="fiscal_year", base=TimeUnit.year)
    except ValueError as e:
        print("custom grain rule fires:", str(e).splitlines()[-1][:60])
    print(CustomGrain(name="fiscal_year", base=TimeUnit.year, interval=GrainDuration(quantity=1, grain="year"), offset=GrainDuration(quantity=3, grain="month")).name, "ok")
    print(ExposedMember(target=Ref(ref="addresses.country"), via=(Ref(ref="bill_to"),), alias="bill_country").via[0].ref, "ok")
