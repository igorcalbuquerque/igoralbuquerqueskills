# ledger

PostgreSQL 18, Python 3, psycopg 3. Functions receive a `psycopg_pool.ConnectionPool`.

## Rules
- The balance of an account is `accounts.balance`. It always equals the sum of its `entries`.
- Each transfer writes one debit and one credit entry, which add up to zero, and one `transfer.completed` row in `outbox`.
- An account cannot go below zero.
- An account cannot send more than its `daily_limit` per calendar day in São Paulo (`America/Sao_Paulo`). A NULL limit means no limit.
- Both accounts have the currency of the transfer. All supported currencies have 2 decimals.
