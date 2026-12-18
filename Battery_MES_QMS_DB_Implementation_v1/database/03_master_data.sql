-- Battery MES+QMS | 03_master_data.sql
-- 演示数据，仅用于课程测试环境；请勿将示例型号/设备当成真实产线数据。

INSERT INTO base_cell_model
(model_id, model_name, nominal_capacity, nominal_voltage,
 charge_cutoff_voltage, discharge_cutoff_volt, max_acir_threshold)
VALUES
('MODEL-LFP-280A','磷酸铁锂方形电芯280Ah',280.000,3.200,3.650,2.500,0.3000)
ON CONFLICT (model_id) DO NOTHING;

-- 10台演示机柜，每台128个通道。
INSERT INTO equ_formation_cabinet
(cabinet_id,cabinet_code,total_channels,cabinet_type,run_status)
SELECT 'CAB-' || LPAD(g::TEXT,2,'0'),
       'CABINET-' || LPAD(g::TEXT,2,'0'),
       128,'INTEGRATED','IDLE'
FROM generate_series(1,10) g
ON CONFLICT (cabinet_id) DO NOTHING;

INSERT INTO equ_cabinet_channel(cabinet_id,channel_index)
SELECT c.cabinet_id, n
FROM equ_formation_cabinet c
CROSS JOIN generate_series(1,128) n
WHERE c.cabinet_id LIKE 'CAB-%'
ON CONFLICT (cabinet_id,channel_index) DO NOTHING;

INSERT INTO sys_role(role_id,role_name,role_code) VALUES
('ROLE-ADMIN','系统管理员','ADMIN'),
('ROLE-LEADER','车间班长','LEADER'),
('ROLE-QC','质检员','QC')
ON CONFLICT (role_id) DO NOTHING;

INSERT INTO mes_production_batch(batch_no,model_id,planned_quantity,batch_status)
VALUES ('BATCH-DEMO-001','MODEL-LFP-280A',100000,'CREATED')
ON CONFLICT (batch_no) DO NOTHING;

INSERT INTO mes_production_order
(order_id,order_no,batch_no,model_id,target_quantity,order_status)
VALUES
('ORDER-DEMO-001','MO-DEMO-001','BATCH-DEMO-001','MODEL-LFP-280A',100000,'CREATED')
ON CONFLICT (order_id) DO NOTHING;

-- 分选规则：A/B/C/REJECT。priority 越小越先匹配。
-- 单位：容量 Ah、ACIR mΩ、K 值 mV/h。
INSERT INTO qms_sorting_rule
(rule_id,model_id,grade_name,min_capacity,max_capacity,max_acir,max_k_value,priority)
VALUES
('RULE-LFP-A','MODEL-LFP-280A','A',278.000,286.000,0.1800,0.2000,10),
('RULE-LFP-B','MODEL-LFP-280A','B',270.000,290.000,0.2300,0.3500,20),
('RULE-LFP-C','MODEL-LFP-280A','C',260.000,295.000,0.3000,0.6000,30)
ON CONFLICT (rule_id) DO NOTHING;

-- REJECT 作为未命中任何合格档位时的默认结果，不需要宽泛阈值规则。


-- 补充业务用户
INSERT INTO sys_user (user_id, username, password_hash, real_name, role_id)
VALUES
('USER-001','zhengxinyi','240bd6a7a97cd6c8e6a8b8d43fb6d6f5e9b1c3b7c8a2f4d6e8a0b2c4d6f8a0b2','zxy','ROLE-ADMIN'),
('USER-002','xuebingrui','240bd6a7a97cd6c8e6a8b8d43fb6d6f5e9b1c3b7c8a2f4d6e8a0b2c4d6f8a0b2','xbr','ROLE-QC'),
('USER-003','taolisi',   '240bd6a7a97cd6c8e6a8b8d43fb6d6f5e9b1c3b7c8a2f4d6e8a0b2c4d6f8a0b2','tls','ROLE-LEADER')
ON CONFLICT (user_id) DO NOTHING;