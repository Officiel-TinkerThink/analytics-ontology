| source | items | decomposed | strict valid | valid if T01 fixed | valid if critical T01-T04 fixed | valid if critical+major fixed |
|---|---|---|---|---|---|---|
| tpch | 22 | 22 | 0.0% | 54.5% | 59.1% | 68.2% |
| tpcds | 99 | 99 | 0.0% | 26.3% | 34.3% | 58.6% |
| spider | 322 | 322 | 0.0% | 64.3% | 72.4% | 96.3% |
| classical | 3509 | 3509 | 0.0% | 66.1% | 67.5% | 93.2% |
| bird_sqlite | 500 | 493 | 0.0% | 71.0% | 88.0% | 92.9% |
| bird_mysql | 500 | 485 | 0.0% | 65.8% | 80.8% | 95.1% |
| bird_postgresql | 500 | 473 | 0.0% | 69.3% | 82.9% | 98.9% |
| metricflow | 146 | 146 | 0.0% | 0.7% | 1.4% | 39.7% |
| stress | 1005 | 569 | 0.0% | 40.6% | 46.7% | 81.9% |
| **all** | 6603 | 6118 | 0.0% | 62.0% | 67.6% | 90.9% |

T01 [critical] Query output columns have no legal owner (has_field source_card 1): 6094 queries, 12045 occurrences; {'tpch': 22, 'tpcds': 99, 'spider': 322, 'classical': 3509, 'bird_sqlite': 493, 'bird_mysql': 485, 'bird_postgresql': 473, 'metricflow': 146, 'stress': 545}
    TPC-H_1: l_returnflag  (card_source:has_field:OutputColumn)
    TPC-H_2: s_acctbal  (card_source:has_field:OutputColumn)
    TPC-H_3: l_orderkey  (card_source:has_field:OutputColumn)
T02 [critical] CTE/derived OutputColumn owned twice (produces + has_field): 347 queries, 25173 occurrences; {'tpch': 6, 'tpcds': 55, 'spider': 1, 'classical': 66, 'bird_sqlite': 17, 'bird_mysql': 4, 'bird_postgresql': 5, 'metricflow': 138, 'stress': 55}
    TPC-H_7: n1.n_name AS supp_nation  (multiple_composition_owners:OutputColumn:has_field+produces)
    TPC-H_8: EXTRACT(YEAR FROM CAST(o_orderdate AS DATE)) AS o_year  (multiple_composition_owners:OutputColumn:has_field+produces)
    TPC-H_9: n_name AS nation  (multiple_composition_owners:OutputColumn:has_field+produces)
T03 [critical] Query-local relations have no owner (DerivedTable, Lateral, Values, Unnest, TableFunctionCall): 317 queries, 1647 occurrences; {'tpch': 5, 'tpcds': 39, 'spider': 1, 'classical': 66, 'bird_sqlite': 16, 'bird_mysql': 4, 'bird_postgresql': 5, 'metricflow': 138, 'stress': 43}
    TPC-H_7: (SELECT n1.n_name AS supp_nation, n2.n_name AS cust_nation, EXTRACT(YEAR FROM CAST(l_shipdate AS DATE)) AS l_y  (orphan_part:DerivedTable:-)
    TPC-H_8: (SELECT EXTRACT(YEAR FROM CAST(o_orderdate AS DATE)) AS o_year, l_extendedprice * (1 - l_discount) AS volume,   (orphan_part:DerivedTable:-)
    TPC-H_9: (SELECT n_name AS nation, EXTRACT(YEAR FROM CAST(o_orderdate AS DATE)) AS o_year, l_extendedprice * (1 - l_dis  (orphan_part:DerivedTable:-)
T04 [critical] Expressions in ORDER BY / GROUP BY / PARTITION BY / window ORDER / GROUPING SETS / DISTINCT ON / USING have no owner: 468 queries, 954 occurrences; {'tpcds': 22, 'spider': 34, 'classical': 76, 'bird_sqlite': 85, 'bird_mysql': 73, 'bird_postgresql': 66, 'metricflow': 34, 'stress': 78}
    TPC-DS_12: i_class  (orphan_part:ColumnReference:partition_by)
    TPC-DS_20: i_class  (orphan_part:ColumnReference:partition_by)
    TPC-DS_47: i_category  (orphan_part:ColumnReference:partition_by)
T05 [major] Comma-join keys land on a later Join (join order is a graph, not FROM order): 1067 queries, 1405 occurrences; {'tpch': 3, 'tpcds': 5, 'classical': 1059}
    TPC-H_2: comma join #1  (comma_join_key_on_later_join)
    TPC-H_8: comma join #1  (comma_join_key_on_later_join)
    TPC-H_9: comma join #1  (comma_join_key_on_later_join)
T06 [major] Window and WITHIN GROUP SortKeys break has_sort_key source_card 1: 72 queries, 139 occurrences; {'tpcds': 9, 'bird_sqlite': 1, 'bird_postgresql': 1, 'metricflow': 30, 'stress': 31}
    TPC-DS_36: SUM(ss_net_profit) / SUM(ss_ext_sales_price) ASC NULLS LAST  (card_source:has_sort_key:SortKey)
    TPC-DS_44: rank_col ASC NULLS LAST  (card_source:has_sort_key:SortKey)
    TPC-DS_47: d_year NULLS LAST  (card_source:has_sort_key:SortKey)
T07 [major] Keyword arguments (EXTRACT(YEAR ...), date parts) forced to string Literal: 189 queries, 6687 occurrences; {'tpch': 3, 'bird_mysql': 7, 'bird_postgresql': 33, 'metricflow': 141, 'stress': 5}
    TPC-H_7: YEAR  (keyword_argument_as_literal)
    TPC-H_8: YEAR  (keyword_argument_as_literal)
    TPC-H_9: YEAR  (keyword_argument_as_literal)
T08 [major] SELECT * cannot produce its OutputColumns: 219 queries, 247 occurrences; {'tpch': 3, 'tpcds': 20, 'spider': 66, 'bird_sqlite': 4, 'bird_mysql': 3, 'bird_postgresql': 5, 'stress': 118}
    TPC-H_4: *  (star_output_columns_unknown)
    TPC-H_21: *  (star_output_columns_unknown)
    TPC-H_22: *  (star_output_columns_unknown)
T09 [major] SelectItem.item_kind cannot classify subquery items and window-over-aggregate items: 131 queries, 156 occurrences; {'tpcds': 13, 'bird_sqlite': 21, 'bird_mysql': 56, 'bird_postgresql': 35, 'stress': 6}
    TPC-DS_9: CASE WHEN (SELECT COUNT(*) FROM store_sales WHERE ss_quantity BETWEEN 1 AND 20) > 3672 THEN (SELECT AVG(ss_ext  (ambiguous_item_kind)
    TPC-DS_12: SUM(ws_ext_sales_price) * 100 / SUM(SUM(ws_ext_sales_price)) OVER (PARTITION BY i_class)  (ambiguous_item_kind)
    TPC-DS_20: SUM(cs_ext_sales_price) * 100 / SUM(SUM(cs_ext_sales_price)) OVER (PARTITION BY i_class)  (ambiguous_item_kind)
T10 [major] SetOperation has no output columns; lineage card 1 names one operand: 93 queries, 124 occurrences; {'tpcds': 21, 'spider': 18, 'bird_sqlite': 1, 'bird_mysql': 8, 'bird_postgresql': 4, 'stress': 41}
    TPC-DS_2: SELECT sold_date_sk, sales_price FROM (SELECT ws_sold_date_sk AS sold_date_sk, ws_ext_sales_price AS sales_pri  (set_operation_output_columns_unheld)
    TPC-DS_4: SELECT c_customer_id AS customer_id, c_first_name AS customer_first_name, c_last_name AS customer_last_name, c  (set_operation_output_columns_unheld)
    TPC-DS_5: SELECT ss_store_sk AS store_sk, ss_sold_date_sk AS date_sk, ss_ext_sales_price AS sales_price, ss_net_profit A  (set_operation_output_columns_unheld)
T11 [major] Boolean expression used as predicate (WHERE flag, ON TRUE, IS TRUE) is not a PredicateNode: 74 queries, 144 occurrences; {'classical': 15, 'metricflow': 49, 'stress': 10}
    classical_2038: TRUE  (non_predicate_in_predicate_slot)
    classical_2039: TRUE  (non_predicate_in_predicate_slot)
    classical_2040: TRUE  (non_predicate_in_predicate_slot)
T12 [major] EXISTS has no left operand (left_operand card 1): 23 queries, 32 occurrences; {'tpch': 3, 'tpcds': 5, 'bird_sqlite': 4, 'bird_mysql': 3, 'bird_postgresql': 4, 'stress': 4}
    TPC-H_4: EXISTS(SELECT * FROM lineitem WHERE l_orderkey = o_orderkey AND l_commitdate < l_receiptdate)  (exists_has_no_left_operand)
    TPC-H_21: EXISTS(SELECT * FROM lineitem AS l2 WHERE l2.l_orderkey = l1.l_orderkey AND l2.l_suppkey <> l1.l_suppkey)  (exists_has_no_left_operand)
    TPC-H_22: EXISTS(SELECT * FROM orders WHERE o_custkey = c_custkey)  (exists_has_no_left_operand)
T13 [major] Non-SELECT statements: INSERT/CTAS targets, UPDATE/DELETE/MERGE, INSERT VALUES: 81 queries, 111 occurrences; {'stress': 81}
    identity_544: foo  (statement_target_unheld)
    identity_546: a.b  (statement_target_unheld)
    identity_547: a.b  (statement_target_unheld)
T14 [major] Simple CASE operand has no slot: 10 queries, 12 occurrences; {'tpcds': 1, 'stress': 9}
    TPC-DS_39: CASE mean WHEN 0 THEN NULL ELSE stdev / mean END  (simple_case_operand_unheld)
    identity_322: CASE 1 WHEN 1 THEN 1 END  (simple_case_operand_unheld)
    identity_336: CASE 1 WHEN 1 THEN 1 ELSE 2 END  (simple_case_operand_unheld)
T15 [minor] NOT has three encodings (negative operator, negated flag, ConditionGroup not): 353 queries, 491 occurrences; {'tpch': 3, 'tpcds': 7, 'spider': 12, 'classical': 238, 'bird_sqlite': 24, 'bird_mysql': 18, 'bird_postgresql': 2, 'metricflow': 47, 'stress': 2}
    TPC-H_16: NOT ps_suppkey IN (SELECT s_suppkey FROM supplier WHERE s_comment LIKE '%Customer%Complaints%')  (ambiguous_not_encoding)
    TPC-H_21: NOT EXISTS(SELECT * FROM lineitem AS l3 WHERE l3.l_orderkey = l1.l_orderkey AND l3.l_suppkey <> l1.l_suppkey A  (ambiguous_not_encoding)
    TPC-H_22: NOT EXISTS(SELECT * FROM orders WHERE o_custkey = c_custkey)  (ambiguous_not_encoding)
T16 [minor] Row-level calculation forced to item_kind=dimension: 109 queries, 163 occurrences; {'tpch': 3, 'tpcds': 13, 'classical': 1, 'bird_sqlite': 10, 'bird_mysql': 5, 'bird_postgresql': 2, 'metricflow': 70, 'stress': 5}
    TPC-H_7: l_extendedprice * (1 - l_discount)  (row_level_calc_forced_dimension)
    TPC-H_8: l_extendedprice * (1 - l_discount)  (row_level_calc_forced_dimension)
    TPC-H_9: l_extendedprice * (1 - l_discount) - ps_supplycost * l_quantity  (row_level_calc_forced_dimension)
T17 [minor] YAML bug: DataTypeFamily 'null' loads as YAML null, so NULL literals fail the enum: 20 queries, 50 occurrences; {'tpcds': 15, 'bird_sqlite': 2, 'bird_mysql': 1, 'bird_postgresql': 1, 'stress': 1}
    TPC-DS_2: NULL  (enum_value_invalid:Literal.literal_type)
    TPC-DS_4: NULL  (enum_value_invalid:Literal.literal_type)
    TPC-DS_21: NULL  (enum_value_invalid:Literal.literal_type)
T18 [minor] Grouping: ROLLUP/CUBE set meaning ambiguous, mixed modes, nested grouping constructs: 22 queries, 28 occurrences; {'tpcds': 11, 'stress': 11}
    TPC-DS_5: ROLLUP (channel, id)  (rollup_cube_sets_ambiguous)
    TPC-DS_14: ROLLUP (channel, i_brand_id, i_class_id, i_category_id)  (rollup_cube_sets_ambiguous)
    TPC-DS_18: ROLLUP (i_item_id, ca_country, ca_state, ca_county)  (rollup_cube_sets_ambiguous)
T19 [minor] Parenthesized join group (a JOIN b) as one join operand: 13 queries, 24 occurrences; {'stress': 13}
    identity_432: b JOIN c ON b.id = c.id  (parenthesized_join_group)
    identity_433: b JOIN c USING (id)  (parenthesized_join_group)
    identity_442: (x CROSS JOIN foo LATERAL VIEW EXPLODE(y))  (parenthesized_join_group)
T20 [minor] UNNEST / table function / VALUES / LATERAL VIEW: no link to arguments or rows; their columns have no producer: 21 queries, 40 occurrences; {'stress': 21}
    identity_532: [Lateral(
  this=Explode(
    this=Column(
      this=Identifier(this=scores, quoted=False))),
  view=True,
    (unheld_clause:laterals)
    identity_533: [Lateral(
  this=Explode(
    this=Column(
      this=Identifier(this=scores, quoted=False))),
  view=True,
    (unheld_clause:laterals)
    identity_534: [Lateral(
  this=Explode(
    this=Column(
      this=Identifier(this=scores, quoted=False))),
  view=True,
    (unheld_clause:laterals)
T21 [minor] RowLimit limit/offset integer only (LIMIT ?, LIMIT (SELECT ...), LIMIT 1+1): 7 queries, 9 occurrences; {'stress': 7}
    identity_281: 1 + 1  (row_limit_not_integer)
    identity_283: (SELECT 1)  (row_limit_not_integer)
    identity_284: (SELECT 1)  (row_limit_not_integer)
T22 [minor] Long tail: 51 queries, 69 occurrences; {'tpch': 1, 'stress': 50}
    identity_515: EXCLUDING a  (expression_unmapped)
    identity_516: EXCLUDING a, b  (expression_unmapped)
    identity_814: ANY XXX('a', 'b')  (expression_unmapped)
      expression_unmapped: 13
      pivot_as_text: 6
      frame_bound_expression_unheld: 6
      quantified_comparison_lossy: 4
      star_modifier_unheld: 4
      natural_keys_unresolvable: 3
      query_expression_unmapped: 3
      card_target:has_field:DerivedTable: 3
      card_target:has_select_item:QueryBlock: 3
      join_without_condition: 3
      interval_quantity_expression: 2
      interval_unit_missing: 2
      null_treatment_unheld: 2
      unheld_clause:query_hint: 2
      aggregate_function_not_in_enum: 2
      derived_column_aliases_unheld: 1
      named_argument_unheld: 1
      named_window_definition_unheld: 1
      reference_column_aliases_unheld: 1
      window_aggregate_filter_lost: 1
      window_distinct_lost: 1
      collation_unheld: 1
      unheld_clause:sort: 1
      join_type_missing: 1
      window_function_without_over: 1
      hierarchical_predicates_unheld: 1

V02: 6 {'bird_mysql': 1, 'stress': 5}
V04: 147 {'spider': 3, 'classical': 33, 'bird_sqlite': 29, 'bird_mysql': 25, 'bird_postgresql': 32, 'stress': 25}
V05: 135 {'tpch': 1, 'tpcds': 9, 'classical': 95, 'bird_sqlite': 2, 'metricflow': 9, 'stress': 19}
V08: 1 {'stress': 1}
V08_role: 526 {'tpch': 2, 'tpcds': 10, 'spider': 2, 'classical': 485, 'bird_sqlite': 13, 'bird_mysql': 6, 'bird_postgresql': 7, 'stress': 1}
V18: 1 {'stress': 1}

other statuses: {'tpch': {}, 'tpcds': {}, 'spider': {}, 'classical': {}, 'bird_sqlite': {'parse_error': 7}, 'bird_mysql': {'corrupt_input': 6, 'parse_error': 9}, 'bird_postgresql': {'corrupt_input': 10, 'parse_error': 17}, 'metricflow': {}, 'stress': {'out_of_scope': 436}}
objects 306686, links 511954, forced names 165876, forced unknown data_type 35160