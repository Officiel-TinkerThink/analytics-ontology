"""Render CAM v3 SQL instances back to SQL text (generic spelling), for round-trip
comparison: original text and rendered text are both parsed by sqlglot in the
source dialect and compared after normalization. Unsupported node -> Unsupported."""
from __future__ import annotations
import sys, re
sys.path.insert(0, "/root/rounds/r3/canonical-model")
from canonical_model import sql as S
from canonical_model import types as T
import sqlglot
from sqlglot import exp


class Unsupported(Exception):
    pass


QUOTE = ['"']


def q(name):
    if name is None:
        return ""
    if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_$]*", name):
        return name
    c = QUOTE[0]
    return c + name.replace(c, c + c) + c


def lit_str(s):
    return "'" + str(s).replace("'", "''") + "'"


_OP = {"add": "+", "sub": "-", "mul": "*", "div": "/", "mod": "%", "pow": "^", "concat": "||",
       "bit_and": "&", "bit_or": "|", "bit_xor": "#", "shift_left": "<<", "shift_right": ">>", "int_div": "DIV"}
_CMP = {"eq": "=", "neq": "<>", "lt": "<", "lte": "<=", "gt": ">", "gte": ">="}


class R:
    def __init__(self, dialect):
        self.d = dialect
        QUOTE[0] = "`" if dialect in ("mysql", "bigquery", "spark", "databricks", "hive", "sqlite") else '"'

    # ---------------- types
    def typ(self, t):
        k = t.kind
        if k == "simple_type":
            return {"date": "DATE", "boolean": "BOOLEAN", "json": "JSON", "uuid": "UUID"}.get(str(getattr(t.name, "value", t.name)), str(getattr(t.name, "value", t.name)).upper())
        if k == "integer_type":
            return {8: "TINYINT", 16: "SMALLINT", 32: "INT", 64: "BIGINT", 128: "HUGEINT"}.get(t.bits, "INT")
        if k == "decimal_type":
            if t.precision is None:
                return "DECIMAL"
            return f"DECIMAL({t.precision}" + (f", {t.scale})" if t.scale is not None else ")")
        if k == "float_type":
            return "DOUBLE" if (t.bits or 64) == 64 else "FLOAT"
        if k == "string_type":
            base = "CHAR" if t.fixed else "VARCHAR"
            if t.length is None and not t.fixed:
                base = "TEXT"
            return base + (f"({t.length})" if t.length is not None else "")
        if k == "binary_type":
            return "BINARY" if t.fixed else "VARBINARY" if t.length else "BLOB"
        if k == "timestamp_type":
            tz = str(getattr(t.time_zone, "value", t.time_zone))
            return "TIMESTAMPTZ" if tz in ("instant", "with_offset") else "TIMESTAMP"
        if k == "time_type":
            return "TIME"
        if k == "array_type":
            return f"ARRAY<{self.typ(t.element)}>"
        if k == "map_type":
            return f"MAP<{self.typ(t.key)}, {self.typ(t.value)}>"
        if k == "struct_type":
            return "STRUCT<" + ", ".join(f"{q(f.name)} {self.typ(f.data_type)}" for f in t.fields) + ">"
        if k == "interval_type":
            return "INTERVAL"
        if k == "opaque_type":
            return t.native_name
        raise Unsupported("type " + k)

    # ---------------- expressions
    def e(self, n):
        if n is None:
            raise Unsupported("None expr")
        m = getattr(self, "x_" + n.kind, None)
        if m is None:
            raise Unsupported("expr " + n.kind)
        return m(n)

    def es(self, ns):
        return ", ".join(self.e(x) for x in ns)

    def x_column_ref(self, n):
        return ".".join(q(p) for p in (*n.qualifier, n.column)) + (" (+)" if n.outer_join_marker else "")

    def x_alias_ref(self, n):
        return q(n.alias)

    def x_ordinal_ref(self, n):
        return str(n.position)

    def x_lambda_param_ref(self, n):
        return q(n.name)

    def x_pseudo_column(self, n):
        return (n.name_native or n.name.value).upper()

    def x_star(self, n):
        s = ".".join(q(p) for p in n.qualifier) + ("." if n.qualifier else "") + "*"
        if n.except_columns:
            s += " EXCEPT (" + ", ".join(q(c) if isinstance(c, str) else ".".join(q(x) if isinstance(x,str) else self.e(x) for x in c) for c in n.except_columns) + ")"
        if n.replace:
            s += " REPLACE (" + ", ".join(self.item(i) for i in n.replace) + ")"
        if n.rename or n.pattern:
            raise Unsupported("star rename/pattern")
        return s

    def x_literal(self, n):
        v = n.value
        if v is None:
            s = "NULL"
        elif isinstance(v, bool):
            s = "TRUE" if v else "FALSE"
        elif n.numeric is not None or isinstance(v, (int, float)):
            s = str(v)
        else:
            s = lit_str(v)
        if n.data_type is not None:
            s = f"CAST({s} AS {self.typ(n.data_type)})"
        return s

    def x_interval(self, n):
        u = n.unit.value.upper() if n.unit else ""
        if n.end_unit:
            u += " TO " + n.end_unit.value.upper()
        return f"INTERVAL {self.e(n.value)} {u}".rstrip()

    def x_keyword(self, n):
        return n.word

    def x_parameter(self, n):
        if n.style.value == "positional":
            return "?"
        return (n.prefix or ":") + (n.name or str(n.position or ""))

    def x_named_argument(self, n):
        return f"{q(n.name)} => {self.e(n.value)}"

    def x_operator(self, n):
        op = n.op.value
        o = n.operands
        if op == "neg":
            return f"-({self.e(o[0])})"
        if op == "pos":
            return f"+({self.e(o[0])})"
        if op == "bit_not":
            return f"~({self.e(o[0])})"
        if op == "at_time_zone":
            return f"({self.e(o[0])} AT TIME ZONE {self.e(o[1])})"
        if op == "collate":
            return f"({self.e(o[0])} COLLATE {n.collation or self.e(o[1])})"
        if op == "prior":
            return f"PRIOR {self.e(o[0])}"
        if op == "connect_by_root":
            return f"CONNECT_BY_ROOT {self.e(o[0])}"
        if op == "other":
            if len(o) == 2:
                return f"({self.e(o[0])} {n.op_native} {self.e(o[1])})"
            raise Unsupported("op other")
        sym = n.op_native if (op in ("pow", "bit_xor", "int_div", "concat") and n.op_native) else _OP[op]
        return "(" + f" {sym} ".join(self.e(x) for x in o) + ")"

    def _fname(self, n):
        return ".".join([*(getattr(n, "schema_path", ()) or ()), n.name])

    def x_function_call(self, n):
        return f"{self._fname(n)}({self.es(n.args)})"

    def x_window_function_call(self, n):
        s = f"{n.name}({self.es(n.args)}"
        if n.null_treatment:
            s += f" {n.null_treatment.value.upper()} NULLS"
        s += ")"
        if n.from_last:
            raise Unsupported("from_last")
        return s

    def x_aggregate_call(self, n):
        inner = ("DISTINCT " if n.distinct else "") + (self.es(n.args) if n.args else ("*" if n.name.lower() == "count" else ""))
        if n.null_treatment:
            inner += f" {n.null_treatment.value.upper()} NULLS"
        if n.separator is not None:
            inner += f" SEPARATOR {self.e(n.separator)}"
        if n.order_by:
            inner += " ORDER BY " + self.sorts(n.order_by)
        if n.limit is not None:
            inner += f" LIMIT {self.e(n.limit)}"
        if n.parameters or n.having_extreme or n.on_overflow or n.keep:
            raise Unsupported("agg extras")
        s = f"{self._fname(n)}({inner})"
        if n.within_group:
            s += " WITHIN GROUP (ORDER BY " + self.sorts(n.within_group) + ")"
        if n.filter is not None:
            s += f" FILTER (WHERE {self.e(n.filter)})"
        return s

    def bound(self, b):
        k = b.bound.value
        if k == "current_row":
            return "CURRENT ROW"
        if k.startswith("unbounded"):
            return k.replace("_", " ").upper()
        return f"{self.e(b.offset)} {k.upper()}"

    def spec(self, w):
        parts = []
        if w.base_window:
            parts.append(q(w.base_window))
        if w.partition_by:
            parts.append("PARTITION BY " + self.es(w.partition_by))
        if w.order_by:
            parts.append("ORDER BY " + self.sorts(w.order_by))
        if w.frame:
            f = w.frame
            fs = f.unit.value.upper() + " "
            fs += f"BETWEEN {self.bound(f.start)} AND {self.bound(f.end)}" if f.end else self.bound(f.start)
            if f.exclusion:
                fs += " EXCLUDE " + {"no_others": "NO OTHERS", "current_row": "CURRENT ROW"}.get(f.exclusion.value, f.exclusion.value.upper())
            parts.append(fs)
        return " ".join(parts)

    def x_window_call(self, n):
        f = self.e(n.function)
        if n.by_reference:
            return f"{f} OVER {q(n.window.name or n.window.base_window)}"
        return f"{f} OVER ({self.spec(n.window)})"

    def x_comparison(self, n):
        r = n.right
        rs = self.e(r)
        if n.quantifier:
            rs = f"{n.quantifier.value.upper()} {rs}"
        return f"({self.e(n.left)} {_CMP[n.op.value]} {rs})"

    def x_in(self, n):
        if n.subquery is not None:
            return f"({self.e(n.value)} IN ({self.query(n.subquery)}))"
        return f"({self.e(n.value)} IN ({self.es(n.items)}))"

    def x_between(self, n):
        return f"({self.e(n.value)} BETWEEN {'SYMMETRIC ' if n.symmetric else ''}{self.e(n.low)} AND {self.e(n.high)})"

    def x_pattern(self, n):
        op = {"like": "LIKE", "ilike": "ILIKE", "similar_to": "SIMILAR TO", "glob": "GLOB", "regex": "RLIKE", "iregex": "~*"}[n.op.value]
        p = self.e(n.pattern)
        if n.quantifier:
            p = f"{n.quantifier.value.upper()} {p}"
        s = f"({self.e(n.value)} {op} {p}"
        if n.escape is not None:
            s += f" ESCAPE {self.e(n.escape)}"
        return s + ")"

    x_pattern_match = x_pattern

    def x_is(self, n):
        t = n.test.value
        if t == "distinct_from":
            return f"({self.e(n.value)} IS DISTINCT FROM {self.e(n.other)})"
        return f"({self.e(n.value)} IS {t.upper()})"

    def x_containment(self, n):
        op = {"contains": "@>", "contained_by": "<@", "array_overlaps": "&&", "period_overlaps": "OVERLAPS"}[n.op.value]
        return f"({self.e(n.left)} {op} {self.e(n.right)})"

    def x_exists(self, n):
        return f"EXISTS ({self.query(n.subquery)})"

    def x_logical(self, n):
        return "(" + f" {n.op.value.upper()} ".join(self.e(x) for x in n.operands) + ")"

    def x_not(self, n):
        o = n.operand
        if o.kind == "is" and o.test.value == "distinct_from":
            return f"({self.e(o.value)} IS NOT DISTINCT FROM {self.e(o.other)})"
        if o.kind == "is":
            return f"({self.e(o.value)} IS NOT {o.test.value.upper()})"
        return f"(NOT {self.e(o)})"

    def x_case(self, n):
        s = "CASE" + (f" {self.e(n.operand)}" if n.operand is not None else "")
        for b in n.branches:
            s += f" WHEN {self.e(b.when)} THEN {self.e(b.then)}"
        if n.else_ is not None:
            s += f" ELSE {self.e(n.else_)}"
        return s + " END"

    def x_cast(self, n):
        fn = "TRY_CAST" if n.safe else "CAST"
        if n.format is not None:
            raise Unsupported("cast format")
        return f"{fn}({self.e(n.value)} AS {self.typ(n.to)})"

    def x_subquery(self, n):
        if n.as_array:
            return f"ARRAY({self.query(n.query)})"
        return f"({self.query(n.query)})"

    x_subquery_expression = x_subquery

    def x_row(self, n):
        return f"({self.es(n.items)})"

    def x_array(self, n):
        return f"ARRAY[{self.es(n.items)}]"

    def x_lambda(self, n):
        ps = [p.name for p in n.params]
        head = ps[0] if len(ps) == 1 else "(" + ", ".join(ps) + ")"
        return f"{head} -> {self.e(n.body)}"

    def x_path_access(self, n):
        s = self.e(n.base)
        for st in n.steps:
            a = st.accessor.value
            if a == "dot" and st.field is not None:
                s += "." + q(st.field)
            elif a == "bracket" and st.index is not None and not st.is_slice:
                s += f"[{self.e(st.index)}]"
            elif a == "bracket" and st.field is not None:
                s += f"[{lit_str(st.field)}]"
            elif a in ("arrow", "arrow_text"):
                key = lit_str(st.field) if st.field is not None else self.e(st.index)
                s = f"({s} {'->' if a == 'arrow' else '->>'} {key})"
            elif a == "colon" and st.field is not None:
                s += ":" + q(st.field)
            else:
                raise Unsupported("path step " + a)
        return s

    x_path = x_path_access

    def x_opaque(self, n):
        raise Unsupported("opaque")

    # ---------------- query
    def sorts(self, ks):
        out = []
        for k in ks:
            s = self.e(k.value)
            if k.direction:
                s += " " + k.direction.value.upper()
            if k.nulls:
                s += " NULLS " + k.nulls.value.upper()
            out.append(s)
        return ", ".join(out)

    def item(self, it):
        if it.kind == "star_item":
            return self.e(it.star)
        s = self.e(it.value)
        if it.alias:
            s += " AS " + q(it.alias)
        return s

    def alias(self, a):
        if a is None:
            return ""
        s = " AS " + q(a.name) if a.name else ""
        if a.columns:
            s += "(" + ", ".join(q(c) for c in a.columns) + ")"
        return s

    def frm(self, f):
        k = f.kind
        if k == "table_ref":
            if f.name_expression is not None or f.sample or f.time_travel or f.hints or f.final or f.only:
                raise Unsupported("tableref extras")
            return ".".join(q(p) for p in f.path) + self.alias(f.alias)
        if k == "derived_table":
            return ("LATERAL " if f.lateral else "") + f"({self.query(f.query)})" + self.alias(f.alias)
        if k == "joined_table":
            if f.match.value != "standard" or f.hint or f.alias or f.using_alias or f.match_condition is not None:
                raise Unsupported("join extras")
            jt = f.join_type.value
            word = {"inner": "JOIN", "left": "LEFT JOIN", "right": "RIGHT JOIN", "full": "FULL JOIN", "cross": "CROSS JOIN",
                    "left_semi": "SEMI JOIN", "left_anti": "ANTI JOIN"}.get(jt)
            if word is None:
                raise Unsupported("join " + jt)
            if f.natural:
                word = "NATURAL " + word
            s = f"{self.frm(f.left)} {word} {self.frm(f.right)}"
            if f.condition is not None:
                s += f" ON {self.e(f.condition)}"
            if f.using:
                s += " USING (" + ", ".join(q(c) for c in f.using) + ")"
            return s
        if k == "table_function_ref":
            if len(f.calls) != 1 or f.table_args or f.partition_by or f.order_by or f.columns:
                raise Unsupported("tf extras")
            c = f.calls[0]
            s = ("LATERAL " if f.lateral else "") + f"{'.'.join([*c.schema_path, c.name])}({self.es(c.args)})"
            if f.ordinality.value == "ordinality":
                s += " WITH ORDINALITY"
            elif f.ordinality.value == "offset":
                raise Unsupported("offset")
            return s + self.alias(f.alias)
        raise Unsupported("from " + k)

    def block(self, b):
        if b.into or b.sample or b.prewhere or b.connect_by or b.distribute_by or b.sort_by or b.cluster_by or b.limit_by \
                or b.select_as or b.hints or b.settings or b.output_format or b.locking or b.unmodeled:
            raise Unsupported("block extras")
        s = "SELECT "
        if b.distinct_on:
            s += "DISTINCT ON (" + self.es(b.distinct_on) + ") "
        elif b.distinct:
            s += "DISTINCT "
        s += ", ".join(self.item(i) for i in b.select) if b.select else ("*" if b.implied_star else "")
        if b.from_items:
            s += " FROM " + ", ".join(self.frm(f) for f in b.from_items)
        if b.where is not None:
            s += " WHERE " + self.e(b.where)
        if b.group_by is not None:
            g = b.group_by
            if g.all:
                s += " GROUP BY ALL"
            else:
                if g.modifier is not None or g.distinct:
                    raise Unsupported("group modifier")
                s += " GROUP BY " + ", ".join(self.gel(x) for x in g.elements)
        if b.having is not None:
            s += " HAVING " + self.e(b.having)
        if b.windows:
            s += " WINDOW " + ", ".join(f"{q(w.name)} AS ({self.spec(w.model_copy(update={'name': None}))})" for w in b.windows)
        if b.qualify is not None:
            s += " QUALIFY " + self.e(b.qualify)
        return s

    def gel(self, x):
        k = x.kind
        if k == "grouping_expr":
            return self.e(x.value)
        if k == "expression_set":
            return "(" + self.es(x.values) + ")"
        if k == "empty_grouping":
            return "()"
        if k in ("rollup", "cube", "grouping_sets"):
            return {"rollup": "ROLLUP", "cube": "CUBE", "grouping_sets": "GROUPING SETS"}[k] + "(" + ", ".join(self.gel(y) for y in x.elements) + ")"
        raise Unsupported("gel " + k)

    def withc(self, w):
        if w is None:
            return ""
        if w.bindings:
            raise Unsupported("bindings")
        parts = []
        for c in w.ctes:
            if c.search or c.cycle:
                raise Unsupported("search/cycle")
            m = "" if c.materialized is None else ("MATERIALIZED " if c.materialized else "NOT MATERIALIZED ")
            cols = "(" + ", ".join(q(x) for x in c.columns) + ")" if c.columns else ""
            parts.append(f"{q(c.name)}{cols} AS {m}({self.stmt_or_query(c.query)})")
        return ("WITH RECURSIVE " if w.recursive else "WITH ") + ", ".join(parts) + " "

    def stmt_or_query(self, x):
        if x.kind.endswith("_statement"):
            return self.stmt(x)
        return self.query(x)

    def tail(self, x):
        s = ""
        if x.order_by:
            s += " ORDER BY " + self.sorts(x.order_by)
        if x.limit is not None:
            l = x.limit
            if l.percent or l.with_ties:
                raise Unsupported("limit extras")
            if l.count is not None:
                s += f" LIMIT {self.e(l.count)}"
            if l.offset is not None:
                s += f" OFFSET {self.e(l.offset)}"
        return s

    def query(self, x):
        k = x.kind
        w = self.withc(x.with_) if hasattr(x, "with_") else ""
        if k == "select":
            body = self.block(x)
        elif k == "set_operation":
            if x.matching.value != "by_position" or x.outer or x.strict:
                raise Unsupported("setop matching")
            body = f"({self.query(x.left)}) {x.op.value.upper()}{'' if not x.all else ' ALL'} ({self.query(x.right)})" \
                if x.all is not None else f"({self.query(x.left)}) {x.op.value.upper()} ({self.query(x.right)})"
        elif k == "values":
            body = "VALUES " + ", ".join("(" + self.es(r) + ")" for r in x.rows)
        elif k == "parenthesized_query":
            body = f"({self.query(x.query)})"
        else:
            raise Unsupported("query " + k)
        return w + body + self.tail(x)

    def stmt(self, s):
        k = s.kind
        if k == "select_statement":
            return self.query(s.query)
        raise Unsupported("stmt " + k)


# ---------------- comparison
def _norm_tree(t):
    t = t.copy()
    for n in list(t.walk()):
        if isinstance(n, exp.Paren) and n.parent is not None:
            n.replace(n.this)
    for n in t.walk():
        n.comments = None
        if isinstance(n, exp.Identifier):
            n.set("quoted", False)
            n.set("this", n.this.lower())
    return t


def norm_sql(text, dialect):
    t = sqlglot.parse_one(text, read=dialect)
    t = _norm_tree(t)
    return t.sql(dialect=dialect, normalize=True, pretty=False).lower()


def norm2(t):
    t = _norm_tree(t)
    for n in t.walk():
        if isinstance(n, exp.Join):
            if (n.args.get("kind") or "").upper() in ("INNER", "OUTER"):
                n.set("kind", None)
        if isinstance(n, exp.Not) and isinstance(n.this, exp.Paren):
            n.set("this", n.this.this)
    for n in list(t.walk()):
        if isinstance(n, (exp.Like, exp.ILike, exp.In, exp.Between, exp.SimilarTo, exp.RegexpLike, exp.Glob)) and n.args.get("negate"):
            n.set("negate", None)
            if n.parent is not None:
                n.replace(exp.Not(this=n.copy()))
        if isinstance(n, exp.SetOperation):
            for k in ("this", "expression"):
                a = n.args.get(k)
                if isinstance(a, exp.Subquery) and not a.args.get("alias") and isinstance(a.this, exp.Query):
                    n.set(k, a.this)
    return t


def tree_diff(a, b, path="root"):
    """First structural difference between two sqlglot trees, as (path, what)."""
    if type(a) is not type(b):
        return (path, f"{type(a).__name__} != {type(b).__name__}")
    if isinstance(a, exp.Expression):
        keys = set(a.args) | set(b.args)
        for k in sorted(keys):
            va, vb = a.args.get(k), b.args.get(k)
            if va in (None, False, []) and vb in (None, False, []):
                continue
            if isinstance(va, list) or isinstance(vb, list):
                va, vb = va or [], vb or []
                if len(va) != len(vb):
                    return (f"{path}.{type(a).__name__}.{k}", f"len {len(va)} != {len(vb)}")
                for i, (x, y) in enumerate(zip(va, vb)):
                    d = tree_diff(x, y, f"{path}.{type(a).__name__}.{k}[{i}]")
                    if d:
                        return d
            else:
                d = tree_diff(va, vb, f"{path}.{type(a).__name__}.{k}")
                if d:
                    return d
        return None
    if a != b:
        if isinstance(a, str) and isinstance(b, str) and a.lower() == b.lower():
            return None
        return (path, f"{a!r} != {b!r}")
    return None
