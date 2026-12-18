# Verified queries: format, test rounds, limits

A verified query (VQ) is a signed question with the exact query that answers it. Agents search VQs before
they build a query. Each VQ is a node in the ontology graph, linked both ways to every measure, dimension,
rule and policy it touches. Classes: `canonical-model/canonical_model/verified.py`; runtime and agent loop:
`analytics-ontology-instance/vq_runtime.py`; source security: `analytics-ontology-instance/secure_sql.py`.
All data is synthetic.

## Format

One question and exactly one body: `semantic_query` (governed measures by dimensions), `sql` (one text per
dialect) or `steps` (named steps, each governed, SQL over earlier steps, or a reuse of another VQ). Around
the body: `paraphrases` (signed with the question), `parameters` (period, date, member, number, limit,
boolean, text, and `grouping`: a list of allowed members or time grains the caller picks from; a period
accepts every finished span unless it lists grains), `result` (names, member or meaning; a column of time
rows states its `grain`), `part: true` on a step (a multi-part answer: each such step is a named output), `small_counts`
(hide groups under k, with complementary hiding per row and column group), `pivot` (columns from the data,
capped), `not_for` (phrase, reason, then redirect / ask / refuse), `decisions` (only where the parts can't
show the meaning), `caveats`, `verification` (content hash, definitions hash and an Ed25519 signature by a
key the keyring ties to the signer) and `stewardship`. The only SQL hook is `{{filter:<param>:<column>}}`;
row filters and masks are applied at run time, never written in.

Expected results are not part of a VQ. They live in `vq_tests.yaml` (one case or more per VQ: parameters,
caller, rows), because results change with the data while the VQ states what the question means and why
the query answers it.

## Each fact once

Derived, never stored: tables and columns read; graph links; the meaning picked for each rule; the
alternatives ruled out; the governing policies; staleness (fingerprint of definitions, relationships,
tables, every rule it decides, glossary terms bound to what it touches, calendar). Findings VQ01-VQ07
catch a stated decision the parts already make, an edit after signing, a broken reuse, SQL that is not one
read, and more.

## Test rounds (sub-agents: test author, critic, reviewer, token auditor)

| Round | Main changes | Result |
| --- | --- | --- |
| 1 | First format and runtime | Critic: 13 of 49 shapes covered, 26 partly, 10 not |
| 2 | Steps and reuse, near misses, derived meanings | Cases 26/46. Critic 27/17/5 of 49 |
| 3 | Security at the source tables; stored facts cut to one place | Old cases 42/46, new 37/57. Critic 34/26/5 of 65. Reviewer: 2 blocking leaks |
| 4 | Leaks closed (derived tables, unlinked tables); unknown callers and writes refused; fallback secured; future-period refusals final; only the signed question carries meaning; filters the agent can't translate refused; dead joins removed; derived decisions and glossary terms in the staleness fingerprint; effective status in cards and usage; default period grains derived | New cases 48/57, old 39/46 |

| 5 | Results moved to `vq_tests.yaml`; the seven gaps closed (grouping, small counts, parts, pivots, bill-to rows for reps, signatures, signed paraphrases); two critic rounds. Round 1 fixes: hiding per row and column group, one period of one grain, pivot clashes, member choices by full name. Round 2 fixes: a SQL step named like a table refused; hiding answers finished months only and can't be reused or bypassed through the graph agent; time-row grains; running totals routed to the running VQ; bill-to via CAST, IS and EXISTS; other scripts read whole | Every critic finding has a regression test |

Round 5 suites: 522 model tests, 81 VQ and conflict tests, 95/95 held-out, 30/30 round 2, 31/31 compare,
0 conflicts, validate clean.

Round 4 suites: 519 model tests, 60 VQ and conflict tests, 95/95 held-out, 30/30 round 2, 31/31 compare,
0 conflicts, validate clean.

Token sizes (23 VQs, round 5): card about 90 (all 23 cards 2,100), everything stored 12,250 with sign-off
records 4,950. Round 4 stored 19 VQs in 13,700 (round 2: 14,778; round 3: 14,002); round 5 adds four VQs
and drops the results, unused defaults and descriptions that repeated the question.

Redundancy: of round 2's flags H1-H4 and M1 are resolved, M6/M9 partly; round 4 removed the stated
decisions, near misses and caveats that restated rules or policies, the default period grains, dead joins
and the derived "not for" lines. Still stored twice or more: defaults in the stored YAML (about 300 keys),
owner = verifier = approver on AI-drafted VQs, and the period parameter repeated per VQ.

## What it can't do

- Small-count hiding is local to a VQ. It stops differencing within the VQ (one period of one grain,
  finished periods only, no reuse, no graph fallback), but another VQ or a plain query showing the same
  figures unhidden would defeat it. Real protection belongs in a data-level policy on the source.
- A group with a single row can't be hidden by a second cell; its total may be shown elsewhere.
- Bill-to matching for reps is lenient but bounded: it keeps only rows that facts the rep may see point to.
- A governed step with two measures, or a multi-value member filter, is refused (use SQL).
- A share is of the rows the caller may see.
- A wording is read whole: a new wording that shares an ambiguous phrase with a signed one still asks.
- No caller at all is a trusted system call; an unknown caller is refused.
- Signing keys and the keyring are the platform's: tests make keys on the fly and store none.
- Open from round 3: an unknown hook fails the whole load instead of one finding; a VQ that touches both
  candidates of a rule raises no finding; a member value's existence can be learned from a no-match.
