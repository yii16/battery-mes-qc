# A 给 C：AI 质量简报前端对接说明

| 项 | 内容 |
|---|---|
| 版本 | v1.1 |
| 日期 | 2026-12-10 |
| 维护人 | A（后端） |
| 面向 | C（前端） |
| 后端状态 | 6 个接口已实现并通过自动化回归；**真实模型联调已通过（2026-12-08，百炼 qwen4-max）**。A 的联调机上生成接口直接返回模型版（`status=OK`、`narrative.source=llm`）；模型不可用时自动返回规则版（`status=FALLBACK`），前端按同一套结构渲染，无需区分处理 |
| 配套文档 | `01_接口契约.md` §2.9、`A_AI质量简报实现说明.md` |

## 1. 功能一句话

在质量看板里新增一块“AI 质量简报”：选择**批次**或**全局**范围 → 后端聚合指标、跑诊断规则 → 把结构化事实交给大模型组织成文字 → **校验通过才返回**。模型未启用、调用失败或输出不合格时，后端自动返回“规则版简报”，结构完全相同，所以**前端只需要一套渲染逻辑**。

AI 只读聚合数据，**不修改任何质量判定**；页面上请保留“内容仅供参考，不构成质量判定”的说明。

## 2. 接口清单

统一前缀 `/api/ai`，统一信封 `{"code": 200, "msg": "success", "data": ...}`（`http.js` 已自动解包出 `data`）。

| 方法 | 路径 | 用途 | `X-User-Id` | 前端超时建议 |
|---|---|---|---|---|
| POST | `/api/ai/quality-report` | 生成简报（批次 / 全局） | **必填**，且角色须为 ADMIN 或 QC | **单独放宽到 45 秒** |
| GET | `/api/ai/quality-report/latest` | 取某范围最近一份简报，不触发生成 | 可不带 | 默认 30 秒 |
| GET | `/api/ai/quality-report` | 历史简报分页列表 | 可不带 | 默认 |
| GET | `/api/ai/quality-report/{brief_id}` | 取单份历史简报 | 可不带 | 默认 |
| GET | `/api/ai/quality-analysis` | 只返回结构化分析（指标、发现、数据缺口），不调用模型 | 可不带 | 默认 30 秒（约 3~5 秒返回） |
| GET | `/api/ai/status` | 模型配置状态；`probe=1` 时探测模型服务连通性 | 可不带 | 默认 |

> **超时**：`http.js` 的全局超时是 30 秒，而生成接口最坏情况是“采集约 4~10 秒 + 模型时间预算 26 秒 + 落库约 1 秒”。请只对这一个请求单独放宽：
>
> ```js
> http.post('/ai/quality-report', body, { timeout: 45000, headers: { 'X-User-Id': userId } })
> ```

## 3. 生成接口 `POST /api/ai/quality-report`

### 3.1 请求体

```json
{
  "scope": "batch",
  "batch_no": "BATCH-DEMO-001",
  "include_suggestions": true,
  "force_refresh": false,
  "allow_fallback": true
}
```

| 字段 | 类型 | 默认 | 说明 |
|---|---|---|---|
| `scope` | `"batch"` \| `"global"` | 必填 | `batch` = 指定批次；`global` = 全库最终检测聚合 |
| `batch_no` | 字符串 | — | `scope=batch` 时**必填**；`scope=global` 时**不要传**（传了会 422） |
| `include_suggestions` | 布尔 | `true` | `false` 时不需要操作建议，`narrative.actions` 为空数组 |
| `force_refresh` | 布尔 | `false` | 同一范围 5 分钟内重复生成会直接返回已有简报（`cached=true`，瞬间返回）；“重新生成”按钮传 `true` |
| `allow_fallback` | 布尔 | `true` | **前端保持 `true`**。`false` 是严格模式，模型不可用时直接报 503，用于后端自测 |

组合规则（违反返回 422 / 4001）：`scope=batch` 且没有 `batch_no`；`scope=global` 且带了 `batch_no`；出现未定义字段。

### 3.2 响应示例（节选）

取自真库批次 `BATCH-DEMO-001` 的实际输出（2026-12-08 起模型已启用，联调时真实响应为模型版；下例为规则版字段结构，两者结构完全相同）。数组只保留了前几项，省略的部分用注释说明，真实响应里没有注释。

```jsonc
{
  "brief_id": "QB-20261207-1133a8b6",
  "schema_version": 1,
  "status": "FALLBACK",
  "cached": false,
  "persisted": true,
  "scope": {
    "type": "batch",
    "batch_no": "BATCH-DEMO-001",
    "batches": [{ "batch_no": "BATCH-DEMO-001", "inspected_count": 100000 }],
    "model_ids": ["MODEL-LFP-280A"]
  },
  "generated_at": "2026-12-07T21:14:18+08:00",
  "requested_by": "USER-001",
  "data_hash": "sha256:98ffa902…",
  "kpi": {
    "inspected_count": 100000, "qualified_count": 96980, "unqualified_count": 3020,
    "qualified_rate_pct": 96.98, "defect_rate_pct": 3.02, "reject_rate_pct": 2.35,
    "grade_distribution": { "A": 48111, "B": 48869, "C": 670, "REJECT": 2350 },
    "grade_pct": { "A": 48.11, "B": 48.87, "C": 0.67, "REJECT": 2.35 },
    "disposal": { "PASS": 96980, "DOWNGRADE": 670, "SCRAP": 2350, "RETEST": 0 }
  },
  "metrics": {
    "measurement": { "primary_model_id": "MODEL-LFP-280A", "models": [ { "model_id": "MODEL-LFP-280A", "capacity_ah": { "avg": 280.004, "std": 4.003, "min": 263.578, "max": 300.071, "lsl": 272.0, "usl": 290.0, "cpk": 0.67 }, "acir_mohm": { "…": "avg/std/min/max" }, "k_mv_h": { "…": "avg/std/min/max" }, "…": "inspected_count 等" } ] },
    "defect_types": {
      "unqualified_total": 3020,
      "primary": { "CAPACITY_LOW": 2341, "CAPACITY_HIGH": 601, "ACIR_HIGH": 77, "K_HIGH": 1 },
      "primary_pct": { "CAPACITY_LOW": 77.52, "CAPACITY_HIGH": 19.9, "ACIR_HIGH": 2.55, "K_HIGH": 0.03 },
      "multi_label": { "…": "四个维度各有多少颗电芯命中" },
      "by_grade": { "C": { "…": "C 档的不良类型" }, "REJECT": { "…": "报废档的不良类型" } }
    },
    "trend": { "days": 31, "slope_pp_per_day": -0.0068, "daily": [ { "date": "2026-11-10", "qty": 806, "unqualified": 28, "defect_rate_pct": 3.47 } ] },
    "equipment": {
      "cabinet_count": 10,
      "channel_summary": { "channel_count": 1280, "tested_channels": 1280, "anomaly_count": 0 },
      "cabinets": [ { "cabinet_code": "CABINET-03", "run_status": "IDLE", "total_channels": 128, "active_channels": 126, "disabled_rate_pct": 1.56, "tested": 9984, "unqualified": 310, "defect_rate_pct": 3.1, "avg_capacity_ah": 280.025, "z": 0.5, "flagged": false, "by_batch": { "…": "批次范围单批次时为空，全局多批次时每批次一行" } } ],
      "channels": [ { "cabinet_code": "CABINET-10", "channel_index": 60, "tested": 78, "unqualified": 8, "defect_rate_pct": 10.26, "z": 3.73, "flagged": false } ]
    },
    "retest": { "retest_cells": 1, "retest_rate_pct": 0.001, "downgraded_after_retest": 1, "changes": [ { "cell_code": "FC-BATCH-DEMO-001-000001", "first_grade": "A", "final_grade": "REJECT", "final_disposal": "SCRAP", "inspected_at": "2026-11-10T20:32:25+08:00" } ] },
    "temperature_evidence": { "status": "sampled", "curve_binds": 82, "curve_cells": 79, "cells_in_scope": 100000, "coverage_pct": 0.08, "doc_cap_reached": false, "limit_code": "CURVE_COVERAGE_PARTIAL", "detail": "曲线为抽样证据：79/100000 颗电芯有可用曲线（覆盖率 0.08%），温度相关结论仅供排查参考", "correlation": { "n": 10, "coefficient": 0.715, "p_value": 0.017515, "significant": true }, "…": "cabinets（含各机柜 temp_avg_c / over_temp_steps）等" },
    "data_quality": { "pending_rows": 0, "inconsistent_rows": 0, "models_without_qualified_rule": [], "retained_retest_disposal": 0 }
  },
  "findings": [
    { "id": "F-01", "category": "DEFECT_TYPE", "severity": "medium",
      "title": "容量偏低是最主要的不良类型，占不良数的 77.52%（2341/3020）",
      "evidence": { "primary_type": "CAPACITY_LOW", "count": 2341, "share_pct": 77.52 },
      "metric_refs": ["metrics.defect_types.primary"] },
    { "id": "F-02", "category": "CAPABILITY", "severity": "medium",
      "title": "型号 MODEL-LFP-280A 的容量工序能力指数 Cpk=0.67，工艺能力不足", "evidence": { "…": "cpk / lsl / usl 等" }, "metric_refs": ["metrics.measurement.models"] },
    { "id": "F-03", "category": "TEMPERATURE_CORRELATION", "severity": "medium",
      "title": "机柜平均温度与平均容量呈显著正相关（r=0.715，n=10）",
      "evidence": { "coefficient": 0.715, "n": 10, "p_value": 0.017515, "significant": true },
      "metric_refs": ["metrics.temperature_evidence.correlation"] }
  ],
  "evidence_limits": [
    { "code": "SINGLE_BATCH", "detail": "仅 1 个批次有检测数据，无法评估异常的跨批次持续性" },
    { "code": "CURVE_COVERAGE_PARTIAL", "detail": "曲线为抽样证据：79/100000 颗电芯有可用曲线（覆盖率 0.08%），温度相关结论仅供排查参考" }
  ],
  "narrative": {
    "source": "rules",
    "summary": "批次 BATCH-DEMO-001 范围内共 100000 颗电芯完成最终检测，合格率 96.98%，不良率 3.02%（降级 670 颗、报废 2350 颗）。不良率 3.02%，位于目标区间 1%~3% 的上沿。",
    "key_findings": [ { "finding_ref": "F-01", "text": "容量偏低是最主要的不良类型，占不良数的 77.52%（2341/3020）" } ],
    "root_cause_hypotheses": [ { "hypothesis": "可能原因：化成不充分或工步提前截止，活性物质未完全活化", "basis_refs": ["F-01"], "confidence": "low" } ],
    "actions": [ { "priority": "P2", "target_role": "巡检员", "action": "抽查容量偏低电芯所在通道的化成与分容曲线，确认是否有工步提前截止", "related_ref": "F-01" } ],
    "risks": [ "容量偏低是最主要的不良类型，占不良数的 77.52%（2341/3020）" ],
    "data_gaps": [ "仅 1 个批次有检测数据，无法评估异常的跨批次持续性" ]
  },
  "llm": {
    "status": "disabled", "provider": null, "model": null, "prompt_version": "qbrief-v1",
    "temperature": 0.2, "attempts": 0, "latency_ms": 0, "context_chars": 0,
    "usage": { "prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0 },
    "validation": { "passed": false, "unverified_numbers": [], "dangling_refs": [] },
    "error": { "reason": "disabled", "message": "AI_ENABLED=false，当前只生成规则版简报" }
  },
  "timings_ms": { "collect": 3621, "analyze": 31, "llm": 0, "validate": 0, "persist": 1069, "total": 4724 }
}
```

一份完整简报约 18KB（主要是 `metrics`）。如果页面用不到明细，只取 `kpi`、`findings`、`evidence_limits`、`narrative`、`llm`、`timings_ms` 即可。

### 3.3 三种 `status`：先判断它，再渲染

三种结果都是 **HTTP 200 / code 200**，靠 `data.status` 区分：

| `status` | 含义 | `narrative.source` | `llm.status` | 建议展示 |
|---|---|---|---|---|
| `OK` | 模型输出通过全部校验 | `"llm"` | `"ok"` | 标签“AI 生成”+ 模型名 `llm.model` |
| `FALLBACK` | 模型未启用 / 未配置 / 调用失败 / 输出不合格，已用规则版替代 | `"rules"` | `disabled` / `not_configured` / `insecure_endpoint` / `error` | 标签“规则版”，副标题写 `llm.error.message`（可直接展示给用户） |
| `NO_DATA` | 范围内没有最终检测数据 | `null` | `"skipped"` | 只展示 `hint` 文案 + “改用全局范围”按钮；不要进入简报渲染 |

`NO_DATA` 时 `narrative` 是 `null`，`kpi` 里各计数为 0，`persisted=false`，并多出一个 `hint` 字段。

### 3.4 `narrative` 结构（规则版与模型版完全相同）

| 字段 | 类型 | 约束 | 说明 |
|---|---|---|---|
| `summary` | 字符串 | ≤120 字 | 一句话总体评价 |
| `key_findings` | 数组 | 0~5 项 `{finding_ref, text}` | `finding_ref` 一定能对应到 `findings[].id` |
| `root_cause_hypotheses` | 数组 | 0~3 项 `{hypothesis, basis_refs[], confidence}` | **是“假设”不是结论**，请连同“置信度”一起展示；`confidence` 取 `high` / `medium` / `low` |
| `actions` | 数组 | 0~6 项 `{priority, target_role, action, related_ref}` | `priority` 取 `P1` / `P2` / `P3`；`target_role` 取 巡检员 / 设备工程师 / 工艺工程师 / 质检员 / 系统管理员；`related_ref` 可能为 `null` |
| `risks` | 字符串数组 | 0~3 项 | 风险提示 |
| `data_gaps` | 字符串数组 | 0~3 项 | 数据缺口及其影响，**必须展示**，不要隐藏 |

`findings[].severity` 取 `high` / `medium` / `low` / `info`；`category` 是发现类别（如 `DEFECT_TYPE`、`CAPABILITY`、`CABINET`、`CHANNEL_STATUS`、`RETEST`、`TEMPERATURE_CORRELATION`、`DATA_QUALITY`），前端可按 `severity` 配色，不必逐类做文案。

## 4. 身份头与角色（生成接口必填）

- 请求头 `X-User-Id` 的值是 `sys_user.user_id`。真库里现成的演示账号：

| `X-User-Id` | 角色 | 生成简报 |
|---|---|---|
| `USER-001` | ADMIN | ✅ |
| `USER-002` | QC | ✅ |
| `USER-003` | LEADER | ❌ 403 / 4003（用于演示角色权限差异） |

- 目前前端**没有任何地方发送** `X-User-Id`。建议在看板页加一个简单的“当前用户”下拉（上面三个账号），值随生成请求发出；其余 GET 接口不需要。
- 说明：`X-User-Id` 现在是**身份标识而不是鉴权**（登录模块尚未实现，全组一致），不能宣传为安全功能。

## 5. 超时、缓存与并发

- 生成耗时：规则版实测约 4~5 秒；**模型版实测约 12 秒**（采集 5~7 秒 + 模型生成约 6 秒 + 落库约 1 秒，qwen4-max）。后端给全部模型调用的总时间预算是 26 秒（实测未触顶）。**按钮点击后立即置为加载中并禁用**，旁边给一句“正在分析，通常需要几秒到半分钟”。
- 缓存：同一范围、同样的“是否要建议”选项，5 分钟内重复请求直接返回上一份（`cached=true`）。需要强制重新生成时传 `force_refresh: true`。
- 限流：每个用户每分钟最多 6 次生成（缓存命中不计入）。超出的请求返回 **429 / 4000**，`msg` 为“简报生成过于频繁（每分钟最多 6 次），请稍后再试”，直接用 `err.message` 提示即可。
- `timings_ms` 可以在页脚展示“采集 3.6 秒 / 模型 6.4 秒 / 合计 10 秒”，验收时很直观。

## 6. 读取接口

**取最近一份（页面初始化用，不会触发生成）**

```
GET /api/ai/quality-report/latest?scope=batch&batch_no=BATCH-DEMO-001
GET /api/ai/quality-report/latest            （scope 缺省为 global）
```

返回结构与生成接口相同（`cached=false`、`persisted=true`）。该范围从未生成过时返回 **404 / 4004**（`msg`：“该范围尚未生成过简报”）——这是正常情况，页面显示“尚未生成”的空状态即可。

**历史列表**

```
GET /api/ai/quality-report?batch_no=BATCH-DEMO-001&page=1&page_size=20
```

```json
{
  "total": 1, "page": 1, "page_size": 20, "pages": 1,
  "items": [
    {
      "brief_id": "QB-20261207-1133a8b6",
      "scope": { "type": "batch", "batch_no": "BATCH-DEMO-001", "…": "batches / model_ids" },
      "status": "FALLBACK",
      "generated_at": "2026-12-07T21:14:18+08:00",
      "requested_by": "USER-001",
      "llm": { "status": "disabled", "model": null },
      "summary": "批次 BATCH-DEMO-001 范围内共 100000 颗电芯完成最终检测……"
    }
  ]
}
```

最新在前；`page_size` 上限 100；`batch_no` 可选（不传则列出所有范围）。每个范围最多保留 100 份历史。

**取单份**：`GET /api/ai/quality-report/QB-20261207-1133a8b6`（编号必须符合 `QB-YYYYMMDD-8 位十六进制`，否则 422）。

**只看结构化分析（不调用模型）**

```
GET /api/ai/quality-analysis?scope=batch&batch_no=BATCH-DEMO-001
```

返回 `{generated_at, scope, status, kpi, metrics, findings, evidence_limits, data_hash, context, context_chars, trim_steps, timings_ms}`。`context` 是实际送给模型的输入（调试用，页面可不展示）。用途：做一个“查看诊断依据”的折叠面板，或者在模型未启用时渲染“指标事实卡”。

## 7. 状态接口 `GET /api/ai/status`

```json
{
  "enabled": false, "configured": false, "mode": "rules_only",
  "provider": "openai_compat", "base_url_host": null, "model": null,
  "json_mode": "auto", "timeout_seconds": 20.0, "budget_seconds": 26.0,
  "allowed_roles": ["ADMIN", "QC"], "problems": []
}
```

- `mode`：`online` = 模型可用；`rules_only` = 只会返回规则版。页面可据此决定是否显示“AI 生成”字样。
- `problems`：配置问题列表（中英文混排的可读文案），没有则为空数组。
- **不包含密钥**，可以放心展示。`probe=1` 会额外对模型服务发一次探测（`data.probe.reachable / http_status / latency_ms`），用于验收演示，平时不要带。

## 8. 错误提示对照

`http.js` 的拦截器在失败时只保留 `msg`（丢弃 `details`），所以**直接用 `err.message` 提示即可**，文案已经是面向用户的。

| 场景 | HTTP | code | `msg`（可直接展示） | 前端处理 |
|---|---|---|---|---|
| 没带或带了无效的 `X-User-Id` | 400 | 4000 | 缺少或无效的 X-User-Id 请求头 | 提示“请先选择当前用户” |
| 用户不存在或已停用 | 400 | 4000 | X-User-Id 对应的用户不存在或已停用：USER-XXXX | 检查账号 |
| 角色不允许（LEADER） | 403 | 4003 | 当前角色无权生成 AI 质量简报 | 提示无权限，保留只读内容 |
| 请求体不合法 | 422 | 4001 | 请求参数校验失败 | 属于前端联调问题，修正请求 |
| 批次不存在 | 404 | 4004 | 批次不存在：BATCH-XXXX | 检查批次号 |
| 该范围从未生成过（仅 `latest`） | 404 | 4004 | 该范围尚未生成过简报 | 显示空状态，不是错误 |
| 触发限流 | 429 | 4000 | 简报生成过于频繁（每分钟最多 6 次），请稍后再试 | 提示稍后再试 |
| 模型服务异常且 `allow_fallback=false` | 503 | 5032 | AI 服务不可用：…… | 前端保持 `allow_fallback=true` 就不会遇到 |
| 数据库不可用 | 503 | 5030 / 5031 | MongoDB / Vastbase 暂时不可用 | 提示稍后重试 |

## 9. 建议的页面与交互

位置建议放在现有看板页（`App.vue` 的 dashboard 标签）下方新增一个卡片“AI 质量简报”，也可以做成独立标签页。

```
┌─ AI 质量简报 ──────────────────────────────── [规则版]  2026-12-07 21:14 ─┐
│ 范围： (●) 批次 [BATCH-DEMO-001 ▾]  ( ) 全局      当前用户 [USER-001 ▾]     │
│ [生成简报]  [重新生成]                    内容仅供参考，不构成质量判定      │
├──────────────────────────────────────────────────────────────────────────┤
│ 总体评价：批次 … 共 100000 颗电芯 … 不良率 3.02% …                         │
│ 关键发现   ●中 容量偏低是最主要的不良类型，占不良数的 77.52%   F-01        │
│            ●中 型号 … Cpk=0.67，工艺能力不足                     F-02        │
│            ●中 机柜平均温度与平均容量呈显著正相关（r=0.715…）    F-03        │
│ 可能原因（假设）  ▸ 化成不充分…                    置信度：低  依据 F-01   │
│ 操作建议   P2 → 巡检员    抽查容量偏低电芯所在通道的曲线       F-01        │
│            P2 → 工艺工程师 核对静置时长与分容截止电压           F-01        │
│ 风险提示   ▸ …                                                           │
│ 数据缺口   ▸ 仅 1 个批次有检测数据，无法评估异常的跨批次持续性             │
│            ▸ 曲线为抽样证据（覆盖率 0.08%），温度相关结论仅供排查参考      │
├──────────────────────────────────────────────────────────────────────────┤
│ 耗时：采集 3.6 秒 · 模型 0 秒 · 合计 4.7 秒   历史简报 ▾                   │
└──────────────────────────────────────────────────────────────────────────┘
```

交互流程：

1. 进入页面 → `GET /quality-report/latest`：有则渲染，404 则显示空状态。
2. 点击“生成简报” → `POST /quality-report`（带 `X-User-Id`），按钮进入加载态。
3. 返回后先判断 `status`：`NO_DATA` → 只显示 `hint`；其余 → 渲染简报，并按 `status` 与 `llm.error.message` 显示标签。
4. “重新生成” → 同样的请求体加 `force_refresh: true`。
5. “历史简报” → `GET /quality-report?batch_no=…`，点某一条 → `GET /quality-report/{brief_id}`。

验收演示可以用到的场景：

| 想演示什么 | 怎么做 |
|---|---|
| 正常生成 | 批次 `BATCH-DEMO-001`，用户 `USER-001` |
| 角色权限差异 | 用户选 `USER-003`（LEADER）→ 403 |
| 无数据范围 | 批次 `BATCH-DEMO-002`（只有主数据，没有检测明细）→ `NO_DATA` + `hint` |
| 缓存 | 5 分钟内连点两次“生成” → 第二次瞬间返回且 `cached=true` |
| 限流 | 1 分钟内用“重新生成”点第 7 次 → 429 |
| 规则版 / AI 版切换 | A 配置模型密钥并重启后端后，`GET /status` 的 `mode` 变为 `online` |

## 10. 联调步骤

```bash
# 后端启动后（项目根目录，PYTHONPATH=backend）
# ① 配置状态
curl "http://127.0.0.1:8000/api/ai/status"

# ② 生成（批次）
curl -X POST "http://127.0.0.1:8000/api/ai/quality-report" \
  -H "Content-Type: application/json" -H "X-User-Id: USER-001" \
  -d '{"scope":"batch","batch_no":"BATCH-DEMO-001"}'

# ③ 角色不允许
curl -i -X POST "http://127.0.0.1:8000/api/ai/quality-report" \
  -H "Content-Type: application/json" -H "X-User-Id: USER-003" \
  -d '{"scope":"global"}'

# ④ 无数据
curl -X POST "http://127.0.0.1:8000/api/ai/quality-report" \
  -H "Content-Type: application/json" -H "X-User-Id: USER-001" \
  -d '{"scope":"batch","batch_no":"BATCH-DEMO-002"}'

# ⑤ 最近一份 / 历史 / 结构化分析
curl "http://127.0.0.1:8000/api/ai/quality-report/latest?scope=batch&batch_no=BATCH-DEMO-001"
curl "http://127.0.0.1:8000/api/ai/quality-report?page=1&page_size=20"
curl "http://127.0.0.1:8000/api/ai/quality-analysis?scope=batch&batch_no=BATCH-DEMO-001"
```

Swagger（`/docs`）里标签为“AI 质量简报”的 6 个接口也可以直接调试。

## 11. 注意事项

- **不要在前端重新计算任何比率或分档**。页面上的数字一律取接口字段；`kpi` 与现有 `GET /api/dashboard/summary` 同口径（合格 = A/B，不良 = C + REJECT，分母 = 最终检测数）。
- **不要展示或依赖**接口里没有的字段。模型原始文本、送给模型的输入上下文只存库，不会通过接口返回。
- `root_cause_hypotheses` 展示时保留“假设”“置信度”字样；`actions` 是建议，不是工单。
- 简报里的电芯条码默认不掩码；如需掩码由后端配置（`AI_MASK_CELL_CODES=true`），前端不用处理。
- 所有时间为北京时间 ISO 字符串（`+08:00`），直接展示或用 `dayjs` 格式化即可。
- 批量刷新页面不会拖垮后端：生成接口有每分钟限流与并发上限，但**不要在页面加载时自动调用生成接口**，初始化只用 `latest`。

## 12. 待确认 / 可调整项

以下几项后端都可以快速改，联调时请把意见反馈给 A：

1. `target_role` 的五个角色名是否够用；
2. `data_gaps`、`risks` 的条数上限（目前各 3 条）是否满足展示需要；
3. 历史列表每条摘要的字段是否齐全（当前：编号、范围、状态、时间、请求人、模型、总体评价）；
4. 是否需要“导出简报”接口（当前没有，可基于单份查询结果在前端导出）。
