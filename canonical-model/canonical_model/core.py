"""Core building blocks shared by every module.

Design decisions in this file (full table: DECISIONS.md):
- Every object is an immutable value (frozen Pydantic model). Collections are
  tuples; mappings are ``FrozenDict``. Immutability makes sharing safe
  (Flyweight) and snapshots free (Memento). ``model_copy(update=...)`` and
  ``evolve`` re-validate, so the one edit path cannot bypass the invariants.
- Two roots. ``ValueObject`` has no identity (a data type, a Duration, an SQL
  expression node): equal content means equal objects. ``ModelElement`` may
  carry an ``id`` because something can reference it. ``NamedElement`` adds a name.
- Composition is nesting; association and aggregation are ``Ref`` strings.
  ``link()`` WITHOUT a default is REQUIRED (v3 contract rule); optional links
  say ``default=None`` or ``default=()``.
- Roles (the "interfaces" a link may target) are declared on the classes
  (``cam_roles``) and inherited, so a subclass plays its parent's roles
  (Liskov) and a new class needs no central table edit (Open/Closed).
  ``plays()`` is the one role test; it never compares one bare class name.
- Every Enum is declared ``open`` or ``closed`` (J5). An open enum has an
  ``other`` member and its owner keeps the vendor spelling in a ``*_native``
  text field; adding a member to an open enum is MINOR, to a closed one MAJOR.
- Base classes (``cam_base_class = True`` in the class body) refuse to be
  instantiated, so an object without a ``kind`` can never be written.
"""
from __future__ import annotations

from collections.abc import Iterator, Mapping
from enum import Enum
from typing import Annotated, Any, ClassVar, Generic, Literal, TypeVar, Union, get_args, get_origin

from pydantic import (
    AfterValidator, BaseModel, ConfigDict, Field, SerializerFunctionWrapHandler, field_validator, model_serializer,
    model_validator,
)
from pydantic_core import PydanticUndefined, core_schema

T_co = TypeVar("T_co", covariant=True)
K = TypeVar("K")
V = TypeVar("V")

# ---------------------------------------------------------------------------
# Enum policy (J5)


class EnumPolicy(str, Enum):
    open = "open"
    closed = "closed"


def open_enum(cls: type[Enum]) -> type[Enum]:
    """Declare an enum OPEN: vendors may have values we do not list. It must
    have an ``other`` member; the owning class keeps the native spelling in a
    ``<field>_native`` text field. Adding members is MINOR and consumers must
    keep a default branch."""
    if "other" not in cls.__members__:
        raise TypeError(f"open enum {cls.__name__} needs an 'other' member")
    cls.__cam_policy__ = EnumPolicy.open  # type: ignore[attr-defined]
    return cls


def closed_enum(cls: type[Enum]) -> type[Enum]:
    """Declare an enum CLOSED: the list is complete by definition (SQL
    operators, join types). Adding a member is MAJOR, because exhaustive
    visitors and adapters break."""
    cls.__cam_policy__ = EnumPolicy.closed  # type: ignore[attr-defined]
    return cls


def enum_policy(cls: type[Enum]) -> EnumPolicy | None:
    return cls.__dict__.get("__cam_policy__")


def _open_enum_type(annotation: Any) -> type[Enum] | None:
    """The open enum a field holds (directly or as Optional), else None."""
    cands = [annotation]
    if get_origin(annotation) is Union or type(annotation).__name__ == "UnionType":
        cands = [a for a in get_args(annotation) if a is not type(None)]
    for a in cands:
        if isinstance(a, type) and issubclass(a, Enum) and enum_policy(a) == EnumPolicy.open:
            return a
    return None


_TOLERANT: dict[type, tuple[tuple[str, type[Enum]], ...]] = {}


def open_enum_fields(cls: type) -> tuple[tuple[str, type[Enum]], ...]:
    """(field, enum) for every field of ``cls`` typed with an OPEN enum."""
    hit = _TOLERANT.get(cls)
    if hit is None:
        hit = tuple((n, e) for n, fi in cls.model_fields.items()  # type: ignore[attr-defined]
                    if (e := _open_enum_type(fi.annotation)) is not None)
        _TOLERANT[cls] = hit
    return hit


def tolerant_read(cls: type, value: Any) -> Any:
    """Tolerant reader for OPEN enums (decision 5): an unknown value of an open
    enum field is read as ``other`` and the text is kept in ``<field>_native``
    (a newer library's member, a vendor's own word), so a newer or foreign
    document still loads. Closed enums still reject unknown values."""
    if not isinstance(value, Mapping):
        return value
    fixed: dict[str, Any] | None = None
    for fname, enum in open_enum_fields(cls):
        native = f"{fname}_native"
        v = value.get(fname)
        if not isinstance(v, str) or isinstance(v, Enum) or native not in cls.model_fields:  # type: ignore[attr-defined]
            continue
        if v in enum.__members__ or v in {m.value for m in enum}:
            continue
        fixed = dict(value) if fixed is None else fixed
        fixed[fname] = "other"
        if fixed.get(native) is None:
            fixed[native] = v
    return value if fixed is None else fixed


def check_native(value: Any, native: str | None, what: str) -> None:
    """Invariant of an open-enum pair: ``native`` is set exactly when the value is ``other``."""
    is_other = getattr(value, "value", value) == "other"
    if is_other and not native:
        raise ValueError(f"{what}=other needs {what}_native (the vendor's own spelling)")
    if native and not is_other:
        raise ValueError(f"{what}_native is only allowed when {what}=other")


# ---------------------------------------------------------------------------
# Immutable mapping


class FrozenDict(Mapping[K, V]):
    """An immutable, hashable mapping. Validated from a dict and serialized
    back to a dict, so documents look the same as with ``dict`` (D2-08)."""

    __slots__ = ("_d", "_h")

    def __init__(self, data: Any = ()) -> None:
        self._d = dict(data)
        self._h: int | None = None

    def __getitem__(self, key: K) -> V:
        return self._d[key]

    def __iter__(self) -> Iterator[K]:
        return iter(self._d)

    def __len__(self) -> int:
        return len(self._d)

    def __hash__(self) -> int:
        if self._h is None:
            self._h = hash(frozenset((k, _freeze(v)) for k, v in self._d.items()))
        return self._h

    def __eq__(self, other: object) -> bool:
        if isinstance(other, Mapping):
            return dict(self._d) == dict(other)
        return NotImplemented

    def __repr__(self) -> str:
        return f"FrozenDict({self._d!r})"

    @classmethod
    def __get_pydantic_core_schema__(cls, source: Any, handler: Any) -> core_schema.CoreSchema:
        args = get_args(source)
        inner = handler.generate_schema(dict[args[0], args[1]] if args else dict)  # type: ignore[valid-type]
        return core_schema.no_info_after_validator_function(
            lambda d: d if isinstance(d, FrozenDict) else cls(d),
            inner,
            serialization=core_schema.wrap_serializer_function_ser_schema(lambda v, h: h(dict(v)), schema=inner),
        )


def _freeze(v: Any) -> Any:
    if isinstance(v, Mapping) and not isinstance(v, FrozenDict):
        return FrozenDict({k: _freeze(x) for k, x in v.items()})
    if isinstance(v, (list, tuple)):
        return tuple(_freeze(x) for x in v)
    return v


def _thaw(v: Any) -> Any:
    if isinstance(v, Mapping):
        return {k: _thaw(x) for k, x in v.items()}
    if isinstance(v, tuple):
        return [_thaw(x) for x in v]
    return v


def _no_duplicates(values: tuple[Any, ...]) -> tuple[Any, ...]:
    seen: set[Any] = set()
    for v in values:
        key = getattr(v, "ref", v)
        if key in seen:
            raise ValueError(f"duplicate value {key!r} in a set-valued field")
        seen.add(key)
    return values


StrSet = Annotated[tuple[str, ...], AfterValidator(_no_duplicates)]
"""A set of strings kept as a tuple: order is the author's, duplicates are rejected (D2-15)."""

NoDuplicates = AfterValidator(_no_duplicates)
"""Use as ``Annotated[tuple[Ref, ...], NoDuplicates]`` for set-valued link collections."""


# ---------------------------------------------------------------------------
# Vendor extensions


class Extensions(BaseModel):
    """Vendor data the canonical model does not interpret. Adapters MUST
    preserve it on round trips (OSI nonportable_extensions, dbt meta, Cube
    meta). Values are deep-frozen (lists become tuples, dicts FrozenDicts) and
    thawed when written. Migrations never rewrite inside it (D2-04)."""

    model_config = ConfigDict(frozen=True, extra="allow")

    @model_validator(mode="before")
    @classmethod
    def _deep_freeze(cls, value: Any) -> Any:
        if isinstance(value, Mapping):
            return {k: _freeze(v) for k, v in value.items()}
        return value

    @model_serializer(mode="plain")
    def _thaw_out(self) -> dict[str, Any]:
        return {k: _thaw(v) for k, v in (self.__pydantic_extra__ or {}).items()}

    def __hash__(self) -> int:
        return hash(FrozenDict(self.__pydantic_extra__ or {}))


class VendorExtension(BaseModel):
    """One vendor's extension bag. A list of these (not a dict keyed by
    vendor) keeps repeated vendor entries, which OSI allows (M2-20)."""

    model_config = ConfigDict(frozen=True, extra="forbid")
    vendor: str
    content: Extensions = Field(default_factory=Extensions)


# ---------------------------------------------------------------------------
# Roles

ROLES: dict[str, frozenset[str]] = {}
"""External role registry: role -> class names (matched against the whole MRO)
for classes that CANNOT declare ``cam_roles`` themselves (a vendor plug-in's
classes). Every CAM class declares its roles on itself (D-INT-ROLES): the
interim tables (core ``Bindable``, ``knowledge.KNOWLEDGE_ROLES``,
``engineering.ENGINEERING_ROLES``) were folded into the classes, so this is
empty in the package. ``role_registry()`` derives the full role -> classes
table for documentation and checks."""

ROLE_PREDICATES: dict[str, Any] = {
    # Groupable is a class set plus a condition: an Entity groups only when its flag says so.
    "Groupable": lambda obj: getattr(obj, "groupable", True),
}


def roles_of(cls: type) -> frozenset[str]:
    """Every role a class plays: declared on it or a base, plus registry entries."""
    names = {c.__name__ for c in cls.__mro__}
    declared: set[str] = set()
    for c in cls.__mro__:
        declared |= set(c.__dict__.get("cam_roles", ()))
    declared |= {r for r, members in ROLES.items() if names & members}
    return frozenset(declared)


def role_registry(classes: Any) -> dict[str, frozenset[str]]:
    """The one role table, DERIVED: role -> names of the given classes that
    play it (declared ``cam_roles``, inherited, or registered in ``ROLES``).
    Pass every fillable class of the package (the integration test does)."""
    out: dict[str, set[str]] = {}
    for cls in classes:
        for r in roles_of(cls):
            out.setdefault(r, set()).add(cls.__name__)
    return {r: frozenset(v) for r, v in sorted(out.items())}


def plays(obj: Any, role: str) -> bool:
    """True if ``obj`` (an instance or a class) may be the target of a link
    whose target is ``role``. A role may also name a class: then every
    subclass plays it. Role predicates (Groupable) apply to instances."""
    cls = obj if isinstance(obj, type) else type(obj)
    ok = role in {c.__name__ for c in cls.__mro__} or role in roles_of(cls)
    if ok and not isinstance(obj, type) and role in ROLE_PREDICATES:
        ok = bool(ROLE_PREDICATES[role](obj))
    return ok


# ---------------------------------------------------------------------------
# Roots


_NAMED_COLLECTIONS: dict[type, tuple[str, ...]] = {}


def _is_named_collection(annotation: Any) -> bool:
    if get_origin(annotation) is not tuple:
        return False
    args = get_args(annotation)
    if not args:
        return False
    stack = [args[0]]
    while stack:
        a = stack.pop()
        origin = get_origin(a)
        if origin is Annotated:
            stack.append(get_args(a)[0])
        elif origin is Union or type(a).__name__ == "UnionType":
            stack.extend(get_args(a))
        elif isinstance(a, type) and issubclass(a, NamedElement):
            return True
    return False


def _named_collections(cls: type) -> tuple[str, ...]:
    hit = _NAMED_COLLECTIONS.get(cls)
    if hit is None:
        hit = tuple(n for n, fi in cls.model_fields.items() if _is_named_collection(fi.annotation))  # type: ignore[attr-defined]
        _NAMED_COLLECTIONS[cls] = hit
    return hit


class CamBase(BaseModel):
    """Shared configuration and behaviour of both roots. Not used directly."""

    model_config = ConfigDict(frozen=True, extra="forbid", populate_by_name=True)

    cam_roles: ClassVar[frozenset[str]] = frozenset()
    cam_base_class: ClassVar[bool] = True

    extensions: tuple[VendorExtension, ...] = Field(
        default=(), description="Vendor extension bags, preserved verbatim (D-EXT). On every element (D2-20)."
    )

    @field_validator("extensions", mode="before")
    @classmethod
    def _extensions_from_mapping(cls, value: Any) -> Any:
        """Input shorthand: ``{vendor: {...}}`` is read as a list of bags. Output is always the list."""
        if isinstance(value, Mapping):
            return [{"vendor": k, "content": v} for k, v in value.items()]
        return value

    @model_validator(mode="before")
    @classmethod
    def _not_base_class(cls, value: Any) -> Any:
        if cls.__dict__.get("cam_base_class", False):
            raise TypeError(f"{cls.__name__} is a base class; fill in one of its subclasses")
        return tolerant_read(cls, value)

    @model_validator(mode="after")
    def _unique_names_per_collection(self) -> Any:
        """Names are unique within one owner and one collection (D2-13)."""
        for fname in _named_collections(type(self)):
            seen: set[str] = set()
            for item in getattr(self, fname):
                name = getattr(item, "name", None)
                if name in seen:
                    raise ValueError(f"{type(self).__name__}.{fname}: name {name!r} is used twice")
                seen.add(name)
        return self

    @model_serializer(mode="wrap")
    def _keep_kind(self, handler: SerializerFunctionWrapHandler) -> Any:
        """Always write the ``kind`` discriminator first, even when defaults
        are excluded, so every document can be parsed back."""
        data = handler(self)
        kind = getattr(self, "kind", None)
        if isinstance(data, dict) and kind is not None:
            data = {"kind": kind, **{k: v for k, v in data.items() if k != "kind"}}
        return data

    def model_copy(self, *, update: Mapping[str, Any] | None = None, deep: bool = False) -> Any:  # type: ignore[override]
        """Copy with changes, RE-VALIDATED (D2-08): the edit path cannot break invariants."""
        if not update:
            return super().model_copy(deep=deep)
        return evolve(self, **dict(update))


class ValueObject(CamBase):
    """Root of values without identity: equal content means equal objects.
    Used for SQL nodes, data types, durations and anonymous semantic parts."""

    cam_base_class: ClassVar[bool] = True


class ModelElement(CamBase):
    """Root of objects that something may reference by ``id``."""

    cam_base_class: ClassVar[bool] = True

    id: str | None = Field(
        default=None,
        description="Stable identifier, unique in the document. Required only on objects that something else references.",
    )


class LocallyNamed:
    """Marker: named only inside one statement (a CTE). It resolves from
    inside that statement and never from outside it (D-REL)."""


def evolve(obj: Any, **changes: Any) -> Any:
    """The one supported edit: a copy with changes, validated again."""
    data = {name: getattr(obj, name) for name in type(obj).model_fields}
    data.update(changes)
    return type(obj).model_validate(data)


class Ref(BaseModel, Generic[T_co]):
    """A reference to another object (association or aggregation).

    The string is the target's ``id`` or its qualified name path, e.g.
    ``sales.orders.amount``. Resolution (``facade``) is exact: an id, or a
    path tried from the innermost enclosing scope outwards; never a suffix
    search (J4). When names collide across collections the path may name the
    collection: ``sales.measures.orders`` vs ``sales.models.orders``.

    The type parameter is documentation only: what a link may point at is the
    ``link(target)`` role, checked by ``plays()`` (D2-23). Serialized as a bare string.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")
    ref: str = Field(min_length=1)

    @model_validator(mode="before")
    @classmethod
    def _from_string(cls, value: Any) -> Any:
        return {"ref": value} if isinstance(value, str) else value

    @model_serializer
    def _to_string(self) -> str:
        return self.ref

    @classmethod
    def __get_pydantic_json_schema__(cls, core: Any, handler: Any) -> dict[str, Any]:
        return {"type": "string", "description": "Reference: id or qualified name path of the target."}


_LINK_KINDS = ("association", "aggregation")


def link(target: str, *, kind: str = "association", inverse: str | None = None, default: Any = PydanticUndefined,
         description: str | None = None, **kw: Any) -> Any:
    """Field metadata for a reference.

    v3 rule: a link with NO ``default`` is REQUIRED. Optional links write
    ``default=None`` (single) or ``default=()`` (collection). A collection with
    ``min_length`` must be required, because Pydantic does not validate
    defaults (D2-01).

    ``kind`` is ``aggregation`` when the holder groups the target as one of its
    members without owning it (a view's exposed members, a rollup's measures),
    otherwise ``association`` (D2-22). ``target`` names a role or a class; it
    goes into the JSON Schema as ``x-link`` with the inverse role name, if any.
    A link without an inverse is navigable one way only."""
    if kind not in _LINK_KINDS:
        raise ValueError(f"link kind must be one of {_LINK_KINDS}")
    if kw.get("min_length") and default is not PydanticUndefined:
        raise TypeError("a link with min_length must be required (no default)")
    meta: dict[str, str] = {"kind": kind, "target": target}
    if inverse:
        meta["inverse"] = inverse
    return Field(default, description=description, json_schema_extra={"x-link": meta}, **kw)


def link_meta(model_cls: type, field_name: str) -> dict[str, str] | None:
    info = model_cls.model_fields[field_name]  # type: ignore[attr-defined]
    extra = info.json_schema_extra if isinstance(info.json_schema_extra, dict) else {}
    meta = extra.get("x-link")
    return meta if isinstance(meta, dict) else None


def iter_links(node: Any) -> Iterator[tuple[str, dict[str, str], Ref]]:
    """Every (field, link metadata, Ref) held DIRECTLY by ``node``."""
    if not isinstance(node, BaseModel) or isinstance(node, Ref):
        return
    for fname in type(node).model_fields:
        meta = link_meta(type(node), fname)
        if not meta:
            continue
        value = getattr(node, fname)
        for v in (value if isinstance(value, tuple) else (value,)):
            if isinstance(v, Ref):
                yield fname, meta, v


def iter_children(node: Any) -> Iterator[tuple[str, BaseModel]]:
    """Direct child models of ``node`` (not Refs, not extension bags), in field order."""
    if not isinstance(node, BaseModel):
        return
    for fname in type(node).model_fields:
        if fname == "extensions":
            continue
        stack = [getattr(node, fname)]
        while stack:
            v = stack.pop()
            if isinstance(v, (Ref, Extensions)):
                continue
            if isinstance(v, BaseModel):
                yield fname, v
            elif isinstance(v, tuple):
                stack.extend(reversed(v))


# ---------------------------------------------------------------------------
# Names


class NamedElement(ModelElement):
    """Root of everything people name, search for and reference."""

    cam_base_class: ClassVar[bool] = True

    name: str = Field(min_length=1, description="Machine name, unique within its owner's collection.")
    label: str | None = Field(default=None, description="Human display name.")
    description: str | None = None
    synonyms: StrSet = ()


@open_enum
class ExpressionLanguage(str, Enum):
    sql = "sql"
    jinja_sql = "jinja_sql"          # dbt / MetricFlow templates
    liquid_sql = "liquid_sql"        # LookML ${...} and Liquid
    cube_template = "cube_template"  # Cube {CUBE}.col and ${...}
    hex_calc = "hex_calc"            # Hex expr_calc / func_calc
    other = "other"


class ExpressionText(ValueObject):
    """Source text of an expression, kept for round trips and for what the
    structured tree cannot type. One text per dialect variant (OSI).

    AI fill-in guidance: copy the vendor text verbatim; never paraphrase."""

    kind: Literal["expression_text"] = "expression_text"

    text: str
    language: ExpressionLanguage = ExpressionLanguage.sql
    language_native: str | None = None
    dialect: str | None = Field(default=None, description="Dialect name, e.g. snowflake, postgres.")

    @model_validator(mode="after")
    def _native(self) -> "ExpressionText":
        check_native(self.language, self.language_native, "language")
        return self


# ---------------------------------------------------------------------------
# Governance. The v2 mixins (Owned, Certifiable, Classified, Tagged, Governed)
# and the certification State machine were replaced at integration by the one
# composed part ``stewardship.Stewardship`` (trait ``Stewarded``, D-GOV-PART,
# D-INT-GOV). Only the shared sensitivity scale stays here.


@closed_enum
class Sensitivity(str, Enum):
    public = "public"
    internal = "internal"
    confidential = "confidential"
    restricted = "restricted"


_MIXIN_CONFIG = ConfigDict(frozen=True, extra="forbid", populate_by_name=True)


class Versioned(BaseModel):
    model_config = _MIXIN_CONFIG
    version: str | None = Field(default=None, description="Semantic version of this object's definition.")


# ---------------------------------------------------------------------------
# Time


@closed_enum
class TimeUnit(str, Enum):
    """Standard calendar units. Custom grains (fiscal, retail) are CustomGrain
    objects referenced through ``Grain``; they are not enum members."""

    nanosecond = "nanosecond"
    microsecond = "microsecond"
    millisecond = "millisecond"
    second = "second"
    minute = "minute"
    hour = "hour"
    day = "day"
    week = "week"
    month = "month"
    quarter = "quarter"
    year = "year"
    decade = "decade"
    century = "century"
    millennium = "millennium"


TIME_UNIT_ORDER: tuple[TimeUnit, ...] = tuple(TimeUnit)
"""Units from finest to coarsest. An ORDER is not a roll-up rule: use ``rolls_up_to``."""

def _unit_rolls_up_to(self: TimeUnit, coarser: "TimeUnit | str") -> bool:
    """True when every period of this unit lies inside exactly one period of
    ``coarser`` (day -> month: yes; week -> month: NO, a week can straddle two
    months; minute -> hour: yes). A unit rolls up to itself. Delegates to THE
    one lattice, ``types.rolls_up_to`` (decision 3; TYPES owns it)."""
    from .types import rolls_up_to   # types imports core: import late
    return rolls_up_to(self.value, TimeUnit(coarser).value)


TimeUnit.rolls_up_to = _unit_rolls_up_to  # type: ignore[attr-defined]


class Duration(ValueObject):
    """A length of time in a standard unit (refresh intervals, SQL intervals)."""

    kind: Literal["duration"] = "duration"

    quantity: int
    unit: TimeUnit


class Grain(BaseModel):
    """A time grain: a standard ``TimeUnit`` or a reference to a CustomGrain
    (fiscal_quarter, retail_week). Serialized as one string: a unit value, or
    the custom grain's reference. CustomGrain names may not equal a unit name,
    so the string is never ambiguous (M2-10)."""

    model_config = ConfigDict(frozen=True, extra="forbid")
    unit: TimeUnit | None = None
    custom: Ref | None = link("CustomGrain", default=None)

    @model_validator(mode="before")
    @classmethod
    def _from_string(cls, value: Any) -> Any:
        if isinstance(value, TimeUnit):
            return {"unit": value}
        if isinstance(value, str):
            return {"unit": value} if value in TimeUnit.__members__ else {"custom": value}
        return value

    @model_validator(mode="after")
    def _exactly_one(self) -> "Grain":
        if (self.unit is None) == (self.custom is None):
            raise ValueError("a grain is a standard unit or a custom grain, exactly one")
        return self

    @model_serializer
    def _to_string(self) -> str:
        return self.unit.value if self.unit is not None else self.custom.ref  # type: ignore[union-attr]

    @classmethod
    def __get_pydantic_json_schema__(cls, core: Any, handler: Any) -> dict[str, Any]:
        return {"type": "string", "description": "A TimeUnit value or a reference to a CustomGrain."}

    @property
    def is_custom(self) -> bool:
        return self.custom is not None


def grain_rolls_up(stored: "Grain | None", asked: "Grain | None", custom_base: Any = None) -> bool:
    """Can rows stored at ``stored`` grain answer a question at ``asked`` grain
    by re-aggregating exactly? Standard units use ``TimeUnit.rolls_up_to``. A
    custom grain (fiscal_quarter) answers only itself, and is answered by any
    standard unit that rolls up to its ``base`` (day rows build fiscal quarters;
    month rows do not, unless the calendar is month-aligned, which is not
    assumed). ``custom_base(ref) -> TimeUnit | None`` looks a custom grain's base
    up; without it a custom grain matches only itself. ``None`` (no time) is
    answered only by ``None``: totals over all time are a coarser grouping the
    caller decides on."""
    if stored is None or asked is None:
        return stored == asked
    if stored == asked:
        return True
    if stored.unit is not None and asked.unit is not None:
        return stored.unit.rolls_up_to(asked.unit)  # type: ignore[attr-defined]
    if stored.unit is not None and asked.custom is not None and custom_base is not None:
        base = custom_base(asked.custom)
        return base is not None and stored.unit.rolls_up_to(base)  # type: ignore[attr-defined]
    return False


class GrainDuration(ValueObject):
    """A quantity of grains: 1 fiscal_year, 52 week, 28 day (M2-10)."""

    kind: Literal["grain_duration"] = "grain_duration"

    quantity: int
    grain: Grain


# ---------------------------------------------------------------------------
# Data types moved to ``types.py`` at integration (D-INT-TYPES). ``types``
# imports ``core``, so the names are re-exported lazily for import stability.

_LAZY_FROM_TYPES = {"DataType", "TypeFamily"}


def __getattr__(name: str) -> Any:
    if name in _LAZY_FROM_TYPES:
        from . import types as _types
        return getattr(_types, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
