#!/usr/bin/env python3
# /// script
# requires-python = ">=3.10"
# dependencies = ["sqlglot==30.40.0"]
# ///
"""Flag lock, rewrite, data-loss and rollout risks in SQL migration files.

  uv run scripts/check_migration.py --engine postgresql --engine-version 16 V42__add_col.sql
  uv run scripts/check_migration.py --engine postgresql --engine-version 18 --wrapped up.sql
  uv run scripts/check_migration.py --engine mysql --engine-version 8.4 --json up.sql

--wrapped: the migration tool runs the whole file in one transaction (Flyway, Alembic and
Rails do this by default on PostgreSQL), so CREATE INDEX CONCURRENTLY would fail.

Exit codes: 0 nothing at or above --fail-on; 1 findings; 2 bad usage or input;
3 no findings, but part of the input could not be analyzed.

Depth: postgresql and mysql have lock and rewrite rules. sqlserver has index and column
rules. oracle and sqlite have only data-loss and compatibility rules: read the engine
reference for those. Tables created in the same file are treated as empty.

Limits: table size, traffic and existing data are unknown to the tool. A finding on a
small, idle table may be acceptable. Only rehearsal on production-like data measures
duration and lock time. Never connects to a database.
"""

from __future__ import annotations

import argparse
import sys

import sqlglot
from sqlglot import exp

from _report import EXIT_USAGE, Report, UsageError, add_common_args, read_source
from _sqltools import ENGINE_TO_DIALECT, parse

ENGINES = ("postgresql", "mysql", "sqlserver", "oracle", "sqlite")
# Non-volatile default expressions PostgreSQL 11+ stores without rewriting the table.
STABLE_DEFAULTS = (exp.CurrentTimestamp, exp.CurrentDate, exp.CurrentTime, exp.CurrentUser)


def version_tuple(text: str) -> tuple[int, ...]:
    try:
        return tuple(int(p) for p in text.split("."))
    except ValueError:
        raise UsageError(f"--engine-version {text!r}: expected numbers such as 16 or 8.0.36") from None


def volatile_default(node) -> bool:
    """True when the default may need a value computed per row. Unknown functions count."""
    return any(not isinstance(f, (*STABLE_DEFAULTS, exp.Cast)) for f in node.find_all(exp.Func))


class Checker:
    def __init__(self, engine, version, wrapped, path, rep):
        self.engine, self.version, self.path, self.rep = engine, version, path, rep
        self.in_tx = wrapped
        self.wrapped = wrapped
        self.created: set[str] = set()
        self.lock_timeout = False
        self.blocking_ddl_line = None
        self.tx_has_dml = self.tx_has_ddl = self.tx_mixed_reported = False
        self.ddl_count = 0
        self.stmt = None

    def add(self, rule, severity, message, advice=""):
        self.rep.add(rule, severity, message, self.path, self.stmt.line, self.stmt.sql, advice)

    def is_new(self, table) -> bool:
        return table is not None and table.name.lower() in self.created

    def run(self, statements):
        for self.stmt in statements:
            self.rep.statements += 1
            if self.stmt.tree is None:
                self.rep.skip(self.path, self.stmt.line, self.stmt.sql, self.stmt.error)
            elif isinstance(self.stmt.tree, exp.Command):
                self.command()
            else:
                self.statement(self.stmt.tree)
        if self.engine == "postgresql" and self.blocking_ddl_line and not self.lock_timeout:
            self.rep.add("MIG100", "warning",
                         "blocking DDL runs without lock_timeout: while it waits, it queues every later query on the table",
                         self.path, self.blocking_ddl_line, "",
                         "SET lock_timeout to a few seconds and retry the migration on failure.")
        if self.engine in {"mysql", "oracle"} and self.ddl_count > 1:
            self.rep.add("MIG101", "info",
                         f"{self.ddl_count} DDL statements: each commits implicitly, so a failure leaves the file half applied",
                         self.path, 1, "", "Use one DDL statement per migration, or make each one re-runnable.")

    def command(self):
        """Statements sqlglot keeps as raw text: match on tokens, never on substrings."""
        tokens = sqlglot.tokenize(self.stmt.sql, read=ENGINE_TO_DIALECT[self.engine])
        # For VACUUM and similar, sqlglot packs the rest of the statement into one token.
        joined = " ".join(t.text.upper() for t in tokens)
        words = joined.split()
        if self.engine == "postgresql":
            if words[0] == "VACUUM" and "FULL" in words or words[0] == "CLUSTER":
                return self.add("MIG010", "error", f"{words[0]} rewrites the table under ACCESS EXCLUSIVE",
                                "Use pg_repack or pg_squeeze if installed, or a maintenance window.")
            if words[0] == "REINDEX" and "CONCURRENTLY" not in words:
                return self.add("MIG011", "error", "REINDEX blocks writes to the table",
                                "REINDEX ... CONCURRENTLY (PostgreSQL 12+), outside a transaction.")
            if " VALIDATE CONSTRAINT " in f" {joined} ":
                return None  # SHARE UPDATE EXCLUSIVE on the table: reads and writes continue
            deferred_not_null = "ADD CONSTRAINT" in joined and "NOT NULL" in joined and words[-2:] == ["NOT", "VALID"]
            if words[:2] == ["ALTER", "TABLE"] and ("USING INDEX" in joined or deferred_not_null):
                # Brief ACCESS EXCLUSIVE without a scan or an index build.
                self.mark_blocking()
                return None
            if words[:3] == ["REFRESH", "MATERIALIZED", "VIEW"] and "CONCURRENTLY" not in words:
                return self.add("MIG012", "warning", "REFRESH MATERIALIZED VIEW blocks readers of the view",
                                "REFRESH ... CONCURRENTLY needs a unique index on the view.")
        if self.engine == "mysql" and "CONVERT TO CHARACTER SET" in joined:
            self.ddl_count += 1
            return self.add("MIG020", "error", "CONVERT TO CHARACTER SET rebuilds the table and can block writes",
                            "Rehearse with explicit ALGORITHM and LOCK, or use gh-ost or pt-online-schema-change.")
        self.rep.skip(self.path, self.stmt.line, self.stmt.sql, self.stmt.error)
        return None

    def mark_blocking(self):
        self.tx_has_ddl = True
        if self.blocking_ddl_line is None:
            self.blocking_ddl_line = self.stmt.line

    def statement(self, tree):
        if isinstance(tree, exp.Transaction):
            self.in_tx, self.tx_has_dml, self.tx_has_ddl = True, False, False
        elif isinstance(tree, (exp.Commit, exp.Rollback)):
            self.in_tx, self.tx_has_dml, self.tx_has_ddl = self.wrapped, False, False
        elif isinstance(tree, exp.Set):
            self.lock_timeout |= any(c.name.lower() == "lock_timeout" for c in tree.find_all(exp.Column))
        elif isinstance(tree, exp.Create):
            self.create(tree)
        elif isinstance(tree, exp.Drop):
            self.drop(tree)
        elif isinstance(tree, exp.TruncateTable):
            self.add("MIG001", "error", "TRUNCATE destroys all rows", "Needs explicit authorization and a verified restore.")
        elif isinstance(tree, exp.Alter):
            self.alter(tree)
        elif isinstance(tree, (exp.Update, exp.Delete)):
            self.dml(tree)
        if self.engine == "postgresql" and self.in_tx and self.tx_has_dml and self.tx_has_ddl \
                and not self.tx_mixed_reported:
            self.tx_mixed_reported = True
            self.add("MIG031", "error", "blocking DDL and a data change share one transaction: the lock is held for the whole backfill",
                     "Split into schema, batched backfill and constraint migrations.")

    def dml(self, tree):
        table = tree.find(exp.Table)
        if self.is_new(table):
            return
        self.tx_has_dml = True
        if tree.args.get("where") is None:
            self.add("MIG030", "warning", f"{tree.key.upper()} touches every row in one statement",
                     "Backfill in committed batches by key range, outside the schema migration.")

    def create(self, tree):
        kind = (tree.args.get("kind") or "").upper()
        self.ddl_count += 1
        if kind == "TABLE":
            table = tree.find(exp.Table)
            if table is not None:
                self.created.add(table.name.lower())
        if kind != "INDEX":
            return
        table = tree.this.args.get("table")
        concurrently = bool(tree.args.get("concurrently"))
        if self.engine == "postgresql":
            if concurrently and self.in_tx:
                self.add("MIG041", "error", "CREATE INDEX CONCURRENTLY cannot run inside a transaction block",
                         "Disable the migration tool's transaction for this file and keep the index alone in it.")
            elif concurrently:
                self.add("MIG042", "info", "a failed concurrent build leaves an INVALID index behind",
                         "Afterwards check pg_index.indisvalid. Drop and rebuild if false: IF NOT EXISTS hides the failure.")
            elif not self.is_new(table):
                self.mark_blocking()
                self.add("MIG040", "error", "CREATE INDEX blocks writes to the table for the whole build",
                         "Keep the index. If the tool can run one file without a transaction, build it there with CONCURRENTLY. "
                         "Otherwise deliver it and state the lock: it is short on a small table, and on a large one build it by hand first."
                         if self.wrapped else "CREATE INDEX CONCURRENTLY, outside a transaction.")
        elif self.engine == "sqlserver" and not self.is_new(table):
            params = tree.this.args.get("params")
            online = params is not None and any(
                p.name.upper() == "ONLINE" and p.text("value").upper() == "ON" for p in params.find_all(exp.Property))
            if not online:
                self.add("MIG040", "warning", "index build without ONLINE = ON blocks writes",
                         "WITH (ONLINE = ON) where the edition supports it.")
        elif self.engine == "oracle" and not self.is_new(table):
            self.add("MIG040", "warning", "index build without ONLINE blocks DML on the table",
                     "CREATE INDEX ... ONLINE where the edition supports it.")

    def drop(self, tree):
        kind = (tree.args.get("kind") or "").upper()
        self.ddl_count += 1
        if kind in {"TABLE", "SCHEMA", "DATABASE"}:
            self.add("MIG001", "error", f"DROP {kind} destroys data",
                     "Confirm no reader is left, take a verified backup, and get explicit authorization.")
            self.mark_blocking()
        elif kind == "INDEX" and self.engine == "postgresql":
            if not tree.args.get("concurrently"):
                self.mark_blocking()
                self.add("MIG043", "warning", "DROP INDEX takes ACCESS EXCLUSIVE on the table",
                         "DROP INDEX CONCURRENTLY, outside a transaction.")
            elif self.in_tx:
                self.add("MIG041", "error", "DROP INDEX CONCURRENTLY cannot run inside a transaction block",
                         "Disable the migration tool's transaction for this file.")

    def alter(self, tree):
        if (tree.args.get("kind") or "").upper() != "TABLE":
            return
        self.ddl_count += 1
        if self.is_new(tree.this):
            return
        self.mark_blocking()
        not_valid = bool(tree.args.get("not_valid"))
        for action in tree.args.get("actions") or []:
            if isinstance(action, exp.ColumnDef):
                self.add_column(action)
            elif isinstance(action, exp.Drop):
                what = (action.args.get("kind") or "").upper()
                if what in {"COLUMN", "PARTITION"}:
                    self.add("MIG001", "error", f"DROP {what} destroys data and breaks code that still reads it",
                             "Deploy code that ignores it first, then drop in a later release after a backup.")
            elif isinstance(action, (exp.RenameColumn, exp.AlterRename)):
                self.rename()
            elif isinstance(action, exp.AlterColumn):
                self.alter_column(action)
            elif isinstance(action, exp.ModifyColumn):
                self.modify_column(action)
            elif isinstance(action, exp.AddConstraint):
                self.add_constraint(action, not_valid)
            elif action.key == "dropprimarykey" and self.engine == "mysql" and not tree.find(
                    exp.PrimaryKey, exp.PrimaryKeyColumnConstraint):
                self.add("MIG021", "error", "DROP PRIMARY KEY without adding one copies the table and blocks writes",
                         "Combine DROP and ADD PRIMARY KEY in one statement, and rehearse it.")
        if self.engine == "mysql" and not tree.args.get("options"):
            self.add("MIG022", "warning", "ALTER TABLE without ALGORITHM and LOCK may silently fall back to a blocking table copy",
                     "State ALGORITHM=INSTANT, or ALGORITHM=INPLACE, LOCK=NONE, so that MySQL fails instead of blocking.")

    def rename(self):
        self.add("MIG050", "error", "rename breaks application versions still using the old name",
                 "Expand and contract: add the new name, write both, migrate readers, then drop the old one.")

    def add_column(self, col):
        constraints = [c.args.get("kind") for c in col.args.get("constraints") or []]
        default = next((c for c in constraints if isinstance(c, exp.DefaultColumnConstraint)), None)
        not_null = any(isinstance(c, exp.NotNullColumnConstraint) and not c.args.get("allow_null") for c in constraints)
        generated = any(isinstance(c, (exp.GeneratedAsIdentityColumnConstraint, exp.ComputedColumnConstraint))
                        for c in constraints)
        serial = col.args.get("kind") is not None and "SERIAL" in col.args["kind"].sql("postgres").upper()
        if not_null and default is None and not generated and not serial:
            if self.engine == "mysql":
                self.add("MIG061", "warning", f"NOT NULL column '{col.name}' without DEFAULT fills existing rows with the type's implicit default",
                         "State the default, or add it nullable, backfill, then set NOT NULL.")
            else:
                self.add("MIG060", "error", f"adding NOT NULL column '{col.name}' without DEFAULT fails if the table has rows",
                         "Add it nullable, backfill in batches, then enforce NOT NULL.")
        if self.engine == "postgresql":
            if generated or serial:
                self.add("MIG062", "warning", f"generated, identity or serial column '{col.name}' can rewrite the table under ACCESS EXCLUSIVE",
                         "Check the engine reference for the column kind and version. Rehearse on a copy.")
            elif default is not None and self.version < (11,):
                self.add("MIG062", "error", "ADD COLUMN with DEFAULT rewrites the table before PostgreSQL 11",
                         "Add the column without default, set the default, backfill in batches.")
            elif default is not None and volatile_default(default):
                self.add("MIG062", "error", f"function default on '{col.name}' rewrites the table if the function is volatile",
                         "Add the column without default, then set the default, then backfill in batches.")

    def alter_column(self, action):
        if action.args.get("dtype") is not None:
            if self.engine == "postgresql":
                self.add("MIG063", "error", "type change usually rewrites the table and its indexes under ACCESS EXCLUSIVE",
                         "Binary-coercible changes such as varchar(n) to text skip the rewrite. Otherwise add a new column and migrate.")
            else:
                self.add("MIG063", "warning", "type change may rewrite the table while holding a schema lock",
                         "Rehearse on production-like data, or add a new column and migrate.")
        if action.args.get("allow_null") is False and self.engine == "postgresql":
            how = ("ADD CONSTRAINT ... NOT NULL col NOT VALID, then VALIDATE CONSTRAINT."
                   if self.version >= (18,) else
                   "Add CHECK (col IS NOT NULL) NOT VALID, VALIDATE it, then SET NOT NULL skips the scan (PostgreSQL 12+).")
            self.add("MIG064", "warning", "SET NOT NULL scans the table under ACCESS EXCLUSIVE", how)

    def modify_column(self, action):
        renamed = action.args.get("rename_from")
        if renamed is not None and renamed.name.lower() != action.this.name.lower():
            self.rename()
        self.add("MIG063", "warning", "MODIFY/CHANGE restates the whole column: a type change copies the table, and omitted attributes are lost",
                 "Repeat NOT NULL, DEFAULT, COMMENT and charset. State ALGORITHM and LOCK explicitly.")

    def add_constraint(self, action, not_valid):
        not_valid = not_valid or any(c.args.get("not_valid") for c in action.find_all(exp.Expression)) \
            or "NOT VALID" in action.sql("postgres")
        if action.find(exp.ForeignKey):
            if self.engine == "postgresql" and not not_valid:
                self.add("MIG070", "error", "adding a validated FOREIGN KEY scans the table while blocking writes on both tables",
                         "ADD CONSTRAINT ... NOT VALID, then VALIDATE CONSTRAINT in a separate transaction.")
            elif self.engine == "mysql":
                self.add("MIG070", "warning", "ADD FOREIGN KEY copies the table and blocks writes while foreign_key_checks = 1",
                         "INPLACE needs foreign_key_checks = 0, which skips validation: check for orphans separately.")
        elif self.engine == "postgresql" and action.find(exp.UniqueColumnConstraint, exp.PrimaryKey, exp.PrimaryKeyColumnConstraint):
            self.add("MIG071", "error", "adding UNIQUE or PRIMARY KEY builds its index under ACCESS EXCLUSIVE",
                     "CREATE UNIQUE INDEX CONCURRENTLY, then ADD CONSTRAINT ... USING INDEX.")
        elif self.engine == "postgresql" and action.find(exp.CheckColumnConstraint) and not not_valid:
            self.add("MIG070", "error", "adding a validated CHECK scans the table under ACCESS EXCLUSIVE",
                     "ADD CONSTRAINT ... NOT VALID, then VALIDATE CONSTRAINT in a separate transaction.")


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    add_common_args(parser)
    parser.add_argument("--engine", required=True, choices=ENGINES)
    parser.add_argument("--engine-version", required=True, help="server version, e.g. 16 or 8.0.36")
    parser.add_argument("--wrapped", action="store_true", help="the tool runs the file in one transaction")
    args = parser.parse_args(argv)
    rep = Report("check_migration")
    try:
        version = version_tuple(args.engine_version)
        for path in args.files:
            statements = parse(read_source(path), ENGINE_TO_DIALECT[args.engine])
            Checker(args.engine, version, args.wrapped, path, rep).run(statements)
        if rep.statements == 0:
            raise UsageError("no SQL statement found in the input")
    except UsageError as err:
        print(f"check_migration: {err}", file=sys.stderr)
        return EXIT_USAGE
    print(rep.render(args.json))
    return rep.exit_code(args.fail_on)


if __name__ == "__main__":
    sys.exit(main())
