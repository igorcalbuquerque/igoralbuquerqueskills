# Query engineering

Correct first, then measured, then faster. A fast query with a wrong result is a defect.

## Contents
- [Write it correctly](#write-it-correctly)
- [Optimization loop](#optimization-loop)
- [Reading a plan](#reading-a-plan)
- [Rewrites that change the access path](#rewrites-that-change-the-access-path)
- [Round trips and N+1](#round-trips-and-n1)
- [Non-relational equivalents](#non-relational-equivalents)
- [Claiming an improvement](#claiming-an-improvement)
- [Sources](#sources)

## Write it correctly
State the **grain** of the result before writing: "one row per customer and currency". Then check every join against it.
- **Fan-out**: joining two one-to-many children of the same parent multiplies rows, so sums double. Aggregate each child to the parent's grain first, then join. `SUM(DISTINCT x)` hides the symptom and drops equal amounts that are both real.
- **Missing children**: use an outer join and `COALESCE` on aggregates. A `WHERE` condition on the outer side turns it back into an inner join: put it in `ON`.
- **Semi-join and anti-join**: `EXISTS` and `NOT EXISTS` ask about existence without multiplying rows and without the NULL trap of `NOT IN`.
- **Periods**: use `>= start AND < end`. `BETWEEN` on timestamps includes the end instant and misses or double counts edges. Convert day boundaries in the business time zone.
- **As-of reports** must exclude everything after the cut-off in every joined table, not only in the main one.
- **Order**: without `ORDER BY` there is no order. Add a unique tiebreaker whenever there is a limit, pagination or a window such as `ROW_NUMBER`.
- **Window frames**: with `ORDER BY`, the standard default frame is `RANGE ... CURRENT ROW`, which includes peers. For running totals say `ROWS` explicitly.
- **Division and rounding**: integer division truncates in several engines. Round once, at the end, with a rule the business agreed to.
- **Parameters**: bind every value. Identifiers and sort directions cannot be bound: map user input through an allowlist to constants in code.

## Optimization loop
1. Fix the target: which query, how often, what latency or cost is needed, and for which parameters. Rank by total time (calls × mean), not by the slowest single run.
2. Reproduce on representative volume **and distribution**. Plans on a small or uniform table say nothing about production.
3. Capture a baseline plan with actual rows and buffers, for a selective and an unselective parameter.
4. Find the first operator, from the leaves up, where estimated and actual rows diverge, or where most rows are read and thrown away.
5. Form one hypothesis, change one thing, compare. Keep the result identical: diff old and new output in both directions, including NULLs, ties and empty input.
6. Check the cost on the other side: write overhead, disk, locks during the build, other queries that change plan.

`analyze_plan.py` summarizes saved PostgreSQL, MySQL and SQLite plans and compares two of them.

**Commands such as `EXPLAIN ANALYZE` execute the statement**, including writes, and can be expensive. Do not run them against production without authorization.

## Reading a plan
- **Cardinality** drives everything: join order, join method, memory. Estimation errors multiply with each join. Usual causes are stale statistics, correlated columns, skew, expressions or parameters the optimizer cannot see through.
- **Access**: a full scan is right when a large share of the table is needed. Random lookups lose to a sequential read surprisingly early, so "there is a scan" is not a finding by itself.
- **Joins**: nested loop suits few outer rows with an indexed inner side, and degrades badly when the outer estimate is too low. Hash join suits large unsorted inputs with equality and needs memory for the smaller side. Merge join suits inputs already sorted on the key.
- **Sort, hash, aggregate**: look for spills to disk. Reducing rows or width is better than raising memory, which applies per operator and per session.
- **Pruning**: check that partitions or files are actually skipped. A cast or function on the partition column disables it.
- **I/O**: compare logical reads. They are more stable than elapsed time, which depends on cache and load.
- **Plan stability**: the same text can get a plan made for other parameters. Test with the values that differ most in selectivity.

## Rewrites that change the access path

| Pattern | Problem | Instead |
|---|---|---|
| `WHERE date(created_at) = ?` | function on the column: no range seek | `created_at >= ? AND created_at < ?` |
| implicit cast on the column side | same effect, invisible in the text | bind with the column's type and collation |
| `WHERE (? IS NULL OR col = ?)` | one plan for both cases | build the predicate list in code, values still bound |
| `OR` across different columns | often no single index | `UNION ALL` of exclusive branches, or check for a multi-index plan |
| `DISTINCT` to remove join duplicates | computes them, then discards | `EXISTS`, or aggregate before joining |
| correlated subquery per row | repeated work, unless the optimizer decorrelates it | join to a pre-aggregated derived table, or a lateral top-N |
| `COUNT(*)` to test existence | reads all matches | `EXISTS` |
| `SELECT *` | width, no covering index, fragile mapping | named columns |

CTEs are inlined in some engines and versions and materialized in others. Check the engine file before using one as an optimization fence.

## Round trips and N+1
Count queries per request, as a function of result size. If it grows with N, load the children in one query by key set (`WHERE parent_id IN / = ANY`), or join when the cardinality is small. Joining several collections at once brings the fan-out back. Paginate parents **before** joining children, or the limit counts child rows. Guard with a test that asserts the query count for two different sizes.

## Non-relational equivalents
- Key-value and wide-column: there is no optimizer to rescue a wrong key. The only question is whether one partition, read contiguously, answers the request.
- Document: compare index entries and documents examined with documents returned.
- Graph: count expanded relationships. Bound path length and filter early. High-degree nodes dominate.
- Vector: report **recall against exact search** together with latency. Latency alone is meaningless.
- Columnar: bytes scanned and parts or partitions pruned matter more than row counts.

## Claiming an improvement
Say what was measured: engine version, data size, parameters, number of runs, warm or cold cache, median and spread, logical reads, before and after. If you could not measure, write "expected to", explain why, and give the command that would confirm it.

## Sources
- [Leis et al., How good are query optimizers, really?](https://www.vldb.org/pvldb/vol9/p204-leis.pdf)
- [PostgreSQL: using EXPLAIN](https://www.postgresql.org/docs/current/using-explain.html)
- [PostgreSQL: window function calls](https://www.postgresql.org/docs/current/sql-expressions.html#SYNTAX-WINDOW-FUNCTIONS)
- [Use The Index, Luke: the WHERE clause](https://use-the-index-luke.com/sql/where-clause)
- [SQLite: query optimizer overview](https://www.sqlite.org/optoverview.html)
