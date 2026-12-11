# Key-value databases

## Contents
- [Model and strengths](#model-and-strengths)
- [Limitations](#limitations)
- [Consistency guarantees](#consistency-guarantees)
- [Access patterns that fit](#access-patterns-that-fit)
- [Access patterns that do not fit](#access-patterns-that-do-not-fit)
- [Design procedure](#design-procedure)
- [Failure modes](#failure-modes)
- [Validation](#validation)
- [Engines covered](#engines-covered)
- [Sources](#sources)

## Model and strengths
Every operation starts from a key that the caller already knows. The hash of the key, or of its partition part, decides which node does the work. Cost and latency therefore depend on the items touched, not on the total size, and capacity grows by adding partitions.

The key is the schema. It encodes access pattern, distribution, tenancy and atomicity scope, and it is expensive to change later.

Two families share the name and little else: **durable partitioned stores** (DynamoDB), which can be the system of record, and **in-memory structure servers** (Redis, Valkey), whose normal role is derived or short-lived state.

## Limitations
- No query planner. A question that the keys do not answer needs a new index, a new copy, or a full scan.
- Filters run after the read. They reduce the response, not the cost.
- One key or one partition has a fixed maximum throughput. Adding nodes does not help a hot key.
- Multi-key operations are limited: by item count and size in DynamoDB, by hash slot in a Redis cluster.
- No joins, no foreign keys, no ad hoc aggregation, and no cheap total count.

## Consistency guarantees

| Question | DynamoDB | Redis and Valkey |
| --- | --- | --- |
| Is an acknowledged write durable? | yes, across the Region's storage | not guaranteed: replication is asynchronous, default fsync is each second at best and AOF is off by default |
| Default read | eventually consistent; strong on request, never on a GSI | current on the primary, stale on replicas |
| Atomic unit | item, or a transaction of up to 100 items | command, `MULTI`/`EXEC`, or script within one slot, **without rollback** |
| Conditional write | condition expression | `NX`, `XX`, `IFEQ`, `WATCH`, or script |
| Secondary index | asynchronous GSI | maintained by you, or the search engine |

The conditional write is the central tool. Compare and set at the store replaces most locks and all read-then-write sequences.

## Access patterns that fit
- Point reads and writes at high, predictable rates: profiles, sessions, carts, device state, feature flags.
- Range over one ordered collection under a known parent: events of one order, messages of one conversation.
- Counters, rate limits, leaderboards, deduplication and idempotency records.
- Cache in front of a slower system of record.

## Access patterns that do not fit
- Search by arbitrary attribute combinations, full text (without a search module), or ad hoc reports.
- Invariants over unbounded sets, such as "the total of all reservations must be under X".
- One global sequence or one global ordered list at a high write rate.
- For in-memory stores: the only copy of financial, legal or otherwise irreplaceable data.

## Design procedure
1. List every access pattern: inputs known by the caller, result size, order, rate at peak, freshness. Do not continue with an incomplete list.
2. Decide the role: system of record or rebuildable. For rebuildable data, write down how it is rebuilt and how long that takes.
3. Choose the partition key by cardinality and even load at peak. Calculate the load of the largest tenant or the hottest entity, not the average.
4. Use the sort key or the data structure for order and ranges. Go from general to specific.
5. Define a key template per entity with a type prefix, a tenant part and a delimiter that values cannot contain. Keep construction in one module.
6. For each remaining pattern, choose an index, a duplicated item, or a precomputed aggregate. State how each stays in sync and how stale it may be.
7. Place keys that change together in the same atomic scope: same transaction limits, same hash tag.
8. Define the condition of every write: create only, expected version, or idempotency key.
9. Define expiry for each key type, and treat it as cleanup. Expired data can still be readable in some engines, so check the timestamp.
10. Plan for a hot key before it exists: sharded counter, local cache, or request coalescing.

## Failure modes
- **Hot partition**: throttling or latency while total capacity is idle. Caused by low-cardinality, time-based or single-tenant keys.
- **Retry duplicates**: a timeout is retried and a non-idempotent increment or append runs twice.
- **Partial batch**: the batch call succeeds, some entries were not processed, and no one reads the list.
- **Lost update**: read, modify in memory, put back the whole value.
- **Index read after write**: the new item is not there yet. The test passes locally, because emulators update at once.
- **Lock as proof of exclusivity**: lease expiry, a process pause or a failover gives two holders. Fence at the resource.
- **Cache stampede**: one expiry sends all traffic to the database. Use jitter, one refresh per key, and stale-while-refresh.
- **Wrong eviction**: queue entries or locks evicted from an instance configured as a cache.
- **Scan in a request path**: acceptable at a thousand keys, an outage at ten million.

## Validation
- Map every query in the code to one listed access pattern. Any scan outside a job is a finding.
- Measure consumed units or server time per operation at two data sizes. A key-addressed operation stays flat.
- Generate keys from a realistic, skewed distribution and report the share of the top key and top partition.
- Run conditional writes in parallel: exactly one must win.
- Replay each write command twice and compare the final state.
- Test pagination with empty filtered pages and with items inserted during the traversal.
- For in-memory stores, kill the primary under load and count lost acknowledged writes, then start the application with an empty store.

## Engines covered
- [DynamoDB](../engines/dynamodb.md): managed and durable, partition and sort key, conditions, transactions, GSIs, cost by capacity unit. Suitable as a system of record.
- [Redis and Valkey](../engines/redis.md): in memory, rich data structures, scripts, streams and TTLs, with a loss window on failover. Suitable for caches, coordination that tolerates errors, and fast derived state.

## Sources
- [DynamoDB: quotas](https://docs.aws.amazon.com/amazondynamodb/latest/developerguide/ServiceQuotas.html)
- [DynamoDB: partition key design](https://docs.aws.amazon.com/amazondynamodb/latest/developerguide/bp-partition-key-design.html)
- [DynamoDB: read consistency](https://docs.aws.amazon.com/amazondynamodb/latest/developerguide/HowItWorks.ReadConsistency.html)
- [DynamoDB: burst and adaptive capacity](https://docs.aws.amazon.com/amazondynamodb/latest/developerguide/burst-adaptive-capacity.html)
- [Redis: replication](https://redis.io/docs/latest/operate/oss_and_stack/management/replication/)
- [Redis: persistence](https://redis.io/docs/latest/operate/oss_and_stack/management/persistence/)
- [Redis: cluster specification](https://redis.io/docs/latest/operate/oss_and_stack/reference/cluster-spec/)
- [Redis: distributed locks](https://redis.io/docs/latest/develop/clients/patterns/distributed-locks/)
