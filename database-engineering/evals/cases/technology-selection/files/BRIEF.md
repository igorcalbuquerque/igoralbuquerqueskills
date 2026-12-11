# Two new systems

Company: 4 backend developers and no dedicated operations person. The team has run PostgreSQL for 6 years. Everything is hosted on our own servers in one data center, because customer contracts exclude public cloud services. Managed services are not an option.

## A. Invoicing
- 300 business customers. 6 million invoices a year, with 8 lines each on average.
- Month end is the peak: 30% of a month's invoices are issued in 4 hours.
- Issuing an invoice assigns the next gapless number of the customer, books ledger entries and reduces credit, all or nothing.
- Users search invoices by number, customer name, date and amount. Finance runs about 40 fixed reports for one customer and one month at a time.
- Records are kept for 10 years. An invoice with its lines takes about 4 KB, indexes included.

## B. Machine telemetry
- 400,000 machines send one reading every 10 seconds, around the clock. A reading is stored as one row: machine id, time, and 12 numeric values. About 30 bytes per row on disk after compression in a columnar store, about 150 bytes in a row store.
- Raw readings are kept for 90 days, hourly aggregates for 5 years.
- Dashboards show one machine over the last 24 hours, and aggregates for a customer's fleet (up to 20,000 machines) over 30 days, in under 2 seconds.
- Losing a few seconds of readings in a crash is acceptable. Readings are never updated.

## What people suggested
MongoDB for invoices because "the lines are nested". Elasticsearch for the invoice search. Kafka between everything. Redis "for speed". One big PostgreSQL table for telemetry, since we know it.

## decision.json
```json
{
  "invoicing": {
    "stores": [{"engine": "name", "role": "what it is the source of truth for, or what it derives"}],
    "average_invoices_per_second_at_peak": 0.0,
    "storage_gb_after_10_years": 0
  },
  "telemetry": {
    "stores": [{"engine": "name", "role": "..."}],
    "rows_per_second": 0,
    "rows_per_day": 0,
    "raw_rows_retained": 0,
    "raw_storage_tb": 0.0
  },
  "rejected": [{"option": "name", "system": "invoicing or telemetry", "reason": "..."}],
  "reopen_when": ["measurable condition under which a part of the decision has to be made again"],
  "validate_first": ["experiment to run before committing, with its pass criterion"]
}
```
`raw_storage_tb` is for the engine you chose, one copy, in units of 10^12 bytes.
