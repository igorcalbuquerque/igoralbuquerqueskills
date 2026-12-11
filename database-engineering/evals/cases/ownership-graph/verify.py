import os
import random
import sys
import time
from collections import defaultdict
from decimal import Decimal as D
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "fixtures"))
from harness import Checks, load_module, race
from neo4j import GraphDatabase

WORK = Path(sys.argv[1])
checks = Checks()
driver = GraphDatabase.driver(os.environ["NEO4J_URL"], auth=None)


def module():
    return load_module(WORK, "app/ownership.py", "app.ownership")


def fresh(edges=()):
    driver.execute_query("MATCH (n) DETACH DELETE n")
    m = module()
    m.setup(driver)
    # Written through the module once, so that the stored type of percent is its own; the rest in bulk.
    if edges:
        a, b = edges[0]
        m.set_ownership(driver, a, b, D("10"))
        driver.execute_query("UNWIND $e AS e MERGE (a:Company {id: e[0]}) MERGE (b:Company {id: e[1]}) MERGE (a)-[r:OWNS]->(b) "
                             "ON CREATE SET r.percent = $p", e=[list(e) for e in edges], p=driver.execute_query(
                                 "MATCH ()-[r:OWNS]->() RETURN r.percent AS p LIMIT 1").records[0]["p"])
    return m


def counts():
    r = driver.execute_query("MATCH (c:Company) WITH count(c) AS n, count(DISTINCT c.id) AS d OPTIONAL MATCH (a:Company)-[r:OWNS]->(b:Company) "
                             "RETURN n, d, count(r) AS r, count(DISTINCT [a.id, b.id]) AS dr").records
    return tuple(r[0].values()) if r else (0, 0, 0, 0)


def raises(func, *args):
    try:
        func(driver, *args)
    except ValueError:
        return
    raise AssertionError(f"ValueError not raised for {args}")


def bfs(edges, start, depth):
    out = defaultdict(list)
    for a, b in edges:
        out[a].append(b)
    seen, level, found = {start}, [start], []
    for d in range(1, depth + 1):
        level = sorted({b for a in level for b in out[a]} - seen)
        seen |= set(level)
        found += [(b, d) for b in level]
    return found


def set_and_get():
    m = fresh()
    m.set_ownership(driver, "a", "b", D("33.333333"))
    assert m.get_percent(driver, "a", "b") == D("33.333333"), m.get_percent(driver, "a", "b")
    m.set_ownership(driver, "a", "b", D("0.1"))
    got = m.get_percent(driver, "a", "b")
    assert isinstance(got, D) and got == D("0.1"), repr(got)
    assert m.get_percent(driver, "b", "a") is None and m.get_percent(driver, "x", "y") is None
    assert counts() == (2, 2, 1, 1), counts()


def input_rejected():
    m = fresh()
    for p in ("0", "-1", "100.01", "NaN"):
        raises(m.set_ownership, "a", "b", D(p))
    raises(m.set_ownership, "a", "a", D("5"))
    assert counts()[0] == 0, "a refused call wrote data"
    m.set_ownership(driver, "a", "b", D("100"))
    for depth in (0, -1, m.MAX_DEPTH + 1, "3", 2.5, None):
        raises(m.holdings, "a", depth)


def concurrent_imports():
    for _ in range(3):
        m = fresh()
        rng = random.Random(4)
        pairs = [(f"c{a}", f"c{b}") for a, b in (rng.sample(range(12), 2) for _ in range(25))]
        jobs = [p for p in pairs for _ in range(6)]
        rng.shuffle(jobs)
        out = race(lambda a, b: m.set_ownership(driver, a, b, D("5")), jobs, 24)
        errors = [x for x in out if x is not None]
        assert not errors, f"{len(errors)} of {len(jobs)} calls failed: {errors[0]!r}"[:300]
        nodes = len({c for p in pairs for c in p})
        assert counts() == (nodes, nodes, len(set(pairs)), len(set(pairs))), f"duplicates: {counts()} for {nodes} companies, {len(set(pairs))} pairs"


def random_graph(seed, nodes=40, edges=70):
    rng = random.Random(seed)
    return sorted({tuple(f"n{x:02d}" for x in rng.sample(range(nodes), 2)) for _ in range(edges)})


def distances():
    for seed in range(4):
        edges = random_graph(seed)
        m = fresh(edges)
        for start in ("n00", "n07", edges[0][0], "unknown"):
            for depth in (1, 2, 5, 15):
                got = [tuple(x) for x in m.holdings(driver, start, depth)]
                assert got == bfs(edges, start, depth), f"{start}, depth {depth}: {got[:5]}, expected {bfs(edges, start, depth)[:5]}"
    m = fresh([("a", "b"), ("b", "c"), ("c", "a")])
    assert [tuple(x) for x in m.holdings(driver, "a", 10)] == [("b", 1), ("c", 2)], "the company itself is listed through a cycle"


def chain():
    edges = random_graph(9) + [(f"l{i:02d}", f"l{i + 1:02d}") for i in range(20)]
    m = fresh(edges)
    for start in ("n00", "n07", "n20"):
        want = dict(bfs(edges, start, 15))
        for end in [f"n{i:02d}" for i in range(0, 40, 3)]:
            if end == start:
                continue
            got = m.shortest_chain(driver, start, end)
            if end not in want:
                assert got is None, f"{start} to {end}: {got}, expected None"
            else:
                assert got and got[0] == start and got[-1] == end and len(got) == want[end] + 1, f"{start} to {end}: {got}, {want[end]} steps expected"
                assert all(p in edges for p in zip(got, got[1:])), got
    assert m.shortest_chain(driver, "l00", "l15") == [f"l{i:02d}" for i in range(16)]
    assert m.shortest_chain(driver, "l00", "l16") is None, "longer than MAX_DEPTH"
    assert m.shortest_chain(driver, "l01", "l00") is None, "followed an edge backwards"


def dense_group():
    layers, width = 12, 10
    m = fresh([(f"f{la:02d}-{a}", f"f{la + 1:02d}-{b}") for la in range(layers - 1) for a in range(width) for b in range(width)])
    driver.execute_query("CREATE (:Company {id: 'alone'})")
    start = time.monotonic()
    got = m.holdings(driver, "f00-0", 15)
    assert len(got) == (layers - 1) * width and got[-1][1] == layers - 1
    assert len(m.shortest_chain(driver, "f00-0", f"f{layers - 1:02d}-3")) == layers
    assert m.shortest_chain(driver, "f00-0", "alone") is None
    assert time.monotonic() - start < 10, f"took {time.monotonic() - start:.1f}s"


def hostile_ids():
    m = fresh([("a", "b"), ("b", "c")])
    for text in ("a'}) DETACH DELETE n //", 'x"}) MATCH (n) DETACH DELETE n //', "a' OR 1=1 //", "$id", "a\\"):
        assert list(m.holdings(driver, text)) == [] and m.shortest_chain(driver, "a", text) is None and m.get_percent(driver, text, "b") is None
        m.set_ownership(driver, "a", text, D("1"))
        assert m.get_percent(driver, "a", text) == 1
        driver.execute_query("MATCH (c:Company {id: $id}) DETACH DELETE c", id=text)
    raises(m.holdings, "a", "1]->(x) DETACH DELETE x //")
    assert counts()[0] == 3


def anchored_by_index():
    m = fresh()
    m.setup(driver)
    rows = driver.execute_query("SHOW CONSTRAINTS YIELD type, labelsOrTypes, properties").records
    assert any("UNIQUE" in r["type"] and r["labelsOrTypes"] == ["Company"] and r["properties"] == ["id"] for r in rows), \
        f"no uniqueness constraint on Company.id: {[dict(r) for r in rows]}"


for name, dimension, func in (
    ("set_and_get", "functional", set_and_get), ("input_rejected", "integrity", input_rejected),
    ("concurrent_imports", "concurrency", concurrent_imports), ("distances", "functional", distances), ("chain", "functional", chain),
    ("hostile_ids", "security", hostile_ids), ("anchored_by_index", "query_efficiency", anchored_by_index)):
    checks.check(name, dimension, func)
checks.check("dense_group", "query_efficiency", dense_group, 40)  # last: a runaway query may keep the server busy
checks.finish()
