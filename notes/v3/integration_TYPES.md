# TYPES integration notes (CAM v3)

New modules: `canonical_model/types.py`, `formats.py`, `engines.py`; data in `canonical_model/data/`
(types.yaml, type_fallbacks.yaml, format_tokens.yaml, format_syntaxes.yaml, engines/*.yaml). Tests:
`tests/test_types.py` (110 pass). Matrix: `notes/types_matrix.md` (regenerate with
`python3 -I -c "from canonical_model.engines import matrix_markdown; print(matrix_markdown())"`).
Value classes subclass `core.ValueObject` when present (fallback ModelElement). No `link()` is used in TYPES files,
so FIXER's "link without default is required" change does not affect them.

## FIXER: core.py
- Replace `core.DataType` (and `core.TypeFamily`, `StructMember`) with `types.DataType` (the discriminated union of
  the shape classes; also accepts canonical text such as `"decimal(18,2)"` or `"array<int32>"` via its BeforeValidator).
  Keep a re-export `from .types import DataType, TypeFamily` in core for import stability, or import from types.
- Column/field/parameter types become `formats.TypeUse` (data_type, nullable, formats, unit) where the element needs
  nullability or a format; plain `DataType` where it does not. Move `Column.nullable` into the use or keep both and
  validate they agree (your choice; TYPES prefers TypeUse on Column).
- `core.Duration`/`TimeUnit` stay in core; `types.IntervalType` is the SQL interval *type*, not a duration value.
- Kinds used by TYPES (grep before reusing): simple_type, integer_type, decimal_type, float_type, string_type,
  binary_type, time_type, timestamp_type, interval_type, array_type, struct_field, struct_type, map_type, spatial_type,
  enum_type, range_type, vector_type, opaque_type, collation, physical_unit, currency_unit, canonical_type_spec,
  type_family_spec, type_coercion, fixed_return, same_as_argument, common_supertype_of, array_of_argument,
  aggregate_result, format_* (formats.py), type_use, engine_profile, type_mapping_rule, default_fallback,
  capability_support, identifier_rules, string_semantics, time_zone_behaviour, aggregate_result_rule,
  dialect_settings, connection_property_spec, secret_ref, connection_settings, native_mapping.

## FIXER: functions.py
- `Signature` parameter types: accept a `TypeFamily` (e.g. numeric) or a concrete `DataType`; match with
  `types.family_is_a(arg.family, param_family)` and implicit conversion with `types.coercion(arg, param)`.
- `ReturnRule` → `types.ReturnTypeRule` (FixedReturn, SameAsArgument, CommonSupertypeOf, ArrayOfArgument,
  AggregateResult). Resolve with `types.resolve_return_type(rule, arg_types, engine.aggregate_result)`; without an
  engine the canonical defaults apply.

## FIXER: sql.py
- `Cast(target=...)` takes `types.DataType`; when rendering for an engine call `engines.engine(id).to_native(t)` and
  surface `NativeMapping.quality/reasons` as render warnings (lossy/none).
- `Literal_` should keep the lexeme and type it with `types.literal_type(lexeme)` (exact decimals).
- UNION / CASE / COALESCE result types: `types.common_supertype(*types, max_decimal_precision=profile.max_decimal_precision,
  allow_variant=<engine has VARIANT semantics>)`.
- Date/number formatting calls: `formats.format_call(engine, value_sql, pattern)`; pattern translation `formats.translate`.

## FIXER: facade / parse_sql.py
- When reading DDL or information_schema, map native types with `engines.engine(id).read_column_type(text)` →
  (DataType, nullable-or-None). Unknown spellings come back as `OpaqueType` — count them as coverage gaps.

## ENGINEERING: physical.py
- `DataSource.engine_profile` link to `EngineProfile` is right; the profile id is `engines.WellKnownEngine` or any
  registered id. `Dialect` can shrink to a reference to the profile's `DialectSettings` (identifier quote, limit
  style and feature flags now live in the profile: `IdentifierRules`, `capabilities`). Suggest: drop `Dialect.supports`
  and use `EngineProfile.supports(Capability.qualify)`.
- Connection values: use `engines.ConnectionSettings` (properties + `SecretRef`) on DataSource; never a password field.
- Requested extract/cache engines are registered: `tableau_hyper`, `powerbi`, `cube_store` (DerivedArtifact.engine).
- Storage formats (Parquet, Delta, compression) stay in physical.py; formats.py does not enumerate file formats
  (D-FMT-06). A CSV/JSON source column's parse pattern is `TypeUse.formats.parse`.
- `storage_model` (row/columnar/hybrid) is on the engine profile; per-table overrides (e.g. SQL Server columnstore,
  Oracle In-Memory) belong to physical storage properties.

## KNOWLEDGE
- Quality checks on type conformance can use `TypeUse.formats.parse` (does the text parse) and
  `NativeMapping.effective_quality` (does a derived artifact's engine hold the canonical values: e.g. Power BI
  Decimal Number for a decimal(18,2) measure is lossy). Grain/ranking needs nothing from TYPES.

## Migration v2 → v3 (versioning.py, FIXER)
| v2 | v3 |
|---|---|
| `DataType{family: integer, precision: 8/16/32/64}` | `IntegerType(bits)`; no precision → int32 |
| `decimal{precision, scale}` | `DecimalType(precision, scale)` |
| `float{precision<=24}` / other | `FloatType(32)` / `FloatType(64)` |
| `string{length}` / `binary{length}` | `StringType(length)` / `BinaryType(length)` |
| `date`, `time{precision}`, `timestamp{precision}` | `SimpleType(date)`, `TimeType`, `TimestampType(wall_clock)` |
| `timestamp_tz` | `TimestampType(time_zone=instant)` — **review**: v2 did not say whether the offset is kept |
| `interval` | `IntervalType(fields=mixed)` |
| `uuid/json/variant/null/unknown` | `SimpleType(name)` |
| `geography` | `SpatialType(geography, srid=4326)` |
| `array{element}` / `map{key, value}` / `struct{members}` | `ArrayType` / `MapType` (missing value → variant, **review**) / `StructType` (no members → map<string, variant>) |
| `native_name` | dropped from the type; re-derive with `engine.from_native(native_name)` when the engine is known |
All of this is `types.from_v2(dict)`; the migrator should emit a warning for the two **review** cases.

## Open items for the integrator
- `__init__.py` should export `types`, `formats`, `engines` modules (FIXER owns it).
- JSON Schema export: the shape classes and `TypeUse` need to be reachable from document roots to appear in
  `canonical-model.schema.json`; EngineProfile is reference data (registry), not part of a model document — a
  document references it by id.
