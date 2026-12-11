# Snowflake

Versions covered: continuously released service, documentation state of 2026-12-10 · Checked: 2026-12-10

Behaviour changes can be enabled per account through bundles, so confirm a surprising result in the target account. **[EE]** marks features that need Enterprise Edition or higher. Nothing here was run against a live account.

## Contents
- [Fit](#fit) · [Discover first](#discover-first) · [Data modeling and types](#data-modeling-and-types) · [Querying](#querying) · [Indexing](#indexing) · [Consistency and transactions](#consistency-and-transactions) · [Performance](#performance)
- [Schema change and operations](#schema-change-and-operations) · [Limits](#limits) · [Version-dependent features](#version-dependent-features) · [Common mistakes](#common-mistakes) · [Validation](#validation) · [Sources](#sources)

## Fit
Right for analytical SQL over large shared data, ELT, governed data sharing, and workloads that need isolated compute over the same storage.

Wrong on standard tables for high-rate single-row writes, millisecond lookups, or integrity that depends on enforced keys. Hybrid tables cover small transactional needs next to analytics; they are not a general OLTP replacement (2 TB per database, no streams, no fail-safe).

## Discover first
Metadata commands are read-only. `ACCOUNT_USAGE` views lag behind real time and need a running warehouse to query.

```sql
SELECT CURRENT_VERSION(), CURRENT_REGION(), CURRENT_ROLE(), CURRENT_WAREHOUSE();
SHOW PARAMETERS IN SESSION;             -- TIMEZONE, AUTOCOMMIT, LOCK_TIMEOUT, STATEMENT_TIMEOUT_IN_SECONDS
SHOW TABLES LIKE 'ORDERS' IN SCHEMA mydb.sales;  -- cluster_by, retention_time, kind, hybrid or not
SELECT GET_DDL('TABLE', 'mydb.sales.orders');
SHOW PRIMARY KEYS IN TABLE mydb.sales.orders;    -- SHOW UNIQUE KEYS, SHOW IMPORTED KEYS
SELECT * FROM TABLE(mydb.INFORMATION_SCHEMA.POLICY_REFERENCES(
  REF_ENTITY_NAME => 'mydb.sales.orders', REF_ENTITY_DOMAIN => 'TABLE'));
SHOW WAREHOUSES;                        -- size, generation, auto_suspend, scaling
```

Edition is visible to organization administrators through `SHOW ACCOUNTS`. Otherwise infer it from features such as maximum retention, and ask before designing on an [EE] feature.

## Data modeling and types
| Concern | Guidance and trap |
|---|---|
| Constraints on standard tables | `PRIMARY KEY`, `UNIQUE` and `FOREIGN KEY` are **not enforced**. `NOT NULL` and, now, `CHECK` are. A `CHECK` that evaluates to NULL passes. |
| Adding `CHECK` later | Only `ENABLE NOVALIDATE` is accepted: existing rows are not tested. Find violations with `WHERE NOT (<expr>)`. |
| `RELY` | Lets the optimizer drop joins based on an unenforced key. If the data violates it, results can be wrong. Dynamic tables also use `RELY` keys for change tracking. |
| Money | `NUMBER(p, s)` is exact, 38 digits. Plain `NUMBER` means `NUMBER(38, 0)`, so decimals are lost on storage. Multiplication and division have their own scale rules; cast and round explicitly. `FLOAT` is binary. |
| `TIMESTAMP` | Alias resolved by the session parameter `TIMESTAMP_TYPE_MAPPING`, default `TIMESTAMP_NTZ`. Never write the bare name in DDL. |
| `TIMESTAMP_NTZ` | Wall clock with no zone. Use only with a documented convention such as UTC. |
| `TIMESTAMP_LTZ` | Stores UTC, displays and truncates in the **session** zone, whose default is `America/Los_Angeles`. |
| `TIMESTAMP_TZ` | Stores UTC plus a numeric **offset**, not a zone name. Adding months across daylight saving keeps the old offset. Store the IANA zone in its own column if local rules matter. |
| Identifiers | Unquoted names fold to **uppercase**. Quoted names keep case and must always be quoted: `"id"` and `ID` are different columns. Tools that quote lowercase names create this trap. |
| String compare | Case-sensitive by default. `COLLATE 'en-ci'` changes comparison and has restrictions; a normalized column is simpler. |
| String length | Default `VARCHAR` is 16,777,216 characters; maximum value 128 MB. Length does not change storage or speed, but it documents and limits data. |

```sql
CREATE TABLE mydb.sales.orders (
  order_id   VARCHAR(36)   NOT NULL,
  tenant_id  NUMBER(12, 0) NOT NULL,
  amount     NUMBER(18, 2) NOT NULL CHECK (amount >= 0),
  created_at TIMESTAMP_LTZ NOT NULL,
  version    NUMBER(19, 0) NOT NULL,
  CONSTRAINT orders_pk PRIMARY KEY (order_id) NORELY   -- documentation only
);
```

| Table kind | Keys | Locking | Notable restrictions |
|---|---|---|---|
| Standard | Not enforced | Partition or table | None of these |
| Transient or temporary | Not enforced | As standard | Time travel at most 1 day, no fail-safe |
| Hybrid | PK required; PK, UNIQUE, FK enforced | Row | No streams, dynamic tables, clustering, materialized views, replication, Snowpipe, data sharing, `UNDROP` or fail-safe; result cache unused; one database per transaction for its hybrid tables; not in trial accounts |

## Querying
- **Parameters**: bind with `?` or driver placeholders. Bind an object name with `IDENTIFIER(?)` after checking it against an allowlist. The Python connector's default `%s` style binds on the client; set `snowflake.connector.paramstyle = 'qmark'` for server-side binding.
- **`QUALIFY`** filters window functions without a subquery. It is evaluated after `HAVING` and before `DISTINCT`, `ORDER BY` and `LIMIT`.
- **Upsert** is `MERGE`. When several source rows match one target row, `ERROR_ON_NONDETERMINISTIC_MERGE` (default TRUE) raises an error. Duplicate source rows with **no** match insert every copy. Deduplicate first:

```sql
MERGE INTO mydb.sales.orders t
USING (
  SELECT * FROM mydb.sales.orders_stage
  QUALIFY ROW_NUMBER() OVER (PARTITION BY order_id ORDER BY version DESC) = 1
) s ON t.order_id = s.order_id
WHEN MATCHED AND s.version > t.version THEN UPDATE SET amount = s.amount, version = s.version
WHEN NOT MATCHED THEN INSERT (order_id, tenant_id, amount, created_at, version)
  VALUES (s.order_id, s.tenant_id, s.amount, s.created_at, s.version);
```

- **Pagination**: page through the stored result of one query ID, or use a keyset. Re-running with `OFFSET` recomputes and can shift rows.
- **`UNION`** deduplicates and is costly; use `UNION ALL` when duplicates are impossible or wanted.
- **Loading**: use `COPY INTO` or Snowpipe for files. `COPY INTO` remembers loaded files for 64 days, so do not build permanent idempotency on it. Row-by-row `INSERT` creates tiny partitions and lock pressure.
- **Snowpipe Streaming**: Elastic Channels are the recommended start and deliver at least once, unordered. Named Channels give ordered, exactly-once delivery **only if** the client resumes from the last committed offset token. Idle channels and their tokens are deleted after 30 days.

### Streams, tasks and dynamic tables
| Object | Semantics to respect |
|---|---|
| Stream | Stores an offset, not rows. `SELECT` does not advance it; **a committed DML that reads it consumes everything**, even rows filtered out by the `WHERE` clause. Give each consumer its own stream. |
| Stream in a transaction | All statements see the same change set. Use `BEGIN ... COMMIT` to feed two targets from one stream. |
| Stream staleness | Retention is extended up to 14 days by default (`MAX_DATA_EXTENSION_TIME_IN_DAYS`). After that the stream must be recreated and changes are lost. Alert on `STALE_AFTER`. |
| Standard vs append-only | Standard returns the net change: insert then delete shows nothing, an update shows DELETE plus INSERT. Append-only ignores updates and deletes. |
| Task | Runs do not overlap by default (`OVERLAP_POLICY = NO_OVERLAP`). Created suspended. Make the body idempotent, because a retry repeats it. |
| Dynamic table | `TARGET_LAG` is a staleness target, minimum 60 seconds, not a guarantee. Refreshes read all inputs at one timestamp, but an ad hoc query joining two dynamic tables gets no such alignment. `REFRESH_MODE = AUTO` resolves at creation: since 2026-11-20 to ADAPTIVE when incremental is possible, otherwise to FULL, which can be a silent cost. Check `SHOW DYNAMIC TABLES`. |

Choose a dynamic table for declarative transformations. Choose stream plus task for procedural logic, deletes with side effects, or external calls.

## Indexing
Standard tables have no indexes. Pruning uses min/max metadata of micro-partitions (50 to 500 MB uncompressed), laid out in load order.

| Mechanism | Serves | What silently prevents use |
|---|---|---|
| Natural load order | Filters correlated with load time | Random-order backfills; updates that scatter rows |
| Clustering key | Range and equality on 3 to 4 columns at most, lowest cardinality first | Filter on a later key column only; a function that hides the column; small tables |
| Search optimization [EE] | Selective point lookups, some substring and semi-structured predicates | Non-selective predicates; maintenance cost on high churn |
| Materialized view [EE] | Repeated aggregation over one table | The definition can query a single table only, with no joins or self-joins |
| Hybrid table index | Key lookups and ranges | Missing SELECT on the table itself; indexes cannot be altered, only dropped and created |

- **A predicate with a subquery does not prune**, even if the subquery returns one constant. Compute the value first and bind it, or use a session variable.
- `WHERE DATE(ts) = ...` may prune less well than a half-open range on `ts`. Check partitions scanned instead of assuming.
- Cluster only tables of multiple terabytes that are queried far more than changed. `CLUSTER BY AUTO` (GA 2026-12-04) lets Snowflake choose.
- Newly clustered tables use Optima Clustering, billed per GB ingested, since 2026-09-01. Tables clustered earlier stay on Clustering Classic, billed by compute, where a very high-cardinality key is expensive. Estimates made under the old model do not carry over.

## Consistency and transactions
- `READ COMMITTED` is the only isolation level for tables, applied **per statement**. Two SELECTs in one transaction can disagree. Read once into a temporary table, or use `AT(TIMESTAMP => ...)` with one timestamp for every query of a report.
- Lost updates and write skew are possible. Put the condition in the write (`UPDATE ... WHERE version = ?`) and check the affected row count.
- **DDL commits the open transaction** and cannot be rolled back. This includes `CREATE TABLE AS SELECT`.
- **A failed statement does not abort the transaction** (`TRANSACTION_ABORT_ON_ERROR = FALSE`). A later `COMMIT` saves the statements that worked. Roll back explicitly on any error.
- Threads that share a connection share its transaction. Use one connection per unit of work.
- A stored procedure that opens its own transaction is autonomous: the caller's `ROLLBACK` does not undo its commit.
- `UPDATE`, `DELETE` and `MERGE` on a standard table generally block each other. `INSERT` and `COPY` usually run in parallel.
- `LOCK_TIMEOUT` defaults to 43,200 seconds (**12 hours**); hybrid tables use 3,600. `STATEMENT_TIMEOUT_IN_SECONDS` defaults to 2 days. Set all of them for application roles.
- On deadlock the latest statement is rolled back and **the transaction stays open**. Roll it back, then retry all of it with backoff.
- An abandoned session that blocks others is aborted after 5 idle minutes; one that blocks nobody after 4 hours.
- **Other sessions**: an already open session may not see a commit made by another one a moment earlier. Use one session, open the second session after the commit, or set the account parameter `READ_CONSISTENCY_MODE = 'GLOBAL'`. Hybrid tables have their own switch, `READ_LATEST_WRITES = TRUE`, for staleness under 100 ms.

## Performance
| Tool | Executes? | Use |
|---|---|---|
| `EXPLAIN USING TEXT <stmt>` | No; needs no warehouse, uses some cloud services credits | Join order, `partitionsAssigned` against `partitionsTotal` after compile-time pruning |
| Query Profile in Snowsight | Reads a finished or running query | Partitions scanned, spilling, join explosion, remote I/O |
| `GET_QUERY_OPERATOR_STATS(<query_id>)` | Reads statistics of a past query | The same evidence for scripts |
| `SYSTEM$CLUSTERING_INFORMATION('<t>', '(<col>)')` | Metadata | Depth and overlap before paying for clustering |
| `ACCOUNT_USAGE.QUERY_HISTORY` | Reads history | Cost and regressions by `query_parameterized_hash` |

There is no `EXPLAIN ANALYZE`; run the query and read its profile. Read in this order:
1. Partitions scanned close to total with a selective filter: pruning problem.
2. `bytes_spilled_to_remote_storage` above zero: reduce the data or the batch, then try a larger warehouse.
3. Join output far above its inputs: missing or non-unique join key.
4. Queued time high and execution time low: concurrency problem. Add clusters [EE] or separate warehouses; a larger size is not the fix.
5. `transaction_blocked_time` high: locks. See `ACCOUNT_USAGE.LOCK_WAIT_HISTORY`.

**Caches.** The result cache is on by default, lasts 24 hours (extended on reuse to 31 days) and needs identical text: case and aliases count. It is not used for hybrid tables or changed data. Benchmark with `ALTER SESSION SET USE_CACHED_RESULT = FALSE`, and remember the separate warehouse disk cache, which is lost on suspend.

**Cost.**
- A standard warehouse bills per second with a 60-second minimum **at every resume**. Auto-suspend shorter than the typical gap between queries causes repeated minimum charges.
- Each size up doubles credits per hour. A larger size costs about the same only when runtime halves.
- New standard warehouses default to Generation 2 where the region has it.
- Adaptive Warehouses (GA 2026-06-16, some AWS regions) have no size, cluster or suspend settings, so tuning rules for those do not apply.
- Cloud services are charged only above 10% of daily warehouse credits. Many tiny queries or metadata calls can reach it.
- Clustering, search optimization, materialized views and serverless tasks bill separately from warehouses. Resource monitors cover warehouses; use budgets for serverless features.

## Schema change and operations
| Change | Behaviour |
|---|---|
| Add or drop column | A default given in `ADD COLUMN` can never be dropped. Dropping is metadata only; storage is reclaimed later |
| Widen `VARCHAR`, raise `NUMBER` precision | In place |
| Shorten `VARCHAR`, change scale or type family | Not supported in place: new column, backfill, swap |
| `SET NOT NULL` | Fails if any NULL exists |
| Add UNIQUE or FK on a hybrid table | Online and validates existing rows; `CHECK` only at creation |
| Replace a table | `CREATE OR REPLACE` drops history from the current name and makes existing streams unusable; prefer `ALTER TABLE ... SWAP WITH` for a prepared copy |

- **Rollback**: DDL is not transactional. Take a zero-copy `CLONE` before risky changes. Clones do not copy grants of the source object unless `COPY GRANTS` is given, so test access.
- **Recovery**: time travel is 1 day by default and at most 1 in Standard; up to 90 days for permanent tables is [EE]. Fail-safe adds 7 days, best effort, accessible only to Snowflake support. Neither is a backup. Snowflake Backups exist in all editions; retention lock needs Business Critical.
- **Connections**: sessions are stateful HTTPS. Pool and reuse them, and reset role, warehouse, timezone and query tag on checkout.

**Security and tenancy**
- Row access and masking policies are **[EE]**. In Standard, use secure views or separate schemas, and enforce the tenant in the application.
- A row access policy applies to everyone, the table owner included. A masking policy is applied wherever the column appears, including `WHERE` and `JOIN`, so a masked role joins on masked values and silently gets wrong matches.
- `CURRENT_ROLE()` ignores inherited and secondary roles; `IS_ROLE_IN_SESSION()` considers the hierarchy.
- A pooled service user shares one role across tenants, so a role-based policy cannot separate them. Use one role per tenant, or a trusted session value set on checkout that the end user cannot change.
- Mapping-table lookups slow policies. Use a memoizable function and cluster large tables by the policy column.

## Limits
| Limit | Value |
|---|---|
| Statement text, including binds | 1 MB recommended; longer text is truncated in history |
| `NUMBER` / `VARCHAR` / `BINARY` | 38 digits / 128 MB / 64 MB |
| Identifier length | 255 characters |
| Time travel | 0 to 1 day Standard; 0 to 90 days [EE] |
| Stream retention extension | 14 days default |
| Dynamic table target lag | 60 seconds minimum |
| Hybrid storage | 2 TB per database; 200 databases per account |
| Hybrid throughput | about 16,000 operations per second per database at 80% reads |

## Version-dependent features
| Feature | Since/changed in | Note |
|---|---|---|
| Base-table and derived keys for dynamic table change tracking | 2026-04-16 | Needs `RELY` on base keys |
| Adaptive Warehouses | GA 2026-06-16 | Selected AWS regions |
| Optima Clustering for newly clustered tables | 2026-09-01 | Different billing model |
| `CHECK` on hybrid tables | GA 2026-09-24 | Creation time only |
| `CHECK` enforced by `COPY INTO` and Snowpipe, with error tables | GA 2026-11-19 | Older advice says only NOT NULL is enforced |
| Dynamic table AUTO resolves to ADAPTIVE | 2026-11-20 | Existing tables keep their mode |
| `CLUSTER BY AUTO` | GA 2026-12-04 | Managed key choice |

## Common mistakes
- Relying on a declared primary key -> duplicates -> deduplicate on load and test uniqueness.
- `RELY` on untested keys -> silently wrong joins -> keep `NORELY` until a scheduled test proves the key.
- Bare `TIMESTAMP` or session-zone `LTZ` grouping -> rows in the wrong day -> explicit type and `CONVERT_TIMEZONE`.
- Quoted lowercase identifiers -> "invalid identifier" errors -> unquoted names everywhere.
- Filtering a stream in its consuming DML -> skipped rows are lost -> stage all rows, then filter.
- DDL in the middle of a transaction -> partial commit -> run DDL before `BEGIN`.
- Committing after a caught error -> partial data -> explicit `ROLLBACK`.
- Clustering a small or busy table -> credits without benefit -> measure pruning first.
- Growing a warehouse to fix queueing -> double cost, same queue -> scale out or split workloads.

## Validation
- Keys: `GROUP BY` key `HAVING COUNT(*) > 1` and orphan queries return nothing, on a schedule.
- Load: run the same batch twice and compare count, distinct keys and `SUM(amount)`. Include duplicate keys in one batch.
- Pipeline: kill the consumer before commit and confirm the stream still holds the rows; after commit, confirm it is empty.
- Transactions: force an error in the second statement and confirm nothing from the first remains.
- Pruning: with the result cache off, compare partitions scanned before and after the change.
- Cost: compare credits and elapsed time over a representative period, including serverless services.
- Policies: query as every role, including the owner and a role with no mapping entry.
- Time zones: run day-boundary tests with two values of `TIMEZONE`.

## Sources
- [Constraints overview](https://docs.snowflake.com/en/sql-reference/constraints-overview.md)
- [Join elimination](https://docs.snowflake.com/en/user-guide/join-elimination.md)
- [Transactions](https://docs.snowflake.com/en/sql-reference/transactions.md)
- [Parameters](https://docs.snowflake.com/en/sql-reference/parameters.md)
- [Hybrid tables](https://docs.snowflake.com/en/user-guide/tables-hybrid.md)
- [Hybrid table limitations](https://docs.snowflake.com/en/user-guide/tables-hybrid-limitations.md)
- [Micro-partitions](https://docs.snowflake.com/en/user-guide/tables-clustering-micropartitions.md)
- [Clustering keys](https://docs.snowflake.com/en/user-guide/tables-clustering-keys.md)
- [Automatic clustering](https://docs.snowflake.com/en/user-guide/tables-auto-reclustering.md)
- [Materialized views](https://docs.snowflake.com/en/user-guide/views-materialized.md)
- [Persisted results](https://docs.snowflake.com/en/user-guide/querying-persisted-results.md)
- [Warehouse considerations](https://docs.snowflake.com/en/user-guide/warehouses-considerations.md)
- [Gen2 warehouses](https://docs.snowflake.com/en/user-guide/warehouses-gen2.md)
- [Adaptive Compute](https://docs.snowflake.com/en/user-guide/warehouses-adaptive.md)
- [Memory spillage](https://docs.snowflake.com/en/user-guide/performance-query-warehouse-memory.md)
- [EXPLAIN](https://docs.snowflake.com/en/sql-reference/sql/explain.md)
- [MERGE](https://docs.snowflake.com/en/sql-reference/sql/merge.md)
- [QUALIFY](https://docs.snowflake.com/en/sql-reference/constructs/qualify.md)
- [Date and time types](https://docs.snowflake.com/en/sql-reference/data-types-datetime.md)
- [Numeric types](https://docs.snowflake.com/en/sql-reference/data-types-numeric.md)
- [Python connector binding](https://docs.snowflake.com/en/developer-guide/python-connector/python-connector-example.md)
- [Identifiers](https://docs.snowflake.com/en/sql-reference/identifiers-syntax.md)
- [Streams](https://docs.snowflake.com/en/user-guide/streams-intro.md)
- [CREATE TASK](https://docs.snowflake.com/en/sql-reference/sql/create-task.md)
- [Dynamic table refresh modes](https://docs.snowflake.com/en/user-guide/dynamic-tables/refresh-modes.md)
- [Dynamic table consistency](https://docs.snowflake.com/en/user-guide/dynamic-tables/data-consistency.md)
- [Named Channels](https://docs.snowflake.com/en/user-guide/snowpipe-streaming/snowpipe-streaming-channels.md)
- [Time travel](https://docs.snowflake.com/en/user-guide/data-time-travel.md)
- [Row access policies](https://docs.snowflake.com/en/user-guide/security-row-intro.md)
- [Column-level security](https://docs.snowflake.com/en/user-guide/security-column-intro.md)
- [Editions](https://docs.snowflake.com/en/user-guide/intro-editions.md)
