"""The ontology as a graph an agent (or an LLM through tools) can walk.

Built mechanically from a v4 Catalog: nothing here is hand-mapped.

Nodes: every named object in the document (tables, columns, semantic models,
measures, dimensions, entities, segments, relationships, glossary terms,
ambiguity rules, access policies, principals, calendars, grains, copies ...).

Edges, all typed:
  contains       parent -> child (table -> column, model -> measure ...)
  <link name>    every reference the v4 classes declare (x-link metadata):
                 a term's binding ('means'), a model's source ('source'),
                 a relationship's ends ('from_model', 'to_model'), a policy's
                 'applies_to', a copy's 'materialized_as' ...
  reads_column   semantic member -> the physical column its expression reads
  joins_to       model -> model, with cardinality, role, default flag, keys
  feeds          declared lineage (column -> column, member -> stored column),
                 with the transformation and its SQL
  synonym/abbreviation/value: text index entries, so a phrase finds a node
  answers, groups_by, returns, filters_on, uses, decides, rules_out,
  redirects_to, warns_on, reuses, governed_by, reads
                 verified query -> the nodes it mentions, derived from
                 its parts; each edge kind has an inverse name read from the other node (answered_by,
                 grouped_in, output_of, filtered_in, used_in, decided_in, ruled_out_in,
                 redirected_from, warned_in, reused_in, governs, read_by) for walks
                 from the other side. No VQ -> table edges: tables are reached
                 by walking on from the measures and dimensions; a SQL VQ links to the
                 physical columns its SQL reads (derived with sqlglot), and
                 from there to the members that read those columns.

API (each returns plain dicts, ready to hand to an LLM as tool results):
  find(phrase)            nodes whose name, label, synonym, abbreviation or
                          allowed value matches the phrase
  node(id)                one node with its properties
  neighbors(id, edge, direction)
  walk(start, edges, depth)   the subgraph reachable from start
  path(a, b)              shortest typed path between two nodes
  explain(phrase)         phrase -> term -> object -> model -> table/columns,
                          plus copies, policies and ambiguity rules on the way
  stored_column(member, relation)  which stored column of a copy holds a member
  usage(node)             the verified queries that use a node: in what role,
                          what they mean by each phrase, near misses, caveats,
                          and the other nodes used next to it
  vq_card(name)           a verified query's small default view
  audit()                 completeness: anything an agent would have to guess
  to_json()               the whole graph for other tools (Neo4j, networkx ...)
"""
from __future__ import annotations

import json
from pydantic import BaseModel
import sqlite3
from collections import defaultdict, deque
from typing import Any, Iterable

from canonical_model.core import iter_links
from canonical_model.facade import _category

EDGE_NAMES = {  # friendlier names for (holder class, field)
    ("TermBinding", "target"): "means",
    ("ConfusableTerm", "term"): "not_to_be_confused_with",
    ("DisambiguationCandidate", "target"): "candidate",
    ("RelationSource", "relation"): "source",
    ("KeptMember", "target"): "keeps",
    ("MeasureInput", "measure"): "uses_measure",
    ("SemanticRef", "target"): "refers_to",
}
TEXT_FIELDS = ("name", "label", "synonyms", "abbreviations", "hidden_labels")


def _norm(t: Any) -> str:
    return " ".join(str(t).lower().replace("_", " ").replace("-", " ").split())


def _props(obj: Any) -> dict[str, Any]:
    """Scalar and small list properties of a node (no nested models)."""
    out: dict[str, Any] = {"class": type(obj).__name__}
    for f in type(obj).model_fields:
        v = getattr(obj, f)
        if v is None or v == () or f in ("extensions",):
            continue
        if isinstance(v, (str, int, float, bool)):
            out[f] = v
        elif hasattr(v, "value") and isinstance(getattr(v, "value"), str) and not hasattr(v, "model_fields"):
            out[f] = v.value                                   # enums
        elif isinstance(v, tuple) and all(isinstance(x, (str, int, float, bool)) for x in v):
            out[f] = list(v)
        elif f in ("data_type", "unit", "function", "value_domain", "non_additive", "grain", "interval", "lookback_window",
                   "lifecycle", "rule", "strategy", "expression", "value", "calculation", "spec", "refresh", "stewardship"):
            try:
                out[f] = json.loads(v.model_dump_json(exclude_none=True)) if hasattr(v, "model_dump_json") else str(v)
            except Exception:  # pragma: no cover
                out[f] = str(v)
    return out


class OntologyGraph:
    def __init__(self, cat: Any, conn: sqlite3.Connection | None = None):
        self.cat = cat
        self.nodes: dict[str, dict[str, Any]] = {}
        self.out: dict[str, list[dict[str, Any]]] = defaultdict(list)
        self.inc: dict[str, list[dict[str, Any]]] = defaultdict(list)
        self.text: dict[str, list[tuple[str, str]]] = defaultdict(list)   # phrase -> [(node, how)]
        self._build(conn)

    # ------------------------------------------------------------------ build
    def _add_edge(self, a: str, b: str, kind: str, **props: Any) -> None:
        if a == b or a not in self.nodes or b not in self.nodes:
            return
        e = {"from": a, "to": b, "edge": kind, **props}
        if e in self.out[a]:
            return
        self.out[a].append(e)
        self.inc[b].append(e)

    def _index_text(self, node: str, phrase: Any, how: str) -> None:
        if phrase is None or phrase == "":
            return
        k = _norm(phrase)
        if (node, how) not in self.text[k]:
            self.text[k].append((node, how))

    def _build(self, conn: sqlite3.Connection | None) -> None:
        cat = self.cat
        by_id: dict[int, str] = {}
        self.vq_paths = {cat.path_of(v): v for v in cat.doc.verified_queries}
        for path, obj in cat.unstable.objects():
            if self._in_vq(path) and path not in self.vq_paths:
                continue                    # a VQ's parameters and steps are part of its node
            if path in self.nodes:          # qualified duplicates: keep the first (short) path
                by_id.setdefault(id(obj), path)
                continue
            p = _props(obj)
            p["id"], p["type"] = path, _category(obj) if _category(obj) != "other" else type(obj).__name__.lower()
            self.nodes[path] = p
            by_id[id(obj)] = path
            for f in TEXT_FIELDS:
                v = getattr(obj, f, None)
                for x in (v if isinstance(v, tuple) else (v,)):
                    self._index_text(path, x, f)
            dom = getattr(obj, "value_domain", None)
            if dom is not None and getattr(dom, "kind", "") == "enum_domain":
                for dv in dom.values:
                    self._index_text(path, dv.value, "value")
                    self._index_text(path, dv.label, "value_label")
                    for s in dv.synonyms:
                        self._index_text(path, s, "value_synonym")
            if dom is not None and getattr(dom, "kind", "") == "lookup_domain" and conn is not None:
                rel = dom.relation.ref.split(".")[-1]
                for (v,) in conn.execute(f"select distinct {dom.value_column} from {rel}"):
                    self._index_text(path, v, "value")
        # containment
        for path in list(self.nodes):
            parent = path.rsplit(".", 1)[0] if "." in path else None
            while parent and parent not in self.nodes and "." in parent:
                parent = parent.rsplit(".", 1)[0]
            if parent in self.nodes:
                self._add_edge(parent, path, "contains")
        # every declared reference (x-link)
        for scope, holder in cat.unstable.holders():
            src = scope if scope in self.nodes else None
            if src is None:
                continue
            if self._in_vq(scope) and type(holder).__name__ not in ("Stewardship", "Deprecation"):
                continue                    # a VQ's links are added below, typed and derived
            for fname, meta, ref in iter_links(holder):
                if self._in_vq(scope) and fname not in ("owner", "replaced_by"):
                    continue
                try:
                    tgt_obj = cat.resolve(ref, role=meta["target"], scope=scope)
                except LookupError:
                    continue
                tgt = by_id.get(id(tgt_obj))
                if tgt is None:
                    continue
                name = EDGE_NAMES.get((type(holder).__name__, fname), fname)
                self._add_edge(src, tgt, name, via_class=type(holder).__name__)
        # reads_column and joins_to
        for path, obj in cat.unstable.objects():
            if type(obj).__name__ == "SemanticModel" and getattr(obj.source, "relation", None) is not None:
                rel = by_id.get(id(cat.resolve(obj.source.relation, role="Relation", scope=path)))
                for member in list(obj.fields) + list(obj.measures) + list(obj.segments):
                    mp = by_id.get(id(member))
                    for col in self._columns_read(member):
                        self._add_edge(mp, f"{rel}.{col}", "reads_column")
                for flt in obj.filters:
                    for col in self._columns_read(flt):
                        self._add_edge(path, f"{rel}.{col}", "filters_on_column")
            if type(obj).__name__ == "SemanticRelationship":
                a = by_id.get(id(cat.resolve(obj.from_model, scope=path)))
                b = by_id.get(id(cat.resolve(obj.to_model, scope=path)))
                keys = []
                for kp in obj.keys:
                    keys.append([kp.from_key.target.ref, kp.to_key.target.ref])
                props = {"relationship": path, "cardinality": obj.cardinality.value, "role": obj.role,
                         "is_default": obj.is_default, "keys": keys, "bridge": obj.bridge is not None}
                self._add_edge(a, b, "joins_to", **props)
                self._add_edge(b, a, "joined_from", **props)
        # declared lineage
        for le in cat.doc.lineage:
            s = self._path_of_ref(le.source.ref)
            t = self._path_of_ref(le.target.ref)
            if s and t:
                self._add_edge(s, t, "feeds", transformation=le.transformation.value,
                               expression=le.expression.text if le.expression else None, origin=le.origin)
        for up, down, via in cat.lineage_graph():
            self._add_edge(up, down, "flows_to", via=via)
        for path, vq in self.vq_paths.items():
            self._add_vq(path, vq)

    # ------------------------------------------------------- verified queries
    VQ_EDGES = {  # edge -> its name read backwards, from the other node (not stored per edge)
        "answers": "answered_by", "groups_by": "grouped_in", "returns": "output_of", "filters_on": "filtered_in",
        "uses": "used_in", "decides": "decided_in", "rules_out": "ruled_out_in", "redirects_to": "redirected_from",
        "warns_on": "warned_in", "reuses": "reused_in", "governed_by": "governs", "reads": "read_by"}

    def _in_vq(self, path: str) -> bool:
        return any(path == v or path.startswith(v + ".") for v in self.vq_paths)

    def _vq_ref(self, scope: str, ref: Any) -> str | None:
        try:
            obj = self.cat.resolve(ref.ref if hasattr(ref, "ref") else ref, scope=scope)
        except LookupError:
            return None
        p = self.cat.path_of(obj)
        return p if p in self.nodes else None

    def _add_vq(self, path: str, vq: Any) -> None:
        """Typed edges from a VQ to every node it mentions. All derived from
        its parts (answer, parameters, steps, SQL) and the ontology: nothing
        is stored on the VQ for this, so nothing can disagree."""
        from canonical_model.verified import sql_columns, vq_alternatives, vq_decisions, vq_touches
        def edge(kind: str, target: Any, **props: Any) -> str | None:
            t = target if isinstance(target, str) and target in self.nodes else self._vq_ref(path, target)
            if t:
                self._add_edge(path, t, kind, **props)
            return t
        linked: set[str] = set()
        c = vq.concepts()
        for r in c["measures"]:
            linked.add(edge("answers", r))
        for r in c["dimensions"]:
            linked.add(edge("groups_by", r))
        for r in c["columns"]:
            t = self._vq_ref(path, r)
            if t:
                kind = "answers" if self.nodes[t]["type"] == "measure" else "groups_by" if self.nodes[t]["type"] in (
                    "dimension", "time_dimension", "entity") else "returns"
                self._add_edge(path, t, kind)
                linked.add(t)
        for sq in [vq.semantic_query] + [s.semantic_query for s in vq.steps]:
            for f in (sq.filters if sq is not None else ()):
                for n in self._sem_refs(f):
                    linked.add(edge("filters_on", n))
        for p in vq.parameters:
            if p.binds is not None:
                linked.add(edge("filters_on", p.binds, parameter=p.name))
        touched = vq_touches(vq, self.cat)
        for t in sorted(touched - linked):           # base measures, keys, members its SQL reads (not models)
            if self.nodes.get(t, {}).get("type") != "model":
                edge("uses", t)
        for rule, cand, src in vq_decisions(vq, self.cat):
            edge("decides", rule, candidate=cand, **({} if src == "derived" else {"source": src}))
        for rule, alias, target in vq_alternatives(vq, self.cat):
            edge("rules_out", self._path_of_ref(target) or target, rule=rule, candidate=alias)
        for n in vq.not_for:
            if n.instead is not None:
                edge("redirects_to", n.instead, phrase=n.phrase)
            for w in n.when:
                edge("warns_on", w, phrase=n.phrase)
        for s in vq.steps:
            if s.reuse is not None:
                edge("reuses", s.reuse, step=s.name)
        exprs = list(vq.sql) + [e for s in vq.steps for e in s.sql]
        dial = lambda e: getattr(e.dialect, "value", e.dialect)
        read = set()
        for t, col in sorted({tc for e in exprs for tc in sql_columns(e.text, self._schema(), dial(e))}):
            node = self._phys.get((t, col))
            if node:
                self._add_edge(path, node, "reads")
                read.add(node)
        models = {p.rsplit(".", 1)[0] for p in touched} | {p for p in touched if self.nodes.get(p, {}).get("type") == "model"}
        for pol, gov in self._governed_models().items():
            cols = {x["to"] for m in gov for x in self.out.get(m, ()) if x["edge"] == "reads_column"}
            if gov & (models | touched) or cols & read:
                edge("governed_by", pol)
        self._index_text(path, vq.question, "vq_question")
        for ph in vq.paraphrases:
            self._index_text(path, ph, "vq_paraphrase")

    def _governed_models(self) -> dict[str, set[str]]:
        """Policy path -> what it limits: a row filter's models and every
        model whose rows belong to them (many-to-one toward them); a mask's
        members. Derived."""
        if hasattr(self, "_gov"):
            return self._gov
        P = lambda r: self.cat.path_of(self.cat.resolve(r.ref if hasattr(r, "ref") else r))
        rels = [r for pr in self.cat.doc.projects for r in pr.relationships]
        out: dict[str, set[str]] = {}
        for pol in self.cat.doc.access_policies:
            rule = pol.rule
            if rule.kind == "row_filter_rule":
                ms = {P(a) for a in pol.applies_to}
                grew = True
                while grew:
                    grew = False
                    for r in rels:
                        a, b, card = P(r.from_model), P(r.to_model), r.cardinality.value
                        child = a if card == "many_to_one" and b in ms else b if card == "one_to_many" and a in ms else None
                        if child and child not in ms:
                            ms.add(child)
                            grew = True
            elif rule.kind == "column_mask_rule":       # only VQs that touch the masked member
                ms = set()
                for t in rule.targets:
                    try:
                        ms.add(P(t))
                    except LookupError:
                        pass
            else:
                continue
            out[self.cat.path_of(pol)] = ms
        self._gov = out
        return out

    def _schema(self) -> dict[str, dict[str, str]]:
        """{table: {column: type}} of the physical columns, for reading SQL."""
        if not hasattr(self, "_phys"):
            self._phys, sch = {}, {}
            for n, d in self.nodes.items():
                if d["type"] == "column":
                    t, c = n.rsplit(".", 2)[-2:]
                    if (t, c) not in self._phys:
                        self._phys[(t, c)] = n
                        sch.setdefault(t, {})[c] = "TEXT"
            self._sch = sch
        return self._sch

    @staticmethod
    def _sem_refs(node: Any) -> Iterable[str]:
        stack = [node]
        while stack:
            n = stack.pop()
            if getattr(n, "kind", None) == "semantic_ref":
                yield n.target.ref
            if isinstance(n, BaseModel):
                for f in type(n).model_fields:
                    v = getattr(n, f)
                    stack.extend(x for x in (v if isinstance(v, tuple) else (v,)) if isinstance(x, BaseModel))

    def usage(self, nid: str, include_retired: bool = False) -> dict[str, Any]:
        """How a node is used in verified queries: one small row per VQ that
        mentions it (directly, through its column, or through a measure built
        on it), with its role, the other governed nodes beside it, the
        meanings it picks and rules out, and what to say. Status is shown only
        when it is not served. The full VQ is vq_card(name)."""
        from canonical_model.verified import vq_alternatives, vq_decisions
        out: list[dict[str, Any]] = []
        cols = {x["to"] for x in self.out.get(nid, ()) if x["edge"] == "reads_column"}
        via = [dict(x, _role="read_by (its column)") for c in cols for x in self.inc.get(c, ()) if x["edge"] == "reads"]
        for e in list(self.inc.get(nid, ())) + via:
            if e["from"] not in self.vq_paths:
                continue
            vq = self.vq_paths[e["from"]]
            st = vq.stewardship.lifecycle.status.value if vq.stewardship else "draft"
            if st in ("certified", "canonical") and not vq.signed_content_current:
                st = "in_review"                   # edited after signing: not served until signed again
            if st in ("deprecated", "retired") and not include_retired:
                continue
            role = e.get("_role") or self.VQ_EDGES[e["edge"]]
            row = next((r for r in out if r["vq"] == vq.name), None)
            if row is None:
                row = {"vq": vq.name, "q": vq.question, "as": []}
                if st not in ("certified", "canonical"):
                    row["status"] = st
                with_ = sorted({x["to"] for x in self.out[e["from"]] if x["edge"] in ("answers", "groups_by") and x["to"] != nid})
                if with_:
                    row["with"] = with_
                means = self._notable_meanings(vq)
                if means:
                    row["means"] = means
                if vq.not_for:
                    row["not"] = [n.phrase for n in vq.not_for]
                if vq.caveats:
                    row["say"] = list(vq.caveats)
                out.append(row)
            if role not in row["as"] and not (role.startswith("read_by") and row["as"]):
                row["as"].append(role)
        return {"node": nid, "verified_queries": out}

    def _notable_meanings(self, vq: Any) -> list[str]:
        """The meanings worth a line: a rule that says ask, or a candidate
        other than the rule's default. The rest is the rule's default (one
        hop away on the rule) and the other candidates are what is ruled out."""
        from canonical_model.verified import vq_decisions
        out = []
        for r, c, _s in vq_decisions(vq, self.cat):
            rule = self.cat.resolve(r)
            how = getattr(rule.on_ambiguity, "value", rule.on_ambiguity)
            if how == "ask_user" or c != getattr(rule, "default", None):
                out.append(f"{r}={c}")
        return out

    def vq_card(self, name: str) -> str:
        """The small default view of one VQ (see VerifiedQuery.card)."""
        path = name if name in self.vq_paths else next(p for p in self.vq_paths if p.rsplit(".", 1)[-1] == name)
        return self.vq_paths[path].card(self.cat)

    def _path_of_ref(self, ref: str) -> str | None:
        if ref in self.nodes:
            return ref
        try:
            return self.cat.path_of(self.cat.resolve(ref))
        except LookupError:
            return None

    @staticmethod
    def _columns_read(node: Any) -> Iterable[str]:
        stack = [node]
        while stack:
            n = stack.pop()
            if getattr(n, "kind", None) == "column_ref":
                yield n.column
                continue
            if isinstance(n, BaseModel):
                for f in type(n).model_fields:
                    if f in ("extensions", "stewardship"):
                        continue
                    v = getattr(n, f)
                    if isinstance(v, tuple):
                        stack.extend(x for x in v if isinstance(x, BaseModel))
                    elif isinstance(v, BaseModel):
                        stack.append(v)

    # -------------------------------------------------------------- queries
    def node(self, nid: str) -> dict[str, Any]:
        return self.nodes[nid]

    def neighbors(self, nid: str, edge: str | Iterable[str] | None = None, direction: str = "out") -> list[dict[str, Any]]:
        want = {edge} if isinstance(edge, str) else (set(edge) if edge else None)
        es = (self.out[nid] if direction in ("out", "both") else []) + (self.inc[nid] if direction in ("in", "both") else [])
        return [e for e in es if want is None or e["edge"] in want]

    def find(self, phrase: str, types: Iterable[str] | None = None) -> list[dict[str, Any]]:
        ts = set(types) if types else None
        k = _norm(phrase)
        hits = list(self.text.get(k, ()))
        if not hits and k.endswith("s"):
            hits = list(self.text.get(k[:-1], ()))
        return [{"node": n, "how": h, "type": self.nodes[n]["type"]} for n, h in hits if ts is None or self.nodes[n]["type"] in ts]

    def walk(self, start: str, edges: Iterable[str] | None = None, depth: int = 2, direction: str = "out") -> dict[str, Any]:
        seen, q, es = {start}, deque([(start, 0)]), []
        while q:
            n, d = q.popleft()
            if d == depth:
                continue
            for e in self.neighbors(n, edges, direction):
                es.append(e)
                m = e["to"] if e["from"] == n else e["from"]
                if m not in seen:
                    seen.add(m)
                    q.append((m, d + 1))
        return {"nodes": sorted(seen), "edges": es}

    def path(self, a: str, b: str, edges: Iterable[str] | None = None) -> list[dict[str, Any]] | None:
        prev: dict[str, dict[str, Any] | None] = {a: None}
        q = deque([a])
        while q:
            n = q.popleft()
            if n == b:
                out = []
                while prev[n] is not None:
                    e = prev[n]
                    out.append(e)
                    n = e["from"] if e["to"] == n else e["to"]
                return list(reversed(out))
            for e in self.neighbors(n, edges, "both"):
                m = e["to"] if e["from"] == n else e["from"]
                if m not in prev:
                    prev[m] = e
                    q.append(m)
        return None

    def stored_column(self, member: str, relation: str) -> str | None:
        """The column of a stored copy that holds a canonical member, from the
        declared member -> column lineage edges (never by name)."""
        for e in self.neighbors(member, "feeds"):
            if e["to"].startswith(relation + "."):
                return e["to"].rsplit(".", 1)[1]
        return None

    def explain(self, phrase: str) -> dict[str, Any]:
        """Everything an agent needs to use a business phrase, by walking edges."""
        hits = self.find(phrase)
        out: dict[str, Any] = {"phrase": phrase, "matches": hits, "chains": []}
        for h in hits:
            chain: list[dict[str, Any]] = []
            n = h["node"]
            targets = [n]
            if self.nodes[n]["type"] == "glossarytermx":
                pass
            if self.nodes[n]["class"] == "GlossaryTerm":
                targets = [e["to"] for e in self.neighbors(n, "means")] or [n]
                chain += self.neighbors(n, ("means", "broader", "related", "not_to_be_confused_with"))
            for t in targets:
                chain += self.neighbors(t, ("reads_column", "source", "uses_measure", "agg_time_dimension", "unit_field", "feeds"))
                model = t.rsplit(".", 1)[0] if self.nodes.get(t.rsplit(".", 1)[0], {}).get("class") == "SemanticModel" else t
                chain += self.neighbors(model, ("source", "joins_to"))
                chain += self.neighbors(model, "applies_to", "in") + self.neighbors(t, ("targets", "applies_to"), "in")
                chain += self.neighbors(t, ("candidate", "measures", "keeps"), "in")
            out["chains"].append({"from": n, "edges": chain})
        return out

    # ---------------------------------------------------------------- audit
    def audit(self) -> dict[str, list[str]]:
        """What an agent would still have to guess. Empty lists mean nothing."""
        cls = lambda c: [n for n, p in self.nodes.items() if p["class"] == c]  # noqa: E731
        cols = cls("Column")
        read = {e["to"] for es in self.out.values() for e in es if e["edge"] in ("reads_column", "feeds", "filters_on_column")}
        fed = {e["to"] for es in self.out.values() for e in es if e["edge"] == "feeds"}
        copies = {self.nodes[e["to"]]["id"] for es in self.out.values() for e in es if e["edge"] == "materialized_as"}
        meant = {e["to"] for es in self.out.values() for e in es if e["edge"] == "means"}
        rel_of = lambda c: c.rsplit(".", 1)[0]  # noqa: E731
        measures = [n for n, p in self.nodes.items() if p["type"] == "measure"]
        return {
            "columns_without_description": [c for c in cols if not self.nodes[c].get("description")],
            "columns_no_member_or_lineage_reads": [c for c in cols if c not in read and rel_of(c) not in copies
                                                   and not any(e["edge"] == "feeds" for e in self.out[c])],
            "copy_columns_without_lineage": [c for c in cols if rel_of(c) in copies and c not in fed],
            "members_without_description": [n for n, p in self.nodes.items() if p["type"] in ("measure", "dimension", "time_dimension", "entity")
                                            and not p.get("description")],
            "measures_no_glossary_term": [m for m in measures if m not in meant],
            "terms_without_binding": [n for n in cls("GlossaryTerm") if not self.neighbors(n, "means")
                                      and not self.neighbors(n, "broader", "in") and not self._rule_phrase(n)
                                      and not self._convention(n)],
            "umbrella_or_convention_terms (resolved by narrower terms, a rule, or their definition)":
                [n for n in cls("GlossaryTerm") if not self.neighbors(n, "means")],
            "tables_without_primary_key": [n for n in self.nodes if self.nodes[n]["type"] == "relation"
                                           and not any(self.nodes.get(e["to"], {}).get("key_kind") == "primary" for e in self.neighbors(n, "contains"))],
            "categorical_dims_without_value_list": [n for n, p in self.nodes.items() if p["type"] == "dimension"
                                                    and p.get("dimension_type", "categorical") == "categorical"
                                                    and "value_domain" not in p and not getattr(self.cat.resolve(n), "samples", ())],
        }

    def _rule_phrase(self, term: str) -> bool:
        words = {_norm(term), _norm(self.nodes[term].get("label", ""))}
        return any(words & {_norm(p) for p in r.phrases} for r in self.cat.doc.disambiguation_rules)

    def _convention(self, term: str) -> bool:
        """A term whose definition is itself the rule (as-of date, date range): no object to bind."""
        return self.nodes[term].get("scheme") == "time" and term in ("as_of_date", "date_range")

    def stats(self) -> dict[str, Any]:
        types: dict[str, int] = defaultdict(int)
        for p in self.nodes.values():
            types[p["class"]] += 1
        edges: dict[str, int] = defaultdict(int)
        for es in self.out.values():
            for e in es:
                edges[e["edge"]] += 1
        return {"nodes": len(self.nodes), "edges": sum(edges.values()), "phrases": len(self.text),
                "node_classes": dict(sorted(types.items(), key=lambda x: -x[1])), "edge_types": dict(sorted(edges.items(), key=lambda x: -x[1]))}

    def to_json(self) -> dict[str, Any]:
        return {"nodes": list(self.nodes.values()), "edges": [e for es in self.out.values() for e in es],
                "phrases": {k: [{"node": n, "how": h} for n, h in v] for k, v in self.text.items()}}
