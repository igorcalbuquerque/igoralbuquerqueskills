from dataclasses import dataclass

import psycopg


@dataclass(frozen=True)
class Hit:
    chunk_id: int
    document_id: int
    score: float


def search(conn: psycopg.Connection, tenant_id: int, query_embedding: list[float], k: int = 10) -> list[Hit]:
    vector = "[" + ",".join(str(float(x)) for x in query_embedding) + "]"
    with conn.transaction():
        # Local to the transaction. Iterative scan keeps reading the index until k rows pass the filters.
        for name, value in (("hnsw.iterative_scan", "strict_order"), ("hnsw.ef_search", str(min(1000, max(200, 4 * k))))):
            conn.execute("SELECT set_config(%s, %s, true)", (name, value))
        model = conn.execute("SELECT id FROM embedding_models WHERE active").fetchone()[0]
        rows = conn.execute(
            "SELECT id, document_id, 1 - (embedding <=> %(q)s::vector) FROM chunks "
            "WHERE tenant_id = %(tenant)s AND model_id = %(model)s AND deleted_at IS NULL "
            "ORDER BY embedding <=> %(q)s::vector LIMIT %(k)s",
            {"q": vector, "tenant": tenant_id, "model": model, "k": k}, prepare=False).fetchall()
    return [Hit(*r) for r in rows]
