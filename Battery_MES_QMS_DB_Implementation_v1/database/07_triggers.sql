-- Battery MES+QMS | 07_triggers.sql
-- 1) 工单状态机：CREATED -> RELEASED -> PROD -> DONE；不允许跨级或逆向。
-- 2) 电芯状态机：INIT -> FORMATION -> AGING -> GRADING -> INSPECTED -> SORTED。
-- 3) 审计：记录质检判定与分选规则的关键 UPDATE。

-- 1) 工单状态机触发器
CREATE OR REPLACE FUNCTION fn_guard_order_status()
RETURNS TRIGGER LANGUAGE plpgsql AS $$
BEGIN
  IF NEW.order_status = OLD.order_status THEN
    RETURN NEW;
  END IF;
  IF NOT (
    (OLD.order_status='CREATED' AND NEW.order_status='RELEASED') OR
    (OLD.order_status='RELEASED' AND NEW.order_status='PROD') OR
    (OLD.order_status='PROD' AND NEW.order_status='DONE')
  ) THEN
    RAISE EXCEPTION 'Invalid order status transition: % -> %', OLD.order_status,NEW.order_status;
  END IF;
  IF NEW.order_status='PROD' AND NEW.start_time IS NULL THEN
    NEW.start_time := CURRENT_TIMESTAMP;
  END IF;
  IF NEW.order_status='DONE' THEN
    IF NEW.start_time IS NULL THEN
      RAISE EXCEPTION 'Cannot complete an order before it starts';
    END IF;
    NEW.finish_time := COALESCE(NEW.finish_time,CURRENT_TIMESTAMP);
  END IF;
  RETURN NEW;
END;
$$;

DROP TRIGGER IF EXISTS trg_guard_order_status ON mes_production_order;
CREATE TRIGGER trg_guard_order_status
BEFORE UPDATE OF order_status ON mes_production_order
FOR EACH ROW EXECUTE FUNCTION fn_guard_order_status();

-- 2) 电芯状态机触发器 (已替换 array_position，兼容老版本)
CREATE OR REPLACE FUNCTION fn_guard_cell_step()
RETURNS TRIGGER LANGUAGE plpgsql AS $$
DECLARE
  v_old_step INT := 0;
  v_new_step INT := 0;
BEGIN
  IF NEW.current_step=OLD.current_step THEN RETURN NEW; END IF;
  
  v_old_step := CASE OLD.current_step
    WHEN 'INIT' THEN 1 WHEN 'FORMATION' THEN 2 WHEN 'AGING' THEN 3
    WHEN 'GRADING' THEN 4 WHEN 'INSPECTED' THEN 5 WHEN 'SORTED' THEN 6
    ELSE 0 END;
  v_new_step := CASE NEW.current_step
    WHEN 'INIT' THEN 1 WHEN 'FORMATION' THEN 2 WHEN 'AGING' THEN 3
    WHEN 'GRADING' THEN 4 WHEN 'INSPECTED' THEN 5 WHEN 'SORTED' THEN 6
    ELSE 0 END;

  IF v_old_step = 0 OR v_new_step = 0 OR v_new_step <> v_old_step + 1 THEN
    RAISE EXCEPTION 'Invalid cell step transition: % -> %', OLD.current_step, NEW.current_step;
  END IF;
  RETURN NEW;
END;
$$;

DROP TRIGGER IF EXISTS trg_guard_cell_step ON mes_cell_instance;
CREATE TRIGGER trg_guard_cell_step
BEFORE UPDATE OF current_step ON mes_cell_instance
FOR EACH ROW EXECUTE FUNCTION fn_guard_cell_step();

-- 3) 审计触发器
CREATE OR REPLACE FUNCTION fn_audit_row_update()
RETURNS TRIGGER LANGUAGE plpgsql AS $$
DECLARE
  v_user_id VARCHAR(32);
  v_target_id VARCHAR(128);
  v_old TEXT;
  v_new TEXT;
BEGIN
  v_user_id := NULLIF(current_setting('app.user_id',TRUE),'');
  IF v_user_id IS NOT NULL AND NOT EXISTS (
    SELECT 1 FROM sys_user WHERE user_id=v_user_id
  ) THEN
    v_user_id := NULL;
  END IF;

  IF TG_TABLE_NAME='qms_inspection_result' THEN
    v_target_id := NEW.result_id::TEXT;
    v_old := row_to_json(OLD)::TEXT;
    v_new := row_to_json(NEW)::TEXT;
    IF OLD.allocated_grade IS DISTINCT FROM NEW.allocated_grade
       OR OLD.rule_id IS DISTINCT FROM NEW.rule_id
       OR OLD.disposal_action IS DISTINCT FROM NEW.disposal_action THEN
      INSERT INTO sys_audit_log(user_id,action_type,target_table,target_id,old_value,new_value)
      VALUES(v_user_id,'QUALITY_RESULT_UPDATE',TG_TABLE_NAME,v_target_id,v_old,v_new);
    END IF;
  ELSIF TG_TABLE_NAME='qms_sorting_rule' THEN
    v_target_id := NEW.rule_id;
    v_old := row_to_json(OLD)::TEXT;
    v_new := row_to_json(NEW)::TEXT;
    INSERT INTO sys_audit_log(user_id,action_type,target_table,target_id,old_value,new_value)
    VALUES(v_user_id,'SORTING_RULE_UPDATE',TG_TABLE_NAME,v_target_id,v_old,v_new);
  END IF;
  RETURN NEW;
END;
$$;

DROP TRIGGER IF EXISTS trg_audit_inspection_update ON qms_inspection_result;
CREATE TRIGGER trg_audit_inspection_update
AFTER UPDATE ON qms_inspection_result
FOR EACH ROW EXECUTE FUNCTION fn_audit_row_update();

DROP TRIGGER IF EXISTS trg_audit_sorting_rule_update ON qms_sorting_rule;
CREATE TRIGGER trg_audit_sorting_rule_update
AFTER UPDATE ON qms_sorting_rule
FOR EACH ROW EXECUTE FUNCTION fn_audit_row_update();

-- 后端每次事务开始后可执行：
-- SELECT set_config('app.user_id', '<当前sys_user.user_id>', TRUE);
