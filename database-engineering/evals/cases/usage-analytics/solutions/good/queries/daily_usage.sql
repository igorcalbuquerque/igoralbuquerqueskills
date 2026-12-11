WITH current AS (
    SELECT toDate(tupleElement(last, 1), 'America/New_York') AS day, tupleElement(last, 2) AS user_id,
           tupleElement(last, 3) AS event_name, tupleElement(last, 4) AS amount
    FROM (
        -- FINAL is not enough: a correction can change event_time, which is part of the sorting key.
        SELECT event_id, argMax((event_time, user_id, name, amount, deleted), version) AS last
        FROM events
        WHERE site_id = {site_id:UInt32}
          AND event_time >= toDateTime64(toString({from:Date}) || ' 00:00:00', 3, 'America/New_York') - INTERVAL 49 HOUR
          AND event_time < toDateTime64(toString({to:Date} + 1) || ' 00:00:00', 3, 'America/New_York') + INTERVAL 49 HOUR
        GROUP BY event_id
    )
    WHERE tupleElement(last, 5) = 0 AND day BETWEEN {from:Date} AND {to:Date}
), per_day AS (
    SELECT day, uniqExact(user_id) AS users, countIf(event_name = 'purchase') AS bought,
           sumIf(amount, event_name = 'purchase') AS money, uniqExactIf(user_id, event_name = 'purchase') AS buyers
    FROM current GROUP BY day
)
SELECT d.day AS day, p.users AS active_users, p.bought AS purchases, p.money AS revenue,
       if(p.users = 0, 0, round(p.buyers / p.users, 4)) AS conversion
FROM (SELECT {from:Date} + number AS day FROM numbers(toUInt32({to:Date} - {from:Date} + 1))) AS d
LEFT JOIN per_day AS p ON p.day = d.day
ORDER BY day
