"""Conflict check for a filled-in instance: do its parts contradict each other?

The catalog's own check_all() finds broken references and invalid shapes. This
check looks for parts that are each valid but disagree with one another, so an
agent reading them could take two different answers from the same instance.

  K1  one phrase, two meanings: a name, label or synonym that leads to two
      different targets, and no disambiguation rule owns the phrase
  K2  a rule says "ask", but the same phrase is also a plain synonym that answers
  K3  the same phrase in two disambiguation rules (longest phrase wins; equal
      phrases have no winner)
  K4  a rule candidate or term binding whose target does not exist
  K5  an "excluded from ..." statement that names no measure, or names one whose
      definition does not filter that attribute out
  K6  two definitions of the same lookback (glossary term vs measure)
  K7  calendar: custom grain origin vs fiscal start month; date labels that are
      not one-to-one with their periods; fiscal labels vs the naming rule
  K8  access: a principal both granted and excepted, a filter column not on the
      policy's model, a parameter bound to an attribute nobody has, a member
      masked by one policy and shown raw by another for the same principal
  K9  units: a USD measure over a column that is not USD, a local-currency
      measure without a row-varying unit
  K10 rollups: the declared time grain vs the lineage expression of its time
      column; rollup measures that its model does not have
  K11 a measure's label is a name, label or synonym of a glossary term that
      binds something else (the label reads as that term's word)

Usage: python -I check_conflicts.py pharma_full.yaml [--db]   (--db also checks dim_date)
Exit code 1 when any conflict is found.
"""
from __future__ import annotations

import collections
import pathlib
import re
import sys

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / 'canonical-model'))
sys.path.insert(0, str(HERE))
from canonical_model import load_document, Catalog  # noqa: E402

REF = lambda x: getattr(x, 'ref', x)  # noqa: E731


def norm(s):
    return re.sub(r'\s+', ' ', str(s).strip().lower())


class Checker:
    def __init__(self, doc):
        self.doc, self.cat = doc, Catalog(doc)
        self.p = doc.projects[0]
        self.out: list[tuple[str, str, str]] = []

    def add(self, code, where, msg):
        self.out.append((code, where, msg))

    def exists(self, ref):
        try:
            return self.cat.resolve(ref) is not None
        except Exception:
            return False

    # ---------------------------------------------------------------- phrases
    def members(self):
        for m in self.p.models:
            mp = f'{self.p.name}.{m.name}'
            for f in list(m.fields) + list(m.measures or ()):
                yield f'{mp}.{f.name}', f
        for d in self.p.measures or ():
            yield f'{self.p.name}.measures.{d.name}', d

    def term_targets(self, t):
        b = [REF(x.target) for x in (t.bindings or ())]
        return frozenset(b) if b else frozenset([f'term:{t.name}'])

    def phrase_map(self):
        """phrase -> set of target sets. Entity (key) fields are left out: a key
        shares its name with the thing it points at by design."""
        ph = collections.defaultdict(set)
        src = collections.defaultdict(list)
        explicit = collections.defaultdict(list)      # synonyms someone added on purpose
        for path, f in self.members():
            if f.kind == 'entity':
                continue
            for s in [f.name.replace('_', ' '), f.label or ''] + list(f.synonyms or ()):
                if s:
                    ph[norm(s)].add(frozenset([path]))
                    src[norm(s)].append(path)
            for s in f.synonyms or ():
                explicit[norm(s)].append(path)
        terms = {t.name: t for t in self.doc.glossary}
        owner = collections.defaultdict(list)          # phrase -> terms that own it
        for t in self.doc.glossary:
            tgt = self.term_targets(t)
            for s in [t.name.replace('_', ' '), t.label] + list(t.synonyms or ()) + list(t.abbreviations or ()):
                if s:
                    ph[norm(s)].add(tgt)
                    src[norm(s)].append(f'term {t.name}')
                    if t not in owner[norm(s)]:
                        owner[norm(s)].append(t)
                    if t.bindings:
                        explicit[norm(s)].append(f'term {t.name}')
        return ph, src, terms, owner, explicit

    def role_models(self):
        """model path -> source relation; models over the same relation are roles."""
        out = {}
        for m in self.p.models:
            rel = getattr(m.source, 'relation', None)
            out[f'{self.p.name}.{m.name}'] = REF(rel) if rel is not None else None
        return out

    def role_rule_covers(self, targets):
        roles = self.role_models()
        models = {t.rsplit('.', 1)[0] if t.count('.') > 1 else t for t in targets}
        rels = {roles.get(m) for m in models}
        if len(rels) != 1 or None in rels or len(models) < 2:
            return False
        tails = {t.rsplit('.', 1)[1] for t in targets if t.count('.') > 1}
        if len(tails) > 1:
            return False
        # a rule with a default whose candidates are (terms bound to) these role models
        for r in self.doc.disambiguation_rules:
            if r.default is None:
                continue
            hit = set()
            for c in r.candidates:
                t = REF(c.target)
                term = next((x for x in self.doc.glossary if x.name == t), None)
                for b in (term.bindings if term else ()) or ():
                    hit.add(REF(b.target))
                hit.add(t)
            if models <= hit:
                return r.name
        return False

    def bindings_split_by_fact(self, t):
        models = [REF(b.target).rsplit('.', 1)[0] for b in t.bindings]
        homes = [f'{self.p.name}.{m.name}' for m in self.p.models if m.measures]
        for h in homes:
            ok = [m for m in models if m == h or (self.cat._reachable(h, m) and not self.cat._fans_out(h, m)[0])]
            if len(ok) > 1:
                return False
        return True

    def k1_k2_k3(self):
        ph, src, terms, owner, explicit = self.phrase_map()
        rule_of = collections.defaultdict(list)
        for r in self.doc.disambiguation_rules:
            for s in r.phrases:
                rule_of[norm(s)].append(r)
        for s, rs in rule_of.items():
            if len(rs) > 1:
                self.add('K3', s, f'phrase in rules {[r.name for r in rs]}: no rule wins')
        for s, tg in ph.items():
            flat = set().union(*tg)
            if len(flat) < 2 or s in rule_of:
                continue
            ts = owner.get(s, [])
            if len(ts) == 1 and len(ts[0].bindings or ()) == 1:
                continue                               # the glossary term decides
            if len(ts) == 1 and self.bindings_split_by_fact(ts[0]):
                continue                               # each fact reaches exactly one binding without fan-out
            if len(ts) > 1:
                self.add('K1', s, f'owned by several glossary terms {[t.name for t in ts]}')
                continue
            if self.role_rule_covers(flat):
                continue                               # role-playing copies; a rule picks the default role
            self.add('K1', s, f'leads to {sorted(flat)} (from {sorted(set(src[s]))}); no term or rule decides')
        for s, srcs in explicit.items():               # a member synonym that a term gives to something else
            ts = owner.get(s, [])
            mem = [x for x in srcs if not x.startswith('term ')]
            for t in ts:
                tg = {REF(b.target) for b in t.bindings or ()}
                bad = [x for x in mem if tg and x not in tg and not any(x.startswith(g + '.') for g in tg)]
                if bad and not self.role_rule_covers(set(bad) | tg):
                    self.add('K1', s, f'synonym of {bad} but glossary term {t.name} binds it to {sorted(tg)}')
        for s, rs in rule_of.items():
            if any(str(getattr(r.on_ambiguity, 'value', r.on_ambiguity)) == 'ask_user' for r in rs) and explicit.get(s):
                self.add('K2', s, f'rule {[r.name for r in rs]} says ask, but it is an added synonym of {sorted(set(explicit[s]))}')

    def k4(self):
        names = {t.name for t in self.doc.glossary}
        grains = {g.name for c in self.p.calendars for g in c.custom_grains} | {'month', 'week', 'day', 'quarter', 'year'}
        for r in self.doc.disambiguation_rules:
            for c in r.candidates:
                t = REF(c.target)
                if t not in names and t not in grains and not self.exists(t):
                    self.add('K4', r.name, f'candidate {c.alias} -> {t} does not exist')
        for t in self.doc.glossary:
            for b in t.bindings or ():
                if not self.exists(REF(b.target)):
                    self.add('K4', t.name, f'binding {REF(b.target)} does not exist')

    # ---------------------------------------------------------------- exclusions
    def _filter_refs(self, m, depth=0):
        """Every member or column referenced by a measure's definition, its
        filters and (recursively) its inputs."""
        txt = repr(m)
        out = set(re.findall(r"'((?:%s)\.[\w.]+)'" % re.escape(self.p.name), txt)) | set(re.findall(r"column='(\w+)'", txt))
        if depth < 4:
            for r in list(out):
                if r.count('.') >= 2 and self.exists(r) and 'measure' in getattr(self.cat.resolve(r), 'kind', ''):
                    out |= self._filter_refs(self.cat.resolve(r), depth + 1)
        return out

    def _aliases(self, attr):
        out = {attr, attr.rsplit('.', 1)[-1]}
        if attr.count('.') >= 2 and self.exists(attr):
            o = self.cat.resolve(attr)
            if getattr(o, 'predicate', None) is not None:          # a segment: its predicate columns
                out |= set(re.findall(r"column='(\w+)'", repr(o.predicate)))
            if getattr(getattr(o, 'expression', None), 'column', None):
                out.add(o.expression.column)
        return out

    def k5(self):
        by_word = {}
        for path, f in self.members():
            if f.kind in ('base_measure', 'derived_measure', 'ratio_measure') or 'measure' in f.kind:
                for s in [f.name.replace('_', ' '), f.label or ''] + list(f.synonyms or ()):
                    if s:
                        by_word[norm(s)] = (path, f)
        for t in self.doc.glossary:
            for b in t.bindings or ():
                tgt = REF(b.target)
                if self.exists(tgt) and 'measure' in getattr(self.cat.resolve(tgt), 'kind', ''):
                    for s in [t.label, t.name.replace('_', ' ')] + list(t.synonyms or ()):
                        by_word[norm(s)] = (tgt, self.cat.resolve(tgt))
        texts = []
        for path, f in self.members():
            if f.description:
                texts.append((path, f.description, path))
        for t in self.doc.glossary:
            attr = REF(t.bindings[0].target) if t.bindings else None
            texts.append((f'term {t.name}', t.definition or '', attr))
        seen = set()
        for m in self.p.models:                        # physical column descriptions too
            rel = getattr(m.source, 'relation', None)
            if rel is None or REF(rel) in seen:
                continue
            seen.add(REF(rel))
            robj = self.cat.resolve(REF(rel))
            for c in getattr(robj, 'columns', ()) or ():
                if c.description:
                    texts.append((f'{REF(rel)}.{c.name}', c.description, c.name))
        for where, text, attr in texts:
            for mt in re.finditer(r'exclud\w* from ([^.;]+)', text, re.I):
                clause = norm(mt.group(1))
                named = [(w, pf) for w, pf in by_word.items() if re.search(rf'\b{re.escape(w)}\b', clause)]
                vague = re.search(r'\bsuch as\b|\bcounts\b|\btotals\b', clause)
                if not named or vague:
                    self.add('K5', where, f'"excluded from {mt.group(1).strip()}" names no measure (or only examples), so readers cannot tell which measures leave it out')
                    continue
                for w, (mpath, m) in named:
                    refs = self._filter_refs(m)
                    al = self._aliases(attr) if attr else set()
                    if attr and not any(r in al or r.rsplit('.', 1)[-1] in al for r in refs):
                        self.add('K5', where, f'says excluded from {w!r}, but {mpath} has no filter on {attr}')

    def k6(self):
        def unit(x):
            u = getattr(x, 'unit', None) or getattr(getattr(x, 'grain', None), 'unit', None)
            return getattr(u, 'value', u)
        for t in self.doc.glossary:
            if not t.lookback_window:
                continue
            tw = (t.lookback_window.quantity, unit(t.lookback_window))
            for b in t.bindings or ():
                m = self.cat.resolve(REF(b.target)) if self.exists(REF(b.target)) else None
                ws = []
                for x in [m] + [self.cat.resolve(r) for r in self._filter_refs(m) if r.count('.') >= 2 and self.exists(r)]:
                    w = getattr(getattr(x, 'calculation', None), 'window', None)
                    if w is not None:
                        ws.append((w.quantity, unit(w)))
                if not ws:
                    self.add('K6', t.name, f'lookback {tw} but {REF(b.target)} and its inputs have no window')
                elif tw not in ws:
                    self.add('K6', t.name, f'lookback {tw} but {REF(b.target)} uses {sorted(set(ws))}')

    # ---------------------------------------------------------------- calendar
    def k7(self, conn=None):
        for c in self.p.calendars:
            fsm = c.fiscal_year_start_month
            for g in c.custom_grains:
                if g.origin and fsm and g.origin.month not in [((fsm - 1 + k) % 12) + 1 for k in range(0, 12, g.interval.quantity)]:
                    self.add('K7', f'{c.name}.{g.name}', f'origin {g.origin} does not start a period of a year starting in month {fsm}')
        if conn is None:
            return
        for col, key in (('month_label', 'month_start'), ('fiscal_year_label', 'fiscal_year_start'),
                         ('fiscal_quarter_label', 'fiscal_quarter_start')):
            n = conn.execute(f'select count(*) from (select {col} from dim_date group by {col} having count(distinct {key}) > 1)').fetchone()[0]
            n2 = conn.execute(f'select count(*) from (select {key} from dim_date group by {key} having count(distinct {col}) > 1)').fetchone()[0]
            if n or n2:
                self.add('K7', col, f'{n} labels span several periods, {n2} periods carry several labels')
        bad = conn.execute("select count(*) from dim_date where fiscal_year_label != 'FY' || substr(fiscal_year_start,1,4)").fetchone()[0]
        if bad:
            self.add('K7', 'fiscal_year_label', f'{bad} days not named by the fiscal year start year')
        cal = self.p.calendars[0]
        bad = conn.execute(f"select count(*) from dim_date where cast(substr(fiscal_year_start,6,2) as int) != {cal.fiscal_year_start_month}").fetchone()[0]
        if bad:
            self.add('K7', 'fiscal_year_start', f'{bad} days whose fiscal year does not start in month {cal.fiscal_year_start_month}')

    # ---------------------------------------------------------------- access
    def k8(self):
        prs = {p.name: p for p in self.doc.principals}
        attrs = {a.name for a in self.doc.user_attributes}
        had = {REF(av.attribute) for p in self.doc.principals for av in (p.attribute_values or ())}
        shown = collections.defaultdict(set)
        for pol in self.doc.access_policies:
            inc = {REF(x) for x in pol.principals or ()}
            exc = {REF(x) for x in pol.except_principals or ()}
            for x in inc | exc:
                if x not in prs:
                    self.add('K8', pol.name, f'principal {x} does not exist')
            if inc & exc:
                self.add('K8', pol.name, f'{sorted(inc & exc)} both granted and excepted')
            r = pol.rule
            if r.kind == 'row_filter_rule':
                model = self.cat.resolve(REF(pol.applies_to[0]))
                cols = {getattr(getattr(f, 'expression', None), 'column', None) for f in model.fields}
                col = getattr(r.predicate.value, 'column', None)
                if col and col not in cols:
                    self.add('K8', pol.name, f'filter column {col} is not on {REF(pol.applies_to[0])}')
                for b in r.binds or ():
                    up = next((u for u in self.doc.user_attributes if u.name == REF(b)), None) if hasattr(self.doc, 'user_attributes') else None
                    pm = REF(getattr(up, 'binds', None)) if up else None
                    for a in [pm or REF(b)]:
                        if a not in attrs and a not in had:
                            self.add('K8', pol.name, f'parameter {REF(b)} reads attribute {a}, which no principal has')
            if r.kind == 'column_mask_rule':
                for t in r.targets:
                    shown[REF(t)].add((pol.name, frozenset(inc), frozenset(exc)))
        for t, pols in shown.items():
            if len(pols) > 1:
                self.add('K8', t, f'masked by several policies {sorted(p[0] for p in pols)}: check they agree')

    # ---------------------------------------------------------------- units
    def k9(self):
        for path, f in self.members():
            if getattr(f, 'kind', '') != 'base_measure' or f.value is None:
                continue
            col = f.value.column
            unit = (f.unit or '').upper()
            if unit == 'USD' and not col.lower().endswith('_usd'):
                self.add('K9', path, f'unit USD over column {col}, which is not a USD column')
            if col.lower().endswith('_local') and f.unit_field is None:
                self.add('K9', path, f'local-currency column {col} without a row-varying unit')
            if col.lower().endswith('_local') and unit == 'USD':
                self.add('K9', path, f'local-currency column {col} labelled USD')

    # ---------------------------------------------------------------- rollups
    def k10(self):
        grain_of = {"strftime('%y-%m-01'": 'month', "date(": 'day', "'weekday 0'": 'week', "strftime('%y-01-01'": 'year'}
        for pa in self.p.pre_aggregations or ():
            sp = pa.spec
            rel = self.cat.path_of(self.cat.resolve(REF(pa.materialized_as)))
            td = REF(sp.time_dimension)
            col = self.cat.resolve(td).expression.column
            src_rel = self.cat.path_of(self.cat.resolve(REF(self.cat.resolve(td.rsplit('.', 1)[0]).source.relation)))
            edges = [e for e in self.doc.lineage if REF(e.source) == f'{src_rel}.{col}' and REF(e.target).startswith(rel + '.')]
            declared = sp.time_grain.unit.value if hasattr(sp.time_grain, 'unit') else str(sp.time_grain)
            if not edges:
                self.add('K10', pa.name, f'no lineage edge from {src_rel}.{col} into {rel}')
            for e in edges:
                txt = norm(e.expression.text) if e.expression else ''
                g = next((v for k, v in grain_of.items() if k in txt), None)
                if g and g != declared:
                    self.add('K10', pa.name, f'time grain {declared} but lineage {txt} gives {g}')
            for m in sp.measures:
                if not self.exists(REF(m)):
                    self.add('K10', pa.name, f'measure {REF(m)} does not exist')

    def k11(self):
        words = collections.defaultdict(set)
        for t in self.doc.glossary:
            for w in [t.name.replace('_', ' '), t.label, *(t.synonyms or ()), *(t.abbreviations or ())]:
                if w:
                    words[norm(w)].add(t)
        for path, m in self.members():
            if 'measure' not in getattr(m, 'kind', '') or not getattr(m, 'label', None):
                continue
            for t in words.get(norm(m.label), ()):
                if path not in self.term_targets(t):
                    self.add('K11', path, f'label {m.label!r} is a word of glossary term {t.name}, which binds '
                                          f'{sorted(self.term_targets(t))}')

    def run(self, conn=None):
        for k in (self.k1_k2_k3, self.k4, self.k5, self.k6, self.k8, self.k9, self.k10, self.k11):
            k()
        self.k7(conn)
        return self.out


if __name__ == '__main__':
    path = sys.argv[1] if len(sys.argv) > 1 and not sys.argv[1].startswith('-') else str(HERE / 'pharma_full.yaml')
    conn = None
    if '--db' in sys.argv:
        import gen_full
        conn = gen_full.build()
    out = Checker(load_document(open(path).read())).run(conn)
    for code, where, msg in sorted(out):
        print(f'{code:4s} {where}: {msg}')
    print(f'{len(out)} conflicts', dict(collections.Counter(c for c, _, _ in out)))
    sys.exit(1 if out else 0)
