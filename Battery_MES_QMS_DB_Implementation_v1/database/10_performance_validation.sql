-- Battery MES+QMS | 10_performance_validation.sql
-- 在完成 10 万条数据导入和分选后执行。
ANALYZE base_cell_model;
ANALYZE mes_production_batch;
ANALYZE mes_production_order;
ANALYZE mes_cell_instance;
ANALYZE mes_channel_bind_log;
ANALYZE qms_inspection_result;

--DROP INDEX idx_cell_batch_no;
--CREATE INDEX idx_cell_batch_no ON mes_cell_instance(batch_no);

-- 1) 按批次查询电芯
EXPLAIN ANALYZE
SELECT cell_code,current_step,created_at
FROM mes_cell_instance
WHERE batch_no='BATCH-DEMO-001'
ORDER BY cell_code
LIMIT 100;


-- 测试有无索引查询的性能
EXPLAIN ANALYZE 
SELECT COUNT(*) FROM mes_cell_instance WHERE batch_no='BATCH-DEMO-001';


-- 2) 电芯完整追溯 JOIN
EXPLAIN ANALYZE
SELECT c.cell_code,c.batch_no,o.order_no,o.order_status,
       i.allocated_grade,i.actual_capacity,i.acir_value
FROM mes_cell_instance c
JOIN mes_production_order o ON o.order_id=c.order_id
LEFT JOIN qms_inspection_result i
  ON i.cell_code=c.cell_code AND i.is_final=TRUE
WHERE c.cell_code='FC-BATCH-DEMO-001-000001';

-- 3) 批次质量聚合
EXPLAIN ANALYZE
SELECT allocated_grade,COUNT(*),AVG(actual_capacity),AVG(acir_value)
FROM qms_inspection_result i
JOIN mes_cell_instance c ON c.cell_code=i.cell_code
WHERE c.batch_no='BATCH-DEMO-001' AND i.is_final=TRUE
GROUP BY allocated_grade;

--DROP INDEX idx_inspection_disposal;
--CREATE INDEX idx_inspection_disposal ON qms_inspection_result(disposal_action) WHERE disposal_action <> 'PASS';

-- 4) 不良品列表
EXPLAIN ANALYZE
SELECT i.cell_code,i.allocated_grade,i.disposal_action,i.inspected_time
FROM qms_inspection_result i
WHERE i.disposal_action <> 'PASS'
ORDER BY i.inspected_time DESC
LIMIT 100;

-- 5) 查看表与索引统计
SELECT relname,n_live_tup
FROM pg_stat_user_tables
WHERE schemaname=current_schema()
ORDER BY n_live_tup DESC;

SELECT indexrelname,idx_scan,idx_tup_read,idx_tup_fetch
FROM pg_stat_user_indexes
WHERE schemaname=current_schema()
ORDER BY idx_scan DESC;

-- 性能实验记录要求：
-- 同一数据量、同一查询条件、同一客户端、重复执行至少5次；
-- 记录冷/热缓存情况，不要只挑最快的一次；
-- 不要为了“展示索引”而强制 enable_seqscan=off 作为正式结论。
