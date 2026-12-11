# InfluxDB
Versions covered: 3 Core and 3 Enterprise 3.12 (latest 3.12.3), 2.x OSS (2.10.3), 1.x OSS (1.13.2) · Checked: 2026-12-10

The three major versions are different databases that share line protocol. Identify the version first: query language, cardinality limits, duplicate handling and retention semantics all change. Sections describe v3 unless a version is named. Statements marked "observed on 3.12.3" were run against the official Core image.

| | v1 | v2 OSS | v3 Core | v3 Enterprise |
|---|---|---|---|---|
| Query | InfluxQL (Flux optional) | Flux, InfluxQL | SQL, InfluxQL | SQL, InfluxQL |
| Container | database + retention policy | organization + bucket | database | database |
| Table name | measurement | measurement | table | table |
| Storage | TSM, local disk | TSM, local disk | Parquet on disk or object store | Parquet, or the upgraded engine (default for clusters created on 3.11+) |
| High series cardinality | Memory problem | Memory problem | Not a storage problem | Not a storage problem |
| Long time ranges | Yes | Yes | Limited by file count | Yes, with compaction |
| Clustering | Commercial edition | No | No | Yes |

Flux does not run on v3 and is in maintenance mode: no new features, no end of life announced.

## Contents
- [Fit](#fit)
- [Discover first](#discover-first)
- [Data modeling and types](#data-modeling-and-types)
- [Querying](#querying)
- [Indexing](#indexing)
- [Consistency and transactions](#consistency-and-transactions)
- [Performance](#performance)
- [Schema change and operations](#schema-change-and-operations)
- [Limits](#limits)
- [Version-dependent features](#version-dependent-features)
- [Common mistakes](#common-mistakes)
- [Validation](#validation)
- [Sources](#sources)

## Fit
Fits append-mostly metrics, sensor and event data with a timestamp, read by time range and source, and removed by age.

Does not fit data that is updated or deleted row by row, transactions, or entity storage. For history beyond about 72 hours, Core with default settings does not fit either: use Enterprise, v2, or another engine. The vendor positions Core for edge, non-critical and single-node use.

## Discover first
Read-only and cheap:
```bash
influxdb3 --version                   # prints edition and version
influxdb3 show databases
influxdb3 show retention              # effective period per database and table
influxdb3 query -d _internal "SELECT * FROM system.tables"     # columns, series key order, caches
influxdb3 query -d app "SELECT column_name, data_type FROM information_schema.columns WHERE table_name = 'reading'"
influxdb3 query -d app "SELECT count(*) AS files, sum(size_bytes) AS bytes FROM system.parquet_files WHERE table_name = 'reading'"
influxdb3 query -d app "SELECT query_text, end2end_duration, parquet_files FROM system.queries ORDER BY issue_time DESC LIMIT 20"
```
`system.databases` and `system.tables` exist only in the `_internal` database; `system.parquet_files` and `system.queries` are read from the user database (observed on 3.12.3).

v2: `influx version`, `influx bucket list` (shows retention and shard group duration). v1: `SHOW DATABASES`, `SHOW RETENTION POLICIES ON app`, `SHOW FIELD KEYS`. On v1 and v2, exact cardinality commands (`SHOW SERIES EXACT CARDINALITY`, a Flux count of every tag value) are expensive on a server that already suffers from cardinality; run them one tag at a time.

## Data modeling and types
A point is `table,tag1=a,tag2=b field1=1.5,field2=3i timestamp`.
```text
reading,site=lis,device=d-17 temp_c=21.4,battery_mv=3710i,ok=true 1765324800
```
The identity of a row is table + tag set + timestamp. Fields are not part of it.

| | Tag | Field |
|---|---|---|
| Purpose | Who or where: identifies the series | What was measured |
| Types | String only | Float, integer (`3i`), unsigned (`3u`), string, boolean |
| v1, v2 | Indexed. Each new combination is a new series in the index | Not indexed. Filtering scans |
| v3 | Dictionary column, part of the primary key and sort order | Plain column |
| High-cardinality identifier (request id, user id) | v1, v2: no. v3: accepted | v1, v2: yes, as string field |

- Two devices that report in the same instant need a tag that tells them apart. Without it they are the same point and one value disappears.
- Put attributes in separate tags, not in the table name or a joined string (`temp.lis.d-17`).
- v3: the first write sets the physical order of the tags for good. Create the table explicitly with the most filtered tag first:
```bash
influxdb3 create database --retention-period 30d app
influxdb3 create table --database app --tags site,device --fields temp_c:float64,battery_mv:int64 reading
```
- v3: keep tables narrow and homogeneous. A table per kind of reading is better than one sparse table with hundreds of columns.

| Topic | Rule |
|---|---|
| Field type | Fixed by the first write. `temp_c=22i` after a float is rejected with 400 (observed on 3.12.3). In v1 the type is fixed per shard only, so types can differ over time and queries then return partial data. Always send the decimal point or the `i`. |
| Money | No decimal type in line protocol. Use an integer field in minor units. |
| Time | UTC, nanoseconds. v3 guesses the precision from the magnitude by default: always send `precision`. Without a timestamp the server uses its own clock, so a retry creates a second point. |
| NULL | An omitted field is null. A null tag is left out of the row key. A row needs at least one field. |
| Name clash | The same name for a tag and a field is rejected in v3 (observed on 3.12.3). |
| Text | Case-sensitive names and values. In SQL, double quotes are identifiers and single quotes are strings: `site = "a"` fails with "No field named a". |

## Querying
### Write
```bash
curl "$URL/api/v3/write_lp?db=app&precision=second&accept_partial=false" \
  --header "Authorization: Bearer $TOKEN" --data-binary @batch.lp
```
With `accept_partial=true`, the default, valid lines are stored and the request still answers 400 with the list of rejected lines. Treat that response as "some lines lost", not as "nothing written". `no_sync=true` answers before the WAL is persisted, so a crash can lose acknowledged data. The vendor recommends batches of 10,000 lines or 10 MB, whichever comes first.

v3 also accepts the v1 `/write` and v2 `/api/v2/write` endpoints, so existing Telegraf agents and clients can keep writing. There is no SQL `INSERT`, `UPDATE` or `DELETE` (observed on 3.12.3).

### Duplicate points
| Version | Same table, tag set and timestamp written twice |
|---|---|
| v1, v2 | Field sets are merged; the newest value of a field wins |
| v3 | Field sets are merged; which value of the same field survives is **not guaranteed**, with any delay between the writes |

Retrying an identical batch is therefore safe in all versions. Correcting a value by rewriting the point is safe only in v1 and v2. In v3, append a point with its own timestamp and read the latest one, or store a correction in a separate field.

### Read (SQL, v3)
```sql
SELECT date_bin(INTERVAL '5 minutes', time) AS bucket, device, avg(temp_c) AS avg_c
FROM reading
WHERE time >= now() - INTERVAL '6 hours' AND site = $site
GROUP BY 1, device
ORDER BY 1;
```
```bash
curl "$URL/api/v3/query_sql" --header "Authorization: Bearer $TOKEN" --json '{
  "db": "app",
  "q": "SELECT time, temp_c FROM reading WHERE site = $site AND time >= $since ORDER BY time DESC LIMIT 100",
  "params": {"site": "lis", "since": "2026-12-01T00:00:00Z"}}'
```
Parameters are supported in `WHERE` predicates. `INTERVAL $x`, identifiers and function arguments are not: compute the bound in the application and pass a timestamp, and take column names from an allowlist.

- Put a lower bound on `time` in each query. Without one, v3 plans every file of the table.
- Latest value per device: a Last Value Cache (`SELECT * FROM last_cache('reading', 'lvc_name')`) or a window over a bounded range. The cache lives in memory.
- Rows have no default order in SQL: add `ORDER BY time`. Paginate by `time` plus the tags, not by `OFFSET`.

### InfluxQL in v3 and Flux in v2
InfluxQL in v3 covers `SELECT` and part of `SHOW`. `SELECT ... INTO` and `SHOW SERIES CARDINALITY` are rejected (observed on 3.12.3), so continuous queries and downsampling based on `INTO` must be rebuilt, for example in the Processing Engine.

Flux (v2): begin with operations that are pushed to storage, in this order.
```js
from(bucket: "app")
  |> range(start: -6h)
  |> filter(fn: (r) => r._measurement == "reading" and r._field == "temp_c" and r.site == "lis")
  |> aggregateWindow(every: 5m, fn: mean, createEmpty: false)
```
A filter built with string concatenation or arithmetic is not pushed down. Never join user input into Flux text: the client libraries offer escaping (the JavaScript client has a `flux` template tag), and tags or fields chosen by a user come from an allowlist.

## Indexing
There is no index to create for ordinary filters in Core.

| Version | What makes a filter fast |
|---|---|
| v1 | Time and tags. The default index is `inmem`; set `index-version = "tsi1"` for large cardinality |
| v2 | Time and tags, TSI index. A filter on a field value scans the range |
| v3 | Time range first, then the first tags in the sort order. Enterprise adds custom file indexes |

v3 caches are separate structures: Last Value Cache for "current state", Distinct Value Cache for lists of tag values. Their memory grows with the number of key combinations, so cardinality still matters there.

## Consistency and transactions
No transactions, no row locks and no conditional writes. Each write request is validated line by line.

- v3 acknowledges after the WAL flush, once per second by default. A single client that writes one point at a time therefore waits up to about a second per request: batch, or write concurrently.
- Data becomes queryable after that flush. Core then writes Parquet about every 10 minutes.
- Enterprise clusters: a query node learns of new writes through object storage, so a read right after a write may not include it. Do not design read-after-write across nodes.

| Answer | Meaning | Action |
|---|---|---|
| 400 | Parse or type error, possibly partial | Do not retry unchanged. Log the lines listed in the body |
| 422 | Database or column limit exceeded | Not transient |
| 429 | WAL buffer full, or query memory exhausted (3.12) | Retry the write with backoff; narrow the query |
| 5xx, timeout | Unknown result | Resend the identical batch with the same timestamps |

## Performance
`EXPLAIN` plans only. **`EXPLAIN ANALYZE` executes the query.** In the plan look at the number of Parquet files, the time predicate inside the scan, and `DeduplicateExec`, which is the price of overlapping files. `system.queries` gives duration and file count per executed query, on that node.

- Reduce in this order: time range, columns, tags. `SELECT *` on a wide table reads every column.
- Late data creates extra files for old time blocks, so a Core query can reach the file limit with less than 72 hours.
- Precompute aggregates for dashboards over long ranges and write them to a separate table with longer retention.
- v1, v2: watch series count and memory together. The usual cause is an identifier in a tag: move it to a field, start a new measurement, and let the old data expire.
- v2: windows much shorter than the sampling interval, and `map()`, `join()` or `pivot()` early in a script move raw data into memory.

## Schema change and operations
- v3 adds columns on write, or explicitly with `influxdb3 update table --tags ... --fields name:type` (3.12). Type change, removal and tag reordering need a new table and a copy.
- Schema on write means that a typo creates a new column permanently. Enterprise 3.12 can create a database with `--schema-mode explicit`, which cannot be changed later.

### Retention
| | v1, v2 | v3 |
|---|---|---|
| Scope | Retention policy or bucket | Database. Enterprise also per table; Core 3.12.3 rejects the option on `create table` |
| `0` | Infinite | **Everything is expired** (observed on 3.12.3). Infinite is `none` |
| Visibility | Expired data can be queried until its whole shard group is deleted | Filtered at query time, but the Parquet engine can return rows from files that span the cutoff |
| Minimum | 1 hour | 1 hour |

In v3 a point older than the retention period is accepted with 204 and never appears in results (observed on 3.12.3). Check retention before a backfill. Where the cutoff is a legal requirement, also filter on `time` and confirm physical deletion.

### Delete
| Version | Row deletion |
|---|---|
| v3 Core | None. Only whole tables or databases, soft by default; `--hard-delete now` removes the data |
| v3 Enterprise, upgraded engine | `influxdb3 delete rows` by time and tag equality. Asynchronous: up to 24 hours by default |
| v2 | `influx delete --start --stop --predicate`. Equality and `AND` only, not by field. Omitting the predicate deletes the whole range in the bucket |
| v1 | `DELETE FROM` by time and tags; `DROP SERIES` by tags |

For personal data, design one table or database per deletable unit, or short retention, before choosing Core.

### Backup, upgrade, security
- Core has no backup command. Copy the object store files in the documented order (snapshots before data and WAL, catalog last) or stop the server. Enterprise has `influxdb3 create backup` on the upgraded engine only. v2: `influx backup` and `influx restore`. v1: `influxd backup -portable`.
- 3.10 and 3.12 change the catalog on first start and older binaries then refuse to load it. Back up the catalog first.
- 1.x or 2.x to 3 is a migration to another product, not an upgrade: export, rewrite Flux, rebuild tasks, run both in parallel.
- Core has only admin tokens, with access to everything. Tokens scoped by database, users and roles are Enterprise features. Put an API of your own in front of Core when several tenants read from it, and do not start it with `--without-auth` outside a test.

## Limits
| Limit (vendor documented) | Core | Enterprise |
|---|---|---|
| Databases | 5 | 100 |
| Tables, all databases | 2,000 | 10,000 (configurable) |
| Columns per table, time included | 500 | 500 (configurable) |
| Parquet files per query | 432, about 72 hours at most; a query above it fails | Not limited in the same way |
| HTTP request | 10 MB default | 10 MB default |

`--query-file-limit` raises the Core limit at the risk of running out of memory; the vendor advises against it. v1 `inmem` index: 1,000,000 series per database and 100,000 values per tag key by default, after which new series are rejected.

## Version-dependent features
| Feature | Since/changed in | Note |
|---|---|---|
| SQL; Flux | SQL from v3; Flux in v2, optional in v1 | Neither exists on the other side |
| Upgraded storage engine | Enterprise 3.11 | Default for new clusters only. Row delete and built-in backup need it |
| Concurrent query limit with finite default | 3.12 | The larger of 50 and 4 times the query parallelism; extra queries wait |
| WAL buffer limit enforced, 429 | 3.12 | Writers need retry |
| Explicit schema mode, users and roles (GA) | Enterprise 3.12 | Off by default |

## Common mistakes
- Flux or v2 tasks planned for v3 -> nothing runs -> SQL or InfluxQL and the Processing Engine.
- Core chosen for a year of history -> queries fail on the file limit -> Enterprise, v2 or another engine.
- Rewriting a point to correct it in v3 -> either value can be returned -> append and read the latest.
- `--retention-period 0d` meaning "forever" -> all data expired -> `none`.
- Identifier as a tag in v1 or v2 -> memory growth and rejected writes -> field.
- Integer and float mixed in one field -> rejected lines -> fix the type in the writer.
- Ignoring the body of a 400 -> silent partial loss -> log and alert on rejected lines.

## Validation
1. Write a batch twice and count the rows: the number must not change.
2. Write two sources with the same timestamp and confirm two rows.
3. Send a line with the wrong type in a valid batch and confirm that the client reports it.
4. Run the widest dashboard range against production-sized data, with late arrivals, and read `parquet_files` in `system.queries`.
5. Write a point just inside and one just outside retention, and query both.
6. v1, v2: project the series count (product of the distinct values that really occur together) for one year.
7. Restore a backup to another server and compare counts per table.

## Sources
- [InfluxDB 3 Core release notes](https://docs.influxdata.com/influxdb3/core/release-notes/)
- [Which InfluxDB 3](https://docs.influxdata.com/influxdb3/which-influxdb-3/)
- [Line protocol and duplicate points, v3](https://docs.influxdata.com/influxdb3/core/reference/line-protocol/)
- [Schema design, v3](https://docs.influxdata.com/influxdb3/core/write-data/best-practices/schema-design/)
- [Write API, v3](https://docs.influxdata.com/influxdb3/core/write-data/http-api/v3-write-lp/)
- [Parameterized SQL](https://docs.influxdata.com/influxdb3/core/query-data/sql/parameterized-queries/)
- [Durability](https://docs.influxdata.com/influxdb3/core/reference/internals/durability/)
- [Data retention, v3](https://docs.influxdata.com/influxdb3/core/reference/internals/data-retention/)
- [Configuration options, v3](https://docs.influxdata.com/influxdb3/core/reference/config-options/)
- [Database, table and column limits, Core](https://docs.influxdata.com/influxdb3/core/admin/databases/)
- [Limits, Enterprise](https://docs.influxdata.com/influxdb3/enterprise/admin/databases/)
- [Row deletion, Enterprise](https://docs.influxdata.com/influxdb3/enterprise/admin/delete-data/)
- [Backup and restore, Core](https://docs.influxdata.com/influxdb3/core/admin/backup-restore/)
- [v2 release notes](https://docs.influxdata.com/influxdb/v2/reference/release-notes/influxdb/)
- [v2 high cardinality](https://docs.influxdata.com/influxdb/v2/write-data/best-practices/resolve-high-cardinality/)
- [v2 duplicate points](https://docs.influxdata.com/influxdb/v2/write-data/best-practices/duplicate-points/)
- [v2 retention](https://docs.influxdata.com/influxdb/v2/reference/internals/data-retention/)
- [v1 configuration](https://docs.influxdata.com/influxdb/v1/administration/config/)
- [The future of Flux](https://docs.influxdata.com/flux/v0/future-of-flux/)
