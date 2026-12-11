# Modeling choices: normalization, embedding, where invariants live

## Normalization versus denormalization

| Criterion | Normalize | Denormalize |
|---|---|---|
| Write frequency of the repeated fact | high | low or never |
| Read path | varied | one hot, measured read |
| Tolerance to disagreement | none | stated, in time |
| Meaning | current value | value at the time of an event |

**Normalize** by default for transactional data. **Denormalize** when a named read misses its goal after indexing, and the refresh mechanism is chosen: generated column, trigger, materialized view, outbox consumer, or scheduled rebuild. Columnar engines favour wide tables more, though dictionary-encoded joins to small dimensions are fine.

- **Trade-offs**: normalized writes touch one place, while reads join. Denormalized reads are direct, while writes fan out, lock more, and can be missed.
- **Failure modes**: a counter updated in application code drifts; a copied name without an owner; a snapshot "corrected" to the current value, which falsifies history.
- **Validate**: a reconciliation query that compares the copy with its source and must return zero rows, plus the measured read before and after.

## Embedded versus referenced documents

| Criterion | Embed | Reference |
|---|---|---|
| Growth | bounded by a business rule | unbounded or unknown |
| Read together | nearly always | sometimes |
| Changed together | yes, needs atomicity | independently, or by many writers |
| Shared by several parents | no | yes |
| Separate access rules | no | yes |

**Embed** if every row points left. **Reference** if growth points right, whatever the others say. **Hybrid**: embed a bounded subset (last 5 comments, or a snapshot of name and price), and keep the full set in its own collection.

- **Trade-offs**: embedding gives atomic writes and single reads, and rewrites the parent on each change. References give independent growth, and need a second query and their own integrity rules.
- **Failure modes**: the array that reaches the document limit for the largest customer only; contention on a popular parent; orphans after deleting a parent; the subset and the full set disagreeing.
- **Validate**: compute document size at the 99.9th percentile and after two years. Race concurrent updates on one parent. Run an orphan query.

## Database-enforced versus application-enforced invariants

| Scope of the rule | Mechanism |
|---|---|
| One row | type, NOT NULL, CHECK |
| Same key must be unique | unique constraint, partial unique index, unique guard item |
| Reference exists, same tenant | composite foreign key |
| Ranges must not overlap | exclusion or temporal constraint where available, otherwise lock the parent |
| Sum or count over rows | conditional update of a guarded total, or lock the parent, or serializable |
| Transition allowed | conditional update on the current state |
| Needs external data, or is a warning only | application |
| Spans stores | saga plus reconciliation |

**Database** when the rule can be stated as a constraint and a violation is never acceptable: it covers every writer, including scripts and future services. **Application** for rules that need context, change often, or must give rich messages. **Both** is normal: the application for the message, the database for the guarantee.

- **Trade-offs**: constraints cost some write time and need care in migrations. Application rules are flexible, and race unless combined with a lock or a conditional write. Triggers and procedures hide logic from reviewers, so use them for integrity, not for business processes.
- **Failure modes**: check-then-insert for uniqueness; a constraint declared but **not enforced** by the engine (several analytical engines only record it) or added as not valid and never validated; a trigger that a bulk path skips.
- **Validate**: try to violate the rule with raw SQL, from two sessions at once, and through the bulk path. Query for existing violations.

## Sources
- [MongoDB: embedded data versus references](https://www.mongodb.com/docs/manual/data-modeling/concepts/embedding-vs-references/)
- [PostgreSQL: constraints](https://www.postgresql.org/docs/current/ddl-constraints.html)
- [BigQuery: primary and foreign keys](https://docs.cloud.google.com/bigquery/docs/primary-foreign-keys)
- [Fowler: reporting database](https://martinfowler.com/bliki/ReportingDatabase.html)
