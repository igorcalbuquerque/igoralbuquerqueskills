# Migrations and legacy modernization

A migration must be safe for the **data**, for **concurrent traffic**, and for **both application versions** that run during the deploy.

## Contents
- [Before writing](#before-writing)
- [Expand, migrate, contract](#expand-migrate-contract)
- [Locks and duration](#locks-and-duration)
- [Keeping old writers correct](#keeping-old-writers-correct)
- [Rollback](#rollback)
- [Legacy modernization](#legacy-modernization)
- [Validation](#validation)
- [Sources](#sources)

## Before writing
- Read the project's migration tool and its transaction behaviour. Never edit a migration that was already applied anywhere.
- Find table size, write rate, longest usual transaction, replicas, and how long old and new code overlap.
- Check that existing data satisfies the new rule **before** adding it: NULLs, duplicates, orphans, out-of-range values. What to do with violations is a business decision: report them, do not delete or "fix" them silently.
- Run `uv run scripts/check_migration.py --engine <engine> --engine-version <v> <files>`, with `--wrapped` if the tool uses one transaction per file.

## Expand, migrate, contract

| Step | Deploy | Example: new required column |
|---|---|---|
| 1 Expand | schema, compatible with old code | add it nullable, without a constraint old code would violate |
| 2 Dual write | new code, or a trigger | every new row has the value |
| 3 Backfill | batched job | old rows get the value, in committed ranges |
| 4 Verify | read-only query | count of missing or different = 0 |
| 5 Enforce | constraint, added without a long scan under lock | not valid, then validate |
| 6 Switch reads | new code | old column no longer read |
| 7 Contract | later release | drop the old column or trigger, after a backup and usage check |

Never in one step: rename, type change, splitting a table, dropping something the running version still names. ORMs that list all columns fail as soon as a column disappears.

## Locks and duration
- The lock's **strength** and its **duration** are separate problems. A metadata-only change still needs the strong lock for an instant, waits behind long transactions, and meanwhile blocks everyone who arrives after it. Set a short lock timeout and retry.
- Backfill and constraint validation never belong in the same transaction as the DDL that needs a strong lock.
- Build indexes online and check that they are valid afterwards.
- Engines whose DDL commits implicitly leave a half-applied file after an error. Use one DDL statement per migration, or make each re-runnable.
- `IF NOT EXISTS` makes a script re-runnable, but accepts an object with the same name and another definition, or an invalid index.

## Keeping old writers correct
Between expand and contract, the old version writes rows that ignore the new column. Options: a default, if one value is right for all. A trigger that derives the value, if it depends on the row. A second backfill after the old version is gone, if nobody needs the value earlier. A default that is *wrong* for some rows is silent corruption: prefer NULL that can be found later.

If both columns are written in parallel, also decide what an update to the old one does to the new one, or the copy goes stale after the backfill passed.

## Rollback
- Prefer rolling forward. Say for each step whether returning to the old **code** works with the new **schema**. That is the rollback that happens in practice.
- Down migrations that drop columns lose the data written since.
- The point of no return is the contract step. Name it, and put time between it and the switch.

## Legacy modernization
1. Characterize before changing: capture real queries, result samples and implicit rules in triggers, procedures, jobs and reports. Unknown readers are the main risk, so look at the server's sessions and logs, not only at the repository.
2. Add tests around current behaviour, including behaviour that looks wrong. Ask before correcting it.
3. Move one bounded slice at a time. Put a facade in front, replicate data to the new store (change data capture over dual writes), compare outputs in shadow mode, then switch reads, then writes.
4. Keep **one** owner of writes per dataset at each moment. Two-way synchronization needs conflict rules and loop prevention.
5. Reconcile continuously: counts, sums, and per-key checksums, with a defined tolerance and an owner for differences.
6. When changing engines, test type mapping, collation and sort order, empty string against NULL, precision, time zones, isolation defaults, and identity values above the current maximum.

## Validation
- [ ] Rehearsed on production-like size, with duration and lock waits recorded while traffic runs
- [ ] Old code passes its tests against the new schema
- [ ] Interrupted half way and run again
- [ ] Row counts and business sums equal before and after
- [ ] No invalid indexes or unvalidated constraints remain
- [ ] Replica lag stayed within the agreed limit

## Sources
- [Fowler: parallel change](https://martinfowler.com/bliki/ParallelChange.html)
- [Fowler and Sadalage: evolutionary database design](https://martinfowler.com/articles/evodb.html)
- [PostgreSQL: ALTER TABLE](https://www.postgresql.org/docs/current/sql-altertable.html)
- [MySQL: online DDL operations](https://dev.mysql.com/doc/refman/8.4/en/innodb-online-ddl-operations.html)
- [Fowler: strangler fig application](https://martinfowler.com/bliki/StranglerFigApplication.html)
