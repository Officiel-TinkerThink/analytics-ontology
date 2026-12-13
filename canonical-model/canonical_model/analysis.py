"""Derived facts, normal forms and validation rules for SQL trees.

Facts that can be computed from the tree are computed here, never stored, so
they cannot drift from the tree (D-DERIVED). The traversal is an Iterator
(``walk``) and a Visitor (``Visitor``, dispatch on ``kind``).

J1: the tree is faithful to what was written; ``normalize`` computes the one
normal form used for comparison (``a <> b`` and ``NOT a = b`` normalise to the
same tree). Variance: a ``Visitor[R]`` consumes nodes (contravariant in the
node) and produces R (covariant).
"""
from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from typing import Any, Callable, Generic, Iterator, TypeVar

from pydantic import BaseModel

from . import sql as S
from .core import FrozenDict, iter_children
from .types import TypeBase, literal_type
from .functions import BUILTIN_AGGREGATES, Additivity, AggregateFunction, OrderForm, call_additivity, lookup

R_co = TypeVar("R_co", covariant=True)

_QUERY_NODES = (S.QueryBlock, S.SetOperation, S.ValuesQuery, S.ParenthesizedQuery)
_SUBQUERY_HOLDERS = (S.SubqueryExpression, S.Exists) + _QUERY_NODES


# ---------------------------------------------------------------------------
# Iterator and Visitor


def children(node: Any) -> Iterator[tuple[str, Any]]:
    """Direct child nodes (value objects and elements) with the field holding them."""
    yield from iter_children(node)


def walk(node: Any, *, into_subqueries: bool = True) -> Iterator[Any]:
    """Pre-order traversal of every node under ``node`` (inclusive)."""
    stack = [node]
    while stack:
        current = stack.pop()
        yield current
        kids = [c for _, c in children(current)]
        if not into_subqueries:
            kids = [c for c in kids if not isinstance(c, _QUERY_NODES)]
        stack.extend(reversed(kids))


class Visitor(Generic[R_co]):
    """Double dispatch on ``kind``. Subclasses define visit_<kind> methods;
    ``generic_visit`` handles the rest. Kinds are globally unique (S2-10), so
    visit_table_function_ref never receives a TableFunction definition."""

    def visit(self, node: Any) -> R_co:
        key = getattr(node, "kind", None) or type(node).__name__.lower()
        method: Callable[[Any], R_co] = getattr(self, f"visit_{key}", self.generic_visit)
        return method(node)

    def generic_visit(self, node: Any) -> R_co:  # pragma: no cover - overridden
        raise NotImplementedError(type(node).__name__)


# ---------------------------------------------------------------------------
# Normal form (J1)

_NEGATED = {S.ComparisonOp.eq: S.ComparisonOp.neq, S.ComparisonOp.neq: S.ComparisonOp.eq,
            S.ComparisonOp.lt: S.ComparisonOp.gte, S.ComparisonOp.gte: S.ComparisonOp.lt,
            S.ComparisonOp.gt: S.ComparisonOp.lte, S.ComparisonOp.lte: S.ComparisonOp.gt}
_FLIPPED = {S.ComparisonOp.lt: S.ComparisonOp.gt, S.ComparisonOp.gt: S.ComparisonOp.lt,
            S.ComparisonOp.lte: S.ComparisonOp.gte, S.ComparisonOp.gte: S.ComparisonOp.lte}


_UPPER_FOLDING = frozenset({"snowflake", "oracle", "db2", "exasol"})
_CASE_SENSITIVE = frozenset({"clickhouse"})


def ident_key(name: str, quoted: bool = False, dialect: str | None = None) -> str:
    """The key an engine compares an identifier by (the cheap part of binding,
    contract decision 9): a quoted name as written; an unquoted name folded to
    upper case (Snowflake, Oracle, Db2) or lower case (PostgreSQL and the rest);
    ClickHouse never folds. Per-object rules (MySQL table names on disk, BigQuery
    dataset names) need the full binder and are not applied."""
    if quoted or (dialect or "").lower() in _CASE_SENSITIVE:
        return name
    return name.upper() if (dialect or "").lower() in _UPPER_FOLDING else name.lower()


def _part_keys(parts: tuple[str, ...], quoted: tuple[bool, ...], dialect: str | None) -> tuple[str, ...]:
    flags = quoted or (False,) * len(parts)
    return tuple(ident_key(p, q, dialect) for p, q in zip(parts, flags))


def column_key(ref: S.ColumnRef, dialect: str | None = None) -> tuple[tuple[str, ...], str]:
    """(qualifier keys, column key) of a column reference, folded per dialect."""
    keys = _part_keys(ref.qualifier + (ref.column,), ref.quoted, dialect)
    return keys[:-1], keys[-1]


def normalize(node: Any, dialect: str | None = None) -> Any:
    """The normal form used to compare expressions (computed, never stored, J1):
    NOT NOT x -> x; NOT (a op b) -> a op' b for unquantified comparisons;
    nested AND/OR are flattened and their operands sorted; comparison operands are put in a canonical
    order (b > a -> a < b); a one-item IN list is an equality and IN items are sorted;
    x BETWEEN a AND b (not SYMMETRIC) is x >= a AND x <= b; unquoted identifiers are
    folded as ``dialect`` folds them (``ident_key``); exact numbers compare by value
    (1.0 and 1.00)."""
    if not isinstance(node, BaseModel):
        return node
    data: dict[str, Any] = {}
    for name in type(node).model_fields:
        v = getattr(node, name)
        if isinstance(v, BaseModel):
            v = normalize(v, dialect)
        elif isinstance(v, tuple):
            v = tuple(normalize(x, dialect) if isinstance(x, BaseModel) else
                      (tuple(normalize(y, dialect) for y in x) if isinstance(x, tuple) else x) for x in v)
        data[name] = v
    node = type(node).model_construct(**data)
    if isinstance(node, S.ColumnRef):
        q, c = column_key(node, dialect)
        return S.ColumnRef.model_construct(qualifier=q, column=c, quoted=(), outer_join_marker=node.outer_join_marker,
                                           resolved=node.resolved, extensions=())
    if isinstance(node, S.Literal_) and node.numeric == S.NumericKind.exact and isinstance(node.value, str):
        try:
            text = format(Decimal(node.value).normalize(), "f")
        except InvalidOperation:
            text = node.value
        return S.Literal_.model_construct(value=text, numeric=node.numeric, data_type=node.data_type, extensions=())
    if isinstance(node, S.Between) and not node.symmetric:
        return normalize(S.Logical(op=S.LogicalOp.and_, operands=(
            S.Comparison(op=S.ComparisonOp.gte, left=node.value, right=node.low),
            S.Comparison(op=S.ComparisonOp.lte, left=node.value, right=node.high))), dialect)
    if isinstance(node, S.InList) and node.subquery is None and len(node.items) > 1:
        ordered = tuple(sorted(node.items, key=_key))
        if ordered != node.items:
            node = S.InList.model_construct(value=node.value, items=ordered, subquery=None, extensions=())
    if isinstance(node, S.Not):
        inner = node.operand
        if isinstance(inner, S.Not):
            return inner.operand
        if isinstance(inner, S.Comparison) and inner.quantifier is None:
            return normalize(S.Comparison(op=_NEGATED[inner.op], left=inner.left, right=inner.right), dialect)
    if isinstance(node, S.Logical):
        flat: list[Any] = []
        for o in node.operands:
            flat.extend(o.operands if isinstance(o, S.Logical) and o.op == node.op else [o])
        ordered = tuple(sorted(flat, key=_key))      # AND / OR / XOR are commutative
        if ordered != node.operands:
            return S.Logical.model_construct(op=node.op, operands=ordered, extensions=())
    if isinstance(node, S.Comparison) and node.quantifier is None and _key(node.right) < _key(node.left):
        return S.Comparison.model_construct(op=_FLIPPED.get(node.op, node.op), left=node.right, right=node.left,
                                            quantifier=None, extensions=())
    if isinstance(node, S.InList) and node.subquery is None and len(node.items) == 1:
        return normalize(S.Comparison(op=S.ComparisonOp.eq, left=node.value, right=node.items[0]), dialect)
    return node


def _key(e: Any) -> str:
    return e.model_dump_json() if isinstance(e, BaseModel) else repr(e)


def equivalent(a: Any, b: Any, dialect: str | None = None) -> bool:
    """True when two expressions have the same normal form (identifiers folded per ``dialect``)."""
    return _key(normalize(a, dialect)) == _key(normalize(b, dialect))


# ---------------------------------------------------------------------------
# Aggregates and windows


def _local_nodes(node: Any) -> Iterator[Any]:
    """Nodes of one expression without descending into any subquery, whatever
    node is the root (S2-01: an IN subquery at the root of WHERE)."""
    stack = [node]
    while stack:
        current = stack.pop()
        yield current
        if isinstance(current, _SUBQUERY_HOLDERS):
            continue
        stack.extend(c for f, c in children(current) if not (isinstance(current, S.InList) and f == "subquery"))


def _registry(functions: Mapping[str, AggregateFunction] | None) -> FrozenDict:
    return FrozenDict({**BUILTIN_AGGREGATES, **(dict(functions) if functions else {})})


def _is_aggregate_call(n: Any, functions: Mapping[str, AggregateFunction] | None) -> bool:
    if isinstance(n, S.AggregateCall):
        return True
    return isinstance(n, S.FunctionCall) and bool(functions) and n.name.lower() in {k.lower() for k in functions or {}}


def contains_aggregate(expr: Any, functions: Mapping[str, AggregateFunction] | None = None) -> bool:
    """True if an aggregate applies at this level: not as a window call's own
    function, not inside a subquery. A user aggregate written as a plain call
    counts when ``functions`` names it."""
    stack = [expr]
    while stack:
        n = stack.pop()
        if isinstance(n, _SUBQUERY_HOLDERS):
            continue
        if isinstance(n, S.WindowCall):
            stack.extend(n.function.args)
            stack.extend(n.window.partition_by)
            stack.extend(k.value for k in n.window.order_by)
            if isinstance(n.function, S.AggregateCall) and n.function.filter is not None:
                stack.append(n.function.filter)
            continue
        if _is_aggregate_call(n, functions):
            return True
        stack.extend(c for f, c in children(n) if not (isinstance(n, S.InList) and f == "subquery"))
    return False


def contains_window(expr: Any) -> bool:
    return any(isinstance(n, S.WindowCall) for n in _local_nodes(expr))


def grouping_values(gb: S.GroupBy | None) -> list[Any]:
    """Every expression named in GROUP BY, including inside ROLLUP/CUBE/sets."""
    out: list[Any] = []
    if gb is None:
        return out
    stack = list(gb.elements)
    while stack:
        e = stack.pop(0)
        if isinstance(e, S.GroupingExpr):
            out.append(e.value)
        elif isinstance(e, S.ExpressionSet):
            out.extend(e.values)
        elif isinstance(e, (S.Rollup, S.Cube, S.GroupingSets)):
            stack.extend(e.elements)
    return out


def is_aggregating(block: S.QueryBlock, functions: Mapping[str, AggregateFunction] | None = None) -> bool:
    """A block aggregates if it has GROUP BY, HAVING, or an aggregate (outside
    windows) in SELECT, QUALIFY, ORDER BY or a WINDOW clause (S2-19)."""
    if block.group_by is not None or block.having is not None:
        return True
    exprs = [i.value for i in block.select if isinstance(i, S.ExpressionItem)]
    exprs += [k.value for k in block.order_by]
    if block.qualify is not None:
        exprs.append(block.qualify)
    for w in block.windows:
        exprs += list(w.partition_by) + [k.value for k in w.order_by]
    return any(contains_aggregate(e, functions) for e in exprs)


_VOLATILE = frozenset({"random", "rand", "uuid", "gen_random_uuid", "newid", "now", "current_timestamp", "sysdate",
                       "getdate", "uuid_string"})


def _grouping_targets(block: S.QueryBlock, dialect: str | None) -> list[Any]:
    """The GROUP BY values, with ordinals and select-list aliases resolved to
    the items they name (S3-15)."""
    out: list[Any] = []
    aliases = {ident_key(i.alias, False, dialect): i for i in block.select
               if isinstance(i, S.ExpressionItem) and i.alias}
    for g in grouping_values(block.group_by):
        target = g
        if isinstance(g, S.OrdinalRef) and 1 <= g.position <= len(block.select):
            it = block.select[g.position - 1]
            target = it.value if isinstance(it, S.ExpressionItem) else g
        elif isinstance(g, S.AliasRef) and ident_key(g.alias, False, dialect) in aliases:
            target = aliases[ident_key(g.alias, False, dialect)].value
        elif isinstance(g, S.ColumnRef) and not g.qualifier:
            # GROUP BY u where u is a select alias (and, in most engines, no input column u wins)
            hit = aliases.get(column_key(g, dialect)[1])
            if hit is not None:
                out.append(hit.value)
        out.append(target)
    return out


def _grouping_keys(block: S.QueryBlock, dialect: str | None) -> set[str]:
    return {_key(normalize(t, dialect)) for t in _grouping_targets(block, dialect)}


def _column_grouped(ref: S.ColumnRef, block: S.QueryBlock, dialect: str | None) -> bool:
    """True when a grouping key is this column: same name, and same qualifier
    unless one side is unqualified (t.a grouped as a, or a grouped as t.a)."""
    q, c = column_key(ref, dialect)
    for t in _grouping_targets(block, dialect):
        if isinstance(t, S.ColumnRef):
            tq, tc = column_key(t, dialect)
            if tc == c and (not q or not tq or tq[-len(q):] == q or q[-len(tq):] == tq):
                return True
    return False


def ungrouped_columns(expr: Any, block: S.QueryBlock, dialect: str | None = None,
                      functions: Mapping[str, AggregateFunction] | None = None) -> list[S.ColumnRef]:
    """Columns that an aggregating block reads outside any aggregate and
    outside every grouping key (Q08, S3-15). GROUP BY ALL groups by every
    such expression, so nothing is ungrouped there. Subqueries are their own scope."""
    if not is_aggregating(block, functions) or (block.group_by is not None and block.group_by.all):
        return []
    keys = _grouping_keys(block, dialect)
    out: list[S.ColumnRef] = []
    stack = [expr]
    while stack:
        n = stack.pop()
        if isinstance(n, _SUBQUERY_HOLDERS) or _key(normalize(n, dialect)) in keys:
            continue
        if isinstance(n, S.WindowCall):
            stack.extend(n.function.args)
            stack.extend(n.window.partition_by)
            stack.extend(k.value for k in n.window.order_by)
            continue
        if _is_aggregate_call(n, functions):
            continue
        if isinstance(n, S.ColumnRef):
            if not _column_grouped(n, block, dialect):
                out.append(n)
            continue
        stack.extend(c for f, c in children(n) if not (isinstance(n, S.InList) and f == "subquery"))
    return out


def item_kind(item: Any, block: S.QueryBlock, *, is_measure: Callable[[Any], bool] | None = None,
              functions: Mapping[str, AggregateFunction] | None = None, dialect: str | None = None) -> str:
    """Classify a select item (S2-05): star, window, aggregate,
    post_aggregate, scalar_subquery, dimension, row_calculation, constant,
    ungrouped. Uses ``block``: in an aggregating block an item equal to a
    grouping key (also by ordinal or alias) is a dimension, and an item that
    reads a column outside every key and aggregate is ungrouped (an error
    unless the engine infers the dependency). ``is_measure`` tells a
    SemanticRef to a measure apart."""
    if isinstance(item, S.StarItem):
        return "star"
    v = item.value
    if contains_window(v):
        return "window"
    nodes = list(_local_nodes(v))
    measure_ref = is_measure is not None and any(isinstance(n, S.SemanticRef) and is_measure(n) for n in nodes)
    grouping_call = any(isinstance(n, S.FunctionCall) and n.name.lower() in ("grouping", "grouping_id") for n in nodes)
    if contains_aggregate(v, functions) or measure_ref or grouping_call:
        top = isinstance(v, S.AggregateCall) or (isinstance(v, S.SemanticRef) and measure_ref) or \
            (isinstance(v, S.FunctionCall) and v.name.lower() in ("grouping", "grouping_id")) or \
            _is_aggregate_call(v, functions)
        return "aggregate" if top else "post_aggregate"
    if isinstance(v, S.SubqueryExpression):
        return "scalar_subquery"
    if is_aggregating(block, functions):
        if block.group_by is not None and block.group_by.all and not isinstance(v, S.Literal_):
            return "dimension" if isinstance(v, (S.ColumnRef, S.SemanticRef)) else "row_calculation"
        keys = _grouping_keys(block, dialect)
        if _key(normalize(v, dialect)) in keys:
            return "dimension"
        if isinstance(v, S.ColumnRef) and _column_grouped(v, block, dialect):
            return "dimension"
        if ungrouped_columns(v, block, dialect, functions):
            return "ungrouped"
    dep = (S.ColumnRef, S.SemanticRef, S.AliasRef, S.SubqueryExpression, S.Exists, S.PositionalColumnRef,
           S.PseudoColumn, S.LambdaParamRef, S.MetricTime)
    volatile = any(isinstance(n, S.FunctionCall) and n.name.lower() in _VOLATILE for n in nodes)
    if not volatile and not any(isinstance(n, dep) or (isinstance(n, S.InList) and n.subquery is not None)
                                for n in nodes):
        return "constant"
    return "dimension" if isinstance(v, (S.ColumnRef, S.SemanticRef)) else "row_calculation"


# ---------------------------------------------------------------------------
# Filters and join keys


@dataclass(frozen=True)
class StagedFilter:
    """Uniform view of every filter in a block: what it filters and when."""

    stage: str      # join, match, prewhere, row, group, window, connect
    predicate: Any
    owner: str      # clause or join path


def _joined(items: tuple[Any, ...], path: str = "from") -> Iterator[tuple[str, Any]]:
    for i, it in enumerate(items):
        p = f"{path}[{i}]"
        if isinstance(it, S.JoinedTable):
            yield p, it
            yield from _joined((it.left, it.right), p)
        elif isinstance(it, S.FromGroup):
            yield from _joined(it.items, p)
        elif isinstance(it, (S.PivotRef, S.UnpivotRef, S.MatchRecognizeRef)):
            yield from _joined((it.source,), p)


def filters(block: S.QueryBlock) -> list[StagedFilter]:
    out: list[StagedFilter] = []
    for p, j in _joined(block.from_items):
        if j.condition is not None:
            out.append(StagedFilter("join", j.condition, f"{p}.on"))
        if j.match_condition is not None:
            out.append(StagedFilter("match", j.match_condition, f"{p}.match_condition"))
    for stage, pred in (("prewhere", block.prewhere), ("row", block.where), ("group", block.having),
                        ("window", block.qualify)):
        if pred is not None:
            out.append(StagedFilter(stage, pred, stage))
    if block.connect_by is not None:
        out.append(StagedFilter("connect", block.connect_by.connect_by, "connect_by"))
    return out


def conjuncts(expr: Any) -> list[Any]:
    if isinstance(expr, S.Logical) and expr.op == S.LogicalOp.and_:
        return [c for o in expr.operands for c in conjuncts(o)]
    return [expr]


@dataclass(frozen=True)
class ImplicitJoinKey:
    left_qualifier: str
    left_column: str
    right_qualifier: str
    right_column: str
    origin: str          # on | where | where_outer | using | natural
    null_safe: bool = False
    needs_catalog: bool = False     # NATURAL: the key columns are the common column names
    optional_side: str | None = None  # where_outer: the qualifier marked (+)


def _side_names(it: Any) -> list[str]:
    if isinstance(it, S.JoinedTable):
        return _side_names(it.left) + _side_names(it.right)
    if isinstance(it, S.FromGroup):
        return [n for x in it.items for n in _side_names(x)]
    alias = getattr(it, "alias", None)
    if isinstance(alias, S.TableAlias) and alias.name:
        return [alias.name]
    if isinstance(it, S.TableRef) and it.path:
        return [it.path[-1]]
    return []


def _relation_of(block: S.QueryBlock, dialect: str | None = None) -> dict[str, str]:
    """Folded qualifier -> identity of the relation it names, to spot
    self-equalities. Only whole names: an alias, or a table's written path
    (``s.a``), and an unaliased table also by its own name, as SQL scoping allows."""
    out: dict[str, str] = {}

    def k(*parts: str) -> str:
        return ".".join(ident_key(p, False, dialect) for p in parts)

    def rec(it: Any) -> None:
        if isinstance(it, S.JoinedTable):
            rec(it.left)
            rec(it.right)
        elif isinstance(it, S.FromGroup):
            for x in it.items:
                rec(x)
        elif isinstance(it, S.TableRef) and it.path:
            if it.alias and it.alias.name:
                out[k(it.alias.name)] = f"alias:{k(it.alias.name)}"
            else:
                full = k(*it.path)
                out[k(it.path[-1])] = out[full] = full
        else:
            for n in _side_names(it):
                out[k(n)] = f"alias:{k(n)}"
    for it in block.from_items:
        rec(it)
    return out


def _key_pair(c: Any) -> tuple[Any, Any, bool] | None:
    if isinstance(c, S.Comparison) and c.op == S.ComparisonOp.eq and c.quantifier is None:
        return c.left, c.right, False
    if isinstance(c, S.Not) and isinstance(c.operand, S.IsPredicate) and c.operand.test == S.IsTest.distinct_from:
        return c.operand.value, c.operand.other, True       # IS NOT DISTINCT FROM, <=>
    return None


def _using_keys(it: Any) -> Iterator[ImplicitJoinKey]:
    """USING and NATURAL keys, inner joins first. The left side of a chained
    USING is every relation joined so far, written a|b (S3-15)."""
    if isinstance(it, S.JoinedTable):
        yield from _using_keys(it.left)
        yield from _using_keys(it.right)
        left, right = "|".join(_side_names(it.left)), "|".join(_side_names(it.right))
        for c in it.using:
            yield ImplicitJoinKey(left, c, right, c, "using")
        if it.natural:
            yield ImplicitJoinKey(left, "", right, "", "natural", needs_catalog=True)
    elif isinstance(it, S.FromGroup):
        for x in it.items:
            yield from _using_keys(x)
    elif isinstance(it, (S.PivotRef, S.UnpivotRef, S.MatchRecognizeRef)):
        yield from _using_keys(it.source)


def join_keys(block: S.QueryBlock, dialect: str | None = None) -> list[ImplicitJoinKey]:
    """Equality keys between two different relations of THIS block, from ON,
    WHERE (comma joins, D-COMMA), USING and NATURAL (flagged ``needs_catalog``:
    the keys are the common column names); null-safe keys flagged (S2-06);
    Oracle (+) keys have origin where_outer and name the optional side.
    Qualifiers are compared as ``dialect`` folds them and reported as written.
    A correlation to an outer query is not a join key of this block."""
    out: list[ImplicitJoinKey] = []
    rel = _relation_of(block, dialect)
    for it in block.from_items:
        out.extend(_using_keys(it))
    for f in filters(block):
        if f.stage not in ("join", "row"):
            continue
        for c in conjuncts(f.predicate):
            kp = _key_pair(c)
            if kp is None:
                continue
            a, b, ns = kp
            if not (isinstance(a, S.ColumnRef) and isinstance(b, S.ColumnRef) and a.qualifier and b.qualifier):
                continue
            qa, qb = ".".join(a.qualifier), ".".join(b.qualifier)
            ka, kb = ".".join(column_key(a, dialect)[0]), ".".join(column_key(b, dialect)[0])
            ra, rb = rel.get(ka), rel.get(kb)
            if ra is None or rb is None or ra == rb:
                continue
            origin = "on" if f.stage == "join" else "where"
            optional = qa if a.outer_join_marker else (qb if b.outer_join_marker else None)
            if optional is not None:
                origin = "where_outer"
            out.append(ImplicitJoinKey(qa, a.column, qb, b.column, origin, ns, optional_side=optional))
    return out


# ---------------------------------------------------------------------------
# Output columns, scopes, correlation, gaps


_CAST_KEEPS_NAME = frozenset({"postgres", "redshift"})


def _value_name(v: Any, dialect: str | None, member_name: Callable[[Any], str | None] | None) -> str | None:
    if isinstance(v, S.ColumnRef):
        return v.column
    if isinstance(v, S.PathAccess):
        last = v.steps[-1]       # s.f is named f; j->>'a', v:a and a[1] get engine names
        return last.field if last.field is not None and last.accessor == S.PathAccessor.dot else None
    if isinstance(v, S.Cast) and (dialect or "").lower() in _CAST_KEEPS_NAME:
        return _value_name(v.value, dialect, member_name)       # PostgreSQL: x::int is named x
    if isinstance(v, S.SemanticRef):
        # The member's name needs resolution (decision 4: no last-segment matching).
        return member_name(v.target) if member_name is not None else None
    return None


def _item_names(item: Any, dialect: str | None = None,
                member_name: Callable[[Any], str | None] | None = None) -> list[str | None]:
    if isinstance(item, S.StarItem):
        return ["*"]
    if item.alias_columns:
        return list(item.alias_columns)
    if item.alias:
        return [item.alias]
    return [_value_name(item.value, dialect, member_name)]


def output_columns(q: Any, dialect: str | None = None,
                   member_name: Callable[[Any], str | None] | None = None) -> list[str | None]:
    """Output column names of a query expression. None marks a column whose
    name the engine generates (or, for a SemanticRef, that needs
    ``member_name`` to resolve the member); '*' marks an unexpanded star
    (S2-06, S2-17). ``dialect`` decides engine naming rules such as
    PostgreSQL naming x::int as x."""
    if isinstance(q, S.QueryBlock):
        if q.select_as in ("struct", "value"):
            return [None]
        if q.implied_star:
            return ["*"]
        return [n for i in q.select for n in _item_names(i, dialect, member_name)]
    if isinstance(q, S.ParenthesizedQuery):
        return output_columns(q.query, dialect, member_name)
    if isinstance(q, S.SetOperation):
        left, right = output_columns(q.left, dialect, member_name), output_columns(q.right, dialect, member_name)
        if q.matching == S.ColumnMatching.by_name:
            if q.match_columns:
                return list(q.match_columns)
            if q.outer == "left":
                return left
            return left + [c for c in right if c not in left]
        if q.matching == S.ColumnMatching.corresponding:
            return list(q.match_columns) or [c for c in left if c in right]
        return left
    if isinstance(q, S.ValuesQuery):
        return [None] * len(q.rows[0])
    if isinstance(q, S.OpaqueQuery):
        return []
    raise TypeError(type(q).__name__)


def nesting_depth(node: Any) -> int:
    """Deepest chain of nested query expressions."""
    best = 0

    def rec(n: Any, depth: int) -> None:
        nonlocal best
        d = depth + 1 if isinstance(n, _QUERY_NODES) else depth
        best = max(best, d)
        for _, c in children(n):
            rec(c, d)

    rec(node, 0)
    return best


def scope_names(block: S.QueryBlock) -> set[str]:
    names: set[str] = set()

    def rec(it: Any) -> None:
        if isinstance(it, S.JoinedTable):
            rec(it.left)
            rec(it.right)
            if it.using_alias:
                names.add(it.using_alias)
            if it.alias and it.alias.name:
                names.add(it.alias.name)
            return
        if isinstance(it, S.FromGroup):
            for x in it.items:
                rec(x)
        alias = getattr(it, "alias", None)
        if isinstance(alias, S.TableAlias) and alias.name:
            names.add(alias.name)
        if isinstance(it, S.TableRef) and it.path:
            names.add(it.path[-1])
            names.add(".".join(it.path))
        if isinstance(it, (S.PivotRef, S.UnpivotRef, S.MatchRecognizeRef)):
            rec(it.source)

    for it in block.from_items:
        rec(it)
    return names


def is_correlated(subquery: Any, outer_names: set[str], outer_columns: frozenset[str] = frozenset(),
                  dialect: str | None = None) -> bool:
    """True if the subquery reads a name of the outer scope (S2-18): a
    qualifier that no block on the path down defines, or an unqualified
    column known (``outer_columns``) to come from outside. Scopes are walked
    block by block, so a deeper block re-using an alias does not hide the
    outer one from shallower blocks."""
    outer = {ident_key(n, False, dialect) for n in outer_names}
    outer_cols = {ident_key(n, False, dialect) for n in outer_columns}

    def rec(node: Any, defined: frozenset[str]) -> bool:
        if isinstance(node, S.QueryBlock):
            defined = defined | frozenset(ident_key(n, False, dialect) for n in scope_names(node))
        if isinstance(node, S.ColumnRef):
            qual, col = column_key(node, dialect)
            if qual:
                q = qual[-1]
                if q in outer and q not in defined:
                    return True
            elif col in outer_cols and node.resolved is None:
                return True
        return any(rec(c, defined) for _, c in children(node))
    return rec(subquery, frozenset())


def gaps(node: Any) -> list[tuple[str, str]]:
    """Every coverage gap under ``node``: opaque nodes, unmodeled fragments
    and statements kept as text (S2-02). Returns (where, reason)."""
    out: list[tuple[str, str]] = []
    for n in walk(node):
        if isinstance(n, (S.OpaqueExpression, S.OpaqueFromItem, S.OpaqueQuery)):
            out.append((n.kind, n.reason))
        elif isinstance(n, S.OtherStatement):
            out.append(("other_statement", n.statement_type))
        for frag in getattr(n, "unmodeled", ()) or ():
            out.append((f"unmodeled:{frag.clause}", frag.reason))
    return out


def out_of_scope(node: Any) -> list[tuple[str, str]]:
    """Statements declared out of scope (S3-14): (category, statement type).
    Counted apart from ``gaps``: they are a decision, not a hole."""
    return [(n.category.value, n.statement_type) for n in walk(node) if isinstance(n, S.OutOfScopeStatement)]


# ---------------------------------------------------------------------------
# Validation rules on SQL trees


@dataclass(frozen=True)
class Finding:
    rule: str
    severity: str  # error | warning | info
    message: str


def _ordering_supplied(n: S.AggregateCall, fn: AggregateFunction) -> bool:
    forms = set(fn.order_forms)
    if not forms or OrderForm.implicit in forms or n.within_group or n.order_by:
        return True
    return OrderForm.inline_argument in forms and len(n.args) >= 2


_NESTED_AGGREGATE_DIALECTS = frozenset({"oracle"})   # MAX(SUM(x)) ... GROUP BY: a second aggregation level
_LOOSE_GROUPING_DIALECTS = frozenset({"mysql", "sqlite", "bigquery"})   # functional dependency / any-value


def _aggregates_here(expr: Any, functions: Mapping[str, AggregateFunction] | None) -> Iterator[Any]:
    """Aggregate calls that apply at this level (not a window's own function, not in a subquery)."""
    stack = [expr]
    while stack:
        n = stack.pop()
        if isinstance(n, _SUBQUERY_HOLDERS):
            continue
        if isinstance(n, S.WindowCall):
            stack.extend(n.function.args)
            stack.extend(n.window.partition_by)
            stack.extend(k.value for k in n.window.order_by)
            continue
        if _is_aggregate_call(n, functions):
            yield n
            continue
        stack.extend(c for f, c in children(n) if not (isinstance(n, S.InList) and f == "subquery"))


def _outer_aggregate(call: Any, block: S.QueryBlock, dialect: str | None) -> bool:
    """An aggregate whose columns all belong to an enclosing query (SQL's outer
    reference rule): it aggregates over the outer group, so it may stand in
    this block's WHERE (S3-15, C01)."""
    local = {ident_key(n, False, dialect) for n in scope_names(block)}
    cols = [n for n in walk(call) if isinstance(n, S.ColumnRef)]
    return bool(cols) and all(c.qualifier and column_key(c, dialect)[0][-1] not in local for c in cols)


def _call_parts(n: S.AggregateCall) -> list[Any]:
    """Everything an aggregate evaluates per input row: arguments, FILTER,
    ordered input and WITHIN GROUP keys."""
    parts = list(n.args) + [k.value for k in n.order_by] + [k.value for k in n.within_group]
    return parts + ([n.filter] if n.filter is not None else [])


def check_query(node: Any, functions: Mapping[str, AggregateFunction] | None = None,
                dialect: str | None = None) -> list[Finding]:
    """SQL-level rules (S2-01, S2-21).
    Q01 no aggregate in WHERE, PREWHERE, a join's ON / MATCH_CONDITION, or any
    GROUP BY element (ROLLUP, CUBE, GROUPING SETS included); subqueries are
    their own scope, wherever they sit.
    Q02 no window function in those places or in HAVING.
    Q03 no aggregate or window function nested in an aggregate's arguments,
    FILTER, ordered input or WITHIN GROUP; a windowed aggregate over an
    aggregate (SUM(SUM(x)) OVER ()) is legal, and so is Oracle's MAX(SUM(x))
    with GROUP BY (``dialect`` oracle).
    Q04 an ordered aggregate gets its ordering from one of its forms
    (WITHIN GROUP, ORDER BY, an inline argument, or built in, as MODE in
    DuckDB); a windowed call is exempt. User aggregates come from ``functions``.
    Q05 set-operation arms have equal widths when known, and constant-only
    arms and VALUES rows have a common type per column under the dialect's
    engine (TYPES' literal_type / common_supertype; Postgres types a quoted
    literal from context, so SELECT 1 UNION SELECT '2' is fine there).
    Q06 a predicate slot holds something that can be boolean.
    Q07 an ordinal reference only in a query's ORDER BY or GROUP BY (a 1
    inside OVER or an aggregate is a constant, never an OrdinalRef).
    Q08 in an aggregating block, a select item, HAVING, QUALIFY or ORDER BY
    reads a column outside every grouping key and aggregate; a warning in
    engines that accept it (MySQL, SQLite, BigQuery ANY_VALUE semantics), and
    PostgreSQL accepts it when the key is a primary key (needs the catalog).
    An aggregate in WHERE whose columns all come from an enclosing query is an
    outer reference, legal (Q01 exempt)."""
    d = (dialect or "").lower()
    out: list[Finding] = []
    reg = _registry(functions)
    windowed = {id(n.function) for n in walk(node) if isinstance(n, S.WindowCall)}
    ordinal_ok: set[int] = set()
    for n in walk(node):
        if isinstance(n, _QUERY_NODES):
            ordinal_ok |= {id(k.value) for k in n.order_by}
        if isinstance(n, S.QueryBlock):
            ordinal_ok |= {id(v) for v in grouping_values(n.group_by)}
    for n in walk(node):
        if isinstance(n, S.QueryBlock):
            where_like = [p for p in (n.where, n.prewhere) if p is not None] + grouping_values(n.group_by)
            where_like += [f.predicate for f in filters(n) if f.stage in ("join", "match")]
            for e in where_like:
                if any(not _outer_aggregate(a, n, dialect) for a in _aggregates_here(e, functions)):
                    out.append(Finding("Q01", "error", "aggregate in WHERE, ON or GROUP BY"))
                if contains_window(e):
                    out.append(Finding("Q02", "error", "window function in WHERE, ON or GROUP BY"))
            if n.having is not None and contains_window(n.having):
                out.append(Finding("Q02", "error", "window function in HAVING"))
            q08 = [i.value for i in n.select if isinstance(i, S.ExpressionItem)]
            q08 += [p for p in (n.having, n.qualify) if p is not None]
            q08 += [k.value for k in n.order_by if not isinstance(k.value, (S.OrdinalRef, S.Literal_))]
            missing = sorted({".".join(c.qualifier + (c.column,)) for e in q08
                              for c in ungrouped_columns(e, n, dialect, functions)})
            if missing:
                sev = "warning" if d in _LOOSE_GROUPING_DIALECTS else "error"
                out.append(Finding("Q08", sev, f"column(s) {', '.join(missing)} neither grouped nor aggregated"))
            for p in (n.where, n.having, n.qualify, n.prewhere):
                if p is None:
                    continue
                if isinstance(p, S.Literal_) and p.value is not None and not isinstance(p.value, bool) \
                        and p.value not in (0, 1):
                    out.append(Finding("Q06", "warning", "non-boolean literal used as a predicate"))
                elif isinstance(p, (S.Operator, S.IntervalLiteral, S.ArrayConstructor, S.StructConstructor,
                                    S.MapConstructor, S.RowConstructor)):
                    out.append(Finding("Q06", "warning", f"a {p.kind} value used as a predicate"))
        if isinstance(n, S.AggregateCall) and id(n) not in windowed:
            parts = _call_parts(n)
            if any(contains_aggregate(a, functions) for a in parts):
                if not (d in _NESTED_AGGREGATE_DIALECTS and _in_grouped_block(node, n)):
                    out.append(Finding("Q03", "error", f"aggregate nested inside {n.name}"))
            if any(contains_window(a) for a in parts):
                out.append(Finding("Q03", "error", f"window function nested inside {n.name}"))
            fn = lookup(reg, n.name)
            if isinstance(fn, AggregateFunction) and not _ordering_supplied(n, fn):
                out.append(Finding("Q04", "error", f"{n.name} needs an ordering (WITHIN GROUP or ORDER BY)"))
        if isinstance(n, S.SetOperation) and n.matching == S.ColumnMatching.by_position:
            try:
                lw, rw = output_columns(n.left), output_columns(n.right)
                if lw and rw and "*" not in lw and "*" not in rw and len(lw) != len(rw):
                    out.append(Finding("Q05", "error", f"set operation arms have {len(lw)} and {len(rw)} columns"))
                else:
                    out.extend(_row_type_findings([_literal_row(n.left), _literal_row(n.right)], dialect))
            except TypeError:
                pass
        if isinstance(n, S.ValuesQuery):
            out.extend(_row_type_findings([tuple(r) for r in n.rows], dialect))
        if isinstance(n, S.OrdinalRef) and id(n) not in ordinal_ok:
            out.append(Finding("Q07", "error", "ordinal reference outside ORDER BY / GROUP BY"))
    return out


def _in_grouped_block(root: Any, call: Any) -> bool:
    """True when ``call`` sits in a block with GROUP BY (Oracle nested aggregation needs one)."""
    for b in walk(root):
        if isinstance(b, S.QueryBlock) and b.group_by is not None and \
                any(m is call for m in walk(b, into_subqueries=False)):
            return True
    return False


def aggregate_function(name: str, extra: Mapping[str, AggregateFunction] | None = None) -> AggregateFunction | None:
    fn = lookup(_registry(extra), name)
    return fn if isinstance(fn, AggregateFunction) else None


def call_is_additive(call: S.AggregateCall, extra: Mapping[str, AggregateFunction] | None = None) -> Additivity | None:
    fn = aggregate_function(call.name, extra)
    return call_additivity(fn, call.distinct) if fn else None


# ---------------------------------------------------------------------------
# DDL -> physical (S3-16). sql.py cannot import physical.py (physical imports
# sql), so CreateStatement mirrors the fields and these converters give the
# one physical encoding.

_TRUNC_CALLS = frozenset({"date_trunc", "timestamp_trunc", "datetime_trunc", "trunc", "datetrunc"})


def _partition_field(e: Any, P: Any) -> Any:
    """BigQuery DATE(ts) / TIMESTAMP_TRUNC(ts, MONTH) -> a transform on the column;
    anything else -> identity on the expression."""
    if isinstance(e, S.FunctionCall) and not e.schema_path:
        name = e.name.lower()
        parts = [a for a in e.args if isinstance(a, S.DatePart)]
        others = [a for a in e.args if not isinstance(a, S.DatePart)]
        if name == "date" and len(e.args) == 1:
            return P.PartitionField(source=e.args[0], transform=P.PartitionTransform.day)
        if name in _TRUNC_CALLS and len(parts) == 1 and len(others) == 1 and parts[0].unit is not None \
                and parts[0].unit.value in ("year", "month", "day", "hour"):
            return P.PartitionField(source=others[0], transform=P.PartitionTransform(parts[0].unit.value))
    return P.PartitionField(source=e)


def _partition_fields(e: Any, P: Any) -> tuple:
    """Postgres/Oracle PARTITION BY RANGE|LIST|HASH (a, b) is a partitioning
    method over the key columns, not a function call: one field per column
    with that transform. Iceberg bucket(n, c) / truncate(w, c) carry their
    parameter. Everything else goes through ``_partition_field``."""
    if isinstance(e, S.FunctionCall) and not e.schema_path:
        name = e.name.lower()
        if name in ("range", "list", "hash") and e.args:
            return tuple(P.PartitionField(source=a, transform=P.PartitionTransform(name)) for a in e.args)
        if name in ("bucket", "truncate") and len(e.args) == 2 and isinstance(e.args[0], S.Literal_) \
                and isinstance(e.args[0].value, int) and not isinstance(e.args[0].value, bool):
            return (P.PartitionField(source=e.args[1], transform=P.PartitionTransform(name),
                                     parameter=e.args[0].value),)
    return (_partition_field(e, P),)


def ddl_layout(create: S.CreateStatement) -> Any:
    """physical.StorageLayout for a CREATE's PARTITION BY / CLUSTER BY, or None."""
    if not create.partition_by and not create.cluster_by:
        return None
    from . import physical as P
    part = P.PartitionScheme(fields=tuple(f for e in create.partition_by for f in _partition_fields(e, P))) \
        if create.partition_by else None
    clus = P.Clustering(keys=create.cluster_by) if create.cluster_by else None
    return P.StorageLayout(partitioning=part, clustering=clus)


def ddl_refresh(create: S.CreateStatement) -> tuple[Any, Any]:
    """(physical.RefreshPolicy, physical.RefreshMode) for a CREATE's refresh clause, or (None, None)."""
    r = create.refresh
    if r is None:
        return None, None
    from . import physical as P
    mode = P.RefreshMode(r.mode.value) if r.mode is not None else None
    if r.target_lag is not None:
        policy = P.RefreshPolicy(strategy=P.RefreshStrategy.max_staleness, max_staleness=r.target_lag)
    elif r.downstream:
        policy = P.RefreshPolicy(strategy=P.RefreshStrategy.on_upstream_change)
    elif r.every is not None or r.cron is not None:
        policy = P.RefreshPolicy(strategy=P.RefreshStrategy.scheduled, every=r.every, cron=r.cron)
    elif r.on_demand:
        policy = P.RefreshPolicy(strategy=P.RefreshStrategy.manual)
    else:
        policy = None
    return policy, mode


# Engine id of a sqlglot dialect name, for engines.EngineProfile rules (TYPES).
_DIALECT_ENGINE = {"tsql": "sqlserver", "fabric": "sqlserver", "postgresql": "postgres", "spark2": "spark",
                   "hive": "spark"}


def _engine_profile(dialect: str | None) -> Any:
    if not dialect:
        return None
    try:
        from .engines import engine_registry
        return engine_registry().get(_DIALECT_ENGINE.get(dialect.lower(), dialect.lower()))
    except Exception:  # unknown engine: generic ANSI typing
        return None


def _literal_lexeme(v: Any) -> str | None:
    """SQL text of a constant, for types.literal_type; None if not a plain literal."""
    if not isinstance(v, S.Literal_) or v.data_type is not None:
        return None
    if v.value is None:
        return "NULL"
    if isinstance(v.value, bool):
        return "TRUE" if v.value else "FALSE"
    if isinstance(v.value, int) or v.numeric is not None:
        return str(v.value)
    return "'" + v.value.replace("'", "''") + "'"


def literal_type_of(v: Any, dialect: str | None = None) -> TypeBase | None:
    """Type of a constant as the dialect's engine types it (untyped quoted
    strings in Postgres take their type from context), or None for a
    non-constant. Uses TYPES' ``EngineProfile.literal_type`` (S3-19)."""
    if isinstance(v, S.Literal_) and isinstance(v.data_type, TypeBase):
        return v.data_type
    lex = _literal_lexeme(v)
    if lex is None:
        return None
    prof = _engine_profile(dialect)
    try:
        return prof.literal_type(lex) if prof is not None else literal_type(lex)
    except Exception:
        return None


# Engines that reject a set operation or VALUES column without an implicit common
# type; lenient ones convert (SQLite and MySQL type each value); others: warning.
_STRICT_TYPING_DIALECTS = frozenset({"bigquery", "postgres", "trino", "presto", "athena", "redshift"})
_LENIENT_TYPING_DIALECTS = frozenset({"sqlite", "mysql", "tsql", "fabric"})


def _literal_row(q: Any) -> tuple | None:
    """The select values of a single-row, FROM-less block (SELECT 1, 'a'), else None."""
    while isinstance(q, S.ParenthesizedQuery):
        q = q.query
    if isinstance(q, S.QueryBlock) and not q.from_items and all(isinstance(i, S.ExpressionItem) for i in q.select):
        return tuple(i.value for i in q.select)
    if isinstance(q, S.ValuesQuery) and len(q.rows) == 1:
        return tuple(q.rows[0])
    return None


def _row_type_findings(rows: list, dialect: str | None) -> list[Finding]:
    """Q05 typing: rows made only of constants must have a common type per
    column (types.common_row_type / EngineProfile.common_supertype)."""
    from .types import NoCommonType, common_row_type
    typed = []
    for r in rows:
        if r is None:
            return []
        ts = tuple(literal_type_of(v, dialect) for v in r)
        if any(t is None for t in ts):
            return []
        typed.append(ts)
    if len({len(r) for r in typed}) > 1:
        return [Finding("Q05", "error", f"rows have widths {sorted({len(r) for r in typed})}")]
    prof = _engine_profile(dialect)
    try:
        if prof is not None:
            for col in zip(*typed):
                prof.common_supertype(*col)
        else:
            common_row_type(*typed)
    except NoCommonType as e:
        d = (dialect or "").lower()
        if d in _LENIENT_TYPING_DIALECTS:
            return []
        sev = "error" if d in _STRICT_TYPING_DIALECTS else "warning"
        return [Finding("Q05", sev, f"no common type: {e}"[:200])]
    except Exception:
        return []
    return []
