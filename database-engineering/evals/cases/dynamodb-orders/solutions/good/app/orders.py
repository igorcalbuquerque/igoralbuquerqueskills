import base64
import json
from dataclasses import dataclass, replace
from decimal import Decimal

from boto3.dynamodb.types import TypeDeserializer, TypeSerializer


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
    created_at: str
    items: tuple[Item, ...]
    external_ref: str | None = None
    status: str = "open"


ALLOWED = {"shipped": ("open",), "cancelled": ("open",), "delivered": ("shipped",)}


def _wire(data):
    return {k: TypeSerializer().serialize(v) for k, v in data.items()}


def _order(raw):
    d = {k: TypeDeserializer().deserialize(v) for k, v in raw.items()}
    return Order(d["order_id"], d["customer_id"], d["warehouse_id"], d["created_at"],
                 tuple(Item(i["sku"], int(i["quantity"]), i["unit_price"]) for i in d["items"]), d.get("external_ref"), d["status"])


class OrderStore:
    def __init__(self, client, table_name: str = "orders"):
        self._client = client
        self._table = table_name

    def create_table(self) -> None:
        def key(name, kind):
            return {"AttributeName": name, "KeyType": kind}

        self._client.create_table(
            TableName=self._table, BillingMode="PAY_PER_REQUEST", KeySchema=[key("pk", "HASH")],
            AttributeDefinitions=[{"AttributeName": n, "AttributeType": "S"} for n in ("pk", "customer_id", "open_warehouse", "sort")],
            GlobalSecondaryIndexes=[
                {"IndexName": "by_customer", "KeySchema": [key("customer_id", "HASH"), key("sort", "RANGE")],
                 "Projection": {"ProjectionType": "ALL"}},
                # Sparse: open_warehouse exists only while the order is open.
                {"IndexName": "open_by_warehouse", "KeySchema": [key("open_warehouse", "HASH"), key("sort", "RANGE")],
                 "Projection": {"ProjectionType": "ALL"}}])
        self._client.get_waiter("table_exists").wait(TableName=self._table)

    def create(self, order: Order) -> None:
        order = replace(order, status="open")
        row = {"pk": f"ORDER#{order.order_id}", "order_id": order.order_id, "customer_id": order.customer_id,
               "warehouse_id": order.warehouse_id, "open_warehouse": order.warehouse_id, "created_at": order.created_at,
               "sort": f"{order.created_at}#{order.order_id}", "status": "open",
               "items": [{"sku": i.sku, "quantity": i.quantity, "unit_price": i.unit_price} for i in order.items]}
        puts = [row]
        if order.external_ref is not None:
            row["external_ref"] = order.external_ref
            puts.append({"pk": f"REF#{order.external_ref}", "order_id": order.order_id})
        try:
            self._client.transact_write_items(TransactItems=[{"Put": {
                "TableName": self._table, "Item": _wire(p), "ConditionExpression": "attribute_not_exists(pk)"}} for p in puts])
        except self._client.exceptions.TransactionCanceledException as err:
            codes = [r["Code"] for r in err.response["CancellationReasons"]]
            existing = self.get(order.order_id)
            if existing is not None:
                if replace(existing, status="open") == order:
                    return
                raise OrderExists(order.order_id) from err
            if len(codes) > 1 and codes[1] in ("ConditionalCheckFailed", "TransactionConflict"):
                raise ExternalRefTaken(order.external_ref) from err
            raise

    def get(self, order_id: str) -> Order | None:
        raw = self._client.get_item(TableName=self._table, Key=_wire({"pk": f"ORDER#{order_id}"}), ConsistentRead=True).get("Item")
        return _order(raw) if raw else None

    def _page(self, index, key, value, forward, limit, cursor):
        args = {"TableName": self._table, "IndexName": index, "KeyConditionExpression": "#k = :v", "ScanIndexForward": forward,
                "ExpressionAttributeNames": {"#k": key}, "ExpressionAttributeValues": _wire({":v": value})}
        rows, start = [], json.loads(base64.urlsafe_b64decode(cursor)) if cursor else None
        if start and start[key] != {"S": value}:
            raise ValueError("cursor belongs to another list")
        while len(rows) <= limit:
            if start:
                args["ExclusiveStartKey"] = start
            out = self._client.query(**args, Limit=limit + 1 - len(rows))
            rows += out["Items"]
            start = out.get("LastEvaluatedKey")
            if not start:
                break
        token = None
        if len(rows) > limit:
            rows = rows[:limit]
            token = base64.urlsafe_b64encode(json.dumps({k: rows[-1][k] for k in ("pk", key, "sort")}).encode()).decode()
        return [_order(r) for r in rows], token

    def list_by_customer(self, customer_id: str, limit: int = 20, cursor: str | None = None):
        return self._page("by_customer", "customer_id", customer_id, False, limit, cursor)

    def list_open(self, warehouse_id: str, limit: int = 20, cursor: str | None = None):
        return self._page("open_by_warehouse", "open_warehouse", warehouse_id, True, limit, cursor)

    def change_status(self, order_id: str, new_status: str) -> Order:
        if new_status not in ALLOWED:
            raise InvalidTransition(new_status)
        try:
            out = self._client.update_item(
                TableName=self._table, Key=_wire({"pk": f"ORDER#{order_id}"}), ReturnValues="ALL_NEW",
                UpdateExpression="SET #s = :new REMOVE open_warehouse", ConditionExpression="#s = :old",
                ExpressionAttributeNames={"#s": "status"},
                ExpressionAttributeValues=_wire({":new": new_status, ":old": ALLOWED[new_status][0]}))
            return _order(out["Attributes"])
        except self._client.exceptions.ConditionalCheckFailedException as err:
            if self.get(order_id) is None:
                raise OrderNotFound(order_id) from err
            raise InvalidTransition(new_status) from err
