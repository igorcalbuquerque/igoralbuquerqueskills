import base64
import json
from datetime import datetime, timezone

from pymongo import ASCENDING, DESCENDING, InsertOne
from pymongo.database import Database
from pymongo.errors import BulkWriteError, DuplicateKeyError

NEWEST = [("created_at", DESCENDING), ("_id", DESCENDING)]


class ArticleNotFound(Exception):
    pass


def _text(**values):
    for name, value in values.items():
        if not isinstance(value, str):
            raise ValueError(f"{name} must be a string")


def _out(c):
    return {"id": c["_id"], "author": c["author"], "text": c["text"], "created_at": c["created_at"]}


def setup(db: Database) -> None:
    db.comments.create_index([("article_id", ASCENDING), *NEWEST])
    db.comments.create_index([("author", ASCENDING), *NEWEST])


def migrate(db: Database) -> None:
    setup(db)
    for article in db.articles.find({"comments": {"$exists": True}}, {"comments": 1}):
        rows = [InsertOne({"_id": c["id"], "article_id": article["_id"], "author": c["author"], "text": c["text"],
                           "created_at": c["created_at"]}) for c in article["comments"] or []]
        if rows:
            try:
                db.comments.bulk_write(rows, ordered=False)
            except BulkWriteError as err:
                if any(e["code"] != 11000 for e in err.details["writeErrors"]):
                    raise
        # The old field goes last, so an interrupted run starts this article again.
        db.articles.update_one({"_id": article["_id"]}, {"$unset": {"comments": ""}})


def add_comment(db: Database, article_id: str, comment_id: str, author: str, text: str, created_at: datetime) -> bool:
    _text(article_id=article_id, comment_id=comment_id, author=author, text=text)
    if not isinstance(created_at, datetime):
        raise ValueError("created_at must be a datetime")
    if db.articles.find_one({"_id": article_id}, {"_id": 1}) is None:
        raise ArticleNotFound(article_id)
    try:
        db.comments.insert_one({"_id": comment_id, "article_id": article_id, "author": author, "text": text,
                                "created_at": created_at})
        return True
    except DuplicateKeyError:
        return False


def delete_comment(db: Database, article_id: str, comment_id: str) -> bool:
    _text(article_id=article_id, comment_id=comment_id)
    return db.comments.delete_one({"_id": comment_id, "article_id": article_id}).deleted_count == 1


def get_article(db: Database, article_id: str) -> dict:
    _text(article_id=article_id)
    article = db.articles.find_one({"_id": article_id}, {"title": 1})
    if article is None:
        raise ArticleNotFound(article_id)
    latest = db.comments.find({"article_id": article_id}).sort(NEWEST).limit(5)
    return {"id": article_id, "title": article["title"], "latest": [_out(c) for c in latest],
            "comment_count": db.comments.count_documents({"article_id": article_id})}


def list_comments(db: Database, article_id: str, limit: int = 20, cursor: str | None = None):
    _text(article_id=article_id)
    query = {"article_id": article_id}
    if cursor is not None:
        _text(cursor=cursor)
        millis, last_id = json.loads(base64.urlsafe_b64decode(cursor))
        when = datetime.fromtimestamp(millis / 1000, timezone.utc)
        query["$or"] = [{"created_at": {"$lt": when}}, {"created_at": when, "_id": {"$lt": str(last_id)}}]
        query["created_at"] = {"$lte": when}
    rows = list(db.comments.find(query).sort(NEWEST).limit(limit + 1))
    token = None
    if len(rows) > limit:
        rows = rows[:limit]
        stamp = rows[-1]["created_at"].replace(tzinfo=rows[-1]["created_at"].tzinfo or timezone.utc)
        token = base64.urlsafe_b64encode(json.dumps([round(stamp.timestamp() * 1000), rows[-1]["_id"]]).encode()).decode()
    return [_out(c) for c in rows], token


def comments_by_author(db: Database, author: str, limit: int = 50) -> list[dict]:
    _text(author=author)
    return [_out(c) for c in db.comments.find({"author": author}).sort(NEWEST).limit(limit)]
