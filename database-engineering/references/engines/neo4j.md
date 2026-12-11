# Neo4j
Versions covered: 2026.x calendar releases (latest 2026.11.0), 5.26 LTS (latest 5.26.35) · Checked: 2026-12-10

Since January 2025 the server uses calendar versions (`YYYY.MM.patch`). 5.26 is the current LTS line; the next LTS is announced but not released. The query language is versioned separately: Cypher 5 (frozen since 2025.06) and Cypher 25 (2025.06 and later, gets every new feature). Statements marked "observed on 2026.11.0" were run against the official Community image.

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
Fits questions about connections: paths of variable depth, neighborhoods, permission inheritance, fraud rings, dependency and lineage graphs, recommendations from shared neighbors. A query should start from a few indexed nodes and expand.

Does not fit whole-graph aggregation as the main workload, blob or log storage, time-series ingestion, or record lookup with one or two fixed joins. Decide the edition early: Community has no existence, type or key constraints, no role-based access, no online backup, no clustering and one user database.

## Discover first
Read-only and cheap. The edition and the default Cypher version change which syntax is legal, so get them before writing a query.
```cypher
CALL dbms.components() YIELD name, versions, edition;
SHOW DATABASES YIELD name, currentStatus, defaultLanguage, store;
SHOW CONSTRAINTS YIELD name, type, labelsOrTypes, properties, ownedIndex;
SHOW INDEXES YIELD name, type, state, populationPercent, labelsOrTypes, properties, owningConstraint, readCount, lastRead;
SHOW SETTINGS YIELD name, value WHERE name IN ['db.query.default_language','db.transaction.timeout','db.lock.acquisition.timeout','db.memory.transaction.max'] RETURN name, value;
SHOW TRANSACTIONS;
```
`MATCH (n:Person) RETURN count(n)` and `MATCH ()-[r:FOLLOWS]->() RETURN count(r)` are answered from the count store. Not safe on a large production graph: property sampling without `LIMIT`, or a degree distribution over every node. Sample degree on a bounded set:
```cypher
MATCH (p:Person) WITH p LIMIT 1000
RETURN max(COUNT { (p)-[:FOLLOWS]->() }) AS max_out, avg(COUNT { (p)-[:FOLLOWS]->() }) AS avg_out;
```

## Data modeling and types
Nodes are entities, relationships are facts between two entities, properties describe either. Model from the questions:
- Make something a node when queries traverse through it or it has its own relationships. Keep it a property when it is only returned or filtered on an already matched node.
- Use specific relationship types (`PLACED`, `RETURNED`) rather than `RELATED {kind: 'placed'}`. Traversal filters by type before it reads properties.
- A relationship joins exactly two nodes. A fact with three or more participants (person, role, company, period) becomes an intermediate node.
- Store one direction. Traversal works both ways, so a mirrored copy only doubles writes and can diverge.

| Topic | Rule |
|---|---|
| Identifier | Store an application identifier with a uniqueness constraint. `elementId()` and `id()` are internal: Neo4j reuses internal IDs after deletes, and `elementId()` is guaranteed unique only within one transaction. |
| Money | There is no decimal type. Use INTEGER minor units plus a currency property. FLOAT is binary. INTEGER is signed 64-bit, overflow raises an error, and `5/2` is `2`. |
| Time | `ZONED DATETIME` for instants, `DATE` for calendar days, `LOCAL DATETIME` only when the zone is recorded elsewhere. Do not store ISO strings. |
| UUID | Native `UUID` value type from 2026.08 (Cypher 25). Earlier: STRING with one fixed case. |
| NULL and missing | The same thing: setting null removes the property. Maps are rejected as values. A misspelled property name returns no rows, not an error. `null = null` is null: use `IS NULL`. |
| Type mixing | Properties are untyped without an Enterprise type constraint. `1 = '1'` is false, so an identifier written as a number by one service and as a string by another creates two nodes. |
| Case | Text comparison, labels, types and property keys are case-sensitive. Store a normalized property (`email_lower`) and index that one. |

**Supernodes.** A node with a very large number of relationships (a country, a popular tag, a "system" user) makes each traversal through it expensive. Options, in order: start from the other side, filter on a more specific relationship type, split types by period or category (`:VISITED_2026_12`), fan out through intermediate nodes, or turn the value into a property when nobody traverses from it.

## Querying
Values go in parameters. This prevents injection and lets the plan cache work.
```python
records, summary, keys = driver.execute_query(
    "MATCH (p:Person {id: $id})-[:FOLLOWS]->(f) RETURN f.id AS id ORDER BY id LIMIT $n",
    id=person_id, n=50, database_="neo4j", routing_=RoutingControl.READ)
```
Always pass `database_`: without it the driver spends an extra round trip to find the home database.

Labels, types and property keys cannot be plain parameters (`MATCH (n:$label)` is a syntax error). Use dynamic syntax and still check the value against an allowlist, because a caller who chooses the label chooses what is read:
```cypher
MATCH (n:$($label) {id: $id}) RETURN n;             // 5.26+
MERGE (a)-[r:$($type)]->(b);                        // 5.26+
SET n[$key] = $value;                               // 5.24+
```
Planner support differs: 5.26 to 2025.07 uses no index and reads every node; 2025.08 to 2025.10 uses only the label and type lookup; 2025.11 and later can do exact seeks on range indexes. Check with `EXPLAIN`. For a small fixed set of labels, one static query per label is easier to plan and review. Backtick quoting without escaping is injectable.

### Upsert with MERGE
`MERGE` matches the whole pattern or creates the whole pattern. Two rules follow.
1. Merge nodes first, each on its key alone, then the relationship:
```cypher
MERGE (u:User {id: $uid}) ON CREATE SET u.created_at = datetime() SET u.name = $name
MERGE (g:Group {id: $gid})
MERGE (u)-[m:MEMBER_OF]->(g) ON CREATE SET m.since = date();
```
`MERGE (u:User {id: $uid, name: $name})` creates a second user when the name changes. `MERGE (u:User {id: $uid})-[:MEMBER_OF]->(g:Group {id: $gid})` creates duplicate nodes when only the relationship is missing.

2. Back every merged node key with a uniqueness constraint. Under concurrency `MERGE` alone guarantees that the node exists, not that it is unique. Observed on 2026.11.0: two overlapping transactions running the same `MERGE` left two nodes without the constraint and one node with it.
`MERGE` on a null key fails (22N31), so filter nulls in imports. Between two matched nodes, `MERGE` locks before creating, so concurrent merges of the same relationship do not duplicate it.

### Cartesian products
`MATCH (a:User), (b:Product)` with no relationship between them returns every combination. Connect the patterns, or split with `WITH` after reducing to one row. Two branches from one node multiply as well (`posts x comments`): count each in its own subquery.
```cypher
MATCH (u:User {id: $id})
RETURN u.name, COUNT { (u)-[:WROTE]->(:Post) } AS posts, COUNT { (u)-[:LIKED]->(:Comment) } AS likes;
```

### Variable-length paths
The number of paths grows with the degree to the power of the depth. Give an upper bound, name the type and direction, and filter inside the pattern so that pruning happens during expansion.
```cypher
MATCH (p:Person {id: $id}) ((a)-[r:KNOWS]->(b) WHERE r.active){1,3} (friend:Person)
RETURN DISTINCT friend.id LIMIT 100;

MATCH path = SHORTEST 1 (a:Station {id: $from})-[:LINK]-{1,30}(b:Station {id: $to})
RETURN [n IN nodes(path) | n.id];
```
A `WHERE` on the finished path filters after expansion. `DISTINCT` on the end node lets the planner choose a pruning expansion; returning the path forces full enumeration. By default a relationship appears at most once per match, so cycles terminate; `REPEATABLE ELEMENTS` removes that protection and requires an upper bound.

### Pagination and batch writes
`SKIP` reads and discards. Page by an indexed unique key. Write by sending a list, not one query per row. For jobs beyond thousands of rows the server can commit in batches (1000 rows by default).
```cypher
MATCH (p:Person) WHERE p.id > $after RETURN p.id, p.name ORDER BY p.id LIMIT $n;

UNWIND $rows AS row
MERGE (p:Person {id: row.id}) SET p += row.props;

MATCH (n:Event) WHERE n.at < $cutoff
CALL (n) { DETACH DELETE n } IN TRANSACTIONS OF 5000 ROWS ON ERROR RETRY FOR 10 SECONDS THEN FAIL;
```
`CALL { } IN TRANSACTIONS` needs an implicit transaction (`session.run`, or `:auto` in Browser). It cannot run inside `execute_write` or `execute_query`. Batches already committed stay committed when a later one fails, so the job must be restartable. `ON ERROR RETRY` needs 2025.03 or later.

Other traps: `DELETE` of a node that still has relationships fails, `DETACH DELETE` removes them all in one transaction (large for a supernode); `SET n = $map` replaces all properties while `SET n += $map` merges; a `MATCH` with no result stops the rest of the query silently, use `OPTIONAL MATCH` when the row must survive.

## Indexing
```cypher
CREATE CONSTRAINT user_id IF NOT EXISTS FOR (u:User) REQUIRE u.id IS UNIQUE;
CREATE INDEX order_status_date IF NOT EXISTS FOR (o:Order) ON (o.status, o.placed_at);
CREATE TEXT INDEX person_name_text IF NOT EXISTS FOR (p:Person) ON (p.name);
CREATE FULLTEXT INDEX article_ft IF NOT EXISTS FOR (a:Article) ON EACH [a.title, a.body];
```
| Type | Use |
|---|---|
| Range (default) | Equality, `IN`, ranges, `STARTS WITH`, existence, `ORDER BY`. Composite supported |
| Text | `CONTAINS`, `ENDS WITH`. When a range index exists too, the planner uses text only for these two |
| Full-text, vector, point | Scored text search, approximate nearest neighbor, spatial. Full-text and vector are never used by an ordinary `WHERE` |
| Token lookup | Labels and types. Present by default: do not drop |

- The index finds the starting nodes only. After that, cost depends on relationships, so indexing a node that is always reached by traversal does not help.
- An index belongs to a label or type: `MATCH (n {id: $id})` without a label reads every node. Indexes do not store nulls.
- A composite index needs predicates from the left: equality first, then one range.
- A function on the property (`toLower(p.email)`, `toString(p.id)`) disables the index. Observed on 2026.11.0: the same lookup became a label scan plus filter.
- A uniqueness constraint creates its own range index. Do not add a second one. The constraint ignores nodes that lack the property; only an Enterprise key constraint requires presence.
- In Cypher 25, query vector indexes with the `SEARCH` clause (2026.01). The `db.index.vector.query*` procedures are deprecated since 2026.04. A `WHERE` outside `SEARCH` filters afterwards and can return fewer rows than `LIMIT`.

## Consistency and transactions
Transactions are ACID. The default isolation is read committed, with no snapshot across a query: non-repeatable reads, lost updates, and missing or double reads during an index scan are all possible.

`SET n.x = n.x + 1` is safe, because the write lock is taken when the statement reads the property directly. Reading into a variable first is not. Take the lock before the read:
```cypher
MATCH (a:Account {id: $id}) SET a._lock = true REMOVE a._lock
WITH a WHERE a.balance >= $amount
SET a.balance = a.balance - $amount RETURN a.balance;
```
No returned row means the condition failed. A version property compared in the same locked statement also works for edits across requests.

- Creating or deleting a relationship locks both end nodes while they are sparse. From about 50 relationships a node is dense and concurrent relationship writes no longer exclude each other (in block format this is decided per relationship type).
- `db.lock.acquisition.timeout` and `db.transaction.timeout` default to 0, meaning no limit. Set both.
- `MERGE` takes locks out of order and causes more deadlocks than `CREATE`. Sort batches by key, and group relationship writes so that two workers do not share end nodes.
- A deadlock raises `Neo.TransientError.Transaction.DeadlockDetected` (GQLSTATUS `50N05`). Retry the whole transaction, with backoff.

| Driver API (Python names) | Retries | Use |
|---|---|---|
| `driver.execute_query(...)` | Yes | One query per transaction |
| `session.execute_read(fn)` / `execute_write(fn)` | Yes | Several queries in one transaction |
| `session.begin_transaction()` | No | Transaction spread over functions; the caller retries |
| `session.run(...)` | No general retry | `CALL { } IN TRANSACTIONS`, `LOAD CSV` jobs |

A managed transaction function can run more than once: keep HTTP calls, emails and counters outside, consume the result inside, and never return the `Result` object.

### Reads in a cluster (Enterprise)
One elected writer per database commits after a majority of primaries confirm. Secondaries replicate asynchronously. A read on another member may miss a committed write unless the request carries the bookmark of that write.
- Within one session the driver chains bookmarks. `execute_query` calls on one driver share a bookmark manager.
- Between two sessions, services or HTTP requests, pass `session.last_bookmarks()` and open the next session with `bookmarks=`. This is what makes a read after a redirect reliable. The server waits until it has caught up, so omit bookmarks when staleness is acceptable.
- Routing follows the declared access mode, not the query text. The session default is write, so undeclared reads all go to the writer. A write declared as a read fails.

## Performance
`EXPLAIN` plans without running. **`PROFILE` executes the query, including its writes**: profile a write on a copy, or inside a transaction that you roll back. `cypher-shell` prints the operator table only with `--format verbose`.

| In the plan | Meaning |
|---|---|
| `AllNodesScan` | Label missing, or dynamic label on an old version |
| `NodeByLabelScan` + `Filter` | Missing index, type mismatch, or a function on the property |
| `CartesianProduct` | Disconnected patterns. Acceptable when each side has one row |
| `Eager` | The plan materializes all rows at that point to keep reads and writes separate |
| `Expand(All)` with far more rows than the result | High degree or wrong starting side |
| `VarLengthExpand(All)` | Enumerates all paths; look for the pruning variant |

- Compare total db hits and rows per operator, not only time: the first run also measures a cold page cache.
- `Eager` inside an import breaks the assumption that memory stays constant, and with `CALL { } IN TRANSACTIONS` it can hold the complete input before the first commit. The usual cause is one query that reads and writes the same label or type. Split it into passes: all nodes of one label, then the next label, then relationships with `MATCH` + `MATCH` + `MERGE`. More specific labels also remove it.
- Memory: the page cache should hold the store and indexes, the heap holds transaction state. `neo4j-admin server memory-recommendation` gives a starting point. Transaction memory for the server defaults to 70% of heap; there is no default per transaction.
- Community runs the slotted runtime. Enterprise defaults to pipelined and offers `CYPHER runtime = parallel` for analytical reads. Do not extrapolate timings between editions.

## Schema change and operations
- `CREATE INDEX` returns before the index is ready. It populates in the background and is unused until `ONLINE`. Wait with `CALL db.awaitIndexes(300)` in a migration.
- `CREATE CONSTRAINT` validates existing data first and fails on violations. It can take a while, so run it off peak. Look for duplicates before:
```cypher
MATCH (u:User) WITH u.id AS id, count(*) AS c WHERE id IS NOT NULL AND c > 1 RETURN id, c LIMIT 20;
```
- Schema commands and data writes cannot share a transaction. Make each migration step idempotent with `IF NOT EXISTS` and record applied versions.
- Renaming a label, type or property is a data migration: write both, backfill with `CALL { } IN TRANSACTIONS`, switch reads, remove the old one. A relationship type cannot be changed in place: create the new relationship and delete the old one.
- Backup: Community has `neo4j-admin database dump neo4j --to-path=/backups`, with the database stopped, and `neo4j-admin database load`. Enterprise adds online `neo4j-admin database backup` and `restore`. A dump does not contain users and roles.
- Upgrade: go through each LTS on the way (4.4, then 5.26, then calendar versions). Breaking changes are concentrated in the release right after an LTS. Take a backup first. Pin the Cypher version before the upgrade (`CYPHER 5 ...` per query or the database default) and move to 25 query by query.
- Connections: create one driver per process and share it, since it owns the pool. Sessions are cheap and not thread-safe. Set a transaction timeout per call (`unit_of_work(timeout=...)` or `Query(..., timeout=...)`).
- Community gives each user full access, so authorization is the application's job. Enterprise has roles with privileges per label, type and property. Isolation per tenant is strongest with one database each; a tenant property needs a filter in each query and gives no protection when one is forgotten.
- Restrict `LOAD CSV` and APOC procedures that reach the network or files: they run with the server's access. Use `neo4j+s://` outside localhost.

## Limits
| Limit | Value (vendor documented) |
|---|---|
| Nodes, block format | 2^35 in Community, 2^48 in Enterprise |
| Relationships, block format | 2^35 in Community, no defined bound in Enterprise |
| Index key | Range about 8 kB, text about 32 kB; a transaction that exceeds it fails |

## Version-dependent features
| Feature | Since/changed in | Note |
|---|---|---|
| Key, existence and property type constraints | Both lines | **Enterprise only**; Community rejects them with 51N27 |
| RBAC, LDAP, online backup, clustering, extra databases, CDC, Prometheus endpoint | Both lines | **Enterprise only** |
| `SHORTEST` path selectors; concurrent `CALL { } IN TRANSACTIONS` | 5.21 | Older: `shortestPath()` |
| `CALL (x) { }` with a scope clause | 5.23 | Replaces the importing `WITH` |
| Dynamic labels and types in `MATCH`, `CREATE`, `MERGE` | 5.26 | Index use arrived in 2025.11 |
| Cypher 25; `LET`, `FILTER`, `NEXT`, `REPEATABLE ELEMENTS` | 2025.06 | Not in 5.26. Rejects `SET n = r`; use `properties(r)` |
| `VECTOR` value type; `SEARCH` with a vector index | 2025.10; 2026.01 | Cypher 25. Full-text `SEARCH` from 2026.09 |
| Cypher 25 as default for new databases | 2026.02 | Set in the shipped `neo4j.conf`. Existing databases keep theirs, and a missing setting means Cypher 5 |
| Block format default in Community | 2026.11 | New databases only. `high_limit` is in its last LTS cycle |

Choose the language explicitly when a query depends on it: `CYPHER 25 MATCH ...`, or `ALTER DATABASE x SET DEFAULT LANGUAGE CYPHER 25`.

## Common mistakes
- `MERGE` without a uniqueness constraint -> duplicate nodes under concurrency -> create the constraint before the first write.
- `MERGE` on a full path or with mutable properties -> duplicates when one part differs -> merge keys first, then the relationship, then `SET`.
- Enterprise constraints designed for a Community server -> migration fails with 51N27 -> check the edition first and validate presence in the application.
- `[:KNOWS*]` without an upper bound -> memory exhausted or no answer -> bound the depth, name type and direction.
- `elementId()` stored in another system -> points to a different node after a delete -> application identifier.
- Read after write from another session on a cluster -> stale result -> pass the bookmark.
- Nodes and relationships imported in a single `LOAD CSV` query -> `Eager` loads the file in memory -> separate passes.

## Validation
1. `EXPLAIN` each query: an index seek at the start, no `AllNodesScan`, no unexpected `CartesianProduct` or `Eager`.
2. `PROFILE` reads with the highest-degree node and the deepest allowed path, not with an average one.
3. Run two overlapping transactions with the same `MERGE` key and count nodes: the answer must be 1.
4. Force a deadlock in a test (two transactions updating A and B in opposite order) and confirm that the retry completes once, with no repeated side effect.
5. Run the suite on the production edition and Cypher version, and confirm `state = 'ONLINE'` for each index.
6. Restore the latest backup into a separate server and compare node and relationship counts per label.

## Sources
- [Release notes](https://neo4j.com/release-notes/database/)
- [Editions and features](https://neo4j.com/docs/operations-manual/current/introduction/)
- [Upgrade and LTS policy](https://neo4j.com/docs/upgrade-migration-guide/current/)
- [Cypher additions, deprecations, removals](https://neo4j.com/docs/cypher-manual/current/deprecations-additions-removals-compatibility/)
- [MERGE](https://neo4j.com/docs/cypher-manual/current/clauses/merge/)
- [MATCH and dynamic labels](https://neo4j.com/docs/cypher-manual/current/clauses/match/)
- [Cypher injection](https://neo4j.com/docs/cypher-manual/current/appendix/cypher-injection/)
- [Variable-length paths](https://neo4j.com/docs/cypher-manual/current/patterns/variable-length-paths/)
- [SEARCH clause](https://neo4j.com/docs/cypher-manual/current/clauses/search/)
- [Concurrent data access and locks](https://neo4j.com/docs/operations-manual/current/database-internals/concurrent-data-access/)
- [Store formats and limits](https://neo4j.com/docs/operations-manual/current/database-internals/store-formats/)
- [Index configuration and key sizes](https://neo4j.com/docs/operations-manual/current/performance/index-configuration/)
- [Python driver transactions](https://neo4j.com/docs/python-manual/current/transactions/)
- [Python driver bookmarks](https://neo4j.com/docs/python-manual/current/bookmarks/)
