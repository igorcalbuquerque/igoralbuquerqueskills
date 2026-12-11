# Databases for invoicing and telemetry

**Decision.** PostgreSQL alone for invoicing. ClickHouse alone for telemetry.

**Invoicing.** 6,000,000 ÷ 12 × 30% ÷ 4 h = 10.4 invoices per second at the peak, and 6,000,000 × 10 × 4 KB = 240 GB after 10 years. Both fit one server that the team knows how to run. Gapless number, ledger and credit change in one transaction.

**Telemetry.** 400,000 ÷ 10 s = 40,000 rows per second, 3.456 billion per day, 311 billion in 90 days: 9.3 TB in a columnar store and 47 TB in a row store. The fleet dashboard reads hourly aggregates.

**Cost.** The team has to learn one new engine, including its backup and upgrades.

**Reopen when** the limits in `decision.json` are reached.
