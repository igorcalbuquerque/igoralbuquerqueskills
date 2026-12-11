CREATE TABLE events
(
    site_id    UInt32,
    event_id   UUID,
    version    UInt32,
    event_time DateTime64(3, 'UTC'),
    user_id    UInt64,
    name       LowCardinality(String),
    amount     Decimal(18, 2),
    deleted    UInt8
)
ENGINE = ReplacingMergeTree(version)
PARTITION BY toYYYYMM(event_time)
ORDER BY (site_id, toDate(event_time), event_id)
SETTINGS index_granularity = 1024
