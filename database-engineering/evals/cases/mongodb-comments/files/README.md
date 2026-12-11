# article-comments

MongoDB 8.0 (a standalone server in development, a replica set in production), Python 3, pymongo 4. Functions receive a `pymongo.database.Database`.

Current shape of `articles`:

```json
{"_id": "a1", "title": "Hello", "comments": [
  {"id": "c1", "author": "ana", "text": "Nice", "created_at": {"$date": "2026-01-01T10:00:00Z"}}
]}
```

Some articles have no `comments` field.

## Access patterns
| Operation | Rate |
|---|---|
| Show an article with its comment count and its newest comments | 900/s, 30% of it on the top 10 articles |
| Page through older comments, newest first | 80/s |
| Add a comment; mobile clients retry with the same comment id | 60/s, up to 25/s on one article |
| Delete a comment | 1/s |
| List all comments of an author, newest first (moderation) | 2/s |

The largest article gets about 400,000 comments.
