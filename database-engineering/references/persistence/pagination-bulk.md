# Pagination, batch and bulk operations

## Keyset (cursor) pagination
```sql
SELECT id, created_at, title FROM documents
WHERE tenant_id = :tenant AND (created_at, id) < (:last_created_at, :last_id)
ORDER BY created_at DESC, id DESC
LIMIT :page_size + 1
```
- The order must end in a unique column, and an index must match filter plus order.
- Fetch one extra row to know if there is a next page. Avoid a `COUNT(*)` per page.
- Without row-value support, or with mixed directions, expand it: `a < :a OR (a = :a AND id > :id)`, and check the plan: some optimizers handle it poorly.
- NULLs in the sort column break the comparison. Exclude them, or sort on a non-null expression that is indexed.
- Cursor precision must equal the column's precision. Microseconds truncated to milliseconds in JSON skip or repeat rows.
- Treat the cursor as untrusted input: opaque, validated, bound to the same filter and order, and never carrying the tenant as authority. Cap the page size on the server.
- A row whose sort key changes between pages can appear twice or not at all. For an export, use a snapshot or an immutable key.

## Batches
A batch reduces round trips. Choose the size by measurement, starting in the hundreds or low thousands of rows. Limits are parameters per statement, packet or request size, lock count and undo or log volume.
- Pass arrays or table-valued parameters instead of generating thousands of placeholders, which also creates one cached plan per list length.
- Decide on partial failure: all or nothing, or per-item results. Many batch APIs return success with some items **unprocessed**, and these must be resent with backoff.
- Deduplicate keys within the batch before an upsert.
- Sort by key, to reduce deadlocks with other writers.

## Bulk load
Use the engine's bulk path (`COPY`, `LOAD DATA`, bulk copy, staged files). Load into a staging table, validate counts and constraints there, then merge with a key. Know what the bulk path skips: triggers, constraint checks and logging differ per engine and option. Refresh statistics afterwards.

## Large updates and deletes
Never one statement over a large live table: it holds locks, grows the log, delays replicas, and a failure rolls back hours.
```text
loop:
  update the next range of keys (fixed width, or the next n keys found by index)
  commit
  stop if replication lag or lock waits exceed the limit, then continue
  save the position
```
- Walk by primary key range. `LIMIT` without an index on the predicate rescans done rows each time, and gets slower.
- Make it idempotent (`WHERE new_col IS NULL`), so that it can be stopped and resumed.
- For deleting most of a table, or by age, partition and drop, or copy the rest and swap.
- Throttle by a signal (lag, latency), not only by a fixed sleep.
- Verify with a query that counts rows still wrong.

## Sources
- [Use The Index, Luke: no offset](https://use-the-index-luke.com/no-offset)
- [PostgreSQL: populating a database](https://www.postgresql.org/docs/current/populate.html)
- [PostgreSQL: row-wise comparison](https://www.postgresql.org/docs/current/functions-comparisons.html#ROW-WISE-COMPARISON)
- [DynamoDB: BatchWriteItem](https://docs.aws.amazon.com/amazondynamodb/latest/APIReference/API_BatchWriteItem.html)
