"""Apply row filters and masks at the source, for any SQL.

A verified query states no security of its own. Before any SQL runs, every
read of a physical table is replaced by a secured subquery for the caller:

    dim_customer AS c   ->   (SELECT customer_key, ..., <mask>(contact_email) AS contact_email, ...
                              FROM dim_customer WHERE region IN ('EAST')) AS c

so CTEs, subqueries, SELECT *, quoted names, reuse and set operations all see
only what the caller may see. What each table needs is derived from the
ontology, never stated per query:

* the policy's own model: its predicate; if its table also plays another
  role (ship-to and bill-to are one customer table), OR the rows that the
  caller's allowed facts point to in that role;
* a model whose rows belong to it (many-to-one, one-to-many reversed, or a
  bridge entered from it): its foreign key IN the allowed keys of the parent;
* a table derived from governed data (column lineage): filtered on a column
  whose upstream is a governed key or the policy column; refused if it has none
  (an aggregate across regions would leak totals);
* a fact (a model with measures over time) the filter cannot reach, and any
  table the ontology does not describe: refused. (Stock has no customer, so a
  regional caller is refused stock until access to it is decided.)

Fails closed: anything it cannot secure raises Refused.
"""
from __future__ import annotations

import sqlite3
from typing import Any

import sqlglot
from sqlglot import exp


class Refused(Exception):
    pass


# lineage transformations that copy a value unchanged (a filter on the copy limits the same rows)
COPIES = {"identity", "rename", "cast", "join", "lookup"}


def _lit(v: Any) -> str:
    if v is None:
        return "NULL"
    if isinstance(v, (int, float)) and not isinstance(v, bool):
        return repr(v)
    return "'" + str(v).replace("'", "''") + "'"


class SourceSecurity:
    def __init__(self, rt: Any, principal: str | None, conn: sqlite3.Connection):
        self.rt, self.cat, self.doc, self.conn = rt, rt.cat, rt.doc, conn
        self.principal = principal
        self.unknown = principal is not None and principal not in {p.name for p in self.doc.principals}
        self.applies = rt.policies_for(principal)
        self.where: dict[str, list[str]] = {}      # table -> predicates (ANDed)
        self.masks: dict[str, dict[str, str]] = {}  # table -> column -> expression
        self.role_where: dict[str, list[tuple[str, str, str]]] = {}  # table -> (fact, fk, pk) of its other roles
        self.refused: dict[str, str] = {}           # table -> reason
        self.used: set[str] = set()
        self.applied: set[str] = set()              # policies applied so far, across calls
        self.known = {self.cat.path_of(t).split(".")[-1] for _p, t in self.cat.unstable.objects()
                      if type(t).__name__ in ("Table", "View")}
        for name, pol in self.applies.items():
            kind = pol.rule.kind
            if kind == "row_filter_rule":
                self._row_filter(name, pol)
            elif kind == "column_mask_rule":
                for tbl, col in rt.masked_columns(pol):
                    self.masks.setdefault(tbl, {})[col] = (name, rt._hook_sql("mask", pol, col, principal))

    def _reads(self, sql: str, dialect: str) -> set[tuple[str, str]] | None:
        """(table, column) pairs the SQL reads, stars expanded; None if unknown."""
        from canonical_model.verified import sql_columns
        if not self.masks:
            return set()
        schema = {t: {c: "TEXT" for c in self._cols(t)} for t in self.known}
        got = sql_columns(sql, schema, dialect)
        if got:
            return {(t.lower(), c.lower()) for t, c in got}
        tree = sqlglot.parse_one(sql, read=dialect)          # nothing resolved: fall back to names and stars
        if any(not isinstance(x.parent, exp.Count) for x in tree.find_all(exp.Star)):
            return None
        named = {c.name.lower() for c in tree.find_all(exp.Column)}
        return {(t, c) for t, cols in self.masks.items() for c in cols if c.lower() in named}

    def _transformations(self) -> dict[tuple[str, str, str, str], str]:
        """(up table, up column, down table, down column) -> transformation, from stored lineage edges."""
        out = {}
        for o, _scope, _root in self.cat._holders:
            if type(o).__name__ != "LineageEdge":
                continue
            u, d = o.source.ref.split(".")[-2:], o.target.ref.split(".")[-2:]
            out[(u[0], u[1], d[0], d[1])] = getattr(o.transformation, "value", o.transformation)
        return out

    # ------------------------------------------------------------ row filter
    def _cols(self, table: str) -> list[str]:
        return [r[1] for r in self.conn.execute(f"PRAGMA table_info({table})")]

    def _key_col(self, ref: Any) -> str:
        return self.cat.resolve(self.rt.path(ref.target if hasattr(ref, "target") else ref)).expression.column

    def _row_filter(self, name: str, pol: Any) -> None:
        rt, rels = self.rt, self.doc.projects[0].relationships
        where: dict[str, str] = {}                  # table -> one predicate for this policy
        ent: dict[str, set[str]] = {}               # table -> its columns that carry the governed key
        models = {rt.path(a) for a in pol.applies_to}
        pcol = pol.rule.predicate.value.column
        pred = rt._hook_sql("rls", pol, pcol, self.principal)
        for m in models:
            where[rt.table_of(m)] = pred
            ent.setdefault(rt.table_of(m), set()).add(pcol)
        gov_models = set(models)

        def allowed(table: str, col: str) -> str:
            return f"SELECT {col} FROM {table} WHERE {where[table]}"
        grew = True
        while grew:
            grew = False
            for r in rels:
                a, b, c = rt.path(r.from_model), rt.path(r.to_model), r.cardinality.value
                pairs = []
                if c in ("many_to_one", "one_to_one") and b in gov_models and a not in gov_models:
                    pairs = [(a, b, self._key_col(k.from_key), self._key_col(k.to_key)) for k in r.keys]
                elif c in ("one_to_many", "one_to_one") and a in gov_models and b not in gov_models:
                    pairs = [(b, a, self._key_col(k.to_key), self._key_col(k.from_key)) for k in r.keys]
                elif c == "many_to_many" and r.bridge is not None and a in gov_models:
                    for hop in r.bridge.hops if hasattr(r.bridge, "hops") else r.bridge.path:
                        bm = rt.path(hop.model)
                        if bm not in gov_models:
                            pairs += [(bm, a, self._key_col(k.to_key), self._key_col(k.from_key)) for k in hop.enter_keys]
                for child, parent, fk, pk in pairs[:1]:
                    tc, tp = rt.table_of(child), rt.table_of(parent)
                    ent.setdefault(tp, set()).add(pk)
                    if tc not in where:
                        where[tc] = f"{fk} IN ({allowed(tp, pk)})"
                        ent.setdefault(tc, set()).add(fk)
                    gov_models.add(child)
                    grew = True
        # derived tables: filtered on a column that is a plain copy of a governed key, or refused
        up: dict[str, list[tuple[str, str, str]]] = {}
        for u, d, _via in self.cat.lineage_graph():
            ut, uc = u.split(".")[-2:]
            dt_, dc = d.split(".")[-2:]
            up.setdefault(dt_, []).append((dc, ut, uc))
        how = self._transformations()
        changed = True
        while changed:
            changed = False
            for dtab, cols in up.items():
                if dtab in where or dtab in self.refused:
                    continue
                if not any(ut in where or ut in self.refused for _dc, ut, _uc in cols):
                    continue
                pick = next(((dc, ut, uc) for dc, ut, uc in cols
                             if ut in where and uc in ent.get(ut, ()) and how.get((ut, uc, dtab, dc)) in COPIES), None)
                if pick:
                    dc, ut, uc = pick
                    where[dtab] = f"{dc} IN ({allowed(ut, uc)})"
                    ent.setdefault(dtab, set()).add(dc)
                else:
                    self.refused[dtab] = (f"{name}: {dtab} is derived from governed data and has no column that "
                                          "copies a governed key, so its rows cannot be limited")
                changed = True
        # event facts the filter cannot reach
        for m in self.doc.projects[0].models:
            mp = self.cat.path_of(m)
            t = rt.table_of(mp)
            if t in where or t in self.refused:
                continue
            if m.measures and (getattr(m, "default_time_dimension", None) is not None
                               or any(getattr(x, "agg_time_dimension", None) for x in m.measures)):
                self.refused[t] = (f"{name}: {mp} reaches {sorted(models)} only through to-many joins, "
                                   "so its rows cannot be limited")
        # a table the ontology describes but no model or lineage ties to anything: it could hold governed rows
        modelled = {rt.table_of(self.cat.path_of(m)) for m in self.doc.projects[0].models}
        derived = set(up)
        for t in self.known:
            if t not in where and t not in self.refused and t not in modelled and t not in derived:
                self.refused[t] = f"{name}: {t} is not modelled, so it is unknown whether it holds rows {name} limits"
        # a table that also plays another role (dim_customer is ship-to AND bill-to): the policy limits its
        # rows in the governed role. A read joined to an allowed fact through the other role's key (bill-to)
        # also sees the rows those facts point to, so "by bill-to region" keeps every order shipped into the
        # caller's region; any other read stays limited (see secure).
        for m in models:
            t = rt.table_of(m)
            for other in self.doc.projects[0].models:
                op = rt.path(self.cat.path_of(other))
                if op in gov_models or rt.table_of(op) != t:
                    continue
                for r in rels:
                    a, b = rt.path(r.from_model), rt.path(r.to_model)
                    if b == op and a in gov_models and r.cardinality.value in ("many_to_one", "one_to_one") \
                            and rt.table_of(a) in where:
                        for k in r.keys:
                            role = (rt.table_of(a), self._key_col(k.from_key), self._key_col(k.to_key))
                            if role not in self.role_where.setdefault(t, []):
                                self.role_where[t].append(role)
        for t, p in where.items():
            self.where.setdefault(t, []).append(p)
        self.used.add(name)

    def _role_extra(self, t: Any, name: str, tree: Any) -> list[str]:
        """Extra predicates for this read of ``name`` when the SQL equates its
        key with another role's key (b.customer_key = l.bill_to_customer_key),
        in an ON or a WHERE, also through a CTE or subquery that holds the
        read. Each extra admits only the rows that facts passing EVERY policy
        on the fact table point to, so at worst a loose match shows rows the
        caller's allowed facts point to anyway."""
        opts = self.role_where.get(name)
        if not opts:
            return []
        quals = {t.alias_or_name.lower()}
        node = t.parent
        while node is not None:
            if isinstance(node, (exp.CTE, exp.Subquery)) and node.alias_or_name:
                quals.add(node.alias_or_name.lower())
            node = node.parent
        own = t.find_ancestor(exp.Select)
        out, pairs = [], []
        bare = lambda e: e.this if isinstance(e, (exp.Cast, exp.TryCast, exp.Paren)) else e   # CAST(l.fk AS INT)
        for eq in tree.find_all(exp.EQ, exp.Is, exp.NullSafeEQ):
            a, b = bare(eq.this), bare(eq.expression)
            if isinstance(a, exp.Column) and isinstance(b, exp.Column):
                pairs += [(a, b), (b, a)]
        for i in tree.find_all(exp.In):            # b.customer_key IN (SELECT bill_to_customer_key FROM ...)
            q = i.args.get("query")
            q = q.this if isinstance(q, exp.Subquery) else q
            if isinstance(i.this, exp.Column) and isinstance(q, exp.Select):
                pairs += [p for c in q.expressions if isinstance(c, exp.Column) for p in ((i.this, c), (c, i.this))]
        for x, y in pairs:
            mine = x.table.lower() in quals if x.table else x.find_ancestor(exp.Select) is own
            for fact, fk, pk in opts:
                if mine and x.name.lower() == pk.lower() and y.name.lower() == fk.lower():
                    preds = " AND ".join(f"({p})" for p in self.where.get(fact, [])) or "1=1"
                    extra = f"{pk} IN (SELECT {fk} FROM {fact} WHERE {preds})"
                    if extra not in out:
                        out.append(extra)
        return out

    # -------------------------------------------------------------- rewrite
    def secure(self, sql: str, dialect: str = "sqlite") -> str:
        try:
            tree = sqlglot.parse_one(sql, read=dialect)
        except Exception as e:                       # noqa: BLE001 - unreadable SQL is not run
            raise Refused(f"the SQL cannot be read: {e}") from None
        if not isinstance(tree, (exp.Select, exp.Union, exp.Except, exp.Intersect)) or \
                any(True for _ in tree.find_all(exp.Insert, exp.Update, exp.Delete, exp.Create, exp.Drop, exp.Command)):
            raise Refused("only a read (SELECT) may run")
        if self.unknown:
            raise Refused(f"{self.principal!r} is not a known principal")
        if not self.applies:
            return sql
        ctes = {c.alias_or_name.lower() for c in tree.find_all(exp.CTE)}
        shadow = sorted(ctes & self.known)
        if shadow:     # the filters name real tables; a step named like one would be read in their place
            raise Refused(f"a step is named like the table {shadow[0]}; rename it")
        applied: set[str] = set()
        reads = self._reads(sql, dialect)
        for t in list(tree.find_all(exp.Table)):
            name = t.name.lower()
            if name in ctes and not t.args.get("db"):
                if name in self.known:
                    raise Refused(f"a step is named like the table {name}; rename it")
                continue
            if name not in self.known:
                if self.where:
                    raise Refused(f"{name} is not described in the ontology, so the row filter cannot be applied")
                continue
            if name in self.refused:
                raise Refused(self.refused[name])
            preds = self.where.get(name, [])
            role = self._role_extra(t, name, tree)
            if role and preds:
                preds = [" OR ".join([f"({' AND '.join(f'({p})' for p in preds)})"] + role)]
            masks = self.masks.get(name, {})
            if not preds and not masks:
                continue
            cols = []
            for c in self._cols(name):
                if c in masks:
                    cols.append(f"{masks[c][1]} AS {c}")
                    if reads is None or (name, c.lower()) in reads:   # the mask matters only where it is read
                        applied.add(masks[c][0])
                else:
                    cols.append(c)
            sub = f"SELECT {', '.join(cols)} FROM {name}" + (f" WHERE {' AND '.join(f'({p})' for p in preds)}" if preds else "")
            alias = t.alias_or_name
            node = exp.Subquery(this=sqlglot.parse_one(sub, read=dialect), alias=exp.TableAlias(this=exp.to_identifier(alias)))
            t.replace(node)
            if preds:
                applied |= self.used
        self.applied |= applied
        return tree.sql(dialect=dialect)
