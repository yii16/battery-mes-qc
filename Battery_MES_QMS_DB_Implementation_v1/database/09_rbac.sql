-- Battery MES+QMS | 09_rbac.sql
-- 需要具备 CREATE ROLE / GRANT 权限的数据库管理员执行。
-- 不在脚本中设置任何真实密码；应用登录用户由管理员另行创建并安全分发凭据。

-- 由于云端实例安全策略，普通账号无CREATE ROLE权限，权限模型将通过 sys_role 应用层 RBAC 演示，或本地 Lite 验证。

DO $$
BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname='mes_app_rw') THEN
    EXECUTE 'CREATE ROLE mes_app_rw';
  END IF;
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname='mes_app_ro') THEN
    EXECUTE 'CREATE ROLE mes_app_ro';
  END IF;
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname='mes_db_admin') THEN
    EXECUTE 'CREATE ROLE mes_db_admin';
  END IF;
END $$;

DO $$
DECLARE
  v_dbname TEXT := current_database();
BEGIN
  EXECUTE format('GRANT CONNECT ON DATABASE %I TO mes_app_rw',v_dbname);
  EXECUTE format('GRANT CONNECT ON DATABASE %I TO mes_app_ro',v_dbname);
END $$;
GRANT USAGE ON SCHEMA public TO mes_app_rw,mes_app_ro,mes_db_admin;

GRANT SELECT,INSERT,UPDATE,DELETE ON
  base_cell_model,equ_formation_cabinet,equ_cabinet_channel,
  mes_production_batch,mes_production_order,mes_cell_instance,
  mes_channel_bind_log,mes_process_curve_ref,qms_sorting_rule,
  qms_inspection_result,sys_role,sys_user
TO mes_app_rw;

GRANT SELECT ON ALL TABLES IN SCHEMA public TO mes_app_ro;
GRANT USAGE,SELECT ON ALL SEQUENCES IN SCHEMA public TO mes_app_rw;

GRANT ALL PRIVILEGES ON ALL TABLES IN SCHEMA public TO mes_db_admin;
GRANT ALL PRIVILEGES ON ALL SEQUENCES IN SCHEMA public TO mes_db_admin;

-- 只读角色不得修改业务数据。
REVOKE INSERT,UPDATE,DELETE ON ALL TABLES IN SCHEMA public FROM mes_app_ro;

-- 如后续新建表，由对象所有者执行默认权限配置：
-- ALTER DEFAULT PRIVILEGES IN SCHEMA public
-- GRANT SELECT ON TABLES TO mes_app_ro;
-- ALTER DEFAULT PRIVILEGES IN SCHEMA public
-- GRANT SELECT,INSERT,UPDATE,DELETE ON TABLES TO mes_app_rw;

-- 业务角色与数据库角色的映射由 FastAPI 登录层负责；
-- 课程演示可使用 sys_role：ADMIN / LEADER / QC。
