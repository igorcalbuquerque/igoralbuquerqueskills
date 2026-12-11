SELECT o.id,
       o.customer_id,
       o.created_at,
       (SELECT sum(i.quantity * i.price) FROM order_items i WHERE i.order_id = o.id) AS total,
       (SELECT max(p.created_at) FROM orders p
        WHERE p.customer_id = o.customer_id AND p.created_at < o.created_at) AS previous_order_at
FROM orders o
WHERE o.store_id = %(store_id)s
  AND o.created_at >= %(day)s::date::timestamp AT TIME ZONE 'America/Sao_Paulo'
  AND o.created_at < (%(day)s::date + 1)::timestamp AT TIME ZONE 'America/Sao_Paulo'
  AND o.status <> 'cancelled'
  AND o.customer_id NOT IN (SELECT customer_id FROM blocked_customers)
ORDER BY o.created_at DESC, o.id
LIMIT 50
