# order-service

DynamoDB, Python 3, boto3. `OrderStore` receives a boto3 DynamoDB client (`boto3.client("dynamodb")`).

| # | Access pattern | Rate |
|---|---|---|
| 1 | Create an order; callers retry with the same order id | 400/s |
| 2 | Get an order with its items by order id | 2,000/s |
| 3 | Orders of a customer, newest first, paged | 600/s |
| 4 | Open orders of a warehouse, oldest first, paged | 50/s |
| 5 | Change the status: `open` to `shipped` or `cancelled`, `shipped` to `delivered` | 300/s |
| 6 | An `external_ref` from a marketplace can be used by only one order | with 1 |

A warehouse has up to 3 million orders in history, and a few thousand open ones. An order has at most 60 items.
