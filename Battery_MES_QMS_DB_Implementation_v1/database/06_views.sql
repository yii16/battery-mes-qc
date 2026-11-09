-- Battery MES+QMS | 06_views.sql

CREATE OR REPLACE VIEW v_batch_grade_summary AS
SELECT
  c.batch_no,
  o.model_id,
  COUNT(*) AS inspected_count,
  SUM(CASE WHEN i.allocated_grade='A' THEN 1 ELSE 0 END) AS grade_a_count,
  SUM(CASE WHEN i.allocated_grade='B' THEN 1 ELSE 0 END) AS grade_b_count,
  SUM(CASE WHEN i.allocated_grade='C' THEN 1 ELSE 0 END) AS grade_c_count,
  SUM(CASE WHEN i.allocated_grade='REJECT' THEN 1 ELSE 0 END) AS reject_count,
  ROUND(
    100.0 * SUM(CASE WHEN i.is_qualified THEN 1 ELSE 0 END)
    / NULLIF(COUNT(*),0), 2
  ) AS qualified_rate_pct,
  ROUND(AVG(i.actual_capacity),3) AS avg_capacity_ah,
  ROUND(AVG(i.acir_value),4) AS avg_acir_mohm,
  ROUND(AVG(i.calculated_k_val),5) AS avg_k_mv_h
FROM mes_cell_instance c
JOIN mes_production_order o ON o.order_id=c.order_id
JOIN qms_inspection_result i ON i.cell_code=c.cell_code AND i.is_final=TRUE
GROUP BY c.batch_no,o.model_id;

CREATE OR REPLACE VIEW v_daily_production_summary AS
SELECT
  DATE(i.inspected_time) AS inspect_date,
  i.allocated_grade,
  COUNT(*) AS qty,
  SUM(CASE WHEN i.is_qualified THEN 1 ELSE 0 END) AS qualified_qty,
  SUM(CASE WHEN NOT i.is_qualified THEN 1 ELSE 0 END) AS unqualified_qty
FROM qms_inspection_result i
WHERE i.is_final=TRUE
GROUP BY DATE(i.inspected_time),i.allocated_grade;

CREATE OR REPLACE VIEW v_cell_trace AS
SELECT
  c.cell_code,c.batch_no,c.current_step,c.created_at AS cell_created_at,
  o.order_no,o.order_status,o.model_id,
  i.inspection_no,i.actual_capacity,i.ocv1_voltage,i.ocv2_voltage,
  i.acir_value,i.calculated_k_val,i.allocated_grade,i.is_qualified,
  i.disposal_action,i.inspected_time
FROM mes_cell_instance c
JOIN mes_production_order o ON o.order_id=c.order_id
LEFT JOIN qms_inspection_result i ON i.cell_code=c.cell_code AND i.is_final=TRUE;
