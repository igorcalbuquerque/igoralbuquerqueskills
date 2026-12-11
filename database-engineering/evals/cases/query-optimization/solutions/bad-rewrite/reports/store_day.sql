SELECT o.id,
       o.customer_id,
       o.created_at,
       (SELECT sum(i.quantity * i.price) FROM order_items i WHERE i.order_id = o.id) AS total,
       (SELECT max(p.created_at) FROM orders p
        WHERE p.customer_id = o.customer_id AND p.created_at < o.created_at) AS previous_order_at
FROM orders o
WHERE o.store_id = %(store_id)s
  AND o.created_at >= %(day)s::date
  AND o.created_at < %(day)s::date + 1
  AND o.status <> 'cancelled'
  AND NOT EXISTS (SELECT 1 FROM blocked_customers b WHERE b.customer_id = o.customer_id)
ORDER BY o.created_at DESC, o.id
LIMIT 50
