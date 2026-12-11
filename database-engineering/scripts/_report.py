"""Shared reporting helpers for the validation scripts. Not a command. Stdlib only."""

from __future__ import annotations

import json
import re
import sys
from dataclasses import asdict, dataclass, field
from pathlib import Path

EXIT_OK = 0
EXIT_FINDINGS = 1
EXIT_USAGE = 2
EXIT_INCOMPLETE = 3

SEVERITIES = ("info", "warning", "error")

DISCLAIMER = (
    "Static analysis only. Findings are leads to verify, and an empty report is not "
    "proof of correctness, security or performance."
)


class UsageError(Exception):
    """Bad input: reported on stderr with exit code 2."""


@dataclass
class Finding:
    rule: str
    severity: str
    message: str
    file: str
    line: int
    statement: str = ""
    advice: str = ""


@dataclass
class Report:
    tool: str
    findings: list[Finding] = field(default_factory=list)
    not_analyzed: list[dict] = field(default_factory=list)
    statements: int = 0
    note: str = DISCLAIMER

    def add(self, rule, severity, message, file, line, statement="", advice=""):
        self.findings.append(
            Finding(rule, severity, message, file, line, shorten(statement), advice)
        )

    def skip(self, file, line, statement, reason):
        self.not_analyzed.append(
            {"file": file, "line": line, "statement": shorten(statement), "reason": reason}
        )

    def exit_code(self, fail_on: str) -> int:
        threshold = SEVERITIES.index(fail_on)
        if any(SEVERITIES.index(f.severity) >= threshold for f in self.findings):
            return EXIT_FINDINGS
        return EXIT_INCOMPLETE if self.not_analyzed else EXIT_OK

    def render(self, as_json: bool) -> str:
        if as_json:
            return json.dumps(asdict(self), indent=2)
        lines = []
        order = sorted(
            self.findings, key=lambda f: (-SEVERITIES.index(f.severity), f.file, f.line, f.rule)
        )
        for f in order:
            lines.append(f"{f.file}:{f.line}: {f.severity.upper()} {f.rule} {f.message}")
            if f.statement:
                lines.append(f"    {f.statement}")
            if f.advice:
                lines.append(f"    -> {f.advice}")
        for s in self.not_analyzed:
            lines.append(f"{s['file']}:{s['line']}: NOT ANALYZED ({s['reason']})")
            lines.append(f"    {s['statement']}")
        counts = {sev: sum(f.severity == sev for f in self.findings) for sev in SEVERITIES}
        lines.append(
            f"{self.statements} statement(s): {counts['error']} error, {counts['warning']} warning, "
            f"{counts['info']} info, {len(self.not_analyzed)} not analyzed"
        )
        lines.append(self.note)
        return "\n".join(lines)


ANSI = re.compile(r"\x1b\[[0-9;]*m")  # sqlglot underlines error positions


def shorten(text: str, limit: int = 160) -> str:
    text = " ".join(ANSI.sub("", text).split())
    return text if len(text) <= limit else text[: limit - 3] + "..."


def read_source(path: str) -> str:
    if path == "-":
        return sys.stdin.read()
    p = Path(path)
    if not p.is_file():
        raise UsageError(f"{path}: not a file. Pass .sql files, or - for stdin.")
    try:
        return p.read_text(encoding="utf-8")
    except UnicodeDecodeError as err:
        raise UsageError(f"{path}: not valid UTF-8 ({err}).") from err


def add_common_args(parser) -> None:
    parser.add_argument("files", nargs="+", help="input files, or - for stdin")
    parser.add_argument("--json", action="store_true", help="JSON on stdout instead of text")
    parser.add_argument(
        "--fail-on",
        choices=SEVERITIES,
        default="warning",
        help="lowest severity that makes the exit code 1 (default: warning)",
    )
