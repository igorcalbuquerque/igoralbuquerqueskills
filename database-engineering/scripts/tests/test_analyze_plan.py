"""The fixtures are real plans captured from PostgreSQL 18, MySQL 8.4 and SQLite 3.54."""
import json
from pathlib import Path

import pytest

import analyze_plan
from _report import Report

PLANS = Path(__file__).parent / "fixtures" / "plans"


def rules(engine, name):
    load, analyze, _ = analyze_plan.ENGINES[engine]
    rep = Report("t")
    analyze(load((PLANS / name).read_text(), name), name, rep)
    return {f.rule for f in rep.findings}


@pytest.mark.parametrize("engine, name, expected", [
    ("postgresql", "pg_seq.json", {"PLAN002"}),
    ("postgresql", "pg_idx.json", set()),
    ("postgresql", "pg_sort.json", {"PLAN003"}),
    ("postgresql", "pg_nl.json", {"PLAN002"}),
    ("postgresql", "pg_noanalyze.json", {"PLAN000"}),
    ("mysql", "my_v1.json", {"PLAN000", "PLAN010", "PLAN012"}),
    ("mysql", "my_v2.json", {"PLAN000", "PLAN010"}),
    ("mysql", "my_v2a.json", {"PLAN001", "PLAN010"}),
    ("sqlite", "sqlite.txt", {"PLAN000", "PLAN010", "PLAN012"}),
])
def test_real_plans(engine, name, expected):
    assert rules(engine, name) == expected


def node(**extra):
    return {"Node Type": "Seq Scan", "Plan Rows": 1, "Actual Rows": 1, "Actual Loops": 1, "Total Cost": 1, **extra}


def pg_rules(plan, **doc):
    rep = Report("t")
    analyze_plan.pg_analyze({"Plan": plan, **doc}, "t", rep)
    return {f.rule for f in rep.findings}


def test_misestimate_counts_loops_and_respects_limit():
    assert pg_rules(node(**{"Plan Rows": 1, "Actual Rows": 50, "Actual Loops": 100})) == {"PLAN001"}
    over = node(**{"Plan Rows": 100000, "Actual Rows": 10})
    assert pg_rules(over) == {"PLAN001"}
    assert pg_rules({**node(), "Node Type": "Limit", "Plans": [over]}) == set()


def test_never_executed_node_is_skipped():
    assert pg_rules(node(Plans=[node(**{"Plan Rows": 1e6, "Actual Rows": 0, "Actual Loops": 0})])) == set()


def test_batches_heap_fetches_jit():
    assert pg_rules(node(**{"Hash Batches": 4})) == {"PLAN003"}
    assert pg_rules(node(**{"Heap Fetches": 5000})) == {"PLAN004"}
    assert pg_rules(node(), **{"Execution Time": 100, "JIT": {"Timing": {"Total": 80}}}) == {"PLAN007"}


def test_baseline_comparison(capsys):
    code = analyze_plan.main(["--engine", "postgresql", "--json", "--baseline", str(PLANS / "pg_seq.json"),
                              str(PLANS / "pg_idx.json")])
    data = json.loads(capsys.readouterr().out)
    blocks = next(r for r in data["comparison"] if r["metric"] == "shared_blocks")
    assert code == 0 and blocks["before"] == 3279 and blocks["after"] == 201


def test_bad_input(tmp_path):
    f = tmp_path / "p"
    for text in ("not json", "[]", '{"a": 1}', '[{"Plan": {}}]'):
        f.write_text(text)
        assert analyze_plan.main(["--engine", "postgresql", str(f)]) == 2, text
    assert analyze_plan.main(["--engine", "mysql", str(PLANS / "pg_idx.json")]) == 2
    assert analyze_plan.main(["--engine", "sqlite", str(PLANS / "pg_idx.json")]) == 2
