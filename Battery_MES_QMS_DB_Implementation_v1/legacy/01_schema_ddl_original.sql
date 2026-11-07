-- ==========================================
-- 模块1：基础数据管理 (BaseData)
-- ==========================================

-- 1. 电芯规格参数字典表
-- 功能：定义系统支持的电芯型号及其物理参数，作为分选和工艺的基准。
DROP TABLE IF EXISTS base_cell_model CASCADE;
CREATE TABLE base_cell_model (
    model_id               VARCHAR(32) PRIMARY KEY, -- 型号唯一标识（如 MODEL-LFP-280A）
    model_name             VARCHAR(64) NOT NULL,    -- 型号名称（如 磷酸铁锂方形铝壳280Ah）
    nominal_capacity       NUMERIC(8,3) NOT NULL CHECK (nominal_capacity > 0), -- 标称额定容量(Ah)
    nominal_voltage        NUMERIC(6,3) NOT NULL CHECK (nominal_voltage > 0),  -- 标称电压(V)
    charge_cutoff_voltage  NUMERIC(6,3) NOT NULL,   -- 充电截止电压(V)
    discharge_cutoff_volt  NUMERIC(6,3) NOT NULL,   -- 放电截止电压(V)
    max_acir_threshold     NUMERIC(8,4) NOT NULL CHECK (max_acir_threshold > 0), -- 允许的最大交流内阻门限(mΩ)
    created_at             TIMESTAMP WITH TIME ZONE DEFAULT CURRENT_TIMESTAMP -- 记录创建时间
);
COMMENT ON TABLE  base_cell_model IS '电芯规格参数字典表';
COMMENT ON COLUMN base_cell_model.nominal_capacity    IS '标称额定容量(Ah)';
COMMENT ON COLUMN base_cell_model.max_acir_threshold  IS '允许的最大交流内阻门限(mΩ)';

-- 2. 化成分容设备机柜台账
-- 功能：管理车间内的化成柜/分容柜，是物理实体的数字映射。
DROP TABLE IF EXISTS equ_formation_cabinet CASCADE;
CREATE TABLE equ_formation_cabinet (
    cabinet_id       VARCHAR(32) PRIMARY KEY, -- 机柜唯一ID（如 CAB-01）
    cabinet_code     VARCHAR(32) NOT NULL UNIQUE, -- 机柜编号（如 #01-CAB）
    total_channels   INT NOT NULL CHECK (total_channels > 0), -- 机柜总通道数
    cabinet_type     VARCHAR(16) NOT NULL CHECK (cabinet_type IN ('FORMATION','GRADING','INTEGRATED')), -- 柜体类型：化成柜/分容柜/一体化柜
    run_status       VARCHAR(16) NOT NULL DEFAULT 'IDLE' CHECK (run_status IN ('IDLE','RUNNING','MAINTENANCE','FAULT')), -- 运行状态：空闲/运行中/维护/故障
    ip_address       VARCHAR(45), -- 设备IP地址
    created_at       TIMESTAMP WITH TIME ZONE DEFAULT CURRENT_TIMESTAMP
);
COMMENT ON TABLE equ_formation_cabinet IS '化成分容设备机柜台账';

-- 3. 机柜物理通道槽位表
-- 功能：细化到机柜内的每一个具体通道，用于电芯上架绑定。
DROP TABLE IF EXISTS equ_cabinet_channel CASCADE;
CREATE TABLE equ_cabinet_channel (
    channel_id       BIGSERIAL PRIMARY KEY, -- 通道自增主键
    cabinet_id       VARCHAR(32) NOT NULL REFERENCES equ_formation_cabinet(cabinet_id) ON DELETE CASCADE, -- 所属机柜ID
    channel_index    INT NOT NULL CHECK (channel_index > 0), -- 柜内通道编号（1~128）
    channel_status   VARCHAR(16) NOT NULL DEFAULT 'NORMAL' CHECK (channel_status IN ('NORMAL','DISABLED','CALIBRATING')), -- 通道状态：正常/禁用/校准中
    CONSTRAINT uq_cabinet_channel_idx UNIQUE (cabinet_id, channel_index) -- 保证同一机柜内通道编号不重复
);
COMMENT ON TABLE equ_cabinet_channel IS '机柜物理通道槽位表';

-- ==========================================
-- 模块2：生产工单与流转调度 (MES)
-- ==========================================

-- 4. 生产作业工单表
-- 功能：管理生产计划，其状态机流转受触发器严格管控。
DROP TABLE IF EXISTS mes_production_order CASCADE;
CREATE TABLE mes_production_order (
    order_id         VARCHAR(32) PRIMARY KEY, -- 工单唯一ID（如 ORD1103_PB2611-001）
    order_no         VARCHAR(64) NOT NULL UNIQUE, -- 工单号（如 PB2611-001）
    batch_no         VARCHAR(64) NOT NULL,        -- 批次号（如 B2611-001）
    model_id         VARCHAR(32) NOT NULL REFERENCES base_cell_model(model_id), -- 生产的电芯型号
    target_quantity  INT NOT NULL CHECK (target_quantity > 0), -- 计划生产数量
    order_status     VARCHAR(16) NOT NULL DEFAULT 'CREATED' CHECK (order_status IN ('CREATED','RELEASED','PROD','DONE')), -- 状态：已创建/已下达/生产中/已完成
    start_time       TIMESTAMP WITH TIME ZONE, -- 实际开工时间
    finish_time      TIMESTAMP WITH TIME ZONE, -- 实际完工时间
    created_at       TIMESTAMP WITH TIME ZONE DEFAULT CURRENT_TIMESTAMP
);
COMMENT ON TABLE mes_production_order IS '生产作业工单表';

-- 5. 电芯单体生命周期主表
-- 功能：为每一颗电芯生成唯一身份（条码），追踪其生命周期阶段。
DROP TABLE IF EXISTS mes_cell_instance CASCADE;
CREATE TABLE mes_cell_instance (
    cell_code        VARCHAR(64) PRIMARY KEY, -- 电芯唯一条码（如 PB2611-001-000001）
    order_id         VARCHAR(32) NOT NULL REFERENCES mes_production_order(order_id), -- 关联的工单ID
    batch_no         VARCHAR(64) NOT NULL, -- 冗余批次号，方便按批次查询
    current_step     VARCHAR(16) NOT NULL DEFAULT 'INIT' CHECK (current_step IN ('INIT','FORMATION','AGING','GRADING','INSPECTED','SORTED')), -- 当前阶段：初始化/化成/老化/分容/已检测/已分选
    created_at       TIMESTAMP WITH TIME ZONE DEFAULT CURRENT_TIMESTAMP
);
COMMENT ON TABLE mes_cell_instance IS '电芯单体生命周期主表';

-- 6. 通道装盘绑定与测试过程日志表
-- 功能：记录电芯在哪个机柜的哪个通道进行了测试，并关联MongoDB的曲线文档。
DROP TABLE IF EXISTS mes_channel_bind_log CASCADE;
CREATE TABLE mes_channel_bind_log (
    bind_id          BIGSERIAL PRIMARY KEY, -- 自增主键
    cell_code        VARCHAR(64) NOT NULL REFERENCES mes_cell_instance(cell_code), -- 关联的电芯条码
    channel_id       BIGINT NOT NULL REFERENCES equ_cabinet_channel(channel_id), -- 关联的物理通道ID
    process_type     VARCHAR(16) NOT NULL CHECK (process_type IN ('FORMATION','GRADING')), -- 工序类型：化成/分容
    start_time       TIMESTAMP WITH TIME ZONE DEFAULT CURRENT_TIMESTAMP, -- 上架开始时间
    end_time         TIMESTAMP WITH TIME ZONE, -- 下架结束时间
    mongo_curve_id   VARCHAR(64), -- MongoDB中对应充放电曲线文档的ObjectId
    CONSTRAINT uq_cell_process UNIQUE (cell_code, process_type) -- 限制同一颗电芯的同一道工序只能有一条主记录
);
COMMENT ON TABLE mes_channel_bind_log IS '通道装盘绑定与测试过程日志表';
COMMENT ON COLUMN mes_channel_bind_log.mongo_curve_id IS 'MongoDB中对应工步采样曲线的文档ID';

-- ==========================================
-- 模块3：分选规则与质检判定 (QMS)
-- ==========================================

-- 7. 电芯分选评级规则阈值表
-- 功能：定义不同型号、不同等级（A1/A2/B）的容量、内阻、K值等界限。
DROP TABLE IF EXISTS qms_sorting_rule CASCADE;
CREATE TABLE qms_sorting_rule (
    rule_id          VARCHAR(32) PRIMARY KEY, -- 规则唯一ID
    model_id         VARCHAR(32) NOT NULL REFERENCES base_cell_model(model_id), -- 适用的电芯型号
    grade_name       VARCHAR(16) NOT NULL, -- 档位名称（如 A1, A2, B, REJECT）
    min_capacity     NUMERIC(8,3) NOT NULL, -- 该档位允许的最小容量(Ah)
    max_capacity     NUMERIC(8,3) NOT NULL, -- 该档位允许的最大容量(Ah)
    max_acir         NUMERIC(8,4) NOT NULL, -- 该档位允许的最大内阻(mΩ)
    max_k_value      NUMERIC(8,4) NOT NULL, -- 该档位允许的最大K值(mV/h)
    priority         INT NOT NULL DEFAULT 1, -- 规则匹配优先级（数字越小越优先，REJECT通常为99兜底）
    CONSTRAINT chk_capacity_range CHECK (max_capacity >= min_capacity)
);
COMMENT ON TABLE qms_sorting_rule IS '电芯分选评级规则阈值表';

-- 8. 电芯多维检测数据与分选判定结果表
-- 功能：存储电芯测试后的各项关键指标，以及最终判定的档位。
DROP TABLE IF EXISTS qms_inspection_result CASCADE;
CREATE TABLE qms_inspection_result (
    result_id        BIGSERIAL PRIMARY KEY, -- 自增主键
    cell_code        VARCHAR(64) NOT NULL UNIQUE REFERENCES mes_cell_instance(cell_code), -- 关联的电芯条码
    actual_capacity  NUMERIC(8,3) NOT NULL, -- 实测放电容量(Ah)
    ocv1_voltage     NUMERIC(6,4) NOT NULL, -- 第一次开路电压(V)
    ocv2_voltage     NUMERIC(6,4) NOT NULL, -- 第二次开路电压(V)
    acir_value       NUMERIC(8,4) NOT NULL, -- 实测交流内阻(mΩ)
    calculated_k_val NUMERIC(8,5) NOT NULL, -- 计算得出的K值（自放电率，mV/h）
    allocated_grade  VARCHAR(16) NOT NULL,  -- 最终分配的档位（如 A1, B, REJECT, PENDING待定）
    is_qualified     BOOLEAN NOT NULL,      -- 是否合格（A1/A2为TRUE）
    disposal_action  VARCHAR(32) DEFAULT 'PASS' CHECK (disposal_action IN ('PASS','DOWNGRADE','SCRAP','RETEST')), -- 处置动作：放行/降级/报废/复测
    inspected_time   TIMESTAMP WITH TIME ZONE DEFAULT CURRENT_TIMESTAMP -- 检测时间
);
COMMENT ON TABLE qms_inspection_result IS '电芯多维检测数据与分选判定结果表';

-- ==========================================
-- 模块4：RBAC 权限与系统审计 (Sys)
-- ==========================================

-- 9. 系统角色表
-- 功能：基于 RBAC 模型定义系统角色。
DROP TABLE IF EXISTS sys_role CASCADE;
CREATE TABLE sys_role (
    role_id    VARCHAR(32) PRIMARY KEY, -- 角色ID
    role_name  VARCHAR(64) NOT NULL UNIQUE, -- 角色名称（如 质检员）
    role_code  VARCHAR(32) NOT NULL UNIQUE, -- 角色代码（如 QC）
    created_at TIMESTAMP WITH TIME ZONE DEFAULT CURRENT_TIMESTAMP
);
COMMENT ON TABLE sys_role IS '系统角色表';

-- 10. 系统用户表
-- 功能：存储操作人员信息，关联角色。
DROP TABLE IF EXISTS sys_user CASCADE;
CREATE TABLE sys_user (
    user_id       VARCHAR(32) PRIMARY KEY, -- 用户ID
    username      VARCHAR(64) NOT NULL UNIQUE, -- 登录账号名
    password_hash VARCHAR(128) NOT NULL, -- 密码哈希值（不存明文）
    real_name     VARCHAR(64) NOT NULL, -- 真实姓名
    role_id       VARCHAR(32) NOT NULL REFERENCES sys_role(role_id), -- 关联的角色ID
    is_active     BOOLEAN DEFAULT TRUE, -- 是否启用该账号
    created_at    TIMESTAMP WITH TIME ZONE DEFAULT CURRENT_TIMESTAMP
);
COMMENT ON TABLE sys_user IS '系统用户表';

-- 11. 关键质量与系统管理操作审计日志
-- 功能：记录人为修改档位、修改规则等关键操作，保证责任可追溯。
DROP TABLE IF EXISTS sys_audit_log CASCADE;
CREATE TABLE sys_audit_log (
    log_id      BIGSERIAL PRIMARY KEY, -- 日志自增主键
    user_id     VARCHAR(32) REFERENCES sys_user(user_id), -- 操作人ID
    action_type VARCHAR(32) NOT NULL, -- 动作类型（如 OVERRIDE_GRADE 人工改档）
    target_table VARCHAR(64) NOT NULL, -- 目标表名
    target_id   VARCHAR(64) NOT NULL, -- 目标记录的主键（如电芯条码）
    old_value   TEXT, -- 修改前的旧值
    new_value   TEXT, -- 修改后的新值
    action_time TIMESTAMP WITH TIME ZONE DEFAULT CURRENT_TIMESTAMP -- 操作发生时间
);
COMMENT ON TABLE sys_audit_log IS '关键质量与系统管理操作审计日志';

-- ==========================================
-- 模块5：核心性能索引
-- ==========================================
CREATE INDEX idx_cell_batch_no       ON mes_cell_instance(batch_no); -- 加速按批次查电芯
CREATE INDEX idx_order_batch_no      ON mes_production_order(batch_no); -- 加速按批次查工单
CREATE INDEX idx_bind_lookup         ON mes_channel_bind_log(cell_code, process_type); -- 加速关联查询绑定记录
CREATE INDEX idx_inspection_stats    ON qms_inspection_result(allocated_grade, is_qualified, inspected_time); -- 加速看板统计聚合
CREATE INDEX idx_inspection_disposal ON qms_inspection_result(disposal_action) WHERE disposal_action != 'PASS'; -- 部分索引，仅针对不良品，加速不良清单查询