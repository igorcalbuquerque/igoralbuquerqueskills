from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from typing import Protocol


class NotFound(Exception):
    pass


class AlreadyExists(Exception):
    pass


class StaleVersion(Exception):
    """The entity was changed by someone else since it was loaded."""


class UnknownProduct(Exception):
    """An order line refers to a product that does not exist."""


@dataclass
class Product:
    id: str
    name: str
    price: Decimal
    version: int = 0


@dataclass
class OrderLine:
    product_id: str
    quantity: int
    unit_price: Decimal


@dataclass
class Order:
    id: str
    customer: str
    placed_at: datetime  # always with a time zone
    lines: list[OrderLine] = field(default_factory=list)  # the order of the lines matters
    note: str | None = None
    version: int = 0  # 0 until it is stored


class ProductRepository(Protocol):
    def add(self, product: Product) -> None: ...
    def get(self, product_id: str) -> Product: ...
    def save(self, product: Product) -> None: ...


class OrderRepository(Protocol):
    def add(self, order: Order) -> None:
        """Store a new order and set its version to 1. AlreadyExists, UnknownProduct."""

    def get(self, order_id: str) -> Order:
        """The order with its lines. NotFound."""

    def save(self, order: Order) -> None:
        """Store the order as it is now, lines included, and increase its version. NotFound, StaleVersion,
        UnknownProduct. The object and the stored order are unchanged if it fails."""

    def list_by_customer(self, customer: str, limit: int = 20) -> list[Order]:
        """Newest first, with their lines."""
