"""Search verified queries first; fall back to the graph agent.

An agent with a question does, in order:

  1. search   candidate VQs from the governed concepts the question resolves
              to (a VQ is a graph node linked to every measure and dimension
              it uses, derived from its answer) and from its text (question,
              paraphrases)
  2. fit      the intent against each candidate: same measures, the same
              groupings, a parameter for every filter, decisions that agree
              with what the question picks, no near miss (not_for)
  3. fill     parameters from the intent; defaults are stated; a missing
              required value is asked back with the parameter's question
  4. check    lifecycle (only certified/canonical VQs are served), definitions
              (a changed definition makes the VQ stale; an edit after signing
              withdraws it)
  5. run      the plan assembled, reused VQs inlined, governed queries compiled
              by the graph agent; then every table read is secured for the
              caller at the source (secure_sql): a VQ states no security
  6. answer   rows + provenance (VQ, parameters, defaults, policies, caveats),
              or fall back to the graph agent with the reason

Intent (what an extractor pulls from the question, as in the held-out sets):
  {text, measures [paths], dims [paths], period, compare, n, as_of,
   time_grain, filters {dimension path: value or [values]},
   picks {rule: candidate}, principal}
"""
from __future__ import annotations

import datetime as dt
import re
import sqlite3
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "canonical-model"))
sys.path.insert(0, str(HERE))
from canonical_model.verified import (  # noqa: E402
    ParamType, assemble_plan_sql, definitions_hash, hide_small, pivot_rows, resolve_period, shift_period,
    verify_signature, vq_alternatives, vq_decisions, vq_dependencies)
from canonical_model.verified import _HOOK, _PLACEHOLDER  # noqa: E402
from secure_sql import Refused, SourceSecurity  # noqa: E402
from canonical_model.facade import _category  # noqa: E402

AS_OF = dt.date(2026, 6, 30)      # last complete day of data (the agent's NOW is 2026-07-01)
SERVED = ("certified", "canonical")
DIALECT = "sqlite"


def _lit(v: Any) -> str:
    if isinstance(v, bool):
        return "1" if v else "0"
    if isinstance(v, (int, float)):
        return repr(v)
    return "'" + str(v).replace("'", "''") + "'"


def _norm(t: str) -> str:
    return " ".join(re.sub(r"[^\w ]|_", " ", t.lower().replace("-", " ")).split())   # letters of any script kept


def _status(obj: Any) -> str:
    st = getattr(obj, "stewardship", None)
    return st.lifecycle.status.value if st is not None else "draft"


@dataclass
class VQOutcome:
    kind: str                         # rows | ask | refused | no_match
    vq: str | None = None
    rows: list[tuple] = field(default_factory=list)
    columns: list[str] = field(default_factory=list)
    ask: str | None = None
    notes: list[str] = field(default_factory=list)
    provenance: dict[str, Any] = field(default_factory=dict)
    sql: str | None = None
    parts: dict[str, tuple[list[str], list[tuple]]] = field(default_factory=dict)   # step -> (columns, rows)


class _Stop(Exception):
    def __init__(self, kind: str, msg: str, ask: str | None = None):
        super().__init__(msg)
        self.kind, self.msg, self.ask = kind, msg, ask


class VQRuntime:
    """Bind, secure, run and check one verified query."""

    def __init__(self, doc: Any, cat: Any, conn: sqlite3.Connection, as_of: dt.date = AS_OF,
                 vqs: dict[str, Any] | None = None, answerer: Any = None, keyring: dict[str, bytes] | None = None):
        self.doc, self.cat, self.conn, self.as_of = doc, cat, conn, as_of
        self.keyring = keyring          # key id -> Ed25519 public key; given: only VQs signed by one of them are served
        self.vqs = vqs if vqs is not None else {v.name: v for v in doc.verified_queries}
        cal = doc.projects[0].calendars[0] if doc.projects and doc.projects[0].calendars else None
        self.fiscal_start = getattr(cal, "fiscal_year_start_month", None) or 1
        days = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"]
        ws = getattr(cal, "week_start", None)
        self.week_start = days.index(getattr(ws, "value", ws)) if ws else 0
        self._answerer = answerer
        self.terms: dict[str, str] = {}
        for t in doc.glossary:
            for b in t.bindings or ():
                try:
                    self.terms.setdefault(cat.path_of(cat.resolve(b.target.ref)), t.label or t.name)
                except LookupError:
                    pass

    @property
    def answerer(self) -> Any:
        if self._answerer is None:
            self._answerer = _secured_answerer(self.cat, self.conn)
        return self._answerer

    def vq(self, ref: Any) -> Any:
        name = getattr(ref, "ref", ref).split(".")[-1]
        return self.vqs[name]

    def path(self, ref: Any) -> str:
        return self.cat.path_of(self.cat.resolve(getattr(ref, "ref", ref)))

    # -------------------------------------------------------------- access
    def _groups(self, principal: str | None) -> set[str]:
        by = {p.name: p for p in self.doc.principals}
        seen, stack = set(), [principal] if principal else []
        while stack:
            n = stack.pop()
            if n in seen or n not in by:
                continue
            seen.add(n)
            stack += [x.ref for x in by[n].member_of or ()]
        return seen

    def _attr(self, principal: str, name: str) -> list[Any]:
        p = next(x for x in self.doc.principals if x.name == principal)
        for av in p.attribute_values or ():
            if av.attribute.ref == name:
                return list(av.values)
        return []

    def policies_for(self, principal: str | None) -> dict[str, Any]:
        """The enabled policies that apply to the caller, by name."""
        g, out = self._groups(principal), {}
        for pol in self.doc.access_policies:
            if not pol.enabled:
                continue
            exc = {x.ref for x in pol.except_principals or ()}
            inc = {x.ref for x in pol.principals or ()}
            if g & exc or (inc and not g & inc):
                continue
            out[pol.name] = pol
        return out

    def masked_columns(self, pol: Any) -> list[tuple[str, str]]:
        """(table, column) pairs a mask policy covers."""
        out = []
        for t in pol.rule.targets:
            p = self.path(t)
            obj = self.cat.resolve(p)
            if type(obj).__name__ == "Column":
                out.append((p.rsplit(".", 2)[1], obj.name))
            else:
                out.append((self.table_of(p.rsplit(".", 1)[0]), obj.expression.column))
        return sorted(set(out))

    def table_of(self, model_path: str) -> str:
        m = self.cat.resolve(model_path)
        return self.cat.path_of(self.cat.resolve(m.source.relation)).split(".")[-1]

    def governed_tables(self, pol: Any) -> set[str]:
        """Tables a row filter governs: its model's table and the tables of
        every model whose rows belong to it (many-to-one hops toward it)."""
        rels = self.doc.projects[0].relationships
        models = {self.path(a) for a in pol.applies_to}
        grew = True
        while grew:
            grew = False
            for r in rels:
                a, b, c = self.path(r.from_model), self.path(r.to_model), r.cardinality.value
                child = a if c == "many_to_one" and b in models else b if c == "one_to_many" and a in models else None
                if child and child not in models:
                    models.add(child)
                    grew = True
        return {self.table_of(m) for m in models}

    def _hook_sql(self, kind: str, pol: Any, col: str, principal: str | None) -> str:
        rule = pol.rule
        if kind == "rls":
            vals = []
            for it in rule.predicate.items:
                if it.kind == "parameter":
                    vals += self._attr(principal, getattr(it.binds, "ref", it.binds))
                else:
                    vals.append(it.value)
            return f"{col} IN ({', '.join(_lit(v) for v in vals)})" if vals else "1=0"
        target_col = self.masked_columns(pol)[0][1]
        return re.sub(rf"\b{re.escape(target_col)}\b", col, rule.strategy.expression.text)

    # -------------------------------------------------------------- params
    def _member(self, ref: Any) -> tuple[str, str]:
        p = self.path(ref)
        return self.table_of(p.rsplit(".", 1)[0]), self.cat.resolve(p).expression.column

    def bind(self, vq: Any, given: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any], list[str]]:
        """(values by parameter, SQL parameter values, notes). Raises _Stop
        with kind ask (a required value is missing), refused (a period in the
        future) or no_match (a value the parameter cannot take)."""
        vals, sqlp, notes = {}, {}, []
        for p in vq.parameters:
            v = given.get(p.name)
            if v is None:
                if p.required:
                    raise _Stop("ask", f"{p.name} is required", p.ask)
                v = p.default
                notes.append(f"{p.name} not given: default {v!r}")
            if isinstance(v, list):
                v = tuple(v)
            if p.type == ParamType.period and v is not None:
                try:
                    resolve_period(str(v), self.as_of, self.fiscal_start, self.week_start)
                except (ValueError, KeyError) as e:     # unreadable: ask; readable but not taken: no_match
                    raise _Stop("ask", f"{p.name} {v!r} is not a period I can read: {e}",
                                p.ask or f"Which {p.label or p.name} do you mean (for example 2026-05, 2026-Q1, FY2025)?")
            bad = p.check_value(v)
            if bad:
                raise _Stop("no_match", "; ".join(bad))
            vals[p.name] = v
            if p.type == ParamType.period:
                try:
                    a, b = resolve_period(str(v), self.as_of, self.fiscal_start, self.week_start)
                except (ValueError, KeyError) as e:
                    raise _Stop("ask", f"{p.name} {v!r} is not a period I can read: {e}",
                                p.ask or f"Which {p.label or p.name} do you mean (for example 2026-05, 2026-Q1, FY2025)?")
                if a > self.as_of:
                    raise _Stop("refused", f"{p.name} {v} starts after the last complete day {self.as_of}")
                if b > self.as_of:
                    if vq.small_counts is not None:     # a period still growing: two days' answers could be subtracted
                        raise _Stop("refused", f"{p.name} {v} is not over, and this VQ hides small groups: "
                                               "it answers finished periods only")
                    notes.append(f"{p.name} {v} is not over: counted to {self.as_of}")
                    b = self.as_of
                sqlp.update({f"{p.name}_start": a.isoformat(), f"{p.name}_end": b.isoformat(),
                             f"{p.name}_end_excl": (b + dt.timedelta(days=1)).isoformat()})
                notes.append(f"{p.name} {v} = {a}..{b}")
                if p.comparison:
                    ca, cb = shift_period((a, b), p.comparison)
                    sqlp.update({f"{p.name}_cmp_start": ca.isoformat(), f"{p.name}_cmp_end": cb.isoformat()})
                    notes.append(f"compared with {p.comparison.replace('_', ' ')} {ca}..{cb}")
            elif p.type == ParamType.date:
                d = self.as_of if v == "today" else self.as_of - dt.timedelta(days=1) if v == "yesterday" \
                    else dt.date.fromisoformat(str(v))
                if d > self.as_of:
                    raise _Stop("refused", f"{p.name} {d} is after the last complete day {self.as_of}")
                sqlp[p.name] = d.isoformat()
            elif p.type == ParamType.grouping:
                notes.append(f"grouped by {v}")
            elif p.type == ParamType.member:
                if v != "all":
                    tbl, col = self._member(p.binds)
                    for x in v if isinstance(v, tuple) else (v,):
                        if not self.conn.execute(f"SELECT 1 FROM {tbl} WHERE {col} = ? LIMIT 1", (x,)).fetchone():
                            raise _Stop("no_match", f"{x!r} is not a value of {p.binds.ref}")
                    if not isinstance(v, tuple):
                        sqlp[p.name] = v
            else:
                sqlp[p.name] = v
        return vals, sqlp, notes

    def _filter_sql(self, p: Any, v: Any, col: str) -> str:
        if v == "all":
            return "1=1"
        if isinstance(v, tuple):
            return f"{col} {'NOT IN' if p.operator == 'not_eq' else 'IN'} ({', '.join(_lit(x) for x in v)})"
        op = {"eq": "=", "not_eq": "<>", "gte": ">=", "lte": "<="}[p.operator]
        return f"{col} {op} {_lit(v)}"

    def fill_filters(self, sql: str, vq: Any, vals: dict[str, Any]) -> str:
        params = {p.name: p for p in vq.parameters}
        return _HOOK.sub(lambda m: self._filter_sql(params[m.group(2)], vals[m.group(2)], m.group(3).strip()), sql)

    # -------------------------------------------------------------- compile
    def compile(self, vq: Any, given: dict[str, Any], principal: str | None, prefix: str = "",
                seen: tuple[str, ...] = (), until: str | None = None) -> tuple[str, dict[str, Any], list[str], dict[str, Any]]:
        """(SQL with filters filled, SQL parameters, notes, values) for a SQL or
        plan VQ, not yet secured. Reused VQs are inlined as CTE bodies with
        their parameter names prefixed by the step name. ``until``: the plan
        up to that step, which is then returned (a part of the answer)."""
        if vq.name in seen:
            raise _Stop("no_match", f"{vq.name} reuses itself through {' -> '.join(seen)}")
        vals, sqlp, notes = self.bind(vq, given)
        if vq.mode == "sql":
            text = next((e.text for e in vq.sql if e.dialect in (DIALECT, None)), None)
            if text is None:
                raise _Stop("no_match", f"{vq.name} has no SQL for {DIALECT}")
        elif vq.mode == "steps":
            compiled = {}
            steps = vq.steps if until is None else vq.steps[:[x.name for x in vq.steps].index(until) + 1]
            for s in steps:
                if s.reuse is not None:
                    inner = self.vq(s.reuse)
                    if inner.small_counts is not None:
                        raise _Stop("refused", f"step {s.name}: {inner.name} hides small groups; its rows are not "
                                               "reused, as the step would see them all")
                    names = {p.name for p in inner.parameters}
                    for b in s.bindings:
                        if b.parameter not in names or (b.value is None and b.from_parameter not in vals):
                            raise _Stop("no_match", f"step {s.name}: binding {b.parameter} names no parameter")
                    ig = {b.parameter: (b.value if b.value is not None else vals[b.from_parameter]) for b in s.bindings}
                    if inner.mode == "semantic":        # a governed VQ: compiled by the graph agent, values inline
                        if inner.semantic_query.order_by or inner.semantic_query.limit is not None or \
                                any(p.type == ParamType.limit for p in inner.parameters):
                            raise _Stop("no_match", f"step {s.name}: {inner.name} orders or limits, which a step cannot keep")
                        ivals, isqlp, inotes = self.bind(inner, ig)
                        compiled[s.name] = self._semantic_sql(inner, inner.semantic_query, ivals, isqlp)
                    else:
                        t, ip, inotes, _ = self.compile(inner, ig, principal, prefix=f"{prefix}{s.name}__",
                                                        seen=seen + (vq.name,))
                        compiled[s.name] = t
                        sqlp.update(ip)
                    notes += [f"step {s.name} reuses {inner.name}: {n}" for n in inotes]
                elif s.semantic_query is not None:
                    compiled[s.name] = self._semantic_sql(vq, s.semantic_query, vals, sqlp)
            text = assemble_plan_sql(steps, DIALECT if any(e.dialect == DIALECT for s in steps for e in s.sql)
                                     else None, compiled)
        else:
            raise _Stop("no_match", "a governed query is compiled by the graph agent")
        text = self.fill_filters(text, vq, vals)
        if prefix:
            names = {n for p in vq.parameters for n in p.sql_names} | {f"{p.name}_end_excl" for p in vq.parameters}
            text = _PLACEHOLDER.sub(lambda m: f":{prefix}{m.group(1)}" if m.group(1) in names else m.group(0), text)
            sqlp = {(f"{prefix}{k}" if k in names else k): v for k, v in sqlp.items()}
        return text, sqlp, notes, vals

    def _time_dims(self, sq: Any) -> set[str]:
        """The time dimensions the query's measures count time by."""
        out = set()
        for m in sq.measures:
            for base in self.cat._base_measures(self.cat.resolve(self.path(m.target))):
                t = self.cat._metric_time_of(base)
                if t:
                    out.add(t)
        return out

    def _spec(self, vq: Any, sq: Any, vals: dict[str, Any], sqlp: dict[str, Any]) -> dict[str, Any]:
        """A governed query as a graph-agent spec. Every filter is translated
        or the VQ does not run (no_match): nothing is silently dropped. The
        spec has no principal: security is applied at the source."""
        if sq.view is not None or sq.timezone:
            raise _Stop("no_match", "the graph agent takes no semantic view or time zone")
        concepts = []
        for m in sq.measures:
            label = self.terms.get(self.path(m.target))
            if label is None:
                raise _Stop("no_match", f"{m.target.ref} has no glossary term the graph agent can resolve")
            concepts.append(label)
        group_by, grain = [], None
        for g in sq.group_by:
            if g.kind == "metric_time" or getattr(g, "grain", None) is not None:
                if g.kind != "metric_time" and self.path(g.target) not in self._time_dims(sq):
                    raise _Stop("no_match", f"the graph agent takes a grain on the measure time only, not {self.path(g.target)}")
                if grain is not None:
                    raise _Stop("no_match", "the graph agent takes one time grain")
                gr = g.grain
                grain = gr.custom.ref if getattr(gr, "custom", None) is not None else getattr(gr.unit, "value", gr.unit)
                continue
            group_by.append((self.path(g.target), tuple(self.path(v) for v in g.via)))
        gp = vq.grouping
        if gp is not None:                      # always bound: a grouping has a default or is required
            how, what = gp.choice(vals[gp.name])
            if how == "grain":
                if grain is not None:
                    raise _Stop("no_match", "the query already groups by time")
                grain = what
            else:
                group_by.append((self.path(next(r for r in gp.choices if r.ref == what)), ()))
        spec: dict[str, Any] = {"id": f"vq:{vq.name}", "concepts": concepts, "group_by": group_by, "principal": None}
        if grain:
            spec["time_grain"] = grain
        times = self._time_dims(sq)

        def value(x: Any) -> Any:
            if getattr(x, "kind", None) == "parameter":
                if x.name in sqlp:
                    return sqlp[x.name]
                if x.name in vals:
                    return vals[x.name]
                raise _Stop("no_match", f"filter names :{x.name}, which is no parameter")
            if hasattr(x, "value") and not hasattr(x, "kind") or getattr(x, "kind", None) == "literal":
                return x.value
            raise _Stop("no_match", f"the graph agent cannot take a {getattr(x, 'kind', x)} in a filter")

        def time_dim(x: Any) -> str:
            d = self.path(x.target)
            if d not in times:
                raise _Stop("no_match", f"filters time on {d}; the measures count time by {sorted(times)}")
            return d
        for f in sq.filters:
            pr = f.predicate
            if getattr(f, "via", None) or getattr(getattr(pr, "left", None), "via", None) or getattr(getattr(pr, "value", None), "via", None):
                raise _Stop("no_match", "the graph agent cannot filter through a role (via)")
            op = getattr(getattr(pr, "op", None), "value", getattr(pr, "op", None))
            if pr.kind == "between" and getattr(pr.value, "kind", None) == "semantic_ref":
                time_dim(pr.value)
                if "window" in spec:
                    raise _Stop("no_match", "the graph agent takes one time window")
                spec["window"] = (value(pr.low), value(pr.high))
            elif pr.kind == "comparison" and op == "lte" and getattr(pr.left, "kind", None) == "semantic_ref":
                time_dim(pr.left)
                spec["as_of"] = value(pr.right)
            elif pr.kind == "comparison" and op == "eq" and getattr(pr.left, "kind", None) == "semantic_ref":
                v = value(pr.right)
                if not (v == "all" and getattr(pr.right, "kind", None) == "parameter"):   # a parameter left at 'all' filters nothing
                    if isinstance(v, (tuple, list)):
                        raise _Stop("no_match", "the graph agent filters a member on one value only")
                    spec.setdefault("dim_filters", []).append((self.path(pr.left.target), v))
            else:
                raise _Stop("no_match", f"the graph agent cannot apply a {pr.kind} filter")
        for rule, cand, _src in vq_decisions(vq, self.cat):
            r = self.cat.resolve(rule)
            if getattr(r.on_ambiguity, "value", r.on_ambiguity) == "ask_user":
                spec["rule"] = (r.name, cand)
        if sq.bridge_mode != "allocate":
            spec["bridge_mode"] = sq.bridge_mode
        return spec

    def _semantic_sql(self, vq: Any, sq: Any, vals: dict, sqlp: dict) -> str:
        """A governed step's SQL, not yet secured (the whole plan is secured)."""
        ans = self.answerer
        ans.sec = None
        o = ans.answer(self.conn, dict(self._spec(vq, sq, vals, sqlp), no_rollup=True))
        if o.kind != "rows" or not o.sql or ";" in o.sql:
            raise _Stop("refused", f"governed step: {o.kind} {o.notes}")
        from canonical_model.verified import governed_names
        if len(sq.measures) != 1:
            raise _Stop("no_match", "a governed step with several measures cannot be renamed safely here")
        gp = vq.grouping
        names = governed_names(sq, gp)
        by_grain = gp is not None and gp.choice(vals[gp.name])[0] == "grain"
        # the compiler returns dimensions (g0..), then the time column (t), then the measure (v)
        aliases = [("t" if (n == "period" or (by_grain and n == gp.name)) else None) for n in names[:-1]]
        k = iter(range(len(names)))
        aliases = [a or f"g{next(k)}" for a in aliases] + ["v"]
        return f"SELECT {', '.join(f'{a} AS {n}' for a, n in zip(aliases, names))} FROM ({o.sql})"

    # -------------------------------------------------------------- checks
    def dependencies(self, vq: Any) -> dict[str, str]:
        """See canonical_model.verified.vq_dependencies."""
        return vq_dependencies(vq, self.cat, self.vqs)

    def definitions_hash(self, vq: Any) -> str:
        return definitions_hash(self.dependencies(vq))

    def servable(self, vq: Any, seen: tuple[str, ...] = ()) -> list[str]:
        if vq.name in seen:
            return [f"{vq.name} reuses itself"]
        out = []
        if not vq.structured:
            out.append(f"{vq.name} has no parameters or result (an unstructured v4 entry)")
        if vq.verification is not None and vq.signed_content_current is False:
            out.append(f"{vq.name} was edited after it was signed")
        st = _status(vq)
        if st not in SERVED:
            rb = vq.stewardship.lifecycle.deprecation.replaced_by.ref if st == "deprecated" and \
                vq.stewardship.lifecycle.deprecation and vq.stewardship.lifecycle.deprecation.replaced_by else None
            out.append(f"{vq.name} is {st}" + (f": use {rb}" if rb else ""))
        if self.keyring is not None:
            bad = verify_signature(vq.verification, self.keyring, st) if vq.verification is not None else "it is not signed"
            if bad:
                out.append(f"{vq.name}: {bad}")
        if vq.verification is not None and vq.verification.definitions_hash and \
                vq.verification.definitions_hash != self.definitions_hash(vq):
            changed = "a definition it relies on changed since it was signed"
            out.append(f"{vq.name} is stale: {changed}")
        for s in vq.steps:
            if s.reuse is not None:
                try:
                    inner = self.vq(s.reuse)
                except KeyError:
                    out.append(f"step {s.name}: reuses an unknown VQ")
                    continue
                out += [f"step {s.name}: {m}" for m in self.servable(inner, seen + (vq.name,))]
        return out

    # -------------------------------------------------------------- run
    def run(self, vq: Any, given: dict[str, Any] | None = None, principal: str | None = None, *,
            check_servable: bool = True) -> VQOutcome:
        given = given or {}
        if check_servable:
            why = self.servable(vq)
            if why:
                return VQOutcome("refused", vq.name, notes=["not served: " + "; ".join(why)])
        sec = SourceSecurity(self, principal, self.conn)
        parts: dict[str, tuple[list[str], list[tuple]]] = {}
        try:
            if vq.mode == "semantic":
                vals, sqlp, notes = self.bind(vq, given)
                ans = self.answerer
                ans.sec = sec
                spec = self._spec(vq, vq.semantic_query, vals, sqlp)
                if sec.where:
                    spec["no_rollup"] = True        # a row filter is applied to base tables
                o = ans.answer(self.conn, spec)
                ans.sec = None
                if o.kind != "rows":
                    kind = "ask" if o.kind == "clarify" else "refused"
                    return VQOutcome(kind, vq.name, ask=str(o.clarify) if o.clarify else None, notes=list(o.notes or []))
                cols = vq.output_names()
                rows, text = self._order_limit(vq, list(o.rows), vals, cols), o.sql
            else:
                text, sqlp, notes, vals = self.compile(vq, given, principal)
                text = sec.secure(text, DIALECT)
                cur = self.conn.execute(text, sqlp)
                cols, rows = [d[0] for d in cur.description], cur.fetchall()
                for s in vq.steps:
                    if s.part:
                        ptext, psqlp, _n, _v = self.compile(vq, given, principal, until=s.name)
                        pcur = self.conn.execute(sec.secure(ptext, DIALECT), psqlp)
                        pcols = [d[0] for d in pcur.description]
                        if s.result and [c.lower() for c in pcols] != [c.name.lower() for c in s.result]:
                            raise _Stop("refused", f"part {s.name} returns {pcols}, the VQ says {[c.name for c in s.result]}")
                        parts[s.name] = (pcols, pcur.fetchall())
        except _Stop as s:
            return VQOutcome(s.kind, vq.name, ask=s.ask, notes=[s.msg])
        except Refused as e:
            return VQOutcome("refused", vq.name, notes=[f"ACCESS: {e}"])
        except sqlite3.Error as e:
            return VQOutcome("refused", vq.name, notes=[f"SQL failed: {e}"])
        except Exception as e:                      # anything unforeseen fails closed
            return VQOutcome("refused", vq.name, notes=[f"failed: {type(e).__name__}: {e}"])
        finally:
            if self._answerer is not None:
                self._answerer.sec = None
        n = vq.width()
        if n is not None and len(cols) != n:
            return VQOutcome("refused", vq.name, notes=[f"{len(cols)} columns, the VQ has {n}"], sql=text)
        named = [r.name.lower() for r in vq.result]
        if named and vq.mode != "semantic" and [c.lower() for c in cols] != named:
            return VQOutcome("refused", vq.name, notes=[f"returns {cols}, the VQ says {[r.name for r in vq.result]}"], sql=text)
        if vq.small_counts is not None:
            hidden = 0
            for name, (pc, pr) in list(parts.items()):
                if vq.small_counts.column.lower() not in [c.lower() for c in pc]:
                    return VQOutcome("refused", vq.name, notes=[f"part {name} has no {vq.small_counts.column} column"])
                pr, h = hide_small(list(pr), pc, vq.small_counts, self._labels(pc, next(x for x in vq.steps if x.name == name).result))
                parts[name], hidden = (pc, pr), hidden + h
            rows, h = hide_small(list(rows), cols, vq.small_counts, self._labels(cols, vq.result))
            if hidden + h:
                notes.append(f"{hidden + h} rows hidden: fewer than {vq.small_counts.minimum} {vq.small_counts.column}")
        if vq.pivot is not None:
            try:
                cols, rows = pivot_rows(list(rows), list(cols), vq.pivot)
            except ValueError as e:
                return VQOutcome("refused", vq.name, notes=[str(e)], sql=text)
        prov = {"source": "verified_query", "vq": vq.name, "status": _status(vq),
                "parameters": {p.name: vals[p.name] for p in vq.parameters}, "policies_applied": sorted(sec.applied),
                "caveats": list(vq.caveats),
                "verified_by": getattr(vq.verification.verified_by.principal, "ref", None) if vq.verification else None,
                "verified_at": vq.verification.verified_at.isoformat() if vq.verification else None}
        return VQOutcome("rows", vq.name, rows=rows, columns=cols, notes=notes + list(vq.caveats), provenance=prov, sql=text,
                         parts=parts)

    def _labels(self, cols: list[str], result: Any) -> tuple[str, ...]:
        """The columns that group rows: the dimensions among them (from the
        stated result, or the catalog when a column names a governed object).
        A column the runtime cannot place counts as a label (hiding more)."""
        stated = {c.name.lower(): c for c in result}
        out = []
        for c in cols:
            rc = stated.get(c.lower())
            if rc is not None and rc.ref is None:
                measure = bool(rc.is_measure)
            elif rc is not None:
                measure = "measure" in _category(self.cat.resolve(self.path(rc.ref)))
            else:
                measure = False
            if not measure:
                out.append(c)
        return tuple(out)

    def _order_limit(self, vq: Any, rows: list[tuple], vals: dict[str, Any], cols: list[str]) -> list[tuple]:
        sq = vq.semantic_query
        heads = [n.lower() for n in cols]                       # output names, the grouping column included
        for k in reversed(sq.order_by):
            t = getattr(k.target, "target", k.target)           # a SemanticRef: the governed object it names
            name = "period" if getattr(k.target, "kind", None) == "metric_time" else t.ref.rsplit(".", 1)[-1]
            if name.lower() not in heads:
                raise _Stop("no_match", f"orders by {name}, which is not a result column")
            i = heads.index(name.lower())
            rows.sort(key=lambda r: (r[i] is None, r[i]), reverse=k.direction.value == "desc")
        lim = next((p for p in vq.parameters if p.type == ParamType.limit), None)
        n = int(vals[lim.name]) if lim else sq.limit
        if n is None or len(rows) <= n:
            return rows
        if lim is not None and lim.ties == "included" and sq.order_by:
            key = self.path(sq.order_by[0].target)
            i = heads.index(key)
            cut = rows[n - 1][i]
            return [r for j, r in enumerate(rows) if j < n or r[i] == cut]
        return rows[:n]


def _secured_answerer(cat: Any, conn: sqlite3.Connection) -> Any:
    """The graph agent, with every SQL it runs secured at the source (when
    ``sec`` is set) and rollups skipped on request."""
    from graph_agent import GraphAnswerer

    class SecuredAnswerer(GraphAnswerer):
        sec: Any = None

        def run(self, conn, sql):
            if self.sec is not None:
                sql = self.sec.secure(sql, DIALECT)
            return super().run(conn, sql)
    return SecuredAnswerer(cat, conn)


# ---------------------------------------------------------------------------
# The agent loop


class VQAgent:
    """Search VQs first; answer from the best one that fits; otherwise say why
    and hand the intent to the fallback (the graph agent)."""

    def __init__(self, doc: Any, cat: Any, conn: sqlite3.Connection, graph: Any = None, fallback: Any = None,
                 runtime: VQRuntime | None = None):
        self.doc, self.cat, self.conn = doc, cat, conn
        self.rt = runtime or VQRuntime(doc, cat, conn)
        self.graph = graph
        self.fallback = fallback

    # -- what a VQ is about, derived
    def about(self, vq: Any) -> tuple[set[str], set[str]]:
        c = vq.concepts()
        meas = {self.rt.path(r) for r in c["measures"]}
        dims = {self.rt.path(r) for r in c["dimensions"]}
        for r in c["columns"]:
            p = self.rt.path(r)
            cat = _category(self.cat.resolve(p))
            (meas if "measure" in cat else dims).add(p)
        return meas, dims

    def search(self, intent: dict[str, Any], limit: int = 5) -> list[Any]:
        """Candidates, best first: concept overlap (via graph links when a
        graph is given), then word overlap with the question and paraphrases."""
        want = set(intent.get("measures", ())) | set(intent.get("dims", ()))
        words = set(_norm(intent.get("text", "")).split())
        scored = []
        for vq in self.rt.vqs.values():
            if _status(vq) not in SERVED:
                continue
            m, d = self.about(vq)
            concept = len(want & (m | d)) / max(1, len(want | m | d))
            texts = [vq.question, *vq.paraphrases]
            text = max(len(words & set(_norm(t).split())) / max(1, len(set(_norm(t).split()))) for t in texts)
            if concept or text >= 0.5:
                scored.append((concept, text, vq.name, vq))
        scored.sort(key=lambda x: (-x[0], -x[1], x[2]))
        return [x[3] for x in scored[:limit]]

    def near_miss(self, vq: Any, intent: dict[str, Any]) -> Any | None:
        text = _norm(intent.get("text", ""))
        concepts = set(intent.get("measures", ())) | set(intent.get("dims", ())) | set(intent.get("filters", {}))
        for n in vq.not_for:
            if n.when:
                if {self.rt.path(r) for r in n.when} & concepts:
                    return n
            elif f" {_norm(n.phrase)} " in f" {text} ":       # whole words: "on time" is not in "on timeline"
                return n
        return None

    def fit(self, vq: Any, intent: dict[str, Any]) -> list[str]:
        """Why the VQ does not fit (empty when it fits)."""
        out = []
        m, d = self.about(vq)
        if set(intent.get("measures", ())) != m:
            out.append(f"answers {sorted(m)}, asked {sorted(intent.get('measures', ()))}")
        asked = set(intent.get("dims", ()))
        listing = not m and asked and asked <= d        # a list: asking for fewer of its columns still fits
        gp = vq.grouping
        offered = {self.rt.path(r) for r in gp.choices} if gp is not None else set()
        extra = asked - d
        picked = len(extra) == 1 and extra <= offered and d <= asked
        if asked != d and not listing and not picked:
            out.append(f"groups by {sorted(d)}" + (f" and one of {sorted(offered)}" if offered else "")
                       + f", asked {sorted(intent.get('dims', ()))}")
        tg = intent.get("time_grain")
        own = self._time_grains(vq)
        if tg and tg not in own and (picked or gp is None or tg not in gp.grains):
            out.append(f"asks for a row per {tg}; this VQ groups by " +
                       (", ".join(sorted(own)) if own else "no time") +
                       (" (its grouping takes one choice)" if picked and gp is not None and tg in gp.grains else ""))
        binds = {self.rt.path(p.binds): p for p in vq.parameters if p.type == ParamType.member}
        for dim in intent.get("filters", {}):
            if dim not in binds:
                out.append(f"no parameter filters {dim}")
        types = {p.type for p in vq.parameters}
        if intent.get("n") is not None and ParamType.limit not in types:
            out.append("asks for top N; this VQ has no limit")
        if intent.get("compare") and not any(p.comparison == intent["compare"] for p in vq.parameters):
            out.append(f"asks for a comparison ({intent['compare']}) this VQ does not make")
        made = sorted({p.comparison for p in vq.parameters if p.comparison and p.comparison != "eq"})
        if made and intent.get("compare") not in made:
            out.append(f"compares ({', '.join(made)}); the question asks for no comparison")
        if intent.get("period") and ParamType.period not in types:
            out.append("asks for a period; this VQ has none")
        if intent.get("as_of") and ParamType.date not in types:
            out.append("asks for an as-of date; this VQ has none")
        picks = intent.get("picks", {})
        text = _norm(intent.get("text", ""))
        # its signed wordings (question and paraphrases, both in the content hash): the signer read each one
        # whole, so asking one of them word for word needs no question. A phrase is read in its sentence,
        # so a rewording that only shares the ambiguous phrase still asks.
        signed = text in {_norm(t) for t in (vq.question, *vq.paraphrases)}
        # a phrase inside a longer phrase another rule owns belongs to that rule ("our customers")
        hits = [(r.name, _norm(ph)) for r in getattr(self.doc, "disambiguation_rules", ()) for ph in r.phrases
                if _norm(ph) and f" {_norm(ph)} " in f" {text} "]
        owned = {(r, ph) for r, ph in hits if not any(o != r and ph != p2 and ph in p2 for o, p2 in hits)}
        for rname, cand, _src in vq_decisions(vq, self.cat):
            rule = self.cat.resolve(rname)
            if rule.name in picks and picks[rule.name] != cand:
                out.append(f"the question means {rule.name}={picks[rule.name]}; this VQ answers {cand}")
            elif rule.name not in picks and getattr(rule.on_ambiguity, "value", rule.on_ambiguity) == "ask_user" \
                    and not signed and any((rule.name, _norm(ph)) in owned for ph in rule.phrases):
                out.append(f"ask:{rule.name}")
        return out

    def _time_grains(self, vq: Any) -> set[str]:
        """The time grains the VQ's rows run by: its governed queries' time
        grouping, or a result column's stated grain (SQL and plans)."""
        out = {c.grain for c in vq.result if c.grain}
        for sq in [vq.semantic_query] + [s.semantic_query for s in vq.steps]:
            for g in (sq.group_by if sq is not None else ()):
                gr = getattr(g, "grain", None)
                if gr is not None:
                    out.add(gr.custom.ref if getattr(gr, "custom", None) is not None else getattr(gr.unit, "value", gr.unit))
        return out

    def params(self, vq: Any, intent: dict[str, Any]) -> dict[str, Any]:
        given = dict(intent.get("params", {}))
        for p in vq.parameters:
            if p.name in given:
                continue
            if p.type == ParamType.grouping:
                m, d = self.about(vq)
                extra = set(intent.get("dims", ())) - d
                if len(extra) == 1:
                    given[p.name] = next(iter(extra))
                elif intent.get("time_grain") in p.grains:
                    given[p.name] = intent["time_grain"]
                continue
            if p.type == ParamType.period and intent.get("period"):
                given[p.name] = intent["period"]
            elif p.type == ParamType.limit and intent.get("n") is not None:
                given[p.name] = intent["n"]
            elif p.type == ParamType.date and intent.get("as_of"):
                given[p.name] = intent["as_of"]
            elif p.type == ParamType.member and self.rt.path(p.binds) in intent.get("filters", {}):
                given[p.name] = intent["filters"][self.rt.path(p.binds)]
        return given

    def answer(self, intent: dict[str, Any]) -> VQOutcome:
        why_not = []
        for vq in self.search(intent):
            nm = self.near_miss(vq, intent)
            if nm is not None:
                if nm.instead is not None and nm.instead.ref.split(".")[-1] in self.rt.vqs:
                    alt = self.rt.vq(nm.instead)
                    if not self.fit(alt, intent) and not self.near_miss(alt, intent):
                        return self._run(alt, intent, [f"{vq.name} is not for {nm.phrase!r}: {nm.reason}; used {alt.name}"])
                if nm.do == "ask":
                    return VQOutcome("ask", vq.name, ask=nm.reason, notes=[f"near miss {nm.phrase!r}"])
                if nm.do == "refuse":
                    return VQOutcome("refused", vq.name, notes=[f"near miss {nm.phrase!r}: {nm.reason}"])
                why_not.append(f"{vq.name}: not for {nm.phrase!r} ({nm.reason})")
                continue
            bad = self.fit(vq, intent)
            asks = [b for b in bad if b.startswith("ask:")]
            if bad and len(asks) < len(bad):
                why_not.append(f"{vq.name}: " + "; ".join(b for b in bad if not b.startswith("ask:")))
                continue
            if asks:
                rule = self.cat.resolve(asks[0].split(":", 1)[1])
                opts = "; ".join(f"{c.alias}: {c.when}" for c in rule.candidates)
                return VQOutcome("ask", vq.name, ask=f"{rule.name} is ambiguous: {opts}", notes=[f"rule {rule.name} says ask"])
            o = self._run(vq, intent, [])
            if vq.small_counts is not None and o.kind != "rows":   # its figures are not looked up another way
                return VQOutcome("refused", vq.name, notes=[f"{vq.name} hides small groups and cannot take this case: "
                                                            + "; ".join(o.notes)])
            # a VQ that cannot take this case falls through; any other refusal (access, a future period) is final
            if o.kind == "no_match" or (o.kind == "refused" and any(n.startswith("not served") for n in o.notes)):
                why_not.append(f"{vq.name}: " + "; ".join(o.notes))
                continue
            return o
        return self._fallback(intent, "; ".join(why_not) or "no verified query matches")

    def _run(self, vq: Any, intent: dict[str, Any], notes: list[str]) -> VQOutcome:
        o = self.rt.run(vq, self.params(vq, intent), intent.get("principal"))
        o.notes = notes + o.notes
        return o

    def _fallback(self, intent: dict[str, Any], why: str) -> VQOutcome:
        if self.fallback is None or not intent.get("agent_spec"):
            return VQOutcome("no_match", notes=[why])
        principal = intent.get("principal")
        spec = dict(intent["agent_spec"], principal=None)
        try:
            sec = SourceSecurity(self.rt, principal, self.conn)     # the same source security as a VQ
            if sec.where:
                spec["no_rollup"] = True
            if hasattr(self.fallback, "sec"):
                self.fallback.sec = sec
            else:
                spec["principal"] = principal               # an answerer without source security uses its own access
            o = self.fallback.answer(self.conn, spec)
        except Refused as e:
            return VQOutcome("refused", None, notes=[f"no VQ: {why}", f"ACCESS: {e}"], provenance={"source": "graph_agent"})
        finally:
            if hasattr(self.fallback, "sec"):
                self.fallback.sec = None
        return VQOutcome("rows" if o.kind == "rows" else o.kind, None, rows=list(o.rows), notes=[f"no VQ: {why}"] + list(o.notes or []),
                         provenance={"source": "graph_agent"}, sql=o.sql)
