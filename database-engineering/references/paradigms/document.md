# Document databases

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
The unit of storage, atomicity and usually of billing is one nested document. A good model makes the document equal to the aggregate: the smallest thing that must change together. Then most writes need no transaction, and most reads are one lookup.

Fields can differ between documents. That moves the schema to every reader and writer; it does not remove it. Treat "schemaless" as "no schema change lock", not as "no schema".

## Limitations
- No foreign keys. Orphans and stale copies are the application's duty, including on delete.
- Joins exist in some engines (`$lookup`, pipeline subqueries), but they are a query feature, not the basis of a model.
- Document size has a hard cap, between 1 MiB and 16 MiB in the engines here. An update may rewrite or bill the whole document.
- Uniqueness is limited to one collection, sometimes to one shard, and is absent in some editions.
- Field names are stored in each document, so a rename is a data migration.
- Null, missing and wrong type are three different states, and engines treat them differently in filters, sorts and unique indexes.

## Consistency guarantees

| Scope | Typical guarantee |
| --- | --- |
| One document | atomic write; readers never see a half-applied update |
| Multi-document update without a transaction | each document atomic, the set is not |
| Multi-document transaction | supported, with limits on time and contention. Isolation differs: snapshot allows write skew, serializable does not |
| Replica or cached read | may be stale, sometimes rolled back later |
| Denormalised copies | eventual, and only if you built the propagation |

Read the engine file for the default. It is often weaker than people assume from the word "ACID".

## Access patterns that fit
- Fetch or save one aggregate by ID.
- List aggregates of one owner, filtered and sorted by known fields, with a matching compound index.
- Records whose attributes vary by type (catalogue items, form answers, events).
- A read-optimised projection of data that has its authority elsewhere.

## Access patterns that do not fit
- Invariants across many aggregates, such as ledgers with double entry or seat allocation over several documents.
- Reports that group and join arbitrary fields. Export to an analytical store.
- Many writers on one document, such as global counters or a chat room with embedded messages.
- Many-to-many relations traversed in both directions with changing depth.

## Design procedure
1. List each operation with its rate, latency goal, result size, and whether it may read stale data.
2. Write down the invariants. For each one, name the single document that can hold it. If there is none, decide between a transaction, a guard document, or a relational engine.
3. For each relation decide with this table:

| Question | Embed | Reference |
| --- | --- | --- |
| Is the number of children bounded by a business rule? | yes | no or unknown |
| Is it always read with the parent? | yes | no |
| Does it change independently or very often? | no | yes |
| Is it shared by several parents? | no | yes |
| Does it need its own access rules? | no | yes |

4. Duplicate a field only when a named query needs it. Record who owns it, how copies are refreshed, and how much staleness is accepted. Snapshots (price at the time of purchase) are facts, not copies, and must not be refreshed.
5. Estimate the maximum document size and growth after two years, not the average of today.
6. Design indexes from the queries: equality fields, then sort, then range. Add a unique tiebreaker for pagination.
7. Choose the ID. Random IDs spread writes; increasing IDs or an increasing indexed field can create a hotspot in range-partitioned engines.
8. Add server-side validation if the engine has it, plus validation at the application boundary. Add a schema version field when shapes will change.
9. Plan the migration path: tolerant readers, new writers, throttled backfill, removal.

## Failure modes
- **Unbounded array**: fine in tests, then slow, then the write fails at the size cap, in production, for the largest customer.
- **Relational transfer**: one collection per table and joins in application code gives N+1 reads without referential integrity.
- **Everything embedded**: each small change contends on, and rewrites, one large document.
- **Lost update**: read the document, change it in memory, write it all back. Use field-level operators, or a version condition.
- **Object injection**: a client-supplied JSON object used as a filter value becomes an operator in engines whose filters are objects. Check scalar types first.
- **Mixed shapes**: new code assumes a field that old documents lack. They then vanish from a sort, or break a parser.
- **Drifting copies**: the update of the copy fails after the update of the source. Use a transaction, an outbox, or change streams, plus a reconciliation job.
- **Tenant leak**: one query forgets the tenant filter, and no database policy stops it. Centralise access.

## Validation
- Query the real distribution of field types, missing fields, document sizes and array lengths before and after a change.
- Run each hot query with the engine's plan tool. Examined entries should be close to returned documents.
- Race the invariant: many parallel writers, then assert the final state.
- Feed old-shape documents to the new code in tests, and new-shape documents to the old code if a rolling deploy mixes them.
- Run a reconciliation query that compares each denormalised field with its source.
- Attempt cross-tenant reads and writes through each entry point, including the client SDK where one exists.

## Engines covered
- [MongoDB](../engines/mongodb.md): rich queries, aggregation and multikey indexes, 16 MiB documents, tunable read and write concern, self-hosted or Atlas. Transactions are snapshot based. Unindexed queries run and scan.
- [Firestore](../engines/firestore.md): serverless, direct client access with Security Rules, real-time listeners and offline use, 1 MiB documents, serializable transactions, cost per operation. Standard edition refuses unindexed queries; Enterprise edition scans.
- [DynamoDB](../engines/dynamodb.md) stores nested items too, but it is designed by key. Start from [key-value](key-value.md).

## Sources
- [MongoDB: avoid unbounded arrays](https://www.mongodb.com/docs/manual/data-modeling/design-antipatterns/unbounded-arrays/)
- [MongoDB: read isolation, consistency and recency](https://www.mongodb.com/docs/manual/core/read-isolation-consistency-recency/)
- [MongoDB: limits and thresholds](https://www.mongodb.com/docs/manual/reference/limits/)
- [Firestore: editions overview](https://docs.cloud.google.com/firestore/native/docs/editions-overview)
- [Firestore: data contention in transactions](https://docs.cloud.google.com/firestore/native/docs/transaction-data-contention)
- [Firestore: best practices](https://docs.cloud.google.com/firestore/native/docs/best-practices)
