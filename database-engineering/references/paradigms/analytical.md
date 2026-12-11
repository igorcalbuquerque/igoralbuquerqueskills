# Analytical databases

## Contents
- [Model and strengths](#model-and-strengths) · [Limitations](#limitations) · [Consistency guarantees](#consistency-guarantees) · [Access patterns that fit](#access-patterns-that-fit) · [Access patterns that do not fit](#access-patterns-that-do-not-fit)
- [Design procedure](#design-procedure) · [Failure modes](#failure-modes) · [Validation](#validation) · [Engines covered](#engines-covered) · [Sources](#sources)

## Model and strengths
Columnar engines store each column separately, compress it, and keep summary metadata per block. A query reads only the columns it names and skips blocks whose metadata excludes the filter. Work is spread over many cores or nodes, so scanning and aggregating billions of rows is normal.

Use one when queries read many rows and few columns, writes arrive in batches or streams, and results are aggregates. The physical order of data plays the role that indexes play in a transactional engine.

## Limitations
- **Keys are mostly metadata.** Declared uniqueness is not enforced in ClickHouse, BigQuery or Snowflake standard tables. Declaring a false key can even change results, because an optimizer may use it to remove joins (BigQuery always, Snowflake with `RELY`).
- **Small writes are expensive.** Data lives in immutable blocks, so changing one row rewrites or overlays a block, and many small inserts create many small blocks.
- **Concurrency is for heavy queries, not request traffic.** Managed warehouses queue; a page that issues ten queries per view becomes a cost and latency problem.
- **Transactions are narrower** than in relational engines: coarse locks, or no multi-statement transaction at all.
- **Every query has a price** in bytes, slot time, warehouse time or shared CPU. A bad query is a bill, not only a slow page.

## Consistency guarantees
| Question | ClickHouse | BigQuery | Snowflake |
|---|---|---|---|
| Atomic unit of write | One insert block into one partition | One DML statement or job; multi-statement transactions | One statement; multi-statement transactions |
| Isolation | Snapshot per query; multi-statement transactions experimental | Snapshot isolation in transactions | Read committed, per statement |
| Write conflicts | None detected; versions resolve at merge or read | Standalone DML conflicts by partition; transactions lock the table and fail at once | `UPDATE`, `DELETE`, `MERGE` wait for locks, 12 hours by default |
| Enforced on standard tables | Types, `CHECK` on insert | `REQUIRED` | `NOT NULL`, `CHECK` |
| Retry of an ingest | Deduplicated by block hash or token on replicated tables; off by default on plain `MergeTree` | Exactly once only with stream offsets | Exactly once only with named channel offsets |
| DDL in a transaction | No | Not for permanent objects | Commits the open transaction |

Freshness is a separate property. Async buffers, merges, refresh lag, change streams and result caches each add delay. State the maximum staleness of every published number.

## Access patterns that fit
- Aggregation over a time range with filters on a few dimensions.
- Star-shaped joins from a large fact table to small dimensions.
- Append-only events, change logs and history, with the current state derived from them.
- Bulk transformation, reconciliation and backfill by partition.
- User-facing analytics over pre-aggregated data, mostly in ClickHouse, or through a cache in front of a warehouse.

## Access patterns that do not fit
- System of record for orders, balances or permissions.
- Read by primary key on every application request.
- Read, decide, then write, when correctness depends on locks or unique constraints.
- Queues, sessions and counters updated per event.
- `SELECT *` exports through the query path. Use the bulk export path.

Snowflake hybrid tables enforce keys and lock rows, but their size, throughput and feature limits make them a complement, not a replacement for a transactional database.

## Design procedure
1. **Name the source of truth.** Usually the analytical store is a copy. Define how it is rebuilt from the source and how the two are compared.
2. **Write the grain of each fact table in one sentence**, such as "one row per order line per version". Most wrong totals come from joins that change the grain.
3. **List the queries** with filter, grouping, time range, frequency, latency and cost target. Keep the five that dominate.
4. **Choose the layout from those filters.** Sorting or clustering key: columns in the most selective common filters. Partition: the unit in which data is loaded, replaced and deleted, normally day or month. Never partition by a high-cardinality identifier.
5. **Choose denormalization deliberately.** Copy attributes that must reflect the moment of the event. Join attributes that must reflect the present. Use versioned dimensions when both are needed.
6. **Define change handling.** Either append versions and select the latest, or merge by key from a deduplicated staging table. Decide how deletes arrive; an incremental extract by `updated_at` never sees them.
7. **Define idempotency** for each load: a batch identifier, atomic replacement of a partition, or a key with a version. Assume every batch is delivered twice and some arrive late.
8. **Set exact types and time rules.** Decimal for money, UTC instants for events, a named zone for business days.
9. **Pre-aggregate only after measuring.** Store mergeable states (`sum` and `count`, not `avg`; sketches for distinct counts). Give each rollup a rebuild path.
10. **Put limits on the workload** before opening it to users: per-query bytes, time, memory and concurrency, with separate compute for loads and dashboards.

## Failure modes
- **Fan-out join:** joining a fact to a table with several rows per key multiplies sums. `DISTINCT` hides it and gives a different wrong number. Aggregate each side to the same grain first.
- **Duplicate source rows in a merge:** the matched case may raise an error, but the not-matched case inserts every copy without one.
- **Lost pruning:** a function, cast or subquery on the layout column turns a small scan into a full one. Results stay correct, so only cost reveals it.
- **Update treated as cheap:** per-event updates create a mutation backlog, lock queue or repeated full scans.
- **Incremental model drift:** late rows, deletes and corrected dimensions never reach the rollup. Without reconciliation nobody notices.
- **Watermark gap:** `updated_at > last_max` misses rows committed later with an earlier timestamp. Overlap the window and make the load idempotent.
- **Trigger-style views:** they see new rows only, not changes to joined tables or deletions.
- **Approximate functions in exact reports:** distinct counts and quantiles may be estimates by default in some engines.
- **Mixed time zones:** the session, server or account default decides the day boundary.
- **Cached benchmark:** the second run is free and proves nothing.

## Validation
1. **Reconcile** row count, distinct key count and the sum of each money column against the source, per day, and define the tolerated difference.
2. **Test keys and references** with queries on a schedule, because the engine does not.
3. **Run every load twice**, then with a late batch, a duplicated key and a delete. The result must match a clean rebuild.
4. **Check the grain:** the row count of a join equals the count of its fact table unless expansion is intended.
5. **Prove pruning** with the engine's own numbers (granules, bytes or partitions) with production-sized data and caches off.
6. **Measure cost per run** and multiply by expected frequency before release.
7. **Test under concurrency**, with loads and dashboards running together.
8. **Compare an incremental table with a full recomputation** for a sample of partitions, on a schedule.

## Engines covered
- [ClickHouse](../engines/clickhouse.md): self-managed or cloud; the usual choice of the three for low-latency, user-facing queries, with the most design responsibility. Order, part count and eventual merges are yours to manage.
- [BigQuery](../engines/bigquery.md): no servers; cost follows bytes or slots. Partition filters and byte limits are part of correctness for the budget.
- [Snowflake](../engines/snowflake.md): independent warehouses over shared storage; cost follows running time. Broad SQL and governance, several parts of it only in Enterprise Edition.
- For series data with retention and rollups see [time-series databases](time-series.md).
- [PostgreSQL](../engines/postgresql.md) with partitioning, BRIN and summary tables often covers moderate reporting without a second system.

## Sources
- [ClickHouse: choosing a primary key](https://clickhouse.com/docs/concepts/best-practices/choosing-a-primary-key.md)
- [ClickHouse: transactional support](https://clickhouse.com/docs/concepts/features/operations/insert/transactions.md)
- [ClickHouse: deduplicating inserts on retries](https://clickhouse.com/docs/concepts/features/operations/insert/deduplicating-inserts-on-retries.md)
- [BigQuery: primary and foreign keys](https://docs.cloud.google.com/bigquery/docs/primary-foreign-keys)
- [BigQuery: multi-statement transactions](https://docs.cloud.google.com/bigquery/docs/transactions)
- [BigQuery: Storage Write API (gRPC)](https://docs.cloud.google.com/bigquery/docs/write-api-grpc)
- [Snowflake: constraints](https://docs.snowflake.com/en/sql-reference/constraints-overview.md)
- [Snowflake: transactions](https://docs.snowflake.com/en/sql-reference/transactions.md)
- [Snowflake: hybrid table limitations](https://docs.snowflake.com/en/user-guide/tables-hybrid-limitations.md)
