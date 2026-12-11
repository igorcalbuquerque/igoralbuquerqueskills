from dataclasses import dataclass
from uuid import UUID


class OutOfStock(Exception):
    def __init__(self, sku: str):
        super().__init__(f"not enough stock for {sku}")
        self.sku = sku


class UnknownSku(Exception):
    def __init__(self, sku: str):
        super().__init__(f"unknown sku {sku}")
        self.sku = sku


@dataclass(frozen=True)
class Item:
    sku: str
    quantity: int


@dataclass(frozen=True)
class Reservation:
    order_id: UUID
    status: str
    items: tuple[Item, ...]
