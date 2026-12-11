# Partitioning versus sharding

Mechanics are in [distribution](../fundamentals/distribution.md).

## Order of escalation
Each step is cheaper and more reversible than the next. Record why the earlier ones are not enough.
1. Fix the top queries and indexes. Remove repeated round trips.
2. Archive or drop data nobody reads.
3. A larger machine: simple, and limits are higher than is often assumed.
4. Move reads that tolerate lag to replicas, and analytics to an analytical store.
5. Partition large tables on the same server.
6. Split by domain: unrelated tables to separate databases.
7. Shard one dataset across servers, or move it to a natively distributed engine.

## Criteria

| Bottleneck | Partitioning | Sharding |
|---|---|---|
| Retention deletes, vacuum, rebuild time | yes | partly |
| Scans by time or category | yes, through pruning | only within a shard |
| Index no longer fits in memory | yes, if recent partitions are the hot ones | yes |
| CPU or write throughput of the primary | no | yes |
| Storage of one server | no | yes |
| Data residency, blast radius per tenant | no | yes |
| Point lookups already served by an index | no gain | no gain |

## When each is appropriate
- **Neither**: the table is large but queries are indexed and maintenance completes. Size alone is not a reason.
- **Partitioning**: retention by time, or most queries carrying the partition key, and one server has enough capacity.
- **Sharding**: projected write rate or size exceeds the largest acceptable server, within the time that the migration needs, and a key exists that covers transactions and frequent queries.

## Trade-offs
Partitioning keeps transactions, joins and one backup, and restricts unique constraints and adds planning cost. Sharding adds capacity and failure isolation, and gives up cheap cross-shard transactions, joins, global uniqueness and simple restores.

## Failure modes
- Partition key absent from the queries: every partition is visited.
- Too many partitions, or nobody creating the next one.
- Sharding by date: one hot shard, the rest idle.
- One tenant larger than a shard.
- Resharding never rehearsed, so the first shard count becomes permanent.
- Sharding to solve a missing index.

## Validation
- Partitioning: plans of the top queries show pruning with real parameters, including prepared ones. Dropping the oldest partition is fast and blocks nobody for long.
- Sharding: share of the operations that stay in one shard, and the load of the largest key against one shard's limit, both computed from production data. Rehearse a split and the loss of one shard under load.

## Sources
- [PostgreSQL: table partitioning](https://www.postgresql.org/docs/current/ddl-partitioning.html)
- [MySQL: partitioning limitations](https://dev.mysql.com/doc/refman/8.4/en/partitioning-limitations.html)
- [Figma: how the databases team lived to tell the scale](https://www.figma.com/blog/how-figmas-databases-team-lived-to-tell-the-scale/)
- [Citus: choosing a distribution column](https://docs.citusdata.com/en/stable/sharding/data_modeling.html)
