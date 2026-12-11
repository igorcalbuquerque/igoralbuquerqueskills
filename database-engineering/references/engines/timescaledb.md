# TimescaleDB

Versions covered: 2.29 to 2.32 (2.32.3 released 2026-12-10; PostgreSQL 16, 17 and 18 only) · Checked: 2026-12-10

A PostgreSQL extension, so everything in [postgresql.md](postgresql.md) applies unless stated here. The vendor is now Tiger Data; "compression" was renamed "columnstore" or "hypercore", and old and new names coexist. "Observed" marks behaviour reproduced on 2.32.3 with PostgreSQL 18.7.

## Contents
- [Fit](#fit) · [Discover first](#discover-first) · [Data modeling and types](#data-modeling-and-types) · [Querying](#querying) · [Indexing](#indexing) · [Consistency and transactions](#consistency-and-transactions) · [Performance](#performance)
- [Schema change and operations](#schema-change-and-operations) · [Limits](#limits) · [Version-dependent features](#version-dependent-features) · [Common mistakes](#common-mistakes) · [Validation](#validation) · [Sources](#sources)

## Fit
Right for append-mostly data with a time (or increasing integer) column, queries bounded by time, rollups and age-based retention, alongside relational data that needs joins and transactions.

Not right when uniqueness must hold without the time column, when tenants must be isolated by RLS on compressed data (not supported), when queries rarely filter on time, or when you need PostgreSQL 19 today. For moderate volume, native range partitioning has fewer restrictions.

**Edition matters.** The columnstore and continuous aggregates exist only in the Community Edition (Tiger Data License), not in the Apache 2 build that some managed PostgreSQL providers ship. The Community license forbids offering it as a service.

## Discover first
Read-only.
```sql
SELECT extversion, current_setting('server_version') FROM pg_extension WHERE extname = 'timescaledb';
SHOW timescaledb.license;   -- 'timescale' = Community, 'apache' = no columnstore or continuous aggregates

SELECT hypertable_name, num_chunks, compression_enabled FROM timescaledb_information.hypertables;
SELECT hypertable_name, column_name, dimension_type, time_interval FROM timescaledb_information.dimensions;
SELECT chunk_name, range_start, range_end, is_compressed
FROM timescaledb_information.chunks WHERE hypertable_name = 'metrics' ORDER BY range_start DESC LIMIT 20;
SELECT pg_size_pretty(hypertable_size('metrics'));

SELECT view_name, materialized_only, compression_enabled FROM timescaledb_information.continuous_aggregates;
-- Policies and their health. A failing job is silent to the application
SELECT job_id, proc_name, hypertable_name, schedule_interval, config FROM timescaledb_information.jobs;
SELECT job_id, last_run_status, last_successful_finish, total_failures FROM timescaledb_information.job_stats;
```

## Data modeling and types
```sql
CREATE TABLE metrics (
  time      timestamptz NOT NULL,
  device_id bigint      NOT NULL,
  value     double precision,
  PRIMARY KEY (device_id, time)
) WITH (
  tsdb.hypertable,
  tsdb.partition_column = 'time',
  tsdb.chunk_interval   = '1 day',
  tsdb.segmentby        = 'device_id',
  tsdb.orderby          = 'time DESC'
);
```
- **`CREATE TABLE ... WITH (tsdb.hypertable)` enables the columnstore and adds a conversion policy by default** (observed: converts after 7 days with the default interval). Add `tsdb.columnstore = false` if you need RLS or plan heavy updates of old rows.
- Every primary key and unique constraint must contain all partitioning columns. `id` alone is rejected, so an event id is unique only together with its time. To deduplicate retries, the producer must resend the same timestamp, or a separate ordinary table must hold the ids.
- Exception worth knowing: a hypertable can be partitioned on a **UUIDv7** column, so `id uuid PRIMARY KEY DEFAULT uuidv7()` with `tsdb.partition_column = 'id'` gives a single-column unique key (observed). Other UUID versions are rejected on insert. `uuidv7()` is built in from PostgreSQL 18.
- Use `timestamptz`, or an integer plus `set_integer_now_func` so that policies know the current time. Validate timestamps on ingest: far-future values create stray chunks that age-based retention will not reach.
- Keep wide descriptive tags in an ordinary table and store the key in the hypertable.
- Foreign keys: hypertable to table and table to hypertable work; hypertable to hypertable is rejected. A table that references a hypertable also makes `drop_chunks` fail (observed), which breaks retention.
- **Chunk interval:** the default is 7 days regardless of volume. The vendor rule is that the indexes of all chunks currently being written fit in 25% of memory. Over 1,000 chunks per hypertable is described as an anti-pattern because planning slows. Changes apply only to new chunks.
- **`segmentby`:** the column you filter by equality most, with many rows per value per chunk. Too many distinct values ruin compression; too few make point lookups decompress more. Set it explicitly: the default is inferred per chunk from statistics or indexes.

## Querying
Parameters are standard PostgreSQL. Always bound `time` in `WHERE`, on the bare column; otherwise every chunk is planned and scanned.
```sql
SELECT time_bucket('1 hour', time) AS bucket, device_id, avg(value), last(value, time)
FROM metrics
WHERE time >= $1 AND time < $2 AND device_id = $3
GROUP BY bucket, device_id ORDER BY bucket;

-- Last value per device, using the key order (device_id, time)
SELECT DISTINCT ON (device_id) device_id, time, value FROM metrics
WHERE time > now() - interval '1 day' ORDER BY device_id, time DESC;

-- Idempotent ingest: the conflict target must include time
INSERT INTO metrics (time, device_id, value)
SELECT * FROM unnest($1::timestamptz[], $2::bigint[], $3::float8[])
ON CONFLICT (device_id, time) DO UPDATE SET value = excluded.value;
```
- `time_bucket` aligns `timestamptz` buckets to **UTC**, not the session time zone. Local days need the third argument: `time_bucket('1 day', time, 'America/Sao_Paulo')`. Week-like buckets align to Monday 2000-01-03; pass `origin` to change that.
- `time_bucket_gapfill` needs both a lower and an upper bound that it can infer from `WHERE`, or explicit `start` and `finish` (observed error: "could not infer start"). Empty buckets return NULL; add `locf()` or `interpolate()` deliberately, because they invent values.
- Use half-open ranges. `BETWEEN` counts boundary rows twice in adjacent windows.
- For bulk upserts, `COPY` into a staging table, then `INSERT ... SELECT ... ON CONFLICT`. `COPY` has no conflict handling.

### Continuous aggregates
```sql
CREATE MATERIALIZED VIEW metrics_hourly WITH (timescaledb.continuous) AS
SELECT time_bucket('1 hour', time) AS bucket, device_id, sum(value) AS total, count(value) AS n
FROM metrics GROUP BY bucket, device_id
WITH NO DATA;
SELECT add_continuous_aggregate_policy('metrics_hourly',
  start_offset => interval '7 days', end_offset => interval '1 hour', schedule_interval => interval '30 minutes');
```
- **Real-time mode is off by default since 2.13.** Recent rows are absent until refreshed. Opt in with `ALTER MATERIALIZED VIEW metrics_hourly SET (timescaledb.materialized_only = false)`, which adds an aggregation over raw data to each query.
- Late data older than `start_offset` never appears. Corrections and backfills need a manual refresh of that window or a second policy with non-overlapping offsets (observed: an old insert was missing until an explicit refresh).
- **Retention and refresh interact destructively.** Dropping raw chunks leaves the aggregate intact, but refreshing a window that covers dropped chunks deletes the matching buckets (observed: 3,003 rows fell to 1,590). Keep `start_offset` shorter than raw retention, and never run `refresh_continuous_aggregate(view, NULL, NULL)` on a table with retention.
- Changes in joined ordinary tables are not tracked, so a renamed device keeps its old label in materialized buckets.
- Do not average averages. Store `sum` and `count`, or Toolkit sketches with `rollup`, and divide at query time. A stacked aggregate's bucket must be a multiple of the lower one; monthly cannot be built on weekly.
- One transaction that modifies 10:00 and 15:00 invalidates every bucket between them. Backfill distant periods in separate transactions.

## Indexing
- Indexes are created per chunk. By default a descending `time` index exists in addition to your key. Set `create_default_indexes` to false in the table options if the key already serves time queries.
- A useful default is `(device_id, time DESC)`: equality column first, then time.
- **`CREATE INDEX CONCURRENTLY` is not supported on hypertables.** Use the following, which locks one chunk at a time:
```sql
CREATE INDEX metrics_value_idx ON metrics (value) WITH (timescaledb.transaction_per_chunk);
SELECT indexrelid::regclass FROM pg_index WHERE NOT indisvalid;  -- must be empty
```
- This form does not support `UNIQUE`. If it fails midway, the root index is marked invalid and some chunks lack it: drop and recreate. `DROP INDEX CONCURRENTLY` also fails on hypertables (observed).
- In columnstore chunks, pruning comes from `segmentby`, from min/max metadata on `orderby`, and from sparse (min/max and bloom) indexes set through `timescaledb.sparse_index`. Filters on other columns decompress batches.
- `enable_chunk_skipping('metrics', 'col')` can exclude chunks by a correlated non-time column. It requires `timescaledb.enable_chunk_skipping = on`, which is off by default.

## Consistency and transactions
Isolation, locks and retryable errors are those of PostgreSQL. Differences:

- Upgrade past 2.31 if concurrent `UPDATE` or `DELETE` runs on hypertables: 2.32.0 fixed rows being silently skipped under READ COMMITTED.
- `INSERT`, `UPDATE`, `DELETE` and upsert work on columnstore chunks, but matching batches are decompressed first. A statement over 100,000 tuples fails with "tuple decompression limit exceeded". Narrow by `segmentby` and time before raising `timescaledb.max_tuples_decompressed_per_dml_transaction`.
- `convert_to_columnstore` holds `EXCLUSIVE` on the chunk (reads pass, writes wait), then `ACCESS EXCLUSIVE` until commit. It also contends with backfills, so pause the policy with `alter_job(job_id, scheduled => false)` while backfilling.
- `refresh_continuous_aggregate` cannot run in a transaction block. The aggregate is therefore never transactionally consistent with the raw insert.
- Creating chunks takes heavier locks than inserting. Many writers crossing a chunk boundary together may queue briefly.

## Performance
```sql
EXPLAIN (ANALYZE, BUFFERS) SELECT ...;  -- executes the statement
```
Read it for: the number of chunks in the plan and `Chunks excluded during startup`; `ColumnarScan` and `VectorAgg` (the fast paths); whether `segmentby` columns appear as `Index Cond` on the compressed chunk, as opposed to `Rows Removed by Filter`; and planning time close to execution time, which means too many chunks.

Levers, in usual order: a time bound; chunk interval; `segmentby` and `orderby`; a continuous aggregate for repeated dashboards; batched inserts or `COPY`. Exact `count(*)` over history is expensive; use `approximate_row_count('metrics')` for display, which depends on statistics (observed: 0 until `ANALYZE` ran). Run `ANALYZE` after a bulk load.

## Schema change and operations
| Change on a hypertable with columnstore | Result |
|---|---|
| `ADD COLUMN` nullable, or with a constant default | Works |
| `ADD COLUMN` with a volatile default, or `NOT NULL` without default | Rejected (observed) |
| Rename or drop a column, add a `CHECK` | Works, except dropping `segmentby` or `orderby` columns |
| `ALTER COLUMN TYPE` | Rejected while any chunk is converted: convert back, alter, reconvert |
| `ENABLE ROW LEVEL SECURITY` | Rejected while the columnstore is enabled |
| `set_chunk_time_interval` | Affects future chunks only |
| New `segmentby` or `orderby` | Applies to chunks converted later; existing ones need reconversion |

**Tenancy.** A table with RLS cannot enable the columnstore and cannot be the source of a continuous aggregate (both observed). With compressed multi-tenant data, enforce tenancy through a database or schema per tenant, or through security-barrier views or functions with no direct table access, and test it. Tenant predicates written by hand in application code are not a boundary.

**Retention.** Use `add_retention_policy('metrics', drop_after => interval '90 days')` or `drop_chunks`, not mass `DELETE`. A chunk is dropped only when its whole range is older than the limit, so rows live up to one chunk interval longer. Dropping needs an exclusive lock and waits for readers. It is irreversible: check with `show_chunks('metrics', older_than => interval '90 days')` first.

**Upgrades.**
- TimescaleDB 2.32.3 does not support PostgreSQL 19. 2.28 was the last line for PostgreSQL 15. Upgrade the extension first, then PostgreSQL.
- PostgreSQL 16.16, 17.12 and 18.7 need TimescaleDB 2.32.1 or later. On older versions every scheduled job fails, so policies stop without an application error.
- 2.25 removed the pre-2.7 continuous aggregate format and blocks the upgrade while any remain.
- Run `ALTER EXTENSION timescaledb UPDATE` as the first command in a fresh `psql -X` session.

**Backup.** Physical backups work as for PostgreSQL. For logical dumps use the same extension version on both sides, call `timescaledb_pre_restore()` before and `timescaledb_post_restore()` after, and do not use `pg_restore -j`. Dumping a single hypertable with `-t` omits the catalog needed to recreate it.

Chunks multiply locks: raise `max_locks_per_transaction` if you see "out of shared memory". Size `timescaledb.max_background_workers` for the number of databases plus concurrent jobs.

## Limits
| Item | Limit |
|---|---|
| PostgreSQL versions (2.32) | 16, 17, 18 |
| Unique and primary keys | Must include every partitioning column |
| Tuples decompressed per DML transaction | 100,000 by default, configurable |
| Chunks per hypertable | No documented hard limit; over 1,000 discouraged |
| Not supported | Hypertable to hypertable foreign keys, concurrent index builds, table inheritance, RLS with columnstore, row triggers with transition tables, triggers on continuous aggregates |

## Version-dependent features
| Feature | Since/changed in | Note |
|---|---|---|
| Real-time aggregates off by default | 2.13 | On before |
| Continuous aggregate joins: `LEFT`, `LATERAL`, several tables | 2.16 | |
| PostgreSQL 18 support; `CREATE TABLE ... WITH` creates a columnstore policy automatically | 2.23 | Check `jobs` after creating tables |
| Old continuous aggregate format removed | 2.25 | Migrate on 2.24 or earlier |
| `ALTER MATERIALIZED VIEW ... ADD COLUMN` for a new aggregate | 2.28 | Avoids recreating the view |
| PostgreSQL 15 dropped | 2.29 | |
| `DeferredChunkAppend` for fast `LIMIT` and last-point queries | 2.30 | Upgrade to 2.30.1+ for wrong-result fixes |
| `move_to_columnstore()`, conversion without blocking DML | 2.31 | Listed in release notes; no reference page found |
| Adaptive integer compression by default; scheduler runs as database owner | 2.32 | Loader change needs a PostgreSQL restart |

## Common mistakes
- `PRIMARY KEY (id)` on an event table -> creation fails, or `(id, time)` is wrongly assumed to make `id` unique -> decide identity before choosing a hypertable.
- Following an older tutorial with `CREATE TABLE ... WITH` -> unexpected or duplicate columnstore policy (created automatically since 2.23) -> inspect `timescaledb_information.jobs` after creation.
- Dashboard on a continuous aggregate "missing" the last hour -> `materialized_only` is true -> enable real-time mode or document the lag.
- Full-range refresh after retention ran -> historical rollups deleted -> bound every refresh.
- Daily buckets without a time zone -> local days split at UTC midnight -> pass the zone.
- High-cardinality `segmentby` such as a request id -> poor compression -> use a column with many rows per chunk.
- Tiny chunk interval -> thousands of chunks, slow planning, lock exhaustion -> size by index memory.
- Assuming policies run -> disk fills or rollups go stale -> alert on `job_stats`.

## Validation
- **Partition pruning:** `EXPLAIN` of each production query touches only the expected chunks.
- **Aggregates:** compare each rollup with the same aggregation on raw data for a closed window, and again after inserting a late row and refreshing.
- **Retention:** on a copy, run `drop_chunks` and then the refresh policy, and assert that the historical rollup row count is unchanged.
- **Idempotency:** replay the same batch, including rows in converted chunks; counts and values stay equal.
- **Columnstore:** check before and after sizes with `hypertable_columnstore_stats('metrics')`, and re-run point lookups and updates on converted chunks.
- **Jobs:** every policy has a recent `last_successful_finish` after each upgrade.

## Sources
- [Releases](https://api.github.com/repos/timescale/timescaledb/releases?per_page=8)
- [Changelog](https://raw.githubusercontent.com/timescale/timescaledb/main/CHANGELOG.md)
- [Tiger Data documentation, full text](https://www.tigerdata.com/docs/llms-full.txt)
- [Compare TimescaleDB editions](https://www.tigerdata.com/docs/get-started/choose-your-path/timescaledb-editions)
- [Primary keys, time columns and uniqueness](https://www.tigerdata.com/docs/learn/data-model/primary-keys-time-and-uniqueness)
- [Constraints on hypertables](https://www.tigerdata.com/docs/build/performance-optimization/ensure-data-integrity-with-constraints)
- [Improve hypertable and query performance](https://www.tigerdata.com/docs/build/performance-optimization/improve-hypertable-performance)
- [Alter and update table schemas](https://www.tigerdata.com/docs/build/performance-optimization/alter-update-table-schema)
- [CREATE INDEX, transaction per chunk](https://www.tigerdata.com/docs/reference/timescaledb/hypertables/create_index)
- [Set up hypercore](https://www.tigerdata.com/docs/build/columnar-storage/setup-hypercore)
- [ALTER TABLE for hypercore](https://www.tigerdata.com/docs/reference/timescaledb/hypercore/alter_table)
- [convert_to_columnstore](https://www.tigerdata.com/docs/reference/timescaledb/hypercore/convert_to_columnstore)
- [Understand continuous aggregates](https://www.tigerdata.com/docs/learn/continuous-aggregates)
- [Hierarchical continuous aggregates](https://www.tigerdata.com/docs/learn/continuous-aggregates/hierarchical-continuous-aggregates)
- [Refresh policies](https://www.tigerdata.com/docs/build/continuous-aggregates/refresh-policies)
- [Retention with continuous aggregates](https://www.tigerdata.com/docs/learn/data-lifecycle/data-retention/data-retention-with-continuous-aggregates)
- [time_bucket](https://www.tigerdata.com/docs/reference/timescaledb/hyperfunctions/time-series-utilities/time_bucket)
- [time_bucket_gapfill](https://www.tigerdata.com/docs/reference/timescaledb/hyperfunctions/time_bucket_gapfill/time_bucket_gapfill)
- [Upsert data](https://www.tigerdata.com/docs/build/data-management/write-data/upsert)
- [Upgrade PostgreSQL, support matrix](https://www.tigerdata.com/docs/deploy/self-hosted/upgrades/upgrade-pg)
- [Logical backup](https://www.tigerdata.com/docs/deploy/self-hosted/backup-and-restore/logical-backup)
