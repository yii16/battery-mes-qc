# B 后端 API 契约（MongoDB / FastAPI）

> 维护人：B。字段、路径、单位、枚举变更必须先通知 A、C 再改。
> 当前状态：B 阶段核心模块已完成；T06–T15 双库联动验收通过，
> 详见 `docs/B_双数据库联动测试记录.md`。
> 自动化：B 侧 131 项 unittest；A 侧 11 项 opt-in 测试默认 skip（8 写入类 + 3 只读 Schema）；AI 尚未完成。

## 1. 启动

```powershell
cd D:\Adatabase\battery-mes-qc
$env:PYTHONPATH = "$PWD\backend"
.\.venv\Scripts\python.exe -m uvicorn app.main:app --reload --host 127.0.0.1 --port 8000
```

- Swagger：<http://127.0.0.1:8000/docs>
- OpenAPI：<http://127.0.0.1:8000/openapi.json>
- 健康检查：<http://127.0.0.1:8000/api/health>

测试（标准库 unittest，不依赖 pytest）：

```powershell
$env:PYTHONPATH = "$PWD\backend"
.\.venv\Scripts\python.exe -m unittest discover -s backend/tests -t backend -v
```

## 2. 统一响应

成功：

```json
{"code": 200, "msg": "success", "data": {}}
```

分页：

```json
{
  "code": 200,
  "msg": "success",
  "data": {
    "total": 100000,
    "page": 1,
    "page_size": 20,
    "pages": 5000,
    "items": []
  }
}
```

错误：

```json
{
  "code": 4001,
  "msg": "曲线数据校验失败：process_type: Input should be 'FORMATION' or 'GRADING'",
  "data": {},
  "details": [{"loc": ["body", "process_type"], "msg": "..."}]
}
```

| code | HTTP | 含义 |
|---|---|---|
| 200 | 200/201 | 成功 |
| 4000 | 400 | 请求非法（如 ObjectId 格式错误、分页参数越界） |
| 4001 | 422 | 字段/业务规则校验失败 |
| 4004 | 404 | 资源不存在 |
| 4006 | 409 | 资源已被引用，禁止删除 |
| 4009 | 409 | 唯一键冲突（模板版本已存在） |
| 5000 | 500 | 内部错误 |
| 5030 | 503 | MongoDB 不可用 |
| 5031 | 503 | Vastbase 未配置/不可用 |

## 3. 数据契约（A/B/C 共同冻结）

| 字段 | 类型 | 约定 |
|---|---|---|
| `cell_code` | string(≤64) | 电芯条码，与 Vastbase 完全一致，如 `FC-BATCH-DEMO-001-000001` |
| `batch_no` | string(≤64) | 生产批次号 |
| `bind_id` | int > 0 | `mes_channel_bind_log.bind_id`，一个工步归属一次绑定 |
| `process_type` | enum | **FORMATION / GRADING**（禁止 `FORMING`） |
| `step_no` | int 1~9999 | 工步编号 |
| `mongo_doc_id` | string(24) | MongoDB ObjectId 字符串，写入 `mes_process_curve_ref.mongo_doc_id` |
| 电压单位 | V | `voltage_v` |
| 电流单位 | A | `current_a`，**充电为正、放电为负** |
| 温度单位 | ℃ | `temperature_c` |
| 时间单位 | s | `elapsed_s`（相对工步开始），`sampling_interval_ms` 为毫秒 |
| 容量单位 | Ah | 与 A 的 `base_cell_model`/`qms_inspection_result` 一致 |
| ACIR 单位 | mΩ | 仅关系库，MongoDB 不存正式质检结果 |

曲线业务唯一键：`cell_code + process_type + step_no + bind_id`。
同一电芯复测会产生新的 `bind_id`，因此复测曲线不会被判重复。

## 4. 曲线接口

### 4.1 新增曲线（幂等）

`POST /api/curves`

```json
{
  "cell_code": "FC-TEST-000001",
  "batch_no": "BATCH-TEST-001",
  "bind_id": 1001,
  "process_type": "FORMATION",
  "step_no": 1,
  "step_name": "恒流充电",
  "sampling_interval_ms": 1000,
  "points": [
    {"elapsed_s": 0, "voltage_v": 3.10, "current_a": 20.0, "temperature_c": 25.1},
    {"elapsed_s": 1, "voltage_v": 3.11, "current_a": 20.0, "temperature_c": 25.1}
  ]
}
```

- 首次写入：HTTP 201，`data.created = true`；
- 重复提交：HTTP 200，`data.created = false`、`data.duplicate = true`，返回已有 `id`；
- MongoDB 保存后自动登记 `mes_process_curve_ref`，结果在 `data.reference_registration`：
  - `status = registered`：关系库登记成功；
  - `status = queued`：Vastbase 未配置或登记失败，任务已写入 outbox，等待补偿；
- **重复提交同样会尝试登记**，用于补齐历史漏登记的曲线；
- 依赖不可用或 5xxx 登记失败会进入 outbox；4xxx 数据冲突（如文档已登记到其他
  业务键）会直接返回错误，此时 MongoDB 曲线已保存，需要人工核对；
- `units` 可省略，默认且只允许 `V/A/C/s`；
- 单文档最多 100000 个采样点（`CURVE_MAX_POINTS`），超过请拆分工步；
- 时间戳必须非递减；
- 只有 1 个采样点的曲线不能标记 `COMPLETED`。

### 4.2 批量导入（幂等）

`POST /api/curves/batch`

```json
{"overwrite": false, "curves": [ ... ]}
```

`overwrite=false`：已存在则跳过；`true`：用本次数据覆盖 `points` 与元数据。
单次最多 500 条，重复执行不会产生重复曲线。

批量接口新增 `register_refs`（默认 **true**）：

- `register_refs=true`：MongoDB 写入后，对有效 `mongo_doc_id`
  自动调用批量登记；`created`、`updated`、`skipped` 均会尝试登记；
  `invalid/error` 不登记；
- 响应保留原有 `received/created/updated/skipped/invalid/errors/items`，
  新增 `data.reference_registration`（汇总 + 逐条状态）；
- 全部登记成功返回 HTTP 200；有 queued/outbox 任务返回 HTTP 202；
- `register_refs=false`：跳过登记，`reference_registration.status=disabled`。

批量登记接口：

`POST /api/curve-refs/batch`

```json
{"mongo_doc_ids": ["6af5...", "6af5..."]}
```

- 最多 500 条；逐条返回 `registered/queued/error`；
- 不存在/非法 ID 逐条 4004；同业务键不同文档逐条 4009；
- 可恢复异常进入 outbox（HTTP 202）；不可恢复异常不进入 outbox；
- 不覆盖已有引用，重复提交幂等。

### 4.3 查询

| 接口 | 说明 |
|---|---|
| `GET /api/curves?batch_no=&cell_code=&process_type=&step_no=&bind_id=&step_status=&include_archived=&page=&page_size=` | 分页概要，**不含 points** |
| `GET /api/curves/{doc_id}?max_points=2000&include_analysis=false` | 曲线详情；`max_points=0` 不抽稀；抽稀时返回 `downsampled/original_point_count/stride` |
| `GET /api/cells/{cell_code}/curves?process_type=&include_analysis=` | 电芯全部工步概要，按工序/工步排序 |
| `GET /api/curves/{doc_id}/analysis` | 聚合分析 |
| `GET /api/curves/stats?batch_no=&process_type=` | 批次曲线统计（按工序聚合） |

分析返回结构：

```json
{
  "id": "...", "mongo_doc_id": "...",
  "cell_code": "FC-TEST-000001", "batch_no": "BATCH-TEST-001",
  "bind_id": 1001, "process_type": "FORMATION", "step_no": 1,
  "analysis": {
    "point_count": 3,
    "duration_s": 3600.0,
    "sampling_interval_avg_ms": 1800000.0,
    "voltage": {"min_v": 3.0, "max_v": 3.4, "avg_v": 3.2, "min_at_s": 0, "max_at_s": 3600},
    "current": {"min_a": 10.0, "max_a": 10.0, "avg_a": 10.0},
    "temperature": {"min_c": 25.0, "max_c": 27.0, "avg_c": 26.0, "min_at_s": 0, "max_at_s": 3600},
    "integral": {"charge_ah": 10.0, "discharge_ah": 0.0, "net_ah": 10.0}
  }
}
```

积分算法：对电流做梯形积分，`Ah = Σ (Iᵢ + Iᵢ₋₁)/2 × Δt / 3600`。

### 4.4 修改 / 归档 / 删除

| 接口 | 说明 |
|---|---|
| `PATCH /api/curves/{doc_id}` | 只改 `step_name/step_status/sampling_interval_ms/equipment_code/operator/points`，不改业务键 |
| `POST /api/curves/{doc_id}/archive?reason=` | 软删除；写入 `is_archived/archived_at/archive_reason/updated_at` |
| `DELETE /api/curves/{doc_id}` | 物理删除；**被引用或无法核验引用时拒绝**，请改用归档 |

归档契约（T15 实测）：

- 文档不删除，采样点原样保留；`created_at` 不变；
- 默认 `GET /api/curves`、`GET /api/cells/{code}/curves`、批次统计排除归档；
  `include_archived=true` 可重新查到；
- `GET /api/curves/{doc_id}` 不按归档过滤，详情与采样点仍可读取；
- **Vastbase 引用不变**：`mes_process_curve_ref` 仍保留且 `curve_status=AVAILABLE`；
  双库一致性校验仍把归档文档计入（T15 为 `1/1`）；
- 重复归档幂等：再次调用返回 200，刷新 `archived_at`，不新增文档或引用。

删除保护顺序：outbox 存在该文档任务（含 DONE）→ 4006；关系库存在
`mes_process_curve_ref` 记录 → 4006；Vastbase 未配置且无 outbox → 5031。
单条创建会自动登记，因此 Vastbase 未配置时通常会先进入 outbox，删除返回 4006。

## 5. 工艺模板接口

版本不可变：新增版本用 `POST /api/templates`；旧版本只能启用/停用或改名称。

| 接口 | 说明 |
|---|---|
| `POST /api/templates` | 创建版本；`version` 留空自动 +1；同一 `(template_code, process_type)` 同时只有一个启用版本 |
| `GET /api/templates?template_code=&model_id=&process_type=&is_active=&latest_only=&include_steps=&page=&page_size=` | 分页；`latest_only=true` 只返回每组最新版本 |
| `GET /api/templates/active?model_id=&process_type=&template_code=` | 当前启用模板（含 steps） |
| `GET /api/templates/{template_code}/versions?process_type=&include_steps=` | 历史版本 |
| `GET /api/templates/{template_code}/versions/{version}` | 指定版本（含 steps） |
| `PATCH /api/templates/{template_code}/versions/{version}` | 只改 `template_name/description` |
| `PUT /api/templates/{template_code}/versions/{version}/activate` | 启用并停用同组其他版本 |
| `PUT /api/templates/{template_code}/versions/{version}/retire` | 停用 |

模板步骤约束：

- `mode`：`CC_CHARGE / CV_CHARGE / CC_DISCHARGE / REST`；
- `CC_CHARGE` 的 `current_a > 0`，`CC_DISCHARGE` 的 `current_a < 0`，`REST` 必须为 0；
- `step_no` 不可重复，`voltage_min_v ≤ voltage_max_v`；
- 已创建版本的 `steps` 不可修改，保证历史工艺可追溯。

### 5.1 模板模拟数据生成器（第三阶段）

脚本：`scripts/generate_templates.py`，只写 MongoDB `process_templates`，不访问 Vastbase。

```powershell
$env:PYTHONPATH = "$PWD\backend"
.\.venv\Scripts\python.exe scripts\generate_templates.py              # dry-run（默认）
.\.venv\Scripts\python.exe scripts\generate_templates.py --apply      # 实际写入
.\.venv\Scripts\python.exe scripts\generate_templates.py --json       # 机器可读
.\.venv\Scripts\python.exe scripts\generate_templates.py --seed 42    # 更换种子（默认 20261110）
```

生成内容（当前固定 6 个文档）：

| template_code | process_type | 版本 | 工步数 | 采样间隔 | 启用 |
|---|---|---|---|---|---|
| `TPL-LFP-280A-FORMATION` | FORMATION | 1 / 2 / 3 | 10 | 5000 / 5000 / 2000 ms | v3 |
| `TPL-LFP-280A-GRADING` | GRADING | 1 / 2 / 3 | 8 | 5000 / 5000 / 2000 ms | v3 |

约定：

- 型号固定 `MODEL-LFP-280A`（280Ah，3.65V/2.5V），与 A 的演示主数据一致；
- 所有数值为**课程演示模拟参数**，由固定种子生成，不是真实厂家标准；
- “工步切换条件”不新增字段，由现有 `mode + duration_s + voltage_min_v/voltage_max_v` 表达：
  CC 段到 `voltage_max_v` 转 CV，`duration_s` 为时间上限，`temperature_min/max_c` 为温度联锁；
- dry-run 只读并做 Pydantic 校验，**不写入**；只有 `--apply` 才调用 `TemplateService.create_template`；
- 重复执行按内容指纹（steps + sampling_interval_ms）判断：内容一致则 `skip`；
- 同版本内容不一致时标记 `conflict`，并暂停该模板组后续版本写入，绝不覆盖历史；
- 生成器不清空集合、不删除任何模板；未列入生成器的模板不受影响。

## 6. 双库联动接口

| 接口 | 说明 |
|---|---|
| `POST /api/curve-refs` `{"mongo_doc_id": "..."}` | 登记到 `mes_process_curve_ref`；成功 200 `registered`，关系库不可用 202 `queued` |
| `POST /api/curve-refs/batch` `{"mongo_doc_ids": [...]}` | 最多 500 条；逐条结果；全部成功 200，存在 queued 时 202 |
| `GET /api/curve-refs/pending?limit=&due_only=` | 待补偿任务 |
| `POST /api/curve-refs/retry?limit=` | 立即重试（Vastbase 未配置返回 503） |
| `GET /api/curve-refs/by-doc/{mongo_doc_id}` | 查询关系库引用 |
| `GET /api/curve-refs/tasks/{mongo_doc_id}` | 查询 outbox 任务 |
| `GET /api/curve-refs/integrity/{cell_code}` | 双库一致性校验 |

一致性状态机（**不是跨库原子事务**）：

```
写 MongoDB
   ↓
登记 mes_process_curve_ref
   ├─ 成功且存在 outbox 任务 → 置 DONE
   │  （直接成功且原本无任务时不创建 outbox 记录）
   └─ 失败 → outbox PENDING（退避重试，上限 CURVE_REF_MAX_ATTEMPTS）
              ├─ 重试成功 → DONE
              └─ 超过上限 → FAILED（人工处理）
```

登记采用“先查文档 ID、再查 (bind_id, process_type, step_no)、最后 INSERT/UPDATE”
的幂等写法，兼容 Vastbase 对 `ON CONFLICT` 的支持差异。

## 7. 双库联调前置条件（当前状态）

1. Vastbase 连接信息：**已配置并验证**（T06–T15 使用真实库完成）；
2. `mes_process_curve_ref` 与 `mes_channel_bind_log` 字段/约束：**已按 A 的
   `01_schema_fresh.sql` 联调通过**；
3. `bind_id` 生成与复测规则：演示流程已验证；正式产线规则仍需 A 确认；
4. 测试电芯 + 绑定记录：**已用于 T06–T15**，测试数据保留；
5. `app.user_id` 审计身份：等登录模块就绪后由 B 在事务中设置（尚未接入）。

## 8. 与 C 的对接要点

- C 只调用 FastAPI，不直连 MongoDB；
- 曲线列表接口默认不含 `points`，绘图时再按 `doc_id` 取详情，并传 `max_points`（建议 2000）；
- 抽稀后仍保留首尾点，`downsampled=true` 时页面需提示“已抽稀”；
- `points` 直接映射 ECharts：x = `elapsed_s`，y = `voltage_v / current_a / temperature_c`；
- 档位、合格率、批次统计等正式结果来自 A 的视图/接口，MongoDB 不提供正式判定。

## 9. 曲线数据生成、导入与校验（第三阶段）

边界：曲线生成必须使用 A 导出的 `cell_code / batch_no / bind_id`，
B 不自行编造身份，也不向 Vastbase 写入任何数据。没有身份文件时，
生成器不会向业务库写入曲线。

### 9.1 身份文件契约

一个绑定对应一条记录；同一电芯复测会产生新的 `bind_id`：

```json
[
  {
    "cell_code": "FC-BATCH-001-000001",
    "batch_no": "BATCH-001",
    "bind_id": 10001,
    "process_type": "FORMATION",
    "model_id": "MODEL-LFP-280A",
    "equipment_code": "CABINET-01",
    "operator": null
  }
]
```

| 字段 | 必填 | 说明 |
|---|---|---|
| `cell_code` | 是 | 与 Vastbase 完全一致 |
| `batch_no` | 是 | 生产批次号 |
| `bind_id` | 是 | `mes_channel_bind_log.bind_id`，正整数 |
| `process_type` | 是 | `FORMATION` / `GRADING` |
| `model_id` | 是* | 用于选择启用模板；缺失时可用 `--model-id` 兜底 |
| `equipment_code` | 否 | 写入曲线元数据，≤32 字符 |
| `operator` | 否 | 写入曲线元数据，≤32 字符 |

支持 CSV / JSON / JSONL / 标准输入（`--identities -`）。重复的
`(cell_code, process_type, bind_id)` 会自动去重；同键但批次/型号不一致会报错。

基准复现文件：`backend/tests/testdata/identities_000007.json`（2 条身份，
不含 `model_id`，命令需加 `--model-id MODEL-LFP-280A`）。该文件对应电芯
`FC-BATCH-DEMO-001-000007` 的 `bind_id=400114/400149`。

### 9.2 生成命令

```powershell
$env:PYTHONPATH = "$PWD\backend"

# dry-run：校验身份、读取启用模板、统计并预览，不写库
.\.venv\Scripts\python.exe scripts\generate_curves.py --identities identities.json --limit 20

# 实际写入（幂等；已存在的业务键跳过；默认自动登记引用）
.\.venv\Scripts\python.exe scripts\generate_curves.py --identities identities.csv --apply

# 只写 MongoDB，不登记引用
.\.venv\Scripts\python.exe scripts\generate_curves.py --identities identities.csv --apply --skip-ref-registration

# JSON 输出 / 指定种子
.\.venv\Scripts\python.exe scripts\generate_curves.py --identities identities.jsonl --json
.\.venv\Scripts\python.exe scripts\generate_curves.py --identities identities.json --seed 42 --apply

# 18 条基准复现（2 条身份 × 10/8 工步）
.\.venv\Scripts\python.exe scripts\generate_curves.py `
    --identities backend\tests\testdata\identities_000007.json `
    --model-id MODEL-LFP-280A --apply
```

生成规则：

- 每个 `(model_id, process_type)` 取当前启用模板，按 `step_no` 顺序生成；
- 采样间隔优先用模板工步的 `sampling_interval_ms`，未配置时用模板级值；
- 单文档最多 20000 点，超出时自动增大采样间隔；
- 电压/温度在各工步上下限内，电流方向与 `mode` 一致，采样时间非递减；
- 随机种子固定时，重复执行生成完全相同的采样点；
- 默认最多 2000 个文档、200 万采样点；超出需 `--limit` 或显式放宽上限。

输出包含：身份读取/去重/截断统计、使用的模板版本、已存在跳过数、
待生成文档数、预计采样点、按工序分布，以及 dry-run 预览。

`--apply` 默认对 created/updated/skipped 的有效文档批量登记引用；
invalid/error 不登记；已存在文档也会补登记（用于补偿历史漏登记）。
`--skip-ref-registration` 可关闭自动登记。

### 9.3 导入与校验

```powershell
# 导入外部曲线 JSON/JSONL（默认 dry-run，--apply 才写入）
.\.venv\Scripts\python.exe scripts\import_curves.py --input curves.jsonl
.\.venv\Scripts\python.exe scripts\import_curves.py --input curves.jsonl --apply

# 只写 MongoDB，不登记引用
.\.venv\Scripts\python.exe scripts\import_curves.py --input curves.jsonl --apply --skip-ref-registration

# 只读校验集合（Schema、point_count/duration_s、业务键重复）
.\.venv\Scripts\python.exe scripts\validate_curves.py --batch-no BATCH-001 --limit 5000
```

`import_curves.py` 默认遇到非法文档时整体不写；`--skip-invalid` 可只导入合法部分；
`--overwrite` 才会覆盖同业务键的采样点；默认对 created/updated/skipped 自动登记引用。
`validate_curves.py` 不访问 Vastbase，双库一致性可使用 `reconcile_curve_refs.py` 或
`/api/curve-refs/integrity/{cell_code}`。

### 9.5 双库 reconcile 工具

```powershell
# 默认只读：检查 missing_refs / dangling_refs / key_mismatch 与 Outbox
.\.venv\Scripts\python.exe scripts
econcile_curve_refs.py --batch-no BATCH-DEMO-001

# JSON 输出
.\.venv\Scripts\python.exe scripts
econcile_curve_refs.py --cell-code FC-... --json

# 显式补偿 missing_refs（不覆盖冲突）
.\.venv\Scripts\python.exe scripts
econcile_curve_refs.py --batch-no BATCH-DEMO-001 --apply
```

- 默认只读，不写 MongoDB/Vastbase/Outbox；
- `--apply` 只补齐 missing_refs；dangling/key_mismatch 只报告，不自动删除或覆盖；
- 复用 `BatchReferenceService`，逐条输出 registered/queued/error，并更新已有 Outbox 任务状态。

### 9.4 当前数据与剩余工作

已完成：使用 A 的演示绑定生成并登记了 18 条基准曲线，另有 T07/T12/T13/T15
测试数据；当前业务库共 **22 条曲线 / 22 条引用**，其中 1 条归档，Outbox
`pending=0 / failed=0`、另有 1 条 T14 的 `DONE` 历史任务。

尚未完成：

- 10 万级全量曲线造数（需要 A 的完整身份导出与容量评估）；
- 生成/导入脚本与 reconcile 工具已接入；
- AI 质量简报。

## 10. A 业务查询补充（前端联调，2026-11-12）

以下接口由 A 的 Service/路由实现，B 在联调文档中冻结契约：

### 10.1 `GET /api/dashboard/summary?batch_no=`

- `batch_no` 可选；不传为全局；不存在返回 404/4004。
- 返回：`total_cells`、`inspected_count`、`qualified_count`、
  `unqualified_count`、`qualified_rate_pct`、`defect_rate_pct`、
  `grade_distribution{A,B,C,REJECT}`。
- 口径：
  - `total_cells` 来自 `mes_cell_instance`，包含未检测电芯；
  - 合格率分母只使用 `qms_inspection_result.is_final=TRUE`；
  - 未检测电芯不算不合格；无检测数据时 rates=0；
  - 档位统计与 `v_batch_grade_summary` 的 A/B/C/REJECT 口径一致；
  - PENDING 是分选前临时状态，不进入档位分布；最终检测若仍有 PENDING，
    通过 `/api/inspections?allocated_grade=PENDING&is_final=true` 暴露异常；
  - 合格率：A/B 为合格，C 降级、REJECT 报废；保留 `ROUND(...,2)`；
  - A 已确认允许独立 SQL，但必须与 `v_batch_grade_summary` 一致；
  - 不存在批次返回 404/4004；
  - A 已于 2026-11-13 执行 T1–T7 真库只读验收并通过；
    实测 A=48111/B=48869/C=670/REJECT=2350、合格 96980/100000=96.98%，
    最终检测无 PENDING；
  - BUG-06（inspections 误用 `c.model_id`）已由 A 修复为 `o.model_id` 并复验。

核心 SQL（完整版见 `docs/B_验收记录.md` §12）：

```sql
SELECT COUNT(*) AS inspected_count,
       SUM(CASE WHEN i.is_qualified THEN 1 ELSE 0 END) AS qualified_count,
       SUM(CASE WHEN NOT i.is_qualified THEN 1 ELSE 0 END) AS unqualified_count,
       SUM(CASE WHEN i.allocated_grade='A' THEN 1 ELSE 0 END) AS grade_a_count,
       ...,
       ROUND(100.0 * SUM(CASE WHEN i.is_qualified THEN 1 ELSE 0 END)
             / NULLIF(COUNT(*),0), 2) AS qualified_rate_pct
FROM mes_cell_instance c
JOIN mes_production_order o ON o.order_id = c.order_id
JOIN qms_inspection_result i
  ON i.cell_code = c.cell_code AND i.is_final = TRUE
[WHERE c.batch_no = %s]
```

### 10.2 `GET /api/inspections`

参数：`batch_no, cell_code, allocated_grade, is_final, page, page_size`。
多条件 AND；数据库 LIMIT/OFFSET 分页；返回
`{total,page,page_size,pages,items}`。items 字段：
`result_id,cell_code,batch_no,order_no,model_id,inspection_no,
actual_capacity,ocv1_voltage,ocv2_voltage,acir_value,calculated_k_val,
allocated_grade,is_qualified,disposal_action,is_final,rule_id,
inspected_by,inspected_time`。

索引：`idx_inspection_cell_time`、`idx_inspection_stats`、
`idx_cell_batch_no`、`uq_cell_final_inspection`。不包含 Mongo points。

### 10.3 `GET /api/orders`

参数：`batch_no, order_status(CREATED/RELEASED/PROD/DONE), page, page_size`。
返回：`order_id,order_no,batch_no,model_id,target_quantity,order_status,
start_time,finish_time,created_at,cell_count,completed_quantity`。

`completed_quantity` 不是原表字段，A 已确认按该工单
`mes_cell_instance.current_step='SORTED'` 的电芯数派生；
`cell_count` 为该工单已建电芯总数；`target_quantity` 为计划数量。
批次不存在时返回空分页（HTTP 200）。
`order_status` 暂不增加索引，A 已确认沿用现有 DDL。
