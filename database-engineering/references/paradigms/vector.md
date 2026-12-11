# Vector databases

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
A record is an identifier, one or more embeddings, and scalar fields used for filters. A query returns the k records nearest to a query vector under a fixed metric.

The index (HNSW, IVF or a disk-based variant) is **approximate**. It trades recall for speed, so the result is a quality setting and not a fact. A wrong configuration returns plausible results and no error. This is the main difference from every other paradigm in this skill.

Embeddings are derived data. The source text or image, its model name and its version belong in the system of record. The vector store must be rebuildable from them.

## Limitations
- Vectors from different models, or different versions of one model, are not comparable, even with equal dimension.
- A search always returns the nearest k, including when nothing relevant exists. A score threshold must be calibrated for each model and metric.
- A selective filter can break an approximate search: too few results, or a fallback to a slow exact scan.
- Graph indexes want to be in memory. Quantization lowers the cost and needs rescoring with the full vectors to recover recall.
- Exact terms such as product codes, names and error numbers are matched poorly. Combine with lexical search.
- Total counts, grouping and joins are weak or absent.

## Consistency guarantees

| Question | pgvector | Qdrant | Milvus | Elasticsearch, OpenSearch |
|---|---|---|---|---|
| Transaction with other data | yes, PostgreSQL | no | no | no |
| Default read after an acknowledged write | visible | depends on `wait`: REST default false | Bounded staleness: can be missing | after a refresh |
| Duplicate identifier | rejected by a constraint | overwritten | `insert` accepts duplicates | overwritten |
| Ordering of late updates | row locks, version column | conditional update with a version in the payload | application | external version |

Two consequences apply everywhere. Never use a vector search to check whether something exists: look it up by identifier. And re-check permission and current state in the system of record before showing or acting on a hit.

## Access patterns that fit
- Semantic search and retrieval for generation (RAG), with a tenant and permission filter.
- Similar items, deduplication candidates, clustering input.
- Image, audio and multi-modal retrieval.
- Hybrid search that fuses a lexical and a vector ranking by rank position.

## Access patterns that do not fit
- Exact lookup, uniqueness, or "return all that match". The answer is approximate and cut at k.
- Business rules on similarity alone, such as automatic merging of customers.
- A small corpus or a small subset per tenant. Exact search over some thousands of vectors is often fast enough, with perfect recall and no tuning.
- Frequent updates of scalar fields in an engine that rewrites the whole record for each change.

## Design procedure
1. Write a set of real queries with judged relevant results before choosing an engine or an index. Without it no setting can be evaluated.
2. Fix the embedding contract: model, version, dimension, metric, normalization, input prefix for queries and documents, chunking rules. Store it with each record and in the index metadata.
3. Take the metric from the model card. On unit vectors, cosine, inner product and L2 give the same order. On other vectors they do not. Check which of these the engine normalizes, rejects or accepts silently.
4. Start with exact search. Measure latency at the expected size *after filtering*. Add an approximate index only when that fails the target.
5. List the filters and their selectivity. Create the scalar indexes **before** loading data where the engine uses them to build the graph. Place the filter inside the vector clause.
6. Choose tenancy by number and size of tenants:

| Shape | Design |
|---|---|
| Many small tenants | one collection, tenant field with the engine's tenant support (Qdrant `is_tenant`, Milvus partition key), mandatory filter |
| Few large tenants | a shard, partition or collection each |
| Legal isolation | separate collection or cluster with separate credentials |

7. Make identifiers deterministic, from source id, chunk number and embedding version, so that a retry overwrites. When a document shrinks, delete its leftover chunks.
8. Apply changes from an outbox or change stream, with a source version in each record and an ordering rule on write. Deletes in the source must reach the index, also for privacy requests.
9. Add quantization last. Keep full vectors, oversample and rescore, then measure recall again.
10. Plan the model change in advance:
    - Create a second vector field or a second collection for the new model.
    - Write new and changed records to both. Backfill from the source text, in a restartable job.
    - Compare both on the judged queries. Recompute every score threshold.
    - Switch the query model and the field or alias **in the same step**. Keep the old one until rollback is no longer needed.

## Failure modes
- **Metric mismatch**: the index uses the engine default and the model expects cosine. Results look reasonable but are wrong.
- **Mixed models**: a partial backfill leaves two embedding spaces in one index. Filter by version, or do not mix.
- **Query and document encoded differently**: a missing prefix, other truncation, another normalization.
- **Post-filter starvation**: the k nearest are found first and then filtered, so small tenants get few or no results.
- **Tenant filter forgotten on one path**: search is filtered, while get by id, scroll, recommend or count is not.
- **Recall drift**: deletes, updates and growth degrade the graph while the parameters stay fixed. No error appears.
- **Optimizer behind**: records are written but not indexed. Depending on the engine, queries become slow or skip them.
- **Stale content**: the source was edited or deleted, and the old chunk still feeds an answer.
- **Text in the index as instructions**: retrieved content is untrusted input for an LLM.

## Validation
- **Index recall**: overlap at k between the approximate search and the exact search of the same engine, with the same filters and query vectors. Use real queries and not stored vectors. Report per tenant size and the low percentiles, not only the mean.
- **Retrieval quality**: recall at k and nDCG on the judged set. High index recall with a poor model is still poor search. Track the two numbers separately.
- **Filter selectivity**: repeat at 50%, 1% and 0.01% match. Assert that k results return when k exist.
- **Self search**: searching the stored vector of record X returns X first. This catches metric and dimension errors, not recall problems.
- **Isolation**: through every API method, as tenant A, find nothing from tenant B.
- **Freshness**: measure the time from an edit in the source to the new result, and from a delete to its absence.
- **Reconciliation**: compare identifiers and versions with the source on a schedule. Alert on missing, extra and outdated records.
- Run recall again after a bulk load, a parameter change, an engine upgrade, and a model change.

## Engines covered
- [pgvector](../engines/pgvector.md): inside PostgreSQL. Transactions, joins and row-level security with the source data. The first choice when the data is already there and the size is moderate.
- [Qdrant](../engines/qdrant.md): dedicated engine with strong filtered search, tenant-aware payload index, named vectors and conditional updates.
- [Milvus](../engines/milvus.md): distributed engine for very large collections, many index types and selectable consistency levels. More components to operate.
- [Elasticsearch](../engines/elasticsearch.md) and [OpenSearch](../engines/opensearch.md): when lexical relevance, facets and vectors belong in one query. See [search](search.md).

## Sources
- [Qdrant: indexing](https://qdrant.tech/documentation/manage-data/indexing.md)
- [Elasticsearch: filtered kNN](https://www.elastic.co/docs/solutions/search/vector/knn/filtered-knn-search.md)
- [Elasticsearch: kNN performance and accuracy](https://www.elastic.co/docs/solutions/search/vector/knn/optimize-performance-accuracy.md)
- [OpenSearch: filtering vector search](https://docs.opensearch.org/latest/vector-search/filter-search-knn/index/)
