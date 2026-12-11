# pgvector

Versions covered: 0.8.x and 1.0.0 (2026-12-08; runs on PostgreSQL 15 to 19) · Checked: 2026-12-10

A PostgreSQL extension: transactions, locking, RLS, pooling and backups follow [postgresql.md](postgresql.md). This file covers what vectors add. "Observed" marks behaviour reproduced on pgvector 1.0.0 with PostgreSQL 19.0.

## Contents
- [Fit](#fit) · [Discover first](#discover-first) · [Data modeling and types](#data-modeling-and-types) · [Querying](#querying) · [Indexing](#indexing) · [Consistency and transactions](#consistency-and-transactions) · [Performance](#performance)
- [Schema change and operations](#schema-change-and-operations) · [Limits](#limits) · [Version-dependent features](#version-dependent-features) · [Common mistakes](#common-mistakes) · [Validation](#validation) · [Sources](#sources)

## Fit
Right when embeddings belong to rows already in PostgreSQL and must be filtered, joined, secured and updated transactionally with them, and the active index fits in memory on one server.

Consider a dedicated engine when the index far exceeds available memory, when very high write and query rates must scale horizontally, or when most queries combine large cardinality filters with strict recall and latency targets. For small sets, or filters that leave few rows, no vector index is needed: exact search is simpler and has perfect recall.

## Discover first
Read-only. The installed extension version decides defaults, so check it before tuning; the server package can be newer than the version active in the database.
```sql
SELECT extversion FROM pg_extension WHERE extname = 'vector';
SELECT name, default_version FROM pg_available_extensions WHERE name = 'vector';

-- Vector columns: declared type and storage mode (p = PLAIN, e = EXTERNAL, x = EXTENDED)
SELECT attrelid::regclass, attname, format_type(atttypid, atttypmod), attstorage
FROM pg_attribute WHERE atttypid IN ('vector'::regtype, 'halfvec'::regtype, 'sparsevec'::regtype) AND attnum > 0;

-- Vector indexes: operator class, options, predicate, validity, size
SELECT i.indexrelid::regclass, i.indisvalid, pg_size_pretty(pg_relation_size(i.indexrelid)), pg_get_indexdef(i.indexrelid)
FROM pg_index i JOIN pg_class c ON c.oid = i.indexrelid JOIN pg_am a ON a.oid = c.relam
WHERE a.amname IN ('hnsw', 'ivfflat');

-- Settings appear only after the library is loaded in this session
LOAD 'vector';
SELECT name, setting, enumvals FROM pg_settings WHERE name LIKE 'hnsw.%' OR name LIKE 'ivfflat.%';
SELECT setdatabase, setrole, setconfig FROM pg_db_role_setting;
```
`LOAD` can be refused for unprivileged roles; running any query that uses a vector operator loads the library too.

## Data modeling and types
| Type | Storage in bytes | Max stored | Max indexed |
|---|---|---|---|
| `vector(n)` | 4n + 8 | 16,000 dimensions | 2,000 |
| `halfvec(n)` | 2n + 8 | 16,000 dimensions | 4,000 |
| `bit(n)` | n/8 + 8 | | 64,000 |
| `sparsevec(n)` | 8 per non-zero + 16 | 16,000 non-zero | 1,000 non-zero, HNSW only |

```sql
CREATE TABLE chunks (
  id         bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  tenant_id  bigint NOT NULL,
  content    text NOT NULL, content_hash text NOT NULL,
  model      text NOT NULL,          -- embedding model and revision
  embedding  halfvec(1536)           -- NULL until computed
);
```
- Always declare dimensions. A bare `vector` column accepts mixed sizes and cannot be indexed directly (observed: "column does not have dimensions"); it needs an expression index with a cast plus a partial predicate per model.
- Distances between embeddings of different models are meaningless even when dimensions match. Store the model, filter on it, and migrate models through a second column or table rather than overwriting in place.
- NULL vectors are not in the index, and zero vectors are not indexed for cosine (their cosine distance is `NaN`). Those rows disappear from indexed results. Reject zero vectors at write time.
- Elements must be finite; `NaN` and infinity are rejected.
- Values above roughly 2 kB go out of line by default. `STORAGE PLAIN` keeps them in the heap page, which the README recommends for speed. The row must then fit in one 8 kB page, and scans of other columns read more pages.

## Querying
| Operator | Distance | Index operator class (`vector_`, `halfvec_` or `sparsevec_` prefix) |
|---|---|---|
| `<->` | L2 | `*_l2_ops` |
| `<=>` | cosine distance | `*_cosine_ops` |
| `<#>` | **negative** inner product | `*_ip_ops` |
| `<+>` | L1 | `*_l1_ops` (HNSW only) |
| `<~>` / `<%>` | Hamming / Jaccard | `bit_hamming_ops` / `bit_jaccard_ops` (Jaccard is HNSW only) |

```sql
SELECT id, content, embedding <=> $1::halfvec AS distance
FROM chunks
WHERE tenant_id = $2 AND model = $3
ORDER BY embedding <=> $1::halfvec
LIMIT $4;
```
Bind the vector as a parameter in text form `[0.1,0.2]`, or through the driver's pgvector adapter. The index is considered only when all of these hold:

- `ORDER BY` is the bare distance operator, ascending. `ORDER BY 1 - (embedding <=> $1) DESC` scans and sorts the table.
- There is a `LIMIT`. Version 1.0 stopped using the index without one.
- The operator matches the operator class, and the query repeats the indexed expression exactly, including casts.

Return similarity as `1 - (embedding <=> $1)` in the select list, not in `ORDER BY`. For vectors normalized to length 1, inner product gives the same order as cosine at lower cost.

**Distance threshold.** Put the threshold outside a materialized CTE and other filters inside. A threshold in `WHERE` makes an iterative scan keep searching for rows that cannot exist. Because 1.0 enables iterative scans for HNSW by default, this pattern can regress on upgrade.
```sql
WITH nearest AS MATERIALIZED (
  SELECT id, embedding <=> $1 AS distance FROM chunks WHERE tenant_id = $2 ORDER BY distance LIMIT 20
)
SELECT id, distance FROM nearest WHERE distance < $3 ORDER BY distance;
```

**Hybrid search.** Run full-text and vector searches separately with their own limits, then combine ranks (Reciprocal Rank Fusion). `ts_rank` and vector distance are not on a comparable scale.

## Indexing
| | HNSW | IVFFlat |
|---|---|---|
| Query trade-off | Better speed at a given recall | Lower |
| Build | Slower, more memory | Faster, less memory |
| Needs data before build | No | Yes: centroids come from existing rows |
| Build options | `m` 16 (2 to 100), `ef_construction` 64 (4 to 1000, at least 2 x `m`) | `lists` (1 to 32768): start at rows/1000 up to 1M rows, then sqrt(rows) |
| Query options | `hnsw.ef_search` 40 (max 1000) | `ivfflat.probes`: sqrt(lists) since 1.0, **1 before** |

```sql
SET maintenance_work_mem = '8GB';              -- size to the host; builds slow sharply once the graph spills
SET max_parallel_maintenance_workers = 7;
CREATE INDEX CONCURRENTLY chunks_embedding_idx ON chunks USING hnsw (embedding halfvec_cosine_ops);
SELECT phase, round(100.0 * blocks_done / nullif(blocks_total, 0), 1) FROM pg_stat_progress_create_index;
```
- Load data first, then build. A failed concurrent build leaves an INVALID index; see the PostgreSQL file.
- In Docker, a parallel HNSW build needs `--shm-size` at least as large as `maintenance_work_mem`.
- Above 2,000 dimensions: index `(embedding::halfvec(3072)) halfvec_cosine_ops` and repeat the cast in the query.
- Binary quantization makes a much smaller index but needs re-ranking on the original vectors:
```sql
SELECT id FROM (
  SELECT id, embedding FROM chunks
  ORDER BY binary_quantize(embedding)::bit(1536) <~> binary_quantize($1::halfvec(1536)) LIMIT 200
) c ORDER BY embedding <=> $1::halfvec(1536) LIMIT 10;  -- index: ((binary_quantize(embedding)::bit(1536)) bit_hamming_ops)
```

### Filtered search and recall
An approximate index does not know your `WHERE` clause. It yields candidates in distance order and PostgreSQL filters **after**. With `ef_search = 40` and a filter matching 10% of rows, about 4 rows survive on average, with no error. RLS policies are filters too and have the same effect. Observed, with a filter matching about 0.1% of 20,000 rows: iterative scan off returned 0 of 10 requested rows; on, it returned 10 after discarding 17,255.

| Situation | Approach |
|---|---|
| Filter leaves few rows | B-tree on the filter column and exact sort. The planner usually chooses this if the index exists and statistics are fresh |
| A few fixed filter values | Partial HNSW index per value. The predicate must be provable, so a generic plan with `WHERE category_id = $1` cannot use it (observed) |
| Many values, each large (tenants) | `PARTITION BY LIST` or `HASH` on the filter column, with one vector index per partition |
| Filter matches a large share | One HNSW index with iterative scan |

**Iterative scans** (0.8.0+) continue through the index until `LIMIT` is satisfied or a cap is reached.

| Setting | Default | Meaning |
|---|---|---|
| `hnsw.iterative_scan` | `strict_order` in 1.0, **`off` in 0.8** | `relaxed_order` has better recall but slightly unordered results |
| `hnsw.max_scan_tuples` | 20000 | Approximate cap on visited tuples |
| `hnsw.scan_mem_multiplier` | 1 | Multiple of `work_mem`. Raise it if raising `max_scan_tuples` has no effect |
| `ivfflat.iterative_scan` | `off`, also in 1.0 | Only `off` or `relaxed_order` |
| `ivfflat.max_probes` | 32768 | Cap on probes |

A cap still means fewer rows than `LIMIT`, silently. Set options per transaction with `SET LOCAL` so they do not leak through a pooler. To restore strict order after `relaxed_order`, wrap the query in a materialized CTE and use `ORDER BY distance + 0` (the `+ 0` is needed on PostgreSQL 17+).

These settings exist only after the extension library is loaded in the session, which happens at the first use of a vector type or operator. On a fresh connection, `current_setting('hnsw.ef_search')` and `SHOW hnsw.ef_search` fail with `unrecognized configuration parameter`, while `SET LOCAL` and `set_config(name, value, true)` work (observed, PostgreSQL 18, pgvector 1.0). Do not read the old values to restore them: `SET LOCAL` ends with the transaction. To read one anyway, use `current_setting(name, true)`, which returns NULL when it is not registered.

**Generic plans lose the vector index.** The planner chooses the HNSW scan only when it sees the query vector and the filter values. Observed on PostgreSQL 18 with pgvector 1.0, one tenant with 20,000 rows, others with 170, an HNSW index and a B-tree on `tenant_id`: the custom plan of a prepared statement used `Index Scan using <hnsw index>` with `Order By`; its generic plan used the B-tree and sorted every row of the tenant. The same happened when the query vector came from a CTE. Drivers get there by themselves: psycopg 3 prepares a statement once it has run 5 times (`prepare_threshold`), and PostgreSQL may then give it a generic plan. Keep the plan custom with `SET LOCAL plan_cache_mode = force_custom_plan` in the search transaction, or turn off preparation for that statement (`prepare=False` in psycopg), and pass the vector as a parameter, not through a subquery.

## Consistency and transactions
- Vector rows obey normal MVCC: an embedding written with its source row commits atomically and is searchable on commit. There is no index refresh delay.
- Indexes are WAL-logged, so replication and point-in-time recovery work. Replicas have normal replication lag.
- Call the embedding API outside the transaction. Then write conditionally, so a slow response cannot overwrite a newer text:
```sql
UPDATE chunks SET embedding = $1, model = $2 WHERE id = $3 AND content_hash = $4;  -- 0 rows: content changed, recompute
```
- Results are approximate and can change after a rebuild, a vacuum or a setting change. Tests must not assert exact ids from an approximate scan. Retryable errors are those of PostgreSQL.

## Performance
```sql
BEGIN;
SET LOCAL hnsw.ef_search = 100;
EXPLAIN (ANALYZE, BUFFERS, SETTINGS) SELECT id FROM chunks WHERE tenant_id = $1 ORDER BY embedding <=> $2 LIMIT 10;  -- executes
COMMIT;
```
Check that the node is `Index Scan using <vector index>` with an `Order By`, how large `Rows Removed by Filter` is, and whether actual rows reach the `LIMIT`. `SETTINGS` shows changed pgvector parameters from 1.0.

Levers, in usual order: the right filter strategy; `ef_search` or `probes` against measured recall; `halfvec` for a smaller working set; keeping the index in `shared_buffers` and the OS cache; quantization with re-ranking; then `m` and `ef_construction`, which need a rebuild. For exact search, raise `max_parallel_workers_per_gather`. In 1.0 index scans use asynchronous I/O, so `effective_io_concurrency` matters.

**Measure recall, not only latency.** Exact results come from the same query with index scans disabled:
```sql
BEGIN; SET LOCAL enable_indexscan = off; /* same query */ COMMIT;  -- full scan: run on a sample or a replica
```
Recall@k is the overlap with that list divided by k, averaged over real queries and computed per filter class.

## Schema change and operations
- Upgrade: install the new package, then `ALTER EXTENSION vector UPDATE` in each database. Before going to 1.0, rewrite distance-threshold queries as above or set `ALTER DATABASE app SET hnsw.iterative_scan = off`, and expect IVFFlat queries to be slower but more accurate because `probes` changed.
- Stay on a current patch release. 0.8.2 fixed a buffer overflow in parallel HNSW builds, 0.8.3 a possible HNSW index corruption during vacuum, and 0.8.7 a buffer overflow in IVFFlat builds.
- Vacuuming HNSW is slow. After heavy deletes or updates, run `REINDEX INDEX CONCURRENTLY`, then `VACUUM`.
- IVFFlat centroids are fixed at build time. After substantial growth or drift, reindex with a recomputed `lists`.
- Changing dimensions or model: add a column, backfill in batches, build its index concurrently, compare retrieval quality, switch reads, then drop the old column.
- Embeddings can disclose source content. Apply the same RLS, retention and deletion rules as to the text.

## Limits
| Item | Limit |
|---|---|
| Stored dimensions (`vector`, `halfvec`) | 16,000 |
| Indexed dimensions | `vector` 2,000; `halfvec` 4,000; `bit` 64,000; `sparsevec` 1,000 non-zero |
| `hnsw.ef_search` | 1000 |
| Table or partition size | 32 TB (PostgreSQL) |

## Version-dependent features
| Feature | Since/changed in | Note |
|---|---|---|
| `halfvec`, `sparsevec`, `bit` indexes, `binary_quantize`, `subvector` | 0.7.0 | |
| Iterative index scans, better filter cost estimates | 0.8.0 | Opt-in |
| HNSW iterative scan on by default; IVFFlat `probes` = sqrt(lists); no index use without `LIMIT`; async I/O; vacuum progress | 1.0.0 | Drops PostgreSQL 13 and 14 |

## Common mistakes
- Filtered search on 0.8 defaults -> short or empty results with no error -> enable iterative scans, partition, or use exact search.
- Assuming a full `LIMIT` means good recall -> wrong neighbours go unnoticed -> measure against exact search.
- Operator and operator class mismatch -> sequential scan -> one index per distance function used.
- Ordering by a similarity expression -> index ignored -> order by the bare operator ascending.
- Creating IVFFlat on an empty or small table -> poor centroids and missing results -> load first, or use HNSW.
- Treating `<#>` as similarity -> inverted sign in thresholds -> multiply by -1.
- One global vector index for many small tenants under RLS -> most candidates discarded -> partition or index the tenant column.
- `SET hnsw.ef_search` on a pooled connection -> leaks to other requests -> `SET LOCAL`.
- Reading `hnsw.*` settings with `current_setting(name)` on a new connection -> `unrecognized configuration parameter` -> `SET LOCAL` without reading, or `current_setting(name, true)`.
- Search as a prepared statement, or with the query vector from a subquery -> generic plan sorts the whole filtered set instead of using the index -> `plan_cache_mode = force_custom_plan` locally, no preparation, vector as a parameter.

## Validation
- **Completeness:** for each filter class, assert `rows returned = min(LIMIT, matching rows)`.
- **Recall:** compare with exact search on a fixed query set before and after each change to index, settings or extension version.
- **Plan:** `EXPLAIN` with the exact driver parameter types, under both custom and generic plans.
- **Coverage:** count `embedding IS NULL`, and zero vectors with `vector_norm` (`vector`) or `l2_norm` (`halfvec`) equal to 0. These rows are missing from cosine results.
- **Isolation:** query as tenant A with an embedding copied from tenant B; expect no B rows and a full page of A rows.

## Sources
- [pgvector README (master, 1.0)](https://raw.githubusercontent.com/pgvector/pgvector/master/README.md)
- [pgvector README v0.8.7, iterative index scans](https://raw.githubusercontent.com/pgvector/pgvector/v0.8.7/README.md)
- [pgvector changelog](https://raw.githubusercontent.com/pgvector/pgvector/master/CHANGELOG.md)
- [PostgreSQL 19: CREATE INDEX](https://www.postgresql.org/docs/current/sql-createindex.html)
- [PostgreSQL 19: PREPARE, generic and custom plans](https://www.postgresql.org/docs/current/sql-prepare.html)
- [PostgreSQL 19: limits](https://www.postgresql.org/docs/current/limits.html)
