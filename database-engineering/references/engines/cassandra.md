# Apache Cassandra
Versions covered: 5.0 (latest GA 5.0.9), 4.1 (4.1.12), 4.0 (4.0.21) · Checked: 2026-12-10

6.0 exists only as alphas (6.0-alpha2, August 2026). Accord multi-partition transactions, CQL constraints, transactional cluster metadata and `CREATE TABLE ... LIKE` are 6.0 features: do not design on them for a 5.0 cluster. Statements marked "observed on 5.0.9" were run against the official image because the documentation is wrong or silent.

## Contents
- [Fit](#fit)
- [Discover first](#discover-first)
- [Data modeling and types](#data-modeling-and-types)
- [Querying](#querying)
- [Indexing](#indexing)
- [Consistency and transactions](#consistency-and-transactions)
- [Performance](#performance)
- [Schema change and operations](#schema-change-and-operations)
- [Limits](#limits)
- [Version-dependent features](#version-dependent-features)
- [Common mistakes](#common-mistakes)
- [Validation](#validation)
- [Sources](#sources)

## Fit
Fits high write volume with reads by known partition key, multi-datacenter active-active, linear scale-out, and time-ordered data with TTL. The access patterns must be known before the schema.

Does not fit ad hoc filtering, joins, cross-partition invariants, queue-like tables (insert, read, delete), frequent in-place deletes, or a data set that one relational node handles comfortably.

## Discover first
Read-only and cheap:
```sql
SELECT release_version, cql_version, data_center, rack FROM system.local;
DESCRIBE KEYSPACE app;                      -- replication, tables, indexes, compaction, gc_grace_seconds
SELECT index_name, column_name, is_queryable, is_building FROM system_views.sai_column_indexes;
SELECT name, value FROM system_views.settings WHERE name IN
  ('paxos_variant','storage_compatibility_mode','materialized_views_enabled',
   'tombstone_warn_threshold','tombstone_failure_threshold','batch_size_fail_threshold');
```

```bash
nodetool status app            # nodes per DC, ownership for that keyspace
nodetool describecluster       # more than one schema version means disagreement: do not run DDL
nodetool tablestats app.orders # partition min/max/mean bytes, tombstones per slice, SSTable count
nodetool tablehistograms app orders
nodetool getguardrailsconfig   # limits operators enforce on this cluster (5.0)
```

`system_views.*` and `nodetool` report the node you are connected to, not the cluster. Never use `SELECT COUNT(*)` to size a table: it scans every partition. The partition estimate in `tablestats` is per node.

## Data modeling and types
One table per query. `PRIMARY KEY ((a, b), c, d)`: `a, b` decide placement, `c, d` decide sort order in the partition.
```sql
CREATE TABLE app.reading_by_sensor_day (
  sensor_id uuid, day date, ts timestamp, reading_id timeuuid,
  value decimal,
  PRIMARY KEY ((sensor_id, day), ts, reading_id)
) WITH CLUSTERING ORDER BY (ts DESC, reading_id DESC)
  AND default_time_to_live = 7776000;
```

| Topic | Rule |
|---|---|
| Partition size | The docs recommend under 100 MB; the hard limit is 2 billion cells. Cells = rows x (columns - key columns - static columns) + static columns. Size the worst tenant or device, not the average, and add a time or hash bucket to the partition key when growth is unbounded. |
| Uniqueness | The primary key is the identity. A second `INSERT` with the same key overwrites silently, column by column. Add a `timeuuid` or sequence to the clustering key when two events can share a timestamp. |
| Money | `decimal` (arbitrary precision, scale is per value) or `bigint` minor units. Not `float`, `double` or `counter`. |
| Time | `timestamp` is a signed 64-bit count of milliseconds. Microseconds are truncated. `timeuuid` is unique and time ordered. |
| Null | No stored null: null means "no cell" and writing null writes a tombstone. Key columns reject null. `IS NULL` is not valid CQL in `WHERE`. |
| Row existence | `INSERT` writes a row marker, `UPDATE` does not. A row created by `UPDATE` disappears when its last non-key column is nulled or expires; one created by `INSERT` remains with nulls. |
| Text | Comparison and sort are by bytes: case-sensitive, no collations. Store a normalized lookup column, or use an SAI index with `case_sensitive: false`. |
| Collections | For small bounded data. The whole collection is read even for one element. Prefer `set`/`map` to `list`: list append and prepend are not idempotent and some list operations read before writing. |
| Counters | Cannot be set, cannot have TTL, cannot share a table with non-counter columns, reject LWT conditions, and are not idempotent. Re-incrementing a deleted counter is undefined. A retry after timeout can double count, so do not use them for balances. |
| Static columns | One value per partition; useful for guard values in a single-partition conditional batch. |

TTL belongs to each written cell, not to the row. An `UPDATE` without `USING TTL` on a row inserted with a TTL leaves the updated cell without expiry (unless the table has `default_time_to_live`).

## Querying
Bind values; markers are `?` (prepared) or `:name`. Prepare once per statement shape and reuse it: never build statements with values inlined, and never prepare inside a loop. List columns explicitly in prepared `SELECT`s, since a schema change alters what `*` returns.
```python
ps = session.prepare(
  "SELECT ts, value FROM app.reading_by_sensor_day WHERE sensor_id=? AND day=? AND ts>=? AND ts<? LIMIT ?")
ps.consistency_level = ConsistencyLevel.LOCAL_QUORUM
rows = session.execute(ps, (sensor_id, day, start, end, 500))
```

- **Null versus unset.** Binding null writes a tombstone per column. With protocol v4+, leave the variable unset instead (do not bind it in Java, `UNSET_VALUE` in Python). `INSERT ... JSON` sets omitted columns to null unless you append `DEFAULT UNSET`.
- **Collection overwrite.** `SET tags = {...}` or an `INSERT` carrying a non-frozen collection first writes a range tombstone over the old one, even on a new row. `SET tags = tags + {...}` does not. Use `frozen<>` when the value is always replaced whole.
- **Upsert** is the default for both `INSERT` and `UPDATE`. There is no affected-row count. An `UPDATE` to a wrong key creates a row.
- **Range deletes** on clustering columns create one range tombstone and are far cheaper than many row deletes. `UPDATE` needs the full primary key.
- **Pagination.** Use the driver's paging state for next-page, or keyset: `AND (ts, reading_id) < (?, ?)`. There is no `OFFSET`. Treat a paging state from a client as untrusted input and tie it to the same query.
- **`IN` on partition keys** makes one coordinator gather every partition. Issue parallel prepared single-partition queries with bounded concurrency instead. `IN` on partition key plus `ORDER BY` fails while paging is on.
- **`ALLOW FILTERING`** is acceptable when the partition key is fully bound and the partition is small. Without the partition key it is a cluster scan. Needing it usually means a missing table.
- **Full scans** go by token range (`WHERE token(sensor_id, day) > ? AND token(sensor_id, day) <= ?`) or Spark, at a low rate.
- `GROUP BY` accepts only primary key columns in order; aggregates without a partition key scan the table.

**Batches** are for atomicity, not speed. A logged batch guarantees that all mutations eventually apply; it gives isolation only inside one partition, so readers can see half of a multi-partition batch. Use a logged batch to keep a few denormalized tables in step. For bulk load use concurrent asynchronous single-partition writes. All statements in a batch share one timestamp, so statement order is not preserved: deleting and inserting the same row in a batch leaves it deleted, because deletes win ties.

## Indexing
| Mechanism | Serves | Cost and traps |
|---|---|---|
| Query table you maintain | The default for hot queries | Application writes both, with a logged batch or CDC/outbox; needs a reconciliation job |
| SAI (5.0, `USING 'sai'`) | `=`, numeric and time ranges, `CONTAINS`, vector ANN | Local to each replica: without the partition key the query fans out over the ring. Docs cite 20-35% extra disk |
| Legacy secondary index (2i) | `=` | Same fan-out; poor on very high or very low cardinality and on frequently updated columns |
| SASI | `LIKE` | Experimental, disabled by default |
| Materialized view | Another partition key over the same rows | Experimental, disabled by default (`materialized_views_enabled: false`). Known consistency gaps |

`CREATE INDEX` without `USING` still builds a legacy index in the default configuration. Always write `USING 'sai'` on 5.0.
```sql
CREATE INDEX orders_status_idx ON app.orders (status)
  USING 'sai' WITH OPTIONS = {'case_sensitive': 'false', 'normalize': 'true'};
```

SAI behaviour observed on 5.0.9, where several documentation pages suggest otherwise:
- `OR` is a syntax error. `LIKE` is rejected. `IN` on an indexed non-key column demands `ALLOW FILTERING`.
- `ORDER BY` with an index query is rejected, except `ORDER BY v ANN OF ?`.
- `AND` over two indexed columns works; at most two indexes are used and the rest is post-filtered.
- An index on the sole partition key column is rejected.
- Restricting a clustering column without the partition key still needs `ALLOW FILTERING`, index or not.
- While an index builds, queries that use it fail with `INDEX_NOT_AVAILABLE` as a read failure, not a syntax error.

When a column has both a legacy and an SAI index, the legacy one wins since 5.0.4, until you drop it.

Vector search: `vector<float, n>` is usable, but the server warns that SAI ANN indexes are experimental and not recommended for production. They support only `ONE`/`LOCAL_ONE`, need `LIMIT` of at most 1000, and have no paging.

Index builds are online but read every SSTable on each replica. Wait for `is_queryable` on every node before shipping code that depends on the index.

## Consistency and transactions
Consistency is chosen per request. Java driver and `cqlsh` defaults are weak (`LOCAL_ONE` and `ONE`), so set it.

Reads see an acknowledged write when `R + W > RF`. `QUORUM = floor(sum of RF over all DCs / 2) + 1`; `LOCAL_QUORUM = floor(RF of local DC / 2) + 1`.

| RF (one DC) | Quorum | Replicas that may be down |
|---|---|---|
| 2 | 2 | 0, so RF 2 with quorum is less available than RF 3 |
| 3 | 2 | 1 |
| 5 | 3 | 2 |

- With RF 3 in two DCs, `QUORUM` is 4 of 6 and crosses the WAN. `LOCAL_QUORUM` for both sides gives read-your-writes only inside one DC. `EACH_QUORUM` writes pay for cross-DC visibility.
- `ANY` is satisfied by a hint that no reader can see.
- **A write timeout is not a rollback.** The mutation may be on some replicas and can surface later. The same applies to a failed `QUORUM` write. Treat the result as unknown.
- Conflict resolution is last-write-wins per cell using the microsecond write timestamp from driver or coordinator. A tie goes to the delete, then to the lexically larger value. Concurrent writers to different columns merge into a row nobody wrote. Clock skew loses updates, so NTP is a correctness dependency.
- A write with a future `USING TIMESTAMP` makes the row undeletable by normal deletes until that time passes. Avoid custom timestamps except for replayable backfills.
- Default `read_repair = 'BLOCKING'` gives monotonic quorum reads but can expose a partially applied partition batch when you read only part of it. `NONE` trades the other way.

**Lightweight transactions** (`IF NOT EXISTS`, `IF col = ?`) are compare-and-set on one partition through Paxos.
```sql
UPDATE app.account SET balance_minor = ?, version = ?
 WHERE account_id = ? IF version = ?;
```

- Always read `[applied]`. A `false` result is a success at protocol level and returns the current values.
- Two levels apply: serial consistency (`SERIAL` across DCs, `LOCAL_SERIAL` in one) and the normal one for the commit. Using `LOCAL_SERIAL` from two DCs on the same partition loses exclusion.
- To read the latest LWT result, read at `SERIAL`/`LOCAL_SERIAL`. After a timeout with write type `CAS` the outcome is unknown: read serially, then decide. A unique writer token column makes that decidable.
- Never mix LWT and plain writes on the same cells. LWT timestamps come from the Paxos ballot (custom timestamps are rejected), so a plain write can silently shadow or be shadowed by one.
- A conditional batch must stay in one partition. `UPDATE ... IF col = null` is true for a missing row.
- `paxos_variant` is `v1` by default, even in 5.0: 4 round trips per write. `v2` needs 2 and is linearizable across range movements. Follow the NEWS 4.1 steps, including regular Paxos repair.

Retry rules: drivers retry only statements marked idempotent, and the Java driver default is non-idempotent.

| Error | Retry |
|---|---|
| `Unavailable` | Nothing was attempted; safe to retry after backoff |
| `WriteTimeout` | Only if idempotent. `BATCH` type means the batch log was written and it will be applied |
| `ReadTimeout` | Safe |
| `ReadFailure` / `WriteFailure` | A replica raised an error (tombstone limit, index not ready); do not retry blindly |

## Performance
```sql
TRACING ON;  SELECT ...;   -- cqlsh. EXECUTES the statement and writes to system_traces
```

There is no `EXPLAIN`. Read in the trace: replicas contacted, SSTables merged, and `Read N live rows and M tombstone cells`. High M with low N is a tombstone problem; many SSTables per read is a compaction or model problem. In production sample with `nodetool settraceprobability 0.001` and reset it to 0.

Also: `nodetool toppartitions` (samples live traffic), `system_views.tombstones_per_read`, `system_views.rows_per_read`, the slow query log (500 ms default), and `sstablepartitions` (5.0, offline tool that finds large partitions by size, rows or tombstones).

**Tombstones.** A read that meets 1,000 logs a warning and one that meets 100,000 aborts. They come from deletes, TTL expiry, null binds and collection overwrites. They are purged only by a compaction that runs after `gc_grace_seconds` (10 days) and includes every older SSTable holding that partition. The remedy is the model: bucket so whole partitions expire, and bound the clustering range so reads skip the deleted prefix.

| Compaction | Use |
|---|---|
| `UnifiedCompactionStrategy` | Recommended for most workloads in 5.0. `scaling_parameters`: `T4` write-heavy (like STCS), `L10` read-heavy (like LCS) |
| `SizeTieredCompactionStrategy` | Still the default when the table does not specify one, also in 5.0 |
| `TimeWindowCompactionStrategy` | Append-only with a uniform TTL. Aim for 20-30 windows. Late data, updates and deletes defeat it |

Changing the strategy rewrites data in the background: do it when there is spare I/O and disk.

## Schema change and operations
- `ADD` column is online. Types cannot be altered. Only primary key columns can be renamed. The primary key cannot change: create a new table, dual write, backfill with original `WRITETIME`, compare, switch.
- `DROP` column is immediate; re-adding the name with an incompatible type is rejected.
- Run DDL from one client, serially, and wait for schema agreement. Concurrent DDL, including parallel migration runners using `CREATE TABLE IF NOT EXISTS`, can leave the schema in disagreement.
- Raising RF does not move data: run `nodetool repair --full` afterwards, and read at a level that tolerates empty replicas until it finishes.
- **Repair** is required for correctness when there are deletes or TTL. Every node must be repaired within `gc_grace_seconds`, or deleted rows can return. `nodetool repair -pr` must run on every node of every DC; `nodetool repair` without options is incremental, so schedule `--full` runs too.
- Auto Repair is in 5.0.8+ but needs `-Dcassandra.autorepair.enable=true`, which is irreversible and must be set on all nodes before any schema change.
- A node down longer than `gc_grace_seconds` must be rebuilt, not rejoined.
- `nodetool snapshot` is per node and is not a cluster-wide point in time. Copy snapshots off the host; `TRUNCATE` and `DROP` take an automatic snapshot by default, so disk is not freed until `clearsnapshot`.
- Set `storage_compatibility_mode` from its default `CASSANDRA_4` through `UPGRADING` to `NONE` after a 5.0 upgrade, else the TTL horizon stays at 2038.
- One session per application, shared. Use a token-aware, DC-aware policy with an explicit local DC.
- Defaults are open: `AllowAllAuthenticator` and `AllowAllAuthorizer`. Enable password or mTLS authentication, internal authorization, and TLS. There is no row-level security: put the tenant in the partition key and enforce it in code.
- Use `NetworkTopologyStrategy` even for one DC; `SimpleStrategy` ignores racks and DCs.

## Limits
| Limit | Value |
|---|---|
| Cells per partition | 2 billion hard; under 100 MB per partition recommended |
| `set` element, keys in a `map` | 65,535 bytes; 65,535 keys (docs) |
| TTL | 630,720,000 seconds (20 years) |
| Multi-partition batch | Warning over 5 KiB, rejected over 50 KiB |
| SAI string term | 1 KiB warning, 8 KiB failure by default |
| SAI indexes per table | 10 by default (docs) |
| ANN `LIMIT` | 1000 |
| Tombstones per read | 1,000 warning, 100,000 abort |

## Version-dependent features
| Feature | Since/changed in | Note |
|---|---|---|
| SAI, `vector`, UCS, trie memtables and BTI SSTables, dynamic masking | 5.0 | UCS, trie and BTI are opt-in; see `cassandra_latest.yaml` |
| Removals: `dateOf`, `unixTimestampOf`, `DateTieredCompactionStrategy`, Java 8 | 5.0 | Use `to_timestamp`, `to_unix_timestamp` and TWCS; Java 17 is fully supported from 5.0.5 |
| Auto Repair | 5.0.8 (opt-in) | Irreversible JVM flag |
| Paxos v2, guardrails framework | 4.1 | `v1` remains the default variant |
| Accord transactions, constraints, TCM, `CREATE TABLE LIKE` | 6.0, alpha only | Not available in 5.0 |

## Common mistakes
- Binding null for absent fields -> a tombstone per column per write -> leave them unset.
- Adding `ALLOW FILTERING` to silence an error -> cluster scan and timeouts -> add a table or an SAI query that includes the partition key.
- Large logged batches for bulk load -> coordinator pressure and rejected batches -> concurrent single-partition writes.
- Queue table with delete after read -> reads scan tombstones and abort -> use a broker, or time buckets with a moving lower bound.
- Read, compute, write without `IF` -> lost updates, at any consistency level -> LWT on a version column.
- Retrying a timed-out counter or list append -> duplicates -> model as idempotent rows with a unique key.
- Lowering `gc_grace_seconds` to clear tombstones without more frequent repair -> deleted data returns.
- One partition per tenant or per day for everything -> hot and oversized partitions -> composite key with a bucket.
- Trusting `QUORUM` in multi-DC for low latency -> WAN round trips -> `LOCAL_QUORUM` plus a defined cross-DC expectation.

## Validation
- For each query: confirm it binds the whole partition key and runs without `ALLOW FILTERING`; trace it on production-like data and check SSTables and tombstones.
- Compute cells and bytes for the largest expected partition, then compare with `tablehistograms` max and `sstablepartitions`.
- Write a row through the real repository with optional fields absent, `nodetool flush`, then `sstabledump` in a test cluster: no `deletion_info` should appear on absent columns.
- Test concurrency on at least three nodes: N clients run the same LWT; exactly one gets `[applied] = true`. A single-node test cannot reveal consistency-level mistakes.
- Stop one replica and confirm the chosen level still serves both reads and writes.
- For denormalized tables, run a reconciliation that compares them by token range.
- After DDL, `nodetool describecluster` shows one schema version.

## Sources
- [Downloads and supported versions](https://cassandra.apache.org/_/download.html)
- [Release archive, shows 6.0 alphas](https://archive.apache.org/dist/cassandra/)
- [NEWS.txt (trunk)](https://raw.githubusercontent.com/apache/cassandra/trunk/NEWS.txt)
- [cassandra.yaml, 5.0 branch](https://raw.githubusercontent.com/apache/cassandra/cassandra-5.0/conf/cassandra.yaml)
- [Dynamo: consistency levels](https://cassandra.apache.org/doc/latest/cassandra/architecture/dynamo.html)
- [CQL data manipulation](https://cassandra.apache.org/doc/latest/cassandra/developing/cql/dml.html)
- [CQL types](https://cassandra.apache.org/doc/latest/cassandra/developing/cql/types.html)
- [JSON support](https://cassandra.apache.org/doc/latest/cassandra/developing/cql/json.html)
- [Materialized views](https://cassandra.apache.org/doc/latest/cassandra/developing/cql/mvs.html)
- [SAI FAQ](https://cassandra.apache.org/doc/latest/cassandra/developing/cql/indexing/sai/sai-faq.html)
- [Partition sizing](https://cassandra.apache.org/doc/latest/cassandra/developing/data-modeling/data-modeling_refining.html)
- [Tombstones](https://cassandra.apache.org/doc/latest/cassandra/managing/operating/compaction/tombstones.html)
- [Unified compaction](https://cassandra.apache.org/doc/latest/cassandra/managing/operating/compaction/ucs.html)
- [Time window compaction](https://cassandra.apache.org/doc/latest/cassandra/managing/operating/compaction/twcs.html)
- [Repair](https://cassandra.apache.org/doc/latest/cassandra/managing/operating/repair.html)
- [Auto Repair](https://cassandra.apache.org/doc/latest/cassandra/managing/operating/auto_repair.html)
- [Read repair](https://cassandra.apache.org/doc/latest/cassandra/managing/operating/read_repair.html)
- [Backups](https://cassandra.apache.org/doc/latest/cassandra/managing/operating/backups.html)
- [Security](https://cassandra.apache.org/doc/latest/cassandra/managing/operating/security.html)
- [FAQ, including timestamp ties](https://cassandra.apache.org/doc/latest/cassandra/overview/faq/index.html)
- [Native protocol v5](https://raw.githubusercontent.com/apache/cassandra/cassandra-5.0/doc/native_protocol_v5.spec)
- [Java driver: idempotence](https://raw.githubusercontent.com/apache/cassandra-java-driver/4.x/manual/core/idempotence/README.md)
- [Java driver: retries](https://raw.githubusercontent.com/apache/cassandra-java-driver/4.x/manual/core/retries/README.md)
