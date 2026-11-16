# B 前后端接口联调说明

| 项 | 内容 |
|---|---|
| 维护人 | B |
| 依据 | 2026-11-12 当前代码实际注册路由与 Service |
| 后端入口 | `backend/app/main.py` 中的 `app` |
| API 前缀 | 除 `/` 外，全部为 `/api` |
| 统一响应 | `{"code": 200, "msg": "success", "data": ...}` |

> 本文件只列当前实际注册的接口。未实现的接口在 §10 明确标注，
> 不用曲线统计接口冒充生产看板/分选明细。

## 1. 启动、Swagger 与 CORS

### 1.1 启动（PowerShell）

```powershell
cd D:\Adatabase\battery-mes-qc
$env:PYTHONPATH = "$PWD\backend"
.\.venv\Scripts\python.exe -m uvicorn app.main:app --reload --host 127.0.0.1 --port 8000
```

- App 对象：`backend/app/main.py:app`
- Swagger：<http://127.0.0.1:8000/docs>
- OpenAPI JSON：<http://127.0.0.1:8000/openapi.json>
- 健康检查：<http://127.0.0.1:8000/api/health>

### 1.2 CORS（`main.py` 实际配置）

允许的来源：

```text
http://localhost:5173
http://127.0.0.1:5173
http://localhost:8080
http://127.0.0.1:8080
```

- `allow_credentials=True`
- `allow_methods=["*"]`
- `allow_headers=["*"]`

结论：Vite 默认 `http://localhost:5173` **允许跨域**；Axios 可设置
`withCredentials: true`（当前后端未使用 Cookie 鉴权，可不设）。
前端也可用 Vite 代理 `/api` 到 `http://127.0.0.1:8000`，两种方式都可。

### 1.3 基础地址

- 直连：`http://127.0.0.1:8000/api`
- Vite 代理：`/api`（`server.proxy["/api"]` -> `http://127.0.0.1:8000`）
- 写接口可选请求头：`X-User-Id: <user_id>`（A 的审计触发器使用，非鉴权）

## 2. 统一响应与错误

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

错误（HTTP 状态与 code 都可能非 200）：

```json
{
  "code": 4009,
  "msg": "业务键已被其他文档占用",
  "data": {},
  "details": {}
}
```

| code | HTTP | 含义 |
|---|---|---|
| 4000 | 400 | 参数/状态不合法 |
| 4001 | 422 | Schema/业务校验失败 |
| 4004 | 404 | 资源不存在 |
| 4006 | 409 | 被引用，禁止删除/修改 |
| 4009 | 409 | 唯一键/业务冲突 |
| 5000 | 500 | 内部错误 |
| 5030 | 503 | MongoDB 不可用 |
| 5031 | 503 | Vastbase 不可用/未配置 |

前端应同时处理 HTTP 状态与响应体 `code`；批量接口 HTTP 202 表示
“部分/全部引用进入 Outbox”，仍带完整成功信封。

## 3. 已注册接口总表

共 47 个 `/api` 路径、63 个方法操作（不含 `/`）。`A` = Vastbase，`B` = MongoDB。

### 3.1 系统

| 方法 | URL | 参数/体 | 返回 | Service |
|---|---|---|---|---|
| GET | `/api/health` | 无 | `data.status/api/mongodb/vastbase/outbox` | 路由内 |
| GET | `/api/health/live` | 无 | `{"status":"alive"}` | 路由内 |
| GET | `/api/health/ready` | 无 | MongoDB 可用 200；否则 5030 | 路由内 |

### 3.2 基础主数据（A）

| 方法 | URL | 参数/体 | 返回 |
|---|---|---|---|
| GET | `/api/models` | `page,page_size` | 型号分页（`base_cell_model` 行） |
| GET | `/api/models/{model_id}` | — | 型号行 |
| POST | `/api/models` | `ModelCreate` | 型号行，201；重复 4009 |
| PUT | `/api/models/{model_id}` | `ModelUpdate` | 型号行 |
| DELETE | `/api/models/{model_id}` | — | `{model_id,deleted}`；被引用 4006 |
| GET | `/api/rules` | `page,page_size,model_id?` | 规则分页 |
| GET | `/api/rules/{rule_id}` | — | 规则行 |
| POST | `/api/rules` | `RuleCreate` | 规则行，201；同型号同档位 4009 |
| PUT | `/api/rules/{rule_id}` | `RuleUpdate` | 规则行 |
| DELETE | `/api/rules/{rule_id}` | — | `{rule_id,deleted}`；被引用 4006 |
| GET | `/api/batches` | `page,page_size` | 批次分页 |
| GET | `/api/batches/{batch_no}` | — | 批次行 |
| POST | `/api/batches` | `BatchCreate` | 批次行，201；重复 4009 |
| PUT | `/api/batches/{batch_no}` | `BatchUpdate` | 批次行 |
| DELETE | `/api/batches/{batch_no}` | — | `{batch_no,deleted}`；有工单 4006 |
| GET | `/api/cabinets` | `page,page_size` | 机柜分页 |
| GET | `/api/channels` | `cabinet_id?,page,page_size` | 通道分页 |

### 3.3 生产流程与质检（A）

| 方法 | URL | 参数/体 | 返回 |
|---|---|---|---|
| GET | `/api/orders` | `batch_no?,order_status?,page,page_size` | 工单分页（含 cell_count/completed_quantity） |
| POST | `/api/orders` | `OrderCreate` | 工单行，201；`order_id=ORDER-<order_no>` |
| POST | `/api/orders/{order_id}/release` | `X-User-Id?` | 更新后的工单行 |
| POST | `/api/orders/{order_id}/start` | `X-User-Id?` | 更新后的工单行 |
| POST | `/api/orders/{order_id}/finish` | `X-User-Id?` | 更新后的工单行 |
| POST | `/api/binds` | `BindCreate` | `{bind_id,cell_code,channel_id,process_type,cell_step,start_time}` |
| POST | `/api/binds/{bind_id}/complete` | — | `{bind_id,cell_code,process_type,start_time,end_time}` |
| GET | `/api/inspections` | `batch_no?,cell_code?,allocated_grade?,is_final?,page,page_size` | 检测/分选明细分页 |
| POST | `/api/inspections` | `InspectionCreate` | `{cell_code,inspection_no,batch_no,resorted_rows,result}` |
| POST | `/api/batches/{batch_no}/sorting` | — | `{batch_no,resorted_rows,grades:[{grade,cnt,pct}]}` |
| GET | `/api/cells` | `batch_no?/current_step?/allocated_grade?` 至少一个，`page,page_size` | 分页电芯列表 |
| GET | `/api/cells/{cell_code}/trace` | — | 电芯全链路追溯 |
| GET | `/api/batches/{batch_no}/quality` | — | 批次质量 KPI（视图行） |

### 3.4 看板（A）

| 方法 | URL | 参数 | 返回 |
|---|---|---|---|
| GET | `/api/dashboard/summary` | `batch_no?` | 全局/批次 KPI + 档位分布 |
| GET | `/api/dashboard/daily` | `limit=60` | `{items:[inspect_date,allocated_grade,qty,qualified_qty,unqualified_qty]}` |
| GET | `/api/dashboard/cabinets` | — | `{items:[cabinet_id,cabinet_code,cabinet_type,total_channels,active_channels,test_times,avg_loads_per_channel]}` |
| GET | `/api/dashboard/defect-list` | `limit=200` | `{items:[cell_code,batch_no,order_no,model_id,inspection_no,actual_capacity,allocated_grade,disposal_action,inspected_time]}` |
| GET | `/api/dashboard/ai-material` | `batch_no?` | `{generated_at,scope,grade_distribution,defect_summary,cabinet_status}` |

### 3.5 曲线（B）

| 方法 | URL | 参数/体 | 返回 |
|---|---|---|---|
| POST | `/api/curves` | `CurveCreate` | 201/200 + `reference_registration` |
| POST | `/api/curves/batch` | `CurveBatchCreate`（含 `register_refs`） | 原批量字段 + `reference_registration`；queued 时 202 |
| GET | `/api/curves` | `cell_code,batch_no,process_type,step_no,bind_id,step_status,include_archived,page,page_size` | 分页概要，不含 points |
| GET | `/api/curves/stats` | `batch_no,process_type?` | 按工序曲线统计 |
| GET | `/api/curves/{doc_id}` | `max_points=2000,include_analysis=false` | 详情/抽稀 |
| GET | `/api/curves/{doc_id}/analysis` | — | 极值/均值/梯形积分 |
| PATCH | `/api/curves/{doc_id}` | `CurveUpdate` | 更新结果 |
| POST | `/api/curves/{doc_id}/archive` | `reason?` | `archived=true` |
| DELETE | `/api/curves/{doc_id}` | — | 被引用 4006；无法核验 5031 |
| GET | `/api/cells/{cell_code}/curves` | `process_type?,include_archived?,include_analysis?` | 电芯全部工步概要 |

### 3.6 工艺模板（B）

| 方法 | URL | 参数/体 |
|---|---|---|
| POST | `/api/templates` | `TemplateCreate` |
| GET | `/api/templates` | `template_code,model_id,process_type,is_active,latest_only,include_steps,page,page_size` |
| GET | `/api/templates/active` | `model_id?,process_type?,template_code?` |
| GET | `/api/templates/{template_code}/versions` | `process_type?,include_steps?` |
| GET | `/api/templates/{template_code}/versions/{version}` | — |
| PATCH | `/api/templates/{template_code}/versions/{version}` | `TemplateMetadataUpdate` |
| PUT | `/api/templates/{template_code}/versions/{version}/activate` | `process_type?` |
| PUT | `/api/templates/{template_code}/versions/{version}/retire` | `process_type?` |

### 3.7 双库联动（B）

| 方法 | URL | 参数/体 | 返回 |
|---|---|---|---|
| POST | `/api/curve-refs` | `{mongo_doc_id,step_name?}` | `registered`（200）/`queued`（202） |
| POST | `/api/curve-refs/batch` | `{mongo_doc_ids:[...]}` ≤500 | 逐条 `registered/queued/error`；queued 时 202 |
| GET | `/api/curve-refs/pending` | `limit,due_only` | `{total,pending_all,failed_all,items}` |
| POST | `/api/curve-refs/retry` | `limit` | `{attempted,succeeded,failed,remaining_pending}` |
| GET | `/api/curve-refs/by-doc/{mongo_doc_id}` | — | `{mongo_doc_id,total,references}` |
| GET | `/api/curve-refs/tasks/{mongo_doc_id}` | — | Outbox 任务或 4004 |
| GET | `/api/curve-refs/integrity/{cell_code}` | — | `{mongo_document_count,vastbase_reference_count,missing_refs,dangling_refs,key_mismatch,consistent}` |

## 4. 请求体 Schema

### 4.1 A 侧

```text
ModelCreate: model_id, model_name, nominal_capacity(Ah), nominal_voltage(V),
             charge_cutoff_voltage(V), discharge_cutoff_volt(V), max_acir_threshold(mΩ)
ModelUpdate: 除 model_id 外均可选
RuleCreate:  rule_id, model_id, grade_name(A/B/C), min_capacity, max_capacity,
             max_acir, max_k_value, priority, is_active, effective_from/to
RuleUpdate:  min_capacity,max_capacity,max_acir,max_k_value,priority,is_active
BatchCreate: batch_no, model_id, planned_quantity, planned_start_time?
BatchUpdate: planned_quantity,batch_status,planned_start_time
OrderCreate: order_no, batch_no, model_id, target_quantity
BindCreate:  cell_code, channel_id, process_type(FORMATION/GRADING)
InspectionCreate: cell_code, actual_capacity, ocv1_voltage, ocv2_voltage,
                  acir_value, calculated_k_val
```

### 4.2 B 侧

曲线、模板、引用登记字段见 `docs/B_API契约.md` §4–§9。
关键：`cell_code,batch_no,bind_id,process_type(FORMATION/GRADING),step_no,
step_name,sampling_interval_ms,units,points[]`；points 字段
`elapsed_s,voltage_v,current_a,temperature_c`。

## 5. 看板统计接口（前端重点）

### 5.1 全局/批次 KPI

`GET /api/dashboard/summary?batch_no=`

| 参数 | 必填 | 说明 |
|---|---|---|
| `batch_no` | 否 | 不传为全局；传不存在的批次返回 404/4004 |

返回 `data`：

```json
{
  "batch_no": "BATCH-DEMO-001",
  "total_cells": 1000,
  "inspected_count": 900,
  "qualified_count": 850,
  "unqualified_count": 50,
  "qualified_rate_pct": 94.44,
  "defect_rate_pct": 5.56,
  "grade_distribution": {"A": 700, "B": 150, "C": 30, "REJECT": 20}
}
```

统计口径：

- `total_cells`：`mes_cell_instance` 数量，**包含未检测电芯**；
- `inspected_count`：`qms_inspection_result` 中 `is_final=TRUE` 的记录数；
- 合格率分母只使用已检测电芯，未检测电芯不算不合格；
- `qualified_count`/`unqualified_count` 来自最终检测的 `is_qualified`；
- 档位分布只统计 A/B/C/REJECT，与 `v_batch_grade_summary` 口径一致；
- 无检测数据时 `inspected_count/rates=0`，不除零；
- PENDING 是分选前临时状态，不进入档位分布；最终检测若仍有 PENDING，
  用 `/api/inspections?allocated_grade=PENDING&is_final=true` 单独暴露；
- 批次筛选与单批次质量接口 `qualified_rate_pct` 使用同一分母口径。

A 的 T1–T7 真库实测（2026-11-13）：A=48111、B=48869、C=670、REJECT=2350，
合格=96980，最终检测=100000，合格率=96.98%，最终检测无 PENDING。
早期截图 B=48870/REJECT=2349 与实测差异 2 行，来自 A 演示复测/改档，已在 A 报告留痕。

### 5.2 其他看板接口

| 指标 | 接口 |
|---|---|
| 日 × 档位产量（趋势） | `GET /api/dashboard/daily?limit=60` |
| 单批次明细 KPI | `GET /api/batches/{batch_no}/quality` |
| 机柜利用率 | `GET /api/dashboard/cabinets` |
| 不良清单 | `GET /api/dashboard/defect-list?limit=200` |
| AI 输入聚合 | `GET /api/dashboard/ai-material?batch_no=` |

### 5.3 响应示例

`GET /api/dashboard/daily?limit=10`

```json
{"code":200,"msg":"success","data":{"items":[
  {"inspect_date":"2026-11-12","allocated_grade":"A",
   "qty":120,"qualified_qty":120,"unqualified_qty":0}
]}}
```

`GET /api/batches/BATCH-DEMO-001/quality`

```json
{"code":200,"msg":"success","data":{
  "batch_no":"BATCH-DEMO-001","model_id":"MODEL-LFP-280A",
  "inspected_count":1000,"grade_a_count":700,"grade_b_count":250,
  "grade_c_count":30,"reject_count":20,"qualified_rate_pct":95.0,
  "avg_capacity_ah":100.2,"avg_acir_mohm":1.5,"avg_k_mv_h":0.02
}}
```

## 6. 分选明细接口（前端重点）

### 6.1 分页明细

`GET /api/inspections`

| 参数 | 必填 | 说明 |
|---|---|---|
| `batch_no` | 否 | `mes_cell_instance.batch_no` |
| `cell_code` | 否 | 电芯条码 |
| `allocated_grade` | 否 | `A/B/C/REJECT/PENDING` |
| `is_final` | 否 | `true/false`；不传为全部 |
| `page` | 否 | 默认 1，≥1 |
| `page_size` | 否 | 默认 20，1–200 |

服务端分页，返回统一分页结构：

```json
{"code":200,"msg":"success","data":{
  "total":1000,"page":1,"page_size":20,"pages":50,
  "items":[{
    "result_id":1001,"cell_code":"FC-BATCH-DEMO-001-000001",
    "batch_no":"BATCH-DEMO-001","order_no":"MO-DEMO-001",
    "model_id":"MODEL-LFP-280A","inspection_no":1,
    "actual_capacity":100.2,"ocv1_voltage":3.30,"ocv2_voltage":3.29,
    "acir_value":1.5,"calculated_k_val":0.2,
    "allocated_grade":"A","is_qualified":true,
    "disposal_action":"PASS","is_final":true,
    "rule_id":"RULE-A","inspected_by":"USER-001",
    "inspected_time":"2026-11-12T10:00:00+08:00"
  }]
}}
```

- 多条件为 AND 组合；
- 数据库 `LIMIT/OFFSET` 分页，不取全量再过滤；
- 不包含 MongoDB 曲线 points；
- 使用现有索引：
  `idx_inspection_cell_time(cell_code, inspected_time DESC)`、
  `idx_inspection_stats(allocated_grade, is_qualified, inspected_time)`、
  `idx_cell_batch_no(batch_no)`、
  `uq_cell_final_inspection(cell_code) WHERE is_final=TRUE`。

### 6.2 其他分选查询

| 需求 | 接口 |
|---|---|
| 电芯列表 + 档位筛选 | `GET /api/cells?batch_no=&allocated_grade=&page=&page_size=` |
| 单电芯全部检测历史 | `GET /api/cells/{cell_code}/trace` |
| 批次档位汇总 | `GET /api/batches/{batch_no}/quality` |
| 不良清单 | `GET /api/dashboard/defect-list` |
| 手动重跑分选 | `POST /api/batches/{batch_no}/sorting` |

### 6.3 工单列表

`GET /api/orders?batch_no=&order_status=&page=&page_size=`

- `order_status`：`CREATED/RELEASED/PROD/DONE`；
- 返回：`order_id,order_no,batch_no,model_id,target_quantity,
  order_status,start_time,finish_time,created_at,cell_count,completed_quantity`；
- **完成数量口径**：数据库没有 `completed_quantity` 原字段；
  `completed_quantity` 按该工单 `current_step='SORTED'` 的电芯数派生；
  `cell_count` 为该工单已建电芯总数；`target_quantity` 为原表计划数量。
- `batch_no` 不存在时返回空分页，不报 404（列表语义）。

### 6.4 参数校验、空数据与字段映射

| 接口 | 参数校验 | 空数据 |
|---|---|---|
| `/api/dashboard/summary` | `batch_no` ≤64；不存在 404/4004 | `total_cells=0`、`inspected_count=0`、rates=0、四档=0 |
| `/api/inspections` | `page≥1`、`page_size 1–200`；grade 只能是 A/B/C/REJECT/PENDING；非法 422/4001 | `total=0, pages=0, items=[]` |
| `/api/orders` | `page≥1`、`page_size 1–200`；status 只能是 CREATED/RELEASED/PROD/DONE；非法 422/4001 | `total=0, pages=0, items=[]`；批次不存在也是空分页 |

前端字段映射建议：

| 页面元素 | 后端字段 |
|---|---|
| 总电芯数卡片 | `total_cells`（含未检测） |
| 已检测数卡片 | `inspected_count` |
| 合格率卡片 | `qualified_rate_pct`（分母为已检测） |
| 不良率卡片 | `defect_rate_pct`（分母为已检测） |
| 档位环形图 | `grade_distribution.A/B/C/REJECT` |
| 分选明细表 | `inspections.items[]`；容量 `actual_capacity`、OCV1 `ocv1_voltage`、OCV2 `ocv2_voltage`、ACIR `acir_value`、K `calculated_k_val` |
| 工单计划量 | `target_quantity` |
| 工单已建电芯 | `cell_count` |
| 工单完成量 | `completed_quantity`（按 SORTED 派生，非原字段） |
| 工单状态标签 | `order_status` |

## 7. 曲线查询与分析（ECharts）

### 7.1 列表

`GET /api/curves?batch_no=BATCH-DEMO-001&cell_code=FC-...&process_type=FORMATION&page=1&page_size=20`

```json
{"code":200,"msg":"success","data":{
  "total":18,"page":1,"page_size":20,"pages":1,
  "items":[{
    "id":"6af5...","mongo_doc_id":"6af5...",
    "cell_code":"FC-...","batch_no":"BATCH-DEMO-001",
    "bind_id":400114,"process_type":"FORMATION",
    "step_no":1,"step_name":"静置预热","step_status":"COMPLETED",
    "sampling_interval_ms":2000,"point_count":256,
    "duration_s":510.0,"is_archived":false,
    "created_at":"2026-11-12T..."
  }]
}}
```

列表不含 `points`。

### 7.2 详情/抽稀

`GET /api/curves/{doc_id}?max_points=2000`

```json
{"code":200,"msg":"success","data":{
  "id":"...","mongo_doc_id":"...","cell_code":"...","batch_no":"...",
  "bind_id":400114,"process_type":"FORMATION","step_no":1,
  "units":{"voltage":"V","current":"A","temperature":"C","elapsed":"s"},
  "points":[{"elapsed_s":0,"voltage_v":3.2,"current_a":5.0,"temperature_c":25.0}],
  "point_count":256,"downsampled":false,"original_point_count":256
}}
```

- `max_points=0`：不抽稀；
- 抽稀时 `downsampled=true`、`stride`、`original_point_count`；
- ECharts：x=`elapsed_s`，y=`voltage_v/current_a/temperature_c`。

### 7.3 电芯工步追溯

`GET /api/cells/{cell_code}/curves?include_analysis=true`

```json
{"code":200,"msg":"success","data":{
  "cell_code":"FC-...","total":18,
  "curves":[{"id":"...","process_type":"FORMATION","step_no":1,
             "bind_id":400114,"point_count":256,
             "analysis":{"point_count":256,"integral":{"net_ah":0.0}}}
  ]}}
```

按 `process_type`、`step_no` 排序；不含 points。

### 7.4 分析

`GET /api/curves/{doc_id}/analysis`

```json
{"code":200,"msg":"success","data":{
  "id":"...","cell_code":"...","process_type":"FORMATION","step_no":1,
  "analysis":{
    "point_count":2971,"duration_s":5940.0,"sampling_interval_avg_ms":2000.0,
    "voltage":{"min_v":3.398,"max_v":3.647,"avg_v":3.52,"min_at_s":0,"max_at_s":5940},
    "current":{"min_a":15.4,"max_a":15.8,"avg_a":15.6},
    "temperature":{"min_c":24.7,"max_c":25.5,"avg_c":25.1,"min_at_s":0,"max_at_s":5940},
    "integral":{"charge_ah":25.7381,"discharge_ah":0.0,"net_ah":25.7381}
  }
}}
```

### 7.5 批次曲线统计

`GET /api/curves/stats?batch_no=BATCH-DEMO-001`

```json
{"code":200,"msg":"success","data":{"batch_no":"BATCH-DEMO-001","process_type":null,
 "stats":[{"process_type":"FORMATION","doc_count":12,"cell_count":3,
           "total_points":12389,"avg_points":1032.4,
           "avg_duration_s":2062.667,"max_duration_s":6090.0}]}}
```

注意：这是 **曲线文档数/采样点数** 统计，不是生产合格率/电芯数量。

## 8. 双库接口示例

### 8.1 单条曲线创建

`POST /api/curves`，成功 201/200，自动登记引用：

```json
{"code":200,"msg":"success","data":{
  "id":"...","mongo_doc_id":"...","created":true,
  "reference_registration":{"status":"registered",
    "reference":{"curve_ref_id":22,"curve_status":"AVAILABLE"}}
}}
```

### 8.2 批量曲线创建

`POST /api/curves/batch`

```json
{"overwrite":false,"register_refs":true,"curves":[...]}
```

返回原 `created/updated/skipped/invalid/errors/items` + `reference_registration`。
存在 queued 时 HTTP 202。

### 8.3 引用登记/补偿

- `POST /api/curve-refs`：单条；
- `POST /api/curve-refs/batch`：≤500 个 ID，逐条结果；
- `GET /api/curve-refs/pending`：Outbox 待办；
- `POST /api/curve-refs/retry`：到期重试；
- `GET /api/curve-refs/integrity/{cell_code}`：双库一致性。

## 9. Axios 调用示例

```js
// src/api/http.js
import axios from "axios";

export const http = axios.create({
  baseURL: import.meta.env.VITE_API_BASE || "http://127.0.0.1:8000/api",
  timeout: 30000,
  withCredentials: true, // CORS 允许；当前无 Cookie 鉴权也可省略
});

http.interceptors.response.use(
  (res) => {
    const body = res.data;
    if (body && body.code !== 200) {
      return Promise.reject(new Error(body.msg || "请求失败"));
    }
    return body.data;
  },
  (err) => {
    const body = err.response?.data;
    return Promise.reject(new Error(body?.msg || err.message));
  }
);
```

```js
// 看板：全局/批次 KPI
const summary = await http.get("/dashboard/summary", {
  params: { batch_no: batchNo }, // 不传 batch_no 为全局
});

// 看板：日×档位
const { items } = await http.get("/dashboard/daily", { params: { limit: 60 } });

// 单批次 KPI
const quality = await http.get(`/batches/${batchNo}/quality`);

// 分选明细（服务端分页）
const inspections = await http.get("/inspections", {
  params: {
    batch_no: batchNo, allocated_grade: "A",
    is_final: true, page: 1, page_size: 20
  },
});

// 工单列表
const orders = await http.get("/orders", {
  params: { batch_no: batchNo, order_status: "DONE", page: 1, page_size: 20 },
});

// 电芯列表（必须带筛选）
const page = await http.get("/cells", {
  params: { batch_no: batchNo, allocated_grade: "A", page: 1, page_size: 20 },
});

// 单电芯检测明细
const trace = await http.get(`/cells/${cellCode}/trace`);

// 曲线列表 + 详情
const curves = await http.get("/curves", { params: { cell_code: cellCode } });
const detail = await http.get(`/curves/${curves.items[0].id}`, {
  params: { max_points: 2000 },
});
```

Vite 代理可选：

```js
// vite.config.js
server: {
  proxy: {
    "/api": { target: "http://127.0.0.1:8000", changeOrigin: true }
  }
}
```

## 10. 已实现 / 部分实现 / 尚未实现

### 已实现

- 基础主数据 CRUD（型号/规则/批次/机柜/通道只读）；
- 工单创建/状态流转/分页列表（`GET /api/orders`）；
- 上架/下机、检测录入（复测）、整批分选；
- 电芯列表（必须筛选）、电芯全链路追溯、批次质量；
- 看板全局/批次 KPI（`/api/dashboard/summary`）、日统计、机柜、不良清单、AI 输入；
- 分选检测明细分页（`GET /api/inspections`）；
- 曲线 CRUD/分页/详情/抽稀/分析/统计/归档；
- 模板版本管理；
- 单条/批量引用登记、Outbox、一致性检查；
- 曲线批量自动登记与 reconcile。

### 部分实现

| 功能 | 现状 |
|---|---|
| 不良筛选 | defect-list 无 batch/grade 过滤 |
| CSV 曲线导入 | import_curves 仅 JSON/JSONL |

### 尚未实现

- AI 质量简报接口 `/api/ai/quality-report` 与 `ai_briefings`；
- 登录/鉴权接口；当前 `X-User-Id` 仅为可选审计标识。

这些接口需要后续开发，前端不能使用虚构路径。

三个新接口的真库只读验证 SQL 见
`docs/B_新增接口真库只读验证清单.md`（尚未执行，需单独授权连接共享真库）。
统计口径已由 A 于 2026-11-12 确认；A 已于 2026-11-13 完成 T1–T7 真库只读验收。
BUG-06（inspections 误用 c.model_id）已由 A 修复为 o.model_id，B 已补静态/opt-in 回归。
