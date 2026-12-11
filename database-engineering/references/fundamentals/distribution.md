# Replication, partitioning and sharding

Use this after a measured need appears. Each step adds failure modes that the application must handle.

## Replication

| Mode | Gains | Costs |
|---|---|---|
| Asynchronous replica | read capacity, failover copy | stale reads, and committed writes **lost** on failover |
| Synchronous replica | no loss of acknowledged commits, for the configured failures | latency on every commit, and writes can stop when the replica does |
| Quorum, leaderless | survives node loss without failover | conflict resolution, repair, tunable per request |
| Multi-primary | local writes in each region | conflicts between concurrent writes, unique keys and sequences no longer global |

Handling lag in the application:
- After a write, read from the primary for that user or session, or wait until the replica reached the write's position. A fixed sleep is not a guarantee.
- Do not make decisions on a replica and write them to the primary without rechecking there.
- Long reports on a replica can be cancelled by replay, or hold back cleanup on the primary, depending on the engine.
- Monitor lag in seconds **and** bytes or positions. Zero seconds can also mean that nothing is being written.

Replication is not backup: a wrong `DELETE` replicates in milliseconds.

## Partitioning inside one database
Splits one logical table into pieces on one server. Good for dropping old data in an instant, for pruning scans by time, and for keeping maintenance units small. It does not add write capacity.
- Choose the key from the predicate that nearly every query has, and from the retention rule. If queries lack it, they visit every partition and get slower.
- Unique constraints usually must contain the partition key. If global uniqueness of another column matters, plan for it first.
- Create future partitions ahead of time, and alert if the next one is missing or a default partition receives rows.
- Thousands of partitions cost planning time and memory. Start from the size of a piece you can maintain, and count backwards.

## Sharding across servers
Adds write capacity and storage. Prefer an engine that does it natively over shards managed in the application.

Choosing a shard key, in this order:
1. **Covers transactions**: rows that must change together share the key.
2. **Covers queries**: the frequent requests carry it.
3. **Spreads load**: high cardinality, with no value that dominates. Check the largest tenant today against one shard's capacity.
4. **Never changes** for a given row.

Range sharding on a growing key sends all inserts to the last shard. Hashing spreads writes and gives up range scans. Composite keys (hash on tenant, range on time) are a common middle.

Consequences to design for: cross-shard joins and transactions, global uniqueness, scatter-gather latency dominated by the slowest shard, resharding while live, schema changes on every shard, one shard down while others serve.

Keep a logical-to-physical indirection (many virtual buckets mapped to few nodes), so that growing moves buckets and does not rehash everything.

## Hot spots
Averages hide them. Look at the top keys, not at total throughput. Remedies: split the key with a suffix and merge on read, cache the hot read, batch writes to the key, or give that tenant its own shard.

## Failure drills
- Kill the primary during writes: which acknowledged writes are lost, and how long are writes refused?
- Can two primaries accept writes at once? Fencing must stop the old one, not a convention.
- Does the pool reconnect to the new primary, and does it cache DNS for longer than the failover takes?
- Restore one shard or one tenant alone. Is the result consistent with the others?

## Sources
- [Amazon, Dynamo: highly available key-value store](https://www.allthingsdistributed.com/files/amazon-dynamo-sosp2007.pdf)
- [PostgreSQL: table partitioning](https://www.postgresql.org/docs/current/ddl-partitioning.html)
- [PostgreSQL: high availability and replication](https://www.postgresql.org/docs/current/high-availability.html)
- [MongoDB: choose a shard key](https://www.mongodb.com/docs/manual/core/sharding-choose-a-shard-key/)
- [DynamoDB: partition key design](https://docs.aws.amazon.com/amazondynamodb/latest/developerguide/bp-partition-key-design.html)
