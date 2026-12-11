# Troubleshooting

Evidence before action. Capture the state first: a restart or a killed session destroys what explains the problem.

## First five minutes
1. What changed: deploy, migration, traffic, data load, statistics, failover, configuration? When did the symptom start, and does the graph agree?
2. Scope: one query, one tenant, one host, or everything?
3. Snapshot, read-only: active sessions with state, wait reason, start time and blocker; top queries by current load; locks; replication; disk, CPU and memory.
4. Classify with the table below, then open the engine file for the exact commands.
5. Choose the least invasive mitigation, say what it risks, and get authorization before cancelling sessions or changing settings in production.

## Symptom to cause

| Symptom | Check first | Common causes |
|---|---|---|
| Everything slow, many sessions waiting on one | blocker at the root of the wait chain | long or idle transaction, DDL queued behind a reader, hot row |
| One query suddenly slow, no deploy | plan now against plan before | stale statistics, data crossed a threshold, different parameters, plan cache |
| Slow in the application, fast in the console | parameters and types sent by the driver, session settings | implicit cast, generic plan, different isolation or search path, N+1 |
| CPU high, throughput flat | top queries by total time | missing index, retry storm, polling loop |
| I/O high | reads per query, checkpoint or compaction, cache hit rate | working set outgrew memory, full scans, cleanup debt |
| Connections exhausted | idle in transaction, pool sizes × instances | connection leak, slow downstream call inside a transaction, autoscaling |
| Deadlocks | the two statements in the deadlock report | inconsistent lock order, missing index on a foreign key, gap locks |
| Disk filling | largest objects, logs, temporary files | stuck replication slot or consumer, failed cleanup, runaway sort, retention job stopped |
| Stale reads | replication lag, cache TTL, asynchronous index | read sent to replica, lost invalidation, eventual index |
| Duplicates appear | is there a unique constraint? | retry without idempotency, check-then-insert race, at-least-once consumer |
| Totals differ between reports | grain and time zone of each query | join fan-out, NULLs, day boundary, unfinished eventual copy |
| Timeouts only at peak | pool wait against query time | queueing, hot key, lock contention |

## Method
- Form a hypothesis that predicts something you can check, then check it. "The index is missing" predicts a full scan in the plan, and a drop in reads once it exists.
- Change one thing at a time. Write down the time and the effect.
- Distinguish the **trigger** (a deploy), the **cause** (no index on the foreign key) and the **amplifier** (retries without backoff). Fix all three.
- Reproduce data bugs with a minimal dataset and turn it into a regression test before fixing.
- For corrupted data: stop the writer first, measure the extent with a read-only query, fix the code, then repair the data with a reviewed, reversible script that records the old values.

## Mitigations by increasing risk
Reduce or shed the load (disable the job or the feature), cancel one query, terminate one session, add an index online, change a setting for one role, fail over, restart. Failover and restart can make things worse: cold cache, long recovery, loss of unreplicated writes.

## Reporting
Symptom, evidence with commands and output, cause, how sure you are, mitigation applied, permanent fix, and what would have detected it earlier. Say what remains unexplained.

## Sources
- [PostgreSQL: monitoring database activity](https://www.postgresql.org/docs/current/monitoring.html)
- [Google SRE book: effective troubleshooting](https://sre.google/sre-book/effective-troubleshooting/)
- [Brendan Gregg: the USE method](https://www.brendangregg.com/usemethod.html)
