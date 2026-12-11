# Relational databases

## Model and strengths
Facts live in tables with declared types, keys and constraints; queries state the result and a cost-based planner chooses the access path. This fits when the same facts are read in many ways, when invariants span rows, and when future queries are unknown.

The strength most often left unused is the constraint system. A unique key, foreign key, check or exclusion constraint holds under concurrency for every writer, including scripts and the next service. An application check does not.

## Limitations
- One primary usually accepts all writes. Replicas scale reads and add staleness; sharding is an application or extension concern and weakens cross-shard constraints and joins.
- Schema change is an operational event: lock level, table rewrite and replication impact differ by engine, version and exact clause.
- Plans depend on statistics and parameters, so an unchanged query can become slow.
- Row stores read whole rows. Wide scans over large history fit a columnar engine better.
- SQL syntax is portable in part; isolation, NULL handling, DDL transactionality and upsert semantics are not.

## Consistency guarantees
Isolation level names do not mean the same thing across engines. Check the engine and the database option, not only the name.

| Engine | Default | What to know |
|---|---|---|
| PostgreSQL | READ COMMITTED | REPEATABLE READ is snapshot isolation and aborts on write conflict (`40001`). SERIALIZABLE detects write skew |
| MySQL InnoDB | REPEATABLE READ | Plain `SELECT` reads the snapshot, while `UPDATE` and locking reads act on the latest committed rows, so a read followed by a computed write can still lose an update. SERIALIZABLE turns plain reads into `FOR SHARE` |
| SQL Server | READ COMMITTED | Uses shared locks, so readers and writers block each other, unless `READ_COMMITTED_SNAPSHOT` is on. It is off by default on SQL Server and on by default on Azure SQL Database |
| Oracle | READ COMMITTED | Statement-level snapshot. "SERIALIZABLE" is a transaction-level snapshot that fails with `ORA-08177` when a row it modifies changed after it began. The documented check covers modified rows, not rows only read |
| SQLite | SERIALIZABLE | One writer at a time. In WAL mode a read transaction that tries to write after another commit fails with `SQLITE_BUSY_SNAPSHOT` |

Common to all: guarantees end at the database boundary. A commit plus an HTTP call or a message publish is not atomic; use an outbox table. Asynchronous replicas can return data older than the user's own last write.

## Access patterns that fit
- Multi-row, multi-table changes that must succeed or fail together.
- Lookups by key and selective filters, with joins across a handful of tables.
- Lists filtered, sorted and paginated by indexed columns.
- Ad hoc reporting at moderate volume, ideally on a replica.
- Work queues of moderate rate where the engine offers `SKIP LOCKED` or an equivalent.

## Access patterns that do not fit
- Unbounded variable-depth traversal over large graphs. Recursive CTEs are adequate for shallow trees.
- Counters or rows updated by many sessions at once: one hot row serializes everyone. Append and aggregate, or split the counter.
- Sustained ingest beyond one node with no natural shard key.
- Relevance-ranked search with language analysis and facets as the main workload.
- Opaque blobs of many megabytes. Store them in object storage and keep the reference and checksum.

## Design procedure
1. Write the invariants as sentences ("a seat has at most one active booking"). Mark which ones involve more than one row.
2. List the operations with frequency, selectivity, expected rows and latency target, writes included.
3. Model entities and relationships to third normal form. Choose keys: a surrogate for references, plus a unique constraint on every natural identity.
4. Assign each invariant to the strongest available mechanism: type, `NOT NULL`, `CHECK`, unique (partial where supported), foreign key, exclusion constraint, then a transaction with explicit locks or SERIALIZABLE. Record what remains in application code and why.
5. Decide NULL meaning per column. Unknown, not applicable and not yet set are different states. Avoid nullable columns in unique keys: PostgreSQL and SQLite allow several NULLs, SQL Server allows one, and Oracle stores the empty string as NULL.
6. Put the tenant key first in composite unique and foreign keys of multi-tenant tables, so that a cross-tenant reference is impossible.
7. Derive indexes from step 2: equality columns, then sort or range. Index foreign key columns where the engine does not. Each index must name the query it serves, because each one taxes writes.
8. Denormalize only for a measured read problem. State the owner, the refresh mechanism and the repair query.
9. For each write path, choose the concurrency control: atomic statement, version check, row lock or isolation level. Specify the retry policy with it.
10. Plan schema change as expand, backfill in batches, switch, contract, with old and new application versions running together.

## Failure modes
- **Lost update:** read, compute in code, write. Prevent with an atomic update or a version predicate, and check the affected row count.
- **Write skew:** two transactions read the same set and change different rows. Row locks on the changed rows do not help; lock a shared parent row, express the rule as a constraint, or use true serializability.
- **Check-then-insert race:** only a unique constraint closes it. Treat the violation as an expected outcome.
- **Retrying one statement** instead of the whole transaction after a deadlock or serialization error.
- **Join fan-out:** joining two one-to-many relations multiplies rows and inflates `SUM`. Aggregate before joining. `DISTINCT` hides this rather than fixing it.
- **N+1 queries** from an ORM: invisible in single-query plans, visible in statement counts.
- **Implicit conversion:** comparing a column with a differently typed parameter disables its index.
- **DDL assumptions:** MySQL and Oracle commit implicitly around DDL, so a failed migration stays half applied. PostgreSQL DDL is transactional, with exceptions such as concurrent index builds.
- **Blocked by a waiter:** a migration waiting for a strong lock queues all later traffic behind it.
- **Long transactions:** they hold locks and prevent cleanup of old row versions.
- **Connection storms:** each autoscaled instance brings its own pool. Size pools from the database's capacity, not from the instance.

## Validation
- Attempt to violate each invariant from two concurrent sessions, and check final state, not only errors.
- Compare rewritten queries with the original on NULLs, duplicates, ties and empty sets.
- Inspect the actual plan on production-like volume, with both common and rare parameter values.
- Count statements per request, so that N+1 regressions fail a test.
- Run each migration against a copy while a read and write loop runs, then exercise the rollback or forward fix.
- Run integration tests on the same engine and major version as production. SQLite does not validate PostgreSQL or MySQL behaviour.

## Engines covered
- [PostgreSQL](../engines/postgresql.md): richest constraint and index types, transactional DDL, true serializability; needs vacuum awareness and a pooler.
- [MySQL](../engines/mysql.md): rows clustered by primary key, REPEATABLE READ default with gap locks, implicit commit on DDL.
- [SQL Server](../engines/sqlserver.md): lock-based reads unless row versioning is enabled, clustered index choice, strong plan history tooling.
- [Oracle](../engines/oracle.md): multi-version reads from undo, empty string is NULL, "SERIALIZABLE" is snapshot based.
- [SQLite](../engines/sqlite.md): embedded, single writer, flexible typing by default, foreign keys off until enabled per connection.
- Extensions on PostgreSQL: [pgvector](../engines/pgvector.md) for similarity search, [TimescaleDB](../engines/timescaledb.md) for [time series](time-series.md).

## Sources
- [PostgreSQL: transaction isolation](https://www.postgresql.org/docs/current/transaction-iso.html)
- [PostgreSQL: constraints](https://www.postgresql.org/docs/current/ddl-constraints.html)
- [MySQL 8.4: InnoDB isolation levels](https://dev.mysql.com/doc/refman/8.4/en/innodb-transaction-isolation-levels.html)
- [MySQL 8.4: consistent nonlocking reads](https://dev.mysql.com/doc/refman/8.4/en/innodb-consistent-read.html)
- [MySQL 8.4: statements that cause an implicit commit](https://dev.mysql.com/doc/refman/8.4/en/implicit-commit.html)
- [SQL Server: SET TRANSACTION ISOLATION LEVEL](https://learn.microsoft.com/en-us/sql/t-sql/statements/set-transaction-isolation-level-transact-sql?view=sql-server-ver17)
- [Oracle: data concurrency and consistency](https://docs.oracle.com/en/database/oracle/oracle-database/26/cncpt/data-concurrency-and-consistency.html)
- [Oracle: transactions](https://docs.oracle.com/en/database/oracle/oracle-database/26/cncpt/transactions.html)
- [Oracle: nulls](https://docs.oracle.com/en/database/oracle/oracle-database/26/sqlrf/Nulls.html)
- [SQLite: isolation](https://www.sqlite.org/isolation.html)
- [SQLite: NULL handling compared with other engines](https://www.sqlite.org/nulls.html)
- [SQLite: foreign key support](https://www.sqlite.org/foreignkeys.html)
