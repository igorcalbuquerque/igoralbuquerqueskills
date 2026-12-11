# SQLite

Versions covered: 3.37 through 3.55.0 (released 2026-12-07) · Checked: 2026-12-10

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
- Good fit: data and application on the same host; device and desktop storage; application file formats; local caches; one database file per user or tenant behind an application server; low to medium write concurrency.
- Poor fit: several hosts writing the same database, write-heavy workloads that cannot be serialized through one writer, per-user database permissions, or a file that must live on a network filesystem.
- The question that decides it is usually not data size. It is how many processes must write at the same time, how long each write transaction lasts, and whether they all run on the machine that holds the file.

## Discover first
The library version that matters is the one linked into the application, not the `sqlite3` CLI on the machine. Language runtimes, mobile OSes and drivers bundle their own copy. Run these through the application's driver:
```sql
SELECT sqlite_version(), sqlite_source_id();
SELECT compile_options FROM pragma_compile_options;      -- limits, FTS5, DQS, default FK
SELECT type, name, tbl_name, sql FROM sqlite_schema ORDER BY type, name;
SELECT name, type, strict, wr FROM pragma_table_list WHERE schema = 'main';
PRAGMA table_xinfo('orders');                            -- includes generated/hidden columns
PRAGMA index_list('orders');  PRAGMA index_xinfo('orders_by_customer');  -- collation and sort order per column
PRAGMA foreign_key_list('orders');
PRAGMA journal_mode;  PRAGMA page_size;  PRAGMA user_version;
PRAGMA foreign_keys;  PRAGMA busy_timeout;  PRAGMA synchronous;  -- per connection
```
- All of the above are read-only. With an `=value` or argument, many of the same pragmas write. `journal_mode=WAL` changes the file.
- `foreign_keys`, `busy_timeout`, `synchronous` and `cache_size` belong to the connection. Reading them from the CLI says nothing about what the application sets. Find the connection-open code in the repository.
- `PRAGMA quick_check`, `integrity_check` and `foreign_key_check` are read-only but scan the database. Run them on a copy when it is large.
- An unknown pragma name is silently ignored, so a typo in setup code gives no error. Read the value back.
- Do not open a live database file with `cat`, `cp` or `file` from inside the process that has it open: closing that descriptor drops the process's POSIX locks and can lead to corruption.

## Data modeling and types
Column types are advisory unless the table is `STRICT`. The declared name only selects an affinity, by substring:

| Declared type | Affinity | Consequence |
|---|---|---|
| contains `INT` | INTEGER | `FLOATING POINT` is INTEGER, because of "POINT" |
| contains `CHAR`, `CLOB`, `TEXT` | TEXT | `VARCHAR(50)` does not limit length |
| contains `BLOB`, or no type | BLOB | stored as given |
| contains `REAL`, `FLOA`, `DOUB` | REAL | integers become floats |
| anything else | NUMERIC | `DECIMAL(10,2)` stores floats; `STRING` turns `'007'` into `7` |

Prefer `STRICT` for new tables when every reader is on 3.37 or later. It allows only `INT`, `INTEGER`, `REAL`, `TEXT`, `BLOB`, `ANY`, and rejects values that do not convert losslessly. An older library cannot open a database that contains a STRICT table.

```sql
CREATE TABLE orders (
  id           INTEGER PRIMARY KEY,
  public_id    TEXT    NOT NULL UNIQUE,
  customer_id  INTEGER NOT NULL REFERENCES customers(id),
  status       TEXT    NOT NULL CHECK (status IN ('open','paid','cancelled')),
  total_cents  INTEGER NOT NULL CHECK (total_cents >= 0),
  currency     TEXT    NOT NULL CHECK (length(currency) = 3),
  created_at   INTEGER NOT NULL            -- unix milliseconds, UTC
) STRICT;   -- foreign keys need PRAGMA foreign_keys = ON on every connection
CREATE INDEX orders_by_customer ON orders(customer_id, created_at DESC);
```
- **Money and booleans**: no decimal or boolean type. Booleans are 0 and 1; add a `CHECK`. For money, store integer minor units plus a currency column.
- **Time**: no datetime type. Pick one representation per database and enforce it. Mixed text formats compare as strings: `'2026-01-01T00:00:00Z' > '2026-01-01 23:00:00'` is true because `T` sorts after a space. `CURRENT_TIMESTAMP` gives UTC text with a space and second resolution.
- **Identifiers**: `INTEGER PRIMARY KEY` is the rowid. `INT PRIMARY KEY` is not: it is a separate unique index. Without `AUTOINCREMENT`, the id of a deleted highest row can be reused. Use `AUTOINCREMENT` only when reuse is harmful. `VACUUM` may renumber rowids of tables without an explicit `INTEGER PRIMARY KEY`, so never store a bare `rowid`.
- **NULL**: a non-integer `PRIMARY KEY` accepts NULL in ordinary rowid tables. Declare `NOT NULL` (STRICT and WITHOUT ROWID tables enforce it). `UNIQUE` admits many NULLs.
- **Collation**: `=` uses BINARY and is case-sensitive, while `LIKE` is case-insensitive for ASCII only. `lower()`, `NOCASE` and `LIKE` do not fold `É`/`é` without the ICU build. Store a normalized key computed by the application for non-ASCII matching.
- **WITHOUT ROWID** suits small rows with a composite or non-integer key. It clusters the table on the primary key.

## Querying
Placeholders are `?`, `?NNN`, `:name`, `@name`, `$name`. Bind values. Identifiers cannot be bound: select them from an allowlist. There is no array binding by default. For a variable-size list, pass JSON and keep one prepared statement:
```sql
SELECT o.* FROM orders AS o
WHERE o.id IN (SELECT value FROM json_each(:ids_json));
```

Upsert. `excluded` is the proposed row, and without a conflict target the action applies to any uniqueness violation:
```sql
INSERT INTO stock (sku, qty, updated_at) VALUES (:sku, :qty, :now)
ON CONFLICT (sku) DO UPDATE SET qty = excluded.qty, updated_at = excluded.updated_at
WHERE excluded.updated_at > stock.updated_at
RETURNING sku, qty;      -- returns no row when the WHERE made it a no-op
```
- `INSERT OR REPLACE` deletes the conflicting row and inserts a new one. It changes an auto-assigned id, resets columns that were not supplied, and fires `ON DELETE` foreign key actions. It is not an upsert.
- `INSERT OR IGNORE` also swallows `NOT NULL` and `CHECK` failures. `ON CONFLICT DO NOTHING` covers uniqueness only.
- `INSERT ... SELECT ... ON CONFLICT` is ambiguous to the parser. Add `WHERE true` to the SELECT.

Keyset pagination with row values, backed by an index on exactly those columns:
```sql
SELECT id, created_at FROM orders
WHERE customer_id = :c AND (created_at, id) < (:last_created_at, :last_id)
ORDER BY created_at DESC, id DESC LIMIT :n;
```

Batch writes: one prepared statement executed many times inside one transaction. Autocommit pays a commit, and a sync at `synchronous=FULL`, for each row. Keep batches short enough that other writers stay inside their busy timeout.

Semantics that differ from other engines:
- `SELECT 1 = '1'` is false: literals have no affinity. Comparing with a column applies the column's affinity.
- A double-quoted name that matches no column becomes a string literal, so `WHERE "staus" = 'open'` silently matches nothing. Build with `SQLITE_DQS=0`, or disable it per connection with `sqlite3_db_config`.
- Bare columns outside `GROUP BY` are allowed. They come from an arbitrary row, except with a single `min()` or `max()`, where they come from the row holding that value.
- `UPDATE t SET x = x + 1` on a `UNIQUE` column can fail mid-statement: uniqueness is checked row by row.
- `UPDATE`/`DELETE ... LIMIT` is a syntax error unless compiled in. Use `WHERE rowid IN (SELECT rowid ... LIMIT ?)`.

## Indexing
| Form | Serves | Watch for |
|---|---|---|
| B-tree (default) | equality, range, order, prefix of a composite | leftmost-prefix rule; a range column stops use of later columns |
| Partial `WHERE` | a fixed subset, conditional uniqueness | the query must contain a term that implies the predicate |
| Expression | `json_extract`, normalized values | the query must use the same expression |
| FTS5 | token search | separate virtual table; keep it in sync with triggers or external-content rules |

What silently prevents use:
- An index `WHERE qty > 0` is not used for `WHERE qty = ?`. Repeat the predicate: `WHERE qty = ? AND qty > 0`.
- `LIKE 'abc%'` uses an index only if that index is `NOCASE`, or `PRAGMA case_sensitive_like` is on with a BINARY index. `GLOB 'abc*'` works on the default BINARY index.
- Missing indexes on child foreign key columns. They are not created automatically, and each parent delete then scans the child.
- `AUTOMATIC INDEX` in a plan means SQLite built a temporary index for that query. Treat it as a hint that a permanent one is missing.
- `CREATE INDEX` is a write transaction. There is no concurrent or online build: every other writer waits for its duration, and in rollback mode readers are shut out during commit.

## Consistency and transactions
- Transactions are serializable because writes are serialized. There is one writer per database file in every journal mode.
- The default journal mode is `DELETE` (rollback). There, a writer needs all readers out before it commits. `WAL` lets readers and one writer proceed together. It persists in the file.
- WAL readers see the snapshot taken at their first read, until the transaction ends. An unfinished `SELECT` (cursor not exhausted or reset) keeps that snapshot open.
- `BEGIN` is `DEFERRED`: no lock until the first statement. A transaction that reads first and then writes must upgrade.

The read-then-write trap in WAL: if another connection committed after the first read, the write fails with `SQLITE_BUSY_SNAPSHOT` at once. The busy timeout does not help, because waiting cannot make the snapshot current.

```sql
PRAGMA busy_timeout = 5000;     -- per connection
BEGIN IMMEDIATE;                -- wait for the write lock here, before reading
SELECT qty FROM stock WHERE sku = :sku;
UPDATE stock SET qty = qty - :n WHERE sku = :sku AND qty >= :n;   -- check affected rows = 1
COMMIT;
```

Use `BEGIN IMMEDIATE` for every transaction that may write. In WAL mode `IMMEDIATE` and `EXCLUSIVE` are the same. Drivers often issue a plain `BEGIN`, so check how the driver or ORM opens transactions.

| Code | Meaning | Response |
|---|---|---|
| `SQLITE_BUSY` (5) at `BEGIN IMMEDIATE` | another writer held the lock past the timeout | retry with backoff; shorten writers |
| `SQLITE_BUSY` at `COMMIT` | rollback mode, a reader is active | the transaction is still open: retry `COMMIT` |
| `SQLITE_BUSY_SNAPSHOT` (517) | stale read snapshot | `ROLLBACK`, then rerun the whole transaction |
| `SQLITE_LOCKED` (6) | conflict inside the same connection or shared cache | fix the code; finish open statements |

- After `SQLITE_FULL`, `IOERR`, `NOMEM` or `INTERRUPT` the transaction may or may not be rolled back. Issue an explicit `ROLLBACK` and ignore the error if none is active.
- A transaction across `ATTACH`ed databases is atomic per file but not across files in WAL mode.
- Modifying a table while stepping through a `SELECT` on it, on the same connection, is undefined. Collect the keys first.
- Durability: `WAL` with `synchronous=NORMAL` cannot corrupt on power loss but can lose the last commits. Use `FULL` when an acknowledged write must survive power loss. The default is `FULL`, unless the build set `DEFAULT_WAL_SYNCHRONOUS`.

## Performance
```sql
EXPLAIN QUERY PLAN SELECT ...;   -- does not execute the statement
```
- `SEARCH t USING INDEX i (a=? AND b>?)` lists the terms the index serves. A missing term is filtered afterwards. `SCAN t` reads the whole table or index. `USE TEMP B-TREE FOR ORDER BY` means a sort.
- `.eqp on` in the CLI prints the plan and then **executes** the statement.
- The output is for humans and its format changes between releases. In tests, assert on "no `SCAN orders`", not on full text.
- The plan depends on statistics in `sqlite_stat1`. Compare plans on a copy of real data.
- Levers, in the usual order of effect: group writes into transactions; add the right index; turn on WAL; keep read transactions short; cache prepared statements; then `cache_size` and `mmap_size`, only with measurements.
- Statistics: run `PRAGMA optimize` before closing a short-lived connection. For long-lived connections, run `PRAGMA optimize=0x10002` at open and `PRAGMA optimize` periodically. Run it after any `CREATE INDEX`. It can run `ANALYZE`, so it writes.
- WAL size: auto-checkpoint starts at 1000 pages and runs inside the committing thread, which explains occasional slow commits. A reader that never ends stops the WAL from being reset, so the file grows and reads slow down. `PRAGMA wal_checkpoint(NOOP)` (3.51 or later) reports progress without doing work; `wal_checkpoint(TRUNCATE)` resets the file but waits for readers and blocks writers.

## Schema change and operations
DDL is transactional, including `PRAGMA user_version`. Run each migration and its version bump in one `BEGIN IMMEDIATE`.

| Change | Cost |
|---|---|
| `ADD COLUMN` without constraints, `RENAME` | schema text only, independent of row count |
| `ADD COLUMN` with `CHECK` | reads all rows |
| `DROP COLUMN` (3.35+) | rewrites the table; fails if the column is indexed, keyed, or used by a trigger, view, CHECK or FK |
| `ALTER COLUMN c SET NOT NULL` / `DROP NOT NULL`, `ADD CONSTRAINT n CHECK (...)`, `DROP CONSTRAINT n` | 3.53+ only |
| Change type, PK, UNIQUE or FK | table rebuild |

`ADD COLUMN` cannot add `PRIMARY KEY`, `UNIQUE`, a `CURRENT_TIMESTAMP` or parenthesized default, or `NOT NULL` without a non-NULL default. For a table rebuild the order matters:
```sql
PRAGMA foreign_keys = OFF;          -- must be outside the transaction; a no-op inside one
BEGIN IMMEDIATE;
-- save: SELECT type, sql FROM sqlite_schema WHERE tbl_name = 'orders';
CREATE TABLE new_orders ( ... ) STRICT;
INSERT INTO new_orders (id, ...) SELECT id, ... FROM orders;
DROP TABLE orders;
ALTER TABLE new_orders RENAME TO orders;
-- recreate indexes, triggers and affected views
PRAGMA foreign_key_check;           -- returns rows on violation, raises no error: inspect the result
COMMIT;                             -- or ROLLBACK if any row came back
PRAGMA foreign_keys = ON;
```
- With enforcement on, `DROP TABLE` performs an implicit `DELETE`. `ON DELETE CASCADE` then **empties the child tables** without an error. Migration tools that wrap each file in a transaction make `PRAGMA foreign_keys=OFF` ineffective, so check this first.
- Do not rename the old table away first. Since 3.25/3.26 that rewrites references in triggers, views and foreign keys to the temporary name.
- Avoid `PRAGMA writable_schema=ON` edits. A typo makes the database unreadable.
- Backup: use the online backup API, `VACUUM INTO 'file'` (the target must not exist or must be empty), or `.backup` in the CLI. Copying only the `.db` file of a live WAL database loses committed transactions and can corrupt. Never delete `-wal` or `-journal` files by hand. On restore, remove the old database's journal files before putting the new file in place.
- `VACUUM` needs up to twice the database size in free space, and it blocks writers.
- Network filesystems: WAL requires all processes on one host, because the index is shared memory. Rollback mode depends on correct file locks and sync, which NFS and similar often do not provide. Put a service in front of the file instead. Treat container volumes backed by network storage the same way.
- Connections: there is no server to protect, so pool only to reuse prepared statements and caches. A common layout is one writer connection plus several readers. Run the setup pragmas on every new connection. Do not carry an open connection across `fork()`.
- Security: access control is file permissions. For untrusted SQL or database files, lower the `sqlite3_limit()` values, set an authorizer, enable `SQLITE_DBCONFIG_DEFENSIVE`, and turn off `trusted_schema`. One file per tenant gives strong isolation, but migrations must then run and be tracked per file.

## Limits
| Item | Default | Maximum |
|---|---|---|
| Database size | about 17.5 TB at 4096-byte pages | about 281 TB at 65536-byte pages |
| String, BLOB or row size | 1,000,000,000 bytes | 2,147,483,645 bytes |
| Columns per table, index or result | 2000 | 32767 (compile time) |
| Bound parameters | 32766 (999 before 3.32) | compile time; distributions change it |
| Tables in a join | 64 | fixed |

The documentation suggests rollback mode for single transactions beyond a few dozen megabytes, and also says that 3.11 and later handle large WAL transactions as efficiently. The WAL still grows to the size of the transaction.

## Version-dependent features
| Feature | Since/changed in | Note |
|---|---|---|
| `RETURNING`, `DROP COLUMN` | 3.35 | |
| `STRICT` tables | 3.37 | older libraries cannot open the file |
| JSONB functions | 3.45 | |
| `PRAGMA optimize` with automatic analysis limit | 3.46 | set `analysis_limit` yourself before that |
| WAL-reset corruption fix | 3.51.3; backports 3.50.7 and 3.44.6 | affects 3.7.0 to 3.51.2, WAL with two or more connections; rare |
| `ALTER TABLE` for `NOT NULL` and `CHECK` | 3.53 | |
| Float to text uses 17 significant digits | 3.53 | was 15; snapshot tests may change |
| DDL blocked while the same connection is mid-write on that table | 3.55 | finish or reset statements before migrating |

## Common mistakes
- Declaring foreign keys and never enabling them -> orphan rows with no error -> set the pragma per connection, read it back, and run `foreign_key_check` on existing data first.
- Plain `BEGIN` for read-modify-write -> immediate `SQLITE_BUSY_SNAPSHOT` under load -> `BEGIN IMMEDIATE`.
- `INSERT OR REPLACE` as upsert -> lost columns, new ids, cascaded deletes -> `ON CONFLICT DO UPDATE`.
- `DECIMAL` or `STRING` column types -> floats and lost leading zeros -> integers for money, `TEXT` for codes, `STRICT`.
- Rebuilding a parent table with foreign keys on -> children cascade-deleted -> disable them outside the transaction.
- Copying the `.db` file as a backup -> lost commits -> backup API or `VACUUM INTO`.
- Testing on SQLite what will run on another engine -> type, locking and collation differences stay hidden -> test on the target engine.

## Validation
1. Through the application's own connection, assert `sqlite_version()`, `foreign_keys = 1`, `journal_mode`, and a non-zero `busy_timeout`.
2. Concurrency: open two connections to a **file** (not `:memory:`). Read in A, commit a write in B, write in A. The code must roll back and rerun, or use `BEGIN IMMEDIATE`.
3. Migration: on a copy of production data, compare row counts for the rebuilt table and for every child table. Then `PRAGMA foreign_key_check` must return zero rows and `PRAGMA integrity_check` must return `ok`. After a rebuild, diff `sqlite_schema` to confirm that indexes, triggers and views are all back.
4. Types: insert `'abc'` into each numeric column and expect a failure. On non-strict tables, run `SELECT typeof(c), count(*) FROM t GROUP BY 1`.
5. Backup: open the copy, run `integrity_check`, and compare key counts.
6. Already tested on 3.54.1 for this file: the statements about affinity, stale-snapshot failure, foreign key pragmas in transactions, cascade on `DROP TABLE`, `REPLACE` ids, partial and `LIKE` index use, and 3.53 `ALTER TABLE` forms.

## Sources
- [Release history](https://www.sqlite.org/changes.html)
- [Write-Ahead Logging](https://www.sqlite.org/wal.html)
- [Transactions](https://www.sqlite.org/lang_transaction.html)
- [Isolation in SQLite](https://www.sqlite.org/isolation.html)
- [Datatypes](https://www.sqlite.org/datatype3.html)
- [STRICT tables](https://www.sqlite.org/stricttables.html)
- [Foreign key support](https://www.sqlite.org/foreignkeys.html)
- [ALTER TABLE](https://www.sqlite.org/lang_altertable.html)
- [UPSERT](https://www.sqlite.org/lang_upsert.html)
- [Pragmas](https://www.sqlite.org/pragma.html)
- [Query optimizer overview](https://www.sqlite.org/optoverview.html)
- [EXPLAIN QUERY PLAN](https://www.sqlite.org/eqp.html)
- [VACUUM](https://www.sqlite.org/lang_vacuum.html)
- [Result codes](https://www.sqlite.org/rescode.html)
- [Limits](https://www.sqlite.org/limits.html)
- [Quirks](https://www.sqlite.org/quirks.html)
- [How to corrupt a database](https://www.sqlite.org/howtocorrupt.html)
- [SQLite over a network](https://www.sqlite.org/useovernet.html)
- [Defense against the dark arts](https://www.sqlite.org/security.html)
