# Consistency choices

Decide per operation, not per system.

## Strong versus eventual consistency

| Criterion | Strong | Eventual |
|---|---|---|
| Effect of a stale read | money, stock, permission, uniqueness | cosmetic, or corrected later |
| Who reads | the writer, immediately | others, later |
| Latency and distance | one region, or the cost is accepted | several regions, low latency needed |
| During a partition | refuse | answer with old data |

**Strong** when a decision is made on the value read. **Eventual** when the staleness has a stated bound and an owner who accepted it. **In between**: read-your-writes or causal sessions satisfy most user interfaces at less cost.

- **Trade-offs**: strong costs round trips and availability during failures. Eventual costs code: conflict rules, merging, explaining to users.
- **Failure modes**: checking a balance on a replica; "eventual" without monitoring, so that a stopped consumer goes unnoticed; asynchronous indexes used to enforce uniqueness; last-write-wins on counters.
- **Validate**: measure real lag at peak. Test write then read through the same path as the user. Cut the link between replicas and observe.

## Optimistic versus pessimistic concurrency

| Criterion | Atomic statement | Optimistic version | Pessimistic lock |
|---|---|---|---|
| Decision needs | the row itself | data read earlier, even by a person | several rows read now |
| Conflicts | any rate | rare | frequent |
| Duration between read and write | none | seconds to hours | milliseconds |
| Cost of redoing the work | none | low | high |

Try the **atomic conditional statement** first: it often removes the question. **Optimistic** across requests. **Pessimistic** for short, contended, multi-row decisions.

- **Trade-offs**: optimistic has no waiting and no lock leaks, but wastes work when contention is high. Pessimistic wastes none, but queues everyone, can deadlock, and needs timeouts.
- **Failure modes**: the version checked in code and not in the `WHERE`; a blind retry that reapplies a stale result; a lock held during an HTTP call; locking rows that do not exist yet; a retry storm on one hot row.
- **Validate**: race more workers than resources and assert the final state. Measure conflict rate and wait time at the expected contention. See [concurrency control](../persistence/concurrency-control.md).

## Synchronous versus asynchronous persistence

| Criterion | Synchronous | Asynchronous |
|---|---|---|
| The caller needs to know that it is stored | yes | "accepted" is enough |
| Loss on a crash | unacceptable | bounded loss accepted, or a durable queue in front |
| Load | within capacity | peaks far above the average |
| Side effects in other systems | none | yes, through an outbox |

**Synchronous** for the fact itself. **Asynchronous** for its consequences: emails, projections, indexes, analytics. Batching in memory is acceptable for telemetry, not for orders.

- **Trade-offs**: asynchronous absorbs peaks and isolates failures, and adds lag, duplicate delivery, ordering problems and a second place to monitor. Relaxed durability settings (commit without flush) are also asynchronous persistence: fast, with a window of loss.
- **Failure modes**: success returned before the queue has stored the message; an in-process queue lost at deploy; consumers that are not idempotent; a backlog that never drains because the average load exceeds capacity.
- **Validate**: kill the process after the response and look for the data. Deliver twice. Calculate the drain time after a one-hour outage.

## Sources
- [Jepsen: consistency models](https://jepsen.io/consistency/models)
- [Vogels, Eventually consistent](https://www.allthingsdistributed.com/2008/12/eventually_consistent.html)
- [PostgreSQL: asynchronous commit](https://www.postgresql.org/docs/current/wal-async-commit.html)
- [Fowler: optimistic offline lock](https://martinfowler.com/eaaCatalog/optimisticOfflineLock.html)
