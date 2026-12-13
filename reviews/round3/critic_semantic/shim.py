"""Pre-migration shim for round-2 v2 files: what versioning._v2_to_v3 does NOT do
(M3-01). Converts v2 AccessPolicy(policy_kind, predicate, allowed_members, mask)
into the v3 typed `rule`, MetricFlow constant_properties pairs, switch dims, and
a v2 bridge string into a v3 Bridge when the bridge model's foreign entities
match the two sides' primary entities."""
import copy

def _attrs(expr, out):
    if isinstance(expr, dict):
        if expr.get("kind") == "parameter" and expr.get("style") == "session_variable":
            out.append(expr.get("binds") or expr.get("name"))
        for v in expr.values(): _attrs(v, out)
    elif isinstance(expr, list):
        for v in expr: _attrs(v, out)
    return out

def fix_policies(doc):
    for p in doc.get("access_policies") or []:
        k = p.pop("policy_kind", None)
        if k is None or "rule" in p: continue
        ext = p.setdefault("extensions", {})
        if k == "row_filter":
            pred = p.pop("predicate")
            p["rule"] = {"kind": "row_filter_rule", "predicate": pred, "binds": sorted(set(_attrs(pred, [])))}
        elif k == "member_grant" and "allowed_members" in p:
            p["rule"] = {"kind": "member_grant_rule", "allowed_members": p.pop("allowed_members")}
        elif k == "member_grant":   # LookML access_grant with no members: v3 deny rule gated by a condition (see lookml.v3.yaml)
            p["rule"] = {"kind": "deny_rule", "denied_members": p.pop("denied_members", None) or []}
            p.setdefault("applies_to", []) or p.update(applies_to=None)
        elif k == "column_mask":
            mask = p.pop("mask", None)
            targets = p.pop("masked_members", None) or p.get("applies_to")
            p["rule"] = {"kind": "column_mask_rule", "targets": targets,
                         "strategy": {"kind": "nullify_mask"} if (mask or {}).get("value", None) is None
                         else {"kind": "constant_mask", "value": mask["value"]}}
        elif k == "execution":
            p["rule"] = {"kind": "execution_rights_rule",
                         "execute_as": (p.pop("execute_as", None) or "caller").lower()}
        for leftover in ("predicate", "allowed_members", "mask", "execute_as"):
            if leftover in p: ext.setdefault("cam_v2", {})[leftover] = p.pop(leftover)
        if not ext: p.pop("extensions")
    return doc

def walk(n, fn, path=()):
    if isinstance(n, dict):
        fn(n, path)
        for k, v in list(n.items()):
            if k != "extensions": walk(v, fn, path + (k,))
    elif isinstance(n, list):
        for v in n: walk(v, fn, path)

def fix_misc(doc):
    def f(d, path):
        cp = d.get("constant_properties")
        if isinstance(cp, list):
            d["constant_properties"] = [{"base_field": x[0], "conversion_field": x[1]} if isinstance(x, list) else x for x in cp]
        if d.get("kind") == "dimension" and not d.get("expression") and not d.get("source_text"):
            d["source_text"] = [{"text": str((d.get("extensions") or {})), "dialect": "vendor"}]
    walk(doc, f)
    return doc

def fix_bridges(doc):
    for proj in doc.get("projects") or []:
        models = {m["name"]: m for m in proj.get("models") or []}
        def prim(m):
            return next((f["name"] for f in m.get("fields", []) if f.get("kind") == "entity" and f.get("entity_type") == "primary"), None)
        for r in proj.get("relationships") or []:
            b = r.get("bridge")
            if isinstance(b, str):
                bm = models.get(b.split(".")[-1]); fm = models.get(r["from_model"]); tm = models.get(r["to_model"])
                fk, tk = prim(fm), prim(tm)
                ents = {f["name"] for f in bm.get("fields", []) if f.get("kind") == "entity"}
                if fk in ents and tk in ents:
                    P = proj["name"]
                    sr = lambda m, f: {"kind": "semantic_ref", "target": f"{P}.{m}.{f}"}
                    r["bridge"] = {"hops": [{"model": f"{P}.{bm['name']}",
                        "enter_keys": [{"from_key": sr(r["from_model"], fk), "to_key": sr(bm["name"], fk)}],
                        "exit_keys": [{"from_key": sr(bm["name"], tk), "to_key": sr(r["to_model"], tk)}]}]}
    return doc

def apply(raw):
    raw = copy.deepcopy(raw)
    doc = fix_misc(fix_policies(raw))
    doc['access_policies'] = [p for p in doc.get('access_policies') or [] if p.get('applies_to') is not None]
    return fix_bridges(doc)
