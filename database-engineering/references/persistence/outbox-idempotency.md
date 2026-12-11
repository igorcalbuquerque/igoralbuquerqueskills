# Idempotency and the transactional outbox

Networks deliver requests zero, one or several times. Exactly-once *effect* comes from at-least-once delivery plus an idempotent receiver.

## Idempotency key
1. The **client** creates the key once per business intent and repeats it on every retry. A key created on the server, per attempt, protects nothing.
2. Insert the key in the **same transaction** as the effect, with a unique constraint on `(caller, key)`.
3. Store a fingerprint of the request. The same key with a different payload is an error, not a replay.
4. Store the outcome, and return it on replay.
5. Decide on retention. After expiry the key protects nothing, so it must outlive the longest retry, including manual ones.

```sql
INSERT INTO idempotency_keys (caller_id, key, request_hash) VALUES (:caller, :key, :hash)
ON CONFLICT DO NOTHING;
-- 1 row: first time, do the work and store the result before commit
-- 0 rows: read the stored row, compare the hash, return the stored result
```
A concurrent duplicate waits on the unique index until the first commits or rolls back (PostgreSQL, InnoDB). If the first rolled back, the second becomes the first. Under snapshot isolation the waiting session may get a serialization error, or not see the committed row: use read committed here, or retry.

Deterministic failures (insufficient funds) may be stored as outcomes. Transient failures must not be.

Natural idempotency is simpler where it exists: set a state instead of adding to it, use the business id as primary key, or make a transition conditional (`WHERE status = 'pending'`).

## Transactional outbox
Problem: the database commit and the publish cannot be atomic. Publishing first announces what may roll back. Publishing afterwards loses the message if the process dies.

1. Write the event to an outbox table in the same transaction as the change.
2. A relay reads committed rows, publishes, and marks them. Use polling with `SKIP LOCKED`, or change data capture on the log.
3. Consumers deduplicate by event id, since the relay can publish twice.

Details that go wrong:
- **Sequence gaps and order**: ids are assigned before commit, so id 11 can become visible before id 10. A relay that remembers "last id" skips 10 forever. Mark each row, or use the log.
- Order is per aggregate at best. Partition by aggregate id, and do not let one poison event block everyone without an alert.
- Delete or partition away published rows. Queue tables bloat.
- Store the event content, not a pointer to a row that may have changed since.
- An outbox is needed only if the message must not be lost. If it may be, publishing after commit is simpler.

## Inbox on the consumer
Insert the event id into a table with a unique key in the same transaction as the effect. A conflict means it was already processed. Acknowledge to the broker after commit.

## Several stores
Change data capture or an outbox feeds caches, search indexes and analytics from one source of truth. Writing to two stores from application code (dual write) leaves them different after any partial failure. For a multi-step process use a saga: local transactions with compensations that are themselves idempotent. Compensation is a new business action, and others may have seen the intermediate state.

## Validation
Send the same key twice in sequence and concurrently. Send the same key with another payload. Kill the process between commit and publish, and between publish and mark. Deliver events twice and out of order. Assert one effect.

## Sources
- [microservices.io: transactional outbox](https://microservices.io/patterns/data/transactional-outbox.html)
- [Stripe: designing robust APIs with idempotency](https://stripe.com/blog/idempotency)
- [Debezium: outbox event router](https://debezium.io/documentation/reference/stable/transformations/outbox-event-router.html)
- [Helland, Life beyond distributed transactions](https://www.cidrdb.org/cidr2007/papers/cidr07p15.pdf)
