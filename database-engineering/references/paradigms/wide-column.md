# Wide-column databases

## Model and strengths
A table is a distributed map of sorted maps. The partition key is hashed and chooses the nodes that hold the row. The clustering key sorts rows inside the partition. One partition is read from one replica set with a sequential slice, so the cost of a correct query does not grow with the cluster or with the table.

Writes are appended to a log and an in-memory table and merged later by compaction. A normal write does not read first. Together with leaderless replication this gives high write throughput, linear scale-out, and writes that continue when a node or a datacenter is lost.

The name misleads: this is not columnar analytics. A column store such as ClickHouse or BigQuery scans a few columns of many rows; a wide-column store fetches a slice of one partition.

## Limitations
- The primary key decides which questions can be asked. A new question usually needs a new table and a backfill.
- No joins, no foreign keys, no subqueries. Aggregation is for one partition.
- The only identity is the primary key. A second insert with the same key is an overwrite, not an error.
- Deletes and expired data are writes (tombstones) that cost reads until compaction removes them.
- The key of a row cannot change. Moving a row means delete and insert.
- Denormalized copies are the application's duty. No constraint detects drift between two query tables.
- Repair, compaction, node replacement and clock synchronization are continuing operational work.

## Consistency guarantees

| Scope | Typical guarantee |
| --- | --- |
| One statement on one partition | Atomic and isolated on each replica |
| Several partitions in a logged batch | All applied eventually; other readers can see a half-applied batch |
| Two replicas of one row | Converge by last-write-wins per cell, ordered by timestamp. Clock skew can make the older write win |
| Read after write | Guaranteed only when read and write replica counts overlap: `R + W > RF`, in the same datacenter when levels are local |
| Conditional write (compare-and-set) | Linearizable for one partition through a consensus round, at several times the cost of a plain write |
| Timeout on a write | Unknown result. It is not a rollback: the value may appear later |

Quorum overlap gives recent reads, not transactions. Read-modify-write under quorum still loses updates.

## Access patterns that fit
- Latest N events of one device, user or conversation, ordered by time.
- High write rate with known readers: telemetry, message history, activity feeds, audit logs.
- Lookup by a known key with a predictable latency target across several regions.
- Time-bounded data that expires as complete blocks through TTL.
- A precomputed view of data whose authority is elsewhere.

## Access patterns that do not fit
- Search by arbitrary combinations of columns, or free-text search.
- Reports and counts over all partitions. Export to an analytical engine.
- Queues: insert, read, delete in the same partition leaves the reader scanning tombstones.
- Invariants across partitions (stock across warehouses, transfers between accounts).
- Rows updated or deleted many times, when the history is of no use.
- Data that fits on one relational node with room to grow. The operating cost is not repaid.

## Design procedure
1. List each query with its equality columns, range or sort column, page size, rate and tolerated staleness. No query, no table.
2. For each query make one table. Equality columns become the partition key, the sort or range column becomes the first clustering column, and a unique column goes last so that two events cannot overwrite each other.
3. Compute partition size for the worst owner, not the average: rows per owner x bytes per row x retention. If it has no bound, add a bucket to the partition key (day, month, or `hash % N`).
4. Check the spread. Number of active partitions at one moment must be much greater than the number of nodes. A key of only the current day sends all writes to one replica set.
5. Choose the bucket so that the common query touches one partition, and the worst a small known number. Write the merge of several buckets into the design.
6. Decide deletes before launch: TTL per table with a time-window compaction, or explicit deletes with a plan for tombstones. Do not mix TTLs in one table.
7. For each table that repeats data, name the source, the writer, the order of the writes and the job that compares them.
8. Set consistency per operation, not per application. State what happens when one replica and when one datacenter is down.
9. Mark each write as idempotent or not. Only idempotent writes may be retried automatically. Counters and list appends are not.
10. Mark the invariants that need compare-and-set, and put everything each one needs into one partition.

Worked example, message history:

| Query | Partition key | Clustering key | Notes |
| --- | --- | --- | --- |
| Latest messages of a conversation | `conversation_id, month` | `sent_at DESC, message_id` | Bucket stops a busy channel from growing without bound. The reader may need the previous month |
| Conversations of a user, latest first | `user_id` | `conversation_id` | Sort by activity in the application. Using `last_message_at` as a clustering column would need delete and insert per message |

## Failure modes
- **Hot partition**: one tenant or one time bucket saturates its replicas while the cluster average looks idle.
- **Large partition**: grows for months, then compaction, repair and reads of that one key become slow.
- **Tombstone scan**: a query returning no rows reads thousands of deletion markers, then is aborted at the threshold.
- **Null as delete**: writing null for absent columns creates a tombstone per column.
- **Resurrected data**: a node that was down longer than the tombstone grace period brings deleted rows back.
- **Scatter by index**: a secondary index without the partition key asks every node, and latency follows the slowest.
- **Batch for speed**: a large multi-partition batch overloads one coordinator. Parallel single writes are faster.
- **Wrong datacenter**: a client with no local datacenter configured crosses regions, or breaks quorum overlap.
- **Silent overwrite**: two events in the same millisecond share a key and one is lost.

## Validation
- Trace each query: one partition, and cells read close to cells returned, with few tombstones.
- Load the largest expected owner with its full retention and measure the slice at the 99th percentile.
- Compare maximum with median partition size, and traffic of the top ten partitions with the mean.
- Stop one node, then one datacenter, under load and confirm the availability claimed in the design.
- Repeat each retryable write twice and compare the state.
- Race the compare-and-set paths, and simulate a timeout followed by a read.
- Run the job that compares duplicated tables against their source, and alert on the difference.

## Engines covered
- [Apache Cassandra](../engines/cassandra.md): Apache licensed reference implementation, 5.0 is current. Attached indexes (SAI) and unified compaction. Repair must be scheduled.
- [ScyllaDB](../engines/scylladb.md): speaks the same CQL on a shard-per-core engine, plus a DynamoDB-compatible API. Source-available licence with a free-use limit. Tablets rebalance data automatically. Cassandra 5.0 features are not all present.
- [DynamoDB](../engines/dynamodb.md) has the same partition and sort key design, as a managed service. Start from [key-value](key-value.md).

## Sources
- [Cassandra: Dynamo architecture and consistency levels](https://cassandra.apache.org/doc/latest/cassandra/architecture/dynamo.html)
- [Cassandra: evaluating and refining a data model](https://cassandra.apache.org/doc/latest/cassandra/developing/data-modeling/data-modeling_refining.html)
- [Cassandra: tombstones](https://cassandra.apache.org/doc/latest/cassandra/managing/operating/compaction/tombstones.html)
- [Cassandra: CQL data manipulation](https://cassandra.apache.org/doc/latest/cassandra/developing/cql/dml.html)
- [ScyllaDB: lightweight transactions](https://docs.scylladb.com/manual/stable/features/lwt.md)
- [ScyllaDB: large partitions](https://docs.scylladb.com/manual/stable/troubleshooting/large-partition-table.md)
