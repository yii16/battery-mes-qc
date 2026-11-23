# B 双数据库联动测试记录（T06–T15）

| 项 | 内容 |
|---|---|
| 维护人 | B |
| 执行日期 | 2026-11-12 |
| 测试对象 | MongoDB `battery_mes` + Vastbase G100 `db10`（schema `public`）+ FastAPI |
| 测试环境 | Windows 11、Python 3.9.1（`.venv`）、MongoDB Atlas 8.0.37、Vastbase（PostgreSQL 9.2.4 兼容服务） |
| 测试性质 | 手工验收（真实 MongoDB / Vastbase / HTTP），非自动化测试 |
| 结论 | **T06–T15 全部 PASS** |

> 本记录只记录实际执行过的测试。自动化测试的覆盖情况与缺口见第 5 节，
> 未执行的测试不写成 PASS。

## 1. 测试基线

T06–T15 开始前的数据基线：

| 项 | 数值 |
|---|---|
| 原始基准曲线 | 18 条（电芯 `FC-BATCH-DEMO-001-000007`） |
| 原始基准引用 | 18 条（`bind_id=400114` FORMATION 10 条，`bind_id=400149` GRADING 8 条） |
| 全局曲线 / 引用 | 18 / 18 |
| Outbox | pending=0、failed=0 |
| 双库一致性 | `18/18`，`consistent=true` |

## 2. 测试数据一览

| 测试 | 电芯 | bind_id | 工序 | 文档 ID | 引用 ID | 备注 |
|---|---|---|---|---|---:|---|
| T06 | `FC-BATCH-DEMO-001-000007` | 400114 | FORMATION | `6af533d3f7f1fb4afd57c359` | 1 | 既有基准，仅重复登记 |
| T07 | `FC-BATCH-DEMO-001-033277` | 600000 | FORMATION | `6af54be8e28670791d26119a` | 19 | 删除保护测试 |
| T12 | `FC-BATCH-DEMO-001-017917` | 599999 | GRADING | `6af54d66e28670791d26119b` | 20 | 自动登记测试 |
| T13/T14 | `FC-BATCH-DEMO-001-014077` | 599998 | FORMATION | `6af54e51824410fa135131d0` | 21 | 故障入队 + 恢复补偿 |
| T15 | `FC-BATCH-DEMO-001-079357` | 599997 | FORMATION | `6af54fc6e28670791d26119c` | 22 | 归档测试，已归档 |

T07/T12/T13/T14/T15 均为独立测试电芯与绑定，未修改 18 条原始基准。

## 3. 逐项测试结果

### T06 重复登记幂等性 — PASS

对象：文档 `6af533d3f7f1fb4afd57c359`（引用 1）。

| 步骤 | 实际结果 |
|---|---|
| 测试前 `GET /api/curve-refs/by-doc/{doc}` | `total=1`，`curve_ref_id=1`，`AVAILABLE` |
| 第 1 次 `POST /api/curve-refs` | HTTP 200，`registered`，`created=false`，`curve_ref_id=1` |
| 第 2 次 `POST /api/curve-refs` | HTTP 200，`registered`，`created=false`，`curve_ref_id=1` |
| 测试后 by-doc / Vastbase 总数 | `total=1` / 18（不变） |
| MongoDB 曲线数 / Outbox | 18 / 0，未变 |

结论：重复登记复用已有引用，不新增重复行。

### T07 删除保护 — PASS

对象：电芯 `033277`、绑定 600000、文档 `6af54be8e28670791d26119a`。

| 检查项 | 实际结果 |
|---|---|
| `POST /api/curves` | HTTP 201，自动登记成功，`curve_ref_id=19` |
| `DELETE /api/curves/{doc}` | **HTTP 409，code 4006** |
| 删除后 MongoDB 文档 | 仍存在，points 可读 |
| 删除后 Vastbase 引用 | 仍为 `curve_ref_id=19` |
| 测试电芯一致性 | `1/1`，`consistent=true` |
| 18 条基准 | `18/18`，未被修改 |
| Outbox | 0/0 |

### T08 曲线分页与筛选 — PASS

对象：基准电芯 `FC-BATCH-DEMO-001-000007`（18 条）。

| 检查项 | 实际结果 |
|---|---|
| 全量查询 | `total=18`，`items=18`，FORMATION 10 / GRADING 8 |
| page_size=5 | 各页 `[5,5,5,3]`，共 4 页；收集 18、唯一 18 |
| 与 MongoDB ID 集合 | 无缺失、无多余 |
| 筛选 process / bind | FORMATION 10、GRADING 8；400114=10、400149=8 |
| 列表投影 | 不含 `points`，含 `point_count` |
| 未知电芯 / 越界页 | `total=0` / 空列表 |
| 默认与 `include_archived=true` | 均为 18（当时无归档数据） |

### T09 电芯工步追溯 — PASS

| 检查项 | 实际结果 |
|---|---|
| `GET /api/cells/{cell}/curves` | `total=18`，18 条 |
| FORMATION / GRADING 工步 | 1–10 / 1–8，顺序正确 |
| 绑定关系 | FORMATION 全部 400114；GRADING 全部 400149 |
| 文档 ID | 与 MongoDB 18 条一致 |
| `include_analysis=true` | 18 条均有 analysis，`point_count` 全部一致 |
| 未知电芯 | `total=0` |

### T10 详情与抽稀 — PASS

对象：文档 `6af533d3f7f1fb4afd57c359`（256 点）。

| 检查项 | 实际结果 |
|---|---|
| 默认详情 | 256 点，`downsampled=false` |
| `max_points=20` | 21 点（20 个等距点 + 末点），`stride=13` |
| 抽稀结果 | 首尾点保留，与独立计算抽样完全一致 |
| `max_points=0` | 256 点，与 MongoDB 原始数组逐点一致 |
| 原始数据 | 测试前后 points SHA256 一致，未被修改 |
| 非法 / 不存在 ID | 400 / code 4000；404 / code 4004 |

### T11 分析与批次统计 — PASS

3 份文档的 API 分析与独立重算逐字段完全一致：

| 文档 | 点数 | 充电 Ah | 放电 Ah | 净 Ah |
|---|---:|---:|---:|---:|
| FORMATION step 1（静置） | 256 | 0.0 | 0.0 | 0.0 |
| FORMATION step 3（恒流充电） | 2971 | 25.7381 | 0.0 | 25.7381 |
| GRADING step 7（容量放电） | 3151 | 0.0 | 107.0992 | −107.0992 |

测试当时批次统计（含 T07 测试数据）：
FORMATION 11 条 / 2 电芯 / 12387 点；GRADING 8 条 / 1 电芯 / 11438 点。
API 结果与独立 MongoDB 聚合完全一致；按工序筛选和未知批次行为正确。

### T12 单条新增自动登记 — PASS

对象：电芯 `017917`、绑定 599999、GRADING step 1。

| 检查项 | 实际结果 |
|---|---|
| 前置条件 | 绑定存在且电芯/工序一致；该绑定 0 引用、电芯 0 曲线 |
| `POST /api/curves` | HTTP 201，`created=true` |
| `reference_registration` | `registered`，`created=true`，`curve_ref_id=20` |
| MongoDB 文档 | `6af54d66e28670791d26119b`，字段正确 |
| by-doc | `total=1`，业务键一致 |
| 测试电芯一致性 | `1/1`，`consistent=true` |
| 18 条基准 / T07 | 均未变 |
| Outbox | 0/0 |

### T13 Vastbase 故障注入 — PASS

在 8001 启动独立 API 进程，仅该进程设置 `VASTBASE_PORT=1`，未修改 `.env`、未影响 8000。

| 检查项 | 实际结果 |
|---|---|
| 8001 健康 | `degraded`，MongoDB `connected`，Vastbase `error`（连接超时） |
| `POST /api/curves` | HTTP 201，MongoDB 文档 `6af54e51824410fa135131d0` |
| `reference_registration` | `queued`，`reason=register_failed` |
| Vastbase 引用 | 0（bind 599998 与业务键均无记录） |
| Outbox | 1 条 `PENDING`，`attempt_count=0`，`failed=0` |
| 任务字段 | `mongo_doc_id`、bind/工序/工步正确；`next_retry_at` 已设置 |
| 全局计数 | 曲线 21、引用 20；基准/T07/T12 未变 |

### T14 恢复与 Outbox 补偿 — PASS

| 检查项 | 实际结果 |
|---|---|
| 8000 健康 | `ok`，MongoDB/Vastbase 均 `connected` |
| 重试前任务 | `PENDING`，已到期 |
| `POST /api/curve-refs/retry` | HTTP 200，`attempted=1, succeeded=1, failed=0, remaining_pending=0` |
| 任务状态 | `DONE`，`curve_ref_id=21`，`last_error=null` |
| Vastbase 引用 | 新增 1 条且仅 1 条（bind 599998 / FORMATION / step 1） |
| by-doc / 测试电芯一致性 | `total=1` / `1/1`，`consistent=true` |
| 18 条基准 / T07 / T12 | 均未变 |
| Outbox | pending=0、failed=0 |
| 全局计数 | 曲线 21、引用 21 |

### T15 归档与历史保留 — PASS

对象：电芯 `079357`、绑定 599997、文档 `6af54fc6e28670791d26119c`、引用 22。

归档请求：`POST /api/curves/{doc}/archive?reason=T15_ARCHIVE_ACCEPTANCE_TEST`。

| 检查项 | 实际结果 |
|---|---|
| 归档响应 | HTTP 200，`archived=true` |
| MongoDB 字段 | `is_archived=true`、`archived_at` 写入、`archive_reason` 正确 |
| 文档 / 采样点 | 文档保留，3 个点 SHA256 前后一致 |
| 默认列表 | `total=0`，不返回归档文档 |
| `include_archived=true` | `total=1`，可查到 |
| 详情 | HTTP 200，`is_archived=true`，3 点完整 |
| Vastbase 引用 | 保留 `curve_ref_id=22`，`curve_status=AVAILABLE` |
| 测试电芯一致性 | `1/1`，`consistent=true` |
| 批次统计 | FORMATION 由 13 降为 12，归档文档被排除 |
| 重复归档 | HTTP 200，`archived_at` 刷新，不新增文档/引用 |
| 18 条基准 / T07 / T12 / T13 | 均未变 |
| Outbox | pending=0、failed=0 |

## 4. 当前数据基线（T06–T15 完成后）

| 项 | 数值 |
|---|---:|
| MongoDB 曲线总数 | 22 |
| Vastbase 引用总数 | 22 |
| 其中归档曲线 | 1（T15） |
| 默认可见曲线（统计口径） | 21（FORMATION 12 / GRADING 9） |
| Outbox pending | 0 |
| Outbox failed | 0 |
| Outbox DONE 历史任务 | 1（T14 补偿任务） |
| 18 条原始基准 | 18/18，`consistent=true` |
| T07 测试电芯 | 1/1，`consistent=true` |
| T12 测试电芯 | 1/1，`consistent=true` |
| T13/T14 测试电芯 | 1/1，`consistent=true` |
| T15 测试电芯 | 1/1，`consistent=true`（文档已归档） |

## 5. 自动化覆盖与缺口

本文件记录的 T06–T15 均为手工验收。补齐第二批与批量 API 自动化测试后，
B 侧为 131 项；另有 A 的 11 项 opt-in 测试（8 写入 + 3 只读 Schema）默认 skip；
完整 discover 为 142 项。
新增覆盖见 `test_curve_acceptance.py`（T08–T11/T15、Outbox 生命周期）、
`test_fault_injection.py`（独立库/独立进程故障注入）、`test_test_infra.py`（隔离白名单）、
`test_bulk_upsert_items.py`、`test_batch_ref_service.py`（批量写入 items / 登记编排）、
`test_batch_api.py`（两个批量 HTTP 接口）、`test_script_ref_registration.py`（生成/导入脚本）
与 `test_reconcile.py`（reconcile 检查/补偿）。

| 测试 | 自动化覆盖 | 缺口 |
|---|---|---|
| T06 | 无真库自动化 | 仅手工 |
| T07 | 仅 outbox 路径（`test_api`） | 真实引用删除保护仅手工 |
| T08 | 服务层分页 + API 基础查询 | 无完整多页/筛选矩阵 |
| T09 | 服务层单电芯 + 分析 | 无 10+8 工步完整断言 |
| T10 | API 小样本抽稀 | 无 256→20 大文档自动化 |
| T11 | 已知值积分/统计 | 无独立重算对照 |
| T12 | 仅 queued 路径 | `registered` 成功路径仅手工 |
| T13 | 未配置 Vastbase 入队 | 配置但不可达端口仅手工 |
| T14 | 仅 retry 503 | 成功补偿/退避/FAILED 仅手工 |
| T15 | 服务层归档 + API 调用 | 归档后引用/统计/重复归档仅手工 |

## 6. 复现与约束

- 不重跑生成器、不清空集合、不删除测试数据；
- 手工测试使用独立测试电芯与 Vastbase 中真实存在的绑定；
- 18 条基准的身份文件已移入 `backend/tests/testdata/identities_000007.json`，
  复现命令需加 `--model-id MODEL-LFP-280A`（见该目录 README）；
- 故障注入只在 8001 临时进程设置 `VASTBASE_PORT`，不改 `.env`、不影响 8000；
- 测试数据（22 条曲线/引用、1 条归档、1 条 DONE outbox）按要求保留。

### 6.1 18/22 引用基线核对（2026-11-14 只读）

```text
MongoDB 曲线 22，归档 1，基准电芯 18
Vastbase 全表引用 22；基准绑定 400114/400149 为 18
T07/T12/T13/T15 引用 19/20/21/22；Outbox 0/0/1
```

18 是基准子集，22 是含测试引用的全量；同一 DB，未发现重置。
