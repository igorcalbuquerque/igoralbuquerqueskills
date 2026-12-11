# Redis

Versions covered: Redis Open Source 8.2 to 8.12 (8.12.2, 2026-12-08), Valkey 9.2 (9.2.2, 2026-12-09) where it differs · Checked: 2026-12-10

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
Good for caches, sessions, counters, rate limits, leaderboards, short queues, and state that can be rebuilt. Poor as the only copy of data you cannot lose: an acknowledged write can disappear on failover even with AOF and `WAIT`.

Decide which role an instance has. **Cache and durable state need opposite eviction and persistence settings, so use separate instances.**

**Redis or Valkey.** Valkey forked from Redis 7.2.4. They are no longer supersets of each other.

| | Redis Open Source 8.x | Valkey |
| --- | --- | --- |
| License | choice of RSALv2, SSPLv1 or AGPLv3 (7.4: RSALv2 or SSPLv1; 7.2 and older: BSD) | BSD-3-Clause |
| JSON, search, time series, probabilistic types, vector sets | built in | not in the core server |
| Compare and delete | `DELEX key IFEQ v` (8.4) | `DELIFEQ key v` (9.0); `DELEX` from 9.2 |
| Cluster databases | 0 only | several, with `cluster-databases` (9.0) |
| `lazyfree-lazy-*` defaults | `no` | `yes` |
| Data files | 7.4+ RDB and AOF do not load in Valkey | reads files up to Redis 7.2 |

Managed services run one or the other with commands removed. Check before using any command newer than 7.2.

## Discover first
```bash
redis-cli INFO server        # Valkey reports redis_version:7.2.4; read server_name and valkey_version instead
redis-cli INFO memory        # used_memory, maxmemory, maxmemory_policy, mem_fragmentation_ratio
redis-cli INFO persistence   # aof_enabled, rdb_last_bgsave_status, aof_last_write_status
redis-cli INFO replication   # role, connected_slaves, per-replica lag
redis-cli INFO stats         # evicted_keys, expired_keys, keyspace_hits, keyspace_misses
redis-cli INFO keyspace      # keys against keys with a TTL, per database
redis-cli CONFIG GET maxmemory-policy   # also appendonly, appendfsync, save, min-replicas-to-write
redis-cli INFO cluster; redis-cli MODULE LIST
redis-cli --scan --pattern 'session:*' | head -50
redis-cli SLOWLOG GET 20
```

Safe in production. `--bigkeys` and `--memkeys` walk the whole keyspace incrementally: run them on a replica.
**Never run `KEYS` or `MONITOR` on a busy server.** Grep the code for key templates and record type, TTL and owner for each.

## Data modeling and types
- **Key names**: `service:entity:{id}:attr`. Include a version segment (`v2:`) when the value format changes, so old and new code coexist. Braces set the cluster slot, see below. Never place raw user input in a key: validate or hash it.
- **Every cache key needs a TTL** decided at write time. `SET` without `KEEPTTL` **removes** the existing TTL; `INCR`, `HSET` and `LPUSH` keep it.
- **Choose the type by operation**: hash for records with field updates, sorted set for ranking and time windows, set for membership, stream for work with acknowledgement, string for opaque blobs.
- **Per-element TTL**: hash fields since 7.4 (`HEXPIRE key s FIELDS n f...`), set members since 8.12 (`SEXPIRE`, Redis only).
- **Numbers**: `INCRBY` is a signed 64-bit integer. Store money in minor units. `INCRBYFLOAT` and sorted-set scores are floating point, exact for integers only up to 2^53.
- **Time**: TTLs use the server clock and keep elapsing while the server is down.
- **Missing and empty are the same** for collections: removing the last element deletes the key and its TTL. `GET` returns nil for missing, so cache a sentinel for "looked up and absent" with a short TTL.
- **Big keys** (huge hashes, lists) block the server on O(N) commands, on `DEL`, and cannot be split across shards. Use `UNLINK`, and bucket them.

## Querying
Client libraries send arguments with length prefixes, so commands are not injectable by string content. These are: Lua source built by concatenation, and `FT.SEARCH` query strings. Pass data as `KEYS` and `ARGV`, or as `PARAMS` in search.

- **Pipelining** saves round trips and is **not atomic**. Read errors for each reply.
- **Batch**: `MGET` and `MSET` in one slot. `SCAN` returns duplicates and may return zero elements with a non-zero cursor: loop until the cursor is 0.
- **Conditional writes** avoid most scripts: `SET k v NX PX ms`, `SET k v XX`, `SET k new IFEQ old` (Redis 8.4, Valkey 8.1; `IFNE` in Valkey 9.2).
- **Rate limit**: never `INCR` then `EXPIRE` as two calls; a crash between them leaves a key with no TTL. On Redis 8.8+: `INCREX rl:{user}:m BYINT 1 UBOUND 100 EX 60 ENX`. The second reply element is 0 when the limit is hit. Elsewhere use a script:

```lua
-- KEYS[1]=counter  ARGV[1]=window seconds
local n = redis.call('INCR', KEYS[1])
if n == 1 then redis.call('EXPIRE', KEYS[1], ARGV[1]) end
return n
```

**Streams**
- Consumer groups give **at least once** delivery. Consumers must be idempotent.
- `XREADGROUP ... >` moves entries to the pending list. A consumer that dies leaves them there: run `XAUTOCLAIM key group me <min-idle-ms> 0` in a loop, read the delivery count from `XPENDING`, and move poison messages to a dead-letter stream.
- `XACK` does not delete. Bound the stream with `XADD key MAXLEN ~ N *`. Trimming ignores consumers and can remove unread entries.
- Producer retries duplicate entries. Redis 8.6 adds `XADD key IDMP <producer> <msg-id> * f v`, which returns the original ID on a repeat. Its memory is short by default: 100 s and 100 IDs per producer. Raise both with `XCFGSET`.
- Pub/Sub keeps nothing. A disconnected subscriber loses messages.

**Cache-aside**
- Write the database first, then **delete** the cache key. Writing the new value races with concurrent readers. A stale refill can still win, so keep a TTL as the upper bound of staleness.
- **Stampede**: when a hot key expires, all callers hit the database. Combine TTL jitter (`ttl * (0.9 + rand*0.2)`), one recompute per key with `SET lock NX PX`, and serving the stale value while refreshing. Limit concurrency on the database side too.
- The application must work, degraded, when the cache is down. Set a short timeout and protect the database from the full load.

## Indexing
There is no secondary index on plain keys. Either maintain one or use the query engine.
- **Manual**: a sorted set or set per attribute, updated in the same `MULTI` or script as the record. In a cluster all those keys must share a slot. Entries of expired records stay behind, so clean them on read or by a sweep.
- **Redis Search** (Redis 8 and later, in core): `FT.CREATE idx ON HASH PREFIX 1 order: SCHEMA status TAG total NUMERIC`. Existing keys are indexed in the background: wait for `percent_indexed` = 1 in `FT.INFO`. A document with a wrongly typed field is skipped and counted in `hash_indexing_failures`, without an error on write.

## Consistency and transactions
**Replication is asynchronous.** The primary replies before replicas have the write. On failover, the un-replicated tail is lost, and the old primary discards its divergent writes when it rejoins.

| Tool | Gives | Does not give |
| --- | --- | --- |
| `WAIT n ms` | returns how many replicas acknowledged; **you must compare it with n** | consensus. The write is applied even on timeout, and can still be lost |
| `WAITAOF 1 n ms` (7.2) | write was fsynced locally and on n replicas | strong consistency |
| `min-replicas-to-write` with `min-replicas-max-lag` | refuses writes when replicas are missing or lag; bounds the loss window | zero loss. Default is 0, disabled |

Replica reads are stale by the lag.

**Atomicity**
- Each command runs alone. `MULTI`/`EXEC` and scripts run without interleaving.
- **There is no rollback.** If a command in `EXEC` or in a script fails at run time, the earlier writes stay and, in `EXEC`, the later ones run too. Validate types and arguments before the first write.
- `WATCH` gives optimistic locking: `EXEC` returns nil when a watched key changed, so loop. `WATCH` is per connection: not on a shared multiplexed one.
- Scripts block everything. After 5 s (`busy-reply-threshold`) other clients get `BUSY`, the script is not stopped, and `SCRIPT KILL` works only if it has not written. Declare every key in `KEYS`. The script cache is volatile: on `NOSCRIPT` fall back from `EVALSHA` to `EVAL`.

**Distributed locks**
```text
SET lock:{order42} <random-token> NX PX 30000
DELEX lock:{order42} IFEQ <random-token>        # Redis 8.4+. Valkey: DELIFEQ. Older: a script with GET, compare, DEL
```
- Plain `DEL` can release a lock that another client took after yours expired.
- The lock **does not guarantee exclusion**: the holder can pause past the TTL, and a failover can lose the key. Redlock over independent primaries reduces the second problem, not the first.
- When correctness depends on it, add a **fencing token**: a number that only increases, sent with each write and checked by the protected store (`UPDATE ... WHERE fence < :token`). `INCR` can supply it, but a failover can repeat values, so prefer a sequence from the protected database. Often a conditional write in that database makes the lock unnecessary.

**Cluster**
- 16384 slots, by CRC16 of the key or of the part in `{}`. Commands, transactions and scripts over several keys need one slot, otherwise `CROSSSLOT`. Use hash tags at entity level (`{user:42}`). A tag shared by a tenant or an app puts all of it on one node.
- Clients must follow `MOVED` and `ASK` and retry `TRYAGAIN` while slots migrate. Writes to the minority side of a partition can be lost.

## Performance
- Evidence: `SLOWLOG GET` (default threshold 10 ms, execution time only, no queueing), `LATENCY DOCTOR`, `INFO commandstats`, `redis-cli --latency`, and `MEMORY USAGE key`. There is no explain for core commands: read the complexity in the command page. `FT.PROFILE` **executes** the search.
- If the slow log is clean but clients are slow, check round trips, big replies, `fork` time (`latest_fork_usec`), transparent huge pages, swap, and CPU steal.
- Command execution is single-threaded, so one `HGETALL` on a huge hash, `SMEMBERS`, `LRANGE 0 -1` or `KEYS` delays all clients.
- Levers: pipeline, smaller values, replace O(N) reads by `HMGET`, `HSCAN` or `ZRANGE ... LIMIT`, client-side caching, then replicas or shards.
- **Hot key**: sharding does not help one key. Cache it in process briefly, or copy it to N suffixed keys.

## Schema change and operations
- **Value format**: write under a new version prefix, read new then old, and let TTLs drain the old one. For keys without TTL, migrate with `SCAN` and an idempotent rewrite.
- **Memory**: `maxmemory` is 0 by default on 64-bit, so the OS kills the process instead. Replication and AOF buffers are not counted: leave free memory, and more for copy-on-write during a fork.

| Policy | Use |
| --- | --- |
| `noeviction` (default) | durable state, queues, locks. Writes fail with `OOM` when full |
| `allkeys-lru`, `allkeys-lfu` | cache |
| `allkeys-lrm`, `volatile-lrm` (Redis 8.6) | evict least recently **modified** |
| `volatile-*` | only keys with TTL. Without any, it behaves as `noeviction` |

  With any other policy, locks, sessions and queue entries can vanish early. `BLESS SET` (Redis 8.12) protects single keys.

| Persistence | Loss on crash |
| --- | --- |
| RDB (default: `save 3600 1 300 100 60 10000`) | everything since the last snapshot |
| AOF `everysec` (`appendonly` is `no` by default) | about 1 s |
| AOF `always` | at most unacknowledged writes; slow |

- Use AOF together with RDB for data that matters, and copy RDB files off the host. Test the restore. When enabling AOF on a live server use `CONFIG SET appendonly yes` first: editing the file and restarting can start from an empty AOF.
- A primary **without persistence must not restart automatically**: it comes back empty and its replicas copy the empty dataset.
- Use bounded connection pools or one multiplexed connection. Give blocking commands (`BLPOP`, `XREADGROUP BLOCK`) their own connection. Set connect and command timeouts.
- **Security**: ACL user per service with key patterns and command categories (`ACL SETUSER app on >... ~app:* +@read +@write -@dangerous`), TLS, and never a public port. `SELECT` databases are not a tenant boundary. Patch promptly: December 2026 releases of both projects fix memory-safety bugs.

## Limits

| Limit | Value |
| --- | --- |
| Key or string value | 512 MB |
| Cluster slots | 16384; suggested maximum about 1000 nodes |
| Databases, standalone | 16 (default) |
| `maxclients` | 10000 (default) |
| Script time before `BUSY` | 5 s (default) |
| Stream idempotency | 1 to 86400 s, 1 to 10000 IDs per producer |

## Version-dependent features

| Feature | Since/changed in | Note |
| --- | --- | --- |
| Multi-part AOF | 7.0 | a directory with a manifest: back it up as a unit |
| `WAITAOF` | 7.2 | needs AOF on |
| Hash field TTL | Redis 7.4, Valkey 9.0 | check the client library |
| Modules merged into the server, AGPLv3 option | Redis 8.0 | separate module loading not needed |
| `SET ... IFEQ/IFNE`, `DELEX` | Redis 8.4 | replaces the compare-and-delete script |
| Stream `IDMP`, LRM eviction | Redis 8.6 | `IDMP` loss on AOF replay fixed in the 8.12 series |
| `INCREX` | Redis 8.8 | bounded counter with TTL |
| Set member TTL, `BLESS`, `ZMOVE` | Redis 8.12 | not in Valkey 9.2 |
| Cluster databases, `DELIFEQ` | Valkey 9.0 | not in Redis |

## Common mistakes
- One instance for cache and jobs with `allkeys-lru` -> jobs evicted silently -> separate instances, `noeviction` for jobs.
- `SET` on a key that had a TTL -> it never expires -> pass `EX` again or `KEEPTTL`.
- Ignoring the result of `WAIT` -> believed durable, was not -> compare it and handle the shortfall.
- Assuming `MULTI` rolls back -> half-applied change -> validate first, one script.
- Lock without token or fencing -> two holders write -> token, conditional release, fence at the target.
- `KEYS pattern` in application code -> full stall -> `SCAN`, or maintain an index set.
- Works locally, fails in production with `CROSSSLOT` -> hash tags and cluster mode in CI.
- Consumers without `XAUTOCLAIM` -> messages stuck forever -> claim loop and dead-letter stream.
- Same TTL for a batch warm-up -> synchronized expiry -> jitter.
- Invalidating the cache inside an open database transaction -> an old value is cached again -> delete after commit.

## Validation
Checked on Redis 8.12.2 and Valkey 9.2.2 for this file: defaults, conditional set and delete, TTL loss on `SET`, no rollback in `EXEC` and scripts, `INCREX`, and stream `IDMP`.
- **Settings**: assert `maxmemory`, policy, `appendonly` and `min-replicas-to-write` at deploy against the role of the instance.
- **TTL**: sample with `SCAN` and `TTL`; alert on `-1` under prefixes that must expire. Track `keys` minus `expires`.
- **Atomicity**: run N parallel clients on the counter, lock or stock script; assert the total and that no key lacks its TTL.
- **Failover**: kill the primary under write load in staging and count acknowledged but missing writes. This is the real loss window.
- **Cluster**: run the test suite against a 3-primary cluster, not a single node.
- **Stampede**: expire the hottest key under load and count the database queries.
- **Streams**: kill a consumer between read and ack; assert the entry is processed by another, with one effect.
- **Outage**: stop Redis and check that timeouts, fallbacks and database load stay acceptable.

## Sources
- [Redis 8.12 release notes](https://raw.githubusercontent.com/redis/redis/8.12/00-RELEASENOTES)
- [Redis: what's new](https://redis.io/docs/latest/develop/whats-new/)
- [Redis 8.12 default configuration](https://raw.githubusercontent.com/redis/redis/8.12/redis.conf)
- [Redis licenses](https://redis.io/legal/licenses/)
- [Persistence](https://redis.io/docs/latest/operate/oss_and_stack/management/persistence/)
- [Key eviction](https://redis.io/docs/latest/develop/reference/eviction/)
- [Replication](https://redis.io/docs/latest/operate/oss_and_stack/management/replication/)
- [WAIT](https://redis.io/docs/latest/commands/wait/)
- [WAITAOF](https://redis.io/docs/latest/commands/waitaof/)
- [Transactions](https://redis.io/docs/latest/develop/using-commands/transactions/)
- [Scripting with Lua](https://redis.io/docs/latest/develop/programmability/eval-intro/)
- [Distributed locks](https://redis.io/docs/latest/develop/clients/patterns/distributed-locks/)
- [Cluster specification](https://redis.io/docs/latest/operate/oss_and_stack/reference/cluster-spec/)
- [Streams](https://redis.io/docs/latest/develop/data-types/streams/)
- [Stream idempotency](https://redis.io/docs/latest/develop/data-types/streams/idempotency/)
- [INCREX](https://redis.io/docs/latest/commands/increx/)
- [BLESS](https://redis.io/docs/latest/commands/bless/)
- [Cache-aside](https://redis.io/docs/latest/develop/use-cases/cache-aside/)
- [Latency](https://redis.io/docs/latest/operate/oss_and_stack/management/optimization/latency/)
- [Security](https://redis.io/docs/latest/operate/oss_and_stack/management/security/)
- [Valkey 9.2 release notes](https://raw.githubusercontent.com/valkey-io/valkey/9.2/00-RELEASENOTES)
- [Valkey migration guide](https://valkey.io/topics/migration/)
- [Valkey cluster specification](https://valkey.io/topics/cluster-spec/)
- [Valkey SET](https://valkey.io/commands/set/)
- [Valkey HEXPIRE](https://valkey.io/commands/hexpire/)
- [Valkey DELIFEQ](https://valkey.io/commands/delifeq/)
- [Valkey license](https://raw.githubusercontent.com/valkey-io/valkey/9.2/COPYING)
