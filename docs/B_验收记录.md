# B 阶段验收记录（MongoDB / FastAPI）

执行日期：2026-11-10
执行环境：Windows 11，Python 3.9.1（`.venv`），MongoDB Atlas 8.0.37，网络为手机热点 + Clash 完全退出。

> 说明：MongoDB Atlas 之前出现过 TLS 握手错误，本次以实际 `ping`、健康检查和测试结果为准。
> 连接串与密码只保存在 `backend/.env`，未提交仓库。

## 1. 现状核查

| 检查项 | 命令 | 结果 |
|---|---|---|
| 曲线服务导入 | `python -c "from app.services.curve_service import CurveService"` | `CurveService import OK`。此前 `No module named 'app'` 是未设置 `PYTHONPATH`，不是代码错误 |
| MongoDB 连接 | `python -c "from app.db.mongodb import mongodb; print(mongodb.check_connection())"` | `{'status': 'connected', 'database': 'battery_mes'}` |
| 集合 | 读取 `list_collection_names()` | `cell_step_curves`、`process_templates`、`curve_ref_outbox` |
| 初始数据量 | `estimated_document_count()` | 曲线 0 条，模板 0 条（本次只做结构，不造假数据） |
| Python 版本 | `python --version` | 3.9.1 —— 代码未使用 3.10 的 `X \| Y` 语法 |
| 依赖 | `pip list` | pytest、httpx 未安装且 PyPI 不可达，测试改用标准库 `unittest` + `urllib` |
| `requirements.txt` | 读取文件 | 原为 UTF-16，pip/编辑器读取乱码，已改为 UTF-8 |

## 2. 索引同步（修正设计冲突）

发现：A 的 `mes_channel_bind_log` 允许复测（同一电芯可产生新的 `bind_id`），
`mes_process_curve_ref` 的唯一键是 `(bind_id, process_type, step_no)`；
但旧 Mongo 唯一索引只有 `(cell_code, process_type, step_no)`，复测曲线会被误判重复。

处理：按方案中的业务键 `cell_code + process_type + step_no + bind_id` 修正。
执行 `scripts/init_mongodb.py` 输出：

```
[dropped_obsolete] cell_step_curves.uq_cell_process_step
[created]          cell_step_curves.uq_cell_process_step_bind
[unchanged]        cell_step_curves.idx_curve_batch_process
[unchanged]        cell_step_curves.idx_curve_bind_id
[unchanged]        process_templates.uq_template_version
[unchanged]        process_templates.idx_template_active
[created]          process_templates.idx_template_model_active
[created]          curve_ref_outbox.uq_outbox_doc
[created]          curve_ref_outbox.idx_outbox_status_retry
```

当前索引：

```
cell_step_curves: _id_, uq_cell_process_step_bind, idx_curve_batch_process, idx_curve_bind_id
process_templates: _id_, uq_template_version, idx_template_active, idx_template_model_active
curve_ref_outbox:  _id_, uq_outbox_doc, idx_outbox_status_retry
```

执行前曲线集合为 0 条，删除旧唯一索引无数据风险；脚本幂等，可重复执行。

## 3. 自动化测试

命令：

```powershell
$env:PYTHONPATH = "$PWD\backend"
.\.venv\Scripts\python.exe -m unittest discover -s backend/tests -t backend -v
```

结果：**Ran 60 tests, OK**（2026-11-12 使用 Atlas `battery_mes_unittest`；此前 59 项为本地 Mongo 记录）。测试库 `battery_mes_unittest` 结束后自动删除，不污染 `battery_mes`。

覆盖内容：

| 类别 | 用例 |
|---|---|
| 曲线新增/幂等 | 首次创建、重复提交返回同一 ID、同电芯新 `bind_id`（复测）可写入 |
| 批量导入 | 首次创建 2 条、重复执行 skipped=2、`overwrite=true` 覆盖采样点 |
| 数据校验 | 非法 `process_type`、时间戳回退、单位写成 mV、缺少 `bind_id` 均被拒绝 |
| 查询 | 分页 total/pages、列表不含 points、按电芯查询含分析 |
| 聚合 | 恒流 10A×3600s → 10Ah；放电 −10A → discharge_ah=10 / net_ah=−10；极值时间点 |
| 批次统计 | 2 文档、2 电芯、6 采样点 |
| 更新/归档 | 更新工步名、空更新拒绝、归档后默认列表不可见 |
| 模板版本 | 自动版本 1→2、重复版本 409、启用后旧版本停用并写 `effective_to`、停用、元数据更新、步骤不可改 |
| HTTP 层 | `/api/health`、`/health/live`、`/health/ready`、`/openapi.json`、曲线 CRUD、删除保护 503、引用登记 202 入 outbox、模板流程、错误信封 |
| 双库联动 | 未配置 Vastbase 时登记进入 outbox，retry 返回 503，待办可查询 |
| 模板生成器 | FORMATION/GRADING 各 3 版本、Schema 校验、工步顺序、参数上下限、种子可复现 |
| 生成器幂等 | dry-run 不写库、apply 写测试库、重复执行 skip=6 且文档 ID 不变、历史版本不被覆盖 |
| 生成器冲突 | 同版本内容不同 → conflict，整组暂停写入，原有数据不变；无关模板不受影响 |

## 4. 真实启动冒烟

以 `uvicorn app.main:app` 启动（业务库 `battery_mes`）后请求：

```
/api/health          200  status=degraded  mongodb=connected  vastbase=not_configured  outbox=0/0
/api/health/live     200  status=alive
/api/health/ready    200  status=ready
/openapi.json        200  paths=23
/api/curves          200  code=200 total=0
/api/templates       200  code=200 total=0   （模板生成前；第三阶段完成后为 6）
```

说明：`/api/health` 返回 `degraded` 是当前预期状态 —— MongoDB 链路正常，
Vastbase 尚未配置（等待 A），因此双库联动接口 503，但曲线/模板接口可用。
Swagger `/docs` 正常可访问。

## 5. 本次交付文件

```
backend/app/core/errors.py           统一错误码与业务异常
backend/app/core/responses.py        统一响应信封、分页、全局异常处理
backend/app/config.py                增加 Mongo 连接池/超时、Vastbase、outbox 配置
backend/app/db/mongodb.py            惰性连接、失败重置、测试库切换
backend/app/db/indexes.py            索引唯一声明点（含旧索引清理）
backend/app/db/vastbase.py           Vastbase 连接池（未配置时 503）
backend/app/schemas/curve.py         曲线/采样点/批量/引用登记模型
backend/app/schemas/template.py      模板与工步模型
backend/app/services/curve_service.py        曲线 CRUD、幂等、聚合、抽稀、统计
backend/app/services/template_service.py     模板版本管理
backend/app/services/outbox_service.py       引用登记补偿队列
backend/app/services/curve_ref_service.py    引用登记、重试、删除保护、一致性校验
backend/app/routers/health.py        健康检查（Mongo/Vastbase/outbox）
backend/app/routers/curves.py        曲线接口
backend/app/routers/templates.py     模板接口
backend/app/routers/curve_refs.py    双库联动接口
backend/app/main.py                  路由注册、生命周期、异常处理
backend/tests/*                      60 项测试（含生成器/曲线各 12、6 项）
scripts/curve_data.py                身份解析、曲线模拟、文件解析、文档校验
scripts/generate_curves.py           曲线生成器（身份驱动，dry-run/apply）
scripts/import_curves.py             曲线文件幂等导入
scripts/validate_curves.py           曲线集合只读校验
backend/tests/fixtures.py            模板/身份测试夹具
backend/tests/test_curve_data.py     曲线纯函数 + 导入 CLI 测试（10 项）
backend/tests/test_generate_curves.py 曲线 MongoDB 集成测试（6 项）
scripts/init_mongodb.py              索引初始化（改用统一索引定义）
scripts/generate_templates.py         工艺模板模拟数据生成器（dry-run/apply）
scripts/__init__.py                   脚本包标识（便于 unittest 导入生成器）
backend/tests/test_generate_templates.py  模板生成器测试
backend/requirements.txt             UTF-8 重写
backend/.env.example                 补充配置项
docs/B_API契约.md                    对 A/C 的接口与字段契约
```

## 6. 尚未完成 / 等待项

| 项 | 状态 | 说明 |
|---|---|---|
| Vastbase 实际连接 | 等待 A | 本地未配置 `VASTBASE_*`，连接池代码已就绪但未连真库 |
| `mes_process_curve_ref` 登记 SQL 实测 | 等待 A | SQL 已按 `01_schema_fresh.sql` 编写，需 A 建表后联调 |
| 双库一致性校验实测 | 等待 A | 接口已实现，缺测试数据 |
| 电芯/工单/质检/Dashboard API | 等待 A 的表与数据字典 | 先冻结 JSON 契约再开发 |
| 工艺模板模拟数据 | 已完成 | `scripts/generate_templates.py`，已写入 6 个文档 |
| 曲线生成/导入/校验脚本 | 已完成 | `generate_curves.py`、`import_curves.py`、`validate_curves.py`，已在本地 Mongo 验证 |
| 曲线真实造数 | 等待 A | 需要 `cell_code/batch_no/bind_id` 导出；B 不自行编造身份 |
| AI 质量简报 | 未开始 | 按 P0/P1 顺序，核心业务完成后再做 |

## 7. 第三阶段：工艺模板模拟数据生成（2026-11-10）

### 7.1 编译检查

```powershell
.\.venv\Scripts\python.exe -m compileall -q backend/app backend/tests scripts
# compileall OK
```

### 7.2 dry-run（默认，不写库）

```powershell
.\.venv\Scripts\python.exe scripts\generate_templates.py
```

```
目标数据库：battery_mes
型号：MODEL-LFP-280A    随机种子：20261110

模板 TPL-LFP-280A-FORMATION (FORMATION)
  已有版本：无    当前启用：None
模板 TPL-LFP-280A-GRADING (GRADING)
  已有版本：无    当前启用：None

版本动作：
  [create  ] TPL-LFP-280A-FORMATION FORMATION v1  新版本
  [create  ] TPL-LFP-280A-FORMATION FORMATION v2  新版本
  [create  ] TPL-LFP-280A-FORMATION FORMATION v3  新版本
  [create  ] TPL-LFP-280A-GRADING GRADING v1  新版本
  [create  ] TPL-LFP-280A-GRADING GRADING v2  新版本
  [create  ] TPL-LFP-280A-GRADING GRADING v3  新版本

汇总：create=6 skip=0 conflict=0 blocked=0
dry-run：未写入 MongoDB。确认无误后加 --apply。
```

### 7.3 apply 写入

```powershell
.\.venv\Scripts\python.exe scripts\generate_templates.py --apply
```

```
写入结果：created=6 skipped=0 conflict=0 blocked=0 error=0
  [created] TPL-LFP-280A-FORMATION v1 6af2acda15e8d2375218f3df
  [created] TPL-LFP-280A-FORMATION v2 6af2acda15e8d2375218f3e0
  [created] TPL-LFP-280A-FORMATION v3 6af2acda15e8d2375218f3e1
  [created] TPL-LFP-280A-GRADING v1 6af2acdb15e8d2375218f3e2
  [created] TPL-LFP-280A-GRADING v2 6af2acdb15e8d2375218f3e3
  [created] TPL-LFP-280A-GRADING v3 6af2acdb15e8d2375218f3e4
```

### 7.4 重复执行（真实库幂等）

再次执行 `--apply`：

```
已有版本：[1, 2, 3]    当前启用：3
[skip] FORMATION v1/v2/v3  同版本内容一致，跳过
[skip] GRADING   v1/v2/v3  同版本内容一致，跳过
写入结果：created=0 skipped=6 conflict=0 blocked=0 error=0
```

### 7.5 写入结果核对

```
total templates: 6
TPL-LFP-280A-FORMATION  FORMATION v1 active=False steps=10 sample=5000ms
TPL-LFP-280A-FORMATION  FORMATION v2 active=False steps=10 sample=5000ms
TPL-LFP-280A-FORMATION  FORMATION v3 active=True  steps=10 sample=2000ms
TPL-LFP-280A-GRADING    GRADING   v1 active=False steps=8  sample=5000ms
TPL-LFP-280A-GRADING    GRADING   v2 active=False steps=8  sample=5000ms
TPL-LFP-280A-GRADING    GRADING   v3 active=True  steps=8  sample=2000ms

active FORMATION version 3  step1 静置预热  currents [0.0, 6.1, 15.6, 3.1]
active GRADING   version 3  step1 静置      currents [0.0, -60.7, 0.0, 61.1]
```

每代参数均通过 `TemplateCreate` 校验：电压 2.5~3.65V、温度 10~45℃、
电流方向与 `mode` 一致、`step_no` 连续、采样间隔在允许区间内。
当前 v3 为启用版本，v1/v2 保留历史，`effective_to` 未被写入（它们从未启用）。

### 7.6 测试库隔离

`backend/tests/test_generate_templates.py` 在 `battery_mes_unittest` 中执行，
测试前后 `drop_database`，并显式断言 `mongodb.get_database().name == TEST_DB`；
正式库 `battery_mes` 未参与测试写入。

### 7.7 回归结果

```
Ran 43 tests in 63.205s
OK
```

原有 31 项曲线/模板/API 测试全部通过，未修改曲线业务逻辑。

## 8. 第三阶段后半：曲线生成/导入/校验（2026-11-11）

### 8.1 本轮新增

```
scripts/curve_data.py          身份文件解析、曲线模拟、曲线文件解析、文档校验
scripts/generate_curves.py     身份驱动生成器（默认 dry-run，--apply 写入）
scripts/import_curves.py       外部曲线 JSON/JSONL 幂等导入
scripts/validate_curves.py     集合只读校验（Schema、计数、业务键重复）
backend/tests/fixtures.py      模板与身份夹具
backend/tests/test_curve_data.py       10 项纯函数/CLI 测试
backend/tests/test_generate_curves.py  6 项 MongoDB 集成测试
```

边界：不访问 Vastbase；不自行编造 `cell_code/bind_id`；没有身份文件不写业务库；
不清空、不删除已有曲线。

### 8.2 编译检查

```powershell
.\.venv\Scripts\python.exe -m compileall -q backend/app backend/tests scripts
# compileall OK
```

### 8.3 纯函数测试（不依赖 MongoDB）

```
Ran 10 tests in 1.007s
OK
```

覆盖：JSONL/CSV 身份解析、去重、缺字段/非法 `process_type`/非法 `bind_id`、
同键不同批次冲突、按模板工步生成、采样点上下限、时间非递减、电流方向、
种子可复现、点数上限、文件校验、`point_count` 损坏检测、导入 CLI dry-run 与退出码。

### 8.4 本地 MongoDB 集成验证

Atlas 当前仍存在 TLS 握手失败（`TLSV1_ALERT_INTERNAL_ERROR`，网络问题），
因此用 Docker 启动本地 `mongo:7`（7.0.45，端口 27018）执行集成测试与 CLI 演示，
测试结束已停止容器并删除临时库。

```
MONGODB_URI=mongodb://127.0.0.1:27018   python -m unittest discover -s backend/tests -t backend

Ran 59 tests in 4.639s
OK
```

CLI 端到端（临时库 `battery_mes_cli_demo`，已删除）：

```
模板 apply：create=6
曲线 dry-run：identities=2, docs_to_create=18, estimated_points=23823
曲线 apply：created=18, invalid=0
重复 apply：existing_docs_skipped=18, docs_to_create=0, created=0
validate：checked=18, invalid=0, duplicates=0
```

### 8.5 业务库写入情况

本轮**没有向 `battery_mes` 写入任何曲线**；Atlas 上的模板仍是上一阶段的 6 个。
真实造数等待 A 提供身份导出后执行：

```powershell
$env:PYTHONPATH = "$PWD\backend"
.\.venv\Scripts\python.exe scripts\generate_curves.py --identities identities.csv --apply
```

### 8.6 下一阶段等待 A

- `cell_code / batch_no / bind_id / process_type / model_id` 导出（CSV/JSON/JSONL）；
- 同一电芯化成/分容的 `bind_id` 与复测规则；
- Vastbase 连接信息，用于曲线引用登记与双库一致性校验。

## 9. 单条创建接入自动引用登记（2026-11-12）

### 9.1 修改范围

只改路由层，不动 `curve_service.py`、`curve_ref_service.py`、`outbox_service.py`：

- `backend/app/routers/curves.py`：`POST /api/curves` 在 MongoDB 写入后调用
  `curve_ref_service.register_by_id()`；
- 新建与重复提交都会尝试登记，重复提交可补齐历史漏登记；
- 响应新增 `data.reference_registration`，取值为 `registered` 或 `queued`；
- 登记失败/未配置时进入 outbox，不阻断曲线写入。

受影响行为：新曲线在 Vastbase 未配置时会产生 outbox 任务，
因此 `DELETE /api/curves/{id}` 返回 **409 / code 4006**（存在待登记引用），
而不是之前的 503；归档接口仍可用。

### 9.2 验证结果

Atlas 已恢复，使用 `battery_mes_unittest` 执行：

```
Ran 60 tests in 99.064s
OK
```

关键用例：

| 用例 | 结果 |
|---|---|
| 新建曲线自动登记（Vastbase 未配置） | `reference_registration.status = queued`，outbox 1 条 |
| 重复提交 | HTTP 200、`duplicate=true`，再次尝试登记，outbox 仍 1 条 |
| 清除 outbox 后重复提交 | 重新生成 outbox 任务，证明可补偿漏登记 |
| 删除待登记曲线 | HTTP 409 / code 4006，文档保留 |
| 归档 | 成功 |

### 9.3 尚未完成

- 批量接口 `POST /api/curves/batch` 尚未自动登记（用户要求先做单条）；
- 真实 Vastbase 登记需 A 提供连接信息后联调。
