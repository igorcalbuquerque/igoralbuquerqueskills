# Indexing

An index is a second copy of data that every write maintains. Each one needs a named query that justifies it.

## Before adding one
1. Name the query, its frequency and its current plan.
2. List existing indexes. An extension of an existing index often serves both, and `(a)` is usually redundant next to `(a, b)`, unless it is unique or much smaller.
3. Check usage statistics, remembering that they reset, and that replicas count separately. An index unused on the primary may serve a replica or a monthly job.
4. Estimate the cost: size, write amplification, loss of in-place update optimizations, build time and locks.

## Column order in a composite B-tree
Equality columns first, then the column that provides the **order or range**. After the first range column, later columns only filter entries, they no longer narrow the scan.

For `WHERE tenant_id = ? AND status = ? AND created_at < ? ORDER BY created_at DESC, id DESC LIMIT 50`, the index `(tenant_id, status, created_at DESC, id DESC)` reads 50 entries and stops. With `status` last, it reads every status and discards. When `status` is an `IN` list, order is lost and the sort comes back: weigh reading extra entries in order against sorting.

Among equality columns, order matters little for one query. Choose the order that lets other queries use the prefix. "Most selective first" is not a general rule.

## Selectivity and shape
- A low-selectivity column alone is rarely useful. It is useful for a **rare value**: a partial or filtered index on `status = 'pending'` is small and stays hot.
- **Covering** index: carries the selected columns so that the table is not visited. Good for hot narrow reads, at the price of size and more frequent maintenance.
- **Expression** index: must match the query's expression exactly. Prefer rewriting the predicate when possible.
- **Unique** index: is a constraint first. Uniqueness by application check is a race.
- **Foreign keys**: many engines do not index the referencing side. Without it, parent deletes and joins from the parent scan the child.
- Substring, full-text, JSON containment, geometry and similarity need specialized types, not a B-tree.

## Beyond relational engines
- Secondary indexes in partitioned stores are either **local** (a query without the partition key asks every partition) or **global** (often asynchronous, so reads can be stale). Ask which, and what happens to base writes when the index falls behind.
- Multikey and array indexes hold one entry per element. Two arrays in one compound index may be forbidden.
- Approximate vector indexes trade recall for speed, and a selective filter can return fewer than k results.
- Columnar engines use sort order, zone maps and skip indexes. They skip blocks rather than find rows.

## Why an index is not used
Function or implicit cast on the column, mismatched collation, predicate not provably inside a partial index, leading column missing, too many matching rows, small table, stale statistics, plan cached for other parameters, index invalid or still building, or hidden. Read the plan before forcing anything. Hints freeze a decision that data growth will invalidate.

## Building and removing safely
- Use the engine's online build. Know its failure mode: some leave an invalid index that still costs writes.
- Afterwards verify that the index is valid, that the target plan uses it, and that write latency is acceptable.
- Before dropping, hide or disable the index where supported, and watch a full business cycle.

## Justification to record
Query served, plan and logical reads before and after, size, expected write overhead, build method, and how to remove it.

## Sources
- [Use The Index, Luke: concatenated keys](https://use-the-index-luke.com/sql/where-clause/the-equals-operator/concatenated-keys)
- [PostgreSQL: multicolumn indexes](https://www.postgresql.org/docs/current/indexes-multicolumn.html)
- [PostgreSQL: partial indexes](https://www.postgresql.org/docs/current/indexes-partial.html)
- [MySQL: how MySQL uses indexes](https://dev.mysql.com/doc/refman/8.4/en/mysql-indexes.html)
- [MongoDB: the ESR guideline](https://www.mongodb.com/docs/manual/tutorial/equality-sort-range-guideline/)
