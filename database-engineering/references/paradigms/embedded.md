# Embedded databases

## Contents
- [Model and strengths](#model-and-strengths)
- [Limitations](#limitations)
- [Consistency guarantees](#consistency-guarantees)
- [Access patterns that fit](#access-patterns-that-fit)
- [Access patterns that do not fit](#access-patterns-that-do-not-fit)
- [Design procedure](#design-procedure)
- [Failure modes](#failure-modes)
- [Validation](#validation)
- [Engines covered](#engines-covered)
- [Sources](#sources)

## Model and strengths
The engine is a library inside the application process and the data is one or more local files. There is no server to run, no network round trip, and no separate login. This changes the design more than the query language does:

- A query costs a function call. Many small queries in a loop can be acceptable here, while the same code against a server would be an N+1 problem.
- The application owns everything a server normally does: opening and configuring connections, serializing writers, migrating the schema, backing up, encrypting and monitoring.
- One file per user, tenant, document or device is a practical unit of isolation, backup and deletion.

"Embedded" describes where the engine runs, not its data model. Embedded engines can be relational and row-oriented, analytical and columnar, or plain ordered key-value stores.

## Limitations
- Data is as available as the host. Replication, failover and point-in-time recovery come from outside the engine, or do not exist.
- Write concurrency is limited. Typical models are one writer at a time for the file, or one process that may open it for writing.
- File permissions are the main access control. Any code that can open the file can usually read and change all of it.
- The engine version ships with the application. Old versions stay in the field on devices, and two programs can open one file with different library versions.
- A crash, a memory error or a wild pointer in the application happens in the same process as the engine.

## Consistency guarantees
Being local does not imply weak guarantees, but they depend on settings that each process chooses.

| Question | What to establish |
| --- | --- |
| Who may write? | threads of one process, several processes on one host, or only one process. Never assume several hosts |
| What does a writer do when another one is active? | wait up to a timeout, fail at once, or fail at commit with a conflict |
| What does a reader see? | usually a snapshot from its first read. A long read keeps old versions alive and files grow |
| What survives a process crash? | normally every committed write, if the log is enabled |
| What survives a power loss? | only what was synced. Several engines or modes trade the last commits for speed |
| What is atomic? | one transaction in one database. Two files, or a file and a remote API, are not one unit |

Process-crash safety and power-loss safety are different promises. A test that kills the process proves only the first one.

## Access patterns that fit
- Application state on phones, desktops, appliances and edge devices, including offline work with later synchronization.
- Application file formats and portable data sets in one file.
- A server application on a single host with short write transactions, or one database per tenant behind a service that owns the files.
- Local caches and materialized copies that can be rebuilt from a system of record.
- Local analysis over files, with a columnar engine.
- Tests of code that uses the same engine in production.

## Access patterns that do not fit
- Several application hosts that write the same database, including a file shared over NFS, SMB or a network-backed container volume.
- Many concurrent writers, or write transactions that stay open during network calls or user input.
- Autoscaled or ephemeral instances whose disk disappears, unless the data can be rebuilt.
- Requirements for per-user permissions, central audit or online failover inside the database.
- An embedded engine as a test double for a different production engine. Types, locking, isolation and constraint behaviour differ, so passing tests prove little.

## Design procedure
1. Name the role of the file: system of record, synchronized copy, cache, or interchange format. For a system of record, write down the acceptable loss if the disk dies.
2. List every process that opens the file: application workers, cron jobs, migration tools, backup agents, admin shells. Include the old and new version during a deployment.
3. Confirm that all of them run on the host that has the disk. If not, put one service in front of the file or choose a client/server engine.
4. Choose the engine by workload: transactions and relational constraints, analytical scans, or ordered key-value access.
5. Choose the unit of partitioning. One file per tenant isolates locks and makes deletion simple, but needs a migration runner for thousands of files and has no cross-tenant transaction.
6. Put connection setup in one function: journal or log mode, durability level, busy timeout, constraint enforcement. Treat any other open path as a defect.
7. Design for one writer: short transactions, batched writes, and a queue or a single writer connection when writes compete. Define what the caller does after a timeout.
8. Decide durability per data class. Record the setting and the loss it accepts.
9. Version the schema inside the file and migrate at open, under a lock, in a transaction if the engine allows it. Define what an old application does with a newer file: refuse, or open read-only.
10. Define backup with the engine's own method, the copy's destination, and a restore test. Define encryption and file permissions for the main file and its side files.
11. For synchronized copies, design identifiers, conflict rules and deletion markers first. The embedded engine does not resolve conflicts between devices.

## Failure modes
- **File copied while open**: the backup is torn, or lacks the changes still in the log file. It is found only at restore.
- **Side files deleted or separated**: the log or journal is part of the database. Removing it loses commits or corrupts the file.
- **Network filesystem**: locks or sync do not work as the engine expects, and corruption appears after a while.
- **Overlapping deployment**: old and new instances open the same volume, so one fails to lock it or uses an old schema.
- **Database on the container layer**: the data disappears with the next release.
- **Fork after open**: parent and child share handles that the library does not support sharing. Open after the fork.
- **Settings on one connection only**: a script or a second pool opens the file without constraints or with another durability level.
- **Forgotten reader**: an open cursor or a suspended process keeps an old snapshot, and space is not reclaimed.
- **Lock errors treated as random**: retrying one statement of a transaction whose snapshot is stale cannot succeed. Roll back and run it again from the start.
- **Event loop or UI thread blocked**: a local call still waits for disk and locks.

## Validation
- Print the library version and effective settings from inside each process that opens the file, not from a separate command-line tool.
- Run the write path from two processes at once, with a deliberately slow transaction in one. Check the final data and the behaviour after the timeout.
- Kill the process during writes, reopen, run the engine's integrity check, and compare with the list of acknowledged writes.
- Test power loss with a virtual machine that is cut off, or state that only process crash was tested.
- Restore the backup taken under load on another host and run the integrity check and an application read.
- Open a file from the oldest supported release with the new code, and a migrated file with the old code.
- Keep a read transaction open during sustained writes and watch the file sizes.
- Confirm the filesystem type of the data path in production (`stat -f -c %T /path/to/data` on Linux).

## Engines covered
- [SQLite](../engines/sqlite.md): relational and row-oriented, transactional, many readers and one writer on one host. It is the only embedded engine with a reference in this skill.

This skill has **no engine reference** for the engines below. The notes only help to recognize when one of them is the better candidate. Read the vendor documentation before designing with them.

| Engine | Model | Process and writer model in its documentation |
| --- | --- | --- |
| DuckDB (2.0 LTS) | columnar SQL for analysis | in-process: one process reads and writes, or several processes open it read-only. Threads of the writing process use optimistic concurrency, so two updates of one row give a transaction conflict. From 2.0, several processes can write through its Quack remote protocol, which makes it client/server |
| RocksDB | ordered key-value, log-structured merge tree | one primary instance; more processes can open read-only or secondary instances. Plain writes have atomic batches; conflict detection needs `TransactionDB` or `OptimisticTransactionDB`. No SQL and no built-in replication |
| LMDB | ordered key-value, memory-mapped B-tree | several processes on one host; writes are fully serialized; readers do not block on writers, but a long read makes the file grow |

What separates them from SQLite: DuckDB for scans and aggregations over many rows, not for many small transactions; RocksDB and LMDB as storage components under your own data model, where you write the indexes and constraints yourself.

## Sources
- [SQLite: appropriate uses](https://sqlite.org/whentouse.html)
- [SQLite over a network](https://sqlite.org/useovernet.html)
- [SQLite: how to corrupt a database file](https://sqlite.org/howtocorrupt.html)
- [SQLite: write-ahead logging](https://sqlite.org/wal.html)
- [SQLite: backup API](https://sqlite.org/backup.html)
- [DuckDB 2.0: concurrency](https://duckdb.org/docs/2.0/connect/concurrency)
- [DuckDB: release calendar](https://duckdb.org/release_calendar)
- [RocksDB overview](https://github.com/facebook/rocksdb/wiki/RocksDB-Overview)
- [RocksDB: transactions](https://github.com/facebook/rocksdb/wiki/Transactions)
- [RocksDB: read-only and secondary instances](https://github.com/facebook/rocksdb/wiki/Read-only-and-Secondary-instances)
- [RocksDB: write-ahead log](https://github.com/facebook/rocksdb/wiki/Write-Ahead-Log-%28WAL%29)
- [LMDB documentation](http://www.lmdb.tech/doc/)
