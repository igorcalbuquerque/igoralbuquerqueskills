# SQL Server

Versions covered: 2025 (17.x, CU11), 2022 (16.x), 2019 (15.x); Azure SQL noted where defaults differ · Checked: 2026-12-10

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
- Good fit: OLTP and mixed reporting in Microsoft-centred estates, T-SQL heavy systems, columnstore next to rowstore, built-in plan history (Query Store).
- Check first: edition. Online index builds, online `ALTER COLUMN` and several availability features are Enterprise only, so a migration tested on Enterprise Developer can fail on Standard. SQL Server 2025 adds a Standard Developer edition for that test.
- Azure SQL Database shares the engine but not the defaults: RCSI and optimized locking are on there and off on a new SQL Server database.

## Discover first
Read-only, safe in production. The DMVs need `VIEW SERVER STATE` or `VIEW DATABASE STATE`:
```sql
SELECT SERVERPROPERTY('ProductVersion'), SERVERPROPERTY('ProductUpdateLevel'), SERVERPROPERTY('Edition'), SERVERPROPERTY('EngineEdition');
SELECT name, compatibility_level, collation_name, is_read_committed_snapshot_on, snapshot_isolation_state_desc,
       is_accelerated_database_recovery_on, is_query_store_on, recovery_model_desc
       -- , is_optimized_locking_on   (2025 and Azure SQL only)
  FROM sys.databases WHERE name = DB_NAME();
SELECT name, value FROM sys.database_scoped_configurations;
SELECT i.name, i.type_desc, i.is_unique, i.has_filter, i.filter_definition, i.is_disabled, c.name AS col, ic.key_ordinal, ic.is_included_column
  FROM sys.indexes i JOIN sys.index_columns ic ON ic.object_id = i.object_id AND ic.index_id = i.index_id
  JOIN sys.columns c ON c.object_id = ic.object_id AND c.column_id = ic.column_id
 WHERE i.object_id = OBJECT_ID(N'dbo.Orders') ORDER BY i.index_id, ic.key_ordinal;
SELECT name, is_disabled, is_not_trusted FROM sys.foreign_keys WHERE parent_object_id = OBJECT_ID(N'dbo.Orders');
SELECT session_id, blocking_session_id, wait_type, wait_time, command FROM sys.dm_exec_requests WHERE blocking_session_id <> 0;
```
- The compatibility level, not the version, gates most optimizer features. An upgraded or restored database keeps its old level.
- `is_not_trusted = 1` means existing rows were never validated. Such a constraint does not prove old data is clean.
- Session options (`QUOTED_IDENTIFIER`, `ARITHABORT`, isolation) belong to the connection. `sqlcmd` starts with `QUOTED_IDENTIFIER OFF`: creating a filtered index then fails with error 1934. Use `sqlcmd -I`.

## Data modeling and types
| Need | Use | Trap |
|---|---|---|
| Money | `decimal(19,4)` plus currency | division result scale follows precision rules; cast operands explicitly |
| Instant | `datetime2(3..7)` in UTC, or `datetimeoffset` when the offset matters | `datetime` rounds to .000/.003/.007 s: `23:59:59.999` becomes the next day |
| Text | `nvarchar(n)`, or `varchar` with a `_UTF8` collation | `varchar` without a length is 1 in a declaration and 30 in `CAST`, and a variable truncates silently |
| Key | `bigint IDENTITY` or a sequence | a random `uniqueidentifier` as clustered key fragments and widens every nonclustered index |
| JSON | `json` type (2025), `nvarchar(max)` with `ISJSON` before | |
| Row version | `rowversion` | it is a counter, not a time |

- A `UNIQUE` constraint allows **one** NULL. For "unique when present", use a unique filtered index `WHERE email IS NOT NULL`.
- Trailing spaces are ignored in comparisons: `'a' = 'a '` is true. `LEN` ignores them, `DATALENGTH` does not.
- Case and accent rules come from the collation. The common `SQL_Latin1_General_CP1_CI_AS` ignores case and respects accents. Joining columns or temp tables with different collations raises a conflict error; use `COLLATE DATABASE_DEFAULT` for `#temp` columns.
- `5/2` is `2`. A value too long for a column raises an error. Too long for a variable or parameter is cut without one.
- Use half-open ranges (`>= @from AND < @to`). `BETWEEN` with an "end of day" value loses or adds rows depending on type precision.

## Querying
Parameters are named (`@p`). For dynamic SQL use `sp_executesql` with typed parameters, and `QUOTENAME` for allowlisted identifiers. One request takes at most 2,100 parameters. For lists and batches use a table-valued parameter, or `OPENJSON(@ids) WITH (id bigint '$')`.

Upsert without duplicate-key races. The hints hold the key range between the check and the insert:
```sql
SET XACT_ABORT ON;
BEGIN TRAN;
UPDATE dbo.Stock WITH (UPDLOCK, SERIALIZABLE) SET Qty = @qty, UpdatedAt = SYSUTCDATETIME() WHERE Sku = @sku;
IF @@ROWCOUNT = 0
    INSERT dbo.Stock (Sku, Qty, UpdatedAt) VALUES (@sku, @qty, SYSUTCDATETIME());
COMMIT;
```
- `MERGE` is a single statement but is **not** safe against concurrent inserts of the same key by default. Add `WITH (HOLDLOCK)` on the target. Microsoft also advises separate statements under heavy concurrency. `MERGE` ignores `IGNORE_DUP_KEY` and cannot use lock after qualification.
- For insert-mostly keys, inserting first and catching 2627/2601 is also valid.
- `OUTPUT inserted.Id` replaces `RETURNING`. With triggers on the table it needs `OUTPUT ... INTO`. Prefer `SCOPE_IDENTITY()` over `@@IDENTITY`, which triggers can change.

Keyset pagination. There are no row-value comparisons, and the redundant first predicate gives the seek its range:
```sql
SELECT TOP (@n) Id, CreatedAt FROM dbo.Orders
WHERE CustomerId = @c AND CreatedAt <= @lastAt AND (CreatedAt < @lastAt OR Id < @lastId)
ORDER BY CreatedAt DESC, Id DESC;
```
Queue claim in one statement:
```sql
WITH next AS (
  SELECT TOP (10) * FROM dbo.Jobs WITH (UPDLOCK, READPAST, ROWLOCK) WHERE State = 'ready' ORDER BY Id)
UPDATE next SET State = 'running' OUTPUT inserted.Id;
```
Under RCSI, `READPAST` alone skips nothing on reads, because they use row versions. It skips locked rows only with a locking hint such as `UPDLOCK` or `READCOMMITTEDLOCK`, or on the target of the `UPDATE`.

**Implicit conversion** follows type precedence: `nvarchar` outranks `varchar`, and `int` outranks both. `WHERE varchar_col = @nvarchar` converts the column. With a `SQL_` collation the seek becomes a scan. Many drivers send strings as `nvarchar` by default (for JDBC see `sendStringParametersAsUnicode`), so set the parameter type and length explicitly.

## Indexing
- Clustered index: it is the table, and its key is copied into every nonclustered index. Choose it narrow, unique, stable and, for most OLTP, increasing.
- Nonclustered with `INCLUDE (...)` covers a query without widening the key. `Key Lookup` in a plan shows what is missing.
- Filtered indexes: small and selective, but a **parameter** in the filtered column prevents the match. `WHERE State = 'ready'` uses the index; `WHERE State = @s` does not. The `SET` options above must be correct on every writing connection.
- Columnstore suits large scans and aggregates. Optimized locking's lock after qualification is off for tables that have one.
- Vector indexes in 2025 are preview and need the `PREVIEW_FEATURES` database option. The `vector` type itself is released.
- Also prevents a seek: functions on the column, a leading wildcard, optional-parameter patterns (`@p IS NULL OR col = @p`), type or collation conversion.
- Foreign keys do not create indexes on the child columns.
- Missing-index suggestions ignore write cost and overlap with existing indexes. Treat them as hints.

```sql
CREATE INDEX IX_Orders_Customer ON dbo.Orders (CustomerId, CreatedAt DESC, Id) INCLUDE (Status)
WITH (ONLINE = ON (WAIT_AT_LOW_PRIORITY (MAX_DURATION = 1 MINUTES, ABORT_AFTER_WAIT = SELF)), RESUMABLE = ON, MAX_DURATION = 60 MINUTES);
```
`ONLINE` and `RESUMABLE` need Enterprise (or Azure SQL). `WAIT_AT_LOW_PRIORITY` on `CREATE INDEX` needs 2022. Resumable builds cannot be filtered, and a paused one still costs writes and space. Run online builds outside explicit transactions, or the final lock is held until commit.

## Consistency and transactions
| Mode | Reads see | Writer behaviour |
|---|---|---|
| `READ COMMITTED`, RCSI off (SQL Server default) | committed rows under short shared locks; readers and writers block each other | lost update possible in read-then-write |
| `READ COMMITTED`, RCSI on (Azure SQL default) | snapshot per **statement** | lost update still possible |
| `SNAPSHOT` (needs `ALLOW_SNAPSHOT_ISOLATION ON`) | snapshot per **transaction** | write conflict raises 3960 and rolls back; write skew possible |
| `REPEATABLE READ` / `SERIALIZABLE` | shared / range locks held to the end | blocks, and deadlocks on upgrade |

- RCSI stops readers and writers from blocking each other. It does not protect read-compute-write. Use an atomic `UPDATE ... WHERE`, `UPDLOCK` on the read, or a `rowversion` check with `@@ROWCOUNT`.
- Turning RCSI on changes behaviour: code that relied on readers waiting (for example, checks inside triggers) now reads the old version. Review those paths and use `READCOMMITTEDLOCK` where needed. The change needs no other active connection in the database.
- Row versions live in tempdb, or in the database when accelerated database recovery (ADR) is on. One old open transaction keeps them all.
- `NOLOCK` can return uncommitted rows, skip rows or return them twice. It still blocks on schema changes. Prefer RCSI.

**Optimized locking** (2025, off by default; requires ADR, and RCSI for the full effect) holds one transaction-id lock instead of many row locks. With RCSI, an `UPDATE` evaluates its predicate on the last committed version without waiting. An `UPDATE ... WHERE State = 'b'` can therefore skip a row that another open transaction is changing to `'b'`, where it used to wait and then match. Code that depends on statement ordering needs a stricter isolation level or locking hints.

**Lock escalation**: one statement that takes 5,000 locks on one table or index tries to take a table lock. Delete and update in keyed batches below that, with a commit per batch. On partitioned tables, consider `LOCK_ESCALATION = AUTO`. Optimized locking makes escalation rare.

**Errors do not roll back by default.** With `XACT_ABORT OFF`, a constraint violation ends only its statement, and the following statements and the `COMMIT` still run. Put `SET XACT_ABORT ON` at the start of every transactional batch or procedure, plus `TRY/CATCH` with `IF XACT_STATE() <> 0 ROLLBACK; THROW;`.

| Error | State of the transaction | Response |
|---|---|---|
| 1205 deadlock victim | rolled back | rerun the whole transaction |
| 3960 snapshot update conflict | rolled back | rerun with a new snapshot |
| 1222 lock request timeout | **still open** unless `XACT_ABORT` is on | roll back, then retry |
| 2627 / 2601 duplicate key | still open unless `XACT_ABORT` is on | business result |
| client command timeout | may be still open on the connection | roll back or discard the connection |

Readable secondaries of an availability group are asynchronous for reads even with synchronous commit: redo can lag. Read your own writes on the primary.

## Performance
| Evidence | Executes the query? |
|---|---|
| `SET SHOWPLAN_XML ON`, estimated plan | no |
| `SET STATISTICS IO, TIME ON`; `SET STATISTICS XML ON`, actual plan | **yes**; wrap DML in a transaction you roll back |
| Query Store views and reports | no; history per plan. On by default for new databases from 2022 |
| `sys.dm_exec_query_stats`, `sys.dm_db_index_usage_stats` | no; reset at restart |

- Read the actual plan for: estimated against actual rows, `Key Lookup`, `CONVERT_IMPLICIT` in predicates, spills to tempdb, and `Scan` with a residual `WHERE`. Compare logical reads, not only time.
- **Parameter sniffing**: the plan is compiled for the first parameter values and reused. "Fast in SSMS, slow in the app" is often two cached plans because `ARITHABORT` differs. Confirm with Query Store: one query id, several plans or a wide duration range.
- Fixes, from least to most invasive: a better index, `OPTION (RECOMPILE)` for rare expensive queries, `OPTIMIZE FOR`, a forced plan or Query Store hint. Do not clear the plan cache in production.
- Parameter sensitive plan optimization needs compatibility level 160. Level 170 extends it to DML and adds optional-parameter optimization for `@p IS NULL OR col = @p`. Both keep several plans per statement, so group by query hash in Query Store.
- Local variables hide the value from the optimizer and give an average-density estimate.

## Schema change and operations
DDL is transactional: `CREATE TABLE` and `ALTER TABLE` roll back. The cost is a `Sch-M` lock that blocks every query on the table, `NOLOCK` included, until commit. Keep DDL transactions short and set `SET LOCK_TIMEOUT 5000` first.

| Change | Cost |
|---|---|
| Add nullable column without default | metadata |
| Add `NOT NULL` column with a runtime-constant default | metadata on Enterprise; rewrites rows otherwise. `NEWID()` defaults always rewrite |
| `ALTER COLUMN` type change | size of data; `WITH (ONLINE = ON)` is Enterprise only; fails while a constraint or index uses the column |
| Add `CHECK` or foreign key | scans under lock; `WITH NOCHECK` skips the scan and leaves it untrusted |
| Create or rebuild index | blocking unless `ONLINE = ON` |
| Drop column | metadata; space returns only after a rebuild |

- Two-step constraint: add `WITH NOCHECK`, clean the data, then `ALTER TABLE t WITH CHECK CHECK CONSTRAINT c` and confirm `is_not_trusted = 0`. The doubled `CHECK` is intended: re-enabling defaults to `NOCHECK`.
- Batch backfills by key and watch the transaction log, the version store and replica lag.
- Deploy scripts need `GO` between DDL and statements that use the new column in the same file. `GO` is a client separator, not T-SQL, so drivers reject it.
- Backup: full plus log backups under the `FULL` recovery model. Without log backups the log keeps growing. `RESTORE VERIFYONLY` does not prove recovery; restore to another name and run `DBCC CHECKDB` there.
- Pooling: pools reset session state, but a transaction left open by a timeout can stay with the connection. Dispose of it.
- Tenancy: row-level security with filter **and** block predicates on `SESSION_CONTEXT`, set at every checkout with `@read_only = 1`. Filter predicates alone let a user insert rows for another tenant.

## Limits
| Item | Limit |
|---|---|
| Parameters per procedure or parameterized request | 2,100 |
| Index key | 900 bytes clustered, 1,700 bytes nonclustered, 32 columns |
| In-row size | 8,060 bytes; variable columns can overflow off-row |
| Columns per table | 1,024 (30,000 with sparse column sets) |
| Nonclustered indexes per table | 999 |
| Partitions per table | 15,000 |
| Express (2025) | 50 GB per database, 1 socket or 4 cores, 1,410 MB buffer pool |
| Standard (2025) | 4 sockets or 32 cores, 256 GB buffer pool (24 cores in 2022) |

## Version-dependent features
| Feature | Since/changed in | Note |
|---|---|---|
| Accelerated database recovery | 2019 | in Standard too; not in Express |
| Query Store on for new databases | 2022 | upgraded databases keep their setting |
| Parameter sensitive plans | 2022, level 160 | DML from level 170 |
| Optimized locking | 2025 | `ALTER DATABASE ... SET OPTIMIZED_LOCKING = ON`; ADR first |
| `json` type and JSON indexes, `vector` type | 2025 | vector index and search are preview |
| `REGEXP_*`, `CURRENT_DATE`, concatenation with `\|\|` | 2025 | some regex functions need level 170 |
| Optional parameter plan optimization | 2025, level 170 | on by default at that level |
| Encrypted linked servers by default | 2025 | upgrades can break linked servers and replication without a trusted certificate |
| Old full-text word breakers removed | 2025 | existing full-text indexes must be rebuilt |

## Common mistakes
- Leaving `XACT_ABORT` off -> half of a unit of work commits -> set it on, with `TRY/CATCH`.
- `MERGE` without `HOLDLOCK` as a concurrent upsert -> duplicate-key errors -> the hint, or the two-statement pattern.
- String parameters sent as `nvarchar` to `varchar` columns -> scans and high CPU -> typed parameters.
- `NOLOCK` as a performance fix -> wrong results -> RCSI.
- `IF EXISTS (...) UPDATE ELSE INSERT` without locks -> race -> hold the key range or handle the violation.
- Testing `ONLINE = ON` on Enterprise Developer for a Standard server -> failed deploy -> test on Standard Developer.
- `WITH NOCHECK` left in place -> bad rows stay and the optimizer cannot trust the constraint -> revalidate.
- Deleting millions of rows in one statement -> table lock and log growth -> keyed batches, or partition switching.

## Validation
1. Check edition, compatibility level, RCSI, snapshot and optimized locking on the target, not only on the development server.
2. Concurrency: two sessions run the read-modify-write path under the target's settings. Assert the final value, and the handling of 1205, 3960 and 1222.
3. Force an error in the middle of the transaction and assert that nothing was committed and `@@TRANCOUNT` is 0.
4. Plans: no `CONVERT_IMPLICIT` on indexed columns. Test with a common and a rare parameter value. Compare logical reads.
5. DDL: run with a concurrent reader and a low `LOCK_TIMEOUT`, and measure how long the reader is blocked.
6. After the migration, query `sys.foreign_keys` and `sys.check_constraints` for `is_not_trusted = 1` or `is_disabled = 1`.

Tested on 2025 CU11 for this file: database defaults, lost update under RCSI, 3960, 1222, optimized-locking predicate skip, partial commit, conversion plans, filtered index match, rounding, `NULL` uniqueness and error 1934. The `MERGE` race did not reproduce in a short run; that advice comes from the documentation.

## Sources
- [What's new in SQL Server 2025](https://learn.microsoft.com/en-us/sql/sql-server/what-s-new-in-sql-server-2025)
- [Breaking changes in SQL Server 2025](https://learn.microsoft.com/en-us/sql/database-engine/breaking-changes-to-database-engine-features-in-sql-server-2025)
- [Editions and supported features of SQL Server 2025](https://learn.microsoft.com/en-us/sql/sql-server/editions-and-components-of-sql-server-2025)
- [SET TRANSACTION ISOLATION LEVEL](https://learn.microsoft.com/en-us/sql/t-sql/statements/set-transaction-isolation-level-transact-sql)
- [Transaction locking and row versioning guide](https://learn.microsoft.com/en-us/sql/relational-databases/sql-server-transaction-locking-and-row-versioning-guide)
- [Optimized locking](https://learn.microsoft.com/en-us/sql/relational-databases/performance/optimized-locking)
- [SET XACT_ABORT](https://learn.microsoft.com/en-us/sql/t-sql/statements/set-xact-abort-transact-sql)
- [MERGE](https://learn.microsoft.com/en-us/sql/t-sql/statements/merge-transact-sql)
- [Table hints](https://learn.microsoft.com/en-us/sql/t-sql/queries/hints-transact-sql-table)
- [Data type precedence](https://learn.microsoft.com/en-us/sql/t-sql/data-types/data-type-precedence-transact-sql)
- [datetime](https://learn.microsoft.com/en-us/sql/t-sql/data-types/datetime-transact-sql)
- [char and varchar](https://learn.microsoft.com/en-us/sql/t-sql/data-types/char-and-varchar-transact-sql)
- [JDBC connection properties](https://learn.microsoft.com/en-us/sql/connect/jdbc/setting-the-connection-properties)
- [json data type](https://learn.microsoft.com/en-us/sql/t-sql/data-types/json-data-type)
- [CREATE INDEX](https://learn.microsoft.com/en-us/sql/t-sql/statements/create-index-transact-sql)
- [Filtered indexes](https://learn.microsoft.com/en-us/sql/relational-databases/indexes/create-filtered-indexes)
- [Online index operations](https://learn.microsoft.com/en-us/sql/relational-databases/indexes/guidelines-for-online-index-operations)
- [ALTER TABLE](https://learn.microsoft.com/en-us/sql/t-sql/statements/alter-table-transact-sql)
- [ALTER DATABASE SET options](https://learn.microsoft.com/en-us/sql/t-sql/statements/alter-database-transact-sql-set-options)
- [Compatibility level](https://learn.microsoft.com/en-us/sql/t-sql/statements/alter-database-transact-sql-compatibility-level)
- [Parameter sensitive plan optimization](https://learn.microsoft.com/en-us/sql/relational-databases/performance/parameter-sensitive-plan-optimization)
- [Optional parameter plan optimization](https://learn.microsoft.com/en-us/sql/relational-databases/performance/optional-parameter-optimization)
- [Query Store](https://learn.microsoft.com/en-us/sql/relational-databases/performance/monitoring-performance-by-using-the-query-store)
- [Row-level security](https://learn.microsoft.com/en-us/sql/relational-databases/security/row-level-security)
- [Maximum capacity specifications](https://learn.microsoft.com/en-us/sql/sql-server/maximum-capacity-specifications-for-sql-server)
- [SQL Server 2025 build versions](https://support.microsoft.com/en-us/servicing/sql/sql-server-2025/kb5005684-build-versions)
