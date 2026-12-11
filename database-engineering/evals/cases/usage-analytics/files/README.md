# usage analytics

ClickHouse 26.8. The query gets the server-side parameters `{site_id:UInt32}`, `{from:Date}` and `{to:Date}` (both days included).

## Result
One row for **every** day from `from` to `to`, in order:

| Column | Meaning |
|---|---|
| `day` | Date in New York (`America/New_York`) |
| `active_users` | Exact number of distinct users |
| `purchases` | Events with name `purchase` |
| `revenue` | Exact sum of `amount` of the purchases |
| `conversion` | Users with a purchase ÷ active users, rounded to 4 decimals, 0 on days without users |

## About the data
- Delivery is at least once, so an event can be stored several times.
- `event_id` identifies an event. A correction is a new row with the same `event_id` and `site_id` and a higher `version`, and only the highest version counts. Client clocks get fixed this way, so a correction can move `event_time` by up to 48 hours. Other fields can change too.
- A row with `deleted = 1` withdraws the event.
- The table has 30 billion rows. Reports cover days or weeks, so a query must not read the whole history of the site.
