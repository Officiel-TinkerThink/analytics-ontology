# SQL findings status (round-3 S3-xx), v4

| id | status | notes |
|---|---|---|
| S3-01 OUTER vs CROSS APPLY | fixed | OUTER APPLY -> LEFT lateral join ON TRUE, CROSS APPLY -> cross; also for table functions (T-SQL `CROSS APPLY STRING_SPLIT`, `OUTER APPLY OPENJSON`). |
| S3-02 phantom WITH ORDINALITY | fixed | `offset=False` no longer counts; audit checks ordinality is written. |
| S3-03 ClickHouse parametric aggregate | fixed | `parameters=(0.5, 0.9), args=(x,)`. |
| S3-04 canonical argument order, SAFE., intervals | fixed | Arguments re-read from source; `FunctionCall.safe`; `IntervalLiteral` from `exp.Interval`; unmatched calls -> OpaqueExpression. Synonym read-back (MySQL substr/mid, CURRENT_TIMESTAMP without parens) only from the source text. |
| S3-05 jsonb operators | fixed | `@?`, `@@` -> `Operator(op=other, op_native=...)`; never a name from a sqlglot class. |
| S3-06 Snowflake FLATTEN | fixed | Name `flatten` from source, named arguments kept, no invented alias columns. |
| S3-07 Snowflake paths | fixed | `v:a.b[0]` -> colon, dot, bracket PathSteps. |
| S3-08 ORDER BY 1 in OVER / aggregates | fixed | Constant literal; Q07 no longer fires; no injected frames (LAST_VALUE). |
| S3-09 ungrouped column (Q08) | fixed | Plain case, HAVING without GROUP BY, ORDER BY; dialect severity; PK functional dependency needs the catalog. |
| S3-10 other check_query misfires | fixed | Q01 outer reference, Q03 inside ORDER BY/FILTER/WITHIN GROUP, Oracle nested aggregates, Q05 widths + constant-row typing (ragged VALUES rejected by the model). Critic probe set: 62/70 exact, the other 8 acceptable ("?" wants, enum spelling). |
| S3-11 identifier folding | fixed (cheap part) | `ident_key` per dialect in scope, join_keys, correlation, normalize. Full binder deferred (lead decision 9). |
| S3-12 twenty slots not filled | fixed 19 / partly 1 | All slots filled; INSERT OVERWRITE DIRECTORY: Hive form maps (`STORED AS` held as misfit), Spark `USING parquet` form fails inside sqlglot. |
| S3-13 double encodings | fixed | DatePart node; validators for the J1 list; v3 shapes migrate. |
| S3-14 in-scope statements as out of scope | fixed | DuckDB PIVOT statement, INSERT ALL/FIRST, MV WITH [NO] DATA, CLONE, COPY INTO, top-level VALUES; typed OutOfScopeStatement counted apart from gaps. Remaining stress gaps: ALTER (40); CREATE TEMPORARY FUNCTION / UNIQUE INDEX now out of scope. |
| S3-15 time-travel points | fixed | `PointKind`, `TimeTravelMode.as_of_offset`. |
| S3-16 data-engineering DDL | fixed | partition_by / cluster_by / DdlRefresh, `CreateKind.dynamic_table`; converters `analysis.ddl_layout` / `ddl_refresh` to physical; BigQuery MV refresh options; RANGE/LIST/HASH partition methods. |
| S3-17 item_kind / output_columns / join_keys / normalize | fixed | Ordinals/aliases resolved; pg cast name (dialect param); `alias_columns`; Oracle (+) where_outer; NATURAL flagged; IN items sorted. |
| S3-18 small leftovers | mostly fixed | Fixed: top-level VALUES, `x[a, b]`, substr, comments as positions, injected frame, unnamed STRUCT, set-op arm subquery. Held as misfits: `IS ?`, MySQL multi-table UPDATE, INSERT ... IF EXISTS, bpchar without length. |
| S3-19 types LUB | TYPES-owned; consumed | analysis uses `EngineProfile.literal_type` / `common_supertype`. |
| S3-20 source-text audit | fixed | `faithfulness_issues` in tests/test_parser.py. |
