-- ============================================================================
-- Battery MES+QMS | 12_optional_enhancements.sql
-- 包含：多批次多型号扩展、绑定时间错峰、通道故障注入、复测降档演示
-- 执行前提：已完成 00~11 脚本（包含补充视图），且造数与分选已就绪。
-- 注意：本脚本具备幂等性，可重复执行。
-- ============================================================================


-- ============================================================================
-- 任务 1：多批次/多型号扩展（展示系统扩展性与配置灵活性）
-- ============================================================================
BEGIN;
INSERT INTO base_cell_model (model_id, model_name, nominal_capacity, nominal_voltage, charge_cutoff_voltage, discharge_cutoff_volt, max_acir_threshold)
VALUES ('MODEL-NCM-12B','三元方形铝壳12Ah',12.000,3.700,4.200,3.000,3.5000)
ON CONFLICT (model_id) DO NOTHING;

INSERT INTO qms_sorting_rule (rule_id, model_id, grade_name, min_capacity, max_capacity, max_acir, max_k_value, priority) VALUES
('RULE-NCM-A','MODEL-NCM-12B','A',12.150,13.000,2.5000,0.2000,10),
('RULE-NCM-B','MODEL-NCM-12B','B',11.800,13.500,3.0000,0.3500,20),
('RULE-NCM-C','MODEL-NCM-12B','C',11.200,14.000,3.5000,0.6000,30)
ON CONFLICT (rule_id) DO NOTHING;

INSERT INTO mes_production_batch (batch_no, model_id, planned_quantity)
VALUES ('BATCH-DEMO-002','MODEL-NCM-12B',5000)
ON CONFLICT (batch_no) DO NOTHING;

INSERT INTO mes_production_order (order_id, order_no, batch_no, model_id, target_quantity) 
VALUES ('ORDER-DEMO-003','MO-DEMO-003','BATCH-DEMO-002','MODEL-NCM-12B',5000)
ON CONFLICT (order_id) DO NOTHING;
COMMIT;

-- ============================================================================
-- 任务 2：绑定时间错峰（提升数据真实性，让前端折线图不再是直线）
-- 注：为避免每次执行都无脑叠加时间，这里加一个条件，只对原始全等时间的数据做一次错峰
-- ============================================================================

UPDATE mes_channel_bind_log
SET start_time = start_time + (random() * interval '2 hours')
WHERE cell_code LIKE 'FC-BATCH-DEMO-001-%'
  AND EXTRACT(MINUTE FROM start_time) = 0;


-- ============================================================================
-- 任务 3：通道故障注入（盘活机柜利用率视图）
-- ============================================================================
UPDATE equ_cabinet_channel 
SET channel_status='DISABLED'
WHERE cabinet_id='CAB-03' AND channel_index IN (37,88);

-- ============================================================================
-- 任务 4：复测流程演示（验证 13 表模型核心亮点）
-- 挑尾号 000001 的电芯，将其原本的最终记录作废，插入一条低容量的复测记录
-- ============================================================================
DO $$
DECLARE
    v_cell_code VARCHAR(64) := 'FC-BATCH-DEMO-001-000001';
    v_max_no INT;
BEGIN
    -- 检查这颗电芯是否已经有复测记录，如果没有才插入（保证幂等）
    SELECT COALESCE(MAX(inspection_no), 0) INTO v_max_no 
    FROM qms_inspection_result WHERE cell_code = v_cell_code;

    IF v_max_no = 1 THEN
        -- 1. 将第一次检测记录作废
        UPDATE qms_inspection_result SET is_final=FALSE 
        WHERE cell_code = v_cell_code AND is_final=TRUE;

        -- 2. 插入第二次检测记录（容量故意偏低：268.5）
        INSERT INTO qms_inspection_result (
            cell_code, inspection_no, actual_capacity, ocv1_voltage, ocv2_voltage, 
            acir_value, calculated_k_val, allocated_grade, is_qualified, 
            disposal_action, is_final, inspected_by
        ) VALUES (
            v_cell_code, 2, 268.500, 3.3000, 3.2964, 0.1600, 0.1500, 
            'PENDING', FALSE, 'RETEST', TRUE, 'USER-002'
        );
        
        -- 3. 重新执行全量分选（自动把它降档到 C）
        PERFORM fn_apply_sorting('BATCH-DEMO-001');
    END IF;
END $$;

