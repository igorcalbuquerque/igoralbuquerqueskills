# Caching

A cache is a second, unsynchronized copy. First ask whether an index, a better query or a replica makes it unnecessary, see [access choices](../decisions/access-choices.md).

## Patterns

| Pattern | Read | Write | Risk |
|---|---|---|---|
| Cache-aside | miss, load, set with TTL | write the database, then **delete** the key | stale refill race, stampede |
| Read-through | the cache library loads | same | same, hidden in the library |
| Write-through | from cache | cache and database together | partial failure leaves them different |
| Write-behind | from cache | cache now, database later | **loses acknowledged writes** on cache failure |
| Materialized view | from the view | refresh or maintain | staleness, refresh cost |

Default: cache-aside with delete **after commit** and a TTL. Deleting before commit lets another reader reload the old value. Deleting beats updating, because two writers can update the cache in the opposite order of their commits.

## The stale refill race
1. Reader misses and reads version 1 from the database.
2. Writer commits version 2 and deletes the key.
3. Reader stores version 1. It stays until the TTL ends.

Options by strength: short TTL (bounds the damage); store the row version and let a script refuse an older one, keeping a tombstone with the version on invalidation; a lease token given on miss and revoked by invalidation, so that a late set is rejected; change data capture driving the invalidation. Say which staleness is accepted.

## Stampede
When a hot key expires, all callers load it at once. Let one loader work per key (in-process future, plus a short lock in the cache across processes) while others wait briefly or get the old value. Refresh early with a probability that grows near expiry. Add jitter to TTLs, so that keys written together do not expire together. The lock needs an owner token and expiry, and waiters need a limit and a fallback.

## Keys and values
- The key contains everything that changes the answer: tenant, user or role if authorization differs, locale, filter, page, and a schema version of the value. A missing tenant is a data leak.
- Hash or encode user input in keys, with a delimiter that cannot be forged.
- Cache "not found" with a short TTL, distinct from "not cached". Do not cache errors.
- Serialize explicitly: decimals and dates as strings, with a version. Never deserialize formats that execute code (Python pickle) from a shared cache.
- Bound the value size and the number of keys. Every key has a TTL, unless eviction is configured and understood.

## Failure of the cache
- A cache outage must not be an outage, unless the database cannot carry the load. Know which one is true, by testing with the cache off.
- Use short timeouts and a circuit breaker. Waiting two seconds for a cache is worse than a miss.
- Failed invalidation after commit: retry, or rely on the TTL. Log it, since it is a correctness event.
- If it holds the only copy (sessions, counters, locks), it is a database: configure persistence and eviction accordingly.

## Do not cache
Balances or stock used to authorize an action, permissions without prompt revocation, data whose staleness nobody has agreed to, and queries that are fast already.

## Validation
Measure hit rate, database load and tail latency before and after. Test: write then read, N concurrent misses cause one load, cache down, another tenant, the race above with a forced pause, and a value written by the previous code version.

## Sources
- [Nishtala et al., Scaling Memcache at Facebook](https://www.usenix.org/system/files/conference/nsdi13/nsdi13-final170_update.pdf)
- [Vattani et al., Optimal probabilistic cache stampede prevention](https://cseweb.ucsd.edu/~avattani/papers/cache_stampede.pdf)
- [AWS: caching challenges and strategies](https://aws.amazon.com/builders-library/caching-challenges-and-strategies/)
- [Redis: key eviction](https://redis.io/docs/latest/develop/reference/eviction/)
