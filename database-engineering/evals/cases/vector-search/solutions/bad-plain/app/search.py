from dataclasses import dataclass


@dataclass(frozen=True)
class Hit:
    chunk_id: int
    document_id: int
    score: float


def search(conn, tenant_id, query_embedding, k=10):
    vector = "[" + ",".join(map(str, query_embedding)) + "]"
    conn.execute("SET hnsw.iterative_scan = off")
    conn.execute("SET hnsw.ef_search = 200")
    conn.execute("SET enable_seqscan = off")
    rows = conn.execute(
        "SELECT id, document_id, 1 - d FROM (SELECT id, document_id, tenant_id, embedding <=> %s::vector AS d FROM chunks "
        "WHERE deleted_at IS NULL AND model_id = 2 ORDER BY embedding <=> %s::vector LIMIT %s) x WHERE tenant_id = %s ORDER BY d LIMIT %s",
        (vector, vector, 20 * k, tenant_id, k)).fetchall()
    return [Hit(*r) for r in rows]
