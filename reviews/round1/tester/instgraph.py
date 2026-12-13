"""Instance-graph builder and checker for the CAM v1.0 query module.
Builds objects (class + attributes) and links for each SQL query, checks them against
model.yaml, and records misfits. Reads corpus files only; executes nothing from them.
Usage: python3 -I instgraph.py  (writes results.json and summary.json next to this file)"""
import json, re, sys, os, collections, traceback
import yaml
import sqlglot
import sqlglot.expressions as e

HERE = os.path.dirname(os.path.abspath(__file__))
MODEL = yaml.safe_load(open("/root/rounds/r1/model.yaml"))
C, I, V = MODEL["classes"], MODEL["interfaces"], MODEL["value_types"]
LINKS = {l["name"]: l for l in MODEL["links"]}
REQ_CARDS = {"1", "1..n", "2..n"}

def ancestors(c):
    out = []
    while c:
        out.append(c); c = C[c].get("extends")
    return out
ANC = {c: ancestors(c) for c in C}
def is_sub(c, parent): return parent in ANC.get(c, [])

def props_of(c):
    P = {}
    for a in reversed(ANC[c]):
        for i in C[a].get("implements", []) or []:
            P.update(I[i].get("properties") or {})
        P.update(C[a].get("properties") or {})
    return P
PROPS = {c: props_of(c) for c in C}

def card_range(card):
    lo, _, hi = card.partition("..")
    if not hi: hi = lo
    return int(lo), (10**9 if hi == "n" else int(hi))

# ----------------------------------------------------------------- graph
class Graph:
    def __init__(self, qid):
        self.qid = qid; self.objs = {}; self.links = []; self.mis = []; self.rules = []
        self.n = 0; self.meta = {}; self.node2obj = {}; self.dtypes = {}
        self.out = collections.defaultdict(list); self.resolved = {}; self.forced_names = 0
    def new(self, cls, node=None, ctx=None, stub=False, **attrs):
        assert cls in C, cls
        self.n += 1
        oid = f"{cls}#{self.n}"
        a = {}
        for pn, p in PROPS[cls].items():
            if "default" in p: a[pn] = p["default"]
        a["id"] = oid
        if "name" not in attrs or attrs.get("name") in (None, ""):
            a["name"] = f"{cls.lower()}_{self.n}"   # Describable.name is card 1 on every object
            if not stub: self.forced_names += 1
        a.update({k: v for k, v in attrs.items() if v is not None})
        self.objs[oid] = {"cls": cls, "a": a}
        self.meta[oid] = {"ctx": ctx, "stub": stub, "sql": (snip(node) if node is not None else None)}
        if node is not None and is_sub(cls, "Expression"): self.node2obj.setdefault(id(node), oid)
        return oid
    def link(self, name, a, b):
        self.links.append((name, a, b)); self.out[(name, a)].append(b)
        if name == "resolves_through": self.resolved[a] = b
    def outs(self, name, a): return self.out.get((name, a), [])
    def misfit(self, kind, detail="", node=None, sql=None):
        self.mis.append({"kind": kind, "detail": detail, "sql": sql or (snip(node) if node is not None else "")})
    def rule(self, rid, detail="", node=None):
        self.rules.append({"rule": rid, "detail": detail, "sql": snip(node) if node is not None else ""})
    def dtype(self, family, native=None):
        key = (family, native)
        if key not in self.dtypes:
            self.dtypes[key] = self.new("DataType", family=family, native_name=native, stub=True)
        return self.dtypes[key]

def snip(node, n=140):
    try: s = node.sql() if isinstance(node, e.Expression) else str(node)
    except Exception: s = str(node)
    s = re.sub(r"\s+", " ", s)
    return s if len(s) <= n else s[:n] + "..."

# ----------------------------------------------------------------- scopes
class Scope:
    def __init__(self, parent, block_oid):
        self.parent = parent; self.block = block_oid
        self.refs = {}          # alias/name(lower) -> ref oid
        self.ref_rel = {}       # ref oid -> relation oid
        self.ref_tab = {}       # ref oid -> table name (lower) for stubs
        self.ref_cols = {}      # ref oid -> set of known column names (lower) or None
        self.order = []         # ref oids in position order
        self.alias_nodes = {}; self.item_exprs = []; self.ctes = {}
    def chain(self):
        s = self
        while s: yield s; s = s.parent

TPC_PREFIX = {"lineitem": "l", "orders": "o", "customer": "c", "part": "p", "supplier": "s", "partsupp": "ps", "nation": "n", "region": "r",
              "store_sales": "ss", "store_returns": "sr", "catalog_sales": "cs", "catalog_returns": "cr", "web_sales": "ws", "web_returns": "wr",
              "date_dim": "d", "time_dim": "t", "item": "i", "customer_address": "ca", "customer_demographics": "cd", "household_demographics": "hd",
              "income_band": "ib", "inventory": "inv", "warehouse": "w", "promotion": "p", "ship_mode": "sm", "reason": "r", "store": "s",
              "call_center": "cc", "catalog_page": "cp", "web_page": "wp", "web_site": "web"}

AGG_MAP = {"Sum": "sum", "Count": "count", "ApproxDistinct": "approx_count_distinct", "Avg": "avg", "Min": "min", "Max": "max",
           "Median": "median", "Quantile": "percentile", "PercentileCont": "percentile", "PercentileDisc": "percentile", "ApproxQuantile": "percentile",
           "Stddev": "stddev", "StddevSamp": "stddev", "StddevPop": "stddev", "Variance": "variance", "VariancePop": "variance",
           "First": "first", "FirstValue": "first", "Last": "last", "LastValue": "last", "AnyValue": "any_value", "ArrayAgg": "array_agg",
           "GroupConcat": "string_agg", "StringAgg": "string_agg", "LogicalAnd": "bool_and", "LogicalOr": "bool_or"}
ANON_AGG = {"total": None, "json_group_array": None, "json_group_object": None, "bit_and": None, "bit_or": None, "mode": None,
            "listagg": "string_agg", "every": "bool_and", "count_big": "count", "stdev": "stddev", "var": "variance", "group_concat": "string_agg"}
WINDOW_ONLY = (e.RowNumber, e.Rank, e.DenseRank, e.NthValue, e.Lag, e.Lead, e.PercentRank, e.CumeDist, e.Ntile) if hasattr(e, "Ntile") else (e.RowNumber, e.Rank, e.DenseRank, e.NthValue, e.Lag, e.Lead, e.PercentRank, e.CumeDist)
OPS = {e.Add: "+", e.Sub: "-", e.Mul: "*", e.Div: "/", e.Mod: "%", e.DPipe: "||", e.IntDiv: "DIV", e.BitwiseAnd: "&", e.BitwiseOr: "|",
       e.BitwiseXor: "^", e.BitwiseLeftShift: "<<", e.BitwiseRightShift: ">>", e.Neg: "neg", e.BitwiseNot: "~"}
CMP = {e.EQ: "eq", e.NEQ: "neq", e.GT: "gt", e.GTE: "gte", e.LT: "lt", e.LTE: "lte"}
NEG_OP = {"like": "not_like", "in": "not_in", "between": "not_between", "is_null": "is_not_null", "exists": "not_exists"}

def unparen(n):
    while isinstance(n, e.Paren) and not isinstance(n.this, (e.Select, e.SetOperation)): n = n.this
    return n
def is_agg_node(n):
    if isinstance(n, e.AggFunc) and not isinstance(n, WINDOW_ONLY + (e.Grouping,)): return True
    return isinstance(n, e.Anonymous) and str(n.this).lower() in ANON_AGG
def walk_local(node):
    """Yield descendants of node, not entering nested queries."""
    stack = [node]
    while stack:
        n = stack.pop(); yield n
        for ch in n.iter_expressions():
            if isinstance(ch, (e.Select, e.SetOperation, e.Subquery)) and ch is not node: continue
            stack.append(ch)
def has_local(node, pred, skip_window=False):
    stack = [node]
    while stack:
        n = stack.pop()
        if pred(n): return True
        if skip_window and isinstance(n, e.Window): continue
        for ch in n.iter_expressions():
            if isinstance(ch, (e.Select, e.SetOperation, e.Subquery)): continue
            stack.append(ch)
    return False
def has_agg(n):
    stack = [n]
    while stack:
        x = stack.pop()
        if isinstance(x, e.Window):
            f = x.this
            while isinstance(f, (e.Filter, e.IgnoreNulls, e.RespectNulls, e.WithinGroup)): f = f.this
            stack.extend(ch for ch in f.iter_expressions())
            stack.extend(ch for k, ch in x.args.items() if k != "this" and isinstance(ch, e.Expression))
            stack.extend(ch for ch in (x.args.get("partition_by") or []))
            continue
        if is_agg_node(x): return True
        for ch in x.iter_expressions():
            if isinstance(ch, (e.Select, e.SetOperation, e.Subquery)): continue
            stack.append(ch)
    return False
def has_win(n): return has_local(n, lambda x: isinstance(x, e.Window))
def norm(n):
    try: return n.sql().lower()
    except Exception: return str(n)

# ----------------------------------------------------------------- decomposer
class Decomposer:
    def __init__(self, item):
        self.item = item; self.g = Graph(item["id"]); self.dialect = item["dialect"]
        self.tables = {}   # table qualified name -> stub oid
        self.qcols = collections.defaultdict(set)   # table name -> qualified cols seen
        self.source = item["source"]; self.block_scope = {}; self.join_of_ref = {}; self.kp_refs = {}

    # ---------- catalog stubs (physical chain is stubbed: no catalog in a SQL corpus)
    def stub_table(self, tnode):
        q = ".".join(p for p in [tnode.catalog, tnode.db, tnode.name] if p).lower()
        if q not in self.tables:
            self.tables[q] = self.g.new("Table", tnode, stub=True, name=tnode.name, qualified_name=q)
        return self.tables[q]

    def precollect(self, tree):
        alias2tab = {}
        for t in tree.find_all(e.Table):
            if isinstance(t.this, e.Identifier):
                alias2tab[(t.alias_or_name or "").lower()] = t.name.lower()
        for c in tree.find_all(e.Column):
            if c.table and c.table.lower() in alias2tab:
                self.qcols[alias2tab[c.table.lower()]].add(c.name.lower())

    # ---------- query
    def run(self, tree):
        g = self.g
        self.precollect(tree)
        stype, qnode = "select", tree
        if isinstance(tree, e.Insert):
            stype = "insert_select"; qnode = tree.expression
            g.misfit("statement_target_unheld", "INSERT target relation and column list have no link from Query", tree.this)
        elif isinstance(tree, e.Create):
            stype = "create_view" if str(tree.args.get("kind", "")).upper() == "VIEW" else "create_table_as"; qnode = tree.expression
            g.misfit("statement_target_unheld", "CREATE ... AS target has no link from Query", tree.this)
        elif isinstance(tree, (e.Update, e.Delete, e.Merge)):
            stype = type(tree).__name__.lower(); qnode = None
            g.misfit("dml_statement_unheld", f"{stype.upper()}: target, SET assignments, MERGE WHEN branches have no classes; Query has_root (card 1) needs a QueryExpression", tree)
            return g.new("Query", tree, sql_text=self.item["sql"], dialect=self.dialect or "sqlglot", statement_type=stype)
        q = g.new("Query", tree, sql_text=self.item["sql"], dialect=self.dialect or "sqlglot", statement_type=stype)
        if not isinstance(qnode, (e.Select, e.SetOperation, e.Subquery, e.Paren)):
            if isinstance(qnode, e.Values):
                g.misfit("values_statement_no_query_expression", "VALUES as a statement body is a ValuesRelation, not a QueryExpression; has_root needs a QueryExpression", qnode)
            else:
                g.misfit("statement_body_unheld", type(qnode).__name__, qnode)
            return q
        root = self.qe(qnode, "root", 0, None, {})
        g.link("has_root", q, root)
        return q

    def qe(self, node, role, depth, scope, ctes):
        """Build a QueryExpression for node; returns its oid."""
        g = self.g
        while isinstance(node, e.Paren): node = node.this
        wrapper_mods = None
        if isinstance(node, e.Subquery):
            inner = node.this
            # (SELECT ...) ORDER BY/LIMIT on the parenthesis, or With attached to subquery
            wrapper_mods = node
            node = unparen(inner)
            while isinstance(node, (e.Subquery, e.Paren)): node = node.this
        if isinstance(node, e.SetOperation):
            oid = self.setop(node, role, depth, scope, ctes)
        elif isinstance(node, e.Select):
            oid = self.block(node, role, depth, scope, ctes)
        else:
            g.misfit("query_expression_unmapped", type(node).__name__, node)
            oid = g.new("QueryBlock", node, role=role, nesting_depth=depth, is_aggregating=False, grouping_mode="none")
        if wrapper_mods is not None:
            for k in ("order", "limit", "offset"):
                if wrapper_mods.args.get(k) is not None:
                    self.order_limit_for(oid, wrapper_mods, self.block_scope.get(oid, scope))
                    break
            if wrapper_mods.args.get("with_") is not None:
                self.ctes(wrapper_mods.args["with_"], oid, depth, scope, dict(ctes))
        return oid

    def ctes(self, wnode, owner, depth, scope, ctes):
        g = self.g
        rec = bool(wnode.args.get("recursive"))
        for k in ("search", "cycle", "udfs"):
            if wnode.args.get(k): g.misfit(f"unheld_with_arg:{k}", "", wnode)
        for cte in wnode.expressions:
            name = cte.alias_or_name.lower()
            cols = [c.name for c in (cte.args.get("alias").columns if cte.args.get("alias") else [])]
            mh = cte.args.get("materialized")
            coid = g.new("CommonTableExpression", cte, name=cte.alias_or_name, is_recursive=rec, column_aliases=cols or None,
                         materialization_hint=("materialized" if mh else ("not_materialized" if mh is False else None)))
            g.link("defines_cte", owner, coid)
            if rec: ctes[name] = coid
            body = self.qe(cte.this, "cte_body", depth + 1, scope, ctes)
            g.link("cte_body", coid, body)
            ctes[name] = coid
            self.link_output_fields(coid, body)
        return ctes

    def leftmost_block(self, qe_oid):
        o = self.g.objs[qe_oid]
        while o["cls"] == "SetOperation":
            ops = self.g.outs("operand", qe_oid)
            if not ops: return None
            qe_oid = ops[0]; o = self.g.objs[qe_oid]
        return qe_oid
    def block_outcols(self, block_oid):
        g = self.g
        items = g.outs("has_select_item", block_oid)
        out = []
        for it in items:
            out += g.outs("produces", it)
        return out
    def link_output_fields(self, rel_oid, body_oid):
        lb = self.leftmost_block(body_oid)
        cols = self.block_outcols(lb) if lb else []
        for c in cols: self.g.link("has_field", rel_oid, c)
        return cols

    def setop(self, node, role, depth, scope, ctes):
        g = self.g
        base = {e.Union: "union", e.Intersect: "intersect", e.Except: "except"}[type(node)]
        distinct = node.args.get("distinct")
        op = base if distinct is not False else base + "_all"
        oid = g.new("SetOperation", node, role=role, nesting_depth=depth, operator=op,
                    by_name=bool(node.args.get("by_name")) or None)
        for k in ("side", "kind", "on"):
            if node.args.get(k): g.misfit(f"unheld_setop_arg:{k}", "set operation modifier (e.g. BY NAME ON / LEFT / CORRESPONDING) has no attribute", node)
        ctes = dict(ctes)
        if node.args.get("with_") is not None:
            self.ctes(node.args["with_"], oid, depth, scope, ctes)
        g.misfit("set_operation_output_columns_unheld", "SetOperation has no OutputColumns: its result columns (names from operand 1, values from every operand) have no owner, and output_lineage (card 1) can name only one operand's expression", node)
        ops = []
        for side in (node.this, node.expression):
            o = self.qe(side, "set_operand", depth + 1, scope, ctes)
            g.link("operand", oid, o); ops.append(o)
        self.order_limit_for(oid, node, scope)
        # V18
        counts = []
        for o in ops:
            lb = self.leftmost_block(o)
            if lb is None: counts.append(None); continue
            items = g.outs("has_select_item", lb)
            if any(g.objs[i]["a"].get("item_kind") == "star" for i in items): counts.append(None)
            else: counts.append(len(items))
        if None not in counts and len(set(counts)) > 1:
            g.rule("V18", f"operand column counts {counts}", node)
        return oid

    # ---------- query block
    HANDLED_SELECT = {"with_", "expressions", "distinct", "from_", "joins", "where", "group", "having", "qualify", "order", "limit", "offset", "windows", "connect", "hint", "kind"}
    def block(self, sel, role, depth, parent_scope, ctes):
        g = self.g
        oid = g.new("QueryBlock", sel, role=role, nesting_depth=depth, is_aggregating=False, grouping_mode="none",
                    is_distinct=bool(sel.args.get("distinct")))
        ctes = dict(ctes)
        if sel.args.get("with_") is not None:
            self.ctes(sel.args["with_"], oid, depth, parent_scope, ctes)
        sc = Scope(parent_scope, oid)
        sc.ctes = ctes; self.block_scope[oid] = sc
        for k, v in sel.args.items():
            if v in (None, [], False) or k in self.HANDLED_SELECT: continue
            g.misfit(f"unheld_clause:{k}", "SELECT clause with no class or attribute", v if isinstance(v, e.Expression) else None, sql=None if isinstance(v, e.Expression) else str(v)[:120])
        if sel.args.get("kind"): g.misfit("unheld_clause:select_as_kind", "SELECT AS STRUCT/VALUE", sel)
        if sel.args.get("hint"): g.misfit("unheld_clause:query_hint", "query-level optimizer hint (RelationReference.hints is per reference)", sel.args["hint"])
        # FROM and joins
        pos = [0]
        frm = sel.args.get("from_")
        if frm is not None:
            self.source_ref(frm.this, oid, sc, pos, depth, ctes)
        for j in sel.args.get("joins") or []:
            self.join(j, oid, sc, pos, depth, ctes)
        # select items (before filters so aliases resolve)
        aggregating = bool(sel.args.get("group")) or any(has_agg(x) for x in sel.expressions) or (sel.args.get("having") is not None)
        sel_items = []
        for i, x in enumerate(sel.expressions):
            sel_items.append(self.select_item(x, i, oid, sc, aggregating, depth))
        # where
        w = sel.args.get("where")
        if w is not None:
            f = g.new("Filter", w, stage="row", clause="where", is_pre_aggregation=True)
            g.link("has_filter", oid, f)
            p = self.pred(w.this, sc, depth)
            g.link("filter_predicate", f, p)
            if has_agg(w.this) or has_win(w.this): g.rule("V01", "WHERE holds an aggregate or window", w)
            self.implicit_keys(w.this, oid, sc)
        # group by
        grp = sel.args.get("group")
        mode = "none"
        gkeys = []
        if grp is not None:
            mode, gkeys = self.grouping(grp, oid, sc, sel, depth)
        g.objs[oid]["a"]["grouping_mode"] = mode
        hv = sel.args.get("having")
        if hv is not None:
            f = g.new("Filter", hv, stage="group", clause="having", is_pre_aggregation=False)
            g.link("has_filter", oid, f)
            g.link("filter_predicate", f, self.pred(hv.this, sc, depth))
            alias_aggs = {a for a, x in sc.alias_nodes.items() if has_agg(x)}
            refs_alias = any(isinstance(c, e.Column) and not c.table and c.name.lower() in alias_aggs for c in walk_local(hv.this))
            if not has_agg(hv.this) and not refs_alias: g.rule("V02", "HAVING without aggregate", hv)
        qu = sel.args.get("qualify")
        if qu is not None:
            f = g.new("Filter", qu, stage="window", clause="qualify", is_pre_aggregation=False)
            g.link("has_filter", oid, f)
            g.link("filter_predicate", f, self.pred(qu.this, sc, depth))
            win_alias = {a for a, x in sc.alias_nodes.items() if has_win(x)}
            if not has_win(qu.this) and not any(isinstance(c, e.Column) and c.name.lower() in win_alias for c in walk_local(qu.this)):
                g.rule("V03", "QUALIFY without window", qu)
        if sel.args.get("windows"):
            for wd in sel.args["windows"]:
                g.misfit("named_window_definition_unheld", "WINDOW w AS (...) defines a window spec; named_window points at WindowCall, which is a call, not a spec; no class holds partition/order/frame without a call", wd)
        if sel.args.get("connect") is not None:
            h = g.new("HierarchicalClause", sel.args["connect"])
            g.link("has_hierarchical_clause", oid, h)
            g.misfit("hierarchical_predicates_unheld", "START WITH / CONNECT BY predicates and PRIOR have no link from HierarchicalClause; Filter.stage has no connect_by stage", sel.args["connect"])
        if sel.args.get("distinct") is not None and sel.args["distinct"].args.get("on") is not None:
            on = sel.args["distinct"].args["on"]
            refs = [self.resolve_or_expr(x, sc, depth, "distinct_on") for x in (on.expressions if isinstance(on, e.Tuple) else [on])]
            g.objs[oid]["a"]["distinct_on"] = refs
        is_agg = aggregating or mode != "none"
        g.objs[oid]["a"]["is_aggregating"] = is_agg
        # item kinds + V04
        for (it, x) in sel_items:
            self.classify_item(it, x, is_agg, sc)
        if is_agg:
            self.v04(sel, gkeys)
        self.order_limit_for(oid, sel, sc)
        # V05 on connectivity of the reference graph; keys of a comma join may sit on a later Join
        adj = collections.defaultdict(set)
        for jo in g.outs("has_join", oid):
            for kp in g.outs("join_key", jo):
                a_, b_ = self.kp_refs.get(kp, (set(), set()))
                for x in a_:
                    for y in b_: adj[x].add(y); adj[y].add(x)
        for jo in g.outs("has_join", oid):
            o = g.objs[jo]["a"]
            if o["syntax"] in ("comma", "cross_join", "join_on") and not g.outs("join_key", jo) and not g.outs("join_condition", jo):
                r_ = g.outs("join_right", jo)[0]
                seen, stack = {r_}, [r_]
                while stack:
                    x = stack.pop()
                    for y in adj[x]:
                        if y not in seen: seen.add(y); stack.append(y)
                earlier = {r for r in sc.order if g.objs[r]["a"]["position"] < g.objs[r_]["a"]["position"]}
                if seen & earlier:
                    g.misfit("comma_join_key_on_later_join", "the WHERE key that connects this comma-joined reference involves a later reference, so it sits on a later Join; this Join looks cartesian although the query is not (Join assumes FROM order is join order)", None, sql=f"{o['syntax']} join #{o['position']}")
                else:
                    g.rule("V05", "comma/cross join with no key to any earlier reference", sel)
        # V08 self-join
        rels = collections.Counter(sc.ref_rel[r] for r in sc.order)
        for rel, cnt in rels.items():
            if cnt > 1 and g.objs[rel]["cls"] == "Table":
                refs = [r for r in sc.order if sc.ref_rel[r] == rel]
                aliases = [g.objs[r]["a"].get("alias") for r in refs]
                if len(set(aliases)) < len(aliases) or None in aliases:
                    g.rule("V08", f"self-join of {g.objs[rel]['a']['name']} without distinct aliases", sel)
                g.rule("V08_role", f"self-join of {g.objs[rel]['a']['name']}: role_name never set by SQL", sel)
        return oid

    # ---------- sources
    def source_ref(self, node, block, sc, pos, depth, ctes):
        g = self.g
        if isinstance(node, e.Subquery):
            inner = node.this
            while isinstance(inner, e.Paren): inner = inner.this
            if isinstance(inner, e.Subquery) and not inner.alias and isinstance(inner.this, e.Table) and inner.this.args.get("joins"): inner = inner.this
            if isinstance(inner, e.Table) and not inner.args.get("joins") and not node.alias:
                return self.source_ref(inner, block, sc, pos, depth, ctes)
            if isinstance(inner, e.Table) and inner.args.get("joins"):
                g.misfit("parenthesized_join_group", "(a JOIN b ON ...) as one join operand: join_right must be a single RelationReference; forced flattening", node)
                return self.source_ref(inner, block, sc, pos, depth, ctes)
        pending = []
        alias = None
        al = node.args.get("alias") if isinstance(node, e.Expression) else None
        if isinstance(al, e.TableAlias): alias = al.name or None
        elif al is not None and not isinstance(node, e.Table): alias = str(al)
        if isinstance(node, e.Table) and node.alias: alias = node.alias
        colaliases = [c.name for c in al.columns] if isinstance(al, e.TableAlias) and al.columns else []
        ref = g.new("RelationReference", node, alias=alias, position=pos[0])
        pos[0] += 1
        g.link("has_source", block, ref)
        rel = None; tname = None
        if isinstance(node, e.Table) and isinstance(node.this, e.Identifier):
            tname = node.name.lower()
            if not node.db and tname in ctes: rel = ctes[tname]
            else: rel = self.stub_table(node)
            for k, v in node.args.items():
                if v in (None, [], False) or k in ("this", "alias", "db", "catalog", "joins", "pivots", "hints", "sample", "version", "system_time"): continue
                g.misfit(f"unheld_table_arg:{k}", "table reference modifier with no attribute", node)
            if node.args.get("sample"): g.objs[ref]["a"]["sample_clause"] = snip(node.args["sample"])
            if node.args.get("hints"): g.objs[ref]["a"]["hints"] = [snip(h) for h in node.args["hints"]]
            if node.args.get("version") or node.args.get("system_time"): g.objs[ref]["a"]["time_travel"] = snip(node.args.get("version") or node.args.get("system_time"))
            if colaliases: g.misfit("reference_column_aliases_unheld", "t AS x(a, b): RelationReference has no column alias list", node)
            if node.args.get("joins"):
                g.misfit("parenthesized_join_group", "(a JOIN b ON ...) as one join operand: join_right must be a single RelationReference; forced flattening", node)
                pending = list(node.args["joins"])
        elif isinstance(node, e.Table) and isinstance(node.this, e.Dot):
            rel = self.stub_table(node); tname = node.name.lower() if node.name else None
        elif isinstance(node, e.Table) and isinstance(node.this, e.Func):
            rel = g.new("TableFunctionCall", node.this, name=(node.this.sql_name() if hasattr(node.this, "sql_name") else type(node.this).__name__))
            g.misfit("table_function_arguments_unheld", "TableFunctionCall has no link to its arguments or FunctionDefinition", node.this)
        elif isinstance(node, e.Subquery):
            inner = unparen(node.this)
            if isinstance(inner, (e.Values,)):
                return self.values_ref(inner, ref, sc, alias, block)
            rel = g.new("DerivedTable", node, name=alias or f"derived_{g.n}")
            body = self.qe(node, "derived_table", depth + 1, self.scope_for_derived(sc), ctes)
            g.link("derived_body", rel, body)
            self.link_output_fields(rel, body)
            if colaliases: g.misfit("derived_column_aliases_unheld", "(SELECT ...) AS t(a, b): DerivedTable has no column_aliases (CTE has)", node)
            if node.args.get("pivots"): g.objs[ref]["a"]["pivot"] = " ".join(snip(p) for p in node.args["pivots"])
        elif isinstance(node, e.Lateral):
            inner = node.this
            if isinstance(inner, e.Subquery):
                rel = g.new("LateralSubquery", node, name=alias or f"lateral_{g.n}")
                body = self.qe(inner, "lateral", depth + 1, sc, ctes)
                g.link("lateral_body", rel, body)
                self.link_output_fields(rel, body)
            else:
                rel = g.new("UnnestRelation" if isinstance(inner, (e.Explode, e.Unnest)) else "TableFunctionCall", node, name=alias or "lateral_fn")
                g.misfit("unnest_or_function_argument_unheld", "LATERAL function/VIEW EXPLODE: relation has no link to the expression it expands", node)
        elif isinstance(node, e.Unnest):
            rel = g.new("UnnestRelation", node, name=alias or "unnest", with_ordinality=bool(node.args.get("offset")) or None)
            g.misfit("unnest_or_function_argument_unheld", "UnnestRelation has no link to the array/map expression it expands", node)
        elif isinstance(node, e.Values):
            return self.values_ref(node, ref, sc, alias, block)
        else:
            rel = g.new("TableFunctionCall", node, name=type(node).__name__)
            g.misfit("source_unmapped", type(node).__name__, node)
        g.link("refers_to", ref, rel)
        key = (alias or tname or g.objs[rel]["a"]["name"] or "").lower()
        sc.refs[key] = ref; sc.ref_rel[ref] = rel; sc.ref_tab[ref] = tname; sc.order.append(ref)
        if tname and alias: sc.refs.setdefault(tname, ref)
        # pivots on table
        if isinstance(node, e.Table) and node.args.get("pivots"):
            g.objs[ref]["a"]["pivot"] = " ".join(snip(p) for p in node.args["pivots"])
            g.misfit("pivot_as_text", "PIVOT/UNPIVOT kept as text: its aggregates, IN list and output columns are not objects", node)
        for j in pending:
            self.join(j, block, sc, pos, depth, ctes)
        return ref

    def scope_for_derived(self, sc):
        # a derived table may not see sibling references (except LATERAL); it sees outer scopes
        return sc.parent

    def values_ref(self, vnode, ref, sc, alias, block):
        g = self.g
        rel = g.new("ValuesRelation", vnode, name=alias or "values")
        g.link("refers_to", ref, rel)
        g.misfit("values_rows_unheld", "ValuesRelation has no link to its row tuples or literals", vnode)
        width = len(vnode.expressions[0].expressions) if vnode.expressions and isinstance(vnode.expressions[0], e.Tuple) else 1
        for i in range(width):
            oc = g.new("OutputColumn", None, is_aggregated=False, data_type=g.dtype("unknown"))
            g.link("has_field", rel, oc); g.link("typed_as", oc, g.dtype("unknown"))
        sc.refs[(alias or "values").lower()] = ref; sc.ref_rel[ref] = rel; sc.ref_tab[ref] = None; sc.order.append(ref)
        return ref

    # ---------- joins
    def join(self, j, block, sc, pos, depth, ctes):
        g = self.g
        side = (j.side or "").upper(); kind = (j.kind or "").upper(); method = (j.method or "").upper()
        this = j.this
        lateral = isinstance(this, e.Lateral) or (isinstance(this, e.Lateral) and this.args.get("cross_apply") is not None)
        on, using = j.args.get("on"), j.args.get("using")
        if method == "NATURAL": syntax = "natural"
        elif lateral: syntax = "lateral"
        elif using: syntax = "join_using"
        elif on is not None: syntax = "join_on"
        elif kind == "CROSS" and "pivots" not in j.args: syntax = "comma"   # sqlglot's sqlite reader turns a comma into kind=CROSS without the pivots key
        elif kind == "CROSS": syntax = "cross_join"
        elif not side and not kind: syntax = "comma"
        else: syntax = "join_on"
        jt = {"LEFT": "left", "RIGHT": "right", "FULL": "full"}.get(side)
        if kind in ("SEMI", "ANTI"): jt = kind.lower()
        if jt is None:
            jt = "cross" if syntax in ("comma", "cross_join") else "inner"
        if method in ("ASOF", "POSITIONAL") or kind in ("ASOF", "POSITIONAL", "STRAIGHT_JOIN", "ARRAY", "PASTE"):
            g.misfit("join_type_missing", f"{method or kind} join has no JoinType value", j)
        if lateral and on is not None and not (isinstance(on, e.Boolean) and on.this):
            g.misfit("join_syntax_single_valued", "LATERAL join with a real ON condition: syntax can be lateral or join_on, not both", j)
        if syntax == "join_on" and on is None and not using:
            g.misfit("join_without_condition", "JOIN with no ON/USING (MySQL inner join = cross): syntax join_on forced with no condition", j)
        for k, v in j.args.items():
            if v in (None, [], False) or k in ("this", "on", "side", "kind", "using", "method"): continue
            g.misfit(f"unheld_join_arg:{k}", "join modifier with no attribute", j)
        ref = self.source_ref(this, block, sc, pos, depth, ctes)
        jo = g.new("Join", j, join_type=jt, syntax=syntax, position=g.objs[ref]["a"]["position"])
        g.link("has_join", block, jo); g.link("join_right", jo, ref)
        self.join_of_ref[ref] = jo
        if on is not None:
            p = self.pred(on, sc, depth)
            g.link("join_condition", jo, p)
            self.keys_from(on, jo, ref, sc, "on_clause")
        if using:
            for u in using:
                g.misfit("using_keys_unowned", "USING (col): left_key/right_key are associations, so the two key ColumnReferences built for USING have no composition owner", j)
                left_refs = [r for r in sc.order if r != ref]
                lk = g.new("ColumnReference", u, ctx="using_key", kind="column_reference", sql_text=snip(u), is_aggregate=False, contains_window=False, name=u.name)
                rk = g.new("ColumnReference", u, ctx="using_key", kind="column_reference", sql_text=snip(u), is_aggregate=False, contains_window=False, name=u.name)
                g.link("resolves_through", rk, ref)
                kp = g.new("JoinKeyPair", u, operator="eq", origin="using_clause", is_equi=True)
                g.link("join_key", jo, kp); g.link("left_key", kp, lk); g.link("right_key", kp, rk)
        if method == "NATURAL":
            g.misfit("natural_keys_unresolvable", "NATURAL join: keys depend on the catalog; with no columns known, join_key stays empty", j)
        return jo

    def conjuncts(self, n):
        n = unparen(n)
        if isinstance(n, e.And): return self.conjuncts(n.this) + self.conjuncts(n.expression)
        return [n]
    def refs_in(self, node, sc):
        out = set()
        for c in walk_local(node):
            if isinstance(c, e.Column):
                oid = self.g.node2obj.get(id(c))
                if oid and oid in self.g.resolved: out.add(self.g.resolved[oid])
        return out
    def keys_from(self, on, jo, right_ref, sc, origin):
        g = self.g
        for cj in self.conjuncts(on):
            neg = False
            base = cj
            if isinstance(cj, e.Not): base = unparen(cj.this); neg = True
            op = None
            if type(base) in CMP: op = CMP[type(base)]
            elif isinstance(base, e.NullSafeEQ): op = "is_distinct_from"; neg = not neg
            elif isinstance(base, e.Between): op = "between"
            if op is None: continue
            if isinstance(base, e.Between):
                continue
            lr, rr = self.refs_in(base.this, sc), self.refs_in(base.expression, sc)
            local = set(sc.order)
            if not lr or not rr or lr == rr: continue
            if not (lr | rr) <= local: continue
            if right_ref not in (lr | rr): continue
            cond = g.node2obj.get(id(base))
            kp = g.new("JoinKeyPair", base, operator=op, origin=origin, is_equi=(op == "eq"))
            self.kp_refs[kp] = (lr, rr)
            if op == "is_distinct_from" and neg:
                g.misfit("null_safe_key_negation_unheld", "IS NOT DISTINCT FROM / <=> key: JoinKeyPair has no negated flag; forced operator is_distinct_from (opposite meaning)", base)
            g.link("join_key", jo, kp)
            g.link("left_key", kp, g.node2obj.get(id(unparen(base.this))) or g.node2obj.get(id(base.this)))
            g.link("right_key", kp, g.node2obj.get(id(unparen(base.expression))) or g.node2obj.get(id(base.expression)))
            if cond and g.objs[cond]["cls"] == "Condition": g.link("implied_by", kp, cond)

    def implicit_keys(self, where, block, sc):
        g = self.g
        jor = self.join_of_ref
        for cj in self.conjuncts(where):
            if not isinstance(cj, e.EQ): continue
            if not (isinstance(unparen(cj.this), e.Column) and isinstance(unparen(cj.expression), e.Column)): continue
            lr, rr = self.refs_in(cj.this, sc), self.refs_in(cj.expression, sc)
            if len(lr) != 1 or len(rr) != 1 or lr == rr: continue
            if not (lr | rr) <= set(sc.order): continue
            later = max(lr | rr, key=lambda r: g.objs[r]["a"]["position"])
            jo = jor.get(later)
            if not jo: continue
            kp = g.new("JoinKeyPair", cj, operator="eq", origin="where_clause_implicit", is_equi=True)
            self.kp_refs[kp] = (lr, rr)
            g.link("join_key", jo, kp)
            g.link("left_key", kp, g.node2obj[id(unparen(cj.this))]); g.link("right_key", kp, g.node2obj[id(unparen(cj.expression))])
            cond = g.node2obj.get(id(cj))
            if cond: g.link("implied_by", kp, cond)

    # ---------- select items
    def select_item(self, x, i, block, sc, aggregating, depth):
        g = self.g
        alias = x.alias if isinstance(x, e.Alias) else None
        inner = x.this if isinstance(x, e.Alias) else x
        if isinstance(x, e.Alias) and x.args.get("alias") is None: alias = None
        it = g.new("SelectItem", x, alias=alias, position=i, item_kind="dimension")
        g.link("has_select_item", block, it)
        ex = self.expr(inner, sc, depth)
        g.link("item_expression", it, ex)
        if alias: sc.alias_nodes[alias.lower()] = inner
        sc.item_exprs.append((inner, ex, alias))
        star = isinstance(inner, e.Star) or (isinstance(inner, e.Column) and isinstance(inner.this, e.Star))
        n_out = 1
        if star:
            n_out = 1
            g.misfit("star_output_columns_unknown", "SELECT *: produces 1..n OutputColumns, but without a catalog their number is unknown and each needs its own output_lineage Expression; one placeholder used", x)
        for k in range(n_out):
            oc = g.new("OutputColumn", x, name=(alias or inner.output_name or f"_col{i}"), is_aggregated=has_agg(inner),
                       data_type=g.dtype(self.infer_family(inner)))
            g.link("produces", it, oc); g.link("output_lineage", oc, ex); g.link("typed_as", oc, g.dtype(self.infer_family(inner)))
        return (it, inner)

    def infer_family(self, n):
        if isinstance(n, e.Count): return "integer"
        if isinstance(n, e.Literal): return "string" if n.is_string else ("decimal" if "." in n.this else "integer")
        if isinstance(n, (e.Cast, e.TryCast)) and n.to is not None:
            t = n.to.this.name if hasattr(n.to.this, "name") else str(n.to.this)
            t = t.upper()
            if "INT" in t: return "integer"
            if t in ("DECIMAL", "NUMERIC", "BIGDECIMAL"): return "decimal"
            if t in ("FLOAT", "DOUBLE", "REAL"): return "float"
            if "CHAR" in t or "TEXT" in t: return "string"
            if t == "DATE": return "date"
            if "TIMESTAMP" in t or t == "DATETIME": return "timestamp"
        if isinstance(n, e.Predicate): return "boolean"
        return "unknown"

    def classify_item(self, it, x, is_agg, sc):
        g = self.g
        star = isinstance(x, e.Star) or (isinstance(x, e.Column) and isinstance(x.this, e.Star))
        aw = has_win(x); aa = has_agg(x)
        cols = any(isinstance(c, e.Column) for c in walk_local(x))
        subq = any(isinstance(c, (e.Subquery, e.Select)) for c in x.walk() if c is not x) or isinstance(x, (e.Subquery,))
        if star: k = "star"
        elif aw:
            k = "window"
            if has_local(x, is_agg_node, skip_window=False) and not all(is_agg_node(n) and isinstance(n.parent, e.Window) for n in walk_local(x) if is_agg_node(n)):
                g.misfit("ambiguous_item_kind", "window over aggregate (e.g. RANK() OVER (ORDER BY SUM(x))): item is both window and aggregate", x)
        elif aa:
            core = x
            while isinstance(core, (e.Paren,)): core = core.this
            k = "aggregate" if is_agg_node(core) or isinstance(core, e.Filter) else "post_aggregate"
        elif subq and not cols:
            k = "constant"
            g.misfit("ambiguous_item_kind", "scalar subquery as select item: none of dimension/aggregate/constant fits", x)
        elif not cols: k = "constant"
        else:
            k = "dimension"
            if subq: g.misfit("ambiguous_item_kind", "select item mixing columns and a scalar subquery", x)
            elif not is_agg and isinstance(x, (e.Binary, e.Func)) and not isinstance(x, (e.Predicate,)) and any(isinstance(c, (e.Add, e.Sub, e.Mul, e.Div)) for c in walk_local(x)):
                g.misfit("row_level_calc_forced_dimension", "row-level arithmetic (e.g. price*qty) in a non-aggregating block can only be item_kind=dimension", x)
        g.objs[it]["a"]["item_kind"] = k

    def v04(self, sel, gkeys):
        al = {x.alias.lower(): x.this for x in sel.expressions if isinstance(x, e.Alias) and x.alias}
        res = []
        for k in gkeys:
            ku = unparen(k)
            if isinstance(ku, e.Literal) and not ku.is_string and ku.this.isdigit() and 0 < int(ku.this) <= len(sel.expressions):
                x = sel.expressions[int(ku.this) - 1]; res.append(x.this if isinstance(x, e.Alias) else x)
            elif isinstance(ku, e.Column) and not ku.table and ku.name.lower() in al: res.append(al[ku.name.lower()])
            else: res.append(k)
        gkeys = res
        keyset = {norm(unparen(k)) for k in gkeys}
        keycols = {norm(c) for k in gkeys for c in walk_local(k) if isinstance(c, e.Column)}
        keynames = {c.name.lower() for k in gkeys for c in walk_local(k) if isinstance(c, e.Column)}
        for x in sel.expressions:
            inner = x.this if isinstance(x, e.Alias) else x
            if isinstance(inner, e.Star) or has_win(inner): continue
            if norm(unparen(inner)) in keyset: continue
            bad = []
            stack = [inner]
            while stack:
                n = stack.pop()
                if is_agg_node(n) or isinstance(n, (e.Subquery, e.Select, e.Window)): continue
                if isinstance(n, e.Column):
                    if norm(n) not in keycols and not (not n.table and n.name.lower() in keynames) and norm(n) not in keyset:
                        bad.append(n.sql())
                    continue
                if norm(unparen(n)) in keyset: continue
                stack.extend(n.iter_expressions())
            if bad:
                self.g.rule("V04", f"ungrouped columns {bad[:3]}", x)
                return

    # ---------- grouping
    def grouping(self, grp, block, sc, sel, depth):
        g = self.g
        gs = g.new("GroupingSpec", grp, mode="simple")
        g.link("has_grouping", block, gs)
        kinds = set(); gkeys = []
        if grp.args.get("all"): kinds.add("all")
        if grp.args.get("totals"): g.misfit("unheld_group_arg:totals", "WITH TOTALS", grp)
        setpos = [0]
        def add_set(exprs, src):
            s = g.new("GroupingSet", src, position=setpos[0]); setpos[0] += 1
            g.link("has_grouping_set", gs, s)
            for k in exprs: g.link("set_key", s, self.resolve_or_expr(k, sc, depth, "grouping_set_key"))
        for k in grp.expressions:
            if isinstance(k, (e.Rollup, e.Cube, e.GroupingSets)):
                kinds.add({e.Rollup: "rollup", e.Cube: "cube", e.GroupingSets: "grouping_sets"}[type(k)])
                if isinstance(k, e.GroupingSets):
                    for s in k.expressions:
                        inner = s.expressions if isinstance(s, e.Tuple) else [unparen(s)]
                        if any(isinstance(z, (e.Rollup, e.Cube)) for z in inner):
                            g.misfit("nested_grouping_construct", "ROLLUP/CUBE nested inside GROUPING SETS: GroupingSet holds only keys", k)
                        add_set(inner, s); gkeys += inner
                else:
                    g.misfit("rollup_cube_sets_ambiguous", "ROLLUP/CUBE: GroupingSet may hold either the listed keys or each expanded set; the model does not say which", k)
                    add_set(k.expressions, k); gkeys += list(k.expressions)
            else:
                kinds.add("simple"); gkeys.append(k)
                g.link("grouping_key", gs, self.resolve_or_expr(k, sc, depth, "group_by"))
        for key in ("rollup", "cube", "grouping_sets"):
            if grp.args.get(key):
                kinds.add(key)
                for k in grp.args[key]:
                    add_set(getattr(k, "expressions", [k]), k); gkeys += list(getattr(k, "expressions", [k]))
        if len(kinds) > 1:
            g.misfit("mixed_grouping_mode", f"GROUP BY mixes {sorted(kinds)}; GroupingSpec.mode and QueryBlock.grouping_mode hold one value", grp)
        mode = sorted(kinds - {"simple"})[0] if kinds - {"simple"} else ("simple" if kinds else "none")
        g.objs[gs]["a"]["mode"] = mode
        return mode, gkeys

    def resolve_or_expr(self, k, sc, depth, ctx, items=None):
        """Resolve ordinal / alias / equal select expression to the select item's expression; else build a new (unowned) expression."""
        g = self.g
        ku = unparen(k)
        if items is None: items = sc.item_exprs if sc else []
        if isinstance(ku, e.Literal) and not ku.is_string and ku.this.isdigit():
            i = int(ku.this) - 1
            if 0 <= i < len(items): return items[i][1]
        if isinstance(ku, e.Column) and not ku.table:
            for (n, ex, al) in items:
                if al and al.lower() == ku.name.lower(): return ex
        for (n, ex, al) in items:
            if n is not None and norm(unparen(n)) == norm(ku): return ex
        return self.expr(k, sc, depth, ctx=ctx)

    # ---------- order / limit
    def order_limit_for(self, qe_oid, node, sc):
        g = self.g
        if getattr(self, "_ol_done", None) is None: self._ol_done = set()
        if (qe_oid, id(node)) in self._ol_done: return
        self._ol_done.add((qe_oid, id(node)))
        o = node.args.get("order")
        items = None
        if g.objs[qe_oid]["cls"] == "SetOperation":
            lb = self.leftmost_block(qe_oid)
            items = []
            if lb:
                for it in g.outs("has_select_item", lb):
                    exo = g.outs("item_expression", it)[0]
                    items.append((None, exo, g.objs[it]["a"].get("alias") or g.objs[exo]["a"].get("name")))
        elif qe_oid in self.block_scope:
            sc = self.block_scope[qe_oid]
        if o is not None:
            for i, ok in enumerate(o.expressions):
                sk = self.sort_key(ok, i, sc, "order_by", items)
                g.link("has_sort_key", qe_oid, sk)
        lim, off = node.args.get("limit"), node.args.get("offset")
        if lim is not None or off is not None:
            rl = g.new("RowLimit", lim if lim is not None else off)
            g.link("has_limit", qe_oid, rl)
            def num(x, what):
                if x is None: return None
                x = unparen(x)
                if isinstance(x, e.Literal) and not x.is_string and re.fullmatch(r"\d+", x.this): return int(x.this)
                g.misfit("row_limit_not_integer", f"{what} is an expression/parameter ({snip(x)}); RowLimit.{what} is integer only", x)
                return None
            if isinstance(lim, e.Limit):
                g.objs[rl]["a"]["limit"] = num(lim.expression, "limit")
                if lim.args.get("offset") is not None: g.objs[rl]["a"]["offset"] = num(lim.args["offset"], "offset")
                lo = lim.args.get("limit_options")
                if lo is not None:
                    g.objs[rl]["a"]["with_ties"] = bool(lo.args.get("with_ties")) or None; g.objs[rl]["a"]["percent"] = bool(lo.args.get("percent")) or None
                if lim.args.get("expressions"): g.misfit("unheld_limit_arg:by", "LIMIT n BY cols (ClickHouse)", lim)
            elif isinstance(lim, e.Fetch):
                g.objs[rl]["a"]["limit"] = num(lim.args.get("count"), "limit") if lim.args.get("count") is not None else None
                lo = lim.args.get("limit_options")
                if lo is not None:
                    g.objs[rl]["a"]["with_ties"] = bool(lo.args.get("with_ties")) or None; g.objs[rl]["a"]["percent"] = bool(lo.args.get("percent")) or None
            elif lim is not None:
                g.misfit("row_limit_unmapped", type(lim).__name__, lim)
            if off is not None:
                g.objs[rl]["a"]["offset"] = num(off.expression if isinstance(off, e.Offset) else off, "offset")

    def sort_key(self, ok, i, sc, ctx, items=None):
        g = self.g
        this = ok.this if isinstance(ok, e.Ordered) else ok
        desc = bool(ok.args.get("desc")) if isinstance(ok, e.Ordered) else False
        nf = ok.args.get("nulls_first") if isinstance(ok, e.Ordered) else None
        # sqlglot fills nulls_first with the dialect default; treat only explicit text as explicit
        txt = ok.sql().upper() if isinstance(ok, e.Ordered) else ""
        nulls = "first" if "NULLS FIRST" in txt else ("last" if "NULLS LAST" in txt else "default")
        sk = g.new("SortKey", ok, position=i, direction="desc" if desc else "asc", nulls=nulls)
        if isinstance(ok, e.Ordered) and ok.args.get("with_fill"): g.misfit("unheld_order_arg:with_fill", "", ok)
        ex = self.resolve_or_expr(this, sc, 0, ctx, items) if ctx == "order_by" else self.expr(this, sc, 0, ctx=ctx)
        g.link("sort_expression", sk, ex)
        return sk

    # ---------- predicates
    def pred(self, n, sc, depth):
        g = self.g
        n = unparen(n)
        if isinstance(n, (e.And, e.Or, e.Xor)):
            op = {e.And: "and", e.Or: "or", e.Xor: "xor"}[type(n)]
            kids = []
            def flat(x):
                x = unparen(x)
                if type(x) is type(n): flat(x.this); flat(x.expression)
                else: kids.append(x)
            flat(n)
            oid = g.new("ConditionGroup", n, kind="condition_group", sql_text=snip(n), logical_operator=op,
                        is_aggregate=has_agg(n), contains_window=has_win(n))
            for k in kids: g.link("child_predicate", oid, self.pred(k, sc, depth))
            return oid
        if isinstance(n, e.Not):
            child = unparen(n.this)
            leaf_neg = {e.Like: "like", e.In: "in", e.Between: "between", e.Exists: "exists"}
            if type(child) in leaf_neg or (isinstance(child, e.Is) and isinstance(child.expression, e.Null)):
                oid = self.pred(child, sc, depth)
                op = g.objs[oid]["a"].get("operator")
                if op in NEG_OP:
                    g.objs[oid]["a"]["operator"] = NEG_OP[op]
                    g.misfit("ambiguous_not_encoding", "NOT LIKE/IN/BETWEEN/IS NULL/EXISTS: negative operator, negated=true and ConditionGroup(not) all fit", n)
                    g.node2obj[id(n)] = oid
                    return oid
                g.objs[oid]["a"]["negated"] = True; g.node2obj[id(n)] = oid
                return oid
            oid = self.pred(child, sc, depth)
            if g.objs[oid]["cls"] in ("Condition", "ConditionGroup") and not g.objs[oid]["a"].get("negated"):
                g.objs[oid]["a"]["negated"] = True
                if g.objs[oid]["cls"] == "ConditionGroup":
                    g.misfit("ambiguous_not_encoding", "NOT (a OR b): negated=true or ConditionGroup(logical_operator=not)", n)
                g.node2obj[id(n)] = oid
                return oid
            grp = g.new("ConditionGroup", n, kind="condition_group", sql_text=snip(n), logical_operator="not", is_aggregate=has_agg(n), contains_window=has_win(n))
            g.link("child_predicate", grp, oid)
            return grp
        cond = lambda op, **kw: g.new("Condition", n, kind="condition", sql_text=snip(n), operator=op, is_aggregate=has_agg(n), contains_window=has_win(n), **kw)
        if type(n) in CMP:
            r = unparen(n.expression)
            op = CMP[type(n)]
            if isinstance(r, (e.Any, e.All)):
                q = "any" if isinstance(r, e.Any) else "all"
                g.misfit("quantified_comparison_lossy", f"x {op} {q.upper()} (subquery): operator holds either {op} or {q}, not both", n)
                oid = cond(q)
                g.link("left_operand", oid, self.expr(n.this, sc, depth))
                sub = r.this
                g.link("right_operand", oid, self.subq_expr(sub, "any_all_subquery", sc, depth))
                return oid
            oid = cond(op)
            g.link("left_operand", oid, self.expr(n.this, sc, depth)); g.link("right_operand", oid, self.expr(n.expression, sc, depth))
            return oid
        if isinstance(n, (e.NullSafeEQ, e.NullSafeNEQ)):
            oid = cond("is_distinct_from", negated=isinstance(n, e.NullSafeEQ))
            g.link("left_operand", oid, self.expr(n.this, sc, depth)); g.link("right_operand", oid, self.expr(n.expression, sc, depth))
            return oid
        if isinstance(n, e.Is):
            r = n.expression
            if isinstance(r, e.Null): oid = cond("is_null")
            else:
                g.misfit("is_true_false_unheld", "IS TRUE / IS FALSE / IS UNKNOWN has no ComparisonOperator; forced eq", n)
                oid = cond("eq"); g.link("right_operand", oid, self.expr(r, sc, depth))
            g.link("left_operand", oid, self.expr(n.this, sc, depth))
            return oid
        if isinstance(n, e.In):
            oid = cond("in")
            g.link("left_operand", oid, self.expr(n.this, sc, depth))
            if n.args.get("query") is not None:
                g.link("right_operand", oid, self.subq_expr(n.args["query"], "in_subquery", sc, depth))
            for x in n.expressions: g.link("right_operand", oid, self.expr(x, sc, depth))
            if n.args.get("unnest") is not None:
                g.misfit("in_unnest_unheld", "x IN UNNEST(arr)", n); g.link("right_operand", oid, self.expr(n.args["unnest"], sc, depth))
            if n.args.get("field") is not None: g.link("right_operand", oid, self.expr(n.args["field"], sc, depth))
            return oid
        if isinstance(n, e.Between):
            oid = cond("between")
            g.link("left_operand", oid, self.expr(n.this, sc, depth))
            g.link("right_operand", oid, self.expr(n.args["low"], sc, depth)); g.link("right_operand", oid, self.expr(n.args["high"], sc, depth))
            if n.args.get("symmetric"): g.misfit("between_symmetric_unheld", "", n)
            return oid
        if isinstance(n, e.Escape):
            oid = self.pred(n.this, sc, depth); g.objs[oid]["a"]["escape"] = snip(n.expression); return oid
        if isinstance(n, (e.Like, e.ILike, e.RegexpLike, e.RegexpILike) if hasattr(e, "RegexpILike") else (e.Like, e.ILike, e.RegexpLike)):
            op = {e.Like: "like", e.ILike: "ilike"}.get(type(n), "regex_match")
            if type(n).__name__ == "RegexpILike": g.misfit("comparison_operator_missing", "case-insensitive regex (~*)", n)
            oid = cond(op)
            g.link("left_operand", oid, self.expr(n.this, sc, depth)); g.link("right_operand", oid, self.expr(n.expression, sc, depth))
            if isinstance(n.expression, (e.Any, e.All)): g.misfit("quantified_comparison_lossy", "LIKE ANY/ALL", n)
            return oid
        if type(n).__name__ in ("Glob", "SimilarTo", "Match", "MatchAgainst", "Overlaps", "Adjacent", "ArrayContains", "ArrayContainsAll", "ArrayOverlaps", "JSONBContains"):
            name = type(n).__name__
            op = {"Overlaps": "overlaps", "Adjacent": "adjacent"}.get(name)
            if op is None:
                g.misfit("comparison_operator_missing", f"{name} has no ComparisonOperator; forced like", n); op = "like"
            oid = cond(op)
            args = [a for a in n.iter_expressions()]
            if args: g.link("left_operand", oid, self.expr(args[0], sc, depth))
            for a in args[1:]: g.link("right_operand", oid, self.expr(a, sc, depth))
            return oid
        if isinstance(n, e.Exists):
            g.misfit("exists_has_no_left_operand", "EXISTS (subquery) has no left operand but Condition.left_operand is card 1; subquery forced into left_operand", n)
            oid = cond("exists")
            g.link("left_operand", oid, self.subq_expr(n.this, "exists_subquery", sc, depth))
            return oid
        # not a predicate: a boolean column, function, literal... used where a PredicateNode is required
        g.misfit("non_predicate_in_predicate_slot", f"{type(n).__name__} used as a boolean test; predicate slots require PredicateNode, no wrapper (operator is_true) exists", n)
        return self.expr(n, sc, depth, allow_pred=False)

    def subq_expr(self, sub, usage, sc, depth):
        g = self.g
        oid = g.new("SubqueryExpression", sub, kind="subquery", sql_text=snip(sub), usage=usage, is_aggregate=False, contains_window=False)
        body = self.qe(sub, usage, depth + 1, sc, sc.ctes if sc else {})
        g.link("subquery_body", oid, body)
        return oid

    # ---------- expressions
    def expr(self, n, sc, depth, ctx=None, allow_pred=True):
        g = self.g
        n0 = n
        n = unparen(n)
        if isinstance(n, e.Alias): n = unparen(n.this)
        common = dict(sql_text=snip(n), is_aggregate=has_agg(n), contains_window=has_win(n))
        def mk(cls, kind, **kw):
            d = dict(common); d.update(kw)
            o = g.new(cls, n, ctx=ctx, kind=kind, **d)
            if n0 is not n: g.node2obj[id(n0)] = o
            return o
        def args(oid, nodes):
            for x in nodes:
                if x is None: continue
                g.link("argument", oid, self.expr(x, sc, depth))
        if allow_pred and (isinstance(n, e.Predicate) or isinstance(n, (e.And, e.Or, e.Not, e.Xor))):
            o = self.pred(n, sc, depth)
            if ctx: g.meta[o]["ctx"] = ctx
            return o
        if isinstance(n, e.Column):
            if isinstance(n.this, e.Star):
                return mk("StarReference", "star", qualifier=n.table or None)
            o = mk("ColumnReference", "column_reference", qualifier=n.table or None, name=n.name)
            self.resolve_col(n, o, sc)
            return o
        if isinstance(n, e.Star):
            o = mk("StarReference", "star", except_columns=[c.sql() for c in (n.args.get("except_") or [])] or None)
            if n.args.get("replace") or n.args.get("rename") or n.args.get("ilike"):
                g.misfit("star_modifier_unheld", "* REPLACE(...)/RENAME/ILIKE: only except_columns exists", n)
            return o
        if isinstance(n, e.Literal):
            fam = "string" if n.is_string else ("decimal" if "." in n.this or "e" in n.this.lower() else "integer")
            return mk("Literal", "literal", value=n.this, literal_type=fam)
        if isinstance(n, e.Null): return mk("Literal", "literal", value="NULL", literal_type="null")
        if isinstance(n, e.Boolean): return mk("Literal", "literal", value=str(n.this).lower(), literal_type="boolean")
        if isinstance(n, (e.Var, e.Identifier)):
            g.misfit("keyword_argument_as_literal", "keyword argument (date part YEAR/DAY, TRIM BOTH, ...) is not a value; forced Literal(string)", n)
            return mk("Literal", "literal", value=n.name if hasattr(n, "name") else str(n), literal_type="string")
        if isinstance(n, (e.Placeholder, e.Parameter)) or type(n).__name__ in ("SessionParameter",):
            nm = n.name if getattr(n, "name", None) else None
            if not nm:
                g.misfit("anonymous_parameter_forced_name", "? placeholder has no name; parameter_name is card 1", n); nm = f"?{g.n}"
            return mk("ParameterReference", "parameter", parameter_name=nm)
        if isinstance(n, e.Interval):
            q = unparen(n.this) if n.this is not None else None
            unit = n.args.get("unit")
            qty = None
            if isinstance(q, e.Literal): qty = q.this
            o = mk("IntervalLiteral", "interval", quantity=qty, unit=(unit.name if unit is not None and hasattr(unit, "name") else (str(unit) if unit else None)))
            if qty is None:
                g.misfit("interval_quantity_expression", "INTERVAL (expr) DAY: quantity is a string; the expression is forced into argument", n)
                g.objs[o]["a"]["quantity"] = snip(q) if q is not None else ""
                if q is not None: g.link("argument", o, self.expr(q, sc, depth))
            if unit is None:
                g.misfit("interval_unit_missing", "INTERVAL '1 day' (unit inside the string): unit is card 1; forced parse of the text", n)
                m = re.match(r"\s*([\d.]+)\s*(\w+)", str(qty or ""))
                g.objs[o]["a"]["unit"] = m.group(2) if m else "unknown"
            return o
        if isinstance(n, (e.Cast, e.TryCast)) or type(n).__name__ in ("SafeCast",):
            o = mk("CastExpression", "cast", is_safe_cast=isinstance(n, e.TryCast) or type(n).__name__ == "SafeCast")
            g.link("argument", o, self.expr(n.this, sc, depth))
            to = n.args.get("to")
            g.link("cast_to", o, g.dtype(self.infer_family(n) if to is not None else "unknown", to.sql() if to is not None else None))
            if n.args.get("format"): g.misfit("cast_format_unheld", "CAST ... FORMAT", n)
            return o
        if isinstance(n, e.Case):
            o = mk("ConditionalExpression", "conditional")
            simple = n.this
            if simple is not None:
                g.misfit("simple_case_operand_unheld", "CASE x WHEN v: no slot for the CASE operand; branch_when needs a PredicateNode, so x is copied into one Condition per branch", n)
            for i, br in enumerate(n.args.get("ifs") or []):
                b = g.new("CaseBranch", br, position=i)
                g.link("has_branch", o, b)
                if simple is not None:
                    c = g.new("Condition", br.this, kind="condition", sql_text=snip(br.this), operator="eq", is_aggregate=False, contains_window=False)
                    g.link("left_operand", c, self.expr(simple.copy(), sc, depth)); g.link("right_operand", c, self.expr(br.this, sc, depth))
                    g.link("branch_when", b, c)
                else:
                    g.link("branch_when", b, self.pred(br.this, sc, depth))
                g.link("branch_then", b, self.expr(br.args.get("true"), sc, depth))
            if n.args.get("default") is not None: g.link("else_value", o, self.expr(n.args["default"], sc, depth))
            return o
        if isinstance(n, e.If):
            o = mk("ConditionalExpression", "conditional")
            b = g.new("CaseBranch", n, position=0); g.link("has_branch", o, b)
            g.link("branch_when", b, self.pred(n.this, sc, depth)); g.link("branch_then", b, self.expr(n.args.get("true"), sc, depth))
            if n.args.get("false") is not None: g.link("else_value", o, self.expr(n.args["false"], sc, depth))
            return o
        if isinstance(n, e.Window):
            return self.window(n, sc, depth, mk)
        if isinstance(n, (e.Filter, e.WithinGroup)) or is_agg_node(n):
            return self.aggregate(n, sc, depth, mk)
        if isinstance(n, (e.Subquery, e.Select, e.SetOperation)):
            usage = "scalar_subquery"
            if isinstance(n.parent, e.Array) or (isinstance(n, e.Select) and not isinstance(n.parent, e.Subquery)):
                g.misfit("array_subquery_role_missing", "ARRAY(SELECT ...) or a bare SELECT as a function argument: no QueryBlockRole; forced scalar_subquery", n)
            return self.subq_expr(n, usage, sc, depth)
        for cls, sym in OPS.items():
            if isinstance(n, cls):
                o = mk("OperatorExpression", "operator", operator=sym)
                args(o, [n.this] + ([n.expression] if isinstance(n, e.Binary) else []))
                return o
        if isinstance(n, e.Tuple):
            o = mk("TupleExpression", "tuple"); args(o, n.expressions); return o
        if isinstance(n, (e.Dot, e.Bracket)) or type(n).__name__.startswith("JSONExtract") or type(n).__name__.startswith("JSONB"):
            o = mk("PathAccess", "path_access", path=snip(n.expression) if n.args.get("expression") is not None else snip(n))
            args(o, [n.this])
            return o
        if isinstance(n, e.Lambda):
            o = mk("LambdaExpression", "lambda", parameters=[x.name for x in n.expressions])
            args(o, [n.this]); return o
        if isinstance(n, e.Collate):
            g.misfit("collation_unheld", "x COLLATE c: no class or attribute for collation; forced OperatorExpression", n)
            o = mk("OperatorExpression", "operator", operator="COLLATE"); args(o, [n.this]); return o
        if isinstance(n, (e.PropertyEQ, e.Kwarg)):
            g.misfit("named_argument_unheld", "f(name => value): argument link has no name", n)
            return self.expr(n.expression, sc, depth, ctx)
        if isinstance(n, (e.IgnoreNulls, e.RespectNulls)):
            g.misfit("null_treatment_unheld", "IGNORE/RESPECT NULLS has no attribute", n)
            return self.expr(n.this, sc, depth, ctx)
        if isinstance(n, e.Distinct):
            g.misfit("distinct_outside_aggregate", "", n)
            o = mk("FunctionCall", "function_call", function_name="DISTINCT", category="scalar"); args(o, n.expressions); return o
        if isinstance(n, e.Func) or isinstance(n, e.Anonymous) or type(n).__name__ in ("AtTimeZone", "FromTimeZone"):
            fname = str(n.this) if isinstance(n, e.Anonymous) else (n.sql_name() if hasattr(n, "sql_name") else type(n).__name__)
            cat = "window" if isinstance(n, WINDOW_ONLY) else "scalar"
            o = mk("FunctionCall", "function_call", function_name=fname, category=cat)
            if isinstance(n, WINDOW_ONLY): g.misfit("window_function_without_over", "", n)
            kids = []
            for k, v in n.args.items():
                if isinstance(v, list): kids += [x for x in v if isinstance(x, e.Expression)]
                elif isinstance(v, e.Expression): kids.append(v)
            for x in kids:
                if isinstance(x, e.DataType):
                    g.misfit("type_argument_unheld", f"data type as function argument ({fname}): argument targets Expression", x); continue
                if isinstance(x, (e.Order,)):
                    g.misfit("order_inside_function_unheld", fname, x); continue
                g.link("argument", o, self.expr(x, sc, depth))
            return o
        g.misfit("expression_unmapped", type(n).__name__, n)
        return mk("FunctionCall", "function_call", function_name=type(n).__name__, category="scalar")

    def aggregate(self, n, sc, depth, mk):
        g = self.g
        filt = None; wg = None
        if isinstance(n, e.Filter): filt = n.expression; n = unparen(n.this)
        if isinstance(n, e.WithinGroup): wg = n.expression; n = n.this
        if isinstance(n, (e.IgnoreNulls, e.RespectNulls)):
            g.misfit("null_treatment_unheld", "IGNORE/RESPECT NULLS has no attribute", n); n = n.this
        if not is_agg_node(n):
            return self.expr(n, sc, depth)
        if isinstance(n, e.Anonymous):
            nm = str(n.this).lower(); fn = ANON_AGG.get(nm)
            argnodes = list(n.expressions)
        else:
            nm = type(n).__name__; fn = AGG_MAP.get(nm)
            argnodes = []
            for k, v in n.args.items():
                if isinstance(v, list): argnodes += [x for x in v if isinstance(x, e.Expression)]
                elif isinstance(v, e.Expression): argnodes.append(v)
        distinct = False; order = None; flat = []
        for a in argnodes:
            if isinstance(a, e.Distinct): distinct = True; flat += list(a.expressions)
            elif isinstance(a, e.Order): order = a; flat.append(a.this) if a.this is not None else None
            elif isinstance(a, (e.IgnoreNulls, e.RespectNulls)): g.misfit("null_treatment_unheld", "", a); flat.append(a.this)
            elif isinstance(a, e.Limit): g.misfit("aggregate_limit_unheld", "ARRAY_AGG(x ... LIMIT n)", a)
            elif isinstance(a, (e.HavingMax,)) if hasattr(e, "HavingMax") else False: g.misfit("aggregate_having_unheld", "", a)
            else: flat.append(a)
        if fn is None:
            g.misfit("aggregate_function_not_in_enum", f"{nm}: AggregationFunction has no value; forced any_value", n); fn = "any_value"
        if fn == "count" and distinct:
            pass
        is_cond = any(isinstance(x, (e.Case, e.If, e.Predicate)) for a in flat for x in walk_local(a))
        o = mk("AggregateCall", "aggregate_call", function=("count_distinct" if (fn == "count" and distinct) else fn), is_distinct=distinct,
               is_conditional=is_cond, ordered_within_group=(True if (wg is not None or order is not None) else None), is_aggregate=True)
        for a in flat: g.link("argument", o, self.expr(a, sc, depth))
        if filt is not None:
            g.link("aggregate_filter", o, self.pred(filt.this if isinstance(filt, e.Where) else filt, sc, depth))
        for src in (wg, order):
            if src is not None:
                for i, ok in enumerate(src.expressions):
                    g.link("within_group_order", o, self.sort_key(ok, i, sc, "within_group"))
        return o

    def window(self, n, sc, depth, mk):
        g = self.g
        f = n.this
        if isinstance(f, (e.IgnoreNulls, e.RespectNulls)): g.misfit("null_treatment_unheld", "", f); f = f.this
        filt = None
        if isinstance(f, e.Filter):
            g.misfit("window_aggregate_filter_lost", "SUM(x) FILTER (WHERE ..) OVER (..): WindowCall has no aggregate_filter", f); filt = f.expression; f = f.this
        if isinstance(f, e.WithinGroup): f = f.this
        fname = str(f.this) if isinstance(f, e.Anonymous) else (f.sql_name() if hasattr(f, "sql_name") else type(f).__name__)
        o = mk("WindowCall", "window_call", function_name=fname.lower(), window_name=(n.args.get("alias").name if n.args.get("alias") is not None and hasattr(n.args.get("alias"), "name") else None))
        argnodes = []
        for k, v in f.args.items():
            if isinstance(v, list): argnodes += [x for x in v if isinstance(x, e.Expression)]
            elif isinstance(v, e.Expression): argnodes.append(v)
        for a in argnodes:
            if isinstance(a, e.Distinct):
                g.misfit("window_distinct_lost", "COUNT(DISTINCT x) OVER: WindowCall has no is_distinct", a)
                for x in a.expressions: g.link("argument", o, self.expr(x, sc, depth))
            elif isinstance(a, (e.IgnoreNulls, e.RespectNulls)):
                g.misfit("null_treatment_unheld", "", a); g.link("argument", o, self.expr(a.this, sc, depth))
            else: g.link("argument", o, self.expr(a, sc, depth))
        for p in n.args.get("partition_by") or []:
            g.link("partition_by", o, self.expr(p, sc, depth, ctx="partition_by"))
        od = n.args.get("order")
        if od is not None:
            for i, ok in enumerate(od.expressions): g.link("window_order", o, self.sort_key(ok, i, sc, "window_order"))
        sp = n.args.get("spec")
        if sp is not None:
            st = sp.args.get("start"); ss = sp.args.get("start_side"); en = sp.args.get("end"); es = sp.args.get("end_side")
            fr = g.new("WindowFrame", sp, unit=str(sp.args.get("kind") or "rows").lower(), start_bound=f"{snip(st) if st is not None else ''} {ss or ''}".strip() or "unbounded",
                       end_bound=(f"{snip(en) if isinstance(en, e.Expression) else en} {es or ''}".strip() if en is not None else None), exclusion=(snip(sp.args["exclude"]) if sp.args.get("exclude") else None))
            g.link("has_frame", o, fr)
            for b in (st, en):
                if isinstance(b, e.Expression) and not isinstance(b, (e.Literal, e.Var)) and not (isinstance(b, e.Expression) and b.sql().upper() in ("UNBOUNDED", "CURRENT ROW")):
                    g.misfit("frame_bound_expression_unheld", "frame offset is an expression/interval; start_bound/end_bound are strings", b)
        if n.args.get("first") is not None: g.misfit("unheld_window_arg:keep_first_last", "KEEP (DENSE_RANK FIRST)", n)
        return o

    def resolve_col(self, c, oid, sc):
        g = self.g
        q = (c.table or "").lower()
        depth = 0
        for s in sc.chain() if sc else []:
            ref = None
            if q:
                ref = s.refs.get(q)
            else:
                name = c.name.lower()
                cands = []
                for r in s.order:
                    rel = s.ref_rel[r]; cls = g.objs[rel]["cls"]
                    if cls == "Table":
                        t = s.ref_tab.get(r)
                        if name in self.qcols.get(t, set()) or (t in TPC_PREFIX and self.source.startswith("tpc") and name.startswith(TPC_PREFIX[t] + "_")):
                            cands.append(r)
                    else:
                        names = {(g.objs[f]["a"].get("name") or "").lower() for f in g.outs("has_field", rel)}
                        names |= {x.lower() for x in (g.objs[rel]["a"].get("column_aliases") or [])}
                        if name in names: cands.append(r)
                if len(s.order) == 1 and not cands and depth == 0: cands = list(s.order)
                if len(cands) == 1: ref = cands[0]
            if ref:
                g.link("resolves_through", oid, ref)
                if depth > 0:
                    g.objs[oid]["a"]["is_outer_reference"] = True
                    # mark correlated blocks
                    t = sc
                    for _ in range(depth):
                        g.objs[t.block]["a"]["is_correlated"] = True; t = t.parent
                return
            depth += 1

# ----------------------------------------------------------------- checker
FROM_LINKS = {c: [L for L in MODEL["links"] if is_sub(c, L["from"])] for c in C}
TO_LINKS = {c: [L for L in MODEL["links"] if is_sub(c, L["to"])] for c in C}
TOP_LEVEL = {"Query", "DataType", "Table", "View", "MaterializedView", "ExternalTable", "Schema", "Database", "DataSource", "FunctionDefinition"}
def check(g):
    out = []
    objs = g.objs
    out_links = collections.defaultdict(lambda: collections.defaultdict(list))
    in_links = collections.defaultdict(lambda: collections.defaultdict(list))
    comp_in = collections.defaultdict(list)
    for (name, a, b) in g.links:
        L = LINKS.get(name)
        if L is None: out.append(("link_unknown", name, a)); continue
        if b is None or b not in objs or a not in objs:
            out.append((f"link_dangling:{name}", "", a)); continue
        ca, cb = objs[a]["cls"], objs[b]["cls"]
        if not is_sub(ca, L["from"]): out.append((f"link_source_class:{name}:{ca}", f"{name} needs {L['from']}", a))
        if not is_sub(cb, L["to"]): out.append((f"link_target_class:{name}:{cb}", f"{name} needs {L['to']}", b))
        out_links[a][name].append(b); in_links[b][name].append(a)
        if L["kind"] == "composition": comp_in[b].append(name)
    for oid, o in objs.items():
        cls = o["cls"]; m = g.meta[oid]
        if C[cls].get("abstract"): out.append((f"abstract_instance:{cls}", "", oid))
        if m["stub"]: continue
        for pn, p in PROPS[cls].items():
            v = o["a"].get(pn)
            if p["card"] in REQ_CARDS and (v is None or v == [] or v == ""):
                out.append((f"required_attr_missing:{cls}.{pn}", "", oid)); continue
            if v is None: continue
            t = p["type"]
            vals = v if isinstance(v, list) else [v]
            if t in V:
                for x in vals:
                    if x not in V[t]: out.append((f"enum_value_invalid:{cls}.{pn}", str(x), oid))
            elif t.startswith("ref("):
                target = t[4:-1]
                for x in vals:
                    if x not in objs or not is_sub(objs[x]["cls"], target): out.append((f"ref_invalid:{cls}.{pn}", str(x), oid))
        # link cardinality, from side and to side
        for L in FROM_LINKS[cls]:
                lo, hi = card_range(L["card"]); k = len(out_links[oid].get(L["name"], []))
                if not (lo <= k <= hi): out.append((f"card_target:{L['name']}:{cls}", f"{k} not in {L['card']}", oid))
        for L in TO_LINKS[cls]:
                lo, hi = card_range(L["source_card"]); k = len(in_links[oid].get(L["name"], []))
                if not (lo <= k <= hi): out.append((f"card_source:{L['name']}:{cls}", f"{k} not in {L['source_card']}", oid))
        if len(comp_in[oid]) > 1: out.append((f"multiple_composition_owners:{cls}:{'+'.join(sorted(comp_in[oid]))}", "", oid))
        if not comp_in[oid] and cls not in TOP_LEVEL:
            ctx = m["ctx"] or "-"
            out.append((f"orphan_part:{cls}:{ctx}", "no composition owner", oid))
    return out

# ----------------------------------------------------------------- driver
def parse(item):
    sql = item["sql"]
    d = item["dialect"]
    cleaned = "\n".join(l for l in sql.splitlines() if not l.strip().startswith("#"))
    last = None
    for s, dd in ((sql, d), (cleaned, d), (cleaned, None)):
        try:
            stmts = [x for x in sqlglot.parse(s, read=dd) if x is not None]
            if stmts: return stmts, dd
        except Exception as ex:
            last = ex
    raise last or ValueError("empty")

QUERY_ROOTS = (e.Select, e.SetOperation, e.Subquery)
def main():
    items = json.load(open("/root/corpus/out/corpus.json"))
    stress = json.load(open("/root/corpus/out/stress.json"))
    for s in stress: s["source"] = "stress"
    results = []
    agg = collections.defaultdict(lambda: {"occ": 0, "queries": set(), "examples": []})
    for it in items + stress:
        r = {"id": it["id"], "source": it["source"], "dialect": it["dialect"]}
        try:
            stmts, used = parse(it)
        except Exception as ex:
            r["status"] = "parse_error"; r["error"] = str(ex)[:160]; results.append(r); continue
        if len(stmts) > 1: r["note"] = f"{len(stmts)} statements; first decomposed"
        tree = stmts[0]
        if isinstance(tree, (e.Insert, e.Update, e.Delete, e.Merge)) or isinstance(tree, e.Create) and isinstance(tree.expression, QUERY_ROOTS):
            r["status"] = "statement"
        elif isinstance(tree, e.Select) and not tree.expressions and not tree.args.get("from_"):
            r["status"] = "corrupt_input"; results.append(r); continue
        elif isinstance(tree, QUERY_ROOTS):
            r["status"] = "query"
        else:
            r["status"] = "out_of_scope"; r["root"] = type(tree).__name__; results.append(r); continue
        it2 = dict(it); it2["dialect"] = used
        dec = Decomposer(it2)
        try:
            dec.run(tree)
        except RecursionError:
            r["status"] = "decomposer_error"; r["error"] = "recursion"; results.append(r); continue
        except Exception as ex:
            r["status"] = "decomposer_error"; r["error"] = traceback.format_exc()[-400:]; results.append(r); continue
        g = dec.g
        chk = check(g)
        mis = [(m["kind"], m["sql"]) for m in g.mis] + [(k, g.meta[o]["sql"] if o in g.meta else "") for (k, d, o) in chk]
        kinds = collections.Counter(k for k, _ in mis)
        r["n_objects"] = len(g.objs); r["n_links"] = len(g.links); r["forced_names"] = g.forced_names
        r["forced_unknown_type"] = sum(1 for o in g.objs.values() if o["cls"] == "OutputColumn" and g.objs[o["a"]["data_type"]]["a"]["family"] == "unknown")
        r["join_key_origins"] = dict(collections.Counter(o["a"]["origin"] for o in g.objs.values() if o["cls"] == "JoinKeyPair"))
        r["join_syntax"] = dict(collections.Counter(o["a"]["syntax"] for o in g.objs.values() if o["cls"] == "Join"))
        r["max_depth"] = max([o["a"].get("nesting_depth", 0) for o in g.objs.values() if o["cls"] in ("QueryBlock", "SetOperation")] or [0])
        r["class_counts"] = dict(collections.Counter(o["cls"] for o in g.objs.values()))
        r["misfits"] = dict(kinds)
        r["rules"] = dict(collections.Counter(x["rule"] for x in g.rules))
        r["rule_examples"] = [x for x in g.rules[:3]]
        results.append(r)
        mis = [(k, s) for (k, s) in mis if not re.match(r"link_target_class:(filter_predicate|child_predicate|join_condition|branch_when|aggregate_filter):", k)]
        r["misfits"] = dict(collections.Counter(k for k, _ in mis))
        for k, s in mis:
            A = agg[k]; A["occ"] += 1
            if it["id"] not in A["queries"]:
                A["queries"].add(it["id"])
                if len(A["examples"]) < 4: A["examples"].append({"id": it["id"], "source": it["source"], "sql": s})
    summ = {k: {"occ": v["occ"], "queries": len(v["queries"]), "examples": v["examples"]} for k, v in agg.items()}
    json.dump(results, open(os.path.join(HERE, "results.json"), "w"), indent=0)
    json.dump(summ, open(os.path.join(HERE, "misfit_kinds_raw.json"), "w"), indent=1)
    print("done", len(results))

if __name__ == "__main__":
    sys.setrecursionlimit(20000)
    main()
