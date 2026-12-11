# Drivers, micro-ORMs and ORMs

The selection framework is in [access choices](../decisions/access-choices.md). This file is about using each one safely.

## Native drivers
- Use the driver's parameters and its identifier helper. Know its placeholder style: `%s` in psycopg is a bind marker, not Python formatting.
- Know the autocommit default. Some drivers open a transaction on the first statement and keep it open after a plain `SELECT`.
- Stream large results with a server-side cursor or batches. Many drivers load the full result into memory by default.
- Server-side prepared statements may conflict with transaction-mode poolers. Check the pooler's support before disabling them.
- Batch with the driver's real batch feature (pipeline, array binding, `COPY`, bulk copy). Some `executemany` implementations send one round trip per row.

## Micro-ORMs and query builders
Good when SQL should stay visible and mapping should not be written by hand. Check that raw fragments are bound, that list expansion is safe and bounded, that column-to-field mapping fails loudly on a missing column, and how multi-mapping deals with duplicated parents.

## ORMs: where they surprise

| Topic | Problem | Practice |
|---|---|---|
| Lazy loading | one query per access, or failure after the session closed | declare loading per query. In tests make lazy loading raise |
| Eager join of collections | row multiplication, wrong pagination | separate query by key set ("select in" loading) for collections, join for to-one |
| Dirty checking | unexpected writes, whole-row updates that overwrite concurrent changes | load what you change, use a version column |
| Flush order and autoflush | constraint errors far from their cause | flush explicitly where an error must be translated |
| Bulk update and delete | bypasses session state, callbacks, version columns and soft-delete filters | treat as plain SQL, then expire the session |
| Identity map | repeated reads return the old object | refresh, or lock and repopulate, when current state is needed |
| Migration autogeneration | a rename becomes drop plus add, locks are ignored | review the SQL and run `check_migration.py` |
| Default types | float for decimals, timestamps without zone, unbounded or 255-character strings | state the column types |
| `create_all` / auto-sync | schema drift, data loss | migrations only, outside tests |

- Look at the SQL that is emitted for any query that matters, and at the number of statements per request.
- Drop to SQL for reports, window functions, upserts, locking clauses and bulk work. Do it inside the same session or transaction.
- A session or entity manager is a single-threaded unit. Do not share it across threads or concurrent tasks.

## Database-specific APIs
Non-relational clients are not small SQL drivers. Use their own constructs (conditional expressions, update operators, sessions with retry helpers, bookmarks, pipelines), and do not wrap them in a generic CRUD layer that hides partition keys, consistency settings or cost.

## Error handling
- Classify by SQLSTATE or vendor code: transient (retry the transaction), constraint (translate to a domain error), programming (fail loudly), connection (unknown outcome if during commit).
- Log the code, constraint name and query shape. Do not log parameter values that may be sensitive.
- Cancel the statement on the server when the request is cancelled. Closing the socket does not always stop the query.

## Sources
- [psycopg 3: passing parameters](https://www.psycopg.org/psycopg3/docs/basic/params.html)
- [SQLAlchemy: relationship loading techniques](https://docs.sqlalchemy.org/en/20/orm/queryguide/relationships.html)
- [Hibernate ORM user guide](https://docs.jboss.org/hibernate/orm/current/userguide/html_single/Hibernate_User_Guide.html)
- [EF Core: efficient querying](https://learn.microsoft.com/en-us/ef/core/performance/efficient-querying)
- [Django: database access optimization](https://docs.djangoproject.com/en/stable/topics/db/optimization/)
