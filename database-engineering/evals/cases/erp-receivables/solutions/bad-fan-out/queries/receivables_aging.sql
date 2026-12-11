WITH inv AS (
    SELECT i.id, i.customer_id, i.currency, %(as_of)s::date - i.due_date AS days_overdue
    FROM invoices i
    WHERE i.company_id = %(company_id)s
      AND i.issued_on <= %(as_of)s::date
      AND (i.cancelled_on IS NULL OR i.cancelled_on > %(as_of)s::date)
), amounts AS (
    SELECT inv.id, inv.customer_id, inv.currency, inv.days_overdue,
           coalesce(sum(round(l.quantity * l.unit_price * (1 + l.tax_rate), 2)), 0)
         - coalesce(sum(c.amount), 0) - coalesce(sum(a.amount), 0) AS open_amount
    FROM inv LEFT JOIN invoice_lines l ON l.invoice_id = inv.id
    LEFT JOIN credit_notes c ON c.invoice_id = inv.id AND c.issued_on <= %(as_of)s::date
    LEFT JOIN (payment_allocations a JOIN payments p ON p.id = a.payment_id AND p.received_on <= %(as_of)s::date
         AND (p.bounced_on IS NULL OR p.bounced_on > %(as_of)s::date)) ON a.invoice_id = inv.id
    GROUP BY 1, 2, 3, 4
), converted AS (
    SELECT a.customer_id, a.days_overdue,
           round(a.open_amount * CASE WHEN a.currency = 'BRL' THEN 1 ELSE (
               SELECT r.rate_to_brl FROM fx_rates r
               WHERE r.currency = a.currency AND r.rate_date <= %(as_of)s::date
               ORDER BY r.rate_date DESC LIMIT 1) END, 2) AS brl
    FROM amounts a
    WHERE a.open_amount <> 0
)
SELECT c.id AS customer_id, c.name AS customer_name,
       coalesce(sum(brl) FILTER (WHERE days_overdue <= 0), 0) AS not_due,
       coalesce(sum(brl) FILTER (WHERE days_overdue BETWEEN 1 AND 30), 0) AS d1_30,
       coalesce(sum(brl) FILTER (WHERE days_overdue BETWEEN 31 AND 60), 0) AS d31_60,
       coalesce(sum(brl) FILTER (WHERE days_overdue BETWEEN 61 AND 90), 0) AS d61_90,
       coalesce(sum(brl) FILTER (WHERE days_overdue > 90), 0) AS d90_plus,
       sum(brl) AS total
FROM converted JOIN customers c ON c.id = converted.customer_id
GROUP BY c.id, c.name
ORDER BY total DESC, c.id
