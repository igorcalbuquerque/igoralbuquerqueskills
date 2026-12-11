# Graph databases

## Model and strengths
This file covers property graphs: nodes with labels, directed and typed relationships, and properties on both. RDF triple stores are a different model with other query languages and are not covered here.

A relationship is stored, not computed. Expanding from a node follows its relationships, so the cost depends on how many are touched, not on the size of the graph. That is the advantage over self-joins when the depth is three or more, or not known in advance. With one or two fixed hops and a good index, a relational join performs the same job.

The second strength is the language: paths, cycles, reachability and "connected through any of these" are direct to write and to review.

## Limitations
- The advantage disappears for questions that start everywhere. Totals and group-bys over all nodes belong in an analytical engine.
- Degree is the cost driver. One node with a million relationships breaks an estimate that was correct for the rest.
- Declarative constraints are fewer than in relational engines. Cardinality rules ("one owner per account") have no general equivalent, and some constraints exist only in commercial editions.
- Cutting a connected graph over machines adds network hops to a traversal. Most deployments scale reads with replicas and keep one writer per database.
- Skills, drivers and reporting tools are less common than for SQL. Count that cost.

## Consistency guarantees

| Scope | Typical guarantee |
| --- | --- |
| One transaction | Atomic over any number of nodes and relationships |
| Isolation | Often read committed. One traversal can see changes committed while it runs |
| Create if absent | Existence, not uniqueness, unless a uniqueness constraint backs the key |
| Relationship without end node | Impossible. Deleting a connected node needs the explicit removal of its relationships |
| Read from a replica | May be stale unless the client passes a causal token (bookmark) |

Writing a relationship locks its end nodes, so contention appears where the graph is dense, not where the same record is edited.

## Access patterns that fit
- Expansion from a known node with a bounded depth: friends of friends, dependencies of a component.
- Path questions: is there a route, what is the shortest, which permission chain grants this access.
- Patterns: accounts that share a device and a card, cycles of transfers, common neighbors for recommendations.
- Impact and lineage: everything downstream of a changed table or supplier.
- Domains where relationship types grow often and each has its own attributes.

## Access patterns that do not fit
- CRUD on records read by identifier.
- Large scans, dashboards and time-series aggregation.
- High-rate appends where relationships are never traversed.
- Global algorithms (centrality, communities) on the transactional server. Use a projection in an analytics library, off the serving path.
- Free-text or vector search alone. It is useful for finding start nodes, not as the reason for a graph.

## Design procedure
1. Write the questions as sentences: "which **users** can reach **document** D through **group membership**?" Nouns are candidate nodes, verbs are candidate relationships.
2. Compare with the alternative. If the questions have at most two fixed hops, write them in SQL first. A recursive CTE is often enough.
3. For each question name the start node and the property that finds it. That property gets a uniqueness constraint or an index. A question without a selective start is a scan.
4. Choose node, relationship or property:

| Situation | Model as |
| --- | --- |
| Traversed through, or shared by many entities | Node |
| Fact between exactly two entities, with its own attributes | Relationship with properties |
| Fact among three or more, or a fact that others refer to | Intermediate node (`Employment`, `Order`) |
| Read only after the node is found | Property |
| Small fixed set used to narrow most matches | Label |

5. Name relationship types specifically and choose one direction. Generic `RELATED_TO` with a `kind` property forces a read of each one.
6. Estimate the degree for each type: median, 99th percentile and maximum after two years. Multiply along each path to obtain the rows touched. If the maximum is far above the rest, choose a split now (by period, by category, or by intermediate nodes).
7. Give each path a maximum depth that the business can explain.
8. Decide history. A relationship is either current state (delete and recreate) or a fact with `from` and `to`. If it is a fact, every traversal filters by time.
9. Define the key of each node type and write the constraint before the first import. Check which constraints the edition supports.
10. Decide the authority. If the graph is derived from another database, define sync, deletes, reconciliation and a full rebuild.

Worked estimate: 50 follows per person and depth 3 gives 50 x 50 x 50 = 125,000 relationships. One account with 2 million followers on the path changes that to millions. Limit the depth, the direction, or the types before adding hardware.

## Failure modes
- **Tables as nodes**: join tables become nodes without reason and each question doubles its hops.
- **Supernode**: a country, a default tag or a system user connects everything to everything. Shortest paths go through it and mean nothing.
- **Unbounded traversal**: fine on test data, exhausts memory on the connected production graph.
- **Duplicate nodes**: concurrent create-if-absent without a constraint. Traversals then return partial neighborhoods and nobody sees an error.
- **Cartesian product**: two disconnected patterns in one query multiply.
- **Internal identifier as key**: the engine reuses it after a delete and an external reference points to another node.
- **Deadlocks on import**: parallel workers write relationships to the same popular nodes in different order.
- **Paths returned when nodes were needed**: the engine enumerates each path instead of visiting each node once.
- **Permission by path, filter forgotten**: a new relationship type opens an access route that nobody reviewed. List allowed types explicitly.

## Validation
- Generate data with a realistic skewed degree distribution. Uniform random graphs hide the failures above.
- Profile each question from the highest-degree start node and read rows per operator, not only time.
- Count duplicates per key, orphan nodes and relationships with unexpected end labels, on a schedule.
- Test paths with a cycle, with no route, and with start equal to end.
- Run concurrent create-if-absent and confirm one node.
- Compare with a SQL version of the same question on the same data, at least once. Keep the graph only if the difference matters.
- If the graph is derived, rebuild it from the source and compare counts per label and type.

## Engines covered
- [Neo4j](../engines/neo4j.md): native property graph with Cypher. Community is single-node with uniqueness constraints only; Enterprise adds clustering, online backup, roles, and existence, type and key constraints.
- [PostgreSQL](../engines/postgresql.md) with recursive CTEs is the first alternative for shallow hierarchies in data that is already relational.

## Sources
- [Neo4j: variable-length paths](https://neo4j.com/docs/cypher-manual/current/patterns/variable-length-paths/)
- [Neo4j: shortest paths](https://neo4j.com/docs/cypher-manual/current/patterns/shortest-paths/)
- [Neo4j: constraints](https://neo4j.com/docs/cypher-manual/current/schema/constraints/)
- [Neo4j: concurrent data access](https://neo4j.com/docs/operations-manual/current/database-internals/concurrent-data-access/)
- [Neo4j: clustering](https://neo4j.com/docs/operations-manual/current/clustering/introduction/)
- [Neo4j: data modeling tips](https://neo4j.com/docs/getting-started/data-modeling/modeling-tips/)
