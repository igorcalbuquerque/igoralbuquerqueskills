import pytest

import check_migration
from _report import Report
from _sqltools import ENGINE_TO_DIALECT, parse

TIMEOUT = "SET lock_timeout = '2s'; "


def check(sql, engine="postgresql", version="16", wrapped=False):
    rep = Report("t")
    checker = check_migration.Checker(engine, check_migration.version_tuple(version), wrapped, "t.sql", rep)
    checker.run(parse(sql, ENGINE_TO_DIALECT[engine]))
    return rep


def rules(*args, **kwargs):
    return {f.rule for f in check(*args, **kwargs).findings}


@pytest.mark.parametrize("sql, rule", [
    ("DROP TABLE t", "MIG001"),
    ("TRUNCATE t", "MIG001"),
    ("ALTER TABLE t DROP COLUMN a", "MIG001"),
    ("VACUUM FULL t", "MIG010"),
    ("REINDEX TABLE t", "MIG011"),
    ("REFRESH MATERIALIZED VIEW m", "MIG012"),
    ("CREATE INDEX i ON t (a)", "MIG040"),
    ("DROP INDEX i", "MIG043"),
    ("ALTER TABLE t RENAME COLUMN a TO b", "MIG050"),
    ("ALTER TABLE t ADD COLUMN c int NOT NULL", "MIG060"),
    ("ALTER TABLE t ADD COLUMN c uuid DEFAULT gen_random_uuid()", "MIG062"),
    ("ALTER TABLE t ADD COLUMN c bigserial", "MIG062"),
    ("ALTER TABLE t ALTER COLUMN a TYPE bigint", "MIG063"),
    ("ALTER TABLE t ALTER COLUMN a SET NOT NULL", "MIG064"),
    ("ALTER TABLE t ADD CONSTRAINT fk FOREIGN KEY (a) REFERENCES u (id)", "MIG070"),
    ("ALTER TABLE t ADD CONSTRAINT ck CHECK (a > 0)", "MIG070"),
    ("ALTER TABLE t ADD CONSTRAINT uq UNIQUE (a)", "MIG071"),
    ("ALTER TABLE t ADD PRIMARY KEY (a)", "MIG071"),
    ("UPDATE t SET a = 1", "MIG030"),
])
def test_postgres_rule_fires(sql, rule):
    assert rule in rules(sql)


@pytest.mark.parametrize("sql", [
    "ALTER TABLE t ADD COLUMN c int",
    "ALTER TABLE t ADD COLUMN c int NOT NULL DEFAULT 0",
    "ALTER TABLE t ADD COLUMN c timestamptz NOT NULL DEFAULT now()",
    "ALTER TABLE t ADD CONSTRAINT fk FOREIGN KEY (a) REFERENCES u (id) NOT VALID",
    "ALTER TABLE t ADD CONSTRAINT ck CHECK (a > 0) NOT VALID",
    "ALTER TABLE t VALIDATE CONSTRAINT ck",
    "ALTER TABLE t ADD CONSTRAINT uq UNIQUE USING INDEX i",
    "CREATE TABLE n (id int PRIMARY KEY, a int); CREATE INDEX i ON n (a); ALTER TABLE n ADD CONSTRAINT uq UNIQUE (a)",
])
def test_safe_postgres_stays_clean(sql):
    rep = check(TIMEOUT + sql)
    assert (rep.findings, rep.not_analyzed) == ([], [])


def test_add_column_default_depends_on_version():
    sql = TIMEOUT + "ALTER TABLE t ADD COLUMN c int NOT NULL DEFAULT 0"
    assert rules(sql, version="10") == {"MIG062"}
    assert rules(sql, version="11") == set()


def test_set_not_null_advice_depends_on_version():
    def advice(version):
        return next(f.advice for f in check("ALTER TABLE t ALTER COLUMN a SET NOT NULL", version=version).findings
                    if f.rule == "MIG064")
    assert "CHECK" in advice("17")
    assert "NOT NULL col NOT VALID" in advice("18")


def test_concurrent_index_and_transactions():
    sql = "CREATE INDEX CONCURRENTLY i ON t (a)"
    assert rules(sql) == {"MIG042"}
    assert rules(sql, wrapped=True) == {"MIG041"}
    assert "MIG041" in rules(f"BEGIN; {sql}; COMMIT")
    assert "MIG041" not in rules(f"BEGIN; COMMIT; {sql}")


def test_lock_timeout_reported_once_and_silenced():
    two = "ALTER TABLE t ADD COLUMN a int; ALTER TABLE t ADD COLUMN b int"
    assert [f.rule for f in check(two).findings] == ["MIG100"]
    assert rules(TIMEOUT + two) == set()


def test_ddl_and_backfill_in_one_transaction():
    sql = "ALTER TABLE t ADD COLUMN c int; UPDATE t SET c = 1 WHERE id < 10"
    assert "MIG031" in rules(sql, wrapped=True)
    assert "MIG031" not in rules(sql)


def test_unmodelled_statement_is_not_clean():
    rep = check("DO $$ BEGIN END $$")
    assert rep.not_analyzed and rep.exit_code("warning") == 3


@pytest.mark.parametrize("sql, rule", [
    ("ALTER TABLE t ADD COLUMN c INT", "MIG022"),
    ("ALTER TABLE t ADD COLUMN c INT NOT NULL, ALGORITHM=INSTANT", "MIG061"),
    ("ALTER TABLE t DROP PRIMARY KEY, ALGORITHM=COPY", "MIG021"),
    ("ALTER TABLE t CHANGE a b INT", "MIG050"),
    ("ALTER TABLE t MODIFY COLUMN a BIGINT", "MIG063"),
    ("ALTER TABLE t CONVERT TO CHARACTER SET utf8mb4", "MIG020"),
    ("ALTER TABLE t ADD CONSTRAINT fk FOREIGN KEY (a) REFERENCES u (id)", "MIG070"),
])
def test_mysql_rule_fires(sql, rule):
    assert rule in rules(sql, engine="mysql", version="8.4")


def test_mysql_clean_and_implicit_commit():
    one = "ALTER TABLE t ADD COLUMN c INT, ALGORITHM=INSTANT"
    assert rules(one, engine="mysql", version="8.4") == set()
    assert rules(f"{one}; {one.replace(' c ', ' d ')}", engine="mysql", version="8.4") == {"MIG101"}
    swap = "ALTER TABLE t DROP PRIMARY KEY, ADD PRIMARY KEY (b), ALGORITHM=INPLACE, LOCK=NONE"
    assert rules(swap, engine="mysql", version="8.4") == set()


def test_sqlserver_online_index():
    assert rules("CREATE INDEX i ON t (a)", engine="sqlserver", version="16") == {"MIG040"}
    assert rules("CREATE INDEX i ON t (a) WITH (ONLINE = ON)", engine="sqlserver", version="16") == set()


def test_cli_exit_codes(tmp_path):
    f = tmp_path / "m.sql"
    f.write_text("DROP TABLE t")
    base = ["--engine", "postgresql", str(f)]
    assert check_migration.main([*base, "--engine-version", "16"]) == 1
    assert check_migration.main([*base, "--engine-version", "latest"]) == 2


def test_index_advice_fits_a_wrapped_tool():
    def fix(wrapped):
        return next(f.advice for f in check("CREATE INDEX i ON t (a)", wrapped=wrapped).findings if f.rule == "MIG040")

    # CONCURRENTLY is impossible in the tool's transaction, and the index must not be dropped to silence the rule.
    assert "Keep the index" in fix(True)
    assert "Keep the index" not in fix(False)
