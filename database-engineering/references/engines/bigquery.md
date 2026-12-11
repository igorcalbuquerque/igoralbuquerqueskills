# BigQuery

Versions covered: continuously released service, documentation state of 2026-12-10 · Checked: 2026-12-10

Dates mark when a behaviour was documented or announced. "Edition" means a feature depends on the capacity edition attached to the project. On-demand billing is a separate model with its own feature set. Nothing here was run against a live project.

## Contents
- [Fit](#fit) · [Discover first](#discover-first) · [Data modeling and types](#data-modeling-and-types) · [Querying](#querying) · [Indexing](#indexing) · [Consistency and transactions](#consistency-and-transactions) · [Performance](#performance)
- [Schema change and operations](#schema-change-and-operations) · [Limits](#limits) · [Version-dependent features](#version-dependent-features) · [Common mistakes](#common-mistakes) · [Validation](#validation) · [Sources](#sources)

## Fit
Right for analytical scans, batch and streaming ingestion, and ad hoc SQL over large datasets with no server to run. Compute is billed per query or per slot-hour, so schema and query shape are cost decisions.

Wrong for request-path point reads, frequent single-row changes, or data whose integrity depends on enforced keys. Serve operational reads from an OLTP store or cache fed from BigQuery.

## Discover first
`INFORMATION_SCHEMA` queries are read-only, but they are normal queries and are billed. `bq show` is a metadata call. `region-us` must match the dataset location.

```bash
bq show --format=prettyjson PROJECT:DATASET.TABLE      # partitioning, clustering, constraints, streamingBuffer, requirePartitionFilter
bq query --use_legacy_sql=false --dry_run 'SELECT ...' # validates and estimates bytes, does not execute
```

```sql
SELECT table_name, ddl FROM mydataset.INFORMATION_SCHEMA.TABLES;
SELECT * FROM mydataset.INFORMATION_SCHEMA.TABLE_CONSTRAINTS;
SELECT table_name, option_name, option_value FROM mydataset.INFORMATION_SCHEMA.TABLE_OPTIONS;
SELECT table_name, partition_id, total_rows, total_logical_bytes
FROM mydataset.INFORMATION_SCHEMA.PARTITIONS WHERE table_name = 'events';
SELECT user_email, query, total_bytes_billed, total_slot_ms, cache_hit
FROM `region-us`.INFORMATION_SCHEMA.JOBS_BY_PROJECT
WHERE creation_time > TIMESTAMP_SUB(CURRENT_TIMESTAMP(), INTERVAL 1 DAY)
  AND job_type = 'QUERY' ORDER BY total_bytes_billed DESC LIMIT 20;
```

Also establish the billing model: a job that ran in a reservation has `reservation_id` set; otherwise it was on-demand.

## Data modeling and types
| Concern | Guidance and trap |
|---|---|
| Money | `NUMERIC` holds 38 digits with 9 decimals. `BIGNUMERIC` holds about 76.8 digits with 38 decimals. `FLOAT64` is binary and inexact. Literals such as `1.1` are `FLOAT64`; write `NUMERIC '1.1'`. |
| Enforced scale | `NUMERIC(15, 2)` constrains stored columns only. A value read from it is plain `NUMERIC`, so intermediate results regain 9 decimals. Round explicitly at the business boundary. |
| Rounding | Column option `rounding_mode` is `ROUND_HALF_AWAY_FROM_ZERO` or `ROUND_HALF_EVEN`. Set it deliberately for financial columns; a dataset can define `default_rounding_mode`. |
| Time | `TIMESTAMP` is an absolute instant shown in UTC. `DATETIME` has no zone. Casting between them uses UTC unless a zone is given, so business-day bucketing needs `DATE(ts, 'America/Sao_Paulo')`. |
| Identifiers | `GENERATE_UUID()` for strings. Identity columns are in Preview since 2026-08-31: unique and loosely ordered, not gapless or monotonic, not enforced on explicit values, and not available to streaming writes. |
| Keys | `PRIMARY KEY` and `FOREIGN KEY` require `NOT ENFORCED`. The optimizer trusts them for join elimination and reordering, so **a false declaration returns wrong results**. Declare only what a test proves continuously. |
| NULL | `REQUIRED` (NOT NULL) is enforced. It can be relaxed, never tightened in place. A NULL array is stored as an empty array, so the two cannot be told apart after a write. |
| Case | Dataset and table names are case-sensitive by default; column names are not. String comparison is case-sensitive unless the column has `COLLATE 'und:ci'`. Some functions and features reject collation, so check before adopting it. |
| Nesting | `ARRAY<STRUCT<...>>` for children always read with the parent avoids a join. Keep separate tables for children queried or updated alone. |

Partition by a time column, by ingestion time, or by an integer range. Cluster by up to four columns in filter order. Only the first 1,024 characters of a string are used for clustering. Both help once a table or partition is larger than about 64 MB.

```sql
CREATE TABLE mydataset.orders (
  order_id STRING NOT NULL, tenant_id STRING NOT NULL,
  amount NUMERIC(18, 2) OPTIONS (rounding_mode = 'ROUND_HALF_EVEN'),
  created_at TIMESTAMP NOT NULL,
  PRIMARY KEY (order_id) NOT ENFORCED
)
PARTITION BY DATE(created_at) CLUSTER BY tenant_id, order_id
OPTIONS (require_partition_filter = TRUE);
```

## Querying
- **Parameters**: `@name` or `?`, not mixed in one query, passed with explicit types through the API or client. Identifiers cannot be parameters: use an allowlist. The docs state a parameter value cannot be NULL, so branch in code or pass a flag.

```python
cfg = bigquery.QueryJobConfig(
    query_parameters=[bigquery.ScalarQueryParameter("tenant", "STRING", tenant_id)],
    maximum_bytes_billed=20 * 1024**3,
)
rows = client.query_and_wait(
    "SELECT order_id, amount FROM mydataset.orders "
    "WHERE created_at >= TIMESTAMP_SUB(CURRENT_TIMESTAMP(), INTERVAL 7 DAY) AND tenant_id = @tenant",
    job_config=cfg)
```

- **`SELECT *`** bills every column. `LIMIT` does not lower cost on a non-clustered table. On a clustered table it can, because scanning may stop early.
- **Upsert** is `MERGE`. It is not protected by a key: a target row matching two source rows fails with `UPDATE/MERGE must match at most one source row`, while two source rows with no match insert two duplicates silently. Deduplicate the source first:

```sql
MERGE mydataset.orders t
USING (SELECT * FROM mydataset.orders_stage WHERE TRUE
       QUALIFY ROW_NUMBER() OVER (PARTITION BY order_id ORDER BY version DESC) = 1) s
ON t.order_id = s.order_id AND t.created_at >= TIMESTAMP '2026-12-01'   -- constant bound prunes the target
WHEN MATCHED THEN UPDATE SET amount = s.amount
WHEN NOT MATCHED THEN INSERT (order_id, tenant_id, amount, created_at)
  VALUES (s.order_id, s.tenant_id, s.amount, s.created_at);
```

  The bound must cover every possible match. A row older than it is treated as not matched and inserted again.
- **Pagination**: read pages of the finished job's result with page tokens. Re-running with `OFFSET` pays for the full scan again.
- **Approximation**: `APPROX_COUNT_DISTINCT` is not exact; `COUNT(DISTINCT x)` is.

### Ingestion
| Path | Semantics | Note |
|---|---|---|
| Load job | Atomic per job | Uses a shared free slot pool by default; counts toward 1,500 table modifications per day |
| Storage Write API (gRPC), default stream | At least once, visible at once | Preferred for streaming |
| gRPC, committed stream with offsets | Exactly once | `ALREADY_EXISTS` means already written, so ignore; `OUT_OF_RANGE` means resume from the last success |
| gRPC, pending stream | Atomic commit over streams | `FinalizeWriteStream` then `BatchCommitWriteStreams` |
| Storage Write API (REST) | Best-effort dedup by `insertId` for about one minute | The former `tabledata.insertAll`, renamed on 2026-07-27 |
| CDC over gRPC (`_CHANGE_TYPE`) | Upsert and delete by declared key | The key is not checked for uniqueness |

- "Storage Write API" in text older than July 2026 means today's gRPC API. The REST name belongs to the legacy method.
- Exactly once holds per stream. A producer that creates a new stream after a crash and resends is not deduplicated; persist stream name and offset, or deduplicate downstream.
- Send many rows per append and reuse connections. Application-created streams allow one active connection each.

## Indexing
There is no B-tree. Pruning comes from partitions and clustered blocks.

| Mechanism | Serves | What silently prevents use |
|---|---|---|
| Partitioning | Range or equality on the partition column against **constant expressions** | Subquery values (`WHERE d = (SELECT MAX(d) ...)`), comparison with another column, arithmetic with another column, unsupported functions, any function on an integer-range column |
| Clustering | Filters on a left prefix of the clustering columns | Function or cast on the column, comparison with another column, skipping the first column |
| Search index | `SEARCH` and token lookups | Standard edition can call `SEARCH` but gets no index acceleration |
| Vector index | `VECTOR_SEARCH` | Standard edition gets no index acceleration |
| Materialized view | Repeated aggregations, with automatic rewrite | Non-incremental definitions get no automatic rewrite. Creating them needs Enterprise, Enterprise Plus or on-demand |

- For a dynamic bound, run a script: `DECLARE d DATE; SET d = (SELECT ...);` then filter on `d`. Confirm in the job's bytes, since a dry run cannot evaluate the variable.
- Supported wrappers on a partition column include `DATE()`, `DATE_TRUNC`, `TIMESTAMP_TRUNC`, `EXTRACT(DATE ...)` and `EXTRACT(YEAR ...)` with constant arguments. Isolating the column remains the safest form.
- Ingestion-time tables: rows in the streaming buffer have NULL `_PARTITIONTIME`, so a strict filter hides fresh data. Add `OR _PARTITIONTIME IS NULL`.
- Reclustering is automatic and needs no maintenance job.

## Consistency and transactions
- Every DML statement is an atomic implicit transaction. Multi-statement transactions use snapshot isolation and can span tables and datasets, inside one script or one session.
- Permanent DDL is not allowed inside a transaction. `CURRENT_TIMESTAMP` is frozen at its start.
- **Locking**: a standalone `UPDATE`, `DELETE` or `MERGE` conflicts only when it touches the same partition as another. Inside `BEGIN TRANSACTION` the lock covers the **whole table** and lasts until commit, rollback, or the end of the script or session.
- **Queueing**: up to 2 mutating statements run per table and 20 wait. Further ones fail. Mutating transactions are limited to 1 per table and fail at once instead of queueing. Do not wrap a single `MERGE` in a transaction: you lose queueing and partition-level concurrency.
- **Insert-only transactions do not conflict**, so two workers can both pass a "not exists" check and insert. The documented way to serialize is to start each with `DELETE FROM t WHERE FALSE`.
- **`INSERT` statements**: the first 1,500 in 24 hours run immediately, then 10 at a time with 100 queued. One `INSERT` per event is the wrong ingestion path.
- **Recently streamed rows**: rows from the REST API cannot be changed by DML for about 30 minutes. Rows from the gRPC API can, but not inside a multi-statement transaction.

| Error | Action |
|---|---|
| `Transaction is aborted due to concurrent update against table` | Retry the whole transaction with backoff; the docs say wait at least 60 seconds first |
| `Could not serialize access to table ... due to concurrent update` | Retry after the conflicting job; reduce overlap by partition |
| `Too many DML statements outstanding against table` | Batch changes into one `MERGE` from a staging table |
| Rate limit, 502, 504 | Exponential backoff |
| `billingTierLimitExceeded`, `Query exceeded limit for bytes billed` | Change the query; a retry gives the same result |

A failed job keeps its error, so a retry of a known failure needs a new job ID. When the outcome is unknown, look up the original job ID first; generate it client-side so this is possible.

## Performance
Evidence, in order of cost:
1. **Dry run**: free, estimates bytes. On clustered tables it is an upper bound. On tables with row access policies it always returns 0, so it is not evidence there.
2. **Job statistics**: `total_bytes_billed`, `total_slot_ms`, cache hit. This is the truth after execution.
3. **Execution graph** from the job's stages. There is no SQL `EXPLAIN`; the plan exists only after the query **has run**. Read `shuffleOutputBytesSpilled` (disk spill), max against average compute time (skew), and `waitRatioMax` (waiting for slots).

Set `useQueryCache = false` when measuring. Cached results last about 24 hours, per user and project, and need identical text. They are skipped for tables with row access policies, a streaming buffer or recent changes, and for non-deterministic functions. Caching across users requires Enterprise or Enterprise Plus.

| Billing model | What you pay for | Control |
|---|---|---|
| On-demand | Bytes read, minimum 10 MB per table and per query | `maximum_bytes_billed` per job, custom daily quotas per project or user |
| Capacity (Standard, Enterprise, Enterprise Plus) | Slot time, one-minute minimum unless fluid scaling is enabled | Reservation maximum slots, timeouts |

`maximum_bytes_billed` checks the estimate **before** running and fails without charge. Because the clustered estimate is an upper bound, a tight value can reject a query that would have been cheap. It does not cap slot spending.

Levers: fewer columns, partition filter, clustering, aggregating or filtering before joins, materializing shared stages, splitting skewed keys. On capacity pricing, pruning still saves slots but reading fewer bytes does not lower the bill directly.

## Schema change and operations
| Change | Behaviour |
|---|---|
| Add a column | Online; must be NULLABLE or REPEATED |
| `REQUIRED` to `NULLABLE` | Online and one-way |
| Widen a type (`INT64` to `NUMERIC`, `NUMERIC` to `BIGNUMERIC`) | `ALTER COLUMN SET DATA TYPE`; the reverse needs a rewrite. Streaming to the table must be stopped first |
| Drop a column | Metadata only. Data is not erased until rewritten; partition, cluster and key columns cannot be dropped |
| Change partitioning | New table and copy (billed) |
| Rename a table | Streaming must be stopped first; search and vector indexes are dropped |

- **Backfill** by partition, one job each, with a recorded checkpoint. DML bills the bytes scanned even for few changed rows.
- **Recovery**: time travel covers 7 days by default, configurable from 2 to 7, with `FOR SYSTEM_TIME AS OF`. Table snapshots keep longer restore points. Both live in the same service, so export if you need an independent copy.
- **Fine-grained DML** (`enable_fine_grained_mutations`, Preview) reduces rewriting for sparse changes but not bytes scanned, and adds background cleanup cost.
- **CDC tables**: mutating DML is blocked while a stream is active or changes are unmerged. Without `max_staleness`, a query can trigger a runtime merge that ignores partition pruning and scans the whole table.
- **Connections**: the API is stateless HTTP, so there is no pool. Bound concurrent jobs in the application.

**Row-level security**
- Editions: requires Enterprise or Enterprise Plus on capacity pricing, or on-demand. Standard edition has no fine-grained security controls.
- Once a table has any policy, users in no grantee list see zero rows, including those who previously had full access. This is the safe opposite of ClickHouse.
- Policies do not prune. A policy `tenant_id = ...` still scans and bills every tenant, so also put the filter in the query.
- DML and table copies on a protected table need a policy whose filter is `TRUE` for the job's identity.
- Bytes processed, error messages and timing can leak information, and an application service account is one identity for all its users. `SECURE_CONTEXT` (request-scoped value readable in views, Preview since 2026-11-02) addresses the second case; until it fits, enforce the tenant parameter in code.

## Limits
| Limit | Value |
|---|---|
| Partitions per table / modified by one job | 10,000 / 4,000 |
| Table modifications per day (load, copy, query append) | 1,500 per table; DML and streaming excluded |
| Metadata updates | 5 per 10 s per table; 50 per 10 s for partitioned tables |
| Columns per table / clustering columns | 10,000 / 4 |
| Row size / query result | 100 MB / 10 GB compressed unless written to a table |
| Query text unresolved / resolved; parameters | 1 MB / 12 MB; 10,000 |
| Query runtime | 6 hours |
| On-demand slots | 2,000 per project, 20,000 per organization |
| Default on-demand usage | 200 TiB per project per day, adjustable; no per-user default |
| Transaction | 100 tables, 100,000 partition modifications |
| Row access policies | 400 per table |

Hourly partitions reach the 10,000 ceiling in about 13 months. Use daily partitions plus clustering unless data expires sooner.

## Version-dependent features
| Feature | Since/changed in | Note |
|---|---|---|
| `insertAll` renamed Storage Write API (REST) | 2026-07-27 | Same method, confusing name |
| Identity columns | Preview 2026-08-31 | No streaming writes |
| `SECURE_CONTEXT` | Preview 2026-11-02 | Request-scoped tenant context |
| Fine-grained DML | Preview at check time | Extra cleanup cost |
| Fluid scaling | Available at check time | Per-second billing without the one-minute minimum; opt-in |

## Common mistakes
- Trusting the declared primary key -> duplicates, or wrong results through join elimination -> test uniqueness on a schedule and drop the declaration if it fails.
- Filtering the partition column by a subquery -> full scan and full bill -> compute the value first in a script or pass a parameter.
- `LIMIT 10` to explore cheaply -> bills the whole table -> use table preview, named columns and a partition filter.
- `MERGE` from a source with repeated keys -> silent duplicates or a failed job -> `QUALIFY ROW_NUMBER() = 1`.
- Row-by-row `INSERT` or `UPDATE` -> queue limits and repeated scans -> stream or stage, then merge.
- Wrapping every script in a transaction -> table locks and immediate aborts -> only when two or more writes must commit together.
- Default stream treated as exactly once -> duplicates after retries -> offsets, or deduplicate by event ID.
- Believing a 0-byte dry run under row policies -> surprise bill -> check `total_bytes_billed` on a bounded run.
- Dollar amounts in `FLOAT64` -> totals that do not reconcile -> `NUMERIC` and explicit rounding.

## Validation
- Keys: `SELECT order_id FROM t GROUP BY order_id HAVING COUNT(*) > 1 LIMIT 1` returns nothing, and orphan checks return nothing, before and after each declaration. Bound the partition range.
- Cost: compare dry-run bytes with and without the partition filter, then `total_bytes_billed` of the real job. Put `maximum_bytes_billed` in automated tests.
- Idempotency: run the load twice and compare `COUNT(*)`, `COUNT(DISTINCT key)` and `SUM(amount)`. Repeat with a duplicated source batch.
- Late data: send a row older than the `MERGE` bound and confirm the designed outcome.
- Concurrency: start two overlapping jobs on one partition and on two partitions, and check retry handling.
- Security: query as each principal, including one in no grantee list.
- Migration: compare row count and `BIT_XOR(FARM_FINGERPRINT(TO_JSON_STRING(t)))` per partition between old and new tables. Pairs of identical rows cancel in XOR, so the count is also required.

## Sources
- [Partitioned tables](https://docs.cloud.google.com/bigquery/docs/partitioned-tables)
- [Query partitioned tables](https://docs.cloud.google.com/bigquery/docs/querying-partitioned-tables)
- [Clustered tables](https://docs.cloud.google.com/bigquery/docs/clustered-tables)
- [Query clustered tables](https://docs.cloud.google.com/bigquery/docs/querying-clustered-tables)
- [Estimate and control costs](https://docs.cloud.google.com/bigquery/docs/best-practices-costs)
- [Pricing](https://cloud.google.com/bigquery/pricing)
- [Primary and foreign keys](https://docs.cloud.google.com/bigquery/docs/primary-foreign-keys)
- [DML](https://docs.cloud.google.com/bigquery/docs/data-manipulation-language)
- [Multi-statement transactions](https://docs.cloud.google.com/bigquery/docs/transactions)
- [Troubleshoot queries](https://docs.cloud.google.com/bigquery/docs/troubleshoot-queries)
- [Storage Write API (gRPC)](https://docs.cloud.google.com/bigquery/docs/write-api-grpc)
- [Storage Write API best practices](https://docs.cloud.google.com/bigquery/docs/write-api-best-practices)
- [Storage Write API (REST)](https://docs.cloud.google.com/bigquery/docs/write-api-rest)
- [Change data capture](https://docs.cloud.google.com/bigquery/docs/change-data-capture)
- [Data types](https://docs.cloud.google.com/bigquery/docs/reference/standard-sql/data-types)
- [DDL reference](https://docs.cloud.google.com/bigquery/docs/reference/standard-sql/data-definition-language)
- [Parameterized queries](https://docs.cloud.google.com/bigquery/docs/parameterized-queries)
- [Cached results](https://docs.cloud.google.com/bigquery/docs/cached-results)
- [Query plan](https://docs.cloud.google.com/bigquery/docs/query-plan-explanation)
- [Row-level security](https://docs.cloud.google.com/bigquery/docs/row-level-security-intro)
- [Row-level security with other features](https://docs.cloud.google.com/bigquery/docs/using-row-level-security-with-features)
- [Editions](https://docs.cloud.google.com/bigquery/docs/editions-intro)
- [Time travel](https://docs.cloud.google.com/bigquery/docs/time-travel)
- [Identity columns](https://docs.cloud.google.com/bigquery/docs/identity-columns)
- [Quotas and limits](https://docs.cloud.google.com/bigquery/quotas)
- [Release notes](https://docs.cloud.google.com/bigquery/docs/release-notes)
