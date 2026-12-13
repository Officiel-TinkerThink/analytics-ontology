# Parser coverage (FIXER, v3) — canonical_model/parse_sql.py

Run: `cd /root/v3/canonical-model && python3 -I tests/test_parser.py` (corpus files read as JSON, never executed;
every clean statement also round-trips dump -> validate -> equal; `analysis.check_query` runs on every tree, 0 crashes).
sqlglot 30.40.0. "clean" = parsed and mapped with zero misfits (no opaque node, no held fragment, nothing dropped).

| set | items | clean | misfit | out of scope (GRANT, SET, ... kept as OtherStatement) | sqlglot failed | crash | clean / all | clean / in-scope parsed |
|---|---|---|---|---|---|---|---|---|
| corpus.json | 5,598 | 5,565 | 0 | 0 | 33 | 0 | **99.41%** | **100%** |
| stress.json | 1,005 | 797 | 46 | 162 | 0 | 0 | 79.3% | **94.5%** (797/843) |
| r2 probes.json | 124 | 113 | 6 | 4 | 1 | 0 | 91.1% | 95.0% |

Round 2 for comparison (same corpus, v2 model): corpus 5,557 clean + 8 misfit; stress 733 clean, 110 misfit;
probes 95 clean, 24 misfit.

Remaining stress misfits (46 items): bare.alias 6 (top-level `x AS y` outside a select), create.body 5,
expr.unhandled 4, create.column_constraint 3 (Teradata/MySQL options: CHARACTER SET, UPPERCASE, FORMAT ...),
insert.if_exists 3, stmt.target_not_table 3, window.function_kind 2, datatype.map_value 2 (TYPES),
query.parenthesized_alias 2, from.nested_comma 2, create.indexes 2, create.view_without_query 2,
and 1 each: interval.unit, datatype.family, pivot.aggregate, from.paren_alias, update.multi_table, is.test,
datatype.struct_unnamed, join.outer_without_condition, join.straight, call.ignorenulls_on_scalar, insert.where.
Every one is recorded as a Misfit with a stable code; untyped SELECT clauses are kept as `unmodeled`
OpaqueFragments (counted as gaps by `analysis.gaps`), and a model rejection becomes a `model.rejected` misfit,
never an exception.
