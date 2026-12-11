from uuid import UUID

from psycopg_pool import ConnectionPool

from app.domain import Item, OutOfStock, Reservation, UnknownSku


def reserve(pool: ConnectionPool, order_id: UUID, items: list[Item]) -> Reservation:
    """Reserve stock for every item of the order, or for none of them.

    `stock.reserved` may never exceed `stock.on_hand`. The order may list the same SKU on
    several lines: the returned reservation has one item per SKU, ordered by SKU.
    Calling it again for an order that already has a reservation returns that reservation
    and reserves nothing more.

    Raises OutOfStock, UnknownSku, or ValueError for an empty order or a quantity below 1.
    """
    raise NotImplementedError


def release(pool: ConnectionPool, order_id: UUID) -> bool:
    """Give the reserved stock back. True if this call released it, False if the order has
    no reservation or it was already released."""
    raise NotImplementedError
