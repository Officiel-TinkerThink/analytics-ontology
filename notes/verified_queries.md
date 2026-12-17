# Verified queries: format, test rounds, limits

A verified query (VQ) is a signed question with the exact query that answers it. Agents search VQs before
they build a query. Each VQ is a node in the ontology graph, linked both ways to every measure, dimension,
rule and policy it touches. Classes: `canonical-model/canonical_model/verified.py`; runtime and agent loop:
`analytics-ontology-instance/vq_runtime.py`; source security: `analytics-ontology-instance/secure_sql.py`.
All data is synthetic.

## Format

One question and exactly one body: `semantic_query` (governed measures by dimensions), `sql` (one text per
dialect) or `steps` (named steps, each governed, SQL over earlier steps, or a reuse of another VQ). Around
the body: `paraphrases` (search only, unsigned), `parameters` (period, date, member, number, limit, boolean,
text; a period accepts every finished span unless it lists grains), `result` (names, member or meaning),
`not_for` (phrase, reason, then redirect / ask / refuse), `decisions` (only where the parts can't show the
meaning), `caveats`, `golden` rows, `verification` and `stewardship`. The only SQL hook is
`{{filter:<param>:<column>}}`; row filters and masks are applied at run time, never written in.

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

Round 4 suites: 519 model tests, 60 VQ and conflict tests, 95/95 held-out, 30/30 round 2, 31/31 compare,
0 conflicts, validate clean.

Token sizes (19 VQs): search hit about 25, card about 100 (19 served cards 1,950), usage of net sales over
10 VQs 440, everything stored 13,700 (round 2: 14,778; round 3: 14,002), of which sign-off records 5,300.

Redundancy: of round 2's flags H1-H4 and M1 are resolved, M6/M9 partly; round 4 removed the stated
decisions, near misses and caveats that restated rules or policies, the default period grains, dead joins
and the derived "not for" lines. Still stored twice or more: defaults in the stored YAML (about 300 keys),
owner = verifier = approver on AI-drafted VQs, and the period parameter repeated per VQ.

## What it can't do

- Not one VQ: a grouping or time grain the caller chooses, small-count suppression, a multi-part answer, a
  data-dependent pivot.
- Row filters work on physical tables, so a bill-to view can drop rows a rep sees through ship-to.
- A governed step with two measures, or a multi-value member filter, is refused (use SQL).
- The content hash shows tampering; it is not a cryptographic signature.
- A share is of the rows the caller may see.
- A paraphrase asks for the meaning; only the signed question answers straight away.
- No caller at all is a trusted system call; an unknown caller is refused.
- Open from round 3: an unknown hook fails the whole load instead of one finding; a VQ that touches both
  candidates of a rule raises no finding; a member value's existence can be learned from a no-match.
