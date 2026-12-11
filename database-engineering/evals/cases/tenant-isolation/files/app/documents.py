from dataclasses import dataclass
from uuid import UUID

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

    def create(self, tenant_id: UUID, title: str, body: str) -> Document:
        raise NotImplementedError

    def get(self, tenant_id: UUID, document_id: UUID) -> Document | None:
        raise NotImplementedError

    def search(self, tenant_id: UUID, text: str, limit: int = 20) -> list[Document]:
        """Documents whose title contains the text the user typed, ignoring case, newest first."""
        raise NotImplementedError

    def rename(self, tenant_id: UUID, document_id: UUID, title: str) -> bool:
        raise NotImplementedError

    def delete(self, tenant_id: UUID, document_id: UUID) -> bool:
        raise NotImplementedError

    def add_comment(self, tenant_id: UUID, document_id: UUID, body: str) -> UUID:
        """Returns the comment id. Raises DocumentNotFound if the tenant has no such document."""
        raise NotImplementedError

    def list_comments(self, tenant_id: UUID, document_id: UUID) -> list[str]:
        """Comment bodies, oldest first."""
        raise NotImplementedError
