"""Shared sqlglot wrapper for the SQL scripts. Not a command.

Every caller treats unparsed SQL the same way: a statement sqlglot cannot model is
reported as "not analyzed" and never as clean.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass

import sqlglot
from sqlglot import exp
from sqlglot.errors import SqlglotError
from sqlglot.tokens import TokenType

from _report import shorten

# sqlglot logs a warning for each fallback to Command. We report those ourselves.
logging.getLogger("sqlglot").setLevel(logging.CRITICAL)

ENGINE_TO_DIALECT = {
    "postgresql": "postgres",
    "mysql": "mysql",
    "sqlserver": "tsql",
    "oracle": "oracle",
    "sqlite": "sqlite",
    "bigquery": "bigquery",
    "snowflake": "snowflake",
    "clickhouse": "clickhouse",
}

@dataclass
class Statement:
    sql: str
    line: int
    tree: exp.Expression | None
    error: str = ""

    @property
    def analyzed(self) -> bool:
        return self.tree is not None and not isinstance(self.tree, exp.Command)


def split_statements(sql: str, dialect: str) -> list[tuple[str, int]]:
    """Split with the dialect tokenizer, so semicolons in strings and bodies are safe."""
    tokens = sqlglot.tokenize(sql, read=dialect)
    out, start, first_line = [], None, 1
    for tok in tokens:
        if tok.token_type == TokenType.SEMICOLON:
            if start is not None:
                out.append((sql[start : tok.start], first_line))
            start = None
        elif start is None:
            start, first_line = tok.start, tok.line
    if start is not None:
        out.append((sql[start:], first_line))
    return out


def parse(sql: str, dialect: str) -> list[Statement]:
    try:
        pieces = split_statements(sql, dialect)
    except SqlglotError as err:
        return [Statement(sql, 1, None, f"tokenizer error: {shorten(str(err))}")]
    out = []
    for text, line in pieces:
        try:
            tree = sqlglot.parse_one(text, dialect=dialect)
            error = (
                "sqlglot does not model this statement" if isinstance(tree, exp.Command) else ""
            )
            out.append(Statement(text, line, tree, error))
        except SqlglotError as err:
            out.append(Statement(text, line, None, f"parse error: {shorten(str(err))}"))
    return out
