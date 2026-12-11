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
    """Move money between two accounts, once per idempotency key.

    A repeated call with the same key and the same arguments returns the original transfer, even if the
    balance or the limit would no longer allow it. The same key with other arguments raises IdempotencyConflict.

    Raises ValueError for an amount that is not a positive Decimal with at most 2 decimals, for a transfer to
    the same account, and for a currency that differs from either account's currency.
    """
    raise NotImplementedError
