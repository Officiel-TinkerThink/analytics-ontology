# SQL integration notes (v4)

## What SQL offers (stable)
- `parse_sql.parse_detailed(text, dialect)` -> statements, expressions, misfits, comments (positions only), sqlglot_error.
- Statement union: Select/Insert/MultiInsert/Update/Delete/Merge/Create/Copy/OtherStatement (gap)/OutOfScopeStatement
  (category + reason; not a gap).
- `analysis.ddl_layout(create) -> physical.StorageLayout | None` and `analysis.ddl_refresh(create) ->
  (physical.RefreshPolicy | None, physical.RefreshMode | None)`: DDL feeds the physical home, it is not a second home.
- `CopyStatement` and `CreateStatement.clone_of` / `query` are lineage edges (load / clone / CTAS).
- `analysis.ident_key(name, quoted, dialect)`; `output_columns(q, dialect, member_name)` (SemanticRef names need a
  resolver; no last-segment matching).
- `analysis.check_query(node, dialect=None, functions=None)`; `analysis.literal_type_of(literal, dialect)`.
- `render_sql.render(statement_or_query, dialect)`; raises `Unrenderable` on gaps.

## Asks
- COHERENCE: (1) lineage_graph may read `CopyStatement` (source stage/query -> target table) and
  `CreateStatement.clone_of` as edges, and use `ddl_layout` / `ddl_refresh` when a relation is built from parsed DDL.
  (2) `analysis.py:389` suffix match: done (removed; member_name resolver).
- TYPES: none open; Q05 uses `EngineProfile.literal_type` / `common_supertype`. Dialect->engine id map lives in
  `analysis._DIALECT_ENGINE` (tsql/fabric->sqlserver, hive/spark2->spark); a `engines.engine_for_dialect()` in TYPES
  would make it one home.

## Deferred (owner trade-offs)
- Full name binder with per-engine case folding (lead decision 9): names kept as written + quoting flags only.
- ALTER statements (40 stress gaps; schema evolution is read from catalog metadata today), MySQL multi-table UPDATE.
