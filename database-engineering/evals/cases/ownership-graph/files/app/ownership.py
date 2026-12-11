from decimal import Decimal

from neo4j import Driver

MAX_DEPTH = 15


def setup(driver: Driver) -> None:
    """Create constraints and indexes. Safe to run at every deploy."""
    raise NotImplementedError


def set_ownership(driver: Driver, owner_id: str, owned_id: str, percent: Decimal) -> None:
    """Record that owner owns `percent` of owned, replacing an earlier value. Creates missing companies.
    Raises ValueError unless 0 < percent <= 100, and for a company that would own itself."""
    raise NotImplementedError


def get_percent(driver: Driver, owner_id: str, owned_id: str) -> Decimal | None:
    raise NotImplementedError


def holdings(driver: Driver, company_id: str, max_depth: int = 5) -> list[tuple[str, int]]:
    """Every company owned directly or indirectly within max_depth steps, with its shortest distance.
    Without the company itself. Sorted by distance, then id. ValueError unless max_depth is an int from 1 to MAX_DEPTH."""
    raise NotImplementedError


def shortest_chain(driver: Driver, owner_id: str, owned_id: str) -> list[str] | None:
    """Ids from owner to owned along a shortest chain of at most MAX_DEPTH steps, or None."""
    raise NotImplementedError
