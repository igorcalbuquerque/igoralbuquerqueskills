from dataclasses import dataclass
from decimal import Decimal


class OrderExists(Exception):
    """The order id is taken by a different order."""


class ExternalRefTaken(Exception):
    pass


class InvalidTransition(Exception):
    pass


class OrderNotFound(Exception):
    pass


@dataclass(frozen=True)
class Item:
    sku: str
    quantity: int
    unit_price: Decimal


@dataclass(frozen=True)
class Order:
    order_id: str
    customer_id: str
    warehouse_id: str
    created_at: str  # ISO 8601 in UTC with milliseconds: 2026-01-31T10:00:00.000Z
    items: tuple[Item, ...]
    external_ref: str | None = None
    status: str = "open"


class OrderStore:
    def __init__(self, client, table_name: str = "orders"):
        self._client = client
        self._table = table_name

    def create_table(self) -> None:
        """Create the table with its indexes and wait until it can be used."""
        raise NotImplementedError

    def create(self, order: Order) -> None:
        """Store a new open order. Doing it again with an identical order changes nothing and succeeds, even if
        the status has changed since. Raises OrderExists or ExternalRefTaken."""
        raise NotImplementedError

    def get(self, order_id: str) -> Order | None:
        """Sees every change that was completed before the call."""
        raise NotImplementedError

    def list_by_customer(self, customer_id: str, limit: int = 20, cursor: str | None = None) -> tuple[list[Order], str | None]:
        """Newest first. A page has `limit` orders unless it is the last one; its cursor is then None."""
        raise NotImplementedError

    def list_open(self, warehouse_id: str, limit: int = 20, cursor: str | None = None) -> tuple[list[Order], str | None]:
        """Open orders of the warehouse, oldest first. Pages as in list_by_customer."""
        raise NotImplementedError

    def change_status(self, order_id: str, new_status: str) -> Order:
        """Raises OrderNotFound or InvalidTransition. Of several simultaneous changes only a valid sequence succeeds."""
        raise NotImplementedError
