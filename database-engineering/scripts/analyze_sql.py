#!/usr/bin/env python3
# /// script
# requires-python = ">=3.10"
# dependencies = ["sqlglot==30.40.0"]
# ///
"""Flag risky constructs in SQL files and risky SQL construction in Python files.

  uv run scripts/analyze_sql.py --engine postgresql query.sql
  echo "DELETE FROM t" | uv run scripts/analyze_sql.py --engine mysql -
  uv run scripts/analyze_sql.py --engine postgresql --json repo.py query.sql

Exit codes: 0 nothing at or above --fail-on; 1 findings; 2 bad usage or input;
3 no findings, but part of the input could not be analyzed.

Limits: no schema, statistics or data are read, so the tool cannot tell whether an
index exists, a table is small, or a predicate is right. Python analysis follows
strings inside one function only. Other host languages are not analyzed. It never
connects to a database and never executes the SQL it reads.
"""

from __future__ import annotations

import argparse
import ast
import re
import sys

from sqlglot import exp

from _report import EXIT_USAGE, Report, UsageError, add_common_args, read_source
from _sqltools import ENGINE_TO_DIALECT, parse

MONEY_NAME = re.compile(
    r"(^|_)(price|amount|total|cost|balance|fee|salary|tax|discount|revenue|credit|debit)(_|$)"
)
FLOAT_TYPES = {exp.DataType.Type.FLOAT, exp.DataType.Type.DOUBLE}
EXECUTE_METHODS = {"execute", "executemany", "executescript", "raw", "fetch", "fetchrow",
                   "fetchval", "fetchall", "fetchone", "execute_sql", "exec_driver_sql"}
SQL_START = re.compile(r"^\s*(select|insert|update|delete|merge|with|create|alter|drop|truncate)\b", re.I)


def is_constant_true(node) -> bool:
    if isinstance(node, exp.Boolean):
        return bool(node.this)
    if isinstance(node, exp.EQ):
        left, right = node.this, node.expression
        return isinstance(left, exp.Literal) and left == right
    return isinstance(node, exp.Literal) and not node.is_string and node.this != "0"


def wraps_column(node) -> bool:
    """A function or cast applied to a column: defeats a plain index on that column."""
    return (
        isinstance(node, (exp.Func, exp.Cast))
        and not isinstance(node, (exp.AggFunc, exp.Connector, exp.Subquery, exp.Exists))
        and node.find(exp.Column) is not None
        and node.find(exp.Select) is None
    )


def check_select(select: exp.Select, stmt, path, rep: Report, top: bool) -> None:
    def add(rule, sev, msg, advice=""):
        rep.add(rule, sev, msg, path, stmt.line, stmt.sql, advice)

    where = select.args.get("where")
    joins = select.args.get("joins") or []
    source = select.args.get("from_") or select.args.get("from")

    if any(isinstance(e, exp.Star) or (isinstance(e, exp.Column) and isinstance(e.this, exp.Star))
           for e in select.expressions) and not isinstance(select.parent, exp.Exists):
        add("SQL003", "info", "SELECT * returns every column",
            "Name the columns: less I/O, possible covering index, no surprise on schema change.")

    reads_table = source is not None and isinstance(source.this, exp.Table)
    aggregated = select.args.get("group") is not None or any(
        e.find(exp.AggFunc) and not e.find(exp.Window) for e in select.expressions)
    bounded = select.args.get("limit") or select.args.get("fetch")
    if top and reads_table and not where and not bounded and not aggregated:
        add("SQL004", "warning", "top-level SELECT has no WHERE, LIMIT or aggregate",
            "Bound the result unless the table is known to stay small.")

    one_row = aggregated and not select.args.get("group")
    if bounded and not select.args.get("order") and reads_table and not one_row \
            and not isinstance(select.parent, exp.Exists):
        limit_value = getattr(bounded, "expression", None)
        existence_probe = isinstance(limit_value, exp.Literal) and limit_value.this == "1"
        if not existence_probe:
            add("SQL005", "warning", "row limit without ORDER BY returns an arbitrary subset",
                "Order by a unique key, or a key plus a unique tiebreaker.")

    if select.args.get("offset"):
        add("SQL006", "info", "OFFSET reads and discards every skipped row",
            "For deep pages or changing data use keyset pagination.")

    for join in joins:
        explicit_cross = (join.args.get("kind") or "").upper() == "CROSS"
        lateral = isinstance(join.this, (exp.Lateral, exp.Unnest))
        if not (join.args.get("on") or join.args.get("using") or explicit_cross or lateral
                or (join.args.get("method") or "").upper() == "NATURAL"):
            target = join.this.alias_or_name
            linked = where and any(
                c.table == target and any(o.table and o.table != target for o in p.find_all(exp.Column))
                for p in where.find_all(exp.Predicate) for c in p.find_all(exp.Column))
            if not linked:
                add("SQL010", "warning", f"no join condition found for '{target}': possible cross product",
                    "Add the ON condition, or write CROSS JOIN if it is intended.")

    outer = {j.this.alias_or_name for j in joins if (j.args.get("side") or "").upper() == "LEFT"}
    if where and outer:
        conjuncts = list(where.this.flatten()) if isinstance(where.this, exp.And) else [where.this]
        for cond in conjuncts:
            null_aware = cond.find(exp.Is, exp.Coalesce, exp.Or, exp.Exists, exp.Select)
            hit = {c.table for c in cond.find_all(exp.Column)} & outer
            if hit and not null_aware:
                add("SQL013", "warning",
                    f"WHERE filters LEFT JOINed '{sorted(hit)[0]}': unmatched rows are dropped, so it acts as an INNER JOIN",
                    "Move the condition into ON, or use INNER JOIN if that is the intent.")


def check_tree(stmt, path, rep: Report) -> None:
    tree = stmt.tree

    def add(rule, sev, msg, advice=""):
        rep.add(rule, sev, msg, path, stmt.line, stmt.sql, advice)

    if isinstance(tree, exp.Drop) and (tree.args.get("kind") or "").upper() in {
            "TABLE", "DATABASE", "SCHEMA", "COLUMN"}:
        add("SQL001", "error", f"DROP {tree.args['kind'].upper()} destroys data",
            "Needs explicit authorization and a verified restore path.")
    if isinstance(tree, exp.TruncateTable):
        add("SQL001", "error", "TRUNCATE destroys all rows",
            "Needs explicit authorization and a verified restore path.")
    if isinstance(tree, exp.Alter):
        for drop in (a for a in tree.args.get("actions") or [] if isinstance(a, exp.Drop)):
            if (drop.args.get("kind") or "").upper() in {"COLUMN", "PARTITION"}:
                add("SQL001", "error", f"DROP {drop.args['kind'].upper()} destroys data",
                    "Run check_migration.py on migrations for lock and rollout risks.")

    for node in tree.find_all(exp.Delete, exp.Update):
        verb = "DELETE" if isinstance(node, exp.Delete) else "UPDATE"
        where = node.args.get("where")
        if where is None and not node.args.get("limit"):
            add("SQL002", "error", f"{verb} without WHERE affects every row",
                "Add the predicate, or state and authorize the full-table change.")
        elif where is not None and is_constant_true(where.this):
            add("SQL002", "error", f"{verb} has an always-true WHERE",
                "Add the real predicate.")

    top_select = tree if isinstance(tree, exp.Select) else None
    for select in tree.find_all(exp.Select):
        check_select(select, stmt, path, rep, top=select is top_select)

    for scope in tree.find_all(exp.Where, exp.Join):
        cond = scope.this if isinstance(scope, exp.Where) else scope.args.get("on")
        if cond is None:
            continue
        for pred in cond.find_all(exp.EQ, exp.GT, exp.GTE, exp.LT, exp.LTE, exp.Between, exp.In, exp.Like):
            if wraps_column(pred.this) or (
                isinstance(pred, exp.EQ) and wraps_column(pred.expression)):
                add("SQL007", "warning", f"predicate computes on a column: {pred.sql()[:80]}",
                    "Compare the bare column to a computed constant, or create a matching expression index.")
    for like in tree.find_all(exp.Like, exp.ILike):
        pattern = like.expression
        if isinstance(pattern, exp.Literal) and pattern.this[:1] in {"%", "_"}:
            add("SQL008", "warning", "LIKE pattern starts with a wildcard: a B-tree cannot seek",
                "Use a trigram, reverse or full-text index if the table is large.")
    for neg in tree.find_all(exp.Not):
        inner = neg.this
        if isinstance(inner, exp.In) and inner.args.get("query") is not None:
            add("SQL009", "warning", "NOT IN (subquery) returns no rows if the subquery yields a NULL",
                "NOT EXISTS avoids it. It also returns outer rows whose value is NULL, which NOT IN drops: "
                "keep col IS NOT NULL if the result must stay the same.")
    for cmp_ in tree.find_all(exp.EQ, exp.NEQ):
        if isinstance(cmp_.parent, (exp.Update, exp.SetItem)):
            continue
        if isinstance(cmp_.expression, exp.Null) or isinstance(cmp_.this, exp.Null):
            add("SQL011", "error", "comparison with NULL is never true", "Use IS [NOT] NULL.")
    for col in tree.find_all(exp.ColumnDef):
        kind = col.args.get("kind")
        if kind is not None and kind.this in FLOAT_TYPES and MONEY_NAME.search(col.name.lower()):
            add("SQL012", "error", f"column '{col.name}' looks monetary but uses binary floating point",
                "Use DECIMAL/NUMERIC with an explicit scale, or integer minor units plus a currency.")


def analyze_sql_text(sql: str, dialect: str, path: str, rep: Report, base_line: int = 1) -> None:
    for stmt in parse(sql, dialect):
        stmt.line += base_line - 1
        rep.statements += 1
        if stmt.analyzed:
            check_tree(stmt, path, rep)
        else:
            rep.skip(path, stmt.line, stmt.sql, stmt.error)


class PythonVisitor(ast.NodeVisitor):
    """Finds dynamic SQL text and queries inside loops, one function at a time."""

    def __init__(self, path, rep):
        self.path, self.rep = path, rep
        self.loop = 0
        self.assigned: list[dict[str, ast.expr]] = [{}]

    def visit_FunctionDef(self, node):
        outer_loop, self.loop = self.loop, 0
        self.assigned.append({})
        self.generic_visit(node)
        self.assigned.pop()
        self.loop = outer_loop

    visit_AsyncFunctionDef = visit_FunctionDef

    def visit_Assign(self, node):
        for target in node.targets:
            if isinstance(target, ast.Name):
                # A dynamic fragment anywhere keeps the name suspicious.
                previous = self.assigned[-1].get(target.id)
                if previous is None or not self.dynamic(previous):
                    self.assigned[-1][target.id] = node.value
        self.generic_visit(node)

    def visit_AugAssign(self, node):
        if isinstance(node.target, ast.Name) and self.dynamic(node.value):
            self.assigned[-1][node.target.id] = node.value
        self.generic_visit(node)

    def visit_For(self, node):
        self.visit(node.iter)
        self.loop += 1
        for child in node.body:
            self.visit(child)
        self.loop -= 1
        for child in node.orelse:
            self.visit(child)

    visit_AsyncFor = visit_For

    def visit_While(self, node):
        self.loop += 1
        self.generic_visit(node)
        self.loop -= 1

    def dynamic(self, node) -> bool:
        if isinstance(node, ast.JoinedStr):
            return any(isinstance(v, ast.FormattedValue) for v in node.values)
        if isinstance(node, ast.BinOp) and isinstance(node.op, (ast.Add, ast.Mod)):
            if self.literal(node) is not None:
                return False
            return self.has_text(node)
        if isinstance(node, ast.Call):
            func = node.func
            if isinstance(func, ast.Attribute) and func.attr == "format":
                # psycopg's sql.SQL("...").format() composes safely.
                return isinstance(func.value, ast.Constant) and isinstance(func.value.value, str)
            if isinstance(func, (ast.Name, ast.Attribute)) and node.args:
                name = func.id if isinstance(func, ast.Name) else func.attr
                return name == "text" and self.dynamic(node.args[0])
        if isinstance(node, ast.Name):
            value = self.assigned[-1].get(node.id)
            return value is not None and not isinstance(value, ast.Name) and self.dynamic(value)
        return False

    def has_text(self, node) -> bool:
        return any(
            (isinstance(n, ast.Constant) and isinstance(n.value, str)) or isinstance(n, ast.JoinedStr)
            for n in ast.walk(node))

    def literal(self, node) -> str | None:
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            return node.value
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
            left, right = self.literal(node.left), self.literal(node.right)
            return left + right if left is not None and right is not None else None
        if isinstance(node, ast.Name) and node.id in self.assigned[-1]:
            value = self.assigned[-1][node.id]
            return value.value if isinstance(value, ast.Constant) and isinstance(value.value, str) else None
        return None

    def visit_Call(self, node):
        func = node.func
        if isinstance(func, ast.Attribute) and func.attr in EXECUTE_METHODS and node.args:
            self.rep.statements += 1
            source = ast.unparse(node)
            if self.dynamic(node.args[0]):
                self.rep.add("PY001", "error", "SQL text is built from runtime values",
                             self.path, node.lineno, source,
                             "Bind values as parameters. Identifiers cannot be bound: map them through an allowlist or the driver's identifier quoting.")
            text = self.literal(node.args[0])
            is_sql = self.dynamic(node.args[0]) or (text is not None and SQL_START.match(text))
            if self.loop and func.attr != "executemany" and is_sql:
                self.rep.add("PY002", "warning", "query executed inside a loop: one round trip per item",
                             self.path, node.lineno, source,
                             "Fetch the set in one query or use the driver's batch API. Chunked batch jobs are a valid exception.")
        self.generic_visit(node)


def analyze_python_text(code: str, path: str, rep: Report) -> None:
    try:
        tree = ast.parse(code)
    except SyntaxError as err:
        raise UsageError(f"{path}:{err.lineno}: not valid Python for this interpreter: {err.msg}") from err
    PythonVisitor(path, rep).visit(tree)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    add_common_args(parser)
    parser.add_argument("--engine", required=True, choices=sorted(ENGINE_TO_DIALECT))
    args = parser.parse_args(argv)
    rep = Report("analyze_sql")
    try:
        for path in args.files:
            source = read_source(path)
            if path.endswith(".py"):
                analyze_python_text(source, path, rep)
            else:
                analyze_sql_text(source, ENGINE_TO_DIALECT[args.engine], path, rep)
        if rep.statements == 0:
            raise UsageError("no SQL statement or query call found in the input")
    except UsageError as err:
        print(f"analyze_sql: {err}", file=sys.stderr)
        return EXIT_USAGE
    print(rep.render(args.json))
    return rep.exit_code(args.fail_on)


if __name__ == "__main__":
    sys.exit(main())
