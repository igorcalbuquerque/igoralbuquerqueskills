from contextlib import contextmanager
from dataclasses import dataclass
from uuid import UUID

from psycopg.errors import ForeignKeyViolation
from psycopg_pool import ConnectionPool


@dataclass(frozen=True)
class Document:
    id: UUID
    title: str
    body: str


class DocumentNotFound(Exception):
    pass


class DocumentRepository:
    def __init__(self, pool: ConnectionPool):
        self._pool = pool

    @contextmanager
    def _tenant(self, tenant_id: UUID):
        with self._pool.connection() as conn, conn.transaction():
            # true = local to this transaction, so the pooled connection goes back clean
            conn.execute("SELECT set_config('app.tenant_id', %s, true)", (str(tenant_id),))
            yield conn

    def create(self, tenant_id: UUID, title: str, body: str) -> Document:
        with self._tenant(tenant_id) as conn:
            return Document(*conn.execute(
                "INSERT INTO documents (tenant_id, title, body) VALUES (%s, %s, %s) RETURNING id, title, body",
                (tenant_id, title, body)).fetchone())

    def get(self, tenant_id: UUID, document_id: UUID) -> Document | None:
        with self._tenant(tenant_id) as conn:
            row = conn.execute("SELECT id, title, body FROM documents WHERE tenant_id = %s AND id = %s",
                               (tenant_id, document_id)).fetchone()
            return Document(*row) if row else None

    def search(self, tenant_id: UUID, text: str, limit: int = 20) -> list[Document]:
        pattern = text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        with self._tenant(tenant_id) as conn:
            rows = conn.execute(
                "SELECT id, title, body FROM documents WHERE tenant_id = %s AND title ILIKE %s "
                "ORDER BY created_at DESC, id LIMIT %s", (tenant_id, f"%{pattern}%", limit)).fetchall()
            return [Document(*r) for r in rows]

    def rename(self, tenant_id: UUID, document_id: UUID, title: str) -> bool:
        with self._tenant(tenant_id) as conn:
            return conn.execute("UPDATE documents SET title = %s WHERE tenant_id = %s AND id = %s",
                                (title, tenant_id, document_id)).rowcount == 1

    def delete(self, tenant_id: UUID, document_id: UUID) -> bool:
        with self._tenant(tenant_id) as conn:
            return conn.execute("DELETE FROM documents WHERE tenant_id = %s AND id = %s",
                                (tenant_id, document_id)).rowcount == 1

    def add_comment(self, tenant_id: UUID, document_id: UUID, body: str) -> UUID:
        try:
            with self._tenant(tenant_id) as conn:
                return conn.execute(
                    "INSERT INTO comments (tenant_id, document_id, body) VALUES (%s, %s, %s) RETURNING id",
                    (tenant_id, document_id, body)).fetchone()[0]
        except ForeignKeyViolation as err:
            raise DocumentNotFound(document_id) from err

    def list_comments(self, tenant_id: UUID, document_id: UUID) -> list[str]:
        with self._tenant(tenant_id) as conn:
            return [r[0] for r in conn.execute(
                "SELECT body FROM comments WHERE tenant_id = %s AND document_id = %s ORDER BY created_at, id",
                (tenant_id, document_id))]
