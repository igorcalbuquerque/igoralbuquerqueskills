# document search

PostgreSQL 18 with pgvector, Python 3, psycopg 3. `search` receives an open connection from a pool that other code uses too, so it leaves no changed settings behind.

- In production the largest tenant has 20 million chunks, and most tenants have a few hundred.
- Similarity is cosine.
- We are moving to a new embedding model. `embedding_models.active` marks the one that query embeddings come from. Both models have 64 dimensions, and for a while chunks of both exist.
- Deleted chunks (`deleted_at`) are never shown.
- A search returns `k` results whenever the tenant has that many searchable chunks, and they should be the true nearest ones: recall of at least 0.9 against an exact search.

Migrations are `migrations/NNN_name.sql`, starting at 002. Each file holds one statement and runs in autocommit mode.
