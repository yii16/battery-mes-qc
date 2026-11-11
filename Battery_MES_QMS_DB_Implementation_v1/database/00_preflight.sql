-- Battery MES+QMS | 00_preflight.sql
-- 只读检查：先在当前 Vastbase 数据库执行；不会修改数据。
-- 目的：核对实际五张表/现有对象，避免误覆盖。

SELECT current_database() AS database_name, current_user AS login_user,
       version() AS database_version;

-- 当前 schema 下的业务表
SELECT table_schema, table_name
FROM information_schema.tables
WHERE table_schema = current_schema()
  AND table_type = 'BASE TABLE'
ORDER BY table_name;

-- 表字段、类型、是否可空、默认值
SELECT table_name, ordinal_position, column_name, data_type,
       character_maximum_length, numeric_precision, numeric_scale,
       is_nullable, column_default
FROM information_schema.columns
WHERE table_schema = current_schema()
ORDER BY table_name, ordinal_position;

-- 主键、唯一约束、外键、检查约束
SELECT tc.table_name, tc.constraint_name, tc.constraint_type,
       kcu.column_name, ccu.table_name AS referenced_table,
       ccu.column_name AS referenced_column
FROM information_schema.table_constraints tc
LEFT JOIN information_schema.key_column_usage kcu
  ON tc.constraint_schema = kcu.constraint_schema
 AND tc.constraint_name = kcu.constraint_name
LEFT JOIN information_schema.constraint_column_usage ccu
  ON tc.constraint_schema = ccu.constraint_schema
 AND tc.constraint_name = ccu.constraint_name
WHERE tc.constraint_schema = current_schema()
ORDER BY tc.table_name, tc.constraint_type, tc.constraint_name, kcu.ordinal_position;

-- 索引清单
SELECT schemaname, tablename, indexname, indexdef
FROM pg_indexes
WHERE schemaname = current_schema()
ORDER BY tablename, indexname;

-- 各表行数估算（快速检查；不是精确 COUNT）
SELECT relname AS table_name, n_live_tup AS estimated_rows
FROM pg_stat_user_tables
WHERE schemaname = current_schema()
ORDER BY relname;

-- 如果当前五张表不是下列 11 张表的同名子集：
-- 先将查询结果导出为 CSV，并由 A 负责人完成字段映射；
-- 不得直接运行 02_migrate_known_v1.sql。
