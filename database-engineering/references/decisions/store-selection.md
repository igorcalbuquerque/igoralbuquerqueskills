# Choosing stores: paradigm, engine, relational or not, one or many

## Contents
- [Inputs to collect](#inputs-to-collect)
- [Choosing a paradigm](#choosing-a-paradigm)
- [Relational versus non-relational](#relational-versus-non-relational)
- [Choosing an engine](#choosing-an-engine)
- [Single database versus polyglot persistence](#single-database-versus-polyglot-persistence)
- [Decision record](#decision-record)
- [Sources](#sources)

## Inputs to collect
Without these, the answer is a preference. Ask, or state an assumption with its number.
- The 5 to 10 most frequent operations, with rate, latency goal, result size and tolerated staleness
- Invariants that span records
- Volume now and in two years, peak factor, largest tenant or key
- Data loss and downtime tolerated, regions, residency, compliance
- What the team already operates, hosting limits, budget, licence constraints

Do the arithmetic before judging scale. One million events a day is 12 per second on average, and perhaps 120 at peak. That is small for any engine listed here.

## Choosing a paradigm

| Dominant access | Candidate | First question that can rule it out |
|---|---|---|
| Transactions across entities, changing queries, reports | [relational](../paradigms/relational.md) | write rate beyond one primary? |
| Whole aggregates by id, shape varies by type | [document](../paradigms/document.md) | do invariants or queries cross aggregates? |
| Known key, very high rate, simple operations | [key-value](../paradigms/key-value.md) | are all query patterns known now? |
| Huge write rate, queries by partition and range | [wide-column](../paradigms/wide-column.md) | is eventual consistency per query acceptable? |
| Variable-depth traversal across many relations | [graph](../paradigms/graph.md) | would a recursive query over 2 or 3 fixed hops do? |
| Nearest neighbours by embedding | [vector](../paradigms/vector.md) | is the volume small enough for an extension of the current engine? |
| Appends by time, windows, retention | [time-series](../paradigms/time-series.md) | would partitioned relational tables do? |
| Scans and aggregates over many rows | [analytical](../paradigms/analytical.md) | does anyone need single-row updates at high rate? |
| Data inside one process or device | [embedded](../paradigms/embedded.md) | will several hosts write? |
| Relevance, facets, fuzzy text | [search](../paradigms/search.md), **secondary** | is built-in full text enough? |

**Trade-offs**: specialized stores win on their access pattern, and lose ad hoc queries, joins or multi-record transactions. **Failure modes**: choosing by data shape ("it is JSON, so document store") instead of by access; choosing by scale that the arithmetic does not support; a graph store for data that is merely related. **Validate**: write the top operations in the candidate's real query language against a schema draft. An operation that needs a full scan, a client-side join or a broken invariant rules it out, or must be accepted in writing.

## Relational versus non-relational

| Criterion | Points to relational | Points to non-relational |
|---|---|---|
| Invariants | span rows or entities | fit in one aggregate or key |
| Queries | unknown, evolving, ad hoc | few, known, stable |
| Write scale | within one primary plus replicas | beyond it, with a natural partition key |
| Shape | mostly regular (a JSON column for the rest) | strongly variable per record |
| Availability | short failover acceptable | writes must continue in several regions |

**Choose relational** when several criteria are unknown: it defers decisions at the lowest cost. **Choose non-relational** when a measured or calculated requirement breaks the relational option, and the access patterns are listed. **Trade-offs**: relational engines centralize enforcement and limit write scale-out. Non-relational ones move joins, integrity and migrations into the application. **Failure modes**: rebuilding joins and foreign keys in code; a relational schema copied into collections; a schema "without schema" whose ten shapes live in the readers. **Validate**: list every invariant with the mechanism that enforces it in each option.

## Choosing an engine
Apply in order, and stop when one remains:
1. **Hard constraints**: hosting, licence, compliance, regions, required feature in the **deployed** version and edition.
2. **Fit** for the top operations, checked in the engine reference (limits, consistency defaults, index types).
3. **Operability**: who restores it at night? Managed offer, backup, upgrade path, monitoring, hiring.
4. **Ecosystem**: drivers for the project's language, migration tools, local testing.
5. **Cost** at projected volume, including replicas, egress and per-request pricing.

The engine already in production wins ties. A second engine must beat the first by more than the cost of operating both.

**Trade-offs**: managed services reduce operation and add limits and lock-in. Newest versions bring features, and fewer known failures. **Failure modes**: relying on a feature of a version or edition you do not run; comparing vendor benchmarks; ignoring licence terms when offering the product as a service. **Validate**: a spike with the two hardest operations, realistic volume, one failover and one restore.

## Single database versus polyglot persistence
**Stay with one** when its extensions or features reach the goal: JSON, full text, vectors, partitions, materialized views, replicas. **Add a store** when one named operation misses a measured goal in the main engine after reasonable tuning, and the new store can be rebuilt from the source of truth.

| Criterion | One store | Several |
|---|---|---|
| Consistency between datasets | a transaction | asynchronous, with lag and reconciliation |
| Operations | one backup, one upgrade, one skill set | multiplied |
| Restore | one point in time | stores disagree after a restore |
| Performance | shared resources, workloads interfere | isolated and specialized |

**Failure modes**: dual writes that drift; two stores that both accept writes to the same fact; a search index without a rebuild procedure; tenant rules enforced in one store and forgotten in the other. **Validate**: name the owner of each fact, the propagation (outbox or change data capture), the accepted lag, the alert on it, and test the rebuild from zero.

## Decision record
Record: context and numbers, options considered, decision, what is given up, assumptions, what must be validated and by whom, and **the measurable condition that would reopen the decision**.

## Sources
- [Stonebraker and Çetintemel, One size fits all: an idea whose time has come and gone](https://cs.brown.edu/~ugur/fits_all.pdf)
- [Fowler: polyglot persistence](https://martinfowler.com/bliki/PolyglotPersistence.html)
- [AWS: choosing a database service](https://docs.aws.amazon.com/decision-guides/latest/databases-on-aws-how-to-choose/databases-on-aws-how-to-choose.html)
