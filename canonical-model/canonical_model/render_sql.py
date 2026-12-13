"""CAM -> SQL text (S3-19).

``render(statement_or_expression, dialect)`` writes a CAM SQL tree back as SQL
text in one dialect. The tree is faithful to what was written (J1), so the
renderer writes what the tree holds: names as written (quoted where the tree
says they were quoted or the name needs it), date parts as written, typed
literals as typed literals, the operator or function a node records.

Supported dialects: ANSI (``None``), PostgreSQL, Snowflake, BigQuery, DuckDB,
MySQL, SQLite (the corpus dialects), plus the spellings of Databricks/Spark,
T-SQL, Oracle and ClickHouse that the tree's own nodes need. A node that has
no spelling in the target dialect, and every opaque node, raises
``Unrenderable``: the renderer never invents SQL for a gap.

The round-trip test (tests/test_render.py) parses SQL, renders the CAM tree and
compares both texts after sqlglot's own normalisation.
"""
from __future__ import annotations

import re
from typing import Any

from . import sql as S


class Unrenderable(Exception):
    """The tree holds something with no spelling in the target dialect, or a gap."""


_SIMPLE = re.compile(r"[A-Za-z_][A-Za-z0-9_$]*")
_RESERVED = frozenset("""all and any array as asc between both by case cast check collate column constraint create
cross current_date current_time current_timestamp current_user default desc distinct do else end except exists false
fetch for foreign from full grant group having in inner intersect interval into is join lateral leading left like limit
natural not null offset on only or order outer over partition primary qualify references right rollup row rows select
session_user some table then to trailing true union unique user using values when where window with""".split())
_BACKTICK = frozenset({"mysql", "bigquery", "spark", "spark2", "databricks", "hive", "doris", "starrocks"})
_NO_TABLE_AS = frozenset({"oracle"})

_ARITH = {"add": "+", "sub": "-", "mul": "*", "div": "/", "mod": "%", "concat": "||", "bit_and": "&",
          "bit_or": "|", "shift_left": "<<", "shift_right": ">>"}
_CMP = {"eq": "=", "neq": "<>", "lt": "<", "lte": "<=", "gt": ">", "gte": ">="}
_JSON_OPS = {"arrow": "->", "arrow_text": "->>", "hash_arrow": "#>", "hash_arrow_text": "#>>"}


class Renderer:
    """One dialect's spelling of CAM SQL nodes. ``render(node)`` dispatches on ``kind``."""

    def __init__(self, dialect: str | None = None) -> None:
        self.d = (dialect or "").lower()

    # -- names and literals ----------------------------------------------------

    def ident(self, name: str, quoted: bool = False) -> str:
        if not quoted and _SIMPLE.fullmatch(name) and name.lower() not in _RESERVED:
            return name
        if self.d in _BACKTICK:
            return "`" + name.replace("`", "``") + "`"
        if self.d == "tsql":
            return "[" + name.replace("]", "]]") + "]"
        return '"' + name.replace('"', '""') + '"'

    def path(self, parts: tuple[str, ...], quoted: tuple[bool, ...] = ()) -> str:
        flags = quoted or (False,) * len(parts)
        return ".".join(self.ident(p, q) for p, q in zip(parts, flags))

    def string(self, s: str) -> str:
        s = str(s)
        if self.d in ("mysql", "bigquery", "spark", "databricks", "hive"):
            s = s.replace("\\", "\\\\")
        return "'" + s.replace("'", "''") + "'"

    # -- types -----------------------------------------------------------------

    def typ(self, t: Any) -> str:
        k = t.kind
        d = self.d
        if k == "simple_type":
            name = t.name if isinstance(t.name, str) else t.name.value
            return {"boolean": "BOOL" if d == "bigquery" else "BOOLEAN", "variant": "VARIANT"}.get(name, name.upper())
        if k == "integer_type":
            if d == "bigquery":
                return "INT64"
            if d == "clickhouse":
                return f"{'' if t.signed else 'U'}Int{t.bits}"
            return {8: "TINYINT", 16: "SMALLINT", 32: "INT", 64: "BIGINT", 128: "HUGEINT"}.get(t.bits, "INT")
        if k == "decimal_type":
            base = "NUMERIC" if d in ("bigquery", "postgres") else "DECIMAL"
            if t.precision is None:
                return base
            return f"{base}({t.precision}" + (f", {t.scale})" if t.scale is not None else ")")
        if k == "float_type":
            if d == "bigquery":
                return "FLOAT64"
            if (t.bits or 64) == 64:
                return "DOUBLE PRECISION" if d == "postgres" else "DOUBLE"
            return "REAL"
        if k == "string_type":
            if d == "bigquery":
                return "STRING" + (f"({t.length})" if t.length is not None else "")
            base = "CHAR" if t.fixed else "VARCHAR"
            if t.length is None and not t.fixed:
                base = "TEXT" if d in ("postgres", "mysql", "sqlite", "duckdb") else "VARCHAR"
            out = base + (f"({t.length})" if t.length is not None else "")
            if getattr(t, "charset", None):
                out += f" CHARACTER SET {t.charset}"
            return out
        if k == "binary_type":
            if d == "postgres":
                return "BYTEA"
            if d == "bigquery":
                return "BYTES"
            return ("BINARY" if t.fixed else "VARBINARY" if t.length else "BLOB") + \
                (f"({t.length})" if t.length is not None else "")
        if k == "timestamp_type":
            tz = t.time_zone.value if hasattr(t.time_zone, "value") else str(t.time_zone)
            p = f"({t.precision})" if t.precision is not None else ""
            if d == "snowflake":
                return {"wall_clock": "TIMESTAMP_NTZ", "instant": "TIMESTAMP_LTZ", "offset": "TIMESTAMP_TZ"}[tz] + p
            if d == "bigquery":
                return "DATETIME" if tz == "wall_clock" else "TIMESTAMP"
            if tz == "wall_clock":
                return "TIMESTAMP" + p
            return "TIMESTAMPTZ" if d in ("postgres", "duckdb") and not p else f"TIMESTAMP{p} WITH TIME ZONE"
        if k == "time_type":
            return "TIME" + (f"({t.precision})" if t.precision is not None else "") + \
                (" WITH TIME ZONE" if t.with_time_zone else "")
        if k == "array_type":
            el = self.typ(t.element)
            return f"{el}[]" if d in ("postgres", "duckdb") else f"ARRAY<{el}>"
        if k == "map_type":
            return f"MAP({self.typ(t.key)}, {self.typ(t.value)})" if d == "duckdb" else \
                f"MAP<{self.typ(t.key)}, {self.typ(t.value)}>"
        if k == "struct_type":
            if d == "duckdb":
                return "STRUCT(" + ", ".join(f"{self.ident(f.name)} {self.typ(f.data_type)}" for f in t.fields) + ")"
            return "STRUCT<" + ", ".join(f"{self.ident(f.name)} {self.typ(f.data_type)}" for f in t.fields) + ">"
        if k == "interval_type":
            return "INTERVAL"
        if k == "opaque_type":
            return t.native_name
        raise Unrenderable(f"type {k}")

    # -- dispatch --------------------------------------------------------------

    def render(self, node: Any) -> str:
        method = getattr(self, "x_" + node.kind, None)
        if method is None:
            raise Unrenderable(node.kind)
        return method(node)

    e = render

    def es(self, nodes: Any) -> str:
        return ", ".join(self.e(n) for n in nodes)

    # -- expressions -----------------------------------------------------------

    def x_column_ref(self, n: S.ColumnRef) -> str:
        return self.path(n.qualifier + (n.column,), n.quoted) + (" (+)" if n.outer_join_marker else "")

    def x_positional_column_ref(self, n: S.PositionalColumnRef) -> str:
        return ".".join([self.path(n.qualifier)] if n.qualifier else []) + ("." if n.qualifier else "") + f"${n.position}"

    def x_pseudo_column(self, n: S.PseudoColumn) -> str:
        return (n.name_native or n.name.value).upper()

    def x_alias_ref(self, n: S.AliasRef) -> str:
        return self.ident(n.alias)

    def x_ordinal_ref(self, n: S.OrdinalRef) -> str:
        return str(n.position)

    def x_lambda_param_ref(self, n: S.LambdaParamRef) -> str:
        return self.ident(n.name)

    def x_star(self, n: S.Star) -> str:
        if n.pattern_kind == S.StarPatternKind.regex:
            if n.qualifier or n.except_columns or n.replace or n.rename:
                raise Unrenderable("COLUMNS(...) with modifiers")
            return f"COLUMNS({self.string(n.pattern)})"
        s = (self.path(n.qualifier) + "." if n.qualifier else "") + "*"
        if n.pattern_kind is not None:
            s += f" {n.pattern_kind.value.upper()} {self.string(n.pattern)}"
        if n.except_columns:
            word = "EXCEPT" if self.d in ("bigquery", "databricks", "spark", "clickhouse") else "EXCLUDE"
            s += f" {word} (" + ", ".join(self.e(c) for c in n.except_columns) + ")"
        if n.replace:
            s += " REPLACE (" + ", ".join(f"{self.e(r.value)} AS {self.ident(r.name)}" for r in n.replace) + ")"
        if n.rename:
            s += " RENAME (" + ", ".join(f"{self.ident(r.old)} AS {self.ident(r.new)}" for r in n.rename) + ")"
        return s

    def x_literal(self, n: S.Literal_) -> str:
        v = n.value
        if v is None:
            s = "NULL"
        elif isinstance(v, bool):
            s = "TRUE" if v else "FALSE"
        elif isinstance(v, int) or n.numeric is not None:
            s = str(v)
        else:
            s = self.string(v)
        if n.data_type is not None:
            return f"{self.typ(n.data_type)} {s}"
        return s

    def x_interval(self, n: S.IntervalLiteral) -> str:
        if n.unit is None:
            return f"INTERVAL {self.e(n.value)}"
        u = n.unit.value.upper()
        if n.end_unit is not None:
            u += " TO " + n.end_unit.value.upper()
        return f"INTERVAL {self.e(n.value)} {u}"

    def x_keyword(self, n: S.Keyword) -> str:
        return n.word

    def x_date_part(self, n: S.DatePart) -> str:
        if n.week_start is not None:
            return f"WEEK({n.week_start.value.upper()})"
        word = n.written or (n.unit.value if n.unit is not None else (n.field_native or n.field.value)).upper()
        return self.string(word) if n.quoted else word

    def x_parameter(self, n: S.Parameter) -> str:
        st = n.style.value
        if st == "positional":
            return "?"
        if st == "numbered":
            return f"{n.prefix or '$'}{n.position}"
        if st == "session_variable":
            return f"{n.prefix or '@@'}{n.name}"
        if st == "pyformat":
            return f"%({n.name})s"
        if st == "template":
            return "{{ " + (n.name or "") + " }}"
        if st == "substitution":
            return "${" + (n.name or "") + "}"
        return f"{n.prefix or ':'}{n.name}"

    def x_named_argument(self, n: S.NamedArgument) -> str:
        return f"{self.ident(n.name)} => {self.e(n.value)}"

    def x_operator(self, n: S.Operator) -> str:
        op, o = n.op.value, n.operands
        unary = {"neg": "-", "pos": "+", "bit_not": "~"}
        if op in unary:
            return f"{unary[op]}({self.e(o[0])})"
        if op == "at_time_zone":
            return f"({self.e(o[0])} AT TIME ZONE {self.e(o[1])})"
        if op == "collate":
            return f"({self.e(o[0])} COLLATE {n.collation})"
        if op == "prior":
            return f"PRIOR {self.e(o[0])}"
        if op == "connect_by_root":
            return f"CONNECT_BY_ROOT {self.e(o[0])}"
        if op == "other":
            if len(o) == 1:
                return f"{n.op_native}({self.e(o[0])})"
            return f"({self.e(o[0])} {n.op_native} {self.e(o[1])})"
        if op == "pow":
            sym = n.op_native or ("^" if self.d in ("postgres", "duckdb") else None)
            if sym is None:
                return f"POWER({self.e(o[0])}, {self.e(o[1])})"
        elif op == "int_div":
            sym = n.op_native or ("//" if self.d == "duckdb" else "DIV")
        elif op == "bit_xor":
            sym = n.op_native or ("#" if self.d == "postgres" else "^")
        else:
            sym = n.op_native or _ARITH[op]
        return f"({self.e(o[0])} {sym} {self.e(o[1])})"

    def _fname(self, n: Any) -> str:
        return ".".join([self.ident(p) for p in getattr(n, "schema_path", ())] + [n.name])

    def x_function_call(self, n: S.FunctionCall) -> str:
        if n.name == "extract" and len(n.args) == 2 and isinstance(n.args[0], S.DatePart) and not n.schema_path:
            return f"EXTRACT({self.e(n.args[0])} FROM {self.e(n.args[1])})"
        inner = self.es(n.args)
        if n.returning is not None:
            inner += f" RETURNING {self.typ(n.returning)}"
        return ("SAFE." if n.safe else "") + f"{self._fname(n)}({inner})"

    def _null_treatment_inside(self) -> bool:
        return self.d in ("bigquery",)

    def x_window_function_call(self, n: S.WindowFunctionCall) -> str:
        inner = self.es(n.args)
        nt = f" {n.null_treatment.value.upper()} NULLS" if n.null_treatment else ""
        if nt and self._null_treatment_inside():
            return f"{n.name}({inner}{nt})" + (" FROM LAST" if n.from_last else "")
        return f"{n.name}({inner})" + (" FROM LAST" if n.from_last else "") + nt

    def x_aggregate_call(self, n: S.AggregateCall) -> str:
        args = self.es(n.args)
        inner = ("DISTINCT " if n.distinct else "") + args
        keyword_sep = n.separator is not None and n.name.lower() == "group_concat" and self.d != "sqlite"
        if n.separator is not None and not keyword_sep:
            inner += f", {self.e(n.separator)}"
        if n.on_overflow is not None:
            o = n.on_overflow
            inner += " ON OVERFLOW " + ("TRUNCATE" + (f" {self.e(o.filler)}" if o.filler is not None else "") +
                                        (" WITH COUNT" if o.with_count else " WITHOUT COUNT") if o.truncate else "ERROR")
        nt = f" {n.null_treatment.value.upper()} NULLS" if n.null_treatment else ""
        if nt and self._null_treatment_inside():
            inner += nt
            nt = ""
        if n.having_extreme is not None:
            inner += f" HAVING {n.having_extreme.extreme.upper()} {self.e(n.having_extreme.value)}"
        if n.order_by:
            inner += " ORDER BY " + self.sorts(n.order_by)
        if n.limit is not None:
            inner += f" LIMIT {self.e(n.limit)}"
        if keyword_sep:
            inner += f" SEPARATOR {self.e(n.separator)}"   # MySQL: after ORDER BY
        params = f"({self.es(n.parameters)})" if n.parameters else ""
        s = f"{self._fname(n)}{params}({inner})" + nt
        if n.keep is not None:
            s += f" KEEP (DENSE_RANK {n.keep.rank.upper()} ORDER BY {self.sorts(n.keep.order_by)})"
        if n.within_group:
            s += " WITHIN GROUP (ORDER BY " + self.sorts(n.within_group) + ")"
        if n.filter is not None:
            s += f" FILTER (WHERE {self.e(n.filter)})"
        return s

    def _bound(self, b: S.FrameBound) -> str:
        k = b.bound.value
        if k == "current_row":
            return "CURRENT ROW"
        if k.startswith("unbounded"):
            return k.replace("_", " ").upper()
        return f"{self.e(b.offset)} {k.upper()}"

    def spec(self, w: S.WindowSpec) -> str:
        parts = []
        if w.base_window:
            parts.append(self.ident(w.base_window))
        if w.partition_by:
            parts.append("PARTITION BY " + self.es(w.partition_by))
        if w.order_by:
            parts.append("ORDER BY " + self.sorts(w.order_by))
        if w.frame is not None:
            f = w.frame
            fs = f.unit.value.upper() + " " + (f"BETWEEN {self._bound(f.start)} AND {self._bound(f.end)}"
                                                 if f.end is not None else self._bound(f.start))
            if f.exclusion is not None:
                fs += " EXCLUDE " + f.exclusion.value.replace("_", " ").upper()
            parts.append(fs)
        return " ".join(parts)

    def x_window_call(self, n: S.WindowCall) -> str:
        f = self.e(n.function)
        if n.by_reference:
            return f"{f} OVER {self.ident(n.window.base_window or n.window.name)}"
        return f"{f} OVER ({self.spec(n.window)})"

    def x_comparison(self, n: S.Comparison) -> str:
        right = self.e(n.right)
        if n.quantifier is not None:
            right = f"{n.quantifier.value.upper()} {right}"
        return f"({self.e(n.left)} {_CMP[n.op.value]} {right})"

    def x_in(self, n: S.InList) -> str:
        if n.subquery is not None:
            return f"({self.e(n.value)} IN ({self.query(n.subquery)}))"
        return f"({self.e(n.value)} IN ({self.es(n.items)}))"

    def x_between(self, n: S.Between) -> str:
        sym = "SYMMETRIC " if n.symmetric else ""
        return f"({self.e(n.value)} BETWEEN {sym}{self.e(n.low)} AND {self.e(n.high)})"

    def _pattern_op(self, op: str) -> str:
        if op == "regex":
            return {"postgres": "~", "duckdb": "~", "mysql": "REGEXP", "sqlite": "REGEXP"}.get(self.d, "RLIKE")
        if op == "iregex":
            if self.d not in ("postgres", "duckdb", "redshift"):
                raise Unrenderable(f"case-insensitive regex match in {self.d or 'ansi'}")
            return "~*"
        return {"like": "LIKE", "ilike": "ILIKE", "similar_to": "SIMILAR TO", "glob": "GLOB"}[op]

    def x_pattern_match(self, n: S.PatternMatch, negate: bool = False) -> str:
        pat = self.e(n.pattern)
        if n.quantifier is not None:
            pat = f"{n.quantifier.value.upper()} {pat}"
        s = f"({self.e(n.value)} {'NOT ' if negate else ''}{self._pattern_op(n.op.value)} {pat}"
        if n.escape is not None:
            s += f" ESCAPE {self.e(n.escape)}"
        return s + ")"

    def x_is(self, n: S.IsPredicate, negate: bool = False) -> str:
        t = n.test.value
        no = "NOT " if negate else ""
        if t == "distinct_from":
            return f"({self.e(n.value)} IS {no}DISTINCT FROM {self.e(n.other)})"
        return f"({self.e(n.value)} IS {no}{t.upper()})"

    def x_containment(self, n: S.Containment) -> str:
        op = {"contains": "@>", "contained_by": "<@", "array_overlaps": "&&", "period_overlaps": "OVERLAPS"}[n.op.value]
        return f"({self.e(n.left)} {op} {self.e(n.right)})"

    def x_exists(self, n: S.Exists) -> str:
        return f"EXISTS ({self.query(n.subquery)})"

    def x_logical(self, n: S.Logical) -> str:
        return "(" + f" {n.op.value.upper()} ".join(self.e(o) for o in n.operands) + ")"

    def x_not(self, n: S.Not) -> str:
        if isinstance(n.operand, S.IsPredicate):
            return self.x_is(n.operand, negate=True)
        if isinstance(n.operand, S.PatternMatch) and n.operand.quantifier is None \
                and self._pattern_op(n.operand.op.value).replace(" ", "").isalpha():
            return self.x_pattern_match(n.operand, negate=True)       # a NOT LIKE p, as usually written
        return f"(NOT {self.e(n.operand)})"

    def x_case(self, n: S.Case) -> str:
        s = "CASE" + (f" {self.e(n.operand)}" if n.operand is not None else "")
        for b in n.branches:
            s += f" WHEN {self.e(b.when)} THEN {self.e(b.then)}"
        if n.else_ is not None:
            s += f" ELSE {self.e(n.else_)}"
        return s + " END"

    def x_cast(self, n: S.Cast) -> str:
        fn = ("SAFE_CAST" if self.d == "bigquery" else "TRY_CAST") if n.safe else "CAST"
        fmt = f" FORMAT {self.string(n.format)}" if n.format is not None else ""
        return f"{fn}({self.e(n.value)} AS {self.typ(n.to)}{fmt})"

    def x_subquery(self, n: S.SubqueryExpression) -> str:
        if n.as_array:
            return f"ARRAY({self.query(n.query)})"
        return f"({self.query(n.query)})"

    def x_row(self, n: S.RowConstructor) -> str:
        return f"({self.es(n.items)})" if len(n.items) != 1 else f"ROW({self.e(n.items[0])})"

    def x_array(self, n: S.ArrayConstructor) -> str:
        if n.data_type is not None:
            return f"{self.typ(n.data_type)}[{self.es(n.items)}]"
        if self.d in ("duckdb", "bigquery"):
            return f"[{self.es(n.items)}]"
        if self.d in ("snowflake", "spark", "databricks", "hive", "clickhouse"):
            return f"ARRAY_CONSTRUCT({self.es(n.items)})" if self.d == "snowflake" else f"array({self.es(n.items)})"
        return f"ARRAY[{self.es(n.items)}]"

    def x_struct(self, n: S.StructConstructor) -> str:
        if self.d == "duckdb" and all(isinstance(f, S.NamedArgument) for f in n.fields) and n.data_type is None:
            return "{" + ", ".join(f"{self.string(f.name)}: {self.e(f.value)}" for f in n.fields) + "}"
        fields = ", ".join(f"{self.e(f.value)} AS {self.ident(f.name)}" if isinstance(f, S.NamedArgument)
                           else self.e(f) for f in n.fields)
        head = self.typ(n.data_type) if n.data_type is not None else "STRUCT"
        return f"{head}({fields})"

    def x_map(self, n: S.MapConstructor) -> str:
        if self.d == "duckdb":
            return "MAP {" + ", ".join(f"{self.e(k)}: {self.e(v)}" for k, v in zip(n.keys, n.values)) + "}"
        if self.d in ("", "presto", "trino"):
            return f"MAP(ARRAY[{self.es(n.keys)}], ARRAY[{self.es(n.values)}])"
        return "MAP(" + ", ".join(f"{self.e(k)}, {self.e(v)}" for k, v in zip(n.keys, n.values)) + ")"

    def _step(self, base: str, st: S.PathStep) -> str:
        a = st.accessor.value
        if a == "dot":
            if st.field is None:
                raise Unrenderable("dot step without a field")
            return f"{base}.{self.ident(st.field)}"
        if a == "colon":
            if st.field is None:
                raise Unrenderable("colon step without a field")
            return f"{base}:{self.ident(st.field)}"
        if a in _JSON_OPS:
            key = self.string(st.field) if st.field is not None else self.e(st.index)
            return f"({base} {_JSON_OPS[a]} {key})"
        if st.wildcard:
            return f"{base}[*]"
        if st.is_slice:
            parts = [self.e(x) if x is not None else "" for x in (st.slice_start, st.slice_end)]
            if st.slice_step is not None:
                parts.append(self.e(st.slice_step))
            return f"{base}[{':'.join(parts)}]"
        if st.field is not None:
            return f"{base}[{self.string(st.field)}]"
        idx = self.e(st.index)
        if st.extra_indexes:
            idx += ", " + self.es(st.extra_indexes)
        if st.index_base is not None or st.safe:
            fn = ("SAFE_" if st.safe else "") + ("OFFSET" if st.index_base == 0 else "ORDINAL")
            idx = f"{fn}({idx})"
        return f"{base}[{idx}]"

    def x_path(self, n: S.PathAccess) -> str:
        s = self.e(n.base)
        if not isinstance(n.base, (S.ColumnRef, S.PathAccess, S.FunctionCall, S.Parameter)):
            s = f"({s})"
        for st in n.steps:
            s = self._step(s, st)
        return s

    def x_lambda(self, n: S.Lambda) -> str:
        names = [self.ident(p.name) for p in n.params]
        head = names[0] if len(names) == 1 else "(" + ", ".join(names) + ")"
        return f"{head} -> {self.e(n.body)}"

    def x_semantic_ref(self, n: S.SemanticRef) -> str:
        raise Unrenderable("semantic_ref needs the semantic layer to compile")

    def x_opaque(self, n: S.OpaqueExpression) -> str:
        raise Unrenderable(f"opaque expression ({n.reason})")

    # -- select list, sorting --------------------------------------------------

    def sorts(self, keys: Any) -> str:
        out = []
        for k in keys:
            s = self.e(k.value)
            if k.direction is not None:
                s += " " + k.direction.value.upper()
            if k.nulls is not None:
                s += " NULLS " + k.nulls.value.upper()
            out.append(s)
        return ", ".join(out)

    def item(self, it: Any) -> str:
        if isinstance(it, S.StarItem):
            return self.e(it.star)
        s = self.e(it.value)
        if it.alias_columns:
            return s + " AS (" + ", ".join(self.ident(c) for c in it.alias_columns) + ")"
        if it.alias:
            s += " AS " + self.ident(it.alias)
        return s

    def alias(self, a: S.TableAlias | None) -> str:
        if a is None:
            return ""
        s = ""
        if not a.name and len(a.columns) == 1 and self.d == "bigquery":
            return " AS " + self.ident(a.columns[0])     # UNNEST(arr) AS v names the value column
        if a.name:
            s = (" " if self.d in _NO_TABLE_AS else " AS ") + self.ident(a.name)
        if a.columns:
            s += "(" + ", ".join(self.ident(c) for c in a.columns) + ")"
        return s

    # -- FROM ------------------------------------------------------------------

    def sample(self, sm: S.TableSample, using: bool = False) -> str:
        if sm.unit == S.SampleUnit.bucket:
            on = f" ON {self.e(sm.bucket_on)}" if sm.bucket_on is not None else ""
            return f" TABLESAMPLE (BUCKET {self.e(sm.size)} OUT OF {self.e(sm.bucket_total)}{on})"
        if self.d == "clickhouse":
            return f" SAMPLE {self.e(sm.size)}" + (f" OFFSET {self.e(sm.offset)}" if sm.offset is not None else "")
        unit = {"percent": " PERCENT", "rows": " ROWS", None: "", "fraction": ""}[sm.unit.value if sm.unit else None]
        method = (sm.method_native or sm.method.value).upper() if sm.method is not None else ""
        if using:
            unit = "%" if unit == " PERCENT" else unit
            inside = ", ".join(([method] if method else []) + ([self.e(sm.seed)] if sm.seed is not None else []))
            return f" USING SAMPLE {self.e(sm.size)}{unit}" + (f" ({inside})" if inside else "")
        else:
            s = " TABLESAMPLE " + (f"{method} " if method else "") + f"({self.e(sm.size)}{unit})"
        if sm.seed is not None:
            s += f" REPEATABLE ({self.e(sm.seed)})"
        return s

    def time_travel(self, tt: S.TimeTravel) -> str:
        m = tt.mode.value
        p = self.e(tt.point) if tt.point is not None else ""
        if m.startswith("system_time"):
            if m == "system_time_all":
                return " FOR SYSTEM_TIME ALL"
            e = self.e(tt.end)
            return {"system_time_between": f" FOR SYSTEM_TIME BETWEEN {p} AND {e}",
                    "system_time_from_to": f" FOR SYSTEM_TIME FROM {p} TO {e}",
                    "system_time_contained_in": f" FOR SYSTEM_TIME CONTAINED IN ({p}, {e})"}[m]
        kind = (tt.point_kind.value if tt.point_kind else ("timestamp" if m == "as_of_timestamp" else "version"))
        if self.d == "bigquery":
            return f" FOR SYSTEM_TIME AS OF {p}"
        if self.d in ("databricks", "spark", "delta"):
            return f" {'TIMESTAMP' if kind == 'timestamp' else 'VERSION'} AS OF {p}"
        if m == "changes":
            raise Unrenderable("CHANGES clause")
        word = "BEFORE" if m == "before" else "AT"
        if self.d == "tsql":
            return f" FOR SYSTEM_TIME AS OF {p}"
        return f" {word}({kind.upper()} => {p})"

    def table_ref(self, f: S.TableRef) -> str:
        if f.name_expression is not None:
            raise Unrenderable("table name expression")
        s = ("ONLY " if f.only else "") + self.path(f.path, f.quoted)
        if f.time_travel is not None:
            s += self.time_travel(f.time_travel)
        s += self.alias(f.alias)
        if f.final:
            s += " FINAL"
        if f.sample is not None:
            s += self.sample(f.sample)
        if f.hints:
            if self.d == "tsql":
                s += " WITH (" + ", ".join(f.hints) + ")"
            else:
                s += " " + " ".join(f.hints)
        return s

    def table_function(self, f: S.TableFunctionRef) -> str:
        if f.columns or f.table_args:
            raise Unrenderable("JSON_TABLE columns / TABLE(t) arguments")
        calls = [f"{self._fname(c)}({self.es(c.args)})" for c in f.calls]
        body = calls[0] if len(calls) == 1 else "ROWS FROM (" + ", ".join(calls) + ")"
        if f.partition_by or f.order_by:
            over = []
            if f.partition_by:
                over.append("PARTITION BY " + self.es(f.partition_by))
            if f.order_by:
                over.append("ORDER BY " + self.sorts(f.order_by))
            body = f"TABLE({body} OVER ({' '.join(over)}))"
        elif self.d == "snowflake" and not f.lateral:
            body = f"TABLE({body})"
        if self.d in ("spark", "databricks", "hive") and f.lateral:
            return body  # rendered by the LATERAL VIEW join
        s = ("LATERAL " if f.lateral else "") + body
        if f.ordinality == S.Ordinality.ordinality:
            s += " WITH ORDINALITY"
        alias = f.alias
        if f.ordinality == S.Ordinality.ordinality and f.ordinality_alias:
            alias = S.TableAlias(name=alias.name if alias else "", columns=(alias.columns if alias else ()) +
                                 (f.ordinality_alias,))
        s += self.alias(alias)
        if f.ordinality == S.Ordinality.offset:
            s += " WITH OFFSET" + (f" AS {self.ident(f.ordinality_alias)}" if f.ordinality_alias else "")
        return s

    def frm(self, f: Any) -> str:
        k = f.kind
        if k == "table_ref":
            return self.table_ref(f)
        if k == "derived_table":
            return ("LATERAL " if f.lateral else "") + f"({self.query(f.query)})" + self.alias(f.alias)
        if k == "table_function_ref":
            return self.table_function(f)
        if k == "joined_table":
            return self.join(f)
        if k == "from_group":
            return "(" + ", ".join(self.frm(x) for x in f.items) + ")" + self.alias(f.alias)
        if k == "stage_ref":
            s = "@" + f.stage + (f"/{f.path}" if f.path else "")
            if f.options:
                s += " (" + ", ".join(self.e(o) for o in f.options) + ")"
            return s + self.alias(f.alias)
        if k == "pivot":
            return self.pivot(f)
        if k == "unpivot":
            return self.unpivot(f)
        if k == "opaque_from_item":
            raise Unrenderable(f"opaque FROM item ({f.reason})")
        raise Unrenderable(f"FROM {k}")

    def join(self, f: S.JoinedTable) -> str:
        if f.alias is not None:
            return "(" + self.join(f.model_copy(update={"alias": None})) + ")" + self.alias(f.alias)
        jt = f.join_type.value
        right = f.right
        cond = f.condition
        # T-SQL APPLY: CROSS APPLY = cross lateral, OUTER APPLY = LEFT JOIN LATERAL ... ON TRUE
        lateral_right = getattr(right, "lateral", False)
        if self.d == "tsql" and lateral_right:
            on_true = isinstance(cond, S.Literal_) and cond.value is True
            if jt == "cross" or (jt == "left" and on_true):
                word = "CROSS APPLY" if jt == "cross" else "OUTER APPLY"
                return f"{self.frm(f.left)} {word} {self.frm(_unlateral(right))}"
        if self.d in ("spark", "databricks", "hive") and isinstance(right, S.TableFunctionRef) and right.lateral:
            al = right.alias
            cols = " AS " + ", ".join(self.ident(c) for c in al.columns) if al and al.columns else ""
            name = f" {self.ident(al.name)}" if al and al.name else ""
            return f"{self.frm(f.left)} LATERAL VIEW {'OUTER ' if right.outer else ''}{self.table_function(right)}" \
                   f"{name}{cols}"
        words = {"inner": "JOIN", "left": "LEFT JOIN", "right": "RIGHT JOIN", "full": "FULL JOIN",
                 "cross": "CROSS JOIN", "left_semi": "SEMI JOIN" if self.d in ("duckdb", "") else "LEFT SEMI JOIN",
                 "left_anti": "ANTI JOIN" if self.d in ("duckdb", "") else "LEFT ANTI JOIN",
                 "right_semi": "RIGHT SEMI JOIN", "right_anti": "RIGHT ANTI JOIN", "positional": "POSITIONAL JOIN"}
        word = words[jt]
        if f.match == S.JoinMatch.asof:
            word = "ASOF " + word
        if f.strictness is not None:
            word = f"{f.strictness.upper()} {word}"
        if f.hint is not None:
            if f.hint == S.JoinHint.straight:
                word = "STRAIGHT_JOIN"
            else:
                hint = (f.hint_native or f.hint.value).upper()
                word = word.replace("JOIN", f"{hint} JOIN") if jt != "inner" else f"INNER {hint} JOIN"
        if f.natural:
            word = "NATURAL " + word
        if jt == "cross" and cond is not None:
            raise Unrenderable("cross join with ON")
        right_txt = self.frm(right)
        if isinstance(right, S.JoinedTable):
            right_txt = f"({right_txt})"
        s = f"{self.frm(f.left)} {word} {right_txt}"
        if f.match_condition is not None and self.d == "duckdb":
            # DuckDB writes the one inequality inside ON
            cond = S.Logical(op=S.LogicalOp.and_, operands=(cond, f.match_condition)) if cond is not None \
                else f.match_condition
        elif f.match_condition is not None:
            s += f" MATCH_CONDITION ({self.e(f.match_condition)})"
        if cond is not None:
            s += f" ON {self.e(cond)}"
        if f.using:
            s += " USING (" + ", ".join(self.ident(c) for c in f.using) + ")"
            if f.using_alias:
                s += f" AS {self.ident(f.using_alias)}"
        return s

    def pivot(self, f: S.PivotRef) -> str:
        if f.values_query is not None or f.any_order_by or f.default_on_null is not None:
            raise Unrenderable("pivot extras")
        if f.statement_form:
            on = self.es(f.pivot_columns)
            if f.values:
                on += " IN (" + ", ".join(self.e(v.value) + (f" AS {self.ident(v.alias)}" if v.alias else "")
                                          for v in f.values) + ")"
            using = ", ".join(self.e(a.call) + (f" AS {self.ident(a.alias)}" if a.alias else "") for a in f.aggregates)
            grp = f" GROUP BY {self.es(f.group_by)}" if f.group_by else ""
            return f"PIVOT {self.frm(f.source)} ON {on} USING {using}{grp}"
        aggs = ", ".join(self.e(a.call) + (f" AS {self.ident(a.alias)}" if a.alias else "") for a in f.aggregates)
        cols = self.es(f.pivot_columns)
        if len(f.pivot_columns) > 1:
            cols = f"({cols})"
        if f.values_mode == "any":
            vals = "ANY"
        else:
            vals = ", ".join(self.e(v.value) + (f" AS {self.ident(v.alias)}" if v.alias else "") for v in f.values)
        grp = f" GROUP BY {self.es(f.group_by)}" if f.group_by else ""
        return f"{self.frm(f.source)} PIVOT ({aggs} FOR {cols} IN ({vals}){grp})" + self.alias(f.alias)

    def unpivot(self, f: S.UnpivotRef) -> str:
        vc = self.es_names(f.value_columns)
        nc = self.es_names(f.name_columns)
        srcs = []
        for g in f.sources:
            c = ", ".join(self.ident(x) for x in g.columns)
            c = f"({c})" if len(g.columns) > 1 else c
            if g.alias is not None:
                c += f" AS {self.e(g.alias)}"
            srcs.append(c)
        nulls = " INCLUDE NULLS" if f.include_nulls else ""
        return f"{self.frm(f.source)} UNPIVOT{nulls} ({vc} FOR {nc} IN ({', '.join(srcs)}))" + self.alias(f.alias)

    def es_names(self, names: Any) -> str:
        out = [self.ident(n) if isinstance(n, str) else self.e(n) for n in names]
        return out[0] if len(out) == 1 else "(" + ", ".join(out) + ")"

    # -- queries ---------------------------------------------------------------

    def gel(self, x: Any) -> str:
        k = x.kind
        if k == "grouping_expr":
            return self.e(x.value)
        if k == "grouping_set":
            return "(" + self.es(x.values) + ")"
        if k == "empty_grouping":
            return "()"
        word = {"rollup": "ROLLUP", "cube": "CUBE", "grouping_sets": "GROUPING SETS"}[k]
        return f"{word} (" + ", ".join(self.gel(y) for y in x.elements) + ")"

    def withc(self, w: S.WithClause | None) -> str:
        if w is None:
            return ""
        parts = [f"{self.e(b.value)} AS {self.ident(b.name)}" for b in w.bindings]
        for c in w.ctes:
            mat = "" if c.materialized is None else ("MATERIALIZED " if c.materialized else "NOT MATERIALIZED ")
            cols = "(" + ", ".join(self.ident(x) for x in c.columns) + ")" if c.columns else ""
            s = f"{self.ident(c.name)}{cols} AS {mat}({self.stmt_or_query(c.query)})"
            if c.search is not None:
                s += f" SEARCH {c.search.order.upper()} FIRST BY {', '.join(self.ident(x) for x in c.search.by)}" \
                     f" SET {self.ident(c.search.set_column)}"
            if c.cycle is not None:
                cy = c.cycle
                s += f" CYCLE {', '.join(self.ident(x) for x in cy.columns)} SET {self.ident(cy.mark_column)}"
                if cy.mark_value is not None:
                    s += f" TO {self.e(cy.mark_value)} DEFAULT {self.e(cy.default_value)}"
                if cy.path_column:
                    s += f" USING {self.ident(cy.path_column)}"
            parts.append(s)
        return ("WITH RECURSIVE " if w.recursive else "WITH ") + ", ".join(parts) + " "

    def stmt_or_query(self, x: Any) -> str:
        return self.stmt(x) if x.kind in ("insert", "update", "delete", "merge") else self.query(x)

    def limit(self, x: Any) -> str:
        lim = x.limit
        if lim is None:
            return ""
        if lim.syntax == "fetch" or lim.percent or lim.with_ties:
            s = f" OFFSET {self.e(lim.offset)} ROWS" if lim.offset is not None else ""
            if lim.count is not None:
                s += f" FETCH FIRST {self.e(lim.count)}{' PERCENT' if lim.percent else ''} ROWS " \
                     f"{'WITH TIES' if lim.with_ties else 'ONLY'}"
            return s
        s = f" LIMIT {self.e(lim.count)}" if lim.count is not None else ""
        if lim.offset is not None:
            s += f" OFFSET {self.e(lim.offset)}"
        return s

    def block(self, b: S.QueryBlock) -> str:
        if b.unmodeled:
            raise Unrenderable("unmodeled fragment")
        if len(b.from_items) == 1 and isinstance(b.from_items[0], S.PivotRef) and b.from_items[0].statement_form:
            if len(b.select) == 1 and isinstance(b.select[0], S.StarItem) and b.where is None:
                return self.pivot(b.from_items[0])      # DuckDB PIVOT statement
        top = ""
        if b.limit is not None and b.limit.syntax == "top" and self.d == "tsql":
            top = f"TOP {self.e(b.limit.count)}{' PERCENT' if b.limit.percent else ''}" \
                  f"{' WITH TIES' if b.limit.with_ties else ''} "
        s = "SELECT "
        if b.hints:
            s += "/*+ " + " ".join(b.hints) + " */ "
        if b.select_as:
            s += f"AS {b.select_as.upper()} "
        if b.distinct_on:
            s += "DISTINCT ON (" + self.es(b.distinct_on) + ") "
        elif b.distinct:
            s += "DISTINCT "
        s += top
        if b.implied_star:
            s = "SELECT *"
        else:
            s += ", ".join(self.item(i) for i in b.select)
        if b.into is not None:
            s += " INTO " + ("TEMPORARY " if b.into.temporary else "") + ("UNLOGGED " if b.into.unlogged else "") + \
                self.table_ref(b.into.target)
        if b.from_items:
            s += " FROM " + ", ".join(self.frm(f) for f in b.from_items)
        if b.sample is not None:
            s += self.sample(b.sample, using=True)
        if b.prewhere is not None:
            s += " PREWHERE " + self.e(b.prewhere)
        if b.where is not None:
            s += " WHERE " + self.e(b.where)
        if b.connect_by is not None:
            c = b.connect_by
            if c.start_with is not None:
                s += " START WITH " + self.e(c.start_with)
            s += " CONNECT BY " + ("NOCYCLE " if c.nocycle else "") + self.e(c.connect_by)
            if c.order_siblings_by:
                s += " ORDER SIBLINGS BY " + self.sorts(c.order_siblings_by)
        if b.group_by is not None:
            g = b.group_by
            if g.all:
                s += " GROUP BY ALL"
            elif self.d == "mysql" and len(g.elements) == 1 and isinstance(g.elements[0], S.Rollup):
                s += " GROUP BY " + ", ".join(self.gel(x) for x in g.elements[0].elements) + " WITH ROLLUP"
            else:
                s += " GROUP BY " + ("DISTINCT " if g.distinct else "") + ", ".join(self.gel(x) for x in g.elements)
            if g.modifier is not None:
                s += " WITH TOTALS"
        if b.having is not None:
            s += " HAVING " + self.e(b.having)
        if b.windows:
            s += " WINDOW " + ", ".join(f"{self.ident(w.name)} AS ({self.spec(w)})" for w in b.windows)
        if b.qualify is not None:
            s += " QUALIFY " + self.e(b.qualify)
        if b.distribute_by:
            s += " DISTRIBUTE BY " + self.es(b.distribute_by)
        if b.sort_by:
            s += " SORT BY " + self.sorts(b.sort_by)
        if b.cluster_by:
            s += " CLUSTER BY " + self.es(b.cluster_by)
        return s

    def query(self, x: Any) -> str:
        k = x.kind
        if k == "opaque_query":
            raise Unrenderable(f"opaque query ({x.reason})")
        w = self.withc(getattr(x, "with_", None))
        if k == "select":
            body = self.block(x)
        elif k == "set_operation":
            op = {"union": "UNION", "intersect": "INTERSECT", "except_": "EXCEPT", "except": "EXCEPT"}[x.op.value]
            if x.op.value in ("except", "except_") and self.d == "oracle":
                op = "MINUS"
            if self.d == "bigquery" and not x.all and op == "UNION":
                op += " DISTINCT"
            quant = " ALL" if x.all else ""
            mode = ""
            if x.matching == S.ColumnMatching.by_name:
                mode = " BY NAME" + (" ON (" + ", ".join(self.ident(c) for c in x.match_columns) + ")"
                                     if x.match_columns else "")
            elif x.matching == S.ColumnMatching.corresponding:
                mode = (" STRICT" if x.strict else "") + " CORRESPONDING" + \
                    (" BY (" + ", ".join(self.ident(c) for c in x.match_columns) + ")" if x.match_columns else "")
            outer = f"{x.outer.upper()} " if x.outer else ""
            body = f"{self._arm(x.left)} {outer}{op}{quant}{mode} {self._arm(x.right)}"
        elif k == "values":
            body = "VALUES " + ", ".join("(" + self.es(r) + ")" for r in x.rows)
        elif k == "parenthesized_query":
            body = f"({self.query(x.query)})"
        else:
            raise Unrenderable(f"query {k}")
        tail = ""
        if x.order_by:
            tail += " ORDER BY " + self.sorts(x.order_by)
        if k == "select" and x.limit_by is not None:
            lb = x.limit_by
            tail += f" LIMIT {self.e(lb.count)}" + (f" OFFSET {self.e(lb.offset)}" if lb.offset is not None else "") + \
                f" BY {self.es(lb.by)}"
        if not (k == "select" and x.limit is not None and x.limit.syntax == "top" and self.d == "tsql"):
            tail += self.limit(x)
        if k == "select":
            if x.settings:
                tail += " SETTINGS " + ", ".join(f"{s.name} = {self.e(s.value)}" for s in x.settings)
            if x.output_format:
                tail += f" {x.output_format}"
            if x.locking:
                tail += f" {x.locking}"
        return w + body + tail

    def _arm(self, q: Any) -> str:
        """A set-operation arm. Nested set operations keep their shape (precedence is
        the tree's shape), so they are always parenthesised."""
        text = self.query(q)
        if isinstance(q, S.SetOperation) or q.order_by or q.limit is not None or q.with_:
            return f"({text})"
        return text

    # -- statements ------------------------------------------------------------

    def assignment(self, a: S.Assignment) -> str:
        targets = [".".join(self.ident(p) for p in c) for c in a.columns]
        lhs = targets[0] if len(targets) == 1 else "(" + ", ".join(targets) + ")"
        return f"{lhs} = {self.e(a.value)}"

    def returning(self, s: Any) -> str:
        r = getattr(s, "returning", ())
        return " RETURNING " + ", ".join(self.item(i) for i in r) if r else ""

    def stmt(self, s: Any) -> str:
        k = s.kind
        if getattr(s, "unmodeled", ()):
            raise Unrenderable("unmodeled fragment")
        if k == "select_statement":
            return self.query(s.query)
        if k == "insert":
            return self.insert(s)
        if k == "update":
            out = self.withc(s.with_) + "UPDATE " + self.table_ref(s.target) + " SET " + \
                ", ".join(self.assignment(a) for a in s.assignments)
            if s.from_items:
                out += " FROM " + ", ".join(self.frm(f) for f in s.from_items)
            if s.where is not None:
                out += " WHERE " + self.e(s.where)
            return out + self.returning(s)
        if k == "delete":
            out = self.withc(s.with_) + "DELETE FROM " + self.table_ref(s.target)
            if s.using:
                out += " USING " + ", ".join(self.frm(f) for f in s.using)
            if s.where is not None:
                out += " WHERE " + self.e(s.where)
            return out + self.returning(s)
        if k == "merge":
            return self.merge(s)
        if k == "create":
            return self.create(s)
        if k == "copy":
            return self.copy(s)
        if k == "multi_insert":
            return self.multi_insert(s)
        if k in ("other_statement", "out_of_scope_statement"):
            return s.text
        raise Unrenderable(f"statement {k}")

    def insert(self, s: S.InsertStatement) -> str:
        alt = s.alternative
        if alt == "replace" and self.d == "mysql":
            head = "REPLACE INTO "
        elif alt == "ignore":
            head = "INSERT IGNORE INTO "
        elif alt is not None:
            head = f"INSERT OR {alt.upper()} INTO "
        else:
            head = "INSERT OVERWRITE " if s.overwrite else "INSERT INTO "
        if s.target_directory is not None:
            td = s.target_directory
            head = f"INSERT OVERWRITE {'LOCAL ' if td.local else ''}DIRECTORY {self.string(td.path)}"
            return self.withc(s.with_) + head + " " + self.query(s.source)
        if s.overwrite and self.d in ("spark", "databricks", "hive"):
            head = "INSERT OVERWRITE TABLE "
        out = self.withc(s.with_) + head + self.table_ref(s.target)
        if s.partition:
            out += " PARTITION (" + ", ".join(self.ident(p.column) + (f" = {self.e(p.value)}" if p.value is not None
                                                                      else "") for p in s.partition) + ")"
        if s.by_name:
            out += " BY NAME"
        if s.columns:
            out += " (" + ", ".join(self.ident(c) for c in s.columns) + ")"
        if s.replace_where is not None:
            out += " REPLACE WHERE " + self.e(s.replace_where)
        out += " DEFAULT VALUES" if s.source is None else " " + self.query(s.source)
        c = s.conflict
        if c is not None:
            if not c.target_columns and c.constraint is None and self.d == "mysql":
                out += " ON DUPLICATE KEY UPDATE " + ", ".join(self.assignment(a) for a in c.assignments)
            else:
                out += " ON CONFLICT"
                if c.constraint:
                    out += f" ON CONSTRAINT {self.ident(c.constraint)}"
                elif c.target_columns:
                    out += " (" + self.es(c.target_columns) + ")"
                if c.target_where is not None:
                    out += " WHERE " + self.e(c.target_where)
                if c.action == "do_nothing":
                    out += " DO NOTHING"
                else:
                    out += " DO UPDATE SET " + ", ".join(self.assignment(a) for a in c.assignments)
                    if c.where is not None:
                        out += " WHERE " + self.e(c.where)
        return out + self.returning(s)

    def merge(self, s: S.MergeStatement) -> str:
        out = self.withc(s.with_) + "MERGE INTO " + self.table_ref(s.target) + " USING " + self.frm(s.source) + \
            " ON " + self.e(s.on)
        for c in s.clauses:
            when = {"matched": "WHEN MATCHED", "not_matched_by_target": "WHEN NOT MATCHED",
                    "not_matched_by_source": "WHEN NOT MATCHED BY SOURCE"}[c.match.value]
            if c.condition is not None:
                when += " AND " + self.e(c.condition)
            a = c.action.value
            if a == "update":
                act = "UPDATE SET *" if c.all_columns else "UPDATE SET " + ", ".join(self.assignment(x)
                                                                                    for x in c.assignments)
            elif a == "delete":
                act = "DELETE"
            elif a == "do_nothing":
                act = "DO NOTHING"
            elif c.all_columns:
                act = "INSERT *"
            else:
                cols = " (" + ", ".join(self.ident(x) for x in c.insert_columns) + ")" if c.insert_columns else ""
                act = f"INSERT{cols} VALUES (" + self.es(c.insert_values) + ")"
            out += f" {when} THEN {act}"
        return out + self.returning(s)

    def multi_insert(self, s: S.MultiInsertStatement) -> str:
        out = self.withc(s.with_) + "INSERT " + ("OVERWRITE " if s.overwrite else "") + ("FIRST" if s.first else "ALL")
        for b in s.branches:
            if b.condition is not None:
                out += f" WHEN {self.e(b.condition)} THEN"
            elif b.is_else:
                out += " ELSE"
            for t in b.targets:
                out += " INTO " + self.table_ref(t.target)
                if t.columns:
                    out += " (" + ", ".join(self.ident(c) for c in t.columns) + ")"
                if t.values:
                    out += " VALUES (" + self.es(t.values) + ")"
        return out + " " + self.query(s.source)

    def column_def(self, c: S.ColumnDefinition) -> str:
        s = self.ident(c.name) + (f" {self.typ(c.data_type)}" if c.data_type is not None else "")
        if c.collation:
            s += f" COLLATE {c.collation}"
        if c.generated is not None:
            s += f" GENERATED ALWAYS AS ({self.e(c.generated.expression)})" + (" STORED" if c.generated.stored
                                                                                 else "")
        if c.identity:
            s += " GENERATED BY DEFAULT AS IDENTITY"
        if c.default is not None:
            s += f" DEFAULT {self.e(c.default)}"
        for k in c.constraints:
            s += " " + self.constraint(k, inline=True)
        if c.comment is not None:
            s += f" COMMENT {self.string(c.comment)}"
        return s

    def constraint(self, k: S.Constraint, inline: bool = False) -> str:
        s = f"CONSTRAINT {self.ident(k.name)} " if k.name else ""
        cols = "" if inline else " (" + ", ".join(self.ident(c) for c in k.columns) + ")"
        t = k.constraint_type.value
        if t == "not_null":
            return s + "NOT NULL"
        if t == "primary_key":
            s += "PRIMARY KEY" + cols
        elif t == "unique":
            s += "UNIQUE" + cols
        elif t == "check":
            s += f"CHECK ({self.e(k.check)})"
        elif t == "foreign_key":
            s += ("" if inline else "FOREIGN KEY" + cols + " ") + "REFERENCES " + self.table_ref(k.references)
            if k.referenced_columns:
                s += " (" + ", ".join(self.ident(c) for c in k.referenced_columns) + ")"
        if k.enforced is False:
            s += " NOT ENFORCED"
        return s

    def create(self, s: S.CreateStatement) -> str:
        kind = {"table": "TABLE", "view": "VIEW", "materialized_view": "MATERIALIZED VIEW",
                "dynamic_table": "DYNAMIC TABLE", "external_table": "EXTERNAL TABLE"}[s.object_kind.value]
        out = "CREATE " + ("OR REPLACE " if s.replace else "") + ("TEMPORARY " if s.temporary else "") + \
            ("TRANSIENT " if s.transient else "") + kind + " " + ("IF NOT EXISTS " if s.if_not_exists else "") + \
            self.table_ref(s.target)
        if s.clone_of is not None:
            depth = f"{s.clone_depth.upper()} " if s.clone_depth else ""
            return out + f" {depth}CLONE " + self.table_ref(s.clone_of)
        if s.columns or s.constraints:
            out += " (" + ", ".join([self.column_def(c) for c in s.columns] +
                                    [self.constraint(k) for k in s.constraints]) + ")"
        if s.refresh is not None:
            r = s.refresh
            if r.target_lag is not None:
                q = r.target_lag.quantity
                out += f" TARGET_LAG = '{q} {r.target_lag.unit.value}{'' if q == 1 else 's'}'"
            elif r.downstream:
                out += " TARGET_LAG = DOWNSTREAM"
            if r.mode is not None:
                out += f" REFRESH_MODE = {r.mode.value.upper()}"
        if s.partition_by:
            out += " PARTITION BY " + self.es(s.partition_by)
        if s.cluster_by:
            out += " CLUSTER BY " + self.es(s.cluster_by)
        for p in s.properties:
            out += f" {p.name}" + (f" = {p.value}" if p.value is not None else "")
        if s.comment is not None:
            out += f" COMMENT = {self.string(s.comment)}" if self.d == "snowflake" else \
                f" COMMENT {self.string(s.comment)}"
        if s.query is not None:
            out += " AS " + self.query(s.query)
            if s.with_data is not None:
                out += " WITH DATA" if s.with_data else " WITH NO DATA"
        return out

    def _location(self, loc: S.StageRef) -> str:
        if re.match(r"[a-z][a-z0-9+.-]*://", loc.stage):
            return self.string(loc.stage + (f"/{loc.path}" if loc.path else ""))
        return "@" + loc.stage + (f"/{loc.path}" if loc.path else "")

    def copy(self, s: S.CopyStatement) -> str:
        target = self.table_ref(s.target_table) if s.target_table is not None else self._location(s.target_location)
        if s.columns:
            target += " (" + ", ".join(self.ident(c) for c in s.columns) + ")"
        if s.source_query is not None:
            src = f"({self.query(s.source_query)})"
        elif s.source_table is not None:
            src = self.table_ref(s.source_table)
        else:
            src = self._location(s.source_location)
        out = f"COPY INTO {target} FROM {src}"
        if s.file_format:
            out += " FILE_FORMAT = (" + " ".join(f"{p.name} = {p.value}" for p in s.file_format) + ")"
        for p in s.options:
            out += f" {p.name}" + (f" = {p.value}" if p.value is not None else "")
        return out


def _unlateral(f: Any) -> Any:
    return f.model_copy(update={"lateral": False})


def render(node: Any, dialect: str | None = None) -> str:
    """SQL text for a CAM statement, query expression or expression."""
    r = Renderer(dialect)
    kind = getattr(node, "kind", "")
    if kind in ("select_statement", "insert", "update", "delete", "merge", "create", "copy", "multi_insert",
                "other_statement", "out_of_scope_statement"):
        return r.stmt(node)
    if kind in ("select", "set_operation", "values", "parenthesized_query", "opaque_query"):
        return r.query(node)
    return r.render(node)
