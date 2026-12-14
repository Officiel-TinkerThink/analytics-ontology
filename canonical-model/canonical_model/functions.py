"""Function definitions: the catalog of what a call can call.

Decision D-FN (kept from v2): an aggregate is NOT a subclass of a scalar
function. A scalar maps one row to one value, an aggregate maps a group to one
value, a window function needs a window, a table function returns rows. Using
one where another is expected changes the grain, so each is its own class
under the base class ``Routine`` (identity + signature only).

Built-ins are data (registries of shared instances, Flyweight), not enums: a
user-defined or vendor function is just another instance. That is the
extension point (open/closed).

v3 changes (decisions F-*):
- ``decomposition`` replaces the bare ``decomposes_into`` list: each part is a
  function applied to an argument, and ``recombine`` is an Expression over the
  part aliases, with the NULL rule spelled out (AVG = SUM(x) / NULLIF(COUNT(x), 0),
  where COUNT(x) counts the same non-null rows SUM sees). STDDEV/VARIANCE/COVAR/
  CORR decompose into power sums.
- ``sketch`` links an approximate aggregate to its mergeable sketch
  (accumulate, merge, estimate), so a pre-aggregation can store the sketch.
- ``duplicate_insensitive`` (fan-out safe: MIN, MAX, BOOL_AND/OR, BIT_AND/OR,
  ANY_VALUE; any DISTINCT call) feeds the fan-out check.
- ``order_forms`` replaces ``requires_ordering`` so the ordering check knows
  which syntaxes satisfy it per function (PERCENTILE_CONT(x, 0.5) in BigQuery,
  MEDIAN(x), MODE() WITHIN GROUP).
- ``builtin`` and ``approximate`` are derived, never stored (D-DERIVED).
"""
from __future__ import annotations

from enum import Enum
from typing import Any, ClassVar, Literal

from pydantic import Field, model_validator

from .core import FrozenDict, NamedElement, Ref, StrSet, ValueObject, closed_enum, link
from .sql import (
    AliasRef, Case, CaseBranch, Comparison, ComparisonOp, Expression, FunctionCall, IsPredicate, IsTest,
    LambdaParamRef, Literal_, Logical, LogicalOp, Not, Operator, OperatorOp,
)
from .types import (
    AggregateResult, ArrayOfArgument, ArrayType, BinaryType, DataType, FixedReturn, FloatType, IntegerType,
    ReturnTypeRule, SameAsArgument, SimpleType, StringType, TypeBase, TypeFamily, coercion, family_is_a,
    resolve_return_type,
)


class ParameterSpec(ValueObject):
    """One formal parameter of a routine. ``families`` uses the TYPES family
    tree (``numeric`` accepts integer, decimal and float); ``data_type`` pins
    a specific type when the routine needs one (D-INT-TYPES)."""

    kind: Literal["parameter_spec"] = "parameter_spec"

    name: str
    families: tuple[TypeFamily, ...] = Field(default=(), description="Accepted type families (tree nodes allowed); empty means any.")
    data_type: DataType | None = Field(default=None, description="A specific required type, when a family is not enough.")
    optional: bool = False
    variadic: bool = False
    constant: bool = Field(default=False, description="Must be a constant, e.g. the fraction in PERCENTILE_CONT(0.5).")

    def accepts(self, arg: TypeBase) -> bool:
        """True when an argument of type ``arg`` fits: same or implicitly
        convertible specific type, or a family at or below an accepted one."""
        if self.data_type is not None:
            return coercion(arg, self.data_type) is not None
        return not self.families or any(family_is_a(arg.family, f) for f in self.families)


@closed_enum
class _ReturnShorthand(str, Enum):
    """Builder shorthand for the built-in registry below; converted to a
    ``types.ReturnTypeRule`` by ``_returns``. Not part of the model."""

    fixed = "fixed"
    same_as_input = "same_as_input"
    widened = "widened"
    array_of_input = "array_of_input"
    numeric_double = "numeric_double"
    sketch = "sketch"


ReturnRule = _ReturnShorthand  # internal alias kept for the registry code


class Signature(ValueObject):
    """Parameters and the result-type Strategy (``types.ReturnTypeRule``:
    fixed, same as an argument, common supertype, array of an argument, or an
    engine-dependent aggregate result). v2's ``return_rule``/``return_family``
    pair is migrated by ``versioning`` (D-INT-TYPES)."""

    kind: Literal["signature"] = "signature"
    parameters: tuple[ParameterSpec, ...] = ()
    returns: ReturnTypeRule | None = Field(default=None, description="How argument types decide the result type; None = unknown.")

    def result_type(self, args: tuple[TypeBase, ...], engine: Any = None) -> TypeBase | None:
        """Resolve the result type for argument types, optionally on an engine
        (``engines.EngineProfile``, whose aggregate table overrides the canonical defaults)."""
        if self.returns is None:
            return None
        table = engine.aggregate_result if engine is not None else None
        return resolve_return_type(self.returns, args, table)


class Routine(NamedElement):
    """Base class: anything callable by name. Contract: a name and a
    signature, nothing about grain or evaluation.

    AI fill-in guidance: give ``dialect_names`` for each tool or dialect whose
    spelling differs (``{"snowflake": "listagg"}``); leave ``implementations``
    empty for built-ins."""

    cam_base_class: ClassVar[bool] = True
    cam_roles: ClassVar[frozenset[str]] = frozenset({"Callable"})

    signature: Signature = Signature()
    deterministic: bool = True
    dialect_names: FrozenDict[str, str] = Field(
        default=FrozenDict(), description="Name of this routine per dialect or tool, e.g. {'snowflake': 'listagg'}.")
    implementations: FrozenDict[str, str] = Field(
        default=FrozenDict(), description="For user-defined routines: SQL body or reference per dialect.")


class ScalarFunction(Routine):
    """One row in, one value out: ROUND, COALESCE, DATE_TRUNC."""

    kind: Literal["scalar_function"] = "scalar_function"
    category: str | None = Field(default=None, description="string, math, date, conversion, json, ...")


@closed_enum
class Additivity(str, Enum):
    """Can partial results be combined across a dimension?

    additive: across every dimension (SUM, COUNT).
    semi_additive: across some dimensions but not one (an account balance over time).
    non_additive: across none (COUNT DISTINCT, MEDIAN, AVG stored as a value).
    """

    additive = "additive"
    semi_additive = "semi_additive"
    non_additive = "non_additive"


@closed_enum
class AggregateKind(str, Enum):
    simple = "simple"                    # SUM(x)
    ordered_set = "ordered_set"          # PERCENTILE_CONT(0.5) WITHIN GROUP (ORDER BY x)
    hypothetical_set = "hypothetical_set"  # RANK(5) WITHIN GROUP (ORDER BY x)
    collection = "collection"            # ARRAY_AGG, STRING_AGG
    statistical = "statistical"          # STDDEV, CORR, REGR_*
    approximate = "approximate"          # APPROX_COUNT_DISTINCT
    sketch = "sketch"                    # HLL_ACCUMULATE, HLL_MERGE: mergeable states


@closed_enum
class OrderForm(str, Enum):
    """A syntax that supplies the ordering an ordered aggregate needs."""

    within_group = "within_group"        # PERCENTILE_CONT(0.5) WITHIN GROUP (ORDER BY x)
    order_by = "order_by"                # ARRAY_AGG(x ORDER BY y)
    inline_argument = "inline_argument"  # PERCENTILE_CONT(x, 0.5) (BigQuery, Spark): value is an argument
    implicit = "implicit"                # MEDIAN(x), MODE(x) in DuckDB: ordering is built in


class DecompositionPart(ValueObject):
    """One stored part: ``function`` applied to ``argument``. The argument
    refers to the aggregate's own parameters with LambdaParamRef (``value``,
    ``y``, ``x``)."""

    kind: Literal["decomposition_part"] = "decomposition_part"

    alias: str
    function: Ref = link("AggregateFunction")
    argument: Expression | None = Field(default=None, description="None means the aggregate's first argument unchanged.")


class Decomposition(ValueObject):
    """How to compute an aggregate from re-aggregable parts (D-DECOMP).

    Store each part per group, re-aggregate each part with its own function's
    ``reaggregate_with``, then evaluate ``recombine`` over the part aliases
    (AliasRef). The NULL rule is part of the definition: every part counts the
    same non-null rows the original sees, and a zero count gives NULL."""

    kind: Literal["decomposition"] = "decomposition"

    parts: tuple[DecompositionPart, ...] = Field(min_length=1)
    recombine: Expression

    @model_validator(mode="after")
    def _aliases(self) -> "Decomposition":
        aliases = [p.alias for p in self.parts]
        if len(aliases) != len(set(aliases)):
            raise ValueError("decomposition part aliases must be unique")
        return self


class SketchSpec(ValueObject):
    """The mergeable sketch behind an approximate aggregate:
    accumulate rows into a sketch, merge sketches, estimate from a sketch."""

    kind: Literal["sketch_spec"] = "sketch_spec"

    accumulate: Ref = link("AggregateFunction")
    merge: Ref = link("AggregateFunction")
    estimate: Ref = link("ScalarFunction")


class AggregateFunction(Routine):
    """Canonical aggregate: the facts a planner needs to re-aggregate, use a
    pre-aggregation, or warn about wrong totals.

    Strategy + Flyweight: one shared instance per function; BaseMeasure and
    AggregateCall reference it."""

    cam_roles: ClassVar[frozenset[str]] = frozenset({"WindowCapable"})

    kind: Literal["aggregate_function"] = "aggregate_function"
    aggregate_kind: AggregateKind = AggregateKind.simple
    additivity: Additivity
    additivity_when_distinct: Additivity = Additivity.non_additive
    supports_distinct: bool = True
    supports_filter: bool = True
    order_forms: tuple[OrderForm, ...] = Field(
        default=(), description="Ordering is required, supplied by one of these forms; empty = no ordering needed.")
    order_sensitive: bool = Field(default=False, description="Result depends on input order (ARRAY_AGG, STRING_AGG).")
    duplicate_insensitive: bool = Field(
        default=False, description="Repeating input rows does not change the result (MIN, MAX): safe under join fan-out.")
    ignores_nulls: bool = True
    empty_input_result: Literal["null", "zero", "empty"] = Field(default="null", description="Result over zero rows.")
    reaggregate_with: Ref | None = link(
        "AggregateFunction", default=None, description="How to combine partial results: COUNT partials with SUM; MIN with MIN.")
    decomposition: Decomposition | None = None
    sketch: SketchSpec | None = None

    @model_validator(mode="after")
    def _shape(self) -> "AggregateFunction":
        if self.additivity == Additivity.additive and self.reaggregate_with is None:
            raise ValueError("an additive aggregate says how partials combine (reaggregate_with)")
        if self.sketch is not None and self.aggregate_kind != AggregateKind.approximate:
            raise ValueError("a sketch belongs to an approximate aggregate")
        return self

    @property
    def approximate(self) -> bool:
        return self.aggregate_kind in (AggregateKind.approximate, AggregateKind.sketch)

    @property
    def requires_ordering(self) -> bool:
        return bool(self.order_forms) and OrderForm.implicit not in self.order_forms


@closed_enum
class WindowFunctionKind(str, Enum):
    ranking = "ranking"          # ROW_NUMBER, RANK, DENSE_RANK, NTILE
    distribution = "distribution"  # PERCENT_RANK, CUME_DIST
    offset = "offset"            # LAG, LEAD
    value = "value"              # FIRST_VALUE, LAST_VALUE, NTH_VALUE
    table_calculation = "table_calculation"  # percent_of_total, running_total (BI table calcs)


class WindowFunction(Routine):
    """Only meaningful with OVER: ROW_NUMBER, RANK, LAG, NTILE, FIRST_VALUE.
    Aggregates used with OVER stay AggregateFunctions."""

    cam_roles: ClassVar[frozenset[str]] = frozenset({"WindowCapable"})

    kind: Literal["window_function"] = "window_function"
    window_kind: WindowFunctionKind = WindowFunctionKind.ranking
    requires_order: bool = True
    uses_frame: bool = Field(default=False, description="FIRST_VALUE/LAST_VALUE/NTH_VALUE read the frame; RANK does not.")
    supports_null_treatment: bool = False


class TableFunction(Routine):
    """Returns rows: UNNEST, GENERATE_SERIES, FLATTEN, explode, JSON_TABLE, UDTFs.
    Kind ``table_function`` (the definition); the use in FROM is ``table_function_ref`` (S2-10)."""

    kind: Literal["table_function"] = "table_function"
    output_columns: tuple[ParameterSpec, ...] = ()
    row_preserving_option: bool = Field(default=False, description="Has an OUTER form that keeps rows with empty input.")


# ---------------------------------------------------------------------------
# Expression helpers for decomposition recipes (module-private)

def _p(name: str = "value") -> LambdaParamRef:
    return LambdaParamRef(name=name)


def _a(alias: str) -> AliasRef:
    return AliasRef(alias=alias)


def _op(op: str, *xs: Any) -> Operator:
    return Operator(op=OperatorOp(op), operands=tuple(xs))


def _lit(v: int) -> Literal_:
    return Literal_(value=v)


def _fn(name: str, *xs: Any) -> FunctionCall:
    return FunctionCall(name=name, args=tuple(xs))


def _nullif0(x: Any) -> FunctionCall:
    return _fn("nullif", x, _lit(0))


def _both(e: Any, a: str = "y", b: str = "x") -> Case:
    """``e`` only where both arguments are non-null (pairwise NULL rule)."""
    cond = Logical(op=LogicalOp.and_, operands=(Not(operand=IsPredicate(value=_p(a), test=IsTest.null)),
                                                Not(operand=IsPredicate(value=_p(b), test=IsTest.null))))
    return Case(branches=(CaseBranch(when=cond, then=e),))


def _part(alias: str, fn: str, arg: Any = None) -> DecompositionPart:
    return DecompositionPart(alias=alias, function=Ref(ref=fn), argument=arg)


def _var(n: str, s: str, ss: str, denom: Any) -> Operator:
    # (ss - s*s/n) / denom
    return _op("div", _op("sub", _a(ss), _op("div", _op("mul", _a(s), _a(s)), _nullif0(_a(n)))), denom)


_POWER_SUMS = (_part("n", "count"), _part("s", "sum"), _part("ss", "sum", _op("mul", _p(), _p())))
_PAIR_SUMS = (
    _part("n", "count", _both(_lit(1))),
    _part("sy", "sum", _both(_p("y"))),
    _part("sx", "sum", _both(_p("x"))),
    _part("sxy", "sum", _both(_op("mul", _p("y"), _p("x")))),
)
_PAIR_SQUARES = (_part("syy", "sum", _both(_op("mul", _p("y"), _p("y")))),
                 _part("sxx", "sum", _both(_op("mul", _p("x"), _p("x")))))


def _covar(denom: Any) -> Operator:
    # (sxy - sx*sy/n) / denom
    return _op("div", _op("sub", _a("sxy"), _op("div", _op("mul", _a("sx"), _a("sy")), _nullif0(_a("n")))), denom)


_VAR_SAMP = Decomposition(parts=_POWER_SUMS, recombine=_var("n", "s", "ss", _nullif0(_op("sub", _a("n"), _lit(1)))))
_VAR_POP = Decomposition(parts=_POWER_SUMS, recombine=_var("n", "s", "ss", _nullif0(_a("n"))))
_SQRT = lambda d: Decomposition(parts=d.parts, recombine=_fn("sqrt", d.recombine))  # noqa: E731

NUM = (TypeFamily.numeric,)
A, S, N = Additivity.additive, Additivity.semi_additive, Additivity.non_additive
_V = ParameterSpec(name="value")
_VN = ParameterSpec(name="value", families=NUM)
_YX = (ParameterSpec(name="y", families=NUM), ParameterSpec(name="x", families=NUM))
_DBL = ReturnRule.numeric_double


_FIXED_BY_FAMILY: dict[TypeFamily, TypeBase] = {
    TypeFamily.integer: IntegerType(bits=64), TypeFamily.boolean: SimpleType(name="boolean"),
    TypeFamily.string: StringType(), TypeFamily.json: SimpleType(name="json"),
    TypeFamily.array: ArrayType(element=SimpleType(name="variant")),
}
_AGG_RESULT = {"avg": "avg", "var_samp": "variance", "var_pop": "variance", "stddev_samp": "stddev",
               "stddev_pop": "stddev", "median": "median", "percentile_cont": "percentile_cont"}


def _returns(name: str, ret: _ReturnShorthand, family: TypeFamily | None) -> Any:
    """Registry shorthand -> ``types.ReturnTypeRule``."""
    if ret == _ReturnShorthand.same_as_input:
        return SameAsArgument()
    if ret == _ReturnShorthand.array_of_input:
        return ArrayOfArgument()
    if ret == _ReturnShorthand.widened:
        return AggregateResult(function="sum")
    if ret == _ReturnShorthand.sketch:
        return FixedReturn(data_type=BinaryType())
    if ret == _ReturnShorthand.numeric_double:
        fn = _AGG_RESULT.get(name)
        return AggregateResult(function=fn) if fn else FixedReturn(data_type=FloatType(bits=64))
    return FixedReturn(data_type=_FIXED_BY_FAMILY[family]) if family is not None else None


def _agg(name: str, additivity: Additivity, *, params: tuple[ParameterSpec, ...] = (_V,),
         ret: _ReturnShorthand = _ReturnShorthand.fixed, family: TypeFamily | None = None, **kw: Any) -> AggregateFunction:
    names = kw.pop("names", {})
    return AggregateFunction(name=name, additivity=additivity, dialect_names=FrozenDict(names),
                             signature=Signature(parameters=params, returns=_returns(name, ret, family)), **kw)


def _self(name: str) -> Ref:
    return Ref(ref=name)


BUILTIN_AGGREGATES: FrozenDict[str, AggregateFunction] = FrozenDict({f.name: f for f in [
    # --- simple, re-aggregable
    _agg("count", A, params=(ParameterSpec(name="value", optional=True),), family=TypeFamily.integer,
         reaggregate_with=_self("sum"), empty_input_result="zero",
         names={"hex": "count", "metricflow": "count", "cube": "count", "lookml": "count", "osi": "COUNT"}),
    _agg("count_if", A, params=(ParameterSpec(name="condition", families=(TypeFamily.boolean,)),),
         family=TypeFamily.integer, reaggregate_with=_self("sum"), empty_input_result="zero", supports_distinct=False,
         names={"bigquery": "countif", "clickhouse": "countIf", "metricflow": "sum_boolean"},
         description="Rows where the condition is true; MetricFlow sum_boolean (SUM of a boolean cast to 1/0)."),
    # COUNT(DISTINCT x) as a named aggregate: the EXACT distinct count every vendor spells count_distinct
    # (Hex, MetricFlow, Cube, LookML). Never the HLL estimate (M3-02): not re-aggregable, fan-out safe.
    _agg("count_distinct", N, params=(_V,), family=TypeFamily.integer, duplicate_insensitive=True,
         supports_distinct=False, empty_input_result="zero",
         names={"hex": "count_distinct", "metricflow": "count_distinct", "cube": "count_distinct",
                "cube_js": "countDistinct", "lookml": "count_distinct", "osi": "COUNT_DISTINCT"},
         description="Exact COUNT(DISTINCT value); equal to count with distinct=true."),
    _agg("sum", A, params=(_VN,), ret=ReturnRule.widened, reaggregate_with=_self("sum"),
         names={"hex": "sum", "metricflow": "sum", "cube": "sum", "lookml": "sum"}),
    _agg("min", A, ret=ReturnRule.same_as_input, additivity_when_distinct=A, reaggregate_with=_self("min"),
         duplicate_insensitive=True, names={"hex": "min", "metricflow": "min", "cube": "min", "lookml": "min"}),
    _agg("max", A, ret=ReturnRule.same_as_input, additivity_when_distinct=A, reaggregate_with=_self("max"),
         duplicate_insensitive=True, names={"hex": "max", "metricflow": "max", "cube": "max", "lookml": "max"}),
    _agg("bool_and", A, family=TypeFamily.boolean, additivity_when_distinct=A, reaggregate_with=_self("bool_and"),
         duplicate_insensitive=True, names={"bigquery": "logical_and", "snowflake": "booland_agg"}),
    _agg("bool_or", A, family=TypeFamily.boolean, additivity_when_distinct=A, reaggregate_with=_self("bool_or"),
         duplicate_insensitive=True, names={"bigquery": "logical_or", "snowflake": "boolor_agg"}),
    _agg("bit_and", A, family=TypeFamily.integer, additivity_when_distinct=A, reaggregate_with=_self("bit_and"),
         duplicate_insensitive=True, names={"snowflake": "bitand_agg"}),
    _agg("bit_or", A, family=TypeFamily.integer, additivity_when_distinct=A, reaggregate_with=_self("bit_or"),
         duplicate_insensitive=True, names={"snowflake": "bitor_agg"}),
    _agg("bit_xor", A, family=TypeFamily.integer, reaggregate_with=_self("bit_xor"), names={"snowflake": "bitxor_agg"}),
    _agg("any_value", N, ret=ReturnRule.same_as_input, duplicate_insensitive=True, names={"clickhouse": "any"}),
    # --- decomposable
    _agg("avg", N, params=(_VN,), ret=_DBL,
         decomposition=Decomposition(parts=(_part("s", "sum"), _part("n", "count")),
                                     recombine=_op("div", _a("s"), _nullif0(_a("n")))),
         names={"hex": "avg", "metricflow": "average", "cube": "avg", "lookml": "average", "tableau": "AVG"}),
    _agg("var_samp", N, params=(_VN,), ret=_DBL, aggregate_kind=AggregateKind.statistical, decomposition=_VAR_SAMP,
         names={"generic": "variance", "hex": "variance"}),
    _agg("var_pop", N, params=(_VN,), ret=_DBL, aggregate_kind=AggregateKind.statistical, decomposition=_VAR_POP,
         names={"hex": "variance_pop"}),
    _agg("stddev_samp", N, params=(_VN,), ret=_DBL, aggregate_kind=AggregateKind.statistical,
         decomposition=_SQRT(_VAR_SAMP), names={"generic": "stddev", "hex": "stddev"}),
    _agg("stddev_pop", N, params=(_VN,), ret=_DBL, aggregate_kind=AggregateKind.statistical,
         decomposition=_SQRT(_VAR_POP), names={"hex": "stddev_pop"}),
    _agg("covar_samp", N, params=_YX, ret=_DBL, aggregate_kind=AggregateKind.statistical,
         decomposition=Decomposition(parts=_PAIR_SUMS, recombine=_covar(_nullif0(_op("sub", _a("n"), _lit(1)))))),
    _agg("covar_pop", N, params=_YX, ret=_DBL, aggregate_kind=AggregateKind.statistical,
         decomposition=Decomposition(parts=_PAIR_SUMS, recombine=_covar(_nullif0(_a("n"))))),
    _agg("corr", N, params=_YX, ret=_DBL, aggregate_kind=AggregateKind.statistical,
         decomposition=Decomposition(parts=_PAIR_SUMS + _PAIR_SQUARES, recombine=_op(
             "div", _covar(_nullif0(_a("n"))),
             _nullif0(_fn("sqrt", _op("mul", _var("n", "sx", "sxx", _nullif0(_a("n"))),
                                      _var("n", "sy", "syy", _nullif0(_a("n"))))))))),
    _agg("regr_count", A, params=_YX, family=TypeFamily.integer, reaggregate_with=_self("sum"),
         empty_input_result="zero", supports_distinct=False),
    *[_agg(n, N, params=_YX, ret=_DBL, aggregate_kind=AggregateKind.statistical, supports_distinct=False)
      for n in ("regr_slope", "regr_intercept", "regr_r2", "regr_avgx", "regr_avgy", "regr_sxx", "regr_syy", "regr_sxy")],
    _agg("kurtosis", N, params=(_VN,), ret=_DBL, aggregate_kind=AggregateKind.statistical,
         description="Decomposable into power sums up to the 4th; not stored as parts yet."),
    _agg("skewness", N, params=(_VN,), ret=_DBL, aggregate_kind=AggregateKind.statistical,
         description="Decomposable into power sums up to the 3rd; not stored as parts yet."),
    # --- ordered-set
    _agg("median", N, params=(_VN,), ret=_DBL, aggregate_kind=AggregateKind.ordered_set,
         order_forms=(OrderForm.implicit, OrderForm.within_group), names={"metricflow": "median", "lookml": "median"}),
    _agg("percentile_cont", N, params=(ParameterSpec(name="fraction", families=NUM, constant=True),), ret=_DBL,
         aggregate_kind=AggregateKind.ordered_set, supports_distinct=False,
         order_forms=(OrderForm.within_group, OrderForm.inline_argument),
         names={"metricflow": "percentile", "lookml": "percentile"}),
    _agg("percentile_disc", N, params=(ParameterSpec(name="fraction", families=NUM, constant=True),),
         ret=ReturnRule.same_as_input, aggregate_kind=AggregateKind.ordered_set, supports_distinct=False,
         order_forms=(OrderForm.within_group, OrderForm.inline_argument)),
    _agg("mode", N, ret=ReturnRule.same_as_input, aggregate_kind=AggregateKind.ordered_set,
         order_forms=(OrderForm.within_group, OrderForm.implicit)),
    _agg("rank_hypothetical", N, aggregate_kind=AggregateKind.hypothetical_set, order_forms=(OrderForm.within_group,),
         names={"postgres": "rank"}, description="RANK(x) WITHIN GROUP (ORDER BY y)"),
    # --- collection
    _agg("array_agg", N, ret=ReturnRule.array_of_input, aggregate_kind=AggregateKind.collection,
         order_sensitive=True, empty_input_result="null", names={"lookml": "list", "clickhouse": "groupArray"}),
    _agg("string_agg", N, aggregate_kind=AggregateKind.collection, order_sensitive=True, family=TypeFamily.string,
         names={"snowflake": "listagg", "oracle": "listagg", "db2": "listagg", "mysql": "group_concat",
                "sqlite": "group_concat", "duckdb": "string_agg"}),
    _agg("object_agg", N, params=(ParameterSpec(name="key"), ParameterSpec(name="value")),
         aggregate_kind=AggregateKind.collection, family=TypeFamily.json,
         names={"postgres": "json_object_agg", "duckdb": "map_agg"}),
    _agg("max_by", N, params=(ParameterSpec(name="value"), ParameterSpec(name="key")), ret=ReturnRule.same_as_input,
         names={"clickhouse": "argMax", "trino": "max_by"}),
    _agg("min_by", N, params=(ParameterSpec(name="value"), ParameterSpec(name="key")), ret=ReturnRule.same_as_input,
         names={"clickhouse": "argMin"}),
    # --- approximate and sketches
    _agg("hll_accumulate", A, ret=ReturnRule.sketch, aggregate_kind=AggregateKind.sketch,
         reaggregate_with=_self("hll_merge"), names={"bigquery": "hll_count.init", "snowflake": "hll_accumulate"}),
    _agg("hll_merge", A, ret=ReturnRule.sketch, aggregate_kind=AggregateKind.sketch, reaggregate_with=_self("hll_merge"),
         names={"bigquery": "hll_count.merge_partial", "snowflake": "hll_combine"},
         description="Mergeable sketch: additive in sketch form, unlike COUNT DISTINCT."),
    _agg("approx_count_distinct", N, aggregate_kind=AggregateKind.approximate, family=TypeFamily.integer,
         additivity_when_distinct=N, duplicate_insensitive=True,
         sketch=SketchSpec(accumulate=_self("hll_accumulate"), merge=_self("hll_merge"), estimate=_self("hll_estimate")),
         names={"cube": "count_distinct_approx", "cube_js": "countDistinctApprox", "bigquery": "approx_count_distinct",
                "clickhouse": "uniq"}),
    _agg("tdigest_accumulate", A, ret=ReturnRule.sketch, aggregate_kind=AggregateKind.sketch,
         reaggregate_with=_self("tdigest_merge")),
    _agg("tdigest_merge", A, ret=ReturnRule.sketch, aggregate_kind=AggregateKind.sketch,
         reaggregate_with=_self("tdigest_merge")),
    _agg("approx_percentile", N, params=(_VN, ParameterSpec(name="fraction", families=NUM, constant=True)), ret=_DBL,
         aggregate_kind=AggregateKind.approximate,
         sketch=SketchSpec(accumulate=_self("tdigest_accumulate"), merge=_self("tdigest_merge"),
                           estimate=_self("tdigest_estimate")),
         names={"snowflake": "approx_percentile", "bigquery": "approx_quantiles", "clickhouse": "quantileTDigest"}),
    _agg("approx_top_k", N, params=(_V, ParameterSpec(name="k", families=(TypeFamily.integer,), constant=True)),
         aggregate_kind=AggregateKind.approximate, family=TypeFamily.array, names={"clickhouse": "topK"}),
]})

BUILTIN_SCALARS: FrozenDict[str, ScalarFunction] = FrozenDict({f.name: f for f in [
    ScalarFunction(name="hll_estimate", category="sketch", dialect_names=FrozenDict(
        {"bigquery": "hll_count.extract", "snowflake": "hll_estimate"})),
    ScalarFunction(name="tdigest_estimate", category="sketch"),
    ScalarFunction(name="nullif", category="conditional"),
    ScalarFunction(name="sqrt", category="math"),
    ScalarFunction(name="coalesce", category="conditional"),
    ScalarFunction(name="date_trunc", category="date"),
]})


def _win(name: str, wk: WindowFunctionKind, **kw: Any) -> WindowFunction:
    names = kw.pop("names", {})
    return WindowFunction(name=name, window_kind=wk, dialect_names=FrozenDict(names), **kw)


_R, _D, _O, _VAL, _T = (WindowFunctionKind.ranking, WindowFunctionKind.distribution, WindowFunctionKind.offset,
                        WindowFunctionKind.value, WindowFunctionKind.table_calculation)

BUILTIN_WINDOW_FUNCTIONS: FrozenDict[str, WindowFunction] = FrozenDict({f.name: f for f in [
    _win("row_number", _R, requires_order=False),
    _win("rank", _R), _win("dense_rank", _R), _win("ntile", _R),
    _win("percent_rank", _D), _win("cume_dist", _D),
    _win("lag", _O, supports_null_treatment=True), _win("lead", _O, supports_null_treatment=True),
    _win("first_value", _VAL, uses_frame=True, supports_null_treatment=True, requires_order=False),
    _win("last_value", _VAL, uses_frame=True, supports_null_treatment=True, requires_order=False),
    _win("nth_value", _VAL, uses_frame=True, supports_null_treatment=True, requires_order=False),
    _win("conditional_change_event", _R, names={"snowflake": "conditional_change_event"}),
    _win("percent_of_total", _T, requires_order=False,
         description="value / SUM(value) OVER (partition): a BI table calculation (Tableau PERCENT_OF_TOTAL)."),
    _win("running_total", _T, uses_frame=True, names={"tableau": "RUNNING_SUM"},
         description="SUM(value) OVER (ORDER BY ... ROWS UNBOUNDED PRECEDING)."),
    _win("percent_of_previous", _T, names={"tableau": "percent difference"},
         description="value / LAG(value) OVER (ORDER BY ...) - 1."),
]})

BUILTIN_TABLE_FUNCTIONS: FrozenDict[str, TableFunction] = FrozenDict({f.name: f for f in [
    TableFunction(name="unnest", row_preserving_option=True),
    TableFunction(name="generate_series"),
    TableFunction(name="flatten", row_preserving_option=True, dialect_names=FrozenDict({"snowflake": "flatten"})),
    TableFunction(name="explode", row_preserving_option=True),
    TableFunction(name="posexplode", row_preserving_option=True),
    TableFunction(name="inline", row_preserving_option=True),
    TableFunction(name="json_table"),
    TableFunction(name="json_each"),
    TableFunction(name="range"),
    TableFunction(name="split_to_table"),
    TableFunction(name="read_parquet"),
    TableFunction(name="read_csv"),
]})

BUILTINS: FrozenDict[str, Routine] = FrozenDict({
    **BUILTIN_SCALARS, **BUILTIN_TABLE_FUNCTIONS, **BUILTIN_WINDOW_FUNCTIONS, **BUILTIN_AGGREGATES})
"""Every built-in routine by canonical name. Aggregates win a name clash
(``rank`` is both a window function and, in WITHIN GROUP form, an aggregate
whose canonical name is ``rank_hypothetical``)."""

_ALL_REGISTRIES = (BUILTIN_AGGREGATES, BUILTIN_WINDOW_FUNCTIONS, BUILTIN_TABLE_FUNCTIONS, BUILTIN_SCALARS)


def is_builtin(fn: Routine) -> bool:
    """Derived: a routine is built in when it is the registry's own instance."""
    return any(reg.get(fn.name) is fn for reg in _ALL_REGISTRIES)


def lookup(registry: FrozenDict[str, Routine], name: str, dialect: str | None = None,
           extra: tuple[Routine, ...] = ()) -> Routine | None:
    """Find a routine by canonical name or by a dialect spelling
    (``listagg`` -> string_agg). ``extra`` holds user-defined routines, which
    are searched first (a user aggregate shadows nothing silently: its exact
    name must match)."""
    key = name.lower()
    for fn in extra:
        if fn.name.lower() == key:
            return fn
    if key in registry:
        return registry[key]
    for fn in registry.values():
        names = fn.dialect_names
        if dialect is not None and names.get(dialect, "").lower() == key:
            return fn
    # Any-dialect spelling: only when exactly ONE routine uses it (exact resolution, decision 4):
    # an ambiguous vendor spelling is a miss, never a guess.
    hits = [fn for fn in registry.values() if key in {v.lower() for v in fn.dialect_names.values()}]
    return hits[0] if len(hits) == 1 else None


@closed_enum
class SemiAdditiveChoice(str, Enum):
    """THE one description of how a semi-additive value is aggregated over the
    dimension it must not be summed across (usually the snapshot date), used by
    ``semantic.NonAdditiveSpec.choose`` and ``dimensional.FactMeasure.over_time``
    (decision 3). first/last: the value at the start/end of each period (closing
    balance). min/max: the lowest/highest level in the period. average: the mean
    level over the period's snapshots (average inventory). Across every OTHER
    dimension the value is summed as usual."""

    first = "first"
    last = "last"
    min = "min"
    max = "max"
    average = "average"


SEMI_ADDITIVE_REAGGREGATE = {SemiAdditiveChoice.first: "first", SemiAdditiveChoice.last: "last",
                             SemiAdditiveChoice.min: "min", SemiAdditiveChoice.max: "max",
                             SemiAdditiveChoice.average: "avg"}
"""Aggregate applied over the non-additive dimension, per choice (planner recipes)."""


def call_additivity(fn: AggregateFunction, distinct: bool) -> Additivity:
    """Additivity of one call: COUNT is additive, COUNT(DISTINCT) is not."""
    return fn.additivity_when_distinct if distinct else fn.additivity


def fanout_safe(fn: AggregateFunction, distinct: bool) -> bool:
    """True when duplicated input rows (from a one-to-many join) cannot change
    the result: MIN, MAX, BOOL_AND/OR, BIT_AND/OR, and any DISTINCT call."""
    return distinct or fn.duplicate_insensitive
