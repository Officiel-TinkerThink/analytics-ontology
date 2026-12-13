# Plain-words glossary: data engineering, warehouse modelling, physical storage

Examples use a drug distributor (orders, order lines, products, customers, distribution centres, inventory).
Class names in CAM are in `code`.

## Dimensional modelling (Kimball) — dimensional.py
- **Dimensional modelling**: designing analytical tables as facts (measurements) surrounded by dimensions (descriptions),
  so questions like "net sales by product category by month" are simple joins. Steps: pick the business process, declare
  the grain, choose the dimensions, choose the measures.
- **Star schema**: one fact table in the middle, dimension tables around it, joined by keys.
- **Grain** (`TableGrain`): what exactly one row means. "One row per order line." Everything else follows from it; two
  rows with the same grain columns is a bug (checked by `uniqueness_sql`).
- **Fact table** (`FactTable`, a role): stores measurements of a business process. Kinds:
  - **transaction fact**: one row per event (an order line).
  - **periodic snapshot**: one row per thing per period (stock on hand per product per DC per day).
  - **accumulating snapshot**: one row per process instance, updated as it passes milestones (an order: ordered, picked,
    shipped, delivered dates). Needs milestone date columns.
  - **factless fact**: records that something happened or was eligible, with no number (a promotion was active).
- **Measure / fact**: a number in a fact table (quantity, net_amount). **Additive** measures can be summed across every
  dimension; **semi-additive** ones not across time (stock on hand: sum across DCs, not across days); **non-additive**
  ones never (a unit price, a ratio).
- **Dimension table** (`DimensionTable`, a role): describes who/what/where/when (product, customer, date), one row per
  member or per version.
- **Surrogate key**: a warehouse-made integer key per dimension row (product_key). **Natural (business) key**: the
  source's key (product_id). **Durable key**: stays the same across versions of one member (SCD 7).
- **Conformed dimension**: one dimension shared with the same keys and meaning by every mart (dim_date, dim_product), so
  sales and inventory can be compared. In the semantic layer it corresponds to a shared entity.
- **Role-playing dimension**: one dimension used several times by a fact under different names (dim_customer as ship_to
  and bill_to; dim_date as order date and ship date).
- **Junk dimension**: a small dimension collecting low-cardinality flags (is_rush, payment_type) instead of many columns.
- **Degenerate dimension**: a dimension key with no table, kept on the fact (order_number).
- **Mini-dimension**: rapidly changing attributes split out (customer credit band), so the main dimension does not explode.
- **Outrigger**: a dimension referenced by another dimension (product -> manufacturer).
- **Shrunken dimension**: a subset of a dimension's rows/columns at a coarser grain (dim_month from dim_date), used by
  aggregates.
- **SCD (slowly changing dimension)**: how a dimension handles changes. Type 0 never change; 1 overwrite (no history);
  2 add a new row per version with valid_from/valid_to (full history); 3 keep the previous value in an extra column;
  4 move fast-changing attributes to a mini-dimension; 5 = 4 + current mini key on the base; 6 = 1+2+3 combined;
  7 = type 2 rows plus a durable key for "as is now" reporting. `SCDColumns` names the implementing columns.
- **Bridge table** (`BridgeTable`): resolves many-to-many (one customer has several sales reps), optionally with a
  **weighting factor** so allocated amounts add up to 100%.
- **Aggregate table** (`AggregateTable`): a fact pre-summarised at a coarser grain (monthly sales by product). Must be
  derived mechanically from the base fact (see Derived artifact).
- **Bus matrix** (`BusMatrix`): a grid of business processes (rows) vs conformed dimensions (columns): the warehouse plan.
- **Data mart** (`DataMart`): the slice of the warehouse for one business area (sales, supply chain).
- **Data Vault**: an alternative layer of hubs (business keys), links (relationships) and satellites (history of
  attributes), usually under the marts.
- **Inmon / 3NF warehouse**: a normalized enterprise model feeding marts. **One big table**: wide denormalized tables.

## Warehouse architecture and layers
- **Data warehouse**: a database built for analysis (Snowflake, BigQuery, Redshift). **Data lake**: files in object
  storage. **Lakehouse**: warehouse behaviour (transactions, SQL, governance) on open table formats in object storage.
- **Layers** (`WarehouseLayer`, `LayerKind`): raw (as landed) -> staging (cleaned 1:1 copies: renamed, cast,
  deduplicated) -> intermediate (reusable joins/logic) -> marts (business-facing facts and dimensions). The read rule
  "each layer reads only the layer before" is checked (ENG03).
- **Medallion**: Databricks naming of the same flow: bronze (raw), silver (cleaned/conformed), gold (business-ready).

## Relations and relation kinds — physical.py (`RelationKind`, derived)
- **Relation**: anything with rows and columns you can SELECT from. **Dataset** (role): a relation that lives outside one
  query and can carry contracts and bindings. A **CTE** (WITH clause) is query-local and is never a Dataset.
- **warehouse table / mart table**: an ordinary stored table, outside / inside the mart layer.
- **view**: a saved query, run every time it is read (always current, costs compute on each read).
- **materialized view**: a saved query whose result is stored and refreshed by the engine (fast reads, some staleness).
- **dynamic table**: a materialized view the engine keeps within a target lag (Snowflake TARGET_LAG).
- **external table**: files outside the engine (S3, GCS) read in place.
- **source table**: a raw landing table declared as a project input (dbt source).
- **snapshot (dbt)**: a table that records every version of a source row over time (SCD2). Not the same as a BigQuery
  "table snapshot", which is a read-only clone.
- **seed**: a small CSV kept in the repository and loaded as a table (list of distribution centres).
- **incremental model**: built once, then each run only processes new or changed rows.
- **ephemeral model**: never stored; pasted into downstream models as a CTE.

## Physical storage — physical.py (`StorageLayout`)
- **Row vs columnar storage**: row stores keep a whole row together (fast single-row writes, OLTP); columnar stores keep
  each column together (fast scans and aggregates, analytics). **Hybrid** mixes both. Affects cost/speed, not meaning.
- **File formats**: Parquet and ORC (columnar, compressed), Avro (row-based, schema travels with data, common in
  streaming), CSV/TSV (plain text), JSON lines (one JSON object per line).
- **Table formats**: Delta Lake, Apache Iceberg, Apache Hudi: a metadata layer over Parquet files that adds transactions,
  schema evolution, time travel and safe concurrent writes.
- **Partitioning**: splitting a table into parts by a column (one partition per day) so queries skip irrelevant parts.
- **Clustering / sort keys**: ordering data inside storage by columns often filtered on, so fewer blocks are read.
- **Distribution**: how rows are spread across nodes in an MPP engine (by key, even, all copies).
- **Compression / encoding**: making stored data smaller (zstd, snappy; az64 column encodings).
- **Retention**: how long data or old versions are kept (time travel 7 days; delete after 7 years).
- **Constraints**: primary key (unique row identifier), foreign key (points at another table's key), unique, check
  (a rule each row must satisfy), not null. **Enforced** vs **RELY** (declared but trusted by the optimizer, not enforced).
- **Generated column**: computed by the engine from other columns (stored on write or computed on read). **Identity
  column**: an auto-incrementing number.
- **Clone**: a copy of a table, zero-copy (shares storage until changed), shallow (metadata only) or deep.
- **Catalog / metastore** (`MetadataCatalog`): the service engines use to find tables (Glue, Unity, Iceberg REST); a
  **discovery catalog** (DataHub, Atlan) is where people search and govern. **Namespace**: database/schema (catalog/
  schema in Unity, dataset in BigQuery).

## Data engineering — engineering.py
- **Source system** (`SourceSystem`): an operational system outside the warehouse (ERP, WMS).
- **Ingestion / EL** (`Ingestion`): copying data from a source into landing tables. Methods:
  - **batch** (full or incremental by a cursor column such as updated_at),
  - **CDC (change data capture)**: copying only changes; **log-based** reads the database's change log (WAL/binlog, via
    Debezium) and sees deletes; **query-based** polls with a timestamp and misses hard deletes,
  - **streaming** (Kafka topics), **file drops** (files arriving in a bucket), **APIs**, via **connectors** (Fivetran,
    Airbyte).
- **Write disposition**: append (keep every row), merge/upsert (keep latest per key), replace (overwrite).
- **Transformation** (`TransformationModel`): SQL or Python that builds one dataset from others (a dbt model).
- **Materialization**: how a model's result is stored: view, table, incremental, ephemeral, materialized view, dynamic
  table. **Incremental strategies**: append (just add), merge (upsert on a unique key), delete+insert, insert_overwrite
  (replace partitions), microbatch (process independent time batches).
- **Unique key**: columns that identify a row for merge/delete+insert. **on_schema_change**: what an incremental model
  does when its columns change (ignore, fail, append new columns, sync all).
- **Idempotent**: running again with the same input gives the same result (merge is, append is not). Needed for safe
  retries and backfills.
- **Backfill**: rebuilding history in slices (one day at a time from 2024-01-01). **Full refresh**: rebuild from scratch.
- **Exposure** (`Exposure`): a downstream use (dashboard, ML model, agent) declared so you know what breaks.
- **Pipeline / DAG** (`Pipeline`): steps with dependencies and no cycles (Directed Acyclic Graph), run on a schedule
  (cron), on an event (file arrived), or when upstream assets update (asset trigger). Airflow is task-centric; Dagster is
  asset-centric (you declare the data assets, the order follows lineage).
- **Sensor** (`WaitFor`): a step that waits until something is true (sources fresh, file arrived).
- **Trigger rule**: when a task runs given its upstream results (all succeeded, one failed ...).
- **Environment** (`Environment`): where the project runs: development, CI, staging, production. **Defer**: in CI, read
  unchanged models from production instead of rebuilding them (slim CI). **Write-audit-publish**: build to a hidden place,
  test, then swap in.
- **Schema evolution**: how structure changes are handled; **backward compatible** = old readers still work (adding a
  nullable column), **breaking** = dropping or renaming a column.
- **Lineage**: where data comes from and goes to; table level or column level. **OpenLineage**: the open standard for
  lineage events; names every dataset and job by namespace + name (`LineageIdentity`).
- **Asset**: a named piece of data a project produces or declares (table, model, file).

## Quality and promises
- **Data quality check / test** (KNOWLEDGE's `QualityCheck`): a rule the data must pass (not null, unique, accepted
  values, relationships, freshness, completeness, row count, custom SQL).
- **Freshness**: is the data recent enough? "The newest order is at most 2 hours old." Checked on a timestamp column.
- **Completeness**: is everything that should be there actually there? "Every DC sent yesterday's stock file; 99.9% of
  orders have a customer." A table can be fresh but incomplete.
- **Quality dimensions** (`QualityDimension`): freshness, completeness, validity, uniqueness, consistency, accuracy,
  volume, schema.
- **Shift left**: run checks as early ("left") in the flow as possible (source contract, ingestion, staging) instead of
  only at the end (marts, dashboards), because problems are cheaper to catch before they spread. `CheckStage` orders the
  stages: source_contract < ingestion < staging < transform < mart < serving.
- **Blocking check / circuit breaker**: a failed check stops downstream steps so bad data is not published.
- **Criticality**: how much harm bad or late data does (critical, high, medium, low). Critical data must have blocking
  freshness and completeness checks.
- **Data contract** (`DataContract`): a producer's promise to consumers about a dataset's schema, quality and service
  levels (ODCS).
- **SLA / SLO** (`ServiceLevel`): a promise such as "fact_order_line is available by 06:00 Jakarta time" or "at most 2
  hours stale".

## Derived physical artifacts — engineering.py (`DerivedArtifact`)
- **Canonical model / concept**: the one governed definition (the measure net_sales on the order_lines semantic model,
  bound to fact_order_line). Agents always resolve a concept to it.
- **Derived artifact**: a copy kept only for speed or cost, always pointing back (`derived_from`) to the canonical object:
  - **rollup / aggregate table**: pre-summed numbers at a coarser grain (monthly net sales by product),
  - **materialized view used as a cache**, **pre-aggregation** (Cube/LookML rollups the semantic layer routes to),
  - **cache** (a BI or serving engine's stored results), **extract** (a copy exported to Tableau/Power BI or a bucket).
- **Derivation spec**: exactly how the copy is computed: grain, dimensions kept, canonical measures, filters.
- **Refresh policy**: when the copy is recomputed (scheduled, on upstream change, within a max staleness).
- **Source consistency**: proof the copy agrees with the source: at most N hours behind, totals reconcile within a
  tolerance.
- **Aggregate awareness**: the query planner answering from a smaller copy when it can give the same answer
  (`derivation_covers` says if a copy has the needed measures, dimensions and time grain; weeks do not roll up to months).
- **Non-derived duplicate**: a second table that re-defines a canonical concept without declaring how it derives from
  it. Not allowed: it must be declared as a derived artifact or deprecated (`duplicate_of`, check DRV04).
