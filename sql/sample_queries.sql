/* Read-only example queries for exploring the FinOpsAI database in SSMS. */
USE FinOpsAI;
GO

-- 1. Row counts
SELECT 'customers' AS table_name, COUNT(*) AS row_count FROM customers
UNION ALL SELECT 'invoices', COUNT(*) FROM invoices
UNION ALL SELECT 'invoice_items', COUNT(*) FROM invoice_items
UNION ALL SELECT 'payments', COUNT(*) FROM payments
UNION ALL SELECT 'expenses', COUNT(*) FROM expenses
UNION ALL SELECT 'bank_transactions', COUNT(*) FROM bank_transactions;

-- 2. Receivables aging
WITH open_invoices AS (
    SELECT total_amount - amount_paid AS balance, DATEDIFF(DAY, due_date, GETDATE()) AS days_late
    FROM invoices
    WHERE payment_state IN ('Pending', 'Partially Paid')
)
SELECT
    SUM(CASE WHEN days_late <= 0 THEN balance ELSE 0 END) AS current_balance,
    SUM(CASE WHEN days_late BETWEEN 1 AND 30 THEN balance ELSE 0 END) AS days_1_30,
    SUM(CASE WHEN days_late BETWEEN 31 AND 60 THEN balance ELSE 0 END) AS days_31_60,
    SUM(CASE WHEN days_late BETWEEN 61 AND 90 THEN balance ELSE 0 END) AS days_61_90,
    SUM(CASE WHEN days_late > 90 THEN balance ELSE 0 END) AS over_90
FROM open_invoices;

-- 3. Monthly cash flow
SELECT COALESCE(p.month_start, e.month_start) AS month_start,
       COALESCE(p.amount, 0) AS cash_in, COALESCE(e.amount, 0) AS cash_out,
       COALESCE(p.amount, 0) - COALESCE(e.amount, 0) AS net
FROM (SELECT DATEFROMPARTS(YEAR(payment_date), MONTH(payment_date), 1) AS month_start, SUM(amount) AS amount
      FROM payments WHERE status = 'Completed'
      GROUP BY YEAR(payment_date), MONTH(payment_date)) AS p
FULL OUTER JOIN
     (SELECT DATEFROMPARTS(YEAR(expense_date), MONTH(expense_date), 1) AS month_start, SUM(amount) AS amount
      FROM expenses GROUP BY YEAR(expense_date), MONTH(expense_date)) AS e
  ON e.month_start = p.month_start
ORDER BY month_start;

-- 4. Integrity check: should return no rows
SELECT i.invoice_number, i.amount_paid, COALESCE(SUM(p.amount), 0) AS payments_total
FROM invoices AS i
LEFT JOIN payments AS p ON p.invoice_id = i.id AND p.status = 'Completed'
GROUP BY i.invoice_number, i.amount_paid
HAVING i.amount_paid <> COALESCE(SUM(p.amount), 0);
