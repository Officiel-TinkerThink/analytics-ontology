# Round-2 findings in FIXER's files — status

Status: fixed / partly / deferred / other-owner. Evidence names the test or module. Tests:
tests/test_model.py (30), tests/test_sql.py (29), tests/test_parser.py (18) — 77 passing.

## critic_design (D2)
| id | status | how / why |
|---|---|---|
| D2-01 | fixed | `link()` with no default is required (core); test_required_link_has_no_default |
| D2-02 | fixed | `Catalog.check_references` walks every Ref incl. unnamed parts, role checked by `plays()`; test_deep_reference_check_* (catches the critic's `retail_wek` typo) |
| D2-03 | fixed | effective-value dump + MODEL_VERSION stamp; default change = MAJOR (versioning docstring, CHANGE_RULES); test_round_trip_and_effective_values, test_change_rules |
| D2-04 | fixed | migrations never enter `extensions`; missing version rejected unless `assumed_version`; test_migration_never_enters_extension_bags, test_missing_version_is_rejected_unless_assumed |
| D2-05 | fixed | two-tier facade, frozen kw-only DTOs, API 2.0.0; test_stable_dtos_are_frozen_keyword_only |
| D2-06 | partly | link targets narrowed in sql/semantic (roles); CTE stays a local RowSource (not referenceable from outside its statement). Role registry for other owners' classes still interim (core.ROLES) |
| D2-07 | fixed | WindowFunctionCall exists only inside WindowCall; WindowCall refuses scalar calls; test_window_call_wraps_only_* |
| D2-08 | fixed | ValueObject root, FrozenDict, frozen everywhere; test_models_are_frozen_and_hold_no_mutable_dicts |
| D2-09 | fixed | type codes with conditional fields split into classes (ValueDomain -> EnumDomain/RangeDomain/RelationDomain; SourceBinding -> Relation/Path/SqlSource); migration provided |
| D2-10 | fixed | typed MeasureInput slots per Calculation (J3) |
| D2-11 | fixed | components rule for cumulative/period/LOD over a ratio (J3); rollup_plan uses components (test_ratio_rollup_plan_uses_components) |
| D2-12 | fixed | AggregateFunction: order_forms, decomposition, sketch, duplicate_insensitive, additivity_when_distinct (functions.py) |
| D2-13 | fixed | exact resolution, per-collection namespaces (J4); test_separate_namespaces_and_exact_paths |
| D2-14 | partly | schema regenerated; MemberPath shorthand in schema; roles/link targets still only in code (JSON Schema cannot express them) |
| D2-15 | fixed | StrSet / NoDuplicates for set-valued tuples (core) |
| D2-16 | fixed | J5 open/closed enums with `*_native` |
| D2-17 | fixed | unique kind per class; Visitor in analysis; test_every_kind_is_unique_and_present |
| D2-18 | fixed | J1 single encodings + `analysis.normalize`; test_normalize_makes_spellings_equivalent, test_j1_single_encodings |
| D2-19 | fixed | Governed mixins split (core); applied per class |
| D2-20 | fixed | OpaqueFromItem, OpaqueQuery, `unmodeled` fragments; `analysis.gaps`; test_gaps_are_counted |
| D2-21 | other-owner | UDF placement in Schema is physical (ENGINEERING/TYPES); facade reads user routines from both places |
| D2-22 | fixed | link kinds (association/aggregation) stated in core.link |
| D2-23 | fixed | variance rule documented in core.Ref |
| D2-24 | fixed | GroupBy.modifier (rollup/cube/totals); Rollup/Cube share element classes |
| D2-25 | fixed | Arithmetic -> Operator; boolean ops in Comparison/Containment/PatternMatch/Logical |

## critic_sql (S2)
| id | status | how / why |
|---|---|---|
| S2-01 | fixed | check_query rewritten: windowed aggregate over aggregate legal, subquery at WHERE root is its own scope, ordered aggregates by OrderForm (MODE built-in, windowed exempt), Q01 in ROLLUP/ON; test_q01_*, test_q03_*, test_q04_* |
| S2-02 | fixed | gaps markable everywhere (opaque nodes + unmodeled); parser holds clauses as fragments |
| S2-03 | fixed | WindowFunctionCall.null_treatment (T08) |
| S2-04 | fixed | exact numerics as text + NumericKind; test_exact_numerics_are_text, test_t02 |
| S2-05 | fixed | item_kind uses grouping keys; test_item_kind_uses_grouping_keys |
| S2-06 | fixed | join_keys: USING, null-safe, scope, correlation excluded; output_columns BY NAME/CORRESPONDING; tests |
| S2-07 | partly | USING ... AS j (`using_alias`) kept; the merged USING column is not yet listed by output_columns for `*` |
| S2-08 | fixed | eight double encodings removed (J1); migration rewrites them |
| S2-09 | fixed | `(+)` on ColumnRef.outer_join_marker; test_t12 |
| S2-10 | fixed | link targets and kind clash fixed (table_function_ref) |
| S2-11 | fixed | PathStep per-step accessor, arrow/arrow_text, slices, index_base, safe; tests t06, j1 |
| S2-12 | fixed | MERGE by-source / `*`, ConflictClause, PartitionValue, BY NAME, RETURNING on MERGE; tests t03 |
| S2-13 | fixed | CTE body may be a DML statement; test_s2_13_data_modifying_cte |
| S2-14 | fixed | Constraint list on columns and table, GeneratedColumn, identity, collation |
| S2-15 | fixed | JsonTableColumn (nested, ordinality, format_json) |
| S2-16 | fixed | TableFunctionRef outer, partition_by, order_by |
| S2-17 | fixed | output naming for set operations; test_output_columns_by_name_and_corresponding |
| S2-18 | fixed | is_correlated walks scopes; test_is_correlated_walks_scopes |
| S2-19 | fixed | is_aggregating counts WINDOW clause / grouping calls |
| S2-20 | fixed | validators reject illegal slots; test_illegal_expressions_rejected, test_joins_need_or_refuse_conditions |
| S2-21 | fixed | Q06 catches Operator/constructors; boolean ops moved out of Operator |
| S2-22 | fixed | JoinedTable.alias; parser keeps `(a JOIN b) AS j` |
| S2-23 | fixed | JoinMatch standard/asof + match_condition; test_t12 |
| S2-24 | fixed | LIMIT BY on the block, WITH TOTALS modifier |
| S2-25 | partly | units in sql fixed; type families are TYPES' (datatype.* misfits remain in stress) |
| S2-26 | fixed | AggregateCall limit, having_extreme, separator, on_overflow, keep; parser fills separator (T18) |
| S2-27 | fixed | PseudoColumn, CONNECT BY clause |
| S2-28 | partly | most small losses have slots; `query.parenthesized_alias`, `from.nested_comma` still misfit (2 stress items each) |
| S2-29 | fixed | TimeTravel.mode (kind is the discriminator) |

## critic_semantic (M2) and judgement calls
| id | status | how / why |
|---|---|---|
| M2-01 | fixed | deep checker (D2-02) |
| M2-02 | fixed | role checked at every scope level before choosing; separate namespaces (J4) |
| M2-03 | fixed | check_project (SEM01-04) and check_semantic_query (FANOUT, UNIT, CHASM); test_project_checks_fire, test_unit_check |
| M2-04 | fixed | MemberPath (target + via) on view members, rollup dimensions, hierarchy levels |
| M2-05 | fixed | match/range_end on KeyPair; migration moves them |
| M2-06 | fixed | additivity with not_additive_over; test_additivity |
| M2-07 | fixed | decompositions corrected (avg = sum/count, variance parts) in functions.py; rollup case 4 passes |
| M2-08 | fixed | duplicate_insensitive + FANOUT rule |
| M2-09 | fixed | Presentation.visibility; migration hidden -> visibility |
| M2-10 | fixed | Grain = TimeUnit or custom grain; GrainDuration.grain; rollup refuses custom<->standard unless equal |
| M2-11 | fixed | MetricTime |
| M2-12 | fixed | fill_nulls_with / join_to_timespine on BaseMeasure |
| M2-13 | other-owner | access control lives in governance.py (KNOWLEDGE) |
| M2-14 | fixed | Formula inline aggregates evaluate per input (semantic docstring) |
| M2-15 | fixed | choose first/last only (JC-1); migration errors on min/max |
| M2-16 | fixed | distinct vs dedupe_by exclusive (JC-2) |
| M2-17 | fixed | Bridge with hops (enter/exit keys) and weight; v2 bridge parked in cam_v2 bag (F-BAG) |
| M2-18 | deferred | measure-as-dimension filter context: no vendor in the example set needs it yet |
| M2-19 | partly | Fact class added; view-level facts deferred |
| M2-20 | fixed | VendorExtension list; migrations never touch bags |
| M2-21 | deferred | per-vendor small losses; adapters (formats.py) own them |
| M2-22 | partly | rules SEM01-04 added; remaining small rules deferred |
| M2-23 | partly | Filter kind `required` exists; naming the member is the filter's predicate |
| M2-24 | fixed | zone precedence query > view > calendar > UTC (JC-4) |
| 7 rollup cases | fixed | test_aggregate_awareness_seven_cases (all 7 answers as expected) |

## tester_report (T)
| id | status | how / why |
|---|---|---|
| T01 | partly | column/table constraints, identity, collation, temp/transient; Teradata column options and CREATE INDEX still misfit |
| T02 | fixed | test_t02_exact_decimals |
| T03 | fixed | test_t03_* |
| T04 | partly | parenthesized joins + alias fixed; 4 stress items remain |
| T05 | fixed | SELECT INTO, DISTRIBUTE/SORT/CLUSTER BY, hints, SETTINGS, FORMAT typed; others held as fragments |
| T06 | fixed | test_t06_slices_and_index_base |
| T07 | other-owner | data types/time units are TYPES' (3 datatype.* misfits remain) |
| T08 | fixed | test_t08_null_treatment_on_window_function |
| T09 | fixed | TableSample bucket_total/bucket_on, unit None when unspecified |
| T10 | partly | 2 window.function_kind items remain |
| T11 | fixed | TableAlias.name optional |
| T12 | fixed | test_t12_asof_match_condition_and_oracle_marker |
| T13 | partly | single-item misfits mostly gone; rest listed in coverage_FIXER.md |
| T14 | fixed | test_t14_lambda_parameters_are_not_columns |
| T15 | fixed | single spellings; test_j1_single_encodings |
| T16 | fixed | test_t16_quoted_flags |
| T17 | fixed | Parameter.prefix read from source; test_t17_* |
| T18 | fixed | separator slot filled; test_t17_parameter_prefix_and_t18_separator |
