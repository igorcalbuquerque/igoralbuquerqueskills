import json
from dataclasses import dataclass
from decimal import Decimal

from psycopg_pool import ConnectionPool


class LedgerError(Exception):
    """Base of the errors that the API shows to the client."""


class AccountNotFound(LedgerError):
    pass


class InsufficientFunds(LedgerError):
    pass


class DailyLimitExceeded(LedgerError):
    pass


class IdempotencyConflict(LedgerError):
    """The key was already used for a different transfer."""


@dataclass(frozen=True)
class Transfer:
    id: int
    from_account: int
    to_account: int
    amount: Decimal
    currency: str


def transfer(pool: ConnectionPool, idempotency_key: str, from_account: int, to_account: int, amount: Decimal,
             currency: str) -> Transfer:
    if not isinstance(amount, Decimal) or not amount.is_finite() or amount <= 0 or amount != round(amount, 2):
        raise ValueError("amount must be a positive Decimal with at most 2 decimals")
    if from_account == to_account:
        raise ValueError("cannot transfer to the same account")
    with pool.connection() as conn, conn.transaction():
        # One lock order for both directions. Everything below is decided after the locks are held.
        accounts = {r[0]: r for r in conn.execute(
            "SELECT id, currency, balance, daily_limit FROM accounts WHERE id = ANY(%s) ORDER BY id FOR UPDATE",
            ([from_account, to_account],))}
        stored = conn.execute(
            "SELECT id, from_account, to_account, amount, currency FROM transfers WHERE idempotency_key = %s",
            (idempotency_key,)).fetchone()
        if stored:
            if stored[1:] != (from_account, to_account, amount, currency):
                raise IdempotencyConflict(idempotency_key)
            return Transfer(*stored)
        if len(accounts) != 2:
            raise AccountNotFound()
        if any(a[1] != currency for a in accounts.values()):
            raise ValueError("currency differs from the account's currency")
        _, _, balance, limit = accounts[from_account]
        if balance < amount:
            raise InsufficientFunds()
        if limit is not None:
            sent = conn.execute(
                "SELECT coalesce(sum(amount), 0) FROM transfers WHERE from_account = %s AND created_at >= "
                "date_trunc('day', now() AT TIME ZONE 'America/Sao_Paulo') AT TIME ZONE 'America/Sao_Paulo'",
                (from_account,)).fetchone()[0]
            if sent + amount > limit:
                raise DailyLimitExceeded()
        row = conn.execute(
            "INSERT INTO transfers (idempotency_key, from_account, to_account, amount, currency, created_at) "
            "VALUES (%s, %s, %s, %s, %s, clock_timestamp()) ON CONFLICT (idempotency_key) DO NOTHING "
            "RETURNING id, from_account, to_account, amount, currency",
            (idempotency_key, from_account, to_account, amount, currency)).fetchone()
        if row is None:  # the same key arrived for two other accounts at the same moment
            raise IdempotencyConflict(idempotency_key)
        conn.execute("INSERT INTO entries (transfer_id, account_id, amount) VALUES (%s, %s, %s), (%s, %s, %s)",
                     (row[0], from_account, -amount, row[0], to_account, amount))
        for account, change in sorted([(from_account, -amount), (to_account, amount)]):
            conn.execute("UPDATE accounts SET balance = balance + %s WHERE id = %s", (change, account))
        conn.execute("INSERT INTO outbox (topic, payload) VALUES ('transfer.completed', %s)", (json.dumps(
            {"transfer_id": row[0], "from": from_account, "to": to_account, "amount": str(amount), "currency": currency}),))
        return Transfer(*row)
