# Qdrant

Versions covered: 1.16 to 1.20 (1.20.3, 2026-12-01) · Checked: 2026-12-10

"Observed" marks behaviour reproduced on a single-node 1.20.3 container.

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
Right for similarity search with metadata filters, many tenants in one collection, hybrid dense plus sparse or BM25 retrieval, and a vector workload that must scale apart from the primary database.

Not right as the system of record. There are no multi-point transactions, no joins, no unique constraints beyond the point id, and point operations do not pass through consensus. Keep the source rows and source text elsewhere so that the collection can be rebuilt. For a small corpus already in PostgreSQL, see [pgvector.md](pgvector.md).

## Discover first
All are read-only. The `exact: true` count scans matching points, so run it with care on very large collections.
```http
GET /                                   # server version
GET /collections
GET /aliases                            # the app may use an alias, not a collection name
GET /collections/{name}                 # vectors, distance, hnsw, quantization, strict mode, payload_schema
GET /collections/{name}/cluster         # shards and replica states
GET /collections/{name}/optimizations   # running and queued rebuilds (1.17+)
GET /profiler/slow_requests             # per node, needs manage access
POST /collections/{name}/points/count   {"exact": true}
POST /collections/{name}/points/scroll  {"limit": 5, "with_payload": true, "with_vector": false}
```
Read three things from collection info: `payload_schema` lists the indexed payload fields (an empty object means every filter is unindexed), `indexed_vectors_count` against `points_count` shows how much HNSW covers, and `status` is `green`, `yellow` (optimizing), `grey` (optimizations paused after a restart until any update arrives) or `red`. Both counts are documented as approximate. Use the count endpoint for real numbers.

## Data modeling and types
- **Point id** is an unsigned 64-bit integer or a UUID. Arbitrary strings are rejected. Derive a UUIDv5 from the source key (`tenant:document:chunk`) so that retries overwrite instead of duplicating.
- **Vectors**: prefer named vectors from the first day, even with one model. Only a collection created with named vectors can gain a second model in place (1.18+). Size and distance cannot change after creation.
- **Distance**: `Cosine`, `Dot`, `Euclid`, `Manhattan`. With `Cosine` the vectors are normalized on upload and the original magnitude is lost (observed: `[3,4,0]` reads back as `[0.6,0.8,0]`). Use `Dot` when magnitude carries meaning. `Dot` on unnormalized output of a model trained for cosine ranks long vectors first.
- A zero vector is accepted under `Cosine` and scores 0 against everything (observed). Reject it in the application: it usually means a failed embedding call.
- **Money**: payload numbers are 64-bit integers or 64-bit floats, with no decimal type. Store minor units as integers.
- **Time**: `datetime` payloads are RFC 3339 with microsecond resolution. Range filters need a `datetime` index to be fast.
- **Missing values**: `is_empty` matches absent, `null` and `[]`. `is_null` matches only an explicit `null`. A `must_not` range also returns points where the field is absent (observed), so a negated filter is not proof that the field exists.
- **Arrays**: two conditions on `offers[].shop` and `offers[].price` can be satisfied by different elements. Use a `nested` filter for same-element semantics.
- Payload is schemaless: nothing rejects a misspelled field. The collection enforces only vector name and dimension.
- Keep in the payload: `tenant_id`, source id, source version, `content_hash`, and the embedding model revision when it is not encoded in the vector name.

## Querying
One endpoint serves search, hybrid, recommendation and full-text. Values travel as JSON, so there is no query string to inject into, but never accept a complete `filter` object from a client.
```http
POST /collections/docs/points/query
{
  "query": [0.12, 0.07, 0.91],
  "using": "dense_v2",
  "filter": {"must": [
    {"key": "tenant_id", "match": {"value": "t_42"}},
    {"key": "published_at", "range": {"gte": "2026-01-01T00:00:00Z"}}
  ]},
  "params": {"hnsw_ef": 128},
  "limit": 10,
  "with_payload": ["source_id", "title"]
}
```
- Payload and vectors are omitted from query results unless requested.
- **Upsert replaces the whole point.** Upserting an existing id without its payload erases the payload, and unspecified named vectors are removed. Use `set_payload` or `PUT /points/vectors` for partial changes. The latter fails with "not found" when the point does not exist (observed).
- `update_mode` (1.17+): `upsert`, `insert_only`, `update_only`. `insert_only` silently ignores existing ids.
- **Pagination**: `offset` retrieves `offset + limit` internally, and the approximate order can repeat or skip points between pages. Fetch one larger batch and page on the client, or exclude seen ids with `must_not: has_id`.
- **Full iteration**: `scroll` pages by id with `next_page_offset`. With `order_by` it returns no next offset. Use `start_from` plus `has_id` exclusion for ties, and have a range-capable index. A `slice` condition (1.19+) splits a scroll between workers and gives a reproducible sample.
- `score_threshold` depends on metric and model. Higher is better for `Cosine` and `Dot`, lower for `Euclid` and `Manhattan`. Recalibrate it whenever the model changes.
- `query/groups` returns the best chunks per document but has no `offset`. Facets return 10 hits by default.
- Sparse search is exact and returns only points that share a non-zero index with the query, so it can return fewer than `limit`.

## Indexing
Two independent kinds: HNSW over dense vectors, and payload indexes over fields.

| Payload index | Serves | Note |
|---|---|---|
| `keyword`, `uuid` | match, facets | `is_tenant: true` co-locates tenant data on disk |
| `integer` | match and range | `lookup` and `range` can be disabled separately |
| `float`, `datetime` | range, `order_by` | `is_principal: true` for the dominant range filter |
| `text` | token and phrase match, BM25 (1.20+) | phrase match needs `phrase_matching: true` |
| `geo`, `bool` | geo shapes, match | |

```http
PUT /collections/docs/index?wait=true
{"field_name": "tenant_id", "field_schema": {"type": "keyword", "is_tenant": true}}
```
- **Create payload indexes before loading data.** Qdrant adds filter-aware edges to HNSW only for payload indexes that exist when the graph is built. An index added later speeds up the filter but leaves the graph without those edges until HNSW is rebuilt. The documented trigger is raising `ef_construct` by 1 and leaving it there. That re-indexes every segment.
- How a filtered search runs, decided per segment: few matches means the payload index plus exact scoring. Many matches means the filterable HNSW.
- Extra edges exist per index, not per combination. Two or more strict filters together, or many deleted points, can disconnect the graph and lower recall. Enable ACORN (1.16+) for those queries: `"acorn": {"enable": true, "max_selectivity": 0.4}`. The docs put it at roughly 2 to 10 times slower.
- An unindexed filter still works, only slowly. Make it an error with strict mode: `{"strict_mode_config": {"enabled": true, "unindexed_filtering_retrieve": false, "unindexed_filtering_update": false}}`. Enabling strict mode without explicit limits restricts almost nothing. Qdrant Cloud enables it with limits by default.
- A vector index is built only above `indexing_threshold` (10000 kB by default, per segment). Below that, search is an exact scan, so a small test collection always shows perfect recall.
- HNSW defaults: `m` 16, `ef_construct` 100, query `ef` equal to `ef_construct`.

**Quantization** keeps the original vectors and adds a compressed copy. Rescoring with the originals is on by default only for binary and for TurboQuant at 2 bits or fewer. Scalar, product and 4 or 8-bit TurboQuant do not rescore unless `params.quantization.rescore` is true. `oversampling: 2.0` with `limit: 10` takes 20 candidates and rescores them. TurboQuant **datatypes** (`turbo4`, `turbo8`, `turbo16`) are different: they replace the originals, so exact search is then also lossy. Keep the source text or the full vectors elsewhere.

## Consistency and transactions
- A write is first stored in the write-ahead log, then applied in the background. REST, Go and Rust default to `wait=false`, where `acknowledged` means logged, not searchable, and the operation can still fail later. The Python, TypeScript, Java and .NET clients default to `wait=true`. Set it explicitly.
- A batch is not a transaction. In a cluster a write that fails `write_consistency_factor` may be partially applied. Repeat it: upserts with stable ids are idempotent.

| Control | Default | Effect |
|---|---|---|
| `ordering` (write) | `weak` | concurrent writes to one point can reach replicas in different orders, and replicas then disagree |
| `ordering=medium` | | serialized by a dynamically elected leader, with small risk when it changes |
| `ordering=strong` | | serialized by the permanent leader, unavailable while that leader is down |
| `write_consistency_factor` | 1 | replicas that must acknowledge. Replicas already marked dead are not counted |
| `consistency` (read) | 1 | `majority`, `quorum` and `all` return points present on that many replicas |

Ordering holds only among writes that use the same setting, so every writer of a point must use `strong`, including backfill jobs.

**Optimistic concurrency** (1.16+): add a version condition and force `update_only`.
```http
PUT /collections/docs/points?wait=true&ordering=strong
{
  "points": [{"id": 1, "vector": {"dense_v2": [0.1, 0.2, 0.3]}, "payload": {"tenant_id": "t_42", "version": 3}}],
  "update_filter": {"must": [{"key": "version", "match": {"value": 2}}]},
  "update_mode": "update_only"
}
```
- **A failed condition is not reported as an error.** Observed: the call returns `status: completed` and the point is unchanged. Read the point back and compare `version`, or keep concurrency control in the source database.
- Without `update_mode: update_only`, a missing point is inserted regardless of the filter (documented and observed).
- Two writers can race to the same new version and both read it back. Write a unique `write_id` in the payload as well if the winner matters.

Replica lag can make a point appear and disappear between reads. The `X-Qdrant-Route-Affinity` header (1.19+) pins a caller to one replica on a best-effort basis.

## Performance
- **Evidence**: there is no plan output. Use the `time` field of the response, `GET /profiler/slow_requests` (operations above 50 ms, in memory, per node) and `/metrics`. Then compare the same query with `exact: true`.
- **`exact: true` is a full scan.** Run it off-peak with a small query sample. Strict mode can forbid it with `search_allow_exact: false`.
- Order of levers: payload index on each filtered field, `hnsw_ef`, quantization with compressed vectors in RAM, then `m` and `ef_construct` (full rebuild), then replicas.
- `indexed_only: true` gives steady latency during bulk load, but recent points can be missing or blink.
- `prevent_unoptimized` (experimental) defers visibility until the index is built. Combined with `wait=true`, writes block until indexing finishes and can stall the update queue.
- For bulk load, send batches, set payload indexes first, and wait for `green` before measuring.
- 1.19+ expresses placement as `memory: pinned | cached | cold` per component instead of the older `on_disk` and `always_ram` flags.

## Schema change and operations
- Changing HNSW, quantization or memory placement is online but rebuilds segments in the background. `PATCH /collections/{name}` can block while it waits for running optimizers.
- **Change of embedding model**, option A (1.18+, named vectors): `PUT /collections/docs/vectors/dense_v2`, write both vectors, backfill with `update_vectors`, compare quality, switch `using`, then delete the old vector. Pause updates and deletes of existing points during the backfill, or the job can write an embedding of stale text.
- Option B (any version): new collection, dual writes, backfill with `insert_only`, then swap the alias. Deletes need a tombstone or a pause, because the backfill can restore a deleted point.
```http
POST /collections/aliases
{"actions": [
  {"delete_alias": {"alias_name": "docs_live"}},
  {"create_alias": {"collection_name": "docs_v2", "alias_name": "docs_live"}}
]}
```
  The swap is atomic in one request. The query embedding model must switch at the same moment as the alias: one configuration value should select both.
- **Snapshots** are per collection and per node, and do not include aliases. They restore only to the same or the next minor version. Restoring into a new collection needs `priority: snapshot`: the default `replica` leaves it empty.
- **Upgrades**: one minor version at a time, from the latest patch of each. Upgrade servers before clients.
- **Security**: a self-hosted server starts with no authentication and listens on all interfaces. Set `api_key`, TLS and network isolation, including for port 6335. JWTs (`jwt_rbac`) grant access per collection. There is no per-tenant authorization inside a collection, so the tenant filter must come from the authenticated context on the server.

**Tenancy**

| Pattern | Use when |
|---|---|
| One collection, `is_tenant` index, filter on every call | many small tenants (default choice) |
| Same plus `m: 0`, `payload_m: 16` | queries are always per tenant. Global search becomes slow |
| Custom sharding with `shard_key` | few large tenants |
| Tiered: shared fallback shard plus promoted shards (1.16+) | skewed sizes. Keep `shard_number` at 1 |
| Collection per tenant | few tenants with strict isolation. Each has fixed overhead |

IDF and BM25 statistics are shared by all tenants of a shard. Scope them with `params.idf.corpus` (1.19+).

## Limits
- Multivector: `sub_vectors * dimension < 1,048,576` per point, not configurable.
- Qdrant Cloud: 1000 collections per cluster by default.
- Nested per-element indexes cover one array level and cannot also be tenant or principal indexes.
- Consensus needs a majority. With two nodes, losing one blocks collection changes. Use three or more.
- `group_by` accepts only keyword and integer fields.

## Version-dependent features
| Feature | Since/changed in | Note |
|---|---|---|
| Conditional updates, ACORN, tiered multitenancy | 1.16 | |
| `update_mode`, weighted RRF, audit log, `enable_hnsw: false` per payload index | 1.17 | |
| Add or drop named vectors, TurboQuant, RocksDB removed | 1.18 | Do not skip minors when upgrading |
| `turbo4` datatype, `memory` tiers, keyword prefix match, `slice`, per-query IDF, route affinity, quotas | 1.19 | Default update queue length reduced from 1M to 200 |
| BM25 on the text payload index, `turbo8`/`turbo16`, `nested` indexes, `match.substring` | 1.20 | Substring match is a full scan and strict mode always rejects it |
| Internal API enforces the key | 1.20 | A cluster with only `read_only_api_key` loses peer communication |

## Common mistakes
- Creating the payload index after loading -> slow or low-recall filtered search -> create it first, or rebuild HNSW.
- Treating a conditional update response as proof -> silent lost update -> read back the version.
- Upserting to change one field -> payload or other vectors erased -> `set_payload` or `update_vectors`.
- Trusting `acknowledged` -> missing read-after-write -> `wait=true` where the flow needs it.
- Concurrent writers with `weak` ordering -> replicas diverge -> one ordered writer per key, or `ordering=strong` everywhere.
- Optional tenant filter in the repository layer -> cross-tenant leak -> require it as an argument and test its absence.
- Measuring recall on a small or unindexed collection -> false 1.0 -> check `indexed_vectors_count` first.
- Quantizing without rescoring and checking only latency -> quality loss unnoticed -> measure recall with and without `quantization.ignore`.
- Mixing vectors of two models in one named vector -> meaningless scores without any error -> one named vector per model revision.

## Validation
- **Recall**: sample real queries together with their filters. Run each with `exact: true` and with production parameters, compute overlap at k, and report it per filter selectivity and for the smallest and largest tenant.
- **Index use**: every filtered field appears in `payload_schema`. Run the test suite with strict mode rejecting unindexed filters.
- **Isolation**: insert near-identical vectors for two tenants and assert that neither sees the other, also in scroll, count, facets and groups.
- **Concurrency**: run two conditional updates in parallel and assert one winner by reading back.
- **Completeness**: compare exact counts and a sample of `content_hash` values against the source, per tenant.
- **Migration**: no point lacks the new vector (`must_not: {"has_vector": "dense_v2"}` counts 0) before switching.

## Sources
- [Releases](https://github.com/qdrant/qdrant/releases)
- [Points](https://qdrant.tech/documentation/manage-data/points.md)
- [Collections](https://qdrant.tech/documentation/manage-data/collections.md)
- [Vectors](https://qdrant.tech/documentation/manage-data/vectors.md)
- [Payload](https://qdrant.tech/documentation/manage-data/payload.md)
- [Indexing](https://qdrant.tech/documentation/manage-data/indexing.md)
- [Quantization](https://qdrant.tech/documentation/manage-data/quantization.md)
- [Multitenancy](https://qdrant.tech/documentation/manage-data/multitenancy.md)
- [Search](https://qdrant.tech/documentation/search/search.md)
- [Filtering](https://qdrant.tech/documentation/search/filtering.md)
- [Low-latency search](https://qdrant.tech/documentation/search/low-latency-search.md)
- [Consistency guarantees](https://qdrant.tech/documentation/scaling/consistency-guarantees.md)
- [Horizontal scaling](https://qdrant.tech/documentation/scaling/horizontal-scaling.md)
- [Optimizer](https://qdrant.tech/documentation/ops-optimization/optimizer.md)
- [Administration and strict mode](https://qdrant.tech/documentation/ops-configuration/administration.md)
- [Slow request log](https://qdrant.tech/documentation/ops-monitoring/slow-request-log.md)
- [Security](https://qdrant.tech/documentation/security.md)
- [Snapshots](https://qdrant.tech/documentation/snapshots.md)
- [Upgrades](https://qdrant.tech/documentation/upgrades.md)
- [Measuring ANN recall](https://qdrant.tech/documentation/tutorials-search-engineering/ann-recall.md)
- [Embedding model migration](https://qdrant.tech/documentation/tutorials-operations/embedding-model-migration.md)
