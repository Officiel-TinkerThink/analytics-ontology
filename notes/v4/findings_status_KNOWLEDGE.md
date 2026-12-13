# KNOWLEDGE finding status, CAM v4 (written by COHERENCE on KNOWLEDGE's behalf; KNOWLEDGE's own write was refused)

Source: KNOWLEDGE's final status as relayed by the lead. Ids from /root/rounds/r3/critic_semantic.md (M3),
critic_layers.md (L3) and critic_design.md (D3).

| id | status | note |
|---|---|---|
| M3-04 | fixed | `knowledge.resolve_in_catalog` reads disambiguation rules, glossary and stewardship first; facade delegates (COHERENCE) |
| M3-10 | fixed | ranked lineage sees grain (dimensional roles, snapshot flag), layer (WarehouseLayer listing) and annotated lifecycle |
| M3-13 | partly | singular/plural and exact-word forms only; full phrase normalisation left to the agent (lead decision 9) |
| M3-14 | partly | `Resolution` has answer, clarify, statement, governed, access, `provenance_fields()`; facade DTO mapping is COHERENCE's (done in v4: answer, clarify, statement, via_rule, owner, lifecycle, access) |
| M3-20 | fixed | undeclared session variables in `AccessPolicy.condition` reported (ACC01) |
| L3-05 | fixed | "which tables serve this grain" wired: grain from Fact/Aggregate/Dimension roles, one lattice (types.grain_relation) |
| L3-06 | fixed | access applied at answer time: row filters bound (deny_all -> FALSE), masks with family fit, sql_only, member grants |
| L3-14 | fixed | grain_match uses types.grain_relation; exact preferred over rollup; semi-additive snapshot is not a rollup |
| L3-16 | fixed | approvals pinned to version/hash; stale or withdrawn approvals demote certified (TRU01, TRU02) |
| L3-17 | fixed | glossary and disambiguation integrity: GLO01, GLO02, DIS01, DIS02 |
| L3-18 | fixed | critical-data rule is a finding, drafts load (with COHERENCE's ENG15) |
| L3-24 | partly | eval gate: per-case regression; repeats/variance for non-deterministic runs recorded as open |
| L3-26 | fixed | masking: output family, fit check, weak hash flagged (ACC01), salt checked with engines.looks_like_secret_value |
| L3-27 | fixed | row-filter combination stated: AND (`row_filter_combine="and"`) |
| L3-28 | fixed | API drift items in knowledge/governance |
| L3-29 | fixed | teaching docstrings / AI fill-in guidance |
| D3-01 | fixed | grain matching in fallback resolution runs |
| D3-02 | fixed | one identity: the relation (decision 1); copies excluded from candidates |
| D3-05 | fixed | knowledge's own roll-up table removed; uses TimeUnit.rolls_up_to -> types.rolls_up_to |
| D3-06 | fixed | freshness: one home, Stewardship.freshness (`stewardship.freshness_of`) |
| D3-07 | partly -> fixed with COHERENCE | one lineage graph: `knowledge.lineage_graph` starts from `Catalog.lineage_graph()`; COHERENCE added copy (derived_from -> materialized_as) and semantic-model (source relation -> model) edges in v4, so KNOWLEDGE's graph is now a view plus stored-edge kinds |
| D3-13 | fixed | knowledge decision rows corrected to match code |
