Our article comments live inside the article document (see `README.md` for a sample) and popular articles have started to fail. Redesign the storage and implement `app/comments.py`, including `migrate`, which converts the existing data.

The functions are called by a web API that passes JSON fields from the request body straight through. A disposable MongoDB is at `MONGODB_URL` (standalone, empty). Python with pymongo and pytest is installed.
