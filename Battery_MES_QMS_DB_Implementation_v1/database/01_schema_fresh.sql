-- Battery MES+QMS | 01_schema_fresh.sql
-- 仅用于【全新、空白的业务 schema】。不要在含有真实数据的 schema 上执行。
-- 本脚本不包含 DROP TABLE，不会主动删除对象。
-- 建议先在独立 schema / 测试库验证，再部署到课程云端实例。

CREATE TABLE IF NOT EXISTS base_cell_model (
    model_id VARCHAR(32) PRIMARY KEY,
    model_name VARCHAR(64) NOT NULL,
    nominal_capacity NUMERIC(8,3) NOT NULL CHECK (nominal_capacity > 0),
    nominal_voltage NUMERIC(6,3) NOT NULL CHECK (nominal_voltage > 0),
    charge_cutoff_voltage NUMERIC(6,3) NOT NULL CHECK (charge_cutoff_voltage > 0),
    discharge_cutoff_volt NUMERIC(6,3) NOT NULL CHECK (discharge_cutoff_volt > 0),
    max_acir_threshold NUMERIC(8,4) NOT NULL CHECK (max_acir_threshold > 0),
    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
);
COMMENT ON TABLE base_cell_model IS '电芯规格参数字典表；容量单位Ah，电压单位V，交流内阻单位mΩ';

CREATE TABLE IF NOT EXISTS equ_formation_cabinet (
    cabinet_id VARCHAR(32) PRIMARY KEY,
    cabinet_code VARCHAR(32) NOT NULL UNIQUE,
    total_channels INT NOT NULL CHECK (total_channels > 0),
    cabinet_type VARCHAR(16) NOT NULL
      CHECK (cabinet_type IN ('FORMATION','GRADING','INTEGRATED')),
    run_status VARCHAR(16) NOT NULL DEFAULT 'IDLE'
      CHECK (run_status IN ('IDLE','RUNNING','MAINTENANCE','FAULT')),
    ip_address VARCHAR(45),
    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
);
COMMENT ON TABLE equ_formation_cabinet IS '化成分容设备机柜台账';

CREATE TABLE IF NOT EXISTS equ_cabinet_channel (
    channel_id BIGSERIAL PRIMARY KEY,
    cabinet_id VARCHAR(32) NOT NULL
      REFERENCES equ_formation_cabinet(cabinet_id) ON DELETE RESTRICT,
    channel_index INT NOT NULL CHECK (channel_index > 0),
    channel_status VARCHAR(16) NOT NULL DEFAULT 'NORMAL'
      CHECK (channel_status IN ('NORMAL','DISABLED','CALIBRATING')),
    CONSTRAINT uq_cabinet_channel_idx UNIQUE (cabinet_id, channel_index)
);
COMMENT ON TABLE equ_cabinet_channel IS '机柜物理通道槽位表';

-- 新增：批次主表。批次与工单分离，允许一个批次对应多个工单。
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
COMMENT ON TABLE mes_production_batch IS '生产批次主表；一个批次可拆分为多个生产工单';

CREATE TABLE IF NOT EXISTS mes_production_order (
    order_id VARCHAR(32) PRIMARY KEY,
    order_no VARCHAR(64) NOT NULL UNIQUE,
    batch_no VARCHAR(64) NOT NULL,
    model_id VARCHAR(32) NOT NULL,
    target_quantity INT NOT NULL CHECK (target_quantity > 0),
    order_status VARCHAR(16) NOT NULL DEFAULT 'CREATED'
      CHECK (order_status IN ('CREATED','RELEASED','PROD','DONE')),
    start_time TIMESTAMPTZ,
    finish_time TIMESTAMPTZ,
    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    CONSTRAINT uq_order_id_batch UNIQUE (order_id, batch_no),
    CONSTRAINT fk_order_batch_model FOREIGN KEY (batch_no, model_id)
      REFERENCES mes_production_batch(batch_no, model_id) ON DELETE RESTRICT,
    CONSTRAINT chk_order_time CHECK (
      finish_time IS NULL OR start_time IS NULL OR finish_time >= start_time
    )
);
COMMENT ON TABLE mes_production_order IS '生产作业工单表';

CREATE TABLE IF NOT EXISTS mes_cell_instance (
    cell_code VARCHAR(64) PRIMARY KEY,
    order_id VARCHAR(32) NOT NULL,
    batch_no VARCHAR(64) NOT NULL,
    current_step VARCHAR(16) NOT NULL DEFAULT 'INIT'
      CHECK (current_step IN ('INIT','FORMATION','AGING','GRADING','INSPECTED','SORTED')),
    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    CONSTRAINT fk_cell_order_batch FOREIGN KEY (order_id, batch_no)
      REFERENCES mes_production_order(order_id, batch_no) ON DELETE RESTRICT
);
COMMENT ON TABLE mes_cell_instance IS '电芯单体生命周期主表；batch_no 为冗余查询字段并由复合外键保证一致';

CREATE TABLE IF NOT EXISTS mes_channel_bind_log (
    bind_id BIGSERIAL PRIMARY KEY,
    cell_code VARCHAR(64) NOT NULL REFERENCES mes_cell_instance(cell_code) ON DELETE RESTRICT,
    channel_id BIGINT NOT NULL REFERENCES equ_cabinet_channel(channel_id) ON DELETE RESTRICT,
    process_type VARCHAR(16) NOT NULL CHECK (process_type IN ('FORMATION','GRADING')),
    start_time TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    end_time TIMESTAMPTZ,
    CONSTRAINT chk_bind_time CHECK (end_time IS NULL OR end_time >= start_time)
);
COMMENT ON TABLE mes_channel_bind_log IS '通道装盘绑定与测试过程历史记录；允许同一电芯复测';

-- 新增：一个 bind/process 可关联多个工步曲线文档。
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
    CONSTRAINT uq_bind_process_step UNIQUE (bind_id, process_type, step_no)
);
COMMENT ON TABLE mes_process_curve_ref IS 'MongoDB 工步曲线引用表；每个工步文档单独关联';

CREATE TABLE IF NOT EXISTS qms_sorting_rule (
    rule_id VARCHAR(32) PRIMARY KEY,
    model_id VARCHAR(32) NOT NULL REFERENCES base_cell_model(model_id) ON DELETE RESTRICT,
    grade_name VARCHAR(16) NOT NULL
      CHECK (grade_name IN ('A','B','C','REJECT')),
    min_capacity NUMERIC(8,3) NOT NULL,
    max_capacity NUMERIC(8,3) NOT NULL,
    max_acir NUMERIC(8,4) NOT NULL CHECK (max_acir > 0),
    max_k_value NUMERIC(8,4) NOT NULL CHECK (max_k_value >= 0),
    priority INT NOT NULL DEFAULT 100 CHECK (priority > 0),
    is_active BOOLEAN NOT NULL DEFAULT TRUE,
    effective_from TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    effective_to TIMESTAMPTZ,
    CONSTRAINT chk_capacity_range CHECK (max_capacity >= min_capacity),
    CONSTRAINT chk_rule_effective CHECK (effective_to IS NULL OR effective_to > effective_from),
    CONSTRAINT uq_model_grade UNIQUE (model_id, grade_name)
);
COMMENT ON TABLE qms_sorting_rule IS '电芯分选评级规则；按 priority 升序选择第一条匹配规则';

CREATE TABLE IF NOT EXISTS qms_inspection_result (
    result_id BIGSERIAL PRIMARY KEY,
    cell_code VARCHAR(64) NOT NULL REFERENCES mes_cell_instance(cell_code) ON DELETE RESTRICT,
    inspection_no INT NOT NULL DEFAULT 1 CHECK (inspection_no > 0),
    rule_id VARCHAR(32) REFERENCES qms_sorting_rule(rule_id) ON DELETE RESTRICT,
    actual_capacity NUMERIC(8,3) NOT NULL CHECK (actual_capacity > 0),
    ocv1_voltage NUMERIC(6,4) NOT NULL CHECK (ocv1_voltage > 0),
    ocv2_voltage NUMERIC(6,4) NOT NULL CHECK (ocv2_voltage > 0),
    acir_value NUMERIC(8,4) NOT NULL CHECK (acir_value >= 0),
    calculated_k_val NUMERIC(8,5) NOT NULL CHECK (calculated_k_val >= 0),
    allocated_grade VARCHAR(16) NOT NULL DEFAULT 'PENDING'
      CHECK (allocated_grade IN ('A','B','C','REJECT','PENDING')),
    is_qualified BOOLEAN NOT NULL DEFAULT FALSE,
    disposal_action VARCHAR(32) NOT NULL DEFAULT 'RETEST'
      CHECK (disposal_action IN ('PASS','DOWNGRADE','SCRAP','RETEST')),
    is_final BOOLEAN NOT NULL DEFAULT TRUE,
    inspected_by VARCHAR(32),
    inspected_time TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    CONSTRAINT uq_cell_inspection_no UNIQUE (cell_code, inspection_no)
);
COMMENT ON TABLE qms_inspection_result IS '电芯检测记录；允许复测，每次检测使用独立 inspection_no';

CREATE TABLE IF NOT EXISTS sys_role (
    role_id VARCHAR(32) PRIMARY KEY,
    role_name VARCHAR(64) NOT NULL UNIQUE,
    role_code VARCHAR(32) NOT NULL UNIQUE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
);
COMMENT ON TABLE sys_role IS '系统角色表';

CREATE TABLE IF NOT EXISTS sys_user (
    user_id VARCHAR(32) PRIMARY KEY,
    username VARCHAR(64) NOT NULL UNIQUE,
    password_hash VARCHAR(255) NOT NULL,
    real_name VARCHAR(64) NOT NULL,
    role_id VARCHAR(32) NOT NULL REFERENCES sys_role(role_id) ON DELETE RESTRICT,
    is_active BOOLEAN NOT NULL DEFAULT TRUE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
);
COMMENT ON TABLE sys_user IS '系统用户表；当前采用每个用户一个角色的简化 RBAC 模型';

ALTER TABLE qms_inspection_result
  ADD CONSTRAINT fk_inspection_user
  FOREIGN KEY (inspected_by) REFERENCES sys_user(user_id) ON DELETE SET NULL;

CREATE TABLE IF NOT EXISTS sys_audit_log (
    log_id BIGSERIAL PRIMARY KEY,
    user_id VARCHAR(32) REFERENCES sys_user(user_id) ON DELETE SET NULL,
    action_type VARCHAR(32) NOT NULL,
    target_table VARCHAR(64) NOT NULL,
    target_id VARCHAR(128) NOT NULL,
    old_value TEXT,
    new_value TEXT,
    action_time TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
);
COMMENT ON TABLE sys_audit_log IS '关键质量与系统管理操作审计日志';

-- 查询与追溯索引
CREATE INDEX IF NOT EXISTS idx_order_batch_no ON mes_production_order(batch_no);
CREATE INDEX IF NOT EXISTS idx_cell_batch_no ON mes_cell_instance(batch_no);
CREATE INDEX IF NOT EXISTS idx_cell_order_id ON mes_cell_instance(order_id);
CREATE INDEX IF NOT EXISTS idx_bind_cell_process ON mes_channel_bind_log(cell_code, process_type, start_time DESC);
CREATE INDEX IF NOT EXISTS idx_bind_channel_time ON mes_channel_bind_log(channel_id, start_time DESC);
CREATE UNIQUE INDEX IF NOT EXISTS uq_active_cell_process
  ON mes_channel_bind_log(cell_code, process_type) WHERE end_time IS NULL;
CREATE UNIQUE INDEX IF NOT EXISTS uq_active_channel
  ON mes_channel_bind_log(channel_id) WHERE end_time IS NULL;
CREATE INDEX IF NOT EXISTS idx_curve_bind ON mes_process_curve_ref(bind_id, process_type);
CREATE INDEX IF NOT EXISTS idx_inspection_stats
  ON qms_inspection_result(allocated_grade, is_qualified, inspected_time);
CREATE INDEX IF NOT EXISTS idx_inspection_cell_time
  ON qms_inspection_result(cell_code, inspected_time DESC);
CREATE UNIQUE INDEX IF NOT EXISTS uq_cell_final_inspection
  ON qms_inspection_result(cell_code) WHERE is_final = TRUE;
CREATE INDEX IF NOT EXISTS idx_inspection_disposal
  ON qms_inspection_result(disposal_action) WHERE disposal_action <> 'PASS';
CREATE INDEX IF NOT EXISTS idx_audit_target_time
  ON sys_audit_log(target_table, target_id, action_time DESC);
