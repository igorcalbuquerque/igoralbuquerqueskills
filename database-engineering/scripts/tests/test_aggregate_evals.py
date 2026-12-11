import json

import aggregate_evals


def run(case, arm, n, passed, total=4, status="scored", model="m", tokens=100):
    checks = [{"id": f"c{i}", "dimension": "correctness" if i < 2 else "concurrency", "passed": i < passed}
              for i in range(total)]
    return {"case": case, "arm": arm, "run": n, "status": status, "checks": checks,
            "conditions": {"model": model}, "metrics": {"total_tokens": tokens, "cost_usd": 0.5}}


def both(passed_without, passed_with):
    return [run("a", "without_skill", i, p) for i, p in enumerate(passed_without)] + \
           [run("a", "with_skill", i, p) for i, p in enumerate(passed_with)]


def test_mean_stdev_and_delta():
    data = aggregate_evals.aggregate(both([2, 2, 4], [4, 4, 4]), ["a", "b"])
    arms = data["cases"]["a"]["arms"]
    assert arms["without_skill"]["pass_rate"] == {"mean": 0.6667, "stdev": 0.2887, "n": 3}
    assert data["cases"]["a"]["delta"]["pass_rate"] == 0.3333
    assert data["cases"]["a"]["non_discriminating_checks"] == ["c0", "c1"]
    assert data["dimensions"]["correctness"]["with_skill"]["pass_rate"] == 1
    assert data["implemented_not_executed"] == ["b"]
    assert data["warnings"] == []


def test_mixed_models_are_not_compared():
    runs = [run("a", "without_skill", 0, 2), run("a", "with_skill", 0, 4, model="other")]
    data = aggregate_evals.aggregate(runs, [])
    assert data["cases"]["a"]["delta"] == {}
    assert data["overall_delta"] == {}
    assert any("different conditions" in w for w in data["warnings"])


def test_failed_runs_are_listed_not_scored():
    runs = both([2], [4]) + [run("a", "with_skill", 9, 0, status="error")]
    data = aggregate_evals.aggregate(runs, [])
    assert data["cases"]["a"]["arms"]["with_skill"]["pass_rate"]["n"] == 1
    assert len(data["failed_runs"]) == 1
    assert any("fewer than 3" in w for w in data["warnings"])


def test_cli(tmp_path, capsys):
    assert aggregate_evals.main([str(tmp_path)]) == 2
    for i, r in enumerate(both([2], [4])):
        (tmp_path / str(i)).mkdir()
        (tmp_path / str(i) / "result.json").write_text(json.dumps(r))
    assert aggregate_evals.main([str(tmp_path)]) == 0
    assert "| a | 1 / 1 | 50 | 100 | +50 |" in capsys.readouterr().out
    (tmp_path / "0" / "result.json").write_text("{}")
    assert aggregate_evals.main([str(tmp_path)]) == 2
