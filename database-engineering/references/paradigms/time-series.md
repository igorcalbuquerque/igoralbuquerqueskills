# Time-series databases

## Model and strengths
A series is an identity (device, host, metric plus labels) with values that arrive over time. Writes are mostly appends near "now", reads cover a time range and aggregate, and old data loses value. Engines exploit this by partitioning on time, storing columns compressed per series, and expiring whole partitions instead of rows.

Use it when time is in nearly every predicate and data ages out. A table that merely has a `created_at` column is not a time series.

## Limitations
- Updates, point deletes and lookups without a time bound are weak or costly.
- Cross-entity transactions, foreign keys and global uniqueness are limited or absent, depending on the engine.
- Cost follows the number of series and chunks or parts, not only the number of points.
- Physical layout (partition interval, sort key, tags) is chosen early and expensive to change.

## Consistency guarantees
These vary more than in relational engines. Establish four things for the chosen engine:

| Question | TimescaleDB | InfluxDB 3 Core | ClickHouse |
|---|---|---|---|
| Duplicate point | Unique key that includes time, plus `ON CONFLICT` | Identity is table, tag set and timestamp. The docs state that overwrites are **not deterministic**: either version may be kept | Not rejected. `ReplacingMergeTree` removes duplicates at merge time only; use `FINAL` or aggregate at query time |
| Write atomicity | PostgreSQL transactions | Partial writes accepted by default: valid lines are stored and bad ones rejected, unless `accept_partial=false` | Atomic per inserted block, and separately per partition |
| Rollup freshness | Continuous aggregates lag until refreshed, unless real-time mode is on | Depends on your processing task | Incremental materialized views act on each inserted block |
| Expiry | Dropping chunks, when the policy runs | Retention set at database creation, fixed afterwards in Core | TTL applies during merges, not at an exact time |

Event time, ingest time and clock error are separate things. No engine corrects a device with a wrong clock.

## Access patterns that fit
- Range scans with aggregation by bucket and a small set of dimensions.
- Latest value per series within a recent window.
- Dashboards on pre-aggregated rollups, with raw data for drill-down.
- High-rate batched ingest from many producers.
- Retention tiers: raw for days, hourly for months, daily for years.

## Access patterns that do not fit
- Mutable entity state (orders, users, devices). Keep it in a relational or document store and reference its key.
- Event data that needs global uniqueness or exactly-once business effects, such as payments or ledgers.
- Frequent correction of arbitrary old points.
- Filtering mostly by a unique id with no time range.
- Full-text log search as the main query.

## Design procedure
1. Define the series identity and its expected cardinality: the product of distinct tag values **including churn** over the retention period. Ephemeral ids such as containers or sessions dominate this number.
2. Separate identity (tags, sort key) from measurements (fields) and from descriptive metadata (a relational table). Request ids, user ids and free text do not belong in tags for engines that index or sort by tag set.
3. Fix time semantics: event time in UTC, precision, the accepted skew, what happens to future timestamps, and how late data may arrive. Store ingest time too.
4. Define the idempotency key so that a producer retry is harmless: series id, event time, and a sequence number if one series can emit two points in the same tick.
5. List queries as range, step, filter, group and latency. Reject any that lacks a time bound.
6. Choose the partition interval from write volume and query range: recent partitions should fit in memory, and the total count should stay in the hundreds. Choose the sort or segment key from the most common equality filter.
7. Design rollups with mergeable state: store `sum` and `count`, `min`, `max`, and histograms or sketches. Averages and percentiles cannot be merged.
8. Write the lateness contract: the refresh window covers the lateness limit, and raw retention is longer than the refresh window.
9. Set retention per tier, and prove that expiry drops partitions rather than deleting rows.
10. Batch on the client with bounded buffers, and define the behaviour when the database is unavailable: spool, drop or block.

## Failure modes
- **Cardinality explosion:** one new label multiplies series, memory and index size. Alert on series count and on its growth.
- **Too many partitions or tiny inserts:** planning or merge overhead overtakes the work itself.
- **Retention erases rollups:** recomputing an aggregate over a window whose raw data is gone overwrites history with less or nothing.
- **Late data silently excluded:** it arrives after the rollup window closed, so totals differ between raw and rollup.
- **Average of averages:** wrong whenever buckets have different counts.
- **Counter resets:** a restart makes `last - first` negative or too small. Compute increases per step and treat a drop as a reset.
- **Gaps read as zero, or zero read as a gap:** represent missing data explicitly; interpolate only for display.
- **Time zone buckets:** a UTC day is not a local business day, and days with a daylight saving change have 23 or 25 hours.
- **Incomplete last bucket:** the current bucket always looks like a drop. Exclude it or mark it partial.
- **Duplicate points after a retry** double sums while leaving averages plausible, so they go unnoticed.
- **Synchronized producers:** everyone flushing on the minute creates write spikes. Add jitter.

## Validation
- Replay the same batch twice and after a simulated timeout; point count and sums must not change.
- Insert a late point inside and outside the lateness limit, and confirm the documented outcome in raw data and rollup.
- Reconcile each rollup tier with the raw data for a closed window.
- Expire data on a copy, run the rollup refresh, and confirm that historical rollups survive.
- Test buckets across a daylight saving change, a counter reset and a gap.
- Load test with production cardinality and churn, not only with production point rate.
- Confirm through the plan or profile that a typical query reads only the expected partitions.

## Engines covered
- [TimescaleDB](../engines/timescaledb.md): PostgreSQL extension with full SQL, joins and transactions. Choose it when series live beside relational data; watch unique key rules and RLS with compression.
- [InfluxDB](../engines/influxdb.md): purpose-built ingest with line protocol and tags as identity. Core has documented limits on databases, tables and columns; model data as append-only.
- [ClickHouse](../engines/clickhouse.md): columnar analytics engine for very large event volumes and flexible aggregation. Deduplication and expiry are eventual, and inserts must be batched.
- Plain [PostgreSQL](../engines/postgresql.md) range partitioning is often enough for moderate volume with simple retention.

## Sources
- [TimescaleDB: continuous aggregates](https://www.tigerdata.com/docs/learn/continuous-aggregates)
- [TimescaleDB: retention with continuous aggregates](https://www.tigerdata.com/docs/learn/data-lifecycle/data-retention/data-retention-with-continuous-aggregates)
- [TimescaleDB: primary keys, time columns and uniqueness](https://www.tigerdata.com/docs/learn/data-model/primary-keys-time-and-uniqueness)
- [InfluxDB 3 Core: schema design](https://docs.influxdata.com/influxdb3/core/write-data/best-practices/schema-design/)
- [InfluxDB 3 Core: line protocol and duplicate points](https://docs.influxdata.com/influxdb3/core/reference/line-protocol/)
- [InfluxDB 3 Core: data retention](https://docs.influxdata.com/influxdb3/core/reference/internals/data-retention/)
- [InfluxDB 3 Core: databases and limits](https://docs.influxdata.com/influxdb3/core/admin/databases/)
- [InfluxDB 3 Core: v3 write API](https://docs.influxdata.com/influxdb3/core/write-data/http-api/v3-write-lp/)
- [ClickHouse: ReplacingMergeTree](https://clickhouse.com/docs/engines/table-engines/mergetree-family/replacingmergetree)
- [ClickHouse: transactional support](https://clickhouse.com/docs/guides/developer/transactional)
- [ClickHouse: incremental materialized views](https://clickhouse.com/docs/materialized-view/incremental-materialized-view)
- [ClickHouse: TTL](https://clickhouse.com/docs/guides/developer/ttl)
- [Prometheus: histograms and summaries](https://prometheus.io/docs/practices/histograms/)
