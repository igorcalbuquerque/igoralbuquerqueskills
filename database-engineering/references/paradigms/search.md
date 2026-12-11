# Search databases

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
Documents are analysed into terms and stored in an inverted index, next to columnar values for sorting and aggregation. One request combines relevance ranking, exact filters, facets, highlighting and, in current engines, vector similarity.

A search engine is a **secondary store**: a projection of data owned by another database. Design it so that deleting the whole index is an inconvenience measured in hours and not a loss.

Before adding one, test the full-text features of the primary database. PostgreSQL text search and trigram indexes cover many product searches, with no synchronization to operate.

## Limitations
- No multi-document transactions, no uniqueness apart from the document id, no relational joins.
- Writes become searchable after a refresh, not on acknowledgement.
- Most mapping decisions are permanent. A new type, analyzer or shard count means a full reindex.
- Deep offset pagination is capped, and group counts over many shards are approximate.
- Denormalized documents multiply writes: renaming one category can update a million documents.
- Analyzers, synonyms and scoring need maintenance for each language.

## Consistency guarantees

| Question | Elasticsearch and OpenSearch |
|---|---|
| Acknowledged write survives a crash | yes with the default translog setting |
| Visible to get by id | at once |
| Visible to search | after a refresh, 1 s by default |
| Atomic unit | one document. Bulk is not atomic and reports errors per item |
| Conflict control | sequence number and primary term, or an external version |
| Failed shard during a search | HTTP 200 with partial results by default |
| Agreement with the source database | whatever the pipeline provides. The engine knows nothing about it |

State the accepted lag as a number, such as "99% of changes searchable within 5 s", and measure it.

## Access patterns that fit
- Search boxes with ranking, typo tolerance and suggestions.
- Catalogues with many optional filters and facets.
- Logs and events by time range, with retention by dropping whole indices.
- Hybrid lexical and vector retrieval.
- Back-office lookup across entities that live in several databases.

## Access patterns that do not fit
- System of record, balances, stock, permissions, or any decision that needs the current value.
- Read-after-write screens, such as a list that must include the item just saved. Read from the source or add the item in the client.
- Exact financial totals and distinct counts.
- Exports of everything through page numbers.
- High-rate counters and other frequent small updates. Each one rewrites the document.

## Design procedure
1. Write down the searches: text fields, filters, sorts, facets, expected ranking, and acceptable lag.
2. Name the owner of each field in the source, and define one document per search result. Copy in what is filtered, sorted or displayed.
3. Estimate fan-out: how many documents change when a parent row changes. If the number is large, keep the attribute out and resolve it at query time by id.
4. Write an explicit mapping with dynamic fields rejected. Use exact-match types for identifiers, tenants and status.
5. Use the source key as document id, which makes every write idempotent.
6. Choose the feed:

| Feed | Result |
|---|---|
| Application writes to both | loses and reorders updates. Avoid |
| Outbox in the same transaction, then a worker | correct and simple. The default |
| Change data capture from the log | correct, covers writes outside the application, more infrastructure |
| Periodic job by `updated_at` | simple. Misses hard deletes and late commits unless it overlaps and reconciles |

7. Carry a version that increases per row, and use external versioning. Reject older events. Represent deletes so that a late update cannot revive the document.
8. Put an alias between the application and the index from the first day. Build the rebuild job first, because the initial load, mapping changes and disaster recovery all use it.
9. Size shards by data and not by tenant or day. Use rollover for time-based data.
10. Apply tenant and permission filters on the server, in a clause separate from the user's text. Load sensitive fields from the source after the search.
11. Decide what the product does when search is down: a reduced database query, or a clear message. Do not let the failure block writes to the source.

## Failure modes
- **Dual-write divergence**: one of the two writes fails, or two requests arrive in a different order. Nobody sees it until a customer does.
- **Revived document**: an update arrives after the delete and after the engine forgot the deleted version.
- **Silent bulk loss**: the request returns success, and no code reads the item errors.
- **Mapping explosion**: user-supplied keys become fields until writes are rejected.
- **Poison message**: one document with a wrong type blocks the consumer. Use a dead-letter queue with an alert.
- **Missing catch-up at the swap**: changes made during the reindex exist only in the old index.
- **Oversharding**: thousands of small shards exhaust the cluster with little data.
- **Query injection**: user text parsed as query syntax reads other fields or tenants.
- **Leak through the index**: a field removed from the API is still returned in `_source`, highlights or suggestions.
- **Deep pages**: a crawler requests page 5,000, and each request costs more than the last.

## Validation
- **Reconciliation job**: compare counts per tenant and period, then ids and versions, with the source. Repair automatically and alert on the trend.
- **Out-of-order test**: shuffle and duplicate a recorded stream of changes with deletes. The final index must equal the source.
- **Crash test**: stop the worker between the read and the acknowledgement, then restart. Nothing is lost.
- **Rebuild test**: run the full rebuild and alias swap in staging under live writes. Record the duration.
- **Lag**: measure commit to searchable, and alert on the oldest unprocessed event.
- **Isolation**: hostile query text, get by id, facets and suggestions as another tenant.
- **Relevance**: a versioned set of judged queries, run on every change of analyzer, mapping or boost.
- **Partial failure**: stop one node and check that the application notices incomplete results.

## Engines covered
- [Elasticsearch](../engines/elasticsearch.md): the larger feature set for vectors and ES|QL. Document-level security requires a paid subscription, and some defaults depend on the license.
- [OpenSearch](../engines/opensearch.md): forked from Elasticsearch 7.10, Apache 2.0, with document-level security included. Vector syntax, point in time and lifecycle APIs differ, so examples are not interchangeable.

For similarity search without lexical needs, see [vector](vector.md).

## Sources
- [Elasticsearch: near real-time search](https://www.elastic.co/docs/manage-data/data-store/near-real-time-search.md)
- [Elasticsearch: reading and writing documents](https://www.elastic.co/docs/deploy-manage/distributed-architecture/reading-and-writing-documents.md)
- [Elasticsearch: optimistic concurrency control](https://www.elastic.co/docs/reference/elasticsearch/rest-apis/optimistic-concurrency-control.md)
- [Elasticsearch: size your shards](https://www.elastic.co/docs/deploy-manage/production-guidance/optimize-performance/size-shards.md)
- [Elasticsearch subscriptions](https://www.elastic.co/subscriptions)
- [OpenSearch: index document API](https://docs.opensearch.org/latest/api-reference/document-apis/index-document/)
- [OpenSearch: document-level security](https://docs.opensearch.org/latest/security/access-control/document-level-security/)
