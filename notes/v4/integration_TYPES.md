# TYPES integration notes (v4): what others can use, and asks

## Homes TYPES owns (use these, do not duplicate)
- **Time-grain lattice** (the one copy): `types.rolls_up_to(fine, coarse, calendar=None) -> bool` and
  `types.grain_relation(stored, asked, calendar=None) -> "exact" | "rollup" | "coarser" | "incompatible"`.
  Grains may be `core.TimeUnit`, a grain object with `.unit` or `.custom.ref`, or a string
  (`TIME_GRAINS`: standard units, week, iso_week, iso_year, half_year, fiscal_month/quarter/half/year,
  retail_week/month/quarter/year). `calendar` is a `types.CalendarRules` or a semantic Calendar with the same
  attribute names (`calendar_kind`, `fiscal_year_start_month`, `week_start`). Week never rolls up to month,
  quarter or year; fiscal quarter equals calendar quarter only when the fiscal year starts in 1/4/7/10.
- **Engine profile = the engine and its dialect**: `engines.engine_registry().get(id)`; `profile.dialect`
  (format syntax and SQL settings), `profile.identifiers.normalize(name, quoted, object_class)`,
  `profile.supports(cap)` (now `Support.unknown` for unlisted), `profile.at_version(v)`, `profile.needs_recheck()`.
- **Reading catalog column types**: `profile.read_native(text) -> NativeReading(data_type, quality, reasons, requires, nullable)`;
  `from_native(text)` still returns the type only.
- **Types of VALUES and UNION**: `types.common_row_type(*rows)` or `profile.common_supertype(*types)` and
  `profile.literal_type(lexeme)` (engine rules for untyped string literals and decimal overflow).
- **Secret check**: `engines.looks_like_secret_value(value) -> reason | None`; `engines.SecretRef`.
- `engines.StorageModel` stays the one enum; `NativeMapping.requires` lists extensions (PostGIS, pgvector).

## Asks
- **COHERENCE**: (1) delegate `core.TimeUnit.rolls_up_to` and `core.grain_rolls_up` to `types.rolls_up_to` /
  `types.grain_relation` (lazy import inside the function to avoid a cycle: types imports core). (2) Done on my
  side: `Support.unknown`; `ConnectionSettings.engine` is optional and deprecated — please have the v3→v4
  migration drop it (or move it to `DataSource.engine_profile` when that is empty) and report a disagreement.
  (3) `engines.StorageModel` kept. (4) Physical column reading can use `read_native` to keep quality and reasons.
  (5) The package `__init__` currently fails (`semantic.PreAggregationSpec`), so `python3 -I -m pytest tests/test_types.py`
  fails at collection; my tests pass with a stubbed package.
- **KNOWLEDGE**: (1) `knowledge.grain_match` and `_UNIT_ORDER`: use `types.grain_relation` (pass the calendar when
  known); add the snapshot / semi-additive flag and prefer exact over rollup in the score (L3-14). (2) L3-01:
  `governance.HashMask.salt_secret` should be a `SecretRef`, or checked with `engines.looks_like_secret_value`.
- **SQL**: Q05 and S3-19: use `types.common_row_type` for VALUES and set-operation arms, and
  `EngineProfile.literal_type` / `common_supertype` so Postgres `SELECT 1 UNION SELECT '2'` types as integer.
- **Everyone**: engine facts carry `verified_against` dates; `needs_recheck()` is true after 180 days or while a
  profile lists `unverified` facts, so the docs pages should be re-checked periodically.
