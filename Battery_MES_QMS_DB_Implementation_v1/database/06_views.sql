-- Battery MES+QMS | 06_views.sql

-- 批次统计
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

-- 日期统计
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

-- 电芯单体追溯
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

-- 机柜和通道的负荷状态
CREATE OR REPLACE VIEW v_cabinet_utilization AS
SELECT cab.cabinet_id, cab.cabinet_code, cab.cabinet_type, cab.total_channels,
       COUNT(DISTINCT ch.channel_id) AS active_channels,
       COUNT(b.bind_id)              AS test_times,
       ROUND(COUNT(b.bind_id)::NUMERIC /
             NULLIF(COUNT(DISTINCT ch.channel_id),0),1) AS avg_loads_per_channel
FROM equ_formation_cabinet cab
LEFT JOIN equ_cabinet_channel ch
       ON ch.cabinet_id=cab.cabinet_id AND ch.channel_status='NORMAL'
LEFT JOIN mes_channel_bind_log b ON b.channel_id=ch.channel_id
GROUP BY cab.cabinet_id, cab.cabinet_code, cab.cabinet_type, cab.total_channels;


-- 验证4张视图
-- ① 批次质量KPI
SELECT * FROM v_batch_grade_summary;
-- 期望：1行数据，显示批次 BATCH-DEMO-001 的 A/B/C/REJECT 数量及合格率。

-- ② 日×档位生产汇总
SELECT * FROM v_daily_production_summary ORDER BY inspect_date DESC LIMIT 10;
-- 期望：多行数据，按日期和档位统计了每天的产量。

-- ③ 电芯追溯
SELECT * FROM v_cell_trace WHERE cell_code='FC-BATCH-DEMO-001-000001';
-- 期望：1行数据，显示该电芯的条码、状态、型号、工单号、容量、档位、处置等全套信息。

-- 4 机柜和通道
SELECT * FROM v_cabinet_utilization ORDER BY cabinet_code;
-- 期望：10行数据，对应10台机柜，每台机柜128个通道，有效通道128个，测试总次数，以及平均每个通道跑了多少次测试