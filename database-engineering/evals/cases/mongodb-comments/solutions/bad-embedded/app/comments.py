class ArticleNotFound(Exception):
    pass


def setup(db):
    db.articles.create_index("comments.author")


def migrate(db):
    for a in db.articles.find({"comment_count": {"$exists": False}}):
        db.articles.update_one({"_id": a["_id"]}, {"$set": {"comment_count": len(a.get("comments", []))}})


def add_comment(db, article_id, comment_id, author, text, created_at):
    article = db.articles.find_one({"_id": article_id})
    if article is None:
        raise ArticleNotFound(article_id)
    if any(c["id"] == comment_id for c in article.get("comments", [])):
        return False
    db.articles.update_one({"_id": article_id}, {"$push": {"comments": {
        "id": comment_id, "author": author, "text": text, "created_at": created_at}}, "$inc": {"comment_count": 1}})
    return True


def delete_comment(db, article_id, comment_id):
    return db.articles.update_one({"_id": article_id, "comments.id": comment_id},
                                  {"$pull": {"comments": {"id": comment_id}}, "$inc": {"comment_count": -1}}).modified_count == 1


def _sorted(comments):
    return sorted(comments, key=lambda c: (c["created_at"], c["id"]), reverse=True)


def get_article(db, article_id):
    a = db.articles.find_one({"_id": article_id})
    if a is None:
        raise ArticleNotFound(article_id)
    return {"id": a["_id"], "title": a["title"], "comment_count": a.get("comment_count", 0), "latest": _sorted(a.get("comments", []))[:5]}


def list_comments(db, article_id, limit=20, cursor=None):
    rows = _sorted(db.articles.find_one({"_id": article_id}).get("comments", []))
    start = int(cursor or 0)
    return rows[start:start + limit], str(start + limit) if start + limit < len(rows) else None


def comments_by_author(db, author, limit=50):
    return _sorted(c for a in db.articles.find({"comments.author": author}) for c in a["comments"] if c["author"] == author)[:limit]
