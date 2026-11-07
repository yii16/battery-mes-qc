# Battery MES+QMS 数据库实施包

## 重要说明
本包区分两种场景：
1. **全新空白 schema**：执行 `01_schema_fresh.sql`。
2. **已经部署原始 11 表 DDL 的旧库**：先执行 `00_preflight.sql` 并核对，再评估 `02_migrate_known_v1.sql`。

你们之前提到的“实际已存在五张表”名称和字段尚未随当前项目 ZIP 一起提供。因此，不能对那五张实际表自动猜测 ALTER。若实际五张表与原始 11 表 DDL 不一致，必须先由 A 根据 preflight 输出制作专属迁移脚本。不要直接执行已知 11 表基线迁移脚本。

## SQL 执行顺序（全新测试库）
1. `00_preflight.sql`（只读检查）
2. `01_schema_fresh.sql`
3. `03_master_data.sql`
4. `04_seed_data.sql`
5. `05_sorting_engine.sql`
6. `SELECT fn_apply_sorting('BATCH-DEMO-001');`
7. `06_views.sql`
8. `07_triggers.sql`（建议在演示状态机前安装）
9. `08_transactions_demo.sql`
10. `09_rbac.sql`（管理员执行）
11. `10_performance_validation.sql`
12. `11_data_quality_checks.sql`

注意：为避免触发器影响造数脚本，建议在测试环境先执行 schema/master/seed/sorting，再执行 triggers；正式环境应在业务数据写入前安装触发器。若希望演示触发器保护已有状态数据，请在独立测试订单上执行。

## 旧库迁移
- 先备份并执行 `00_preflight.sql`。
- 旧库若是原始 11 表 DDL：评估后执行 `02_migrate_known_v1.sql`。
- 旧库若只有其他五张表：不要运行该迁移脚本；先生成表名/字段映射并编写专属 ALTER/CREATE。
- 迁移脚本不做 DROP TABLE，不覆盖历史业务数据。

## 版本与兼容性
脚本按 Vastbase G100 的 PostgreSQL 兼容语法编写，但具体实例的版本、兼容模式、权限和扩展可能影响 `DO`、PL/pgSQL、部分索引、`CREATE OR REPLACE PROCEDURE`、`LATERAL`、`generate_series` 等语法。必须先在课程提供的测试实例执行。若报语法错误，按该实例实际兼容模式调整，不要直接在生产库试错。

## 重要单位约定
- 容量：Ah
- 电压/OCV：V
- ACIR：mΩ
- K：mV/h
- MongoDB 曲线采样时间单位必须在文档中声明。
原型中的 mAh 数据需除以1000后存入 Ah 字段；原型 ACIR 单位也需核实后再导入。

## 数据量
`04_seed_data.sql` 默认生成 100,000 条电芯、约 200,000 条历史工序绑定、100,000 条质检记录。课程“初始数据至少 100,000 条”建议以实际 COUNT(*) 统计截图证明，并报告总行数与分表行数。

## 备份恢复
请先在 VDS/服务器上确认课程实例实际提供的工具名称和版本，再按指导书使用 vb_dump/vb_restore 或该环境实际支持的工具。不要未经验证照搬 gs_dump/gs_restore。
