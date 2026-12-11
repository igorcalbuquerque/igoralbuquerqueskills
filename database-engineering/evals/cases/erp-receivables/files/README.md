# Receivables aging

PostgreSQL 18. One row per customer that has at least one open invoice on the `as_of` date.

| Column | Meaning |
|---|---|
| `customer_id`, `customer_name` | |
| `not_due` | open amount of invoices with `due_date >= as_of` |
| `d1_30`, `d31_60`, `d61_90`, `d90_plus` | open amount by days overdue on `as_of` |
| `total` | sum of the five columns |

Order: `total` descending, then `customer_id`.

## Rules
1. The amount of a line is `quantity * unit_price * (1 + tax_rate)`, rounded to 2 decimals per line. The invoice amount is the sum of its lines.
2. An invoice exists from `issued_on` and stops existing on `cancelled_on`.
3. A credit note reduces its invoice from `issued_on` of the credit note.
4. A payment can be split over several invoices (`payment_allocations`). It counts from `received_on`. A bounced payment stops counting on `bounced_on`.
5. The open amount is the invoice amount minus credit notes minus payments. Invoices with an open amount of zero do not appear. Overpaid invoices do appear, as a negative amount.
6. The report is in BRL. Convert the open amount of each invoice with the most recent rate on or before `as_of`, and round to 2 decimals per invoice. Invoices in BRL need no rate.
