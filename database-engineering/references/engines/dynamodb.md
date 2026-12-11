# DynamoDB

Versions covered: managed service, no versions; behaviour as documented through November 2026, global tables version 2019.11.21 · Checked: 2026-12-10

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
Good when access patterns are known, each request addresses a key or a range inside one partition key, and you want no connection pool or server to run. Poor for ad hoc filters, reporting, joins, aggregates, or patterns that change weekly. For analytics, export to S3 or stream out instead of scanning.

## Discover first
All read-only and safe in production.

```bash
aws dynamodb describe-table --table-name Orders
#   KeySchema, AttributeDefinitions, BillingModeSummary, GSIs + projections + IndexStatus, LSIs, Streams, Replicas,
#   MultiRegionConsistency, WarmThroughput, DeletionProtectionEnabled. ItemCount refreshes about every six hours.
aws dynamodb describe-continuous-backups --table-name Orders     # PITR on? recovery window
aws dynamodb describe-time-to-live --table-name Orders
aws dynamodb describe-limits                                     # account and table throughput quotas
aws dynamodb describe-contributor-insights --table-name Orders   # is hot-key evidence available?
aws dynamodb scan --table-name Orders --limit 20 --no-paginate --return-consumed-capacity TOTAL   # sample; reads 20 items only
```

Only key attributes are declared, so item shapes live in code. Grep for every writer of the table and list the key templates (`PK = "TENANT#" + id`). A `scan` without `--limit` reads, and bills, the whole table.

## Data modeling and types
**Keys**
- List every access pattern with its rate and freshness need, then design keys. Adding a pattern later costs a GSI and possibly a backfill.
- A partition key value must spread load. One physical partition serves at most 3000 read and 1000 write units per second. A status, a date, or one huge tenant as partition key concentrates traffic.
- Put the sort key in general to specific order (`ORDER#2026-12-10#id`), so `begins_with` and `BETWEEN` work. Zero-pad numbers inside strings. Delimiters must not occur in the values.
- Put entities in one table when they are fetched together by one `Query`. Otherwise separate tables are simpler.
- Large values: the limit is 400 KB per item, attribute names included. Keep blobs in S3 and the key in the item. Split hot small attributes from cold large ones, because an update is charged for the larger of the two item sizes.
- Lists and maps grow until the 400 KB limit. Unbounded children are separate items under the same partition key.

**Types**
- **Number**: 38 digits of precision, decimal, sent as string. Precision is lost in the client, not in the server: the JavaScript document client needs configuration to avoid unsafe numbers, and Python requires `Decimal`. For money prefer integer minor units plus a currency attribute.
- **Time**: no date type. ISO 8601 UTC strings of fixed width sort correctly. TTL needs a Number in epoch **seconds**; milliseconds or a string means the item never expires.
- **Identifiers**: KSUID, ULID or UUIDv7 in the sort key give time order. They are fine there, and poor as a shared partition prefix.
- **Null and missing** differ: `attribute_not_exists(x)` is false when `x` has type NULL. Empty strings are allowed, but not in key attributes of a table or index. Empty sets are not allowed.
- Comparison is by UTF-8 bytes and case sensitive. Store a lowercased copy for case-insensitive lookup.

## Querying
Use expression placeholders for all names and values. `#name` avoids reserved words (`status`, `name`, `year`).

```js
const out = await ddb.send(new QueryCommand({
  TableName: "Orders",
  KeyConditionExpression: "pk = :pk AND begins_with(sk, :p)",
  FilterExpression: "#s = :open",
  ExpressionAttributeNames: { "#s": "status" },
  ExpressionAttributeValues: { ":pk": `TENANT#${tenantId}`, ":p": "ORDER#", ":open": "OPEN" },
  Limit: 50, ExclusiveStartKey: cursor, ReturnConsumedCapacity: "TOTAL",
}));
```

- **Tenant id comes from the session**, never from the request. Validate user values placed in composite keys, since an embedded `#` changes the key. Never build expression strings or PartiQL text from input; PartiQL takes `?` parameters.
- **Filters do not save capacity.** `Limit` and the 1 MB page cap apply to items *read*, before the filter. A page can be empty and still have more data after it.
- **Pagination**: loop until `LastEvaluatedKey` is absent. Its presence does not prove that more items match. Returned to clients, it reveals raw keys and can be edited: sign or encrypt it, and check the partition on the way back.
- **No total count.** `Select: COUNT` reads, and bills, the same data. Maintain a counter item if you need a total.
- **`PutItem` replaces the whole item**. **`UpdateItem` creates** the item when it is missing. Guard both with conditions:

```js
// create only
{ ConditionExpression: "attribute_not_exists(pk)" }
// update only, with optimistic lock
{ UpdateExpression: "SET #s = :new, version = version + :one",
  ConditionExpression: "attribute_exists(pk) AND version = :expected",
  ReturnValuesOnConditionCheckFailure: "ALL_OLD" }
```

`ALL_OLD` returns the current item with the failure, which saves a read and lets you tell a retry from a conflict.
- **Batches are not transactions.** `BatchWriteItem` takes 25 puts or deletes, without conditions or updates. `BatchGetItem` takes 100 keys. Both return HTTP 200 with `UnprocessedItems` or `UnprocessedKeys`: retry those with backoff.
- **`Scan`** belongs in jobs. Use `Segment` and `TotalSegments`, and cap the rate so that it does not starve the application.

## Indexing

| | GSI | LSI |
| --- | --- | --- |
| Partition key | any attributes | same as the table |
| Create or delete later | yes, online | only at table creation |
| Consistent read | **never** | yes |
| Capacity | its own | the table's |
| Side effect | insufficient GSI write capacity throttles **table** writes | item collection capped at 10 GB |

- **GSIs are asynchronous.** Read-your-write through a GSI fails intermittently. Read the base table by key after a write, or return what was written. Never enforce uniqueness by querying a GSI: GSI keys need not be unique.
- **Uniqueness**: write a guard item (`pk = "EMAIL#a@b.c"`) with `attribute_not_exists(pk)` in the same transaction as the entity. Changing the value deletes the old guard and creates the new one.
- **Multi-attribute GSI keys** (confirmed in current docs): up to 4 attributes for the partition key and 4 for the sort key, each with its own type. This replaces concatenated `GSI1PK` strings, and no backfill of synthetic keys is needed. Rules: all partition attributes with `=`; sort attributes from left to right without gaps; one range condition, and only last (`begins_with` counts as range). Base table keys are still at most one partition and one sort attribute.
- **Sparse index**: an item lacking an index key attribute is not in the index. Set an attribute such as `openSince` only on open orders, and remove it on close, to get a small index instead of a filter.
- **Projection**: attributes outside it are not returned by a GSI query. `ALL` doubles storage and write cost. A projection cannot be changed: create a new index and drop the old one.
- **Hot index**: a GSI on a low-cardinality attribute (`status`) gets one hot partition, which then back-pressures the table. Add a shard suffix and query all shards.
- **Backfill** is online but competes with live writes on the new index. Items whose key attribute has the wrong type are skipped in backfill, and after that writes with the wrong type are **rejected**. Wait for `IndexStatus: ACTIVE` before use.
- Vector indexes (2026-08) answer `SearchVectors`, and count toward the GSI quota.

## Consistency and transactions
- **Default reads are eventually consistent**. `ConsistentRead: true` works on tables and LSIs, at twice the cost.
- Single-item writes are atomic and serialized. A multi-page `Query` is read-committed, not a snapshot.
- **`TransactWriteItems`** is all or nothing over up to 100 distinct items and 4 MB, in one account and Region. There is no interactive transaction: read first, then put what you assumed into conditions.
- Two actions on the same item are rejected. Put the condition in the `Update` itself instead of a separate `ConditionCheck`.
- Transactions cost twice the capacity, **also when cancelled**. A failed conditional write is charged as well.
- Transactions are serializable against single-item operations and other transactions, but a concurrent `Query`, `Scan` or `BatchGetItem` can see half of one. Use `TransactGetItems` for a consistent set. GSIs and Streams receive the parts separately.

**Idempotency**
- `ClientRequestToken` deduplicates for **10 minutes** only. Reuse with other parameters gives `IdempotentParameterMismatch`. SDKs generate one per call, which covers SDK retries but not a retry made by your own caller. Pass a token derived from the business operation, and for longer windows store an operation item with a condition.
- `SET n = n + :x` without a condition is not idempotent. The SDK can retry after a timeout and count twice.

| Error | Meaning | Action |
| --- | --- | --- |
| `ConditionalCheckFailedException` | business conflict | do not retry blindly; reread and decide |
| `TransactionCanceledException` | see `CancellationReasons`, in item order | SDKs do not retry conflicts; retry only on `TransactionConflict` or throttling reasons |
| `TransactionConflictException` | single write met a transaction | backoff, retry |
| `ProvisionedThroughputExceededException`, `ThrottlingException` | throttled | backoff with jitter, then look for the hot key |
| `ReplicatedWriteConflictException` | MRSC write conflict between Regions | retry |

**Global tables**
- MREC (default) is asynchronous with last writer wins per item. Concurrent writes in two Regions lose one silently, and conditions are evaluated only against the local replica. Route each item to one home Region. Transactions are atomic only in the Region where they ran.
- MRSC has an RPO of zero and strong reads on every replica, in exactly three Regions. **It does not support transactions, TTL or LSIs.**

## Performance
There is no query plan. Evidence is `ReturnConsumedCapacity`, plus CloudWatch `ConsumedRead/WriteCapacityUnits`, `ReadThrottleEvents`, `WriteThrottleEvents`, `TransactionConflict` per table **and per GSI**. CloudWatch Contributor Insights shows the most accessed and throttled keys; it is billed by rule and event.

- Compare `ScannedCount` with `Count`. A gap means paying for filtered items: change the key or add a sparse index.
- **On-demand** (default and recommended mode) starts at 4000 writes and 12000 reads per second, and serves at once up to double the previous peak. More than double within 30 minutes can throttle. Pre-warm with `WarmThroughput` before a launch; it is charged and cannot be lowered.
- On-demand still has the 40,000 per table quota (adjustable), and still has the per-partition maximum.
- **Adaptive capacity** shifts throughput to hot partitions automatically and can isolate hot items. It cannot exceed the partition maximum, so one very hot item or a rising sort key still throttles. Burst capacity (up to 300 s) is best effort.
- **Hot writes**: add a shard suffix (`COUNTER#id#<0..N-1>`) and sum on read. **Hot reads**: cache, or DAX, which serves eventually consistent reads only.
- Set SDK timeouts and the maximum retry count explicitly, and reuse one client with keep-alive per process.

## Schema change and operations
- **Attribute change**: deploy readers that accept both shapes, write the new one, backfill with a segmented, rate-limited `Scan` and conditional updates (`attribute_not_exists(newAttr)`), then remove the old path.
- **Primary key change** is impossible in place. Create a new table, dual-write or replicate through Streams, backfill from an export, compare, then cut over.
- Bulk load: **bulk put items** (2026-11) loads from S3 into an existing table without consuming its write capacity. The older S3 import creates a new table only.
- **Recovery**: PITR covers 1 to 35 days at second granularity, must be enabled, and always restores to a **new** table. Settings such as auto scaling, TTL and alarms need to be checked after a restore. Enable deletion protection.
- **TTL** deletes free of write capacity, but **within a few days**, not at the time. Filter on expiry in reads. Deletes appear in Streams.
- **Streams** keep 24 hours and order per item only. Lambda delivery is at least once, so consumers must be idempotent.
- **Security**: IAM per table and index. `dynamodb:LeadingKeys` limits a role to partition keys, for real tenant isolation with per-tenant credentials. A shared role makes isolation an application duty. Deny `Scan` to application roles that do not need it.

## Limits

| Limit | Value |
| --- | --- |
| Item size | 400 KB, names included; with LSIs, table item plus its index entries |
| Partition key / sort key value | 2048 / 1024 bytes |
| `Query` or `Scan` page | 1 MB before filter |
| `TransactWriteItems`, `TransactGetItems` | 100 items, 4 MB |
| `BatchWriteItem` / `BatchGetItem` | 25 items / 100 items and 16 MB |
| Throughput per partition | 3000 read units, 1000 write units per second |
| Item collection with an LSI | 10 GB |
| GSIs / LSIs per table | 20 (adjustable) / 5 |
| GSI creation without allowlisting | base table up to 50 TB |
| `INCLUDE` projected attributes, all indexes together | 100 |
| Expression length / operators / `IN` operands | 4 KB / 300 / 100 |
| Nesting depth | 32 |
| Table throughput, default quota | 40,000 read and 40,000 write units, adjustable |
| Switch from provisioned to on-demand | 4 times per 24 hours |

## Version-dependent features

| Feature | Since/changed in | Note |
| --- | --- | --- |
| Transactions up to 100 items | before 2023-02 | older code and posts assume 25 |
| Global tables with multi-Region strong consistency | GA 2025-06-30 | see the restrictions above |
| Multi-attribute GSI keys | in the guide since 2026-04-16 | GSIs only; check IaC and ORM support |
| Vector indexes and `SearchVectors` | 2026-08-05 | approximate nearest neighbour |
| Multi-account global tables | 2026-08-17 | |
| Filtered export to S3 | 2026-10-01 | key, filter and projection expressions |
| Bulk put items from S3 into an existing table | 2026-11-05 | Standard and Accelerated tiers |

## Common mistakes
- Filtering instead of keying -> cost and latency grow with the partition -> sparse or composite GSI.
- Stopping at an empty page -> missing results -> loop until `LastEvaluatedKey` is absent.
- Reading a GSI after a write -> stale or missing item -> read by primary key, consistently.
- `PutItem` for a partial edit -> lost attributes and lost updates -> `UpdateItem` with a version condition.
- Ignoring `UnprocessedItems` -> silent data loss on HTTP 200 -> retry loop with backoff.
- Checking uniqueness with a query -> duplicates under concurrency -> guard item in a transaction.
- One tenant or one day as partition key -> throttling with idle capacity elsewhere -> write sharding.
- Trusting TTL as an access control -> expired sessions still valid -> check the timestamp on read.
- TTL in milliseconds -> items never removed -> epoch seconds.
- Assuming on-demand cannot throttle -> launch incident -> pre-warm and raise quotas.

## Validation
- **Access patterns**: one integration test per pattern, asserting that it uses `Query` or `GetItem` and that consumed capacity stays flat as the table grows.
- **Pagination**: test with a filter that rejects the whole first page.
- **Concurrency**: run N parallel conditional writes; assert exactly one success and the correct final version.
- **Idempotency**: send the same command twice with the same token, and again with a new token after a simulated timeout.
- **Local emulators** (DynamoDB Local, ExtendDB) do not reproduce throttling, partition limits or GSI delay. Test those in AWS.
- **Backfill**: count by segment in old and new shape, and check that no GSI reports `Backfilling` before switching reads.
- **Restore**: restore PITR into a scratch table and read from it on a schedule.

## Sources
- [Quotas](https://docs.aws.amazon.com/amazondynamodb/latest/developerguide/ServiceQuotas.html)
- [Constraints](https://docs.aws.amazon.com/amazondynamodb/latest/developerguide/Constraints.html)
- [Global secondary indexes](https://docs.aws.amazon.com/amazondynamodb/latest/developerguide/GSI.html)
- [Managing GSIs](https://docs.aws.amazon.com/amazondynamodb/latest/developerguide/GSI.OnlineOps.html)
- [Multi-attribute keys](https://docs.aws.amazon.com/amazondynamodb/latest/developerguide/GSI.DesignPattern.MultiAttributeKeys.html)
- [Sparse indexes](https://docs.aws.amazon.com/amazondynamodb/latest/developerguide/bp-indexes-general-sparse-indexes.html)
- [Transactions](https://docs.aws.amazon.com/amazondynamodb/latest/developerguide/transaction-apis.html)
- [TransactWriteItems API](https://docs.aws.amazon.com/amazondynamodb/latest/APIReference/API_TransactWriteItems.html)
- [Read consistency](https://docs.aws.amazon.com/amazondynamodb/latest/developerguide/HowItWorks.ReadConsistency.html)
- [Burst and adaptive capacity](https://docs.aws.amazon.com/amazondynamodb/latest/developerguide/burst-adaptive-capacity.html)
- [On-demand mode](https://docs.aws.amazon.com/amazondynamodb/latest/developerguide/on-demand-capacity-mode.html)
- [Warm throughput](https://docs.aws.amazon.com/amazondynamodb/latest/developerguide/warm-throughput.html)
- [Write sharding](https://docs.aws.amazon.com/amazondynamodb/latest/developerguide/bp-partition-key-sharding.html)
- [Query pagination](https://docs.aws.amazon.com/amazondynamodb/latest/developerguide/Query.Pagination.html)
- [Working with items, conditional writes](https://docs.aws.amazon.com/amazondynamodb/latest/developerguide/WorkingWithItems.html)
- [Error handling](https://docs.aws.amazon.com/amazondynamodb/latest/developerguide/Programming.Errors.html)
- [Global tables](https://docs.aws.amazon.com/amazondynamodb/latest/developerguide/V2globaltables_HowItWorks.html)
- [Time to live](https://docs.aws.amazon.com/amazondynamodb/latest/developerguide/TTL.html)
- [Streams](https://docs.aws.amazon.com/amazondynamodb/latest/developerguide/Streams.html)
- [Point-in-time recovery](https://docs.aws.amazon.com/amazondynamodb/latest/developerguide/Point-in-time-recovery.html)
- [Fine-grained access control](https://docs.aws.amazon.com/amazondynamodb/latest/developerguide/specifying-conditions.html)
- [Document history](https://docs.aws.amazon.com/amazondynamodb/latest/developerguide/DocumentHistory.html)
