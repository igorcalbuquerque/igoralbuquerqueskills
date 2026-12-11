# Implementing concurrency control

Anomalies and the choice of mechanism are in [transactions](../fundamentals/transactions.md). This file covers the code.

## Conditional write
```sql
UPDATE stock SET reserved = reserved + :qty
WHERE sku = :sku AND on_hand - reserved >= :qty
```
The condition and the change are one statement, so no lock is held while the application thinks. Read the affected count. To tell "not enough" from "unknown SKU", look the row up afterwards, inside the same transaction.

For several rows, apply the updates in sorted key order and roll back everything at the first failure. Merge duplicate keys in the request first.

Equivalents: MongoDB `updateOne` with the condition in the filter, DynamoDB `ConditionExpression`, Cassandra lightweight transaction, Redis script, Elasticsearch `if_seq_no`.

## Optimistic version
Use when a person or another request sits between read and write. Compare and increment in the same statement. On conflict, either return the conflict to the caller, or reload and reapply the **intent** (add 5), never the stale result (set to 15). A timestamp is a weak version: two writes in one clock tick look equal.

## Pessimistic lock
```sql
SELECT id FROM accounts WHERE id IN (:a, :b) ORDER BY id FOR UPDATE
```
- Lock first, then read what you decide on. Values read before the lock are stale.
- One lock order for every code path, including jobs and admin tools.
- Set a lock timeout. `NOWAIT` suits user requests, `SKIP LOCKED` suits queues only: for a business rule it hides rows.
- With zero rows found, nothing is locked. Lock a parent row, use an advisory lock, or rely on a constraint.

## Insert races
Check-then-insert is always a race. Declare the unique constraint, insert, and handle the conflict: `ON CONFLICT`, duplicate key error, or `attribute_not_exists`. An upsert that overwrites needs a rule about which write wins.

Catching the unique violation inside a transaction: some engines abort the whole transaction, so use a savepoint or the engine's conflict clause.

## Distributed locks
A lock with a lease can expire while its holder is paused, and two workers proceed. The protected resource must reject the late one with a **fencing token**: a number that grows with each grant and is checked on write. If the resource is a database row, the conditional write alone is usually sufficient, and the lock is only an optimization.

## Work queue in a table
Claim with `FOR UPDATE SKIP LOCKED`, ordered and limited. Either hold the transaction during short work, or record a lease with an expiry and finish with `WHERE id = ? AND lease_token = ?`. Count attempts, park poison messages, and make the handler idempotent, since a lease can expire after the work was done.

## Retry wrapper
```python
for attempt in range(MAX_ATTEMPTS):
    try:
        with begin_transaction() as tx:      # reads and decisions happen inside
            return use_case(tx)
    except TransientConflict:                # by code: 40001, 40P01, 1213, ...
        if attempt == MAX_ATTEMPTS - 1:
            raise
        sleep(random.uniform(0, BASE * 2 ** attempt))
```
The body must have no external side effects. Do not nest it in another transaction: only the outermost unit can be retried.

## Validation
Race at least as many connections as the pool allows against a limit that must not be crossed. Use opposite key orders to provoke deadlocks, repeat the same request concurrently, and kill one participant in the middle. Assert totals at the end.

## Sources
- [PostgreSQL: explicit locking](https://www.postgresql.org/docs/current/explicit-locking.html)
- [MySQL: locking reads](https://dev.mysql.com/doc/refman/8.4/en/innodb-locking-reads.html)
- [Kleppmann: how to do distributed locking](https://martin.kleppmann.com/2016/02/08/how-to-do-distributed-locking.html)
- [SQLAlchemy: configuring a version counter](https://docs.sqlalchemy.org/en/20/orm/versioning.html)
