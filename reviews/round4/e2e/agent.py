"""The answering agent used by the e2e test. It reads ONLY the CAM model through
the facade (resolve_concept, check_semantic_query, choose_rollup, resolve) and
the documented knowledge/governance functions, builds SQL from the model's own
metadata, round-trips it through CAM SQL (parse_sql -> render_sql, dialect
sqlite) and runs it. Everything it has to guess is logged in ``self.guesses``."""
from __future__ import annotations

import datetime as dt
import sys
from dataclasses import dataclass, field
from typing import Any

import pathlib
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[3] / 'canonical-model'))
from canonical_model import Catalog  # noqa: E402
from canonical_model.parse_sql import parse_detailed  # noqa: E402
from canonical_model.render_sql import render  # noqa: E402
from canonical_model.semantic import BaseMeasure, DerivedMeasure, TimeDimension, Ratio, Cumulative, Formula  # noqa: E402
from canonical_model import knowledge as K  # noqa: E402


@dataclass
class Outcome:
    kind: str                      # rows | clarify | refused | error
    rows: list = field(default_factory=list)
    sql: str | None = None
    path: str = ''                 # base | rollup:<name> | fallback:<table>
    notes: list = field(default_factory=list)
    findings: list = field(default_factory=list)
    clarify: tuple = ()


def _lit(v: Any) -> str:
    if isinstance(v, bool):
        return '1' if v else '0'
    if isinstance(v, (int, float)):
        return str(v)
    return "'" + str(v).replace("'", "''") + "'"


class Agent:
    def __init__(self, cat: Catalog):
        self.cat = cat
        self.doc = cat.doc
        self.project = self.doc.projects[0]
        self.guesses: list[str] = []

    # ----------------------------------------------------------- model reads
    def obj(self, path):
        return self.cat.resolve(path)

    def model_of(self, path):
        return self.cat._model_of(path)            # no public "model of member" on the stable tier

    def table(self, model_path):
        return self.obj(model_path).source.relation.ref.split('.')[-1]

    def col(self, member_path):
        return self.obj(member_path).expression.column

    def rels(self):
        out = []
        for r in self.project.relationships:
            out.append(dict(path=f"{self.project.name}.{r.name}", frm=self.cat.path_of(self.obj(r.from_model.ref)),
                            to=self.cat.path_of(self.obj(r.to_model.ref)), card=r.cardinality.value, obj=r))
        return out

    def _keycols(self, kp):
        return self.col(kp.from_key.target.ref), self.col(kp.to_key.target.ref)

    def path_between(self, home, target, via=()):
        """List of (relationship, direction) from home to target model."""
        rels = {r['path']: r for r in self.rels()}
        if via:
            steps, cur = [], home
            for v in via:
                r = rels[self.cat.path_of(self.obj(v))]
                d = 'fwd' if r['frm'] == cur else 'back'
                cur = r['to'] if d == 'fwd' else r['frm']
                steps.append((r, d))
            return steps
        # BFS preferring default relationships
        frontier = [(home, [])]
        seen = {home}
        while frontier:
            node, path = frontier.pop(0)
            if node == target:
                return path
            cands = sorted(rels.values(), key=lambda r: not r['obj'].is_default)
            for r in cands:
                for a, b, d in ((r['frm'], r['to'], 'fwd'), (r['to'], r['frm'], 'back')):
                    if a == node and b not in seen:
                        seen.add(b)
                        frontier.append((b, path + [(r, d)]))
        raise LookupError(f'no path {home} -> {target}')

    # ------------------------------------------------------------ time grains
    def grain_expr(self, colsql, grain):
        if grain in ('day',):
            return f"date({colsql})"
        if grain == 'week':
            return f"date({colsql}, 'weekday 0', '-6 days')"
        if grain == 'month':
            return f"strftime('%Y-%m-01', {colsql})"
        if grain == 'quarter':
            return f"printf('%s-%02d-01', strftime('%Y', {colsql}), ((CAST(strftime('%m', {colsql}) AS INTEGER) - 1) / 3) * 3 + 1)"
        if grain == 'year':
            return f"strftime('%Y-01-01', {colsql})"
        cg = self.obj(grain)                      # a custom grain: periods of `interval` months from `origin`
        k = cg.interval.quantity
        assert cg.interval.grain.unit.value == 'month', 'only month-based custom grains handled'
        o = cg.origin
        d = f"((CAST(strftime('%Y', {colsql}) AS INTEGER) * 12 + CAST(strftime('%m', {colsql}) AS INTEGER)) - {o.year * 12 + o.month})"
        n = f"(({d}) - ((({d}) % {k}) + {k}) % {k})"
        return f"date('{o.isoformat()}', '+' || {n} || ' months')"

    def period_start(self, grain, day: dt.date) -> dt.date:
        cg = self.obj(grain)
        k, o = cg.interval.quantity, cg.origin
        d = (day.year * 12 + day.month) - (o.year * 12 + o.month)
        n = d - (d % k)
        m = o.year * 12 + (o.month - 1) + n
        return dt.date(m // 12, m % 12 + 1, 1)

    def metric_time(self, base: BaseMeasure):
        mt = self.cat._metric_time_of(base)
        return mt

    # ------------------------------------------------------------- predicates
    def pred_sql(self, e, alias_of, default_alias=None):
        k = e.kind
        if k == 'literal':
            return _lit(e.value)
        if k == 'column_ref':
            return f"{default_alias}.{e.column}" if default_alias else e.column
        if k == 'semantic_ref':
            p = self.cat.path_of(self.obj(e.target.ref))
            return f"{alias_of(self.model_of(p))}.{self.col(p)}"
        if k == 'comparison':
            ops = {'eq': '=', 'neq': '<>', 'gt': '>', 'gte': '>=', 'lt': '<', 'lte': '<='}
            return f"({self.pred_sql(e.left, alias_of, default_alias)} {ops[e.op.value]} {self.pred_sql(e.right, alias_of, default_alias)})"
        raise NotImplementedError(k)

    def pred_models(self, e):
        out = set()
        stack = [e]
        while stack:
            n = stack.pop()
            if getattr(n, 'kind', None) == 'semantic_ref':
                out.add(self.model_of(self.cat.path_of(self.obj(n.target.ref))))
            for f in ('left', 'right', 'value', 'operands', 'items'):
                v = getattr(n, f, None)
                if v is None:
                    continue
                stack.extend(v if isinstance(v, (list, tuple)) else [v])
        return out

    # -------------------------------------------------------- one home query
    def home_sql(self, home, measures, dims, time, window, bridge_mode, row_filters, masks, extra_filters=()):
        """SELECT for measures (base measures of one model, with optional input
        filters) grouped by dims and time. measures: list of (alias, BaseMeasure, input_filters)."""
        aliases = {home: 'h'}
        joins = []
        weight = None
        fanout_dims = set()
        n = [0]

        def alias_of(model):
            if model in aliases:
                return aliases[model]
            add_path(model, ())
            return aliases[model]

        def add_path(model, via):
            cur = home
            fix = getattr(self, 'via_chain_fix', False)   # off in v4: keeps the v4 run unchanged
            cur_a = aliases[home]
            for r, d in self.path_between(home, model, via):
                nxt = r['to'] if d == 'fwd' else r['frm']
                key = nxt if not via else nxt + '@' + r['path']
                if key in aliases:
                    cur, cur_a = nxt, aliases[key]
                    continue
                n[0] += 1
                a = f"j{n[0]}"
                obj = r['obj']
                if obj.bridge is not None:      # M:N through bridge hops, weight on the hop rows
                    prev = cur_a if fix else aliases[cur]
                    for hop in obj.bridge.hops:
                        n[0] += 1
                        ha = f"b{n[0]}"
                        conds = ' AND '.join(f"{prev}.{self.col(kp.from_key.target.ref)} = {ha}.{self.col(kp.to_key.target.ref)}" for kp in hop.enter_keys)
                        joins.append(f"JOIN {self.table(self.cat.path_of(self.obj(hop.model.ref)))} {ha} ON {conds}")
                        exit_conds = ' AND '.join(f"{ha}.{self.col(kp.from_key.target.ref)} = {a}.{self.col(kp.to_key.target.ref)}" for kp in hop.exit_keys)
                        weight = (ha, obj.bridge.weight.column)
                    joins.append(f"JOIN {self.table(nxt)} {a} ON {exit_conds}")
                    nonlocal_weight[0] = weight
                else:
                    pa = cur_a if fix else aliases[cur]
                    conds = []
                    for kp in obj.keys:
                        fc, tc = self._keycols(kp)
                        lc, rc = (fc, tc) if d == 'fwd' else (tc, fc)
                        conds.append(f"{pa}.{lc} = {a}.{rc}")
                    to_many = (d == 'fwd' and obj.cardinality.value in ('one_to_many', 'many_to_many')) or \
                              (d == 'back' and obj.cardinality.value in ('many_to_one', 'many_to_many'))
                    tbl = self.table(nxt)
                    mfilt = [f for f in self.obj(nxt).filters]
                    if to_many and fanout_flag[0]:
                        # aggregate before joining: one row per join key and grouped column
                        keycol = conds[0].split(' = ')[1].split('.')[1]
                        cols = sorted({keycol} | fanout_cols.get(nxt, set()))
                        tbl = f"(SELECT DISTINCT {', '.join(cols)} FROM {tbl})"
                        fanout_dims.add(nxt)
                    where = ''
                    if mfilt:
                        where = ' AND ' + ' AND '.join(self.pred_sql(f.predicate, alias_of, a) for f in mfilt)
                    joins.append(f"JOIN {tbl} {a} ON {' AND '.join(conds)}{where}")
                aliases[key] = a
                if not via:
                    aliases[nxt] = a
                cur, cur_a = nxt, a
            if fix and via:
                return cur_a
            return aliases.get(model + ('@' + '/'.join(via) if via else ''), aliases.get(model))

        nonlocal_weight = [None]
        fanout_flag = [True]
        fanout_cols = {}
        for d, via in dims:
            m = self.model_of(d)
            fanout_cols.setdefault(m, set()).add(self.col(d))
        sel, grp = [], []
        for i, (d, via) in enumerate(dims):
            m = self.model_of(d)
            a = 'h' if m == home else (add_path(m, via) if via else alias_of(m))
            expr = raw = f"{a}.{self.col(d)}"
            for mk in masks:
                if mk['member'] == d:
                    expr = mk['sql'](expr)
            sel.append(f"{expr} AS g{i}")
            grp.append(raw if getattr(self, 'mask_keeps_grain', False) else expr)
        if time is not None:
            tcol, grain = time
            texpr = self.grain_expr(f"h.{tcol}", grain)
            sel.append(f"{texpr} AS t")
            grp.append(texpr)
        aggs = []
        for name, m, in_filters in measures:
            v = f"h.{m.value.column}" if m.value is not None else None
            preds = [self.pred_sql(f.predicate, alias_of) for f in list(m.filters) + list(in_filters)]
            if preds and v is not None:
                v = f"CASE WHEN {' AND '.join(preds)} THEN {v} END"
            w = nonlocal_weight[0]
            fn = (m.function.ref if hasattr(m.function, 'ref') else str(m.function)).split('.')[-1]
            if w is not None and bridge_mode == 'allocate' and fn == 'sum':
                v = f"{v} * {w[0]}.{w[1]}"
            if fn == 'count' and v is None:
                agg = 'COUNT(*)'
            else:
                agg = f"{fn.upper()}({'DISTINCT ' if m.distinct else ''}{v})"
            aggs.append(f"{agg} AS {name}")
        where = []
        if window and time is not None or window:
            tc = window[0]
            where.append(f"h.{tc} BETWEEN '{window[1]}' AND '{window[2]}'")
        for f in extra_filters:
            where.append(f(alias_of))
        for rf in row_filters:
            a = alias_of(rf['model'])
            where.append(rf['sql'].replace(rf['column'], f"{a}.{rf['column']}"))
        sql = f"SELECT {', '.join(sel + aggs)} FROM {self.table(home)} h {' '.join(joins)}"
        if where:
            sql += ' WHERE ' + ' AND '.join(where)
        if grp:
            sql += ' GROUP BY ' + ', '.join(grp)
        return sql, len(dims), time is not None, fanout_dims

    # ------------------------------------------------------------ run helper
    def run(self, conn, sql):
        o = parse_detailed(sql, 'sqlite')
        if o.sqlglot_error or not o.statements:
            raise RuntimeError(f'parse failed: {o.sqlglot_error}')
        text = render(o.statements[0], 'sqlite')
        if o.misfits:
            self.guesses.append(f'misfits {[m.code for m in o.misfits]}')
        return text, conn.execute(text).fetchall()


NOW = dt.datetime(2026, 7, 1, tzinfo=dt.timezone.utc)


class Answerer(Agent):
    """The end-to-end path for one question spec."""

    def access(self, principal, concepts_res, used_paths):
        row_filters, masks = [], []
        pols = {p.name: p for p in self.doc.access_policies}
        names = set()
        for r in concepts_res:
            names |= set(r.masks)
            for sqltext in r.row_filters:
                row_filters.append(sqltext)
        out_rf = []
        for sqltext in row_filters:            # which model does this filter belong to? (not on the DTO)
            pol = next((p for p in pols.values() if p.rule.kind == 'row_filter_rule'), None)
            model = self.cat.path_of(self.obj(pol.applies_to[0].ref))
            col = pol.rule.predicate.value.column
            out_rf.append(dict(model=model, column=col, sql=sqltext))
        out_m = []
        for nme in names:
            pol = pols[nme]
            for t in pol.rule.targets:
                try:
                    p = self.cat.path_of(self.obj(t.ref))
                except LookupError:
                    continue
                if pol.rule.strategy.kind == 'email_mask':
                    self.guesses.append('email mask SQL spelling invented by the agent')
                    out_m.append(dict(member=p, sql=lambda x: f"'***' || substr({x}, instr({x}, '@'))"))
        return out_rf, out_m

    def base_parts(self, mpath):
        m = self.obj(mpath)
        return m

    def answer(self, conn, q) -> Outcome:
        self.guesses = []
        notes, res = [], []
        principal = q.get('principal')
        measure_paths = []
        for c in q.get('concepts', ()):
            r = self.cat.resolve_concept(c, principal=principal, grain=q.get('ask_grain'),
                                         entities=tuple(q.get('ask_entities', ())), now=NOW, ranking=q.get('ranking'))
            res.append(r)
            notes.append(f"{c!r} -> {r.tier}:{r.answer}" + (f" [{r.statement[:60]}]" if r.statement else ''))
            if r.answer is None and r.clarify:
                return Outcome('clarify', clarify=r.clarify, notes=notes)
            if r.denied:
                return Outcome('refused', notes=notes)
            if r.tier == 'transformation_graph':
                return self.fallback(conn, q, r, notes)
            if r.answer is None:
                return Outcome('refused', notes=notes + ['no governed answer'])
            if r.disclosure == 'sql_only':
                notes.append('sql_only')
            measure_paths.append(r.answer)
        for c in q.get('dim_concepts', ()):
            res.append(self.cat.resolve_concept(c, principal=principal, now=NOW))
        dims = [(d, tuple(v)) for d, v in q.get('group_by', ())]
        time_grain = q.get('time_grain')
        window = q.get('window')
        # --- planner input
        group_members = [d if not v else d for d, v in dims]
        first = self.obj(measure_paths[0])
        bases = list(self.cat._base_measures(first))
        tmember = self.metric_time(bases[0]) if bases else None
        qr = {'measures': measure_paths, 'group_by': group_members + (['metric_time'] if time_grain else []),
              'time_grain': time_grain, 'bridge_mode': q.get('bridge_mode', 'allocate'),
              'filter_members': ([tmember] if window and tmember else []) + [f[0] for f in q.get('dim_filters', ())],
              'filters': ([f"{self.col(tmember)} BETWEEN '{window[0]}' AND '{window[1]}'"] if window and tmember else [])}
        findings = self.cat.check_semantic_query(qr)
        for f in findings:
            notes.append(f"{f.rule}:{f.severity}")
            if f.rule == 'UNIT':                      # group by the row-varying unit
                uf = self.cat.path_of(self.obj(bases[0].unit_field.ref))
                dims.append((uf, ()))
                qr['group_by'] = [d for d, _ in dims] + (['metric_time'] if time_grain else [])
            if f.rule in ('GRAIN', 'PATH') and f.severity == 'error':
                return Outcome('refused', notes=notes, findings=findings)
        rf, masks = self.access(principal, res, measure_paths)
        choice = self.cat.choose_rollup(qr)
        if choice.rollup and not q.get('as_of'):
            return self.rollup(conn, q, qr, choice, dims, time_grain, window, notes, rf)
        # --- base tables
        parts = []                                    # (home, alias, BaseMeasure, input_filters, window, semi)
        final = None
        m = first
        if len(measure_paths) > 1:                    # chasm: several measures, each on its own home
            outs = [self._measure_sql(self.obj(p), p.split('.')[-1], dims, time_grain, window, q, rf, masks) for p in measure_paths]
            return self._join_ctes(conn, outs, dims, time_grain, notes, findings)
        sqltext = self._measure_sql(m, 'v', dims, time_grain, window, q, rf, masks)
        text, rows = self.run(conn, sqltext)
        return Outcome('rows', rows=rows, sql=text, path='base', notes=notes + self.guesses, findings=findings)

    def _window_for(self, m, q, window):
        calc = m.calculation
        as_of = dt.date.fromisoformat(q['as_of'])
        if isinstance(calc, Cumulative) and calc.grain_to_date is not None:
            start = self.period_start(calc.grain_to_date.custom.ref if calc.grain_to_date.custom else None, as_of)
            return (start.isoformat(), as_of.isoformat())
        if isinstance(calc, Cumulative) and calc.window is not None:
            nd = calc.window.quantity
            return ((as_of - dt.timedelta(days=nd - 1)).isoformat(), as_of.isoformat())
        return window

    def _measure_sql(self, m, name, dims, time_grain, window, q, rf, masks):
        """SQL text producing columns g0.., [t], <name> for one (possibly derived) measure."""
        if isinstance(m, BaseMeasure):
            home = self.model_of(self.cat.path_of(m))
            tm = self.metric_time(m)
            time = (self.col(tm), time_grain) if time_grain else None
            win = (self.col(tm), window[0], window[1]) if window else None
            if m.non_additive is not None:
                return self._semi(m, home, name, dims, time, win, q, rf, masks)
            sql, *_ = self.home_sql(home, [(name, m, ())], dims, time, win, q.get('bridge_mode', 'allocate'), [r for r in rf if True], masks)
            return sql
        calc = m.calculation
        if isinstance(calc, Ratio):
            num = self.obj(calc.numerator.measure.ref)
            den = self.obj(calc.denominator.measure.ref)
            home = self.model_of(self.cat.path_of(num))
            tm = self.metric_time(num)
            time = (self.col(tm), time_grain) if time_grain else None
            win = (self.col(tm), window[0], window[1]) if window else None
            inner, nd, has_t, _ = self.home_sql(home, [('n', num, ()), ('d', den, ())], dims, time, win, q.get('bridge_mode', 'allocate'), rf, masks)
            keys = [f"g{i}" for i in range(nd)] + (['t'] if has_t else [])
            return f"SELECT {', '.join(keys + [f'CAST(n AS REAL) / NULLIF(d, 0) AS {name}'])} FROM ({inner}) x"
        if isinstance(calc, Cumulative):
            win2 = self._window_for(m, q, window)
            inp = self.obj(calc.input.measure.ref)
            if isinstance(inp, BaseMeasure):
                home = self.model_of(self.cat.path_of(inp))
                tm = self.metric_time(inp)
                sql, *_ = self.home_sql(home, [(name, inp, tuple(calc.input.filters))], dims, None,
                                        (self.col(tm), win2[0], win2[1]), q.get('bridge_mode', 'allocate'), rf, masks)
                return sql
        if isinstance(calc, Formula):
            ctes, cols = [], []
            for i in calc.inputs:
                sub = self.obj(i.measure.ref)
                w = self._window_for(sub, q, window) if isinstance(sub, DerivedMeasure) else (q['as_of'], q['as_of']) if q.get('as_of') else window
                ctes.append(f"{i.alias} AS ({self._measure_sql(sub, i.alias, dims, time_grain, w, q, rf, masks)})")
                cols.append(i.alias)
            expr = render(calc.expression, 'sqlite')
            return f"WITH {', '.join(ctes)} SELECT {expr} AS {name} FROM {', '.join(cols)}"
        raise NotImplementedError(type(calc).__name__)

    def _semi(self, m, home, name, dims, time, win, q, rf, masks):
        snap = self.col(m.non_additive.dimension.ref)
        inner, nd, has_t, _ = self.home_sql(home, [('v', m, ())], dims + [], (snap, 'day'), win, 'allocate', rf, masks)
        keys = [f"g{i}" for i in range(nd)]
        choose = m.non_additive.choose.value
        tkey = []
        if time:   # group the snapshot days into the asked periods
            tkey = [self.grain_expr('t', time[1])]
        part = keys + tkey
        pby = f"PARTITION BY {', '.join(part)}" if part else ''
        outsel = keys + ([f"{tkey[0]} AS t"] if tkey else [])
        if choose == 'last':
            return (f"SELECT {', '.join(outsel + [f'SUM(CASE WHEN t = mx THEN v END) AS {name}'])} FROM "
                    f"(SELECT *, MAX(t) OVER ({pby}) AS mx FROM ({inner}) a) b" + (f" GROUP BY {', '.join(part)}" if part else ''))
        if choose == 'average':
            return (f"SELECT {', '.join(outsel + [f'AVG(v) AS {name}'])} FROM ({inner}) a" + (f" GROUP BY {', '.join(part)}" if part else ''))
        raise NotImplementedError(choose)

    def _join_ctes(self, conn, outs, dims, time_grain, notes, findings):
        keys = [f"g{i}" for i in range(len(dims))] + (['t'] if time_grain else [])
        ctes = ', '.join(f"m{i} AS ({s})" for i, s in enumerate(outs))
        allk = ' UNION '.join(f"SELECT {', '.join(keys)} FROM m{i}" for i in range(len(outs)))
        sel = ', '.join([f"k.{k}" for k in keys] + [f"m{i}.{outs[i].split(' AS ')[-1].split()[0] if False else '*'}" for i in []])
        cols = []
        for i, s in enumerate(outs):
            cols.append(f"(SELECT SUM(x) FROM (SELECT 1) ) " if False else None)
        joins = ' '.join(f"LEFT JOIN m{i} ON " + ' AND '.join(f"m{i}.{k} = k.{k}" for k in keys) for i in range(len(outs)))
        names = [s.rsplit(' AS ', 1)[-1].split()[0] for s in outs]
        sql = f"WITH {ctes}, k AS ({allk}) SELECT {', '.join([f'k.{k}' for k in keys] + [f'm{i}.{names[i]}' for i in range(len(outs))])} FROM k {joins}"
        text, rows = self.run(conn, sql)
        return Outcome('rows', rows=rows, sql=text, path='base(chasm: per-model CTEs)', notes=notes + self.guesses, findings=findings)

    # ------------------------------------------------------------- rollup
    def rollup(self, conn, q, qr, choice, dims, time_grain, window, notes, rf):
        art = self.obj(choice.rollup)
        rel = self.obj(art.materialized_as.ref)
        cols = [c.name for c in rel.columns]
        date_cols = [c.name for c in rel.columns if str(c.data_type).startswith('date') or getattr(c.data_type, 'kind', '') == 'date' or 'date' in repr(c.data_type).lower()]
        tcol = date_cols[0] if date_cols else None
        self.guesses.append(f'rollup time column guessed: {tcol} (no mapping from spec.time_dimension to a column)')

        def colfor(mpath):
            mm = self.obj(mpath)
            nm, vc = mm.name, (mm.value.column if mm.value is not None else None)
            for cand in (nm, vc):
                if cand in cols:
                    self.guesses.append(f'{nm} -> column {cand} (by name)')
                    return cand
            pref = [c for c in cols if c.startswith(nm) or (vc and c.startswith(vc.rsplit('_', 1)[0]))]
            if len(pref) == 1:
                self.guesses.append(f'{nm} -> column {pref[0]} (by prefix)')
                return pref[0]
            raise LookupError(f'no column for {nm} in {rel.name}')
        sel, grp = [], []
        for i, (d, _v) in enumerate(dims):
            c = self.col(d)
            self.guesses.append(f'dimension {d} -> column {c} (by name)')
            sel.append(f"{c} AS g{i}"); grp.append(c)
        if time_grain:
            te = self.grain_expr(tcol, time_grain)
            sel.append(f"{te} AS t"); grp.append(te)
        for mpath, recipe in choice.reaggregate:
            if recipe in ('sum', 'read'):
                sel.append(f"SUM({colfor(mpath)}) AS v")
            elif recipe.startswith('recombine:'):
                mm = self.obj(mpath)
                num, den = mm.calculation.numerator.measure.ref, mm.calculation.denominator.measure.ref
                sel.append(f"CAST(SUM({colfor(num)}) AS REAL) / NULLIF(SUM({colfor(den)}), 0) AS v")
            else:
                raise NotImplementedError(recipe)
        sql = f"SELECT {', '.join(sel)} FROM {rel.name}"
        if window:
            sql += f" WHERE {tcol} BETWEEN '{window[0]}' AND '{window[1]}'"
        if grp:
            sql += ' GROUP BY ' + ', '.join(grp)
        text, rows = self.run(conn, sql)
        return Outcome('rows', rows=rows, sql=text, path=f'rollup:{art.name}', notes=notes + self.guesses)

    # ----------------------------------------------------------- fallback
    def fallback(self, conn, q, r, notes):
        tbl_path = r.answer
        rel = self.obj(tbl_path)
        cols = [c.name for c in rel.columns]
        want = q['fallback_column']
        if want not in cols:
            return Outcome('error', notes=notes + [f'{want} not in {rel.name}'])
        where = ' AND '.join(f"{k} = {_lit(v)}" for k, v in q['fallback_where'].items() if k in cols)
        missing = [k for k in q['fallback_where'] if k not in cols]
        if missing:
            return Outcome('error', notes=notes + [f'{rel.name} lacks {missing}'], path=f'fallback:{rel.name}')
        sql = f"SELECT {want} FROM {rel.name} WHERE {where}"
        text, rows = self.run(conn, sql)
        return Outcome('rows', rows=rows, sql=text, path=f'fallback:{rel.name}', notes=notes + [c.path for c in r.candidates])
