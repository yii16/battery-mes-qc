# 新能源动力电池电芯化成分容与分选质检系统 (Battery MES + QMS)

## 1. 项目简介
本项目是一个面向新能源动力电池后段制造工艺的 MES（制造执行） + QMS（质量管理）一体化系统。系统覆盖了从 **“主数据维护 -> 生产工单下达 -> 化成分容过程数据采集 -> 多维度检测（OCV/内阻/K值/容量） -> 自动分选定级 -> 批次质量统计看板”** 的完整生命周期。

## 2. 技术栈与架构
*   **关系型数据库**：Vastbase G100（存储强一致业务数据，如工单、分选规则、检测结果；云端实例实测兼容 PostgreSQL 9.2.4）
*   **非关系型数据库**：MongoDB Atlas（存储化成/分容产生的工步曲线数据、工艺参数模板、AI 简报留痕）
*   **后端**：Python 3.9 + FastAPI + psycopg2（同步）+ pymongo（同步），单应用分模块路由——A：Vastbase 业务与 AI 简报；B：曲线/模板/双库联动
*   **前端**：Vue 3（Vite 单页工程）+ axios + ECharts
*   **AI 元素**：基于 LLM 的智能质量数据诊断简报（OpenAI 兼容协议，已接入阿里云百炼 qwen4-max；模型不可用时自动降级为规则版，接口行为一致）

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

*依赖前提：数据库 13 表已建成，且 `qms_inspection_result` 等表内已有 40 万行就绪数据。*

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
- AI 质量简报（接口契约 v3.4）：后端 6 个接口已实现（`/api/ai/*`），**真实模型联调已通过（阿里云百炼 qwen4-max，2026-12-08）**；
  未配置模型时生成接口自动返回规则版简报，前端渲染逻辑一致。启用方式：在 `backend/.env` 填写 `AI_ENABLED` / `AI_BASE_URL` / `AI_API_KEY` / `AI_MODEL`
  并重启后端（思考型模型需另加 `AI_EXTRA_BODY={"enable_thinking": false}`；密钥只放本机 `.env`，不要提交）
  - 实现、配置与测试：`docs/A_AI质量简报实现说明.md`
  - 前端对接说明（交 C）：`docs/A_给C的AI简报对接说明.md`

后端测试（标准库 unittest，不需要 pytest）：

```powershell
$env:PYTHONPATH = "$PWD\backend"
.\.venv\Scripts\python.exe -m unittest discover -s backend/tests -t backend -v
```

`.env`、`.venv`、缓存和大型数据文件不得提交仓库。

#### 3.2.1 Vastbase 侧配置与启动（A 补充，conda 方式，任何成员可用）

B 上方示例中的 `.venv` 路径是 B 本机的；其他成员请用 conda 创建等价环境（Python 3.9）：

```powershell
cd E:\battery-mes-qc            # 换成你自己的克隆路径
conda create -n battery-mes python=3.9 -y
conda activate battery-mes
pip install -r backend\requirements.txt -i https://pypi.tuna.tsinghua.edu.cn/simple
```

在 `backend\.env` 中除 MongoDB 外，还需填写 Vastbase 连接（密码走组内密码表，勿提交）：

```
VASTBASE_HOST=8.138.15.150
VASTBASE_PORT=5432
VASTBASE_DATABASE=db10
VASTBASE_USER=stu10
VASTBASE_PASSWORD=<组内密码表>
```

连接校验与启动（在 `backend` 目录下执行，`app` 包可直接导入）：

```powershell
cd backend
python -c "from app.db.vastbase import vastbase; print(vastbase.check_connection())"
# 期望 {'status': 'connected', 'database': 'db10', 'schema': 'public', ...}
python -m uvicorn app.main:app --host 127.0.0.1 --port 8000
```

- `/api/health` 中 `vastbase.status=connected` 即打通；整体 `degraded` 若仅因 MongoDB
  不可用属预期（A 侧业务不受影响）。
- Vastbase 侧定向测试（需已配置 VASTBASE_*，未配置时自动跳过）：

```powershell
# 回到仓库根目录
$env:PYTHONPATH = "$PWD\backend"
python -m unittest tests.test_vastbase_api -v
```

- Vastbase 业务接口契约：`docs/01_接口契约.md`；交付与验证记录：`docs/A_后端Vastbase模块交付说明.md`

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

### 3.4 模拟数据生成（曲线）

曲线生成必须使用 A 导出的电芯与绑定身份（`cell_code/batch_no/bind_id`），
默认 dry-run，`--apply` 才写入；重复执行按业务键幂等跳过。

```powershell
$env:PYTHONPATH = "$PWD\backend"

# 只读预览
.\.venv\Scripts\python.exe scripts\generate_curves.py --identities identities.json --limit 20

# 实际写入
.\.venv\Scripts\python.exe scripts\generate_curves.py --identities identities.csv --apply

# 导入外部曲线 / 只读校验
.\.venv\Scripts\python.exe scripts\import_curves.py --input curves.jsonl --apply
.\.venv\Scripts\python.exe scripts\validate_curves.py --batch-no BATCH-001
```

身份文件格式、字段与数量上限见 `docs/B_API契约.md` 第 9 节。
没有 A 的身份导出时不会向业务库写入曲线。

### 3.5 前端启动

*依赖前提：后端已按 3.2.1 启动（`http://127.0.0.1:8000/api/health` 可用）；`v_batch_grade_summary` 视图可正常返回数据。*

```powershell
cd E:\battery-mes-qc\frontend     # 换成你自己的克隆路径

# 首次安装依赖（axios 已在 package.json 声明，无需手动补装；
# 国内网络可用镜像：npm install --registry=https://registry.npmmirror.com）
npm install

# 启动开发服务器
npm run dev
```

- 访问地址：<http://localhost:5173/>（Vite 默认端口；后端 CORS 白名单已匹配 5173，无需额外配置）
- 页面标签：统计看板（直连 `/api/dashboard/summary`、`/api/inspections`，服务端分页）+ 工单管理（`/api/orders`，按工单编号升序）
- AI 质量简报页对接说明（C 开发中）：`docs/A_给C的AI简报对接说明.md`；接口契约见 `docs/01_接口契约.md` §2.9
- 常见问题：后端代码变更后 uvicorn（无 `--reload`）须重启才生效；工单页数据为懒加载缓存，改完前端后 F5 强刷生效

## 4. 目录结构说明

```text
battery-mes-qc/
├── README.md               # 项目说明文档（本文件）
├── .gitignore              # Git忽略配置
├── Battery_MES_QMS_DB_Implementation_v1/  # 核心数据库实施包
│   ├── database/           # 00~12 号正式数据库脚本
│   ├── docs/               # 实施包原始说明文档（分工/验收矩阵/数据模型决策）
│   └── legacy/             # 旧版 11 表 DDL 归档（已弃用，勿执行）
├── backend/                # 后端 FastAPI（单应用，分模块路由）
│   ├── app/routers/        # B：curves/templates/curve_refs/health
│   │                       # A：base_data/production/dashboard/ai
│   ├── app/ai/             # A：AI 简报的诊断/提示词/校验/降级/模型客户端
│   ├── app/services|schemas|core|db/
│   └── tests/              # unittest（B 131 + Schema 3 + A 8 + AI 267 项）
├── scripts/                # 生成与校验：曲线/模板生成导入校验、Mongo 索引、AI 简报 CLI
├── data/                   # 数据提交项：数据来源说明.md + samples 真实样例
├── docs/                   # 项目文档与验收证据
│   ├── 01~06 号项目文档    # 接口契约/数据字典/设计说明/测试记录/性能/反馈
│   ├── A_*.md              # A 侧：数据库实施、后端交付、汇报回归、AI 实现与 C 对接
│   ├── B_*.md              # B 侧：API 契约、验收记录、最终验收总报告等
│   └── screenshots/        # 验收截图
└── frontend/               # 前端 Vue3 + Vite（axios + ECharts）
```

> 文档索引：接口与字段以 `docs/01_接口契约.md`（v3.4）与 `docs/B_API契约.md` 为准；
> 数据字段见 `docs/02_数据字典.md`；测试证据见 `docs/04_测试用例与记录.md` 与 `docs/screenshots/`。