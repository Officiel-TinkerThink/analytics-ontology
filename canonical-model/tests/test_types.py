"""Tests for canonical types, the coercion lattice, the time-grain lattice, engine profiles, credentials and formats (TYPES, CAM v4)."""
from __future__ import annotations

import itertools
import sys
from pathlib import Path

import pytest
import yaml

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from canonical_model import engines as E  # noqa: E402
from canonical_model import formats as F  # noqa: E402
from canonical_model import types as T  # noqa: E402

DATA = Path(T.DATA_DIR)
P = T.parse_type
ENGINES = E.engine_registry().ids()
SQL_ENGINES = [e for e in ENGINES if e not in ("powerbi", "cube_store", "tableau_hyper")]
SCALARS = [P(x) for x in (
    "null", "boolean", "int8", "int16", "int32", "int64", "uint8", "uint32", "decimal(10,2)", "decimal(18,4)",
    "decimal(38,0)", "float32", "float64", "varchar(10)", "varchar(200)", "string", "date", "time(3)",
    "timestamp(3)", "timestamp(6)", "timestamp(6) with local time zone", "timestamp(6) with time zone",
    "interval year to month", "interval day to second(6)", "interval", "uuid", "json", "variant", "bytes")]


# ---------------------------------------------------------------- data files validate

def test_type_catalog_loads_and_examples_parse():
    cat = T.type_catalog()
    assert len(cat.ids()) >= 55
    for tid in cat.ids():
        spec = cat.spec(tid)
        assert spec.why_family, tid
        if spec.example:
            assert P(spec.example).canonical_id == tid


def test_every_data_file_validates():
    assert T.TypeCatalog.load()
    assert F.FormatSyntaxRegistry.load()
    assert E.default_fallbacks()
    reg = E.EngineRegistry.load()
    files = sorted((DATA / "engines").glob("*.yaml"))
    assert {f.stem for f in files} == set(reg.ids())
    for f in files:
        raw = yaml.safe_load(f.read_text())
        assert raw["docs"].get("types", "").startswith("https://") or raw.get("based_on"), f.name


def test_every_canonical_id_has_a_sample():
    assert set(E.SAMPLE_TYPES) | {"unknown"} == set(T.type_catalog().ids())


@pytest.mark.parametrize("text", list(E.SAMPLE_TYPES.values()))
def test_canonical_text_round_trip(text):
    assert P(P(text).render()).render() == P(text).render() == text


# ---------------------------------------------------------------- family taxonomy

def test_family_taxonomy():
    assert T.family_is_a("integer", "exact_numeric") and T.family_is_a("integer", "numeric")
    assert T.family_is_a("float", "approximate_numeric") and not T.family_is_a("float", "exact_numeric")
    assert T.family_is_a("timestamp", "temporal") and T.family_is_a("array", "nested")
    assert P("int32").family == T.TypeFamily.integer


# ---------------------------------------------------------------- lattice properties

def test_widening_is_reflexive():
    for t in SCALARS:
        assert T.widens(t, t)


def test_widening_is_transitive():
    for a, b, c in itertools.product(SCALARS, repeat=3):
        if T.widens(a, b) and T.widens(b, c):
            assert T.widens(a, c), (a.render(), b.render(), c.render())


def test_null_is_bottom():
    for t in SCALARS:
        assert T.widens(P("null"), t)
        assert T.common_supertype(P("null"), t).result == t


def test_least_upper_bound_is_an_upper_bound_and_commutative():
    for a, b in itertools.combinations(SCALARS, 2):
        try:
            ab = T.common_supertype(a, b)
        except T.NoCommonType:
            with pytest.raises(T.NoCommonType):
                T.common_supertype(b, a)
            continue
        ba = T.common_supertype(b, a)
        assert ab.result.render() == ba.result.render(), (a.render(), b.render())
        assert T.coercion(a, ab.result) is not None and T.coercion(b, ab.result) is not None
        if T.widens(a, b):
            assert ab.result == b


def test_least_upper_bound_is_least_within_its_family():
    """No other scalar of the join's family that both inputs widen to is below
    the join. Across families the order is not a lattice (int8 and uint32 both
    fit decimal(18,4) and int64, which are incomparable); the join then prefers
    to stay in the inputs' family (D-TY-07)."""
    for a, b in itertools.combinations(SCALARS, 2):
        try:
            j = T.common_supertype(a, b)
        except T.NoCommonType:
            continue
        if j.safety not in (T.CastSafety.identity, T.CastSafety.safe):
            continue
        for c in SCALARS:
            if T.widens(a, c) and T.widens(b, c) and c.family == j.result.family:
                assert T.widens(j.result, c), (a.render(), b.render(), j.result.render(), c.render())


def test_lub_examples():
    lub = lambda *xs: T.common_supertype(*map(P, xs)).result.render()  # noqa: E731
    assert lub("int32", "int64") == "int64"
    assert lub("int64", "decimal(10,2)") == "decimal(21,2)"
    assert lub("int32", "float64") == "float64"
    assert lub("date", "timestamp(3)") == "timestamp(3)"
    assert lub("varchar(10)", "varchar(200)") == "varchar(200)"
    with pytest.raises(T.NoCommonType):
        T.common_supertype(P("string"), P("int32"))
    assert T.common_supertype(P("string"), P("int32"), allow_variant=True).result.render() == "variant"
    assert T.common_supertype(P("int64"), P("float64")).safety == T.CastSafety.lossy


def test_comparability_and_orderability():
    assert T.comparable(P("int32"), P("decimal(10,2)"))
    assert not T.comparable(P("string"), P("int32"))
    assert T.orderable(P("date")) and not T.orderable(P("json"))


# ---------------------------------------------------------------- function result types

def test_aggregate_results_per_engine():
    i32, i64, dec = P("int32"), P("int64"), P("decimal(10,2)")
    assert T.canonical_aggregate_result("sum", i32).render() == "int64"
    assert E.engine("postgres").aggregate_result("sum", i32).render() == "int64"
    assert E.engine("sqlserver").aggregate_result("sum", i32).render() == "int32"
    assert E.engine("sqlserver").aggregate_result("avg", i32).render() == "int32"
    assert E.engine("duckdb").aggregate_result("sum", i32).render() == "int128"
    assert E.engine("bigquery").aggregate_result("avg", i64).render() == "float64"
    assert E.engine("redshift").aggregate_result("avg", i32).render() == "int64"
    assert E.engine("databricks").aggregate_result("sum", dec).render() == "decimal(20,2)"
    assert E.engine("snowflake").aggregate_result("avg", dec).render() == "decimal(38,8)"  # s + 6
    rule = T.AggregateResult(function="avg")
    assert T.resolve_return_type(rule, (i32,), E.engine("sqlserver").aggregate_result).render() == "int32"
    assert T.resolve_return_type(rule, (i32,)).render() == "decimal(38,6)"


def test_literal_types_keep_exact_decimals():
    assert T.literal_type("1.10").render() == "decimal(3,2)"
    assert T.literal_type("1e3").render() == "float64"
    assert T.literal_type("TIMESTAMP '2024-01-01 10:00:00+02:00'").canonical_id == "timestamp_tz"


# ---------------------------------------------------------------- engine mappings

@pytest.mark.parametrize("eid", ENGINES)
def test_every_canonical_type_reaches_a_native_type(eid):
    prof = E.engine(eid)
    for cid, text in E.SAMPLE_TYPES.items():
        if cid == "opaque" and eid != "postgres":
            with pytest.raises(E.NoNativeType):
                prof.to_native(text)
            continue
        m = prof.to_native(text)
        assert m.native
        if m.quality != E.MappingQuality.exact:
            assert m.reasons, (eid, cid)
        if m.quality == E.MappingQuality.none:
            assert m.fallback_used


@pytest.mark.parametrize("eid", ENGINES)
def test_exact_mappings_round_trip(eid):
    prof = E.engine(eid)
    exact = 0
    for cid, text in E.SAMPLE_TYPES.items():
        try:
            m = prof.to_native(text)
        except E.NoNativeType:
            continue
        if m.effective_quality == E.MappingQuality.exact:
            exact += 1
            assert prof.from_native(m.native).render() == text, (eid, cid, m.native)
    assert exact >= (12 if eid in SQL_ENGINES else 5)


def test_unknown_native_type_is_opaque_and_unknown_canonical_fails():
    assert E.engine("postgres").from_native("tsvector").render() == "opaque(postgres, 'tsvector')"
    with pytest.raises(E.NoNativeType):
        E.engine("postgres").to_native("unknown")


def test_known_mappings_and_losses():
    assert E.engine("snowflake").to_native("int32").native == "NUMBER(38,0)"
    assert E.engine("bigquery").to_native("decimal(50,20)").native == "BIGNUMERIC(50,20)"
    assert E.engine("postgres").to_native("timestamp(9)").quality == E.MappingQuality.lossy
    m = E.engine("mysql").to_native("uuid")
    assert m.quality == E.MappingQuality.none and m.native == "CHAR(36)"
    m = E.engine("bigquery").to_native("map<string, int64>")
    assert m.native == "ARRAY<STRUCT<key STRING, value INT64>>" and m.quality == E.MappingQuality.none
    assert E.engine("oracle").from_native("DATE").render() == "timestamp(0)"
    assert E.engine("postgres").to_native("timestamp_tz").effective_quality == E.MappingQuality.lossy


def test_clickhouse_nullable_and_wrappers():
    ch = E.engine("clickhouse")
    assert ch.to_native("array<int32>").native == "Array(Nullable(Int32))"
    assert ch.read_column_type("LowCardinality(Nullable(String))") == (P("string"), True)
    m = ch.to_native("struct<a: int32, b: string not null>")
    assert m.native == "Tuple(a Nullable(Int32), b String)"
    assert ch.from_native(m.native).render() == "struct<a: int32, b: string not null>"


def test_native_to_native_translation():
    assert E.translate_type("NUMBER(10,2)", "snowflake", "bigquery").native == "NUMERIC(10,2)"
    assert E.translate_type("DATETIME2(3)", "sqlserver", "postgres").native == "TIMESTAMP(3)"
    assert E.translate_type("int[]", "postgres", "duckdb").native == "INTEGER[]"


def test_spark_inherits_databricks():
    sp, db = E.engine("spark"), E.engine("databricks")
    assert sp.to_native("int64").native == db.to_native("int64").native == "BIGINT"
    assert sp.supports(E.Capability.qualify) == E.Support.no
    assert db.supports("qualify") == E.Support.yes


def test_engine_facts():
    assert E.engine("snowflake").identifiers.normalize("orders") == "ORDERS"
    assert E.engine("postgres").identifiers.normalize("Orders") == "orders"
    assert E.engine("oracle").strings.empty_string_is_null
    assert E.engine("bigquery").null_ordering == E.NullOrdering.nulls_low
    assert E.engine("sqlserver").identifiers.quote("a]b") == "[a]]b]"
    for eid in ENGINES:
        prof = E.engine(eid)
        P(prof.time_zone.plain_timestamp_means)
        assert prof.dialect.format_syntax is None or prof.dialect.format_syntax in F.format_syntaxes().syntaxes


def test_connections_never_hold_secrets():
    with pytest.raises(ValueError):
        E.ConnectionPropertySpec(name="password", description="x")
    with pytest.raises(ValueError):
        E.SecretRef(provider="vault", reference="-----BEGIN PRIVATE KEY----- abc")
    ok = E.ConnectionSettings(engine="snowflake", properties=(("account", "org-acct"),),
                              secret=E.SecretRef(provider="vault", reference="prod/snowflake/reader"))
    assert ok.check_against(E.engine("snowflake")) == []
    bad = E.ConnectionSettings(engine="postgres", properties=(("colour", "x"),))
    assert "unknown property colour" in bad.check_against(E.engine("postgres"))


def test_registry_is_extensible():
    reg = E.EngineRegistry.load()
    prof = E.EngineProfile(id="trino", title="Trino", time_zone=E.TimeZoneBehaviour(
        session_default="JVM zone", plain_timestamp_means="timestamp(3)", current_timestamp_type="timestamp(3) with time zone"),
        type_rules=(E.TypeMappingRule(canonical="int64", native="BIGINT"), E.TypeMappingRule(canonical="string", native="VARCHAR")))
    reg.register(prof)
    assert reg.get("trino").to_native("int32").native == "BIGINT"  # through the default fallback chain


# ---------------------------------------------------------------- formats

def test_format_presets_round_trip_or_report_losses():
    reg = F.format_syntaxes()
    for name, pattern in reg.presets.items():
        for sid in reg.syntaxes:
            tr = reg.render(pattern, sid)
            if tr.losses:
                assert all(l.reason for l in tr.losses)
                continue
            assert reg.parse(tr.text, sid).tokens == pattern.tokens, (name, sid, tr.text)


def test_format_translation_examples():
    assert F.translate("YYYY-MM-DD HH24:MI:SS", "snowflake", "bigquery").text == "%Y-%m-%d %H:%M:%S"
    assert F.translate("YYYY-MM-DD HH24:MI:SS", "postgres", "spark").text == "yyyy-MM-dd HH:mm:ss"
    tr = F.translate("Day, DD Month YYYY", "oracle", "mysql")
    assert {l.token for l in tr.losses} == {"weekday_name_full_padded", "month_name_full_padded"}
    with pytest.raises(F.FormatTranslationError):
        F.translate("Day, DD Month YYYY", "oracle", "mysql", strict=True)


def test_format_is_composed_onto_a_type_use_not_a_subtype():
    use = F.TypeUse(data_type=P("date"), formats=F.FormatBinding(
        parse=F.format_syntaxes().preset("eu_date_slash"), display=F.format_syntaxes().preset("iso8601_date")))
    assert use.data_type == P("date")  # the type is unchanged by its formats
    with pytest.raises(ValueError):
        F.TypeUse(data_type=P("int32"), formats=F.FormatBinding(parse=F.format_syntaxes().preset("iso8601_date")))


def test_number_format_translation():
    assert F.translate_number_format("FM999,990.00", "postgres", "sqlserver").text == "#,##0.00"


# ================================================================ v4 (round-3 findings)
from datetime import date  # noqa: E402

R = E.engine_registry()


# ---------------------------------------------------------------- credentials (L3-01)

@pytest.mark.parametrize("provider,ref", [
    ("env", "WAREHOUSE_PASSWORD"), ("vault", "secret/data/warehouse/reader"),
    ("aws_secrets_manager", "prod/warehouse/reader"),
    ("aws_secrets_manager", "arn:aws:secretsmanager:eu-west-1:123456789012:secret:prod/wh-AbCdEf"),
    ("gcp_secret_manager", "projects/acme/secrets/wh-reader/versions/latest"),
    ("azure_key_vault", "https://acme.vault.azure.net/secrets/wh-reader"),
])
def test_secret_ref_accepts_references(provider, ref):
    assert E.SecretRef(provider=provider, reference=ref).reference == ref


@pytest.mark.parametrize("provider,ref", [
    ("env", "hunter2!"),                                          # a value, not a variable name
    ("env", "AKIAIOSFODNN7EXAMPLE"),                              # AWS access key id
    ("other", "sk-proj-4f8a9b7c6d5e4f3a2b1c0d9e8f7a6b5c"),         # API key
    ("other", "-----BEGIN PRIVATE KEY-----\nMIIEvQ\n-----END PRIVATE KEY-----"),
    ("other", "postgresql://reader:s3cret@db.example.com:5432/app"),  # URL with a password
    ("other", "Server=db;User Id=sa;Password=s3cret;"),            # connection string
    ("other", "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.dozjgNryP4J3jVmNHl0w5N_XgL0n3I9PlFUP0THsR8U"),
    ("other", "Zq8vW3kP9xR2mT7yB4nC6dF1hJ5sL0aE8uG2iK7oQ3w"),     # long random string
])
def test_secret_ref_refuses_key_material(provider, ref):
    with pytest.raises(ValueError):
        E.SecretRef(provider=provider, reference=ref)


@pytest.mark.parametrize("props", [
    (("password", "x"),), (("PWD", "x"),), (("private_key", "x"),), (("api_key", "x"),),
    (("dsn", "mysql://app:pa55@db/app"),), (("connection_string", "Server=db;Password=abc"),),
    (("note", "AKIAIOSFODNN7EXAMPLE"),),
])
def test_connection_settings_refuse_credentials(props):
    with pytest.raises(ValueError):
        E.ConnectionSettings(properties=props)


def test_connection_settings_keep_plain_properties():
    cs = E.ConnectionSettings(properties=(("warehouse", "COMPUTE_WH"), ("dsn", "postgresql://reader@db/app")),
                              secret=E.SecretRef(provider="env", reference="WH_PASSWORD"))
    assert cs.engine is None and cs.secret.reference == "WH_PASSWORD"


# ---------------------------------------------------------------- reverse mapping (L3-02..04)

def test_every_mapped_type_reads_back_to_a_real_type():
    bad = []
    for eid in ENGINES:
        prof = R.get(eid)
        for t in SCALARS:
            if t.family == T.TypeFamily.opaque:
                continue
            m = prof.to_native(t)
            if m.effective_quality == E.MappingQuality.none:
                continue
            r = prof.read_native(m.native)
            if r.data_type.family == T.TypeFamily.opaque:
                bad.append((eid, t.canonical, m.native))
    assert not bad, bad


@pytest.mark.parametrize("engine,native,canonical,quality", [
    ("sqlserver", "UNIQUEIDENTIFIER", "uuid", "emulated"),
    ("clickhouse", "UUID", "uuid", None),
    ("snowflake", "CHAR(10)", "char(10)", "emulated"),
    ("mysql", "YEAR", "int16", None),
    ("mysql", "SERIAL", "uint64", None),
    ("oracle", "VARCHAR2(10 BYTE)", "varchar(10 bytes)", None),
    ("oracle", "BINARY_DOUBLE", "float64", None),
    ("sqlserver", "FLOAT(24)", "float32", None),
])
def test_native_reads(engine, native, canonical, quality):
    r = R.get(engine).read_native(native)
    assert r.data_type == P(canonical), (r.data_type.canonical, r.reasons)
    if quality:
        assert r.quality.value == quality


@pytest.mark.parametrize("engine,native", [("mysql", "FOO"), ("snowflake", "NUMBER(39,0)"), ("snowflake", "NUMBER(38,38)")])
def test_unknown_or_out_of_range_words_stay_opaque(engine, native):
    r = R.get(engine).read_native(native)
    assert r.data_type.family == T.TypeFamily.opaque and r.reasons


def test_fallback_keeps_precision():
    m = R.get("mysql").to_native(P("timestamp(3) with time zone"))
    assert m.native == "TIMESTAMP(3)" and m.fallback_used


# ---------------------------------------------------------------- engine cells (L3-08, L3-09, D3-09)

@pytest.mark.parametrize("engine,canonical,native,quality", [
    ("sqlserver", "timestamp(9) with time zone", "DATETIMEOFFSET(7)", "lossy"),
    ("sqlserver", "timestamp(7) with time zone", "DATETIMEOFFSET(7)", "exact"),
    ("snowflake", "decimal(38,38)", "NUMBER(38,37)", "lossy"),
    ("snowflake", "decfloat", "DECFLOAT", "exact"),
    ("bigquery", "int128", "BIGNUMERIC", "widened"),
    ("spark", "geography", "BINARY", None),
])
def test_corrected_cells(engine, canonical, native, quality):
    m = R.get(engine).to_native(P(canonical))
    assert m.native == native, m
    if quality:
        assert m.effective_quality.value == quality


def test_databricks_spatial_types():
    db = R.get("databricks")
    assert db.to_native(P("geography")).native.startswith("GEOGRAPHY")
    assert db.to_native(P("geometry")).native.startswith("GEOMETRY")
    assert db.at_version("16.4").to_native(P("geography")).native != "GEOGRAPHY(4326)"


def test_json_rating_is_consistent():
    # text storage of JSON is emulated; types that also hold non-JSON values are widened
    for eid in SQL_ENGINES:
        m = R.get(eid).to_native(P("json"))
        if "CHAR" in m.native.upper() or m.native.upper() in ("STRING", "TEXT", "CLOB"):
            assert m.quality in (E.MappingQuality.emulated, E.MappingQuality.lossy), (eid, m)
        if m.native.upper() in ("VARIANT", "SUPER"):
            assert m.quality == E.MappingQuality.widened, (eid, m)


def test_version_gating_sql_server_vector():
    ss = R.get("sqlserver")
    assert ss.version == "2022"
    assert ss.to_native(P("vector<float32, 768>")).native == "NVARCHAR(MAX)"
    assert ss.to_native(P("json")).native == "NVARCHAR(MAX)"
    ss25 = ss.at_version("2025")
    assert ss25.to_native(P("vector<float32, 768>")).native == "VECTOR(768)"
    assert ss25.to_native(P("json")).native == "JSON"


def test_unlisted_capability_is_unknown():
    assert R.get("powerbi").supports("recursive_cte") in (E.Support.unknown, E.Support.no)
    assert E.Support.unknown.value == "unknown"


@pytest.mark.parametrize("engine,function,arg,result", [
    ("oracle", "sum", "float64", "float64"),
    ("snowflake", "avg", "decimal(10,2)", "decimal(38,8)"),
    ("clickhouse", "sum", "decimal(10,2)", "decimal(38,2)"),
    ("clickhouse", "sum", "decimal(50,2)", "decimal(76,2)"),
])
def test_aggregate_results(engine, function, arg, result):
    assert R.get(engine).aggregate_result(function, P(arg)) == P(result)


def test_every_profile_records_its_sources_and_recheck():
    for eid in ENGINES:
        prof = R.get(eid)
        assert prof.verified_against, eid
        assert all(c.url.startswith("https://") for c in prof.verified_against)
        assert prof.recheck_after_days > 0
    assert R.get("snowflake").needs_recheck()  # it lists facts nobody has checked yet
    sf = R.get("snowflake").model_copy(update={"unverified": ()})
    newest = max(c.checked_on for c in sf.verified_against)
    assert not sf.needs_recheck(newest)
    assert sf.needs_recheck(date(newest.year + 1, newest.month, 1))


def test_identifier_folding_by_object_class():
    bq = R.get("bigquery").identifiers
    assert bq.normalize("Orders", object_class="table") == "Orders"
    assert bq.normalize("Amount", object_class="column").lower() == "amount"
    assert R.get("mysql").identifiers.depends_on_setting


# ---------------------------------------------------------------- untyped literals, VALUES and UNION (L3-10, S3-19)

def test_untyped_string_literal_takes_the_other_type():
    pg = R.get("postgres")
    c = pg.common_supertype(P("date"), pg.literal_type("'2024-01-01'"))
    assert c.result == P("date") and c.safety == T.CastSafety.contextual
    bq = R.get("bigquery")
    with pytest.raises(T.NoCommonType):
        bq.common_supertype(P("int64"), bq.literal_type("'2'"))


def test_common_row_type():
    cols = T.common_row_type([P("int32"), P("null")], [P("int64"), P("null")])
    assert cols[0].result == P("int64") and cols[1].result == P("null") and cols[1].reasons
    with pytest.raises(T.NoCommonType):
        T.common_row_type([P("int32")], [P("int32"), P("int32")])


def test_decimal_overflow_policy():
    reduce = T.common_supertype(P("decimal(38,10)"), P("decimal(38,0)"))
    keep = R.get("snowflake").common_supertype(P("decimal(38,10)"), P("decimal(38,0)"))
    assert reduce.result.scale < 10
    assert keep.result.scale >= 10 and any("fail at run time" in r for r in keep.reasons)


# ---------------------------------------------------------------- the time-grain lattice (L3-14, D3-05)

@pytest.mark.parametrize("fine,coarse,calendar,expected", [
    ("day", "month", None, True), ("month", "year", None, True), ("hour", "year", None, True),
    ("week", "month", None, False), ("week", "year", None, False), ("iso_week", "iso_year", None, True),
    ("month", "fiscal_quarter", None, True),
    ("quarter", "fiscal_year", T.CalendarRules(fiscal_year_start_month=4), True),
    ("quarter", "fiscal_year", T.CalendarRules(fiscal_year_start_month=2), False),
    ("week", "retail_month", None, False),
    ("week", "retail_month", T.CalendarRules(calendar_kind="retail_445"), True),
    ("day", "day", None, True), ("month", "day", None, False),
])
def test_rolls_up_to(fine, coarse, calendar, expected):
    assert T.rolls_up_to(fine, coarse, calendar) is expected


def test_grain_relation():
    assert T.grain_relation("day", "day") == "exact"
    assert T.grain_relation("day", "year") == "rollup"
    assert T.grain_relation("month", "day") == "coarser"
    assert T.grain_relation("week", "month") == "incompatible"


# ---------------------------------------------------------------- formats (L3-11, L3-12)

def test_ordinal_suffix_is_carried_or_reported():
    tr = F.translate("FMDay, DDth Month YYYY", "postgres", "bigquery")
    assert any(l.token.startswith("ordinal_suffix") for l in tr.losses)
    assert F.translate("FMDDth Month YYYY", "postgres", "oracle").text.startswith("FMDDth")
    assert F.translate("DDTH", "oracle", "postgres").text == "DDTH"
    assert F.translate("YYYY TZHTZM", "postgres", "oracle").exact


def test_oracle_number_masks_report_losses():
    tr = F.translate_number_format("L999G999D99PR", "oracle", "sqlserver")
    assert any(l.token == "L/G/D" for l in tr.losses)
    assert any(l.token == "V" for l in F.translate_number_format("999V99", "oracle", "postgres").losses)
    assert F.translate_number_format("FM999.90", "postgres", "sqlserver").text == "#.00"


def test_bigquery_variable_fraction_is_approximate():
    tr = F.translate("%H:%M:%E*S", "bigquery", "snowflake")
    assert tr.text == "HH24:MI:SS.FF9" and any(l.severity == "approximate" for l in tr.losses)
    tr = F.translate("HH24:MI:SS.FF7", "snowflake", "bigquery")
    assert "%E*S" in tr.text and tr.losses


def test_oracle_rr_and_x_are_approximate():
    tr = F.translate("DD-MON-RR", "oracle", "mysql")
    assert "%y" in tr.text and any(l.token == "RR" for l in tr.losses)
    tr = F.translate("HH24:MI:SSXFF3", "oracle", "snowflake")
    assert tr.text == "HH24:MI:SS.FF3" and any(l.token == "X" for l in tr.losses)


def test_name_language_is_explicit_and_carried_or_lost():
    assert F.TemporalPattern.model_validate("{weekday_name_full} {day2}").locale == "en"
    p = F.TemporalPattern.model_validate({"text": "{weekday_name_full} {day2} {month_name_full} {year4}", "locale": "de-DE"})
    pg = F.format_call("postgres", "d", p)
    assert "TMFMDay" in pg.text and any("lc_time" in r for r in pg.requirements)
    assert "NLS_DATE_LANGUAGE = GERMAN" in F.format_call("oracle", "d", p).text
    assert any("lc_time_names" in r for r in F.format_call("mysql", "d", p).requirements)
    assert "'de-DE'" in F.format_call("sqlserver", "d", p).text
    for eid in ("bigquery", "snowflake", "redshift"):
        assert any(l.token == "locale" for l in F.format_call(eid, "d", p).losses), eid
