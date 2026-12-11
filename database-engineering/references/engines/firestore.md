# Firestore

Versions covered: Standard edition, Enterprise edition in Native mode (GA April 2026), Enterprise with MongoDB compatibility; Datastore mode only mentioned · Checked: 2026-12-10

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
Good for web and mobile apps that read directly from the client with real-time listeners and offline cache, for serverless backends that want no connection pool, and for data that is naturally per-user or per-tenant documents.

Poor for ad hoc analytics, high-rate updates to one document, strictly sequential keys at high write rates, and relational reporting. Cost follows operations, so a chatty design is a billing problem before it is a latency problem.

**The edition changes the answer to most questions.** Edition and mode are fixed at database creation.

| | Standard | Enterprise, Native mode |
| --- | --- | --- |
| Query without an index | fails, error links to the index to create | runs as a full collection scan |
| Single-field indexes | automatic for every field | none by default |
| Unique indexes | no | yes |
| Implicit tiebreak on `__name__` | yes | **no**: order of ties can vary |
| Read billing | per document returned (and some index reads) | per 4 KiB read unit of data scanned |
| Write billing | per document | per 1 KiB write unit, index entries charged separately |
| Server transaction default | pessimistic locks | optimistic |
| Pipeline queries: joins, DML, text and geo search | no | yes, without real-time or offline |

## Discover first
Read-only, safe in production.

```bash
gcloud firestore databases list --project=PROJECT_ID
gcloud firestore databases describe --database=DATABASE_ID --project=PROJECT_ID
#   check databaseEdition, type, locationId, concurrencyMode, pointInTimeRecoveryEnablement, deleteProtectionState
gcloud firestore indexes composite list --database=DATABASE_ID --project=PROJECT_ID
gcloud firestore indexes fields list --database=DATABASE_ID --project=PROJECT_ID   # exemptions and TTL
gcloud firestore backups schedules list --database=DATABASE_ID --project=PROJECT_ID
```

In the repository read `firebase.json`, `firestore.rules`, `firestore.indexes.json`. Then establish which path each caller uses: **client SDK** (Security Rules apply) or **server/Admin SDK** (rules do not apply).

## Data modeling and types
- **Path is identity.** A document is addressed by its path. Subcollections are independent: deleting a parent, by call or by TTL, does not delete them, and they keep existing under a missing parent.
- **Embed or subcollection.** A map or array is read and billed with its document. Use a subcollection for anything that grows, is paged, or has different access rules. Rules grant a whole document, not fields, so split private fields into their own document.
- **IDs**: use automatic IDs or a random or hashed prefix. Sequential IDs (`customer1`, `customer2`) create hotspots.
- **Uniqueness**: on Standard, make the unique value the document ID of a guard document (`usernames/{name}`) and create it with `create()` in the same transaction as the entity. A query-then-insert outside a transaction races. Enterprise has unique indexes. There, a missing field is stored as null, so only one document may lack it.
- **Money**: no decimal type on Standard. Use 64-bit integer minor units. Decimal128 exists only on Enterprise. In JavaScript, integers above 2^53 lose precision unless the server SDK is told to return BigInt.
- **Time**: timestamps keep microseconds; finer precision is rounded down. Use `serverTimestamp()`. In a listener, the local snapshot shows it as null until the server confirms.
- **Missing and null differ.** On Standard, a document without a field is absent from that field's index, so `orderBy("f")` or a range on `f` silently drops it. `!=` and `not-in` also exclude missing fields. Write an explicit null or default if the document must appear.
- **Strings** compare by UTF-8 bytes. There is no case-insensitive collation: store a normalised copy.
- **Standard truncates indexed values at 1500 bytes**, so queries on longer values may return inconsistent results.
- Arrays cannot directly contain arrays on Standard.

## Querying
Queries are built by method calls, so there is no string injection. Validate which field names and operators a caller may choose, and never use user input containing `/` as a document ID.

```js
const { FieldPath } = require("firebase-admin/firestore");
// keyset pagination; state the tiebreaker explicitly so it also works on Enterprise
let q = db.collection("orders").where("tenantId", "==", tenantId)
  .orderBy("createdAt", "desc").orderBy(FieldPath.documentId(), "desc").limit(50);
if (cursor) q = q.startAfter(cursor.createdAt, cursor.id);
```

- **Never use `offset`.** Skipped documents are still read, and billed.
- **Counting**: `count()`, `sum()`, `average()` read index entries, not documents. They include only indexed documents, do not support real-time listeners, and fail with `DEADLINE_EXCEEDED` after 60 s.
- **Standard restrictions**: 30 disjunctions after expansion to disjunctive normal form (`in`, `or`, `array-contains-any` multiply); one `array-contains` per disjunction; one `!=` or `not-in` per query, `not-in` up to 10 values, not combined with `in`, `or` or `array-contains-any`; at most 100 filters plus sort orders.
- Range filters on several fields have been allowed since 2024. They need a manual index, and index entries read are billed.
- **Pipelines** (Enterprise) run stages in written order: `limit` before `sort` limits first. They do not use `array-contains` or vector index types, so such expressions can be slower than the Core query form.
- **Collection group queries** match every collection with that ID at any depth, and need a collection group index.
- **Writes**: `set()` without `{ merge: true }` replaces the whole document. `update()` fails if it is missing, and needs dot paths for nested keys; passing a nested map replaces that map.
- **Bulk**: use `BulkWriter` (server). It is faster than batches and it is not atomic.

## Indexing
**Standard.** Each scalar field gets ascending and descending indexes, each array an array-contains one, recursively for maps. Combining equality with a range or a sort on another field needs a composite index (max one array field). Order: equality fields, then sort fields, then range fields.

Every indexed field adds write latency and storage. Exempt with `fieldOverrides`:
- long text that is never filtered,
- large maps or arrays (40,000 index entries per document),
- **monotonic fields such as `createdAt` in high-write collections**. An indexed sequential field caps the collection at about 500 writes per second. If you must query by it, use a sharded prefix field.
- TTL fields.

**Enterprise.** Create every index your queries need. Options: non-sparse (default; missing stored as null), sparse, unique, array-contains, vector, text, geospatial. `__name__` is not appended for you: add it when used as tiebreaker.

Index builds run online. On Standard a query that needs the index fails until the build ends; on Enterprise it scans. So deploy indexes, wait until `READY`, then deploy code. The emulator does not track composite indexes and runs any valid query, so a missing index shows up only against a real database. It also does not enforce every production limit.

## Consistency and transactions
- Reads and queries are strongly consistent on the server. A client with offline persistence can return cached data: check `snapshot.metadata.fromCache`.
- Transactions are **serializable** in Native mode, for both editions.

| Caller | Concurrency control |
| --- | --- |
| Server SDK, Standard default | pessimistic: reads lock documents; other writers wait |
| Server SDK, Enterprise default | optimistic: verified at commit, retried |
| Web and mobile SDK, any database | optimistic always, whatever the database setting |

Inspect or change it with `gcloud firestore databases update --concurrency-mode=OPTIMISTIC|PESSIMISTIC`.

- All reads come before all writes in a transaction, and a read never sees the transaction's own writes.
- The function can run several times: no side effects inside. SDKs retry a limited number of times, then return `ABORTED` (too much contention). With REST or RPC you must implement the retry.
- Lock wait deadline is 20 s. Total is 270 s, with a 60 s idle expiry. Never call external services inside.
- Transactions fail offline. Batched writes work offline, queue, and are sent later.
- Offline writes to the same document resolve as last write wins. Use a transaction, or a rule that checks a version field.
- A retried call after a timeout can apply `increment()` twice. Put an operation ID document in the same transaction.

**MongoDB compatibility is not MongoDB.** Connect with `retryWrites=false`, because retryable writes are unsupported. Default transactions are snapshot isolation, so write skew is possible; use read concern `linearizable` to prevent it. No `collation`, `$merge`, `$out`, wildcard indexes, validators or Decimal128 arithmetic. An index created without multikey does not become multikey, and an index on `_id` is not automatic although uniqueness is enforced.

## Performance
Evidence comes from Query Explain (server SDKs), Query Insights and Key Visualizer.

```js
const plan = await q.explain({ analyze: false });  // plan only, billed as 1 read
const full = await q.explain({ analyze: true });   // EXECUTES the query and is billed as such
console.log(full.metrics.executionStats);          // index entries scanned, documents scanned, read operations
```

- Compare entries scanned with results returned. A large gap means a missing composite index and index merging.
- On Enterprise look for a collection scan. It will not fail, it will just cost read units in proportion to collection size.
- **Hotspotting**: high rates on lexicographically close keys, on new collections, or on a monotonic indexed field. Splitting takes minutes of sustained load, so ramp traffic gradually and do not cut over to an empty collection.
- **Hot document**: there is no fixed write limit per document; it depends on contention and index count. Use a sharded counter (N documents, sum on read) when load tests show contention.
- **Queue pattern**: polling the oldest item and deleting it makes each query skip deleted index entries. Start the query from a stored checkpoint, or use a real queue.

**Cost model.** Standard, per request: one read per document returned, minimum one read even when empty. Index reads are free for queries with at most one range field, otherwise one read per 1000 entries. `count()` is one read per 1000 entries. Each `get()` or `exists()` in rules adds reads. Listeners charge per changed document, and a full new query after being disconnected for over 30 minutes, or at every reconnect without offline persistence.

## Schema change and operations
- **No DDL.** Readers must tolerate old shapes. Dual-read, backfill with `BulkWriter` in randomised key order, then remove.
- **Rules and indexes are code.** `firebase deploy --only firestore:rules,firestore:indexes`. Review whether the deploy offers to delete indexes that are not in the file.
- **Standard to Enterprise** means a new database plus import/export or the Dataflow template. Indexes, TTL and backups do not migrate. Unindexed queries start to work and to scan, so recreate the indexes before the load.
- **Recovery**: PITR keeps 7 days at one-minute granularity and must be enabled beforehand; without it only the past hour is readable. Scheduled backups are separate. Enable delete protection.
- **TTL** deletes typically within 24 hours and not in order. It is billed as deletes, triggers listeners and functions, and leaves subcollections. Filter expired documents in queries.

**Security Rules**
- Server client libraries and the Admin SDK **bypass rules** and authenticate with IAM. Backend code must do its own tenant and role checks. IAM grants are per database, not per collection.
- Rules are not filters. A query is rejected unless its own constraints prove that every possible result is allowed. The client must send `where("ownerId", "==", uid)`.
- `allow read` covers both `get` and `list`. Separate them to prevent enumeration, and cap `request.query.limit`.
- Validate writes: `request.resource.data.keys().hasOnly([...])`, types, and `diff()` for immutable fields. Overlapping `match` blocks are OR-ed, so one permissive wildcard defeats the others.

```text
match /tenants/{t}/orders/{id} {
  allow get, list: if request.auth.token.tenant == t;
  allow update: if request.auth.token.tenant == t
    && request.resource.data.diff(resource.data).affectedKeys().hasOnly(['status', 'updatedAt']);
}
```

## Limits

| Limit | Value |
| --- | --- |
| Document size | 1 MiB (16 MiB only with MongoDB compatibility) |
| API request, and so a commit | 10 MiB |
| Map and array nesting / subcollection depth | 20 / 100 |
| Transaction time | 270 s total, 60 s idle |
| Field transforms on one document per commit | 500 |
| Index entries per document | 40,000, and 8 MiB in total |
| Composite indexes (Standard) or indexes (Enterprise) | 1000 with billing, 200 without |
| Query memory (Standard) | 128 MiB |
| Rules document access calls | 10 per single-document or query request, 20 per transaction or batch |
| Rules expressions evaluated per request | 1000 |
| Vector dimensions | 2048 |

The quotas page no longer lists a 500-write cap per batch or a 1 write/s cap per document. Both are still widely quoted.

## Version-dependent features

| Feature | Since/changed in | Note |
| --- | --- | --- |
| Range filters on multiple fields | GA 2024-07 | index entries become billable |
| Enterprise Native mode and pipelines | GA 2026-04 | preview from 2026-01 |
| Joins with subqueries in pipelines | 2026-04 | Enterprise |
| Emulator support for Enterprise edition | 2026-04 | choose the edition at start |
| Text and geospatial search | GA 2026-10-19 | Enterprise |
| Pipeline DML (insert, upsert, update, delete) | GA 2026-10-22 | atomic only inside a transaction |

## Common mistakes
- Trusting rules in an Admin SDK backend -> cross-tenant access -> check authorization in code on each call.
- Porting Standard habits to Enterprise -> silent full scans and cost -> create indexes first, then Query Explain.
- Sorting by an optional field -> documents vanish from results -> always write the field.
- Paginating with `offset` -> linear cost -> cursors with a document ID tiebreaker.
- Sequential IDs or indexed timestamps at high write rates -> hotspot and contention -> scatter IDs, exempt the field.
- Deleting a parent -> orphaned subcollections -> recursive delete from a server tool.
- `set()` for a partial change -> other fields erased -> `update()` or `{ merge: true }`.
- Reading by query then creating -> duplicates -> deterministic document ID with `create()`.
- Listening to a whole collection -> unbounded reads -> filter and `limit()`.

## Validation
- **Rules**: run `@firebase/rules-unit-testing` against the emulator for owner, other tenant, anonymous, and list without a filter. Include a case that must be denied for each collection.
- **Edition**: start the emulator in the same edition as production.
- **Indexes**: run each production query against a real staging database, where missing indexes surface.
- **Plans and cost**: `explain({ analyze: true })` on representative data; assert read operations do not grow with the collection.
- **Concurrency**: run parallel transactions against one document; assert the invariant and count `ABORTED`.
- **Backfill**: compare `count()` of the collection with `count()` filtered on the new field.

## Sources
- [Editions overview](https://docs.cloud.google.com/firestore/native/docs/editions-overview)
- [Enterprise: Core and Pipeline operations](https://firebase.google.com/docs/firestore/enterprise/pipelines-overview)
- [Enterprise index overview](https://firebase.google.com/docs/firestore/enterprise/index-overview-native)
- [Standard index types](https://firebase.google.com/docs/firestore/query-data/index-overview)
- [Quotas and limits](https://docs.cloud.google.com/firestore/quotas)
- [Queries and Standard limitations](https://docs.cloud.google.com/firestore/native/docs/query-data/queries)
- [Aggregation queries](https://docs.cloud.google.com/firestore/native/docs/query-data/aggregation-queries)
- [Pipeline operations](https://docs.cloud.google.com/firestore/native/docs/pipeline/overview)
- [Data contention in transactions](https://docs.cloud.google.com/firestore/native/docs/transaction-data-contention)
- [Transactions and batched writes](https://docs.cloud.google.com/firestore/native/docs/manage-data/transactions)
- [Best practices](https://docs.cloud.google.com/firestore/native/docs/best-practices)
- [Query Explain](https://docs.cloud.google.com/firestore/native/docs/query-explain)
- [Data types](https://docs.cloud.google.com/firestore/native/docs/concepts/data-types)
- [TTL policies](https://docs.cloud.google.com/firestore/native/docs/ttl)
- [Point-in-time recovery](https://docs.cloud.google.com/firestore/native/docs/pitr)
- [Standard pricing](https://cloud.google.com/firestore/pricing)
- [Enterprise pricing](https://cloud.google.com/firestore/enterprise/pricing)
- [MongoDB compatibility: behavior differences](https://docs.cloud.google.com/firestore/mongodb-compatibility/docs/behavior-differences)
- [Standard to Enterprise migration](https://firebase.google.com/docs/firestore/enterprise/migrate-standard-to-enterprise)
- [Security Rules: securely query data](https://firebase.google.com/docs/firestore/security/rules-query)
- [Emulator: differences from production](https://firebase.google.com/docs/emulator-suite/connect_firestore)
- [Release notes](https://docs.cloud.google.com/firestore/docs/release-notes)
