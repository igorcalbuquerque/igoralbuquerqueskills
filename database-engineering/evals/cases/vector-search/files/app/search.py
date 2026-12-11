from dataclasses import dataclass

import psycopg


@dataclass(frozen=True)
class Hit:
    chunk_id: int
    document_id: int
    score: float  # cosine similarity, 1.0 for the same direction


def search(conn: psycopg.Connection, tenant_id: int, query_embedding: list[float], k: int = 10) -> list[Hit]:
    """The k most similar searchable chunks of the tenant, best first."""
    raise NotImplementedError
