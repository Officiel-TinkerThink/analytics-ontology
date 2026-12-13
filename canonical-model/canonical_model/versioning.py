"""Versioning, migrations, loading and saving of canonical documents.

SemVer of the MODEL (classes and meanings), not of the user's content
(decision rows J5, J6, D2-03, D2-04 in DECISIONS.md):

MAJOR (old files may change meaning or stop validating; ships a Migration):
- a class, field or enum member is removed or renamed; a ``kind`` changes;
- a field becomes required (including a link losing its default);
- a cardinality narrows (min_length up, max_length down, list to single);
- a link's target role narrows, or a validator rejects what it accepted;
- a member is added to a CLOSED enum (exhaustive consumers break);
- a DEFAULT value changes, or a meaning changes with the same spelling.
MINOR (every old file keeps validating with the same meaning):
- a class, an optional field or a role is added; a link's target widens;
- a member is added to an OPEN enum (it has ``other`` + ``*_native``);
- a validator is loosened.
PATCH: descriptions, docstrings, AI guidance only.

Saved files write EFFECTIVE values (J6): every field whose value is not
"nothing" (None, empty tuple) is written, even when it equals the default,
so a later default change cannot change a stored file's meaning. Absence
means nothing, never "whatever the default is today". ``model_version`` is
always stamped.

A Migration is a pure function from an old document (plain data, as loaded
from YAML) to the next version's shape. ``migrate`` chains them, then the
result is validated by the current classes. Migrations NEVER look inside a
vendor extension bag (the ``extensions`` key): that content belongs to the
vendor (D2-04). A file without ``model_version`` is rejected unless the
caller says which version to assume (D2-04).
"""
from __future__ import annotations

from contextvars import ContextVar
from dataclasses import dataclass
from typing import Any, Callable

import yaml

from .document import MODEL_VERSION, CanonicalDocument
from .physical import upgrade_v2_relation
from .stewardship import migrate_v2_governance
from .types import V2_FAMILY_TO_V3 as _V2_FAMILY_TO_V3
from .types import from_v2 as _type_from_v2


class MigrationError(ValueError):
    """A document cannot be migrated without guessing."""


def parse_version(v: str) -> tuple[int, int, int]:
    parts = [int(p) for p in str(v).split(".")]
    while len(parts) < 3:
        parts.append(0)
    return parts[0], parts[1], parts[2]


CHANGE_RULES: dict[str, str] = {
    "remove_class": "major", "rename_class": "major", "remove_field": "major", "rename_field": "major",
    "change_kind": "major", "field_becomes_required": "major", "narrow_cardinality": "major",
    "narrow_link_target": "major", "tighten_validator": "major", "add_closed_enum_member": "major",
    "remove_enum_member": "major", "change_default": "major", "change_meaning": "major",
    "add_class": "minor", "add_optional_field": "minor", "add_role": "minor", "widen_link_target": "minor",
    "add_open_enum_member": "minor", "loosen_validator": "minor",
    "edit_docs": "patch",
}
"""Change kind -> the version part it bumps (used by reviews and the release checklist)."""


def required_bump(changes: list[str]) -> str:
    """The version part a set of changes needs: the highest of their rules."""
    order = {"patch": 0, "minor": 1, "major": 2}
    if not changes:
        return "patch"
    unknown = [c for c in changes if c not in CHANGE_RULES]
    if unknown:
        raise ValueError(f"unknown change kinds {unknown}; add them to CHANGE_RULES")
    return max((CHANGE_RULES[c] for c in changes), key=order.__getitem__)


@dataclass(frozen=True)
class Migration:
    from_version: str
    to_version: str
    description: str
    apply: Callable[[dict[str, Any]], dict[str, Any]]


Fix = Callable[[dict[str, Any], tuple[str, ...]], Any]


def _walk(obj: Any, fn: Fix, path: tuple[str, ...] = ()) -> Any:
    """Rewrite every dict, parent before children (fn sees the key path).
    Never descends into an ``extensions`` value (vendor data, D2-04)."""
    if isinstance(obj, dict):
        obj = fn(dict(obj), path)
        if not isinstance(obj, dict):
            return _walk(obj, fn, path)
        return {k: (v if k == "extensions" else _walk(v, fn, path + (k,))) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_walk(v, fn, path) for v in obj]
    return obj


# ---------------------------------------------------------------------------
# 1.x -> 2.0


def _v1_to_v2(doc: dict[str, Any]) -> dict[str, Any]:
    """1.x to 2.0: metrics become two measure classes; a Condition's
    ``negated: true`` becomes a Not node; ``view_base`` becomes ``base_model``."""
    def fix(d: dict[str, Any], _p: tuple[str, ...]) -> Any:
        if "metrics" in d and "measures" not in d:
            d["measures"] = d.pop("metrics")
        if "view_base" in d:
            d["base_model"] = d.pop("view_base")
        kind = d.get("kind")
        if kind == "base_metric":
            d["kind"] = "base_measure"
            if "aggregation" in d:
                d["function"] = d.pop("aggregation")
            if "expression" in d:
                d["value"] = d.pop("expression")
        elif kind == "ratio_metric":
            inputs = [{"measure": d.pop("numerator"), "alias": "numerator"},
                      {"measure": d.pop("denominator"), "alias": "denominator"}]
            d.update(kind="derived_measure", inputs=inputs,
                     calculation={"kind": "ratio", "numerator": "numerator", "denominator": "denominator"})
        elif kind == "derived_metric":
            d.update(kind="derived_measure", calculation={"kind": "formula", "expression": d.pop("expression")})
            d.setdefault("inputs", d.pop("input_metrics", []))
        elif kind == "cumulative_metric":
            d.update(kind="derived_measure", inputs=[{"measure": d.pop("input"), "alias": "input"}],
                     calculation={"kind": "cumulative", "input": "input", "window": d.pop("window", None),
                                  "grain_to_date": d.pop("grain_to_date", None)})
        elif kind == "period_offset_metric":
            d.update(kind="derived_measure", inputs=[{"measure": d.pop("input"), "alias": "input"}],
                     calculation={"kind": "period_comparison", "input": "input", "offset": d.pop("offset"),
                                  "comparison": d.pop("comparison", "percent_change")})
        elif kind == "conversion_metric":
            d.update(kind="derived_measure",
                     inputs=[{"measure": d.pop("base_measure"), "alias": "base"},
                             {"measure": d.pop("conversion_measure"), "alias": "conversion"}],
                     calculation={"kind": "conversion", "base": "base", "conversion": "conversion",
                                  "entity": d.pop("entity"), "window": d.pop("window", None)})
        if d.get("negated") is True and kind in {"comparison", "in", "between", "pattern_match", "is", "exists"}:
            d.pop("negated")
            return {"kind": "not", "operand": d}
        d.pop("negated", None)
        return d

    out = _walk(doc, fix)
    out["model_version"] = "2.0.0"
    return out


# ---------------------------------------------------------------------------
# 2.x -> 3.0 (one step per shape change; decision ids in the comments)

_GROUPING_KINDS = {"expr": "grouping_expr", "set": "grouping_set", "empty": "empty_grouping"}
_CALC_SLOTS = {"ratio": ("numerator", "denominator"), "cumulative": ("input",), "period_comparison": ("input",),
               "conversion": ("base", "conversion"), "level_of_detail": ("input",), "window_calculation": ("input",)}
_DOMAIN_KINDS = {"enum": "enum_domain", "range": "range_domain", "pattern": "pattern_domain",
                 "reference": "lookup_domain", "lookup": "lookup_domain", "search_service": "search_domain"}
_STEP_ACCESSOR = {"dot": "dot", "bracket": "bracket", "colon": "colon", "json_path": "arrow"}


def _bag(d: dict[str, Any], content: dict[str, Any]) -> None:
    """Park v2 data that v3 has no slot for in a ``cam_v2`` extension bag (never dropped)."""
    if not content:
        return
    ext = d.get("extensions") or []
    if isinstance(ext, dict):
        ext = [{"vendor": k, "content": v} for k, v in ext.items()]
    d["extensions"] = list(ext) + [{"vendor": "cam_v2", "content": content}]


def _measure_input(alias_or_ref: Any, by_alias: dict[str, dict[str, Any]], extra: dict[str, Any]) -> dict[str, Any]:
    if isinstance(alias_or_ref, dict):
        return alias_or_ref
    base = dict(by_alias.get(alias_or_ref, {"measure": alias_or_ref}))
    for k, v in extra.items():
        if k == "filters":
            base["filters"] = list(base.get("filters", [])) + list(v)
        else:
            base.setdefault(k, v)
    return base


def _fix_window_calculation(c: dict[str, Any]) -> dict[str, Any]:
    direction = c.pop("direction", None)
    c["order_by"] = [{"target": {"kind": "semantic_ref", "target": r},
                      **({"direction": direction} if direction else {})} for r in c.get("order_by", [])]
    rows = c.pop("frame_rows", None)
    if rows is not None:
        def bound(n: Any, side: str) -> dict[str, Any]:
            if n is None:
                return {"bound": f"unbounded_{side}"}
            if n == 0:
                return {"bound": "current_row"}
            return {"bound": side, "offset": {"kind": "literal", "value": n}}
        c["frame"] = {"unit": "rows", "start": bound(rows[0], "preceding"), "end": bound(rows[1], "following")}
    return c


def _fix_derived_measure(d: dict[str, Any]) -> dict[str, Any]:
    """J3/D2-10: string aliases become owned MeasureInput slots; the measure's
    own filters move onto every input (same meaning: filter each input)."""
    inputs = d.pop("inputs", []) or []
    by_alias = {i.get("alias") or i["measure"]: i for i in inputs}
    extra: dict[str, Any] = {}
    if d.get("filters"):
        extra["filters"] = d.pop("filters")
    d.pop("filters", None)
    if d.get("agg_time_dimension"):
        _bag(d, {"agg_time_dimension": d.pop("agg_time_dimension")})
    d.pop("agg_time_dimension", None)
    calc = dict(d.get("calculation") or {})
    kind = calc.get("kind")
    if kind == "formula":
        calc["inputs"] = [_measure_input(i.get("alias") or i["measure"], by_alias, extra) for i in inputs]
    elif kind in _CALC_SLOTS:
        for slot in _CALC_SLOTS[kind]:
            if slot in calc:
                calc[slot] = _measure_input(calc[slot], by_alias, extra)
        if kind == "window_calculation":
            calc = _fix_window_calculation(calc)
    d["calculation"] = {k: v for k, v in calc.items() if v is not None}
    return d


def _step_sql(d: dict[str, Any], path: tuple[str, ...]) -> Any:
    k = d.get("kind")
    parent = path[-1] if path else ""
    if "id" in d and d["id"] is None:                          # D2-08: parts are values without identity
        d.pop("id")
    if k == "arithmetic":                                      # D2-25
        d["kind"] = "operator"
        if "native_operator" in d:
            d["op_native"] = d.pop("native_operator")
    elif k in _GROUPING_KINDS:
        d["kind"] = _GROUPING_KINDS[k]
        if d["kind"] == "grouping_set" and len(d.get("values", [])) == 1:   # S2-08
            return {"kind": "grouping_expr", "value": d["values"][0]}
    elif k == "values_ref":                                    # J1: one spelling for FROM VALUES
        return {"kind": "derived_table", "query": {"kind": "values", "rows": d["rows"]},
                **({"alias": d["alias"]} if d.get("alias") else {})}
    elif k == "unnest":                                        # J1: UNNEST is a table function call
        out: dict[str, Any] = {"kind": "table_function_ref", "calls": [{"name": "unnest", "args": d["values"]}],
                               "lateral": d.get("lateral", True), "outer": d.get("outer", False)}
        if d.get("alias"):
            out["alias"] = d["alias"]
        if d.get("with_ordinality"):
            out["ordinality"] = "ordinality"
        if d.get("offset_alias"):
            out["ordinality"], out["ordinality_alias"] = "offset", d["offset_alias"]
        return out
    elif k == "table_function" and "call" in d:                # S2-10: kind clash with the definition
        call = d.pop("call")
        d["kind"] = "table_function_ref"
        d["calls"] = [{key: call[key] for key in ("name", "schema_path", "args") if key in call}]
        if d.pop("with_ordinality", False):
            d["ordinality"] = "ordinality"
        if d.get("columns"):
            d["columns"] = [{key: c[key] for key in ("name", "data_type", "path") if key in c} for c in d["columns"]]
    elif k == "window_call":                                   # D2-07
        fn = dict(d.get("function") or {})
        if fn.get("kind") == "function_call":
            fn["kind"] = "window_function_call"
            fn.pop("schema_path", None)
        if d.pop("from_last", False):
            fn["from_last"] = True
        d["function"] = fn
    elif k == "path":                                          # S2-11: accessor per step
        acc = _STEP_ACCESSOR.get(d.pop("syntax", "dot"), "dot")
        d["steps"] = [{**s, "accessor": s.get("accessor", acc)} for s in d.get("steps", [])]
    elif k == "lambda":                                        # T14
        d["params"] = [p if isinstance(p, dict) else {"name": p} for p in d.get("params", [])]
    elif k == "star":
        if d.get("like_pattern"):
            d["pattern"], d["pattern_kind"] = d.pop("like_pattern"), "like"
        d.pop("like_pattern", None)
    elif k == "set_operation":
        cols = d.pop("corresponding_columns", None)
        if cols:
            d["match_columns"] = cols
            d.setdefault("matching", "corresponding")
    elif k == "unpivot" and "name_column" in d:
        d["name_columns"] = [d.pop("name_column")]
    elif k == "insert":                                        # S2-12
        clauses = d.pop("on_conflict", None) or []
        target = d.pop("conflict_target", None) or []
        if len(clauses) > 1:
            raise MigrationError("INSERT with more than one ON CONFLICT clause has no v3 form")
        if clauses:
            c = clauses[0]
            action = "update" if c.get("action") == "update" else "do_nothing"
            d["conflict"] = {"action": action, "target_columns": [{"kind": "column_ref", "column": t} for t in target],
                             **({"assignments": c.get("assignments", [])} if action == "update" else {}),
                             **({"where": c["condition"]} if c.get("condition") else {})}
    elif k == "joined_table" and d.pop("outer_marker", False):   # S2-09: (+) belongs to the column
        _bag(d, {"outer_marker": True})
    if k in ("select", "set_operation", "values"):
        lim = d.get("limit")
        if isinstance(lim, dict) and lim.get("limit_by"):       # S2-24: LIMIT BY is its own clause
            by = lim.pop("limit_by")
            d["limit_by"] = {"count": lim.pop("count"), "by": by,
                             **({"offset": lim.pop("offset")} if lim.get("offset") else {})}
            if not any(lim.get(x) for x in ("count", "offset")):
                d.pop("limit")
        elif isinstance(lim, dict):
            lim.pop("limit_by", None)
        gb = d.get("group_by")
        if isinstance(gb, dict) and gb.pop("with_totals", False):    # D2-24
            gb["modifier"] = "totals"
    if parent == "time_travel" and "kind" in d and "mode" not in d:  # S2-29
        d["mode"] = d.pop("kind")
    if parent == "assignments" and "column" in d:
        col = d.pop("column")
        d["columns"] = [col if isinstance(col, list) else [col]]
    if parent == "clauses" and "matched" in d:                  # MERGE
        matched, by_source = d.pop("matched"), d.pop("by_source", False)
        d["match"] = "matched" if matched else ("not_matched_by_source" if by_source else "not_matched_by_target")
    if parent == "columns" and k is None and "nullable" in d and "statements" in path:   # S2-14 (DDL only)
        if d.pop("nullable") is False:
            d["constraints"] = list(d.get("constraints", [])) + [{"constraint_type": "not_null"}]
    return d


def _step_semantic(d: dict[str, Any], path: tuple[str, ...]) -> Any:
    k = d.get("kind")
    parent = path[-1] if path else ""
    if k == "base_measure":
        if d.get("distinct_key") is not None:                   # M2-16
            dk = d.pop("distinct_key")
            d["dedupe_by"] = dk if isinstance(dk, list) else [dk]
        d.pop("distinct_key", None)
        if isinstance(d.get("non_additive"), list):             # one rule per measure
            rules = d["non_additive"]
            if len(rules) > 1:
                raise MigrationError(f"measure {d.get('name')}: several non_additive rules have no v3 form")
            d["non_additive"] = rules[0] if rules else None
        na = d.get("non_additive")
        if isinstance(na, dict):
            if na.get("choose") in ("min", "max"):              # M2-15
                raise MigrationError(f"measure {d.get('name')}: non_additive choose={na['choose']} must become "
                                     "first/last over an order (tie_break); decide by hand")
            if na.get("nulls") in ("first", "last"):
                _bag(na, {"nulls": na.pop("nulls")})
    elif k == "derived_measure":
        d = _fix_derived_measure(d)
    elif k == "semantic_ref" and d.get("entity_path"):          # J2: relationship path is canonical
        _bag(d, {"entity_path": d.pop("entity_path")})
    if parent == "source" and "kind" not in d:                  # SourceBinding became three classes
        if d.get("relation"):
            d = {"kind": "relation_source", "relation": d["relation"]}
        elif d.get("sql"):
            d = {"kind": "sql_source", "sql": d["sql"]}
        elif d.get("path"):
            d = {"kind": "path_source", "path": d["path"]}
    if parent == "value_domain" and "domain_kind" in d:         # D2-09: one class per type code
        dk = d.pop("domain_kind")
        d["kind"] = _DOMAIN_KINDS.get(dk, dk)
        if d["kind"] == "lookup_domain" and "lookup" in d:
            d["relation"] = d.pop("lookup")
    if parent == "members" and "target" in d and "member" not in d and "kind" not in d:   # M2-04
        d["member"] = {"target": d.pop("target")}
        pres = d.get("presentation") or {}
        if pres.pop("hidden", False):                            # M2-14
            d["visibility"] = "hidden"
    if parent == "presentation" and d.pop("hidden", False):
        _bag(d, {"hidden": True})
    if parent == "relationships" and ("match" in d or "range_end" in d):   # M2-05
        match, range_end = d.pop("match", None), d.pop("range_end", None)
        keys = d.get("keys") or []
        if keys and (match not in (None, "equality") or range_end is not None):
            last = dict(keys[-1])
            if match not in (None, "equality"):
                last["match"] = match
            if range_end is not None:
                last["range_end"] = range_end
            d["keys"] = keys[:-1] + [last]
    if parent == "relationships" and isinstance(d.get("bridge"), str):   # M2-04: a bridge is now hops + keys
        _bag(d, {"bridge": d.pop("bridge")})                     # v2 named only the model; keys must be added by hand
    if parent in ("offset", "window", "interval") and "projects" in path and "unit" in d and "quantity" in d:
        d["grain"] = d.pop("unit")                               # M2-10: GrainDuration takes custom grains
    if parent == "aggregate_functions":                          # M2-07: user aggregates
        moved = {key: d.pop(key) for key in ("builtin", "requires_ordering", "decomposes_into", "approximate") if key in d}
        moved.pop("builtin", None)
        _bag(d, moved)
    return d


# ---------------------------------------------------------------------------
# Integration steps (D-INT-MIGR): governance part, TYPES, physical, knowledge

_REPORT: ContextVar[list[str] | None] = ContextVar("cam_migration_report", default=None)


def _note(message: str) -> None:
    """Record a review warning for the caller of ``migrate(report=...)``."""
    report = _REPORT.get()
    if report is not None:
        report.append(message)


_GOV_KEYS = {"owner", "certification", "sensitivity", "tags", "ai_context"}


def _step_governance(d: dict[str, Any], path: tuple[str, ...]) -> Any:
    """D-GOV-PART / D-INT-GOV: v2 mixin fields (owner, certification,
    sensitivity, tags, ai_context) on any named object become one
    ``stewardship`` part (KNOWLEDGE's ``migrate_v2_governance``)."""
    if "name" in d and _GOV_KEYS & d.keys() and "stewardship" not in d:
        if d.get("certification") == "certified" and d.get("owner") is None:
            _note(f"{d['name']}: v2 certified without an owner -> in_review (no approver to record)")
        return migrate_v2_governance(d)
    return d


_TYPE_KEYS = {"data_type", "to", "returning", "returns", "target_type"}


def _step_types(d: dict[str, Any], path: tuple[str, ...]) -> Any:
    """D-INT-TYPES: a v2 ``core.DataType`` dict ({family, precision, scale,
    length, element, key, members, native_name}) becomes a TYPES shape via
    ``types.from_v2``. The v2 ``native_name`` (and the review notes for the
    two lossy cases: timestamp_tz offset semantics, map value type) are kept
    in a ``cam_v2`` bag on the new type, never dropped. v2 function signatures
    (``return_rule``/``return_family``) and v2 family names in parameter specs
    are mapped too."""
    parent = path[-1] if path else ""
    if (d.get("kind") == "data_type" or ("family" in d and "kind" not in d)) and (
            parent in _TYPE_KEYS or d.get("kind") == "data_type" or parent in ("element", "key", "value")):
        v2 = {k: v for k, v in d.items() if k not in ("kind", "extensions")}
        try:
            new = _type_from_v2(v2).model_dump(mode="json", exclude_defaults=True)
        except ValueError:
            new = {"kind": "opaque_type", "engine": "cam_v2", "native_name": v2.get("native_name") or str(v2.get("family"))}
        bag: dict[str, Any] = {}
        if v2.get("native_name"):
            bag["native_name"] = v2["native_name"]
        if v2.get("family") == "timestamp_tz":
            bag["review"] = "v2 timestamp_tz migrated as instant; check whether the engine keeps the offset"
            _note(f"{'.'.join(path)}: timestamp_tz -> timestamp(instant); review offset semantics")
        if v2.get("family") == "map" and not v2.get("value"):
            bag["review"] = "v2 map had no value type; variant assumed"
            _note(f"{'.'.join(path)}: map value type unknown -> variant; review")
        if d.get("extensions"):
            new["extensions"] = d["extensions"]
        _bag(new, bag)
        return new
    if parent == "signature" and ("return_rule" in d or "return_family" in d):
        rule, fam = d.pop("return_rule", "fixed"), d.pop("return_family", None)
        returns: dict[str, Any] | None = {
            "same_as_input": {"kind": "same_as_argument"}, "array_of_input": {"kind": "array_of_argument"},
            "widened": {"kind": "aggregate_result", "function": "sum"},
            "numeric_double": {"kind": "fixed_return", "data_type": "float64"},
            "sketch": {"kind": "fixed_return", "data_type": "binary"},
        }.get(rule)
        if rule == "fixed" and fam:
            try:
                returns = {"kind": "fixed_return",
                           "data_type": _type_from_v2({"family": fam, "precision": 64 if fam == "integer" else None}
                                                      ).model_dump(mode="json", exclude_defaults=True)}
            except ValueError:
                returns = None
        if returns is not None:
            d["returns"] = returns
        return d
    if parent == "parameters" and isinstance(d.get("families"), list):
        d["families"] = [_V2_FAMILY_TO_V3.get(f, f) for f in d["families"]]
    if parent == "dialects" and d.get("supports"):                 # D-INT-DIALECT: capabilities live on the profile
        _bag(d, {"supports": d.pop("supports")})
    d.pop("supports", None) if parent == "dialects" else None
    if "target_family" in d and d.get("target_family") in _V2_FAMILY_TO_V3:
        d["target_family"] = _V2_FAMILY_TO_V3[d["target_family"]]
    return d


def _migrate_physical(doc: dict[str, Any]) -> dict[str, Any]:
    """ENGINEERING ask: every stored relation goes through
    ``physical.upgrade_v2_relation`` (partitioning/clustering into
    ``storage``); a v2 ``Table.scd_type`` becomes a DimensionTable ROLE in a
    ``migrated_v2`` Warehouse (D-DIM-05). Validity columns and keys cannot be
    inferred, so the role is SCD type 1 with the v2 value parked in a cam_v2
    bag and a review note (never guessed)."""
    roles: list[dict[str, Any]] = []
    for ds in doc.get("data_sources") or []:
        for db in ds.get("databases") or []:
            for sc in db.get("schemas") or []:
                rels = []
                for rel in sc.get("relations") or []:
                    if not isinstance(rel, dict):
                        rels.append(rel)
                        continue
                    new, scd = upgrade_v2_relation(rel)
                    rels.append(new)
                    if scd not in (None, 0, 1, "0", "1", "type0", "type1", "none"):
                        path = ".".join(str(x) for x in (ds.get("name"), db.get("name"), sc.get("name"), rel.get("name")))
                        role = {"kind": "dimension_table", "name": rel.get("name"), "relation": path,
                                "entity": rel.get("name"), "scd_type": "type1"}
                        _bag(role, {"scd_type": scd, "review": "v2 scd_type; declare surrogate/natural keys and "
                                                              "validity columns, then raise scd_type"})
                        roles.append(role)
                        _note(f"{path}: v2 scd_type={scd} -> DimensionTable role (type 1 until keys and validity "
                              "columns are declared)")
                if "relations" in sc:
                    sc["relations"] = rels
    if roles:
        whs = list(doc.get("warehouses") or [])
        whs.append({"name": "migrated_v2", "description": "Dimension roles created from v2 Table.scd_type.",
                    "conformed_dimensions": roles})
        doc["warehouses"] = whs
    return doc


def _migrate_verified_examples(doc: dict[str, Any]) -> dict[str, Any]:
    """KNOWLEDGE ask 3: ``semantic.VerifiedExample`` (SemanticProject.examples)
    becomes a document-level ``knowledge.VerifiedQuery`` (same name, question,
    query; sql text -> one ExpressionText; verified_by/at -> a human
    Verification noted as migrated). Refs to the example by name still
    resolve: the root is the outermost scope (J4)."""
    moved: list[dict[str, Any]] = []
    for proj in doc.get("projects") or []:
        for ex in proj.pop("examples", None) or []:
            vq: dict[str, Any] = {"kind": "verified_query", "name": ex["name"], "question": ex["question"]}
            for k in ("label", "description", "synonyms", "extensions", "onboarding"):
                if k in ex:
                    vq[k] = ex[k]
            if ex.get("semantic_query"):
                vq["semantic_query"] = ex["semantic_query"]
            if ex.get("sql"):
                vq["sql"] = [{"text": ex["sql"]}]
            if ex.get("verified_by") and ex.get("verified_at"):
                vq["verification"] = {"verified_by": {"actor_type": "human", "principal": ex["verified_by"]},
                                      "verified_at": ex["verified_at"], "note": "migrated from v2 VerifiedExample"}
            elif ex.get("verified_by") or ex.get("verified_at"):
                _bag(vq, {"verified_by": ex.get("verified_by"), "verified_at": ex.get("verified_at")})
            moved.append(vq)
    if moved:
        doc["verified_queries"] = list(doc.get("verified_queries") or []) + moved
    return doc


def _session_vars(expr: Any, out: list[str]) -> list[str]:
    if isinstance(expr, dict):
        if expr.get("kind") == "parameter" and expr.get("style") == "session_variable":
            out.append(expr.get("binds") or expr.get("name"))
        for k, v in expr.items():
            if k != "extensions":
                _session_vars(v, out)
    elif isinstance(expr, list):
        for v in expr:
            _session_vars(v, out)
    return out


def _mask_from_v2(mask: Any) -> dict[str, Any]:
    if not isinstance(mask, dict) or mask.get("value") is None:
        return {"kind": "nullify_mask"}
    return {"kind": "constant_mask", "value": mask["value"]}


def _migrate_access_policies(doc: dict[str, Any]) -> dict[str, Any]:
    """M3-01: a v2 AccessPolicy (``policy_kind`` + flat fields) becomes the
    typed ``rule`` of 3.0+. A member grant without members becomes a deny
    rule gated by the policy's condition (LookML access_grant). Leftover v2
    keys go to the cam_v2 bag; an unknown kind is never guessed."""
    out: list[Any] = []
    parked: list[Any] = []
    for p in doc.get("access_policies") or []:
        if not isinstance(p, dict) or "policy_kind" not in p or "rule" in p:
            out.append(p)
            continue
        p = dict(p)
        k = p.pop("policy_kind")
        if k == "row_filter":
            pred = p.pop("predicate")
            p["rule"] = {"kind": "row_filter_rule", "predicate": pred, "binds": sorted(set(_session_vars(pred, [])))}
        elif k == "member_grant" and p.get("allowed_members"):
            p["rule"] = {"kind": "member_grant_rule", "allowed_members": p.pop("allowed_members")}
        elif k == "member_grant" and not p.get("applies_to"):
            p.pop("allowed_members", None)
            parked.append(p)
            _note(f"access policy {p.get('name')}: v2 grant with no members and no targets (a LookML access_grant "
                  "referenced by fields) kept in the document's cam_v2 bag; bind it to members by hand")
            continue
        elif k == "member_grant":
            p.pop("allowed_members", None)
            p["rule"] = {"kind": "deny_rule", "denied_members": p.pop("denied_members", None) or p.get("applies_to") or []}
            _note(f"access policy {p.get('name')}: v2 member grant without members -> deny rule (review)")
        elif k == "column_mask":
            targets = p.pop("masked_members", None)
            if not targets:     # Cube member_masking: the masked members of the models the policy applies to
                inc = [x for ext in (p.get("extensions") or {}).values() if isinstance(ext, dict)
                       for x in ((ext.get("member_masking") or {}).get("includes") or []) if isinstance(x, str)]
                if inc and inc != ["*"]:
                    targets = [f"{m}.{x}" for m in p.get("applies_to") or [] for x in inc]
            targets = targets or p.get("applies_to") or []
            p["rule"] = {"kind": "column_mask_rule", "targets": targets, "strategy": _mask_from_v2(p.pop("mask", None))}
        elif k == "execution":
            p["rule"] = {"kind": "execution_rights_rule", "execute_as": str(p.pop("execute_as", None) or "caller").lower()}
        else:
            raise MigrationError(f"access policy {p.get('name')}: v2 {k!r} policy needs a hand-written rule")
        left = {key: p.pop(key) for key in ("predicate", "allowed_members", "mask", "execute_as", "masked_members")
                if key in p}
        if left:
            _bag(p, left)
        out.append(p)
    if "access_policies" in doc:
        doc["access_policies"] = out
    if parked:
        _bag(doc, {"access_grants": parked})
    return doc


def _primary_entity(model: dict[str, Any]) -> str | None:
    """The entity a bridge joins on: the primary entity, else (an SCD-2
    model) the natural key entity."""
    for kind in ("primary", "natural"):
        hit = [f["name"] for f in model.get("fields") or [] if f.get("kind") == "entity" and f.get("entity_type") == kind]
        if len(hit) == 1:
            return hit[0]
    return None


def _migrate_bridges(doc: dict[str, Any]) -> dict[str, Any]:
    """M3-12: a v2 ``bridge: <model>`` keeps its meaning only as hops. One hop
    is inferred when the bridge model holds entities named like both sides'
    primary entities; otherwise the migration stops (never guessed). The v2
    keys (which joined to the bridge, not to ``to_model``) are dropped."""
    for proj in doc.get("projects") or []:
        models = {m.get("name"): m for m in proj.get("models") or [] if isinstance(m, dict)}
        pname = proj.get("name")
        for r in proj.get("relationships") or []:
            b = r.get("bridge") if isinstance(r, dict) else None
            if not isinstance(b, str):
                continue
            def last(ref: Any) -> str:   # scoped to this project: "proj.model" or "model" (never a suffix match)
                ref = str(ref)
                return ref[len(pname) + 1:] if ref.startswith(f"{pname}.") else ref
            bm, fm, tm = models.get(last(b)), models.get(last(r.get("from_model"))), models.get(last(r.get("to_model")))
            fk, tk = (_primary_entity(fm) if fm else None), (_primary_entity(tm) if tm else None)
            ents = {f["name"] for f in (bm or {}).get("fields") or [] if f.get("kind") == "entity"}
            if not (bm and fk and tk and fk in ents and tk in ents):
                raise MigrationError(f"relationship {r.get('name')}: v2 bridge {b!r} cannot be turned into hops "
                                     "(bridge model entities do not match both sides); write the hops by hand")
            sr = lambda m, f: {"kind": "semantic_ref", "target": f"{pname}.{m}.{f}"}
            f_name, t_name = last(r["from_model"]), last(r["to_model"])
            r["bridge"] = {"hops": [{"model": f"{pname}.{bm['name']}",
                                     "enter_keys": [{"from_key": sr(f_name, fk), "to_key": sr(bm["name"], fk)}],
                                     "exit_keys": [{"from_key": sr(bm["name"], tk), "to_key": sr(t_name, tk)}]}]}
            if r.get("keys"):
                _bag(r, {"keys": r.pop("keys")})
            r["cardinality"] = "many_to_many"
            _note(f"relationship {r.get('name')}: v2 bridge {b} -> one hop through {pname}.{bm['name']}")
    return doc


def _step_v2_vendor(d: dict[str, Any], path: tuple[str, ...]) -> Any:
    """M3-01: MetricFlow ``constant_properties: [[base, conversion]]`` pairs
    become PropertyMatch objects; a dimension that only a vendor bag defines
    (Cube ``switch``) keeps its definition as vendor source text."""
    cp = d.get("constant_properties")
    if isinstance(cp, list):
        d["constant_properties"] = [{"base_field": x[0], "conversion_field": x[1]} if isinstance(x, list) else x
                                    for x in cp]
    if d.get("kind") == "dimension" and not d.get("expression") and not d.get("source_text") and d.get("extensions"):
        import json
        d["source_text"] = [{"text": json.dumps(d["extensions"], sort_keys=True, default=str)}]
        _note(f"dimension {d.get('name')}: defined only by vendor data; kept as source text")
    return d


V3_STEPS: list[Fix] = [_step_sql, _step_semantic, _step_governance, _step_types, _step_v2_vendor]
"""Ordered rewrite steps of the 2.x -> 3.0 migration. Other owners register
their own steps here (append); each step is a pure (dict, key path) -> dict function."""

V3_DOCUMENT_STEPS: list[Callable[[dict[str, Any]], dict[str, Any]]] = [
    _migrate_verified_examples, _migrate_physical, _migrate_access_policies, _migrate_bridges]
"""Whole-document steps of 2.x -> 3.0 that need names along the path or move
objects between collections. They run before the dict-walking ``V3_STEPS``."""


def _v2_to_v3(doc: dict[str, Any]) -> dict[str, Any]:
    """2.x to 3.0: every shape change of 3.0: ``V3_DOCUMENT_STEPS`` then ``V3_STEPS``."""
    import copy
    doc = copy.deepcopy(doc)
    for dstep in V3_DOCUMENT_STEPS:
        doc = dstep(doc)

    def fix(d: dict[str, Any], path: tuple[str, ...]) -> Any:
        for step in V3_STEPS:
            d = step(d, path)
            if not isinstance(d, dict):
                return d
        return d

    out = _walk(doc, fix)
    out["model_version"] = "3.0.0"
    return out


# ---------------------------------------------------------------------------
# 3.x -> 4.0 (decisions 1-4 of v4: one home per fact)


def _bag3(d: dict[str, Any], content: dict[str, Any]) -> None:
    """Park v3 data that v4 has no slot for in a ``cam_v3`` bag (never dropped)."""
    if not content:
        return
    ext = d.get("extensions") or []
    if isinstance(ext, dict):
        ext = [{"vendor": k, "content": v} for k, v in ext.items()]
    d["extensions"] = list(ext) + [{"vendor": "cam_v3", "content": content}]


def _v3_data_sources(doc: dict[str, Any]) -> dict[str, Any]:
    """Decision 3 (engine): ``Dialect`` folds into the EngineProfile. Each
    data source gets ``engine_profile`` from itself, else its dialect's
    profile or family, else its ``engine`` string; ``engine``, ``dialect``
    and ``connection.engine`` go (a disagreement is reported); a dialect's
    ``identifier_quote`` is kept in the cam_v3 bag."""
    dialects = {d.get("name"): d for d in doc.pop("dialects", None) or [] if isinstance(d, dict)}
    for ds in doc.get("data_sources") or []:
        dia = dialects.get(ds.get("dialect")) if ds.get("dialect") else None
        if ds.get("dialect") and dia is None:
            dia = next((d for n, d in dialects.items() if d.get("id") == ds.get("dialect")), None)
        engine = ds.pop("engine", None)
        ds.pop("dialect", None)
        profile = ds.get("engine_profile") or (dia or {}).get("engine_profile") or (dia or {}).get("family") or engine
        if profile is None:
            raise MigrationError(f"data source {ds.get('name')}: no engine, dialect or engine_profile to keep")
        ds["engine_profile"] = profile
        conn = ds.get("connection")
        if isinstance(conn, dict) and conn.get("engine") is not None:
            ce = conn.pop("engine")
            if ce != profile:
                _note(f"data source {ds.get('name')}: connection.engine {ce!r} disagreed with engine profile "
                      f"{profile!r}; the profile is kept")
        if engine is not None and engine != profile:
            _note(f"data source {ds.get('name')}: engine {engine!r} differs from engine_profile {profile!r}; profile kept")
        if dia is not None and dia.get("identifier_quote", '"') != '"':
            _bag3(ds, {"identifier_quote": dia["identifier_quote"]})
    return doc


def _v3_schemas(doc: dict[str, Any]) -> dict[str, Any]:
    """Decision 3 (layer): ``Schema.medallion`` goes; the WarehouseLayer
    listing the schema (which keeps its own ``medallion``) is the home. A
    medallion with no layer listing the schema is kept in the cam_v3 bag."""
    listed = {str(s) for wh in doc.get("warehouses") or [] for layer in wh.get("layers") or []
              for s in layer.get("schemas") or []}
    for ds in doc.get("data_sources") or []:
        for db in ds.get("databases") or []:
            for sc in db.get("schemas") or []:
                if "medallion" in sc:
                    med = sc.pop("medallion")
                    path = ".".join(str(x) for x in (ds.get("name"), db.get("name"), sc.get("name")))
                    if path not in listed and med is not None:
                        _bag3(sc, {"medallion": med})
                        _note(f"schema {path}: medallion {med!r} kept in cam_v3; list the schema in a WarehouseLayer")
    return doc


def _freshness_from_slo(levels: list[Any]) -> tuple[list[Any], dict[str, Any] | None]:
    keep, fresh = [], None
    for sl in levels:
        if isinstance(sl, dict) and sl.get("objective") == "freshness":
            fresh = {"error_after": sl.get("threshold")} if sl.get("threshold") else fresh
        else:
            keep.append(sl)
    return keep, fresh


def _set_freshness(d: dict[str, Any], fresh: dict[str, Any], what: str) -> None:
    st = dict(d.get("stewardship") or {})
    if st.get("freshness") or (st.get("documentation") or {}).get("freshness"):
        _note(f"{d.get('name')}: {what} freshness dropped; stewardship.freshness already states it")
        return
    st["freshness"] = fresh
    d["stewardship"] = st


def _v3_data_projects(doc: dict[str, Any]) -> dict[str, Any]:
    """Decisions 1 and 3 in data projects: an asset's ``relation`` becomes
    ``produces``; SourceTable/Source ``freshness`` and freshness service
    levels move to ``stewardship.freshness`` (the one home); consistency
    ``max_lag`` becomes ``max_lag_behind_source``; a DerivationSpec's
    v3 ``grain`` object keeps its statement."""
    for dp in doc.get("data_projects") or []:
        assets = [t for src in dp.get("sources") or [] for t in src.get("tables") or []]
        assets += list(dp.get("models") or []) + list(dp.get("seeds") or []) + list(dp.get("snapshots") or [])
        for a in assets:
            if "relation" in a and "produces" not in a:
                a["produces"] = a.pop("relation")
            if a.get("freshness"):
                _set_freshness(a, a.pop("freshness"), "v3")
            a.pop("freshness", None)
            if a.get("service_levels"):
                keep, fresh = _freshness_from_slo(a["service_levels"])
                a["service_levels"] = keep
                if fresh:
                    _set_freshness(a, fresh, "service-level")
        for src in dp.get("sources") or []:
            if src.get("freshness"):
                _set_freshness(src, src.pop("freshness"), "v3 source")
            src.pop("freshness", None)
        for art in dp.get("derived_artifacts") or []:
            _v3_artifact(art)
    return doc


def _v3_artifact(art: dict[str, Any]) -> None:
    cons = art.get("consistency")
    if isinstance(cons, dict) and "max_lag" in cons:
        cons["max_lag_behind_source"] = cons.pop("max_lag")


def _v3_pre_aggregations(doc: dict[str, Any]) -> dict[str, Any]:
    """Decision 2: a semantic ``pre_aggregation_spec`` becomes a
    ``derived_artifact`` with ``artifact_kind: pre_aggregation`` (the one
    rollup definition). Its home is the model of its measures, so
    ``derived_from`` stays empty."""
    for proj in doc.get("projects") or []:
        out = []
        for pa in proj.get("pre_aggregations") or []:
            if not isinstance(pa, dict) or pa.get("kind") not in ("pre_aggregation_spec", None):
                out.append(pa)
                continue
            dims = []
            for m in pa.get("dimensions") or []:
                if isinstance(m, dict):
                    dims.append({"target": m["target"], **({"via": m["via"]} if m.get("via") else {})})
                else:
                    dims.append(m)
            spec: dict[str, Any] = {"grain": pa.get("description") or f"one row per kept dimension value"
                                    + (f" per {pa['grain']}" if pa.get("grain") else ""),
                                    "dimensions": dims, "measures": pa.get("measures") or []}
            if pa.get("time_dimension"):
                spec["time_dimension"] = pa["time_dimension"]
                spec["time_grain"] = pa.get("grain") or "day"
            if pa.get("segments"):
                spec["segments"] = pa["segments"]
            new: dict[str, Any] = {"kind": "derived_artifact", "name": pa["name"], "artifact_kind": "pre_aggregation",
                                   "spec": spec}
            strategy = pa.get("strategy")
            if not spec["measures"] and strategy in (None, "rollup"):
                strategy = "original_sql"
                _note(f"pre-aggregation {pa['name']}: no measures -> strategy original_sql (stores the model as is)")
            if strategy:
                new["strategy"] = "rollup_lambda" if strategy == "lambda" else strategy
            for k in ("label", "description", "id", "refresh", "materialized_as", "partition_grain", "extensions",
                      "stewardship", "version"):
                if pa.get(k) is not None:
                    new[k] = pa[k]
            out.append(new)
        if "pre_aggregations" in proj:
            proj["pre_aggregations"] = out
    return doc


def _v3_aggregate_roles(doc: dict[str, Any]) -> dict[str, Any]:
    """Decision 2: an ``aggregate_table`` role is a thin reference. Its v3
    ``grain`` and ``measures`` move to the cam_v3 bag; ``derived`` is set to
    the data project's DerivedArtifact materialized as (or built by) the same
    relation, by exact reference text, when exactly one matches."""
    arts = [(dp.get("name"), a) for dp in doc.get("data_projects") or [] for a in dp.get("derived_artifacts") or []]

    def fix(roles: list[Any]) -> None:
        for r in roles:
            if not isinstance(r, dict) or r.get("kind", "aggregate_table") != "aggregate_table":
                continue
            moved = {k: r.pop(k) for k in ("grain", "measures") if k in r}
            if moved:
                _bag3(r, moved)
            if r.get("derived"):
                continue
            rel = r.get("relation")
            hits = [f"{dpn}.{a['name']}" for dpn, a in arts
                    if rel is not None and rel in (a.get("materialized_as"), a.get("built_by"))]
            if len(hits) == 1:
                r["derived"] = hits[0]
            else:
                _note(f"aggregate table {r.get('name')}: {len(hits)} derived artifacts store {rel}; set ``derived`` by hand")

    for wh in doc.get("warehouses") or []:
        for mart in wh.get("marts") or []:
            fix(mart.get("aggregates") or [])
    return doc


V4_DOCUMENT_STEPS: list[Callable[[dict[str, Any]], dict[str, Any]]] = [
    _v3_data_sources, _v3_schemas, _v3_data_projects, _v3_pre_aggregations, _v3_aggregate_roles]
"""Whole-document steps of 3.x -> 4.0. Other owners append their own."""


def _step_v4(d: dict[str, Any], path: tuple[str, ...]) -> Any:
    """Dict-level 3.x -> 4.0 fixes anywhere: ``max_lag`` in a consistency
    block; KNOWLEDGE's ``migrate_v3_stewardship`` (documentation.freshness ->
    stewardship.freshness)."""
    if (path[-1:] == ("consistency",)) and "max_lag" in d:
        d["max_lag_behind_source"] = d.pop("max_lag")
    if path[-1:] == ("stewardship",):
        from .stewardship import migrate_v3_stewardship
        d = migrate_v3_stewardship(d)
    return d


V4_STEPS: list[Fix] = [_step_v4]


def _v3_to_v4(doc: dict[str, Any]) -> dict[str, Any]:
    """3.x to 4.0: ``V4_DOCUMENT_STEPS`` then ``V4_STEPS``. Reference
    rewriting (decision 4) runs after validation in ``load_document``."""
    import copy
    doc = copy.deepcopy(doc)
    for dstep in V4_DOCUMENT_STEPS:
        doc = dstep(doc)

    def fix(d: dict[str, Any], path: tuple[str, ...]) -> Any:
        for step in V4_STEPS:
            d = step(d, path)
            if not isinstance(d, dict):
                return d
        return d

    out = _walk(doc, fix)
    out["model_version"] = "4.0.0"
    return out


# ---------------------------------------------------------------------------
# Reference rewriting (D3-12, decision 4): old suffix spellings -> exact paths


def rewrite_legacy_refs(doc: CanonicalDocument, report: list[str] | None = None) -> CanonicalDocument:
    """Rewrite every reference that no longer resolves under the v4 rule
    (exact path from the innermost scope, plus the two explicit extensions)
    but did resolve under the OLD rule (a unique dotted suffix among objects
    of the link's role) to that object's exact path. Ambiguous or missing
    targets are reported, never guessed. Used by ``load_document`` for files
    older than 4.0; returns ``doc`` unchanged when nothing needs rewriting."""
    from .core import plays
    from .facade import Catalog
    token = _REPORT.set(report) if report is not None else None
    try:
        cat = Catalog(doc)
        entries = list(cat.unstable.objects())
        renames: dict[tuple[str, str], str] = {}
        bad: set[tuple[str, str]] = set()
        for scope, node, fname, r, role in cat.unstable.unresolved():
            key = r.ref
            hits = {id(o): p for p, o in entries if (p == key or p.endswith("." + key)) and plays(o, role)}
            if len(hits) == 1:
                new = next(iter(hits.values()))
                if renames.setdefault((fname, key), new) != new:
                    bad.add((fname, key))
            else:
                bad.add((fname, key))
                _note(f"{scope or '<root>'}.{fname}: {key!r} matches {len(hits)} {role} objects; fix it by hand")
        from .core import iter_links
        for scope, node in cat.unstable.holders():   # a spelling that still resolves somewhere keeps its meaning there
            for fname, meta, r in iter_links(node):
                if (fname, r.ref) in renames:
                    try:
                        got = cat.unstable.path_of(cat.unstable.resolve(r, meta["target"], scope))
                    except LookupError:
                        continue
                    if got != renames[(fname, r.ref)]:
                        bad.add((fname, r.ref))
                        _note(f"{fname}: {r.ref!r} means different objects in different scopes; fix it by hand")
        for k in bad:
            renames.pop(k, None)
        if not renames:
            return doc
        for (fname, key), new in sorted(renames.items()):
            _note(f"{fname}: {key!r} -> {new!r} (exact path, decision 4)")
        raw = doc.model_dump(mode="json", by_alias=True, exclude_defaults=True)

        def fix(d: dict[str, Any], path: tuple[str, ...]) -> Any:
            for f, v in list(d.items()):
                if isinstance(v, str) and (f, v) in renames:
                    d[f] = renames[(f, v)]
                elif isinstance(v, list):
                    d[f] = [renames.get((f, x), x) if isinstance(x, str) else x for x in v]
            return d

        return CanonicalDocument.model_validate(_walk(raw, fix))
    finally:
        if token is not None:
            _REPORT.reset(token)


MIGRATIONS: list[Migration] = [
    Migration("1.0.0", "2.0.0", "Metrics to two measure classes; Not node; view base rename.", _v1_to_v2),
    Migration("2.0.0", "3.0.0", "J1 one spelling per meaning, J3 owned inputs, value objects without id, "
              "S2/M2 slot moves (_step_sql, _step_semantic), governance part (_step_governance), TYPES shapes "
              "(_step_types), physical layout and SCD roles (_migrate_physical), verified examples -> "
              "verified queries (_migrate_verified_examples), v2 access policies and bridges (M3-01, M3-12).", _v2_to_v3),
    Migration("3.0.0", "4.0.0", "One home per fact: dialects fold into engine profiles, pre-aggregations become "
              "derived artifacts, assets ``produces`` their relation, freshness moves to stewardship, thin aggregate "
              "roles, Schema.medallion goes; then legacy references are rewritten to exact paths.", _v3_to_v4),
]


def migrate(doc: dict[str, Any], target: str = MODEL_VERSION, *, assumed_version: str | None = None,
            report: list[str] | None = None) -> dict[str, Any]:
    """Bring ``doc`` (plain data) to ``target``. A file without
    ``model_version`` is rejected unless ``assumed_version`` says what it is.
    Review warnings (lossy or unverifiable mappings) are appended to ``report``."""
    token = _REPORT.set(report)
    try:
        return _migrate(doc, target, assumed_version)
    finally:
        _REPORT.reset(token)


_FOLDED_ENVELOPES = {"knowledge_document", "observation_log"}
"""Pre-integration KNOWLEDGE envelopes, folded into CanonicalDocument (D-INT-ENVELOPE)."""


def _migrate(doc: dict[str, Any], target: str, assumed_version: str | None) -> dict[str, Any]:
    if doc.get("kind") in _FOLDED_ENVELOPES:
        _note(f"envelope kind {doc['kind']!r} is now canonical_document (D-INT-ENVELOPE)")
        doc = {**doc, "kind": "canonical_document"}
    current = doc.get("model_version") or assumed_version
    if current is None:
        raise MigrationError("document has no model_version; pass assumed_version= to say which version it is")
    if parse_version(current)[0] > parse_version(target)[0]:
        raise MigrationError(f"document version {current} is newer than this library ({target})")
    if parse_version(current)[0] == parse_version(target)[0] and parse_version(current)[1] > parse_version(target)[1]:
        raise MigrationError(f"document version {current} uses a newer MINOR version than this library ({target}): "
                             "it may hold fields this library does not know; upgrade the library")
    doc = {**doc, "model_version": current}
    while parse_version(current)[0] < parse_version(target)[0]:
        step = next((m for m in MIGRATIONS if parse_version(m.from_version)[0] == parse_version(current)[0]), None)
        if step is None:
            raise MigrationError(f"no migration from {current}")
        doc = step.apply(doc)
        current = step.to_version
    return doc


def load_document(text: str, *, assumed_version: str | None = None,
                  report: list[str] | None = None) -> CanonicalDocument:
    """Read YAML or JSON, migrate it to the current model, validate it.
    Migration review warnings go to ``report`` when given."""
    raw = yaml.safe_load(text) or {}
    original = (raw.get("model_version") if isinstance(raw, dict) else None) or assumed_version
    raw = migrate(raw, assumed_version=assumed_version, report=report)
    raw["model_version"] = MODEL_VERSION if parse_version(raw["model_version"])[0] == parse_version(MODEL_VERSION)[0] \
        else raw["model_version"]
    doc = CanonicalDocument.model_validate(raw)
    if original is not None and parse_version(original)[0] < parse_version(MODEL_VERSION)[0]:
        doc = rewrite_legacy_refs(doc, report)
    return doc


_ABSENT = object()


def _effective(full: Any, minimal: Any) -> Any:
    """Keep every value except "nothing" (None, [], {}) that was at its default."""
    if isinstance(full, dict):
        out = {}
        for k, v in full.items():
            if k == "extensions":
                if v:
                    out[k] = v
                continue
            m = minimal.get(k, _ABSENT) if isinstance(minimal, dict) else _ABSENT
            if m is _ABSENT and (v is None or v == [] or v == {}):
                continue
            out[k] = _effective(v, None if m is _ABSENT else m)
        return out
    if isinstance(full, list):
        mins = minimal if isinstance(minimal, list) and len(minimal) == len(full) else [None] * len(full)
        return [_effective(v, m) for v, m in zip(full, mins)]
    return full


def dump_document(doc: CanonicalDocument) -> str:
    """Write YAML with effective values and the model version stamped (J6)."""
    full = doc.model_dump(mode="json", by_alias=True)
    minimal = doc.model_dump(mode="json", by_alias=True, exclude_defaults=True)
    data = _effective(full, minimal)
    data.pop("kind", None)
    data.pop("model_version", None)
    data = {"model_version": doc.model_version, **data}
    return yaml.safe_dump(data, sort_keys=False, allow_unicode=True)
