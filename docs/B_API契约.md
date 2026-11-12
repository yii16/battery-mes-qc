# B 后端 API 契约（MongoDB / FastAPI）

> 维护人：B。字段、路径、单位、枚举变更必须先通知 A、C 再改。
> 当前状态：第二阶段（MongoDB 业务模块）已完成并通过 31 项自动化测试；
> 第三阶段（模拟数据生成）与第五阶段（业务 API）待推进；
> Vastbase 相关接口等待 A 提供连接信息与 `mes_process_curve_ref`。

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
| 5031 | 503 | Vastbase 未配置/不可用（等待 A） |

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
单次最多 500 条，用于造数脚本，重复执行不会产生重复曲线。

注意：批量接口目前**不自动登记引用**；批量导入后需调用
`POST /api/curve-refs`（或后续补的批量登记）来登记 outbox/引用。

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
| `POST /api/curves/{doc_id}/archive?reason=` | 软删除，默认查询不再返回 |
| `DELETE /api/curves/{doc_id}` | 物理删除；**被引用或无法核验引用时拒绝**，请改用归档 |

删除保护顺序：outbox 存在该文档任务 → 4006；Vastbase 未配置 → 5031；
关系库存在 `mes_process_curve_ref` 记录 → 4006。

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
   ├─ 成功 → outbox DONE
   └─ 失败 → outbox PENDING（退避重试，上限 CURVE_REF_MAX_ATTEMPTS）
              ├─ 重试成功 → DONE
              └─ 超过上限 → FAILED（人工处理）
```

登记采用“先查文档 ID、再查 (bind_id, process_type, step_no)、最后 INSERT/UPDATE”
的幂等写法，兼容 Vastbase 对 `ON CONFLICT` 的支持差异。

## 7. 等待 A 的输入（阻塞项）

1. Vastbase 连接信息：`VASTBASE_HOST/PORT/DATABASE/USER/PASSWORD`（可选 `VASTBASE_SCHEMA`）；
2. 确认 `mes_process_curve_ref` 与 `mes_channel_bind_log` 的最终字段和唯一约束；
3. 确认 `bind_id` 的生成规则与电芯复测流程；
4. 提供 1 颗测试电芯 + 1 条绑定记录，用于联调登记/引用校验/删除保护；
5. 若 A 的审计触发器依赖 `app.user_id`，登录模块就绪后由 B 在事务中设置。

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

### 9.2 生成命令

```powershell
$env:PYTHONPATH = "$PWD\backend"

# dry-run：校验身份、读取启用模板、统计并预览，不写库
.\.venv\Scripts\python.exe scripts\generate_curves.py --identities identities.json --limit 20

# 实际写入（幂等；已存在的业务键跳过）
.\.venv\Scripts\python.exe scripts\generate_curves.py --identities identities.csv --apply

# JSON 输出 / 指定种子
.\.venv\Scripts\python.exe scripts\generate_curves.py --identities identities.jsonl --json
.\.venv\Scripts\python.exe scripts\generate_curves.py --identities identities.json --seed 42 --apply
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

### 9.3 导入与校验

```powershell
# 导入外部曲线 JSON/JSONL（默认 dry-run，--apply 才写入）
.\.venv\Scripts\python.exe scripts\import_curves.py --input curves.jsonl
.\.venv\Scripts\python.exe scripts\import_curves.py --input curves.jsonl --apply

# 只读校验集合（Schema、point_count/duration_s、业务键重复）
.\.venv\Scripts\python.exe scripts\validate_curves.py --batch-no BATCH-001 --limit 5000
```

`import_curves.py` 默认遇到非法文档时整体不写；`--skip-invalid` 可只导入合法部分；
`--overwrite` 才会覆盖同业务键的采样点。`validate_curves.py` 不访问 Vastbase，
双库一致性仍使用 `/api/curve-refs/integrity/{cell_code}`。

### 9.4 当前阻塞

真实造数需要 A 提供身份导出。当前只有测试夹具（`battery_mes_unittest`）验证了
生成/写入/幂等链路，尚未向 `battery_mes` 写入任何曲线。
