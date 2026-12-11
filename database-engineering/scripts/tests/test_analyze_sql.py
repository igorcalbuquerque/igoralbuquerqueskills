import json

import pytest

import analyze_sql
from _report import Report


def rules(sql, engine_dialect="postgres"):
    rep = Report("t")
    analyze_sql.analyze_sql_text(sql, engine_dialect, "t.sql", rep)
    return {f.rule for f in rep.findings}


def py_rules(code):
    rep = Report("t")
    analyze_sql.analyze_python_text(code, "t.py", rep)
    return {f.rule for f in rep.findings}


@pytest.mark.parametrize("sql, rule", [
    ("DROP TABLE t", "SQL001"),
    ("TRUNCATE t", "SQL001"),
    ("ALTER TABLE t DROP COLUMN a", "SQL001"),
    ("DELETE FROM t", "SQL002"),
    ("UPDATE t SET a = 1", "SQL002"),
    ("DELETE FROM t WHERE 1 = 1", "SQL002"),
    ("DELETE FROM t WHERE true", "SQL002"),
    ("WITH d AS (DELETE FROM t RETURNING id) SELECT count(*) FROM d", "SQL002"),
    ("SELECT * FROM t WHERE id = 1", "SQL003"),
    ("SELECT id FROM t", "SQL004"),
    ("SELECT id FROM t WHERE a = 1 LIMIT 10", "SQL005"),
    ("SELECT id FROM t ORDER BY id LIMIT 10 OFFSET 20", "SQL006"),
    ("SELECT id FROM t WHERE date(created_at) = '2026-01-01'", "SQL007"),
    ("SELECT id FROM t WHERE created_at::date >= '2026-01-01'", "SQL007"),
    ("SELECT a.id FROM a JOIN b ON lower(a.x) = b.x WHERE a.id = 1", "SQL007"),
    ("SELECT id FROM t WHERE name LIKE '%x'", "SQL008"),
    ("SELECT id FROM t WHERE id NOT IN (SELECT tid FROM u)", "SQL009"),
    ("SELECT a.id FROM a, b WHERE a.id = 1", "SQL010"),
    ("SELECT id FROM t WHERE a = NULL", "SQL011"),
    ("CREATE TABLE t (unit_price double precision)", "SQL012"),
    ("SELECT o.id FROM o LEFT JOIN c ON c.id = o.cid WHERE c.name = 'x'", "SQL013"),
])
def test_rule_fires(sql, rule):
    assert rule in rules(sql)


@pytest.mark.parametrize("sql", [
    "DELETE FROM t WHERE id = 1",
    "UPDATE t SET a = NULL WHERE id = 1",
    "SELECT count(*) FROM t",
    "SELECT region, sum(x) FROM t GROUP BY region",
    "SELECT id FROM t WHERE created_at >= now() - interval '1 day' ORDER BY id LIMIT 10",
    "SELECT id FROM t WHERE EXISTS (SELECT 1 FROM u WHERE u.tid = t.id)",
    "SELECT a.id FROM a, b WHERE a.id = b.id",
    "SELECT a.id FROM a CROSS JOIN b WHERE a.id = 1",
    "SELECT o.id FROM o LEFT JOIN c ON c.id = o.cid WHERE c.id IS NULL",
    "SELECT o.id FROM o LEFT JOIN c ON c.id = o.cid WHERE o.status = 'x'",
    "SELECT id FROM t WHERE id NOT IN (1, 2)",
    "SELECT id FROM t WHERE name LIKE 'x%'",
    "CREATE TABLE t (total numeric(12, 2), weight double precision)",
    "SELECT id FROM t WHERE id = 1 LIMIT 1",
])
def test_clean_sql_stays_clean(sql):
    assert rules(sql) == set()


def test_semicolons_inside_strings_do_not_split():
    rep = Report("t")
    analyze_sql.analyze_sql_text("SELECT id FROM t WHERE a = 'x; DROP TABLE t';\nDELETE FROM u", "postgres", "t", rep)
    assert rep.statements == 2
    assert [(f.rule, f.line) for f in rep.findings] == [("SQL002", 2)]


def test_unparsed_sql_is_reported_not_ignored():
    rep = Report("t")
    analyze_sql.analyze_sql_text("DO $$ BEGIN DELETE FROM t; END $$", "postgres", "t", rep)
    assert len(rep.not_analyzed) == 1
    assert rep.exit_code("warning") == 3


@pytest.mark.parametrize("code", [
    "def f(c, x):\n    c.execute(f'SELECT id FROM t WHERE a = {x}')",
    "def f(c, x):\n    c.execute('SELECT id FROM t WHERE a = ' + x)",
    "def f(c, x):\n    c.execute('SELECT id FROM t WHERE a = %s' % x)",
    "def f(c, x):\n    c.execute('SELECT id FROM t WHERE a = {}'.format(x))",
    "def f(c, x):\n    q = f'SELECT id FROM {x}'\n    c.execute(q)",
    "def f(c, x):\n    q = 'SELECT id FROM t'\n    q += f' WHERE a = {x}'\n    c.execute(q)",
    "def f(c, x):\n    c.execute(text(f'SELECT id FROM t WHERE a = {x}'))",
])
def test_dynamic_sql_detected(code):
    assert "PY001" in py_rules(code)


@pytest.mark.parametrize("code", [
    "def f(c, x):\n    c.execute('SELECT id FROM t WHERE a = %s', (x,))",
    "def f(c, x):\n    c.execute('SELECT id ' + 'FROM t WHERE a = %s', (x,))",
    "def f(c, x):\n    c.execute(sql.SQL('SELECT id FROM {}').format(sql.Identifier(x)))",
    "def f(c, x):\n    c.execute(text('SELECT id FROM t WHERE a = :a'), {'a': x})",
    "def f(pool, jobs):\n    for j in jobs:\n        pool.execute(j)",
])
def test_safe_python_stays_clean(code):
    assert py_rules(code) == set()


def test_query_in_loop():
    body = "def f(c, ids):\n    for i in ids:\n        c.{}('SELECT id FROM t WHERE a = %s', (i,))"
    assert py_rules(body.format("execute")) == {"PY002"}
    assert py_rules(body.format("executemany")) == set()


def test_cli_json_and_exit_codes(tmp_path, capsys):
    f = tmp_path / "q.sql"
    f.write_text("DELETE FROM t")
    assert analyze_sql.main(["--engine", "mysql", "--json", str(f)]) == 1
    data = json.loads(capsys.readouterr().out)
    assert data["findings"][0]["rule"] == "SQL002"
    f.write_text("SELECT id FROM t WHERE id = 1")
    assert analyze_sql.main(["--engine", "mysql", str(f)]) == 0
    f.write_text("-- only a comment")
    assert analyze_sql.main(["--engine", "mysql", str(f)]) == 2
    assert analyze_sql.main(["--engine", "mysql", str(tmp_path / "missing.sql")]) == 2
    f.write_text("SELECT id FROM t WHERE id = 1 ORDER BY id LIMIT 5 OFFSET 5")
    assert analyze_sql.main(["--engine", "mysql", str(f)]) == 0
    assert analyze_sql.main(["--engine", "mysql", "--fail-on", "info", str(f)]) == 1
