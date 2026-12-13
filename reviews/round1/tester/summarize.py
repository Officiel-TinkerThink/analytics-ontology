"""Group raw misfit kinds into report ids (T01...), compute instance-level coverage per source.
Usage: python3 -I summarize.py  (reads results.json, misfit_kinds_raw.json; writes summary.json, summary.md)"""
import json, os, re, collections
HERE = os.path.dirname(os.path.abspath(__file__))
R = json.load(open(os.path.join(HERE, "results.json")))
RAW = json.load(open(os.path.join(HERE, "misfit_kinds_raw.json")))

# (id, severity, title, regex over raw kinds)
GROUPS = [
    ("T01", "critical", "Query output columns have no legal owner (has_field source_card 1)", r"^card_source:has_field:OutputColumn$"),
    ("T02", "critical", "CTE/derived OutputColumn owned twice (produces + has_field)", r"^multiple_composition_owners:OutputColumn"),
    ("T03", "critical", "Query-local relations have no owner (DerivedTable, Lateral, Values, Unnest, TableFunctionCall)", r"^orphan_part:(DerivedTable|LateralSubquery|ValuesRelation|UnnestRelation|TableFunctionCall):"),
    ("T04", "critical", "Expressions in ORDER BY / GROUP BY / PARTITION BY / window ORDER / GROUPING SETS / DISTINCT ON / USING have no owner", r"^(orphan_part:(ColumnReference|AggregateCall|OperatorExpression|FunctionCall|ConditionalExpression|CastExpression|Literal|Condition):|using_keys_unowned)"),
    ("T05", "major", "Comma-join keys land on a later Join (join order is a graph, not FROM order)", r"^comma_join_key_on_later_join$"),
    ("T06", "major", "Window and WITHIN GROUP SortKeys break has_sort_key source_card 1", r"^card_source:has_sort_key:SortKey$"),
    ("T07", "major", "Keyword arguments (EXTRACT(YEAR ...), date parts) forced to string Literal", r"^keyword_argument_as_literal$"),
    ("T08", "major", "SELECT * cannot produce its OutputColumns", r"^star_output_columns_unknown$"),
    ("T09", "major", "SelectItem.item_kind cannot classify subquery items and window-over-aggregate items", r"^ambiguous_item_kind$"),
    ("T10", "major", "SetOperation has no output columns; lineage card 1 names one operand", r"^set_operation_output_columns_unheld$"),
    ("T11", "major", "Boolean expression used as predicate (WHERE flag, ON TRUE, IS TRUE) is not a PredicateNode", r"^(non_predicate_in_predicate_slot|is_true_false_unheld)$"),
    ("T12", "major", "EXISTS has no left operand (left_operand card 1)", r"^exists_has_no_left_operand$"),
    ("T13", "major", "Non-SELECT statements: INSERT/CTAS targets, UPDATE/DELETE/MERGE, INSERT VALUES", r"^(statement_target_unheld|dml_statement_unheld|values_statement_no_query_expression|card_target:has_root:Query)$"),
    ("T14", "major", "Simple CASE operand has no slot", r"^simple_case_operand_unheld$"),
    ("T15", "minor", "NOT has three encodings (negative operator, negated flag, ConditionGroup not)", r"^ambiguous_not_encoding$"),
    ("T16", "minor", "Row-level calculation forced to item_kind=dimension", r"^row_level_calc_forced_dimension$"),
    ("T17", "minor", "YAML bug: DataTypeFamily 'null' loads as YAML null, so NULL literals fail the enum", r"^enum_value_invalid:Literal.literal_type$"),
    ("T18", "minor", "Grouping: ROLLUP/CUBE set meaning ambiguous, mixed modes, nested grouping constructs", r"^(rollup_cube_sets_ambiguous|mixed_grouping_mode|nested_grouping_construct)$"),
    ("T19", "minor", "Parenthesized join group (a JOIN b) as one join operand", r"^parenthesized_join_group$"),
    ("T20", "minor", "UNNEST / table function / VALUES / LATERAL VIEW: no link to arguments or rows; their columns have no producer", r"^(unnest_or_function_argument_unheld|table_function_arguments_unheld|values_rows_unheld|unheld_clause:laterals|unheld_table_arg:laterals|card_target:has_field:(UnnestRelation|TableFunctionCall)|card_target:output_lineage:OutputColumn|card_source:produces:OutputColumn)$"),
    ("T21", "minor", "RowLimit limit/offset integer only (LIMIT ?, LIMIT (SELECT ...), LIMIT 1+1)", r"^row_limit_not_integer$"),
    ("T22", "minor", "Long tail", r".*"),
]
def group_of(k):
    for gid, sev, title, rx in GROUPS:
        if re.search(rx, k): return gid
SEV = {g[0]: g[1] for g in GROUPS}
TITLE = {g[0]: g[2] for g in GROUPS}

SRC_ORDER = ["tpch", "tpcds", "spider", "classical", "bird_sqlite", "bird_mysql", "bird_postgresql", "metricflow", "stress"]
cov = {s: collections.Counter() for s in SRC_ORDER}
grp_q = collections.defaultdict(collections.Counter)  # gid -> source -> queries
grp_occ = collections.Counter()
grp_kinds = collections.defaultdict(collections.Counter)
per_query = []
for r in R:
    s = r["source"]
    cov[s]["items"] += 1
    if r["status"] not in ("query", "statement"):
        cov[s][r["status"]] += 1; continue
    cov[s]["decomposed"] += 1
    gs = collections.Counter()
    for k, n in (r.get("misfits") or {}).items():
        gid = group_of(k); gs[gid] += n; grp_kinds[gid][k] += n
    for gid, n in gs.items(): grp_q[gid][s] += 1; grp_occ[gid] += n
    strict = not gs
    no_t01 = not (set(gs) - {"T01"})
    no_t01_t02_t03 = not any(SEV[g] != "critical" for g in gs)
    no_crit_major = not any(SEV[g] == "minor" for g in gs)
    cov[s]["strict"] += strict; cov[s]["no_T01"] += no_t01; cov[s]["no_T01_T03"] += no_t01_t02_t03; cov[s]["no_crit_major"] += no_crit_major
    if r["status"] == "query": cov[s]["queries"] += 1
    else: cov[s]["statements"] += 1
    cov[s]["objects"] += r.get("n_objects", 0); cov[s]["links"] += r.get("n_links", 0); cov[s]["forced_names"] += r.get("forced_names", 0)
    cov[s]["forced_unknown_type"] += r.get("forced_unknown_type", 0)
    per_query.append({"id": r["id"], "source": s, "status": r["status"], "groups": dict(gs), "rules": r.get("rules", {}),
                      "valid_strict": strict, "valid_except_T01": no_t01, "n_objects": r.get("n_objects"), "n_links": r.get("n_links")})
rules = collections.defaultdict(collections.Counter)
for r in R:
    for k in (r.get("rules") or {}): rules[k][r["source"]] += 1

def ex_for(gid, n=2):
    out = []
    for k, _ in grp_kinds[gid].most_common():
        for x in RAW[k]["examples"]:
            if len(out) < n and all(o["id"] != x["id"] for o in out): out.append(dict(x, kind=k))
    return out

summary = {"coverage": {s: dict(v) for s, v in cov.items()},
           "groups": {gid: {"severity": SEV[gid], "title": TITLE[gid], "queries": sum(grp_q[gid].values()), "occurrences": grp_occ[gid],
                            "by_source": dict(grp_q[gid]), "raw_kinds": dict(grp_kinds[gid]), "examples": ex_for(gid, 3)} for gid in sorted(grp_q)},
           "rules": {k: dict(v) for k, v in rules.items()}}
json.dump(summary, open(os.path.join(HERE, "summary.json"), "w"), indent=1)
json.dump(per_query, open(os.path.join(HERE, "per_query.json"), "w"))

L = []
L.append("| source | items | decomposed | strict valid | valid if T01 fixed | valid if critical T01-T04 fixed | valid if critical+major fixed |")
L.append("|---|---|---|---|---|---|---|")
tot = collections.Counter()
for s in SRC_ORDER:
    v = cov[s]; d = v["decomposed"] or 1
    for k in ("items", "decomposed", "strict", "no_T01", "no_T01_T03", "no_crit_major"): tot[k] += v[k]
    L.append(f"| {s} | {v['items']} | {v['decomposed']} | {v['strict']/d:.1%} | {v['no_T01']/d:.1%} | {v['no_T01_T03']/d:.1%} | {v['no_crit_major']/d:.1%} |")
d = tot["decomposed"]
L.append(f"| **all** | {tot['items']} | {d} | {tot['strict']/d:.1%} | {tot['no_T01']/d:.1%} | {tot['no_T01_T03']/d:.1%} | {tot['no_crit_major']/d:.1%} |")
L.append("")
for gid in sorted(grp_q):
    g = summary["groups"][gid]
    L.append(f"{gid} [{g['severity']}] {g['title']}: {g['queries']} queries, {g['occurrences']} occurrences; {g['by_source']}")
    for x in g["examples"]: L.append(f"    {x['id']}: {x['sql'][:110]}  ({x['kind']})")
    if gid == "T22":
        for k, n in grp_kinds[gid].most_common(): L.append(f"      {k}: {n}")
L.append("")
for k, v in sorted(rules.items()): L.append(f"{k}: {sum(v.values())} {dict(v)}")
L.append("")
L.append("other statuses: " + str({s: {k: v for k, v in cov[s].items() if k in ('parse_error', 'corrupt_input', 'out_of_scope', 'decomposer_error')} for s in SRC_ORDER}))
L.append(f"objects {sum(cov[s]['objects'] for s in SRC_ORDER)}, links {sum(cov[s]['links'] for s in SRC_ORDER)}, forced names {sum(cov[s]['forced_names'] for s in SRC_ORDER)}, forced unknown data_type {sum(cov[s]['forced_unknown_type'] for s in SRC_ORDER)}")
open(os.path.join(HERE, "summary.md"), "w").write("\n".join(L))
print("\n".join(L))
