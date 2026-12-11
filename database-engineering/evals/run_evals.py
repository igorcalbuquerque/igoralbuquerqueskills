#!/usr/bin/env python3
"""Run the evaluation cases with and without the skill, and score them with their verifiers.

  uv run --no-project --with-requirements evals/requirements.txt evals/run_evals.py selftest
  uv run --no-project --with-requirements evals/requirements.txt evals/run_evals.py run \\
      --out ../eval-results --model claude-sonnet-5-5 --runs 3 --case inventory-concurrency
  uv run scripts/aggregate_evals.py ../eval-results --cases evals/cases

selftest  applies each case's known-good and known-bad solutions and checks that the verifier
          accepts the first and rejects the second. Uses Docker, costs nothing.
rescore   runs the verifiers again on the projects saved by `run`. Use it after correcting a
          verifier, so that both arms are scored by the same rules. Uses Docker, costs nothing.
run       starts Claude Code headless (claude -p) once per case, arm and repetition. These are
          billed model runs on the account logged in on this machine. Existing results are kept
          and skipped, so an interrupted batch can be resumed.

Both arms get the same prompt, files, tools, model, budget, Python environment and a fresh
database. The only difference is .claude/skills/database-engineering in the workspace, copied
without evals/. Personal settings, CLAUDE.md, hooks, other installed skills and MCP servers are
excluded. The agent runs shell commands on this machine as you, in a temporary directory.

Exit codes: 0 done; 1 a selftest failed or a run could not be scored; 2 bad usage.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import yaml

EVALS = Path(__file__).resolve().parent
SKILL = EVALS.parent
sys.path.insert(0, str(EVALS / "fixtures"))
from harness import InfrastructureError, services  # noqa: E402

TOOLS = "Bash,Read,Write,Edit,Glob,Grep,Skill"
ARMS = ("without_skill", "with_skill")


def load_case(directory: Path) -> dict:
    spec = yaml.safe_load((directory / "spec.yaml").read_text(encoding="utf-8"))
    text = (directory / "prompt.md").read_text(encoding="utf-8")
    prompt = text.split("\n---\n", 1)[1].strip() if text.startswith("---\n") else text.strip()
    return {**spec, "name": directory.name, "dir": directory, "prompt": prompt}


def select_cases(patterns) -> list[dict]:
    directories = sorted(p.parent for p in (EVALS / "cases").glob("*/spec.yaml"))
    if patterns:
        unknown = set(patterns) - {d.name for d in directories}
        if unknown:
            sys.exit(f"run_evals: unknown case: {', '.join(sorted(unknown))}")
        directories = [d for d in directories if d.name in patterns]
    return [load_case(d) for d in directories]


def populate(case: dict, workdir: Path, overlay: str | None = None) -> None:
    shutil.copytree(case["dir"] / "files", workdir, dirs_exist_ok=True)
    if overlay:
        shutil.copytree(case["dir"] / "solutions" / overlay, workdir, dirs_exist_ok=True)


def verify(case: dict, workdir: Path) -> list[dict]:
    """Score the files in workdir against fresh services, in a separate process."""
    with services(case["services"]) as env:
        result = subprocess.run(
            [sys.executable, str(case["dir"] / "verify.py"), str(workdir)], capture_output=True, text=True,
            timeout=900, env={**os.environ, **env, "PYTHONDONTWRITEBYTECODE": "1"}, cwd=workdir)
    marker = result.stdout.rfind("@@CHECKS@@")
    if marker < 0:
        raise RuntimeError(f"verifier crashed: {result.stderr.strip()[-800:]}")
    checks = json.loads(result.stdout[marker + len("@@CHECKS@@"):])
    expected = [c["id"] for c in case["checks"]]
    if [c["id"] for c in checks] != expected:
        raise RuntimeError(f"verifier reported {[c['id'] for c in checks]}, spec.yaml declares {expected}")
    return checks


def selftest(args) -> int:
    failed = False
    for case in select_cases(args.case):
        for solution in sorted(p.name for p in (case["dir"] / "solutions").iterdir()):
            expect_fail = set(case["known_bad"].get(solution, []))
            with tempfile.TemporaryDirectory(prefix="dbeng-selftest-") as tmp:
                workdir = Path(tmp) / "project"
                populate(case, workdir, solution)
                try:
                    checks = verify(case, workdir)
                except (InfrastructureError, RuntimeError, subprocess.TimeoutExpired) as err:
                    print(f"ERROR  {case['name']}/{solution}: {err}")
                    failed = True
                    continue
            got_fail = {c["id"] for c in checks if not c["passed"]}
            # A bad solution must fail at least the checks it was written to fail.
            # It must also pass half of the others, or it is simply broken and shows nothing about them.
            others = len(checks) - len(expect_fail)
            ok = expect_fail <= got_fail and len(got_fail - expect_fail) * 2 <= others if expect_fail else not got_fail
            failed |= not ok
            print(f"{'ok    ' if ok else 'FAILED'} {case['name']}/{solution}: {len(checks) - len(got_fail)}/{len(checks)} "
                  f"passed, failed: {', '.join(sorted(got_fail)) or 'none'}")
            if not ok:
                for c in checks:
                    if not c["passed"] or c["id"] in expect_fail:
                        print(f"         {c['id']}: passed={c['passed']} {c['detail']}")
    return 1 if failed else 0


def install_skill(workdir: Path) -> None:
    ignore = shutil.ignore_patterns("evals", "tests", "__pycache__", ".pytest_cache", "README.md")
    shutil.copytree(SKILL, workdir / ".claude" / "skills" / SKILL.name, ignore=ignore)


def skill_digest() -> str:
    digest = hashlib.sha256()
    for path in sorted(SKILL.rglob("*")):
        relative = path.relative_to(SKILL)
        if path.is_file() and relative.parts[0] not in {"evals", "README.md"} and "__pycache__" not in relative.parts \
                and "tests" not in relative.parts:
            digest.update(str(relative).encode() + path.read_bytes())
    return digest.hexdigest()[:16]


def parse_transcript(path: Path) -> dict:
    info = {"result": None, "loaded": False, "references": set(), "scripts": set(), "model": None, "skills": []}
    for line in path.read_text(encoding="utf-8").splitlines():
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            continue
        if event.get("type") == "system" and event.get("subtype") == "init":
            info["model"], info["skills"] = event.get("model"), event.get("skills", [])
        if event.get("type") == "result":
            info["result"] = event
        if event.get("type") != "assistant":
            continue
        for block in event["message"].get("content", []):
            if block.get("type") != "tool_use":
                continue
            payload = json.dumps(block.get("input", {}))
            if block["name"] == "Skill" and SKILL.name in payload or f"{SKILL.name}/SKILL.md" in payload:
                info["loaded"] = True
            for group in ("references", "scripts"):
                for path_ in (SKILL / group).rglob("*.*"):
                    relative = str(path_.relative_to(SKILL))
                    # Agents also change directory first and then use a path relative to the group.
                    if relative in payload or (SKILL.name in payload and str(path_.relative_to(SKILL / group)) in payload):
                        info[group].add(relative)
    return info


def run_once(case: dict, arm: str, number: int, args, target: Path) -> bool:
    conditions = {"model": args.model, "max_budget_usd": args.max_budget_usd, "timeout_s": args.timeout,
                  "tools": TOOLS, "effort": args.effort, "claude_code": args.version,
                  "prompt_sha": hashlib.sha256(case["prompt"].encode()).hexdigest()[:16]}
    record = {"case": case["name"], "arm": arm, "run": number, "status": "error", "reason": "", "checks": [],
              "conditions": conditions, "metrics": {}, "skill": {"digest": skill_digest()} if arm == "with_skill" else None}
    target.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="dbeng-run-") as tmp:
        workdir = Path(tmp) / "project"
        populate(case, workdir)
        if arm == "with_skill":
            install_skill(workdir)
        # A repository root stops Claude Code from looking for configuration in parent directories.
        subprocess.run(["git", "init", "-q", str(workdir)], check=True)
        command = ["claude", "-p", "--model", args.model, "--setting-sources", "project", "--strict-mcp-config",
                   "--no-session-persistence", "--output-format", "stream-json", "--verbose", "--tools", TOOLS,
                   "--allowedTools", TOOLS, "--disallowedTools", "Bash(docker:*),Bash(git push:*)",
                   "--max-budget-usd", str(args.max_budget_usd)]
        if args.effort:
            command += ["--effort", args.effort]
        started = time.monotonic()
        try:
            with services(case["services"]) as env, open(target / "transcript.jsonl", "w", encoding="utf-8") as out:
                path = f"{Path(sys.executable).parent}{os.pathsep}{os.environ['PATH']}"
                process = subprocess.run(
                    command, input=case["prompt"], stdout=out, stderr=subprocess.PIPE, text=True, timeout=args.timeout,
                    cwd=workdir, env={**os.environ, **env, "PATH": path, "CLAUDE_CODE_DISABLE_AUTO_MEMORY": "1",
                                      "PYTHONDONTWRITEBYTECODE": "1"})
            info = parse_transcript(target / "transcript.jsonl")
            result = info["result"]
            if result is None:
                raise RuntimeError(f"no result event: {process.stderr.strip()[-300:]}")
            usage = result.get("usage", {})
            record["metrics"] = {
                "duration_s": round(time.monotonic() - started, 1), "turns": result.get("num_turns"),
                "cost_usd": result.get("total_cost_usd"), "output_tokens": usage.get("output_tokens"),
                "total_tokens": sum(usage.get(k) or 0 for k in ("input_tokens", "output_tokens", "cache_read_input_tokens",
                                                               "cache_creation_input_tokens"))}
            record["model_reported"] = info["model"]
            if arm == "with_skill":
                record["skill"] |= {"loaded": info["loaded"], "references": sorted(info["references"]),
                                    "scripts": sorted(info["scripts"])}
            leaked = SKILL.name in info["skills"]
            if leaked != (arm == "with_skill"):
                raise RuntimeError(f"skill listed={leaked} in arm {arm}: the arms are contaminated")
            if result.get("is_error") and result.get("subtype") != "error_max_budget_usd":
                raise RuntimeError(f"agent error: {result.get('subtype')} {str(result.get('result'))[:200]}")
            shutil.copytree(workdir, target / "project", dirs_exist_ok=True,
                            ignore=shutil.ignore_patterns(".git", ".claude", "__pycache__", ".pytest_cache"))
            # Budget exhaustion is an outcome of the run: score what was delivered.
            record["reason"] = "budget exhausted" if result.get("is_error") else ""
            (target / "final_message.md").write_text(str(result.get("result", "")), encoding="utf-8")
            record["checks"] = verify(case, workdir)
            record["status"] = "scored"
        except InfrastructureError as err:
            record.update(status="blocked", reason=str(err))
        except subprocess.TimeoutExpired as err:
            record.update(status="timeout", reason=f"timed out after {err.timeout}s")
        except RuntimeError as err:
            record.update(reason=str(err))
    (target / "result.json").write_text(json.dumps(record, indent=2), encoding="utf-8")
    passed = sum(c["passed"] for c in record["checks"])
    print(f"{case['name']:28} {arm:14} run {number}: {record['status']} {passed}/{len(record['checks'])} "
          f"${record['metrics'].get('cost_usd') or 0:.2f} {record['metrics'].get('duration_s', 0):.0f}s {record['reason']}",
          flush=True)
    return record["status"] == "scored"


def run(args) -> int:
    version = subprocess.run(["claude", "--version"], capture_output=True, text=True, check=False)
    if version.returncode:
        sys.exit("run_evals: the claude command is required for `run`")
    args.version = version.stdout.strip()
    ok = True
    for number in range(1, args.runs + 1):
        for case in select_cases(args.case):
            for arm in args.arm or ARMS:
                target = args.out / case["name"] / arm / f"run-{number}"
                existing = target / "result.json"
                if existing.exists() and json.loads(existing.read_text())["status"] == "scored":
                    continue
                ok &= run_once(case, arm, number, args, target)
    return 0 if ok else 1


def rescore(args) -> int:
    ok = True
    cases = {c["name"]: c for c in select_cases(args.case)}
    for path in sorted(args.out.rglob("result.json")):
        record = json.loads(path.read_text(encoding="utf-8"))
        if record["case"] not in cases or not (path.parent / "project").is_dir():
            continue
        with tempfile.TemporaryDirectory(prefix="dbeng-rescore-") as tmp:
            workdir = Path(tmp) / "project"
            shutil.copytree(path.parent / "project", workdir)
            try:
                record.update(checks=verify(cases[record["case"]], workdir), status="scored")
            except (InfrastructureError, RuntimeError, subprocess.TimeoutExpired) as err:
                print(f"{path}: {err}")
                ok = False
                continue
        path.write_text(json.dumps(record, indent=2), encoding="utf-8")
        failed = [c["id"] for c in record["checks"] if not c["passed"]]
        print(f"{record['case']:28} {record['arm']:14} run {record['run']}: failed {', '.join(failed) or 'none'}")
    return 0 if ok else 1


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True)
    test = commands.add_parser("selftest", help="check the verifiers, no model runs")
    test.add_argument("--case", action="append")
    again = commands.add_parser("rescore", help="score saved projects again, no model runs")
    again.add_argument("--case", action="append")
    again.add_argument("--out", type=Path, required=True)
    runs = commands.add_parser("run", help="billed model runs")
    runs.add_argument("--case", action="append", help="repeatable; default: every case")
    runs.add_argument("--arm", action="append", choices=ARMS)
    runs.add_argument("--out", type=Path, required=True)
    runs.add_argument("--model", required=True, help="full model id, the same for both arms")
    runs.add_argument("--effort", choices=["low", "medium", "high", "xhigh", "max"])
    runs.add_argument("--runs", type=int, default=3)
    runs.add_argument("--max-budget-usd", type=float, default=3.0, help="per run")
    runs.add_argument("--timeout", type=int, default=1200, help="seconds per run")
    args = parser.parse_args()
    return {"selftest": selftest, "rescore": rescore, "run": run}[args.command](args)


if __name__ == "__main__":
    sys.exit(main())
