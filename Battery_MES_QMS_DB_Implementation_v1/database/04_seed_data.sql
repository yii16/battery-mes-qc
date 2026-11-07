-- Battery MES+QMS | 04_seed_data.sql
-- 在已执行 01_schema_fresh.sql、03_master_data.sql 后执行。
-- 生成 100,000 颗电芯 + 200,000 条工序绑定历史 + 100,000 条检测记录。
-- 容量/内阻/K值采用正态分布近似；不良率由分选规则自然形成，不保证恰好落在某个百分比。
-- 若需要严格控制 1%~3%不良率，应在数据生成后依据统计结果校准分布参数。
-- 可重复执行：已存在的 cell_code / inspection_no / bind 不会重复插入。

CREATE OR REPLACE PROCEDURE sp_generate_demo_data(p_cell_count INT DEFAULT 100000)
LANGUAGE plpgsql
AS $$
DECLARE
  v_order_id VARCHAR(32) := 'ORDER-DEMO-001';
  v_batch_no VARCHAR(64) := 'BATCH-DEMO-001';
  v_model_id VARCHAR(32) := 'MODEL-LFP-280A';
  v_nominal_capacity NUMERIC(8,3);
BEGIN
  IF p_cell_count <= 0 THEN
    RAISE EXCEPTION 'p_cell_count must be > 0';
  END IF;

  SELECT nominal_capacity INTO v_nominal_capacity
  FROM base_cell_model WHERE model_id = v_model_id;

  IF NOT FOUND THEN
    RAISE EXCEPTION 'Demo model not found. Run 03_master_data.sql first.';
  END IF;

  IF NOT EXISTS (SELECT 1 FROM mes_production_order WHERE order_id=v_order_id) THEN
    RAISE EXCEPTION 'Demo order not found. Run 03_master_data.sql first.';
  END IF;

  -- 1) 电芯单体：条码唯一，生成时间分散在近30天。
  INSERT INTO mes_cell_instance(cell_code,order_id,batch_no,current_step,created_at)
  SELECT 'FC-' || v_batch_no || '-' || LPAD(g::TEXT,6,'0'),
         v_order_id, v_batch_no, 'INSPECTED',
         CURRENT_TIMESTAMP - (random()*30 || ' days')::INTERVAL
  FROM generate_series(1,p_cell_count) g
  ON CONFLICT (cell_code) DO NOTHING;

  -- 2) 为每颗电芯生成化成和分容的历史绑定记录。
  -- 所有记录均已结束，演示历史追溯；当前有效绑定由部分唯一索引控制。
  WITH ranked_cells AS (
    SELECT c.cell_code,c.created_at,
           ROW_NUMBER() OVER (ORDER BY c.cell_code) AS rn
    FROM mes_cell_instance c
    WHERE c.batch_no=v_batch_no
  ),
  ranked_channels AS (
    SELECT channel_id,
           ROW_NUMBER() OVER (ORDER BY channel_id) AS rn
    FROM equ_cabinet_channel
  ),
  channel_count AS (
    SELECT COUNT(*) AS n FROM ranked_channels
  )
  INSERT INTO mes_channel_bind_log(cell_code,channel_id,process_type,start_time,end_time)
  SELECT rc.cell_code, ch.channel_id, p.process_type,
         rc.created_at + INTERVAL '1 hour',
         rc.created_at + INTERVAL '5 hours'
  FROM ranked_cells rc
  CROSS JOIN (VALUES ('FORMATION'::VARCHAR(16)),('GRADING'::VARCHAR(16))) p(process_type)
  CROSS JOIN channel_count cc
  JOIN ranked_channels ch
    ON ch.rn = ((rc.rn - 1) % GREATEST(cc.n,1)) + 1
  WHERE NOT EXISTS (
    SELECT 1 FROM mes_channel_bind_log b
    WHERE b.cell_code=rc.cell_code AND b.process_type=p.process_type
  );

  -- 3) 检测记录：容量Ah、OCV V、ACIR mΩ、K mV/h。
  -- Box-Muller 正态近似。OCV1-OCV2 对应24小时压降。
  INSERT INTO qms_inspection_result
  (cell_code,inspection_no,actual_capacity,ocv1_voltage,ocv2_voltage,
   acir_value,calculated_k_val,allocated_grade,is_qualified,
   disposal_action,is_final,inspected_time)
  SELECT
    c.cell_code,
    1,
    GREATEST(1, v_nominal_capacity +
      4.0 * SQRT(-2*LN(GREATEST(random(),1e-12))) * COS(2*PI()*random())),
    3.3000 + 0.0100 * SQRT(-2*LN(GREATEST(random(),1e-12))) * COS(2*PI()*random()),
    0, -- 先占位，下面 UPDATE 按K值计算 OCV2
    GREATEST(0.0100, 0.1500 +
      0.0250 * SQRT(-2*LN(GREATEST(random(),1e-12))) * COS(2*PI()*random())),
    GREATEST(0.0010, 0.1500 +
      0.0450 * SQRT(-2*LN(GREATEST(random(),1e-12))) * COS(2*PI()*random())),
    'PENDING',FALSE,'RETEST',TRUE,
    c.created_at + INTERVAL '6 hours'
  FROM mes_cell_instance c
  WHERE c.batch_no=v_batch_no
    AND NOT EXISTS (
      SELECT 1 FROM qms_inspection_result i
      WHERE i.cell_code=c.cell_code AND i.inspection_no=1
    );

  UPDATE qms_inspection_result
  SET ocv2_voltage = ocv1_voltage - calculated_k_val * 24.0 / 1000.0
  WHERE allocated_grade='PENDING'
    AND cell_code IN (
      SELECT cell_code FROM mes_cell_instance WHERE batch_no=v_batch_no
    );

  RAISE NOTICE 'Seed generation finished. batch=%, requested_cells=%',v_batch_no,p_cell_count;
END;
$$;

-- 执行 10 万条数据生成：
CALL sp_generate_demo_data(100000);

-- 检查实际数量
SELECT
  (SELECT COUNT(*) FROM mes_cell_instance WHERE batch_no='BATCH-DEMO-001') AS cell_count,
  (SELECT COUNT(*) FROM mes_channel_bind_log b
     JOIN mes_cell_instance c ON c.cell_code=b.cell_code
     WHERE c.batch_no='BATCH-DEMO-001') AS bind_history_count,
  (SELECT COUNT(*) FROM qms_inspection_result i
     JOIN mes_cell_instance c ON c.cell_code=i.cell_code
     WHERE c.batch_no='BATCH-DEMO-001') AS inspection_count;
