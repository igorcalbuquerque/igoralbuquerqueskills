#!/usr/bin/env python3
# /// script
# requires-python = ">=3.10"
# dependencies = []
# ///
"""Summarize a saved execution plan and point at the nodes worth investigating.

  psql -qAt -c "EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON) ..." > plan.json
  uv run scripts/analyze_plan.py --engine postgresql plan.json
  uv run scripts/analyze_plan.py --engine postgresql --baseline before.json after.json

Accepted input:
  postgresql  EXPLAIN (FORMAT JSON), with or without ANALYZE and BUFFERS
  mysql       EXPLAIN FORMAT=JSON (format versions 1 and 2), EXPLAIN ANALYZE FORMAT=JSON
  sqlite      text output of EXPLAIN QUERY PLAN

WARNING: EXPLAIN ANALYZE executes the statement, including INSERT, UPDATE and DELETE.
This script only reads files. It never connects to a database.

Exit codes: 0 nothing at or above --fail-on; 1 findings; 2 bad usage or input.

Limits: one plan is one execution with one set of parameters and one cache state. It does
not prove an improvement: repeat runs, use representative parameters and data, and compare
distributions. A sequential scan is often the right plan for a small or unselective read.
"""

from __future__ import annotations

import argparse
import json
import sys

from _report import EXIT_USAGE, SEVERITIES, Report, UsageError, read_source

# Below this many rows a misestimate or a discarded row seldom changes the plan's cost.
MIN_ROWS = 1000
# Planner errors of one order of magnitude commonly flip join order or join method.
MISESTIMATE = 10
# Reads that discard more than 90% of rows are candidates for a better access path.
DISCARD_RATIO = 0.9
NOTE = ("One plan is one observation. Confirm with repeated runs, representative parameters "
        "and production-like data before claiming an improvement.")


def load_json(text: str, path: str):
    try:
        return json.loads(text)
    except json.JSONDecodeError as err:
        raise UsageError(f"{path}: not JSON ({err}). Use FORMAT JSON and unaligned output (psql -qAt).") from err


# PostgreSQL ---------------------------------------------------------------------------

def pg_totals(doc) -> dict:
    plan = doc["Plan"]
    blocks = [plan.get("Shared Hit Blocks"), plan.get("Shared Read Blocks")]
    return {
        "execution_ms": doc.get("Execution Time"),
        "planning_ms": doc.get("Planning Time"),
        "shared_blocks": sum(blocks) if None not in blocks else None,
        "shared_read_blocks": plan.get("Shared Read Blocks"),
        "temp_blocks": (plan["Temp Read Blocks"] + plan["Temp Written Blocks"]
                        if "Temp Read Blocks" in plan else None),
        "estimated_cost": plan.get("Total Cost"),
    }


def pg_load(text: str, path: str):
    doc = load_json(text, path)
    doc = doc[0] if isinstance(doc, list) and doc else doc
    if not isinstance(doc, dict) or "Plan" not in doc:
        raise UsageError(f"{path}: no top-level \"Plan\": not PostgreSQL EXPLAIN (FORMAT JSON) output")
    return doc


def pg_analyze(doc, path: str, rep: Report) -> None:
    analyzed = "Actual Loops" in doc["Plan"]
    if not analyzed:
        rep.add("PLAN000", "info", "estimates only: no actual rows or timing", path, 0, "",
                "Run EXPLAIN (ANALYZE, BUFFERS) on a safe copy. It executes the statement.")

    def label(node):
        target = node.get("Index Name") or node.get("Relation Name") or node.get("CTE Name") or ""
        return f"{node['Node Type']} {target}".strip()

    def walk(node, under_limit):
        rep.statements += 1
        loops = node.get("Actual Loops", 0)
        if analyzed and loops == 0:
            return
        under_limit = under_limit or node["Node Type"] == "Limit"
        if analyzed:
            actual, estimate = node["Actual Rows"], node["Plan Rows"]
            ratio = max(actual, 1) / max(estimate, 1)
            # Under LIMIT a node stops early, so fewer rows than estimated is expected.
            if max(actual, estimate) * loops >= MIN_ROWS and (
                    ratio >= MISESTIMATE or (ratio <= 1 / MISESTIMATE and not under_limit)):
                rep.add("PLAN001", "warning",
                        f"{label(node)}: estimated {estimate:g} rows, got {actual:g} per loop", path, 0, "",
                        "Check ANALYZE freshness, correlated columns (CREATE STATISTICS) and opaque predicates.")
            for key in ("Rows Removed by Filter", "Rows Removed by Join Filter", "Rows Removed by Index Recheck"):
                removed = node.get(key, 0)
                if removed * loops >= MIN_ROWS and removed / (removed + actual) >= DISCARD_RATIO:
                    rep.add("PLAN002", "warning",
                            f"{label(node)}: read and discarded about {removed * loops:.0f} rows ({key.lower()})", path, 0,
                            node.get("Filter") or node.get("Join Filter") or "",
                            "An index or rewrite that applies this condition earlier may help, if the query matters enough.")
        sorts = [node] + [w for w in node.get("Workers", []) if isinstance(w, dict)]
        spilled = sum(s.get("Sort Space Used", 0) for s in sorts if s.get("Sort Space Type") == "Disk")
        if spilled:
            rep.add("PLAN003", "warning", f"{label(node)}: sort spilled {spilled} kB to disk", path, 0, "",
                    "Sort fewer or narrower rows, use an index order, or raise work_mem for this statement only.")
        if node.get("Hash Batches", 1) > 1 or node.get("HashAgg Batches", 1) > 1:
            rep.add("PLAN003", "warning", f"{label(node)}: hash table did not fit in memory and used batches", path, 0, "",
                    "Reduce the hashed side, or raise work_mem for this statement only.")
        if node.get("Heap Fetches", 0) * max(loops, 1) >= MIN_ROWS:
            rep.add("PLAN004", "info", f"{label(node)}: {node['Heap Fetches']} heap fetches in an index-only scan", path, 0, "",
                    "The visibility map is stale: check autovacuum on this table.")
        if node.get("Lossy Heap Blocks", 0):
            rep.add("PLAN005", "info", f"{label(node)}: bitmap became lossy", path, 0, "", "work_mem is too small for the bitmap.")
        planned, launched = node.get("Workers Planned"), node.get("Workers Launched")
        if launched is not None and launched < (planned or 0):
            rep.add("PLAN006", "info", f"{label(node)}: {launched} of {planned} parallel workers started", path, 0, "",
                    "Timing depends on free workers: do not compare it with a run that got all of them.")
        for child in node.get("Plans", []):
            walk(child, under_limit)

    walk(doc["Plan"], False)
    execution = doc.get("Execution Time")
    jit = doc.get("JIT", {}).get("Timing", {}).get("Total")
    if execution and jit and jit > execution / 2:
        rep.add("PLAN007", "info", f"JIT compilation took {jit:g} of {execution:g} ms", path, 0, "",
                "For short queries consider a higher jit_above_cost.")


# MySQL --------------------------------------------------------------------------------

def my_load(text: str, path: str):
    doc = load_json(text, path)
    if not isinstance(doc, dict) or not ({"query_block", "operation", "inputs", "query_plan"} & doc.keys()):
        raise UsageError(f"{path}: not MySQL EXPLAIN FORMAT=JSON output")
    return doc.get("query_plan", doc)


def my_totals(doc) -> dict:
    cost = doc.get("query_block", {}).get("cost_info", {}).get("query_cost") or doc.get("estimated_total_cost")
    return {"execution_ms": doc.get("actual_last_row_ms"),
            "estimated_cost": float(cost) if cost is not None else None}


def my_analyze(doc, path: str, rep: Report) -> None:
    if "query_block" in doc:
        rep.add("PLAN000", "info", "estimates only: no actual rows or timing", path, 0, "",
                "Run EXPLAIN ANALYZE on a safe copy. It executes the statement.")
        my_v1(doc["query_block"], path, rep)
    else:
        if "actual_rows" not in doc:
            rep.add("PLAN000", "info", "estimates only: no actual rows or timing", path, 0, "",
                    "Run EXPLAIN ANALYZE on a safe copy. It executes the statement.")
        my_v2(doc, path, rep)


def my_v1(node, path, rep):
    if isinstance(node, list):
        for item in node:
            my_v1(item, path, rep)
        return
    if not isinstance(node, dict):
        return
    table = node.get("table")
    if isinstance(table, dict) and "access_type" in table:
        rep.statements += 1
        rows = table.get("rows_examined_per_scan", 0)
        name = table.get("table_name", "?")
        if table["access_type"] == "ALL" and rows >= MIN_ROWS:
            rep.add("PLAN010", "warning", f"full table scan on {name}, about {rows} rows per scan", path, 0,
                    table.get("attached_condition", ""), "Check whether an index matches the attached condition.")
        if table["access_type"] == "index" and rows >= MIN_ROWS:
            rep.add("PLAN010", "info", f"full index scan on {name}, about {rows} rows per scan", path, 0)
        if table.get("using_join_buffer"):
            rep.add("PLAN011", "info", f"{name} joined through a join buffer ({table['using_join_buffer']})", path, 0, "",
                    "Expected for a hash join. For a selective join, check the index on the join column.")
    if node.get("using_filesort"):
        rep.add("PLAN012", "info", "filesort: the result is sorted after being read", path, 0, "",
                "Matters for large inputs or with LIMIT. An index in ORDER BY order avoids it.")
    if node.get("using_temporary_table"):
        rep.add("PLAN013", "info", "uses an internal temporary table", path, 0)
    for value in node.values():
        my_v1(value, path, rep)


def my_v2(node, path, rep):
    rep.statements += 1
    children = node.get("inputs", [])
    estimate, actual = node.get("estimated_rows"), node.get("actual_rows")
    name = node.get("operation", "?")
    if node.get("access_type") == "table" and max(estimate or 0, actual or 0) >= MIN_ROWS:
        rep.add("PLAN010", "warning", f"{name}: about {actual if actual is not None else estimate:g} rows per loop", path, 0, "",
                "Check whether an index matches the filter above this scan.")
    if estimate is not None and actual is not None and max(estimate, actual) * node.get("actual_loops", 1) >= MIN_ROWS:
        ratio = max(actual, 1) / max(estimate, 1)
        if ratio >= MISESTIMATE or ratio <= 1 / MISESTIMATE:
            rep.add("PLAN001", "warning", f"{name}: estimated {estimate:g} rows, got {actual:g} per loop", path, 0, "",
                    "Check ANALYZE TABLE freshness. A histogram helps skewed columns without an index.")
    for child in children:
        my_v2(child, path, rep)


# SQLite -------------------------------------------------------------------------------

def lite_load(text: str, path: str):
    lines = [ln.strip("|`- \t") for ln in text.splitlines()]
    lines = [ln for ln in lines if ln and ln != "QUERY PLAN"]
    if not any(ln.startswith(("SCAN", "SEARCH", "USE TEMP", "COMPOUND", "CO-ROUTINE", "MATERIALIZE", "MULTI-INDEX"))
               for ln in lines):
        raise UsageError(f"{path}: not SQLite EXPLAIN QUERY PLAN text output")
    return lines


def lite_analyze(lines, path: str, rep: Report) -> None:
    rep.statements += len(lines)
    rep.add("PLAN000", "info", "SQLite reports strategy only: no row counts or timing", path, 0, "",
            "Measure with .timer on and .scanstats on, using realistic data.")
    for line in lines:
        if line.startswith("SCAN") and "CONSTANT ROW" not in line:
            kind = "full index scan" if "INDEX" in line else "full table scan"
            rep.add("PLAN010", "info" if "INDEX" in line else "warning", f"{kind}: {line}", path, 0)
        elif "AUTOMATIC" in line:
            rep.add("PLAN014", "warning", f"index built for this one execution: {line}", path, 0, "",
                    "A permanent index on that column avoids rebuilding it every time.")
        elif line.startswith("USE TEMP B-TREE"):
            rep.add("PLAN012", "info", line.lower(), path, 0)


ENGINES = {
    "postgresql": (pg_load, pg_analyze, pg_totals),
    "mysql": (my_load, my_analyze, my_totals),
    "sqlite": (lite_load, lite_analyze, lambda _: {}),
}


def compare(before: dict, after: dict) -> list[dict]:
    rows = []
    for key in after:
        b, a = before.get(key), after.get(key)
        if b is None or a is None:
            continue
        rows.append({"metric": key, "before": b, "after": a,
                     "change_pct": round((a - b) / b * 100, 1) if b else None})
    return rows


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("file", help="saved plan, or - for stdin")
    parser.add_argument("--engine", required=True, choices=sorted(ENGINES))
    parser.add_argument("--baseline", help="earlier plan of the same query, to compare totals")
    parser.add_argument("--json", action="store_true", help="JSON on stdout instead of text")
    parser.add_argument("--fail-on", choices=SEVERITIES, default="warning",
                        help="lowest severity that makes the exit code 1 (default: warning)")
    args = parser.parse_args(argv)
    load, analyze, totals = ENGINES[args.engine]
    rep = Report("analyze_plan", note=NOTE)
    try:
        plan = load(read_source(args.file), args.file)
        analyze(plan, args.file, rep)
        summary = totals(plan)
        delta = compare(totals(load(read_source(args.baseline), args.baseline)), summary) if args.baseline else []
    except UsageError as err:
        print(f"analyze_plan: {err}", file=sys.stderr)
        return EXIT_USAGE
    except (KeyError, TypeError, AttributeError) as err:
        print(f"analyze_plan: unexpected plan structure ({type(err).__name__}: {err})", file=sys.stderr)
        return EXIT_USAGE
    if args.json:
        print(json.dumps({**json.loads(rep.render(True)), "totals": summary, "comparison": delta}, indent=2))
    else:
        for key, value in summary.items():
            if value is not None:
                print(f"{key}: {value:g}")
        for row in delta:
            change = "n/a" if row["change_pct"] is None else f"{row['change_pct']:+g}%"
            print(f"baseline {row['metric']}: {row['before']:g} -> {row['after']:g} ({change})")
        print(rep.render(False).replace("statement(s)", "plan node(s)").replace(":0: ", ": "))
    return rep.exit_code(args.fail_on)


if __name__ == "__main__":
    sys.exit(main())
