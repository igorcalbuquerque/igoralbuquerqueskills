#!/usr/bin/env python3
# /// script
# requires-python = ">=3.10"
# dependencies = []
# ///
"""Aggregate evaluation runs into a with-skill versus without-skill comparison.

  uv run scripts/aggregate_evals.py path/to/results
  uv run scripts/aggregate_evals.py path/to/results --cases evals/cases --json

Reads every result.json below the results directory, as written by evals/run_evals.py.
With --cases, cases that have no scored run are listed instead of silently missing.

Exit codes: 0 report produced; 2 bad usage or input; 3 report produced, but arms are not
comparable (mixed models, budgets or prompts) or some runs failed.

Limits: reports mean and sample standard deviation, not significance. With few runs a
difference smaller than the spread is noise. Failed runs are counted, never scored.
"""

from __future__ import annotations

import argparse
import json
import statistics
import sys
from collections import defaultdict
from pathlib import Path

from _report import EXIT_INCOMPLETE, EXIT_OK, EXIT_USAGE, UsageError

ARMS = ("without_skill", "with_skill")
REQUIRED = {"case", "arm", "run", "status", "checks", "conditions", "metrics"}
METRICS = ("total_tokens", "output_tokens", "cost_usd", "duration_s", "turns")


def load(results: Path) -> list[dict]:
    runs = []
    for path in sorted(results.rglob("result.json")):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except json.JSONDecodeError as err:
            raise UsageError(f"{path}: invalid JSON ({err})") from err
        missing = REQUIRED - data.keys()
        if missing:
            raise UsageError(f"{path}: missing {', '.join(sorted(missing))}")
        if data["arm"] not in ARMS:
            raise UsageError(f"{path}: unknown arm {data['arm']!r}")
        if data["status"] == "scored" and not data["checks"]:
            raise UsageError(f"{path}: scored run without checks")
        runs.append(data)
    if not runs:
        raise UsageError(f"{results}: no result.json found")
    return runs


def stats(values: list[float]) -> dict | None:
    values = [v for v in values if v is not None]
    if not values:
        return None
    return {"mean": round(statistics.fmean(values), 4),
            "stdev": round(statistics.stdev(values), 4) if len(values) > 1 else None,
            "n": len(values)}


def pass_rate(run: dict) -> float:
    return sum(c["passed"] for c in run["checks"]) / len(run["checks"])


def summarize(runs: list[dict]) -> dict:
    out = {"pass_rate": stats([pass_rate(r) for r in runs])}
    for metric in METRICS:
        out[metric] = stats([r["metrics"].get(metric) for r in runs])
    return out


def delta(arms: dict) -> dict:
    out = {}
    for key in ("pass_rate", *METRICS):
        a, b = (arms.get(arm, {}).get(key) for arm in ARMS)
        if a and b:
            out[key] = round(b["mean"] - a["mean"], 4)
    return out


def aggregate(runs: list[dict], case_names: list[str]) -> dict:
    scored = [r for r in runs if r["status"] == "scored"]
    by_case = defaultdict(lambda: defaultdict(list))
    for run in scored:
        by_case[run["case"]][run["arm"]].append(run)

    warnings, cases = [], {}
    for case, arms in sorted(by_case.items()):
        summary = {arm: summarize(rs) for arm, rs in arms.items()}
        conditions = {json.dumps(r["conditions"], sort_keys=True) for rs in arms.values() for r in rs}
        comparable = len(conditions) == 1 and set(arms) == set(ARMS)
        if len(conditions) > 1:
            warnings.append(f"{case}: runs used different conditions, so the arms are not comparable")
        if set(arms) != set(ARMS):
            warnings.append(f"{case}: only {', '.join(arms)} has scored runs")
        checks = defaultdict(dict)
        for arm, rs in arms.items():
            for check_id in {c["id"] for r in rs for c in r["checks"]}:
                hits = [c["passed"] for r in rs for c in r["checks"] if c["id"] == check_id]
                checks[check_id][arm] = round(sum(hits) / len(hits), 4)
        same = sorted(k for k, v in checks.items() if len(v) == 2 and set(v.values()) in ({1.0}, {0.0}))
        cases[case] = {"arms": summary, "comparable": comparable, "delta": delta(summary) if comparable else {},
                       "checks": dict(sorted(checks.items())), "non_discriminating_checks": same}

    dimensions = defaultdict(dict)
    comparable_runs = [r for r in scored if cases[r["case"]]["comparable"]]
    for arm in ARMS:
        hits = defaultdict(list)
        for run in comparable_runs:
            if run["arm"] == arm:
                for check in run["checks"]:
                    hits[check["dimension"]].append(check["passed"])
        for dimension, values in hits.items():
            dimensions[dimension][arm] = {"pass_rate": round(sum(values) / len(values), 4), "checks": len(values)}

    # Every case weighs the same, whatever its number of runs or checks.
    overall = {}
    for arm in ARMS:
        means = [c["arms"][arm] for c in cases.values() if c["comparable"]]
        overall[arm] = {k: stats([m[k]["mean"] for m in means if m[k]]) for k in ("pass_rate", *METRICS)} if means else {}

    failed = [{"case": r["case"], "arm": r["arm"], "run": r["run"], "status": r["status"], "reason": r.get("reason", "")}
              for r in runs if r["status"] != "scored"]
    if failed:
        warnings.append(f"{len(failed)} run(s) failed and are not scored")
    if any(s["pass_rate"]["n"] < 3 for c in cases.values() for s in c["arms"].values()):
        warnings.append("fewer than 3 runs in some arms: treat differences as indicative only")
    return {"overall": overall, "overall_delta": delta(overall), "dimensions": dict(sorted(dimensions.items())),
            "cases": cases, "failed_runs": failed, "implemented_not_executed": sorted(set(case_names) - set(cases)),
            "warnings": warnings}


def cell(value, scale=1.0, digits=0):
    if not value:
        return "n/a"
    spread = "" if value["stdev"] is None else f" ± {value['stdev'] * scale:.{digits}f}"
    return f"{value['mean'] * scale:.{digits}f}{spread}"


def markdown(data: dict) -> str:
    lines = ["# Evaluation results", "",
             "Mean ± sample standard deviation. Pass rate is the share of executable checks passed.", "",
             "| Case | Runs (without / with) | Pass % without | Pass % with | Delta | Tokens without | Tokens with | Seconds without | Seconds with |",
             "|---|---|---|---|---|---|---|---|---|"]
    for name, case in data["cases"].items():
        a, b = (case["arms"].get(arm, {}) for arm in ARMS)
        runs = " / ".join(str(x["pass_rate"]["n"]) if x else "0" for x in (a, b))
        change = f"{case['delta']['pass_rate'] * 100:+.0f}" if case["delta"] else "n/a"
        lines.append(f"| {name} | {runs} | {cell(a.get('pass_rate'), 100)} | {cell(b.get('pass_rate'), 100)} | {change} | "
                     f"{cell(a.get('total_tokens'))} | {cell(b.get('total_tokens'))} | "
                     f"{cell(a.get('duration_s'))} | {cell(b.get('duration_s'))} |")
    lines += ["", "## By dimension", "", "| Dimension | Without | With | Checks (without / with) |", "|---|---|---|---|"]
    for name, arms in data["dimensions"].items():
        a, b = (arms.get(arm) for arm in ARMS)
        lines.append(f"| {name} | {a['pass_rate']:.0%} | {b['pass_rate']:.0%} | {a['checks']} / {b['checks']} |"
                     if a and b else f"| {name} | n/a | n/a | n/a |")
    for title, items in (
        ("Checks that did not discriminate", [f"{n}: {', '.join(c['non_discriminating_checks'])}"
                                              for n, c in data["cases"].items() if c["non_discriminating_checks"]]),
        ("Implemented but not executed", data["implemented_not_executed"]),
        ("Failed runs", [f"{f['case']} {f['arm']} run {f['run']}: {f['status']} {f['reason']}" for f in data["failed_runs"]]),
        ("Warnings", data["warnings"])):
        if items:
            lines += ["", f"## {title}", "", *(f"- {i}" for i in items)]
    return "\n".join(lines)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("results", type=Path)
    parser.add_argument("--cases", type=Path, help="evals/cases directory, to list cases without results")
    parser.add_argument("--json", action="store_true", help="JSON on stdout instead of Markdown")
    args = parser.parse_args(argv)
    try:
        for path in filter(None, (args.results, args.cases)):
            if not path.is_dir():
                raise UsageError(f"{path}: not a directory")
        names = [p.parent.name for p in args.cases.glob("*/spec.yaml")] if args.cases else []
        data = aggregate(load(args.results), names)
    except UsageError as err:
        print(f"aggregate_evals: {err}", file=sys.stderr)
        return EXIT_USAGE
    print(json.dumps(data, indent=2) if args.json else markdown(data))
    incomplete = data["failed_runs"] or any(not c["comparable"] for c in data["cases"].values())
    return EXIT_INCOMPLETE if incomplete else EXIT_OK


if __name__ == "__main__":
    sys.exit(main())
