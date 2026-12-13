"""Parse SQL text into CAM v2 instances (``canonical_model.sql``).

sqlglot does the parsing; this module maps sqlglot's AST onto the canonical
classes by constructing them, so Pydantic validation runs on every object.

Design:
- ``CamMapper`` is a Visitor over sqlglot nodes, with one method per node
  family: statements, query expressions, FROM items, select items, grouping,
  window specifications, expressions, functions and data types.
- Dispatch is by sqlglot class, walking the class's MRO, so a family handler
  (for example "any typed function") catches every subclass that has no
  handler of its own.
- Nothing is forced. When a node has no faithful home in the model, the mapper
  emits ``OpaqueExpression`` (expressions), drops the clause (when the model has
  no slot for it at all) or falls back to ``OtherStatement`` (when a FROM item
  or query cannot be held, because those unions have no escape hatch), and in
  every case records a ``Misfit`` with a stable code. Every misfit is a gap.
- The mapper is dialect-agnostic: the dialect is only passed to sqlglot for
  reading and for writing the text of opaque nodes, and to learn its default
  NULLS ordering so that ``SortKey.nulls`` is set only when it is explicit.

Public API:
- ``parse(sql, dialect) -> list[Statement]``
- ``parse_detailed(sql, dialect) -> ParseOutcome`` (statements, bare
  expressions, misfits, sqlglot errors), used by the corpus runner.
"""
from __future__ import annotations

import re
import sys
from dataclasses import dataclass, field
from typing import Any, Callable, Iterable

sys.path.insert(0, "/root/rounds/r2/canonical-model")

import sqlglot  # noqa: E402
from sqlglot import exp  # noqa: E402
from sqlglot.errors import ErrorLevel, ParseError, TokenError  # noqa: E402
import logging  # noqa: E402

logging.getLogger("sqlglot").setLevel(logging.ERROR)

from canonical_model import sql as S  # noqa: E402
from canonical_model.core import DataType, StructMember, TimeUnit, TypeFamily  # noqa: E402
from canonical_model.functions import BUILTIN_AGGREGATES  # noqa: E402

__all__ = ["parse", "parse_detailed", "ParseOutcome", "Misfit", "CamMapper", "Unmappable"]


# ---------------------------------------------------------------------------
# Results


@dataclass(frozen=True)
class Misfit:
    """One place where the model cannot hold what the SQL says.

    ``code`` is stable and groups misfits of one kind; ``how`` says what the
    mapper did: ``opaque`` (an OpaqueExpression was emitted), ``dropped`` (the
    information is missing from the instance), ``approximated`` (held in a
    slot whose meaning is close but not exact) or ``statement`` (the whole
    statement fell back to OtherStatement)."""

    code: str
    how: str
    detail: str
    snippet: str


@dataclass
class ParseOutcome:
    statements: list[Any] = field(default_factory=list)
    expressions: list[Any] = field(default_factory=list)   # bare expressions (not statements)
    misfits: list[Misfit] = field(default_factory=list)
    sqlglot_error: str | None = None
    sqlglot_unsupported: list[str] = field(default_factory=list)  # sqlglot fell back to Command
    pairs: list[tuple[Any, Any]] = field(default_factory=list)  # (sqlglot tree, CAM object) in text order


class Unmappable(Exception):
    """Raised where a FROM item or query expression cannot be held: those
    unions have no escape hatch, so the enclosing statement becomes
    OtherStatement."""

    def __init__(self, code: str, detail: str, node: Any):
        super().__init__(f"{code}: {detail}")
        self.code, self.detail, self.node = code, detail, node


# ---------------------------------------------------------------------------
# Static tables

_ARITH: dict[type, S.ArithmeticOp] = {
    exp.Add: S.ArithmeticOp.add, exp.Sub: S.ArithmeticOp.sub, exp.Mul: S.ArithmeticOp.mul,
    exp.Div: S.ArithmeticOp.div, exp.IntDiv: S.ArithmeticOp.int_div, exp.Mod: S.ArithmeticOp.mod,
    exp.Pow: S.ArithmeticOp.pow, exp.DPipe: S.ArithmeticOp.concat,
    exp.BitwiseAnd: S.ArithmeticOp.bit_and, exp.BitwiseOr: S.ArithmeticOp.bit_or,
    exp.BitwiseXor: S.ArithmeticOp.bit_xor, exp.BitwiseLeftShift: S.ArithmeticOp.shift_left,
    exp.BitwiseRightShift: S.ArithmeticOp.shift_right,
    exp.JSONExtract: S.ArithmeticOp.json_get, exp.JSONExtractScalar: S.ArithmeticOp.json_get_text,
    exp.ArrayContainsAll: S.ArithmeticOp.contains, exp.ArrayContainedBy: S.ArithmeticOp.contained_by,
    exp.ArrayOverlaps: S.ArithmeticOp.overlaps, exp.Overlaps: S.ArithmeticOp.overlaps,
    exp.JSONBContains: S.ArithmeticOp.contains,
}
# Binary operators the model has no op for: kept as ArithmeticOp.other + native_operator.
_OTHER_BINARY: dict[type, str] = {exp.JSONBExtract: "#>", exp.JSONBExtractScalar: "#>>", exp.Distance: "<->",
                                  exp.Adjacent: "-|-"}

_UNARY: dict[type, S.ArithmeticOp] = {exp.Neg: S.ArithmeticOp.neg, exp.BitwiseNot: S.ArithmeticOp.bit_not,
                                      exp.Prior: S.ArithmeticOp.prior}

_COMPARE: dict[type, S.ComparisonOp] = {
    exp.EQ: S.ComparisonOp.eq, exp.NEQ: S.ComparisonOp.neq, exp.LT: S.ComparisonOp.lt,
    exp.LTE: S.ComparisonOp.lte, exp.GT: S.ComparisonOp.gt, exp.GTE: S.ComparisonOp.gte,
    exp.NullSafeEQ: S.ComparisonOp.null_safe_eq,
}

_PATTERN: dict[type, S.PatternOp] = {
    exp.Like: S.PatternOp.like, exp.ILike: S.PatternOp.ilike, exp.SimilarTo: S.PatternOp.similar_to,
    exp.RegexpLike: S.PatternOp.regex, exp.Glob: S.PatternOp.glob,
}

_LOGICAL: dict[type, S.LogicalOp] = {exp.And: S.LogicalOp.and_, exp.Or: S.LogicalOp.or_, exp.Xor: S.LogicalOp.xor}

_TIME_UNITS = {u.value: u for u in TimeUnit}
_TIME_UNIT_ALIASES = {
    "years": "year", "yy": "year", "yyyy": "year", "months": "month", "mon": "month", "mm": "month",
    "days": "day", "dd": "day", "d": "day", "hours": "hour", "hh": "hour", "minutes": "minute", "mi": "minute",
    "seconds": "second", "ss": "second", "s": "second", "weeks": "week", "wk": "week", "quarters": "quarter",
    "qq": "quarter", "ms": "millisecond", "milliseconds": "millisecond", "us": "microsecond",
    "microseconds": "microsecond",
}

_WINDOW_ONLY = {"row_number", "rank", "dense_rank", "percent_rank", "cume_dist", "ntile", "lag", "lead",
                "first_value", "last_value", "nth_value"}

_EXTRA_AGGREGATES = {
    "count_if", "countif", "bit_and", "bit_or", "bit_xor", "listagg", "group_concat", "approx_percentile",
    "approx_distinct", "approx_count_distinct", "arg_max", "arg_min", "argmax", "argmin", "collect_list",
    "collect_set", "every", "product", "kurtosis", "skewness", "covar_pop", "covar_samp", "stddev_samp",
    "var_samp", "var_pop", "percentile", "quantile", "quantiles", "uniq", "uniqexact", "json_agg", "jsonb_agg",
    "json_object_agg", "jsonb_object_agg", "object_agg", "array_union_agg", "array_concat_agg", "total",
    "logical_and", "logical_or", "first", "last", "approx_top_k", "hll", "regr_slope", "regr_intercept",
    "regr_count", "regr_r2", "regr_avgx", "regr_avgy", "regr_sxx", "regr_syy", "regr_sxy", "string_agg",
}
_KNOWN_AGGREGATES = set(BUILTIN_AGGREGATES) | _EXTRA_AGGREGATES | {
    n.lower() for f in BUILTIN_AGGREGATES.values() for n in f.dialect_names.values() if re.fullmatch(r"\w+", n)
}

_TYPE_FAMILY: dict[str, TypeFamily] = {}
for _fam, _names in {
    TypeFamily.boolean: "BOOLEAN",
    TypeFamily.integer: "TINYINT UTINYINT SMALLINT USMALLINT MEDIUMINT UMEDIUMINT INT UINT BIGINT UBIGINT INT128 "
                        "UINT128 INT256 UINT256 SERIAL SMALLSERIAL BIGSERIAL",
    TypeFamily.decimal: "DECIMAL DECIMAL32 DECIMAL64 DECIMAL128 DECIMAL256 BIGDECIMAL UDECIMAL MONEY SMALLMONEY NUMBER",
    TypeFamily.float: "FLOAT DOUBLE UDOUBLE",
    TypeFamily.string: "CHAR NCHAR VARCHAR NVARCHAR TEXT MEDIUMTEXT LONGTEXT TINYTEXT NAME BPCHAR STRING",
    TypeFamily.binary: "BINARY VARBINARY BLOB MEDIUMBLOB LONGBLOB TINYBLOB IMAGE BYTEA",
    TypeFamily.date: "DATE DATE32",
    TypeFamily.time: "TIME TIMETZ",
    TypeFamily.timestamp: "DATETIME DATETIME2 DATETIME64 SMALLDATETIME TIMESTAMP TIMESTAMPNTZ TIMESTAMP_S "
                          "TIMESTAMP_MS TIMESTAMP_NS",
    TypeFamily.timestamp_tz: "TIMESTAMPTZ TIMESTAMPLTZ DATETIMEOFFSET",
    TypeFamily.interval: "INTERVAL",
    TypeFamily.uuid: "UUID UNIQUEIDENTIFIER",
    TypeFamily.json: "JSON JSONB",
    TypeFamily.array: "ARRAY LIST",
    TypeFamily.map: "MAP",
    TypeFamily.struct: "STRUCT OBJECT",
    TypeFamily.geography: "GEOGRAPHY",
    TypeFamily.variant: "VARIANT SUPER",
    TypeFamily.null: "NULL",
    TypeFamily.unknown: "UNKNOWN",
}.items():
    for _n in _names.split():
        _TYPE_FAMILY[_n] = _fam

_CREATE_KINDS = {"TABLE", "VIEW"}

# sqlglot statement classes that the model places out of scope (D-STMT).
_STATEMENT_TYPES = (exp.Query, exp.Insert, exp.Update, exp.Delete, exp.Merge, exp.Create)


def _replace(obj: Any, **update: Any) -> Any:
    """A copy of a frozen CAM object with some fields changed, validated again."""
    return type(obj).model_validate({**{k: getattr(obj, k) for k in type(obj).model_fields}, **update})


def _ident(node: Any) -> str:
    """Name of an Identifier-like node."""
    if node is None:
        return ""
    if isinstance(node, str):
        return node
    if isinstance(node, exp.Identifier):
        return node.this
    if isinstance(node, (exp.Column, exp.Var, exp.Literal)):
        return node.name
    return node.name if hasattr(node, "name") and node.name else node.sql()


# ---------------------------------------------------------------------------
# The mapper


class CamMapper:
    """Maps one sqlglot tree to CAM. One instance per statement text."""

    def __init__(self, sql_text: str, dialect: str | None):
        self.sql_text = sql_text
        self.dialect = dialect
        self.null_ordering = sqlglot.Dialect.get_or_raise(dialect).NULL_ORDERING
        self.misfits: list[Misfit] = []
        self.canonical_order_calls = 0
        self._expr_handlers = self._build_dispatch()

    # -- misfit helpers -----------------------------------------------------

    def _text(self, node: Any) -> str:
        """SQL text of a node in the source dialect; if that dialect's generator
        cannot write the node, sqlglot's own dialect is used instead."""
        if not isinstance(node, exp.Expression):
            return str(node)
        try:
            return node.sql(dialect=self.dialect, unsupported_level=ErrorLevel.RAISE)
        except Exception:
            try:
                return node.sql()
            except Exception:  # pragma: no cover - generator gaps
                return repr(node)[:200]

    def misfit(self, code: str, how: str, node: Any, detail: str = "") -> None:
        self.misfits.append(Misfit(code, how, detail, self._text(node)[:300]))

    def opaque(self, code: str, node: Any, detail: str = "") -> S.OpaqueExpression:
        self.misfit(code, "opaque", node, detail)
        return S.OpaqueExpression(text=self._text(node), dialect=self.dialect, reason=f"{code}: {detail}".rstrip(": "))

    def dropped(self, code: str, node: Any, detail: str = "") -> None:
        self.misfit(code, "dropped", node, detail)

    def _unhandled_args(self, node: exp.Expression, handled: Iterable[str], prefix: str) -> None:
        """Record every argument the handler does not map, so no clause is lost silently."""
        handled = set(handled)
        for key, value in node.args.items():
            if key in handled or value is None or value is False or value == []:
                continue
            self.dropped(f"{prefix}.{key}", value if isinstance(value, exp.Expression) else node,
                         f"{type(node).__name__}.{key} has no slot")

    # -- statements ---------------------------------------------------------

    def statement(self, node: exp.Expression) -> Any:
        """Map one top-level node to a Statement."""
        if isinstance(node, exp.Query):
            return S.SelectStatement(query=self.query(node))
        if isinstance(node, exp.Insert):
            return self.insert(node)
        if isinstance(node, exp.Update):
            return self.update(node)
        if isinstance(node, exp.Delete):
            return self.delete(node)
        if isinstance(node, exp.Merge):
            return self.merge(node)
        if isinstance(node, exp.Create):
            return self.create(node)
        return S.OtherStatement(text=self._text(node), statement_type=type(node).__name__)

    def _target(self, node: exp.Expression) -> tuple[S.TableRef, tuple[str, ...]]:
        """Target table of a DML/DDL statement, plus a column list from a Schema."""
        cols: tuple[str, ...] = ()
        if isinstance(node, exp.Schema):
            cols = tuple(_ident(c) for c in node.expressions if isinstance(c, (exp.Identifier, exp.Column)))
            node = node.this
        if not isinstance(node, exp.Table) or not isinstance(node.this, exp.Identifier):
            raise Unmappable("stmt.target_not_table", "statement target is not a plain table", node)
        if node.args.get("partition") is not None:
            self.dropped("stmt.target_partition", node.args["partition"],
                         "PARTITION (k = v) on a DML target has no slot")
            node = node.copy()
            node.set("partition", None)
        item = self.table(node)
        if not isinstance(item, S.TableRef):
            raise Unmappable("stmt.target_not_table", "statement target is not a plain table", node)
        return item, cols

    def _with(self, node: exp.Expression) -> S.WithClause | None:
        w = node.args.get("with_")
        return self.with_clause(w) if w is not None else None

    def _returning(self, node: exp.Expression) -> tuple:
        r = node.args.get("returning")
        return tuple(self.select_item(e) for e in r.expressions) if r is not None else ()

    def insert(self, node: exp.Insert) -> S.InsertStatement:
        target, cols = self._target(node.this)
        source = None
        if node.expression is not None:
            source = self.query(node.expression)
        on_conflict, conflict_target = (), ()
        conflict = node.args.get("conflict")
        if conflict is not None:
            on_conflict, conflict_target = self.on_conflict(conflict)
        if node.args.get("alternative"):
            self.dropped("insert.alternative", node, f"INSERT OR {node.args['alternative']} has no slot")
        if node.args.get("ignore"):
            self.dropped("insert.ignore", node, "INSERT IGNORE has no slot")
        if node.args.get("partition"):
            self.dropped("stmt.target_partition", node.args["partition"], "PARTITION (...) target spec has no slot")
        if node.args.get("by_name"):
            self.dropped("insert.by_name", node, "INSERT ... BY NAME has no slot")
        self._unhandled_args(node, {"this", "expression", "conflict", "alternative", "ignore", "partition",
                                    "by_name", "with_", "returning", "overwrite", "default", "exists"}, "insert")
        if node.args.get("exists"):
            self.dropped("insert.if_exists", node, "INSERT ... IF [NOT] EXISTS has no slot")
        return S.InsertStatement(with_=self._with(node), target=target, columns=cols, source=source,
                                 overwrite=bool(node.args.get("overwrite")), on_conflict=on_conflict,
                                 conflict_target=conflict_target, returning=self._returning(node))

    def on_conflict(self, node: exp.OnConflict) -> tuple[tuple[S.MergeClause, ...], tuple[str, ...]]:
        keys = tuple(_ident(k) for k in (node.args.get("conflict_keys") or []))
        if node.args.get("constraint") is not None:
            self.dropped("insert.on_conflict_constraint", node, "ON CONFLICT ON CONSTRAINT name has no slot")
        if node.args.get("index_predicate") is not None:
            self.dropped("insert.on_conflict_index_predicate", node, "ON CONFLICT (...) WHERE has no slot")
        cond = node.args.get("where")
        cond = self.expr(cond.this) if cond is not None else None
        action = node.args.get("action")
        action_text = _ident(action).upper() if action is not None else ""
        assignments = tuple(self.assignment(e) for e in node.expressions)
        if node.args.get("duplicate") or assignments or "UPDATE" in action_text:
            clause = S.MergeClause(matched=True, action=S.MergeAction.update, assignments=assignments, condition=cond)
        else:
            clause = S.MergeClause(matched=True, action=S.MergeAction.do_nothing, condition=cond)
        return (clause,), keys

    def assignment(self, node: exp.Expression) -> S.Assignment:
        if isinstance(node, (exp.EQ, exp.PropertyEQ)) and isinstance(node.this, (exp.Column, exp.Identifier)):
            col = node.this
            parts = tuple(p.name for p in col.parts) if isinstance(col, exp.Column) else (col.name,)
            return S.Assignment(column=parts, value=self.expr(node.expression))
        raise Unmappable("assignment.shape", "SET target is not a column", node)

    def update(self, node: exp.Update) -> S.UpdateStatement:
        target, _ = self._target(node.this) if not node.this.args.get("joins") else (None, ())
        if target is None:
            raise Unmappable("update.multi_table", "UPDATE t1 JOIN t2 target has no slot", node.this)
        from_items = self.from_clause(node.args.get("from_"), [])
        where = node.args.get("where")
        self._unhandled_args(node, {"this", "expressions", "from_", "where", "with_", "returning"}, "update")
        return S.UpdateStatement(with_=self._with(node), target=target,
                                 assignments=tuple(self.assignment(e) for e in node.expressions),
                                 from_items=from_items, where=self.expr(where.this) if where is not None else None,
                                 returning=self._returning(node))

    def delete(self, node: exp.Delete) -> S.DeleteStatement:
        target, _ = self._target(node.this)
        using = tuple(i for u in (node.args.get("using") or []) for i in self.from_siblings(u))
        where = node.args.get("where")
        self._unhandled_args(node, {"this", "using", "where", "with_", "returning"}, "delete")
        return S.DeleteStatement(with_=self._with(node), target=target, using=using,
                                 where=self.expr(where.this) if where is not None else None,
                                 returning=self._returning(node))

    def merge(self, node: exp.Merge) -> S.MergeStatement:
        target, _ = self._target(node.this)
        whens = node.args.get("whens")
        clauses = tuple(self.merge_clause(w) for w in (whens.expressions if whens is not None else []))
        self._unhandled_args(node, {"this", "using", "on", "whens", "with_"}, "merge")
        return S.MergeStatement(with_=self._with(node), target=target, source=self.from_item(node.args["using"]),
                                on=self.expr(node.args["on"]), clauses=clauses)

    def merge_clause(self, node: exp.When) -> S.MergeClause:
        matched = bool(node.args.get("matched"))
        by_source = bool(node.args.get("source"))
        cond = node.args.get("condition")
        cond = self.expr(cond) if cond is not None else None
        then = node.args.get("then")
        if isinstance(then, exp.Update):
            if any(isinstance(e, exp.Star) for e in then.expressions) or not then.expressions:
                raise Unmappable("merge.update_star", "UPDATE SET * has no slot", then)
            return S.MergeClause(matched=matched, by_source=by_source, condition=cond, action=S.MergeAction.update,
                                 assignments=tuple(self.assignment(e) for e in then.expressions))
        if isinstance(then, exp.Insert):
            cols = then.this
            vals = then.expression
            if isinstance(cols, exp.Star) or cols is None and vals is None:
                raise Unmappable("merge.insert_star", "INSERT * has no slot", then)
            col_names = tuple(_ident(c) for c in (cols.expressions if isinstance(cols, exp.Tuple) else [cols])) if cols else ()
            values = tuple(self.expr(v) for v in (vals.expressions if isinstance(vals, exp.Tuple) else [vals])) if vals else ()
            return S.MergeClause(matched=matched, by_source=by_source, condition=cond, action=S.MergeAction.insert,
                                 insert_columns=col_names, insert_values=values)
        word = _ident(then).upper() if then is not None else ""
        if word == "DELETE":
            return S.MergeClause(matched=matched, by_source=by_source, condition=cond, action=S.MergeAction.delete)
        if "NOTHING" in word:
            return S.MergeClause(matched=matched, by_source=by_source, condition=cond, action=S.MergeAction.do_nothing)
        raise Unmappable("merge.action", f"MERGE action {word or type(then).__name__} has no value", node)

    def create(self, node: exp.Create) -> Any:
        kind = (node.args.get("kind") or "").upper()
        if kind not in _CREATE_KINDS:
            return S.OtherStatement(text=self._text(node), statement_type=f"Create{kind.title()}")
        props = node.args.get("properties")
        prop_list = list(props.expressions) if props is not None else []
        object_kind = S.CreateKind.table if kind == "TABLE" else S.CreateKind.view
        properties: dict[str, str] = {}
        for p in prop_list:
            if isinstance(p, exp.TemporaryProperty):
                if object_kind == S.CreateKind.table:
                    object_kind = S.CreateKind.temporary_table
                else:
                    self.dropped("create.temporary_view", p, "TEMPORARY VIEW has no CreateKind")
            elif isinstance(p, exp.MaterializedProperty) and object_kind == S.CreateKind.view:
                object_kind = S.CreateKind.materialized_view
            elif isinstance(p, exp.ExternalProperty) and object_kind == S.CreateKind.table:
                object_kind = S.CreateKind.external_table
            else:
                key = type(p).__name__
                if isinstance(p, exp.Property) and type(p) is exp.Property:
                    key = _ident(p.this)
                properties[key] = self._text(p)
        this = node.this
        columns: list[S.ColumnDefinition] = []
        if isinstance(this, exp.Schema):
            for c in this.expressions:
                if isinstance(c, exp.ColumnDef):
                    columns.append(self.column_def(c))
                elif isinstance(c, exp.Identifier):
                    columns.append(S.ColumnDefinition(name=c.name))
                else:
                    self.dropped("create.table_constraint", c, f"table-level {type(c).__name__} has no slot")
            this = this.this
        target, _ = self._target(this)
        query = None
        body = node.expression
        if body is not None:
            if isinstance(body, exp.Query):
                query = self.query(body)
            else:
                raise Unmappable("create.body", f"CREATE ... {type(body).__name__} body has no slot", body)
        with_ = node.args.get("with_")
        if with_ is not None:
            if query is None or getattr(query, "with_", None) is not None:
                self.dropped("create.with", with_, "WITH before CREATE has no slot")
            else:
                query = _replace(query, with_=self.with_clause(with_))
        for flag in ("unique", "clone", "no_schema_binding", "begin", "indexes", "concurrently", "clustered", "refresh"):
            if node.args.get(flag):
                self.dropped(f"create.{flag}", node, f"CREATE {flag} has no slot")
        return S.CreateStatement(object_kind=object_kind, target=target, replace=bool(node.args.get("replace")),
                                 if_not_exists=bool(node.args.get("exists")), columns=tuple(columns), query=query,
                                 properties=properties)

    def column_def(self, node: exp.ColumnDef) -> S.ColumnDefinition:
        nullable, default = None, None
        for c in node.args.get("constraints") or []:
            k = c.args.get("kind") if isinstance(c, exp.ColumnConstraint) else c
            if isinstance(k, exp.NotNullColumnConstraint):
                nullable = bool(k.args.get("allow_null"))
            elif isinstance(k, exp.DefaultColumnConstraint):
                default = self.expr(k.this)
            else:
                self.dropped("create.column_constraint", c, f"column constraint {type(k).__name__} has no slot")
        kind = node.args.get("kind")
        return S.ColumnDefinition(name=node.name, data_type=self.data_type(kind) if kind is not None else None,
                                  nullable=nullable, default=default)

    # -- query expressions --------------------------------------------------

    def query(self, node: exp.Expression) -> Any:
        """Map a node that computes rows to a QueryExpression."""
        if isinstance(node, exp.Subquery):
            return self.parenthesized_query(node)
        if isinstance(node, exp.Select):
            return self.select(node)
        if isinstance(node, exp.SetOperation):
            return self.set_operation(node)
        if isinstance(node, exp.Values):
            return self.values_query(node)
        if isinstance(node, exp.Paren):
            return self.query(node.this)
        raise Unmappable("query.kind", f"{type(node).__name__} used as a query", node)

    def parenthesized_query(self, node: exp.Subquery) -> Any:
        """( query ) [ORDER BY ...] [LIMIT ...]: merge modifiers into the inner
        query when that keeps the meaning; otherwise there is no home."""
        inner = self.query(node.this)
        if node.alias:
            self.dropped("query.parenthesized_alias", node, "alias on a parenthesized query that is not in FROM")
        order = self.order_by(node.args.get("order"))
        limit = self.row_limit(node)
        self._unhandled_args(node, {"this", "alias", "order", "limit", "offset"}, "subquery")
        if not order and limit is None:
            return inner
        if isinstance(inner, (S.QueryBlock, S.SetOperation, S.ValuesQuery)):
            inner_has_limit = inner.limit is not None
            if (order and (inner.order_by or inner_has_limit)) or (limit is not None and inner_has_limit):
                raise Unmappable("query.nested_modifiers",
                                 "(query ORDER BY/LIMIT) ORDER BY/LIMIT: a parenthesized query with its own "
                                 "modifiers has no node", node)
            update: dict[str, Any] = {}
            if order:
                update["order_by"] = order
            if limit is not None:
                update["limit"] = limit
            return _replace(inner, **update)
        raise Unmappable("query.kind", "modifiers on an unknown query", node)

    def with_clause(self, node: exp.With) -> S.WithClause:
        ctes = [self.cte(c) for c in node.expressions]
        # sqlglot hangs SEARCH/CYCLE on the WITH node; in SQL it follows the CTE written last.
        search, cycle = node.args.get("search"), node.args.get("cycle")
        if ctes and (search is not None or cycle is not None):
            upd: dict[str, Any] = {}
            if search is not None:
                upd["search"] = S.SearchClause(order=_ident(search.args.get("kind")).lower(),
                                               by=self._ident_list(search.this),
                                               set_column=_ident(search.expression))
            if cycle is not None:
                upd["cycle"] = S.CycleClause(
                    columns=self._ident_list(cycle.this), mark_column=_ident(cycle.expression),
                    mark_value=self.expr(cycle.args["to"]) if isinstance(cycle.args.get("to"), exp.Expression) else None,
                    default_value=self.expr(cycle.args["default"])
                    if isinstance(cycle.args.get("default"), exp.Expression) else None,
                    path_column=_ident(cycle.args["using"]) if isinstance(cycle.args.get("using"), exp.Expression)
                    else None)
            ctes[-1] = _replace(ctes[-1], **upd)
        return S.WithClause(recursive=bool(node.args.get("recursive")), ctes=tuple(ctes))

    @staticmethod
    def _ident_list(node: Any) -> tuple[str, ...]:
        items = node.expressions if isinstance(node, (exp.Tuple, exp.Paren)) and hasattr(node, "expressions") \
            and node.expressions else [node]
        return tuple(_ident(i) for i in items)

    def cte(self, node: exp.CTE) -> S.CommonTableExpression:
        alias = node.args.get("alias")
        if node.args.get("scalar"):
            raise Unmappable("cte.scalar", "WITH expr AS name (scalar CTE) has no node", node)
        if node.args.get("key_expressions"):
            self.dropped("cte.using_key", node, "USING KEY (...) on a recursive CTE has no slot")
        mat = node.args.get("materialized")
        return S.CommonTableExpression(name=_ident(alias.this) if alias is not None else "",
                                       columns=tuple(_ident(c) for c in alias.columns) if alias is not None else (),
                                       query=self.query(node.this), materialized=mat)

    def select(self, node: exp.Select) -> S.QueryBlock:
        a = node.args
        distinct, distinct_on = False, ()
        if a.get("distinct") is not None:
            d = a["distinct"]
            on = d.args.get("on")
            if on is not None:
                distinct_on = tuple(self.expr(e) for e in (on.expressions if isinstance(on, exp.Tuple) else [on]))
            else:
                distinct = True
        select_as = None
        if a.get("kind"):
            select_as = a["kind"].lower() if a["kind"].lower() in ("struct", "value") else None
            if select_as is None:
                self.dropped("select.kind", node, f"SELECT AS {a['kind']}")
        connect = a.get("connect")
        order = a.get("order")
        siblings = bool(order is not None and order.args.get("siblings"))
        hier = None
        if connect is not None:
            start = connect.args.get("start")
            hier = S.HierarchicalClause(start_with=self.expr(start) if start is not None else None,
                                        connect_by=self.expr(connect.args["connect"]),
                                        nocycle=bool(connect.args.get("nocycle")),
                                        order_siblings_by=self.order_by(order) if siblings else ())
        elif siblings:
            self.dropped("select.order_siblings", order, "ORDER SIBLINGS BY without CONNECT BY")
        from_items = self.from_clause(a.get("from_"), a.get("joins") or [], a.get("laterals") or [],
                                      a.get("pivots") or [])
        for key, code in (("hint", "select.hint"), ("into", "select.into"),
                          ("operation_modifiers", "select.operation_modifiers"), ("distribute", "select.distribute_by"),
                          ("sort", "select.sort_by"), ("cluster", "select.cluster_by"), ("settings", "select.settings"),
                          ("format", "select.format"), ("options", "select.options"), ("for_", "select.for_xml_json"),
                          ("sample", "select.sample"), ("exclude", "select.exclude")):
            if a.get(key):
                self.dropped(code, a[key] if isinstance(a[key], exp.Expression) else node, f"SELECT {key} has no slot")
        self._unhandled_args(node, {"with_", "kind", "expressions", "hint", "distinct", "into", "from_",
                                    "operation_modifiers", "exclude", "laterals", "joins", "connect", "pivots",
                                    "prewhere", "where", "group", "having", "qualify", "windows", "distribute",
                                    "sort", "cluster", "order", "limit", "offset", "locks", "sample", "settings",
                                    "format", "options", "for_"}, "select")
        locks = a.get("locks")
        return S.QueryBlock(
            with_=self._with(node), distinct=distinct, distinct_on=distinct_on,
            select=tuple(self.select_item(e) for e in node.expressions),
            from_items=from_items,
            prewhere=self._clause(a.get("prewhere")), where=self._clause(a.get("where")),
            group_by=self.group_by(a.get("group")) if a.get("group") is not None else None,
            having=self._clause(a.get("having")),
            windows=tuple(self.window_definition(w) for w in (a.get("windows") or [])),
            qualify=self._clause(a.get("qualify")), connect_by=hier,
            order_by=() if siblings else self.order_by(order),
            limit=self.row_limit(node), select_as=select_as,
            locking=" ".join(self._text(l) for l in locks) if locks else None,
        )

    def _clause(self, node: exp.Expression | None) -> Any:
        return self.expr(node.this) if node is not None else None

    def set_operation(self, node: exp.SetOperation) -> S.SetOperation:
        op = {exp.Union: S.SetOpKind.union, exp.Intersect: S.SetOpKind.intersect,
              exp.Except: S.SetOpKind.except_}[type(node)]
        matching, outer, corresponding = S.ColumnMatching.by_position, False, ()
        if node.args.get("by_name"):
            matching = S.ColumnMatching.by_name
        side = (node.args.get("side") or "").upper()
        kind = (node.args.get("kind") or "").upper()
        if side or kind:
            outer = True
            if side == "LEFT" or kind == "INNER":
                self.misfit("setop.outer_side", "approximated", node,
                            f"{side or kind} UNION BY NAME held as outer=True (cannot tell LEFT from FULL)")
        on = node.args.get("on")
        if on:
            self.dropped("setop.by_name_on", node, "UNION ... BY NAME ON (cols) has no slot")
        self._unhandled_args(node, {"with_", "this", "expression", "distinct", "by_name", "side", "kind", "on",
                                    "order", "limit", "offset"}, "setop")
        return S.SetOperation(with_=self._with(node), op=op, all=not node.args.get("distinct"),
                              left=self.query(node.this), right=self.query(node.expression), matching=matching,
                              corresponding_columns=corresponding, outer=outer,
                              order_by=self.order_by(node.args.get("order")), limit=self.row_limit(node))

    def _values_rows(self, node: exp.Values) -> tuple[tuple[Any, ...], ...]:
        rows = []
        for r in node.expressions:
            items = r.expressions if isinstance(r, exp.Tuple) else [r]
            rows.append(tuple(self.expr(i) for i in items))
        return tuple(rows)

    def values_query(self, node: exp.Values) -> S.ValuesQuery:
        if node.alias:
            self.dropped("values.alias", node, "alias on a VALUES query outside FROM")
        return S.ValuesQuery(rows=self._values_rows(node), order_by=self.order_by(node.args.get("order")),
                             limit=self.row_limit(node))

    # -- select list, grouping, ordering, limits -----------------------------

    def select_item(self, node: exp.Expression) -> Any:
        if isinstance(node, exp.Star):
            return S.StarItem(star=self.star(node, ()))
        if isinstance(node, exp.Column) and isinstance(node.this, exp.Star):
            return S.StarItem(star=self.star(node.this, tuple(p.name for p in node.parts[:-1])))
        if isinstance(node, exp.Aliases):
            self.misfit("select.multi_alias", "dropped", node, "AS (a, b): one item with several output names")
            return S.ExpressionItem(value=self.expr(node.this))
        if isinstance(node, exp.Alias):
            return S.ExpressionItem(value=self.expr(node.this), alias=node.alias)
        return S.ExpressionItem(value=self.expr(node))

    def star(self, node: exp.Star, qualifier: tuple[str, ...]) -> S.Star:
        a = node.args
        except_cols = tuple(".".join(p.name for p in c.parts) if isinstance(c, exp.Column) else _ident(c)
                            for c in (a.get("except_") or []))
        replace = tuple(S.NamedArgument(name=r.alias, value=self.expr(r.this)) for r in (a.get("replace") or [])
                        if isinstance(r, exp.Alias))
        rename = tuple((_ident(r.this), r.alias) for r in (a.get("rename") or []) if isinstance(r, exp.Alias))
        ilike = a.get("ilike")
        like = ilike.name if isinstance(ilike, exp.Literal) else (self._text(ilike) if ilike is not None else None)
        return S.Star(qualifier=qualifier, except_columns=except_cols, replace=replace, rename=rename,
                      like_pattern=like)

    def order_by(self, node: exp.Order | None) -> tuple[S.SortKey, ...]:
        if node is None:
            return ()
        return tuple(self.sort_key(o) for o in node.expressions)

    def sort_key(self, node: exp.Expression) -> S.SortKey:
        if not isinstance(node, exp.Ordered):
            return S.SortKey(value=self.expr(node))
        desc = node.args.get("desc")
        direction = None if desc is None else (S.SortDirection.desc if desc else S.SortDirection.asc)
        nulls_first = bool(node.args.get("nulls_first"))
        implied = ((self.null_ordering == "nulls_are_small" and not desc)
                   or (self.null_ordering == "nulls_are_large" and bool(desc)))
        nulls = None if nulls_first == implied else (S.NullsOrder.first if nulls_first else S.NullsOrder.last)
        if node.args.get("with_fill") is not None:
            self.dropped("order.with_fill", node.args["with_fill"], "ORDER BY ... WITH FILL has no slot")
        value = node.this
        if isinstance(value, exp.Literal) and not value.is_string and value.this.isdigit():
            return S.SortKey(value=S.OrdinalRef(position=int(value.this)), direction=direction, nulls=nulls)
        return S.SortKey(value=self.expr(value), direction=direction, nulls=nulls)

    def row_limit(self, node: exp.Expression) -> S.RowLimit | None:
        lim, off = node.args.get("limit"), node.args.get("offset")
        if lim is None and off is None:
            return None
        count = offset = None
        percent = with_ties = False
        limit_by: tuple = ()
        syntax = "limit"
        if isinstance(lim, exp.Fetch):
            syntax = "fetch"
            c = lim.args.get("count")
            count = self.expr(c) if c is not None else None
            opts = lim.args.get("limit_options")
        elif isinstance(lim, exp.Limit):
            count = self.expr(lim.expression) if lim.expression is not None else None
            if lim.args.get("offset") is not None:
                offset = self.expr(lim.args["offset"])
            limit_by = tuple(self.expr(e) for e in lim.expressions)
            opts = lim.args.get("limit_options")
        else:
            opts = None
        if opts is not None:
            percent, with_ties = bool(opts.args.get("percent")), bool(opts.args.get("with_ties"))
        if off is not None:
            if offset is not None:
                self.dropped("limit.double_offset", off, "two OFFSET values")
            offset = self.expr(off.expression)
        return S.RowLimit(count=count, offset=offset, percent=percent, with_ties=with_ties, limit_by=limit_by,
                          syntax=syntax)

    def group_by(self, node: exp.Group) -> S.GroupBy:
        a = node.args
        elements: list[Any] = []
        exprs = list(node.expressions)
        shorthand_rollup = [r for r in (a.get("rollup") or []) if not r.expressions]
        if shorthand_rollup:
            # MySQL GROUP BY a, b WITH ROLLUP is ROLLUP(a, b).
            elements.append(S.Rollup(elements=tuple(self._grouping_tuple(e) for e in exprs)))
            exprs = []
        shorthand_cube = [r for r in (a.get("cube") or []) if not r.expressions]
        if shorthand_cube:
            elements.append(S.Cube(elements=tuple(self._grouping_tuple(e) for e in exprs)))
            exprs = []
        for e in exprs:
            elements.append(self.grouping_element(e, top=True))
        for key in ("grouping_sets", "cube", "rollup"):
            for g in a.get(key) or []:
                if g.expressions:
                    elements.append(self.grouping_element(g, top=True))
        if a.get("totals"):
            self.misfit("group.with_totals", "approximated", node,
                        "WITH TOTALS shares the with_totals flag with MySQL WITH ROLLUP")
        all_ = a.get("all")
        return S.GroupBy(all=all_ is True, distinct=all_ is False, elements=tuple(elements),
                         with_totals=bool(a.get("totals")))

    def _grouping_tuple(self, node: exp.Expression) -> tuple[Any, ...]:
        if isinstance(node, exp.Tuple):
            return tuple(self.expr(e) for e in node.expressions)
        if isinstance(node, exp.Paren):
            return (self.expr(node.this),)
        return (self.expr(node),)

    def grouping_element(self, node: exp.Expression, top: bool = False) -> Any:
        if isinstance(node, exp.Rollup):
            return S.Rollup(elements=tuple(self._grouping_tuple(e) for e in node.expressions))
        if isinstance(node, exp.Cube):
            return S.Cube(elements=tuple(self._grouping_tuple(e) for e in node.expressions))
        if isinstance(node, exp.GroupingSets):
            return S.GroupingSets(elements=tuple(self.grouping_element(e) for e in node.expressions))
        if isinstance(node, exp.Tuple):
            if not node.expressions:
                return S.EmptyGrouping()
            return S.ExpressionSet(values=tuple(self.expr(e) for e in node.expressions))
        if isinstance(node, exp.Paren) and not top:
            return S.ExpressionSet(values=(self.expr(node.this),))
        if isinstance(node, exp.Literal) and not node.is_string and node.this.isdigit():
            return S.GroupingExpr(value=S.OrdinalRef(position=int(node.this)))
        return S.GroupingExpr(value=self.expr(node))

    # -- windows ------------------------------------------------------------

    def window_definition(self, node: exp.Window) -> S.WindowSpec:
        spec = self.window_spec(node, base=node.args.get("alias"))
        return _replace(spec, name=_ident(node.this))

    def window_spec(self, node: exp.Window, base: Any = None) -> S.WindowSpec:
        frame = None
        spec = node.args.get("spec")
        if spec is not None:
            frame = self.window_frame(spec)
        return S.WindowSpec(base_window=_ident(base) if base is not None else None,
                            partition_by=tuple(self.expr(e) for e in (node.args.get("partition_by") or [])),
                            order_by=self.order_by(node.args.get("order")), frame=frame)

    def window_frame(self, spec: exp.WindowSpec) -> S.WindowFrame:
        unit = S.FrameUnit((spec.args.get("kind") or "rows").lower())

        def bound(value: Any, side: Any) -> S.FrameBound:
            side = (side or "").upper()
            if isinstance(value, str):
                v = value.upper()
                if v == "CURRENT ROW":
                    return S.FrameBound(bound=S.FrameBoundKind.current_row)
                if v == "UNBOUNDED":
                    return S.FrameBound(bound=S.FrameBoundKind.unbounded_following if side == "FOLLOWING"
                                        else S.FrameBoundKind.unbounded_preceding)
            kind = S.FrameBoundKind.following if side == "FOLLOWING" else S.FrameBoundKind.preceding
            return S.FrameBound(bound=kind, offset=self.expr(value))

        end = spec.args.get("end")
        exclude = spec.args.get("exclude")
        exclusion = None
        if exclude:
            exclusion = S.FrameExclusion(_ident(exclude).lower().replace(" ", "_"))
        return S.WindowFrame(unit=unit, start=bound(spec.args.get("start"), spec.args.get("start_side")),
                             end=bound(end, spec.args.get("end_side")) if end is not None else None,
                             exclusion=exclusion)

    def window_call(self, node: exp.Window) -> Any:
        over = (node.args.get("over") or "OVER").upper()
        if over != "OVER":
            return self.opaque("window.keep", node, f"{over} (...) is not an OVER window")
        if node.args.get("first") is not None:
            return self.opaque("window.first", node, "window `first` modifier has no slot")
        inner = node.this
        null_treatment = None
        if isinstance(inner, (exp.IgnoreNulls, exp.RespectNulls)):
            null_treatment = S.NullTreatment.ignore if isinstance(inner, exp.IgnoreNulls) else S.NullTreatment.respect
            inner = inner.this
        fn = self.expr(inner)
        if null_treatment is not None:
            if isinstance(fn, S.AggregateCall):
                fn = _replace(fn, null_treatment=null_treatment)
            else:
                return self.opaque("window.null_treatment", node,
                                   "IGNORE/RESPECT NULLS on a window function: FunctionCall has no null_treatment")
        if not isinstance(fn, (S.FunctionCall, S.AggregateCall)):
            return self.opaque("window.function_kind", node,
                               f"OVER applied to {getattr(fn, 'kind', type(fn).__name__)}; WindowCall wraps only "
                               "function and aggregate calls")
        return S.WindowCall(function=fn, window=self.window_spec(node, base=node.args.get("alias")))

    # -- FROM ---------------------------------------------------------------

    def from_clause(self, from_: exp.From | None, joins: list, laterals: list = (), pivots: list = ()) -> tuple:
        """FROM a, b JOIN c ...: comma items are siblings; JOIN folds left-deep
        over the last sibling (JOIN binds tighter than comma)."""
        items: list[Any] = []
        if from_ is not None:
            items.append(self.from_item(from_.this))
        for j in joins:
            if self._is_comma(j):
                items.append(self.from_item(j.this))
            else:
                if not items:
                    raise Unmappable("from.join_without_left", "JOIN with no left side", j)
                items[-1] = self.join(items[-1], j)
        for lat in laterals:
            right, outer = self.lateral(lat)
            if not items:
                raise Unmappable("from.join_without_left", "LATERAL VIEW with no left side", lat)
            jt = S.JoinType.left if outer and not isinstance(right, S.UnnestRef) else S.JoinType.cross
            items[-1] = S.JoinedTable(join_type=jt, left=items[-1], right=right)
        for p in pivots:
            if not items:
                raise Unmappable("from.pivot_without_source", "PIVOT with no source", p)
            items[-1] = self.pivot(items[-1], p)
        return tuple(items)

    @staticmethod
    def _is_comma(j: exp.Join) -> bool:
        return not any(j.args.get(k) for k in ("side", "kind", "method", "on", "using", "match_condition", "global_",
                                                  "hint", "directed", "expressions"))

    def join(self, left: Any, j: exp.Join) -> S.JoinedTable:
        a = j.args
        side = (a.get("side") or "").upper()
        kind = (a.get("kind") or "").upper()
        method = (a.get("method") or "").upper()
        this = j.this
        strictness = None
        natural = method == "NATURAL"
        match = S.JoinMatch.asof if method == "ASOF" or kind == "ASOF" else S.JoinMatch.equality
        if isinstance(this, exp.Lateral) and this.args.get("cross_apply") is not None:
            right, _ = self.lateral(this)
            jt = S.JoinType.cross if this.args["cross_apply"] else S.JoinType.left
            return S.JoinedTable(join_type=jt, left=left, right=right)
        if kind == "ARRAY":
            return self.array_join(left, j, side)
        if kind in ("ANY", "ALL"):
            strictness, kind = kind.lower(), ""
        if kind in ("SEMI", "ANTI"):
            jt = S.JoinType(f"{'right' if side == 'RIGHT' else 'left'}_{kind.lower()}")
        elif kind == "CROSS":
            jt = S.JoinType.cross
        elif side in ("LEFT", "RIGHT", "FULL"):
            jt = S.JoinType(side.lower())
        elif method == "POSITIONAL":
            jt = S.JoinType.positional
        elif kind in ("", "INNER", "OUTER", "ASOF"):
            jt = S.JoinType.inner
        elif kind == "STRAIGHT_JOIN":
            jt = S.JoinType.inner
            self.dropped("join.straight", j, "STRAIGHT_JOIN order hint has no slot")
        else:
            raise Unmappable("join.kind", f"join kind {kind} has no JoinType", j)
        if method not in ("", "NATURAL", "ASOF", "POSITIONAL"):
            self.dropped("join.method", j, f"join method {method} has no slot")
        for key, code in (("global_", "join.global"), ("hint", "join.hint"), ("directed", "join.directed")):
            if a.get(key):
                self.dropped(code, j, f"{key} on JOIN has no slot")
        if a.get("expressions"):
            raise Unmappable("join.array_join", "ARRAY JOIN list has no FromItem", j)
        condition = self.expr(a["on"]) if a.get("on") is not None else None
        mc = a.get("match_condition")
        if mc is not None:
            match = S.JoinMatch.asof
            if condition is not None:
                self.misfit("join.asof_two_conditions", "dropped", j,
                            "ASOF MATCH_CONDITION and ON both given; JoinedTable has one condition slot")
            else:
                condition = self.expr(mc)
        using = tuple(_ident(u) for u in (a.get("using") or []))
        right = self.from_item(this)
        for p in a.get("pivots") or []:
            right = self.pivot(right, p)
        return S.JoinedTable(join_type=jt, left=left, right=right, condition=condition, using=using, natural=natural,
                             match=match, strictness=strictness)

    def array_join(self, left: Any, j: exp.Join, side: str) -> S.JoinedTable:
        """ClickHouse [LEFT] ARRAY JOIN a AS x, b AS y: a zipped unnest joined to
        the rows on its left. Each alias names an element column, not a table."""
        values, cols = [], []
        for e in [j.this] + list(j.args.get("expressions") or []):
            if isinstance(e, exp.Alias):
                values.append(self.expr(e.this))
                cols.append(_ident(e.args["alias"]))
            else:
                values.append(self.expr(e))
                cols.append(None)
        alias = None
        if any(cols):
            self.misfit("alias.columns_without_name", "approximated", j,
                        "column aliases without a table alias: TableAlias.name is required; held as ''")
            alias = S.TableAlias(name="", columns=tuple(c or "" for c in cols))
        right = S.UnnestRef(values=tuple(values), alias=alias)
        jt = S.JoinType.left if side == "LEFT" else S.JoinType.cross
        return S.JoinedTable(join_type=jt, left=left, right=right)

    def _alias(self, node: exp.Expression) -> S.TableAlias | None:
        alias = node.args.get("alias")
        if alias is None:
            return None
        if isinstance(alias, exp.TableAlias):
            name = _ident(alias.this) if alias.this is not None else ""
            cols = tuple(_ident(c) for c in alias.columns)
            if not name and not cols:
                return None
            if not name:
                self.misfit("alias.columns_without_name", "approximated", node,
                            "column aliases without a table alias: TableAlias.name is required; held as ''")
            return S.TableAlias(name=name, columns=cols)
        return S.TableAlias(name=_ident(alias))

    def from_item(self, node: exp.Expression) -> Any:
        if isinstance(node, exp.Table):
            return self.table(node)
        if isinstance(node, exp.Subquery):
            return self.derived(node)
        if isinstance(node, exp.Lateral):
            return self.lateral(node)[0]
        if isinstance(node, exp.Unnest):
            return self.unnest(node)
        if isinstance(node, exp.Values):
            item = S.ValuesRef(rows=self._values_rows(node), alias=self._alias(node))
            for p in node.args.get("pivots") or []:
                item = self.pivot(item, p)
            return item
        if isinstance(node, exp.Final):
            item = self.from_item(node.this)
            if isinstance(item, S.TableRef):
                return _replace(item, final=True)
            raise Unmappable("from.final", "FINAL on a non-table", node)
        if isinstance(node, exp.Paren):
            return self.from_item(node.this)
        if isinstance(node, exp.MatchRecognize):
            if node.this is None:
                raise Unmappable("from.match_recognize_shape", "MATCH_RECOGNIZE without a source", node)
            return self.match_recognize(self.from_item(node.this), node)
        raise Unmappable("from.kind", f"{type(node).__name__} in FROM has no FromItem", node)

    def from_siblings(self, node: exp.Expression) -> tuple:
        """A list written as `a, b JOIN c` that sqlglot nested as joins of `a`."""
        joins = node.args.get("joins") or []
        if not any(self._is_comma(j) for j in joins):
            return (self.from_item(node),)
        head = node.copy()
        head.set("joins", None)
        return self.from_clause(exp.From(this=head), joins)

    def _wrap_table_extras(self, item: Any, node: exp.Expression) -> Any:
        """Joins nested inside a parenthesized table, and PIVOTs."""
        for j in node.args.get("joins") or []:
            if self._is_comma(j):
                raise Unmappable("from.nested_comma", "comma inside parenthesized FROM", j)
            item = self.join(item, j)
        for lat in node.args.get("laterals") or []:
            right, _ = self.lateral(lat)
            item = S.JoinedTable(join_type=S.JoinType.cross, left=item, right=right)
        for p in node.args.get("pivots") or []:
            item = self.pivot(item, p)
        mr = node.args.get("match_recognize")
        if mr is not None:
            item = self.match_recognize(item, mr)
        return item

    def table(self, node: exp.Table) -> Any:
        a = node.args
        this = node.this
        alias = self._alias(node)
        if isinstance(this, exp.Identifier) or isinstance(this, str):
            path = tuple(p for p in (_ident(a.get("catalog")), _ident(a.get("db")), _ident(this)) if p)
            sample = self.table_sample(a["sample"]) if a.get("sample") is not None else None
            tt = self.time_travel(node)
            hints = tuple(self._text(h) for h in (a.get("hints") or []))
            if a.get("indexed") is not None:
                hints += (f"INDEXED BY {self._text(a['indexed'])}",)
            for key in ("format", "pattern", "partition", "rows_from"):
                if a.get(key) is not None:
                    self.dropped(f"table.{key}", a[key] if isinstance(a[key], exp.Expression) else node,
                                 f"table {key} has no slot")
            self._unhandled_args(node, {"this", "alias", "db", "catalog", "laterals", "joins", "pivots", "hints",
                                        "system_time", "version", "format", "pattern", "only", "partition",
                                        "rows_from", "sample", "indexed", "when", "changes", "ordinality"}, "table")
            item = S.TableRef(path=path or (str(this),), alias=alias, sample=sample, time_travel=tt, hints=hints,
                              only=bool(a.get("only")))
        elif isinstance(this, exp.Dot) and not isinstance(this.expression, exp.Func):
            parts = [p for p in (_ident(a.get("catalog")), _ident(a.get("db"))) if p]
            parts += [_ident(p) for p in this.flatten()]
            item = S.TableRef(path=tuple(parts), alias=alias, sample=self.table_sample(a["sample"]) if a.get("sample")
                              is not None else None)
        elif isinstance(this, exp.JSONTable):
            item = self.json_table(this, alias)
        elif this is None and a.get("rows_from"):
            raise Unmappable("from.rows_from", "ROWS FROM (f(), g()): TableFunctionRef holds one call", node)
        elif isinstance(this, exp.Func) or isinstance(this, exp.Dot) and isinstance(this.expression, exp.Func):
            call = self.expr(this)
            if not isinstance(call, S.FunctionCall):
                raise Unmappable("from.table_function_call",
                                 f"table function maps to {getattr(call, 'kind', '?')}, not a FunctionCall", node)
            schema = tuple(p for p in (_ident(a.get("catalog")), _ident(a.get("db"))) if p)
            if schema:
                call = _replace(call, schema_path=schema + call.schema_path)
            item = S.TableFunctionRef(call=call, alias=alias, with_ordinality=bool(a.get("ordinality")))
            if a.get("sample") is not None:
                self.dropped("table_function.sample", a["sample"], "TABLESAMPLE on a table function")
        else:
            raise Unmappable("from.table_this", f"table named by {type(this).__name__}", node)
        return self._wrap_table_extras(item, node)

    def json_table(self, node: exp.JSONTable, alias: S.TableAlias | None) -> S.TableFunctionRef:
        """JSON_TABLE(doc, path COLUMNS (...)): the call keeps doc and path, the
        COLUMNS list becomes the declared output columns."""
        args = [self.expr(node.this)] + ([self.expr(node.args["path"])] if node.args.get("path") is not None else [])
        for key in ("error_handling", "empty_handling"):
            if node.args.get(key) is not None:
                self.dropped(f"json_table.{key}", node.args[key], f"JSON_TABLE {key} has no slot")
        columns = []
        schema = node.args.get("schema")
        for c in (schema.expressions if schema is not None else []):
            if not isinstance(c, exp.JSONColumnDef) or c.args.get("nested_schema") is not None:
                self.dropped("json_table.nested", c, "NESTED PATH columns have no slot")
                continue
            if c.args.get("ordinality") or c.args.get("format_json"):
                self.dropped("json_table.column_option", c, "FOR ORDINALITY / FORMAT JSON column has no slot")
            path = c.args.get("path")
            columns.append(S.ColumnDefinition(
                name=_ident(c.this),
                data_type=self.data_type(c.args["kind"]) if c.args.get("kind") is not None else None,
                path=path.name if isinstance(path, exp.Literal) else None))
        return S.TableFunctionRef(call=S.FunctionCall(name="json_table", args=tuple(args)), alias=alias,
                                  columns=tuple(columns))

    def table_sample(self, node: exp.TableSample) -> S.TableSample:
        a = node.args
        method = None
        if a.get("method") is not None:
            m = _ident(a["method"]).lower()
            try:
                method = S.SampleMethod(m)
            except ValueError:
                self.dropped("sample.method", node, f"sample method {m}")
        if a.get("bucket_numerator") is not None:
            self.misfit("sample.bucket", "dropped", node, "BUCKET x OUT OF y ON col: one size slot only")
            return S.TableSample(method=method, size=self.expr(a["bucket_numerator"]), unit="bucket")
        size = a.get("percent") or a.get("rows") or a.get("size")
        if size is None and a.get("expressions"):
            size = a["expressions"][0]
        unit = "percent" if a.get("percent") is not None else "rows" if a.get("rows") is not None else "percent"
        if a.get("size") is not None and a.get("percent") is None:
            self.misfit("sample.unit_unknown", "approximated", node, "sample size without PERCENT/ROWS held as percent")
        seed = a.get("seed")
        return S.TableSample(method=method, size=self.expr(size), unit=unit,
                             seed=self.expr(seed) if seed is not None else None)

    def time_travel(self, node: exp.Table) -> S.TimeTravel | None:
        v = node.args.get("version")
        if v is not None:
            this = (v.name or "").upper()
            kind = (v.args.get("kind") or "").upper()
            e = v.expression
            if kind == "AS OF":
                k = S.TimeTravelKind.as_of_version if this == "VERSION" else S.TimeTravelKind.as_of_timestamp
                return S.TimeTravel(kind=k, point=self.expr(e), point_kind=this or None)
            if kind in ("FROM", "BETWEEN") and isinstance(e, exp.Tuple) and len(e.expressions) == 2:
                k = S.TimeTravelKind.system_time_from_to if kind == "FROM" else S.TimeTravelKind.system_time_between
                return S.TimeTravel(kind=k, point=self.expr(e.expressions[0]), end=self.expr(e.expressions[1]))
            if kind == "CONTAINED IN" and isinstance(e, exp.Tuple) and len(e.expressions) == 2:
                return S.TimeTravel(kind=S.TimeTravelKind.system_time_contained_in, point=self.expr(e.expressions[0]),
                                    end=self.expr(e.expressions[1]))
            if kind == "ALL":
                return S.TimeTravel(kind=S.TimeTravelKind.system_time_all)
            self.dropped("table.version", v, f"time travel {kind} {this}")
            return None
        h = node.args.get("when")
        if isinstance(h, exp.HistoricalData):
            w = (h.name or "").upper()
            pk = _ident(h.args.get("kind")).upper() or None
            k = S.TimeTravelKind.before if w == "BEFORE" else (
                S.TimeTravelKind.as_of_version if pk in ("VERSION", "STATEMENT") else S.TimeTravelKind.as_of_timestamp)
            return S.TimeTravel(kind=k, point=self.expr(h.expression), point_kind=pk)
        if node.args.get("changes") is not None:
            self.misfit("table.changes", "approximated", node.args["changes"], "CHANGES(INFORMATION => ...) details")
            return S.TimeTravel(kind=S.TimeTravelKind.changes)
        if node.args.get("system_time") is not None:
            self.dropped("table.system_time", node.args["system_time"], "system_time arg")
        return None

    def derived(self, node: exp.Subquery) -> Any:
        inner = node.this
        if isinstance(inner, exp.Table) and (inner.args.get("joins") or inner.args.get("laterals")):
            # A parenthesized join: (a JOIN b ON ...)
            item = self.from_item(inner)
            if node.alias:
                self.dropped("from.joined_table_alias", node, "(a JOIN b) AS j: JoinedTable has no alias")
            return self._wrap_table_extras(item, node)
        if isinstance(inner, exp.Table) or (isinstance(inner, exp.Subquery) and (
                inner.args.get("joins") or not isinstance(inner.unnest(), exp.Query))):
            item = self.from_item(inner)
            if node.alias and isinstance(item, S.JoinedTable):
                self.dropped("from.joined_table_alias", node, "(a JOIN b) AS j: JoinedTable has no alias")
            elif node.alias:
                if getattr(item, "alias", None) is None and hasattr(item, "alias"):
                    item = _replace(item, alias=self._alias(node))
                else:
                    self.dropped("from.paren_alias", node, "alias on a parenthesized FROM item that has one")
            return self._wrap_table_extras(item, node)
        modifiers = {k: v for k, v in node.args.items() if k not in ("this", "alias", "pivots", "joins", "laterals",
                                                                     "match_recognize") and v}
        query = self.query(exp.Subquery(this=inner, **modifiers)) if modifiers else self.query(inner)
        item = S.DerivedTable(query=query, alias=self._alias(node))
        return self._wrap_table_extras(item, node)

    def lateral(self, node: exp.Lateral) -> tuple[Any, bool]:
        """LATERAL (subquery), LATERAL fn(...), LATERAL VIEW [OUTER] fn(...), APPLY."""
        this = node.this
        outer = bool(node.args.get("outer"))
        alias = self._alias(node)
        if isinstance(this, exp.Subquery) or isinstance(this, exp.Query):
            q = self.query(this)
            return S.DerivedTable(query=q, alias=alias or (self._alias(this) if isinstance(this, exp.Subquery) else None),
                                  lateral=True), outer
        if isinstance(this, (exp.Explode, exp.Unnest)) or (isinstance(this, exp.Func) and "explode" in type(this).__name__.lower()):
            pos = isinstance(this, exp.Posexplode)
            values = tuple(self.expr(e) for e in ([this.this] if this.this is not None else []) + list(this.expressions))
            if not values:
                raise Unmappable("lateral.empty_unnest", "explode with no argument", node)
            if isinstance(this, exp.Explode) and type(this) not in (exp.Explode, exp.Posexplode, exp.ExplodeOuter,
                                                                     exp.PosexplodeOuter):
                self.misfit("lateral.explode_variant", "approximated", this, f"{type(this).__name__} held as UnnestRef")
            if "Outer" in type(this).__name__:
                outer = True
            if alias is not None and alias.columns and not alias.name:
                alias = S.TableAlias(name="", columns=alias.columns)
            return S.UnnestRef(values=values, alias=alias, with_ordinality=pos, outer=outer, lateral=True), outer
        if isinstance(this, exp.Func):
            call = self.expr(this)
            if not isinstance(call, S.FunctionCall):
                raise Unmappable("lateral.call", f"LATERAL {type(this).__name__} is not a function call", node)
            if outer and node.args.get("view"):
                self.dropped("lateral.view_outer", node, "LATERAL VIEW OUTER on a table function: no outer flag")
            return S.TableFunctionRef(call=call, alias=alias, lateral=True,
                                      with_ordinality=bool(node.args.get("ordinality"))), outer
        raise Unmappable("lateral.kind", f"LATERAL over {type(this).__name__}", node)

    def unnest(self, node: exp.Unnest) -> S.UnnestRef:
        values = tuple(self.expr(e) for e in node.expressions)
        if not values:
            raise Unmappable("unnest.empty", "UNNEST() with no argument", node)
        alias = self._alias(node)
        offset = node.args.get("offset")
        with_ord, offset_alias = False, None
        if offset is not None:
            if node.args.get("offset_base") is not None:  # BigQuery WITH OFFSET (0-based)
                offset_alias = _ident(offset) if isinstance(offset, exp.Expression) else "offset"
            else:  # WITH ORDINALITY (1-based): the ordinality column ends the alias column list
                with_ord = True
                if isinstance(offset, exp.Expression):
                    name = alias.name if alias else ""
                    cols = (alias.columns if alias else ()) + (_ident(offset),)
                    alias = S.TableAlias(name=name, columns=cols)
        if node.args.get("explode_array"):
            self.dropped("unnest.explode_array", node, "explode_array flag")
        item = S.UnnestRef(values=values, alias=alias, with_ordinality=with_ord, offset_alias=offset_alias,
                           lateral=True)
        return item

    def pivot(self, source: Any, node: exp.Pivot) -> Any:
        a = node.args
        alias = self._alias(node)
        fields = a.get("fields") or []
        if a.get("unpivot"):
            value_cols = tuple(_ident(e) for e in node.expressions)
            if len(fields) != 1 or not isinstance(fields[0], exp.In):
                raise Unmappable("unpivot.fields", "UNPIVOT with several FOR clauses", node)
            f = fields[0]
            groups = []
            for c in f.expressions:
                al = None
                if isinstance(c, exp.PivotAlias) or isinstance(c, exp.Alias):
                    al = self.expr(c.args["alias"]) if isinstance(c.args.get("alias"), exp.Literal) else \
                        S.Literal_(value=_ident(c.args.get("alias")))
                    c = c.this
                cols = tuple(_ident(x) for x in (c.expressions if isinstance(c, exp.Tuple) else [c]))
                groups.append(S.UnpivotColumnGroup(columns=cols, alias=al))
            return S.UnpivotRef(source=source, value_columns=value_cols, name_column=_ident(f.this),
                                sources=tuple(groups), include_nulls=bool(a.get("include_nulls")), alias=alias)
        aggs = []
        for e in node.expressions:
            al = None
            if isinstance(e, exp.Alias):
                al, e = e.alias, e.this
            call = self.expr(e)
            if not isinstance(call, S.AggregateCall):
                raise Unmappable("pivot.aggregate", "PIVOT value is not an aggregate call", e)
            aggs.append(S.PivotAggregate(call=call, alias=al))
        if len(fields) != 1 or not isinstance(fields[0], exp.In):
            raise Unmappable("pivot.fields", "PIVOT with several FOR clauses or a non-IN field", node)
        f = fields[0]
        values = []
        for v in f.expressions:
            al = None
            if isinstance(v, (exp.PivotAlias, exp.Alias)):
                al, v = _ident(v.args.get("alias")), v.this
            values.append(S.PivotValue(value=self.expr(v), alias=al))
        pcols = f.this.expressions if isinstance(f.this, exp.Tuple) else [f.this]
        group = a.get("group")
        don = a.get("default_on_null")
        if a.get("using"):
            self.dropped("pivot.using", node, "DuckDB PIVOT ... USING")
        if a.get("into") is not None:
            self.dropped("pivot.into", node, "PIVOT INTO")
        return S.PivotRef(source=source, aggregates=tuple(aggs), pivot_columns=tuple(self.expr(c) for c in pcols),
                          values=tuple(values),
                          group_by=tuple(self.expr(g) for g in group.expressions) if group is not None else (),
                          default_on_null=self.expr(don) if isinstance(don, exp.Expression) else None, alias=alias)

    def match_recognize(self, source: Any, node: exp.MatchRecognize) -> S.MatchRecognizeRef:
        a = node.args
        rows = (a.get("rows") or "")
        rows_text = (rows.name if isinstance(rows, exp.Expression) else str(rows)).upper()
        rpm = "one"
        if "ALL" in rows_text:
            rpm = ("all_show_empty" if "SHOW EMPTY" in rows_text else "all_omit_empty" if "OMIT EMPTY" in rows_text
                   else "all_with_unmatched" if "UNMATCHED" in rows_text else "all")
        after = a.get("after")
        after_text = (after.name if isinstance(after, exp.Expression) else after) or None
        if after_text and after_text.upper().startswith("AFTER MATCH "):
            after_text = after_text[len("AFTER MATCH "):]
        measures = []
        for m in a.get("measures") or []:
            if isinstance(m, exp.MatchRecognizeMeasure):
                if m.args.get("window_frame"):
                    self.dropped("match_recognize.running_final", m,
                                 "RUNNING/FINAL semantics of a measure have no slot")
                m = m.this
            measures.append(self.select_item(m))
        subsets = []
        for sub in a.get("subset") or []:
            if isinstance(sub, exp.EQ) and isinstance(sub.expression, exp.Tuple):
                subsets.append((_ident(sub.this), tuple(_ident(x) for x in sub.expression.expressions)))
            else:
                self.dropped("match_recognize.subset", sub, "SUBSET shape")
        variables = tuple(S.PatternVariable(name=d.alias, definition=self.expr(d.this))
                          for d in (a.get("define") or []) if isinstance(d, exp.Alias))
        pattern = a.get("pattern")
        return S.MatchRecognizeRef(
            source=source, partition_by=tuple(self.expr(p) for p in (a.get("partition_by") or [])),
            order_by=self.order_by(a.get("order")), measures=tuple(measures), rows_per_match=rpm,
            after_match=after_text, pattern=pattern.name if isinstance(pattern, exp.Var) else
            (self._text(pattern) if pattern is not None else ""), variables=variables, subsets=tuple(subsets),
            alias=self._alias(node))

    # -- expressions ----------------------------------------------------------

    def _build_dispatch(self) -> dict[type, Callable[[Any], Any]]:
        d: dict[type, Callable[[Any], Any]] = {}
        for cls in _ARITH:
            d[cls] = self.arithmetic
        for cls in _OTHER_BINARY:
            d[cls] = self.other_binary
        for cls in _UNARY:
            d[cls] = self.unary
        for cls in _COMPARE:
            d[cls] = self.comparison
        d[exp.NullSafeNEQ] = self.is_distinct_from
        for cls in _PATTERN:
            d[cls] = self.pattern_match
        d[exp.RegexpILike] = self.pattern_match
        d[exp.Escape] = self.pattern_match
        for cls in _LOGICAL:
            d[cls] = self.logical
        d.update({
            exp.Column: self.column, exp.Identifier: self.identifier, exp.Star: lambda n: self.star(n, ()),
            exp.Literal: self.literal, exp.Null: lambda n: S.Literal_(value=None),
            exp.Boolean: lambda n: S.Literal_(value=bool(n.this)), exp.Var: lambda n: S.Keyword(word=n.name),
            exp.Placeholder: self.placeholder, exp.Parameter: self.parameter,
            exp.SessionParameter: self.session_parameter, exp.Paren: lambda n: self.expr(n.this),
            exp.Not: self.not_, exp.In: self.in_, exp.Between: self.between, exp.Is: self.is_,
            exp.Exists: self.exists, exp.Case: self.case, exp.Cast: self.cast,
            exp.Subquery: self.subquery_expr, exp.Select: self.subquery_expr, exp.SetOperation: self.subquery_expr,
            exp.Tuple: lambda n: S.RowConstructor(items=tuple(self.expr(e) for e in n.expressions)),
            exp.Array: self.array, exp.Struct: self.struct, exp.Map: self.map_, exp.VarMap: self.map_,
            exp.Dot: self.dot, exp.Bracket: self.bracket, exp.Lambda: self.lambda_,
            exp.Kwarg: self.named_argument, exp.PropertyEQ: self.named_argument, exp.Alias: self.alias_expr,
            exp.Interval: self.interval, exp.Window: self.window_call, exp.Anonymous: self.function,
            exp.Func: self.function, exp.AtTimeZone: self.at_time_zone, exp.Collate: self.collate,
            exp.HexString: lambda n: self.typed_string(n, TypeFamily.binary, "hex"),
            exp.BitString: lambda n: self.typed_string(n, TypeFamily.binary, "bit"),
            exp.ByteString: lambda n: self.typed_string(n, TypeFamily.binary, "bytes"),
            exp.National: lambda n: self.typed_string(n, TypeFamily.string, "national"),
            exp.RawString: lambda n: S.Literal_(value=n.this),
            exp.UnicodeString: lambda n: S.Literal_(value=n.this),
            exp.Filter: self.aggregate_wrapper, exp.WithinGroup: self.aggregate_wrapper,
            exp.IgnoreNulls: self.aggregate_wrapper, exp.RespectNulls: self.aggregate_wrapper,
            exp.Distinct: lambda n: self.opaque("expr.distinct_outside_call", n, "DISTINCT outside a call"),
            exp.DataType: lambda n: S.Keyword(word=self._text(n)),
            exp.Values: lambda n: S.SubqueryExpression(query=self.query(n)),
            exp.JSONPath: lambda n: S.Literal_(value=self._text(n).strip("'")),
            exp.Prior: self.unary,
        })
        return d

    def has_expression_handler(self, node: Any) -> bool:
        """True when a top-level node is an expression (not a statement) the mapper can read."""
        if isinstance(node, (exp.Alias, exp.Aliases, exp.DataType)):
            return True
        return any(cls in self._expr_handlers for cls in type(node).__mro__ if cls is not exp.Expression)

    def expr(self, node: Any) -> Any:
        """Map any sqlglot expression node to a CAM Expression."""
        if node is None:
            raise Unmappable("expr.none", "missing expression", node)
        if isinstance(node, str):
            return S.Keyword(word=node)
        inner = self._transparent_child(node)
        if inner is not None:
            return self.expr(inner)
        for cls in type(node).__mro__:
            handler = self._expr_handlers.get(cls)
            if handler is not None:
                return handler(node)
        return self.opaque("expr.unhandled", node, f"sqlglot {type(node).__name__} has no CAM node")

    def _transparent_child(self, node: exp.Expression) -> exp.Expression | None:
        """sqlglot inserts conversion nodes the SQL never wrote (MySQL YEAR(x) holds
        TsOrDsToDate(x)). A typed function that writes exactly as its one argument
        is such a node, and the argument is mapped instead."""
        if not isinstance(node, exp.Func) or isinstance(node, (exp.Anonymous, exp.AggFunc)):
            return None
        kids = [v for v in node.args.values() if isinstance(v, exp.Expression)]
        if len(kids) != 1 or any(isinstance(v, list) and v for v in node.args.values()):
            return None
        if self._meta_name(node) is not None:
            return None
        text = self._text(node)
        if text == self._text(kids[0]):
            return kids[0]
        head = re.match(r"\s*([A-Za-z_][\w$]*)\s*\(", text)
        if head and not re.search(rf"\b{re.escape(head.group(1))}\s*\(", self.sql_text, re.IGNORECASE):
            return kids[0]  # the dialect writes it as a call the source never contains
        return None

    # literals and names

    def literal(self, node: exp.Literal) -> S.Literal_:
        if node.is_string:
            return S.Literal_(value=node.this)
        text = node.this
        if re.fullmatch(r"[+-]?\d+", text):
            return S.Literal_(value=int(text))
        try:
            f = float(text)
        except ValueError:
            return self.opaque("literal.number_text", node, "numeric literal that is not a number")
        if repr(f) == text or str(f) == text:
            return S.Literal_(value=f)
        m = re.fullmatch(r"[+-]?(\d*)\.(\d+)", text)
        self.misfit("literal.exact_decimal", "approximated", node,
                    "a float cannot hold this numeric literal exactly; held as text with a decimal data_type")
        if m:
            digits = len(m.group(1).lstrip("0")) + len(m.group(2))
            return S.Literal_(value=text, data_type=DataType(family=TypeFamily.decimal, precision=max(digits, 1),
                                                                scale=len(m.group(2))))
        return S.Literal_(value=text, data_type=DataType(family=TypeFamily.float))

    def typed_string(self, node: exp.Expression, family: TypeFamily, native: str) -> S.Literal_:
        return S.Literal_(value=str(node.this), data_type=DataType(family=family, native_name=native))

    def column(self, node: exp.Column) -> Any:
        if isinstance(node.this, exp.Star):
            return self.star(node.this, tuple(p.name for p in node.parts[:-1]))
        if node.args.get("join_mark"):
            self.misfit("column.outer_join_mark", "dropped", node,
                        "Oracle (+) marker on a column in WHERE: outer_marker lives only on JoinedTable")
        qualifier = tuple(p.name for p in node.parts[:-1])
        return S.ColumnRef(qualifier=qualifier, column=node.name)

    def identifier(self, node: exp.Identifier) -> S.ColumnRef:
        return S.ColumnRef(column=node.this)

    def placeholder(self, node: exp.Placeholder) -> S.Parameter:
        name = node.name if node.this else None
        if name is None:
            return S.Parameter(style=S.ParameterStyle.positional)
        if name.isdigit():
            return S.Parameter(style=S.ParameterStyle.numbered, position=int(name))
        return S.Parameter(style=S.ParameterStyle.named, name=name)

    def parameter(self, node: exp.Parameter) -> S.Parameter:
        name = _ident(node.this)
        if name.isdigit():
            return S.Parameter(style=S.ParameterStyle.numbered, position=int(name))
        return S.Parameter(style=S.ParameterStyle.named, name=name)

    def session_parameter(self, node: exp.SessionParameter) -> S.Parameter:
        return S.Parameter(style=S.ParameterStyle.session_variable, name=_ident(node.this))

    # operators

    def arithmetic(self, node: exp.Binary) -> S.Arithmetic:
        op = _ARITH[type(node)]
        right = node.expression
        if op in (S.ArithmeticOp.json_get, S.ArithmeticOp.json_get_text) and isinstance(right, exp.JSONPath):
            right = self._json_path_operand(right)
        else:
            right = self.expr(right)
        return S.Arithmetic(op=op, operands=(self.expr(node.this), right))

    def _json_path_operand(self, path: exp.JSONPath) -> Any:
        parts = [p for p in path.expressions if not isinstance(p, exp.JSONPathRoot)]
        if len(parts) == 1 and isinstance(parts[0], exp.JSONPathKey):
            return S.Literal_(value=str(parts[0].this))
        if len(parts) == 1 and isinstance(parts[0], exp.JSONPathSubscript) and isinstance(parts[0].this, int):
            return S.Literal_(value=parts[0].this)
        return S.Literal_(value=self._text(path).strip("'"))

    def other_binary(self, node: exp.Binary) -> S.Arithmetic:
        return S.Arithmetic(op=S.ArithmeticOp.other, operands=(self.expr(node.this), self.expr(node.expression)),
                            native_operator=_OTHER_BINARY[type(node)])

    def unary(self, node: exp.Expression) -> S.Arithmetic:
        return S.Arithmetic(op=_UNARY[type(node)], operands=(self.expr(node.this),))

    def at_time_zone(self, node: exp.AtTimeZone) -> S.Arithmetic:
        return S.Arithmetic(op=S.ArithmeticOp.at_time_zone,
                            operands=(self.expr(node.this), self.expr(node.args["zone"])))

    def collate(self, node: exp.Collate) -> S.Arithmetic:
        return S.Arithmetic(op=S.ArithmeticOp.collate, operands=(self.expr(node.this),),
                            collation=_ident(node.expression))

    def _quantified(self, node: Any) -> tuple[Any, S.Quantifier | None]:
        if isinstance(node, exp.Any):
            return node.this, S.Quantifier.any
        if isinstance(node, exp.All):
            return node.this, S.Quantifier.all
        return node, None

    def _quantified_operand(self, node: Any) -> Any:
        if isinstance(node, (exp.Subquery, exp.Select, exp.SetOperation)):
            return S.SubqueryExpression(query=self.query(node))
        return self.expr(node)

    def comparison(self, node: exp.Binary) -> S.Comparison:
        right, quant = self._quantified(node.expression)
        return S.Comparison(op=_COMPARE[type(node)], left=self.expr(node.this),
                            right=self._quantified_operand(right) if quant else self.expr(right), quantifier=quant)

    def is_distinct_from(self, node: exp.NullSafeNEQ) -> S.IsPredicate:
        return S.IsPredicate(value=self.expr(node.this), test=S.IsTest.distinct_from, other=self.expr(node.expression))

    def pattern_match(self, node: exp.Expression) -> Any:
        escape = None
        if isinstance(node, exp.Escape):
            escape = self.expr(node.expression)
            node = node.this
            if type(node) not in _PATTERN and not isinstance(node, exp.RegexpILike):
                return self.opaque("pattern.escape_target", node, "ESCAPE on a non-pattern node")
        if isinstance(node, exp.RegexpILike):
            return self.opaque("pattern.regex_ilike", node, "case-insensitive regex match has no PatternOp")
        pattern, quant = self._quantified(node.expression)
        if quant is not None and isinstance(pattern, (exp.Tuple, exp.Paren)):
            items = pattern.expressions if isinstance(pattern, exp.Tuple) else [pattern.this]
            pattern_expr = S.RowConstructor(items=tuple(self.expr(i) for i in items))
        else:
            pattern_expr = self.expr(pattern)
        result = S.PatternMatch(op=_PATTERN[type(node)], value=self.expr(node.this), pattern=pattern_expr,
                                escape=escape, quantifier=quant)
        flag = node.args.get("flag")
        if flag is not None:
            self.dropped("pattern.regex_flags", flag, "regex match flags have no slot")
        return S.Not(operand=result) if node.args.get("negate") else result

    def logical(self, node: exp.Connector) -> S.Logical:
        op_cls = type(node)
        operands: list[Any] = []

        def flatten(n: Any) -> None:
            while isinstance(n, exp.Paren):
                n = n.this
            if type(n) is op_cls:
                flatten(n.this)
                flatten(n.expression)
            else:
                operands.append(self.expr(n))

        flatten(node)
        return S.Logical(op=_LOGICAL[op_cls], operands=tuple(operands))

    def not_(self, node: exp.Not) -> S.Not:
        return S.Not(operand=self.expr(node.this))

    def in_(self, node: exp.In) -> Any:
        if node.args.get("is_global"):
            self.dropped("in.global", node, "ClickHouse GLOBAL IN has no slot")
        if node.args.get("unnest") is not None:
            return self.opaque("in.unnest", node, "x IN UNNEST(array): InList holds items or a subquery only")
        if node.args.get("field") is not None:
            return self.opaque("in.field", node, "IN with a field reference")
        query = node.args.get("query")
        sub = None
        if query is not None:
            sub = self.query(query.this if isinstance(query, exp.Subquery) and not query.args.get("alias")
                             and not any(query.args.get(k) for k in ("order", "limit", "offset")) else query)
        return S.InList(value=self.expr(node.this), items=tuple(self.expr(e) for e in node.expressions),
                        subquery=sub)

    def between(self, node: exp.Between) -> S.Between:
        return S.Between(value=self.expr(node.this), low=self.expr(node.args["low"]),
                         high=self.expr(node.args["high"]), symmetric=bool(node.args.get("symmetric")))

    def is_(self, node: exp.Is) -> Any:
        target = node.expression
        if isinstance(target, exp.Null):
            test = S.IsTest.null
        elif isinstance(target, exp.Boolean):
            test = S.IsTest.true if target.this else S.IsTest.false
        elif isinstance(target, exp.Var) and target.name.upper() == "UNKNOWN":
            test = S.IsTest.unknown
        elif isinstance(target, exp.JSON) or (isinstance(target, exp.Var) and target.name.upper() == "JSON"):
            test = S.IsTest.json
        else:
            return self.opaque("is.test", node, f"IS {self._text(target)} has no IsTest")
        result = S.IsPredicate(value=self.expr(node.this), test=test)
        return S.Not(operand=result) if node.args.get("negate") else result

    def exists(self, node: exp.Exists) -> S.Exists:
        return S.Exists(subquery=self.query(node.this))

    def case(self, node: exp.Case) -> Any:
        operand = node.this
        branches = tuple(S.CaseBranch(when=self.expr(i.this), then=self.expr(i.args["true"]))
                         for i in node.args.get("ifs") or [])
        default = node.args.get("default")
        return S.Case(operand=self.expr(operand) if operand is not None else None, branches=branches,
                      else_=self.expr(default) if default is not None else None)

    def cast(self, node: exp.Cast) -> Any:
        fmt = node.args.get("format")
        fmt_text = None
        if fmt is not None:
            if isinstance(fmt, exp.Literal):
                fmt_text = fmt.name
            else:
                return self.opaque("cast.format_expr", node, "CAST ... FORMAT with a non-literal format")
        for key in ("action", "default"):
            if node.args.get(key) is not None:
                return self.opaque(f"cast.{key}", node, f"CAST ... {key} (e.g. DEFAULT ... ON CONVERSION ERROR)")
        safe = isinstance(node, exp.TryCast) or bool(node.args.get("safe"))
        to = node.args["to"]
        return S.Cast(value=self.expr(node.this), to=self.data_type(to), safe=safe, format=fmt_text)

    def subquery_expr(self, node: exp.Expression) -> S.SubqueryExpression:
        return S.SubqueryExpression(query=self.query(node))

    def array(self, node: exp.Array) -> Any:
        items = node.expressions
        if len(items) == 1 and isinstance(items[0], (exp.Select, exp.Subquery, exp.SetOperation)):
            return S.SubqueryExpression(query=self.query(items[0]), as_array=True)
        return S.ArrayConstructor(items=tuple(self.expr(e) for e in items))

    def struct(self, node: exp.Struct) -> S.StructConstructor:
        return S.StructConstructor(fields=tuple(self.expr(e) for e in node.expressions))

    def map_(self, node: exp.Expression) -> Any:
        keys, values = node.args.get("keys"), node.args.get("values")
        if isinstance(keys, exp.Array) and isinstance(values, exp.Array):
            return S.MapConstructor(keys=tuple(self.expr(k) for k in keys.expressions),
                                    values=tuple(self.expr(v) for v in values.expressions))
        if keys is None and values is None:
            return S.MapConstructor()
        return self.function(node)

    def dot(self, node: exp.Dot) -> Any:
        right = node.expression
        if isinstance(right, exp.Func):
            call = self.expr(right)
            schema = tuple(p.name for p in node.this.parts) if isinstance(node.this, exp.Column) else (_ident(node.this),)
            if isinstance(call, S.FunctionCall):
                return _replace(call, schema_path=schema + call.schema_path)
            return self.opaque("dot.qualified_call", node, "schema-qualified aggregate or special call: no schema_path")
        base = self.expr(node.this)
        step = S.PathStep(field=_ident(right)) if isinstance(right, (exp.Identifier, exp.Var, exp.Column)) else \
            S.PathStep(index=self.expr(right))
        if isinstance(base, S.PathAccess) and base.syntax == "dot":
            return _replace(base, steps=base.steps + (step,))
        return S.PathAccess(base=base, steps=(step,), syntax="dot")

    def bracket(self, node: exp.Bracket) -> Any:
        steps = []
        for e in node.expressions:
            if isinstance(e, exp.Slice):
                return self.opaque("path.slice", node, "arr[a:b] slice has no PathStep")
            steps.append(S.PathStep(index=self.expr(e)))
        if not steps:
            return self.opaque("path.empty_bracket", node, "empty brackets")
        if node.args.get("offset") or node.args.get("safe"):
            self.dropped("path.index_base", node,
                         "OFFSET()/ORDINAL()/SAFE_ index: PathStep has no index base or safe flag")
        base = self.expr(node.this)
        if isinstance(base, S.PathAccess) and base.syntax == "bracket":
            return _replace(base, steps=base.steps + tuple(steps))
        return S.PathAccess(base=base, steps=tuple(steps), syntax="bracket")

    def lambda_(self, node: exp.Lambda) -> S.Lambda:
        return S.Lambda(params=tuple(_ident(p) for p in node.expressions), body=self.expr(node.this))

    def named_argument(self, node: exp.Expression) -> S.NamedArgument:
        return S.NamedArgument(name=_ident(node.this), value=self.expr(node.expression))

    def alias_expr(self, node: exp.Alias) -> S.NamedArgument:
        """`expr AS name` inside a call (STRUCT(a AS x))."""
        return S.NamedArgument(name=node.alias, value=self.expr(node.this))

    def interval(self, node: exp.Interval) -> Any:
        unit_node = node.args.get("unit")
        unit = end_unit = None
        if isinstance(unit_node, exp.IntervalSpan):
            unit, end_unit = self._time_unit(unit_node.this), self._time_unit(unit_node.expression)
            if unit is None or end_unit is None:
                return self.opaque("interval.unit", node, f"interval unit {self._text(unit_node)} not in TimeUnit")
        elif unit_node is not None:
            unit = self._time_unit(unit_node)
            if unit is None:
                return self.opaque("interval.unit", node, f"interval unit {self._text(unit_node)} not in TimeUnit")
        value = node.this
        return S.IntervalLiteral(value=self.expr(value) if value is not None else S.Literal_(value=None), unit=unit,
                                 end_unit=end_unit)

    def _time_unit(self, node: Any) -> TimeUnit | None:
        word = _ident(node).lower()
        word = _TIME_UNIT_ALIASES.get(word, word)
        return _TIME_UNITS.get(word)

    # functions

    def _function_name(self, node: exp.Expression) -> str:
        """The name as written when sqlglot kept its token position; otherwise
        the dialect's own spelling of the canonical function."""
        if isinstance(node, exp.Anonymous):
            return str(node.this).lower() if not isinstance(node.this, exp.Expression) else _ident(node.this).lower()
        written = self._meta_name(node)
        if written:
            return written
        m = re.match(r"\s*([A-Za-z_][\w$]*)\s*\(", self._text(node))
        if m:
            return m.group(1).lower()
        return node.sql_name().lower()

    def _meta_name(self, node: exp.Expression) -> str | None:
        """The function name token as it stands in the source text, if sqlglot kept its position."""
        meta = getattr(node, "_meta", None) or {}
        if "start" in meta and "end" in meta:
            text = self.sql_text[meta["start"]:meta["end"] + 1]
            if re.fullmatch(r"[A-Za-z_][\w$]*", text):
                return text.lower()
        return None

    def _call_args(self, node: exp.Expression) -> list[Any]:
        """Arguments in the order the dialect writes them.

        sqlglot stores a typed function's arguments by role (DATE_TRUNC('day',
        ds) becomes TimestampTrunc(this=ds, unit=DAY)). To keep the written
        order, the call is written back in the source dialect and re-read as an
        anonymous call. Calls with special syntax (EXTRACT(x FROM y), ORDER BY
        or SEPARATOR inside the call) cannot be re-read that way and keep
        sqlglot's role order; ``self.canonical_order_calls`` counts them."""
        if isinstance(node, exp.Anonymous):
            return list(node.expressions)
        written = self._written_args(node)
        if written is not None:
            return written
        self.canonical_order_calls += 1
        return self._canonical_args(node)

    def _canonical_args(self, node: exp.Expression) -> list[Any]:
        out: list[Any] = []
        for key in node.arg_types:
            v = node.args.get(key)
            if v is None or isinstance(v, bool):
                continue
            if isinstance(v, list):
                out.extend(v)
            elif isinstance(v, (exp.Expression, str)):
                out.append(v)
        return out

    def _written_args(self, node: exp.Expression) -> list[Any] | None:
        """Order the original argument nodes as the dialect writes them.

        The call is generated in the source dialect and re-read as an
        anonymous call; each re-read argument is matched to an original
        argument by its text. Only the order is taken from the re-read, so no
        generator rewrite (e.g. a CAST added for typed division) leaks in. A
        re-read argument that matches nothing is used only if it is a leaf
        (DATE_TRUNC's unit is a Var in sqlglot but a string literal in text)."""
        text = self._text(node)
        m = re.match(r"\s*[A-Za-z_][\w$]*\s*\(", text)
        if not m or not text.rstrip().endswith(")"):
            return None
        try:
            probe = sqlglot.parse_one("__cam_fn__(" + text[m.end():], read=self.dialect)
        except Exception:
            return None
        if not (isinstance(probe, exp.Anonymous) and str(probe.this).lower() == "__cam_fn__"):
            return None
        canonical = [a for a in self._canonical_args(node) if isinstance(a, exp.Expression)]
        written = list(probe.expressions)
        if len(written) != len(canonical):
            return None
        texts = [self._text(a) for a in canonical]
        used: set[int] = set()
        out: list[Any] = []
        for w in written:
            wt = self._text(w)
            idx = next((i for i, t in enumerate(texts) if i not in used and t == wt), None)
            if idx is not None:
                used.add(idx)
                out.append(canonical[idx])
            elif isinstance(w, (exp.Literal, exp.Var, exp.Null, exp.Boolean)):
                w._meta = None
                out.append(w)
            else:
                return None
        return out

    def function(self, node: exp.Expression) -> Any:
        if not isinstance(node, (exp.Anonymous, exp.Extract)) and self._meta_name(node) is None:
            text = self._text(node)
            if text.upper().startswith("EXTRACT("):
                # YEAR(d) and friends are EXTRACT(YEAR FROM d) in some dialects; the unit
                # is implied by sqlglot's class, so read it back from the dialect's text.
                try:
                    parsed = sqlglot.parse_one(text, read=self.dialect)
                except Exception:
                    parsed = None
                if isinstance(parsed, exp.Extract) and node.this is not None and len(self._canonical_args(node)) == 1:
                    return S.FunctionCall(name="extract", args=(self.expr(parsed.this), self.expr(node.this)))
        name = self._function_name(node)
        raw_args = self._call_args(node)
        distinct = False
        order: tuple = ()
        args: list[Any] = []
        for a in raw_args:
            if isinstance(a, exp.Order) and a.this is not None:
                order = self.order_by(a)
                a = a.this
            if isinstance(a, exp.Distinct):
                distinct = True
                args.extend(self.expr(e) for e in a.expressions)
                continue
            if isinstance(a, exp.JSONKeyValue):  # JSON_OBJECT('k': v) is JSON_OBJECT('k', v)
                args.extend((self.expr(a.this), self.expr(a.expression)))
                continue
            if isinstance(a, (exp.IgnoreNulls, exp.RespectNulls)):
                return self.opaque("call.null_treatment_arg", node, "IGNORE/RESPECT NULLS inside the argument list")
            args.append(self.expr(a))
        is_agg = (isinstance(node, exp.AggFunc) or name in _KNOWN_AGGREGATES or distinct or bool(order)) \
            and name not in _WINDOW_ONLY
        if is_agg:
            return S.AggregateCall(name=name, args=tuple(args), distinct=distinct, order_by=order)
        if distinct or order:
            return self.opaque("call.scalar_modifiers", node, "DISTINCT or ORDER BY in a scalar call")
        return S.FunctionCall(name=name, args=tuple(args))

    def aggregate_wrapper(self, node: exp.Expression) -> Any:
        """FILTER (WHERE ...), WITHIN GROUP (ORDER BY ...), IGNORE/RESPECT NULLS
        around an aggregate call."""
        inner = self.expr(node.this)
        if isinstance(inner, S.OpaqueExpression):
            return inner
        if isinstance(inner, S.FunctionCall) and isinstance(node, exp.WithinGroup):
            inner = S.AggregateCall(name=inner.name, args=inner.args)  # RANK(x) WITHIN GROUP: hypothetical set
        if not isinstance(inner, S.AggregateCall):
            what = type(node).__name__
            return self.opaque(f"call.{what.lower()}_on_scalar", node,
                               f"{what} on a {getattr(inner, 'kind', '?')}: only AggregateCall carries it")
        if isinstance(node, exp.Filter):
            cond = node.expression.this if isinstance(node.expression, exp.Where) else node.expression
            return _replace(inner, filter=self.expr(cond))
        if isinstance(node, exp.WithinGroup):
            return _replace(inner, within_group=self.order_by(node.expression))
        nt = S.NullTreatment.ignore if isinstance(node, exp.IgnoreNulls) else S.NullTreatment.respect
        return _replace(inner, null_treatment=nt)

    # data types

    def data_type(self, node: Any) -> DataType:
        if not isinstance(node, exp.DataType):
            return DataType(family=TypeFamily.unknown, native_name=self._text(node))
        tname = node.this.name if hasattr(node.this, "name") else str(node.this)
        family = _TYPE_FAMILY.get(tname)
        native = self._text(node)
        if family is None:
            self.misfit("datatype.family", "approximated", node, f"type {tname} has no TypeFamily; held as unknown")
            family = TypeFamily.unknown
        params = [p for p in node.expressions if not isinstance(p, (exp.DataType, exp.ColumnDef))]
        nested = [p for p in node.expressions if isinstance(p, (exp.DataType, exp.ColumnDef))]
        nums = []
        for p in params:
            v = p.this if isinstance(p, exp.DataTypeParam) else p
            if isinstance(v, exp.Literal) and not v.is_string and v.this.isdigit():
                nums.append(int(v.this))
        kw: dict[str, Any] = {}
        if family == TypeFamily.decimal or family == TypeFamily.float:
            if nums:
                kw["precision"] = nums[0]
            if len(nums) > 1:
                kw["scale"] = nums[1]
        elif family in (TypeFamily.string, TypeFamily.binary):
            if nums:
                kw["length"] = nums[0]
        elif nums:
            kw["precision"] = nums[0]
        if family == TypeFamily.array and nested:
            kw["element"] = self.data_type(nested[0])
        elif family == TypeFamily.map and len(nested) == 2:
            kw["key"] = self.data_type(nested[0])
            kw["element"] = self.data_type(nested[1])
            self.misfit("datatype.map_value", "approximated", node,
                        "DataType has no `value` field for maps; value type held in `element`")
        elif family == TypeFamily.struct and nested:
            members = []
            for c in nested:
                if isinstance(c, exp.ColumnDef):
                    members.append(StructMember(name=c.name, data_type=self.data_type(c.args.get("kind"))))
                else:
                    self.misfit("datatype.struct_unnamed", "dropped", c, "unnamed struct member")
            kw["members"] = tuple(members)
        return DataType(family=family, native_name=native, **kw)


# ---------------------------------------------------------------------------
# Entry points


def _split(sql: str, dialect: str | None) -> list[exp.Expression | None]:
    return [t for t in sqlglot.parse(sql, read=dialect) if t is not None]


def parse_detailed(sql: str, dialect: str | None) -> ParseOutcome:
    """Parse SQL text and map it to CAM, recording every misfit."""
    out = ParseOutcome()
    try:
        trees = _split(sql, dialect)
    except (ParseError, TokenError) as e:
        out.sqlglot_error = f"{type(e).__name__}: {str(e).splitlines()[0][:200]}"
        return out
    except Exception as e:  # sqlglot internal failure
        out.sqlglot_error = f"{type(e).__name__}: {str(e)[:200]}"
        return out
    for tree in trees:
        mapper = CamMapper(sql, dialect)
        if isinstance(tree, exp.Command):
            out.sqlglot_unsupported.append(_ident(tree.this))
            out.statements.append(S.OtherStatement(text=mapper._text(tree), statement_type="Command"))
            continue
        is_statement = isinstance(tree, _STATEMENT_TYPES) or not mapper.has_expression_handler(tree)
        try:
            if isinstance(tree, (exp.Alias, exp.Aliases)) and not is_statement:
                # A bare "expr AS name" is a select item, not an expression; keep the expression.
                mapper.misfit("bare.alias", "dropped", tree, "top-level alias outside a select list")
                tree = tree.this
            if isinstance(tree, exp.DataType):
                out.expressions.append(mapper.data_type(tree))
                out.pairs.append((tree, out.expressions[-1]))
            elif is_statement:
                out.statements.append(mapper.statement(tree))
                out.pairs.append((tree, out.statements[-1]))
            else:
                out.expressions.append(mapper.expr(tree))
                out.pairs.append((tree, out.expressions[-1]))
        except Unmappable as u:
            mapper.misfit(u.code, "statement", u.node, u.detail)
            out.statements.append(S.OtherStatement(text=mapper._text(tree), statement_type=f"unmappable:{u.code}"))
        out.misfits.extend(mapper.misfits)
    return out


def parse(sql: str, dialect: str | None) -> list[Any]:
    """Parse SQL text into CAM Statements. Bare expressions (not statements)
    come back as OtherStatement; use ``parse_detailed`` to get them typed."""
    o = parse_detailed(sql, dialect)
    if o.sqlglot_error:
        raise ValueError(o.sqlglot_error)
    return o.statements + [S.OtherStatement(text=str(e.model_dump(mode="json")), statement_type="bare_expression")
                           for e in o.expressions]
