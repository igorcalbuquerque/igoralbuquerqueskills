# OpenSearch

Versions covered: 3.0 to 3.10 (3.10.1, 2026-11-24) and the maintained 2.19 line (2.19.8) · Checked: 2026-12-10

"Observed" marks behaviour reproduced on a single-node 3.10.0 container. OpenSearch forked from Elasticsearch 7.10, so core document, mapping and query semantics match. This file covers what the two share only briefly and concentrates on the differences. Read [elasticsearch.md](elasticsearch.md) for the reasoning behind the shared parts.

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
Full-text search, log analytics, and hybrid lexical and vector retrieval. Document and field level security are part of the bundled Security plugin, with no paid tier.

Use it as a **secondary store** that can be rebuilt. It has no multi-document transactions, joins or uniqueness beyond `_id`.

**Do not copy Elasticsearch 8 or 9 examples.** These differ:

| Area | Elasticsearch | OpenSearch |
|---|---|---|
| Open a point in time | `POST /idx/_pit` | `POST /idx/_search/point_in_time` (observed: `_pit` has no handler) |
| PIT identifier in the response | `id` | `pit_id` |
| Vector field | `dense_vector`, `dims`, `similarity` | `knn_vector`, `dimension`, `space_type`, plus `index.knn: true` |
| Vector query | `{"knn": {"field": "e", "query_vector": []}}` | `{"knn": {"e": {"vector": [], "k": 10}}}` |
| Arbitrary keys | `flattened` | `flat_object` |
| Lifecycle | ILM | Index State Management (ISM) |
| Piped language | ES\|QL | PPL and SQL |
| Security API | `/_security` | `/_plugins/_security/api` |

## Discover first
Read-only and safe in production.
```http
GET /                                          # "distribution": "opensearch", and the version
GET /_cat/plugins?v                            # knn, security, sql, index-management
GET /_cat/indices?v&h=index,health,pri,rep,docs.count,pri.store.size&s=pri.store.size:desc
GET /_cat/shards?v&h=index,prirep,shard,docs,store,node
GET /_cat/aliases?v
GET /docs_live/_mapping
GET /docs_live/_settings?include_defaults=true  # look for knn, replication.type, refresh_interval, durability, version.created
GET /_plugins/_knn/stats                       # graph memory, circuit breaker, only with the k-NN plugin
```
`version.created` matters: a cluster opens only indices created by its own major version or the one before. `replication.type` changes read-after-write behaviour. Managed services can restrict settings and lag behind in version, so check the actual cluster.

## Data modeling and types
- Set `"dynamic": "strict"`. Observed dynamic results: `12.30` becomes `float`, strings become `text` plus `.keyword` with `ignore_above: 256`, and a document with a conflicting type is rejected with 400.
- **Money**: `scaled_float` or `long` minor units. **Identifiers**: `keyword`. **Time**: `date` in UTC, or `date_nanos`.
- **Null, `[]` and absent** are all "no value". `null_value` covers explicit nulls only.
- A `keyword` value above `ignore_above` is stored but never matches, without an error (observed).
- A `term` on a misspelled field returns zero hits, and inside `must_not` returns everything (observed).
- Arrays of objects need `nested` when conditions must match on the same element.
- **Security filters need `keyword` fields.** The DLS docs warn that on `text` fields the analyzer splits values at characters such as a hyphen, so one user can match another user's documents.

**Vectors**
```http
PUT /docs_v1
{"settings": {"index.knn": true},
 "mappings": {"dynamic": "strict", "properties": {
   "tenant_id": {"type": "keyword"},
   "emb_v1": {"type": "knn_vector", "dimension": 1024, "space_type": "cosinesimil",
              "method": {"name": "hnsw", "engine": "faiss", "parameters": {"m": 16, "ef_construction": 128}}}}}}
```
- **`index.knn` cannot be turned on later.** Without it the mapping is accepted and documents are indexed, and only the query fails: `Field 'e' is not built for ANN search` (observed).
- **The default `space_type` is `l2`**, not cosine. With embeddings that are not normalized, the ranking is then wrong and no error appears.
- `cosinesimil` rejects zero vectors (observed). With Faiss it stores normalized vectors, so values read back can differ from the input.
- Dynamic vector mapping exists from 3.9 and is off by default.

## Querying
The core DSL is the same: exact conditions in `bool.filter`, relevance in `must`, and typed JSON bodies instead of concatenated strings.

- **`query_string` is an injection surface.** Observed: `(tenant_id:t2 AND title:(x)) OR (*:*)` returned every tenant. A separate `filter` clause contained it, but `secret:s*` still probed a field outside `fields`. `allow_leading_wildcard: false` does not apply to regular expressions. Use `match`, or `simple_query_string` with explicit `fields`.
- **Totals** stop at 10,000 by default. Use `track_total_hits: false` when the number is not shown.
- **Partial results**: `allow_partial_search_results` defaults to true. Check `_shards.failed` and `timed_out`.
- **Bulk** returns HTTP 200 with `errors: true` when single items fail (observed).
- **Terms aggregation** is approximate: `shard_size` defaults to `size * 1.5 + 10`. With concurrent segment search that limit also applies to each segment slice, so a single-shard index can be approximate as well.

**Pagination**: `from + size` stops at 10,000. For deep reads use PIT with `search_after`:
```http
POST /docs_live/_search/point_in_time?keep_alive=1m        # returns pit_id
GET /_search                                               # naming an index here is rejected
{"size": 1000, "pit": {"id": "<latest pit id>", "keep_alive": "1m"},
 "sort": [{"updated_at": "asc"}, {"doc_key": "asc"}], "search_after": ["2026-01-01T00:00:00Z", "d_0991"]}
DELETE /_search/point_in_time   {"pit_id": ["<latest pit id>"]}
```
Add a unique `keyword` tiebreaker to the sort. At most 300 PIT contexts per node by default, with 24 h as the longest `keep_alive`. A node failure loses them.

**Filtered vector search**
```http
GET /docs_live/_search
{"size": 10, "query": {"knn": {"emb_v1": {"vector": [0.1, 0.2], "k": 10,
   "filter": {"term": {"tenant_id": "t_42"}},
   "method_parameters": {"ef_search": 200}}}}}
```
- **Put `filter` inside `knn`.** Observed with 200 documents, where the filter matched 50: the sibling `bool.filter` form returned 0 hits for `k: 5`, and the inner form returned 5. Both forms are valid requests.
- On a small or fragmented index the sibling form can look correct, because each segment contributes its own candidates. Test on a merged index of realistic size.
- If the filtered approximate search finds fewer than k, Faiss falls back to exact search. From 3.5 an index setting can disable this fallback.
- For rank thresholds use `min_score` or `max_distance` in place of `k`. Scores are transformed: `(2 - d) / 2` for cosine, and `1 / (1 + d)` with the squared distance for `l2`.
- Exact search: `script_score` with `"lang": "knn"` and `"source": "knn_score"`.

## Indexing
| Engine | Choose for | Note |
|---|---|---|
| `faiss` (default) | large indices, IVF, quantization | Graphs live in **native memory outside the JVM heap** |
| `lucene` | smaller deployments with filters | Ignores `ef_search` and uses `k`. Raise `k` to raise recall |
| `nmslib` | nothing new | Deprecated in 3.0 |
| `jvector` | data larger than memory | Separate plugin, not bundled |

- Defaults: `m` 16, `ef_construction` 100, `ef_search` 100. The last two are 256 at compression 8x or higher. The IVF default `nprobes` is **1**, which gives poor recall unless raised.
- `compression_level` selects quantization. From 4x, full vectors stay on disk and results are rescored by default. Tune with `rescore.oversample_factor`. The older `mode` parameter is deprecated.
- `method` parameters are fixed at creation. Changing them needs a reindex.

## Consistency and transactions
- **Durability**: `index.translog.durability` is `request` by default, so acknowledged writes are fsynced on the primary and every allocated replica. `async` has a 5 s loss window.
- **Visibility**: search sees a write after a refresh, 1 s by default. Shards without searches for 30 s stop refreshing until the next search, unless the interval is set explicitly. `GET /idx/_doc/id` is realtime.
- Atomicity is per document. Bulk is not a transaction.

**Segment replication** (`index.replication.type: SEGMENT`, also required by remote-backed storage) copies segments instead of indexing on each replica. Replicas then lag behind the primary, and **`refresh=wait_for` and `refresh=true` guarantee visibility on the primary only**. A following search served by a replica can miss the document. For read-your-writes, use get by id, which goes to the primary, or `preference=_primary`. Do not assume the setting: read it from the index.

**Optimistic concurrency**: `PUT /docs_live/_doc/42?if_seq_no=3&if_primary_term=1` returns 409 on a mismatch. Use `op_type=create` for insert-if-absent.

**External versions** for projections from a database: `?version=1718&version_type=external` accepts only higher versions. Treat 409 as "already newer". **Deletes are remembered for only 60 s** (`index.gc_deletes`). Observed: after that window an older event brought the document back. Raise the setting, or index a tombstone.

**Feeding the index**: use an outbox or change data capture with deterministic `_id` and external versions. Application-level dual writes diverge on the first failure between the two calls. Keep a rehearsed full rebuild.

## Performance
- `"profile": true` **executes** the query with extra overhead. Use the search slow log and Query Insights in production.
- Shard size: 10 to 50 GB. Avoid many small shards.
- **k-NN memory**: the circuit breaker allows 50% of the memory left after the JVM heap. Above it the plugin evicts graphs and reloads them from disk, so latency rises sharply without any error. Watch `eviction_count` in `/_plugins/_knn/stats`, size nodes for the graphs, and load them after restarts with `GET /_plugins/_knn/warmup/<index>`.
- Bulk load into an index that is not serving: `number_of_replicas: 0`, refresh off, then merge, restore and warm. For vectors, fewer segments mean fewer graphs to search. Force merge is expensive: run it only on indices that no longer receive writes.

## Schema change and operations
New fields are online. A change of type, analyzer, primary shard count, vector method or `replication.type` needs a new index.

1. Applications use only an alias. Create `docs_v2` with explicit mappings. Otherwise `_reindex` creates it with inferred ones.
2. Send live changes to both indices with external versions.
3. Backfill from the source of truth, or with `POST /_reindex?wait_for_completion=false` (needs `_source`).
4. Compare counts and sampled content, then swap in one atomic request:
```http
POST /_aliases
{"actions": [
  {"remove": {"index": "docs_v1", "alias": "docs_live"}},
  {"add":    {"index": "docs_v2", "alias": "docs_live", "is_write_index": true}}
]}
```
5. Keep the old index updated until rollback is no longer needed.

A new embedding model follows the same path, with the query model switched together with the alias.

**Upgrades**
- Only between adjacent major versions, and 3.x requires 2.19 first. Nodes cannot be downgraded: going back means a new cluster and a snapshot.
- Reindex indices created two major versions back before upgrading. The version that **created** the index counts, not the one that last wrote it. The same rule applies to snapshots. OpenSearch 3.x reads only indices created by 2.x, and no version restores indices from Elasticsearch 7.11 or later: use Migration Assistant or rebuild from the source.
- 3.0 removed several `index.knn.*` settings (`space_type`, `algo_param.m`, `algo_param.ef_construction`). Remove them from templates and set the values in the field mapping.

**Security and tenancy**
- DLS and field-level security are included. **DLS does not restrict writes by default**: a user with write permission can overwrite or delete documents that are hidden from them. Set `plugins.security.dls.write_blocked: true` or give such roles read-only access.
- DLS queries of several roles combine with OR. If `plugins.security.dfm_empty_overrides_all` is true, any additional role without DLS on that index removes the restriction, even a write-only role.
- Without DLS, add the tenant filter on the server. Many small tenants share one index with `tenant_id` and optional routing. Large tenants get their own index.

## Limits
- 1,000 fields per index, depth 20, **50** `nested` types, 10,000 nested objects per document. Nested query depth 20 (3.0+).
- `from + size` 10,000. `k` from 1 to 10,000. `dimension` up to 16,000.
- 300 open PIT contexts per node.
- A DLS query set through the REST API is limited to 4,096 characters.

## Version-dependent features
| Feature | Since/changed in | Note |
|---|---|---|
| Disk-based vector search | 2.17 | Compression with rescoring |
| `cosinesimil` in Faiss | 2.19 | Before: normalize and use `innerproduct` |
| NMSLIB deprecated, old k-NN index settings removed | 3.0 | SQL `DELETE` was removed too |
| Memory-optimized search for Faiss indexes | 3.1 | |
| Switch off the exact fallback for filtered Faiss search | 3.5 | `index.knn.faiss.efficient_filter.disable_exact_search` |
| `flat` method for exact search on quantized vectors | 3.6 | |
| `half_float` vectors, dynamic `knn_vector` mapping | 3.9 | Dynamic mapping is off by default |
| Hybrid query fusion without a search pipeline | 3.10 | Earlier versions need a normalization pipeline |

## Common mistakes
- Pasting Elasticsearch 8+ vector or PIT syntax -> parse errors or missing handlers -> use the table in [Fit](#fit).
- Creating a vector index without `index.knn` -> indexing works, queries fail, full reindex -> set it at creation.
- Leaving `space_type` out -> `l2` ranking on a cosine model -> declare the metric of the model.
- Filter beside `knn` -> missing results that grow with index size -> filter inside `knn`.
- `refresh=wait_for` with segment replication -> flaky read-after-write -> get by id or read from the primary.
- DLS role plus write permission -> tenants can delete hidden documents -> `write_blocked`.
- Ignoring bulk item errors -> silent gaps -> check each item, and use a dead-letter queue.
- JVM heap sized for all memory -> no room for native graphs, constant eviction -> reserve memory outside the heap.
- Upgrading with indices from two majors back -> the cluster cannot open them -> reindex first.

## Validation
- Run the integration tests against the same OpenSearch version as production, never against Elasticsearch.
- Compare counts and sampled hashes with the source per tenant and per day.
- Replay events duplicated, out of order, and delayed beyond `gc_deletes`.
- Recall at k against `knn_score` exact search, with the real filters, after the index is merged and warm.
- As tenant A: search, get by id, aggregate, update and delete documents of tenant B. Every attempt must fail or return nothing. Repeat with each combination of roles that users hold.
- With segment replication and at least one replica, write and then search repeatedly with the default preference.
- Restore a snapshot into a separate cluster and time a full rebuild.

## Sources
- [Version history](https://docs.opensearch.org/latest/version-history/)
- [Breaking changes](https://docs.opensearch.org/latest/breaking-changes/)
- [3.10.0 release notes](https://raw.githubusercontent.com/opensearch-project/opensearch-build/main/release-notes/opensearch-release-notes-3.10.0.md)
- [k-NN vector field](https://docs.opensearch.org/latest/mappings/supported-field-types/knn-vector/)
- [Methods and engines](https://docs.opensearch.org/latest/mappings/supported-field-types/knn-methods-engines/)
- [Spaces](https://docs.opensearch.org/latest/mappings/supported-field-types/knn-spaces/)
- [k-NN query](https://docs.opensearch.org/latest/query-dsl/specialized/k-nn/index/)
- [Filtering vector search](https://docs.opensearch.org/latest/vector-search/filter-search-knn/index/)
- [Efficient k-NN filtering](https://docs.opensearch.org/latest/vector-search/filter-search-knn/efficient-knn-filtering/)
- [Exact k-NN with a scoring script](https://docs.opensearch.org/latest/vector-search/vector-search-techniques/knn-score-script/)
- [Disk-based vector search](https://docs.opensearch.org/latest/vector-search/optimizing-storage/disk-based-vector-search/)
- [k-NN plugin API](https://docs.opensearch.org/latest/vector-search/api/knn/)
- [Vector search settings](https://docs.opensearch.org/latest/vector-search/settings/)
- [Mapping explosion](https://docs.opensearch.org/latest/mappings/mapping-explosion/)
- [Index settings](https://docs.opensearch.org/latest/install-and-configure/configuring-opensearch/index-settings/)
- [Index document API](https://docs.opensearch.org/latest/api-reference/document-apis/index-document/)
- [Search API](https://docs.opensearch.org/latest/api-reference/search-apis/search/)
- [Profile API](https://docs.opensearch.org/latest/api-reference/search-apis/profile/)
- [Point in time](https://docs.opensearch.org/latest/search-plugins/searching-data/point-in-time/)
- [Query string](https://docs.opensearch.org/latest/query-dsl/full-text/query-string/)
- [Terms aggregation](https://docs.opensearch.org/latest/aggregations/bucket/terms/)
- [Segment replication](https://docs.opensearch.org/latest/tuning-your-cluster/availability-and-recovery/segment-replication/index/)
- [Remote-backed storage](https://docs.opensearch.org/latest/tuning-your-cluster/availability-and-recovery/remote-store/index/)
- [Document-level security](https://docs.opensearch.org/latest/security/access-control/document-level-security/)
- [Index aliases](https://docs.opensearch.org/latest/im-plugin/index-alias/)
- [Reindexing](https://docs.opensearch.org/latest/im-plugin/reindex-data/)
- [Snapshots](https://docs.opensearch.org/latest/tuning-your-cluster/availability-and-recovery/snapshots/snapshot-restore/)
- [Upgrade overview](https://docs.opensearch.org/latest/migrate-or-upgrade/)
- [Rolling upgrade](https://docs.opensearch.org/latest/migrate-or-upgrade/rolling-upgrade/)
- [Introduction, shard sizing](https://docs.opensearch.org/latest/getting-started/intro/)
