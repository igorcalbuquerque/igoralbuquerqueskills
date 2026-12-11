# Testing persistence code

## Real engine
Test against the same engine and major version as production, in a container or a disposable database. SQLite in place of PostgreSQL, or a mock in place of MongoDB, hides differences in types, locking, isolation, constraint timing and SQL dialect. Use fakes for the layer **above** the repository, not for the repository itself. Build the schema with the real migrations, which also tests them.

Never run tests against a database you did not create. Refuse to start if the host or the database name is not recognizably disposable, since test setups truncate tables.

## What to cover

| Area | Minimum cases |
|---|---|
| Mapping | round trip with extreme decimals, NULL, unicode, time zones, the longest text |
| Queries | empty, one, many, ties in the sort key, NULLs, rows that must **not** appear |
| Constraints | each violation becomes the right domain error |
| Transactions | failure in the middle leaves nothing behind |
| Concurrency | the race that the design claims to prevent |
| Tenancy | other tenant for read, write and guessed id, as the application role |
| Migrations | from the previous version with data, not only from empty |
| Round trips | same query count for 1 and for 50 parents |

## Concurrency tests that can fail
- Two or more real connections. One connection or one session serializes everything and always passes.
- Start together behind a barrier, use more workers than resources, repeat. Or force the interleaving: pause A between read and write, run B, resume A.
- Assert the invariant in the database at the end, plus the number of successes and the **type** of the failures.
- Prove that the test works: remove the lock or the condition, and see it fail.
- Bound every wait with a timeout, so that a deadlock fails instead of hanging.

## Isolation between tests
Rolling back one transaction per test is fast, but cannot test commit behaviour, triggers at commit, several connections, or code that commits. Use truncation or a database per worker for those. Randomize order to expose leaks.

## Performance tests
- Use realistic volume and skew, generated with a fixed seed. Refresh statistics after loading.
- In CI assert stable facts: number of statements, index used, rows or buffers read, partitions pruned. Elapsed time in shared CI is noise.
- For latency claims: warm up, run many times, report median and tail, and keep the load generator from being the bottleneck.

## Comparing a rewritten query
```sql
(SELECT * FROM old_q EXCEPT ALL SELECT * FROM new_q)
UNION ALL
(SELECT * FROM new_q EXCEPT ALL SELECT * FROM old_q);   -- must be empty
```
Plain `EXCEPT` removes duplicates and hides changed multiplicity. Order has to be compared separately. Engines without `EXCEPT ALL`: compare grouped counts.

## Reporting
State what ran, on which version and data size, what passed, and what was **not** tested. "Tests pass" without the engine's name is incomplete.

## Sources
- [Testcontainers: getting started](https://testcontainers.com/getting-started/)
- [PostgreSQL: combining queries](https://www.postgresql.org/docs/current/queries-union.html)
- [Jepsen: analyses](https://jepsen.io/analyses)
- [SQLite: how SQLite is tested](https://www.sqlite.org/testing.html)
