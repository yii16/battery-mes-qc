# 新能源动力电池电芯化成分容与分选质检系统 (Battery MES+QMS)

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
请**按严格顺序**依次在 VDS 的 SQL 终端中执行 `database/` 目录下的脚本：
1. `01_schema_ddl.sql`：建表与索引 (A2 已完成)
2. `02_master_data.sql`：初始化主数据 (待开发)
3. `03_seed_data.sql`：存储过程批量造数 (待开发)
4. `04_sorting_engine.sql`：执行自动分选规则引擎 (待开发)
5. `05_views.sql`：创建看板视图 (待开发)
6. `06_triggers.sql`：创建状态机与审计触发器 (待开发)
7. `07_transactions_demo.sql`：事务与并发测试演示 (待开发)
8. `08_rbac.sql`：用户权限配置 (待开发)
9. `09_performance.sql`：索引性能验证 (待开发)

### 3.2 后端启动
（TODO：待补充 pip install 和 uvicorn 启动命令）

### 3.3 前端启动
（TODO：待补充 npm install 和 npm run dev 启动命令）

## 4. 目录结构说明
```text
battery-mes-qc/
├── README.md               # 项目说明文档（本文件）
├── .gitignore              # Git忽略配置
├── database/               # 数据库 SQL 脚本
├── backend/                # 后端 FastAPI 代码
├── frontend/               # 前端 Vue3 代码
├── data-gen/               # Python 造数脚本与配置文件
├── docs/                   # 项目相关文档
│   ├── 01_接口契约.md
│   ├── 02_数据字典.md
│   ├── 03_数据库设计说明.md
|   ├── 04_测试用例与记录.md
|   ├── 05_性能对比记录.md
|   ├── ...
│   └── screenshots/        # 验收截图存档
└── scripts/                # 辅助脚本（备份恢复、并发压测等）
```