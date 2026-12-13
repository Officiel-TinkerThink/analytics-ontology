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
  audit()                 completeness: anything an agent would have to guess
  to_json()               the whole graph for other tools (Neo4j, networkx ...)
"""
from __future__ import annotations

import json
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
        for path, obj in cat.unstable.objects():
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
            for fname, meta, ref in iter_links(holder):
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
            if hasattr(n, "model_fields"):
                for f in type(n).model_fields:
                    if f in ("extensions", "stewardship"):
                        continue
                    v = getattr(n, f)
                    if isinstance(v, tuple):
                        stack.extend(x for x in v if hasattr(x, "model_fields"))
                    elif hasattr(v, "model_fields"):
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
