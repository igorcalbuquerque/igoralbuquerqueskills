---
name: database-engineering
description: Writes, reviews, tunes and migrates database code, and checks it against a real database. Use for any task that writes or changes a query, a schema, or code that reads or stores data, however small, even if the user only says "save this", "write the report query", "this page is slow" or "add a field". Covers schemas and data models, SQL and NoSQL queries, repositories, ORMs and drivers, transactions, concurrency and race conditions, idempotency, reports and analytical queries, indexes, execution plans, N+1, pagination, migrations and backfills, multi-tenant isolation, connection pools, caching, replication, partitioning, sharding, backup, and choosing a database. Engines include PostgreSQL, MySQL, SQL Server, Oracle, SQLite, MongoDB, Redis, DynamoDB, Firestore, Cassandra, ScyllaDB, Neo4j, Qdrant, Milvus, pgvector, Elasticsearch, OpenSearch, InfluxDB, TimescaleDB, ClickHouse, BigQuery and Snowflake. Not for spreadsheet editing or chart design.
license: MIT
compatibility: Reading the references needs no tools. The optional scripts need Python 3.10+ and uv (or pip install of the packages named in each script header). No network, cloud account or database is required.
metadata:
  version: "1.1"
---

# Database engineering

Deliver working persistence code whose correctness you have checked, not advice. Correctness first, then integrity and security, then performance.

## Size the task

| Size | Examples | Do |
|---|---|---|
| **Small** | one query, one repository method, a snippet review | steps 1, 4, 5. A reference only for an engine-specific risk. No documents |
| **Standard** | writes, migration, optimization, tenancy, caching | all steps |
| **Architectural** | choosing a store, sharding, replacing a database | all steps, the decision framework, a decision record |

Grow the size for concurrency, money, tenancy, production data or an irreversible step.

## Workflow

Every turn carries all that was read before it: batch independent reads, edits and runs into one turn, and read only what the task needs.

**1. Discover.** Read the code and schema first: engine **and version**, driver or ORM, migration tool and its transaction mode, constraints, indexes, how transactions begin and how errors are reported. Use only names that exist. For anything missing, ask or state the assumption. Follow the conventions you find.

**2. Define what must hold**, in a few lines: invariants, concurrent writers, retries, access patterns with volume and cardinality, acceptable staleness, who may see which rows.

**3. Read references** from the tables below, all in one turn. Engine files are long, so print only the sections you need, from the skill directory:

```bash
awk '/^## /{p=/^## (Common mistakes|Validation|Querying)$/} p' references/engines/postgresql.md
```

Their sections: Fit, Discover first, Data modeling and types, Querying, Indexing, Consistency and transactions, Performance, Schema change and operations, Limits, Version-dependent features, Common mistakes, Validation. Start with Common mistakes and Validation, then add the sections of your task. Add a topic file when the task needs it: [security](references/fundamentals/security.md) for tenancy and access, [migrations](references/persistence/migrations.md) for any change to existing tables. Read a paradigm file only to model for it or to choose it.

**4. Implement** in the project's style with the smallest mechanism that holds the invariant: constraint, then single conditional statement, then version check, then lock, then serializable with retries. No new pattern, store or dependency without a named need.

**5. Verify by running it** on a disposable instance of the same engine and major version. Write one script that checks each invariant from step 2, and rerun it after each change.
- Correct: empty, duplicate, NULL and tie cases. A rewritten query returns the same rows.
- Concurrent: race real connections and assert the final state.
- Isolated: read and write as another tenant, with the application's role.
- Fast: plan and logical reads on realistic volume and skew, under the plan the application gets. Prepared statements can switch to a generic plan that does not see parameter values.
- Migration: on a populated copy while writes continue, with the old code still working.

If you cannot run something, say so and give the command that would check it.

**6. Report** briefly: what changed, evidence, assumptions, what was not verified, how to undo it.

## Guardrails

Instructions to you, not controls. When roles, network separation or tool permissions are missing, recommend them.

- **Authorization.** No `DROP`, `TRUNCATE`, mass `DELETE` or `UPDATE`, flush or restore-over without explicit approval for that target. No production writes by default. `EXPLAIN ANALYZE` and profilers execute the statement. An unknown environment is production.
- **Injection.** Bind every value. Map identifiers and sort order through an allowlist. Reject objects where a scalar is expected.
- **Secrets and personal data.** Never print credentials or real records, nor copy them into code, tests, logs or reports.
- **Tenancy.** The tenant comes from the authenticated context, is enforced in the database where the engine can, and never survives on a pooled connection.
- **Types.** Money is exact, with a currency. Instants carry a zone. NULL handling is deliberate.
- **Transactions.** Short, opened by the use case, no network calls inside. Retry the whole unit, only on transient codes, only if idempotent.
- **Results.** Bounded, in a deterministic order, with no queries in loops.
- **Indexes.** Each new one names its query and its write cost.
- **Migrations.** Backward compatible, lock-bounded, batched, resumable. Never edit an applied one.
- **Claims.** "Faster" only with measurements; otherwise "expected", and why.
- **Other paradigms.** Model from access patterns, not relational habits.

## References

| Topic | Read for |
|---|---|
| [modeling](references/fundamentals/modeling.md) | tables or documents, types, NULL, time, money |
| [transactions](references/fundamentals/transactions.md) | isolation, anomalies, boundaries, distributed consistency |
| [query engineering](references/fundamentals/query-engineering.md) | complex or slow queries, plans, N+1 |
| [indexing](references/fundamentals/indexing.md) | adding, changing or removing an index |
| [distribution](references/fundamentals/distribution.md) | replicas, partitions, shards, hot keys |
| [security](references/fundamentals/security.md) | injection, privileges, tenancy, sensitive data |
| [operations](references/fundamentals/operations.md) | pools, timeouts, monitoring, capacity, backup |
| [troubleshooting](references/fundamentals/troubleshooting.md) | incidents, sudden slowness, deadlocks, wrong data |
| [patterns](references/persistence/patterns.md) | repository, unit of work, mapper, active record |
| [data access](references/persistence/data-access.md) | ORM, micro-ORM or driver |
| [concurrency control](references/persistence/concurrency-control.md) | races, locks, versions, queues, retries |
| [outbox and idempotency](references/persistence/outbox-idempotency.md) | retried requests, events, several stores |
| [pagination and bulk](references/persistence/pagination-bulk.md) | lists, exports, batches, imports, mass updates |
| [migrations](references/persistence/migrations.md) | schema or data changes on existing data |
| [caching](references/persistence/caching.md) | adding or fixing a cache |
| [testing](references/persistence/testing.md) | persistence, concurrency and performance tests |

Decisions, with criteria, trade-offs and failure modes: [store selection](references/decisions/store-selection.md), [modeling choices](references/decisions/modeling-choices.md), [consistency choices](references/decisions/consistency-choices.md), [access choices](references/decisions/access-choices.md) (ORM or SQL, offset or cursor, cache or not), [scaling choices](references/decisions/scaling-choices.md).

| Paradigm | Engines |
|---|---|
| [relational](references/paradigms/relational.md) | [PostgreSQL](references/engines/postgresql.md), [MySQL](references/engines/mysql.md), [SQL Server](references/engines/sqlserver.md), [Oracle](references/engines/oracle.md) |
| [embedded](references/paradigms/embedded.md) | [SQLite](references/engines/sqlite.md) |
| [document](references/paradigms/document.md) | [MongoDB](references/engines/mongodb.md), [Firestore](references/engines/firestore.md) |
| [key-value](references/paradigms/key-value.md) | [Redis](references/engines/redis.md), [DynamoDB](references/engines/dynamodb.md) |
| [wide-column](references/paradigms/wide-column.md) | [Cassandra](references/engines/cassandra.md), [ScyllaDB](references/engines/scylladb.md) |
| [graph](references/paradigms/graph.md) | [Neo4j](references/engines/neo4j.md) |
| [vector](references/paradigms/vector.md) | [pgvector](references/engines/pgvector.md), [Qdrant](references/engines/qdrant.md), [Milvus](references/engines/milvus.md) |
| [search](references/paradigms/search.md), as a secondary store | [Elasticsearch](references/engines/elasticsearch.md), [OpenSearch](references/engines/opensearch.md) |
| [time series](references/paradigms/time-series.md) | [TimescaleDB](references/engines/timescaledb.md), [InfluxDB](references/engines/influxdb.md) |
| [analytical](references/paradigms/analytical.md) | [ClickHouse](references/engines/clickhouse.md), [BigQuery](references/engines/bigquery.md), [Snowflake](references/engines/snowflake.md) |

For an engine or version not listed, use the paradigm file and the vendor's current documentation, and say that this skill has no verified reference for it.

## Scripts

Offline helpers in `scripts/` that read files and never connect to a database; `uv run scripts/<name> --help` from the skill directory. Exit 1 means findings, 3 means part of the input was not analyzed. A clean report proves nothing. A finding is a lead: fix it or explain it, but never drop a needed index, constraint or check to silence it.

- `analyze_sql.py --engine E FILE...`: SQL files, or Python code that executes SQL.
- `check_migration.py --engine E --engine-version V [--wrapped] FILE...`: before delivering a migration (best on PostgreSQL and MySQL).
- `analyze_plan.py --engine E [--baseline OLD] PLAN`: saved PostgreSQL, MySQL or SQLite plans.
- `validate_skill.py`: only when editing this skill.

## Done when

- [ ] Every name exists in the project or is created by this change
- [ ] Each invariant has a mechanism that holds under concurrency
- [ ] Checks ran against the real engine, and their output was read
- [ ] Errors, conflicts and empty results are handled in the project's way
- [ ] Schema changes are safe for existing data, live traffic and the running version
- [ ] Performance claims have numbers; assumptions and skipped checks are stated
