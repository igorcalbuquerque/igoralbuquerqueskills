# Data modeling

How to get from a requirement to a model, for any paradigm. Type traps per engine are in the engine files.

## Conceptual: facts before tables
1. List the entities, the events that change them, and the questions the application asks. Take names from the domain and the existing code. Never invent a table, field or relationship that neither the code, the schema nor the user mentions: ask, or state the assumption.
2. For each relationship record both cardinalities and whether each side is optional. "One" today is often "many over time" (address, price, plan, owner): ask if history matters.
3. Write each invariant as a testable sentence: "an invoice total equals the sum of its lines", "a room has no two overlapping confirmed bookings". Note its scope: one row, one aggregate, or many rows. Scope decides what can enforce it.
4. Mark what is a **snapshot** (price when ordered) and what is a **reference** (current price). Copying a snapshot is not denormalization. Following a reference where a snapshot was meant rewrites history.

## Logical: keys and dependencies
- Find natural keys even when a surrogate is the primary key, and declare them unique. A surrogate without the natural unique constraint permits duplicates silently.
- Normalize by asking of each column: does it depend on the key, the whole key, and nothing else? Third normal form is the default for transactional writes. Departures need a named read and a refresh mechanism, see [modeling choices](../decisions/modeling-choices.md).
- A nullable column that is meaningful only for some `type` values signals subtypes. A set of booleans that cannot all be true signals one status column.
- Many-to-many needs its own relation with a composite unique key, and usually attributes of its own (role, since when).
- Entity-attribute-value tables give up types, constraints and statistics. Use a JSON column for truly open attributes and real columns for anything filtered, joined or constrained.
- A polymorphic reference (`target_type`, `target_id`) cannot have a foreign key. Prefer one nullable foreign key per target plus a check that exactly one is set.

## Physical: types that prevent bugs

| Meaning | Use | Why |
|---|---|---|
| Money | exact decimal with explicit scale, or integer minor units, **plus a currency column** | Binary floating point cannot represent 0.10. Minor units vary: JPY 0, KWD 3 digits |
| Rates and unit prices | more scale than the currency | Rounding each line and rounding the total give different sums. Fix the rule with the business |
| Instant | UTC-based timestamp type | A wall-clock value without zone is ambiguous twice a year |
| Future local event | local date and time plus IANA zone name | Zone rules change, so a precomputed UTC instant can become wrong |
| Calendar date | date | A birthday converted through UTC moves by a day |
| Duration or period | half-open `[start, end)` | Adjacent periods neither overlap nor leave a gap |
| Identifier from outside | text | Leading zeros, letters and length changes |
| Surrogate key | 64-bit integer or time-ordered UUID | 32-bit keys run out. Random UUIDs scatter inserts in clustered and B-tree indexes |
| Status | constrained text or lookup table | Native enums are harder to change on some engines |

## NULL and missing values
- NULL means unknown or not applicable. If both occur, they need different representations.
- Comparisons with NULL yield unknown, which `WHERE` treats as false and `CHECK` treats as **pass**. `NOT IN` with a NULL in the list matches nothing.
- Aggregates skip NULL: `avg(x)` divides by the non-NULL count, and `sum` over no rows is NULL, not 0.
- Unique constraints treat NULLs differently per engine. Check the engine file before relying on a nullable unique column.
- In document stores null, absent and empty are three states that filters and indexes treat differently.

## Temporal and deletion design
- Soft delete changes every query, every unique constraint (make it partial or include the deletion marker) and every foreign key. Choose it for undo or audit, not by habit. An archive table or history table is often simpler.
- Retention and erasure duties apply to copies too: backups, caches, search indexes, analytics.
- For history, decide between valid time (when true in the world) and recorded time (when the database learned it). Corrections need both.

## Design checklist
- [ ] Each invariant has an owner: constraint, single-statement condition, transaction, or documented reconciliation
- [ ] Natural keys are unique, relationships are constrained where the engine can
- [ ] Every list read has a deterministic order available
- [ ] Growth per table or partition is estimated for two years, with the arithmetic shown
- [ ] The tenant key is part of every tenant-owned key and unique constraint
- [ ] Sensitive fields are identified with their retention and access rule

## Sources
- [PostgreSQL: constraints](https://www.postgresql.org/docs/current/ddl-constraints.html)
- [PostgreSQL: aggregate functions](https://www.postgresql.org/docs/current/functions-aggregate.html)
- [IANA time zone database: theory](https://data.iana.org/time-zones/theory.html)
- [RFC 9562: UUID version 7](https://www.rfc-editor.org/rfc/rfc9562.html)
- [Codd, A relational model of data for large shared data banks](https://www.seas.upenn.edu/~zives/03f/cis550/codd.pdf)
