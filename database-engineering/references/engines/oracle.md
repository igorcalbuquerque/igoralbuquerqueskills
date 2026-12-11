# Oracle Database

Versions covered: 26ai (23.26.x) and 19c, the two long-term releases; 21c only where noted · Checked: 2026-12-10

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
- Good fit: large OLTP and mixed workloads with readers that never block writers, row locks that never escalate, and heavy existing PL/SQL.
- Decide edition and licences before design. Many features that work in a test database are not licensed, or not present, in production.
- **Naming.** 26ai replaced 23ai in October 2025. A 23ai database becomes 26ai by applying that release update, without an upgrade, and `V$VERSION` still reports `23.26.x`. The `/23/` documentation URL now redirects to `/26/`. Enterprise Edition 26ai for on-premises Linux x86-64 arrived in January 2026 (23.26.1); check current platform availability before planning an upgrade.

| Release | Type | Premier support ends | Extended support ends |
|---|---|---|---|
| 19c | Long term | December 2029 | December 2032 |
| 21c | Innovation | July 2027 | none |
| 26ai EE | Long term | December 2031 | not announced |

The support chart attaches platform and Java restrictions to the 19c dates.

Edition traps. Confirm each against the licensing guide of your release, since it is a contract document:

| Feature | Standard Edition 2 | Enterprise Edition | Free (26ai) |
|---|---|---|---|
| Online index create/rebuild, `DBMS_REDEFINITION`, online table move | no | yes | yes |
| Flashback Table, bitmap indexes | no | yes | yes |
| Parallel query and DML | no | yes | no |
| Partitioning | no | paid option | yes |
| Diagnostics Pack and Tuning Pack (AWR, ASH, ADDM, SQL Tuning Advisor) | no | paid packs | yes |

A statement tested on Free can therefore fail, or create a licence liability, on the target.

## Discover first
Read-only and safe in production. They need `SELECT_CATALOG_ROLE` or equivalent grants for the `V$` views:
```sql
SELECT banner_full FROM v$version;
SELECT name, value FROM v$parameter WHERE name IN ('compatible','max_string_size','max_columns','undo_retention',
  'ddl_lock_timeout','cursor_sharing','open_cursors','control_management_pack_access');
SELECT parameter, value FROM nls_database_parameters WHERE parameter IN ('NLS_CHARACTERSET','NLS_LENGTH_SEMANTICS');
SELECT column_name, data_type, data_length, char_length, char_used, nullable, data_default FROM user_tab_columns WHERE table_name = :t ORDER BY column_id;
SELECT index_name, index_type, uniqueness, status, visibility, partitioned FROM user_indexes WHERE table_name = :t;
SELECT constraint_name, constraint_type, status, validated, rely FROM user_constraints WHERE table_name = :t;
SELECT table_name, num_rows, last_analyzed, stale_stats FROM user_tab_statistics WHERE table_name = :t;
SELECT sid, blocking_session, event, seconds_in_wait, sql_id FROM v$session WHERE blocking_session IS NOT NULL;
```
- Do not query `DBA_HIST_*` or `V$ACTIVE_SESSION_HISTORY`, or run AWR and ASH reports until the Diagnostics Pack licence is confirmed. `CONTROL_MANAGEMENT_PACK_ACCESS` defaults to `DIAGNOSTIC+TUNING` on Enterprise Edition, so the database does not stop you. `V$SQL` and `V$SESSION` are the unlicensed starting point.
- Dictionary names are upper case unless the object was created with quotes.
- `COMPATIBLE` can be lower than the release and blocks newer features. It can never be lowered, so raise it as its own change. 26ai needs `23.6.0` for all features from release update 23.6 on; in 19c do not change it for a release update.

## Data modeling and types
| Need | Use | Trap |
|---|---|---|
| Money, exact numbers | `NUMBER(p,s)` | extra decimals are **rounded silently**: `1.005` in `NUMBER(10,2)` is stored as `1.01`. `NUMBER` without scale keeps them all |
| Text | `VARCHAR2(n CHAR)` | the default length unit is bytes unless `NLS_LENGTH_SEMANTICS` says otherwise: `VARCHAR2(5)` rejects four `é` in AL32UTF8 (ORA-12899) |
| Instant | `TIMESTAMP WITH TIME ZONE`, or `TIMESTAMP` in UTC by convention | `DATE` is not a date only: it stores hour, minute and second |
| Boolean | `BOOLEAN` (26ai), `NUMBER(1)` or `CHAR(1)` with `CHECK` (19c) | |
| JSON | `JSON` type (21c and later), `CLOB`/`BLOB` with `IS JSON` in 19c | 32 MB maximum per `JSON` value |
| Key | `GENERATED ALWAYS AS IDENTITY` or a sequence | sequences cache 20 values by default and are not gap-free |
| Large text | `CLOB` | `LONG` is deprecated |

- **The empty string is NULL.** `WHERE s = ''` returns nothing, `LENGTH('')` is NULL, an empty value fails a `NOT NULL` column, and `s <> 'x'` skips those rows. Concatenation ignores NULL: `'a' || NULL` is `'a'`. Test with `IS NULL`. When porting an application that separates "empty" from "unknown", add an explicit flag.
- `WHERE d = TRUNC(SYSDATE)` misses rows that have a time. Use `d >= :day AND d < :day + 1`.
- `CHAR` columns and literals compare with blank padding. As soon as one side is `VARCHAR2`, `'a '` and `'a'` differ. Avoid `CHAR(n)` for variable data: bind variables sent as `VARCHAR2` do not match the padded value.
- `SYSDATE` uses the server operating system clock and zone; `CURRENT_TIMESTAMP` uses the session zone. Never rely on `NLS_DATE_FORMAT`: use `DATE '2026-12-10'` or `TO_DATE(:s, 'YYYY-MM-DD')`.

## Querying
Bind variables are named (`:id`). With `CURSOR_SHARING=EXACT`, the default, every distinct literal is a new cursor and a hard parse, so concatenated values hurt the shared pool as well as security. Bind values cannot replace identifiers: check those against an allowlist.

```sql
-- Keyset page. Row limiting works in 19c and 26ai.
SELECT id, created_at, total FROM orders
 WHERE customer_id = :customer_id
   AND (created_at < :last_created_at OR (created_at = :last_created_at AND id < :last_id))
 ORDER BY created_at DESC, id DESC
 FETCH FIRST 50 ROWS ONLY;

MERGE INTO stock t USING (SELECT :sku AS sku, :qty AS qty FROM dual) s ON (t.sku = s.sku)
 WHEN MATCHED THEN UPDATE SET t.qty = s.qty
 WHEN NOT MATCHED THEN INSERT (sku, qty) VALUES (s.sku, s.qty);
```
- `ROWNUM` is assigned before `ORDER BY`. `WHERE ROWNUM <= 10 ORDER BY x` sorts ten arbitrary rows.
- `MERGE` is not a guard against concurrent inserts of the same key: the second session waits, then fails with ORA-00001 instead of updating. Keep the unique constraint, catch the error and retry. Two source rows for one target row raise ORA-30926: deduplicate the source first.
- `IN` lists hold at most 1,000 expressions in 19c and 65,535 in 26ai. For lists of variable size bind a collection: `WHERE id IN (SELECT column_value FROM TABLE(:ids))`.
- `NOT IN` with a NULL in the subquery returns no rows. Use `NOT EXISTS`.
- Comparing a `VARCHAR2` column with a number converts the **column**: `WHERE c = 55` becomes `TO_NUMBER("C") = 55`, does a full scan and fails if a row is not numeric. Bind the column's type. A `DATE` column compared with a `TIMESTAMP` bind is converted in the same way.

## Indexing
- A B-tree index does not contain rows where **all** key columns are NULL, so `WHERE x IS NULL` cannot use an index on `(x)`. Add a constant: `CREATE INDEX ix ON t (x, 0)`.
- For the same reason a single-column unique index accepts many NULLs. A composite one is different: `(1, NULL)` twice raises ORA-00001, but `(NULL, NULL)` can repeat.
- That gap gives conditional uniqueness without partial indexes: `CREATE UNIQUE INDEX one_open ON orders (CASE WHEN status = 'OPEN' THEN customer_id END)`. Queries must repeat the same expression to use it.
- "Partial index" in Oracle means an index on some **partitions** (`INDEXING PARTIAL`), not on rows matching a predicate. Unique indexes cannot be partial.
- Index foreign keys when the parent key is updated or deleted, or rows are merged into the parent. Without that index, each such statement takes a full table lock on the child, and DML on the child waits or deadlocks.
- Bitmap indexes suit low-concurrency analytical tables. Concurrent OLTP writes on the same key values block each other.
- `INVISIBLE` hides an index from the optimizer while DML still maintains it. Use it before a drop. It does not reduce write cost.

## Consistency and transactions
| Level | Reads | Conflict behaviour |
|---|---|---|
| `READ COMMITTED` (default) | snapshot per statement | a blocked `UPDATE` waits, then continues on current data; lost updates in read-modify-write code are possible |
| `SERIALIZABLE` | snapshot per transaction | **ORA-08177** when changing a row that another transaction changed after this one began |
| `READ ONLY` | snapshot per transaction | no DML, never ORA-08177 |

- `SERIALIZABLE` is snapshot isolation. Oracle takes no read locks, so two transactions can each read what the other changes and both commit (write skew). Its development guide warns that application-level integrity checks need explicit locks even at this level. Use a constraint, `SELECT ... FOR UPDATE` on a shared parent row, or a version column.
- On ORA-08177 roll back and retry the whole transaction, with a limit. Repeating only the statement uses the same snapshot and fails again. The first insert into a table with deferred segment creation, or into a new interval partition, also raises it, with no concurrent session at all. The guide also asks for `INITRANS` of at least 3.
- Deadlock, ORA-00060, rolls back **one statement**, not the transaction. The session keeps its other locks. Roll back explicitly, then retry.
- A failed statement does not abort the transaction. `COMMIT` after an unhandled error saves the statements that worked.
- **DDL commits** the open transaction before it runs, even when the DDL then fails (a syntax error does not commit). There is no transactional migration.
- ORA-01555 "snapshot too old": a query needed undo that was overwritten. Typical causes are long reports, and loops that commit between fetches of one cursor. Shorten the query or restart from a key, then review undo size. `UNDO_RETENTION` (900 s by default) is honoured only while the undo tablespace has space. `RETENTION GUARANTEE` protects readers by making DML fail instead.
- Queue consumers use `FOR UPDATE SKIP LOCKED`. In 26ai locked rows do not count toward `FETCH FIRST n`. In 19c `FETCH FIRST` cannot be combined with `FOR UPDATE`. Do not replace it with `ROWNUM <= 1`: that limit applies before the lock test, and a worker gets no row while unlocked rows exist. Open the cursor without a limit and fetch only `n`.
- `COMMIT WRITE NOWAIT` returns before redo is on disk, so a crash can lose a commit already reported as done.

Compare-and-set that works at every level. Zero updated rows means a conflict: read again and decide.
```sql
UPDATE account SET balance = :new_balance, version = version + 1 WHERE id = :id AND version = :expected_version;
```

## Performance
```sql
-- Estimate only; the query does not run. This writes rows to PLAN_TABLE.
EXPLAIN PLAN FOR SELECT id, total FROM orders WHERE customer_id = :customer_id;
SELECT * FROM TABLE(DBMS_XPLAN.DISPLAY(format => 'TYPICAL'));

-- EXECUTES the statement: use a SELECT with realistic values. Compares estimated and actual rows.
SELECT /*+ GATHER_PLAN_STATISTICS */ id, total FROM orders WHERE customer_id = :customer_id;
SELECT * FROM TABLE(DBMS_XPLAN.DISPLAY_CURSOR(format => 'ALLSTATS LAST'));

-- Real plan of a statement production already ran, without running it again.
SELECT * FROM TABLE(DBMS_XPLAN.DISPLAY_CURSOR(:sql_id, :child_number));
SELECT sql_id, child_number, plan_hash_value, executions, buffer_gets, elapsed_time FROM v$sql
 ORDER BY elapsed_time DESC FETCH FIRST 20 ROWS ONLY;
```
- `EXPLAIN PLAN` ignores real bind values and types, so it can show an index scan where a numeric bind on a `VARCHAR2` or `CHAR` column really causes a conversion and full scan. Prefer `DISPLAY_CURSOR`. Run it right after the query, in the same session, with `SERVEROUTPUT` off.
- Read `E-Rows` (times `Starts`) against `A-Rows` first. A large gap points to statistics, skew or correlated columns, before any hint.
- Check the predicate section. `access` uses the index and `filter` discards rows later. `TO_NUMBER(col)` or `INTERNAL_FUNCTION(col)` there is an implicit conversion.
- `DBMS_STATS.GATHER_TABLE_STATS` **commits** the open transaction and can change plans for the table. Do not put it inside a unit of work.
- A high number of child cursors or hard parses usually means literals or bind types that vary per call.
- Fetch size and batch binds are driver settings. Raise them before adding parallelism.
- SQL plan baselines do not need a management pack, but Standard Edition 2 is limited to one baseline per statement.

## Schema change and operations
`DDL_LOCK_TIMEOUT` is 0 by default: a blocking DDL on a table with an open transaction fails at once with ORA-00054. Set `ALTER SESSION SET DDL_LOCK_TIMEOUT = 10` and retry. A long value makes new DML queue behind the waiting DDL.

| Change | Behaviour | Safer path |
|---|---|---|
| Add nullable column | nonblocking for new DML | |
| Add column with `DEFAULT` | stored as metadata, rows are not rewritten | not for LOB or encrypted columns, sequence defaults, index-organized or temporary tables: there every row is updated |
| `CREATE INDEX` | blocks DML | `ONLINE` (Enterprise); it still waits for open transactions, and parallel DML fails meanwhile |
| Add `CHECK` or foreign key | validates every row | `ENABLE NOVALIDATE`, clean the data, then `ENABLE VALIDATE` as its own step, which does not block reads or writes |
| Widen `VARCHAR2` or `NUMBER` | allowed with data | |
| Reduce `NUMBER` precision | ORA-01440 unless the column is empty; `VARCHAR2` can shrink if the data fits | new column and backfill |
| Drop column | rewrites rows | `SET UNUSED ... ONLINE`, then `DROP UNUSED COLUMNS` in a quiet window |
| Rebuild or restructure a table | `MOVE` changes rowids and leaves indexes unusable without `UPDATE INDEXES` | `MOVE ONLINE` or `DBMS_REDEFINITION` (Enterprise) |

- `INTEGER` is `NUMBER(38)`. Changing it to `NUMBER(12)` is a reduction and fails on a table with rows.
- `TRUNCATE` is DDL: it commits and cannot be rolled back.
- A partitioned table without a matching partition rejects the row with ORA-14400. Use interval partitioning, or alert on the last boundary.
- Backfill in key ranges, with one commit per batch and a fresh cursor per batch, to avoid ORA-01555.
- After any DDL look for `UNUSABLE` indexes and `INVALID` objects: `SELECT object_name, object_type FROM user_objects WHERE status = 'INVALID'`.
- Flashback Query (`SELECT ... AS OF TIMESTAMP`) helps to inspect a mistake while undo lasts. It is not a backup. Test a restore with RMAN.

## Limits
Vendor-documented hard limits:

| Item | Limit |
|---|---|
| `VARCHAR2`, `NVARCHAR2` | 4,000 bytes; 32,767 with `MAX_STRING_SIZE=EXTENDED` |
| `CHAR`; `RAW` | 2,000 bytes; `RAW` 32,767 with `EXTENDED` |
| SQL character literal | 4,000 characters |
| Columns per table | 1,000; 4,096 in 26ai with `MAX_COLUMNS=EXTENDED` and current clients |
| Columns per index | 32 B-tree, 30 bitmap |
| Index key size | about 75% of the block size |
| Partitions per table or index | 1,048,575 |
| 26ai Free | 2 CPUs, 2 GB of RAM, 12 GB of user data |

## Version-dependent features
| Feature | Since/changed in | Note |
|---|---|---|
| `BOOLEAN` column, `SELECT` without `FROM`, `IF [NOT] EXISTS` in DDL | 23ai/26ai | on 19c check the exact release update before using any of them |
| `INSERT ... VALUES (...), (...)` | 23ai/26ai | use array binds in 19c |
| Direct joins in `UPDATE` and `DELETE` | 23ai/26ai | 19c needs `MERGE` or a subquery |
| `FETCH FIRST n ... FOR UPDATE SKIP LOCKED` | 26ai documentation | not allowed in 19c |
| `VECTOR` type, JSON duality views, lock-free reservations | 23ai/26ai | reservations suit hot numeric counters |
| Priority transactions (`TXN_PRIORITY`) | 23ai/26ai | can roll back a low-priority blocker; default is `HIGH`, never rolled back for others |
| `IN` list of 65,535 | 26ai documentation | 1,000 in 19c (ORA-01795) |

## Common mistakes
- Treating `''` as a value -> missing rows and failed `NOT NULL` -> `IS NULL`, or an explicit flag.
- Comparing a `DATE` column with a day -> rows with a time are lost -> half-open range.
- Reading, computing in the application and writing at `READ COMMITTED` -> lost update -> version column or `FOR UPDATE`.
- Expecting `SERIALIZABLE` to stop write skew -> broken cross-row rule -> constraint or explicit lock.
- Retrying only the failed statement after ORA-08177 -> endless failure -> retry the transaction.
- DDL in the middle of a data migration -> earlier DML is committed -> separate steps, each restartable.
- Unindexed foreign key with parent deletes -> child table locks and deadlocks -> index the child column.
- Numeric bind against a `VARCHAR2` key -> full scan or ORA-01722 -> bind as string.
- Opening AWR or building with a paid option because it works -> licence liability -> check edition and options first.

## Validation
1. Record `BANNER_FULL`, edition, `COMPATIBLE`, character set and length semantics of the **target**.
2. Insert `''`, a four-byte character at maximum length, and a `DATE` with a time. Assert what is read back.
3. Run two sessions through each read-modify-write path. Assert the final value, and that ORA-08177, ORA-00060 and ORA-00054 are handled.
4. Compare the plan from `DISPLAY_CURSOR` with production-like statistics and binds, for a common and a rare value.
5. Run the migration while another session holds an open transaction on the table. Measure the wait and confirm that a second run is safe.
6. After it, check unusable indexes, invalid objects, and constraints with `VALIDATED = 'NOT VALIDATED'`.

Tested on 26ai Free 23.26.4 for this file: empty strings, rounding, byte lengths, `DATE` time, NULLs in unique indexes, implicit conversion plan, lost update, write skew, the `MERGE` race, ORA-08177, ORA-00054, ORA-00060, `SKIP LOCKED`, commit by DDL and ORA-01440. Nothing was run on 19c or on Standard Edition: those statements come from the documentation.

## Sources
- [Oracle AI Database 26ai documentation](https://docs.oracle.com/en/database/oracle/oracle-database/26/)
- [Announcement of 26ai](https://blogs.oracle.com/database/oracle-announces-oracle-ai-database-26ai)
- [26ai general availability on Linux x86-64](https://blogs.oracle.com/database/ga-of-oracle-ai-database-26ai-for-linux-x86-64-on-premises-platforms)
- [Lifetime support dates (PDF)](https://www.oracle.com/assets/lifetime-support-technology-069183.pdf)
- [Licensing information, 26ai](https://docs.oracle.com/en/database/oracle/oracle-database/26/dblic/Licensing-Information.html)
- [Licensing information, 19c](https://docs.oracle.com/en/database/oracle/oracle-database/19/dblic/Licensing-Information.html)
- [26ai Free restrictions](https://docs.oracle.com/en/database/oracle/oracle-database/26/xeinl/licensing-restrictions.html)
- [New features in 26ai](https://docs.oracle.com/en/database/oracle/oracle-database/26/nfcoa/all-nfg.html)
- [Nulls](https://docs.oracle.com/en/database/oracle/oracle-database/26/sqlrf/Nulls.html)
- [Data types](https://docs.oracle.com/en/database/oracle/oracle-database/26/sqlrf/Data-Types.html)
- [Comparison rules](https://docs.oracle.com/en/database/oracle/oracle-database/26/sqlrf/Data-Type-Comparison-Rules.html)
- [Data concurrency and consistency](https://docs.oracle.com/en/database/oracle/oracle-database/26/cncpt/data-concurrency-and-consistency.html)
- [SQL processing for application developers](https://docs.oracle.com/en/database/oracle/oracle-database/26/adfns/sql-processing-for-application-developers.html)
- [Managing undo](https://docs.oracle.com/en/database/oracle/oracle-database/26/admin/managing-undo.html)
- [ORA-01555](https://docs.oracle.com/en/error-help/db/ora-01555/)
- [ORA-08177](https://docs.oracle.com/en/error-help/db/ora-08177/)
- [SELECT, 26ai](https://docs.oracle.com/en/database/oracle/oracle-database/26/sqlrf/SELECT.html)
- [SELECT, 19c](https://docs.oracle.com/en/database/oracle/oracle-database/19/sqlrf/SELECT.html)
- [Expression lists, 19c](https://docs.oracle.com/en/database/oracle/oracle-database/19/sqlrf/Expression-Lists.html)
- [MERGE](https://docs.oracle.com/en/database/oracle/oracle-database/26/sqlrf/MERGE.html)
- [CREATE INDEX](https://docs.oracle.com/en/database/oracle/oracle-database/26/sqlrf/CREATE-INDEX.html)
- [Indexes and index-organized tables](https://docs.oracle.com/en/database/oracle/oracle-database/26/cncpt/indexes-and-index-organized-tables.html)
- [ALTER TABLE](https://docs.oracle.com/en/database/oracle/oracle-database/26/sqlrf/ALTER-TABLE.html)
- [Constraints](https://docs.oracle.com/en/database/oracle/oracle-database/26/sqlrf/constraint.html)
- [Managing tables](https://docs.oracle.com/en/database/oracle/oracle-database/26/admin/managing-tables.html)
- [DBMS_XPLAN](https://docs.oracle.com/en/database/oracle/oracle-database/26/arpls/DBMS_XPLAN.html)
- [COMPATIBLE](https://docs.oracle.com/en/database/oracle/oracle-database/26/refrn/COMPATIBLE.html)
- [Data type limits](https://docs.oracle.com/en/database/oracle/oracle-database/26/refrn/datatype-limits.html)
- [Logical limits](https://docs.oracle.com/en/database/oracle/oracle-database/26/refrn/logical-database-limits.html)
