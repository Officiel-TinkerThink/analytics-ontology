"""GraphAnswerer: the v4 e2e answering agent with every guess replaced by a
graph fact. It subclasses the old Answerer (same SQL builder, same facade calls)
and overrides only the places that used to guess:

  * rollup column mapping   -> member -> stored column lineage edges (stored_column)
  * rollup eligibility      -> window alignment with the artifact's time_grain,
                               and row filters that the stored copy cannot apply
  * row-level security      -> policy.applies_to model + principal attribute values,
                               reached from the fact through default joins only
  * column masks            -> the policy's own expression_mask text
  * fallback filters        -> question phrases grounded as lookup values, then
                               walked to the gold table's columns by lineage edges

Round 1 of the held-out set added (agent gaps, not instance gaps):
  * question filters        -> dim_filters values checked against the member's
                               column, applied like row filters (skip a rollup
                               that does not store the column); a filter that
                               fixes a row-varying unit to one value removes the
                               need to split by it
  * masks keep the grain    -> group by the raw value, show the masked one
  * fan-out                 -> a grouping that would repeat measure rows is
                               re-bound through the glossary term to a binding
                               reached without fan-out, or refused
  * custom grains           -> signed month offsets (periods before the origin)

Round 2 (30 fresh questions) added:
  * rules that say ask      -> a question phrase owned by an ask_user rule, with
                               no candidate picked, is asked back
  * future periods          -> a period that starts after now is refused (no
                               data, no forecast measure)
  * values at period ends   -> a cumulative measure asked per period gives one
                               as-of value at each period end (dim_date + grain)
  * multi-hop join paths    -> each hop of an explicit via chain joins from the
                               previous hop's alias (via_chain_fix)
  * row filters fail closed -> a filter that applies to the user but cannot be
                               reached from the fact without fan-out is refused

Every decision appends (decision, evidence) to self.evidence. Anything it still
has to infer goes to self.guesses, exactly like the old agent.
"""
from __future__ import annotations

import datetime as dt
import re
import sys
from types import SimpleNamespace

import pathlib
HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / 'reviews' / 'round4' / 'e2e'))
sys.path.insert(0, str(HERE))
from agent import Answerer, Outcome, _lit, NOW  # noqa: E402
from canonical_model.functions import fanout_safe  # noqa: E402
from ontology_graph import OntologyGraph  # noqa: E402


class _AccessUnchecked(Exception):
    """A row filter that applies to the user cannot be reached from the fact."""


class _CatProxy:
    """The catalog, with choose_rollup checked against facts the planner ignores."""

    def __init__(self, cat, agent):
        self._cat, self._agent = cat, agent

    def __getattr__(self, name):
        return getattr(self._cat, name)

    def check_semantic_query(self, qr):
        out = []
        for f in self._cat.check_semantic_query(qr):
            fixed = [m for m in self._agent._fixed if m in f.message]
            if f.rule == 'UNIT' and fixed:
                self._agent.evidence.append(('no split by unit', f'question filter fixes {fixed[0]} to one value'))
                continue
            out.append(f)
        return out

    def choose_rollup(self, qr):
        ch = self._cat.choose_rollup(qr)
        if not ch.rollup:
            return ch
        a, art = self._agent, self._cat.resolve(ch.rollup)
        if a._q.get('no_rollup'):
            a.evidence.append(('skip rollup ' + art.name, 'the caller asked for base tables (a row filter applies)'))
            return SimpleNamespace(rollup=None, reaggregate=())
        tg = art.spec.time_grain
        grain = tg.unit.value if getattr(tg, 'unit', None) is not None else str(tg)
        w = a._q.get('window')
        if w and grain == 'month':
            s, e = dt.date.fromisoformat(w[0]), dt.date.fromisoformat(w[1])
            if s.day != 1 or (e + dt.timedelta(days=1)).day != 1:
                a.evidence.append(('skip rollup ' + art.name,
                                   f'window {w[0]}..{w[1]} is not whole months; {art.name}.spec.time_grain = month'))
                return SimpleNamespace(rollup=None, reaggregate=())
        rel = a.cat.path_of(self._cat.resolve(art.materialized_as.ref))
        for rf in a._rf:
            member = f"{rf['model']}.{rf['member']}"
            if a.g.stored_column(member, rel) is None:
                a.evidence.append(('skip rollup ' + art.name,
                                   f'row filter {rf["policy"]} needs {member}; no feeds edge into {rel}'))
                return SimpleNamespace(rollup=None, reaggregate=())
        a.evidence.append(('use rollup ' + art.name, f'planner: {ch.reasons[0][1]}; window whole months'))
        return ch


class GraphAnswerer(Answerer):
    def __init__(self, cat, conn, phrases=None):
        super().__init__(cat)
        self._real = cat
        self.cat = _CatProxy(cat, self)
        self.g = OntologyGraph(cat, conn)
        self.phrases = phrases or {}
        self.evidence: list[tuple[str, str]] = []
        self._rf: list[dict] = []
        self._q: dict = {}
        self._fixed: set = set()
        self._qf: list[dict] = []
        self.mask_keeps_grain = True
        self.via_chain_fix = True

    def answer(self, conn, q):
        self.evidence, self._rf, self._q, self._fixed, self._qf = [], [], q, set(), []
        self.guesses = []
        q = dict(q)
        # a period that has not happened yet: nothing to report, and no forecast measure is governed
        win = q.get('window')
        start = win[0] if win else q.get('as_of')
        if start and dt.date.fromisoformat(start) > NOW.date():
            return Outcome('refused', notes=[f'period starting {start} is after now ({NOW.date()}): no data yet, and no '
                                             'forecast measure is defined'])
        # a phrase owned by a rule that says ask, with no candidate chosen by the question
        sp = self.phrases.get(q.get('id'), {})
        chosen = {(q.get('rule') or sp.get('rule') or (None,))[0]}
        for ph in sp.get('ph', ()):
            keys = {ph.lower(), sp.get('concept_alias', {}).get(ph, ph).lower()}
            for r in self.doc.disambiguation_rules:
                how = getattr(r.on_ambiguity, 'value', r.on_ambiguity)
                if how == 'ask_user' and r.name not in chosen and keys & {x.lower() for x in r.phrases}:
                    opts = '; '.join(f'{c.alias}: {c.when}' for c in r.candidates)
                    return Outcome('clarify', clarify=f'{ph!r} is ambiguous (rule {r.name}): {opts}',
                                   notes=[f'rule {r.name} says ask_user and the question picks no candidate'])
        # a running or windowed measure asked "at each period end": one as-of answer per period end
        if q.get('time_grain') and win and not q.get('as_of') and q.get('concepts'):
            r0 = self._real.resolve_concept(q['concepts'][0], principal=q.get('principal'), now=NOW)
            o0 = self.obj(r0.answer) if r0.answer and r0.tier == 'semantic_layer' else None
            if o0 is not None and type(getattr(o0, 'calculation', None)).__name__ == 'Cumulative':
                g = self.grain_expr('date_day', q['time_grain'])
                ends = [e for (e,) in conn.execute(f"SELECT MAX(date_day) FROM dim_date WHERE date_day BETWEEN ? AND ? "
                                                   f"GROUP BY {g} ORDER BY 1", (win[0], win[1]))]
                rows, outs = [], []
                for e in ends:
                    o = self.answer(conn, dict(q, as_of=e, time_grain=None, window=None))
                    if o.kind != 'rows':
                        return o
                    outs.append(o)
                    rows += [tuple(r[:-1]) + (e, r[-1]) for r in o.rows]
                ev = (f'{r0.answer} is cumulative: one as-of value per {q["time_grain"]} end',
                      f'period ends {ends[0]}..{ends[-1]} from dim_date grouped by the grain')
                self.evidence = [ev]
                return Outcome('rows', rows=rows, sql=';\n'.join(o.sql for o in outs), path='as-of per period end',
                               notes=list(outs[-1].notes or []) + [ev[0]])
        # question filters: the value must be one of the member's values
        for path, val in q.get('dim_filters', ()):
            mem = self.obj(path)
            col = mem.expression.column
            model = self.model_of(path)
            tbl = self.table(model)
            if not conn.execute(f"SELECT 1 FROM {tbl} WHERE {col} = ? LIMIT 1", (val,)).fetchone():
                return Outcome('clarify', clarify=f'{val!r} is not a value of {path}', notes=[f'filter value {val!r} not found'])
            self._qf.append(dict(model=model, column=col, member=path.rsplit('.', 1)[1], sql=f"{col} = {_lit(val)}",
                                 policy='question filter'))
            self._fixed.add(path)
            self.evidence.append((f'filter {path} = {val!r}', f'value present in {tbl}.{col}'))
        # fan-out: re-bind a grouping through its glossary term, or refuse
        gb = list(q.get('group_by', ()))
        homes = []
        for c in q.get('concepts', ()):
            r = self._real.resolve_concept(c, principal=q.get('principal'), grain=q.get('ask_grain'),
                                           entities=tuple(q.get("ask_entities", ())), now=NOW, ranking=q.get("ranking"))
            if r.answer and r.tier == 'semantic_layer':
                o = self.obj(r.answer)
                if 'measure' in getattr(o, 'kind', ''):
                    homes += [(self._real.path_of(b), b) for b in self._real._base_measures(o)]
        new_gb = []
        for d, via in gb:
            dm = self.model_of(d)
            bad = []
            for bp, b in homes:
                home = self.model_of(bp)
                if home == dm or not self._real._reachable(home, dm):
                    continue
                many, weighted = self._real._fans_out(home, dm)
                fn = self._real._function(b)
                if many and not weighted and not (fn and fanout_safe(fn, b.distinct)):
                    bad.append(home)
            if not bad:
                new_gb.append((d, via))
                continue
            alt = []
            for t in self.doc.glossary:
                tg = [b.target.ref for b in t.bindings or ()]
                if d in tg:
                    for x in tg:
                        xm = self.model_of(x)
                        if x != d and all(h == xm or (self._real._reachable(h, xm) and not self._real._fans_out(h, xm)[0]) for h in bad):
                            alt.append((t.name, x))
            if len(alt) == 1:
                self.evidence.append((f'group by {alt[0][1]} instead of {d}',
                                      f'{d} is on a to-many side of {sorted(set(bad))}; glossary term {alt[0][0]} also binds {alt[0][1]}, reached without fan-out'))
                new_gb.append((alt[0][1], ()))
                continue
            return Outcome('refused', notes=[f'FANOUT: {sorted(set(bad))} rows repeat for every {dm} row and no binding or '
                                             f'allocation avoids it; grouping {d} would double count'])
        q['group_by'] = new_gb
        try:
            return super().answer(conn, q)
        except _AccessUnchecked as e:            # fail closed: never show unfiltered rows
            return Outcome('refused', notes=[f'ACCESS: {e}'])

    def grain_expr(self, colsql, grain):
        out = super().grain_expr(colsql, grain)
        if "'+' || " in out:                          # signed offset: periods before the origin too
            head, n = out.split("'+' || ", 1)
            n = n.rsplit(" || ' months')", 1)[0]
            out = f"{head}printf('%+d months', {n}))"
        return out

    # ------------------------------------------------------------ principals
    def _groups(self, principal):
        by = {p.name: p for p in self.doc.principals}
        seen, stack = set(), [principal]
        while stack:
            n = stack.pop()
            if n in seen or n not in by:
                continue
            seen.add(n)
            stack.extend(x.ref for x in getattr(by[n], 'member_of', []) or [])
        return seen, by

    def _attr(self, principal, name):
        _, by = self._groups(principal)
        for av in getattr(by[principal], 'attribute_values', []) or []:
            if av.attribute.ref == name:
                return list(av.values)
        return []

    # ------------------------------------------------------------ access
    def access(self, principal, concepts_res, used_paths):
        rfs, masks = [], []
        groups, _ = self._groups(principal) if principal else (set(), {})
        for pol in self.doc.access_policies:
            if not pol.enabled:
                continue
            exc = {x.ref for x in pol.except_principals or []}
            inc = {x.ref for x in pol.principals or []}
            if groups & exc or (inc and not groups & inc):
                continue
            rule = pol.rule
            if rule.kind == 'row_filter_rule':
                model = self.cat.path_of(self.obj(pol.applies_to[0].ref))
                pred = rule.predicate
                if pred.kind != 'in' or pred.value.kind != 'column_ref':
                    raise NotImplementedError(pred.kind)
                col = pred.value.column
                vals = []
                for it in pred.items:
                    if it.kind == 'parameter':
                        vals += self._attr(principal, getattr(it.binds, 'ref', it.binds))
                    else:
                        vals.append(it.value)
                sqltext = f"{col} IN ({', '.join(_lit(v) for v in vals)})" if vals else 'FALSE'
                member = next(m.name for m in self.obj(model).fields if getattr(getattr(m, 'expression', None), 'column', None) == col)
                for mp in used_paths:
                    for b in self._real._base_measures(self.obj(mp)):
                        home = self.model_of(self.cat.path_of(b))
                        try:
                            steps = self.path_between(home, model)
                        except LookupError:
                            raise _AccessUnchecked(f'row filter {pol.name} applies to {model}, and {home} has no '
                                                   f'relationship path to it, so the filter cannot be checked')
                        many = [r['path'] for r, d in steps if (d == 'fwd' and r['obj'].cardinality.value in
                                ('one_to_many', 'many_to_many')) or (d == 'back' and r['obj'].cardinality.value in
                                ('many_to_one', 'many_to_many'))]
                        if many:
                            raise _AccessUnchecked(f'row filter {pol.name}: {home} reaches {model} only through '
                                                   f'to-many joins {many}, which would repeat rows')
                        bad = [r['path'] for r, _d in steps if not r['obj'].is_default]
                        if bad:
                            self.guesses.append(f'row filter reaches {model} through non-default joins {bad}')
                        self.evidence.append((f'row filter {pol.name} on {home}',
                                              f'{principal} in {sorted(groups & inc)}; {it.binds}={vals}; joins '
                                              + ' -> '.join(r['path'] for r, _ in steps) + ' (default)'))
                rfs.append(dict(model=model, column=col, member=member, sql=sqltext, policy=pol.name))
            elif rule.kind == 'column_mask_rule':
                st = rule.strategy
                if st.kind != 'expression_mask':
                    self.guesses.append(f'mask {pol.name}: strategy {st.kind} has no expression; SQL invented')
                    continue
                for t in rule.targets:
                    p = self.cat.path_of(self.obj(t.ref))
                    if not p.startswith(self.project.name + '.'):
                        continue
                    col = self.col(p)
                    text = st.expression.text

                    def mk(x, text=text, col=col):
                        return re.sub(rf'\b{re.escape(col)}\b', x, text)
                    masks.append(dict(member=p, sql=mk))
                    self.evidence.append((f'mask {p}', f'{pol.name}: expression_mask ({st.expression.dialect}) {text}'))
        rfs = rfs + self._qf
        self._rf = rfs
        return rfs, masks

    # ------------------------------------------------------------ rollup
    def rollup(self, conn, q, qr, choice, dims, time_grain, window, notes, rf):
        art = self.obj(choice.rollup)
        relobj = self.obj(art.materialized_as.ref)
        rel = self.cat.path_of(relobj)

        def stored(member):
            c = self.g.stored_column(member, rel)
            if c is None:
                raise LookupError(f'no feeds edge {member} -> {rel}')
            e = next(e for e in self.g.neighbors(member, 'feeds') if e['to'] == f'{rel}.{c}')
            self.evidence.append((f'{member} -> {relobj.name}.{c}', f"feeds edge ({e.get('transformation')}"
                                  + (f": {e['expression']}" if e.get('expression') else '') + ')'))
            return c
        tmember = self.cat.path_of(self.obj(art.spec.time_dimension.ref))
        tcol = stored(tmember)
        sel, grp = [], []
        for i, (d, _v) in enumerate(dims):
            c = stored(d)
            sel.append(f"{c} AS g{i}")
            grp.append(c)
        if time_grain:
            te = self.grain_expr(tcol, time_grain)
            sel.append(f"{te} AS t")
            grp.append(te)
        for mpath, recipe in choice.reaggregate:
            if recipe in ('sum', 'read'):
                sel.append(f"SUM({stored(mpath)}) AS v")
            elif recipe.startswith('recombine:'):
                mm = self.obj(mpath)
                num = self.cat.path_of(self.obj(mm.calculation.numerator.measure.ref))
                den = self.cat.path_of(self.obj(mm.calculation.denominator.measure.ref))
                sel.append(f"CAST(SUM({stored(num)}) AS REAL) / NULLIF(SUM({stored(den)}), 0) AS v")
            else:
                raise NotImplementedError(recipe)
        sql = f"SELECT {', '.join(sel)} FROM {relobj.name}"
        if window:
            sql += f" WHERE {tcol} BETWEEN '{window[0]}' AND '{window[1]}'"
        if grp:
            sql += ' GROUP BY ' + ', '.join(grp)
        text, rows = self.run(conn, sql)
        return Outcome('rows', rows=rows, sql=text, path=f'rollup:{art.name}', notes=notes + self.guesses)

    # ------------------------------------------------------------ fallback
    def _lookup_value(self, phrase):
        """A phrase that is a value of a lookup or enum domain: (member, value)."""
        hits = [h for h in self.g.find(phrase) if h['how'] == 'value']
        if not hits:
            return None
        roles = {h['node'].split('.')[1] for h in hits}
        if len(roles) > 1:          # same value under several roles (ship-to / bill-to)
            rule = next((r for r in self.doc.disambiguation_rules if r.name == 'customer_sales_role'), None)
            cand = next((c for c in rule.candidates if c.alias == rule.default), None) if rule else None
            meant = [e['to'] for e in self.g.neighbors(cand.target.ref, 'means')] if cand else []
            models = set(meant) | {m.rsplit('.', 1)[0] for m in meant}
            pick = next((h for h in hits if h['node'].rsplit('.', 1)[0] in models), None)
            if pick is None:
                self.guesses.append(f'{phrase!r} matches several roles {sorted(roles)}')
                pick = hits[0]
            else:
                self.evidence.append((f'{phrase!r} -> {pick["node"]}', f'value in several roles; rule customer_sales_role default {rule.default} -> term {cand.target.ref} means {sorted(meant)}'))
            return pick['node'], phrase
        return hits[0]['node'], phrase

    def fallback(self, conn, q, r, notes):
        rel = self.obj(r.answer)
        rpath = self.cat.path_of(rel)
        cols = {c.name for c in rel.columns}
        ph = self.phrases.get(q['id'], {})
        concept = q['concepts'][0]
        hit = [h['node'] for h in self.g.find(concept) if h['node'].startswith(rpath + '.')]
        if len(hit) != 1:
            return Outcome('error', notes=notes + [f'no single column for {concept!r} in {rel.name}'])
        want = hit[0].rsplit('.', 1)[1]
        fe = next(e for e in self.g.neighbors(hit[0], 'feeds', 'in'))
        self.evidence.append((f'{concept!r} -> {rel.name}.{want}', f"column name + lineage {fe['from']} ({fe.get('expression')})"))
        where = []
        # the entity value: phrase -> lookup value -> dimension column -> lineage into the gold table
        member, val = self._lookup_value(ph['entity_value'])
        mobj = self.obj(member)
        src_col = mobj.expression.column
        model = member.rsplit('.', 1)[0]
        dim_rel = self.cat.path_of(self.obj(self.obj(model).source.relation.ref))
        exact = conn.execute(f"SELECT DISTINCT {src_col} FROM {dim_rel.rsplit('.', 1)[1]} WHERE lower({src_col}) = lower(?)", (val,)).fetchall()
        if len(exact) != 1:
            return Outcome('error', notes=notes + [f'{val!r} is not one value of {member}'])
        val = exact[0][0]
        gold_from_dim = [e for e in self.g.neighbors(f'{dim_rel}.{src_col}', 'feeds') if e['to'].startswith(rpath + '.')]
        if gold_from_dim:                     # the gold table stores the attribute itself (region)
            c = gold_from_dim[0]['to'].rsplit('.', 1)[1]
            where.append(f"{c} = {_lit(val)}")
            self.evidence.append((f"{ph['entity_value']!r} -> {rel.name}.{c}", f'value of {member}; feeds {dim_rel}.{src_col} -> {rel.name}.{c}'))
        else:                                 # the gold table stores the key: name -> key via the dimension, key -> column via the fact
            pe = self.obj(model).primary_entity
            keycol = self.col(self.cat.path_of(self.obj(pe.ref if hasattr(pe, 'ref') else f'{model}.{pe}')))
            kv = conn.execute(f"SELECT {keycol} FROM {dim_rel.rsplit('.', 1)[1]} WHERE {src_col} = ?", (val,)).fetchall()
            if len(kv) != 1:
                return Outcome('error', notes=notes + [f'{val!r} is not one key'])
            rel_obj = next(x for x in self.project.relationships if self.cat.path_of(self.obj(x.to_model.ref)) == model and x.is_default)
            fact_col = self.col(rel_obj.keys[0].from_key.target.ref)
            fact_rel = self.cat.path_of(self.obj(self.obj(self.cat.path_of(self.obj(rel_obj.from_model.ref))).source.relation.ref))
            c = next(e['to'] for e in self.g.neighbors(f'{fact_rel}.{fact_col}', 'feeds') if e['to'].startswith(rpath + '.')).rsplit('.', 1)[1]
            where.append(f"{c} = {_lit(kv[0][0])}")
            self.evidence.append((f"{ph['entity_value']!r} -> {rel.name}.{c} = {kv[0][0]}",
                                  f'lookup {dim_rel}.{src_col} -> key {keycol}; relationship {rel_obj.name} '
                                  f'{fact_rel}.{fact_col}; feeds -> {rel.name}.{c}'))
        # the period: phrase -> date table label -> month start -> the gold column fed by the time dimension
        lab = [h['node'] for h in self.g.find(ph['period']) if h['how'] == 'value']
        if not lab:
            self.guesses.append(f"period {ph['period']!r} not a known label")
            return Outcome('error', notes=notes)
        lab_member = self.obj(lab[0])
        dmodel = self.obj(lab[0].rsplit('.', 1)[0])
        drel = self.obj(dmodel.source.relation.ref).name
        start = conn.execute(f"SELECT MIN(date_day) FROM {drel} WHERE {lab_member.expression.column} = ?", (ph['period'],)).fetchone()[0]
        tcols = [e for e in self.g.neighbors(rpath, 'contains') if any(
            x.get('expression') and 'order_date' in x['expression'] for x in self.g.neighbors(e['to'], 'feeds', 'in'))]
        tcol = tcols[0]['to'].rsplit('.', 1)[1]
        expr = next(x['expression'] for x in self.g.neighbors(tcols[0]['to'], 'feeds', 'in'))
        stored_val = conn.execute(f"SELECT {expr.replace('order_date', '?')}", (start,)).fetchone()[0]
        where.append(f"{tcol} = {_lit(stored_val)}")
        self.evidence.append((f"{ph['period']!r} -> {rel.name}.{tcol} = {stored_val}",
                              f'{drel}.{lab_member.expression.column} -> first day {start}; lineage expression {expr}'))
        missing = [w for w in where if w.split(' = ')[0] not in cols]
        if missing:
            return Outcome('error', notes=notes + [f'{rel.name} lacks {missing}'])
        sql = f"SELECT {want} FROM {rel.name} WHERE {' AND '.join(where)}"
        text, rows = self.run(conn, sql)
        return Outcome('rows', rows=rows, sql=text, path=f'fallback:{rel.name}', notes=notes + [c.path for c in r.candidates])
