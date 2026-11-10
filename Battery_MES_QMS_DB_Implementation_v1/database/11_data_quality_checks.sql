-- Battery MES+QMS | 11_data_quality_checks.sql
-- 数据完整性验收查询。

-- 1) 课程要求：总行数至少 100000（本方案生成的电芯表单表即达到100000）
SELECT COUNT(*) AS cell_rows FROM mes_cell_instance;

-- 2) 目标批次数据量
SELECT batch_no,COUNT(*) AS cell_count
FROM mes_cell_instance
GROUP BY batch_no ORDER BY batch_no;

-- 3) 电芯批次与工单批次不一致（应为0）
SELECT COUNT(*) AS invalid_batch_link
FROM mes_cell_instance c
JOIN mes_production_order o ON o.order_id=c.order_id
WHERE c.batch_no<>o.batch_no;

-- 4) 同一物理通道多个有效绑定（应为0）
SELECT channel_id,COUNT(*)
FROM mes_channel_bind_log
WHERE end_time IS NULL
GROUP BY channel_id HAVING COUNT(*)>1;

-- 5) 同一电芯同一工序多个有效绑定（应为0）
SELECT cell_code,process_type,COUNT(*)
FROM mes_channel_bind_log
WHERE end_time IS NULL
GROUP BY cell_code,process_type HAVING COUNT(*)>1;

-- 6) 最终检测记录重复（应为0）
SELECT cell_code,COUNT(*)
FROM qms_inspection_result
WHERE is_final=TRUE
GROUP BY cell_code HAVING COUNT(*)>1;

-- 7) 分选结果统计
SELECT allocated_grade,is_qualified,disposal_action,COUNT(*)
FROM qms_inspection_result
WHERE is_final=TRUE
GROUP BY allocated_grade,is_qualified,disposal_action
ORDER BY allocated_grade;

-- 8) 规则未匹配/待处理记录（分选后应为0条PENDING）
SELECT COUNT(*) AS pending_count
FROM qms_inspection_result
WHERE is_final=TRUE AND allocated_grade='PENDING';

-- 9) 曲线引用孤儿检查（应为0）
SELECT COUNT(*) AS orphan_curve_ref
FROM mes_process_curve_ref r
LEFT JOIN mes_channel_bind_log b ON b.bind_id=r.bind_id
WHERE b.bind_id IS NULL;

-- 13张表全量清单
SELECT 'base_cell_model' t, COUNT(*) FROM base_cell_model
UNION ALL SELECT 'equ_formation_cabinet', COUNT(*) FROM equ_formation_cabinet
UNION ALL SELECT 'equ_cabinet_channel',   COUNT(*) FROM equ_cabinet_channel
UNION ALL SELECT 'mes_production_batch',  COUNT(*) FROM mes_production_batch
UNION ALL SELECT 'mes_production_order',  COUNT(*) FROM mes_production_order
UNION ALL SELECT 'mes_cell_instance',     COUNT(*) FROM mes_cell_instance
UNION ALL SELECT 'mes_channel_bind_log',  COUNT(*) FROM mes_channel_bind_log
UNION ALL SELECT 'mes_process_curve_ref', COUNT(*) FROM mes_process_curve_ref
UNION ALL SELECT 'qms_sorting_rule',      COUNT(*) FROM qms_sorting_rule
UNION ALL SELECT 'qms_inspection_result', COUNT(*) FROM qms_inspection_result
UNION ALL SELECT 'sys_role',              COUNT(*) FROM sys_role
UNION ALL SELECT 'sys_user',              COUNT(*) FROM sys_user
UNION ALL SELECT 'sys_audit_log',         COUNT(*) FROM sys_audit_log
ORDER BY 1;