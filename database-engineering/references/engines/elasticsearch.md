# Elasticsearch

Versions covered: 9.0 to 9.6 (9.6.0, 2026-12-07), with 8.19 notes · Checked: 2026-12-10

"Observed" marks behaviour reproduced on a single-node 9.6.0 container with the Basic license. OpenSearch shares the older API but has diverged: see [opensearch.md](opensearch.md).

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
Right for full-text relevance, faceted filtering over many optional fields, log and event exploration, and lexical plus vector retrieval in one query.

Treat it as a **secondary store** rebuilt from a system of record. There are no multi-document transactions, unique constraints other than `_id`, joins in the relational sense, or referential integrity, and most mapping mistakes are fixed only by reindexing. Exact totals over high-cardinality groups, strict pagination over live data and read-after-write search are all weaker than in a relational database.

## Discover first
Read-only. `_cat` and `_cluster/stats` are safe in production. Do not run `_search?profile=true` on heavy queries.
```http
GET /                                          # version and flavor (serverless differs)
GET /_license                                  # basic, platinum, enterprise
GET /_cat/indices?v&h=index,health,pri,rep,docs.count,pri.store.size&s=pri.store.size:desc
GET /_cat/shards?v&h=index,prirep,shard,docs,store,node
GET /_alias                                    # does the app use an alias or an index name?
GET /docs_live/_mapping
GET /docs_live/_settings?include_defaults=true&filter_path=**.refresh_interval,**.durability,**.max_result_window,**.total_fields
GET /_cluster/stats?filter_path=indices.mappings.total_deduplicated_mapping_size*
```
Find out who writes the index, from which source table, and how a full rebuild is run. If nobody can answer the last question, the index is an unprotected primary store.

## Data modeling and types
- **Set `"dynamic": "strict"`** (or `false`) for application indices. Dynamic mapping takes the type of the first value seen. Observed: `12.30` becomes `float` (inexact), `"00123"` becomes `text` plus `.keyword`, and a later document with a different type is rejected with 400.
- **Money**: `scaled_float` with `scaling_factor: 100`, or `long` minor units. Never the dynamic `float`.
- **Identifiers**: `keyword`, even when numeric, unless you need ranges. `_id` is at most 512 bytes and cannot be sorted or aggregated, so copy it to a `keyword` field. Use the source primary key as `_id`, prefixed by tenant where ids can collide.
- **`text` against `keyword`**: `term` on a `text` field compares with analysed tokens and usually finds nothing. Use `match` on `text` and `term` on `keyword`. For case-insensitive exact match, add a `lowercase` normalizer to a `keyword` field.
- **`ignore_above`**: dynamic string mappings set 256 on `.keyword`. Longer values are accepted but cannot be matched exactly, without any error (observed).
- **Null and missing**: `null`, `[]` and absent are the same: no value. `must_not: {"exists": ...}` finds them. `null_value` gives explicit nulls a searchable value but does not cover absent fields.
- **Arrays** need no declaration. Arrays of objects are flattened, so conditions can match across different elements. Use `nested` only when elements must match as a unit.
- **Time**: `date` is milliseconds in UTC. Use `date_nanos` for finer precision.
- **Open-ended keys**: use `flattened`. Letting user-supplied keys become fields is how mapping explosion starts.
- A typo in a field name does not fail. Observed: `term` on an unmapped field returns zero hits, and inside `must_not` it returns everything. Integration tests must assert non-empty results.

**Vectors**: declare `dense_vector` with `dims`, `similarity` and `index_options` explicitly.
- `cosine` rejects zero vectors. `dot_product` on floats rejects vectors that are not unit length (both observed as 400). `max_inner_product` accepts any magnitude.
- From 9.2, vectors are excluded from `_source` in responses by default. Code that reads back `_source.embedding` finds nothing. Request the field through `fields` or set `_source.exclude_vectors: false`.

## Querying
Put exact conditions in `filter` (cacheable, no score) and relevance in `must` or `should`.
```http
GET /docs_live/_search
{
  "query": {"bool": {
    "filter": [{"term": {"tenant_id": "t_42"}}, {"range": {"published_at": {"gte": "2026-01-01"}}}],
    "must":   [{"multi_match": {"query": "invoice overdue", "fields": ["title^3", "body"]}}]
  }},
  "size": 20, "track_total_hits": false
}
```
- **Parameters**: build the JSON body from typed objects and never concatenate it. ES|QL takes `?name` parameters.
- **`query_string` is an injection surface.** When the tenant condition and user text share one string, input that closes the parentheses escapes it. Observed: `(tenant_id:t2 AND title:(x)) OR (*:*)` returned documents of every tenant. With the tenant in a separate `filter` clause isolation held, but `secret:s*` still probed a field that was not in `fields`. Use `match` or `multi_match` for search boxes. If operators are required, use `simple_query_string` with `fields` and restricted `flags`: it ignored the same probe. Never accept `script`, a whole query body or an index name from a client.
- **Totals** are exact only up to 10,000 by default, and `hits.total.relation` then says `gte`.
- **Partial results**: shard failures still return `200` with data. Check `_shards.failed` and `timed_out`, or send `allow_partial_search_results=false`. ES|QL also returns partial results by default (9.1+): check `is_partial`.
- **Bulk** returns HTTP 200 when items fail (observed). Read `errors` and each item status. Retry 429 with backoff, and send 400 items to a dead-letter store.

**Pagination**

| Method | Use | Limit |
|---|---|---|
| `from` + `size` | first pages of a UI | 10,000 total (`index.max_result_window`). Each shard loads all skipped hits |
| `search_after` + PIT | deep or complete iteration | forward only. Keep query and sort identical |
| `search_after` without PIT | infinite scroll on live data | needs a unique tiebreaker field in `sort`. A refresh can shift results |
| `scroll` | legacy | no longer recommended for deep pagination |

```http
POST /docs_live/_pit?keep_alive=1m
GET /_search      # no index in the path: the PIT carries it
{"size": 1000, "pit": {"id": "<latest pit id>", "keep_alive": "1m"}, "sort": [{"_shard_doc": "asc"}],
 "track_total_hits": false, "search_after": [4294967298]}
DELETE /_pit      {"id": "<latest pit id>"}
```
Raising `max_result_window` moves the cost to the heap and does not fix the design.

**Terms aggregation is approximate** on more than one shard. Each shard returns its top `shard_size` (default `size * 1.5 + 10`), so counts and even membership can be wrong. Inspect `doc_count_error_upper_bound` and `sum_other_doc_count`. Raise `shard_size`, route each key to one shard, or use `composite` to page through all buckets. Ordering by ascending count or by a sub-aggregation has no reportable error bound. `cardinality` is approximate too. Do not use these for billing.

**Vector search**
```http
GET /docs_live/_search
{"query": {"knn": {"field": "emb_v2", "query_vector": [0.1, 0.2, 0.3], "k": 10, "num_candidates": 200,
  "filter": {"term": {"tenant_id": "t_42"}}}}}
```
- **The filter must be inside `knn`.** A sibling `filter` in a `bool` applies after the k nearest are chosen. Observed: the same query returned zero hits with the filter outside and the correct hit with it inside.
- `k` and `num_candidates` apply per shard. `num_candidates` defaults to only `1.5 * k`.
- `_score` is a transformed similarity, for example `(1 + cosine) / 2`. Compare thresholds in those units.

## Indexing
- Everything mapped is indexed by default. Set `index: false` or `enabled: false` for data that is only displayed.
- What prevents good use: leading wildcards, `regexp` on high-cardinality fields, scripts, sorting on `text`, and `prefix` without `index_prefixes`.
- **Default vector index depends on version and license**: 9.0 `int8_hnsw`; 9.1 to 9.3 `bbq_hnsw` from 384 dimensions and `int8_hnsw` below; 9.4+ `bbq_disk` if the license is Enterprise, otherwise as in 9.1 (observed on Basic). The same mapping can therefore behave differently between environments. Set `index_options.type`.
- Quantized types keep the raw floats on disk for rescoring, so disk use grows. BBQ oversamples 3x by default (observed in the mapping). Tune with `rescore_vector.oversample`. `bbq_disk` is tuned with `visit_percentage`, not `num_candidates`. The docs require Enterprise for it, yet creating such an index on Basic was accepted (observed, indexing and search not tested), so check the license yourself.
- A strict filter can make HNSW search slower, unlike ordinary queries. Lucene falls back to exact scoring when few documents match.

## Consistency and transactions
**Durability and visibility are separate.**

| Question | Default |
|---|---|
| Is an acknowledged write durable? | Yes: the translog is fsynced on the primary and all allocated replicas (`index.translog.durability: request`). `async` can lose the last 5 s |
| Is it visible to `_search`? | After a refresh: every 1 s, 5 s on Serverless, and only for shards searched within the last 30 s |
| Is it visible to `GET /idx/_doc/id`? | Immediately, because get by id is realtime |

- For read-your-writes in a UI, read by `_id` or return the value just saved. `refresh=wait_for` is the next choice. `refresh=true` on each write creates tiny segments. With `refresh_interval: -1`, `wait_for` blocks until something else refreshes.
- Atomicity is per document. `_bulk`, `_update_by_query` and `_reindex` are not transactions and can stop half way.
- Replicas refresh at different moments, so repeated searches can disagree. Use a session value in `preference` to keep one user on one copy.

**Optimistic concurrency** for read-modify-write inside Elasticsearch:
```http
GET /docs_live/_doc/42                       # returns _seq_no and _primary_term
PUT /docs_live/_doc/42?if_seq_no=362&if_primary_term=2   {"title": "..."}
```
A mismatch is HTTP 409: read again and reapply. Use `op_type=create` for insert-if-absent. From 9.4, time-series (TSDS) indices disable sequence numbers: these parameters are rejected and `_update_by_query` runs without conflict detection.

**External versioning** for projections from a database:
```http
PUT /docs_live/_doc/42?version=1718&version_type=external   {"title": "..."}
DELETE /docs_live/_doc/42?version=1719&version_type=external
```
- The write succeeds only if the version is higher, so late or repeated events are harmless. Treat 409 as success in the consumer.
- **Deletes are remembered for only 60 s** (`index.gc_deletes`). Observed: after that window an older version recreated the document. If events can be delayed longer, raise the setting or index a tombstone (`deleted: true`) and filter it.
- The version must increase per row under concurrency: a row version incremented in the same transaction. Wall-clock timestamps can tie or go backwards.

**Feeding the index.** Writing to the database and then to Elasticsearch in application code loses updates when the second call fails, and reorders them under concurrency. Use an outbox table or change data capture, deterministic `_id`, external versions, a dead-letter queue, and a full rebuild that is run regularly.

## Performance
- **Evidence**: `took`, the search slow log, `GET /_nodes/hot_threads`, and `"profile": true`. Profiling **executes** the query and adds significant overhead. `_validate/query?explain=true` shows the rewritten query without running it.
- Levers in order: `filter` instead of `must`, fewer fields searched, fewer and better sized shards, routing by tenant, index sorting, then hardware.
- Shards: aim for 10 to 50 GB and under 200 million documents each. Each search uses one thread per shard, so a thousand small shards cost far more than one large one.
- Bulk load: larger batches, `refresh_interval: -1` and `number_of_replicas: 0` on an index that is not serving yet. Restore both before the alias swap. Find the batch size by testing. The HTTP body limit is 100 MB.
- Deep `nested`, `script_score` over all documents and high-cardinality sub-aggregations are the usual causes of heap pressure.

## Schema change and operations
Adding a field is online, but existing documents do not gain its value. Changing a field's type, analyzer or primary shard count needs a new index.

**Reindex and alias swap**
1. Applications use only an alias (`docs_live`). Create `docs_v2` with explicit mappings.
2. Send live changes to both indices with external versions.
3. Backfill, preferably **from the source of truth**. `_reindex` copies only what is in `_source` and repeats past indexing errors. Run it with `wait_for_completion=false`. Use `"dest": {"version_type": "external"}` and `"conflicts": "proceed"` so that newer live writes win.
4. Compare counts and samples, warm the index, then swap:
```http
POST /_aliases
{"actions": [
  {"remove": {"index": "docs_v1", "alias": "docs_live", "must_exist": true}},
  {"add":    {"index": "docs_v2", "alias": "docs_live", "is_write_index": true}}
]}
```
5. Keep writing to the old index until rollback is no longer needed.

The swap is atomic, but actions can succeed partially. `must_exist: true` makes the whole request fail. A change of embedding model follows the same path: one field or index per model version, with the query model switched together with the alias.

- **Backup**: the snapshot API is the supported method. A snapshot cannot be restored to an earlier version.
- **Upgrade**: go to the latest 8.19 before 9.x. No downgrade exists, and a rolling upgrade must be finished once started.
- **Clients** are HTTP: use one long-lived client with a pool per process.

**Security and tenancy**
- Document and field level security need a **Platinum or Enterprise** subscription when self-managed. Basic has index-level roles only. DLS covers reads, not writes, and the docs say such users should be read-only. The docs also warn that a restricted user can still learn field names, terms and per-term counts of hidden documents. Strong isolation needs separate indices or clusters.
- Without DLS, inject the tenant filter on the server in one place. Filtered aliases are a convenience and not a boundary: their filter does not apply to get by id.
- Many small tenants: one index with a `tenant_id` filter and optional `_routing` by tenant. Few large tenants: an index each. An index per small tenant causes oversharding.

## Limits
- 1,000 fields per index by default, counting objects, multi-fields, aliases and runtime fields. Depth 20, 100 `nested` types, 10,000 nested objects per document.
- 10,000 for `from + size` and for `num_candidates`. `dims` up to 4,096.
- 1,000 non-frozen shards per node. 1,024 primary shards per index. About 2 billion documents per shard.
- Plan for fewer than 3,000 indices per GB of master heap.

## Version-dependent features
| Feature | Since/changed in | Note |
|---|---|---|
| ES\|QL partial results by default | 8.19 and 9.1 | `allow_partial_results=false` to opt out |
| `bbq_hnsw` default, ACORN filter heuristic | 9.1 | New indices only |
| Vectors excluded from `_source`, `bbq_disk` type | 9.2 | `bbq_disk` needs Enterprise |
| `bbq_disk` default with Enterprise, TSDS without sequence numbers | 9.4 | |
| Reindex reads through PIT, `array_objects` limit | 9.5 | `scroll` parameter no longer affects local reindex |
| `dense_vector` query for exact kNN | 9.6 | Before: `script_score` |
| kNN runs unfiltered, then filters, when the filter matches a large share | 9.6 | Falls back if too few match. Threshold is an index setting |

## Common mistakes
- Dynamic mapping on user-shaped JSON -> mapping explosion, rejected writes -> `strict` plus `flattened`.
- Ignoring `errors` in bulk responses -> silent missing documents -> check each item.
- `refresh=true` after each write -> slow indexing and merges -> get by id or `wait_for`.
- Dual writes without versions -> index diverges from the database -> outbox, external versions, rebuild.
- `query_string` on user input -> injection and field probing -> `match` or restricted `simple_query_string`.
- kNN filter outside the clause -> too few or zero results -> move it inside `knn`.
- `terms` buckets used as exact numbers -> wrong reports -> compute in the source or check the error bound.
- Daily indices with a few MB each -> oversharding -> rollover by size.
- Application bound to a concrete index name -> no zero-downtime reindex -> alias from the first day.

## Validation
- **Completeness**: compare counts per tenant and per day with the source, plus a sample of hashes. Use `_count`, not the capped total.
- **Ordering**: replay events out of order, duplicated, and older than `gc_deletes`. The final state must match the source.
- **Isolation**: search, get by id, aggregations and suggestions as tenant A must never show tenant B. Include hostile `query_string` input.
- **Concurrency**: two updates with the same `if_seq_no` must give exactly one 409.
- **Pagination**: iterate with PIT during writes and assert no duplicates and the expected count.
- **Vector recall**: overlap at k with the exact `dense_vector` query (9.6) or `script_score`, under the same filters.
- **Relevance**: a fixed set of judged queries (`_rank_eval`) before and after analyzer or mapping changes.
- **Rebuild**: time a full rebuild from the source in staging, since that is the real recovery time.

## Sources
- [Breaking changes](https://www.elastic.co/docs/release-notes/elasticsearch/breaking-changes.md)
- [Release notes](https://www.elastic.co/docs/release-notes/elasticsearch.md)
- [Reading and writing documents](https://www.elastic.co/docs/deploy-manage/distributed-architecture/reading-and-writing-documents.md)
- [Near real-time search](https://www.elastic.co/docs/manage-data/data-store/near-real-time-search.md)
- [refresh parameter](https://www.elastic.co/docs/reference/elasticsearch/rest-apis/refresh-parameter.md)
- [Translog](https://www.elastic.co/docs/reference/elasticsearch/index-settings/translog.md)
- [Index settings](https://www.elastic.co/docs/reference/elasticsearch/index-settings/index-modules.md)
- [Mapping limits](https://www.elastic.co/docs/reference/elasticsearch/index-settings/mapping-limit.md)
- [Optimistic concurrency control](https://www.elastic.co/docs/reference/elasticsearch/rest-apis/optimistic-concurrency-control.md)
- [Index API](https://www.elastic.co/docs/api/doc/elasticsearch/operation/operation-index.md)
- [Bulk API](https://www.elastic.co/docs/api/doc/elasticsearch/operation/operation-bulk.md)
- [Get API](https://www.elastic.co/docs/api/doc/elasticsearch/operation/operation-get.md)
- [Search API](https://www.elastic.co/docs/api/doc/elasticsearch/operation/operation-search.md)
- [Pagination](https://www.elastic.co/docs/reference/elasticsearch/rest-apis/paginate-search-results.md)
- [Terms aggregation](https://www.elastic.co/docs/reference/aggregations/search-aggregations-bucket-terms-aggregation.md)
- [query_string](https://www.elastic.co/docs/reference/query-languages/query-dsl/query-dsl-query-string-query.md)
- [simple_query_string](https://www.elastic.co/docs/reference/query-languages/query-dsl/query-dsl-simple-query-string-query.md)
- [dense_vector](https://www.elastic.co/docs/reference/elasticsearch/mapping-reference/dense-vector.md)
- [knn query](https://www.elastic.co/docs/reference/query-languages/query-dsl/query-dsl-knn-query.md)
- [Filtered kNN](https://www.elastic.co/docs/solutions/search/vector/knn/filtered-knn-search.md)
- [kNN performance and accuracy](https://www.elastic.co/docs/solutions/search/vector/knn/optimize-performance-accuracy.md)
- [Exact kNN](https://www.elastic.co/docs/solutions/search/vector/knn/exact-knn.md)
- [Keyword fields](https://www.elastic.co/docs/reference/elasticsearch/mapping-reference/keyword.md)
- [Numeric fields](https://www.elastic.co/docs/reference/elasticsearch/mapping-reference/number.md)
- [_id field](https://www.elastic.co/docs/reference/elasticsearch/mapping-reference/mapping-id-field.md)
- [Aliases](https://www.elastic.co/docs/manage-data/data-store/aliases.md)
- [Reindex examples](https://www.elastic.co/docs/reference/elasticsearch/rest-apis/reindex-indices.md)
- [Profile API](https://www.elastic.co/docs/reference/elasticsearch/rest-apis/search-profile.md)
- [Size your shards](https://www.elastic.co/docs/deploy-manage/production-guidance/optimize-performance/size-shards.md)
- [Document and field level security](https://www.elastic.co/docs/deploy-manage/users-roles/cluster-or-deployment-auth/controlling-access-at-document-field-level.md)
- [Subscriptions](https://www.elastic.co/subscriptions)
- [Snapshots](https://www.elastic.co/docs/deploy-manage/tools/snapshot-and-restore.md)
- [Upgrade](https://www.elastic.co/docs/deploy-manage/upgrade/deployment-or-cluster/elasticsearch.md)
