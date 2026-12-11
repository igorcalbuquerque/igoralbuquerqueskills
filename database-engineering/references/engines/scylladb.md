# ScyllaDB

Versions covered: 2026.4, 2026.3, 2026.1 LTS, 2025.1 LTS · Checked: 2026-12-10

ScyllaDB speaks CQL and reuses the Cassandra data model. Read [cassandra.md](cassandra.md) first for partitions, tombstones, quorum arithmetic, null writes, batches and last-write-wins: they apply here unless this file says otherwise. This file covers what differs. "Observed on 2026.4.1" marks behaviour run against the official image.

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
Fits the same workloads as Cassandra when predictable tail latency or fewer, larger nodes matter, and DynamoDB-style workloads that must run outside AWS (Alternator).

Does not fit when you need Cassandra 5.0 features: the compatibility baseline is Cassandra 3.11 plus selected later features, so there is no SAI on scalar columns, no `UnifiedCompactionStrategy`, and user-defined functions are experimental.

Check the licence before recommending self-hosting. The current product is source-available, not open source (licence 1.1, April 2026). Free use is limited to 10 TB of total storage or 50 vCPUs across all deployments, forbids offering it as a service, and excludes entities that were commercial customers in the previous 12 months, except for non-production use. Let a person with authority read the agreement.

## Discover first
Read-only and cheap:
```sql
SELECT version FROM system.versions;         -- real ScyllaDB version; release_version is a Cassandra compatibility value
DESCRIBE KEYSPACE app;                       -- look for: AND tablets = {'enabled': true}
DESCRIBE TABLE app.orders;                   -- compaction, tombstone_gc, cdc, default_time_to_live
SELECT index_name, options FROM system_schema.indexes WHERE keyspace_name = 'app';
SELECT view_name, base_table_name FROM system_schema.views WHERE keyspace_name = 'app';
SELECT name, value FROM system.config WHERE name IN
  ('tablets_mode_for_new_keyspaces','batch_size_fail_threshold_in_kb','tombstone_failure_threshold',
   'strict_allow_filtering','alternator_write_isolation','authenticator');
SELECT * FROM system.large_partitions WHERE keyspace_name = 'app';
```
`system.config`, `system.large_partitions`, `system.large_rows` and `system.large_cells` are local to the node that answers. Query every node. `nodetool status app` and `nodetool tablestats app.orders` work as in Cassandra.

The licence tier, and whether the cluster is ScyllaDB Cloud, are not visible in CQL: ask. Vector search and some features exist only in Cloud.

## Data modeling and types
Keys, types, nulls and collections follow Cassandra. Differences that change a design:

| Topic | ScyllaDB behaviour |
|---|---|
| Unit of parallelism | A partition lives on one shard (one CPU core) of each replica. A hot partition saturates one core while the node looks idle. Spread heat with a bucket in the partition key, even when the data is small. |
| Partition size | The docs list "gigabytes" as the limit, and the large-partition warning fires at 1000 MB or 100,000 rows. Those are detection thresholds, not targets. Keep to the Cassandra guidance unless you have measured your own reads. |
| Row size | Hundreds of kilobytes for good latency, megabytes for mediocre latency. Blobs under 1 MB. |
| Row expiry | Per-cell `USING TTL` as in Cassandra, plus per-row TTL: a `timestamp` or `bigint` column declared `TTL`. Expiry is eventual, so filter on the column in queries that must not show expired rows. |
| Null in expressions | `x = NULL` in a `SELECT` filter matches nothing. `x IS NULL` is valid and needs `ALLOW FILTERING` on regular columns. In an LWT `IF`, `x = NULL` is true when `x` is unset. |
| Arithmetic | `SET n = n + ?` on a non-counter column is allowed only with an `IF` condition. It is a safe alternative to counters. |

```sql
CREATE TABLE app.session (
  user_id uuid, session_id timeuuid, data text,
  expires_at timestamp TTL,
  PRIMARY KEY (user_id, session_id)
);
```

## Querying
Use prepared statements with `?` or `:name` markers. Two references to the same `:name` are one variable in ScyllaDB and two in Cassandra.

```sql
UPDATE app.stock SET qty = qty - ? WHERE sku = ? AND warehouse = ? IF qty >= ?;
SELECT ts, value FROM app.reading WHERE sensor_id = ? AND day = ? AND ts >= ? USING TIMEOUT 200ms;
SELECT * FROM app.reading WHERE token(sensor_id, day) > ? AND token(sensor_id, day) <= ? BYPASS CACHE;
```

- Use the ScyllaDB driver for your language, not the Apache one. ScyllaDB drivers are shard-aware and tablet-aware; a generic driver works but adds a hop to the right core, and a driver without tablet support can send requests to nodes that hold no replica.
- `BYPASS CACHE` belongs on every scan or export, so it does not evict hot rows.
- `USING TIMEOUT` sets a server-side limit per statement. It also works on `INSERT`, `UPDATE`, `DELETE`, `BATCH` and `TRUNCATE`.
- `ALLOW FILTERING` has the Cassandra costs. `OR` and SAI predicates are not supported; `LIKE` is accepted with filtering.
- Batches: same atomicity and isolation as Cassandra, with higher default limits (warning at 128 KB, rejection at 1024 KB, observed on 2026.4.1). The higher limit does not make a multi-partition batch cheap.
- In conditional batches you may mix `IF EXISTS`, `IF NOT EXISTS` and column conditions on one row. Cassandra rejects that, so do not rely on it in portable code.
- `TRUNCATE` and `DROP` keep a snapshot by default, so disk space does not return at once.

## Indexing
Indexes are implemented as materialized views, which changes the trade-offs compared with Cassandra.

| Mechanism | Where it lives | Use and traps |
|---|---|---|
| Global secondary index, `CREATE INDEX ON t(col)` | A view partitioned by `col`, spread over the cluster | Works without the base partition key. Read takes two steps (index, then base). Updates are asynchronous by default, so a query right after the write can miss it. Low cardinality creates giant index partitions |
| Local secondary index, `CREATE INDEX ON t((pk), col)` | Beside the base partition | Needs the full base partition key in the query. Updates are synchronous. Prefer it when the key is always known |
| Materialized view | A separate table with its own key | Supported in production, unlike Cassandra 5.0. One new non-key column in its primary key. Asynchronous by default |
| Vector index, `CREATE CUSTOM INDEX ... USING 'vector_index'` | Separate service | ScyllaDB Cloud only, on clusters with the feature enabled |

- Set `WITH synchronous_updates = true` on a view or an index when the application reads its own write through it. The base write then also waits for the view at the same consistency level and fails when the view cannot be updated: you trade availability for consistency.
- An asynchronous view update can be lost. Ghost rows (view rows without a base row) are repaired with `PRUNE MATERIALIZED VIEW app.v WHERE token(k) > ? AND token(k) < ?`. It reads the base at `ALL` and writes deletes, so run it by range.
- `USING 'sai'` on a scalar column is rejected with an explicit error.
- Existing rows are indexed in the background. Confirm the build finished with `nodetool viewbuildstatus app view_name` before depending on it.
- Each index or view adds a write, and a read of the old row when indexed values change. The docs give "low tens" per table as the ceiling.
- In a tablets keyspace, having a view or an index blocks operations that would break RF-rack validity: some RF changes, adding a node in a new rack, removing the last node in a rack.

## Consistency and transactions
Consistency levels and quorum arithmetic match Cassandra; `cqlsh` defaults to `ONE`. `EACH_QUORUM` is for writes only.

**LWT differs in ways that matter:**
- Fewer round trips: the old row returns with the prepare phase, and the commit log is always synced for LWT writes.
- The result always contains `[applied]` and the old row, even on success. Cassandra returns only `[applied]` on success. Read columns by name.
- LWT and non-LWT writes must not be mixed on the same item; the Alternator documentation states this directly.
- Paxos state depends on repair within `paxos_grace_seconds` (10 days by default).
- Contention on one partition serializes on one core. Shard the key or move the counter elsewhere when many writers target one row.

**Strongly consistent tables (Raft)** appear in the docs as a keyspace `consistency` option marked experimental. Do not build production designs on them.

**Schema and topology** changes go through Raft, so concurrent DDL from several clients no longer splits the schema as in older releases. They do need a majority of nodes.

**CDC** (`WITH cdc = {'enabled': true}`) writes a log table `t_scylla_cdc_log`:
- Rows expire after 24 hours by default (`ttl` option). A consumer that is down longer loses changes.
- `preimage` and `postimage` each require a read before the write.
- Per-cell TTL expiry produces no event. Per-row TTL does, with operation codes -3 and -4.
- The stream set changes when tablets split or nodes change. Use the official CDC libraries instead of querying the log by hand.

**Alternator (DynamoDB API):**
- `alternator_write_isolation` has no default and must be set. `always_use_lwt` is correct for every workload. `only_rmw_uses_lwt` is safe only if conditional and plain writes never target the same item. `unsafe_rmw` loses updates.
- With any policy other than `always_use_lwt`, two close writes through different nodes can be reordered by clock skew.
- `TransactWriteItems`, `TransactGetItems`, the backup APIs and throughput caps are not implemented. GSIs always project all attributes.
- Authorization is off unless `alternator_enforce_authorization` is true. DynamoDB TTL runs on a scan whose period defaults to one day.

Retry rules are the Cassandra ones: a write timeout means unknown. ScyllaDB can also return a rate-limit error from `per_partition_rate_limit`; back off, do not retry at once.

## Performance
Evidence, in order of cost:
1. The ScyllaDB Monitoring Stack, per shard. One shard at 100% with others idle means a hot partition or a driver that is not shard-aware.
2. `nodetool toppartitions` samples live traffic to name hot keys.
3. `system.large_partitions`, `system.large_rows`, `system.large_cells`: filled at flush and compaction, and per SSTable, so a partition spread over several SSTables can go unreported.
4. `TRACING ON` in `cqlsh`, or `nodetool settraceprobability 0.0001`. It EXECUTES the statement. Trace output names the shard, cache hits and tombstones.

Reads that return one page stop early after 10,000 tombstones and return a short, possibly empty, page with more pages to follow (`query_tombstone_page_limit`). Loop until the driver reports no more pages; never treat an empty page as the end.

| Compaction | Use |
|---|---|
| `IncrementalCompactionStrategy` | Default. Size-tiered behaviour without the large temporary disk need |
| `LeveledCompactionStrategy` | Read-heavy tables with updates; about twice the write I/O |
| `TimeWindowCompactionStrategy` | Append-only with one TTL for the whole table. Overwrites and explicit deletes keep expired SSTables alive. A 50-window ceiling is enforced by default (observed on 2026.4.1) |
| `SizeTieredCompactionStrategy` | Deprecated alias of incremental; returns a warning |

`ALTER TABLE ... WITH compaction = {...}` replaces all sub-options: restate the ones you want to keep.

Workload prioritization (service levels with `SHARES` attached to a role) isolates analytics from online traffic. Give each workload its own role for that to work.

## Schema change and operations
- **Tablets** are the default for new keyspaces. Data moves and splits by tablet automatically, so there is no `nodetool cleanup` and several nodes can join at once. A keyspace cannot be altered between tablets and vnodes: it has to be recreated and reloaded.
- With tablets, RF changes by 1 at a time, must name the data centers explicitly, and continue in the background after a client timeout. Restart clients afterwards so drivers learn the new replicas. Only `NetworkTopologyStrategy` is allowed.
- Size new large tables up front: `WITH tablets = {'expected_data_size_in_gb': 500}` avoids a burst of splits during the first load.
- `ADD` and `DROP` column are constant-time. Type changes work only between compatible types (`int` to `bigint` is rejected).
- **Tombstone collection** uses `tombstone_gc = {'mode': 'repair'}` by default: tombstones stay until a repair has run, whatever `gc_grace_seconds` says. Deleted data does not resurrect, but without repair tombstones never go away. For an append-only TWCS table without user deletes, `{'mode': 'immediate'}` is the documented option.
- **Repair**: `nodetool cluster repair` from one node covers all tablet keyspaces. `nodetool repair -pr` on every node covers vnode keyspaces only. A cluster with both needs both. Colocated tables (CDC logs, local indexes) cannot be synchronized by cluster repair in this version. Tablet tables can repair themselves: `ALTER TABLE t WITH auto_repair_enabled = true AND auto_repair_threshold_in_seconds = 86400`. It is off by default.
- Backups are per-node snapshots. Use ScyllaDB Manager for a coordinated backup and restore, and keep `DESCRIBE SCHEMA WITH INTERNALS` with it.
- Defaults are open (`AllowAllAuthenticator`, `AllowAllAuthorizer`). Enable password authentication, RBAC and TLS. There is no row-level security.
- Useful guardrails: `SimpleStrategy` and RF below 3 return a warning by default. `large_data_guardrails_enabled = true` per table rejects writes to oversized partitions. Delete from such a partition with `BYPASS LARGE_DATA_GUARDRAILS`.

## Limits
| Limit | Documented value |
|---|---|
| Nodes per cluster | Low hundreds |
| Tables per cluster, with indexes | Thousands |
| Columns per table | Hundreds |
| Views and indexes per table | Low tens |
| Key length | 65,533 bytes |
| Map keys | 65,535 |
| Statements in a batch, parameters in a query | 65,535 |
| Blob | 2 GB hard, under 1 MB recommended |
| Vector dimensions | 16,000 |
| Tombstones per read | Warning at 1,000; failure threshold 100,000 (config defaults) |

## Version-dependent features
| Feature | Since/changed in | Note |
|---|---|---|
| Support window | 2026.4, 2026.3, 2026.1 LTS, 2025.1 LTS | 2025.2, 2025.3, 2025.4 and 2026.2 are out of support; 2025.1 ends when 2027.1 ships |
| Thrift | Removed in 6.0 | CQL or Alternator only |
| Incremental and automatic repair | Tablet tables only | Configured in CQL in 2026.4; the `scylla.yaml` options are deprecated |
| `SizeTieredCompactionStrategy` | Deprecated alias in 2026.4 | A future version will reject the name by default |
| Per-row TTL, large data guardrails, arithmetic in LWT | Present in 2026.4 | Confirm on older LTS releases before use |
| Object-storage keyspaces | Preview | Not generally available |
| Strong consistency (Raft) | Experimental | Not for production |
| Vector search | ScyllaDB Cloud only | Not self-hosted |

## Common mistakes
- Using the Apache driver -> extra hops and uneven shards -> install the ScyllaDB fork of the driver.
- Copying a Cassandra 5.0 schema with SAI or UCS -> `CREATE` fails -> redesign with a view, a local index or ICS.
- Reading through a global index right after the write -> intermittent missing rows -> read the base table, or enable synchronous updates and accept the availability cost.
- Running only `nodetool repair` on a tablets cluster -> data is not repaired and tombstones pile up -> `nodetool cluster repair` or automatic repair.
- Parallelizing writes to one partition for speed -> one core saturates -> bucket the key.
- Choosing `only_rmw_uses_lwt` for code that also does plain `PutItem` on the same items -> lost conditional updates -> `always_use_lwt`.
- Stopping at an empty page -> silently truncated results -> follow paging state to the end.
- Letting a CDC consumer lag past the log TTL -> permanent gap -> alert on lag and set `ttl` to outlast the longest outage.
- Assuming the product is open source -> licence breach -> check the usage limits.

## Validation
- `DESCRIBE KEYSPACE` in the target environment confirms tablets and replication match what the code assumes.
- Trace each query on production-like data and confirm one shard per replica, and no unexpected second step through an index.
- Load test with the real key distribution, then compare per-shard load. Uniform random keys hide hot partitions.
- Run concurrent conditional updates against at least three nodes. Exactly one must report `[applied]` true.
- For an index or a view, test the read-after-write path with one replica stopped.
- Compare base and view row counts by token range on a sample before and after a failure test.
- Test the pagination loop on a partition with more than 10,000 tombstones.

## Sources
- [Version support](https://docs.scylladb.com/stable/versioning/version-support.html)
- [Compatibility with Cassandra](https://docs.scylladb.com/manual/stable/using-scylla/cassandra-compatibility.md)
- [Tablets](https://docs.scylladb.com/manual/stable/architecture/tablets.md)
- [Data definition, tombstone GC, tablet options](https://docs.scylladb.com/manual/stable/cql/ddl.md)
- [CQL extensions](https://docs.scylladb.com/manual/stable/cql/cql-extensions.md)
- [LWT](https://docs.scylladb.com/manual/stable/features/lwt.md) and [LWT differences](https://docs.scylladb.com/manual/stable/kb/lwt-differences.md)
- [Global secondary indexes](https://docs.scylladb.com/manual/stable/features/secondary-indexes.md)
- [Local secondary indexes](https://docs.scylladb.com/manual/stable/features/local-secondary-indexes.md)
- [CDC](https://docs.scylladb.com/manual/stable/features/cdc/cdc-intro.md)
- [Alternator compatibility](https://docs.scylladb.com/manual/stable/alternator/compatibility.md)
- [Alternator write isolation](https://docs.scylladb.com/manual/stable/alternator/new-apis.md)
- [Compaction strategies](https://docs.scylladb.com/manual/stable/architecture/compaction/compaction-strategies.md)
- [Cluster repair](https://docs.scylladb.com/manual/stable/operating-scylla/nodetool-commands/cluster/repair.md)
- [Automatic repair](https://docs.scylladb.com/manual/stable/features/automatic-repair.md)
- [Large partitions table](https://docs.scylladb.com/manual/stable/troubleshooting/large-partition-table.md)
- [Guardrails](https://docs.scylladb.com/manual/stable/cql/guardrails.md)
- [Limits](https://docs.scylladb.com/manual/stable/reference/limits.md)
- [Raft and schema changes](https://docs.scylladb.com/manual/stable/architecture/raft.md)
- [Vector search availability](https://docs.scylladb.com/manual/stable/features/vector-search.md)
- [CQL drivers and tablet support](https://docs.scylladb.com/stable/drivers/cql-drivers.md)
- [Software license agreement](https://www.scylladb.com/scylladb-software-license-agreement/)
