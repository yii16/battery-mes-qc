-- Battery MES+QMS | 04_seed_data.sql
-- 在已执行 01_schema_fresh.sql、03_master_data.sql 后执行。
-- 生成 100,000 颗电芯 + 200,000 条工序绑定历史 + 100,000 条检测记录。
-- 容量/内阻/K值采用正态分布近似；不良率由分选规则自然形成，不保证恰好落在某个百分比。
-- 若需要严格控制 1%~3%不良率，应在数据生成后依据统计结果校准分布参数。
-- 可重复执行：已存在的 cell_code / inspection_no / bind 不会重复插入。

-- 注：由于云库版本（兼容PostgreSQL 9.2.4）太老，不支持原代码中CREATE PROCEDURE这中间存储过程的语法（PG 11），故将代码修改如下：

DO $$
DECLARE
  v_order_id VARCHAR(32) := 'ORDER-DEMO-001';
  v_batch_no VARCHAR(64) := 'BATCH-DEMO-001';
  v_model_id VARCHAR(32) := 'MODEL-LFP-280A';
  v_nominal_capacity NUMERIC(8,3);
  p_cell_count INT := 100000;
BEGIN
  SELECT nominal_capacity INTO v_nominal_capacity
  FROM base_cell_model WHERE model_id = v_model_id;

  -- 1) 电芯单体 (修复了时间间隔表达式)
  INSERT INTO mes_cell_instance(cell_code,order_id,batch_no,current_step,created_at)
  SELECT 'FC-' || v_batch_no || '-' || LPAD(g::TEXT,6,'0'),
         v_order_id, v_batch_no, 'INSPECTED',
         CURRENT_TIMESTAMP - random() * interval '30 days'
  FROM generate_series(1,p_cell_count) g
  ON CONFLICT (cell_code) DO NOTHING;

  -- 2) 绑定历史
  WITH ranked_cells AS (
    SELECT c.cell_code,c.created_at,
           ROW_NUMBER() OVER (ORDER BY c.cell_code) AS rn
    FROM mes_cell_instance c WHERE c.batch_no=v_batch_no
  ),
  ranked_channels AS (
    SELECT channel_id, ROW_NUMBER() OVER (ORDER BY channel_id) AS rn
    FROM equ_cabinet_channel
  ),
  channel_count AS ( SELECT COUNT(*) AS n FROM ranked_channels )
  INSERT INTO mes_channel_bind_log(cell_code,channel_id,process_type,start_time,end_time)
  SELECT rc.cell_code, ch.channel_id, p.process_type,
         rc.created_at + interval '1 hour',
         rc.created_at + interval '5 hours'
  FROM ranked_cells rc
  CROSS JOIN (VALUES ('FORMATION'::VARCHAR(16)),('GRADING'::VARCHAR(16))) p(process_type)
  CROSS JOIN channel_count cc
  JOIN ranked_channels ch ON ch.rn = ((rc.rn - 1) % GREATEST(cc.n,1)) + 1
  WHERE NOT EXISTS (
    SELECT 1 FROM mes_channel_bind_log b
    WHERE b.cell_code=rc.cell_code AND b.process_type=p.process_type
  );

  -- 3) 检测记录 (使用 ABS 强制保证正数，避开数学函数兼容性报错)
  INSERT INTO qms_inspection_result
  (cell_code,inspection_no,actual_capacity,ocv1_voltage,ocv2_voltage,
   acir_value,calculated_k_val,allocated_grade,is_qualified,
   disposal_action,is_final,inspected_time)
  SELECT
    c.cell_code, 1,
    ABS(v_nominal_capacity + 4.0 * SQRT(-2*LN(GREATEST(random(),1e-12))) * COS(2*PI()*random())),
    3.3000 + 0.0100 * SQRT(-2*LN(GREATEST(random(),1e-12))) * COS(2*PI()*random()),
    1.0, -- 占位符
    ABS(0.1500 + 0.0250 * SQRT(-2*LN(GREATEST(random(),1e-12))) * COS(2*PI()*random())),
    ABS(0.1500 + 0.0450 * SQRT(-2*LN(GREATEST(random(),1e-12))) * COS(2*PI()*random())),
    'PENDING',FALSE,'RETEST',TRUE, c.created_at + interval '6 hours'
  FROM mes_cell_instance c
  WHERE c.batch_no=v_batch_no
    AND NOT EXISTS (
      SELECT 1 FROM qms_inspection_result i
      WHERE i.cell_code=c.cell_code AND i.inspection_no=1
    );

  -- 4) 更新真实 OCV2
  UPDATE qms_inspection_result
  SET ocv2_voltage = ocv1_voltage - calculated_k_val * 24.0 / 1000.0
  WHERE allocated_grade='PENDING'
    AND cell_code IN ( SELECT cell_code FROM mes_cell_instance WHERE batch_no=v_batch_no );

  RAISE NOTICE '最终修复版造数完成，总数=%', p_cell_count;
END $$;