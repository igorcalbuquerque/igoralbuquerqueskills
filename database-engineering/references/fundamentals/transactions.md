# Transactions and consistency

Concepts that hold across engines. Defaults, error codes and locking details are in the engine files: names such as REPEATABLE READ do not mean the same thing in two products.

## Anomalies to check against an invariant

| Anomaly | Shape | Smallest fix |
|---|---|---|
| Lost update | two sessions read 10, both write 11 | one atomic conditional write, version check, or lock before reading |
| Write skew | each reads a shared condition, then writes a **different** row | materialize the conflict in one row, or serializable isolation |
| Phantom | a rule about rows that do not exist yet ("no overlapping booking") | unique or exclusion constraint, or serializable |
| Non-repeatable read | two statements see different commits | one statement, or snapshot isolation |
| Dirty read | reads data that is later rolled back | any level at or above read committed |
| Read-your-writes failure | write to primary, read from replica | read from primary, or wait for the replication position |

Snapshot isolation prevents lost updates in many engines by aborting, but **does not prevent write skew**. Locking existing rows does not protect a rule about absent rows.

## Choosing the mechanism
Work down this list and stop at the first that covers the invariant:
1. **Constraint**: unique, check, foreign key, exclusion. Holds against every writer, including the ones not written yet.
2. **Single conditional write**: `UPDATE ... SET qty = qty - n WHERE id = ? AND qty >= n`, conditional put, compare-and-set. Then check the affected count: zero rows is a business outcome, not a success.
3. **Optimistic version** across a user think time or a read in another request.
4. **Pessimistic lock** when the decision needs several rows and conflicts are common.
5. **Serializable** when the rule spans rows you cannot name in advance, with retries, and only if every writer of that rule uses it.
6. **Saga or reconciliation** when no single store owns the invariant.

## Transaction boundaries
- The boundary belongs to the use case, not to each repository method. A repository that commits internally cannot take part in a larger unit.
- Keep network calls, user interaction and heavy computation outside. Locks and snapshots live as long as the transaction does.
- A transaction that calls an external service gets neither atomicity nor a safe retry. Use an outbox, see [outbox and idempotency](../persistence/outbox-idempotency.md).
- Take locks in one global order, for example sorted by primary key. Sorting in the application is not enough if one multi-row statement locks in plan order.
- Do not swallow an error inside a transaction and continue: some engines have already aborted it, others keep a half-done unit open.
- Nested "transactions" in most libraries are savepoints, or are silently ignored. Check which.

## Retries
Retry only what is known to be transient: serialization failure, deadlock victim, throttling, lost connection **before** commit was sent. Rerun the whole transaction, including the reads that fed its decisions.

**Unknown outcome**: if the connection fails during commit, the commit may have happened. A blind retry can apply it twice. The operation must be idempotent, or the retry must first look for its effect.

Bound the attempts, use exponential backoff with jitter, and retry at one layer only. Three layers with three attempts each turn one request into 27 under overload.

## Consistency in distributed stores
- **Linearizable**: a read sees the latest completed write. **Causal**: effects follow causes. **Eventual**: replicas converge if writes stop, with no promise about what a read sees meanwhile.
- With N replicas, R + W > N makes read and write quorums overlap. It does not give transactions, nor protect from last-write-wins discarding a concurrent write.
- CAP applies during a partition. In normal operation the trade is latency against consistency.
- Conflict resolution by timestamp loses data silently and depends on clocks. Ask which of two concurrent writes the business wants, and whether they can be merged.
- State per operation what staleness is acceptable, in time and in effect: "a product description may be a minute old; a balance used to authorize may not".

## Proving it
A sequential test cannot show a race. Use at least two real connections, force the interleaving with a barrier or with explicit steps, repeat, and assert the invariant on the **final state**, not only on return values. See [testing](../persistence/testing.md).

## Sources
- [Berenson et al., A critique of ANSI SQL isolation levels](https://arxiv.org/abs/cs/0701157)
- [Jepsen: consistency models](https://jepsen.io/consistency/models)
- [Hermitage: testing transaction isolation levels](https://github.com/ept/hermitage)
- [Amazon Builders' Library: timeouts, retries and backoff with jitter](https://aws.amazon.com/builders-library/timeouts-retries-and-backoff-with-jitter/)
- [PostgreSQL: transaction isolation](https://www.postgresql.org/docs/current/transaction-iso.html)
