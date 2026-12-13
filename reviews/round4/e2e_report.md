# CAM round 4: end-to-end test (studio fill-in + 31 numeric questions)

Tester: E2E, 2026-12-12. Snapshot `/root/rounds/r4/canonical-model` (model 4.0.0, facade 3.0.0), not edited.
Work files: `/root/rounds/r4/e2e/` (`pharma.yaml` the studio-filled project, `pack.json`/`pack.md` the guidance pack,
`gen.py` synthetic sqlite data, `agent.py` the answering agent, `questions.py` the questions with reference SQL,
`run.py` the harness, `results.json` per-question SQL and notes). All data is synthetic and in memory.

## Headline

- **Numeric pass rate: 28 / 31 (90.3%).** Three failures: row-level security leaked (Q30), the planner answered a
  mid-month window from a monthly rollup (Q31), and integer division changed days of supply when rendered to sqlite (Q25).
- **7 of the 28 passes needed the agent to guess** how the rollup's canonical measures, time member and dimension map
  to physical columns (Q1, 2, 4, 5, 7, 8, 22). The model holds no such mapping. Without guessing, the rate is 21 / 31.
- **The model does not emit SQL, by design.** `Catalog.choose_rollup`/`can_answer` choose a table and give a
  re-aggregation recipe; `check_semantic_query` gives warnings. Every join, fan-out fix, semi-additive pattern, fiscal
  period, cumulative window, bridge allocation and mask was written by the agent (about 350 lines in `agent.py`). The
  agent wrote SQL text in the sqlite dialect, parsed it into CAM SQL (`parse_sql.parse_detailed(…, 'sqlite')`) and
  rendered it back (`render_sql.render(…, 'sqlite')`) before running it. The owner should know this is the largest gap
  between "one governed definition" and "one governed answer" (E4-01).
- **Studio:** the guidance pack covers governance and knowledge well, but the semantic module, which the studio fills
  most, has **no class guidance (0 of 54 classes)**. Across the whole model, **13 of 1,884 fields** carry field-level
  guidance. The exported JSON Schema has `x-ai-guidance` on 164 of 551 definitions, none of them semantic (E4-07).

## 1. Studio test: filling in a pharmaceutical distributor from the model's own guidance

I generated the pack with `knowledge.guidance_pack(modules=[semantic, physical, dimensional, engineering, core, …])`,
which covers 293 classes (161 with class guidance), and filled in `pharma.yaml` from it.

The project contains:
- **Physical tables (15):** orders, order lines, shipments, returns, a daily inventory snapshot, customer and product
  dimensions (the product dimension is SCD2), a rep dimension, a customer-rep bridge, a monthly rollup, two gold tables
  and a deprecated legacy table.
- **Semantic models (11):** one model for each of the ship-to and bill-to roles, `product_versions` (SCD2) next to
  `products` (current rows), the bridge model, and a weighted M:N relationship.
- **Measures and calendar:** an April-start fiscal calendar with fiscal-year and fiscal-quarter custom grains; USD and
  local-currency measures; semi-additive measures choosing `last` and `average`; and the derived measures fill rate
  (ratio), FYTD (grain_to_date), units shipped in 28 days, days of supply (formula) and active customers
  (90-day cumulative with an input filter).
- **Rollup and gold layer:** a monthly rollup as a `DerivedArtifact` derived from `net_sales`, and a Kimball warehouse
  section that gives the gold tables their grain.
- **Governance and knowledge:**
  - Usage stats and a ranking policy.
  - A glossary covering revenue, gross sales, net sales, active customer, fill rate, days of supply and order frequency.
  - Disambiguation rules: "revenue" uses a default and states it; "customers" asks the user.
  - An email mask for the PII column and a region row filter.
  - Stewardship states: canonical, certified, in_review, draft and deprecated (with a replacement).
  - An eval set with a launch gate.

`check_all()` returned 0 findings. Validation enforced the stewardship rules correctly. A certified term approved only
by its AI drafter was rejected ("no self-approval"), and a certified term without an owner was rejected.

**Where the guidance was missing, unclear or wrong:**
- **Semantic classes have no guidance.** SemanticModel, BaseMeasure, DerivedMeasure, Dimension, TimeDimension, Entity,
  SemanticRelationship, Bridge, Calendar/CustomGrain and Segment carry a one-line summary at most.
  `BaseMeasure.function`, `distinct`, `filters` and `via`, and `SemanticRelationship.role`, `is_default`,
  `from_name`/`to_name` have no description. By default `guidance_pack()` and `annotate_schema()` include only
  stewardship, governance and knowledge, so a non-Python studio reading the schema gets no semantic guidance at all.
- **Role-playing (ship-to and bill-to):** nothing says whether to build one model per role (what I did) or one model
  with two relationships, using `role` plus `via`. Both load without findings.
- **SCD2:** `TimeDimension.validity_role` exists, but no planner, check or resolver reads it. The as-of behaviour comes
  only from the fact carrying the version surrogate key. The "current" view needed a second model with a model filter
  (`is_current = true`). Nothing guides either choice.
- **Currencies:** there is no conversion construct (rate table or conversion measure). There are two ways to say "the
  currency varies per row": `types.CurrencyUnit.code_from_column`, and `BaseMeasure.unit_field` with `unit` as free
  text. I had to assume a USD column converted upstream.
- **Rollup:** `DerivationSpec` names canonical measures, a time member and dimensions. It does not say which column of
  `materialized_as` holds each of them, or how the month is stored (here a month-start date).
- **Fiscal calendar:** `Calendar.fiscal_year_start_month` and `CustomGrain(base, interval, origin)` say overlapping
  things, and nothing says which one wins. `CustomGrain.base` ("the standard grain it is built from") conflicts with
  the shipped `sales.yaml`, which uses `base: quarter` for fiscal_quarter. The `grain_rolls_up` docstring says month
  rows do not build fiscal quarters "unless the calendar is month-aligned, which is not assumed", but the code allows it
  whenever `month` rolls up to `base`.
- **Windows:** the glossary `lookback_window` is a `Duration` (unit) while `Cumulative.window` is a `GrainDuration`
  (grain): two shapes for one idea. Whether a 90-day window ending on the as-of date includes that date is not defined.
  I assumed as_of−89 through as_of.
- **Row filters:** the guidance says "write the predicate against the governed object's fields". For a fact secured by a
  dimension attribute, that led me to a `semantic_ref` on `pd.ship_to.region` (the same pattern as the shipped
  `sales.yaml`). It renders as `FALSE` (deny all), and no check says so. See E4-02.
- **Fallback grain:** fact grain columns must be dimension keys, degenerate dimensions or the snapshot column. Giving a
  region-month gold table the grain entity "region" needed a fake `dim_region` conformed dimension.
- **Eval values:** an `AnswerValueAssertion` needs `expected`, and the studio AI cannot know it. A placeholder 0 passes
  every check. The guidance should say that a human or a verified run fills it in, or the field should be marked
  for human approval.

## 2. Numeric test

The data is in-memory sqlite: 40 customers, 3 of them internal; 12 products, 4 of which changed category on
2025-10-01; 6 reps; 1,639 orders and 4,054 lines (2025-01 to 2026-06), about 30% in EUR; 2,046 shipments, with split
shipments always using the same carrier; 205 returns; 6,552 inventory rows. The rollup, gold and legacy tables are built
from the facts the way a pipeline would build them.

How the agent works on each question:
1. It calls `Catalog.resolve_concept` (with principal, grain, entities and the ranking policy where relevant).
2. It stops on `clarify` or `denied`, and goes to the gold table when the answer tier is `transformation_graph`.
3. It builds a `QueryRequest` and runs `check_semantic_query`. It acts on the findings: UNIT adds the currency to the
   group-by; GRAIN/PATH errors refuse; FANOUT is fixed by aggregating before joining; CHASM gets one CTE per model.
4. It calls `choose_rollup`.
5. It builds the SQL from model metadata only: source relations, member expressions, relationship keys, bridge hops and
   weight, calendar grain origin and interval, `non_additive` choice, and cumulative or formula definitions.

| # | Question | Trap | Path chosen | Result |
|---|---|---|---|---|
| 1 | What were net sales in May 2026? | rollup, aligned month | rollup (guessed columns) | PASS |
| 2 | How much revenue did we make in May 2026? | default meaning (net), stated | rollup (guessed) | PASS |
| 3 | Gross sales by fiscal year, FY2025 | April fiscal year; measure not in rollup | base | PASS |
| 4 | Net sales by channel and month, Jan–Mar 2026 | rollup exact read | rollup (guessed) | PASS |
| 5 | Net sales by fiscal quarter, FY2025 | custom grain from monthly rollup | rollup (guessed) | PASS |
| 6 | Net sales by week, May 2026 | weekly never from monthly | base (rollup rejected) | PASS |
| 7 | Fill rate by month, H1 2026 | ratio of sums, recombined | rollup (guessed) | PASS |
| 8 | Fill rate FY2025 | ratio of sums (avg of line ratios 0.8966 vs 0.8994) | rollup (guessed) | PASS |
| 9 | Distinct customers in Q1 of FY2026 | distinct across months (40 vs naive 114) | base | PASS |
| 10 | Units on hand, end of May 2026 | semi-additive last (12,726 vs naive 358,146) | base | PASS |
| 11 | Month-end units on hand, Q1 2026 | semi-additive by month | base | PASS |
| 12 | Average daily units on hand, May 2026 | semi-additive average | base | PASS |
| 13 | Net sales by ship-to region, FY2025 | role-playing | base | PASS |
| 14 | Net sales by bill-to region, FY2025 | role-playing | base | PASS |
| 15 | How many customers do we have? | must ask | clarify | PASS |
| 16 | Net sales by category at time of sale | SCD2 version | base | PASS |
| 17 | Net sales by current category | SCD2 current | base | PASS |
| 18 | Net sales allocated to reps | weighted bridge (naive total 2.95M vs 1.95M) | base | PASS |
| 19 | Net sales credited in full per rep | bridge, distinct mode | base | PASS |
| 20 | Net sales fiscal YTD at 30 June 2026 | FYTD from April | base | PASS |
| 21 | Net sales in local currency, June 2026 | UNIT: group by currency | base | PASS |
| 22 | Total net sales June 2026 | use the USD measure | rollup (guessed) | PASS |
| 23 | Net sales by carrier, FY2025 | fan-out (naive +26%) | base, deduplicated | PASS |
| 24 | Net sales and shipping cost by month | chasm (naive inflates both) | base, CTE per model | PASS |
| 25 | Days of supply at 30 June 2026 | formula over two models | base | **FAIL** 25.0 vs 25.19 |
| 26 | Active customers at 30 June 2026 | 90-day lookback, internal excluded | base | PASS |
| 27 | Order frequency, customer 7, May 2026 | fallback must pick gold customer-month, not the deprecated table | gold_customer_monthly_activity | PASS |
| 28 | Order frequency, region EAST, May 2026 | fallback by grain | gold_region_monthly | PASS |
| 29 | Sales analyst: contact emails and net sales | PII mask | base, masked | PASS |
| 30 | Field rep EAST: my net sales FY2025 | row-level security | rollup, **no filter** | **FAIL** 1,947,233 vs 523,589 |
| 31 | Net sales 10–31 May 2026 | window not aligned to rollup grain | rollup | **FAIL** NULL vs 159,896 |

The fallback questions (27, 28) are judged on the table chosen as well as the value. The deprecated legacy table
happens to give the same number for customer 7, but it was correctly excluded: "deprecated; use … gold_customer…".

**What worked well:**
- Governed resolution: "revenue" and "turnover" read as net sales with the default stated; "GS" and "DOS"
  abbreviations resolved; "customers" asked the user.
- Planner judgements: weekly queries were rejected from the monthly rollup; fiscal quarters were accepted from it;
  fill rate was rebuilt from its parts (`recombine:`); distinct, semi-additive and look-back measures were kept off the
  rollup.
- Query checks: FANOUT on the carrier path and on the distinct-mode bridge (but not on the allocate-mode bridge),
  CHASM for the two-fact question, UNIT for the local-currency measure.
- Fallback ranking by grain: customer-month versus region-month tables, with deprecated tables excluded.
- PII: masks reported at answer time.

## 3. Findings

Classes: model gap (M), facade bug (F), guidance gap (G), missing planner capability (P), renderer (R).

**E4-01 · High · P (by design) · significant trade-off. No SQL from the semantic layer.** The planner chooses a table and
a recipe; agents write the SQL. Everything that makes the numbers right in Q3–Q26 lived in my agent: fan-out
deduplication, last-snapshot windows, fiscal period arithmetic from `origin`/`interval`, cumulative window bounds,
bridge weights, CTE-per-model for chasms and mask SQL. Two agents can apply one governed definition and produce
different numbers. That is exactly the failure the Anthropic article puts the semantic layer there to prevent
("compiled metrics"). Options:
- Recommended, significant: a reference compiler `SemanticQuery → CAM SQL tree` in the library, rendered per engine.
  The pieces exist: relationships, `rollup_plan`, recipes, `render_sql`.
- Moderate: a conformance eval pack built from this file's traps, which every agent must pass.

Until one of these exists, "one governed answer" is true for definitions but not for numbers.

**E4-02 · High · M+F · moderate. Row-level security does not follow the answer.**
- If the policy is on the dimension model (`applies_to: [pd.ship_to]`, `region IN (:sales_region)`),
  `resolve_concept('net sales', principal='rep_east')` returns **no row filter**, because access is evaluated only
  for the governed answer's path (`resolve_in_catalog` passes `(governed.answer,)`). The rep got the company total
  (Q30). `answer_access(cat, 'rep_east', [measure, 'pd.ship_to.region'])` does return `region IN ('EAST')`, but only
  when the agent already knows to pass every path the query touches.
- If the policy is on the fact model with a `semantic_ref` to the dimension (the `sales.yaml` pattern), the filter
  renders as `FALSE` (deny all) with no finding.
- `BoundRowFilter` does not say which model or table its unqualified SQL applies to.
- `choose_rollup` cannot see access filters, so it would have answered from a rollup with no region column anyway.

Fixes:
- `resolve_concept` should take the query's members, or the facade should offer `access_for(query, principal)`.
- Row filters on a dimension should propagate to facts reachable through many-to-one relationships, as `access_targets`
  already does for masks via lineage.
- Add `target_model` and a qualified SQL string to `BoundRowFilter`.
- Add a check that flags a row-filter predicate that cannot render.

**E4-03 · High · P · cheap. The planner ignores time-filter alignment.** `_covers` checks that filtered members are
kept, not that a filter on the time member falls on the stored grain's boundaries. `2026-05-10..2026-05-31` went to the
monthly rollup and returned NULL (Q31). With other dates it returns a silently wrong whole-month figure. Fix: when the
query filters the stored time member and the stored grain is coarser than that member's `min_grain`, require an
aligned range (or a declared period filter), otherwise reject. Q1 passed only because the agent's BETWEEN happened to
include the month-start date.

**E4-04 · Medium · M · cheap–moderate. A derived artifact has no physical mapping.** `DerivationSpec` has no
measure→column, time→column (with its encoding) or dimension→column mapping, so the agent guessed `net_sales →
net_sales_usd` by prefix and `units_ordered → qty_ordered` by value-column name. There is also no check that
`materialized_as` actually holds what the spec lists: after adding `gross_sales` to the spec, `check_all` reported
nothing and `choose_rollup` sent gross sales to a table without that column. Fix: an optional `columns` mapping on
`DerivationSpec` (or `KeptMember.column` and `measure_columns`), plus a DRV check against the relation's columns.

**E4-05 · Medium · R · moderate. The sqlite renderer passes through what sqlite cannot run.**
- `render(…, 'sqlite')` writes `date_trunc(…)`, `INTERVAL 27 DAY`, `DATE '…'` and `EXTRACT(year FROM …)` unchanged.
  sqlite 3.45 rejects all four, and `Unrenderable` is not raised, which contradicts the module docstring.
- Operator `div` renders as `/` in every dialect. Days of supply `on_hand / (shipped_28d / 28)` is real division on the
  declared engine (duckdb) but integer division on sqlite and postgres with integer inputs: 25.0 instead of 25.19 (Q25).
  The engine profiles carry no division semantics.
- There is no sqlite engine profile, so the real engine could not be declared.

Fix: per-dialect spellings or `Unrenderable` for date functions and literals; carry the source dialect's division
semantics (cast to decimal when integer division would change the meaning); add a sqlite profile.

**E4-06 · Medium · F · cheap. Fallback ranking crashes on usage dates.** `UsageStat.period_end` written as a YAML date
becomes a naive datetime. `rank_candidates` then raises `TypeError: can't subtract offset-naive and offset-aware
datetimes`, and resolution of any concept that reaches the transformation graph fails. Fix: normalise to UTC when the
model is validated.

**E4-07 · High (for the studio) · G · moderate (writing). Little guidance where the studio works most.** 0 of 54
semantic classes have class guidance; 13 of 1,884 fields have field guidance. The default pack and the schema
annotation leave out semantic, physical, dimensional and engineering. Fix: write guidance for the roughly 25 classes
the studio fills (models, measures with their function, filters, non_additive, via; relationships with role, bridge and
weight; calendar and custom grain; derived artifact), and make `annotate_schema`/`guidance_pack` cover every module by
default.

**E4-08 · Medium · M · moderate. Currency conversion is not modelled.** UNIT detection works (Q21), but there is no
FX-rate relation or conversion measure, so "total in USD" depends on a pre-converted column. Two currency shapes exist
(`CurrencyUnit.code_from_column` and `unit_field`). Fix: a `CurrencyConversion` calculation (rate model, rate date
member, target currency) and one currency shape.

**E4-09 · Medium · M · moderate. SCD2 semantics are unused.** `validity_role` and `DimensionUsage.as_of_column` are
not read by the planner or the checks. An as-of join on natural keys (when the fact has no version key) cannot be
stated in the semantic layer: `KeyPair` has `asof_direction` and `range_bounds`, but no check or guidance ties them to
`validity_role`. Fix: guidance plus a check that a relationship to a model with validity columns either uses the
version key or an as-of key pair.

**E4-10 · Low · F/G · cheap. Clarification text for members.** `resolve_concept('region')` returns
`clarify=('None', 'None')`; the two options carry no alias, only paths. The role-playing modelling choice is not guided
(see section 1).

**E4-11 · Low · F · cheap. A governed answer hides the term's status.** "active customer" resolved through a glossary
term `in_review` to `pd.active_customers`, but `Resolution.lifecycle` and `owner` are None: they are read from the
measure, not the term. The agent cannot tell its provenance footer that the definition is not certified.

**E4-12 · Low · G · cheap. Window semantics are undefined:** whether the end date is included, the as-of anchoring of
`Cumulative.window`, and how a cumulative over a distinct count behaves (it must recount over the window, not add
period counts).

**E4-13 · Low · F/M · cheap–moderate. The fallback DTO and gold grain.**
- The stable `Candidate` has no `excluded` flag. The deprecated table (score 0.561) and the wrong-grain table (0.580)
  sit next to the winner (0.640), and only the reason text says they are excluded. Add `excluded: bool`.
- The resolution gives the table, but nothing tells the agent which column is the month or which is the measure in a
  gold table. My spec supplied `order_frequency` and `activity_month`. Column-level roles (grain column, measure
  column) on `FactTable` measures would close this.

**E4-14 · Low · G · cheap. The fiscal grain docstring contradicts the code and the example** (section 1). Decide what
`base` means and fix the docstring and `sales.yaml`.

**E4-15 · Low · M · cheap. Masks have no SQL spelling.** `email_mask(keep_domain)` does not define its output, so the
agent invented `'***' || substr(email, instr(email,'@'))`. Two agents will produce different strings. Add a
per-dialect SQL template for each mask strategy.

## 4. What the model does not do (by design), and whether it matters

1. **It plans but emits no SQL (E4-01).** This is the gap the owner most needs to know about: governance stops at the
   definition, and the numbers depend on each agent's compiler.
2. **It does not run queries or record observations of answers.** That is fine, since provenance and eval-run records
   exist as classes.
3. **It does not convert currencies or apply SCD as-of joins** (E4-08, E4-09). These are real modelling gaps for a
   distributor.
4. **It does not normalise phrases** (T22, deliberately left to the agent). "Customer region" found nothing, so the
   agent has to split phrases before calling `resolve_concept`.

## 5. Fix order by value per effort

E4-03 and E4-06 (cheap, prevent silent wrong numbers or crashes) → E4-02 (security) → E4-04 → E4-07 (studio
usability) → E4-05 → E4-01 (the strategic decision: build a reference compiler, or publish a conformance eval that
every agent must pass).
