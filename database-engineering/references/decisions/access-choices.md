# Access choices: ORM or SQL, pagination, indexes, cache

## ORM versus native queries

| Criterion | ORM | Micro-ORM or query builder | Native SQL or API |
|---|---|---|---|
| Work | load, change, save aggregates | reads with explicit SQL | reports, bulk, engine features, hot paths |
| Query shape | simple, by key and relation | moderate | window functions, recursion, upsert, locking |
| Control over plan and round trips | low | high | full |
| Mapping effort | low | low | by hand |

**Follow the project** first. **Mix** inside one transaction: ORM for writes of aggregates, SQL for the few reads that matter. Do not add a second ORM.

- **Trade-offs**: ORMs give change tracking, relations and portability of simple queries, and hide cost. Native queries expose cost, and need tests to survive schema changes.
- **Failure modes**: N+1; filtering in memory because the translation failed; entities loaded to produce a report; SQL strings scattered without tests; a generic repository that blocks both styles.
- **Validate**: log the emitted statements, count them for two result sizes, and inspect the plan of the important ones.

## Offset versus cursor pagination

| Criterion | Offset | Cursor (keyset) |
|---|---|---|
| Jump to page N | yes | no |
| Cost of deep pages | grows with the offset | constant with a matching index |
| Inserts during browsing | rows skipped or repeated | stable for an immutable key |
| Arbitrary sort columns | easy | one index and cursor per order |

**Offset** for small, bounded, administrative lists where page numbers matter. **Cursor** for feeds, APIs, exports and large tables. With offset, cap the depth.

- **Trade-offs**: cursor needs a unique order and an opaque token. Offset needs nothing, and degrades slowly enough to go unnoticed until data grows.
- **Failure modes**: no unique tiebreaker; nullable sort column; cursor precision lower than the column's; a total count on each page that costs more than the page.
- **Validate**: walk all pages while inserting and deleting, and compare with the full set. Compare rows read for the first and a deep page. See [pagination](../persistence/pagination-bulk.md).

## Indexing strategies

| Situation | Strategy |
|---|---|
| Equality plus order plus limit | composite in that column order |
| Rare value in a skewed column | partial or filtered index |
| Hot narrow read | covering index |
| Case-insensitive or computed search | expression index or normalized column |
| Append-only, physically ordered, huge | block range, zone map or partition |
| Text inside, similarity, JSON, geometry | specialized type |
| Unselective predicate, small table | none |

**Add** when a named, frequent query reads far more than it returns. **Extend or replace** an existing index before adding. **Skip** when the write cost or the build risk exceeds the gain.

- **Trade-offs**: each index speeds some reads, and slows every write that touches it, takes cache memory, and lengthens maintenance.
- **Failure modes**: one index per column; near duplicates; an index that the query cannot use because of a cast; a blocking build in production; a claim based on an empty table.
- **Validate**: plan and logical reads before and after, write latency, index size and validity. See [indexing](../fundamentals/indexing.md).

## Caching versus direct database access

| Criterion | Direct | Cache |
|---|---|---|
| Query after tuning | meets the goal | still too slow or too frequent |
| Read to write ratio per key | low | high |
| Staleness | not acceptable | bounded and accepted |
| Reuse | results differ per user | the same result for many |

**Direct** until measurement shows otherwise. Consider first: index, projection, replica, materialized view, HTTP caching. **Cache** when the same expensive answer is requested repeatedly and somebody accepted the staleness.

- **Trade-offs**: less latency and load, against invalidation logic, another failure mode, and bugs that appear only with timing.
- **Failure modes**: stale value stored after an invalidation, stampede at expiry, key without tenant, database unable to survive a cold cache, hiding a query that should be fixed.
- **Validate**: hit rate and database load in production-like traffic, cold start, cache outage, and the races in [caching](../persistence/caching.md).

## Sources
- [Use The Index, Luke: no offset](https://use-the-index-luke.com/no-offset)
- [Fowler: ORM hate](https://martinfowler.com/bliki/OrmHate.html)
- [PostgreSQL: index types](https://www.postgresql.org/docs/current/indexes-types.html)
- [AWS: caching challenges and strategies](https://aws.amazon.com/builders-library/caching-challenges-and-strategies/)
