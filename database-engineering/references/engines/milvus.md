# Milvus

Versions covered: 2.6.x (2.6.28, 2026-12-09) and 3.0.x (3.0.7, 2026-11-30) · Checked: 2026-12-10

"Observed" marks behaviour reproduced on a standalone 3.0.7 container through REST v2. Examples use PyMilvus `MilvusClient`. The older ORM API (`connections.connect()`, `Collection()`) is deprecated.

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
Right for very large vector sets (the vendor's own guidance is hundreds of millions and up), separate scaling of ingestion, index build and query, index types that others lack (DiskANN, GPU, IVF families), and from 3.0 for searching Parquet, Iceberg or Lance files in place.

Not right for a few million vectors already in PostgreSQL (the Milvus docs say the same), for transactional data, or for a team that cannot operate etcd, object storage, a write-ahead log and several node roles. Milvus Lite and standalone are for development and smaller deployments.

## Discover first
All are read-only. `count(*)` runs a query over the loaded collection.
```python
client.get_server_version()
client.list_databases(); client.list_collections()
client.describe_collection("docs")      # fields, partition key, dynamic field, consistency_level, aliases
client.list_aliases("docs")
for name in client.list_indexes("docs"):
    print(client.describe_index("docs", name))   # index_type, metric_type, indexed and pending rows
client.get_load_state("docs")           # not loaded means not searchable
client.query("docs", filter="", output_fields=["count(*)"], consistency_level="Strong")
```
Also ask which message queue and storage format are in use (`common.storage.useLoonFFI` switches on Storage V3), whether `common.security.authorizationEnabled` is true, and which server defaults were overridden in `milvus.yaml`. The Milvus WebUI lists slow requests of the last 15 minutes.

## Data modeling and types
- **Primary key**: one field, `INT64` or `VARCHAR`, not composite. **It is not enforced as unique on insert.** Observed: after two `insert` calls with the same id, `query` returned the second row, a vector search returned the first one, and `count(*)` counted both. The docs call the result unknown behaviour. Use `upsert`, or `auto_id` plus a separate business key.
- **autoID with override upsert** replaces the entity and generates a **new** primary key. Do not store that id elsewhere as a stable reference.
- **Nullability** is fixed at creation. Partition key and primary key fields cannot be nullable. For nullable vector fields see the version table.
- **NULL in filters**: comparisons never match NULL, and neither does their negation. Observed: both `note != "x"` and `not (note == "x")` skip NULL rows. Add `or note is null` when needed.
- **Money**: no decimal type. Store minor units in `INT64`.
- **Time**: `TIMESTAMPTZ` (2.6.6+) takes ISO 8601 with offset and compares in UTC. Before that, use `INT64` epoch milliseconds.
- **`VARCHAR(max_length)` is in bytes**, up to 65,535. Accented and CJK text reaches the limit sooner than a character count suggests. `TEXT` (3.0) has no declared length, but needs Storage V3 and takes no scalar index.
- **Dynamic field** accepts undeclared keys in a hidden JSON column. With it disabled, unknown keys are rejected (observed). Prefer declared fields for anything filtered often.
- **Vectors** are float32, and values sent as float64 lose precision. Also available: `FLOAT16`, `BFLOAT16`, `INT8`, binary and sparse vectors.

```python
from pymilvus import MilvusClient, DataType
schema = client.create_schema(auto_id=False, enable_dynamic_field=False)
schema.add_field("chunk_id", DataType.VARCHAR, is_primary=True, max_length=128)   # tenant:doc:chunk
schema.add_field("tenant_id", DataType.VARCHAR, max_length=64, is_partition_key=True)
schema.add_field("source_version", DataType.INT64)
schema.add_field("content_hash", DataType.VARCHAR, max_length=64)
schema.add_field("emb_v1", DataType.FLOAT_VECTOR, dim=1024)

index = client.prepare_index_params()
index.add_index("emb_v1", index_type="HNSW", metric_type="COSINE", params={"M": 30, "efConstruction": 360})
index.add_index("tenant_id", index_type="INVERTED")
client.create_collection("docs_v1", schema=schema, index_params=index, num_partitions=64,
                         properties={"partitionkey.isolation": True})
```
Passing both schema and index parameters also builds the index and loads the collection.

## Querying
```python
client.search("docs_live", anns_field="emb_v1", data=[vec], limit=10,
    filter="tenant_id == {t} and source_version >= {v}", filter_params={"t": tenant, "v": 7},
    search_params={"params": {"ef": 128}}, output_fields=["chunk_id"],
    consistency_level="Bounded")
```
- **The filter is a string expression. Use `filter_params` templates** (`exprParams` in REST). f-strings allow filter injection, and in a shared collection that is cross-tenant access. Templates also avoid parsing long `IN` lists.
- `search` is approximate nearest neighbour. `query` and `get` are scalar reads without ranking.
- **Pagination**: `offset + limit` must not exceed 16,384 (observed error beyond it). Past that, use `search_iterator` for basic vector search only, not hybrid. For export, use `query_iterator`.
- **Scores**: for `COSINE` and `IP`, higher is better. For `L2`, lower is better, and the value returned is the **squared** distance, so thresholds copied from another engine are wrong.
- **Hybrid search**: one `AnnSearchRequest` per vector field, exactly one query vector in each, one ranker for the call.
- **Upsert modes**: the default replaces the entity, so omitted nullable fields become NULL and an omitted required field fails. `partial_update=True` (2.6.2+) merges. It reads the old entity with strong consistency and needs the collection loaded. A JSON field is always replaced as a whole.
- Delete by a filter that names a single partition key value. Otherwise deletes touch all partitions and cost more compaction.

## Indexing
One index per field. A vector field must be indexed before loading.

| Index | Use | Query lever |
|---|---|---|
| `AUTOINDEX` | default start | none needed |
| `FLAT` | exact, ground truth, small sets | none |
| `HNSW` (defaults `M` 30, `efConstruction` 360) | high recall in memory | `ef`, at least `limit`. Its default is only `max(limit, 16)`, so set it |
| `HNSW_SQ`, `HNSW_PQ`, `HNSW_PRQ` | less memory | `ef`, `refine_k` |
| `IVF_FLAT`, `IVF_SQ8`, `IVF_PQ`, `IVF_RABITQ` | less memory, faster build | `nprobe` |
| `DISKANN` | larger than memory, needs fast local SSD | `search_list` |
| `SPARSE_INVERTED_INDEX` | BM25 and learned sparse vectors | |

- **Quantized HNSW does not refine by default** (`refine: false`). Set `refine: true` and a `refine_type` of higher precision at build time, then raise `refine_k` at query time (2 re-ranks twice the limit). It cannot be switched on only at query time.
- **Scalar indexes**: `INVERTED` (general), `BITMAP` (few distinct values, not on primary keys), `STL_SORT` (ranges), `TRIE` (prefix), `NGRAM` (`LIKE`), `RTREE` (geometry), `FMINDEX` (regex, 3.0.7+). Arithmetic on a field and field-to-field comparisons do not use them.
- **Filtered search** applies the filter first and then searches the matches. The cost is evaluating the expression on every entity in scope, so index the fields. For an expensive expression with a permissive result, `search_params={"hints": "iterative_filter", ...}` searches first and filters candidates in steps. It is slow when few rows match.
- Index builds run in the background per segment. Newly written data sits in growing segments and is searchable before its final index exists.

## Consistency and transactions
There are no multi-entity transactions, no conditional writes and no unique constraints. Upsert is an insert plus a delete. Coordinate concurrent writers of one key outside Milvus: one queue consumer per key, or versioning in the source database.

| Level | Read guarantee |
|---|---|
| `Strong` | waits until all writes before the request are visible |
| `Bounded` (default) | may miss recent writes up to the configured staleness |
| `Session` | the same client sees its own writes |
| `Eventually` | no wait |

- **The default does not give read-after-write.** Observed: a query right after a successful insert returned nothing with the default level and both rows with `Strong`.
- **In 3.0.7 the default staleness (`common.gracefulTime`) went from 5 s to 60 s.** Code that "usually worked" after a short sleep can fail after the upgrade. Request `Session` or `Strong` where the flow needs it, and not everywhere: `Strong` adds latency to each read.
- `Session` belongs to one client object. A write from a worker followed by a read from the API process needs `Strong`.
- Data is acknowledged once in the write-ahead log. `flush()` is not needed for visibility. Calling it after each insert creates many small segments.

## Performance
- **Evidence**: there is no plan output. Use client latency, Prometheus metrics, the WebUI slow request list and `describe_index` pending rows. Measure recall against an exact run.
- **Exact baseline**: build a copy (or a sampled collection) with a `FLAT` index. It scans everything, so do not run it on the production query nodes at full size.
- Levers in order: partition key filter with isolation, scalar index on filter fields, query parameter (`ef`, `nprobe`, `search_list`), memory placement (mmap, tiered storage), then index type or replicas.
- Loaded data must stay under 90% of total query node memory. Release unused collections.
- Shards serve write throughput. The docs suggest about one per 100 million vectors of 768 dimensions (Operational FAQ) or one per 200 million entities (collection guide), with more for write-heavy loads.
- Request only needed `output_fields`. Returning vectors raises latency and can hit the 64 MB response limit.

## Schema change and operations
- **Change of embedding model, same collection**: add a nullable vector field, write both vectors on new data, backfill with `partial_update`, index it, compare, then switch `anns_field`. Rows not yet backfilled are skipped by searches on the new field, so recall looks low until the backfill ends. The alteration guide documents user-defined vector fields from 2.6.18.
- **New collection plus alias** works in every version: create, load, index, then `client.alter_alias(collection_name="docs_v2", alias="docs_live")`. The switch is atomic. A collection with the same name as an alias takes priority over the alias.
- Dimension, data type, primary key and partition key cannot change in place. Dropping fields needs 3.0, and the last vector field cannot be dropped.
- **Expiry**: `collection.ttl.seconds` for all rows, or a per-entity `TIMESTAMPTZ` TTL field (3.0). They are mutually exclusive. Expired rows vanish from reads at once and from storage at the next compaction, typically within 24 hours. Take this into account for erasure requests.
- **Backup**: use the Milvus Backup tool (0.6.x for 3.0.1 and later). Snapshots (3.0, Storage V3) share files with the live collection and are explicitly not a backup. They also keep old files from being removed.
- **Upgrade 2.6 to 3.0**: the release notes promise rollback until a data-format feature is enabled, but the Helm guide warns that an image-only rollback can fail once 3.0.7 has written data. Plan to restore a backup. Do not change the message queue in the same step.
- **Security**: authentication is off unless `authorizationEnabled` is set, and the well-known `root:Milvus` credential must be changed. RBAC works per instance, database and collection, **not per partition or partition key**.

**Tenancy**

| Strategy | Tenants | Isolation |
|---|---|---|
| Database | 64 by default | physical, RBAC |
| Collection | up to 65,536 units | physical, RBAC |
| Partition | 1,024 per collection | physical, no RBAC |
| Partition key | millions | logical: tenants share partitions by hash |

The partition key is not a security boundary. The filter `tenant_id == {t}` is what isolates tenants, and a request without it reads them all. `partitionkey.isolation` builds one index per key, works only with HNSW, and then every search must name exactly one key value. Still add a scalar index on the key.

## Limits
- `topk`, `offset + limit` and the number of query vectors: 16,384 each. Insert, search and query: 64 MB per call.
- 64 fields per collection, one index per field, 16 shards, 1,024 partitions, 32,768 dimensions.
- The 65,536 collection limit counts **shards x partitions**. A partition key collection uses 16 units by default, so about 4,096 of those fill an instance.

## Version-dependent features
| Feature | Since/changed in | Note |
|---|---|---|
| Add nullable scalar fields, `partial_update` (2.6.2), `TIMESTAMPTZ` (2.6.6) | 2.6 | 2.5 and earlier: schema immutable |
| Add vector field to an existing collection | 2.6.18 per the guide | Other pages say 3.0. Test on your build |
| Drop fields, add BM25 or MinHash function online | 3.0 | Function backfill needs Storage V3 settings |
| `ORDER BY`, `GROUP BY` aggregates, facets on the server | 3.0 | |
| External collections, snapshots, `TEXT` | 3.0 | **Need Storage V3, which is off by default** |
| New index algorithms (SINDI and others) | 3.0 | Opt-in through `dataCoord.targetVecIndexVersion` |
| `IS NULL` filter on vector fields | 3.0.3 | Finds rows awaiting an embedding |
| Bounded staleness 60 s, some proxy metrics renamed, Import V3 automatic | 3.0.7 | Check dashboards and read-after-write code |

## Common mistakes
- `insert` for data that may exist -> duplicates with inconsistent reads -> `upsert` with a deterministic key.
- Reading right after a write with the default level -> intermittent "not found" -> `Session` or `Strong`.
- Building filters with f-strings -> injection and tenant leaks -> `filter_params`.
- Treating the partition key as authorization -> missing filter leaks data -> inject the filter in one server-side layer and test it.
- Full upsert to change one field -> nullable fields erased -> `partial_update=True`.
- One collection per tenant with partition keys -> capacity exhausted early -> count units, or share a collection.
- Quantized index without `refine` -> low recall blamed on the model -> build with refinement.
- Enabling Storage V3 to try a feature -> no way back to 2.6 -> test on a separate instance.
- Mixing embedding models in one vector field -> no error, meaningless ranking -> one field or collection per model revision.

## Validation
- **Recall**: compare top-k ids with a `FLAT` copy at `Strong` consistency, with real filters, for small and large tenants.
- **Duplicates**: after a load, compare `count(*)` with the number of distinct source keys. A larger count means duplicated ids.
- **Isolation**: query without the tenant filter in a test and require the data layer to refuse it.
- **Freshness**: test write then read through the same two processes used in production.
- **Index**: `describe_index` shows zero pending rows before any benchmark.
- **Migration**: `emb_v2 IS NULL` returns no rows (3.0.3+) before switching.

## Sources
- [Release notes](https://milvus.io/docs/release_notes.md)
- [Consistency](https://milvus.io/docs/consistency.md)
- [Multi-tenancy](https://milvus.io/docs/multi_tenancy.md)
- [Partition key](https://milvus.io/docs/use-partition-key.md)
- [Limits](https://milvus.io/docs/limitations.md)
- [Collection count limits](https://milvus.io/docs/limit_collection_counts.md)
- [Create collection](https://milvus.io/docs/create-collection.md)
- [Primary field and AutoID](https://milvus.io/docs/primary-field.md)
- [Nullable fields](https://milvus.io/docs/nullable-and-default.md)
- [TIMESTAMPTZ](https://milvus.io/docs/timestamptz-field.md)
- [Upsert](https://milvus.io/docs/upsert-entities.md)
- [Basic vector search](https://milvus.io/docs/single-vector-search.md)
- [Filtered search](https://milvus.io/docs/filtered-search.md)
- [Filter templating](https://milvus.io/docs/filtering-templating.md)
- [Search iterator](https://milvus.io/docs/with-iterators.md)
- [Metrics](https://milvus.io/docs/metric.md)
- [Index selection](https://milvus.io/docs/index_selection.md)
- [HNSW_SQ](https://milvus.io/docs/hnsw-sq.md)
- [Scalar indexes](https://milvus.io/docs/scalar_index.md)
- [Alter collection schema](https://milvus.io/docs/add-fields-to-an-existing-collection.md)
- [Aliases](https://milvus.io/docs/manage-aliases.md)
- [Storage V3](https://milvus.io/docs/storage-v3.md)
- [Snapshots](https://milvus.io/docs/snapshots.md)
- [Backup](https://milvus.io/docs/milvus_backup_overview.md)
- [TTL](https://milvus.io/docs/set-collection-ttl.md)
- [Upgrade with Helm](https://milvus.io/docs/upgrade_milvus_cluster-helm.md)
- [Authentication](https://milvus.io/docs/authenticate.md)
- [Product FAQ](https://milvus.io/docs/product_faq.md)
- [Operational FAQ](https://milvus.io/docs/operational_faq.md)
- [WebUI](https://milvus.io/docs/milvus-webui.md)
