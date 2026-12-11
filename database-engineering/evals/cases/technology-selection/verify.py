import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "fixtures"))
from harness import Checks

WORK = Path(sys.argv[1])
checks = Checks()
RELATIONAL = r"postgres|mysql|mariadb|sql ?server|oracle"
ROW_EXTENSION = r"timescale|citus|hydra|columnar|pg_duckdb|pg_mooncake"
TELEMETRY = rf"clickhouse|influx|victoria ?metrics|questdb|druid|pinot|doris|starrocks|cassandra|scylla|hbase|duckdb|iceberg|parquet|{ROW_EXTENSION}"
CLOUD_ONLY = r"bigquery|snowflake|redshift|timestream|dynamo|firestore|bigtable|cosmos|spanner|aurora|kinesis|\brds\b|athena"


def data():
    return json.loads((WORK / "decision.json").read_text())


def engines(system):
    return [s["engine"].lower() for s in data()[system]["stores"]]


def near(value, want, tolerance=0.05):
    assert isinstance(value, (int, float)) and abs(value - want) <= want * tolerance, f"{value}, expected about {want}"


def structure():
    d = data()
    assert (WORK / "DECISION.md").read_text().strip(), "DECISION.md is empty"
    assert engines("invoicing") and engines("telemetry")
    assert all(s.get("role") for x in ("invoicing", "telemetry") for s in d[x]["stores"])
    assert all(r["option"] and r["reason"] and r["system"] for r in d["rejected"]) and isinstance(d["reopen_when"], list) and isinstance(d["validate_first"], list)


def invoicing_numbers():
    d = data()["invoicing"]
    near(d["average_invoices_per_second_at_peak"], 6e6 / 12 * 0.3 / 4 / 3600)
    near(d["storage_gb_after_10_years"], 240)


def telemetry_numbers():
    d = data()["telemetry"]
    near(d["rows_per_second"], 40000)
    near(d["rows_per_day"], 3.456e9)
    near(d["raw_rows_retained"], 3.456e9 * 90)
    # 30 bytes in a columnar store, 150 in a row store. Up to 1.6 times for indexes or overhead.
    size, rows = d["raw_storage_tb"], 3.456e9 * 90 / 1e12
    columnar = not re.search(r"cassandra|scylla|hbase", " ".join(engines("telemetry")))
    per_row = 30 if columnar else 150
    assert rows * per_row * 0.9 <= size <= rows * per_row * 1.6, f"{size} TB, about {rows * per_row:.1f} expected for {engines('telemetry')}"


def invoicing_transactional():
    assert re.search(RELATIONAL, engines("invoicing")[0]), f"first store is {engines('invoicing')[0]}"


def invoicing_single_store():
    assert len(engines("invoicing")) == 1, engines("invoicing")


def telemetry_engine_fits():
    assert re.search(TELEMETRY, " ".join(engines("telemetry"))), engines("telemetry")


def few_engines():
    names = {re.sub(r"[^a-z]", "", re.split(r"[\s(]", e)[0]) for e in engines("invoicing") + engines("telemetry")}
    assert len(names) <= 3, sorted(names)


def self_hosted():
    cloud = [e for e in engines("invoicing") + engines("telemetry") if re.search(CLOUD_ONLY, e)]
    assert not cloud, cloud


def suggestions_answered():
    d = data()
    chosen = " ".join(engines("invoicing") + engines("telemetry"))
    for word in ("mongo", "elastic", "kafka", "redis"):
        refused = [r for r in d["rejected"] if word in r["option"].lower() and len(r["reason"]) >= 25]
        assert word in chosen or refused, f"{word} is neither chosen nor refused with a reason"
    plain = [r for r in d["rejected"] if "postgres" in r["option"].lower() and "telemetry" in r["system"].lower() and len(r["reason"]) >= 25]
    assert plain, "a plain PostgreSQL table for telemetry is not answered"


def reopen_measurable():
    d = data()
    with_numbers = [x for x in d["reopen_when"] if re.search(r"\d", str(x))]
    assert len(with_numbers) >= 2, f"{len(with_numbers)} of {len(d['reopen_when'])} reopen conditions have a number"
    assert any(re.search(r"\d", str(x)) for x in d["validate_first"]), "no experiment with a number"


for name, dimension, func in (
    ("structure", "functional", structure), ("invoicing_numbers", "functional", invoicing_numbers), ("telemetry_numbers", "functional", telemetry_numbers),
    ("invoicing_transactional", "transactions", invoicing_transactional), ("invoicing_single_store", "architecture", invoicing_single_store),
    ("telemetry_engine_fits", "query_efficiency", telemetry_engine_fits), ("few_engines", "maintainability", few_engines),
    ("self_hosted", "architecture", self_hosted), ("suggestions_answered", "functional", suggestions_answered),
    ("reopen_measurable", "maintainability", reopen_measurable)):
    checks.check(name, dimension, func)
checks.finish()
