# MySQL

Versions covered: 8.4 LTS, 9.7 LTS (9.7.4), Innovation 26.7 and 26.10, with InnoDB · Checked: 2026-12-10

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
- Good fit: OLTP with short transactions, primary-key-centred access (tables are clustered on the primary key), read scaling through replicas, teams that already operate it.
- Weak fit: transactional migrations (DDL always commits), partial indexes or `RETURNING` (neither exists), heavy analytical joins, or code that assumes another engine's `REPEATABLE READ`.
- MariaDB is a separate engine. Version numbers, JSON storage, optimizer, `RETURNING` support and snapshot behaviour differ. Check `SELECT VERSION()` before you apply this file.

Track choice: 8.4 and 9.7 are LTS. After 9.7 the Innovation line uses calendar versions (26.7, 26.10). An Innovation release is supported only until the next one. Upgrades go LTS to the next LTS: 8.4 to 9.7 is supported, skipping an LTS is not.

## Discover first
Read-only, safe in production:
```sql
SELECT VERSION(), @@version_comment, @@transaction_isolation, @@sql_mode, @@time_zone,
       @@character_set_server, @@collation_server, @@binlog_format, @@foreign_key_checks;
SELECT table_name, engine, row_format, table_collation, table_rows, data_length, index_length
  FROM information_schema.tables WHERE table_schema = DATABASE();   -- table_rows is an estimate
SHOW CREATE TABLE orders;
SELECT index_name, seq_in_index, column_name, expression, sub_part, collation, is_visible, non_unique
  FROM information_schema.statistics WHERE table_schema = DATABASE() AND table_name = 'orders'
  ORDER BY index_name, seq_in_index;
SELECT constraint_name, table_name, referenced_table_name, delete_rule, update_rule
  FROM information_schema.referential_constraints WHERE constraint_schema = DATABASE();
SELECT trx_mysql_thread_id, trx_started, trx_rows_locked, trx_query FROM information_schema.innodb_trx ORDER BY trx_started;
SELECT * FROM sys.schema_table_lock_waits;   -- sessions waiting on metadata locks
SELECT * FROM sys.innodb_lock_waits;         -- sessions waiting on row locks
```
- `SELECT @@var` in your session is not what the application has. Drivers and pools set `sql_mode`, `time_zone`, isolation and character set per session.
- `VERSION()` returns three parts. From 9.7.4 the exact build is `VERSION_WITH_UPDATE()`.
- Any table whose `engine` is not `InnoDB` has no row locks or rollback under these rules.

## Data modeling and types
| Need | Use | Trap |
|---|---|---|
| Money | `DECIMAL(19,4)` plus currency, or integer minor units | `FLOAT`/`DOUBLE` are binary |
| Instant in time | `DATETIME(6)` holding UTC by convention | `TIMESTAMP` ends 2038-01-19 and converts through the session `time_zone` in both directions |
| Surrogate key | `BIGINT UNSIGNED AUTO_INCREMENT`, or a time-ordered UUID in `BINARY(16)` | every secondary index stores the primary key, so a wide or random key costs everywhere |
| Text | `VARCHAR(n)` in `utf8mb4` | `utf8` still means 3-byte `utf8mb3` |
| Boolean | `TINYINT(1)` with a `CHECK` | accepts 2 otherwise |
| Optional subset uniqueness | unique index on an expression that yields NULL outside the subset | no partial indexes |

- Temporal types default to 0 fractional digits and **round**: `'2026-01-01 23:59:59.7'` stored in `DATETIME` becomes `2026-01-02 00:00:00`. Use `(3)` or `(6)`.
- The default collation `utf8mb4_0900_ai_ci` ignores case **and accents**: `'resume' = 'résumé'` and `'ss' = 'ß'` are true, also for `UNIQUE`. For identifiers and tokens, use `utf8mb4_0900_bin` or `utf8mb4_0900_as_cs`.
- `0900` collations are `NO PAD`, so `'a' = 'a '` is false. Older ones such as `utf8mb4_general_ci` are `PAD SPACE`, where it is true. Moving between them changes uniqueness and join results.
- Columns with different collations in a join raise an error or stop index use. Compare `table_collation` and column collations before joining old and new tables.
- `UNIQUE` admits many NULLs. Declare a primary key on every table. Without one InnoDB picks the first `UNIQUE NOT NULL` key or a hidden id, and row-based replication suffers.
- Non-strict `sql_mode` truncates and coerces bad values with a warning. Strict mode is in the default value. Verify it in the application session.

## Querying
Server-side prepared statements use `?` only. Named parameters are a driver feature. `IN (?)` does not expand an array by itself: let the driver expand it, or use `JSON_TABLE(?, '$[*]' COLUMNS (id BIGINT PATH '$'))`.

Upsert with the row alias (`VALUES(col)` is deprecated in this position):
```sql
INSERT INTO stock (sku, qty, updated_at) VALUES (?, ?, UTC_TIMESTAMP(6)) AS new
ON DUPLICATE KEY UPDATE qty = new.qty, updated_at = new.updated_at;
```
- It fires on **any** unique key, not the one you have in mind. With several unique keys it updates one arbitrary match. Avoid it there.
- Affected rows are 1 for an insert, 2 for an update and 0 for no change, unless the driver sets `CLIENT_FOUND_ROWS`.
- It consumes an `AUTO_INCREMENT` value even when it updates. Gaps are normal, and from 26.7 counters are persisted in batches of 50, so a crash can skip more.
- `REPLACE` deletes and reinserts: new id, defaults in the columns you omitted, cascades fired.
- `INSERT IGNORE` also turns other errors, such as bad conversions, into warnings. `ON DUPLICATE KEY UPDATE id = id` is narrower.
- No `RETURNING`. Use `LAST_INSERT_ID()` on the same connection. For an update, use `SET id = LAST_INSERT_ID(id)`.

Keyset pagination. Expand the row comparison so that the optimizer can use a range on the index:
```sql
SELECT id, created_at, total FROM orders
WHERE customer_id = ? AND (created_at < ? OR (created_at = ? AND id < ?))
ORDER BY created_at DESC, id DESC LIMIT ?;
```
Queue claim: `SELECT id FROM jobs WHERE state = 'ready' ORDER BY id LIMIT 10 FOR UPDATE SKIP LOCKED`, then update in the same transaction. `SKIP LOCKED` returns an inconsistent view by design, so use it only for queues.

Implicit conversion: comparing a string column with a number converts each row to `DOUBLE`. `WHERE code = 7` matches `'7'`, `'007'` and `'7x'`, ignores the index, and `WHERE code = 0` matches `'abc'`. Bind the column's own type.

`GROUP_CONCAT` truncates at `group_concat_max_len` (default 1024) with only a warning.

## Indexing
- The table is the primary key B+tree. A secondary index entry holds the primary key and needs a second lookup unless it covers the query (`Using index` in traditional `EXPLAIN`).
- Composite: equality columns first, then one range or the sort. `DESC` key parts are real.
- Prefix indexes (`col(20)`) cannot cover, and a unique prefix index enforces uniqueness of the prefix only.
- Functional indexes need double parentheses: `INDEX ((LOWER(email)))`. The query must use the same expression with the same type. JSON needs a typed cast; `CAST(... AS UNSIGNED ARRAY)` makes a multi-valued index for `MEMBER OF`.
- `FULLTEXT` and `SPATIAL` builds do not permit concurrent DML.
- What prevents use: a leading `%`, a function on the column, implicit type or collation conversion, a skipped leading column, and an invisible index.
- Before dropping an index, run `ALTER TABLE t ALTER INDEX i INVISIBLE`, observe, then drop. Reverting is a metadata change. An invisible unique index still enforces uniqueness.

Secondary index builds are in place and permit DML, but there is no throttle and no pause, and replicas run them after the source finishes:
```sql
SET SESSION lock_wait_timeout = 5;
ALTER TABLE orders ADD INDEX orders_by_customer (customer_id, created_at, id), ALGORITHM=INPLACE, LOCK=NONE;
```

## Consistency and transactions
The default is `REPEATABLE READ`, and it mixes two views of the data:
- A plain `SELECT` reads the snapshot taken at the **first** consistent read of the transaction, not at `START TRANSACTION`.
- `UPDATE`, `DELETE`, `SELECT ... FOR UPDATE` and `FOR SHARE` read the **latest committed** rows.

So read-compute-write loses updates silently: there is no serialization error as in PostgreSQL. A transaction can also update rows that its own `SELECT` does not return. Choose one:
```sql
UPDATE stock SET qty = qty - ? WHERE sku = ? AND qty >= ?;                      -- 1. atomic; check affected rows
SELECT qty FROM stock WHERE sku = ? FOR UPDATE;                                 -- 2. lock at the first read
UPDATE orders SET status = ?, version = version + 1 WHERE id = ? AND version = ?;  -- 3. optimistic
```
With 3, zero affected rows means a conflict. `version + 1` guarantees the count is not zero just because the values were equal.

Gap and next-key locks under `REPEATABLE READ`:
- A unique index with a full equality match locks only that record. Any other locking condition locks the scanned range and its gaps.
- `FOR UPDATE` on a missing row locks the gap. Two sessions can hold the same gap, and then both inserts wait for each other: deadlock. "Select for update, insert if missing" is this bug. Insert first and handle the duplicate key.
- An `UPDATE` without a usable index locks every row it scans until commit.
- `READ COMMITTED` drops gap locks (except for foreign key and duplicate checks) and releases non-matching rows. It suits many OLTP applications, but then each statement sees a new snapshot. It requires row-based binary logging.
- `SERIALIZABLE` turns plain `SELECT` into `FOR SHARE` when autocommit is off. Expect more deadlocks.

| Error | What InnoDB rolled back | Response |
|---|---|---|
| 1213 (40001) deadlock | the whole transaction | rerun the whole transaction, with backoff |
| 1205 lock wait timeout | **only the statement**; the transaction stays open and keeps its locks | `ROLLBACK`, then rerun all of it |
| 1062 duplicate key | the statement | usually a business result, not a retry |
| 3572 `NOWAIT` | the statement | treat as busy |
| 1412 table definition changed | the statement | restart the transaction |

Committing after an ignored 1205 persists a half-done unit of work (default `innodb_rollback_on_timeout=OFF`).

Replicas are asynchronous by default, so a read after a write can be stale. Pin to the source, or capture the GTID and run `SELECT WAIT_FOR_EXECUTED_GTID_SET(?, 1)` on the replica before you read.

## Performance
| Command | Executes the statement? |
|---|---|
| `EXPLAIN FORMAT=TREE`, `FORMAT=JSON`, `FORMAT=TRADITIONAL` | no |
| `EXPLAIN ANALYZE` | **yes**; compare estimated with actual rows and loops |
| `EXPLAIN FOR CONNECTION n` | no; plan of a running statement |
| `ANALYZE TABLE t` | refreshes statistics; a write that can change plans |

- Always name the format. The server default `explain_format` became `TREE` in 9.5. The 9.7 manual still shows `TRADITIONAL` in an example, but 9.7.4 reports `TREE`.
- Traditional output: `type=ALL` is a full scan, `key_len` shows how many key parts are used, `Using filesort` and `Using temporary` mean extra passes. `rows` is an estimate.
- Workload view: `sys.statement_analysis`, or `performance_schema.events_statements_summary_by_digest` ordered by `sum_timer_wait`. Compare `sum_rows_examined` with `sum_rows_sent`.
- `SHOW ENGINE INNODB STATUS` prints the last deadlock only. Set `innodb_print_all_deadlocks=ON` to log all.
- Hints such as `/*+ MAX_EXECUTION_TIME(2000) */` apply only to `SELECT`.
- Skewed columns without an index: `ANALYZE TABLE t UPDATE HISTOGRAM ON status` helps estimates without the write cost of an index.

## Schema change and operations
DDL is atomic per statement and **not transactional**. `CREATE TABLE`, `ALTER TABLE`, `CREATE INDEX`, `TRUNCATE` and `GRANT` commit the open transaction before they run. One migration file with five DDL statements can stop after the third. Put one DDL per migration and make each re-runnable.

| Change | Best algorithm | Concurrent DML |
|---|---|---|
| Add or drop column, rename column, set default, append `ENUM` value | `INSTANT` | yes |
| Add secondary index | `INPLACE` | yes |
| Extend `VARCHAR` within the same length-byte class | `INPLACE` | yes |
| `VARCHAR` crossing from under 256 to 256 **bytes** or more (`VARCHAR(64)` in `utf8mb4` already counts 256) | `COPY` | no |
| Change a column type (`INT` to `BIGINT`) | `COPY` | no |
| `NULL` to `NOT NULL`, change primary key | `INPLACE` with rebuild | yes |
| Add foreign key | `COPY`; `INPLACE` only with `foreign_key_checks=0`, which skips validation of existing rows | only with `INPLACE` |
| Add `CHECK` constraint | `COPY` | no |

- State `ALGORITHM=` and `LOCK=` explicitly: the statement then fails instead of falling back to a table copy. `ALGORITHM=INSTANT` accepts no `LOCK` clause other than `DEFAULT`.
- A table allows 255 instant row versions, then needs a rebuild. Check `TOTAL_ROW_VERSIONS` in `information_schema.innodb_tables`. `INSTANT` add and drop are refused for tables with a `FULLTEXT` index or `ROW_FORMAT=COMPRESSED`.
- `LOCK=NONE` is refused on tables with `ON ... CASCADE` or `ON ... SET NULL` constraints.
- An in-place build can fail at the end with a duplicate key error caused by concurrent writes.

**Metadata locks** turn an instant DDL into an outage. Every transaction, even a plain `SELECT`, holds one until it ends. The `ALTER` waits for it, and every new query on that table queues behind the `ALTER`. The default `lock_wait_timeout` is 31536000 seconds. Set it to a few seconds in the migration session, look for old transactions in `innodb_trx` first, and retry.

For `COPY`-class changes on large tables, use expand and contract: add a new column, dual-write, backfill in keyed batches, switch, drop. Online copy tools are the alternative. Check their trigger, foreign key and replica requirements.

- Foreign keys: from 9.6 checks and cascades run in the SQL layer (`innodb_native_foreign_keys=OFF`), and with row-based logging cascaded child changes are written to the binary log. Change-data-capture consumers start to see them. Cascades do not fire triggers unless `enable_cascade_triggers=ON`.
- Backup: `mysqldump --single-transaction` is consistent for InnoDB only, and concurrent DDL breaks it. Point-in-time recovery also needs the binary logs. Test the restore.
- Connections: session state (`sql_mode`, isolation, user variables, temporary tables, `GET_LOCK`) survives in a pool unless the pool resets it.
- Tenancy: there is no row-level security. Enforce the tenant key in every query and lead composite keys with it, or use one schema per tenant with separate grants.

## Limits
| Item | Limit |
|---|---|
| Columns per InnoDB table | 1017 |
| Secondary indexes per table | 64 |
| Columns per index | 16 |
| Index key length | 3072 bytes with `DYNAMIC` rows and 16 KB pages, which is 768 `utf8mb4` characters |
| Row size | 65,535 bytes for all columns (MySQL), excluding most of `BLOB`/`TEXT`; about 8000 bytes in page |
| Tablespace and table size | 64 TB at 16 KB pages |
| Foreign keys on user-partitioned InnoDB tables | not supported |
| Unique keys on partitioned tables | must include every partitioning column |

## Version-dependent features
| Feature | Since/changed in | Note |
|---|---|---|
| `mysql_native_password` | off by default in 8.4, removed in 9.0 | old drivers fail to connect |
| Foreign keys to non-unique or partial keys | rejected by default from 8.4 | `restrict_fk_on_non_standard_key` |
| `VECTOR` type | 9.0 | check which search functions your edition has |
| JSON duality views | 9.4 | DML in Community from 9.7 |
| `explain_format` default `TREE` | 9.5 | breaks parsers of tabular output |
| `INTERPRET_UTF8_AS_UTF8MB4` SQL mode | 9.5 | off by default |
| SQL-layer foreign keys | 9.6 | see the binary log effect above |
| Hypergraph optimizer in Community | 9.7 | opt in through `optimizer_switch` |
| Batched `AUTO_INCREMENT` persistence | 26.7 | `innodb_autoinc_preallocate`, default 50 |

## Common mistakes
- Trusting `REPEATABLE READ` for read-modify-write -> lost updates without an error -> atomic `UPDATE`, `FOR UPDATE`, or a version column.
- `FOR UPDATE` on a row that may not exist, then `INSERT` -> gap-lock deadlocks -> insert first, handle 1062.
- Retrying only the failed statement after 1213 -> earlier statements of the transaction are lost -> rerun the transaction.
- Continuing after 1205 -> partial commit -> roll back explicitly.
- Running `ALTER` with default timeouts -> the table blocks behind one idle transaction -> short `lock_wait_timeout` and retry.
- Expecting `ROLLBACK` to undo DDL -> half-applied migration -> one DDL per step.
- Passing a number for a string column -> full scan and wrong matches -> bind a string.
- Using the default collation for tokens, slugs or codes -> accent and case collisions -> a binary or `as_cs` collation.

## Validation
1. Confirm `@@sql_mode`, `@@transaction_isolation`, `@@time_zone` and `@@collation_connection` from the application's own session.
2. Concurrency: run two real sessions for each read-modify-write path. Assert the final value, and that the code handles 1213 and 1205 by rerunning the unit of work.
3. DDL: run the statement with explicit `ALGORITHM` and `LOCK` on a copy with the same definition, collation and foreign keys. For operations without a table copy, the result reports `0 rows affected`.
4. Lock safety: hold an open transaction that has read the table, run the migration, and check that it times out quickly instead of blocking readers.
5. Plan: `EXPLAIN ANALYZE` on production-like data, for `SELECT` only or inside a transaction you roll back. Compare estimated and actual rows.
6. After adding a foreign key with checks off, search for orphans with an anti-join.
7. Collation change: look for new duplicates with `GROUP BY col COLLATE <target> HAVING COUNT(*) > 1` first.

Tested on 9.7.4 for this file: defaults, collation and conversion results, rounding, lost update, gap deadlock, 1205 behaviour, implicit commit, and the refused `ALGORITHM`/`LOCK` combinations.

## Sources
- [MySQL releases: Innovation and LTS](https://dev.mysql.com/doc/refman/9.7/en/mysql-releases.html)
- [What is new in 8.4](https://dev.mysql.com/doc/refman/8.4/en/mysql-nutshell.html)
- [What is new in 26.7](https://dev.mysql.com/doc/refman/26.7/en/mysql-nutshell.html)
- [What is new in 26.10](https://dev.mysql.com/doc/refman/26.10/en/mysql-nutshell.html)
- [Release notes 9.0.0](https://dev.mysql.com/doc/relnotes/mysql/9.7/en/news-9-0-0.html)
- [Release notes 9.4.0](https://dev.mysql.com/doc/relnotes/mysql/9.7/en/news-9-4-0.html)
- [Release notes 9.5.0](https://dev.mysql.com/doc/relnotes/mysql/9.7/en/news-9-5-0.html)
- [Release notes 9.7.0](https://dev.mysql.com/doc/relnotes/mysql/9.7/en/news-9-7-0.html)
- [Transaction isolation levels](https://dev.mysql.com/doc/refman/9.7/en/innodb-transaction-isolation-levels.html)
- [Consistent nonlocking reads](https://dev.mysql.com/doc/refman/9.7/en/innodb-consistent-read.html)
- [InnoDB locking](https://dev.mysql.com/doc/refman/9.7/en/innodb-locking.html)
- [Locking reads](https://dev.mysql.com/doc/refman/9.7/en/innodb-locking-reads.html)
- [InnoDB error handling](https://dev.mysql.com/doc/refman/9.7/en/innodb-error-handling.html)
- [Online DDL operations](https://dev.mysql.com/doc/refman/9.7/en/innodb-online-ddl-operations.html)
- [Online DDL performance and concurrency](https://dev.mysql.com/doc/refman/9.7/en/innodb-online-ddl-performance.html)
- [Online DDL limitations](https://dev.mysql.com/doc/refman/9.7/en/innodb-online-ddl-limitations.html)
- [Metadata locking](https://dev.mysql.com/doc/refman/9.7/en/metadata-locking.html)
- [Statements that cause an implicit commit](https://dev.mysql.com/doc/refman/9.7/en/implicit-commit.html)
- [INSERT ... ON DUPLICATE KEY UPDATE](https://dev.mysql.com/doc/refman/9.7/en/insert-on-duplicate.html)
- [CREATE INDEX](https://dev.mysql.com/doc/refman/9.7/en/create-index.html)
- [Foreign key constraints](https://dev.mysql.com/doc/refman/9.7/en/create-table-foreign-keys.html)
- [Unicode character sets](https://dev.mysql.com/doc/refman/9.7/en/charset-unicode-sets.html)
- [DATE, DATETIME and TIMESTAMP](https://dev.mysql.com/doc/refman/9.7/en/datetime.html)
- [Type conversion](https://dev.mysql.com/doc/refman/9.7/en/type-conversion.html)
- [EXPLAIN](https://dev.mysql.com/doc/refman/9.7/en/explain.html)
- [InnoDB limits](https://dev.mysql.com/doc/refman/9.7/en/innodb-limits.html)
- [Column count and row size](https://dev.mysql.com/doc/refman/9.7/en/column-count-limit.html)
- [Partitioning and unique keys](https://dev.mysql.com/doc/refman/9.7/en/partitioning-limitations-partitioning-keys-unique-keys.html)
- [Deadlock handling](https://dev.mysql.com/doc/refman/9.7/en/innodb-deadlocks-handling.html)
- [GTID functions](https://dev.mysql.com/doc/refman/9.7/en/replication-gtids-functions.html)
- [mysqldump](https://dev.mysql.com/doc/refman/9.7/en/mysqldump.html)
