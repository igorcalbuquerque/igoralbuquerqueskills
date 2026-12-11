# PostgreSQL

Versions covered: 15 to 19 (supported; 19.0 released 2026-11-19, 14 reached end of life 2026-11-12) · Checked: 2026-12-10

"Observed on 19.0" marks behaviour reproduced on a live 19.0 server.

## Contents
- [Fit](#fit) · [Discover first](#discover-first) · [Data modeling and types](#data-modeling-and-types) · [Querying](#querying) · [Indexing](#indexing) · [Consistency and transactions](#consistency-and-transactions) · [Performance](#performance)
- [Schema change and operations](#schema-change-and-operations) · [Limits](#limits) · [Version-dependent features](#version-dependent-features) · [Common mistakes](#common-mistakes) · [Validation](#validation) · [Sources](#sources)

## Fit
Good default for transactional systems that need enforced constraints, ad hoc joins, transactional DDL, and one engine that also covers JSON documents, full-text, geospatial (PostGIS), vectors ([pgvector](pgvector.md)) and time series ([TimescaleDB](timescaledb.md)) at moderate scale.

Look elsewhere when a single primary cannot absorb the write rate (core PostgreSQL has no built-in sharding), when the workload is mostly wide scans over billions of rows, or when the application opens thousands of direct connections and cannot use a pooler.

## Discover first
All read-only and cheap. Check the version before choosing syntax: several features below exist only in 18 or 19.
```sql
SELECT version(), current_setting('server_version_num')::int, pg_is_in_recovery();
SELECT extname, extversion FROM pg_extension;
SELECT current_user, rolsuper, rolbypassrls FROM pg_roles WHERE rolname = current_user;
-- Non-default settings, including per-role and per-database overrides
SELECT name, setting, unit, source FROM pg_settings WHERE source NOT IN ('default','override');
SELECT setdatabase, setrole, setconfig FROM pg_db_role_setting;
SELECT relid::regclass, pg_total_relation_size(relid), n_live_tup, n_dead_tup, last_autovacuum, last_autoanalyze
FROM pg_stat_user_tables ORDER BY 2 DESC LIMIT 20;
-- Constraints (convalidated = false means old rows are unchecked) and invalid indexes
SELECT conname, contype, convalidated, pg_get_constraintdef(oid) FROM pg_constraint WHERE conrelid = 'orders'::regclass;
SELECT indexrelid::regclass, indisvalid, indisready FROM pg_index WHERE NOT indisvalid;
-- Row security state and policies
SELECT relname, relowner::regrole, relrowsecurity, relforcerowsecurity FROM pg_class WHERE relname = 'orders';
SELECT * FROM pg_policies WHERE tablename = 'orders';
```
In `psql`, `\d+ orders` shows columns, indexes (marked `INVALID` where relevant), constraints, triggers and policies together.

## Data modeling and types
| Need | Use | Trap |
|---|---|---|
| Money | `numeric(p,s)` plus a currency column, or integer minor units | `money` takes its precision from `lc_monetary`; `float8` is inexact |
| Instant | `timestamptz` | Stored as UTC; the input zone is converted and discarded. Store the zone name separately if local time matters. `timestamp` silently ignores an offset in the input |
| Surrogate key | `bigint GENERATED ALWAYS AS IDENTITY`, or `uuid DEFAULT uuidv7()` (18+) | `gen_random_uuid()` is v4: random insert position in the B-tree. Sequences are non-transactional, so gaps are normal |
| Text | `text` with a `CHECK` when a limit is a rule | `char(n)` pads with blanks and ignores trailing blanks in comparison |
| Case-insensitive | Unique index on `lower(col)`, or a nondeterministic ICU collation | Nondeterministic collations cost performance and disable B-tree deduplication |
| Documents | `jsonb` | Keep fields used in joins, constraints or frequent filters as columns |
| Derived value | `GENERATED ALWAYS AS (...)` | Since 18 the default is **VIRTUAL**. Write `STORED` explicitly if you must index it: indexes on virtual columns are rejected (observed on 19.0) |

- A `UNIQUE` constraint allows many NULLs unless declared `NULLS NOT DISTINCT` (15+).
- PostgreSQL does not create an index on the referencing side of a foreign key. Without one, deleting or re-keying a parent scans the child.
- `CHECK` expressions are assumed immutable and are evaluated only on insert and update. A check that reads other tables or the clock is not re-enforced.
- Primary and unique keys on a partitioned table must contain every partition key column.
- Non-overlap rules (bookings, price validity) belong in `EXCLUDE USING gist`, or on 18+ in `PRIMARY KEY/UNIQUE (..., period WITHOUT OVERLAPS)` with `PERIOD` foreign keys. Application checks race.
- An OS or ICU upgrade can change sort order and corrupt text indexes logically. Version mismatch warnings mean: `REINDEX` the affected objects first, then `ALTER COLLATION ... REFRESH VERSION` (or `ALTER DATABASE ... REFRESH COLLATION VERSION` for the database default). The builtin provider (17+) does not depend on the OS library.

## Querying
The wire protocol uses `$1, $2`; drivers may expose `%s`, `?` or `:name`. Identifiers cannot be parameters: allow-list them, then quote with `format('%I', ...)` or the driver's identifier helper.
```sql
-- List membership and batches: one array parameter, not N placeholders
SELECT id, status FROM orders WHERE id = ANY($1::bigint[]);
INSERT INTO items (sku, qty) SELECT * FROM unnest($1::text[], $2::int[]);
-- Keyset pagination: row comparison matching an index on (created_at, id)
SELECT id, created_at FROM orders
WHERE tenant_id = $1 AND (created_at, id) < ($2, $3)
ORDER BY created_at DESC, id DESC LIMIT $4;
-- Upsert
INSERT INTO stock (sku, qty) VALUES ($1, $2)
ON CONFLICT (sku) DO UPDATE SET qty = stock.qty + excluded.qty RETURNING qty;
-- Get-or-create: 19+ only
INSERT INTO tags (name) VALUES ($1) ON CONFLICT (name) DO SELECT RETURNING id;
-- Queue claim
UPDATE jobs SET state = 'running', started_at = now()
WHERE id IN (SELECT id FROM jobs WHERE state = 'ready'
             ORDER BY id LIMIT $1 FOR UPDATE SKIP LOCKED)
RETURNING id;
```
- `ON CONFLICT DO NOTHING RETURNING` returns no row for a conflict. Before 19, follow with a `SELECT` in a retry loop, rather than a no-op `DO UPDATE` that writes a new row version, takes a row lock and fires triggers.
- Two proposed rows with the same key in one `DO UPDATE` statement raise an error ("cannot affect row a second time"). Deduplicate the batch first.
- `ON CONFLICT` handles only the arbiter index you name. For a partial unique index, repeat its `WHERE` predicate in the conflict target. Deferrable constraints cannot be arbiters.
- `MERGE` is not a concurrency-safe upsert: a concurrent insert raises `23505`. Use `ON CONFLICT` for contended keys. `MERGE ... RETURNING` requires 17.
- `x NOT IN (subquery)` yields no rows if the subquery returns a NULL. Use `NOT EXISTS`, which also returns outer rows whose `x` is NULL: add `x IS NOT NULL` when a rewrite must keep the result. Version 19 can plan `NOT IN` as an anti-join only when NULLs are provably absent; semantics are unchanged.
- `FOR UPDATE` with `ORDER BY` in READ COMMITTED can return rows out of order, because sorting precedes the lock wait.
- `OLD` and `NEW` in `RETURNING` (18+) replace many read-before-update round trips.

## Indexing
| Type | Serves | Notes |
|---|---|---|
| B-tree | equality, range, sort, `IS NULL`, anchored `LIKE 'x%'` | Outside the C locale, `LIKE` needs an additional `text_pattern_ops` index |
| Hash | `=` only | Stores a 32-bit hash |
| GIN | `jsonb`, arrays, full text, `pg_trgm` substring search | `jsonb_path_ops` is smaller and faster but supports only `@>`, `@?`, `@@`, not key-exists `?` |
| GiST / SP-GiST | ranges, geometry, exclusion constraints, nearest neighbour | |
| BRIN | huge tables whose physical order follows the column | Useless once the correlation is lost |

- Multicolumn B-tree: equality columns first, then the range or sort column. Skip scan (18+) can use `(x, y)` for `WHERE y = ?`, but only pays when `x` has few distinct values. Do not design around it.
- `INCLUDE` enables index-only scans, which still read the heap for pages not marked all-visible. A high `Heap Fetches` count means vacuum is behind. Any included column disables B-tree deduplication.
- What silently prevents use: a function or cast on the column without a matching expression index, a parameter type that casts the column (`bigint` column compared to `numeric`), collation mismatch, a partial-index predicate the planner cannot prove from a generic plan, stale statistics.

### Online builds and failure handling
Plain `CREATE INDEX` takes `SHARE`: reads continue, writes block for the entire build.

`CREATE INDEX CONCURRENTLY` scans the table twice and waits for older transactions that could modify or use the index. It cannot run in a transaction block (disable the migration tool's wrapper) and is rejected on a partitioned parent. If it fails, cancels or times out, it **leaves an INVALID index** that queries ignore but that can still cost writes.
```sql
SET lock_timeout = '5s'; SET statement_timeout = 0;
CREATE INDEX CONCURRENTLY orders_tenant_created_idx ON orders (tenant_id, created_at);
SELECT indisvalid FROM pg_index WHERE indexrelid = 'orders_tenant_created_idx'::regclass;  -- must be true
-- If false:
DROP INDEX CONCURRENTLY orders_tenant_created_idx;   -- then retry
```

`IF NOT EXISTS` treats an INVALID index of the same name as existing, so a retried migration "succeeds" without a usable index. After a failed `REINDEX CONCURRENTLY`, drop a leftover `_ccnew` index and retry; for `_ccold` just drop it, since the rebuild succeeded.

Partitioned table: `CREATE INDEX ... ON ONLY parent`, build `CONCURRENTLY` on each partition, then `ALTER INDEX parent_idx ATTACH PARTITION child_idx`.

## Consistency and transactions
Default isolation is READ COMMITTED; READ UNCOMMITTED behaves the same.

| Level | Snapshot | Still possible | Must handle |
|---|---|---|---|
| READ COMMITTED | per statement | lost update from read-then-write, write skew, rows missed by re-evaluation | `40P01` |
| REPEATABLE READ (snapshot isolation, no phantoms) | first statement after `BEGIN` | write skew | `40001`, `40P01` |
| SERIALIZABLE (SSI) | same, plus dependency tracking | none among serializable transactions | `40001`, `40P01` |

**READ COMMITTED re-evaluation.** `UPDATE`, `DELETE` and `SELECT FOR UPDATE` find candidates with the statement snapshot, wait on a locked row, then re-check `WHERE` against that row's newest version only. Consequences:
- A row that starts to match because of the concurrent commit is not seen. The documented example: hits are 9 and 10; one session increments all; a concurrent `DELETE ... WHERE hits = 10` deletes nothing, although a 10 exists before and after (reproduced on 19.0).
- The locked row is fresh but joined rows and subqueries on other tables may be stale, so one statement can mix two points in time.
- `UPDATE t SET n = n + 1` is safe. `SELECT n` followed by `UPDATE t SET n = $computed` loses updates.

Fixes, cheapest first: a single atomic statement with the condition in `WHERE` and a check of the affected row count; a version column; a unique or exclusion constraint; `SELECT ... FOR UPDATE` (or `FOR NO KEY UPDATE`, which does not block foreign key checks); SERIALIZABLE. Locking existing rows does not protect a rule about rows that do not exist yet.
- **SSI.** It adds no blocking beyond REPEATABLE READ; it aborts. Protection holds only if every transaction touching the invariant runs SERIALIZABLE. Reads are provisional until commit, so do not act externally on data read in a transaction that may abort. Sequential scans take coarse predicate locks and raise false positives, so keep transactions short, indexed, and `READ ONLY` where true. SERIALIZABLE is not available on hot standbys.
- **Retry.** Roll back and rerun the whole transaction, including the reads and branching that chose the values, with bounded attempts and jittered backoff. `40001` and `40P01` can arise on any statement, and `40001` also at `COMMIT`. `23505` and `23P01` are retryable only when the key was derived from an earlier read. `55P03` (lock not available) is retryable for DDL. Keep external side effects outside the retried block or make them idempotent.
- **Deadlocks** are checked after `deadlock_timeout` (1s). Update rows in a consistent key order; a multi-row `UPDATE` has no guaranteed order, so lock first with `SELECT ... ORDER BY id FOR UPDATE`.
- **Replica reads** are stale under asynchronous replication. `synchronous_commit = remote_apply` makes commits wait for replay on synchronous standbys. On 19, take `pg_current_wal_insert_lsn()` on the primary after commit and run `WAIT FOR LSN '...' WITH (TIMEOUT '500ms')` on the standby before taking any lock or snapshot. With `NO_THROW`, the returned status must be checked. Standby queries can be cancelled by recovery conflicts; `hot_standby_feedback = on` reduces this at the price of bloat on the primary.

## Performance
```sql
EXPLAIN (ANALYZE, BUFFERS, SETTINGS) SELECT ...;  -- EXECUTES the statement
BEGIN; EXPLAIN (ANALYZE) UPDATE ...; ROLLBACK;    -- still locks rows and leaves dead tuples
EXPLAIN (GENERIC_PLAN) SELECT ... WHERE id = $1;  -- 16+, plans only
```
How to read it: compare estimated and actual `rows` at the lowest node where they diverge; multiply `rows` and time by `loops`; look for large `Rows Removed by Filter`, `Sort Method: external merge` and `Batches` above 1 (spilling past `work_mem`), and `read` versus `hit` buffers. `BUFFERS` is automatic with `ANALYZE` since 18.
- Find workload cost in `pg_stat_statements` by `total_exec_time`, not mean. It needs `shared_preload_libraries` and a restart. Version 19 adds generic and custom plan counts.
- Prepared statements use custom plans for the first five executions, then may switch to a generic plan. "Fast in psql, slow in the app" with skewed data is often this: compare with `SET plan_cache_mode = force_generic_plan`.
- Correlated columns: `CREATE STATISTICS` then `ANALYZE`. Autovacuum never analyzes partitioned parents, so run `ANALYZE parent` yourself.
- `work_mem` (4MB default) applies per sort or hash node per worker, not per query. Raise it with `SET LOCAL`.
- JIT is off by default in 19, on before. If an older server spends its time in the plan's `JIT` section, turn it off for OLTP.

**Vacuum and the xid horizon.** Dead rows can be removed only when no snapshot might need them. One old transaction in the database blocks cleanup everywhere, however aggressive autovacuum is. Check every holder:
```sql
SELECT pid, state, xact_start, age(backend_xid), age(backend_xmin) FROM pg_stat_activity
WHERE backend_xid IS NOT NULL OR backend_xmin IS NOT NULL ORDER BY greatest(age(backend_xid), age(backend_xmin)) DESC;
SELECT gid, prepared, age(transaction) FROM pg_prepared_xacts;
SELECT slot_name, active, age(xmin), age(catalog_xmin) FROM pg_replication_slots;
SELECT datname, age(datfrozenxid) FROM pg_database ORDER BY 2 DESC;
```
- Autovacuum triggers at 20% dead rows by default, capped at 100 million rows since 18. Lower `autovacuum_vacuum_scale_factor` per large table.
- Forced freeze vacuums start at age 200 million, failsafe at 1.6 billion. With fewer than 3 million xids left the server refuses new ones. Recover by removing the horizon holder and running plain `VACUUM` as superuser. Do not use single-user mode or `VACUUM FULL`.

## Schema change and operations
Even an instantaneous `ACCESS EXCLUSIVE` request queues behind running queries, and everything after it queues behind the request. Always set `lock_timeout` and retry.

| Change | Lock | Cost and safer path |
|---|---|---|
| `ADD COLUMN`, no default or non-volatile default | ACCESS EXCLUSIVE | Metadata only |
| `ADD COLUMN` with volatile default, `STORED`, identity, constrained domain | ACCESS EXCLUSIVE | Full rewrite. Add nullable, set default, backfill in batches |
| `ALTER COLUMN TYPE` | ACCESS EXCLUSIVE | Usually a rewrite plus reindex. `varchar` to `text` is metadata only. Otherwise new column, dual write, swap |
| `SET NOT NULL` | ACCESS EXCLUSIVE | Full scan. 18+: `ADD CONSTRAINT c NOT NULL col NOT VALID`, then `VALIDATE`. Earlier: validated `CHECK (col IS NOT NULL)` first, which skips the scan |
| `ADD CHECK` | ACCESS EXCLUSIVE | Scan. `NOT VALID`, then `VALIDATE` in a separate transaction |
| `ADD FOREIGN KEY` | SHARE ROW EXCLUSIVE on **both** tables | Blocks writes to both during the scan. `NOT VALID`, then `VALIDATE` |
| `VALIDATE CONSTRAINT` | SHARE UPDATE EXCLUSIVE (plus ROW SHARE on the referenced table) | Reads and writes continue |
| `ADD PRIMARY KEY` / `UNIQUE` | ACCESS EXCLUSIVE | Build the unique index concurrently, then `ADD CONSTRAINT ... USING INDEX` |
| `CREATE TRIGGER` | SHARE ROW EXCLUSIVE | Blocks writes briefly |
| `ATTACH PARTITION` | SHARE UPDATE EXCLUSIVE on parent, ACCESS EXCLUSIVE on child and default partition | Add a matching validated `CHECK` first to skip the scan |
| `DROP COLUMN` | ACCESS EXCLUSIVE | Metadata only; dropped columns still count toward the column limit |
| `VACUUM FULL`, `CLUSTER`, `REPACK` | ACCESS EXCLUSIVE | Full rewrite. 19+: `REPACK (CONCURRENTLY)` |

- `REPACK (CONCURRENTLY)` needs a primary key or index-based replica identity, a free slot under `max_repack_replication_slots`, and disk for a full copy of table plus indexes. It rejects partitioned and unlogged tables, transaction blocks, and tables with an invalid index. It holds back the xid horizon and takes ACCESS EXCLUSIVE for the final swap.
- Rewriting `ALTER TABLE`, `TRUNCATE` and `REPACK (CONCURRENTLY)` are not MVCC-safe: an older snapshot that had not yet touched the table sees it empty.
- **Backup.** `pg_dump` is consistent but the docs advise against it as the regular production backup; use physical base backups plus WAL archiving for point-in-time recovery, and test restores. `pg_dump` sets `row_security = off`, so it fails rather than silently omitting rows when the role is subject to RLS. `pg_upgrade` carries most optimizer statistics from 18, but not extended statistics: run `vacuumdb --all --analyze-in-stages --missing-stats-only`, then `--analyze-only`.
- **Transaction-mode poolers (PgBouncer).** The server connection changes between transactions. `SET`, `LISTEN`, SQL `PREPARE`, session advisory locks, `WITH HOLD` cursors and temp tables that outlive a transaction do not work. `server_reset_query` is not run in this mode, so a stray `SET` leaks to another client. Use `SET LOCAL` and `pg_advisory_xact_lock`. Protocol-level prepared statements work only with non-zero `max_prepared_statements` (default 200 in current releases, 0 or absent in older ones); otherwise disable the driver's statement cache. Run migrations and `LISTEN` over a direct connection.

**Row-level security.**
- Superusers and `BYPASSRLS` roles always bypass RLS. Table owners bypass it unless `FORCE ROW LEVEL SECURITY` is set. Connect the application as a separate non-owner role and force RLS as well.
- Enabled with no policy means deny all, with no error. Permissive policies combine with `OR`; a guard that must always hold needs `AS RESTRICTIVE`.
- Views check policies as the view owner unless created `WITH (security_invoker = true)` (15+). `SECURITY DEFINER` functions also run as their owner.
- Unique and foreign key checks bypass RLS and reveal whether hidden values exist. Put the tenant in composite unique and foreign keys. `TRUNCATE` is not subject to policies.
- Pooled tenant setting: use transaction-local scope. After commit the custom setting reads as an **empty string, not NULL** on that connection (observed on 19.0), so `''::uuid` raises an error while a text comparison could match. Normalize with `NULLIF`.
```sql
ALTER TABLE orders ENABLE ROW LEVEL SECURITY;
ALTER TABLE orders FORCE ROW LEVEL SECURITY;
CREATE POLICY tenant_isolation ON orders
  USING (tenant_id = (SELECT NULLIF(current_setting('app.tenant_id', true), '')::uuid));
-- Per request; $1 comes from verified authentication
BEGIN; SELECT set_config('app.tenant_id', $1, true); /* queries */ COMMIT;
```

`app.tenant_id` is settable by anyone who can run SQL on the connection, so this does not contain SQL injection.

## Limits
| Item | Limit |
|---|---|
| Table (or single partition) size | 32 TB at 8 kB blocks |
| Columns per table | 1,600, further limited by one 8 kB page; dropped columns count |
| Field size | 1 GB |
| Out-of-line (TOAST) values per table | 2^32 theoretical, practical limit much lower |
| Columns per index / partition keys | 32 |
| Identifier length | 63 bytes; longer names are truncated and may collide |
| Bind parameters per query | 65,535 |

## Version-dependent features
| Feature | Since/changed in | Note |
|---|---|---|
| `MERGE`, `NULLS NOT DISTINCT`, `security_invoker` views, no PUBLIC `CREATE` on schema `public` | 15 | |
| `EXPLAIN (GENERIC_PLAN)`, `pg_stat_io` | 16 | |
| `transaction_timeout`, `MERGE ... RETURNING`, incremental base backup, builtin collation provider, logical slot failover | 17 | Functions in expression indexes must set their own `search_path` |
| `uuidv7()`, virtual generated columns (default), `OLD`/`NEW` in `RETURNING`, skip scan, temporal constraints, async I/O, `NOT NULL ... NOT VALID` | 18 | `initdb` enables checksums; `RESTRICT` violations now report `23001`, not `23503` |
| `REPACK`, `ON CONFLICT DO SELECT`, `WAIT FOR LSN`, parallel autovacuum (off by default), `IGNORE NULLS`, `COPY ... ON_ERROR SET_NULL` | 19 | |
| JIT off, `lz4` TOAST, `log_lock_waits` on, `max_locks_per_transaction` 128 | 19 defaults | Double explicit `max_locks_per_transaction` settings: the allocation formula changed |
| RADIUS removed; `standard_conforming_strings` always on | 19 | MD5 logins also emit a warning |
| Full-text and `pg_trgm` character classification, updated stemmers | 19 | After `pg_upgrade` on non-libc databases, reindex and recompute stored `tsvector` |

## Common mistakes
- Reading a value, computing in code, writing it back under READ COMMITTED -> lost updates -> atomic `UPDATE`, version check or `FOR UPDATE`.
- Retrying only the failed statement after `40001` -> the transaction is already aborted and its decisions are stale -> rerun the whole transaction.
- Running the app as table owner with RLS enabled -> no isolation, no error -> separate role plus `FORCE`.
- `SET app.tenant_id` through a transaction pooler -> tenant context leaks to another client -> `set_config(..., true)` inside an explicit transaction.
- `NOT VALID` then `VALIDATE` in one transaction -> the strong lock is held through the scan -> separate transactions.
- An abandoned replication slot or idle transaction -> WAL growth and bloat everywhere -> set `idle_in_transaction_session_timeout` and `max_slot_wal_keep_size`, alert on slot age.

## Validation
- **Correctness:** compare `count(*)`, aggregates and `EXCEPT ALL` in both directions between old and new queries. Include NULL, empty, duplicate and tie cases.
- **Constraints:** `SELECT conname FROM pg_constraint WHERE NOT convalidated` and the invalid-index query above both return no rows.
- **Concurrency:** use two real sessions with an interleaving that pauses between read and write, and assert the invariant on final state. For SERIALIZABLE, assert that `40001` occurs and that the retry succeeds.
- **RLS:** test as the application role, not the owner. Cover tenant A, tenant B, setting unset, and the same pooled connection reused after commit, for reads and for writes with a foreign tenant id.
- **Migration locks:** run on a production-sized copy, inspect `pg_locks` before commit, and keep a background query loop running to detect blocking.
- **Performance:** compare `EXPLAIN (ANALYZE, BUFFERS)` on representative data with warm cache over several runs, selective and unselective parameters, and the generic plan. Compare buffers before time.

## Sources
- [Versioning policy](https://www.postgresql.org/support/versioning/)
- [Release 19](https://www.postgresql.org/docs/current/release-19.html)
- [Release 18](https://www.postgresql.org/docs/18/release-18.html)
- [Release 17](https://www.postgresql.org/docs/17/release-17.html)
- [Release 15](https://www.postgresql.org/docs/15/release-15.html)
- [Transaction isolation](https://www.postgresql.org/docs/current/transaction-iso.html)
- [Serialization failure handling](https://www.postgresql.org/docs/current/mvcc-serialization-failure-handling.html)
- [ALTER COLLATION](https://www.postgresql.org/docs/current/sql-altercollation.html)
- [WAL settings](https://www.postgresql.org/docs/current/runtime-config-wal.html)
- [MVCC caveats](https://www.postgresql.org/docs/current/mvcc-caveats.html)
- [Explicit locking](https://www.postgresql.org/docs/current/explicit-locking.html)
- [Row security policies](https://www.postgresql.org/docs/current/ddl-rowsecurity.html)
- [CREATE POLICY](https://www.postgresql.org/docs/current/sql-createpolicy.html)
- [ALTER TABLE](https://www.postgresql.org/docs/current/sql-altertable.html)
- [CREATE INDEX](https://www.postgresql.org/docs/current/sql-createindex.html)
- [REPACK](https://www.postgresql.org/docs/current/sql-repack.html)
- [WAIT](https://www.postgresql.org/docs/current/sql-wait.html)
- [INSERT](https://www.postgresql.org/docs/current/sql-insert.html)
- [Routine vacuuming](https://www.postgresql.org/docs/current/routine-vacuuming.html)
- [Hot standby](https://www.postgresql.org/docs/current/hot-standby.html)
- [pg_dump](https://www.postgresql.org/docs/current/app-pgdump.html)
- [pg_upgrade](https://www.postgresql.org/docs/current/pgupgrade.html)
- [Limits](https://www.postgresql.org/docs/current/limits.html)
- [PgBouncer features](https://www.pgbouncer.org/features.html)
- [PgBouncer configuration](https://www.pgbouncer.org/config.html)
