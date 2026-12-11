#!/usr/bin/env python3
# /// script
# requires-python = ">=3.10"
# dependencies = ["PyYAML>=6.0.2,<7", "markdown-it-py>=3,<5"]
# ///
"""Validate an Agent Skill directory against the agentskills.io specification.

  uv run scripts/validate_skill.py            # the skill that contains this script
  uv run scripts/validate_skill.py path/to/skill --json

Checks: frontmatter fields and limits, SKILL.md size, relative links and anchors,
references not linked from SKILL.md, long files without a Contents list, engine files
without the standard sections, empty files, and leftover placeholders.

Exit codes: 0 valid; 1 errors found (warnings alone do not fail); 2 bad usage or input.

Limits: token counts are estimated as characters / 4. External URLs are not fetched.
Technical accuracy of the content is not checked.
"""

from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path
from urllib.parse import unquote

import yaml
from markdown_it import MarkdownIt

from _report import EXIT_USAGE, Report, UsageError

# https://agentskills.io/specification
ALLOWED_FIELDS = {"name", "description", "license", "compatibility", "metadata", "allowed-tools"}
NAME = re.compile(r"^[a-z0-9]+(-[a-z0-9]+)*$")
MAX_LINES, MAX_TOKENS = 500, 5000
TOC_THRESHOLD = 100  # Anthropic authoring guide: longer references need a table of contents
PLACEHOLDER = re.compile(r"\b(TODO|TBD|FIXME|XXX|lorem ipsum)\b|<insert|coming soon", re.I)
IGNORED_DIRS = {"__pycache__", ".pytest_cache", "results", ".venv"}
TEXT_SUFFIXES = {".md", ".py", ".sql", ".yaml", ".yml", ".json", ".txt", ".js", ".cypher", ".sh"}
# SKILL.md tells agents to print engine-file sections by these exact headings.
ENGINE_SECTIONS = ["Contents", "Fit", "Discover first", "Data modeling and types", "Querying", "Indexing",
                   "Consistency and transactions", "Performance", "Schema change and operations", "Limits",
                   "Version-dependent features", "Common mistakes", "Validation", "Sources"]


def slug(heading: str) -> str:
    text = re.sub(r"[^\w\- ]", "", heading.strip().lower())
    return text.replace(" ", "-")


def walk_tokens(tokens):
    for token in tokens:
        yield token
        yield from walk_tokens(token.children or [])


def parse_markdown(text: str) -> tuple[list[tuple[str, int]], set[str], list[str]]:
    """Links with line numbers, heading anchors, and level-2 heading titles."""
    tokens = MarkdownIt("commonmark").enable("table").parse(text)
    links, anchors, titles, seen = [], set(), [], {}
    for i, token in enumerate(tokens):
        line = (token.map or [0])[0] + 1
        if token.type == "heading_open":
            title = "".join(t.content for t in tokens[i + 1].children or [] if t.type in {"text", "code_inline"})
            base = slug(title)
            count = seen.get(base, 0)
            seen[base] = count + 1
            anchors.add(base if count == 0 else f"{base}-{count}")
            if token.tag == "h2":
                titles.append(title)
        for child in walk_tokens([token]):
            for attr in ("href", "src"):
                if child.attrGet(attr):
                    links.append((str(child.attrGet(attr)), line))
    return links, anchors, titles


class SkillValidator:
    def __init__(self, root: Path):
        self.root = root
        self.rep = Report("validate_skill", note="Structure only. Technical accuracy is not checked.")
        self.anchors: dict[Path, set[str]] = {}

    def add(self, rule, severity, message, path, line=1, advice=""):
        self.rep.add(rule, severity, message, str(path.relative_to(self.root)), line, "", advice)

    def files(self):
        return [p for p in sorted(self.root.rglob("*"))
                if p.is_file() and not IGNORED_DIRS & set(p.relative_to(self.root).parts)]

    def run(self) -> Report:
        skill = self.root / "SKILL.md"
        if not skill.is_file():
            raise UsageError(f"{self.root}: no SKILL.md")
        body = self.frontmatter(skill)
        self.size(skill, body)
        linked = {}
        for path in self.files():
            self.rep.statements += 1
            if path.stat().st_size == 0 and path.name != "__init__.py":
                self.add("SKILL006", "error", "empty file", path)
            if path.suffix == ".md":
                linked[path] = self.markdown(path)
            if path.suffix in TEXT_SUFFIXES and path.name not in {"validate_skill.py", "test_validate_skill.py"}:
                self.placeholders(path)
        references = self.root / "references"
        for path in linked:
            if references in path.parents and path not in linked[skill]:
                self.add("SKILL005", "error", "reference is not linked directly from SKILL.md", path, 1,
                         "The specification asks for references one level deep.")
        return self.rep

    def frontmatter(self, skill: Path) -> str:
        text = skill.read_text(encoding="utf-8")
        match = re.match(r"\A---\r?\n(.*?)\r?\n---\r?\n(.*)\Z", text, re.S)
        if not match:
            self.add("SKILL001", "error", "missing YAML frontmatter between --- lines", skill)
            return text
        try:
            data = yaml.safe_load(match[1])
        except yaml.YAMLError as err:
            self.add("SKILL001", "error", f"invalid YAML: {' '.join(str(err).split())}", skill)
            return match[2]
        if not isinstance(data, dict):
            self.add("SKILL001", "error", "frontmatter is not a mapping", skill)
            return match[2]

        def check(ok, message):
            if not ok:
                self.add("SKILL002", "error", message, skill)

        name, description = data.get("name"), data.get("description")
        check(isinstance(name, str) and len(name) <= 64 and NAME.match(name or ""),
              "name: 1-64 lowercase letters, digits and single hyphens")
        check(name == self.root.name, f"name {name!r} does not match directory {self.root.name!r}")
        check(isinstance(description, str) and 1 <= len(description.strip()) and len(description) <= 1024,
              "description: 1-1024 characters")
        check(not re.search(r"</?[a-zA-Z][^>]*>", str(description)), "description: no XML tags")
        check("compatibility" not in data or (
            isinstance(data["compatibility"], str) and 1 <= len(data["compatibility"]) <= 500),
            "compatibility: 1-500 characters")
        metadata = data.get("metadata", {})
        check(isinstance(metadata, dict) and all(
            isinstance(k, str) and isinstance(v, str) for k, v in metadata.items()),
            "metadata: string keys to string values (quote version numbers)")
        check("allowed-tools" not in data or isinstance(data["allowed-tools"], str),
              "allowed-tools: a space-separated string")
        unknown = sorted(set(data) - ALLOWED_FIELDS)
        check(not unknown, f"fields outside the specification: {', '.join(map(str, unknown))}")
        return match[2]

    def size(self, skill: Path, body: str) -> None:
        lines, tokens = body.count("\n") + 1, len(body) // 4
        if lines > MAX_LINES:
            self.add("SKILL003", "error", f"body has {lines} lines, limit {MAX_LINES}", skill)
        if tokens > MAX_TOKENS:
            self.add("SKILL003", "warning", f"body is about {tokens} tokens, recommended limit {MAX_TOKENS}", skill)

    def anchors_of(self, path: Path) -> set[str]:
        if path not in self.anchors:
            self.anchors[path] = parse_markdown(path.read_text(encoding="utf-8"))[1]
        return self.anchors[path]

    def markdown(self, path: Path) -> set[Path]:
        text = path.read_text(encoding="utf-8")
        if path.name == "SKILL.md":
            # Keep line numbers, hide YAML from the Markdown parser.
            text = re.sub(r"\A---\r?\n.*?\r?\n---\r?\n", lambda m: "\n" * m[0].count("\n"), text, flags=re.S)
        links, _, titles = parse_markdown(text)
        targets = set()
        for href, line in links:
            if re.match(r"^[a-z][a-z0-9+.-]*:", href, re.I):
                continue
            raw, _, anchor = unquote(href).partition("#")
            target = (path.parent / raw).resolve() if raw else path
            if not target.is_relative_to(self.root):
                self.add("SKILL004", "error", f"link leaves the skill directory: {href}", path, line)
            elif not target.exists():
                self.add("SKILL004", "error", f"broken link: {href}", path, line)
            else:
                targets.add(target)
                if anchor and target.suffix == ".md" and anchor not in self.anchors_of(target):
                    self.add("SKILL004", "error", f"missing anchor: {href}", path, line)
        if self.root / "references" in path.parents and text.count("\n") > TOC_THRESHOLD and "Contents" not in titles:
            self.add("SKILL007", "error", f"over {TOC_THRESHOLD} lines without a Contents section", path)
        if path.parent == self.root / "references" / "engines" and titles != ENGINE_SECTIONS:
            self.add("SKILL009", "error", "engine file does not have the standard level-2 sections in order", path, 1,
                     "SKILL.md extracts sections by these headings: " + ", ".join(ENGINE_SECTIONS))
        return targets

    def placeholders(self, path: Path) -> None:
        try:
            lines = path.read_text(encoding="utf-8").splitlines()
        except UnicodeDecodeError:
            self.add("SKILL006", "error", "not valid UTF-8", path)
            return
        for number, line in enumerate(lines, 1):
            hit = PLACEHOLDER.search(line)
            if hit:
                self.add("SKILL008", "error", f"placeholder text: {hit[0]}", path, number)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("skill", nargs="?", default=str(Path(__file__).resolve().parent.parent))
    parser.add_argument("--json", action="store_true", help="JSON on stdout instead of text")
    args = parser.parse_args(argv)
    try:
        root = Path(args.skill).resolve()
        if not root.is_dir():
            raise UsageError(f"{args.skill}: not a directory")
        rep = SkillValidator(root).run()
    except (UsageError, UnicodeDecodeError) as err:
        print(f"validate_skill: {err}", file=sys.stderr)
        return EXIT_USAGE
    print(rep.render(args.json).replace("statement(s)", "file(s)"))
    return rep.exit_code("error")


if __name__ == "__main__":
    sys.exit(main())
