# A/B/C 三人开发任务与验收

## A：Vastbase G100 / 核心业务后端
### A1 数据库结构
- 执行 00_preflight.sql，导出现有五张表的真实结构。
- 将实际五张表与 legacy/01_schema_ddl_original.sql 对照。
- 确认现有五张表名称、字段、主外键、索引和数据量。
- 仅在结构匹配时运行 02_migrate_known_v1.sql；否则编写专属增量迁移脚本。
- 新建环境使用 01_schema_fresh.sql。

### A2 数据库对象
- 维护 03_master_data.sql、05_sorting_engine.sql、06_views.sql、07_triggers.sql。
- 维护 08_transactions_demo.sql、09_rbac.sql、10_performance_validation.sql。
- 完成存储过程/函数、触发器、视图、索引、GRANT/REVOKE。
- 确保规则阈值由团队确认，不将模拟阈值称为真实工艺标准。

### A3 验收
- 13 张表可创建。
- 10万电芯数据可生成。
- CRUD、JOIN、视图、批量分选可运行。
- 非法工单/电芯状态流转被拒绝。
- 复测可保存历史，当前有效通道不能重复占用。
- 事务回滚与并发测试有截图和耗时记录。
- 完成备份恢复演练并记录命令、版本、恢复结果。

## B：MongoDB / 数据生成 / FastAPI / AI
### B1 数据生成与NoSQL
- 生成工艺曲线模拟数据；容量、ACIR、K值使用正态分布近似。
- MongoDB collection 建议 `cell_step_curves`。
- 每个文档代表一个电芯的一次工步；字段至少包括 cell_code、batch_no、process_type、step_no、step_name、sampling_interval、unit、points。
- points 中保存 timestamp/elapsed_s、voltage_v、current_a、temperature_c 等采样点。
- 将 MongoDB ObjectId 转字符串写入 `mes_process_curve_ref.mongo_doc_id`。
- 提供文档插入、更新、查询、删除/归档及 Aggregation Pipeline 演示。

### B2 FastAPI
- 实现 Vastbase 与 MongoDB 两套连接。
- 实现 `/api/health`、`/api/cells`、`/api/cells/{code}`、`/api/trace/{code}`、`/api/cells/{code}/curves`。
- 实现工单、质检、批次统计接口。
- 使用参数化 SQL；禁止拼接用户输入。
- 业务事务使用数据库事务；跨 Vastbase/MongoDB 写入采用状态标记与补偿重试，不声称存在跨库原子事务。
- 由后端设置 `app.user_id` 会话变量供审计触发器使用。
- AI 只读取聚合后的数据，输出建议，不直接修改质量判定。

### B3 验收
- FastAPI 可启动，Swagger 可访问。
- 两个数据库连接健康。
- 一颗电芯可查询到其工步曲线。
- MongoDB 聚合能计算极值/平均值/梯形积分容量。
- 接口错误不导致其他业务服务崩溃。
- API Key、密码不提交 Gitee。

## C：Vue3 / 数据导入协作 / 文档与测试组织
### C1 前端
- 保留 HTML 原型的 KPI 与 A/B/C 色彩含义，Vue3 重写。
- 页面：生产总览、电芯管理、工单管理、质量管理、质量追溯、AI简报。
- 电芯列表必须服务端分页，不能一次取回十万行。
- 容量统一 Ah；如果原型展示 mAh，在前端换算并标注单位。
- 曲线使用 ECharts，支持时间轴、缩放和采样点抽稀。

### C2 测试与文档
- 维护接口测试、页面测试、数据库验收截图。
- 组织 10 万数据导入后的功能回归。
- 维护数据字典、接口契约、测试报告、Vastbase 使用反馈。
- 整合课程报告和演示 PPT。

### C3 验收
- Vue3 能通过 FastAPI 读取真实数据。
- Dashboard KPI 来自视图/聚合查询，不使用原型静态数值。
- 电芯搜索、分页、筛选、追溯正常。
- 曲线图展示 MongoDB 真实生成文档。
- 完成测试记录和课程交付材料。

## 联合里程碑
1. 第1轮：A提交数据字典和迁移差异；B提交双库连接；C提交Vue骨架。
2. 第2轮：A完成主数据与规则；B完成CRUD API；C完成Dashboard和电芯列表。
3. 第3轮：A完成分选/视图/触发器；B完成曲线引用API；C完成追溯页面。
4. 第4轮：A完成事务/并发/备份；B完成Mongo聚合与AI；C完成回归测试和材料。
