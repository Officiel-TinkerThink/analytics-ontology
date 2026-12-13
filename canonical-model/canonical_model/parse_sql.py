"""Parse SQL text into CAM v4 instances (``canonical_model.sql``).

v4 (round-3 critic S3-01..S3-20): the mapper reads the SOURCE TEXT wherever
sqlglot normalises at parse time (function arguments, names, date parts,
window frames, alias columns), so a "clean" parse means the CAM says what the
text says. Out-of-scope statement families become ``OutOfScopeStatement``
(not a gap); comments are kept as source spans only.

Adopted from the round-2 tester's parser (sqlglot 30.x) and moved to the v3
shapes: Operator/Containment/PathAccess instead of Arithmetic, UNNEST and
VALUES as TableFunctionRef / DerivedTable(ValuesQuery) (J1), exact numeric
literals as text (T02), ConflictClause / PartitionValue / BY NAME (T03),
SELECT INTO (T05), slices and index bases (T06), IGNORE NULLS on window
functions (T08), ASOF MATCH_CONDITION and Oracle (+) (T12), LambdaParamRef
(T14), quoted flags (T16), data-modifying CTEs (S2-13), and untyped SELECT
clauses held as OpaqueFragment (S2-02). A model rejection never escapes:
it becomes a ``model.rejected`` misfit and an OtherStatement.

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
from dataclasses import dataclass, field
from typing import Any, Callable, Iterable



import sqlglot  # noqa: E402
from pydantic import ValidationError  # noqa: E402
from sqlglot import exp  # noqa: E402
from sqlglot.errors import ErrorLevel, ParseError, TokenError  # noqa: E402
import logging  # noqa: E402

logging.getLogger("sqlglot").setLevel(logging.ERROR)

from . import sql as S
from .core import TimeUnit  # noqa: E402
from . import types as T  # noqa: E402
from .functions import BUILTIN_AGGREGATES  # noqa: E402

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
    comments: list[Any] = field(default_factory=list)       # SourceSpan of each comment (not modeled)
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

_O = S.OperatorOp
_ARITH: dict[type, S.OperatorOp] = {
    exp.Add: _O.add, exp.Sub: _O.sub, exp.Mul: _O.mul, exp.Div: _O.div, exp.IntDiv: _O.int_div, exp.Mod: _O.mod,
    exp.Pow: _O.pow, exp.DPipe: _O.concat, exp.BitwiseAnd: _O.bit_and, exp.BitwiseOr: _O.bit_or,
    exp.BitwiseXor: _O.bit_xor, exp.BitwiseLeftShift: _O.shift_left, exp.BitwiseRightShift: _O.shift_right,
}
# Boolean containment and overlap tests (T15): Containment, not an operator.
_CONTAIN: dict[type, S.ContainmentOp] = {
    exp.ArrayContainsAll: S.ContainmentOp.contains, exp.ArrayContainedBy: S.ContainmentOp.contained_by,
    exp.ArrayOverlaps: S.ContainmentOp.array_overlaps, exp.Overlaps: S.ContainmentOp.period_overlaps,
    exp.JSONBContains: S.ContainmentOp.contains,
}
# JSON operators are PathAccess steps (J1: one spelling).
_JSON_ACCESSOR: dict[type, S.PathAccessor] = {
    exp.JSONExtract: S.PathAccessor.arrow, exp.JSONExtractScalar: S.PathAccessor.arrow_text,
    exp.JSONBExtract: S.PathAccessor.hash_arrow, exp.JSONBExtractScalar: S.PathAccessor.hash_arrow_text,
}
# Binary operators the model has no op for: OperatorOp.other + op_native.
_OTHER_BINARY: dict[type, str] = {exp.Distance: "<->", exp.Adjacent: "-|-"}
# PostgreSQL jsonb operators (S3-05): Operator(other) with the operator as written, never a fake function.
for _cls, _op in (("JSONBPathExists", "@?"), ("JSONBContainsTopKey", "?"), ("JSONBContainsAnyTopKeys", "?|"),
                  ("JSONBContainsAllTopKeys", "?&"), ("JSONBDeleteAtPath", "#-")):
    if hasattr(exp, _cls):
        _OTHER_BINARY[getattr(exp, _cls)] = _op

_UNARY: dict[type, S.OperatorOp] = {exp.Neg: _O.neg, exp.BitwiseNot: _O.bit_not, exp.Prior: _O.prior}

_COMPARE: dict[type, S.ComparisonOp] = {
    exp.EQ: S.ComparisonOp.eq, exp.NEQ: S.ComparisonOp.neq, exp.LT: S.ComparisonOp.lt,
    exp.LTE: S.ComparisonOp.lte, exp.GT: S.ComparisonOp.gt, exp.GTE: S.ComparisonOp.gte,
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

# sqlglot type name -> canonical shape (D-INT-TYPES: the parser builds TYPES'
# shape classes directly; an unknown name becomes an OpaqueType and a misfit).
_INT_BITS = {"TINYINT": 8, "UTINYINT": 8, "SMALLINT": 16, "USMALLINT": 16, "SMALLSERIAL": 16, "MEDIUMINT": 32,
             "UMEDIUMINT": 32, "INT": 32, "UINT": 32, "SERIAL": 32, "BIGINT": 64, "UBIGINT": 64, "BIGSERIAL": 64,
             "INT128": 128, "UINT128": 128, "INT256": 256, "UINT256": 256}
_TYPE_SHAPE: dict[str, str] = {}
for _shape, _names in {
    "boolean": "BOOLEAN",
    "decimal": "DECIMAL DECIMAL32 DECIMAL64 DECIMAL128 DECIMAL256 BIGDECIMAL UDECIMAL MONEY SMALLMONEY NUMBER",
    "float": "FLOAT DOUBLE UDOUBLE",
    "string": "CHAR NCHAR VARCHAR NVARCHAR TEXT MEDIUMTEXT LONGTEXT TINYTEXT NAME BPCHAR STRING",
    "binary": "BINARY VARBINARY BLOB MEDIUMBLOB LONGBLOB TINYBLOB IMAGE BYTEA",
    "date": "DATE DATE32",
    "time": "TIME TIMETZ",
    "timestamp": "DATETIME DATETIME2 DATETIME64 SMALLDATETIME TIMESTAMP TIMESTAMPNTZ TIMESTAMP_S TIMESTAMP_MS "
                 "TIMESTAMP_NS TIMESTAMPTZ TIMESTAMPLTZ DATETIMEOFFSET",
    "interval": "INTERVAL",
    "simple": "UUID UNIQUEIDENTIFIER JSON JSONB VARIANT SUPER NULL UNKNOWN",
    "array": "ARRAY LIST",
    "map": "MAP",
    "struct": "STRUCT OBJECT",
    "geography": "GEOGRAPHY",
}.items():
    for _n in _names.split():
        _TYPE_SHAPE[_n] = _shape
for _n in _INT_BITS:
    _TYPE_SHAPE[_n] = "integer"
_SIMPLE_NAME = {"UUID": "uuid", "UNIQUEIDENTIFIER": "uuid", "JSON": "json", "JSONB": "json", "VARIANT": "variant",
                "SUPER": "variant", "NULL": "null", "UNKNOWN": "unknown"}
_TZ = {"TIMESTAMPTZ": T.TimeZoneSemantics.instant, "TIMESTAMPLTZ": T.TimeZoneSemantics.instant,
       "DATETIMEOFFSET": T.TimeZoneSemantics.offset}
_TYPED_STRING = {"hex": T.BinaryType, "bit": lambda: T.BinaryType(unit="bits"), "bytes": T.BinaryType,
                 "national": T.StringType}

_CREATE_KINDS = {"TABLE", "VIEW"}

# sqlglot statement classes that the model places out of scope (D-STMT).
# Spellings a dialect may write for one sqlglot function class; used only to read the
# name back from the source text (never to invent one).
_CALL_SYNONYMS: dict[str, tuple[str, ...]] = {
    "Substring": ("substr", "substring", "mid"), "CurrentTimestamp": ("now", "current_timestamp", "getdate"),
    "Length": ("length", "len", "char_length", "character_length"), "Lower": ("lower", "lcase"),
    "Upper": ("upper", "ucase"), "Ceil": ("ceil", "ceiling"), "Pow": ("pow", "power"),
    "Coalesce": ("coalesce", "ifnull", "nvl"), "If": ("if", "iif", "iff"),
}

_STATEMENT_TYPES = (exp.Query, exp.Values, exp.Insert, exp.Update, exp.Delete, exp.Merge, exp.Create)


_OPEN_CLOSE = {"(": ")", "[": "]", "{": "}"}


def _skip_quoted(text: str, i: int) -> int:
    """Index just after a quoted run starting at text[i] ('...', "...", `...`, $$...$$)."""
    q = text[i]
    if q == "$":
        m = re.match(r"\$[A-Za-z_]*\$", text[i:])
        if not m:
            return i + 1
        end = text.find(m.group(0), i + len(m.group(0)))
        return len(text) if end < 0 else end + len(m.group(0))
    j = i + 1
    while j < len(text):
        if text[j] == q:
            if j + 1 < len(text) and text[j + 1] == q:
                j += 2
                continue
            return j + 1
        if text[j] == "\\" and q == "'":
            j += 2
            continue
        j += 1
    return len(text)


def _skip_comment(text: str, i: int) -> int | None:
    if text.startswith("--", i):
        end = text.find("\n", i)
        return len(text) if end < 0 else end
    if text.startswith("/*", i) and not text.startswith("/*+", i):
        end = text.find("*/", i + 2)
        return len(text) if end < 0 else end + 2
    return None


def comment_spans(text: str) -> list[tuple[int, int]]:
    """[start, end) of every comment outside strings (optimizer hints excluded)."""
    out, i = [], 0
    while i < len(text):
        c = text[i]
        if c in "'\"`" or (c == "$" and re.match(r"\$[A-Za-z_]*\$", text[i:])):
            i = _skip_quoted(text, i)
            continue
        end = _skip_comment(text, i)
        if end is not None:
            out.append((i, end))
            i = end
            continue
        i += 1
    return out


def _match_paren(text: str, i: int) -> int | None:
    """Index of the bracket closing the one at text[i], skipping strings and comments."""
    stack = [_OPEN_CLOSE[text[i]]]
    j = i + 1
    while j < len(text):
        c = text[j]
        if c in "'\"`":
            j = _skip_quoted(text, j)
            continue
        end = _skip_comment(text, j)
        if end is not None:
            j = end
            continue
        if c in _OPEN_CLOSE:
            stack.append(_OPEN_CLOSE[c])
        elif stack and c == stack[-1]:
            stack.pop()
            if not stack:
                return j
        j += 1
    return None


def _top_level_words(text: str) -> set[str]:
    """Upper-case words written at bracket depth 0 of text, outside strings."""
    words, depth, i, start = set(), 0, 0, None
    buf = []
    while i < len(text):
        c = text[i]
        if c in "'\"`":
            i = _skip_quoted(text, i)
            continue
        if c in "([{":
            depth += 1
            buf.append((i, " "))
        elif c in ")]}":
            depth -= 1
            buf.append((i, " "))
        else:
            buf.append((i, c if depth == 0 else " "))
        i += 1
    flat = "".join(ch for _, ch in buf)
    return {w.upper() for w in re.findall(r"[A-Za-z_]+", flat)}


# Keywords that make a call's argument list special syntax (EXTRACT(x FROM y),
# TRIM(BOTH ...), STRING_AGG(x ORDER BY y)): such calls are not re-read as a plain call.
_SPECIAL_CALL_WORDS = frozenset({
    "FROM", "IN", "FOR", "USING", "AS", "BOTH", "LEADING", "TRAILING", "ORDER", "SEPARATOR", "IGNORE", "RESPECT",
    "HAVING", "LIMIT", "ON", "RETURNING", "PASSING", "COLUMNS", "DISTINCT", "WITHIN", "EMPTY", "ERROR", "FORMAT",
    "PLACING", "SIMILAR", "ESCAPE", "KEEP", "OVER", "FILTER", "NULLS", "ALL", "WITH", "WITHOUT", "UNIQUE", "KEY",
    "VALUE", "ABSENT", "STRICT", "LAX", "WRAPPER", "QUOTES", "TYPE", "ENCODING", "CHARACTERS", "OCTETS",
})

# Dialects whose DATEADD/DATEDIFF/DATE_TRUNC take an unquoted unit first, abbreviations included.
_UNIT_FIRST_DIALECTS = frozenset({"snowflake", "tsql", "redshift", "databricks", "spark", "fabric", "teradata"})

_PSEUDO_COLUMNS = {"level": S.PseudoColumnName.level, "rownum": S.PseudoColumnName.rownum,
                   "rowid": S.PseudoColumnName.rowid, "connect_by_isleaf": S.PseudoColumnName.connect_by_isleaf,
                   "connect_by_iscycle": S.PseudoColumnName.connect_by_iscycle}

# Out-of-scope statement families (OutOfScopeStatement, S3-14): leading keyword -> kind.
_OOS = S.OutOfScopeKind
_OUT_OF_SCOPE_WORDS: dict[str, S.OutOfScopeKind] = {
    **{w: _OOS.procedural for w in ("DECLARE", "BEGIN", "IF", "LOOP", "WHILE", "FOR", "CALL", "DO", "EXECUTE IMMEDIATE",
                                    "RETURN", "LET", "CREATE PROCEDURE", "CREATE FUNCTION", "CREATE OR REPLACE PROCEDURE",
                                    "CREATE OR REPLACE FUNCTION", "CREATE TRIGGER", "RAISE", "OPEN", "FETCH", "CLOSE",
                                    "GO", "PRINT")},
    **{w: _OOS.access_control for w in ("GRANT", "REVOKE", "CREATE USER", "ALTER USER", "DROP USER", "CREATE ROLE",
                                        "ALTER ROLE", "DROP ROLE", "DENY")},
    **{w: _OOS.session for w in ("SET", "USE", "ALTER SESSION", "SHOW", "DESCRIBE", "DESC", "PRAGMA", "RESET",
                                 "UNSET", "LIST", "LS", "ATTACH", "DETACH", "INSTALL", "LOAD")},
    **{w: _OOS.plan_tooling for w in ("EXPLAIN", "ANALYZE", "PREPARE", "EXECUTE", "DEALLOCATE", "CACHE", "UNCACHE",
                                      "MSCK", "SUMMARIZE")},
    **{w: _OOS.transaction for w in ("COMMIT", "ROLLBACK", "SAVEPOINT", "RELEASE", "START TRANSACTION", "END",
                                     "LOCK", "UNLOCK", "ABORT")},
    **{w: _OOS.administration for w in ("ALTER WAREHOUSE", "KILL", "VACUUM", "OPTIMIZE", "CREATE INDEX", "DROP",
                                        "TRUNCATE", "CREATE SCHEMA", "CREATE DATABASE", "CREATE WAREHOUSE",
                                        "CREATE STAGE", "CREATE FILE FORMAT", "CREATE SEQUENCE", "CREATE TYPE",
                                        "CREATE EXTENSION", "CREATE STREAM", "CREATE TASK", "CREATE PIPE",
                                        "ALTER TASK", "ALTER PIPE", "COMMENT", "UNDROP", "CHECKPOINT", "REINDEX",
                                        "CLUSTER", "DBCC", "RENAME", "REFRESH")},
}
_OOS_CLASSES: dict[str, S.OutOfScopeKind] = {
    "Grant": _OOS.access_control, "Revoke": _OOS.access_control, "Set": _OOS.session, "Use": _OOS.session,
    "Describe": _OOS.session, "Pragma": _OOS.session, "Show": _OOS.session, "Transaction": _OOS.transaction,
    "Commit": _OOS.transaction, "Rollback": _OOS.transaction, "Drop": _OOS.administration,
    "Analyze": _OOS.plan_tooling, "Cache": _OOS.plan_tooling, "Uncache": _OOS.plan_tooling,
    "Refresh": _OOS.administration, "Kill": _OOS.administration, "Summarize": _OOS.plan_tooling,
    "Declare": _OOS.procedural, "Execute": _OOS.plan_tooling, "TruncateTable": _OOS.administration,
    "Comment": _OOS.administration, "Attach": _OOS.session, "Detach": _OOS.session, "Install": _OOS.session,
    "CreateFunction": _OOS.procedural, "CreateProcedure": _OOS.procedural, "CreateTrigger": _OOS.procedural,
    "CreateIndex": _OOS.administration, "CreateSchema": _OOS.administration, "CreateDatabase": _OOS.administration,
    "CreateSequence": _OOS.administration, "CreateType": _OOS.administration, "CreateStage": _OOS.administration,
    "LoadData": None,  # in scope (a load); not out of scope
}


def out_of_scope_kind(text: str) -> tuple[S.OutOfScopeKind, str] | None:
    """(kind, leading keywords) when the statement text starts with an out-of-scope keyword."""
    head = re.sub(r"\s+", " ", re.sub(r"^\s*(--[^\n]*\n|/\*.*?\*/|\s)*", "", text, flags=re.S)).upper()
    if re.fullmatch(r"BEGIN( WORK| TRANSACTION| TRAN)?;?|START TRANSACTION.*|COMMIT.*|ROLLBACK.*", head.strip()):
        return _OOS.transaction, head.strip().rstrip(";").split(" ")[0]
    for n in (3, 2, 1):
        words = " ".join(head.split(" ")[:n]).rstrip(";(")
        if words in ("LOAD DATA", "BEGIN TRANSACTION") and n == 2:
            return (None if words == "LOAD DATA" else (_OOS.transaction, words))  # type: ignore[return-value]
        if words in _OUT_OF_SCOPE_WORDS:
            return _OUT_OF_SCOPE_WORDS[words], words
    return None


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
        self._lambda_scope: list[set[str]] = []
        self._pending_limit_by: Any = None
        self.single_statement = False
        self._hierarchical = bool(re.search(r"\bconnect\s+by\b", sql_text, re.IGNORECASE))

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

    def held(self, code: str, clause: str, node: Any, detail: str = "") -> S.OpaqueFragment:
        """Keep an untyped clause as an OpaqueFragment (S2-02); it is still a counted gap."""
        self.misfit(code, "held", node, detail or f"{clause} kept as text")
        return S.OpaqueFragment(clause=clause, text=self._text(node), reason=detail or code, dialect=self.dialect)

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
        if isinstance(node, exp.Pivot) and node.this is not None:
            return self.pivot_statement(node)
        if isinstance(node, exp.Query):
            return S.SelectStatement(query=self.query(node))
        if isinstance(node, exp.Values):
            return S.SelectStatement(query=self.values_query(node))
        if isinstance(node, exp.MultitableInserts):
            return self.multi_insert(node)
        if isinstance(node, exp.Copy):
            return self.copy(node)
        if isinstance(node, exp.LoadData):
            return self.load_data(node)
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
        return self.other_statement(node, type(node).__name__)

    def other_statement(self, node: Any, statement_type: str) -> Any:
        """A statement CAM does not type: OutOfScopeStatement when its family is
        declared out of scope (not a gap), else OtherStatement (a gap)."""
        text = self._text(node) if isinstance(node, exp.Expression) else str(node)
        cls_kind = _OOS_CLASSES.get(statement_type)
        hit = out_of_scope_kind(self._source_of(node) or text)
        if hit is not None or cls_kind is not None:
            kind, words = hit if hit is not None else (cls_kind, statement_type.upper())
            return S.OutOfScopeStatement(category=kind, reason=S.OUT_OF_SCOPE_REASONS[kind], statement_type=words,
                                         text=text)
        return S.OtherStatement(text=text, statement_type=statement_type)

    def _source_of(self, node: Any) -> str | None:
        """The source text of a top-level statement when the text holds one statement."""
        return self.sql_text if self.single_statement else None

    def pivot_statement(self, node: exp.Pivot) -> S.SelectStatement:
        """DuckDB PIVOT t ON c USING agg GROUP BY g: SELECT * FROM t PIVOT (...) (S3-14)."""
        source = self.from_item(node.this)
        aggs = []
        for e in node.args.get("using") or []:
            al = None
            if isinstance(e, exp.Alias):
                al, e = e.alias, e.this
            call = self.expr(e)
            if not isinstance(call, S.AggregateCall):
                raise Unmappable("pivot.aggregate", "PIVOT USING value is not an aggregate call", e)
            aggs.append(S.PivotAggregate(call=call, alias=al))
        if node.args.get("unpivot"):
            raise Unmappable("pivot.unpivot_statement", "DuckDB UNPIVOT statement", node)
        cols, values, mode = [], [], "any"
        for c in node.expressions:
            if isinstance(c, exp.In):
                cols.append(self.expr(c.this))
                for v in c.expressions:
                    al = None
                    if isinstance(v, (exp.PivotAlias, exp.Alias)):
                        al, v = _ident(v.args.get("alias")), v.this
                    values.append(S.PivotValue(value=self.expr(v), alias=al))
                mode = "list"
            else:
                cols.append(self.expr(c))
        if not aggs:
            raise Unmappable("pivot.no_using", "PIVOT statement without USING", node)
        group = node.args.get("group")
        item = S.PivotRef(source=source, aggregates=tuple(aggs), pivot_columns=tuple(cols), values_mode=mode,
                          values=tuple(values), statement_form=True,
                          group_by=tuple(self.expr(g) for g in group.expressions) if group is not None else ())
        return S.SelectStatement(query=S.QueryBlock(select=(S.StarItem(star=S.Star()),), from_items=(item,)))

    def multi_insert(self, node: exp.MultitableInserts) -> S.MultiInsertStatement:
        branches = []
        for ci in node.expressions:
            ins = ci.this if isinstance(ci, exp.ConditionalInsert) else ci
            targets = []
            for one in [ins]:
                tgt, cols = self._target(one.this)
                vals = ()
                if isinstance(one.expression, exp.Values):
                    rows = self._values_rows(one.expression)
                    vals = rows[0] if rows else ()
                elif one.expression is not None:
                    raise Unmappable("multi_insert.values", "INTO ... with a source other than VALUES", one)
                targets.append(S.InsertTarget(target=tgt, columns=cols, values=vals))
            cond = ci.args.get("expression") if isinstance(ci, exp.ConditionalInsert) else None
            is_else = bool(ci.args.get("else_")) if isinstance(ci, exp.ConditionalInsert) else False
            # consecutive INTOs under one WHEN share the branch
            if branches and cond is None and not is_else and branches[-1]["cond"] is not None and \
                    not self._when_written_before(ci):
                branches[-1]["targets"].extend(targets)
                continue
            branches.append({"cond": cond, "else": is_else, "targets": targets})
        return S.MultiInsertStatement(
            first=(node.args.get("kind") or "").upper() == "FIRST", overwrite=bool(node.args.get("overwrite")),
            branches=tuple(S.InsertBranch(condition=self.expr(b["cond"]) if b["cond"] is not None else None,
                                          is_else=b["else"], targets=tuple(b["targets"])) for b in branches),
            source=self.query(node.args["source"]), with_=self._with(node))

    @staticmethod
    def _when_written_before(ci: Any) -> bool:
        return False

    def _location(self, node: Any) -> S.StageRef | None:
        """@stage/path, 's3://...', '/tmp/f.csv' as a StageRef."""
        if isinstance(node, exp.Table) and isinstance(node.this, exp.Var) and node.this.name.startswith("@"):
            text = node.this.name[1:]
        elif isinstance(node, exp.Var) and node.name.startswith("@"):
            text = node.name[1:]
        elif isinstance(node, exp.Literal) and node.is_string:
            return S.StageRef(stage=node.this)
        else:
            return None
        stage, _, path = text.partition("/")
        return S.StageRef(stage=stage, path=path or None)

    def _copy_params(self, params: list) -> tuple[tuple, tuple]:
        fmt, opts = [], []
        for p in params or []:
            name = _ident(p.this) if isinstance(p, exp.CopyParameter) else type(p).__name__
            if isinstance(p, exp.CopyParameter) and name.upper() in ("FILE_FORMAT", "FORMAT_OPTIONS") and p.expressions:
                for q in p.expressions:
                    if isinstance(q, exp.Property):
                        fmt.append(S.Property(name=_ident(q.this), value=self._value_text(q.args.get("value"))))
                    else:
                        fmt.append(S.Property(name=type(q).__name__, value=self._text(q)))
                continue
            value = p.args.get("expression") if isinstance(p, exp.CopyParameter) else p
            if isinstance(p, exp.CopyParameter) and p.expressions:
                value = exp.Tuple(expressions=list(p.expressions))
            (fmt if name.upper() in ("FORMAT", "FILE_FORMAT") else opts).append(
                S.Property(name=name, value=self._value_text(value)))
        return tuple(fmt), tuple(opts)

    def _value_text(self, v: Any) -> str | None:
        if v is None:
            return None
        if isinstance(v, exp.Literal):
            return v.this if v.is_string else str(v.this)
        if isinstance(v, (exp.Var, exp.Identifier)):
            return v.name
        return self._text(v)

    def copy(self, node: exp.Copy) -> S.CopyStatement:
        """COPY INTO / COPY FROM / COPY TO: the load edge of lineage (S3-14)."""
        into = node.args.get("kind") is not False          # FROM: load into `this`; TO: unload `this`
        this, cols = node.this, ()
        if isinstance(this, exp.Schema):
            cols = tuple(_ident(c) for c in this.expressions)
            this = this.this
        files = node.args.get("files") or []
        if len(files) != 1:
            raise Unmappable("copy.files", "COPY with several or no sources", node)
        other = files[0]
        fmt, opts = self._copy_params(node.args.get("params"))
        cred = node.args.get("credentials")
        if cred is not None and any(v for v in cred.args.values()):
            opts += (S.Property(name="CREDENTIALS", value=None),)   # never keep secrets
        kw: dict[str, Any] = {"columns": cols, "file_format": fmt, "options": opts}
        here_loc = self._location(this)
        if not into:   # COPY t TO 'file': unload
            kw["target_location"] = self._location(other)
            if isinstance(this, exp.Table) and here_loc is None:
                kw["source_table"] = self._target(this)[0]
            else:
                kw["source_query"] = self.query(this)
        else:
            if here_loc is not None:
                kw["target_location"] = here_loc
            else:
                kw["target_table"] = self._target(this)[0]
            loc = self._location(other)
            if loc is not None:
                kw["source_location"] = loc
            elif isinstance(other, exp.Table):
                kw["source_table"] = self._target(other)[0]
            else:
                kw["source_query"] = self.query(other)
        if kw.get("target_location") is None and not into:
            raise Unmappable("copy.target", "COPY TO a non-location", node)
        return S.CopyStatement(**kw)

    def load_data(self, node: exp.LoadData) -> S.CopyStatement:
        """LOAD DATA [LOCAL] INFILE / BigQuery LOAD DATA INTO ... FROM FILES (...)."""
        target, _ = self._target(node.this)
        files = node.args.get("files") or node.args.get("inpath")
        fmt, opts, uri = [], [], None
        if isinstance(files, exp.Properties):
            for p in files.expressions:
                if isinstance(p, exp.Property) and _ident(p.this).lower() == "uris":
                    v = p.args.get("value")
                    items = v.expressions if isinstance(v, exp.Array) else [v]
                    uri = ",".join(i.this if isinstance(i, exp.Literal) else self._text(i) for i in items)
                elif isinstance(p, exp.FileFormatProperty):
                    fmt.append(S.Property(name="format", value=self._value_text(p.this)))
                elif isinstance(p, exp.Property):
                    opts.append(S.Property(name=_ident(p.this), value=self._value_text(p.args.get("value"))))
        elif isinstance(files, exp.Literal):
            uri = files.this
        if uri is None:
            raise Unmappable("load.source", "LOAD DATA without a file source", node)
        return S.CopyStatement(target_table=target, source_location=S.StageRef(stage=uri),
                               file_format=tuple(fmt), options=tuple(opts))

    def _target(self, node: exp.Expression) -> tuple[S.TableRef, tuple[str, ...]]:
        """Target table of a DML/DDL statement, plus a column list from a Schema."""
        cols: tuple[str, ...] = ()
        if isinstance(node, exp.Schema):
            cols = tuple(_ident(c) for c in node.expressions if isinstance(c, (exp.Identifier, exp.Column)))
            node = node.this
        if not isinstance(node, exp.Table) or not isinstance(node.this, exp.Identifier):
            raise Unmappable("stmt.target_not_table", "statement target is not a plain table", node)
        self._target_partition = ()
        if node.args.get("partition") is not None:
            self._target_partition = self.partition_values(node.args["partition"])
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
        directory = None
        if isinstance(node.this, exp.Directory):
            d = node.this
            directory = S.DirectoryTarget(path=d.this.this if isinstance(d.this, exp.Literal) else self._text(d.this),
                                          local=bool(d.args.get("local")))
            if d.args.get("row_format") is not None:
                self.dropped("insert.directory_row_format", d, "ROW FORMAT on a directory target")
            target, cols = None, ()
        else:
            target, cols = self._target(node.this)
        source = None
        if node.expression is not None:
            source = self.query(node.expression)
        conflict = node.args.get("conflict")
        conflict = self.on_conflict(conflict) if conflict is not None else None
        alt = node.args.get("alternative")
        alternative = None
        if alt:
            alternative = str(alt).lower()
            if alternative not in ("replace", "ignore", "abort", "fail", "rollback"):
                self.dropped("insert.alternative", node, f"INSERT OR {alt} has no value")
                alternative = None
        if node.args.get("ignore"):
            alternative = "ignore"
        partition = getattr(self, "_target_partition", ())
        self._unhandled_args(node, {"this", "expression", "conflict", "alternative", "ignore", "partition",
                                    "by_name", "with_", "returning", "overwrite", "default", "exists", "where"},
                             "insert")
        if node.args.get("exists"):
            self.dropped("insert.if_exists", node, "INSERT ... IF [NOT] EXISTS has no slot")
        by_name = bool(node.args.get("by_name"))
        rw = node.args.get("where")
        if rw is not None:
            rw = self.expr(rw.this if isinstance(rw, exp.Where) else rw)
        return S.InsertStatement(with_=self._with(node), target=target, target_directory=directory,
                                 replace_where=rw, columns=() if by_name else cols,
                                 source=source, by_name=by_name, partition=partition, alternative=alternative,
                                 overwrite=bool(node.args.get("overwrite")), conflict=conflict,
                                 returning=self._returning(node))

    def partition_values(self, node: exp.Expression) -> tuple:
        out = []
        for e in node.expressions:
            if isinstance(e, (exp.EQ, exp.PropertyEQ)):
                out.append(S.PartitionValue(column=_ident(e.this), value=self.expr(e.expression)))
            else:
                out.append(S.PartitionValue(column=_ident(e)))
        return tuple(out)

    def on_conflict(self, node: exp.OnConflict) -> S.ConflictClause:
        keys = tuple(self.expr(k.this if isinstance(k, exp.Ordered) else k)
                     for k in (node.args.get("conflict_keys") or []))
        constraint = node.args.get("constraint")
        ip = node.args.get("index_predicate")
        cond = node.args.get("where")
        cond = self.expr(cond.this) if cond is not None else None
        action = node.args.get("action")
        action_text = _ident(action).upper() if action is not None else ""
        assignments = tuple(self.assignment(e) for e in node.expressions)
        update = bool(node.args.get("duplicate") or assignments or "UPDATE" in action_text)
        if isinstance(ip, exp.Where):
            ip = ip.this
        return S.ConflictClause(target_columns=keys, constraint=_ident(constraint) if constraint is not None else None,
                                target_where=self.expr(ip) if ip is not None else None,
                                action="update" if update else "do_nothing", assignments=assignments, where=cond)

    def _assigned_value(self, node: Any) -> Any:
        """SET c = DEFAULT: the DEFAULT keyword, never a column named DEFAULT (S3-12)."""
        if isinstance(node, (exp.Column, exp.Var)) and not (isinstance(node, exp.Column) and node.table) \
                and node.name.upper() == "DEFAULT" and not (isinstance(node, exp.Column) and node.this.args.get("quoted")):
            return S.Keyword(word=node.name)
        return self.expr(node)

    def assignment(self, node: exp.Expression) -> S.Assignment:
        if isinstance(node, (exp.EQ, exp.PropertyEQ)) and isinstance(node.this, (exp.Column, exp.Identifier)):
            col = node.this
            parts = tuple(p.name for p in col.parts) if isinstance(col, exp.Column) else (col.name,)
            return S.Assignment(columns=(parts,), value=self._assigned_value(node.expression))
        if isinstance(node, exp.EQ) and isinstance(node.this, (exp.Tuple, exp.Paren)):
            cols = node.this.expressions if isinstance(node.this, exp.Tuple) else [node.this.this]
            if all(isinstance(c, exp.Column) for c in cols):
                return S.Assignment(columns=tuple(tuple(p.name for p in c.parts) for c in cols),
                                    value=self.expr(node.expression))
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
        self._unhandled_args(node, {"this", "using", "on", "whens", "with_", "returning"}, "merge")
        return S.MergeStatement(with_=self._with(node), target=target, source=self.from_item(node.args["using"]),
                                on=self.expr(node.args["on"]), clauses=clauses, returning=self._returning(node))

    def merge_clause(self, node: exp.When) -> S.MergeClause:
        if node.args.get("matched"):
            match = S.MergeMatch.matched
        elif node.args.get("source"):
            match = S.MergeMatch.not_matched_by_source
        else:
            match = S.MergeMatch.not_matched_by_target
        kw: dict[str, Any] = {"match": match}
        cond = node.args.get("condition")
        if cond is not None:
            kw["condition"] = self.expr(cond)
        then = node.args.get("then")
        if isinstance(then, exp.Update):
            if any(isinstance(e, exp.Star) for e in then.expressions) or not then.expressions:
                return S.MergeClause(action=S.MergeAction.update, all_columns=True, **kw)
            return S.MergeClause(action=S.MergeAction.update,
                                 assignments=tuple(self.assignment(e) for e in then.expressions), **kw)
        if isinstance(then, exp.Insert):
            cols = then.this
            vals = then.expression
            if isinstance(cols, exp.Star) or cols is None and vals is None:
                return S.MergeClause(action=S.MergeAction.insert, all_columns=True, **kw)
            col_names = tuple(_ident(c) for c in (cols.expressions if isinstance(cols, exp.Tuple) else [cols])) if cols else ()
            values = tuple(self.expr(v) for v in (vals.expressions if isinstance(vals, exp.Tuple) else [vals])) if vals else ()
            return S.MergeClause(action=S.MergeAction.insert, insert_columns=col_names, insert_values=values, **kw)
        word = _ident(then).upper() if then is not None else ""
        if word == "DELETE":
            return S.MergeClause(action=S.MergeAction.delete, **kw)
        if "NOTHING" in word:
            return S.MergeClause(action=S.MergeAction.do_nothing, **kw)
        raise Unmappable("merge.action", f"MERGE action {word or type(then).__name__} has no value", node)

    def create(self, node: exp.Create) -> Any:
        kind = (node.args.get("kind") or "").upper()
        if kind not in _CREATE_KINDS:
            return self.other_statement(node, f"Create{kind.title()}")
        props = node.args.get("properties")
        prop_list = list(props.expressions) if props is not None else []
        object_kind = S.CreateKind.table if kind == "TABLE" else S.CreateKind.view
        properties: list[S.Property] = []
        flags: dict[str, Any] = {}
        refresh: dict[str, Any] = {}
        for p in prop_list:
            if isinstance(p, exp.TemporaryProperty):
                flags["temporary"] = True
            elif isinstance(p, exp.TransientProperty):
                flags["transient"] = True
            elif isinstance(p, exp.MaterializedProperty) and object_kind == S.CreateKind.view:
                object_kind = S.CreateKind.materialized_view
            elif isinstance(p, exp.ExternalProperty) and object_kind == S.CreateKind.table:
                object_kind = S.CreateKind.external_table
            elif isinstance(p, exp.DynamicProperty) and object_kind == S.CreateKind.table:
                object_kind = S.CreateKind.dynamic_table
            elif isinstance(p, exp.PartitionedByProperty):
                v = p.this
                items = v.expressions if isinstance(v, (exp.Schema, exp.Tuple)) else [v]
                flags["partition_by"] = tuple(self._ddl_key(i) for i in items)
            elif isinstance(p, (exp.ClusterProperty, exp.ClusteredByProperty, exp.Cluster)):
                items = p.expressions or ([p.this] if p.this is not None else [])
                flags["cluster_by"] = tuple(self._ddl_key(i) for i in items)
            elif type(p) is exp.Property and _ident(p.this).upper() == "TARGET_LAG":
                v = self._value_text(p.args.get("value")) or ""
                if v.upper() == "DOWNSTREAM":
                    refresh["downstream"] = True
                else:
                    lag = self._duration(v)
                    if lag is None:
                        properties.append(S.Property(name=_ident(p.this), value=v))
                    else:
                        refresh["target_lag"] = lag
            elif type(p) is exp.Property and _ident(p.this).upper() == "REFRESH_MODE":
                v = (self._value_text(p.args.get("value")) or "").lower()
                if v in ("auto", "full", "incremental"):
                    refresh["mode"] = S.DdlRefreshMode(v)
                else:
                    properties.append(S.Property(name=_ident(p.this), value=v))
            else:
                properties.append(self._property(p))
        this = node.this
        columns: list[S.ColumnDefinition] = []
        if isinstance(this, exp.Schema):
            for c in this.expressions:
                if isinstance(c, exp.ColumnDef):
                    columns.append(self.column_def(c))
                elif isinstance(c, exp.Identifier):
                    columns.append(S.ColumnDefinition(name=c.name))
                elif self._table_constraint(c) is not None:
                    flags.setdefault("constraints", []).append(self._table_constraint(c))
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
        clone = node.args.get("clone")
        if clone is not None and isinstance(clone.this, exp.Table):
            tref = self.table(clone.this)
            if not isinstance(tref, S.TableRef):
                raise Unmappable("create.clone_source", "CLONE of a non-table", clone)
            flags["clone_of"] = tref
            if clone.args.get("shallow"):
                flags["clone_depth"] = "shallow"
            elif re.search(r"\bdeep\s+clone\b", self.sql_text, re.IGNORECASE):
                flags["clone_depth"] = "deep"
            if clone.args.get("copy"):
                self.dropped("create.clone_copy", clone, "COPY (BigQuery table copy) has no slot")
        for flag in ("unique", "no_schema_binding", "begin", "indexes", "concurrently", "clustered"):
            if node.args.get(flag):
                self.dropped(f"create.{flag}", node, f"CREATE {flag} has no slot")
        if node.args.get("refresh"):
            self.dropped("create.refresh", node, "CREATE ... REFRESH flag")
        if object_kind in (S.CreateKind.materialized_view, S.CreateKind.dynamic_table):
            # BigQuery OPTIONS(enable_refresh = ..., refresh_interval_minutes = n) -> the one refresh slot (S3-16).
            opts = {pr.name.lower(): str(pr.value or "").strip("'\"").lower() for pr in properties}
            interval, enabled = opts.get("refresh_interval_minutes", ""), opts.get("enable_refresh")
            taken: set[str] = set()
            if enabled == "false":
                refresh["on_demand"] = True
                taken.add("enable_refresh")
            elif interval.isdigit():
                refresh["every"] = self._duration(f"{interval} minutes")
                taken |= {"refresh_interval_minutes"} | ({"enable_refresh"} if enabled == "true" else set())
            properties = [pr for pr in properties if pr.name.lower() not in taken]
        if refresh:
            flags["refresh"] = S.DdlRefresh(**refresh)
        if object_kind in (S.CreateKind.view, S.CreateKind.materialized_view, S.CreateKind.dynamic_table) \
                and query is None:
            raise Unmappable("create.view_without_query", "CREATE VIEW without AS query", node)
        return S.CreateStatement(object_kind=object_kind, target=target, replace=bool(node.args.get("replace")),
                                 if_not_exists=bool(node.args.get("exists")), columns=tuple(columns), query=query,
                                 properties=tuple(properties),
                                 **{k: tuple(v) if isinstance(v, list) else v for k, v in flags.items()})

    def _ddl_key(self, node: Any) -> Any:
        """A PARTITION BY / CLUSTER BY key: a column definition's name or an expression."""
        if isinstance(node, exp.ColumnDef):
            return S.ColumnRef(column=node.name)
        if isinstance(node, exp.Ordered):
            node = node.this
        return self.expr(node)

    def _property(self, p: Any) -> S.Property:
        """An engine option as name and value text; the value never repeats the name (S3-16)."""
        if type(p) is exp.Property:
            return S.Property(name=_ident(p.this), value=self._value_text(p.args.get("value")))
        name = type(p).__name__
        name = name[:-len("Property")] if name.endswith("Property") and name != "Property" else name
        name = re.sub(r"(?<!^)(?=[A-Z])", "_", name).lower()
        args = [v for k, v in p.args.items() if v is not None and v is not False]
        if not args or all(v is True for v in args):
            return S.Property(name=name)
        if len(args) == 1 and isinstance(args[0], exp.Expression):
            return S.Property(name=name, value=self._value_text(args[0]))
        if isinstance(p.args.get("expressions"), list) and len(args) == 1:
            return S.Property(name=name, value=", ".join(self._value_text(e) or "" for e in p.expressions))
        return S.Property(name=name, value=self._text(p))

    _DURATION = re.compile(r"\s*(\d+)\s*([A-Za-z]+)\s*")

    def _duration(self, text: str) -> Any:
        from .core import Duration
        m = self._DURATION.fullmatch(text)
        if not m:
            return None
        unit = self._time_unit(m.group(2))
        if unit is None:
            return None
        return Duration(quantity=int(m.group(1)), unit=unit)

    def _table_constraint(self, c: Any) -> S.Constraint | None:
        k = c.args.get("kind") if isinstance(c, exp.Constraint) and False else c
        name = None
        if isinstance(c, exp.Constraint):
            name = _ident(c.this)
            k = c.expressions[0] if c.expressions else None
        if isinstance(k, exp.PrimaryKey):
            return S.Constraint(constraint_type=S.ConstraintType.primary_key, name=name,
                                columns=tuple(_ident(e.this if isinstance(e, exp.Ordered) else e) for e in k.expressions))
        if isinstance(k, exp.UniqueColumnConstraint) and isinstance(k.this, exp.Schema):
            return S.Constraint(constraint_type=S.ConstraintType.unique, name=name,
                                columns=tuple(_ident(e) for e in k.this.expressions))
        if isinstance(k, exp.ForeignKey):
            ref = k.args.get("reference")
            tgt, rcols = None, ()
            if ref is not None and isinstance(ref.this, exp.Schema) and isinstance(ref.this.this, exp.Table):
                tgt, rcols = self._target(ref.this)
            elif ref is not None and isinstance(ref.this, exp.Table):
                tgt, _ = self._target(ref.this)
            return S.Constraint(constraint_type=S.ConstraintType.foreign_key, name=name,
                                columns=tuple(_ident(e) for e in k.expressions), references=tgt,
                                referenced_columns=rcols)
        if isinstance(k, exp.CheckColumnConstraint):
            return S.Constraint(constraint_type=S.ConstraintType.check, name=name, check=self.expr(k.this))
        return None

    def column_def(self, node: exp.ColumnDef) -> S.ColumnDefinition:
        constraints, default, comment = [], None, None
        extra_cd: dict[str, Any] = {}
        for c in node.args.get("constraints") or []:
            k = c.args.get("kind") if isinstance(c, exp.ColumnConstraint) else c
            if isinstance(k, exp.NotNullColumnConstraint):
                if not k.args.get("allow_null"):
                    constraints.append(S.Constraint(constraint_type=S.ConstraintType.not_null))
            elif isinstance(k, exp.PrimaryKeyColumnConstraint):
                constraints.append(S.Constraint(constraint_type=S.ConstraintType.primary_key))
            elif isinstance(k, exp.UniqueColumnConstraint):
                constraints.append(S.Constraint(constraint_type=S.ConstraintType.unique))
            elif isinstance(k, exp.CheckColumnConstraint):
                constraints.append(S.Constraint(constraint_type=S.ConstraintType.check, check=self.expr(k.this)))
            elif isinstance(k, exp.DefaultColumnConstraint):
                default = self.expr(k.this)
            elif isinstance(k, (exp.AutoIncrementColumnConstraint, exp.GeneratedAsIdentityColumnConstraint)):
                extra_cd["identity"] = True
            elif isinstance(k, exp.CollateColumnConstraint):
                extra_cd["collation"] = _ident(k.this)
            elif isinstance(k, exp.Reference):
                ref = k.this
                tgt, rcols = (self._target(ref) if isinstance(ref, (exp.Schema, exp.Table)) else (None, ()))
                constraints.append(S.Constraint(constraint_type=S.ConstraintType.foreign_key, references=tgt,
                                                referenced_columns=rcols))
            elif isinstance(k, exp.CommentColumnConstraint):
                comment = k.this.name if isinstance(k.this, exp.Literal) else self._text(k.this)
            elif isinstance(k, exp.ComputedColumnConstraint):
                stored = bool(k.args.get("persisted")) or bool(
                    re.search(r"generated\s+always\s+as\s*\(.*?\)\s*stored", self.sql_text, re.IGNORECASE | re.S))
                extra_cd["generated"] = S.GeneratedColumn(expression=self.expr(k.this), stored=stored)
            elif isinstance(k, exp.CharacterSetColumnConstraint):
                extra_cd["_charset"] = _ident(k.this)
            else:
                self.dropped("create.column_constraint", c, f"column constraint {type(k).__name__} has no slot")
        kind = node.args.get("kind")
        dt = self.data_type(kind) if kind is not None else None
        charset = extra_cd.pop("_charset", None)
        if charset is not None:
            if isinstance(dt, T.StringType):
                dt = _replace(dt, charset=charset)
            else:
                self.dropped("create.charset", node, "CHARACTER SET on a non-string column")
        return S.ColumnDefinition(name=node.name, data_type=dt,
                                  constraints=tuple(constraints), default=default, comment=comment, **extra_cd)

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
        bindings = [S.WithBinding(name=_ident(c.args["alias"].this), value=self.expr(c.this))
                    for c in node.expressions if c.args.get("scalar") and c.args.get("alias") is not None]
        ctes = [self.cte(c) for c in node.expressions if not c.args.get("scalar")]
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
        return S.WithClause(recursive=bool(node.args.get("recursive")), ctes=tuple(ctes), bindings=tuple(bindings))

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
                                       query=self._cte_body(node.this), materialized=mat)

    def _cte_body(self, node: exp.Expression) -> Any:
        """A CTE body: a query, or a data-modifying statement with RETURNING (S2-13)."""
        if isinstance(node, (exp.Insert, exp.Update, exp.Delete, exp.Merge)):
            return self.statement(node)
        return self.query(node)

    def select(self, node: exp.Select) -> S.QueryBlock:
        a = node.args
        distinct, distinct_on = False, ()
        if a.get("distinct") is not None:
            d = a["distinct"]
            on = d.args.get("on")
            if on is not None:
                distinct_on = tuple(self.expr(e) for e in (on.expressions if isinstance(on, exp.Tuple) else [on]))
                distinct = True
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
        unmodeled = []
        for key, code in (("operation_modifiers", "select.operation_modifiers"), ("options", "select.options"),
                          ("for_", "select.for_xml_json"), ("exclude", "select.exclude")):
            if a.get(key):
                unmodeled.append(self.held(code, key, a[key] if isinstance(a[key], exp.Expression) else node))
        extra: dict[str, Any] = {}
        into = a.get("into")
        if into is not None:
            tgt = into.this
            if isinstance(tgt, exp.Table):
                tref, _ = self._target(tgt)
                extra["into"] = S.IntoClause(target=tref, temporary=bool(into.args.get("temporary")),
                                             unlogged=bool(into.args.get("unlogged")))
            else:
                unmodeled.append(self.held("select.into", "into", into))
        hint = a.get("hint")
        if hint is not None:
            extra["hints"] = tuple(self._text(h) for h in hint.expressions) or (self._text(hint),)
        for key, slot in (("distribute", "distribute_by"), ("cluster", "cluster_by")):
            if a.get(key) is not None:
                extra[slot] = tuple(self.expr(e.this if isinstance(e, exp.Ordered) else e)
                                    for e in a[key].expressions)
        if a.get("sort") is not None:
            extra["sort_by"] = self.order_by(a["sort"])
        if a.get("settings"):
            sets = []
            for st in a["settings"]:
                if isinstance(st, exp.EQ):
                    sets.append(S.Setting(name=_ident(st.this), value=self.expr(st.expression)))
                else:
                    unmodeled.append(self.held("select.settings", "settings", st))
            extra["settings"] = tuple(sets)
        if a.get("format") is not None:
            extra["output_format"] = _ident(a["format"].this) if isinstance(a["format"], exp.Expression) else str(a["format"])
        if a.get("sample") is not None:
            extra["sample"] = self.table_sample(a["sample"])
        if unmodeled:
            extra["unmodeled"] = tuple(unmodeled)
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
            limit=self._block_limit(node, extra), select_as=select_as, **extra,
            locking=" ".join(self._text(l) for l in locks) if locks else None,
        )

    def _block_limit(self, node: exp.Select, extra: dict[str, Any]) -> Any:
        self._pending_limit_by = None
        lim = self.row_limit(node)
        if self._pending_limit_by is not None:
            extra["limit_by"] = self._pending_limit_by
            self._pending_limit_by = None
        return lim

    def _clause(self, node: exp.Expression | None) -> Any:
        return self.expr(node.this) if node is not None else None

    def set_operation(self, node: exp.SetOperation) -> S.SetOperation:
        op = {exp.Union: S.SetOpKind.union, exp.Intersect: S.SetOpKind.intersect,
              exp.Except: S.SetOpKind.except_}[type(node)]
        matching, outer, match_columns, strict = S.ColumnMatching.by_position, None, (), False
        if node.args.get("by_name"):
            matching = S.ColumnMatching.by_name
        side = (node.args.get("side") or "").upper()
        kind = (node.args.get("kind") or "").upper()
        if side == "LEFT":
            outer = "left"
        elif side == "FULL":
            outer = "full"
        elif kind == "INNER":
            pass
        elif side or kind:
            self.dropped("setop.outer_side", node, f"{side or kind} set operation modifier")
        on = node.args.get("on")
        if on:
            match_columns = tuple(_ident(c) for c in on)
            if matching == S.ColumnMatching.by_position:
                matching = S.ColumnMatching.corresponding
        self._unhandled_args(node, {"with_", "this", "expression", "distinct", "by_name", "side", "kind", "on",
                                    "order", "limit", "offset"}, "setop")
        return S.SetOperation(with_=self._with(node), op=op, all=not node.args.get("distinct"),
                              left=self.query(node.this), right=self.query(node.expression), matching=matching,
                              match_columns=match_columns, outer=outer,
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
            return S.ExpressionItem(value=self.expr(node.this),
                                    alias_columns=tuple(_ident(a) for a in node.expressions))
        if isinstance(node, exp.Columns) and isinstance(node.this, exp.Literal) and node.this.is_string \
                and not node.args.get("unpack"):
            return S.StarItem(star=S.Star(pattern=node.this.this, pattern_kind=S.StarPatternKind.regex))
        if isinstance(node, exp.Alias):
            return S.ExpressionItem(value=self.expr(node.this), alias=node.alias)
        return S.ExpressionItem(value=self.expr(node))

    def star(self, node: exp.Star, qualifier: tuple[str, ...]) -> S.Star:
        a = node.args
        except_cols = tuple(S.ColumnRef(qualifier=tuple(p.name for p in c.parts[:-1]), column=c.name)
                            if isinstance(c, exp.Column) else S.ColumnRef(column=_ident(c))
                            for c in (a.get("except_") or []))
        replace = tuple(S.NamedArgument(name=r.alias, value=self.expr(r.this)) for r in (a.get("replace") or [])
                        if isinstance(r, exp.Alias))
        rename = tuple(S.StarRename(old=_ident(r.this), new=r.alias) for r in (a.get("rename") or [])
                       if isinstance(r, exp.Alias))
        ilike = a.get("ilike")
        like = ilike.name if isinstance(ilike, exp.Literal) else (self._text(ilike) if ilike is not None else None)
        return S.Star(qualifier=qualifier, except_columns=except_cols, replace=replace, rename=rename,
                      pattern=like, pattern_kind=S.StarPatternKind.ilike if like is not None else None)

    def order_by(self, node: exp.Order | None, ordinals: bool = True) -> tuple[S.SortKey, ...]:
        """ORDER BY keys. ``ordinals``: an integer means a select-list position only
        in a query's ORDER BY; inside OVER or an aggregate it is a constant (S3-08)."""
        if node is None:
            return ()
        return tuple(self.sort_key(o, ordinals) for o in node.expressions)

    def sort_key(self, node: exp.Expression, ordinals: bool = True) -> S.SortKey:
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
        if ordinals and isinstance(value, exp.Literal) and not value.is_string and value.this.isdigit():
            return S.SortKey(value=S.OrdinalRef(position=int(value.this)), direction=direction, nulls=nulls)
        return S.SortKey(value=self.expr(value), direction=direction, nulls=nulls)

    def row_limit(self, node: exp.Expression) -> S.RowLimit | None:
        lim, off = node.args.get("limit"), node.args.get("offset")
        if lim is None and off is None:
            return None
        count = offset = None
        percent = with_ties = False
        syntax = "limit"
        if self.dialect in ("tsql", "fabric") and isinstance(node, exp.Select) and \
                re.search(r"\bselect\s+(all\s+|distinct\s+)?top\b", self.sql_text, re.IGNORECASE) and \
                not re.search(r"\bfetch\s+(first|next)\b", self.sql_text, re.IGNORECASE):
            syntax = "top"
        if isinstance(lim, exp.Fetch):
            syntax = "fetch" if syntax != "top" else syntax
            c = lim.args.get("count")
            count = self.expr(c) if c is not None else S.Literal_(value=1)  # FETCH FIRST ROWS ONLY = 1 row
            opts = lim.args.get("limit_options")
        elif isinstance(lim, exp.Limit):
            count = self.expr(lim.expression) if lim.expression is not None else None
            if lim.args.get("offset") is not None:
                offset = self.expr(lim.args["offset"])
            if lim.expressions:
                if node.args.get("offset") is not None or not isinstance(node, exp.Select):
                    raise Unmappable("limit.by", "LIMIT BY with a trailing LIMIT", lim)
                self._pending_limit_by = S.LimitBy(count=count, offset=offset,
                                                   by=tuple(self.expr(e) for e in lim.expressions))
                return None
            opts = lim.args.get("limit_options")
        else:
            opts = None
        if opts is not None:
            percent, with_ties = bool(opts.args.get("percent")), bool(opts.args.get("with_ties"))
        if off is not None:
            if offset is not None:
                self.dropped("limit.double_offset", off, "two OFFSET values")
            offset = self.expr(off.expression)
        return S.RowLimit(count=count, offset=offset, percent=percent, with_ties=with_ties, syntax=syntax)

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
        all_ = a.get("all")
        modifier = S.GroupModifier.totals if a.get("totals") else None
        return S.GroupBy(all=all_ is True, distinct=all_ is False, elements=tuple(elements), modifier=modifier)

    def _grouping_tuple(self, node: exp.Expression) -> Any:
        """One ROLLUP/CUBE element: GroupingExpr, or ExpressionSet for 2+ (S2-08)."""
        if isinstance(node, exp.Tuple) and len(node.expressions) >= 2:
            return S.ExpressionSet(values=tuple(self.expr(e) for e in node.expressions))
        if isinstance(node, exp.Tuple) and len(node.expressions) == 1:
            return S.GroupingExpr(value=self.expr(node.expressions[0]))
        if isinstance(node, exp.Paren):
            return S.GroupingExpr(value=self.expr(node.this))
        return S.GroupingExpr(value=self.expr(node))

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
            return self._grouping_tuple(node)
        if isinstance(node, exp.Paren) and not top:
            return S.GroupingExpr(value=self.expr(node.this))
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
        if frame is not None and self._injected_frame(node, frame):
            frame = None
        return S.WindowSpec(base_window=_ident(base) if base is not None else None,
                            partition_by=tuple(self.expr(e) for e in (node.args.get("partition_by") or [])),
                            order_by=self.order_by(node.args.get("order"), ordinals=False), frame=frame)

    def _injected_frame(self, node: exp.Window, frame: S.WindowFrame) -> bool:
        """sqlglot adds ROWS BETWEEN UNBOUNDED PRECEDING AND UNBOUNDED FOLLOWING to
        Snowflake FIRST/LAST/NTH_VALUE. A frame the text never wrote is dropped (S3-18)."""
        if frame.unit != S.FrameUnit.rows or frame.start.bound != S.FrameBoundKind.unbounded_preceding or \
                frame.end is None or frame.end.bound != S.FrameBoundKind.unbounded_following:
            return False
        return not re.search(r"\brows\s+between\s+unbounded\s+preceding\s+and\s+unbounded\s+following",
                             self.sql_text, re.IGNORECASE)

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

    def keep(self, node: exp.Window) -> Any:
        """Oracle MAX(x) KEEP (DENSE_RANK FIRST|LAST ORDER BY y) (S2-26)."""
        inner = self.expr(node.this)
        rank = "first" if node.args.get("first") else "last"
        if not isinstance(inner, S.AggregateCall) or _ident(node.args.get("alias")).upper() != "DENSE_RANK":
            return self.opaque("window.keep", node, "KEEP over a non-aggregate or without DENSE_RANK")
        if node.args.get("partition_by"):
            return self.opaque("window.keep_over", node, "KEEP ... OVER (PARTITION BY ...)")
        return _replace(inner, keep=S.KeepClause(rank=rank, order_by=self.order_by(node.args.get("order"),
                                                                                    ordinals=False)))

    def window_call(self, node: exp.Window) -> Any:
        over = (node.args.get("over") or "OVER").upper()
        if over == "KEEP":
            return self.keep(node)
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
        if isinstance(fn, S.FunctionCall):
            if fn.schema_path or fn.returning is not None:
                return self.opaque("window.qualified_function", node, "schema-qualified window function")
            from_last = False
            if isinstance(inner, exp.Expression) and inner.args.get("from_first") is False:
                from_last = True
            fn = S.WindowFunctionCall(name=fn.name, args=fn.args, from_last=from_last)
        if null_treatment is not None:
            if isinstance(fn, (S.AggregateCall, S.WindowFunctionCall)):
                fn = _replace(fn, null_treatment=null_treatment)
        if not isinstance(fn, (S.WindowFunctionCall, S.AggregateCall)):
            return self.opaque("window.function_kind", node,
                               f"OVER applied to {getattr(fn, 'kind', type(fn).__name__)}; WindowCall wraps only "
                               "function and aggregate calls")
        spec = self.window_spec(node, base=node.args.get("alias"))
        by_ref = bool(spec.base_window and not (spec.partition_by or spec.order_by or spec.frame))
        return S.WindowCall(function=fn, window=spec, by_reference=by_ref)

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
            if outer and isinstance(right, S.TableFunctionRef):
                right = _replace(right, outer=True)
            items[-1] = S.JoinedTable(join_type=S.JoinType.cross, left=items[-1], right=right)
        for p in pivots:
            if not items:
                raise Unmappable("from.pivot_without_source", "PIVOT with no source", p)
            items[-1] = self.pivot(items[-1], p)
        return tuple(items)

    def _is_comma(self, j: exp.Join) -> bool:
        if isinstance(j.this, exp.Lateral) and j.this.args.get("cross_apply") is not None:
            return False   # CROSS/OUTER APPLY is a join, never a comma sibling (S3-01)
        if (j.args.get("kind") or "").upper() == "CROSS" and not any(
                j.args.get(k) for k in ("side", "method", "on", "using", "match_condition", "global_", "hint",
                                        "directed", "expressions")):
            return self._comma_written(j)   # sqlglot's SQLite reader spells a comma as CROSS JOIN
        return not any(j.args.get(k) for k in ("side", "kind", "method", "on", "using", "match_condition", "global_",
                                                  "hint", "directed", "expressions"))

    def _comma_written(self, j: exp.Join) -> bool:
        """True when the source writes this CROSS join as a comma (D-COMMA)."""
        text = self.sql_text
        if not re.search(r"\bcross\s+join\b", text, re.IGNORECASE):
            return True
        name = j.this.name if isinstance(j.this, exp.Table) else ""
        if not name:
            return False
        n = re.escape(name)
        cross = re.search(rf"\bcross\s+join\s+[\w.`\"\[\]]*?[`\"\[]?{n}\b", text, re.IGNORECASE)
        comma = re.search(rf",\s*[\w.`\"\[\]]*?[`\"\[]?{n}\b", text, re.IGNORECASE)
        return bool(comma) and not cross

    def join(self, left: Any, j: exp.Join) -> S.JoinedTable:
        a = j.args
        side = (a.get("side") or "").upper()
        kind = (a.get("kind") or "").upper()
        method = (a.get("method") or "").upper()
        this = j.this
        strictness = None
        hint = None
        natural = method == "NATURAL"
        match = S.JoinMatch.asof if method == "ASOF" or kind == "ASOF" else S.JoinMatch.standard
        if isinstance(this, exp.Lateral) and this.args.get("cross_apply") is not None:
            right, _ = self.lateral(this)
            if this.args["cross_apply"] is False:
                # OUTER APPLY keeps rows with no match: LEFT JOIN LATERAL ... ON TRUE (one encoding, S3-01)
                return S.JoinedTable(join_type=S.JoinType.left, left=left, right=right,
                                     condition=S.Literal_(value=True))
            return S.JoinedTable(join_type=S.JoinType.cross, left=left, right=right)
        if kind == "ARRAY":
            return self.array_join(left, j, side)
        if kind in ("ANY", "ALL"):
            strictness, kind = kind.lower(), ""
        if kind in ("SEMI", "ANTI"):
            jt = S.JoinType(f"{'right' if side == 'RIGHT' else 'left'}_{kind.lower()}")
        elif kind == "CROSS":
            jt = S.JoinType.inner if a.get("on") is not None or a.get("using") else S.JoinType.cross
        elif side in ("LEFT", "RIGHT", "FULL"):
            jt = S.JoinType(side.lower())
        elif method == "POSITIONAL":
            jt = S.JoinType.positional
        elif kind in ("", "INNER", "OUTER", "ASOF"):
            jt = S.JoinType.inner
        elif kind == "STRAIGHT_JOIN":
            jt = S.JoinType.inner
            hint = S.JoinHint.straight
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
        match_condition = None
        if mc is not None:
            match = S.JoinMatch.asof
            match_condition = self.expr(mc)
        elif match == S.JoinMatch.asof and condition is not None:
            # DuckDB ASOF ... ON eq AND ineq: the inequality is the match condition (one encoding, S3-13)
            terms = S._and_terms(condition)
            ineq = [t for t in terms if isinstance(t, S.Comparison) and t.op in
                    (S.ComparisonOp.lt, S.ComparisonOp.lte, S.ComparisonOp.gt, S.ComparisonOp.gte)]
            if len(ineq) != 1:
                raise Unmappable("join.asof_inequality", "ASOF join needs exactly one inequality", j)
            rest = [t for t in terms if t is not ineq[0]]
            match_condition = ineq[0]
            condition = None if not rest else rest[0] if len(rest) == 1 else S.Logical(op=S.LogicalOp.and_,
                                                                                         operands=tuple(rest))
        using = tuple(_ident(u) for u in (a.get("using") or []))
        if condition is None and not using and not natural and match != S.JoinMatch.asof:
            if jt == S.JoinType.inner:
                jt = S.JoinType.cross  # JOIN t with no condition (MySQL, Hive) is a cross join
            elif jt in (S.JoinType.left, S.JoinType.right, S.JoinType.full):
                raise Unmappable("join.outer_without_condition", f"{jt.value} join with no condition", j)
        right = self.from_item(this)
        for p in a.get("pivots") or []:
            right = self.pivot(right, p)
        return S.JoinedTable(join_type=jt, left=left, right=right, condition=condition, using=using, natural=natural,
                             match=match, match_condition=match_condition, strictness=strictness, hint=hint)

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
            if not all(cols):
                self.misfit("array_join.partial_alias", "approximated", j, "some ARRAY JOIN items unaliased")
            alias = S.TableAlias(columns=tuple(c or "" for c in cols))
        right = S.TableFunctionRef(calls=(S.TableFunctionCall(name="arrayJoin", args=tuple(values)),), alias=alias,
                                   outer=side == "LEFT")
        return S.JoinedTable(join_type=S.JoinType.cross, left=left, right=right)

    def _alias(self, node: exp.Expression) -> S.TableAlias | None:
        alias = node.args.get("alias")
        if alias is None:
            return None
        if isinstance(alias, exp.TableAlias):
            name = _ident(alias.this) if alias.this is not None else ""
            cols = tuple(_ident(c) for c in alias.columns)
            if cols and name and not self._alias_columns_written(name, cols):
                cols = ()   # sqlglot added them (FLATTEN's SEQ, KEY, ...): the source never wrote them (S3-06)
            if not name and not cols:
                return None
            return S.TableAlias(name=name or None, columns=cols)
        return S.TableAlias(name=_ident(alias))

    def _alias_columns_written(self, name: str, cols: tuple[str, ...]) -> bool:
        q = r"[\"`\[]?"
        pat = q + re.escape(name) + q + r"\s*(\(|\bAS\b)\s*" + q + re.escape(cols[0]) + q
        return re.search(pat, self.sql_text, re.IGNORECASE) is not None    # t(a, b) or Hive t AS a, b

    def from_item(self, node: exp.Expression) -> Any:
        if isinstance(node, exp.Table):
            return self.table(node)
        if isinstance(node, exp.TableFromRows):
            return self.table_from_rows(node)
        if isinstance(node, exp.Subquery):
            return self.derived(node)
        if isinstance(node, exp.Lateral):
            return self.lateral(node)[0]
        if isinstance(node, exp.Unnest):
            return self.unnest(node)
        if isinstance(node, exp.Values):
            item = S.DerivedTable(query=S.ValuesQuery(rows=self._values_rows(node)), alias=self._alias(node))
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

    def table_from_rows(self, node: exp.TableFromRows) -> Any:
        """Snowflake TABLE(f(...)) and TABLE(udtf(x) OVER (PARTITION BY g ORDER BY d)) (S2-16)."""
        inner = node.this
        partition, order = (), ()
        if isinstance(inner, exp.Window):
            if inner.args.get("spec") is not None or inner.args.get("alias") is not None:
                raise Unmappable("from.table_window", "window frame or name on a table function", inner)
            partition = tuple(self.expr(e) for e in (inner.args.get("partition_by") or []))
            order = self.order_by(inner.args.get("order"), ordinals=False)
            inner = inner.this
        if isinstance(inner, exp.Explode) and re.search(r"\bflatten\s*\(", self.sql_text, re.IGNORECASE):
            call = S.TableFunctionCall(name="flatten", args=tuple(self.expr(e) for e in self._explode_args(inner)))
        else:
            call = self._table_call(self.expr(inner), node)
        item = S.TableFunctionRef(calls=(call,), alias=self._alias(node), partition_by=partition, order_by=order)
        return self._wrap_table_extras(item, node)

    def _explode_args(self, node: exp.Expression) -> list:
        return ([node.this] if node.this is not None else []) + list(node.expressions)

    def _wrap_table_extras(self, item: Any, node: exp.Expression) -> Any:
        """Joins nested inside a parenthesized table, and PIVOTs."""
        joins = node.args.get("joins") or []
        if any(self._is_comma(j) for j in joins):
            # (a, b JOIN c): comma siblings inside parentheses are a FromGroup (T04)
            items: list[Any] = [item]
            for j in joins:
                if self._is_comma(j):
                    items.append(self.from_item(j.this))
                else:
                    items[-1] = self.join(items[-1], j)
            item = S.FromGroup(items=tuple(items))
            joins = []
        for j in joins:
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
            idents = [x for x in (a.get("catalog"), a.get("db"), this) if x is not None and _ident(x)]
            quoted = tuple(bool(isinstance(x, exp.Identifier) and x.args.get("quoted")) for x in idents)
            item = S.TableRef(path=path or (str(this),), alias=alias, sample=sample, time_travel=tt, hints=hints,
                              only=bool(a.get("only")),
                              quoted=quoted if any(quoted) and len(quoted) == len(path or (1,)) else ())
        elif isinstance(this, exp.Dot) and not isinstance(this.expression, exp.Func):
            parts = [p for p in (_ident(a.get("catalog")), _ident(a.get("db"))) if p]
            parts += [_ident(p) for p in this.flatten()]
            item = S.TableRef(path=tuple(parts), alias=alias, sample=self.table_sample(a["sample"]) if a.get("sample")
                              is not None else None)
        elif isinstance(this, exp.Var) and this.name.startswith("@"):
            loc = self._location(node)
            opts = []
            for key, name in (("format", "FILE_FORMAT"), ("pattern", "PATTERN")):
                if a.get(key) is not None:
                    opts.append(S.NamedArgument(name=name, value=self.expr(a[key])))
            item = S.StageRef(stage=loc.stage, path=loc.path, options=tuple(opts), alias=alias)
        elif isinstance(this, exp.JSONTable):
            item = self.json_table(this, alias)
        elif this is None and a.get("rows_from"):
            calls = tuple(self._table_call(self.expr(f), f) for f in a["rows_from"])
            item = S.TableFunctionRef(calls=calls, alias=alias,
                                      ordinality=S.Ordinality.ordinality if a.get("ordinality") else S.Ordinality.none)
        elif isinstance(this, exp.Func) or isinstance(this, exp.Dot) and isinstance(this.expression, exp.Func):
            call = self._table_call(self.expr(this), node)
            schema = tuple(p for p in (_ident(a.get("catalog")), _ident(a.get("db"))) if p)
            if schema:
                call = _replace(call, schema_path=schema + call.schema_path)
            item = S.TableFunctionRef(calls=(call,), alias=alias,
                                      ordinality=S.Ordinality.ordinality if a.get("ordinality") else S.Ordinality.none)
            if a.get("sample") is not None:
                self.dropped("table_function.sample", a["sample"], "TABLESAMPLE on a table function")
        else:
            raise Unmappable("from.table_this", f"table named by {type(this).__name__}", node)
        return self._wrap_table_extras(item, node)

    def _table_call(self, call: Any, node: Any) -> S.TableFunctionCall:
        """A FROM-clause call: any function or aggregate name used as a row source."""
        if isinstance(call, (S.FunctionCall, S.AggregateCall)):
            if isinstance(call, S.AggregateCall) and (call.distinct or call.filter is not None or call.order_by):
                raise Unmappable("from.table_function_call", "aggregate modifiers on a table function", node)
            return S.TableFunctionCall(name=call.name, schema_path=call.schema_path, args=call.args)
        raise Unmappable("from.table_function_call",
                         f"table function maps to {getattr(call, 'kind', '?')}, not a call", node)

    def json_table(self, node: exp.JSONTable, alias: S.TableAlias | None) -> S.TableFunctionRef:
        """JSON_TABLE(doc, path COLUMNS (...)): the call keeps doc and path, the
        COLUMNS list becomes the declared output columns."""
        args = [self.expr(node.this)] + ([self.expr(node.args["path"])] if node.args.get("path") is not None else [])
        for key in ("error_handling", "empty_handling"):
            if node.args.get(key) is not None:
                self.dropped(f"json_table.{key}", node.args[key], f"JSON_TABLE {key} has no slot")
        columns = self._json_columns(node.args.get("schema"))
        return S.TableFunctionRef(calls=(S.TableFunctionCall(name="json_table", args=tuple(args)),), alias=alias,
                                  columns=tuple(columns))

    def _json_columns(self, schema: Any) -> list:
        columns = []
        for c in (schema.expressions if schema is not None else []):
            if not isinstance(c, exp.JSONColumnDef):
                self.dropped("json_table.column", c, f"{type(c).__name__} in JSON_TABLE COLUMNS")
                continue
            path = c.args.get("path")
            path = path.name if isinstance(path, exp.Literal) else None
            nested = c.args.get("nested_schema")
            if nested is not None:
                columns.append(S.JsonTableColumn(nested_path=path, nested=tuple(self._json_columns(nested))))
                continue
            columns.append(S.JsonTableColumn(
                name=_ident(c.this) or None,
                data_type=self.data_type(c.args["kind"]) if c.args.get("kind") is not None else None,
                path=path, ordinality=bool(c.args.get("ordinality")), format_json=bool(c.args.get("format_json"))))
        return columns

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
            return S.TableSample(method=method, size=self.expr(a["bucket_numerator"]), unit=S.SampleUnit.bucket,
                                 bucket_total=self.expr(a["bucket_denominator"]) if a.get("bucket_denominator") is not None else None,
                                 bucket_on=self.expr(a["bucket_field"]) if a.get("bucket_field") is not None else None)
        size = a.get("percent") or a.get("rows") or a.get("size")
        if size is None and a.get("expressions"):
            size = a["expressions"][0]
        unit = S.SampleUnit.percent if a.get("percent") is not None else S.SampleUnit.rows if a.get("rows") is not None else None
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
                k = S.TimeTravelMode.as_of_version if this == "VERSION" else S.TimeTravelMode.as_of_timestamp
                pk = S.PointKind.version if this == "VERSION" else (S.PointKind.timestamp if this == "TIMESTAMP"
                                                                     else None)
                return S.TimeTravel(mode=k, point=self.expr(e), point_kind=pk)
            if kind in ("FROM", "BETWEEN") and isinstance(e, exp.Tuple) and len(e.expressions) == 2:
                k = S.TimeTravelMode.system_time_from_to if kind == "FROM" else S.TimeTravelMode.system_time_between
                return S.TimeTravel(mode=k, point=self.expr(e.expressions[0]), end=self.expr(e.expressions[1]))
            if kind == "CONTAINED IN" and isinstance(e, exp.Tuple) and len(e.expressions) == 2:
                return S.TimeTravel(mode=S.TimeTravelMode.system_time_contained_in, point=self.expr(e.expressions[0]),
                                    end=self.expr(e.expressions[1]))
            if kind == "ALL":
                return S.TimeTravel(mode=S.TimeTravelMode.system_time_all)
            self.dropped("table.version", v, f"time travel {kind} {this}")
            return None
        h = node.args.get("when")
        if isinstance(h, exp.HistoricalData):
            w = (h.name or "").upper()
            pk_text = _ident(h.args.get("kind")).lower() or None
            try:
                pk = S.PointKind(pk_text) if pk_text else None
            except ValueError:
                self.dropped("table.time_travel_kind", h, f"time-travel point {pk_text}")
                return None
            if w == "BEFORE":
                k = S.TimeTravelMode.before
            elif pk == S.PointKind.offset:
                k = S.TimeTravelMode.as_of_offset
            elif pk in (S.PointKind.version, S.PointKind.statement, S.PointKind.stream):
                k = S.TimeTravelMode.as_of_version
            else:
                k = S.TimeTravelMode.as_of_timestamp
            return S.TimeTravel(mode=k, point=self.expr(h.expression), point_kind=pk)
        if node.args.get("changes") is not None:
            self.misfit("table.changes", "approximated", node.args["changes"], "CHANGES(INFORMATION => ...) details")
            return S.TimeTravel(mode=S.TimeTravelMode.changes)
        if node.args.get("system_time") is not None:
            self.dropped("table.system_time", node.args["system_time"], "system_time arg")
        return None

    def derived(self, node: exp.Subquery) -> Any:
        inner = node.this
        if isinstance(inner, exp.Table) and (inner.args.get("joins") or inner.args.get("laterals")):
            # A parenthesized join: (a JOIN b ON ...)
            item = self.from_item(inner)
            if node.alias and isinstance(item, S.JoinedTable):
                item = _replace(item, alias=self._alias(node))
            return self._wrap_table_extras(item, node)
        if isinstance(inner, exp.Table) or (isinstance(inner, exp.Subquery) and (
                inner.args.get("joins") or not isinstance(inner.unnest(), exp.Query))):
            item = self.from_item(inner)
            if node.alias and isinstance(item, S.JoinedTable) and item.alias is None:
                item = _replace(item, alias=self._alias(node))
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
        if isinstance(this, exp.Unnest) and not outer:
            ref = self.unnest(this)          # LATERAL unnest(x) WITH ORDINALITY: keep the ordinality (S3-02)
            return _replace(ref, alias=alias or ref.alias, lateral=True), outer
        if isinstance(this, (exp.Explode, exp.Unnest)) or (isinstance(this, exp.Func) and "explode" in type(this).__name__.lower()):
            pos = isinstance(this, exp.Posexplode)
            values = tuple(self.expr(e) for e in ([this.this] if this.this is not None else []) + list(this.expressions))
            if not values:
                raise Unmappable("lateral.empty_unnest", "explode with no argument", node)
            if "Outer" in type(this).__name__:
                outer = True
            written = self._meta_name(this)
            if written is None and isinstance(this, exp.Explode) and not pos and \
                    re.search(r"\bflatten\s*\(", self.sql_text, re.IGNORECASE):
                written = "flatten"     # Snowflake FLATTEN keeps its identity (S3-06)
            name = written or ("unnest" if isinstance(this, exp.Unnest) else (
                "posexplode" if pos else (this.sql_name().lower() if isinstance(this, exp.Func) else "explode")))
            if not re.search(rf"\b{re.escape(name)}\s*\(", self.sql_text, re.IGNORECASE):
                raise Unmappable("lateral.unwritten_name", f"table function {name} is not in the text", node)
            return S.TableFunctionRef(calls=(S.TableFunctionCall(name=name, args=values),), alias=alias,
                                      outer=outer, lateral=True), outer
        if isinstance(this, exp.Dot) and isinstance(this.expression, exp.Func):
            call = self._table_call(self.expr(this.expression), node)
            schema = tuple(p.name for p in this.this.parts) if isinstance(this.this, exp.Column) else \
                tuple(_ident(p) for p in (this.this.flatten() if isinstance(this.this, exp.Dot) else [this.this]))
            return S.TableFunctionRef(calls=(_replace(call, schema_path=schema + call.schema_path),), alias=alias,
                                      lateral=True, outer=outer), outer
        if isinstance(this, exp.Func):
            call = self._table_call(self.expr(this), node)
            return S.TableFunctionRef(calls=(call,), alias=alias, lateral=True, outer=outer,
                                      ordinality=S.Ordinality.ordinality if node.args.get("ordinality")
                                      else S.Ordinality.none), outer
        raise Unmappable("lateral.kind", f"LATERAL over {type(this).__name__}", node)

    def unnest(self, node: exp.Unnest) -> S.TableFunctionRef:
        """UNNEST is a call to the unnest table function (J1)."""
        values = tuple(self.expr(e) for e in node.expressions)
        if not values:
            raise Unmappable("unnest.empty", "UNNEST() with no argument", node)
        alias = self._alias(node)
        offset = node.args.get("offset")
        ordinality, ord_alias = S.Ordinality.none, None
        if offset not in (None, False):   # sqlglot stores offset=False when absent (S3-02)
            if node.args.get("offset_base") is not None:  # BigQuery WITH OFFSET (0-based)
                ordinality = S.Ordinality.offset
                ord_alias = _ident(offset) if isinstance(offset, exp.Expression) else None
            else:  # WITH ORDINALITY (1-based)
                ordinality = S.Ordinality.ordinality
                if isinstance(offset, exp.Expression):
                    ord_alias = _ident(offset)
        if node.args.get("explode_array"):
            self.dropped("unnest.explode_array", node, "explode_array flag")
        return S.TableFunctionRef(calls=(S.TableFunctionCall(name="unnest", args=values),), alias=alias,
                                  ordinality=ordinality, ordinality_alias=ord_alias or None)

    def pivot(self, source: Any, node: exp.Pivot) -> Any:
        a = node.args
        alias = self._alias(node)
        fields = a.get("fields") or []
        if a.get("unpivot"):
            value_cols = tuple(_ident(c) for e in node.expressions
                               for c in (e.expressions if isinstance(e, exp.Tuple) else
                                         [e.this] if isinstance(e, exp.Paren) else [e]))
            if len(fields) != 1 or not isinstance(fields[0], exp.In):
                raise Unmappable("unpivot.fields", "UNPIVOT with several FOR clauses", node)
            f = fields[0]
            groups = []
            for c in f.expressions:
                al = None
                if isinstance(c, exp.PivotAlias) or isinstance(c, exp.Alias):
                    raw = c.args.get("alias")
                    if isinstance(raw, exp.Literal):
                        al = self.expr(raw)
                    elif isinstance(raw, (exp.Tuple, exp.Paren)):
                        al = self.expr(raw)          # ('x', 'y'): a row of name values, not one string
                    else:
                        al = S.Literal_(value=_ident(raw))
                    c = c.this
                cols = tuple(_ident(x) for x in (c.expressions if isinstance(c, exp.Tuple) else [c]))
                groups.append(S.UnpivotColumnGroup(columns=cols, alias=al))
            ft = f.this.this if isinstance(f.this, exp.Paren) else f.this
            return S.UnpivotRef(source=source, value_columns=value_cols, name_columns=tuple(_ident(x) for x in (ft.expressions if isinstance(ft, exp.Tuple) else [ft])),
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
            sem = None
            if isinstance(m, exp.MatchRecognizeMeasure):
                wf = m.args.get("window_frame")
                sem = str(wf).lower() if wf in ("RUNNING", "FINAL", "running", "final") else None
                if wf and sem is None:
                    self.dropped("match_recognize.running_final", m, f"measure semantics {wf}")
                m = m.this
            if not isinstance(m, exp.Alias):
                raise Unmappable("match_recognize.measure_alias", "MEASURES entry without an alias", m)
            measures.append(S.MatchMeasure(value=self.expr(m.this), alias=m.alias, semantics=sem))
        subsets = []
        for sub in a.get("subset") or []:
            if isinstance(sub, exp.EQ) and isinstance(sub.expression, exp.Tuple):
                subsets.append(S.SubsetDefinition(name=_ident(sub.this),
                                                  variables=tuple(_ident(x) for x in sub.expression.expressions)))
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
        for cls in _CONTAIN:
            d[cls] = self.containment
        for cls in _JSON_ACCESSOR:
            d[cls] = self.json_access
        d[exp.NullSafeEQ] = lambda n: S.Not(operand=self.is_distinct_from(n))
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
            exp.HexString: lambda n: self.typed_string(n, "hex"),
            exp.BitString: lambda n: self.typed_string(n, "bit"),
            exp.ByteString: lambda n: self.typed_string(n, "bytes"),
            exp.National: lambda n: self.typed_string(n, "national"),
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
        d[exp.SafeFunc] = self.safe_func
        d[exp.ParameterizedAgg] = self.parameterized_agg
        d[exp.Extract] = self.extract
        d[exp.Columns] = self.columns_star
        d[exp.ToMap] = self.to_map
        d[exp.MatchAgainst] = self.match_against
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
        if not re.fullmatch(r"[+-]?(\d+\.?\d*|\.\d+)([eE][+-]?\d+)?", text):
            return self.opaque("literal.number_text", node, "numeric literal that is not a number")
        # Exact text, never a float (T02): 1.10 stays "1.10"; exponent form is approximate.
        kind = S.NumericKind.approximate if re.search(r"[eE]", text) else S.NumericKind.exact
        return S.Literal_(value=text, numeric=kind)

    def typed_string(self, node: exp.Expression, spelling: str) -> S.Literal_:
        return S.Literal_(value=str(node.this), data_type=_TYPED_STRING[spelling]())

    def column(self, node: exp.Column) -> Any:
        if isinstance(node.this, exp.Star):
            return self.star(node.this, tuple(p.name for p in node.parts[:-1]))
        if isinstance(node.this, exp.Parameter) and _ident(node.this.this).isdigit():   # t.$1 (Snowflake)
            return S.PositionalColumnRef(qualifier=tuple(p.name for p in node.parts[:-1]),
                                         position=int(_ident(node.this.this)))
        qualifier = tuple(p.name for p in node.parts[:-1])
        pseudo = self._pseudo_column(node, qualifier)
        if pseudo is not None:
            return pseudo
        if not qualifier and any(node.name in sc for sc in self._lambda_scope):
            return S.LambdaParamRef(name=node.name)
        quoted = tuple(bool(p.args.get("quoted")) for p in node.parts)
        return S.ColumnRef(qualifier=qualifier, column=node.name, quoted=quoted if any(quoted) else (),
                           outer_join_marker=bool(node.args.get("join_mark")))

    def _pseudo_column(self, node: exp.Column, qualifier: tuple) -> Any:
        """LEVEL, ROWNUM, ROWID, CONNECT_BY_ISLEAF (S3-06): engine values, never a column.
        Only unqualified, unquoted names, in Oracle or in a query with CONNECT BY."""
        if qualifier or node.this.args.get("quoted"):
            return None
        name = _PSEUDO_COLUMNS.get(node.name.lower())
        if name is None or not (self.dialect == "oracle" or self._hierarchical):
            return None
        if name in (S.PseudoColumnName.rownum, S.PseudoColumnName.rowid) and self.dialect != "oracle":
            return None
        return S.PseudoColumn(name=name)

    def identifier(self, node: exp.Identifier) -> Any:
        if any(node.this in sc for sc in self._lambda_scope):
            return S.LambdaParamRef(name=node.this)
        return S.ColumnRef(column=node.this, quoted=(True,) if node.args.get("quoted") else ())

    def placeholder(self, node: exp.Placeholder) -> S.Parameter:
        name = node.name if node.this else None
        if name is None:
            return S.Parameter(style=S.ParameterStyle.positional)
        if name.isdigit():
            return S.Parameter(style=S.ParameterStyle.numbered, position=int(name))
        return S.Parameter(style=S.ParameterStyle.named, name=name, prefix=self._sigil(node))

    def _sigil(self, node: exp.Expression) -> str | None:
        """The sigil as written (T17): ':' '@' '$' '?' ..."""
        name = node.name if isinstance(node, exp.Placeholder) else _ident(node.this)
        if name:   # read the source text: sqlglot re-spells placeholders per dialect (:x -> %(x)s)
            m = re.search(r"([:@$?&#]+)" + re.escape(name) + r"\b", self.sql_text)
            if m:
                return m.group(1)
        m = re.match(r"[^\w\s\"`\[]+", self._text(node))
        return m.group(0) if m else None

    def parameter(self, node: exp.Parameter) -> S.Parameter:
        name = _ident(node.this)
        if name.isdigit():
            return S.Parameter(style=S.ParameterStyle.numbered, position=int(name), prefix=self._sigil(node))
        return S.Parameter(style=S.ParameterStyle.named, name=name, prefix=self._sigil(node))

    def session_parameter(self, node: exp.SessionParameter) -> S.Parameter:
        return S.Parameter(style=S.ParameterStyle.session_variable, name=_ident(node.this))

    # operators

    def arithmetic(self, node: exp.Binary) -> S.Operator:
        return S.Operator(op=_ARITH[type(node)], operands=(self.expr(node.this), self.expr(node.expression)))

    def containment(self, node: exp.Binary) -> S.Containment:
        return S.Containment(op=_CONTAIN[type(node)], left=self.expr(node.this), right=self.expr(node.expression))

    def json_access(self, node: exp.Binary) -> Any:
        """a -> 'k', a ->> 0, a #> '{x,y}': one PathAccess step per operator (J1)."""
        acc = _JSON_ACCESSOR[type(node)]
        right = node.expression
        if node.args.get("variant_extract") and isinstance(right, exp.JSONPath):
            steps = self._variant_steps(right)
            if steps is not None:
                base = self.expr(node.this)
                if isinstance(base, S.PathAccess):
                    return _replace(base, steps=base.steps + steps)
                return S.PathAccess(base=base, steps=steps)
        step = None
        if isinstance(right, exp.JSONPath):
            parts = [p for p in right.expressions if not isinstance(p, exp.JSONPathRoot)]
            if len(parts) == 1 and isinstance(parts[0], exp.JSONPathKey) and isinstance(parts[0].this, str):
                step = S.PathStep(accessor=acc, field=parts[0].this)
            elif len(parts) == 1 and isinstance(parts[0], exp.JSONPathSubscript) and isinstance(parts[0].this, int):
                step = S.PathStep(accessor=acc, index=S.Literal_(value=parts[0].this))
            else:
                step = S.PathStep(accessor=acc, index=S.Literal_(value=self._text(right).strip("'")))
        else:
            step = S.PathStep(accessor=acc, index=self.expr(right))
        base = self.expr(node.this)
        if isinstance(base, S.PathAccess):
            return _replace(base, steps=base.steps + (step,))
        return S.PathAccess(base=base, steps=(step,))

    def _variant_steps(self, path: exp.JSONPath) -> tuple | None:
        """Snowflake v:a.b[0]: colon for the first key, dot for later keys,
        brackets for subscripts and bracketed keys, each step typed (S3-07)."""
        parts = [p for p in path.expressions if not isinstance(p, exp.JSONPathRoot)]
        steps: list[S.PathStep] = []
        for i, p in enumerate(parts):
            if isinstance(p, exp.JSONPathKey) and isinstance(p.this, str):
                if i > 0 and re.search(r"\[\s*'" + re.escape(p.this) + r"'\s*\]", self.sql_text):
                    steps.append(S.PathStep(accessor=S.PathAccessor.bracket, index=S.Literal_(value=p.this)))
                else:
                    steps.append(S.PathStep(accessor=S.PathAccessor.colon if i == 0 else S.PathAccessor.dot,
                                            field=p.this))
            elif isinstance(p, exp.JSONPathSubscript) and isinstance(p.this, int):
                steps.append(S.PathStep(accessor=S.PathAccessor.bracket, index=S.Literal_(value=p.this)))
            elif isinstance(p, exp.JSONPathWildcard):
                steps.append(S.PathStep(accessor=S.PathAccessor.bracket, wildcard=True))
            else:
                return None
        return tuple(steps) or None

    def columns_star(self, node: exp.Expression) -> Any:
        return self.opaque("star.columns_expr", node, "COLUMNS(...) as a value: only a select item carries it")

    def to_map(self, node: exp.Expression) -> Any:
        """DuckDB MAP {'k': v}: a MapConstructor (S3-06)."""
        inner = node.this
        if isinstance(inner, exp.Struct) and all(isinstance(e, exp.PropertyEQ) for e in inner.expressions):
            return S.MapConstructor(keys=tuple(self.expr(e.this) for e in inner.expressions),
                                    values=tuple(self.expr(e.expression) for e in inner.expressions))
        return self.function(node)

    def match_against(self, node: exp.Expression) -> Any:
        """PostgreSQL tsvector @@ tsquery: Operator(other, '@@') in written order (S3-05)."""
        if "@@" in self.sql_text and len(node.expressions) == 1:
            return S.Operator(op=_O.other, op_native="@@",
                              operands=(self.expr(node.expressions[0]), self.expr(node.this)))
        return self.opaque("call.match_against", node, "MySQL MATCH (cols) AGAINST (text [modifier]) has no node")

    def other_binary(self, node: exp.Binary) -> S.Operator:
        return S.Operator(op=_O.other, operands=(self.expr(node.this), self.expr(node.expression)),
                          op_native=_OTHER_BINARY[type(node)])

    def unary(self, node: exp.Expression) -> S.Operator:
        return S.Operator(op=_UNARY[type(node)], operands=(self.expr(node.this),))

    def at_time_zone(self, node: exp.AtTimeZone) -> S.Operator:
        return S.Operator(op=_O.at_time_zone, operands=(self.expr(node.this), self.expr(node.args["zone"])))

    def collate(self, node: exp.Collate) -> S.Operator:
        return S.Operator(op=_O.collate, operands=(self.expr(node.this),), collation=_ident(node.expression))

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
        pattern, quant = self._quantified(node.expression)
        if quant is not None and isinstance(pattern, (exp.Tuple, exp.Paren)):
            items = pattern.expressions if isinstance(pattern, exp.Tuple) else [pattern.this]
            pattern_expr = S.RowConstructor(items=tuple(self.expr(i) for i in items))
        else:
            pattern_expr = self.expr(pattern)
        op = S.PatternOp.iregex if isinstance(node, exp.RegexpILike) else _PATTERN[type(node)]
        result = S.PatternMatch(op=op, value=self.expr(node.this), pattern=pattern_expr,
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
        val = node.this
        if not safe and fmt_text is None:
            if isinstance(val, exp.Literal) and val.is_string and self._typed_literal_written(to, val.this):
                return S.Literal_(value=val.this, data_type=self.data_type(to))      # DATE '2024-01-01'
            if isinstance(val, exp.Array) and re.search(r"\bARRAY\s*<[^\[\]]*>\s*\[", self.sql_text, re.I):
                arr = self.array(val)
                if isinstance(arr, S.ArrayConstructor):
                    return _replace(arr, data_type=self.data_type(to))           # ARRAY<INT64>[1, 2]
            if isinstance(val, exp.Struct) and re.search(r"\bSTRUCT\s*<[^()]*>\s*\(", self.sql_text, re.I):
                return _replace(self.struct(val), data_type=self.data_type(to))
        return S.Cast(value=self.expr(val), to=self.data_type(to), safe=safe, format=fmt_text)

    def _typed_literal_written(self, to: exp.Expression, value: str) -> bool:
        """True when the source writes TYPE 'value' (a typed literal), not CAST('value' AS TYPE)."""
        if not isinstance(to, exp.DataType):
            return False
        word = re.match(r"[A-Za-z_]+", to.sql(dialect=self.dialect) or "")
        if not word:
            return False
        lit = re.escape("'" + value.replace("'", "''") + "'")
        words = {word.group(0), "TIMESTAMP", "DATETIME", "TIMESTAMPTZ", "TIMESTAMP_NTZ", "TIMESTAMP_LTZ",
                 "TIMESTAMP_TZ"} if word.group(0).upper().startswith(("TIMESTAMP", "DATETIME")) else {word.group(0)}
        typed = any(re.search(rf"\b{w}\s+{lit}", self.sql_text, re.I) for w in words)
        as_cast = re.search(rf"{lit}\s*(::|\s+AS\b)", self.sql_text, re.I)
        return typed and not as_cast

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
        if isinstance(base, S.PathAccess):
            return _replace(base, steps=base.steps + (step,))
        return S.PathAccess(base=base, steps=(step,))

    def bracket(self, node: exp.Bracket) -> Any:
        """a[i], a[i:j], a[OFFSET(i)], a[SAFE_ORDINAL(i)] (T06)."""
        base_kw: dict[str, Any] = {"accessor": S.PathAccessor.bracket}
        if node.args.get("safe"):
            base_kw["safe"] = True
        off = node.args.get("offset")
        if off is not None and not isinstance(off, bool):
            off = int(off) if str(off).isdigit() else None
        if node.args.get("offset") is not None and off in (0, 1):
            base_kw["index_base"] = off
        steps = []
        exprs = node.expressions
        if len(exprs) > 1 and not any(isinstance(e, exp.Slice) for e in exprs):
            steps.append(S.PathStep(index=self.expr(exprs[0]),
                                    extra_indexes=tuple(self.expr(e) for e in exprs[1:]), **base_kw))
            exprs = []
        for e in exprs:
            if isinstance(e, exp.Slice):
                steps.append(S.PathStep(accessor=S.PathAccessor.bracket, is_slice=True,
                                        slice_start=self.expr(e.this) if e.this is not None else None,
                                        slice_end=self.expr(e.expression) if e.expression is not None else None,
                                        slice_step=self.expr(e.args["step"]) if e.args.get("step") is not None else None))
            else:
                steps.append(S.PathStep(index=self.expr(e), **base_kw))
        if not steps:
            return self.opaque("path.empty_bracket", node, "empty brackets")
        base = self.expr(node.this)
        if isinstance(base, S.PathAccess):
            return _replace(base, steps=base.steps + tuple(steps))
        return S.PathAccess(base=base, steps=tuple(steps))

    def lambda_(self, node: exp.Lambda) -> S.Lambda:
        names = tuple(_ident(p) for p in node.expressions)
        self._lambda_scope.append(set(names))
        try:
            body = self.expr(node.this)
        finally:
            self._lambda_scope.pop()
        return S.Lambda(params=tuple(S.LambdaParam(name=n) for n in names), body=body)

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
        if isinstance(value, exp.Literal) and value.is_string and unit is not None and end_unit is None:
            # sqlglot rewrites INTERVAL 1 HOUR as '1' HOUR and INTERVAL '1 day' as '1' DAY (S3-04):
            # read the value back as the source writes it.
            v = re.escape(value.this)
            if re.search(rf"\bINTERVAL\s+{v}\s+[A-Za-z]", self.sql_text, re.I) and re.fullmatch(r"\d+", value.this):
                return S.IntervalLiteral(value=S.Literal_(value=int(value.this)), unit=unit)
            m = re.search(rf"\bINTERVAL\s+'({v}\s*[A-Za-z]+)'", self.sql_text, re.I)
            if m and not re.search(rf"\bINTERVAL\s+'{v}'", self.sql_text, re.I):
                return S.IntervalLiteral(value=S.Literal_(value=m.group(1)))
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
        text = self._text(node)
        m = re.match(r"\s*([A-Za-z_][\w$]*)\s*\(", text)
        if m and re.search(rf"\b{re.escape(m.group(1))}\s*\(", self.sql_text, re.IGNORECASE):
            return m.group(1).lower()
        m = re.fullmatch(r"\s*([A-Za-z_][\w$]*)\s*(\(\s*\))?\s*", text)     # niladic: CURRENT_DATE [()]
        if m and re.search(rf"\b{re.escape(m.group(1))}\b", self.sql_text, re.IGNORECASE):
            return m.group(1).lower()
        # The dialect writes a synonym of what the source wrote (MySQL substr -> SUBSTRING): take the
        # spelling from the source when exactly one known synonym of this function is written there.
        hits = [w for w in _CALL_SYNONYMS.get(type(node).__name__, ())
                if re.search(rf"(?<![\w$.]){w}\s*\(", self.sql_text, re.IGNORECASE)]
        if len(hits) == 1:
            return hits[0]
        return None   # never a name built from sqlglot's class name (S3-05)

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
                if isinstance(w, exp.Literal) and not re.search(re.escape(str(w.this)), self.sql_text, re.IGNORECASE):
                    return None      # a default the source never wrote (1970, S3-04)
                w._meta = None
                out.append(w)
            else:
                return None
        return out

    # -- calls read from the source text (S3-04) --------------------------------

    def _source_call_args(self, node: exp.Expression) -> list[Any] | None:
        """The arguments of a typed call as the SOURCE writes them: the call is cut
        out of the text at its name token and re-read as an anonymous call, so no
        sqlglot reordering, default argument (1970) or interval split leaks in.
        None when the call has special syntax (EXTRACT(x FROM y), ORDER BY ...)."""
        meta = getattr(node, "_meta", None) or {}
        if "end" not in meta:
            return None
        text, i = self.sql_text, meta["end"] + 1
        while i < len(text) and text[i].isspace():
            i += 1
        if i >= len(text) or text[i] != "(":
            return None
        j = _match_paren(text, i)
        if j is None:
            return None
        inner = text[i + 1:j]
        if _top_level_words(inner) & _SPECIAL_CALL_WORDS:
            return None
        probe_text = "__cam_fn__(" + inner + ")"
        try:
            probe = sqlglot.parse_one(probe_text, read=self.dialect)
        except Exception:
            return None
        if not (isinstance(probe, exp.Anonymous) and str(probe.this).lower() == "__cam_fn__"):
            return None
        saved = self.sql_text
        self.sql_text = probe_text
        try:
            return [self.expr(a) for a in probe.expressions]
        finally:
            self.sql_text = saved

    _LONG_DATE_WORDS = frozenset(w for w in S.DATE_PART_WORDS if len(w) >= 4) | {"day", "dow", "doy"}
    _FIRST_ARG_DATE_PART = frozenset({"date_trunc", "datetrunc", "date_part", "datepart", "datediff", "dateadd",
                                      "timestampadd", "timestampdiff", "datename", "date_diff", "time_slice"})

    def _date_parts(self, name: str, args: list[Any]) -> list[Any]:
        """Date-part arguments become DatePart (one encoding, S3-13), written as in the source."""
        if name not in S.DATE_PART_FUNCTIONS:
            return args
        out = []
        for i, a in enumerate(args):
            dp = None
            if isinstance(a, S.Keyword):
                dp = S.date_part_word(a.word)
                written, quoted = a.word, False
            elif isinstance(a, S.Literal_) and isinstance(a.value, str) and a.numeric is None and a.data_type is None:
                dp = S.date_part_word(a.value)
                written, quoted = a.value, True
            elif isinstance(a, S.ColumnRef) and not a.qualifier and not a.quoted and a.resolved is None:
                w = a.column.lower()
                if w in self._LONG_DATE_WORDS or (i == 0 and name in self._FIRST_ARG_DATE_PART
                                                  and self.dialect in _UNIT_FIRST_DIALECTS):
                    dp = S.date_part_word(a.column)
                written, quoted = a.column, False
            elif isinstance(a, S.FunctionCall) and a.name == "week" and len(a.args) == 1 and \
                    isinstance(a.args[0], (S.ColumnRef, S.Keyword)):
                day = a.args[0].column if isinstance(a.args[0], S.ColumnRef) else a.args[0].word
                if day.lower() in S.Weekday.__members__:      # BigQuery WEEK(MONDAY)
                    dp = S.DatePart(unit=S.TimeUnit.week, week_start=S.Weekday(day.lower()))
                    written, quoted = None, False
            out.append(_replace(dp, written=written, quoted=quoted) if dp is not None else a)
        return out

    def _make_call(self, name: str, args: list[Any], node: Any, distinct: bool = False, order: tuple = (),
                   **agg: Any) -> Any:
        """FunctionCall or AggregateCall for a call named as written."""
        args = self._date_parts(name, args)
        is_agg = (isinstance(node, exp.AggFunc) or name in _KNOWN_AGGREGATES or distinct or bool(order)
                  or bool(agg)) and name not in _WINDOW_ONLY
        if is_agg:
            if "separator" not in agg and name in S._SEPARATOR_AGGREGATES and len(args) == 2:
                agg["separator"] = args.pop()        # string_agg(x, ','): the separator slot (S3-13)
            return S.AggregateCall(name=name, args=tuple(args), distinct=distinct, order_by=order, **agg)
        if distinct or order:
            return self.opaque("call.scalar_modifiers", node, "DISTINCT or ORDER BY in a scalar call")
        return S.FunctionCall(name=name, args=tuple(args))

    def safe_func(self, node: exp.Expression) -> Any:
        """BigQuery SAFE.f(...): the call with safe=True (S3-04)."""
        inner = self.expr(node.this)
        if isinstance(inner, S.FunctionCall):
            return _replace(inner, safe=True)
        return self.opaque("call.safe_prefix", node, f"SAFE. on a {getattr(inner, 'kind', '?')}")

    def parameterized_agg(self, node: exp.Expression) -> Any:
        """ClickHouse quantiles(0.5, 0.9)(x): parameters, then arguments (S3-03)."""
        name = node.this if isinstance(node.this, str) else _ident(node.this)
        return S.AggregateCall(name=name.lower(), parameters=tuple(self.expr(p) for p in node.expressions),
                               args=tuple(self.expr(a) for a in (node.args.get("params") or [])))

    def extract(self, node: exp.Extract) -> Any:
        """EXTRACT(YEAR FROM d): extract(DatePart, d)."""
        part = node.this
        word = _ident(part) if isinstance(part, (exp.Var, exp.Identifier, exp.Column)) else None
        dp = S.date_part_word(word) if word else None
        if dp is None:
            return self.opaque("extract.field", node, f"EXTRACT field {self._text(part)} is not a date part")
        m = re.search(rf"\bEXTRACT\s*\(\s*({re.escape(word)})\b", self.sql_text, re.I)
        written = m.group(1) if m else word
        return S.FunctionCall(name="extract", args=(_replace(dp, written=written), self.expr(node.expression)))

    def function(self, node: exp.Expression) -> Any:
        if not isinstance(node, (exp.Anonymous, exp.AggFunc)):
            written = self._meta_name(node)
            if written is not None:
                args = self._source_call_args(node)
                if args is not None:
                    return self._make_call(written, args, node)
        if not isinstance(node, (exp.Anonymous, exp.Extract)) and self._meta_name(node) is None:
            text = self._text(node)
            if text.upper().startswith("EXTRACT("):
                # YEAR(d) and friends are EXTRACT(YEAR FROM d) in some dialects; the unit
                # is implied by sqlglot's class, so read it back from the dialect's text.
                try:
                    parsed = sqlglot.parse_one(text, read=self.dialect)
                except Exception:
                    parsed = None
                if isinstance(parsed, exp.Extract) and node.this is not None and len(self._canonical_args(node)) == 1 \
                        and re.search(r"\bextract\s*\(", self.sql_text, re.IGNORECASE):
                    return self.extract(exp.Extract(this=parsed.this, expression=node.this))
        name = self._function_name(node)
        if name is None:
            return self.opaque("call.unwritten", node, f"sqlglot {type(node).__name__} is not written as a call "
                                                         "in the source")
        raw_args = self._call_args(node)
        distinct = False
        order: tuple = ()
        args: list[Any] = []
        agg: dict[str, Any] = {}
        for a in raw_args:
            if isinstance(a, exp.Limit) and a.this is not None:      # BigQuery ARRAY_AGG(x ... LIMIT n)
                agg["limit"] = self.expr(a.expression)
                a = a.this
            if isinstance(a, exp.HavingMax):                         # ANY_VALUE(x HAVING MAX y)
                agg["having_extreme"] = S.HavingExtreme(extreme="max" if a.args.get("max") else "min",
                                                        value=self.expr(a.expression))
                a = a.this
            if isinstance(a, exp.Order) and a.this is not None:
                order = self.order_by(a, ordinals=False)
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
        sep = node.args.get("separator") if isinstance(node, exp.GroupConcat) else None
        if sep is not None and args:            # T18: GROUP_CONCAT(x SEPARATOR ';') is a keyword clause
            agg["separator"] = args.pop()
        return self._make_call(name, args, node, distinct=distinct, order=order, **agg)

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

    def data_type(self, node: Any) -> Any:
        """sqlglot DataType -> a TYPES shape (``types.DataType``)."""
        if not isinstance(node, exp.DataType):
            return T.OpaqueType(engine=self.dialect or "unknown", native_name=self._text(node) or "?")
        tname = node.this.name if hasattr(node.this, "name") else str(node.this)
        shape = _TYPE_SHAPE.get(tname)
        native = self._text(node)
        params = [p for p in node.expressions if not isinstance(p, (exp.DataType, exp.ColumnDef))]
        nested = [p for p in node.expressions if isinstance(p, (exp.DataType, exp.ColumnDef))]
        nums = []
        for p in params:
            v = p.this if isinstance(p, exp.DataTypeParam) else p
            if isinstance(v, exp.Literal) and not v.is_string and v.this.isdigit():
                nums.append(int(v.this))
        if shape is None:
            self.misfit("datatype.family", "approximated", node, f"type {tname} has no canonical shape; held as opaque")
            return T.OpaqueType(engine=self.dialect or "unknown", native_name=native or tname)
        first = nums[0] if nums else None
        try:
            return self._shape(shape, tname, nums, first, nested, node)
        except ValueError as e:   # a parameter the shape rejects (e.g. precision out of range)
            self.misfit("datatype.parameters", "approximated", node, f"{tname}: {str(e).splitlines()[0][:120]}")
            return T.OpaqueType(engine=self.dialect or "unknown", native_name=native or tname)

    def _shape(self, shape: str, tname: str, nums: list[int], first: int | None, nested: list[Any], node: Any) -> Any:
        if shape == "integer":
            return T.IntegerType(bits=_INT_BITS[tname], signed=not tname.startswith("U"))
        if shape == "boolean":
            return T.SimpleType(name="boolean")
        if shape == "decimal":
            if tname == "MONEY":
                return T.DecimalType(precision=19, scale=4)
            if tname == "SMALLMONEY":
                return T.DecimalType(precision=10, scale=4)
            return T.DecimalType(precision=first, scale=nums[1] if len(nums) > 1 else None)
        if shape == "float":
            if tname in ("DOUBLE", "UDOUBLE"):
                return T.FloatType(bits=64)
            return T.FloatType(bits=32 if (first is None or first <= 24) else 64)
        if shape == "string":
            return T.StringType(length=first, fixed=tname in ("CHAR", "NCHAR", "BPCHAR"))
        if shape == "binary":
            return T.BinaryType(length=first, fixed=tname == "BINARY")
        if shape == "date":
            return T.SimpleType(name="date")
        if shape == "time":
            return T.TimeType(precision=first, with_time_zone=tname == "TIMETZ")
        if shape == "timestamp":
            p = {"TIMESTAMP_S": 0, "TIMESTAMP_MS": 3, "TIMESTAMP_NS": 9}.get(tname, first)
            tz = _TZ.get(tname, T.TimeZoneSemantics.wall_clock)
            if tname == "TIMESTAMPTZ" and self.dialect in ("snowflake", "oracle", "trino", "presto"):
                tz = T.TimeZoneSemantics.offset    # TIMESTAMP_TZ / WITH TIME ZONE keeps the offset there
            return T.TimestampType(precision=p, time_zone=tz)
        if shape == "interval":
            return T.IntervalType()
        if shape == "simple":
            return T.SimpleType(name=_SIMPLE_NAME[tname])
        if shape == "geography":
            return T.SpatialType(model=T.SpatialModel.geography, srid=4326)
        if shape == "array":
            return T.ArrayType(element=self.data_type(nested[0]) if nested else T.SimpleType(name="variant"))
        if shape == "map":
            if len(nested) == 2:
                return T.MapType(key=self.data_type(nested[0]), value=self.data_type(nested[1]))
            return T.MapType(key=T.StringType(), value=T.SimpleType(name="variant"))
        # struct
        fields = []
        for c in nested:
            if isinstance(c, exp.ColumnDef):
                fields.append(T.StructField(name=c.name, data_type=self.data_type(c.args.get("kind"))))
            else:
                self.misfit("datatype.struct_unnamed", "dropped", c, "unnamed struct member")
        if not fields:
            return T.MapType(key=T.StringType(), value=T.SimpleType(name="variant"))
        return T.StructType(fields=tuple(fields))


# ---------------------------------------------------------------------------
# Entry points


def _split(sql: str, dialect: str | None) -> list[exp.Expression | None]:
    return [t for t in sqlglot.parse(sql, read=dialect) if t is not None]


_MV_DATA = re.compile(r"\s+WITH\s+(NO\s+)?DATA\s*;?\s*$", re.IGNORECASE)
_CLONE_TT = re.compile(r"(\bCLONE\s+)([\w.`\"]+)\s+((?:VERSION|TIMESTAMP)\s+AS\s+OF\s+.+?)\s*;?\s*$",
                       re.IGNORECASE | re.DOTALL)
_CLONE_DEPTH = re.compile(r"\b(SHALLOW|DEEP)\s+(?=CLONE\b)", re.IGNORECASE)


def _rescue_command(sql: str, dialect: str | None) -> tuple[Any, list] | None:
    """CREATE forms sqlglot reads only as a Command (S3-14): MATERIALIZED VIEW ...
    WITH [NO] DATA and SHALLOW/DEEP CLONE. The flag is cut out, the rest parsed
    and mapped, and the flag set on the CreateStatement."""
    flags: dict[str, Any] = {}
    text = sql
    m = _MV_DATA.search(text)
    if m and re.match(r"\s*CREATE\b", text, re.IGNORECASE):
        flags["with_data"] = m.group(1) is None
        text = text[:m.start()]
    m = _CLONE_DEPTH.search(text)
    if m:
        flags["clone_depth"] = m.group(1).lower()
        text = text[:m.start()] + text[m.end():]
    clone_tt = None
    m = _CLONE_TT.search(text)
    if m:
        clone_tt = f"SELECT * FROM {m.group(2)} {m.group(3)}"
        text = text[:m.start(3)].rstrip()
    if not flags and clone_tt is None:
        return None
    try:
        trees = _split(text, dialect)
    except Exception:
        return None
    if len(trees) != 1 or not isinstance(trees[0], exp.Create):
        return None
    mapper = CamMapper(text, dialect)
    mapper.single_statement = True
    try:
        st = mapper.statement(trees[0])
        if not isinstance(st, S.CreateStatement):
            return None
        if clone_tt is not None:
            src = parse_detailed(clone_tt, dialect)
            if src.misfits or len(src.statements) != 1 or not isinstance(src.statements[0], S.SelectStatement):
                return None
            items = getattr(src.statements[0].query, "from_items", ())
            if len(items) != 1 or not isinstance(items[0], S.TableRef) or items[0].time_travel is None:
                return None
            flags["clone_of"] = items[0]
        return _replace(st, **flags), mapper.misfits
    except (ValidationError, Unmappable):
        return None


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
    out.comments = [S.SourceSpan(start=a, end=b) for a, b in comment_spans(sql)]
    for tree in trees:
        mapper = CamMapper(sql, dialect)
        mapper.single_statement = len(trees) == 1
        if isinstance(tree, exp.Command):
            rescued = _rescue_command(sql, dialect) if len(trees) == 1 else None
            if rescued is not None:
                out.statements.append(rescued[0])
                out.pairs.append((tree, rescued[0]))
                out.misfits.extend(rescued[1])
                continue
            out.sqlglot_unsupported.append(_ident(tree.this))
            out.statements.append(mapper.other_statement(tree, "Command"))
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
        except ValidationError as e:
            err = e.errors()[0]
            mapper.misfit("model.rejected", "statement", tree, f"{e.title}: {err['msg']}"[:200])
            out.statements.append(S.OtherStatement(text=mapper._text(tree), statement_type="unmappable:model.rejected"))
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
