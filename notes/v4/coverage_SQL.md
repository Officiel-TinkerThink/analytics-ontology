# SQL coverage, faithfulness and round trip (v4, 2026-12-12)

Run: full corpus and stress set, parsed as data (never executed), with `CAM_FULL_CORPUS=1` semantics
(script equivalent of tests/test_parser.py `run(..., round_trip=True)` plus tests/test_render.py round trip).

## Corpus (/root/corpus/out/corpus.json, 5,598 items: sqlite 4,331, postgres 500, mysql 500, duckdb 267)
| status | n | share |
|---|---|---|
| clean (typed CAM, JSON round trip equal) | 5,565 | 99.41% |
| sqlglot_failed (sqlglot cannot parse; not a CAM gap) | 33 | 0.59% |
| misfit / gap / out_of_scope / crash | 0 | 0% |
Clean share of the statements sqlglot parses: 100%. (v3: 5,558 clean + 7 misfits `call.unwritten`; fixed by reading
MySQL synonyms such as substr / CURRENT_TIMESTAMP back from the source.)

## Faithfulness against the SOURCE TEXT (S3-20)
Every function name, column, string literal, date part (as written), keyword, window frame, ordinality, native
operator, pseudo column, path field and CROSS join in the CAM tree must be written in the source.
- Corpus: 0 of 5,565 scanned items flagged (0.00%).
- Stress: 1 of 1,005 flagged before the audit learned `STRAIGHT_JOIN` (audit fix, not a parser fault) -> 0.

## Round trip CAM -> SQL (render_sql) -> sqlglot, compared with the source's sqlglot tree
- Corpus: 5,508 of 5,508 renderable statements equal (100%); 0 unrenderable. (Before the resume fix: 5,461/5,501;
  all 40 differences were `NOT LIKE` rendered as `NOT (x LIKE p)`.)
- JSON round trip (model_dump_json -> validate) equal on every clean corpus statement.

## Stress (/root/corpus/out/stress.json, 1,005 items)
| status | n |
|---|---|
| clean | 806 |
| out_of_scope (OutOfScopeStatement, by design) | 111 (+4 after the last fix): administration 39, session 30, plan_tooling 14, procedural 12, access_control 12, transaction 4 |
| gap (OtherStatement) | 40: ALTER 40 (CREATE TEMPORARY FUNCTION / UNIQUE INDEX now out_of_scope: 115) |
| misfit (held, never silent) | 44: bare.alias 6, create.body 5, expr.unhandled 4, extract.field 3, create.column_constraint 3, insert.if_exists 3, others 1-2 each |
| crash | 0 |

Deferred: ALTER statements; MySQL multi-table UPDATE; `IS ?`; INSERT ... IF EXISTS; full name binder (lead decision 9).
