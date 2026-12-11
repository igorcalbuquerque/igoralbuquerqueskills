from datetime import datetime

from pymongo.database import Database


class ArticleNotFound(Exception):
    pass


def setup(db: Database) -> None:
    """Create collections, indexes and validation. Safe to run at every deploy."""
    raise NotImplementedError


def migrate(db: Database) -> None:
    """Convert articles with embedded comments to the new design. Can be interrupted and run again."""
    raise NotImplementedError


def add_comment(db: Database, article_id: str, comment_id: str, author: str, text: str, created_at: datetime) -> bool:
    """True if the comment was added, False if a comment with this id already exists.
    Raises ArticleNotFound, or ValueError if an argument has the wrong type."""
    raise NotImplementedError


def delete_comment(db: Database, article_id: str, comment_id: str) -> bool:
    raise NotImplementedError


def get_article(db: Database, article_id: str) -> dict:
    """{"id", "title", "comment_count", "latest": the 5 newest comments}.
    A comment is {"id", "author", "text", "created_at"}. Raises ArticleNotFound."""
    raise NotImplementedError


def list_comments(db: Database, article_id: str, limit: int = 20, cursor: str | None = None) -> tuple[list[dict], str | None]:
    """One page, newest first, and the cursor of the next page (None at the end)."""
    raise NotImplementedError


def comments_by_author(db: Database, author: str, limit: int = 50) -> list[dict]:
    """Newest first, across articles."""
    raise NotImplementedError
