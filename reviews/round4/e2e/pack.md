# How to fill in the canonical model

## Rules

Source routing, most trusted first: semantic_layer > curated_reference > transformation_graph > query_corpus > business_context.
- certified and canonical objects need an owner and an approval by a human; AI-drafted definitions need a dated human approval made after drafting; an AI never sets owner, certification or approvals.
- Mark text you draft as ai_drafted with your model id. Humans own definitions (expressions, filters, grain, lookbacks, exclusions); you may draft documentation.

## AcceptedRangeCheck (`accepted_range_check`)

A column's values lie within bounds (enforces a ValidRange).

Guidance: copy bounds from the documented ValidRange.

- `column`: required
- `minimum`: optional
- `maximum`: optional
- `inclusive`: optional

## AcceptedValuesCheck (`accepted_values_check`)

A column only holds listed values.

Guidance: take values from a complete ValueDomain.

- `column`: required
- `values`: required
- `allow_null`: optional

## AccessPolicy (`access_policy`)

Who may see what, and how. One policy holds one typed ``rule``. ``principals`` are whom it applies to (empty means everyone), ``except_principals`` are exempt, ``condition`` narrows when it applies (Cube conditions; may bind user attributes). Policies combine deny-overrides; the strictest disclosure mode wins (``effective_access``).

Guidance: an AI may draft policies from classification (PII -> mask or sql_only), but a person approves every policy before it is enabled.

- `stewardship`: optional
- `id`: optional, Stable identifier, unique in the document. Required only on objects that something else references.
- `name`: required, Machine name, unique within its owner's collection.
- `label`: optional, Human display name.
- `description`: optional
- `synonyms`: optional
- `rule`: required
- `applies_to`: optional
- `principals`: optional
- `except_principals`: optional
- `condition`: optional
- `enabled`: optional

## ActionParameter (`action_parameter`)

Root of values without identity: equal content means equal objects. Used for SQL nodes, data types, durations and anonymous semantic parts.

- `name`: required
- `data_type`: optional
- `required`: optional

## ActionType (`action_type`)

A governed write-back operation on business objects.

- `id`: optional, Stable identifier, unique in the document. Required only on objects that something else references.
- `name`: required, Machine name, unique within its owner's collection.
- `label`: optional, Human display name.
- `description`: optional
- `synonyms`: optional
- `target_model`: optional
- `parameters`: optional
- `rules`: optional
- `submission_criteria`: optional

## Actor (`actor`)

Who did something: a person, an AI agent (with its model id) or a service account.

Guidance: point ``principal`` at a Principal when one exists; for an AI agent always record ``model_id``. Never record an AI as human.

- `actor_type`: optional
- `principal`: optional
- `display_name`: optional
- `model_id`: optional, For ai_agent: the model id that acted.

## AggregateResult (`aggregate_result`)

The result depends on the aggregate and the engine: SUM(int32) is bigint in Postgres, int in SQL Server, hugeint in DuckDB. Resolved from the engine's ``aggregate_results`` table, or from the canonical defaults below.

- `function`: required
- `argument`: optional

## AggregateTable (`aggregate_table`)

The role of a table that stores a fact pre-summarised at a coarser grain to answer common questions faster (monthly sales by brand).

Guidance: declare the DerivedArtifact (kind aggregate_table) first, then this role with ``derived`` pointing at it.

- `stewardship`: optional
- `id`: optional, Stable identifier, unique in the document. Required only on objects that something else references.
- `name`: required, Machine name, unique within its owner's collection.
- `label`: optional, Human display name.
- `description`: optional
- `synonyms`: optional
- `relation`: required, The table, view or transformation model that plays this role.
- `base_fact`: required
- `derived`: optional, The DerivedArtifact that defines what this aggregate stores (DRV04 if missing).
- `dimensions`: optional

## AnswerProvenance (`answer_provenance`)

The provenance footer an answering agent attaches to each answer: source tier, objects used, confidence, reviewer and round, freshness (the max date in the data), owning team, and the disclosure mode used. It is an observation (kept in an observations file), not a definition.

Guidance: filled by the agent at answer time from what it actually used; never claim a tier or a review that did not happen.

- `id`: optional, Stable identifier, unique in the document. Required only on objects that something else references.
- `question`: required
- `answered_at`: required
- `answered_by`: required
- `source_tier`: required
- `resolution_method`: optional, How the answering tier was searched.
- `objects_used`: optional
- `reference_documents`: optional
- `verified_query`: optional
- `confidence`: required
- `reviews`: optional
- `data_freshness`: optional, Max date present in the data used.
- `owning_team`: optional
- `disclosure`: optional
- `sql`: optional
- `caveats`: optional
- `skill_version`: optional

## AnswerRangeAssertion (`answer_range_assertion`)

The answer's value lies in a range.

Guidance: for answers that move a little day to day.

- `minimum`: optional
- `maximum`: optional
- `label`: optional

## AnswerReview (`answer_review`)

A review of an answer by a person (or an adversarial agent), in rounds.

Guidance: leadership-bound answers need a human review.

- `reviewer`: required
- `round`: optional
- `outcome`: optional
- `at`: optional
- `note`: optional

## AnswerValueAssertion (`answer_value_assertion`)

The answer states this value, within a tolerance.

Guidance: use with a pinned snapshot; give rel_tolerance for money (0.005) and none for counts.

- `expected`: required
- `label`: optional, Which number in the answer, when there are several.
- `abs_tolerance`: optional
- `rel_tolerance`: optional

## ApiExtract (`api_extract`)

Ingest from an HTTP API. Secrets are never stored: only the kind of authentication.

- `endpoint`: required
- `http_method`: optional
- `pagination`: optional
- `incremental_parameter`: optional, Query parameter carrying the last cursor value.
- `auth_kind`: optional
- `auth_kind_native`: optional
- `rate_limit_per_minute`: optional
- `records_path`: optional, JSON path to the records in a response.

## Approval (`approval`)

One review decision on an object, in a numbered review round.

Guidance: an AI may record that it reviewed (actor_type ai_agent), but only a human approval counts toward certification, and never one by the person who drafted the definition. Tooling fills ``definition_hash``. ``evidence: migrated`` marks approvals carried over from v2 files.

- `by`: required
- `at`: optional
- `decision`: optional
- `round`: optional
- `note`: optional
- `evidence`: optional
- `definition_version`: optional, The object's version this decision reviewed.
- `definition_hash`: optional, definition_hash() of the object when reviewed.

## ArrayOfArgument (`array_of_argument`)

Returns an array of one argument's type (ARRAY_AGG).

- `argument`: optional

## ArrayType (`array_type`)

An ordered list of elements of one type (composition). ``dimension`` fixes the length (DuckDB ARRAY[n]); None means variable length (LIST).

Guidance: element is a full type; set element_nullable false only when the source says elements cannot be NULL (Spark containsNull=false).

- `element`: required
- `element_nullable`: optional
- `dimension`: optional

## ArtifactSelector (`artifact_selector`)

Selects artifacts by kind, by reference or by file path glob.

Guidance: prefer refs or kinds over paths; paths break on moves.

- `kinds`: optional
- `refs`: optional
- `path_globs`: optional

## AssertionResult (`assertion_result`)

The outcome of one assertion of one case in a run.

Guidance: written by the eval harness.

- `index`: required, Position of the assertion in the case.
- `passed`: required
- `detail`: optional

## AssetTrigger (`asset_trigger`)

Data-aware scheduling: run when upstream datasets are updated (Airflow assets/datasets, Dagster declarative automation).

- `assets`: required
- `condition`: optional

## AttributeValue (`attribute_value`)

A value of a user attribute held by a principal.

Guidance: only for static assignments; dynamic values come from the identity provider.

- `attribute`: required
- `values`: required

## Authorship (`authorship`)

Who wrote the definition and who wrote the documentation, and the approvals they received. Definitions are human-owned; an AI may draft documentation (the article found AI-written metric definitions net negative, AI-drafted docs helpful).

Guidance: when you draft text, set the matching origin to ai_drafted and fill ``drafted_by`` with your model id; leave approvals to people.

Needs a person's approval: definition_origin

- `definition_origin`: optional, Who wrote the logic (expression, filters, grain).
- `documentation_origin`: optional
- `drafted_by`: optional
- `drafted_at`: optional
- `approvals`: optional

## BackfillPolicy (`backfill_policy`)

How history is (re)built in slices: from ``earliest``, one ``partition_grain`` at a time, reprocessing the last ``lookback`` on every run to catch late-arriving data.

Guidance: set lookback to how late data can arrive.

- `partition_grain`: required
- `earliest`: optional
- `lookback`: optional
- `max_partitions_per_run`: optional
- `parallel`: optional

## BaseMeasure (`base_measure`)

Aggregates rows of one model with one aggregate function.

- `version`: optional, Semantic version of this object's definition.
- `stewardship`: optional
- `id`: optional, Stable identifier, unique in the document. Required only on objects that something else references.
- `name`: required, Machine name, unique within its owner's collection.
- `label`: optional, Human display name.
- `description`: optional
- `synonyms`: optional
- `data_type`: optional
- `unit`: optional, Currency, %, count of units...; required before certification.
- `unit_field`: optional, Row-varying unit, e.g. a currency code column.
- `presentation`: optional
- `visibility`: optional
- `source_text`: optional
- `function`: required
- `value`: optional
- `params`: optional
- `distinct`: optional
- `order_by`: optional, For ordered-set or order-sensitive aggregates.
- `filters`: optional
- `agg_time_dimension`: optional, Time dimension for metric_time, cumulation and offsets.
- `non_additive`: optional
- `dedupe_by`: optional
- `via`: optional, Join path to fields of other models used in value.
- `fill_nulls_with`: optional
- `join_to_timespine`: optional

## BatchExtract (`batch_extract`)

Periodic copy: the whole object each time (full refresh) or only rows whose cursor column moved past the last value seen (incremental).

- `replication`: optional
- `cursor_field`: optional
- `lookback`: optional, Re-read this far behind the cursor for late updates.

## BinaryType (`binary_type`)

Bytes (BINARY, VARBINARY, BLOB, BYTEA) or bit strings (BIT(n), VARBIT).

Guidance: length in bytes for binary, in bits when unit is bits. SQL Server BIT and MySQL BOOL are booleans, not bit strings.

- `length`: optional
- `fixed`: optional
- `unit`: optional

## BlessedSource (`blessed_source`)

The trusted figure a KPI is compared with: a blessed dashboard or report.

Guidance: name the dashboard tile exactly.

- `name`: required
- `url`: optional
- `tool`: optional
- `owner`: optional

## Bridge (`bridge`)

Resolves a many-to-many relationship through one or more bridge models (account <- account_customer -> customer). ``weight`` allocates a measure across the bridged rows so totals add up (M2-04).

- `hops`: required
- `weight`: optional, Allocation factor per bridged row; weights per from-row sum to 1.

## BridgeHop (`bridge_hop`)

One model on the way through a bridge: rows enter by ``enter_keys`` and leave by ``exit_keys`` (expressions on the previous and next model).

- `model`: required
- `enter_keys`: required
- `exit_keys`: required

## BridgeTable (`bridge_table`)

The role of a table that sits between a fact (or dimension) and a dimension when one row relates to many members. A weighting factor splits a measure across members so totals still add up (three reps with weights 0.5, 0.3, 0.2).

Guidance: include a weighting factor whenever measures will be allocated; without one, reports must say they double count by design.

- `stewardship`: optional
- `id`: optional, Stable identifier, unique in the document. Required only on objects that something else references.
- `name`: required, Machine name, unique within its owner's collection.
- `label`: optional, Human display name.
- `description`: optional
- `synonyms`: optional
- `relation`: required, The table, view or transformation model that plays this role.
- `bridge_kind`: required
- `group_key`: required, Column joining to the 'from' side (customer_key; ancestor_key).
- `member_key`: required, Column joining to the 'to' side (sales_rep_key; descendant_key).
- `from_dimension`: optional, None when the group key comes straight from a fact.
- `to_dimension`: required
- `weighting_factor`: optional, Allocation weight column; weights per group sum to 1.
- `depth_column`: optional, Hierarchy bridges: levels between ancestor and descendant.
- `is_leaf_column`: optional
- `history`: optional, Time-variant bridge: when each pairing was valid.

## BuildAssets (`build_assets`)

Build (materialize) assets, optionally running their tests: ``dbt build --select tag:daily``.

- `assets`: optional
- `selector`: optional, Selection syntax, e.g. tag:daily+ or path:models/marts.
- `include_tests`: optional
- `full_refresh`: optional

## BusMatrix (`bus_matrix`)

Kimball's enterprise bus matrix: business processes (rows) against conformed dimensions (columns). It is the warehouse plan; once facts exist it can be derived (``derive_bus_matrix``) and checked against them.

- `rows`: optional

## BusMatrixRow (`bus_matrix_row`)

One business process and the conformed dimensions it uses (a row of the bus matrix; each listed dimension is a ticked cell).

- `business_process`: required
- `fact`: optional, None while the process is planned but not built.
- `dimensions`: optional

## Calendar (`calendar`)

Fiscal and retail calendars, custom grains and the time spine.

- `id`: optional, Stable identifier, unique in the document. Required only on objects that something else references.
- `name`: required, Machine name, unique within its owner's collection.
- `label`: optional, Human display name.
- `description`: optional
- `synonyms`: optional
- `calendar_kind`: optional
- `fiscal_year_start_month`: optional
- `week_start`: optional
- `timezone`: optional
- `spine`: optional, Time spine relation: one row per finest grain.
- `spine_column`: optional
- `custom_grains`: optional

## CalendarRules (`calendar_rules`)

The calendar facts the roll-up lattice needs, when the caller has no ``semantic.Calendar`` (which has the same attribute names and may be passed instead): the fiscal year's first month, the first day of the week, and whether the retail periods follow a 4-4-5 style pattern.

Guidance: copy the fiscal start month from finance (April = 4); set calendar_kind to retail_445 / retail_454 / retail_544 for a retail calendar.

- `calendar_kind`: optional
- `fiscal_year_start_month`: optional
- `week_start`: optional

## CanonicalDocument (`canonical_document`)

One saved file: the model version it was written for, then any mix of physical catalog, semantic projects, queries and governance objects.

Guidance: never edit ``model_version`` by hand; load old files through ``versioning.load_document`` so they are migrated first.

- `id`: optional, Stable identifier, unique in the document. Required only on objects that something else references.
- `model_version`: optional, Version of the canonical model this document uses.
- `content`: optional, What this file holds (D3-17): definitions, observation records, or both. None = not declared.
- `definitions`: optional, Observation files: path of the definitions file they observe.
- `data_sources`: optional
- `projects`: optional
- `queries`: optional
- `principals`: optional
- `user_attributes`: optional
- `access_policies`: optional
- `glossary`: optional
- `contracts`: optional
- `lineage`: optional
- `snapshots`: optional
- `warehouses`: optional
- `data_projects`: optional
- `disambiguation_rules`: optional
- `quality_checks`: optional
- `verified_queries`: optional
- `eval_sets`: optional
- `reference_documents`: optional
- `routing_policies`: optional
- `ranking_policies`: optional
- `co_change_rules`: optional
- `monitoring_signals`: optional
- `sanity_checks`: optional
- `stewardship_annotations`: optional
- `eval_runs`: optional
- `check_results`: optional
- `answers`: optional
- `usage`: optional
- `ranking_signals`: optional

## CanonicalTypeSpec (`canonical_type_spec`)

One entry of the canonical type catalog: what the type is, which family it belongs to and why, its parameters, and how it behaves in comparisons. Stored once and shared by every column of that type; type expressions point at it by ``canonical_id``.

Guidance: add an entry only for a genuinely new kind of value that every engine could in principle hold; vendor-only types are OpaqueType.

- `id`: required
- `title`: required
- `family`: required
- `shape`: required, kind of the shape class, e.g. integer_type.
- `why_family`: required
- `parameters`: optional
- `description`: required
- `comparable`: optional
- `orderable`: optional
- `groupable`: optional
- `example`: optional, Canonical text example.
- `ansi`: optional, ISO/ANSI SQL name, if the standard has one.

## CaseResult (`case_result`)

The outcome of one eval case in a run, with cost and time.

Guidance: written by the eval harness.

- `case`: required, EvalCase name within the set.
- `assertion_results`: required
- `tokens_input`: optional
- `tokens_output`: optional
- `wall_clock_seconds`: optional
- `error`: optional
- `repeats`: optional, Times the case was run in this run.
- `repeats_passed`: optional, Of those, how many passed every assertion. Unset with one repeat: read from assertion_results.

## ChangeDataCapture (`change_data_capture`)

Change data capture (CDC): copy only the changes made in the source, as a stream of insert, update and delete events.

Guidance: log-based needs no cursor; query-based needs one and cannot see hard deletes.

- `capture`: required
- `cursor_field`: optional, Query-based: the watermark column (updated_at).
- `log_source`: optional, Log-based: wal, binlog, redo, change_tracking ...
- `initial_snapshot`: optional
- `deletes`: optional
- `operation_column`: optional, Column carrying I/U/D on landed rows.
- `sequence_column`: optional, Ordering column (LSN, SCN) for applying changes.

## ChangedArtifact (`None`)

One artifact changed in a pull request (input to ``co_change_violations``). A transient input, not part of the model, so a plain frozen BaseModel.

Guidance: built by the review hook from the PR diff; never stored.

- `ref`: optional
- `path`: optional

## CheckAttachment (`check_attachment`)

Attaches one quality check (defined once, in a DataContract, by KNOWLEDGE's QualityCheck, which also says the stage it runs at) to the ingestion, asset or pipeline that runs it, saying what it is evidence of and whether a failure stops the flow. Example: "erp_orders_complete" is attached to the ERP ingestion as completeness evidence and blocks the daily pipeline when it fails.

Guidance: attach each check to the EARLIEST step that can see the problem (its QualityCheck.stage says which stage that is); make freshness and completeness checks on critical data blocking; never copy the check's SQL here, reference it.

- `check`: required
- `dimension`: required, What the check is evidence of; verified against its spec (ENG08).
- `blocking`: optional, A failure stops downstream steps (circuit breaker).

## CheckConstraint (`check_constraint`)

A rule every row must satisfy: ``CHECK (quantity > 0)``.

- `id`: optional, Stable identifier, unique in the document. Required only on objects that something else references.
- `name`: required, Machine name, unique within its owner's collection.
- `label`: optional, Human display name.
- `description`: optional
- `synonyms`: optional
- `predicate`: required
- `enforced`: optional, None: the engine's default.

## CheckResult (`check_result`)

The outcome of one quality check run (moved out of v2 ``QualityCheck.last_status``: results are observations).

Guidance: written by the check runner.

- `id`: optional, Stable identifier, unique in the document. Required only on objects that something else references.
- `check`: required
- `run_at`: required
- `status`: required
- `failing_rows`: optional
- `total_rows`: optional
- `detail`: optional

## ClarificationAssertion (`clarification_assertion`)

The agent should (or should not) ask a clarifying question.

Guidance: for questions built on an ambiguous phrase whose rule says ask_user.

- `should_ask`: optional
- `about`: optional

## Classification (`classification`)

How sensitive an object is, what personal data it holds, and free tags.

Guidance: infer PII categories from column names, samples and types (emails, phone patterns, ids), but a person confirms them; when in doubt pick the stricter sensitivity.

Needs a person's approval: pii

- `sensitivity`: optional
- `pii`: optional, Personal-data categories held.
- `tags`: optional

## Clustering (`clustering`)

Clustering or sort keys: Snowflake CLUSTER BY, BigQuery clustering, Redshift SORTKEY, ClickHouse ORDER BY, Delta ZORDER.

- `keys`: optional
- `method`: optional
- `method_native`: optional

## CoChangeRule (`co_change_rule`)

A change to one kind of artifact requires a change to another in the same pull request (a reporting model change needs a skill/doc change). The article's review hook: about 90% of data-model PRs then carried a skill change.

Guidance: pair every reference document with the models it describes; use warn first, block once the team trusts the rule.

- `stewardship`: optional
- `id`: optional, Stable identifier, unique in the document. Required only on objects that something else references.
- `name`: required, Machine name, unique within its owner's collection.
- `label`: optional, Human display name.
- `description`: optional
- `synonyms`: optional
- `when_changed`: required
- `must_also_change`: required
- `enforcement`: optional
- `exemption_label`: optional, PR label that waives the rule (e.g. no-doc-change).

## Coercion (`type_coercion`)

Result of combining types: the result type, how safe the conversion of the inputs is, and why.

- `result`: required
- `safety`: required
- `reasons`: optional

## Collation (`collation`)

How strings compare and sort. Part of the string type (ISO SQL puts the collation in the character string type), so two columns with different collations have different types and may need an explicit COLLATE to compare.

Guidance: fill only what the source states; ``name`` is the engine's own collation name if known (e.g. ``en-ci``, ``Latin1_General_CI_AS``, ``utf8mb4_0900_ai_ci``); set the booleans from its meaning.

- `name`: optional, Engine collation name as written, if any.
- `locale`: optional, BCP 47 locale, e.g. 'en', 'de-DE', 'und' (root).
- `case_sensitive`: optional
- `accent_sensitive`: optional
- `pad_space`: optional, Trailing spaces ignored in comparison (PAD SPACE).

## Column (`column`)

A stored column: one named, typed slot every row of a relation has. Example: ``orders.amount NUMBER(12,2) NOT NULL``.

Guidance: map the engine's type with ``engines.engine(id).read_column_type(text)`` (canonical text such as ``decimal(12,2)`` is accepted); nullable from NOT NULL; ``formats.parse`` only for text columns parsed into dates or numbers (CSV, JSON); ``unit`` for money and quantities; leave ``default``/``generated``/``identity`` empty unless the DDL says so.

- `stewardship`: optional
- `id`: optional, Stable identifier, unique in the document. Required only on objects that something else references.
- `name`: required, Machine name, unique within its owner's collection.
- `label`: optional, Human display name.
- `description`: optional
- `synonyms`: optional
- `data_type`: required
- `nullable`: optional
- `formats`: optional, Text representation(s): parse pattern of a source file, display format.
- `unit`: optional, Unit of measure or currency for numeric columns.
- `default`: optional
- `generated`: optional, Computed column (engine-generated).
- `identity`: optional
- `collation`: optional, e.g. en-ci, und-ci, C.
- `encoding`: optional, Column compression/encoding as the engine names it: az64, zstd, Delta(ZSTD).
- `comment`: optional, The COMMENT as stored in the engine (description is the curated text).

## ColumnMaskRule (`column_mask_rule`)

Mask the values of columns or semantic fields (role ``Maskable``).

Guidance: one rule per strategy; pick the strategy from the PII category (contact: email_mask or partial_mask; government_id: hash_mask or nullify_mask; birth date: truncate_time_mask to year).

- `targets`: required
- `strategy`: required
- `target_family`: optional
- `field_path`: optional, For a column holding a struct, VARIANT or JSON document: the path to the field to mask inside it (('contact', 'email')). Empty: mask the whole value. target_family then states the field's family.

## CommonSupertypeOf (`common_supertype_of`)

Returns the smallest type that all (or the chosen) arguments fit into, as ``common_supertype`` computes it (COALESCE, GREATEST, CASE).

- `arguments`: optional, Empty = all arguments.

## CompletenessCheck (`completeness_check`)

Completeness, in plain words: is everything that should be there actually there? Two flavours. ``values``: the share of filled-in values in columns is high enough (at least 99.5% of sales lines carry a customer_id). ``records``: every expected row or batch arrived (all 42 distribution centres sent yesterday's stock file; every day of the month has invoices). Freshness asks "is it recent?"; completeness asks "is it all here?" A table can be fresh and still half empty.

Guidance: values mode for required business fields whose nulls are tolerated in small numbers (use not_null when zero is the rule); records mode with ``expected_keys_from`` pointing at the master list (sites, products) and ``partition_by`` the business date.

- `mode`: optional
- `columns`: optional, values mode: columns that should be filled in.
- `min_fraction`: optional, Share that must be present (0.995 = 99.5%).
- `expected_keys_from`: optional, records mode: master list of what should arrive.
- `key_columns`: optional, records mode: keys matched against the master list.
- `expected_from_ingestion`: optional, records mode: compare landed rows with the row count the extract (an Ingestion) reported.
- `expected_count`: optional, records mode: fixed number expected.
- `partition_by`: optional, Business-date column; completeness per partition.
- `partition_grain`: optional
- `lookback`: optional, How many recent partitions to check.

## Compression (`compression`)

A compression codec and optional level: zstd level 3.

- `codec`: required
- `codec_native`: optional
- `level`: optional

## Confidence (`confidence`)

How sure the agent is, in words and optionally as a score.

Guidance: high only when a certified semantic object answered and a verified query or eval agrees.

- `level`: required
- `score`: optional
- `rationale`: optional

## ConfusableTerm (`confusable_term`)

'Not to be confused with': a nearby term and how the two differ.

Guidance: harvest from stakeholder corrections; say the difference in one sentence with the deciding factor.

- `term`: required
- `difference`: required

## Connector (`connector`)

The tool that runs an ingestion (Fivetran, Airbyte, Debezium, dlt ...).

- `tool`: required
- `tool_native`: optional
- `connector_name`: optional
- `managed`: optional

## ConstantMask (`constant_mask`)

Show a fixed value of the column's type.

Guidance: pick a value that cannot be mistaken for real data.

- `value`: required

## ContractColumn (`contract_column`)

A column a data contract promises (name, type, nullability).

Guidance: copy from the published relation; changes are breaking.

- `name`: required
- `data_type`: required
- `nullable`: optional
- `description`: optional

## Conversion (`conversion`)

Share of base events followed by a conversion event for the same entity within a window (funnel step).

- `base`: required
- `conversion`: required
- `entity`: required
- `window`: optional
- `calculation`: optional
- `constant_properties`: optional

## CronSchedule (`cron_schedule`)

Run on a cron expression in a time zone: ``0 5 * * *`` = 05:00 daily. Fields: minute, hour, day of month, month, day of week.

- `cron`: required
- `timezone`: optional

## Cumulative (`cumulative`)

Running or windowed total over time: all-time, trailing window (7 days, 3 fiscal_periods), or grain-to-date (month to date).

- `input`: required
- `window`: optional
- `leading`: optional, Rolling window also looks forward this much (Cube leading).
- `window_offset`: optional, Rolling window anchored at the end (trailing, default) or start of the period (Cube offset).
- `grain_to_date`: optional
- `period_aggregation`: optional
- `ratio_input`: optional

## CurrencyUnit (`currency_unit`)

Money in one currency (ISO 4217), or a currency taken per row from a sibling column (multi-currency facts).

Guidance: set ``code`` for a single-currency column; set ``code_from_column`` (and leave ``code`` empty) when each row names its own currency.

- `code`: optional, ISO 4217 code, e.g. USD, EUR, IDR.
- `code_from_column`: optional, Sibling column holding the ISO code per row.
- `minor_units`: optional, Digits after the decimal point (2 for USD, 0 for JPY/IDR cash).

## CustomGrain (`custom_grain`)

fiscal_quarter, retail_week: a grain not in TimeUnit (M2-11).

- `id`: optional, Stable identifier, unique in the document. Required only on objects that something else references.
- `name`: required, Machine name, unique within its owner's collection.
- `label`: optional, Human display name.
- `description`: optional
- `synonyms`: optional
- `base`: required, The standard grain it is built from.
- `column`: optional
- `interval`: optional
- `origin`: optional
- `offset`: optional

## CustomMaterialization (`custom_materialization`)

A project-defined materialization, by name.

- `name`: required

## CustomSqlCheck (`custom_sql_check`)

Any SQL; by default it passes when it returns no rows (dbt singular test).

Guidance: write the query to return the offending rows.

- `sql`: required
- `passes_when`: optional

## DataContract (`data_contract`)

A promise by a producer to consumers about a relation: its columns, its quality checks (freshness is a FreshnessCheck), how breaches are handled and who consumes it.

Guidance: draft from the relation's columns and existing checks; the producing team approves; bump ``version`` on any breaking change.

- `stewardship`: optional
- `id`: optional, Stable identifier, unique in the document. Required only on objects that something else references.
- `name`: required, Machine name, unique within its owner's collection.
- `label`: optional, Human display name.
- `description`: optional
- `synonyms`: optional
- `target`: required
- `version`: optional
- `columns`: optional
- `checks`: optional
- `stage`: optional, Boundary where the contract is enforced: source_contract for a producer's promise, transform for a model contract enforced at build.
- `criticality`: optional
- `on_breach`: optional
- `consumers`: optional
- `enforced`: optional

## DataMart (`data_mart`)

A subject-area slice of the warehouse for one group of users (sales, supply chain): its facts plus local dimensions, bridges and aggregates. Conformed dimensions live on the Warehouse and are referenced.

Guidance: one mart per business area; never redefine a conformed dimension locally.

- `stewardship`: optional
- `id`: optional, Stable identifier, unique in the document. Required only on objects that something else references.
- `name`: required, Machine name, unique within its owner's collection.
- `label`: optional, Human display name.
- `description`: optional
- `synonyms`: optional
- `subject_area`: optional
- `schema_`: optional, Where the mart's tables live.
- `facts`: optional
- `dimensions`: optional, Local (non-conformed) dimensions.
- `bridges`: optional
- `aggregates`: optional

## DataProject (`data_project`)

A data engineering project: everything needed to land, transform, test, schedule and deploy one body of data (a dbt project plus its ingestion and orchestration). Example: distribution_analytics.

Guidance: one per repository; names of sources, seeds, snapshots and models are unique within it, as in dbt.

- `version`: optional, Semantic version of this object's definition.
- `stewardship`: optional
- `id`: optional, Stable identifier, unique in the document. Required only on objects that something else references.
- `name`: required, Machine name, unique within its owner's collection.
- `label`: optional, Human display name.
- `description`: optional
- `synonyms`: optional
- `framework`: optional, dbt, sqlmesh, dataform, dagster ...
- `repository`: optional
- `source_systems`: optional
- `ingestions`: optional
- `sources`: optional
- `seeds`: optional
- `snapshots`: optional
- `models`: optional
- `exposures`: optional
- `derived_artifacts`: optional, Rollups, caches and extracts (D-ENG-14).
- `refresh_policies`: optional, Named refresh cadences shared by copies.
- `pipelines`: optional
- `environments`: optional

## DataSource (`data_source`)

A connection to an engine (warehouse, lakehouse, operational database).

Guidance: set ``engine_profile``; put account/host/warehouse in ``connection.properties`` and only a SecretRef for the credential.

- `stewardship`: optional
- `id`: optional, Stable identifier, unique in the document. Required only on objects that something else references.
- `name`: required, Machine name, unique within its owner's collection.
- `label`: optional, Human display name.
- `description`: optional
- `synonyms`: optional
- `engine_profile`: required, REQUIRED: the engine profile id, e.g. snowflake, postgres.
- `connection`: optional, Non-secret connection properties plus a SecretRef; never a password (D-INT-TYPES).
- `databases`: optional
- `storage_locations`: optional

## DataVaultModel (`data_vault_model`)

The raw vault of a warehouse: hubs, links and satellites.

- `hubs`: optional
- `links`: optional
- `satellites`: optional

## Database (`database`)

The top namespace inside an engine. Also called a catalog (Unity Catalog, Iceberg, Trino) or project (BigQuery).

- `stewardship`: optional
- `id`: optional, Stable identifier, unique in the document. Required only on objects that something else references.
- `name`: required, Machine name, unique within its owner's collection.
- `label`: optional, Human display name.
- `description`: optional
- `synonyms`: optional
- `schemas`: optional
- `registered_in`: optional

## DecimalType (`decimal_type`)

An exact decimal number. ``precision`` digits in total, ``scale`` after the point. ``precision=None`` means unbounded (Postgres NUMERIC without arguments). ``floating=True`` is decimal floating point (DECFLOAT, Oracle NUMBER without arguments): ``precision`` significant digits, any exponent.

Guidance: copy precision and scale from the declaration; leave both empty only for an unconstrained NUMERIC; use floating for DECFLOAT.

- `precision`: optional
- `scale`: optional
- `floating`: optional

## DegenerateDimension (`degenerate_dimension`)

A dimension key kept on the fact with no dimension table behind it, because everything about it is already on the fact: an order number or invoice number.

- `column`: required

## DenyRule (`deny_rule`)

Deny access to the policy's targets (or only to ``denied_members``). Deny overrides every allow.

Guidance: say why in the policy description.

- `denied_members`: optional

## DeploymentTarget (`deployment_target`)

Where an environment builds: which engine, database and schema, with which compute (dbt profile target).

- `data_source`: required
- `database`: optional
- `schema_`: optional, Target schema, e.g. dbt_alex in dev.
- `schema_naming`: optional, Template for custom schemas: '{target}_{custom}'.
- `compute`: optional, Virtual warehouse, cluster or slot reservation name.
- `threads`: optional

## Deprecation (`deprecation`)

Why an object is deprecated, what replaces it and when it goes away.

Guidance: always prefer naming a replacement; if there is none, say why in ``reason``. A person approves the sunset date.

Needs a person's approval: sunset_on

- `replaced_by`: optional, The object to use instead.
- `reason`: optional
- `announced_on`: optional
- `sunset_on`: optional, Date after which the object is retired.
- `migration_note`: optional, How to move from the old object to the replacement.

## DerivationSpec (`derivation_spec`)

Exactly how a derived artifact is computed from its canonical source: the grain, the dimensions it keeps, the canonical measures it pre-computes and the filters it applies. Everything here names canonical members, so the artifact can be rebuilt mechanically and the planner can tell which questions it can answer (``facade.Catalog.can_answer``, the one rule).

Guidance: list measures by their canonical reference (never re-type their formula); keep only dimensions people group by; prefer no filters (a filtered rollup answers fewer questions).

- `grain`: required, What one row is. A plain string is the statement alone: a copy's rows are identified by its kept dimensions and time grain by construction. Give a TableGrain to also name the stored key columns.
- `dimensions`: optional, Canonical dimensions or columns kept as group-by keys.
- `time_dimension`: optional, The time member rolled up, if any.
- `time_grain`: optional, Period one row covers: day, month, fiscal_quarter ...
- `measures`: optional, Canonical measures pre-computed; never a re-typed formula.
- `segments`: optional, Semantic segments baked in (filters by name).
- `filters`: optional, Row filters baked in; each narrows what it can answer.

## DerivedArtifact (`derived_artifact`)

A physical copy kept only for cost and speed (a rollup, aggregate table, semantic pre-aggregation, cache, extract or caching materialized view), declared with the canonical object it is derived from, how it is derived, when it is refreshed and how it is checked against its source. THE one home of rollups (decision 2). Example: rollup_sales_monthly is derived from the canonical measure net_sales, one row per month and product, refreshed daily at 06:00, at most 6 hours behind fact_order_line.

Guidance: create one only when a canonical query is too slow or costly; point derived_from at the semantic model, view or measure (or the canonical table) it summarises; never give it its own business definition.

- `version`: optional, Semantic version of this object's definition.
- `stewardship`: optional
- `id`: optional, Stable identifier, unique in the document. Required only on objects that something else references.
- `name`: required, Machine name, unique within its owner's collection.
- `label`: optional, Human display name.
- `description`: optional
- `synonyms`: optional
- `artifact_kind`: required
- `derived_from`: optional, The canonical semantic model, view, measure or table this copies. Required except for a pre_aggregation.
- `spec`: required
- `refresh`: optional, Required except for engine-managed kinds.
- `consistency`: optional, Required for rollups, aggregate tables and extracts.
- `materialized_as`: optional, Where the rows are stored; None for an in-memory cache or an unbuilt pre-aggregation.
- `built_by`: optional, The transformation model that builds it, if any.
- `engine`: optional, Serving engine for caches and extracts.
- `location`: optional, Extracts: where the files go.
- `file_format`: optional
- `storage`: optional
- `strategy`: optional, Pre-aggregations: how the engine builds it.
- `strategy_native`: optional
- `partition_grain`: optional, Pre-aggregations: one partition per period.
- `build_range`: optional, Pre-aggregations: build only rows in [start, end).
- `update_window`: optional, Pre-aggregations: only partitions this recent are rebuilt.
- `indexes`: optional, Indexes on the stored copy (Cube pre-aggregation indexes).
- `planner_visible`: optional, The planner may answer queries from it (aggregate awareness).
- `consumers`: optional, Named users of an extract or cache.

## DerivedMeasure (`derived_measure`)

Computed from other measures after aggregation. It cannot be summed again across rows; it is recomputed from its inputs at each grain. Its inputs live in the calculation (J3); its additivity is derived from them (facade.measure_additivity).

- `version`: optional, Semantic version of this object's definition.
- `stewardship`: optional
- `id`: optional, Stable identifier, unique in the document. Required only on objects that something else references.
- `name`: required, Machine name, unique within its owner's collection.
- `label`: optional, Human display name.
- `description`: optional
- `synonyms`: optional
- `data_type`: optional
- `unit`: optional, Currency, %, count of units...; required before certification.
- `unit_field`: optional, Row-varying unit, e.g. a currency code column.
- `presentation`: optional
- `visibility`: optional
- `source_text`: optional
- `calculation`: required

## Dimension (`dimension`)

An attribute to group or filter by.

- `stewardship`: optional
- `id`: optional, Stable identifier, unique in the document. Required only on objects that something else references.
- `name`: required, Machine name, unique within its owner's collection.
- `label`: optional, Human display name.
- `description`: optional
- `synonyms`: optional
- `expression`: optional
- `source_text`: optional
- `data_type`: optional
- `presentation`: optional
- `visibility`: optional
- `value_domain`: optional
- `samples`: optional
- `shared_property`: optional
- `dimension_type`: optional
- `tier_edges`: optional, Tier dimensions: ascending bin edges over the expression (LookML tiers: 0, 10, 50 gives <0, 0-10, 10-50, 50+).
- `tier_style`: optional
- `from_measure`: optional
- `per_entity`: optional, With from_measure: the entity it is evaluated for.
- `via`: optional, Join path from per_entity to the measure's model.

## DimensionAttribute (`dimension_attribute`)

A descriptive column of a dimension, with its own change rule when it differs from the dimension's default SCD type.

- `column`: required
- `scd_type`: optional
- `prior_value_column`: optional, Type 3: the column holding the previous value.
- `current_value_column`: optional, Type 6: the column overwritten with the current value on all rows.

## DimensionHierarchy (`dimension_hierarchy`)

A drill path inside a dimension: category > subcategory > product, or a recursive parent-child hierarchy through ``parent_key``.

- `name`: required
- `levels`: optional, Columns, top level first.
- `parent_key`: optional, Recursive hierarchy: column pointing at the parent row.
- `ragged`: optional, Branches have different depths.

## DimensionTable (`dimension_table`)

The role of a table that describes the who, what, where and when of facts with descriptive attributes, one row per member (or per version of a member). Example: dim_product with name, brand and category, keeping history of category changes as new rows (SCD type 2).

Guidance: name the business entity, the surrogate and natural keys, the default SCD type, then attributes that differ from it.

- `stewardship`: optional
- `id`: optional, Stable identifier, unique in the document. Required only on objects that something else references.
- `name`: required, Machine name, unique within its owner's collection.
- `label`: optional, Human display name.
- `description`: optional
- `synonyms`: optional
- `relation`: required, The table, view or transformation model that plays this role.
- `entity`: optional, The business entity a member is: product, customer, date. Maps to a semantic entity. Not needed for junk, audit and date dimensions, which describe no business entity (L3-25).
- `dimension_kind`: optional
- `dimension_kind_native`: optional
- `surrogate_key`: optional, Warehouse-generated key, one per row (version).
- `natural_key`: optional, Business key from the source system.
- `durable_key`: optional, Type 7: key stable across versions of one member.
- `scd_type`: optional
- `history`: optional
- `attributes`: optional
- `hierarchies`: optional
- `related_dimension`: optional, Base dimension of a mini or shrunken dimension; parent of an outrigger.
- `mini_dimension`: optional, Types 4 and 5: the mini-dimension.
- `unknown_member_key`: optional, Key of the 'unknown' row facts use when the value is missing.
- `inferred_member_policy`: optional, Late-arriving facts whose member is not loaded yet: point them at the unknown row, insert an inferred placeholder row updated later, or reject the fact.

## DimensionUsage (`dimension_usage`)

A fact's link to one dimension through foreign-key columns. When one dimension is used several times by the same fact it is role-playing: each use gets a role name (ship_to and bill_to on dim_customer; order_date and ship_date on dim_date).

Guidance: give every usage a role when the same dimension appears twice; use as_of only when the fact holds natural keys.

- `dimension`: required
- `foreign_key`: required, Columns on this table that point at the dimension.
- `role`: optional, Role name for role-playing use: ship_to, order_date.
- `join_mode`: optional
- `as_of_column`: optional, For as_of: the fact's event time column.

## DisambiguationCandidate (`disambiguation_candidate`)

One possible meaning of an ambiguous phrase and when it applies.

Guidance: state ``when`` as a test on the question's words or context ("the question mentions invoices or finance").

- `alias`: required, Short handle used by ``default``.
- `target`: required
- `when`: required
- `example_question`: optional

## DisambiguationRule (`disambiguation_rule`)

An entity disambiguation rule: a phrase people use for several things ("customer": ship-to pharmacy, bill-to account or parent group), the candidate meanings, the default, and what the agent does when the question doesn't decide it.

Guidance: create one whenever a stakeholder correction says "that's not what I meant by X"; a person approves the default.

Needs a person's approval: default

- `stewardship`: optional
- `id`: optional, Stable identifier, unique in the document. Required only on objects that something else references.
- `name`: required, Machine name, unique within its owner's collection.
- `label`: optional, Human display name.
- `description`: optional
- `synonyms`: optional
- `phrases`: required
- `candidates`: required
- `default`: optional, Alias of the meaning to use when nothing decides it.
- `on_ambiguity`: optional

## DisclosureAssertion (`disclosure_assertion`)

The agent returns the expected disclosure mode (e.g. SQL only for PII).

Guidance: one per access policy with a disclosure rule.

- `expected_mode`: required

## DisclosureRule (`disclosure_rule`)

What an answering agent may return for these targets: for restricted or PII data the agent returns SQL instead of results (the user runs it under their own access), or only aggregates, or redirects to the owner.

Guidance: use sql_only for anything with direct identifiers or health data; give a redirect team for out-of-scope domains.

- `mode`: required
- `min_group_size`: optional, For aggregates_only.
- `redirect_to`: optional, For redirect: the owning team.
- `message`: optional, What the agent tells the user.

## Distribution (`distribution`)

How an MPP engine spreads a table's rows across nodes (Redshift DISTSTYLE, Synapse DISTRIBUTION, Greenplum DISTRIBUTED BY).

- `style`: required
- `keys`: optional

## DocLink (`doc_link`)

A link to a document about the object (runbook, dashboard, spec, decision log, ticket).

Guidance: link only documents you have read; prefer stable URLs.

- `title`: required
- `url`: required
- `link_kind`: optional

## DocSection (`doc_section`)

A free-text section with a title.

Guidance: only for content no typed section fits.

- `title`: required
- `body`: required

## Documentation (`documentation`)

Knowledge about an object, for humans and for AI retrieval.

Guidance: an AI may draft every field here (mark ``Authorship.documentation_origin = ai_drafted``); exclusions and valid ranges come from the definition's filters and profiling.

- `ai_description`: optional, Retrieval text: when to use, grain, what it is not, common synonyms.
- `grain`: optional, One row per ... (for relations and models).
- `agent_instructions`: optional
- `valid_ranges`: optional
- `exclusions`: optional, What is deliberately left out (test accounts, returns ...).
- `known_issues`: optional
- `links`: optional
- `examples`: optional, Verified queries that use this object.
- `fill_in_guidance`: optional, Instance-level override of the class guidance.

## DomainThreshold (`domain_threshold`)

A per-domain pass threshold inside a launch gate.

Guidance: set by the domain owner.

- `domain`: required
- `threshold`: required
- `min_cases`: optional

## DomainValue (`domain_value`)

Root of values without identity: equal content means equal objects. Used for SQL nodes, data types, durations and anonymous semantic parts.

- `value`: required
- `label`: optional
- `synonyms`: optional

## Duration (`duration`)

A length of time in a standard unit (refresh intervals, SQL intervals).

- `quantity`: required
- `unit`: required

## DynamicTableMaterialization (`dynamic_table_materialization`)

Built as a declarative self-refreshing table (Snowflake dynamic table, Databricks streaming table): the engine keeps it within ``target_lag`` of its inputs, or refreshes it when its downstream needs it.

- `target_lag`: optional
- `downstream`: optional, TARGET_LAG = DOWNSTREAM.
- `refresh_mode`: optional

## EmailMask (`email_mask`)

Mask the local part of an email, optionally keeping the domain.

Guidance: keep_domain helps analysis by organisation.

- `keep_domain`: optional

## Entity (`entity`)

A key that identifies a business thing and lets models join. ``groupable`` lets the same key be used as a dimension (Cube, Hex).

- `stewardship`: optional
- `id`: optional, Stable identifier, unique in the document. Required only on objects that something else references.
- `name`: required, Machine name, unique within its owner's collection.
- `label`: optional, Human display name.
- `description`: optional
- `synonyms`: optional
- `expression`: optional
- `source_text`: optional
- `data_type`: optional
- `presentation`: optional
- `visibility`: optional
- `value_domain`: optional
- `samples`: optional
- `shared_property`: optional
- `entity_type`: required
- `groupable`: optional

## EnumDomain (`enum_domain`)

A list of values; ``is_complete`` when it is the full list (Snowflake is_enum).

- `values`: required
- `is_complete`: optional

## EnumType (`enum_type`)

A closed set of labels in declaration order (which is also sort order in Postgres, MySQL and DuckDB).

Guidance: list the labels exactly; if the engine has no enum, keep the labels here and let the engine mapping emulate it.

- `values`: required

## Environment (`environment`)

An isolated place where the project is built and run: development (per person), CI (per pull request), staging, production. Changes move from one to the next (promotion).

Guidance: production never defers; CI usually defers to production and builds only changed models (slim CI).

- `id`: optional, Stable identifier, unique in the document. Required only on objects that something else references.
- `name`: required, Machine name, unique within its owner's collection.
- `label`: optional, Human display name.
- `description`: optional
- `synonyms`: optional
- `tier`: required
- `target`: required
- `defer_to`: optional, Read unbuilt upstream models from here (dbt --defer).
- `promotes_to`: optional
- `publish_strategy`: optional
- `data_scope`: optional
- `variables`: optional

## EnvironmentVariable (`environment_variable`)

A non-secret setting (secrets are never stored in the model).

- `name`: required
- `value`: required

## EphemeralMaterialization (`ephemeral_materialization`)

Not stored: inlined as a CTE into the models that use it.


## EvalCase (`eval_case`)

One eval question with the assertions a correct answer satisfies, the pin that keeps it stable, its domain slice and where it came from.

Guidance: draft cases from dashboards and corrections; every value assertion needs a pin; a domain owner validates each case.

- `id`: optional, Stable identifier, unique in the document. Required only on objects that something else references.
- `name`: required, Machine name, unique within its owner's collection.
- `label`: optional, Human display name.
- `description`: optional
- `synonyms`: optional
- `question`: required
- `assertions`: required
- `reference_answer`: optional
- `pin`: optional
- `domain`: optional
- `source`: optional
- `derived_from`: optional
- `tags`: optional

## EvalPin (`eval_pin`)

What makes an expected answer stable: a snapshot date, a stable table, or a time-travel timestamp.

Guidance: prefer a snapshot date with closed periods ("2026-Q3") so the answer cannot change.

- `as_of`: optional
- `stable_table`: optional
- `time_travel_at`: optional

## EvalRun (`eval_run`)

One run of an eval set against a specific agent configuration: skill version, git SHA, model id, per-assertion results, tokens and wall-clock. An observation: it lives in an observations file, not in definitions.

Guidance: written by the eval harness; change one component per run (``changed_component``) so deltas are attributable.

- `id`: optional, Stable identifier, unique in the document. Required only on objects that something else references.
- `eval_set`: required
- `eval_set_version`: required
- `started_at`: required
- `model_id`: required
- `skill_version`: optional
- `git_sha`: optional
- `agent_version`: optional
- `changed_component`: optional, The one thing changed versus the baseline run.
- `results`: required
- `wall_clock_seconds`: optional

## EvalSet (`eval_set`)

A fixed set of eval cases with an optional launch gate. Changes to skills or models are measured against it one change at a time.

Guidance: keep cases pinned and add stakeholder corrections as new cases; bump ``version`` when cases change so runs stay comparable.

- `stewardship`: optional
- `id`: optional, Stable identifier, unique in the document. Required only on objects that something else references.
- `name`: required, Machine name, unique within its owner's collection.
- `label`: optional, Human display name.
- `description`: optional
- `synonyms`: optional
- `version`: optional
- `domain`: optional
- `cases`: required
- `gate`: optional

## EventTrigger (`event_trigger`)

Run when something happens outside the data: a file arrives, a message is published, a webhook is called, another pipeline finishes.

- `event`: required
- `source`: optional, Bucket, topic or endpoint name.
- `pipeline`: optional
- `on_status`: optional

## ExecutionRightsRule (`execution_rights_rule`)

Whose rights a query runs with (Snowflake owner's or caller's rights).

Guidance: caller is the safe default for agents.

- `execute_as`: optional
- `service_principal`: optional

## Export (`export`)

Root of values without identity: equal content means equal objects. Used for SQL nodes, data types, durations and anonymous semantic parts.

- `name`: required
- `export_as`: optional
- `target_path`: optional

## ExposedMember (`exposed_member`)

A member shown in a view, with local overrides (Cube includes/alias, Hex view overrides, LookML fields). ``member`` carries the join path, so a view can expose ship_to.region and bill_to.region side by side.

- `member`: required
- `alias`: optional
- `label`: optional
- `description`: optional
- `presentation`: optional
- `visibility`: optional

## Exposure (`exposure`)

A downstream use of the project's data that is outside it: a dashboard, notebook, ML model or application. Declaring it shows what breaks when an upstream model changes.

- `stewardship`: optional
- `id`: optional, Stable identifier, unique in the document. Required only on objects that something else references.
- `name`: required, Machine name, unique within its owner's collection.
- `label`: optional, Human display name.
- `description`: optional
- `synonyms`: optional
- `exposure_type`: required
- `exposure_type_native`: optional
- `depends_on`: required
- `url`: optional
- `maturity`: optional

## ExpressionCheck (`expression_check`)

A row-level predicate that must be true for every row.

Guidance: one business rule per check (net <= gross).

- `predicate`: required

## ExpressionMask (`expression_mask`)

Any masking expression (vendor masking functions).

Guidance: last resort; prefer a named strategy.

- `expression`: required

## ExpressionText (`expression_text`)

Source text of an expression, kept for round trips and for what the structured tree cannot type. One text per dialect variant (OSI).

Guidance: copy the vendor text verbatim; never paraphrase.

- `text`: required
- `language`: optional
- `language_native`: optional
- `dialect`: optional, Dialect name, e.g. snowflake, postgres.

## ExternalTable (`external_table`)

A table whose files live outside the engine, which only reads them (Snowflake external table, BigQuery external table, Hive external).

- `version`: optional, Semantic version of this object's definition.
- `stewardship`: optional
- `id`: optional, Stable identifier, unique in the document. Required only on objects that something else references.
- `name`: required, Machine name, unique within its owner's collection.
- `label`: optional, Human display name.
- `description`: optional
- `synonyms`: optional
- `columns`: optional, 0..n: some sources declare no columns (OSI).
- `keys`: optional
- `checks`: optional
- `indexes`: optional
- `storage`: optional
- `row_count_estimate`: optional
- `size_bytes_estimate`: optional
- `location`: required
- `file_format`: optional

## Fact (`fact`)

A row-level numeric value that measures aggregate, not grouped by (Snowflake facts, OSI fields with default_aggregation).

- `stewardship`: optional
- `id`: optional, Stable identifier, unique in the document. Required only on objects that something else references.
- `name`: required, Machine name, unique within its owner's collection.
- `label`: optional, Human display name.
- `description`: optional
- `synonyms`: optional
- `expression`: optional
- `source_text`: optional
- `data_type`: optional
- `presentation`: optional
- `visibility`: optional
- `value_domain`: optional
- `samples`: optional
- `shared_property`: optional

## FactMeasure (`fact_measure`)

A numeric fact column and how it may be summed. Additive: across all dimensions (quantity). Semi-additive: not across some (a stock level must not be summed across days). Non-additive: never summed (unit price, a ratio); aggregate it differently or store its parts.

Guidance: store additive parts (amount, quantity) rather than ratios; mark balances and levels semi-additive across the snapshot date.

- `column`: required
- `additivity`: optional
- `non_additive_across`: optional, Fact columns (dimension keys or snapshot date) it must not be summed across.
- `over_time`: optional, Semi-additive only: how to aggregate across non_additive_across (first, last, min, max, average); None means last (closing balance).
- `unit`: optional
- `lag_between`: optional, Accumulating snapshots: this measure is the lag between two milestones.

## FactTable (`fact_table`)

The role of a table that records measurements of a business process at a declared grain, with foreign keys to the dimensions that describe them. Example: fact_order_line, one row per order line, with quantity and net amount, keyed to date, product and customer.

Guidance: pick the business process, declare the grain, then the dimensions, then the measures (Kimball's four steps).

- `stewardship`: optional
- `id`: optional, Stable identifier, unique in the document. Required only on objects that something else references.
- `name`: required, Machine name, unique within its owner's collection.
- `label`: optional, Human display name.
- `description`: optional
- `synonyms`: optional
- `relation`: required, The table, view or transformation model that plays this role.
- `fact_kind`: required
- `business_process`: required, The process measured: order taking, inventory, fulfillment.
- `grain`: required
- `dimensions`: optional
- `degenerate_dimensions`: optional
- `measures`: optional
- `milestones`: optional, Accumulating snapshots only, in process order.
- `snapshot_period`: optional, Periodic snapshots only: day, week, month or a custom grain.
- `snapshot_column`: optional, Periodic snapshots only: the snapshot date column.
- `factless_purpose`: optional

## FailureThreshold (`failure_threshold`)

When failing rows turn a check into warn or error: a count or a fraction of rows (dbt warn_if / error_if).

Guidance: start strict (any failure) and loosen with evidence.

- `op`: optional
- `value`: required
- `unit`: optional

## FamilySpec (`type_family_spec`)

One node of the type family tree (data/types.yaml ``families``): its id and a plain description of what values of that family have in common.

- `id`: required
- `description`: required

## FieldGroup (`field_group`)

Root of values without identity: equal content means equal objects. Used for SQL nodes, data types, durations and anonymous semantic parts.

- `name`: required
- `members`: optional, Aliases or names of exposed members.
- `subgroups`: optional

## FileDrop (`file_drop`)

Ingest files that arrive in a storage location (a partner drops CSVs into a bucket every night).

- `location`: required
- `path_pattern`: required, Glob or regex of file paths: orders/*.csv.gz
- `file_format`: required
- `arrival`: optional
- `after_load`: optional
- `dedupe_by`: optional

## FileFormatSpec (`file_format`)

How a file encodes rows. Example: CSV with header, ``;`` delimiter, UTF-8, gzip; or Parquet with snappy compression.

Guidance: set only the options that differ from the format's defaults.

- `format`: required
- `format_native`: optional
- `compression`: optional
- `delimiter`: optional
- `quote`: optional
- `escape`: optional
- `header`: optional
- `skip_rows`: optional
- `encoding`: optional, Character set, e.g. UTF-8.
- `null_values`: optional
- `date_format`: optional
- `timestamp_format`: optional
- `multiline`: optional, JSON: one document spans lines.

## FillInGuidance (`fill_in_guidance`)

How a person or an AI in the studio should fill an element: what to fill, where to infer it from, which fields need a person's approval, examples and things to avoid. Used at class level (emitted by ``knowledge.guidance_pack``) and per instance (overrides).

Guidance: write instructions as imperatives a new analyst could follow; name concrete warehouse signals in ``infer_from``.

- `fill`: required, What to fill, in one or two sentences.
- `infer_from`: optional
- `human_approval`: optional, Field names a person must approve.
- `examples`: optional
- `avoid`: optional

## Filter (`filter`)

A predicate with its stage. If ``stage`` is None it is derived: referencing a measure means group, otherwise row.

- `predicate`: required
- `stage`: optional

## FixedReturn (`fixed_return`)

The routine always returns this type (COUNT -> int64 canonically).

- `data_type`: required

## FloatType (`float_type`)

A binary floating-point number (IEEE 754). ``bfloat16`` is the 16-bit brain-float layout used for ML embeddings.

Guidance: REAL/FLOAT4 -> 32, DOUBLE/FLOAT8/FLOAT64 -> 64. Beware: Snowflake FLOAT is always 64 bits; SQL Server FLOAT(n<=24) is 32.

- `bits`: optional
- `layout`: optional

## Formula (`formula`)

An expression over input aliases (AliasRef) or SemanticRefs.

- `inputs`: optional
- `expression`: required
- `inline_aggregate_scope`: optional

## FreshnessCheck (`freshness_check`)

Freshness, in plain words: is the data recent enough? It looks at the newest value of ``timestamp_field`` and compares its age with the limits: yesterday's sales should be loaded by 06:00, so warn after 26 hours and fail after 36. Stale data gives answers that look right but describe the past (a stock-out already fixed, a week's sales missing).

Guidance: leave expectation empty and put the promise on the guarded object's stewardship.

- `expectation`: optional, Only when the guarded object states no promise of its own.

## FreshnessExpectation (`freshness_expectation`)

The freshness promise: how recent the data is expected to be (loaded every N; late after N; stale after N). The ONE type for this fact.

Guidance: infer the cadence from load timestamps and scheduler metadata; a person confirms the promise.

- `expected_every`: optional
- `warn_after`: optional
- `error_after`: optional
- `timestamp_field`: optional, Column that holds the load or event time.
- `timezone`: optional

## GeneratedColumn (`generated_column`)

How a computed (generated) column gets its value: ``GENERATED ALWAYS AS (amount * 0.9) STORED``.

Guidance: fill only when the engine computes the column itself; a column computed by a transformation model is an ordinary column.

- `expression`: required
- `storage`: optional

## GlossaryTerm (`glossary_term`)

A business concept in plain words, with its synonyms and abbreviations, its place among other terms, and the semantic objects that compute it.

Guidance: an AI may draft definitions and synonyms from docs and query logs (documentation_origin ai_drafted), but the definition, lookback and exclusions must be approved by the owning team before the term is certified.

Needs a person's approval: definition, lookback_window, exclusions

- `stewardship`: optional
- `id`: optional, Stable identifier, unique in the document. Required only on objects that something else references.
- `name`: required, Machine name, unique within its owner's collection.
- `label`: optional, Human display name.
- `description`: optional
- `synonyms`: optional
- `definition`: required, One or two plain sentences a new employee understands; no formula.
- `abbreviations`: optional
- `hidden_labels`: optional
- `scheme`: optional, Domain or vocabulary this term belongs to (sales, supply ...).
- `scope_note`: optional
- `examples`: optional
- `broader`: optional
- `related`: optional
- `bindings`: optional
- `counts_entity`: optional, The business thing the term counts or describes.
- `lookback_window`: optional, Trailing window the term implies (active = ordered in last 90 days).
- `exclusions`: optional, Rows or accounts the term leaves out.
- `not_to_be_confused_with`: optional

## GrainDuration (`grain_duration`)

A quantity of grains: 1 fiscal_year, 52 week, 28 day (M2-10).

- `quantity`: required
- `grain`: required

## GrainSpec (`grain_spec`)

The grain of a question or of a table in comparable form: which entities identify one row, which further entities a row can be grouped by (``reachable``: foreign keys, dimension attributes) and which period one row covers.

Guidance: entities by semantic entity name, not column name; copy from the table's grain declaration; leave time_grain empty for event-level tables; set snapshot for periodic snapshot facts.

- `entities`: optional
- `reachable`: optional
- `time_grain`: optional
- `snapshot`: optional, Rows hold a level per period; periods are never summed.
- `statement`: optional

## HashMask (`hash_mask`)

Replace with a salted hash: joinable, not readable.

Guidance: name the salt secret, never its value.

- `algorithm`: optional, Closed set. md5 is accepted so old policies load, and reported as weak by policy_findings.
- `salt_secret`: optional, Name of the secret holding the salt (or the HMAC key). Without one, low-variety values such as phone numbers or tax ids can be recovered by hashing every possible value; policy_findings reports it.

## Hierarchy (`hierarchy`)

Ordered drill path: country > region > city (levels), or a recursive parent-child hierarchy (an employee's manager; an account's parent account) given by ``child`` and ``parent`` keys. ``ragged``: branches have different depths (a city with no region).

- `id`: optional, Stable identifier, unique in the document. Required only on objects that something else references.
- `name`: required, Machine name, unique within its owner's collection.
- `label`: optional, Human display name.
- `description`: optional
- `synonyms`: optional
- `levels`: optional
- `child`: optional, Parent-child: the member's own key.
- `parent`: optional, Parent-child: the key of its parent row.
- `ragged`: optional

## HubTable (`hub_table`)

Data Vault hub: the list of unique business keys of one core concept (every customer number ever seen), with a hash key, load date and source.

- `stewardship`: optional
- `id`: optional, Stable identifier, unique in the document. Required only on objects that something else references.
- `name`: required, Machine name, unique within its owner's collection.
- `label`: optional, Human display name.
- `description`: optional
- `synonyms`: optional
- `relation`: required, The table, view or transformation model that plays this role.
- `business_key`: required
- `hash_key`: required
- `load_date`: required
- `record_source`: required

## IdentityColumn (`identity_column`)

An auto-numbering column: ``GENERATED ALWAYS AS IDENTITY``, SERIAL, AUTOINCREMENT. Typical for surrogate keys built inside the database.

- `start`: optional
- `increment`: optional
- `always`: optional, ALWAYS (user may not supply values) vs BY DEFAULT.
- `ordered`: optional, Snowflake ORDER/NOORDER: whether values follow insert order.

## IncrementalMaterialization (`incremental_materialization`)

Built once, then updated with only new or changed rows on each run.

Guidance: merge/delete_insert need a unique_key; partition replacement needs partition_by; microbatch needs event_time, batch_size and begin. Describe the incremental filter in ``filter``.

- `strategy`: optional
- `strategy_native`: optional, Adapter-specific strategy name when strategy=other.
- `unique_key`: optional
- `on_schema_change`: optional
- `filter`: optional, Rows read on incremental runs (is_incremental() block).
- `incremental_predicates`: optional, Extra predicates limiting the target scan.
- `partition_by`: optional
- `merge_update_columns`: optional
- `merge_exclude_columns`: optional
- `event_time`: optional
- `batch_size`: optional
- `begin`: optional
- `lookback`: optional, Microbatch: earlier batches reprocessed each run.

## Index (`index`)

An auxiliary structure that finds rows faster without changing results. Typical for row stores (B-tree on ``customer_id``); columnar warehouses mostly use clustering and pruning instead.

- `id`: optional, Stable identifier, unique in the document. Required only on objects that something else references.
- `name`: required, Machine name, unique within its owner's collection.
- `label`: optional, Human display name.
- `description`: optional
- `synonyms`: optional
- `keys`: required
- `method`: optional
- `method_native`: optional
- `unique`: optional
- `where`: optional, Partial index predicate.
- `include`: optional, Covering columns stored in the index.
- `clustered`: optional

## Ingestion (`ingestion`)

A declared extract-load job: copy these objects from that source system into these landing tables, by this method, on this schedule. Example: ERP orders and order lines by log-based CDC into raw_erp every 15 minutes.

Guidance: one Ingestion per connector configuration; list one stream per source object.

- `version`: optional, Semantic version of this object's definition.
- `stewardship`: optional
- `id`: optional, Stable identifier, unique in the document. Required only on objects that something else references.
- `name`: required, Machine name, unique within its owner's collection.
- `label`: optional, Human display name.
- `description`: optional
- `synonyms`: optional
- `source_system`: required
- `method`: required
- `connector`: optional
- `streams`: required
- `schedule`: optional
- `schema_evolution`: optional
- `service_levels`: optional
- `checks`: optional, Checks run as data lands (shift left).
- `lineage_identity`: optional, OpenLineage job name.
- `observed`: optional

## IngestionStream (`ingestion_stream`)

One source object copied into one target (a table of the ERP into one landing table).

- `source_object`: required
- `target`: required
- `primary_key`: optional
- `write`: optional
- `columns`: optional, Column selection; empty means all.
- `history_mode`: optional, Keep every version at landing (SCD2 history, Fivetran history mode).

## IntegerType (`integer_type`)

A whole number in two's complement with a fixed width. int8 ... int256 and the unsigned variants are parameter values (bits, signed), not classes.

Guidance: use the declared width (SMALLINT -> 16, INT -> 32, BIGINT -> 64); if an engine only says NUMBER(38,0), that is a DecimalType.

- `bits`: optional
- `signed`: optional

## IntervalSchedule (`interval_schedule`)

Run every fixed interval (every 15 minutes) from an anchor time.

- `every`: required
- `start_at`: optional

## IntervalType (`interval_type`)

A span of time. ``fields`` picks the ANSI class; ``start_unit`` and ``end_unit`` hold a qualifier such as DAY TO SECOND; ``precision`` is the fractional-second digits.

Guidance: INTERVAL YEAR TO MONTH -> year_month; DAY TO SECOND -> day_time; a bare INTERVAL in Postgres/DuckDB/BigQuery -> mixed.

- `fields`: optional
- `start_unit`: optional
- `end_unit`: optional
- `precision`: optional

## JoinPath (`join_path`)

A named path through relationships, for when several paths exist.

- `id`: optional, Stable identifier, unique in the document. Required only on objects that something else references.
- `name`: required, Machine name, unique within its owner's collection.
- `label`: optional, Human display name.
- `description`: optional
- `synonyms`: optional
- `steps`: required

## KeptMember (`kept_member`)

A canonical dimension (or column) a derived artifact keeps as a group-by key, optionally reached through a join path (role-playing: ship-to country vs bill-to country). A bare string means no path.

- `target`: required
- `via`: optional

## KeyConstraint (`key_constraint`)

A primary, unique or foreign key on a relation. Example: primary key ``(order_id)``; foreign key ``(customer_id)`` referencing ``customers``.

Guidance: inline keys without a name get ``pk_<table>``, ``uq_<table>_<cols>`` or ``fk_<table>_<cols>``.

- `id`: optional, Stable identifier, unique in the document. Required only on objects that something else references.
- `name`: required, Machine name, unique within its owner's collection.
- `label`: optional, Human display name.
- `description`: optional
- `synonyms`: optional
- `key_kind`: required
- `columns`: required, Column names of the owning relation, in key order.
- `references`: optional, For foreign keys: the referenced primary or unique key.
- `referenced_relation`: optional, For foreign keys whose target key is not declared.
- `referenced_columns`: optional
- `on_delete`: optional
- `on_update`: optional
- `enforced`: optional, Many warehouses declare keys without enforcing them.
- `rely`: optional, Optimizer may trust the key even if not enforced (RELY).
- `deferrable`: optional

## KeyPair (`key_pair`)

Root of values without identity: equal content means equal objects. Used for SQL nodes, data types, durations and anonymous semantic parts.

- `from_key`: required
- `to_key`: required
- `match`: optional
- `asof_direction`: optional
- `range_end`: optional, For range: end of the to-side range (valid_to).
- `range_bounds`: optional
- `null_safe`: optional, NULL keys match each other (IS NOT DISTINCT FROM).

## KeyTableNote (`key_table_note`)

A key table: grain, scope and exclusions, usage, join keys and required filters. Fields left empty are read from the table's own Stewardship (the document adds only domain narrative).

Guidance: rank tables by references in the transformation graph; never list a deprecated table except to warn against it.

- `table`: required
- `grain`: optional
- `scope`: optional
- `exclusions`: optional
- `usage`: optional
- `join_keys`: optional
- `required_filters`: optional

## KnownIssue (`known_issue`)

A gotcha or known issue: something that silently gives wrong answers if you don't know it (double counting after a join, a timezone shift, a backfill gap).

Guidance: harvest from stakeholder corrections and review comments; state the symptom, the cause and the workaround.

- `summary`: required
- `detail`: optional
- `severity`: optional
- `workaround`: optional
- `since`: optional
- `tracked_in`: optional, Ticket or doc URL.

## KpiSanityCheck (`kpi_sanity_check`)

A daily comparison of a top KPI computed by the agent's path with the blessed dashboard's figure; a mismatch beyond tolerance alerts (or blocks answers) before users see silently wrong numbers.

Guidance: one per top KPI on the leadership dashboard; the KPI owner sets the tolerance.

- `stewardship`: optional
- `id`: optional, Stable identifier, unique in the document. Required only on objects that something else references.
- `name`: required, Machine name, unique within its owner's collection.
- `label`: optional, Human display name.
- `description`: optional
- `synonyms`: optional
- `measure`: required
- `blessed`: required
- `group_by`: optional
- `filters`: optional
- `period`: required, Trailing period compared (e.g. last 1 month).
- `tolerance`: required, Relative difference allowed.
- `evaluated_every`: required
- `on_mismatch`: optional

## LaunchGate (`launch_gate`)

The bar an agent or skill version must clear on an eval set before launch (the article: domain owners gate at about 90%).

Guidance: never lower a threshold to pass a run; a person owns the gate.

Needs a person's approval: threshold

- `threshold`: required, Share of cases that must pass, in [0, 1].
- `min_cases`: optional
- `per_domain`: optional
- `max_regression`: optional, Largest allowed accuracy drop versus the last passing run.
- `no_new_failures`: optional, Fail the gate when any case that passed in the baseline run fails now, even if overall accuracy holds.
- `min_repeats`: optional, Times each case must be run. An agent answers differently from run to run, so a case counts as passed only when it passed in at least pass_share_per_case of its repeats.
- `pass_share_per_case`: optional
- `approver`: optional

## LevelOfDetail (`level_of_detail`)

Evaluate an input at a different grain than the query: FIXED (only these dimensions), INCLUDE (query plus these), EXCLUDE (query minus these). Cube multi_stage, Tableau LOD, percent of a parent total.

- `input`: required
- `mode`: required
- `dimensions`: optional
- `reaggregate`: optional, How to roll the detailed values up to the query grain.
- `ratio_input`: optional

## Lifecycle (`lifecycle`)

Where an object stands: draft, in review, certified, canonical, deprecated or retired, with the audit trail of moves and the review cadence that drives scheduled pruning.

Guidance: new or AI-drafted objects start as draft; only a person moves an object to certified or canonical. Use ``transition`` to move, never edit ``status`` by hand. Read trust through ``effective_status``: a certified status whose approval was later rejected, or whose definition changed since approval, does not count.

- `status`: optional
- `deprecation`: optional
- `history`: optional
- `review_every`: optional, Re-review cadence; overdue objects are pruning candidates.
- `last_reviewed_on`: optional

## LifecycleEvent (`lifecycle_event`)

One recorded move between lifecycle statuses (an audit entry).

Guidance: written by tooling when a status changes; do not invent past events.

- `from_status`: required
- `to_status`: required
- `at`: required
- `by`: optional
- `note`: optional

## LineageEdge (`lineage_edge`)

Data flows from ``source`` to ``target``. Table level when both ends are relations, column level when both are columns or fields. A column built from two columns is two edges sharing ``via`` and ``expression``. Definition ancestry (extends, refinements) is NOT lineage.

Guidance: parse transformation SQL to propose column edges (origin parsed); declared edges come from pipeline code; mark guesses as inferred; for OpenLineage imports set origin observed and copy job, datasets and facets.

- `id`: optional, Stable identifier, unique in the document. Required only on objects that something else references.
- `source`: required
- `target`: required
- `transformation`: optional
- `expression`: optional
- `via`: optional, Job, model, query or pipeline step that moves the data (ENGINEERING).
- `origin`: optional
- `job`: optional, OpenLineage job (namespace, name) that produced the edge.
- `source_dataset`: optional, OpenLineage name of the source dataset.
- `target_dataset`: optional, OpenLineage name of the target dataset.
- `facets`: optional, OpenLineage facets kept from the run event.

## LineageIdentity (`lineage_identity`)

The name OpenLineage (and catalogs that speak it) use for a dataset or job: a namespace (where it lives, e.g. ``snowflake://acme.ap-southeast-1`` or ``airflow://prod``) plus a name (``analytics.marts.fact_order_line``). Declaring it lets run events from the orchestrator join the model. It lives here so lineage edges can carry it.

Guidance: follow the OpenLineage naming spec for the engine.

- `namespace`: required
- `name`: required

## LinkTable (`link_table`)

Data Vault link: a relationship between two or more hubs (customer placed order), one row per distinct combination of their keys.

- `stewardship`: optional
- `id`: optional, Stable identifier, unique in the document. Required only on objects that something else references.
- `name`: required, Machine name, unique within its owner's collection.
- `label`: optional, Human display name.
- `description`: optional
- `synonyms`: optional
- `relation`: required, The table, view or transformation model that plays this role.
- `hubs`: required
- `hub_hash_keys`: required, This table's columns holding each hub's hash key, in hub order.
- `hash_key`: required
- `load_date`: required
- `record_source`: required

## LookupDomain (`lookup_domain`)

Values come from a lookup relation.

- `relation`: required
- `value_column`: required
- `label_column`: optional

## ManualTrigger (`manual_trigger`)

Run only when someone (or an API call) starts it.


## MapType (`map_type`)

Keys to values (composition). Fixes the v2 gap where a map had no value type (round-2 tester T07).

Guidance: key and value are full types; keys are never NULL.

- `key`: required
- `value`: required
- `value_nullable`: optional

## MaterializedView (`materialized_view`)

A stored query whose result is kept and refreshed. A Snowflake dynamic table is a MaterializedView with ``refresh.strategy = max_staleness`` (TARGET_LAG) and a ``refresh_mode`` (D-PHY-06).

- `version`: optional, Semantic version of this object's definition.
- `stewardship`: optional
- `id`: optional, Stable identifier, unique in the document. Required only on objects that something else references.
- `name`: required, Machine name, unique within its owner's collection.
- `label`: optional, Human display name.
- `description`: optional
- `synonyms`: optional
- `columns`: optional, 0..n: some sources declare no columns (OSI).
- `keys`: optional
- `checks`: optional
- `indexes`: optional
- `storage`: optional
- `row_count_estimate`: optional
- `size_bytes_estimate`: optional
- `definition_sql`: optional
- `query`: optional
- `refresh`: optional
- `refresh_mode`: optional

## MaterializedViewMaterialization (`materialized_view_materialization`)

Built as an engine materialized view that the engine refreshes.

- `refresh`: optional

## MeasureInput (`measure_input`)

One input of a calculation: a reference plus the attributes of this use (association class). Owned by the Calculation slot it fills.

- `measure`: required
- `alias`: optional, Name used by a Formula expression (AliasRef).
- `filters`: optional
- `offset`: optional, Shift back in time: 1 year, 1 fiscal_quarter.
- `offset_to_grain`: optional, Shift to the start of the grain (month to date).
- `fill_nulls_with`: optional
- `join_to_timespine`: optional, None keeps the measure's own setting.
- `via`: optional, Join path used for this input only (M2-02).

## MemberGrantRule (`member_grant_rule`)

Allow only these semantic members (LookML access_grant, Cube member access). Anything not listed is hidden for the policy's principals.

Guidance: list members explicitly; prefer granting a SemanticView in ``AccessPolicy.applies_to``.

- `allowed_members`: required

## MemberNote (`member_note`)

A dimension or measure worth knowing in this domain, with a note.

Guidance: say when to use it, not what it is (that is on the member).

- `target`: required
- `note`: required

## MemberPath (`member_path`)

A member reached through a join path: the target plus the relationships walked (role-playing). A bare string means no path.

- `target`: required
- `via`: optional

## MetadataCatalog (`metadata_catalog`)

A service that registers datasets so engines can find them (technical catalog / metastore: Glue, Unity, Iceberg REST) or so people can find and govern them (discovery catalog: DataHub, Atlan). In a lakehouse several engines share one technical catalog.

- `stewardship`: optional
- `id`: optional, Stable identifier, unique in the document. Required only on objects that something else references.
- `name`: required, Machine name, unique within its owner's collection.
- `label`: optional, Human display name.
- `description`: optional
- `synonyms`: optional
- `catalog_kind`: required
- `catalog_kind_native`: optional
- `catalog_role`: optional
- `uri`: optional

## Milestone (`milestone`)

One step of a process tracked by an accumulating snapshot, with the column that holds its date (empty until the step happens).

- `name`: required
- `date_column`: required
- `role`: optional, The DimensionUsage role on the date dimension, if any.

## ModelVersion (`model_version`)

One version of a versioned model (dbt ``versions:``): the contract shape consumers pin to, which is not the SemVer of the definition.

- `v`: required, Version label: 1, 2, 2024_q3.
- `produces`: optional, The relation this version writes, if it differs.
- `deprecation_date`: optional

## MonitoringSignal (`monitoring_signal`)

A declarative health signal for the answering system, computed on a schedule over a trailing window (weekly correction rate, share resolved via the semantic layer, eval accuracy trend).

Guidance: define numerator and denominator in plain words over the observation logs; one owner per signal.

- `stewardship`: optional
- `id`: optional, Stable identifier, unique in the document. Required only on objects that something else references.
- `name`: required, Machine name, unique within its owner's collection.
- `label`: optional, Human display name.
- `description`: optional
- `synonyms`: optional
- `signal_kind`: required
- `definition`: required
- `numerator`: optional
- `denominator`: optional
- `computed_from`: required
- `window`: required
- `evaluated_every`: required
- `desired_direction`: required
- `is_rate`: optional
- `threshold`: optional
- `eval_set`: optional, For eval_accuracy.

## NavigationEntry (`navigation_entry`)

In a router: which reference document covers which domain.

Guidance: one entry per domain reference.

- `domain`: required
- `document`: required
- `when`: optional

## NonAdditiveSpec (`non_additive_spec`)

Semi-additivity: along ``dimension`` take the first, last, lowest, highest or average value instead of summing (an account balance at period end; average inventory over a month). Usually a time dimension, but a snapshot or version dimension works too. ``within`` names the groupings the choice is made per (per account): a pre-aggregation that drops one of them cannot answer (M2-17).

- `dimension`: required
- `choose`: optional, How to aggregate across ``dimension``: first, last, min, max or average (decision 3: the one semi-additivity vocabulary, shared with dimensional.FactMeasure.over_time).
- `within`: optional, Groupings for the choice, e.g. per account.
- `tie_break`: optional, Order among rows with the same dimension value.
- `nulls`: optional, Skip rows whose value is NULL when choosing.

## NotNullCheck (`not_null_check`)

Columns must not be NULL.

Guidance: propose for keys and required business fields.

- `columns`: required

## Notify (`notify`)

Root of values without identity: equal content means equal objects. Used for SQL nodes, data types, durations and anonymous semantic parts.

- `channel`: required
- `channel_native`: optional
- `target`: required, Name of a channel or group (not a personal address).

## NullifyMask (`nullify_mask`)

Show NULL. Works on every type.

Guidance: the safe default when nothing else is asked for.


## ObjectInterface (`object_interface`)

A user-defined interface that several SemanticModels implement.

- `id`: optional, Stable identifier, unique in the document. Required only on objects that something else references.
- `name`: required, Machine name, unique within its owner's collection.
- `label`: optional, Human display name.
- `description`: optional
- `synonyms`: optional
- `properties`: optional
- `extends`: optional

## ObservedState (`observed_state`)

The latest known status of an asset or pipeline, kept as a cache for display and provenance (the newest data timestamp answers "how fresh?"). Latest only: run history lives in the orchestrator (D-ENG-01).

- `status`: optional
- `observed_at`: required
- `latest_data_at`: optional
- `row_count`: optional

## OpaqueType (`opaque_type`)

A vendor type with no canonical meaning (Postgres tsvector, SQL Server hierarchyid, ClickHouse AggregateFunction state, Oracle ROWID). Kept as written so adapters round-trip it; ``closest`` is the canonical type to use when the value must leave its engine. Every use counts as a coverage gap.

Guidance: native_name exactly as declared; closest if a sensible conversion exists (hierarchyid -> string).

- `engine`: required
- `native_name`: required
- `closest`: optional

## OpenLineageFacet (`open_lineage_facet`)

One OpenLineage facet kept on an imported lineage edge, verbatim: ``columnLineage``, ``schema``, ``dataQualityMetrics``, ``sql`` ... The facet's JSON is vendor data (never interpreted or migrated, like ``extensions``); ``schema_url`` says which facet version wrote it.

Guidance: copy facets from the run event as they are; do not rebuild them by hand.

- `facet`: required, Facet key, e.g. columnLineage, schema, dataQualityMetrics.
- `facet_on`: optional
- `schema_url`: optional, The facet's _schemaURL.
- `content`: optional, Facet JSON, verbatim.

## PartialMask (`partial_mask`)

Keep the first and/or last characters, mask the rest. Text only.

Guidance: phone numbers and ids: show_last 4 is common.

- `show_first`: optional
- `show_last`: optional
- `mask_char`: optional

## PartitionField (`partition_field`)

One part of a partition key: a column (or expression) plus a transform.

- `source`: optional, Column or expression; None only for ingestion_time.
- `transform`: optional
- `transform_native`: optional
- `parameter`: optional, Bucket count or truncate width.

## PartitionScheme (`partition_scheme`)

How a table is split into separately stored parts so queries can skip the parts they do not need (partition pruning). Example: daily partitions on ``order_date``. ``sub_partitioning`` nests a second scheme inside each partition (composite partitioning).

- `fields`: required
- `sub_partitioning`: optional
- `require_partition_filter`: optional, Queries must filter on the partition key.
- `expiration`: optional, Partitions older than this are dropped.

## PathSource (`path_source`)

The model reads a relation known only by its path (not yet in the catalog).

- `path`: required

## PatternDomain (`pattern_domain`)

Root of values without identity: equal content means equal objects. Used for SQL nodes, data types, durations and anonymous semantic parts.

- `pattern`: required

## PeriodComparison (`period_comparison`)

Compare an input with itself shifted in time: year over year. A positive ``offset`` looks BACK (the prior period); a negative offset looks forward (Cube time_shift ``next``, M3-22).

- `input`: required
- `offset`: required
- `comparison`: optional
- `on_zero`: optional
- `ratio_input`: optional

## PhysicalUnit (`physical_unit`)

A unit of measure for a quantity (kg, m/s, %, ms). Not part of the type: a decimal of kilograms and a decimal of pounds share a type but must not be added. Codes follow UCUM where possible.

Guidance: use the UCUM code (``kg``, ``m``, ``s``, ``%``, ``[lb_av]``) and name the quantity kind (mass, length, duration, ratio).

- `code`: required, UCUM code, e.g. kg, m/s, %, ms.
- `quantity_kind`: optional, mass, length, duration, ratio, count ...
- `label`: optional

## Pipeline (`pipeline`)

A scheduled unit of orchestration (an Airflow DAG, a Dagster job, a dbt Cloud job): what runs, in which order, when, and what it promises.

Guidance: prefer asset selections; add tasks for steps that are not assets (sensors, notifications).

- `version`: optional, Semantic version of this object's definition.
- `stewardship`: optional
- `id`: optional, Stable identifier, unique in the document. Required only on objects that something else references.
- `name`: required, Machine name, unique within its owner's collection.
- `label`: optional, Human display name.
- `description`: optional
- `synonyms`: optional
- `orchestrator`: optional
- `orchestrator_native`: optional
- `triggers`: optional, Empty means manual only.
- `tasks`: optional
- `asset_selection`: optional
- `selector`: optional
- `environments`: optional
- `default_retry`: optional
- `max_active_runs`: optional
- `catchup`: optional, Run missed intervals since start_date (Airflow catchup).
- `start_date`: optional
- `partitioned_by`: optional, Each run processes one period (Dagster partitions, Airflow data intervals).
- `backfill`: optional
- `service_levels`: optional
- `checks`: optional, Checks this pipeline runs, each at its stage.
- `lineage_identity`: optional, OpenLineage job name.
- `observed`: optional

## Presentation (`presentation`)

How a member is shown. Never changes its meaning.

- `format`: optional, Format string or named format: usd, percent_1, 0.00
- `folder`: optional, Group label / folder path, '/' separated.
- `drill_members`: optional, Drill-down members.
- `desired_direction`: optional
- `default_aggregation`: optional, Suggested aggregate for a fact or numeric dimension (OSI, Hex); 'none' = never aggregate (OSI token).
- `default_sort`: optional
- `labels`: optional, Localized labels by language tag.
- `currency`: optional, ISO 4217 code for display (Cube format currency).
- `group_labels`: optional, Non-hierarchical group labels (OSI group_labels, LookML group_label).

## Principal (`principal`)

Someone or something that can own objects or be granted access: a user, a group or team, a role, a service account, or an AI agent. Groups nest through ``member_of``.

Guidance: import from the identity provider; never create users by guessing from names; teams are groups.

- `stewardship`: optional
- `id`: optional, Stable identifier, unique in the document. Required only on objects that something else references.
- `name`: required, Machine name, unique within its owner's collection.
- `label`: optional, Human display name.
- `description`: optional
- `synonyms`: optional
- `principal_type`: required
- `email`: optional
- `member_of`: optional
- `attribute_values`: optional, Static user-attribute values; usually supplied by the identity provider at query time.

## PropertyMatch (`property_match`)

A property that must be equal on the base and the conversion event.

- `base_field`: required
- `conversion_field`: required

## QualityCheck (`quality_check`)

A data-quality test on a relation or column: one typed ``spec`` (what is tested), the ``stage`` where it runs (shift left: as early as possible), a ``severity`` (warn, or error which stops the pipeline step), thresholds (from how many bad rows), the ``criticality`` of the asset it guards and an optional row filter. Results are observations (``knowledge.CheckResult``), not part of the definition.

Guidance: propose not_null and unique from the grain, relationships from keys, accepted values from complete domains, freshness from load cadence, completeness from master lists; place each check at the earliest stage where its columns exist; a person sets severity and criticality for checks that block pipelines.

- `stewardship`: optional
- `id`: optional, Stable identifier, unique in the document. Required only on objects that something else references.
- `name`: required, Machine name, unique within its owner's collection.
- `label`: optional, Human display name.
- `description`: optional
- `synonyms`: optional
- `target`: required
- `spec`: required
- `stage`: required, Earliest stage where the tested columns exist: source_contract, ingestion, staging, transform, mart, serving.
- `severity`: optional
- `criticality`: optional, Criticality of the guarded asset or pipeline; None inherits the target's Stewardship.criticality.
- `warn_when`: optional
- `error_when`: optional
- `where`: optional, Only rows matching this are checked.

## QueryPattern (`query_pattern`)

A reusable way to answer a common kind of question (retention, funnel, year over year).

Guidance: link a verified query where one exists.

- `name`: required
- `when_to_use`: required
- `semantic_query`: optional
- `sql`: optional
- `verified_query`: optional

## QuickReference (`quick_reference`)

The first thing a reader needs: business context, the entity grain and the standard hygiene filter.

Guidance: grain as "one row per ..."; the hygiene filter is what every query in this domain must apply.

- `business_context`: required
- `entity_grain`: required
- `hygiene_filter`: optional
- `hygiene_segment`: optional

## RangeDomain (`range_domain`)

Root of values without identity: equal content means equal objects. Used for SQL nodes, data types, durations and anonymous semantic parts.

- `minimum`: optional
- `maximum`: optional

## RangeType (`range_type`)

A range (or set of ranges, ``multi``) over an orderable element type: Postgres int4range/tstzrange, BigQuery RANGE<DATE>.

Guidance: element is the bound type (date, timestamp, int64 ...).

- `element`: required
- `multi`: optional

## RankingPolicy (`ranking_policy`)

How the ranked_lineage step scores candidate tables: signal weights, how fast usage goes stale, which lifecycle statuses, layers and trust tiers are excluded from answers, and whether grain must fit. Chosen per routing step.

Guidance: keep deprecated and retired excluded (the agent is pointed to the replacement instead), keep raw layers as hints only, and require a grain match; tune weights with an eval set, one change at a time.

- `stewardship`: optional
- `id`: optional, Stable identifier, unique in the document. Required only on objects that something else references.
- `name`: required, Machine name, unique within its owner's collection.
- `label`: optional, Human display name.
- `description`: optional
- `synonyms`: optional
- `weights`: optional
- `recency_half_life`: optional
- `exclude_statuses`: optional
- `hint_only_layers`: optional, Layers (LayerKind or medallion values) never used as answers.
- `hint_only_tiers`: optional, Objects whose Stewardship.trust_tier is one of these are hints, never answers.
- `require_grain_match`: optional
- `unknown_grain_factor`: optional, Score multiplier for tables without a declared grain.
- `min_score`: optional

## RankingSignals (`ranking_signals`)

Why a table is a good pick, as numbers: how many queries in the query corpus reference it, how many downstream models, dashboards and semantic models read it (lineage fan-out), when it was last used and by how many people. An observation, recomputed on a schedule (``compute_ranking_signals``) and kept in an observations file; trust comes from the object's Stewardship, not from here.

Guidance: computed from query logs and lineage; never typed by hand.

- `id`: optional, Stable identifier, unique in the document. Required only on objects that something else references.
- `target`: required
- `computed_at`: required
- `window`: optional, Period of query history counted.
- `query_reference_count`: optional
- `distinct_users`: optional
- `lineage_fan_out`: optional, Distinct direct downstream readers (table level).
- `last_used_at`: optional

## RankingWeights (`ranking_weights`)

Relative weight of each ranking signal; they need not sum to 1.

Guidance: keep references highest (the article's signal); raise trust when many near-duplicate tables exist.

- `references`: optional
- `fan_out`: optional
- `recency`: optional
- `trust`: optional
- `layer`: optional

## Ratio (`ratio`)

numerator / denominator, each aggregated separately at the query grain and then divided (a ratio of sums, never a sum of ratios).

- `numerator`: required
- `denominator`: required
- `on_zero`: optional

## RedactMask (`redact_mask`)

Replace the whole text with a marker such as '***'. Text only.

Guidance: use for free-text fields such as notes.

- `replacement`: optional

## ReferenceDocument (`reference_document`)

A document written for retrieval by an agent (a "skill"): frontmatter that says when to use it and when not, triggers, and typed sections (quick reference, dimensions, key tables, gotchas, common query patterns, rules, navigation, cross references). It is a curated view over the objects it references and adds only domain narrative.

Guidance: an AI drafts and refreshes these from the semantic layer, the transformation graph and distilled query logs (documentation_origin ai_drafted); the domain owner reviews; a co-change rule ties it to the models it describes.

- `stewardship`: optional
- `id`: optional, Stable identifier, unique in the document. Required only on objects that something else references.
- `name`: required, Machine name, unique within its owner's collection.
- `label`: optional, Human display name.
- `description`: optional
- `synonyms`: optional
- `skill_kind`: optional
- `version`: optional
- `use_when`: required, When an agent should open this document; concrete triggers.
- `do_not_use_when`: optional
- `triggers`: optional, Phrases that should retrieve this document.
- `trigger_terms`: optional
- `domain`: optional
- `quick_reference`: optional
- `dimensions`: optional
- `key_tables`: optional
- `gotchas`: optional
- `query_patterns`: optional
- `rules`: optional, Date-window, timezone and data-integrity rules.
- `navigation`: optional
- `cross_references`: optional
- `sections`: optional

## RefreshPolicy (`refresh_policy`)

When a derived, stored result is recomputed.

- `strategy`: required
- `every`: optional
- `cron`: optional
- `max_staleness`: optional
- `check_sql`: optional, Cube refresh_key sql / LookML datagroup sql_trigger.
- `uses`: optional, strategy=shared: the named policy.

## RelationSource (`relation_source`)

The model reads a stored relation.

- `relation`: required

## RelationshipCheck (`relationship_check`)

Every value of ``column`` exists in ``to_column`` of ``to`` (referential integrity).

Guidance: one per declared foreign key or semantic relationship.

- `column`: required
- `to`: required
- `to_column`: required

## Retention (`retention`)

How long data and its history are kept.

- `data_retention`: optional
- `time_travel`: optional
- `fail_safe`: optional
- `min_snapshots`: optional

## RetryPolicy (`retry_policy`)

How a failed task is retried: 3 retries, 5 minutes apart, doubling.

- `retries`: optional
- `delay`: optional
- `backoff`: optional
- `max_delay`: optional

## RoundNumberMask (`round_number_mask`)

Generalise a number: round to a multiple (salary to nearest 1,000).

Guidance: pick a multiple that keeps aggregates useful.

- `multiple`: required

## RoutingStep (`routing_step`)

One link of the routing chain: consult this tier with this method, and when to move on.

Guidance: instructions say what to look for; ``move_on_when`` says what counts as "not found here"; leave ``method`` empty to use the tier's default; give the transformation-graph step a ranking policy.

- `tier`: required
- `method`: optional
- `instruction`: required
- `move_on_when`: optional
- `documents`: optional
- `ranking_policy`: optional, How ranked_lineage scores candidates; None uses the default.

## RowCountCheck (`row_count_check`)

The row count lies within bounds, or within a tolerance of another relation.

Guidance: bounds from history; compare_to for copies and rollups.

- `minimum`: optional
- `maximum`: optional
- `compare_to`: optional
- `tolerance`: optional, Relative difference allowed with compare_to.

## RowFilterRule (`row_filter_rule`)

Show only the rows the predicate allows for this user. The predicate may bind user attributes with ``Parameter(style=session_variable, name=<attribute name>)``; list each bound attribute in ``binds``. Session variables are matched to ``binds`` exactly: by the parameter's own ``binds`` link, else by its name written as the attribute's reference.

Guidance: write the predicate against the governed object's fields, compare to the user attribute, and use IN for multi-valued attributes.

- `predicate`: optional
- `source_text`: optional
- `binds`: optional, User attributes the predicate reads.

## RubricAssertion (`rubric_assertion`)

A criterion judged by a person or a model ("states the 90-day lookback").

Guidance: one checkable sentence per rubric item.

- `criterion`: required
- `judge`: optional

## RunChecks (`run_checks`)

Run the quality checks of these contracts (or a selection).

- `contracts`: optional
- `selector`: optional

## RunCommand (`run_command`)

An opaque step (a script or container). Declared, but its effect on data is unknown to the model: every use is a lineage gap.

- `command`: required
- `image`: optional

## RunIngestion (`run_ingestion`)

Root of values without identity: equal content means equal objects. Used for SQL nodes, data types, durations and anonymous semantic parts.

- `ingestion`: required

## RunSql (`run_sql`)

Root of values without identity: equal content means equal objects. Used for SQL nodes, data types, durations and anonymous semantic parts.

- `sql`: required

## SCDColumns (`scd_columns`)

The columns that implement row versioning (SCD type 2 and its hybrids).

Guidance: dbt snapshots name them dbt_valid_from, dbt_valid_to and dbt_scd_id; use the closed-open convention (valid_to is exclusive).

- `valid_from`: optional
- `valid_to`: optional
- `is_current`: optional
- `version`: optional, Version number per natural key.
- `row_hash`: optional, Hash of tracked attributes used to detect change.
- `is_deleted`: optional, Soft-delete flag when the source row disappeared.
- `open_end`: optional, How the current row's valid_to is written.
- `interval`: optional

## SameAsArgument (`same_as_argument`)

Returns the type of one argument (MIN, MAX, ANY_VALUE, LAG).

- `argument`: optional

## SampleValue (`sample_value`)

Root of values without identity: equal content means equal objects. Used for SQL nodes, data types, durations and anonymous semantic parts.

- `value`: required
- `frequency`: optional

## SatelliteTable (`satellite_table`)

Data Vault satellite: descriptive attributes of a hub or link with full history, one row per change, detected by a hash of the attributes.

- `stewardship`: optional
- `id`: optional, Stable identifier, unique in the document. Required only on objects that something else references.
- `name`: required, Machine name, unique within its owner's collection.
- `label`: optional, Human display name.
- `description`: optional
- `synonyms`: optional
- `relation`: required, The table, view or transformation model that plays this role.
- `parent`: required
- `parent_hash_key`: required
- `load_date`: required
- `hash_diff`: required
- `record_source`: required
- `load_end_date`: optional
- `attributes`: optional

## SavedQuery (`saved_query`)

Root of everything people name, search for and reference.

- `stewardship`: optional
- `id`: optional, Stable identifier, unique in the document. Required only on objects that something else references.
- `name`: required, Machine name, unique within its owner's collection.
- `label`: optional, Human display name.
- `description`: optional
- `synonyms`: optional
- `query`: required
- `exports`: optional
- `refresh`: optional

## Schema (`schema`)

A namespace that groups relations inside a database. Also called a namespace (Iceberg) or dataset (BigQuery). The medallion tier (bronze, silver, gold) is declared on the WarehouseLayer that lists the schema.

- `stewardship`: optional
- `id`: optional, Stable identifier, unique in the document. Required only on objects that something else references.
- `name`: required, Machine name, unique within its owner's collection.
- `label`: optional, Human display name.
- `description`: optional
- `synonyms`: optional
- `layer`: optional, Layer of a schema that no WarehouseLayer lists. When a WarehouseLayer lists this schema, the layer is declared THERE and this must be empty or equal (ENG12).
- `layer_native`: optional
- `relations`: optional

## SchemaChangeRule (`schema_change_rule`)

Root of values without identity: equal content means equal objects. Used for SQL nodes, data types, durations and anonymous semantic parts.

- `change`: required
- `action`: required

## SchemaEvolutionPolicy (`schema_evolution_policy`)

How an asset's schema may change over time and what happens when the source changes. Example: forward-compatible, new columns added automatically, drops blocked, renames only in a new version.

Guidance: consumer-facing marts are usually forward compatible; landing tables usually evolve or rescue.

- `compatibility`: optional
- `new_columns`: optional
- `rescue_column`: optional
- `rules`: optional

## SearchDomain (`search_domain`)

Values are found through a search service (Snowflake Cortex Search).

- `service`: required

## Seed (`seed`)

A small static file kept in the project repository and loaded as a table (country codes, a mapping of product categories).

- `version`: optional, Semantic version of this object's definition.
- `stewardship`: optional
- `id`: optional, Stable identifier, unique in the document. Required only on objects that something else references.
- `name`: required, Machine name, unique within its owner's collection.
- `label`: optional, Human display name.
- `description`: optional
- `synonyms`: optional
- `produces`: optional, The table or view this asset builds or declares (the identity agents query).
- `layer`: optional
- `layer_native`: optional
- `contract`: optional
- `service_levels`: optional
- `checks`: optional, Quality checks guarding this asset, with their stage.
- `lineage_identity`: optional, OpenLineage dataset name.
- `duplicate_of`: optional, A known near-duplicate of this canonical object; must be deprecated.
- `observed`: optional
- `path`: required
- `file_format`: optional

## Segment (`segment`)

A named, reusable row filter.

- `stewardship`: optional
- `id`: optional, Stable identifier, unique in the document. Required only on objects that something else references.
- `name`: required, Machine name, unique within its owner's collection.
- `label`: optional, Human display name.
- `description`: optional
- `synonyms`: optional
- `predicate`: required
- `source_text`: optional
- `visibility`: optional

## SemanticModel (`semantic_model`)

Business view of one dataset.

- `version`: optional, Semantic version of this object's definition.
- `stewardship`: optional
- `id`: optional, Stable identifier, unique in the document. Required only on objects that something else references.
- `name`: required, Machine name, unique within its owner's collection.
- `label`: optional, Human display name.
- `description`: optional
- `synonyms`: optional
- `source`: required
- `primary_entity`: optional
- `fields`: optional, Entities, dimensions, time dimensions and facts.
- `measures`: optional
- `segments`: optional
- `hierarchies`: optional
- `filters`: optional, Always applied to this model's rows.
- `default_time_dimension`: optional
- `title_field`: optional, Field that names one row (Palantir title).
- `implements`: optional
- `access_policies`: optional
- `visibility`: optional

## SemanticParameter (`semantic_parameter`)

A value supplied at query time (LookML parameter, Cube filter param).

- `id`: optional, Stable identifier, unique in the document. Required only on objects that something else references.
- `name`: required, Machine name, unique within its owner's collection.
- `label`: optional, Human display name.
- `description`: optional
- `synonyms`: optional
- `data_type`: required
- `default`: optional
- `allowed_values`: optional
- `multiple`: optional

## SemanticProject (`semantic_project`)

Root container: a dbt project, a LookML model, a Cube deployment, a Snowflake semantic view, an OSI document, a Hex workspace's models.

- `version`: optional, Semantic version of this object's definition.
- `stewardship`: optional
- `id`: optional, Stable identifier, unique in the document. Required only on objects that something else references.
- `name`: required, Machine name, unique within its owner's collection.
- `label`: optional, Human display name.
- `description`: optional
- `synonyms`: optional
- `models`: optional
- `relationships`: optional
- `measures`: optional, Project-scoped measures that span models.
- `views`: optional
- `join_paths`: optional
- `parameters`: optional
- `calendars`: optional
- `default_calendar`: optional
- `pre_aggregations`: optional, The semantic engine's own rollups: DerivedArtifacts of kind pre_aggregation (decision 2).
- `refresh_policies`: optional, Named refresh policies (LookML datagroups).
- `saved_queries`: optional
- `aggregate_functions`: optional, User-defined or vendor aggregates (extension point).
- `scalar_functions`: optional
- `window_functions`: optional
- `table_functions`: optional
- `shared_properties`: optional
- `interfaces`: optional
- `action_types`: optional

## SemanticQuery (`semantic_query`)

A request in business terms: measures by dimensions, filtered. ``timezone`` is the reporting zone: query > view > calendar > UTC.

- `measures`: optional, Empty for a dimension-values query.
- `group_by`: optional, Members, with grain for time; or metric_time.
- `filters`: optional
- `order_by`: optional
- `limit`: optional
- `view`: optional
- `timezone`: optional
- `bridge_mode`: optional, Across a weighted M:N bridge: allocate by the weight (totals add up), count each member's full value once (distinct), or sum naively (double counts by design). M3-18.

## SemanticRelationship (`semantic_relationship`)

A declared join between two SemanticModels, defined once and used by many queries (Hex relation, Cube join, LookML join, Snowflake relationship, OSI relationship, Palantir link type).

- `stewardship`: optional
- `id`: optional, Stable identifier, unique in the document. Required only on objects that something else references.
- `name`: required, Machine name, unique within its owner's collection.
- `label`: optional, Human display name.
- `description`: optional
- `synonyms`: optional
- `from_model`: required
- `to_model`: required
- `cardinality`: required
- `keys`: optional
- `condition`: optional, Full join predicate when keys are not enough.
- `join_type`: optional
- `role`: optional
- `from_name`: optional
- `to_name`: optional
- `is_default`: optional
- `bridge`: optional
- `source_text`: optional
- `visibility`: optional

## SemanticSortKey (`semantic_sort_key`)

Root of values without identity: equal content means equal objects. Used for SQL nodes, data types, durations and anonymous semantic parts.

- `target`: required
- `direction`: optional

## SemanticView (`semantic_view`)

Facade: a curated set of members from one or more models for one audience or use case. ``timezone`` is the reporting zone for time grouping; it overrides the calendar's and is overridden by the query's.

- `version`: optional, Semantic version of this object's definition.
- `stewardship`: optional
- `id`: optional, Stable identifier, unique in the document. Required only on objects that something else references.
- `name`: required, Machine name, unique within its owner's collection.
- `label`: optional, Human display name.
- `description`: optional
- `synonyms`: optional
- `base_model`: optional, Hex view base, LookML explore base. None for Snowflake and OSI.
- `members`: optional
- `include_all_from`: optional
- `exclude`: optional
- `groups`: optional
- `filters`: optional
- `segments`: optional
- `join_paths`: optional
- `access_policies`: optional
- `timezone`: optional
- `visibility`: optional

## ServiceLevel (`service_level`)

One measurable promise to consumers, e.g. "daily marts ready by 06:00 Asia/Jakarta" (timeliness) or "99.5% of days on time" (availability).

Guidance: one objective per ServiceLevel; give the window over which a percentage is measured.

- `objective`: required
- `threshold`: optional
- `available_by`: optional
- `timezone`: optional, IANA zone for available_by.
- `percentage`: optional
- `window`: optional, Measurement window, e.g. 30 days.
- `description`: optional

## SharedProperty (`shared_property`)

A property type defined once and reused by fields in many models (Flyweight).

- `id`: optional, Stable identifier, unique in the document. Required only on objects that something else references.
- `name`: required, Machine name, unique within its owner's collection.
- `label`: optional, Human display name.
- `description`: optional
- `synonyms`: optional
- `data_type`: optional

## SharedRefreshPolicy (`shared_refresh_policy`)

A named refresh policy several stored results share, so they refresh together (LookML datagroup, a dbt Cloud job cadence). Referenced through ``RefreshPolicy(strategy=shared, uses=...)``.

- `id`: optional, Stable identifier, unique in the document. Required only on objects that something else references.
- `name`: required, Machine name, unique within its owner's collection.
- `label`: optional, Human display name.
- `description`: optional
- `synonyms`: optional
- `policy`: required

## SignalThreshold (`signal_threshold`)

When a signal turns warn or alert.

Guidance: start from the current level; alert is worse than warn.

- `warn_at`: required
- `alert_at`: required

## SimpleType (`simple_type`)

A type fully identified by its name: boolean, date, uuid, json, xml, variant, network addresses, null, unknown. Grouped in one class because they have no parameters; their families differ and come from the catalog.

Guidance: write the canonical name, e.g. ``{kind: simple_type, name: uuid}`` or the shorthand text ``uuid``.

- `name`: required

## Snapshot (`snapshot`)

An immutable saved copy of a versioned object's definition, stored as canonical JSON text (a dict would be mutable inside a frozen model).

Guidance: made by tooling with ``Snapshot.of``; never edited.

- `id`: optional, Stable identifier, unique in the document. Required only on objects that something else references.
- `target`: required
- `version`: required
- `taken_at`: required
- `content`: required, The object serialized as JSON at that version.

## SnapshotMetaColumns (`snapshot_meta_columns`)

Column names a snapshot adds (dbt defaults).

- `valid_from`: optional
- `valid_to`: optional
- `scd_id`: optional
- `updated_at`: optional
- `is_deleted`: optional

## SnapshotModel (`snapshot_model`)

Captures how rows of a mutable source change over time by adding a new version row on each change (SCD type 2), e.g. product prices and categories. A dbt snapshot.

Guidance: prefer the timestamp strategy when the source has a reliable updated_at; otherwise check named columns.

- `version`: optional, Semantic version of this object's definition.
- `stewardship`: optional
- `id`: optional, Stable identifier, unique in the document. Required only on objects that something else references.
- `name`: required, Machine name, unique within its owner's collection.
- `label`: optional, Human display name.
- `description`: optional
- `synonyms`: optional
- `produces`: optional, The table or view this asset builds or declares (the identity agents query).
- `layer`: optional
- `layer_native`: optional
- `contract`: optional
- `service_levels`: optional
- `checks`: optional, Quality checks guarding this asset, with their stage.
- `lineage_identity`: optional, OpenLineage dataset name.
- `duplicate_of`: optional, A known near-duplicate of this canonical object; must be deprecated.
- `observed`: optional
- `source`: required
- `unique_key`: required
- `strategy`: optional
- `updated_at`: optional
- `check_columns`: optional
- `check_all_columns`: optional
- `hard_deletes`: optional
- `meta_columns`: optional
- `valid_to_current`: optional, Value for current rows' valid_to; None = NULL.

## Source (`source`)

A group of source tables from one system in one landing schema (a dbt ``sources:`` entry).

- `stewardship`: optional
- `id`: optional, Stable identifier, unique in the document. Required only on objects that something else references.
- `name`: required, Machine name, unique within its owner's collection.
- `label`: optional, Human display name.
- `description`: optional
- `synonyms`: optional
- `system`: optional
- `schema_`: optional
- `loader`: optional, Tool that loads it: fivetran, airbyte ...
- `tables`: optional

## SourceConsistency (`source_consistency`)

How a derived artifact proves it still agrees with its canonical source: it may trail the source by at most ``max_lag_behind_source`` (RELATIVE to the source; the absolute freshness promise is the source's FreshnessExpectation, a different fact), and its measure totals, grouped by ``reconcile_by``, must equal the canonical totals within ``tolerance``. Example: the monthly rollup is at most 6 hours behind fact_order_line and its monthly net sales match the canonical measure to 0.01 %.

Guidance: set the lag from the refresh cadence plus a margin; reconcile by the coarsest time grain; attach the governed checks that implement the comparison (row_count compare_to, custom SQL).

- `max_lag_behind_source`: optional, Newest data may trail the source by at most this.
- `reconcile_by`: optional, Group-by for the totals comparison.
- `tolerance`: optional, Relative difference allowed in reconciled totals.
- `checks`: optional, Governed checks that run the comparison.

## SourceRoutingPolicy (`source_routing_policy`)

The order in which an agent consults sources, most trusted first: semantic layer, curated references, transformation graph, query corpus, business context. Each step either answers or passes the question on to the next step.

Guidance: keep the order; add instructions per step rather than reordering; the answer's provenance records which step answered.

- `stewardship`: optional
- `id`: optional, Stable identifier, unique in the document. Required only on objects that something else references.
- `name`: required, Machine name, unique within its owner's collection.
- `label`: optional, Human display name.
- `description`: optional
- `synonyms`: optional
- `steps`: required

## SourceSystem (`source_system`)

An operational system outside the data platform that data comes from: an ERP database, a warehouse-management system, a CRM, a payment API, a Kafka topic.

Guidance: one per system; reference its TYPES EngineProfile when it is a database, and list the objects (tables, endpoints, topics) the platform reads.

- `stewardship`: optional
- `id`: optional, Stable identifier, unique in the document. Required only on objects that something else references.
- `name`: required, Machine name, unique within its owner's collection.
- `label`: optional, Human display name.
- `description`: optional
- `synonyms`: optional
- `system_kind`: required
- `system_kind_native`: optional
- `technology`: optional, postgres, sap_s4, salesforce, kafka ...
- `engine_profile`: optional
- `data_source`: optional, Its physical catalog, when described.
- `objects`: optional, Tables, endpoints or topics offered.

## SourceTable (`source_table`)

A raw landing table declared as an input of the project (a dbt source table): data loaded by an ingestion, read by staging models.

Guidance: set loaded_at_field and stewardship.freshness; staging models are the only models that should read it.

- `version`: optional, Semantic version of this object's definition.
- `stewardship`: optional
- `id`: optional, Stable identifier, unique in the document. Required only on objects that something else references.
- `name`: required, Machine name, unique within its owner's collection.
- `label`: optional, Human display name.
- `description`: optional
- `synonyms`: optional
- `produces`: optional, The table or view this asset builds or declares (the identity agents query).
- `layer`: optional
- `layer_native`: optional
- `contract`: optional
- `service_levels`: optional
- `checks`: optional, Quality checks guarding this asset, with their stage.
- `lineage_identity`: optional, OpenLineage dataset name.
- `duplicate_of`: optional, A known near-duplicate of this canonical object; must be deprecated.
- `observed`: optional
- `identifier`: optional, Physical table name when it differs from name.
- `loaded_at_field`: optional

## SourceTierAssertion (`source_tier_assertion`)

The answer came from this tier or a more trusted one.

Guidance: semantic_layer for every question a governed measure can answer.

- `at_most`: optional

## SpatialType (`spatial_type`)

Geometry (planar) or geography (spheroid), optionally restricted to a shape and a spatial reference system (SRID).

Guidance: GEOGRAPHY in BigQuery/Snowflake -> geography, SRID 4326.

- `model`: optional
- `shape`: optional
- `srid`: optional

## SqlSource (`sql_source`)

The model reads the rows of a SQL query (Cube sql, LookML derived table).

- `query`: optional
- `sql`: required

## Stewardship (`stewardship`)

Metadata as a product: who is accountable for an object, where it is in its lifecycle, how far it can be trusted, who wrote and approved it, how sensitive it is, and what people and AI need to know to use it.

Guidance: an AI may propose owner, steward, classification and documentation from the warehouse (object owners in information_schema, commit authors, query logs), but owner, certification and approvals are set by people.

- `owner`: optional, Accountable person; required for certified and canonical.
- `owning_team`: optional, Team (a group Principal) that owns it.
- `steward`: optional, Person who maintains its metadata day to day.
- `lifecycle`: optional
- `trust_tier`: optional, Which source tier this object belongs to: semantic_layer for governed measures/dimensions, transformation_graph for warehouse models, curated_reference for reviewed docs; query_corpus or business_context marks a table that may be shown as a hint but never used as an answer.
- `freshness`: optional, The freshness promise for this object (its one home); checks enforce it, readers call freshness_of().
- `criticality`: optional, How much harm bad or late data here does (critical, high, medium, low); a person confirms.
- `authorship`: optional
- `classification`: optional
- `documentation`: optional

## StewardshipAnnotation (`stewardship_annotation`)

Stewardship for an object whose definition lives elsewhere (imported from dbt, LookML or Cube and regenerated on each import), keyed by reference. The composed ``stewardship`` part is canonical; an annotation is read in its place when the object has none (``StewardshipBook``) and must not contradict it (``apply_annotation``, rule TRU02).

Guidance: use only when you cannot write into the object's own definition file.

- `target`: required
- `stewardship`: required

## StorageLayout (`storage_layout`)

How and where a relation's rows are physically stored. Changes cost and speed, never results. Example: an Iceberg table of Parquet files in S3, partitioned by day of ``order_date`` and clustered by ``customer_id``.

Guidance: leave a field empty when the engine default applies; the engine's default storage model comes from its EngineProfile.

- `storage_model`: optional
- `location`: optional, URI of the data files (lakehouse and external tables).
- `storage_location`: optional
- `file_format`: optional
- `table_format`: optional
- `table_format_native`: optional
- `table_format_version`: optional
- `compression`: optional
- `partitioning`: optional
- `clustering`: optional
- `distribution`: optional
- `retention`: optional
- `properties`: optional

## StorageLocation (`storage_location`)

A named place where files live: an S3 prefix, a Snowflake stage, a Databricks volume. File drops land here and external tables read from it.

Guidance: never put credentials here; name the integration that holds them in ``extensions``.

- `stewardship`: optional
- `id`: optional, Stable identifier, unique in the document. Required only on objects that something else references.
- `name`: required, Machine name, unique within its owner's collection.
- `label`: optional, Human display name.
- `description`: optional
- `synonyms`: optional
- `uri`: required
- `provider`: required
- `provider_native`: optional
- `default_file_format`: optional

## StorageProperty (`storage_property`)

An engine option kept as text (tuple, not dict: frozen and ordered).

- `key`: required
- `value`: required

## StreamIngestion (`stream_ingestion`)

Continuous ingestion from an event-streaming platform topic. The event time, watermark and allowed lateness are the stream's freshness and completeness semantics: a window is complete once the watermark passes it.

- `platform`: required
- `platform_native`: optional
- `topic`: required
- `event_time_field`: optional, Field holding when the event happened.
- `watermark_delay`: optional, How far the watermark trails the newest event time.
- `allowed_lateness`: optional, Events later than this behind the watermark are dropped or quarantined.
- `dead_letter`: optional, Topic or table receiving records that fail to parse or validate.
- `delivery`: optional
- `message_format`: optional
- `schema_registry`: optional, Name of the schema registry subject or service.
- `starting_position`: optional
- `micro_batch`: optional, Trigger interval for micro-batch engines.

## StreamingTableMaterialization (`streaming_table_materialization`)

Built as a table the engine keeps up to date continuously from a stream (Databricks streaming table, Flink or Spark Structured Streaming sink, Materialize). The minimal v4 shape (decision 9): the event-time column, the watermark that says when a window is complete, and how late an event may still arrive. Runtime details (checkpoints, triggers) stay in extensions.

Guidance: name the event-time column; set watermark_delay to the usual delay between an event and its arrival.

- `event_time`: required, Column holding when each event happened.
- `watermark_delay`: required, The watermark trails the newest event time by this much.
- `allowed_lateness`: optional, Late events within this are still applied.
- `output_mode`: optional

## StringType (`string_type`)

Character text. Fixed (CHAR, blank-padded) or varying, bounded or unbounded (``length=None``: TEXT, STRING, VARCHAR(MAX)). ``charset=None`` means Unicode, the canonical default. The collation is part of the type.

Guidance: CHAR(n) -> fixed with length; VARCHAR(n) -> length; TEXT/STRING -> no length. Set length_unit to bytes when the engine counts bytes (Redshift, MySQL row limits, Oracle VARCHAR2 BYTE).

- `length`: optional
- `fixed`: optional
- `length_unit`: optional
- `charset`: optional, None = Unicode. e.g. latin1, ascii, cp1252.
- `collation`: optional
- `untyped_literal`: optional, A quoted literal on an engine that types it from context (Postgres 'unknown'): it joins with a date, number ... as that type. Never set on a column.

## StructField (`struct_field`)

One named field of a struct, with its own nullability and comment.

- `name`: required
- `data_type`: required
- `nullable`: optional
- `description`: optional

## StructType (`struct_type`)

A record of named, ordered fields (STRUCT, ROW, Tuple, OBJECT(...)).

Guidance: keep field order as declared; names are unique.

- `fields`: required

## Table (`table`)

A stored table whose rows are written by inserts or loads.

- `version`: optional, Semantic version of this object's definition.
- `stewardship`: optional
- `id`: optional, Stable identifier, unique in the document. Required only on objects that something else references.
- `name`: required, Machine name, unique within its owner's collection.
- `label`: optional, Human display name.
- `description`: optional
- `synonyms`: optional
- `columns`: optional, 0..n: some sources declare no columns (OSI).
- `keys`: optional
- `checks`: optional
- `indexes`: optional
- `storage`: optional
- `row_count_estimate`: optional
- `size_bytes_estimate`: optional
- `temporary`: optional
- `transient`: optional
- `system_versioned`: optional, Supports FOR SYSTEM_TIME / time travel.
- `history_table`: optional, Name of the system-versioning history table.
- `cloned_from`: optional
- `clone_kind`: optional

## TableGrain (`table_grain`)

The grain of a table: what exactly one row represents. Declared before anything else in Kimball design ("one row per order line"), and checkable: the listed columns (or semantic entities) must identify a row uniquely.

Guidance: write the plain-words statement first, then list the smallest set of columns that makes a row unique; for snapshots include the snapshot date and set ``time_grain``.

- `statement`: required, Plain words: 'one row per order line'.
- `columns`: optional, Columns of the bound relation that together identify a row.
- `entities`: optional, Semantic entities that identify a row, when known.
- `time_grain`: optional, Period one row covers (snapshots): day, month, fiscal_week ...

## TableMaterialization (`table_materialization`)

Rebuilt as a full table on every run.


## Task (`pipeline_task`)

One step of a pipeline: a command plus the steps it waits for, its retry rule and when it may run (trigger rule).

- `name`: required
- `action`: required
- `upstream`: optional, Names of tasks in the same pipeline that run first.
- `retry`: optional
- `timeout`: optional
- `trigger_rule`: optional

## TermBinding (`term_binding`)

Links a glossary term to a semantic object it means: a measure, dimension, entity, segment or model (role ``GlossaryTarget``).

Guidance: bind exact only when the object computes the term with all its exclusions; otherwise close or broader with a note saying what differs.

- `target`: required
- `match`: optional
- `note`: optional

## TimeDimension (`time_dimension`)

A date or timestamp attribute that can be truncated to grains.

- `stewardship`: optional
- `id`: optional, Stable identifier, unique in the document. Required only on objects that something else references.
- `name`: required, Machine name, unique within its owner's collection.
- `label`: optional, Human display name.
- `description`: optional
- `synonyms`: optional
- `expression`: optional
- `source_text`: optional
- `data_type`: optional
- `presentation`: optional
- `visibility`: optional
- `value_domain`: optional
- `samples`: optional
- `shared_property`: optional
- `min_grain`: optional, Finest grain the data supports.
- `default_grain`: optional, Suggested grain (OSI default_time_granularity); 'auto' lets the tool choose.
- `allowed_grains`: optional, Empty means every grain at or above min_grain.
- `timezone`: optional, IANA zone of stored values; None means naive.
- `calendar`: optional
- `validity_role`: optional, SCD type 2 validity columns.

## TimeType (`time_type`)

A time of day with ``precision`` fractional-second digits (0-12). With a time zone it carries an offset (Postgres timetz), which is rarely useful.

Guidance: precision from TIME(p); None means engine default.

- `precision`: optional
- `with_time_zone`: optional

## TimestampType (`timestamp_type`)

A date plus time of day. ``time_zone`` says what the value means (see TimeZoneSemantics); it is a parameter, not a subclass, because all three are timestamps that convert into each other, but only with a time zone supplied by context (so the conversions are 'contextual', not safe).

Guidance: decide time_zone from the engine type's meaning, not its name: Postgres timestamptz -> instant; Snowflake TIMESTAMP_TZ -> offset; BigQuery DATETIME -> wall_clock; BigQuery TIMESTAMP -> instant.

- `precision`: optional
- `time_zone`: optional

## TokenizeMask (`tokenize_mask`)

Replace with a reversible token from a vault.

Guidance: only where a token service exists; name it.

- `service`: required

## TopN (`top_n`)

Keep the top ``n`` members of ``by`` ranked by the input and fold the rest into one ``other_label`` bucket, so totals still add up (a "top 10 products plus Other" chart). Evaluated on the canonical rows at the query grain, never re-aggregated from a rollup. (Sessionization is not a calculation: it is an engineering model with a declared grain, one row per session; see DECISIONS D-SEM-SESSION.)

- `input`: required
- `by`: required
- `n`: required
- `direction`: optional
- `other_label`: optional, Bucket for the rest; None drops them.

## TransformationModel (`transformation_model`)

A transformation that builds one dataset from others (a dbt model, SQLMesh model, Dataform table): its code, its upstream datasets and how the result is materialized. Example: fct_order_line, incremental merge on order_line_id, built from stg_erp__order_lines and dim_product.

Guidance: name by layer (stg_, int_, fct_, dim_); list every upstream in depends_on; choose the simplest materialization that meets the freshness and cost needs (view, then table, then incremental).

- `version`: optional, Semantic version of this object's definition.
- `stewardship`: optional
- `id`: optional, Stable identifier, unique in the document. Required only on objects that something else references.
- `name`: required, Machine name, unique within its owner's collection.
- `label`: optional, Human display name.
- `description`: optional
- `synonyms`: optional
- `produces`: optional, The table or view this asset builds or declares (the identity agents query).
- `layer`: optional
- `layer_native`: optional
- `contract`: optional
- `service_levels`: optional
- `checks`: optional, Quality checks guarding this asset, with their stage.
- `lineage_identity`: optional, OpenLineage dataset name.
- `duplicate_of`: optional, A known near-duplicate of this canonical object; must be deprecated.
- `observed`: optional
- `language`: optional
- `sql`: optional
- `query`: optional
- `depends_on`: optional
- `materialization`: optional
- `operations`: optional
- `access`: optional
- `group`: optional
- `full_refresh_allowed`: optional
- `backfill`: optional
- `tags`: optional, dbt tags, so selectors such as tag:nightly can be checked.
- `versions`: optional, dbt model versions.
- `latest_version`: optional
- `deprecation_date`: optional
- `unit_tests`: optional

## TransformationUnitTest (`transformation_unit_test`)

A dbt unit test: given fixture rows for some inputs, the model must return exactly the expected rows. It tests the model's LOGIC on made-up data before it is built (shift left), unlike a QualityCheck, which tests the real data after it lands.

- `name`: required
- `given`: required
- `expect`: optional, Expected output rows.
- `expect_fixture`: optional
- `description`: optional

## TriggerPipeline (`trigger_pipeline`)

Root of values without identity: equal content means equal objects. Used for SQL nodes, data types, durations and anonymous semantic parts.

- `pipeline`: required
- `wait`: optional

## TruncateTimeMask (`truncate_time_mask`)

Generalise a date or timestamp to a coarser grain (birth date to year).

Guidance: choose the finest grain that is no longer identifying.

- `to_grain`: required

## UniqueCheck (`unique_check`)

The column combination is unique (the grain).

Guidance: the columns are the stated grain.

- `columns`: required

## UnitTestInput (`unit_test_input`)

Fixture rows standing in for one input of a model under test.

- `input`: required, The upstream the fixture replaces (a model or source table).
- `rows`: optional, Fixture rows, column -> value.
- `format`: optional
- `fixture`: optional, Inline CSV/SQL text or a fixture file name instead of rows.

## UsageStat (`usage_stat`)

How much an object was used in a period (an observation).

Guidance: computed from query logs; never typed by hand.

- `id`: optional, Stable identifier, unique in the document. Required only on objects that something else references.
- `target`: required
- `period_start`: required
- `period_end`: required
- `query_count`: optional
- `distinct_users`: optional

## UserAttribute (`user_attribute`)

A per-user value used by access rules: region, cost_center, allowed_distributor_ids. Bound into a predicate with ``Parameter(style=session_variable, name=<this name>, binds=<this>)``.

Guidance: one attribute per question an access rule asks about the user; mark ``multiple`` when a user can hold several values.

- `id`: optional, Stable identifier, unique in the document. Required only on objects that something else references.
- `name`: required, Machine name, unique within its owner's collection.
- `label`: optional, Human display name.
- `description`: optional
- `synonyms`: optional
- `data_type`: optional
- `multiple`: optional, A user may hold several values (use IN, not =).
- `source`: optional
- `default`: optional, Value when the user has none; None denies.

## UsesObjectAssertion (`uses_object_assertion`)

The answer used (or must not use) an object, e.g. the canonical measure, never the deprecated table.

Guidance: add a must_use=False assertion for each deprecated near-duplicate of the right object.

- `target`: required
- `must_use`: optional

## ValidRange (`valid_range`)

The plausible range of a value or of the data's coverage (fill rate 0 to 1; orders exist from 2019-01-01). An expectation for readers; enforce it with a QualityCheck of kind accepted_range_check.

Guidance: profile min and max, round to meaningful bounds, and say in ``note`` why values outside are wrong.

- `field`: optional, Field it applies to; None means the object itself.
- `minimum`: optional
- `maximum`: optional
- `unit`: optional
- `note`: optional

## VectorType (`vector_type`)

A fixed-dimension numeric vector for embeddings (Snowflake VECTOR, pgvector, Oracle VECTOR, SQL Server vector). Kept apart from ArrayType because engines store, index and compare it differently (distance functions).

Guidance: element float32 unless stated; dimension is required.

- `element`: optional
- `dimension`: required

## Verification (`verification`)

Who checked an answer, when and how.

Guidance: only a person verifies; an AI may propose.

- `verified_by`: required
- `verified_at`: required
- `method`: optional
- `note`: optional

## VerifiedAnswer (`verified_answer`)

The checked answer: a headline value and/or a summary, as of a date.

Guidance: record the number exactly as verified, with unit and the max date of the data it came from.

- `summary`: optional
- `value`: optional
- `unit`: optional
- `as_of`: optional, Date the answer was true for (the pin).
- `data_max_date`: optional

## VerifiedQuery (`verified_query`)

A business question with its checked semantic query and/or SQL, the answer, the semantic objects it uses and who verified it. Grounds agents (few-shot examples, Snowflake verified queries) and seeds eval cases. Replaces ``semantic.VerifiedExample``.

Guidance: an AI may draft the question, paraphrases and query from dashboards and query logs; a person runs it, checks the answer and records the verification.

- `stewardship`: optional
- `id`: optional, Stable identifier, unique in the document. Required only on objects that something else references.
- `name`: required, Machine name, unique within its owner's collection.
- `label`: optional, Human display name.
- `description`: optional
- `synonyms`: optional
- `question`: required
- `paraphrases`: optional
- `semantic_query`: optional
- `sql`: optional, One per dialect.
- `answer`: optional
- `uses`: optional
- `domain`: optional
- `verification`: optional
- `onboarding`: optional, Show to new users as a starter question.

## View (`view`)

A stored query that runs each time it is read. ``secure`` hides the definition and blocks optimizations that could leak rows.

- `version`: optional, Semantic version of this object's definition.
- `stewardship`: optional
- `id`: optional, Stable identifier, unique in the document. Required only on objects that something else references.
- `name`: required, Machine name, unique within its owner's collection.
- `label`: optional, Human display name.
- `description`: optional
- `synonyms`: optional
- `columns`: optional, 0..n: some sources declare no columns (OSI).
- `keys`: optional
- `checks`: optional
- `indexes`: optional
- `storage`: optional
- `row_count_estimate`: optional
- `size_bytes_estimate`: optional
- `definition_sql`: optional
- `query`: optional
- `secure`: optional

## ViewFilter (`view_filter`)

A filter a view applies. ``member`` names the member a required or default filter is on, so a tool can prompt for it (LookML always_filter, M2-23). References in a view resolve in the view, then its base model, then the project (M3-17).

- `filter`: required
- `mode`: required
- `member`: optional, The member the user supplies a value for.
- `unless`: optional, Not applied when these members are used.

## ViewMaterialization (`view_materialization`)

Built as a view: always current, recomputed on every read.


## WaitFor (`wait_for`)

A sensor: wait until a condition holds, then let downstream tasks run.

- `until`: required
- `assets`: optional
- `location`: optional
- `at`: optional
- `external`: optional, Other DAG/task id for external_task.
- `poke_interval`: optional
- `timeout`: optional

## Warehouse (`data_warehouse`)

The analytical data platform as designed: its layers, conformed dimensions, marts, bus matrix and (optionally) raw vault.

Guidance: declare layers and conformed dimensions first; marts reference conformed dimensions instead of copying them.

- `version`: optional, Semantic version of this object's definition.
- `stewardship`: optional
- `id`: optional, Stable identifier, unique in the document. Required only on objects that something else references.
- `name`: required, Machine name, unique within its owner's collection.
- `label`: optional, Human display name.
- `description`: optional
- `synonyms`: optional
- `modelling_approach`: optional
- `modelling_approach_native`: optional
- `storage_architecture`: optional
- `data_source`: optional
- `layers`: optional
- `conformed_dimensions`: optional
- `marts`: optional
- `vault`: optional
- `bus_matrix`: optional

## WarehouseLayer (`warehouse_layer`)

A layer of the warehouse (staging, intermediate, marts; or bronze, silver, gold) with the schemas in it and the layers it may read from. The read rule is what CI checks to stop marts bypassing staging.

Guidance: staging reads sources only; intermediate reads staging; marts read staging and intermediate.

- `id`: optional, Stable identifier, unique in the document. Required only on objects that something else references.
- `name`: required, Machine name, unique within its owner's collection.
- `label`: optional, Human display name.
- `description`: optional
- `synonyms`: optional
- `layer`: required
- `layer_native`: optional
- `medallion`: optional
- `schemas`: optional
- `may_read_from`: optional, Names of layers this layer may depend on.
- `reads_sources`: optional, May read declared sources (raw landing tables) directly.

## WindowCalculation (`window_calculation`)

A window over aggregated results: rank, moving average, share of total, running sum across a non-time dimension. ``function`` links a WindowFunction or an AggregateFunction (the WindowCapable role).

- `input`: required
- `function`: required
- `partition_by`: optional
- `partition_mode`: optional, all_except_listed: partition by every query dimension except these (Tableau addressing).
- `order_by`: optional
- `frame`: optional
