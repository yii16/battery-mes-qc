BEGIN;

-- ==================== 以下为 §3.3 造数主体 ====================
DO $$
DECLARE
  -- ===== 换一张工单时只改这一段 =====
  v_order_id    VARCHAR(32) := 'ORDER-DEMO-003';
  v_order_no    VARCHAR(64) := 'MO-DEMO-003';
  v_batch_no    VARCHAR(64) := 'BATCH-DEMO-002';
  v_model_id    VARCHAR(32) := 'MODEL-NCM-12B';
  v_serial_from INT        := 1;       -- 条码流水起点
  p_cell_count  INT        := 3200;    -- 本批造数颗数；计划 5000，留 1800 未投产，工单显示"生产中"
  v_t0          TIMESTAMPTZ := '2026-12-10 08:00:00+08:00';  -- 投料窗口起点
  v_window_min  NUMERIC    := 3840;    -- 投料窗口长度（分钟），64 小时
  -- 分布参数（三元 NCM-12B：标称 12Ah / 3.7V）
  v_cap_mean  NUMERIC := 12.26;  v_cap_sd  NUMERIC := 0.22;    -- 容量 Ah
  v_ocv_mean  NUMERIC := 3.75;   v_ocv_sd  NUMERIC := 0.010;   -- OCV1 V
  v_acir_mean NUMERIC := 2.00;   v_acir_sd NUMERIC := 0.33;    -- 内阻 mΩ
  v_k_mean    NUMERIC := 0.15;   v_k_sd    NUMERIC := 0.045;   -- K 值 mV/h
  v_bad_p     NUMERIC := 0.008;  -- 低容量不良品占比（容量低于 C 档下限，落入 REJECT）
  -- ===== 以下不用改 =====
  v_step_min DOUBLE PRECISION;
  v_cnt      INT;
  v_sorted   INTEGER;
BEGIN
  -- 守卫 1：参数与线上的工单主数据一致
  SELECT COUNT(*) INTO v_cnt FROM mes_production_order o
   WHERE o.order_id = v_order_id AND o.order_no = v_order_no
     AND o.batch_no = v_batch_no AND o.model_id = v_model_id;
  IF v_cnt <> 1 THEN
    RAISE EXCEPTION '工单主数据与脚本参数不一致：%', v_order_id;
  END IF;

  -- 守卫 2：拒绝重复造数
  SELECT COUNT(*) INTO v_cnt FROM mes_cell_instance WHERE order_id = v_order_id;
  IF v_cnt > 0 THEN
    RAISE EXCEPTION '工单 % 已有 % 颗电芯，拒绝重复造数', v_order_id, v_cnt;
  END IF;

  v_step_min := v_window_min / p_cell_count;

  -- 1) 电芯：先落在 INSPECTED（已完成化成、老化、分容并已检测），由分选函数推进到 SORTED
  INSERT INTO mes_cell_instance (cell_code, order_id, batch_no, current_step, created_at)
  SELECT 'FC-' || v_batch_no || '-' || LPAD((v_serial_from + g - 1)::TEXT, 6, '0'),
         v_order_id, v_batch_no, 'INSPECTED',
         v_t0 + (g - 1) * v_step_min * interval '1 minute'
  FROM generate_series(1, p_cell_count) g;

  -- 2) 工序绑定：化成 [+1h, +5h)，分容 [+49h, +53h)
  --    分容通道整体错开半个通道池，避免和化成撞同一通道（只使用 NORMAL 通道）
  WITH ranked_cells AS (
    SELECT c.cell_code, c.created_at,
           ROW_NUMBER() OVER (ORDER BY c.cell_code) AS rn
    FROM mes_cell_instance c WHERE c.order_id = v_order_id
  ), ranked_channels AS (
    SELECT channel_id,
           ROW_NUMBER() OVER (ORDER BY channel_id) AS rn
    FROM equ_cabinet_channel WHERE channel_status = 'NORMAL'
  )
  INSERT INTO mes_channel_bind_log (cell_code, channel_id, process_type, start_time, end_time)
  SELECT rc.cell_code, ch.channel_id, p.process_type,
         rc.created_at + CASE WHEN p.process_type = 'FORMATION' THEN interval '1 hour'  ELSE interval '49 hours' END,
         rc.created_at + CASE WHEN p.process_type = 'FORMATION' THEN interval '5 hours' ELSE interval '53 hours' END
  FROM ranked_cells rc
  CROSS JOIN (VALUES ('FORMATION'::VARCHAR(16)), ('GRADING'::VARCHAR(16))) p (process_type)
  CROSS JOIN (SELECT COUNT(*) AS n FROM ranked_channels) cc
  JOIN ranked_channels ch
    ON ch.rn = ((rc.rn - 1 + CASE WHEN p.process_type = 'GRADING' THEN cc.n / 2 ELSE 0 END) % cc.n) + 1;

  -- 3) 检测记录：先落 PENDING，由分选函数定档
  --    OCV2 = OCV1 - K × 24h / 1000，与 04 号脚本同一口径，三列自洽可复核
  INSERT INTO qms_inspection_result
    (cell_code, inspection_no, actual_capacity, ocv1_voltage, ocv2_voltage,
     acir_value, calculated_k_val, allocated_grade, is_qualified, disposal_action,
     is_final, inspected_time)
  SELECT s.cell_code, 1, s.cap, s.ocv1,
         ROUND(s.ocv1 - s.k * 24.0 / 1000.0, 4),
         s.acir, s.k, 'PENDING', FALSE, 'RETEST', TRUE, s.inspected_time
  FROM (
    SELECT c.cell_code,
           ROUND((CASE WHEN random() < v_bad_p
                       THEN 10.6 + 0.55 * random()
                       ELSE ABS(v_cap_mean + v_cap_sd * SQRT(-2 * LN(GREATEST(random(), 1e-12))) * COS(2 * PI() * random()))
                  END)::numeric, 3) AS cap,
           ROUND(ABS(v_ocv_mean + v_ocv_sd * SQRT(-2 * LN(GREATEST(random(), 1e-12))) * COS(2 * PI() * random()))::numeric, 4) AS ocv1,
           ROUND(ABS(v_acir_mean + v_acir_sd * SQRT(-2 * LN(GREATEST(random(), 1e-12))) * COS(2 * PI() * random()))::numeric, 4) AS acir,
           ROUND(ABS(v_k_mean + v_k_sd * SQRT(-2 * LN(GREATEST(random(), 1e-12))) * COS(2 * PI() * random()))::numeric, 5) AS k,
           c.created_at + interval '60 hours' AS inspected_time
    FROM mes_cell_instance c
    WHERE c.order_id = v_order_id AND c.current_step = 'INSPECTED'
  ) s;

  -- 4) 分选定档 + 电芯推进到 SORTED（审计触发器逐行留痕）
  v_sorted := fn_apply_sorting(v_batch_no);

  RAISE NOTICE '造数完成：电芯 % 颗，绑定 % 条，分选定档 % 行', p_cell_count, p_cell_count * 2, v_sorted;
END $$;

-- ==================== 以下为 §3.5 ①②③ 校验查询 ====================
-- ① 看板口径：预期 MO-DEMO-003 的 target_quantity=5000 / cell_count=3200 / completed_quantity=3200
SELECT o.order_no, o.batch_no, o.model_id, o.target_quantity, o.order_status,
       COUNT(c.cell_code) AS cell_count,
       COALESCE(SUM(CASE WHEN c.current_step = 'SORTED' THEN 1 ELSE 0 END), 0) AS completed_quantity
FROM mes_production_order o
LEFT JOIN mes_cell_instance c ON c.order_id = o.order_id
GROUP BY o.order_id, o.order_no, o.batch_no, o.model_id, o.target_quantity, o.order_status
ORDER BY o.order_no;

-- ② 新批次分档：预期 A≈55% / B≈42% / C≈2% / REJECT≈0.8%，不良率落在 2.2%~3.4%
SELECT i.allocated_grade, COUNT(*) AS qty,
       ROUND(100.0 * COUNT(*) / SUM(COUNT(*)) OVER (), 2) AS pct
FROM qms_inspection_result i
JOIN mes_cell_instance c ON c.cell_code = i.cell_code
WHERE c.batch_no = 'BATCH-DEMO-002' AND i.is_final = TRUE
GROUP BY i.allocated_grade ORDER BY i.allocated_grade;

-- ③ 三个数都必须是 0：待定档最终记录 / 电芯挂错批次 / 新数据同通道时间重叠
SELECT
  (SELECT COUNT(*) FROM qms_inspection_result
    WHERE is_final = TRUE AND allocated_grade = 'PENDING') AS pending_final,
  (SELECT COUNT(*) FROM mes_cell_instance c
     JOIN mes_production_order o ON o.order_id = c.order_id
    WHERE c.batch_no <> o.batch_no) AS wrong_batch_link,
  (SELECT COUNT(*) FROM mes_channel_bind_log a
     JOIN mes_channel_bind_log b ON a.channel_id = b.channel_id AND a.bind_id < b.bind_id
      AND a.start_time < b.end_time AND b.start_time < a.end_time
    WHERE a.cell_code LIKE 'FC-BATCH-DEMO-002-%'
      AND b.cell_code LIKE 'FC-BATCH-DEMO-002-%') AS channel_overlap;

-- ==================== 提交造数 ====================
COMMIT;
