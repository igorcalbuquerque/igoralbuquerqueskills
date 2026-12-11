# Persistence patterns

Follow the architecture that exists. Introduce a pattern only when you can name the problem it solves in this codebase. Two ways of doing the same thing are worse than one imperfect way.

## Discover the house style first
Find how the project opens connections, starts transactions, maps rows, names methods, reports "not found", and tests persistence. Copy that. Look for: the unit that calls commit, base repositories, dependency injection of sessions, error types, migration tool, fixtures. If a requested change contradicts the style, say so before diverging.

## When each pattern earns its place

| Pattern | Use when | Avoid when | Typical defect |
|---|---|---|---|
| **Repository** | the domain needs collection-like access, or tests need a seam | a simple CRUD screen over an ORM that is already that abstraction | leaks ORM types or lazy loading, generic `find(criteria)` that hides unindexed queries |
| **Unit of Work** | one use case changes several aggregates atomically | the ORM session already is one | repositories that commit on their own |
| **Data Mapper** | domain rules are rich and the schema differs from the domain | tables and objects are the same thing | mapping loses NULL, precision or time zone |
| **Active Record** | simple domain, framework convention | complex invariants across objects | rules only in callbacks, skipped by bulk updates |
| **Query Object / read model** | reads have another shape than writes: lists, reports, search | a lookup by id | reads routed through aggregates, causing N+1 |
| **Specification** | many combinable business filters, reused in memory and in SQL | two or three fixed filters | translation that fetches everything and filters in memory |
| **Adapter (port)** | storage is really replaced or faked, or several exist | one database, speculative portability | lowest common denominator, so engine features go unused |
| **CQRS with separate stores** | read and write loads or shapes diverge measurably | to "scale" a small application | staleness that nobody specified |

## Repository contract
- Speaks in domain terms and returns domain objects or read records. Never open cursors or lazily loading entities outside the transaction.
- Methods state cardinality: `get` fails if absent, `find` returns an optional, `list` is always bounded and ordered.
- Accepts the transaction, session or connection from the caller. Does not commit, unless the project's convention says so.
- Translates expected database errors into domain errors by **error code or constraint name**, never by message text. Lets unexpected errors through with their cause.
- Saving an aggregate saves its children too: inserted, updated **and removed**.
- Contains no business decisions. "May this order be cancelled?" belongs to the domain. "Set to cancelled only if still open" is a concurrency condition and belongs here.
- Reports zero affected rows. An update that matched nothing is an outcome the caller must see.

## Unit of Work and transaction scope
Begin in the application service, commit once, roll back on any exception. Beware of framework defaults: autocommit, a transaction per request that stays open during rendering, annotations ignored on internal calls, rollback only for some exception types, async contexts that share a session between tasks.

## Optimistic concurrency in a repository
```sql
UPDATE orders SET status = :status, version = version + 1
WHERE id = :id AND version = :expected_version
```
Zero rows means changed or deleted by someone else: raise the project's conflict error. The version must travel with the object to the client and back. Reading the version again just before writing defeats the purpose.

## Mapping details that cause defects
- Decimal to decimal, never through float, including in JSON serialization.
- Timestamps with zone in, with zone out. Reject naive values at the boundary.
- Unknown enum values from newer writers must not crash old readers during a rolling deploy.
- NULL against default: do not turn NULL into 0 or an empty string in the mapper.
- Database-generated values (id, version, defaults, triggers) must be read back, with `RETURNING` or equivalent.

## Review checklist
- [ ] No query built from strings, none inside a loop over results
- [ ] Every list is bounded and deterministic
- [ ] Transaction boundary is explicit and in one place
- [ ] Conflict, not-found and constraint errors are distinguishable by callers
- [ ] Connections are released on every path
- [ ] Persistence tests run against the real engine

## Sources
- [Fowler, catalog of patterns of enterprise application architecture](https://martinfowler.com/eaaCatalog/)
- [Fowler: CQRS](https://martinfowler.com/bliki/CQRS.html)
- [Microsoft: designing the infrastructure persistence layer](https://learn.microsoft.com/en-us/dotnet/architecture/microservices/microservice-ddd-cqrs-patterns/infrastructure-persistence-layer-design)
- [SQLAlchemy: session basics](https://docs.sqlalchemy.org/en/20/orm/session_basics.html)
