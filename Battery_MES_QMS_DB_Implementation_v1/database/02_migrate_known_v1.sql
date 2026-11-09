-- Battery MES+QMS | 02_migrate_known_v1.sql
-- 仅适用于：已执行仓库原始 01_schema_ddl.sql，且 11 张旧表均存在的数据库。
-- 不适用于“实际五张表名称/字段尚未核实”的数据库。
-- 执行前：备份；先执行 00_preflight.sql；逐项确认现有字段/约束与 legacy/01_schema_ddl_original.sql 一致。
-- 若数据库当前只有五张不同结构的表，请停止本脚本，先由 A 做字段映射。
BEGIN;

-- 1) 新增批次主表，并从已有工单回填批次。
CREATE TABLE IF NOT EXISTS mes_production_batch (
    batch_no VARCHAR(64) PRIMARY KEY,
    model_id VARCHAR(32) NOT NULL REFERENCES base_cell_model(model_id),
    planned_quantity INT NOT NULL CHECK (planned_quantity > 0),
    batch_status VARCHAR(16) NOT NULL DEFAULT 'CREATED'
      CHECK (batch_status IN ('CREATED','RELEASED','PROD','DONE','CLOSED')),
    planned_start_time TIMESTAMPTZ,
    actual_start_time TIMESTAMPTZ,
    finish_time TIMESTAMPTZ,
    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    CONSTRAINT uq_batch_model UNIQUE (batch_no, model_id)
);

INSERT INTO mes_production_batch(batch_no, model_id, planned_quantity)
SELECT batch_no, model_id, SUM(target_quantity)
FROM mes_production_order
GROUP BY batch_no, model_id
ON CONFLICT (batch_no) DO NOTHING;

-- 2) 让工单引用批次，并提供复合键供电芯验证 batch_no 一致性。
DO $$
BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname='uq_order_id_batch') THEN
    ALTER TABLE mes_production_order
      ADD CONSTRAINT uq_order_id_batch UNIQUE(order_id, batch_no);
  END IF;
  IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname='fk_order_batch_model') THEN
    ALTER TABLE mes_production_order
      ADD CONSTRAINT fk_order_batch_model
      FOREIGN KEY(batch_no, model_id)
      REFERENCES mes_production_batch(batch_no, model_id);
  END IF;
  IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname='fk_cell_order_batch') THEN
    ALTER TABLE mes_cell_instance
      ADD CONSTRAINT fk_cell_order_batch
      FOREIGN KEY(order_id, batch_no)
      REFERENCES mes_production_order(order_id, batch_no);
  END IF;
END $$;

-- 3) 移除“每颗电芯只能有一条质检记录”的旧唯一约束，允许复测。
ALTER TABLE qms_inspection_result
  DROP CONSTRAINT IF EXISTS qms_inspection_result_cell_code_key;

ALTER TABLE qms_inspection_result
  ADD COLUMN IF NOT EXISTS inspection_no INT NOT NULL DEFAULT 1;
ALTER TABLE qms_inspection_result
  ADD COLUMN IF NOT EXISTS rule_id VARCHAR(32);
ALTER TABLE qms_inspection_result
  ADD COLUMN IF NOT EXISTS is_final BOOLEAN NOT NULL DEFAULT TRUE;
ALTER TABLE qms_inspection_result
  ADD COLUMN IF NOT EXISTS inspected_by VARCHAR(32);

DO $$
BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname='uq_cell_inspection_no') THEN
    ALTER TABLE qms_inspection_result
      ADD CONSTRAINT uq_cell_inspection_no UNIQUE(cell_code, inspection_no);
  END IF;
  IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname='fk_inspection_rule') THEN
    ALTER TABLE qms_inspection_result
      ADD CONSTRAINT fk_inspection_rule FOREIGN KEY(rule_id)
      REFERENCES qms_sorting_rule(rule_id);
  END IF;
END $$;

-- 4) 新增曲线引用表；旧 mongo_curve_id 暂时保留，避免丢失历史数据。
CREATE TABLE IF NOT EXISTS mes_process_curve_ref (
    curve_ref_id BIGSERIAL PRIMARY KEY,
    bind_id BIGINT NOT NULL REFERENCES mes_channel_bind_log(bind_id) ON DELETE CASCADE,
    process_type VARCHAR(16) NOT NULL CHECK (process_type IN ('FORMATION','GRADING')),
    step_no INT NOT NULL CHECK (step_no > 0),
    step_name VARCHAR(64),
    mongo_doc_id VARCHAR(64) NOT NULL UNIQUE,
    curve_status VARCHAR(16) NOT NULL DEFAULT 'AVAILABLE'
      CHECK (curve_status IN ('PENDING','AVAILABLE','FAILED','ARCHIVED')),
    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    CONSTRAINT uq_bind_process_step UNIQUE(bind_id, process_type, step_no)
);

-- 5) 历史绑定唯一约束会阻止复测，删除该约束；用部分唯一索引只限制“当前有效绑定”。
ALTER TABLE mes_channel_bind_log
  DROP CONSTRAINT IF EXISTS uq_cell_process;
CREATE UNIQUE INDEX IF NOT EXISTS uq_active_cell_process
  ON mes_channel_bind_log(cell_code, process_type) WHERE end_time IS NULL;
CREATE UNIQUE INDEX IF NOT EXISTS uq_active_channel
  ON mes_channel_bind_log(channel_id) WHERE end_time IS NULL;

-- 6) 新索引
CREATE INDEX IF NOT EXISTS idx_cell_order_id ON mes_cell_instance(order_id);
CREATE INDEX IF NOT EXISTS idx_curve_bind ON mes_process_curve_ref(bind_id, process_type);
CREATE INDEX IF NOT EXISTS idx_inspection_cell_time
  ON qms_inspection_result(cell_code, inspected_time DESC);
CREATE UNIQUE INDEX IF NOT EXISTS uq_cell_final_inspection
  ON qms_inspection_result(cell_code) WHERE is_final = TRUE;

-- 7) 重要：旧规则档位 A1/A2/B 与新界面 A/B/C 的映射不能盲目自动执行。
-- 先检查：
-- SELECT model_id, grade_name, COUNT(*) FROM qms_sorting_rule GROUP BY model_id, grade_name;
-- 经业务负责人确认后再按 A1->A、A2->B、B->C 做映射。
-- 同时检查容量、内阻、K值阈值，避免不同档位范围冲突。
COMMIT;
