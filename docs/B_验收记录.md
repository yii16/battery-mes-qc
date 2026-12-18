# B 阶段验收记录（MongoDB / FastAPI）

执行日期：2026-11-10
执行环境：Windows 11，Python 3.9.1（`.venv`），MongoDB Atlas 8.0.37，网络为手机热点 + Clash 完全退出。

> 2026-11-12 更新：Vastbase 已接入，T06–T15 双库联动手工验收通过；
> 当前业务库 22 条曲线 / 22 条引用（1 条归档），Outbox pending=0、failed=0、
> DONE 历史任务 1 条。详见 `docs/B_双数据库联动测试记录.md`。
>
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

结果：**B 侧 131 项 unittest 通过**（2026-11-14，唯一测试库
`battery_mes_unittest_<uuid>`）。当前完整 `discover` 为 **142 项**
（B 131 + A 的 `test_vastbase_api.py` 8 项 + `test_vastbase_schema.py` 3 项）；
A 的 11 项默认 skip，需显式 `RUN_VASTBASE_TESTS=1` 才执行。测试库结束后自动删除，不污染 `battery_mes`。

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
| HTTP 层 | `/api/health`、`/health/live`、`/health/ready`、`/openapi.json`、曲线 CRUD、删除保护 409/4006、引用登记 202 入 outbox、模板流程、错误信封 |
| 双库联动 | 未配置 Vastbase 时登记进入 outbox，retry 返回 503，待办可查询 |
| 模板生成器 | FORMATION/GRADING 各 3 版本、Schema 校验、工步顺序、参数上下限、种子可复现 |
| 生成器幂等 | dry-run 不写库、apply 写测试库、重复执行 skip=6 且文档 ID 不变、历史版本不被覆盖 |
| 生成器冲突 | 同版本内容不同 → conflict，整组暂停写入，原有数据不变；无关模板不受影响 |

## 4. 真实启动冒烟

以 `uvicorn app.main:app` 启动（业务库 `battery_mes`）后请求：

```
/api/health          200  status=degraded  mongodb=connected  vastbase=not_configured（当时）  outbox=0/0
/api/health/live     200  status=alive
/api/health/ready    200  status=ready
/openapi.json        200  paths=23
/api/curves          200  code=200 total=0
/api/templates       200  code=200 total=0   （模板生成前；第三阶段完成后为 6）
```

说明：该次冒烟时 Vastbase 尚未配置，因此 `/api/health` 为 `degraded`；
2026-11-12 已配置 Vastbase 并通过 T06–T15，当前健康检查为 `ok`。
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
backend/tests/*                      131 项测试（B 侧；含 BUG-06 静态回归）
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
docs/B_双数据库联动测试记录.md        T06–T15 手工验收记录与当前数据基线
```

## 6. 尚未完成 / 等待项

| 项 | 状态 | 说明 |
|---|---|---|
| Vastbase 实际连接 | 已完成 | T06–T15 使用真实 Vastbase 完成联调 |
| `mes_process_curve_ref` 登记 SQL 实测 | 已完成 | 18 条基准 + T07/T12/T13/T15 测试引用均成功 |
| 双库一致性校验实测 | 已完成 | 基准 18/18；T14 21/21；T15 22/22（1 条归档） |
| 电芯/工单/质检/Dashboard API | 已由 A 交付 | 31 个端点；A 声明 8 项真库测试通过 |
| 工艺模板模拟数据 | 已完成 | `scripts/generate_templates.py`，6 个文档 |
| 曲线生成/导入/校验脚本 | 已完成 | 生成/导入/校验脚本已在测试库验证 |
| 曲线真实造数 | 部分完成 | 已用 A 的演示绑定生成 18 条基准；10 万级全量待身份导出 |
| 批量接口/脚本自动登记 | 已完成 | HTTP API、生成/导入脚本、reconcile 工具均已接入 |
| 完整 142 项测试复跑 | 已完成 | B 131 通过；A 的 11 项 opt-in 默认 skip |
| AI 质量简报 | 未开始 | `/api/ai/quality-report`、`ai_briefings` 尚未实现 |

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

该阶段（曲线生成器验证时）**未向 `battery_mes` 写入曲线**；Atlas 上的模板为 6 个。
2026-11-12 的 T12–T15 已向业务库写入测试曲线，当前共 22 条曲线/22 条引用，
其中 1 条归档，详见 §10 与 `docs/B_双数据库联动测试记录.md`。

### 8.6 后续联调状态（2026-11-12 更新）

- A 的身份/绑定数据：已提供，并用于 18 条基准曲线及 T07/T12/T13/T15 测试；
- `bind_id` 与复测规则：演示流程已验证；正式产线规则仍待 A 确认；
- Vastbase 连接：已完成，T06–T15 双库联动验收通过；
- 剩余：10 万级全量造数、批量自动登记、AI 质量简报。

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
Ran 60 tests (B 侧，当时) in 99.064s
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

### 9.3 后续状态（2026-11-12 更新）

- 真实 Vastbase 登记已完成：T12 自动登记 `curve_ref_id=20`，T13/T14 完成
  故障入队与恢复补偿 `curve_ref_id=21`；
- T06–T15 手工验收全部通过，详见 `docs/B_双数据库联动测试记录.md`；
- 批量 HTTP API、`generate_curves.py`、`import_curves.py` 均已接入自动登记；
- reconcile 工具已提供，默认只读，`--apply` 才补偿；
- 完整 142 项测试（B 131 + A 11）中 A 的 11 项 opt-in 默认 skip；
- AI 质量简报尚未实现。

## 10. T06–T15 双库联动验收摘要（2026-11-12）

| 测试 | 结果 | 关键证据 |
|---|---|---|
| T06 重复登记幂等 | PASS | 引用 1→1，`curve_ref_id` 不变，总数 18→18 |
| T07 删除保护 | PASS | 409/4006，Mongo/Vastbase 均保留 |
| T08 分页/筛选 | PASS | 18 条无遗漏/重复，10/8 筛选正确 |
| T09 电芯工步追溯 | PASS | FORMATION 1–10、GRADING 1–8 |
| T10 详情/抽稀 | PASS | 256→21 点，原库 SHA256 不变 |
| T11 分析/统计 | PASS | 3 份文档独立重算逐字段一致 |
| T12 自动登记 | PASS | 201、`registered`、引用 20 |
| T13 故障入队 | PASS | 8001 端口故障：`queued`、outbox 1 |
| T14 恢复补偿 | PASS | `DONE`、引用 21、outbox 0/0 |
| T15 归档 | PASS | 软删除、默认隐藏、引用 22 保留 |

当前基线：**22 条曲线 / 22 条引用**，其中 **1 条归档**；Outbox
`pending=0 / failed=0`，另有 1 条 T14 的 `DONE` 历史任务。
测试数据按要求保留，未清理。

## 11. 前端联调业务接口补充（2026-11-12）

新增并测试：

| 接口 | 说明 |
|---|---|
| `GET /api/dashboard/summary` | 全局/批次电芯数、检测数、合格/不良率、A/B/C/REJECT 分布 |
| `GET /api/inspections` | 分选/检测明细分页，多条件筛选 |
| `GET /api/orders` | 工单分页，含 cell_count 与派生 completed_quantity |

测试：`test_business_query_service.py` 15 项 + `test_business_query_api.py` 8 项，
全部使用 Fake Vastbase/Service，不访问共享真库；
另有 `test_vastbase_schema.py` 3 项真库 Schema 只读测试，默认 skip。

最新完整回归（设置 15s Atlas 选主超时）：

```
Ran 142 tests in 250.004s
OK (skipped=11)
```

- B 侧 131 项通过；
- A 的 11 项 opt-in 测试默认 skip（8 项写入类 + 3 项只读 Schema）；
- 3 项 Schema 测试已在授权下用 `RUN_VASTBASE_TESTS=1` 单独执行并通过；
- A 的 T1–T7 真库只读验收由 A 执行并通过，见
  `docs/A_三接口真库验收报告.md`；
- A 的 R3 全量回归（`RUN_VASTBASE_TESTS=1`）**142/142 通过**（310.9s），
  含 B 131 + Schema 3 + A 8；证据见 `docs/A_后端汇报与回归记录.md`；
- A 巡检发现 BUG-08（`GET /api/cells` 拼接 SQL 少空格），已修复；
  B 的静态测试无法覆盖此类拼接笔误，真库 GET 巡检仍必需。
- 详见 `docs/B_新增接口真库只读验证清单.md`。

## 12. A 口径定稿与 summary 独立 SQL（2026-11-12）

A 已确认：

- `completed_quantity` 按 `current_step='SORTED'`；
- PENDING 是分选前临时状态，正常事务结束后最终检测不应停留 PENDING；
  档位分布不含 PENDING，异常数据通过 `/api/inspections?allocated_grade=PENDING&is_final=true` 暴露；
- 合格率为 `is_qualified=TRUE` 的最终检测 / `is_final=TRUE` 总数；
- `total_cells` 包含全部已建电芯；`inspected_count` 只算最终检测；
- summary 不存在批次 404/4004；inspections/orders 空分页 200；
- summary 可使用独立 SQL，但必须与 `v_batch_grade_summary` 一致；
- 暂不为 `order_status` 增加索引。

summary 聚合 SQL（独立的完整 SQL）：

```sql
SELECT
  COUNT(*) AS inspected_count,
  COALESCE(SUM(CASE WHEN i.is_qualified THEN 1 ELSE 0 END), 0)
    AS qualified_count,
  COALESCE(SUM(CASE WHEN NOT i.is_qualified THEN 1 ELSE 0 END), 0)
    AS unqualified_count,
  COALESCE(SUM(CASE WHEN i.allocated_grade = 'A' THEN 1 ELSE 0 END), 0)
    AS grade_a_count,
  COALESCE(SUM(CASE WHEN i.allocated_grade = 'B' THEN 1 ELSE 0 END), 0)
    AS grade_b_count,
  COALESCE(SUM(CASE WHEN i.allocated_grade = 'C' THEN 1 ELSE 0 END), 0)
    AS grade_c_count,
  COALESCE(SUM(CASE WHEN i.allocated_grade = 'REJECT' THEN 1 ELSE 0 END), 0)
    AS reject_count,
  ROUND(
    100.0 * SUM(CASE WHEN i.is_qualified THEN 1 ELSE 0 END)
    / NULLIF(COUNT(*), 0), 2
  ) AS qualified_rate_pct,
  ROUND(
    100.0 * SUM(CASE WHEN NOT i.is_qualified THEN 1 ELSE 0 END)
    / NULLIF(COUNT(*), 0), 2
  ) AS defect_rate_pct
FROM mes_cell_instance c
JOIN mes_production_order o ON o.order_id = c.order_id
JOIN qms_inspection_result i
  ON i.cell_code = c.cell_code AND i.is_final = TRUE
[WHERE c.batch_no = %s];
```

`total_cells` 单独查询：

```sql
SELECT COUNT(*) AS c
FROM mes_cell_instance c
[WHERE c.batch_no = %s];
```

A 于 2026-11-13 执行 T1–T7 真库只读验收，实测：

```text
total_cells=inspected_count=100000
A=48111, B=48869, C=670, REJECT=2350
qualified=96980, unqualified=3020, qualified_rate=96.98%
最终检测无 PENDING
summary 与 v_batch_grade_summary 逐字段一致
```

说明：早期截图基线为 B=48870、REJECT=2349；本次实测 B=48869、REJECT=2350，
差异 2 行来自 A 有意演示的复测降档与改档审计，A 报告已留痕。
自动化测试 `test_demo_distribution_matches_view` 仍按 96.98% 验证计算逻辑。

### 12.1 BUG-06 与防回归

A 发现 `GET /api/inspections` 使用 `c.model_id`，但 `mes_cell_instance` 无该列；
正确来源为 `mes_production_order o.model_id`。A 已修复并复验。

B 已补充：

- `test_inspections_uses_order_model_id`：静态断言 SQL 含 `o.model_id`、不含 `c.model_id`；
- `test_vastbase_schema.py`：opt-in 只读检查 `information_schema.columns`、索引和一次 `LIMIT 1` SELECT。

真库 Schema 测试已在授权下执行：**3/3 通过**。

### 12.2 引用表 18/22 差异

当前只读核对（MongoDB `battery_mes` + Vastbase `db10`）：

```text
MongoDB 曲线 22、归档 1、基准电芯 18
Vastbase 全表引用 22
基准绑定 400114/400149 引用 18
T07/T12/T13/T15 引用 19/20/21/22
Outbox PENDING=0 FAILED=0 DONE=1
```

结论：18 是基准绑定子集，22 是包含 T07/T12/T13/T15 测试数据的全量；
同一数据库，未发现重置或测试清理。A 报告中的“引用表 18”应注明为基准子集口径。
