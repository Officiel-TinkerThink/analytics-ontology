"""Render CAM v2 SQL instances back to a sqlglot AST, and compare it with the
AST sqlglot built from the original text.

This catches information that validation cannot see: a dropped DISTINCT, a
lost NULLS LAST, a changed join type. The comparison is structural (two
sqlglot trees after the same normalization), and every difference is reported
with the path and argument where it occurs, so losses can be ranked by kind.

Normalization applied to both trees: parentheses removed (the tree shape holds
precedence), comments and type annotations dropped, identifier quoting ignored
(counted separately), and sqlglot's JSON path objects turned into the literal
key the parser keeps. Function calls are rendered as text in the source
dialect and re-read by sqlglot, so typed functions come back as the same
sqlglot classes.
"""
from __future__ import annotations

import sys
from typing import Any

sys.path.insert(0, "/root/rounds/r2/canonical-model")

import sqlglot  # noqa: E402
from sqlglot import exp  # noqa: E402

from canonical_model import sql as S  # noqa: E402
from canonical_model.core import TypeFamily  # noqa: E402

_ARITH_CLS = {
    S.ArithmeticOp.add: exp.Add, S.ArithmeticOp.sub: exp.Sub, S.ArithmeticOp.mul: exp.Mul,
    S.ArithmeticOp.div: exp.Div, S.ArithmeticOp.int_div: exp.IntDiv, S.ArithmeticOp.mod: exp.Mod,
    S.ArithmeticOp.pow: exp.Pow, S.ArithmeticOp.concat: exp.DPipe, S.ArithmeticOp.bit_and: exp.BitwiseAnd,
    S.ArithmeticOp.bit_or: exp.BitwiseOr, S.ArithmeticOp.bit_xor: exp.BitwiseXor,
    S.ArithmeticOp.shift_left: exp.BitwiseLeftShift, S.ArithmeticOp.shift_right: exp.BitwiseRightShift,
    S.ArithmeticOp.json_get: exp.JSONExtract, S.ArithmeticOp.json_get_text: exp.JSONExtractScalar,
    S.ArithmeticOp.contains: exp.ArrayContainsAll, S.ArithmeticOp.contained_by: exp.ArrayContainedBy,
    S.ArithmeticOp.overlaps: exp.ArrayOverlaps,
}
_OTHER_CLS = {"#>": exp.JSONBExtract, "#>>": exp.JSONBExtractScalar, "<->": exp.Distance, "-|-": exp.Adjacent}
_UNARY_CLS = {S.ArithmeticOp.neg: exp.Neg, S.ArithmeticOp.bit_not: exp.BitwiseNot, S.ArithmeticOp.prior: exp.Prior}
_CMP_CLS = {S.ComparisonOp.eq: exp.EQ, S.ComparisonOp.neq: exp.NEQ, S.ComparisonOp.lt: exp.LT,
            S.ComparisonOp.lte: exp.LTE, S.ComparisonOp.gt: exp.GT, S.ComparisonOp.gte: exp.GTE,
            S.ComparisonOp.null_safe_eq: exp.NullSafeEQ}
_PAT_CLS = {S.PatternOp.like: exp.Like, S.PatternOp.ilike: exp.ILike, S.PatternOp.similar_to: exp.SimilarTo,
            S.PatternOp.regex: exp.RegexpLike, S.PatternOp.glob: exp.Glob}
_LOG_CLS = {S.LogicalOp.and_: exp.And, S.LogicalOp.or_: exp.Or, S.LogicalOp.xor: exp.Xor}
_COMPOUND = (exp.Binary, exp.Connector, exp.Not, exp.Predicate, exp.Unary, exp.Between, exp.In, exp.Is)


class CamRenderer:
    """CAM -> sqlglot AST, one method per CAM node family (dispatch on ``kind``)."""

    def __init__(self, dialect: str | None):
        self.dialect = dialect
        self.null_ordering = sqlglot.Dialect.get_or_raise(dialect).NULL_ORDERING
        self._slots: dict[str, exp.Expression] = {}

    def _parse(self, text: str) -> exp.Expression:
        return sqlglot.parse_one(text, read=self.dialect)

    def _sql(self, node: exp.Expression) -> str:
        """Text of a rendered subtree, with every compound operand parenthesized
        (the AST built here has no Paren nodes, and sqlglot does not add them)."""
        node = node.copy()
        for n in reversed(list(node.walk())):  # bottom-up, so wrapped children stay attached
            if (isinstance(n, _COMPOUND) and n.parent is not None
                    and not isinstance(n.parent, (exp.Paren, exp.Escape, exp.Any, exp.All))):
                n.replace(exp.Paren(this=n.copy()))
        if isinstance(node, _COMPOUND):
            node = exp.Paren(this=node)
        return node.sql(dialect=self.dialect)

    @staticmethod
    def ident(name: str) -> exp.Identifier:
        return exp.Identifier(this=name, quoted=True)

    # statements

    def statement(self, st: Any) -> exp.Expression:
        return getattr(self, f"st_{st.kind}")(st)

    def st_select_statement(self, st: S.SelectStatement) -> exp.Expression:
        return self.query(st.query)

    def st_insert(self, st: S.InsertStatement) -> exp.Expression:
        target = self.table_ref(st.target)
        if st.columns:
            target = exp.Schema(this=target, expressions=[self.ident(c) for c in st.columns])
        args: dict[str, Any] = {"this": target, "expression": self.query(st.source) if st.source else None}
        if st.overwrite:
            args["overwrite"] = True
        if st.on_conflict:
            c = st.on_conflict[0]
            args["conflict"] = exp.OnConflict(
                conflict_keys=[self.ident(k) for k in st.conflict_target] or None,
                expressions=[self.assignment(a) for a in c.assignments] or None)
        if st.returning:
            args["returning"] = exp.Returning(expressions=[self.select_item(i) for i in st.returning])
        if st.with_:
            args["with_"] = self.with_clause(st.with_)
        return exp.Insert(**args)

    def assignment(self, a: S.Assignment) -> exp.Expression:
        return exp.EQ(this=exp.column(*reversed(a.column)) if len(a.column) <= 4 else exp.column(a.column[-1]),
                      expression=self.expr(a.value))

    def st_update(self, st: S.UpdateStatement) -> exp.Expression:
        args = {"this": self.table_ref(st.target), "expressions": [self.assignment(a) for a in st.assignments]}
        if st.from_items:
            args["from_"] = exp.From(this=self.from_item(st.from_items[0]))
        if st.where is not None:
            args["where"] = exp.Where(this=self.expr(st.where))
        if st.with_:
            args["with_"] = self.with_clause(st.with_)
        return exp.Update(**args)

    def st_delete(self, st: S.DeleteStatement) -> exp.Expression:
        args: dict[str, Any] = {"this": self.table_ref(st.target)}
        if st.using:
            args["using"] = [self.from_item(u) for u in st.using]
        if st.where is not None:
            args["where"] = exp.Where(this=self.expr(st.where))
        return exp.Delete(**args)

    def st_merge(self, st: S.MergeStatement) -> exp.Expression:
        return exp.Merge(this=self.table_ref(st.target), using=self.from_item(st.source), on=self.expr(st.on))

    def st_create(self, st: S.CreateStatement) -> exp.Expression:
        kind = "VIEW" if st.object_kind in (S.CreateKind.view, S.CreateKind.materialized_view) else "TABLE"
        return exp.Create(this=self.table_ref(st.target), kind=kind,
                          expression=self.query(st.query) if st.query else None)

    def st_other_statement(self, st: S.OtherStatement) -> exp.Expression:
        return exp.Command(this=st.text)

    # queries

    def query(self, q: Any) -> exp.Expression:
        return getattr(self, f"q_{q.kind}")(q)

    def with_clause(self, w: S.WithClause) -> exp.With:
        ctes = []
        for c in w.ctes:
            alias = exp.TableAlias(this=self.ident(c.name), columns=[self.ident(x) for x in c.columns] or None)
            ctes.append(exp.CTE(this=self.query(c.query), alias=alias, materialized=c.materialized))
        return exp.With(expressions=ctes, recursive=w.recursive or None)

    def _modifiers(self, args: dict[str, Any], q: Any) -> None:
        if q.order_by:
            args["order"] = exp.Order(expressions=[self.sort_key(k) for k in q.order_by])
        if q.limit is not None:
            lim = q.limit
            if lim.syntax == "fetch":
                args["limit"] = exp.Fetch(direction="FIRST", count=self.expr(lim.count) if lim.count else None)
            elif lim.count is not None or lim.limit_by:
                args["limit"] = exp.Limit(expression=self.expr(lim.count) if lim.count else None,
                                          expressions=[self.expr(e) for e in lim.limit_by] or None)
            if lim.offset is not None:
                args["offset"] = exp.Offset(expression=self.expr(lim.offset))
        if getattr(q, "with_", None) is not None:
            args["with_"] = self.with_clause(q.with_)

    def q_select(self, b: S.QueryBlock) -> exp.Expression:
        args: dict[str, Any] = {"expressions": [self.select_item(i) for i in b.select]}
        if b.distinct:
            args["distinct"] = exp.Distinct()
        if b.distinct_on:
            args["distinct"] = exp.Distinct(on=exp.Tuple(expressions=[self.expr(e) for e in b.distinct_on]))
        if b.from_items:
            args["from_"] = exp.From(this=self.from_item(b.from_items[0]))
            if len(b.from_items) > 1:
                args["joins"] = [exp.Join(this=self.from_item(f)) for f in b.from_items[1:]]
        for slot, cls in (("prewhere", exp.PreWhere), ("where", exp.Where), ("having", exp.Having),
                          ("qualify", exp.Qualify)):
            v = getattr(b, slot)
            if v is not None:
                args[slot] = cls(this=self.expr(v))
        if b.group_by is not None:
            args["group"] = self.group_by(b.group_by)
        if b.windows:
            args["windows"] = [self.window_definition(w) for w in b.windows]
        if b.connect_by is not None:
            h = b.connect_by
            args["connect"] = exp.Connect(start=self.expr(h.start_with) if h.start_with else None,
                                          connect=self.expr(h.connect_by), nocycle=h.nocycle or None)
        if b.select_as:
            args["kind"] = b.select_as.upper()
        self._modifiers(args, b)
        return exp.Select(**args)

    def q_set_operation(self, s: S.SetOperation) -> exp.Expression:
        cls = {S.SetOpKind.union: exp.Union, S.SetOpKind.intersect: exp.Intersect, S.SetOpKind.except_: exp.Except}[s.op]
        args: dict[str, Any] = {"this": self.query(s.left), "expression": self.query(s.right), "distinct": not s.all}
        if s.matching == S.ColumnMatching.by_name:
            args["by_name"] = True
        self._modifiers(args, s)
        return cls(**args)

    def q_values(self, v: S.ValuesQuery) -> exp.Expression:
        args: dict[str, Any] = {"expressions": [exp.Tuple(expressions=[self.expr(e) for e in r]) for r in v.rows]}
        return exp.Values(**args)

    def select_item(self, i: Any) -> exp.Expression:
        if isinstance(i, S.StarItem):
            return self.e_star(i.star)
        value = self.expr(i.value)
        return exp.Alias(this=value, alias=self.ident(i.alias)) if i.alias else value

    def sort_key(self, k: S.SortKey) -> exp.Expression:
        args: dict[str, Any] = {"this": self.expr(k.value)}
        if k.direction is not None:
            args["desc"] = k.direction == S.SortDirection.desc
        desc = k.direction == S.SortDirection.desc
        if k.nulls is not None:
            args["nulls_first"] = k.nulls == S.NullsOrder.first
        else:  # the dialect's default, as sqlglot's parser fills it in
            args["nulls_first"] = ((self.null_ordering == "nulls_are_small" and not desc)
                                   or (self.null_ordering == "nulls_are_large" and desc))
        return exp.Ordered(**args)

    def group_by(self, g: S.GroupBy) -> exp.Group:
        args: dict[str, Any] = {"expressions": [self.grouping(e) for e in g.elements]}
        if g.all:
            args["all"] = True
        if g.distinct:
            args["all"] = False
        if g.with_totals:
            args["totals"] = True
        return exp.Group(**args)

    def _gtuple(self, t: tuple) -> exp.Expression:
        return self.expr(t[0]) if len(t) == 1 else exp.Tuple(expressions=[self.expr(x) for x in t])

    def grouping(self, e: Any) -> exp.Expression:
        if isinstance(e, S.GroupingExpr):
            return self.expr(e.value)
        if isinstance(e, S.Rollup):
            return exp.Rollup(expressions=[self._gtuple(t) for t in e.elements])
        if isinstance(e, S.Cube):
            return exp.Cube(expressions=[self._gtuple(t) for t in e.elements])
        if isinstance(e, S.GroupingSets):
            return exp.GroupingSets(expressions=[self.grouping(x) for x in e.elements])
        if isinstance(e, S.EmptyGrouping):
            return exp.Tuple(expressions=[])
        return exp.Tuple(expressions=[self.expr(x) for x in e.values])

    # windows

    def window_definition(self, w: S.WindowSpec) -> exp.Window:
        node = self._window_args(w)
        return exp.Window(this=self.ident(w.name or ""), **node)

    def _window_args(self, w: S.WindowSpec) -> dict[str, Any]:
        args: dict[str, Any] = {}
        if w.partition_by:
            args["partition_by"] = [self.expr(e) for e in w.partition_by]
        if w.order_by:
            args["order"] = exp.Order(expressions=[self.sort_key(k) for k in w.order_by])
        if w.base_window:
            args["alias"] = self.ident(w.base_window)
        if w.frame is not None:
            f = w.frame

            def bound(b: S.FrameBound) -> tuple[Any, Any]:
                if b.bound == S.FrameBoundKind.current_row:
                    return "CURRENT ROW", None
                side = "PRECEDING" if b.bound in (S.FrameBoundKind.preceding, S.FrameBoundKind.unbounded_preceding) \
                    else "FOLLOWING"
                if b.bound in (S.FrameBoundKind.unbounded_preceding, S.FrameBoundKind.unbounded_following):
                    return "UNBOUNDED", side
                return self.expr(b.offset), side

            s, ss = bound(f.start)
            spec: dict[str, Any] = {"kind": f.unit.value.upper(), "start": s, "start_side": ss}
            if f.end is not None:
                spec["end"], spec["end_side"] = bound(f.end)
            if f.exclusion is not None:
                spec["exclude"] = f.exclusion.value.upper().replace("_", " ")
            args["spec"] = exp.WindowSpec(**spec)
        return args

    # FROM

    def table_alias(self, a: S.TableAlias | None) -> exp.TableAlias | None:
        if a is None:
            return None
        return exp.TableAlias(this=self.ident(a.name) if a.name else None,
                              columns=[self.ident(c) for c in a.columns] or None)

    def table_ref(self, t: S.TableRef) -> exp.Expression:
        parts = list(t.path)
        args: dict[str, Any] = {"this": self.ident(parts[-1])}
        if len(parts) > 1:
            args["db"] = self.ident(parts[-2])
        if len(parts) > 2:
            args["catalog"] = self.ident(parts[-3])
        if t.alias is not None:
            args["alias"] = self.table_alias(t.alias)
        if t.only:
            args["only"] = True
        node = exp.Table(**args)
        return exp.Final(this=node) if t.final else node

    def from_item(self, f: Any) -> exp.Expression:
        return getattr(self, f"f_{f.kind}")(f)

    def f_table_ref(self, t: S.TableRef) -> exp.Expression:
        return self.table_ref(t)

    def f_derived_table(self, d: S.DerivedTable) -> exp.Expression:
        node = exp.Subquery(this=self.query(d.query), alias=self.table_alias(d.alias))
        return exp.Lateral(this=node) if d.lateral else node

    def f_table_function(self, t: S.TableFunctionRef) -> exp.Expression:
        return exp.Table(this=self.e_function_call(t.call), alias=self.table_alias(t.alias))

    def f_unnest(self, u: S.UnnestRef) -> exp.Expression:
        return exp.Unnest(expressions=[self.expr(v) for v in u.values], alias=self.table_alias(u.alias))

    def f_values_ref(self, v: S.ValuesRef) -> exp.Expression:
        return exp.Values(expressions=[exp.Tuple(expressions=[self.expr(e) for e in r]) for r in v.rows],
                          alias=self.table_alias(v.alias))

    def f_joined_table(self, j: S.JoinedTable) -> exp.Expression:
        left = self.from_item(j.left)
        right = self.from_item(j.right)
        args: dict[str, Any] = {"this": right}
        jt = j.join_type
        if jt in (S.JoinType.left, S.JoinType.right, S.JoinType.full):
            args["side"] = jt.value.upper()
        elif jt == S.JoinType.cross:
            args["kind"] = "CROSS"
        elif jt in (S.JoinType.left_semi, S.JoinType.left_anti, S.JoinType.right_semi, S.JoinType.right_anti):
            side, kind = jt.value.split("_")
            args["kind"] = kind.upper()
            if side == "right":
                args["side"] = "RIGHT"
        if j.natural:
            args["method"] = "NATURAL"
        if j.match == S.JoinMatch.asof:
            args["method"] = "ASOF"
        if j.condition is not None:
            args["on"] = self.expr(j.condition)
        if j.using:
            args["using"] = [self.ident(u) for u in j.using]
        join = exp.Join(**args)
        # Left-deep joins attach to the FROM owner; a nested left side becomes a parenthesized table.
        return _JoinChain(left, join)

    def f_pivot(self, p: S.PivotRef) -> exp.Expression:
        return exp.Table(this=self.ident("__pivot__"))

    f_unpivot = f_match_recognize = f_pivot

    # expressions

    def expr(self, e: Any) -> exp.Expression:
        return getattr(self, f"e_{e.kind}")(e)

    def e_column_ref(self, c: S.ColumnRef) -> exp.Expression:
        q = list(c.qualifier)
        args: dict[str, Any] = {"this": self.ident(c.column)}
        for key in ("table", "db", "catalog"):
            if q:
                args[key] = self.ident(q.pop())
        node: exp.Expression = exp.Column(**args)
        return node

    def e_alias_ref(self, a: S.AliasRef) -> exp.Expression:
        return exp.Column(this=self.ident(a.alias))

    def e_ordinal_ref(self, o: S.OrdinalRef) -> exp.Expression:
        return exp.Literal.number(o.position)

    def e_star(self, s: S.Star) -> exp.Expression:
        args: dict[str, Any] = {}
        if s.except_columns:
            args["except_"] = [exp.column(c) for c in s.except_columns]
        if s.replace:
            args["replace"] = [exp.Alias(this=self.expr(r.value), alias=self.ident(r.name)) for r in s.replace]
        if s.rename:
            args["rename"] = [exp.Alias(this=exp.column(a), alias=self.ident(b)) for a, b in s.rename]
        if s.like_pattern is not None:
            args["ilike"] = exp.Literal.string(s.like_pattern)
        star = exp.Star(**args)
        if s.qualifier:
            q = list(s.qualifier)
            cargs: dict[str, Any] = {"this": star}
            for key in ("table", "db", "catalog"):
                if q:
                    cargs[key] = self.ident(q.pop())
            return exp.Column(**cargs)
        return star

    def e_literal(self, l: S.Literal_) -> exp.Expression:
        v = l.value
        if v is None:
            return exp.Null()
        if isinstance(v, bool):
            return exp.Boolean(this=v)
        if isinstance(v, (int, float)):
            return exp.Literal.number(repr(v) if isinstance(v, float) else v)
        fam = l.data_type.family if l.data_type else None
        native = l.data_type.native_name if l.data_type else None
        if fam in (TypeFamily.decimal, TypeFamily.float):
            return exp.Literal.number(v)
        if native == "hex":
            return exp.HexString(this=v)
        if native == "bit":
            return exp.BitString(this=v)
        if native == "bytes":
            return exp.ByteString(this=v)
        if native == "national":
            return exp.National(this=v)
        return exp.Literal.string(v)

    def e_interval(self, i: S.IntervalLiteral) -> exp.Expression:
        unit = None
        if i.unit is not None:
            unit = exp.Var(this=i.unit.value.upper())
            if i.end_unit is not None:
                unit = exp.IntervalSpan(this=unit, expression=exp.Var(this=i.end_unit.value.upper()))
        return exp.Interval(this=self.expr(i.value), unit=unit)

    def e_keyword(self, k: S.Keyword) -> exp.Expression:
        return exp.Var(this=k.word)

    def e_parameter(self, p: S.Parameter) -> exp.Expression:
        if p.style == S.ParameterStyle.positional:
            return exp.Placeholder()
        if p.style == S.ParameterStyle.numbered:
            return exp.Parameter(this=exp.Literal.number(p.position))
        if p.style == S.ParameterStyle.session_variable:
            return exp.SessionParameter(this=exp.Var(this=p.name))
        return exp.Placeholder(this=p.name)

    def e_named_argument(self, n: S.NamedArgument) -> exp.Expression:
        return exp.Kwarg(this=exp.Var(this=n.name), expression=self.expr(n.value))

    def e_arithmetic(self, a: S.Arithmetic) -> exp.Expression:
        ops = [self.expr(o) for o in a.operands]
        if a.op in _UNARY_CLS:
            return _UNARY_CLS[a.op](this=ops[0])
        if a.op == S.ArithmeticOp.at_time_zone:
            return exp.AtTimeZone(this=ops[0], zone=ops[1])
        if a.op == S.ArithmeticOp.collate:
            return exp.Collate(this=ops[0], expression=exp.Var(this=a.collation))
        if a.op == S.ArithmeticOp.other:
            return _OTHER_CLS[a.native_operator](this=ops[0], expression=ops[1])
        return _ARITH_CLS[a.op](this=ops[0], expression=ops[1])

    def _call_text(self, name: str, args: list[str], schema: tuple[str, ...] = ()) -> str:
        qual = ".".join(schema + (name,))
        return f"{qual}({', '.join(args)})"

    def _placeholders(self, values: list[Any]) -> tuple[list[str], dict[str, exp.Expression]]:
        """Stand-in names for rendered arguments: the call is read back by sqlglot
        with these names, then the real argument trees are put in their place, so
        the dialect generator never rewrites an argument (e.g. typed division)."""
        names, table = [], {}
        for v in values:
            key = f"__cam_arg_{len(self._slots)}"
            self._slots[key] = v
            names.append(key)
            table[key] = v
        return names, table

    def _parse_call(self, text: str) -> exp.Expression:
        node = self._parse(text)
        for col in list(node.find_all(exp.Column)):
            key = col.name
            if key in self._slots and not col.table:
                col.replace(self._slots[key].copy())
        return node

    def e_function_call(self, f: S.FunctionCall) -> exp.Expression:
        args, _ = self._placeholders([self.expr(a) for a in f.args])
        literal_args = [self._sql(self.expr(a)) if isinstance(a, (S.Literal_, S.Keyword)) else n
                        for a, n in zip(f.args, args)]
        if f.name == "extract" and len(args) == 2:
            return self._parse_call(f"EXTRACT({literal_args[0]} FROM {args[1]})")
        if not args and f.name in ("current_date", "current_timestamp", "current_time", "localtime", "localtimestamp"):
            return self._parse(f.name.upper())
        return self._parse_call(self._call_text(f.name, literal_args, f.schema_path))

    def e_aggregate_call(self, a: S.AggregateCall) -> exp.Expression:
        names, _ = self._placeholders([self.expr(x) for x in a.args])
        args = [self._sql(self.expr(x)) if isinstance(x, (S.Literal_, S.Keyword, S.Star)) else n
                for x, n in zip(a.args, names)]
        inner = ", ".join(args)
        if a.distinct:
            inner = "DISTINCT " + inner
        if a.order_by:
            inner += " ORDER BY " + ", ".join(self.sort_key(k).sql(dialect=self.dialect) for k in a.order_by)
        text = f"{a.name}({inner})"
        if a.within_group:
            text += " WITHIN GROUP (ORDER BY " + ", ".join(self.sort_key(k).sql(dialect=self.dialect)
                                                             for k in a.within_group) + ")"
        if a.filter is not None:
            text += f" FILTER (WHERE {self.expr(a.filter).sql(dialect=self.dialect)})"
        node = self._parse_call(text)
        if a.null_treatment is not None:
            node = (exp.IgnoreNulls if a.null_treatment == S.NullTreatment.ignore else exp.RespectNulls)(this=node)
        return node

    def e_window_call(self, w: S.WindowCall) -> exp.Expression:
        fn = self.expr(w.function)
        return exp.Window(this=fn, over="OVER", **self._window_args(w.window))

    def e_comparison(self, c: S.Comparison) -> exp.Expression:
        right = self.expr(c.right)
        if c.quantifier is not None:
            right = (exp.Any if c.quantifier == S.Quantifier.any else exp.All)(this=right)
        return _CMP_CLS[c.op](this=self.expr(c.left), expression=right)

    def e_in(self, i: S.InList) -> exp.Expression:
        if i.subquery is not None:
            return exp.In(this=self.expr(i.value), query=exp.Subquery(this=self.query(i.subquery)))
        return exp.In(this=self.expr(i.value), expressions=[self.expr(x) for x in i.items])

    def e_between(self, b: S.Between) -> exp.Expression:
        return exp.Between(this=self.expr(b.value), low=self.expr(b.low), high=self.expr(b.high),
                           symmetric=b.symmetric or None)

    def e_pattern_match(self, p: S.PatternMatch) -> exp.Expression:
        pattern = self.expr(p.pattern)
        if p.quantifier is not None:
            pattern = (exp.Any if p.quantifier == S.Quantifier.any else exp.All)(this=pattern)
        node = _PAT_CLS[p.op](this=self.expr(p.value), expression=pattern)
        if p.escape is not None:
            node = exp.Escape(this=node, expression=self.expr(p.escape))
        return node

    def e_is(self, i: S.IsPredicate) -> exp.Expression:
        if i.test == S.IsTest.distinct_from:
            return exp.NullSafeNEQ(this=self.expr(i.value), expression=self.expr(i.other))
        target = {S.IsTest.null: exp.Null(), S.IsTest.true: exp.Boolean(this=True),
                  S.IsTest.false: exp.Boolean(this=False), S.IsTest.unknown: exp.Var(this="UNKNOWN"),
                  S.IsTest.json: exp.Var(this="JSON")}[i.test]
        return exp.Is(this=self.expr(i.value), expression=target)

    def e_exists(self, e: S.Exists) -> exp.Expression:
        return exp.Exists(this=self.query(e.subquery))

    def e_logical(self, l: S.Logical) -> exp.Expression:
        cls = _LOG_CLS[l.op]
        node = self.expr(l.operands[0])
        for o in l.operands[1:]:
            node = cls(this=node, expression=self.expr(o))
        return node  # left-deep, as sqlglot parses a AND b AND c

    def e_not(self, n: S.Not) -> exp.Expression:
        return exp.Not(this=self.expr(n.operand))

    def e_case(self, c: S.Case) -> exp.Expression:
        return exp.Case(this=self.expr(c.operand) if c.operand is not None else None,
                        ifs=[exp.If(this=self.expr(b.when), true=self.expr(b.then)) for b in c.branches],
                        default=self.expr(c.else_) if c.else_ is not None else None)

    def e_cast(self, c: S.Cast) -> exp.Expression:
        (value,), _ = self._placeholders([self.expr(c.value)])
        fn = "TRY_CAST" if c.safe else "CAST"
        fmt = f" FORMAT '{c.format}'" if c.format else ""
        return self._parse_call(f"{fn}({value} AS {c.to.native_name or 'UNKNOWN'}{fmt})")

    def e_subquery(self, s: S.SubqueryExpression) -> exp.Expression:
        sub = exp.Subquery(this=self.query(s.query))
        return exp.Array(expressions=[sub.this]) if s.as_array else sub

    def e_row(self, r: S.RowConstructor) -> exp.Expression:
        return exp.Tuple(expressions=[self.expr(i) for i in r.items])

    def e_array(self, a: S.ArrayConstructor) -> exp.Expression:
        return exp.Array(expressions=[self.expr(i) for i in a.items])

    def e_struct(self, s: S.StructConstructor) -> exp.Expression:
        fields = [exp.PropertyEQ(this=self.ident(f.name), expression=self.expr(f.value))
                  if isinstance(f, S.NamedArgument) else self.expr(f) for f in s.fields]
        return exp.Struct(expressions=fields)

    def e_map(self, m: S.MapConstructor) -> exp.Expression:
        return exp.Map(keys=exp.Array(expressions=[self.expr(k) for k in m.keys]),
                       values=exp.Array(expressions=[self.expr(v) for v in m.values]))

    def e_path(self, p: S.PathAccess) -> exp.Expression:
        node = self.expr(p.base)
        for st in p.steps:
            if st.field is not None:
                node = exp.Dot(this=node, expression=self.ident(st.field))
            else:
                node = exp.Bracket(this=node, expressions=[self.expr(st.index)])
        return node

    def e_lambda(self, l: S.Lambda) -> exp.Expression:
        return exp.Lambda(this=self.expr(l.body), expressions=[self.ident(p) for p in l.params])

    def e_opaque(self, o: S.OpaqueExpression) -> exp.Expression:
        return self._parse(o.text)


class _JoinChain(exp.Expression):
    """Internal marker: a join whose left side must be attached by the caller."""

    arg_types = {"this": True, "expression": True}

    def __init__(self, left: exp.Expression | None = None, join: exp.Join | None = None, **args: Any):
        if left is not None:
            args.update(this=left, expression=join)
        super().__init__(**args)


def _attach_joins(node: exp.Expression) -> exp.Expression:
    """Turn _JoinChain markers into sqlglot's from_/joins layout: a left-deep
    chain hangs off its owner; a join nested on the right is a parenthesized
    table with its own joins."""

    def flatten(item: exp.Expression) -> tuple[exp.Expression, list[exp.Join]]:
        if isinstance(item, _JoinChain):
            base, joins = flatten(item.this)
            join = item.expression
            right = join.this
            if isinstance(right, _JoinChain):
                rbase, rjoins = flatten(right)
                rbase = rbase.copy()
                rbase.set("joins", rjoins)
                join.set("this", exp.Subquery(this=rbase))
            return base, joins + [join]
        return item, []

    def fix_select(sel: exp.Expression) -> None:
        frm = sel.args.get("from_")
        joins_after = list(sel.args.get("joins") or [])
        if frm is not None and isinstance(frm.this, _JoinChain):
            base, joins = flatten(frm.this)
            frm.set("this", base)
            sel.set("joins", joins + joins_after)
            joins_after = []
        new_joins = []
        for j in sel.args.get("joins") or []:
            if isinstance(j.this, _JoinChain):  # a comma sibling that is itself a join tree
                base, joins = flatten(j.this)
                new_joins.append(exp.Join(this=base))
                new_joins.extend(joins)
            else:
                new_joins.append(j)
        if new_joins:
            sel.set("joins", new_joins)

    for n in list(node.walk()):
        if isinstance(n, (exp.Select, exp.Update)):
            fix_select(n)
    for n in list(node.walk()):
        if isinstance(n, _JoinChain):  # remaining (e.g. inside DELETE USING): parenthesize
            base, joins = flatten(n)
            base = base.copy()
            base.set("joins", joins)
            n.replace(exp.Subquery(this=base))
    return node


def render(statement: Any, dialect: str | None) -> exp.Expression:
    return _attach_joins(CamRenderer(dialect).statement(statement))


def render_expression(expression: Any, dialect: str | None) -> exp.Expression:
    return _attach_joins(CamRenderer(dialect).expr(expression))


# ---------------------------------------------------------------------------
# Normalization and structural comparison

_IGNORED_ARGS = {"comments", "_type", "big_int", "null_on_empty", "null_separator_is_empty", "only_json_types",
                 "is_global", "value_constructor", "struct_name_inheritance", "safe", "typed", "nested"}


def normalize(node: exp.Expression) -> exp.Expression:
    node = node.copy()
    for n in list(node.walk()):
        if isinstance(n, exp.Paren) and n.parent is not None:
            n.replace(n.this)
    if isinstance(node, exp.Paren):
        node = node.this
    for n in reversed(list(node.walk())):
        if n.args.get("negate") and n.parent is not None:
            inner = n.copy()
            inner.set("negate", None)
            n.replace(exp.Not(this=inner))
    for n in list(node.walk()):
        if isinstance(n, exp.Connector) and type(n.parent) is not type(n):
            # a AND (b AND c) and (a AND b) AND c are one conjunction: rebuild left-deep
            ops = list(n.flatten())
            if len(ops) > 2:
                chain = ops[0].copy()
                for o in ops[1:]:
                    chain = type(n)(this=chain, expression=o.copy())
                if n.parent is None:
                    node = chain
                else:
                    n.replace(chain)
    for n in list(node.walk()):
        n.comments = None
        if isinstance(n, exp.Identifier):
            n.set("quoted", False)
        if isinstance(n, exp.JSONPath):
            parts = [p for p in n.expressions if not isinstance(p, exp.JSONPathRoot)]
            if len(parts) == 1 and isinstance(parts[0], exp.JSONPathKey):
                n.replace(exp.Literal.string(str(parts[0].this)))
        if isinstance(n, exp.Join) and (n.args.get("kind") or "").upper() in ("INNER", "OUTER"):
            n.set("kind", None)
        if (isinstance(n, exp.Subquery) and isinstance(n.parent, (exp.Subquery, exp.SetOperation))
                and n.arg_key in ("this", "expression") and set(k for k, v in n.args.items() if v) == {"this"}):
            n.replace(n.this)
    return node


def diff(a: Any, b: Any, path: str = "", out: list[str] | None = None, limit: int = 3) -> list[str]:
    """Structural differences between two sqlglot trees, as 'path: what' strings."""
    out = [] if out is None else out
    if len(out) >= limit:
        return out
    if isinstance(a, exp.Expression) and isinstance(b, exp.Expression):
        if type(a) is not type(b):
            out.append(f"{path}: {type(a).__name__} != {type(b).__name__}")
            return out
        here = f"{path}/{type(a).__name__}"
        keys = (set(a.args) | set(b.args)) - _IGNORED_ARGS
        for k in sorted(keys):
            av, bv = a.args.get(k), b.args.get(k)
            if _empty(av) and _empty(bv):
                continue
            diff(av, bv, f"{here}.{k}", out, limit)
        return out
    if isinstance(a, list) and isinstance(b, list):
        if len(a) != len(b):
            out.append(f"{path}: {len(a)} items != {len(b)}")
            return out
        for i, (x, y) in enumerate(zip(a, b)):
            diff(x, y, f"{path}[{i}]", out, limit)
        return out
    if _norm_scalar(a) != _norm_scalar(b):
        out.append(f"{path}: {_short(a)} != {_short(b)}")
    return out


def _empty(v: Any) -> bool:
    return v is None or v is False or v == [] or v == ""


def _norm_scalar(v: Any) -> Any:
    if isinstance(v, exp.Expression):
        return type(v).__name__ + ":" + v.sql()
    if isinstance(v, str):
        return v.upper()
    return v


def _short(v: Any) -> str:
    if isinstance(v, exp.Expression):
        return f"{type(v).__name__}({v.sql()[:40]})"
    return repr(v)[:40]


def compare(original: exp.Expression, rendered: exp.Expression) -> list[str]:
    return diff(normalize(original), normalize(rendered))
