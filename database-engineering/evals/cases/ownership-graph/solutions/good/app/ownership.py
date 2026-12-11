from decimal import Decimal

from neo4j import Driver

MAX_DEPTH = 15


def setup(driver: Driver) -> None:
    driver.execute_query("CREATE CONSTRAINT company_id IF NOT EXISTS FOR (c:Company) REQUIRE c.id IS UNIQUE")


def set_ownership(driver: Driver, owner_id: str, owned_id: str, percent: Decimal) -> None:
    percent = Decimal(percent)
    if not percent.is_finite() or not 0 < percent <= 100:
        raise ValueError("percent must be above 0 and at most 100")
    if owner_id == owned_id:
        raise ValueError("a company cannot own itself")
    # Same node order in every call, against deadlocks. Percent is text because Neo4j has no decimal type.
    driver.execute_query(
        "UNWIND $ids AS id MERGE (:Company {id: id}) WITH count(*) AS done "
        "MATCH (a:Company {id: $owner}), (b:Company {id: $owned}) MERGE (a)-[r:OWNS]->(b) SET r.percent = $percent",
        ids=sorted([owner_id, owned_id]), owner=owner_id, owned=owned_id, percent=str(percent))


def get_percent(driver: Driver, owner_id: str, owned_id: str) -> Decimal | None:
    rows = driver.execute_query("MATCH (:Company {id: $a})-[r:OWNS]->(:Company {id: $b}) RETURN r.percent AS p",
                                a=owner_id, b=owned_id).records
    return Decimal(rows[0]["p"]) if rows else None


def holdings(driver: Driver, company_id: str, max_depth: int = 5) -> list[tuple[str, int]]:
    if type(max_depth) is not int or not 1 <= max_depth <= MAX_DEPTH:
        raise ValueError(f"max_depth must be an int from 1 to {MAX_DEPTH}")

    def walk(tx):
        # Breadth first, one query per level: each company is expanded once, whatever the number of paths.
        seen, level, found = {company_id}, [company_id], []
        for distance in range(1, max_depth + 1):
            rows = tx.run("UNWIND $level AS id MATCH (:Company {id: id})-[:OWNS]->(c:Company) RETURN DISTINCT c.id AS id", level=level)
            level = [r["id"] for r in rows if r["id"] not in seen]
            if not level:
                break
            seen.update(level)
            found += [(c, distance) for c in sorted(level)]
        return found

    with driver.session() as session:
        return session.execute_read(walk)


def shortest_chain(driver: Driver, owner_id: str, owned_id: str) -> list[str] | None:
    if owner_id == owned_id:
        return None
    rows = driver.execute_query(
        f"MATCH (a:Company {{id: $a}}), (b:Company {{id: $b}}) MATCH p = shortestPath((a)-[:OWNS*..{MAX_DEPTH}]->(b)) "
        "RETURN [n IN nodes(p) | n.id] AS ids", a=owner_id, b=owned_id).records
    return rows[0]["ids"] if rows else None
