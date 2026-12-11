# Operations: connections, observability, capacity, recovery

## Connections and pooling
- Pool size is limited by what the database can run at once, not by the number of web threads. Budget: `instances × pool size + jobs + migrations + admin reserve <= server limit`. Autoscaling multiplies the first term.
- Start small (a small multiple of database cores), then raise only if the pool waits **and** the database has spare capacity. A larger pool on a saturated server adds queueing and lock contention.
- Set every timeout, with inner ones shorter than outer ones: connect, pool acquire, statement, lock, idle in transaction, request. Defaults are often infinite.
- Connections must return to the pool on every path, including exceptions and cancelled requests, and must come back clean: no open transaction, no session settings.
- Maximum lifetime below any firewall, proxy or failover idle limit. Validate after a failover.
- Serverless functions need an external pooler or an HTTP data API. Transaction-mode poolers break session state, and may break prepared statements.
- One client object per process for drivers that pool internally (MongoDB, DynamoDB, Redis, Neo4j, HTTP clients). Creating one per request exhausts sockets.

## Observability
Collect per query shape: calls, total and tail latency, rows returned and examined, errors by code, retries. Per database: active and waiting sessions, oldest transaction, lock waits and deadlocks, replication lag, cache hit rate, storage growth, checkpoint or compaction debt, and distance to hard limits (ids, connections, partitions).

Alert on symptoms users feel and on limits that approach slowly. Tag queries with the application and endpoint, without putting user data in comments. Log slow queries with their shape, and redact parameters.

## Capacity planning
Show the arithmetic and label the assumptions:
- Writes per second at peak = daily volume / 86,400 × peak factor. Ask for the factor, and state it if assumed.
- Storage = rows × (row width + overhead) × (1 + index ratio) × copies + log and temporary space + headroom for rebuilds.
- Working set: the part of data and indexes touched in a normal hour. If it stops fitting in memory, latency changes abruptly rather than gradually.
- Concurrency by Little's law: in-flight queries = arrival rate × mean duration.

Load-test beyond the expected peak to find what saturates first, with production-like data size and key distribution. Uniform random keys hide both caching effects and hot spots.

## Backup and recovery
- Agree the recovery point (data loss tolerated) and recovery time **per dataset**, then choose the mechanism. Snapshots alone lose everything since the last one, so point-in-time recovery needs continuous logs.
- A backup that was never restored is an assumption. Restore on a schedule, time it, and compare counts and checksums.
- Keep one copy outside the account and credentials that can delete the primary.
- Document how to recover one table or one tenant, since that is the common request. Restoring beside production and copying back is slower than people expect.
- Include what lives outside the dump: roles, grants, extensions, encryption keys, configuration, scheduled jobs.
- With several stores, restoring one to an earlier moment makes the others disagree. Know which is the source of truth, and how to rebuild the rest.

## Before touching a production database
- [ ] Explicit authorization for this environment and this action
- [ ] Target identified by query (host, database, role, primary or replica), not by the name of a variable
- [ ] Read-only role unless the task is a write
- [ ] Statement and lock timeouts set in the session
- [ ] For writes: affected rows counted first with the same predicate, transaction open, rollback or restore path known

## Sources
- [HikariCP: about pool sizing](https://github.com/brettwooldridge/HikariCP/wiki/About-Pool-Sizing)
- [Google SRE book: monitoring distributed systems](https://sre.google/sre-book/monitoring-distributed-systems/)
- [Google SRE book: data integrity](https://sre.google/sre-book/data-integrity/)
- [PostgreSQL: continuous archiving and point-in-time recovery](https://www.postgresql.org/docs/current/continuous-archiving.html)
