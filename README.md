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

```powershell
cd D:\Adatabase\battery-mes-qc
# 首次安装依赖
.\.venv\Scripts\python.exe -m pip install -r backend\requirements.txt

# 配置环境变量副本，填写 MongoDB Atlas 连接串
Copy-Item backend\.env.example backend\.env

# 初始化 / 同步 MongoDB 索引（幂等）
$env:PYTHONPATH = "$PWD\backend"
.\.venv\Scripts\python.exe scripts\init_mongodb.py

# 启动服务
$env:PYTHONPATH = "$PWD\backend"
.\.venv\Scripts\python.exe -m uvicorn app.main:app --reload --host 127.0.0.1 --port 8000
```

- Swagger：<http://127.0.0.1:8000/docs>
- 健康检查：<http://127.0.0.1:8000/api/health>
- 曲线/模板/双库联动字段契约：`docs/B_API契约.md`
- B 阶段验收记录：`docs/B_验收记录.md`

后端测试（标准库 unittest，不需要 pytest）：

```powershell
$env:PYTHONPATH = "$PWD\backend"
.\.venv\Scripts\python.exe -m unittest discover -s backend/tests -t backend -v
```

`.env`、`.venv`、缓存和大型数据文件不得提交仓库。

### 3.3 模拟数据生成（工艺模板）

只写 MongoDB `process_templates`，不访问 Vastbase。默认 dry-run，`--apply` 才写入；
重复执行按内容判断，不会重复创建或覆盖历史版本。

```powershell
$env:PYTHONPATH = "$PWD\backend"

# 只读预览
.\.venv\Scripts\python.exe scripts\generate_templates.py

# 实际写入（MODEL-LFP-280A，FORMATION/GRADING 各 3 个版本）
.\.venv\Scripts\python.exe scripts\generate_templates.py --apply

# 机器可读 / 更换随机种子
.\.venv\Scripts\python.exe scripts\generate_templates.py --json
.\.venv\Scripts\python.exe scripts\generate_templates.py --seed 42 --apply
```

生成的参数均为课程演示模拟值，不是真实厂家工艺标准。
详见 `docs/B_API契约.md` 第 5.1 节。

### 3.4 前端启动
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
│   ├── B_API契约.md        # 后端接口、字段与模板生成契约
│   ├── B_验收记录.md       # B 阶段测试与验收证据
│   ├── 03_数据库设计说明.md
|   ├── 04_测试用例与记录.md
|   ├── 05_性能对比记录.md
|   ├── ...
│   └── screenshots/        # 验收截图存档
└── scripts/                # 辅助脚本（备份恢复、并发压测等）
```