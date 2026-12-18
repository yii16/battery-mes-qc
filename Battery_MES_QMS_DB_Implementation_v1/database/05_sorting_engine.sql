-- Battery MES+QMS | 05_sorting_engine.sql
-- 按型号、容量区间、ACIR、K值匹配分选规则。
-- 多条规则同时命中时，priority 最小者优先。
-- 未命中任何 A/B/C 规则：REJECT。
-- A/B 为合格；C 为降级；REJECT 为报废。

-- 注：由于云库版本较老不兼容，已经用子查询替换原代码中的LATERAL，更新后代码如下：

-- 【降级兼容版 fn_apply_sorting】
CREATE OR REPLACE FUNCTION fn_apply_sorting(p_batch_no VARCHAR)
RETURNS INTEGER
LANGUAGE plpgsql
AS $$
DECLARE
  v_updated INTEGER := 0;
BEGIN
  WITH picked AS (
    SELECT i.result_id,
           (SELECT sr.rule_id FROM qms_sorting_rule sr
             WHERE sr.model_id=o.model_id AND sr.is_active=TRUE
               AND CURRENT_TIMESTAMP >= sr.effective_from
               AND (sr.effective_to IS NULL OR CURRENT_TIMESTAMP < sr.effective_to)
               AND i.actual_capacity BETWEEN sr.min_capacity AND sr.max_capacity
               AND i.acir_value <= sr.max_acir
               AND i.calculated_k_val <= sr.max_k_value
             ORDER BY sr.priority ASC, sr.rule_id LIMIT 1) AS rule_id,
           (SELECT sr.grade_name FROM qms_sorting_rule sr
             WHERE sr.model_id=o.model_id AND sr.is_active=TRUE
               AND CURRENT_TIMESTAMP >= sr.effective_from
               AND (sr.effective_to IS NULL OR CURRENT_TIMESTAMP < sr.effective_to)
               AND i.actual_capacity BETWEEN sr.min_capacity AND sr.max_capacity
               AND i.acir_value <= sr.max_acir
               AND i.calculated_k_val <= sr.max_k_value
             ORDER BY sr.priority ASC, sr.rule_id LIMIT 1) AS grade_name
    FROM qms_inspection_result i
    JOIN mes_cell_instance c ON c.cell_code=i.cell_code
    JOIN mes_production_order o ON o.order_id=c.order_id
    WHERE c.batch_no=p_batch_no AND i.is_final=TRUE
  )
  UPDATE qms_inspection_result i
  SET rule_id=p.rule_id,
      allocated_grade=COALESCE(p.grade_name,'REJECT'),
      is_qualified=COALESCE(p.grade_name IN ('A','B'),FALSE),
      disposal_action=CASE
        WHEN p.grade_name IN ('A','B') THEN 'PASS'
        WHEN p.grade_name='C' THEN 'DOWNGRADE'
        ELSE 'SCRAP'
      END
  FROM picked p
  WHERE i.result_id=p.result_id;

  GET DIAGNOSTICS v_updated = ROW_COUNT;

  UPDATE mes_cell_instance c
  SET current_step='SORTED'
  WHERE c.batch_no=p_batch_no
    AND c.current_step='INSPECTED'   -- 守卫(BUG-04加固,2026-11-12)：仅推进待分选态电芯；
    AND EXISTS (                     -- 中间态电芯保持原状，不令整批分选撞逐级状态机触发器
      SELECT 1 FROM qms_inspection_result i
      WHERE i.cell_code=c.cell_code AND i.is_final=TRUE
        AND i.allocated_grade <> 'PENDING'
    );
  RETURN v_updated;
END;
$$;

-- 执行分选
SELECT fn_apply_sorting('BATCH-DEMO-001') AS sorted_rows;

-- 核验代码，查看A/B/C/REJECT的分布情况
SELECT allocated_grade, is_qualified, disposal_action, COUNT(*) AS qty
FROM qms_inspection_result i
JOIN mes_cell_instance c ON c.cell_code=i.cell_code
WHERE c.batch_no='BATCH-DEMO-001' AND i.is_final=TRUE
GROUP BY allocated_grade, is_qualified, disposal_action
ORDER BY allocated_grade;