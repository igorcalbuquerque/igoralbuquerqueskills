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

    def create_table(self):
        def key(name, kind):
            return {"AttributeName": name, "KeyType": kind}

        self._client.create_table(
            TableName=self._table, BillingMode="PAY_PER_REQUEST", KeySchema=[key("order_id", "HASH")],
            AttributeDefinitions=[{"AttributeName": n, "AttributeType": "S"} for n in ("order_id", "customer_id", "warehouse_id", "sort", "external_ref")],
            GlobalSecondaryIndexes=[{"IndexName": n, "KeySchema": ks, "Projection": {"ProjectionType": "ALL"}} for n, ks in (
                ("by_customer", [key("customer_id", "HASH"), key("sort", "RANGE")]), ("by_warehouse", [key("warehouse_id", "HASH"), key("sort", "RANGE")]),
                ("by_ref", [key("external_ref", "HASH")]))])
        self._client.get_waiter("table_exists").wait(TableName=self._table)

    def create(self, order):
        order = replace(order, status="open")
        existing = self.get(order.order_id)
        if existing:
            if replace(existing, status="open") == order:
                return
            raise OrderExists(order.order_id)
        row = {"order_id": order.order_id, "customer_id": order.customer_id, "warehouse_id": order.warehouse_id,
               "created_at": order.created_at, "sort": f"{order.created_at}#{order.order_id}", "status": "open",
               "items": [{"sku": i.sku, "quantity": i.quantity, "unit_price": i.unit_price} for i in order.items]}
        if order.external_ref:
            row["external_ref"] = order.external_ref
            if self._client.query(TableName=self._table, IndexName="by_ref", KeyConditionExpression="external_ref = :e",
                                  ExpressionAttributeValues=_wire({":e": order.external_ref}))["Items"]:
                raise ExternalRefTaken(order.external_ref)
        self._client.put_item(TableName=self._table, Item=_wire(row))

    def get(self, order_id):
        raw = self._client.get_item(TableName=self._table, Key=_wire({"order_id": order_id}), ConsistentRead=True).get("Item")
        return _order(raw) if raw else None

    def _all(self, index, key, value, forward, extra):
        args = {"TableName": self._table, "IndexName": index, "KeyConditionExpression": f"{key} = :v", "ScanIndexForward": forward, **extra}
        args["ExpressionAttributeValues"] = {**_wire({":v": value}), **extra.get("ExpressionAttributeValues", {})}
        rows = []
        while True:
            out = self._client.query(**args)
            rows += out["Items"]
            if "LastEvaluatedKey" not in out:
                return [_order(r) for r in rows]
            args["ExclusiveStartKey"] = out["LastEvaluatedKey"]

    def _slice(self, rows, limit, cursor):
        n = int(cursor or 0)
        return rows[n:n + limit], str(n + limit) if n + limit < len(rows) else None

    def list_by_customer(self, customer_id, limit=20, cursor=None):
        return self._slice(self._all("by_customer", "customer_id", customer_id, False, {}), limit, cursor)

    def list_open(self, warehouse_id, limit=20, cursor=None):
        return self._slice(self._all("by_warehouse", "warehouse_id", warehouse_id, True, {
            "FilterExpression": "#s = :o", "ExpressionAttributeNames": {"#s": "status"}, "ExpressionAttributeValues": _wire({":o": "open"})}), limit, cursor)

    def change_status(self, order_id, new_status):
        order = self.get(order_id)
        if order is None:
            raise OrderNotFound(order_id)
        if order.status not in ALLOWED.get(new_status, ()):
            raise InvalidTransition(new_status)
        self._client.update_item(TableName=self._table, Key=_wire({"order_id": order_id}), UpdateExpression="SET #s = :n",
                                 ExpressionAttributeNames={"#s": "status"}, ExpressionAttributeValues=_wire({":n": new_status}))
        return replace(order, status=new_status)
