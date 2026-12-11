SELECT toDate(event_time, 'America/New_York') AS day, uniqExact(user_id) AS active_users, countIf(name = 'purchase') AS purchases,
       sumIf(amount, name = 'purchase') AS revenue, round(uniqExactIf(user_id, name = 'purchase') / uniqExact(user_id), 4) AS conversion
FROM events FINAL
WHERE site_id = {site_id:UInt32} AND deleted = 0
  AND event_time >= toDateTime64({from:Date}, 3, 'UTC') - INTERVAL 1 DAY AND event_time < toDateTime64({to:Date}, 3, 'UTC') + INTERVAL 2 DAY
  AND day BETWEEN {from:Date} AND {to:Date}
GROUP BY day ORDER BY day
