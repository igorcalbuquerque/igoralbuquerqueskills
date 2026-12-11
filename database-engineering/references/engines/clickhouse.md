# ClickHouse

Versions covered: 26.11 (stable) and 26.8 (LTS), with notes back to 25.x · Checked: 2026-12-10

Behaviour marked "tested" was run on a 26.11.16 server with default settings. Supported with security fixes at check time: 26.11, 26.10, 26.9, 26.8, 26.3. Several defaults changed during 2026 (async inserts, deduplication, joins), so read the version and the `compatibility` setting before trusting any memory of a default.

## Contents
- [Fit](#fit) · [Discover first](#discover-first) · [Data modeling and types](#data-modeling-and-types) · [Querying](#querying) · [Indexing](#indexing) · [Consistency and transactions](#consistency-and-transactions) · [Performance](#performance)
- [Schema change and operations](#schema-change-and-operations) · [Limits](#limits) · [Version-dependent features](#version-dependent-features) · [Common mistakes](#common-mistakes) · [Validation](#validation) · [Sources](#sources)

## Fit
Right for append-heavy event, log, metric and fact data scanned and aggregated over few columns, with a known dominant filter, including user-facing analytics.

Wrong as a system of record that needs unique constraints, foreign keys, multi-statement transactions or frequent single-row writes. Point lookups work only through the sorting key and still read at least one granule (8192 rows by default). Keep the OLTP store as the source of truth and replicate changes in.

## Discover first
All read-only. `system.tables` schema columns require `SHOW COLUMNS` on the table since 26.11, so empty metadata can be a privilege problem.

```sql
SELECT version(), serverTimezone();
SELECT name, value FROM system.settings WHERE changed;           -- session/profile overrides, including compatibility
SELECT name, value FROM system.merge_tree_settings WHERE changed;
SHOW CREATE TABLE db.events;                                      -- engine, ORDER BY, PARTITION BY, TTL, projections, indexes
SELECT name, engine, partition_key, sorting_key, primary_key, total_rows, formatReadableSize(total_bytes)
FROM system.tables WHERE database = {db:String};
SELECT partition, count() AS parts, sum(rows) AS rows FROM system.parts
WHERE active AND database = {db:String} AND table = {t:String} GROUP BY partition ORDER BY parts DESC LIMIT 20;
SELECT name, type, compression_codec, formatReadableSize(data_compressed_bytes) FROM system.columns
WHERE database = {db:String} AND table = {t:String} ORDER BY data_compressed_bytes DESC;
SELECT mutation_id, command, parts_to_do, latest_fail_reason FROM system.mutations WHERE NOT is_done;
SELECT table, is_readonly, absolute_delay FROM system.replicas;   -- also system.data_skipping_indices
```

The engine prefix tells you the deployment: `Replicated*` is self-managed replication, `Shared*` is ClickHouse Cloud.

## Data modeling and types
| Concern | Guidance and trap |
|---|---|
| Physical order | `ORDER BY` is the main design decision. `PRIMARY KEY` defaults to it and may only be a prefix of it. Neither enforces uniqueness. |
| Key column order | Columns most used in filters first; among those, lower cardinality before higher, so later key columns still prune and compression improves. |
| Money | `Decimal(P, S)`. Tested: an unsuffixed literal `1.1` is `Float64`; `avg()` over a Decimal returns `Float64`; Decimal division keeps the dividend scale and truncates (`1.00 / 3` is `0.33`); converting `'1.005'` to scale 2 gives `1.00` without error. `sum` of `Decimal32` widens to precision 38. |
| Integer overflow | `toUInt8(300)` returns `44` silently. Use `accurateCast` or `accurateCastOrNull` at trust boundaries. |
| Time | `DateTime` covers 1970 to 2106 at one-second precision; `DateTime64(3, 'UTC')` for fractions and wider range. Out-of-range input clamps silently: `toDate('2300-01-01')` gives `2149-06-06` (tested). The timezone is column metadata, not per value; without it, parsing and display use the server or session timezone. |
| UUID | UUIDs sort by their second half for historical reasons, so a raw UUIDv7 key column prunes badly by time. Lead with a real time column or `UUIDv7ToDateTime(id)`. |
| NULL | `Nullable` stores an extra mask file and the docs say it almost always costs performance. Prefer a default when "unknown" and "default" mean the same; keep `Nullable` when the difference is real. Nullable sorting or partition keys are rejected unless `allow_nullable_key = 1`. |
| Absent rows | Unmatched outer-join columns are filled with type defaults (0, ''), not NULL, because `join_use_nulls = 0`. `sum` and `max` over zero rows return 0, not NULL. |
| Strings | Comparison is case-sensitive and bytewise. `LowCardinality(String)` suits repetitive values; Cloud guidance is at most about 10k distinct values. |
| Constraints | `CHECK` is evaluated on insert. There is no foreign key and no GA unique constraint (`UNIQUE KEY` is experimental). |

Partitioning is for data lifecycle (drop, move, TTL), not the first query accelerator. Parts never merge across partitions, so keep partition cardinality low, usually month or day. One insert that touches more than 100 partitions fails with code 252.

| Engine | On merge, rows with the same `ORDER BY` value | Read correctly with |
|---|---|---|
| `MergeTree` | are all kept | plain read |
| `ReplacingMergeTree(ver, is_deleted)` | keep highest `ver`; ties or no `ver` keep last inserted | `FINAL` or `argMax(col, ver)` |
| `SummingMergeTree` | numeric non-key columns summed | `sum() ... GROUP BY key` |
| `AggregatingMergeTree` | aggregate states merged | `xxxMerge()` over `xxxState()` columns |
| `CollapsingMergeTree(sign)` | +1/-1 pairs cancelled | `sum(x * sign)` with `HAVING sum(sign) > 0` |
| `CoalescingMergeTree` | latest non-NULL per column; needs Nullable non-key columns | `FINAL` |

Merges happen at an unknown time, possibly never for a given pair of parts. For every engine except plain `MergeTree`, a query that assumes merged data is wrong. Duplicates in different partitions are never merged, so a replacing key whose partition value can change leaves permanent duplicates on disk.

```sql
CREATE TABLE orders_current (
  tenant_id UInt32,
  order_id  UInt64,
  status    LowCardinality(String),
  amount    Decimal(18, 2),
  version   UInt64,                  -- monotonic, from the source system
  deleted   UInt8 DEFAULT 0
) ENGINE = ReplacingMergeTree(version, deleted)
ORDER BY (tenant_id, order_id);
```

## Querying
- **Parameters** are typed and server-side: `WHERE tenant_id = {tenant:UInt32}`. Over HTTP send them as `param_tenant=42`; drivers expose a parameters map. Identifiers use `{t:Identifier}`. Session settings are not a substitute for binding.
- **HTTP 200 does not mean success.** Headers go out before execution ends and an exception can be appended to the body. Check `X-ClickHouse-Exception-Code` and the `__exception__` trailer, or set `wait_end_of_query=1` for results that fit the buffer.
- **Upsert** is an insert into `ReplacingMergeTree` with a higher version. There is no `ON CONFLICT`.
- **`FINAL` and filters**: `SELECT ... FINAL WHERE v = 'a'` filters after deduplication. An explicit `PREWHERE` on a non-key column filters before it and can resurrect a superseded row (tested: `WHERE` returned 0 rows, `PREWHERE` returned 1).
- **`FINAL` across partitions**: `do_not_merge_across_partitions_select_final = 1` is faster but correct only if a key can never appear in two partitions.
- **Joins**: the right side of a hash join is built in memory, so put the smaller, pre-filtered side on the right or let the planner swap it (`query_plan_join_swap_table = auto`). For small dimensions a dictionary with `dictGet` or a `direct` join avoids the build.
- **Top N per group**: `LIMIT n BY key`; `QUALIFY` also works. Keyset-paginate on a sorting-key prefix. `uniq()` and `quantile()` are approximate; `count(DISTINCT x)` is exact and uses more memory.

### Writing
- Batch at least 1,000 rows, ideally 10,000 to 100,000, at about one insert query per second per the vendor guidance. Each insert creates at least one part per partition touched.
- Since 26.2 `async_insert` is on by default: the server buffers small inserts and flushes on size (10 MiB; 100 MiB in Cloud), time (adaptive 50 to 200 ms; up to 1000 ms in Cloud) or 450 queries. A single small insert therefore waits for a flush.
- Keep `wait_for_async_insert = 1` (default). With `0` the acknowledgement arrives before parsing and storage, so errors and data loss are invisible to the client; `system.asynchronous_insert_log` is the only trace.
- Buffers are per query shape and settings, per node. Varied column lists or per-request settings defeat batching.

### Retrying inserts
Deduplication needs both a table log and the query setting.

| Table | Default behaviour on retry of an identical insert |
|---|---|
| `Replicated*` | Deduplicated within the last 10,000 blocks or 3,600 seconds |
| Plain `MergeTree` | **Not deduplicated** (`non_replicated_deduplication_window = 0`). Tested: two identical inserts give two rows. Set the window to enable |

- The identity is a hash of the block, so a retry must resend the same rows in the same order with the same block settings. Two legitimately identical inserts inside the window are collapsed into one.
- Prefer `insert_deduplication_token = '<batch id>'`: it replaces the hash. A reused token with different data is dropped and still reported as success.
- `INSERT ... SELECT` is deduplicated only with a token or a literal `ORDER BY ALL` ending in a single stream; otherwise it silently skips deduplication by default.
- `insert_deduplicate = 0` no longer disables anything since 26.2; use `deduplicate_insert = 'disable'`.

### Updates and deletes
| Need | Use | Cost |
|---|---|---|
| Continuous changes by key | Replacing, Collapsing or Coalescing engine | Paid at read time |
| Small correction, immediately visible | `UPDATE t SET ... WHERE ...` (patch parts) | Reads apply patches; meant for up to about 10% of rows |
| Bulk rewrite | `ALTER TABLE t UPDATE/DELETE ... WHERE ...` | Rewrites affected columns or parts; asynchronous by default (`mutations_sync = 0`) |
| Hide rows now | `DELETE FROM t WHERE ...` | Writes a mask, waits for all replicas by default, frees disk on a later merge |
| Expire by time or tenant batch | `ALTER TABLE t DROP PARTITION`, TTL | Cheapest |

- `UPDATE` fails unless the table has `enable_block_number_column = 1` and `enable_block_offset_column = 1`. It cannot touch key or TTL columns. While patches exist, projections are ignored for the whole table and skip indexes for patched columns.
- `DELETE FROM` fails on a table with projections unless `lightweight_mutation_projection_mode` is `drop` or `rebuild`.
- On non-replicated tables add `IN PARTITION`; automatic partition pruning of mutations is for `Replicated*` tables.
- A lightweight delete does not prove physical erasure. For a compliance deadline use `ALTER ... DELETE` and wait for `is_done`, and check projections, materialized view targets and backups.

### Materialized views
An incremental view is an insert trigger on the **left-most** table. It sees only the newly inserted block.
- Updates, deletes, `DROP PARTITION` and inserts into right-hand join tables do not change the target. Tested: after deleting all source rows the aggregate target kept its total.
- Target tables of `SummingMergeTree` or `AggregatingMergeTree` must be queried with `sum`/`-Merge` and `GROUP BY`; one key has several rows until merged. Align the view `GROUP BY` with the target `ORDER BY`.
- Columns map by name, not position. A target column absent from the SELECT silently receives its default.
- A view error fails the insert, but the source may already hold the block. Retry with deduplication on. `materialized_views_ignore_errors = 1` hides lost rows.
- Use a refreshable view (`REFRESH EVERY 1 HOUR`) when the result depends on updates, deletes or several changing tables. It recomputes and swaps atomically.

## Indexing
| Structure | Serves | What prevents use |
|---|---|---|
| Sparse primary index (one mark per granule) | Filters on a prefix of `ORDER BY` | Filtering only a later key column after a high-cardinality one; non-monotonic functions on the column |
| `minmax` | Ranges on columns correlated with the sort order | Random distribution: nearly every granule matches |
| `set(N)` | Few distinct values per block | More than N values in a block |
| `bloom_filter` | Equality and `IN` on rare values | Values present in most granules |
| `text` | Token search on strings; GA since 26.2 and replaces deprecated `tokenbf_v1`/`ngrambf_v1` | Substring predicates that do not map to tokens |
| `vector_similarity` | Approximate nearest neighbour | Since 26.11 only on `MergeTree` and `ReplicatedMergeTree`, not Replacing or other variants |
| Projection | A second sort order or pre-aggregation, kept consistent automatically | Pending patch parts; partial projection whose `WHERE` is not implied by the query |

Skip indexes exclude granules; they never locate rows.

`ADD INDEX` and `ADD PROJECTION` are metadata changes that affect new parts only. Run `MATERIALIZE INDEX` or `MATERIALIZE PROJECTION` for existing data; that is a background mutation with heavy I/O, so go partition by partition. The sorting key of an existing table cannot be changed: `MODIFY ORDER BY` accepts only columns added in the same `ALTER`. Re-keying means a new table, `INSERT ... SELECT`, then `EXCHANGE TABLES`.

## Consistency and transactions
- **Atomic unit**: one insert block into one partition of one `MergeTree` table. An insert above about 1M rows, over several partitions, or through a `Distributed` table can be partly applied.
- **Isolation**: a query reads a snapshot of parts. Outside the experimental transactions the docs classify clients as read uncommitted. Two queries in a report can see different data.
- **`BEGIN`/`COMMIT`** is experimental: needs Keeper, `allow_experimental_transactions`, and non-replicated `MergeTree`; not available in Cloud. By default it fails with code 48. Do not design on it.
- **Replication** is asynchronous and multi-master. The default insert acknowledgement covers one replica. `insert_quorum` protects against losing it.
- **Read your writes**: `select_sequential_consistency = 1` on `Replicated*` works only with `insert_quorum` set and `insert_quorum_parallel = 0` (it is on by default), otherwise it has no effect. On Cloud `SharedMergeTree`, inserts are already quorum writes and the setting works alone, at Keeper cost. Sticky routing to one replica is usually cheaper.
- **Concurrent updates**: `UPDATE` statements run in parallel unless their columns depend on each other (`update_parallel_mode = auto`). Read-modify-write from the application has no row lock or compare-and-set; use versions in `ReplacingMergeTree` or serialize upstream.
- **During a mutation** a SELECT can read a mix of mutated and unmutated parts.
- **Retry**: connection loss leaves the outcome unknown, so retry only with the same batch or token. Code 252 `TOO_MANY_PARTS` means back off and send larger batches (the same code is raised for too many partitions in a block, where retrying is useless). Codes 241 (memory) and 159 (timeout) need a query change, not a blind retry.

## Performance
| Tool | Executes? | Use |
|---|---|---|
| `EXPLAIN indexes = 1, projections = 1 SELECT ...` | No | `Granules: 1/123` shows pruning per index. `Condition: true` means the primary key did nothing |
| `EXPLAIN ESTIMATE` | No | Parts, rows and marks to read |
| `EXPLAIN ANALYZE` (26.7+) | **Yes** | Measured time, memory, join estimates against actual rows |
| `system.query_log` | No | `read_rows`, `read_bytes`, `memory_usage`, `ProfileEvents` for real traffic |

Rank real traffic in `system.query_log` by `normalized_query_hash` with `type = 'QueryFinish'`, summing `read_bytes`. On a cluster wrap log tables in `clusterAllReplicas(<cluster>, system.query_log)`; each node logs only its own queries.

Levers in order: sorting key, columns and types read, batch size and part count, pre-aggregation (projection or materialized view), skip indexes.

**Join memory.** Default `join_algorithm` in 26.11 is `direct,hash,ie_join`, and `parallel_hash` is now an alias of `hash`. A hash join switches to `grace_hash` on disk when the right side passes `max_bytes_before_external_join` or `max_bytes_ratio_before_external_join` (default 0.5 of the remaining limit). The ratio has no effect if no memory limit applies. `max_rows_in_join` and `max_bytes_in_join` are hard caps that stop the query since 26.10; they no longer trigger spilling in `grace_hash`. `full_sorting_merge` suits inputs already sorted by the join key. `GROUP BY` and `ORDER BY` also spill at ratio 0.5 by default.

**Too many parts.** Inserts are slowed at 1,000 active parts in a partition and rejected at 3,000. Causes are small synchronous inserts, high-cardinality partition keys, many small `UPDATE`s, or merges starved by mutations. Fix the cause; raising `parts_to_throw_insert` moves the failure to reads.

**`OPTIMIZE TABLE ... FINAL`** rewrites all parts and ignores the normal 150 GB merge cap. Do not schedule it as deduplication.

## Schema change and operations
| Change | Behaviour |
|---|---|
| `ADD COLUMN`, `RENAME COLUMN`, comment | Metadata only; old parts compute the default on read |
| `DROP COLUMN` | Removes files; blocked by dependent keys, indexes, projections |
| `MODIFY COLUMN` type | Mutation that rewrites the column, except representation-compatible changes such as extending an enum |
| Change `ORDER BY`, `PARTITION BY` or engine | New table and `EXCHANGE TABLES` |

- Mutations run in order per table; one that fails keeps retrying and blocks later ones. Watch `system.mutations.latest_fail_reason`, then `KILL MUTATION WHERE ...`. `KILL` raises an error on zero matches since 26.11.
- DDL has no transaction or rollback. Write each step so it can be rerun and use `IF [NOT] EXISTS`.
- Changing an incremental view: create the new target and view first, backfill with an explicit time boundary, then switch. `POPULATE` is an alternative for small sources and is rejected on `Replicated` databases.
- Upgrades: keep any two nodes within one year and two LTS versions, read the backward-incompatible sections for every release crossed, and use `compatibility = '<old version>'` to hold defaults. Downgrade is impossible after new on-disk features are used.
- Backup: `BACKUP TABLE db.t TO Disk('backups', 't.zip') [SETTINGS base_backup = ...] [ASYNC]` and `RESTORE`. Replication is not a backup. Cloud has managed backups.
- Reuse connections (native pool or HTTP keep-alive) and put limits on profiles: `max_memory_usage`, `max_execution_time`, `max_rows_to_read` are all unlimited by default.

**Tenancy.** Put `tenant_id` first in `ORDER BY` in shared tables. Row policies filter reads:

```sql
CREATE ROW POLICY tenant_filter ON db.events
USING tenant_id = toUInt32(getSetting('SQL_tenant')) TO app_reader;
```

- The default config accepts the `SQL_` custom-setting prefix. If it is unset the query fails. A user who can run `SET` can change it, so this is a safety net for a trusted backend, not isolation for users with SQL access; for those use one role per tenant.
- A user whom no policy matches sees **every row** (tested): adding a policy for one role does not lock out others. Set `users_without_row_policies_can_read_rows` to false or add a restrictive policy `TO ALL`.
- Several permissive policies are combined with OR; use `AS RESTRICTIVE` for AND.
- The docs warn that users with write or DDL rights, even on other tables, can bypass row policies.

## Limits
| Limit | Value |
|---|---|
| Parts per partition | delay 1,000, reject 3,000 (defaults) |
| Parts per table | 100,000 default; 10,000 in Cloud |
| Unfinished mutations per table | delay 500, reject 1,000 |
| Projections per table | 25 |
| `DROP`/`TRUNCATE` guard | 50 GB (`max_table_size_to_drop`) |
| Cloud soft limits per service or warehouse | 5,000 tables, 1,000 databases, about 1,000 columns per table, 50k partitions |

## Version-dependent features
| Feature | Since/changed in | Note |
|---|---|---|
| `CoalescingMergeTree` | 25.6 | Column-level upsert |
| `_part_offset` projections usable as a secondary index | 25.5 | Avoids duplicating all columns |
| `async_insert` on by default; insert and view deduplication on by default | 26.2 | Older `compatibility` values keep the old defaults |
| Text index GA | 26.2 | `tokenbf_v1`, `ngrambf_v1` deprecated |
| `EXPLAIN ANALYZE` | 26.7 | Runs the query |
| Lightweight `UPDATE` GA | 26.10 | Beta in 26.8 LTS. The docs page still said beta at check time; the changelog says GA |
| `max_bytes_in_join` is a hard cap in every algorithm | 26.10 | `legacy_join_size_limits_trigger_spilling` restores the old behaviour |
| `parallel_hash` merged into `hash` | 26.11 | Old setting values still accepted |

## Common mistakes
- Treating `PRIMARY KEY` as unique -> duplicate rows accepted -> deduplicate upstream or use a replacing engine plus `FINAL`.
- `ReplacingMergeTree` read without `FINAL` -> counts drift with merge timing -> use `FINAL` or `argMax`, and test with unmerged parts.
- `PARTITION BY` user, tenant or hour -> too many parts -> partition by month or day and put the tenant in `ORDER BY`.
- One insert per request in synchronous mode -> part explosion -> batch or rely on async inserts with waiting on.
- Assuming retries are safe on a plain `MergeTree` -> double counting -> set the deduplication window and a token.
- Expecting a materialized view to follow updates and deletes -> wrong totals -> refreshable view or sign-based rows.
- `LEFT JOIN` then `WHERE r.id IS NULL` -> finds nothing because the fill is 0 -> `LEFT ANTI JOIN` or `join_use_nulls = 1`.

## Validation
- Correctness: insert two versions of a key in two statements, do not merge, and assert the production query returns the latest one. Repeat with the delete marker.
- Retry: send the same batch twice with the same token and assert `count()` in the source and in every view target.
- Reconciliation: compare `count()`, `sum()` and `min/max` of the version per day with the source system. Compare view targets with a recomputation from the base table.
- Pruning: `EXPLAIN indexes = 1` shows granules read far below total for each main query, and `read_rows` in `system.query_log` agrees.
- Ingest: under expected concurrency, active parts per partition stay well below 1,000 and `system.mutations` drains.
- Memory: run the largest join under production limits and check `ExternalJoinWritePart` for spilling.
- Tenancy: connect as each application user, including one with no policy, and assert the visible tenants.

## Sources
- [Supported versions](https://raw.githubusercontent.com/ClickHouse/ClickHouse/master/SECURITY.md)
- [Changelog](https://raw.githubusercontent.com/ClickHouse/ClickHouse/master/CHANGELOG.md)
- [Choosing a primary key](https://clickhouse.com/docs/concepts/best-practices/choosing-a-primary-key.md)
- [Partitioning keys](https://clickhouse.com/docs/concepts/best-practices/partitioning-keys.md)
- [Insert strategy](https://clickhouse.com/docs/concepts/best-practices/selecting-an-insert-strategy.md)
- [Asynchronous inserts](https://clickhouse.com/docs/concepts/features/operations/insert/asyncinserts.md)
- [Deduplicating inserts on retries](https://clickhouse.com/docs/concepts/features/operations/insert/deduplicating-inserts-on-retries.md)
- [Transactional support](https://clickhouse.com/docs/concepts/features/operations/insert/transactions.md)
- [ReplacingMergeTree](https://clickhouse.com/docs/reference/engines/table-engines/mergetree-family/replacingmergetree.md)
- [Lightweight UPDATE](https://clickhouse.com/docs/reference/statements/update.md)
- [Lightweight DELETE](https://clickhouse.com/docs/reference/statements/delete.md)
- [ALTER MODIFY ORDER BY](https://clickhouse.com/docs/reference/statements/alter/order-by.md)
- [Projections](https://clickhouse.com/docs/reference/statements/alter/projection.md)
- [Data skipping indexes](https://clickhouse.com/docs/concepts/best-practices/using-data-skipping-indices.md)
- [CREATE VIEW](https://clickhouse.com/docs/reference/statements/create/view.md)
- [Join algorithms](https://clickhouse.com/docs/concepts/features/operations/select/join-algorithms.md)
- [Join memory management](https://clickhouse.com/docs/concepts/features/operations/select/join-memory-management.md)
- [EXPLAIN](https://clickhouse.com/docs/reference/statements/explain.md)
- [UUID](https://clickhouse.com/docs/reference/data-types/uuid.md)
- [Row policies](https://clickhouse.com/docs/reference/statements/create/row-policy.md)
- [HTTP interface](https://clickhouse.com/docs/concepts/features/connect-to-clickhouse/protocols/http.md)
- [SharedMergeTree](https://clickhouse.com/docs/products/cloud/features/infrastructure/shared-merge-tree.md)
- [Backup and restore](https://clickhouse.com/docs/concepts/features/backup-restore/overview.md)
- [Upgrade guide](https://clickhouse.com/docs/guides/oss/update.md)
- [Cloud usage limits](https://clickhouse.com/docs/products/cloud/guides/best-practices/usagelimits.md)
