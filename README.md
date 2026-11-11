# 新能源动力电池电芯化成分容与分选质检系统 (Battery MES + QMS)

## 1. 项目简介
本项目是一个面向新能源动力电池后段制造工艺的 MES（制造执行） + QMS（质量管理）一体化系统。系统覆盖了从 **“主数据维护 -> 生产工单下达 -> 化成分容过程数据采集 -> 多维度检测（OCV/内阻/K值/容量） -> 自动分选定级 -> 批次质量统计看板”** 的完整生命周期。

## 2. 技术栈与架构
*   **关系型数据库**：Vastbase G100（存储强一致业务数据，如工单、分选规则、检测结果）
*   **非关系型数据库**：MongoDB（存储化成/分容产生的大规模时序曲线数据、工艺参数模板）
*   **后端**：Python (FastAPI) + psycopg2 + motor
*   **前端**：Vue 3 + Pinia + ECharts
*   **AI 元素**：基于 LLM 的智能质量数据诊断简报

## 3. 快速启动指南

### 3.1 数据库初始化（Vastbase G100）


请按以下**严格顺序**在 VDS 的 SQL 终端中执行 **`Battery_MES_QMS_DB_Implementation_v1/database/`** 下的脚本：

1. `00_preflight.sql`：只读体检
2. `01_schema_fresh.sql`：建 13 张表与索引
3. `03_master_data.sql`：初始化主数据与业务用户
4. `04_seed_data.sql`：批量造数（已兼容 DO $$ 块）
5. `05_sorting_engine.sql`：执行自动分选规则引擎（已兼容子查询）
6. `06_views.sql`：创建看板视图（含补充机柜视图）
7. `07_triggers.sql`：创建状态机与审计触发器（已兼容 CASE WHEN）
8. `08_transactions_demo.sql`：事务与并发测试演示
9. `09_rbac.sql`：组角色权限配置
10. `10_performance_validation.sql`：索引性能验证
11. `11_data_quality_checks.sql`：数据质量 9 大验收
12. `12_enhancements.sql`：多型号、通道故障、复测降档

*(注：`02_migrate_known_v1.sql` 为旧表迁移脚本，本项目已采用全新建表方案，备而不跑。)*

### 3.2 后端启动
（TODO：待补充 pip install 和 uvicorn 启动命令）
*依赖前提：数据库 13 表已建成，且 `qms_inspection_result` 等表内已有 40 万行就绪数据。*

### 3.3 前端启动
（TODO：待补充 npm install 和 npm run dev 启动命令）
*依赖前提：后端 API 契约 `/docs` 已跑通，且视图 `v_batch_grade_summary` 可正常返回数据。*

## 4. 目录结构说明

```text
battery-mes-qc/
├── README.md               # 项目说明文档（本文件）
├── .gitignore              # Git忽略配置
├── Battery_MES_QMS_DB_Implementation_v1/  # 核心数据库实施包（当前主线）
│   ├── database/           # 00~12 号正式数据库脚本
│   ├── docs/               # 实施包原始说明文档
│   └── legacy/             # 旧版表结构归档
├── legacy/                 # 旧版数据库脚本（已弃用）
├── backend/                # 后端 FastAPI 代码（待开发）
├── frontend/               # 前端 Vue3 代码（待开发）
├── data-gen/               # Python 造数脚本与配置文件
├── docs/                   # 项目相关文档
│   ├── A_数据库实施与修改记录.txt 
│   ├── 01_接口契约.md
│   ├── 02_数据字典.md
│   ├── 03_数据库设计说明.md
│   ├── 04_测试用例与记录.md
│   ├── 05_性能对比记录.md
|   ├── 06_Vastbase 使用反馈.md
│   ├── ...
│   └── screenshots/        # 验收截图存档（A2-A8已齐备）
└── scripts/                # 辅助脚本（备份恢复、并发压测等）
```