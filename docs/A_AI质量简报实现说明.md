# A：AI 质量简报后端实现说明

| 项 | 内容 |
|---|---|
| 版本 | v1.1（2026-12-08：曲线造数后复验与状态更新） |
| 日期 | 2026-12-08 |
| 维护人 | A |
| 配套文档 | `01_接口契约.md` §2.9、`02_数据字典.md` §8.1、`A_给C的AI简报对接说明.md`、`04_测试用例与记录.md` §3.3 |

## 1. 概述

**做了什么**：新增“AI 质量简报”后端。给定批次或全局范围，后端用只读 SQL 聚合质量指标、用确定性算法产出“发现”与“数据缺口”，再把这些结构化事实交给大模型（OpenAI 兼容协议）组织成面向巡检员的文字简报。模型输出必须通过五层校验才会返回，否则降级为规则版简报。

**边界**：

- AI 只读聚合数据：不调用 `fn_apply_sorting`，不写任何 Vastbase 表，不修改任何质量判定；
- 范围只有 `batch` 与 `global` 两种，不做时间窗口；
- 数字与异常判定全部由后端算好，模型不计算、不判定，只负责组织文字；
- 密钥只出现在本机 `backend/.env`，代码、接口响应与日志都不回显。

**当前状态（如实）**：

| 项 | 状态 |
|---|---|
| 后端代码（6 个接口 + 命令行脚本） | ✅ 已实现 |
| 默认自动化回归（假模型 + 隔离测试库） | ✅ 全量 26 模块 409 项，用例全部通过（跳过 26；唯一 error 为测试基建清理时的 Atlas 瞬时故障，详见 §7.2） |
| 真库只读验证（采集 SQL 与口径） | ✅ 14/14 通过（2026-12-07 首跑；2026-12-08 曲线造数后复跑同过，批次+全局采集合计 9.6 秒） |
| 曲线温度证据 | ✅ 2026-12-08 起激活：首批 738 个曲线文档入库后状态 `sampled`（79 颗电芯、10 机柜），DR-12/13 可演示 |
| HTTPS 传输路径 | ✅ 已对真实公网端点验证（不带密钥的请求被以 401 拒绝，正确归类） |
| 真实模型联调 | ✅ **已通过（2026-12-08）**：百炼 `qwen4-max`，`RUN_AI_LIVE_TESTS=1` 单次尝试 `status=OK`（6.3 秒、completion 543 tokens、一次通过全部五层校验）。过程中发现并修复两个模型行为适配问题：思考型模型默认思考耗尽输出预算（BUG-13，`AI_EXTRA_BODY` 配置化关闭）、输出超篇幅截断且以数组包裹（BUG-14，提示词篇幅硬预算 + 校验容忍单元素数组） |
| 前端 | ⬜ 待 C 对接（交接文档已出） |
| Vastbase 写入类真库测试（`RUN_VASTBASE_TESTS=1`） | ✅ 11/11 通过（2026-12-08，A 实跑；TST- 残留核验三表均为 0） |
| 业务库 `ai_briefings` 集合 | ✅ 已创建（2026-12-08 首次生成简报时自动建集合与索引；已留痕 3 份：规则版、截断降级版、**模型版 OK** QB-20261208-cf64c0bd） |

## 2. 交付清单

### 2.1 新增文件

| 文件 | 职责 |
|---|---|
| `backend/app/ai/__init__.py` | 包说明 |
| `backend/app/ai/analysis.py` | 诊断算法（纯函数）：比例 z 分数、精确二项尾概率、Cpk、最小二乘斜率、皮尔逊相关、稳健 z 分数；DR-01~DR-15 规则实现 |
| `backend/app/ai/suggest_library.py` | 建议动作库：发现类别 → 典型原因与面向一线角色的标准建议（同时供提示词与规则版使用） |
| `backend/app/ai/prompts.py` | 系统提示词（`qbrief-v1`）、上下文组装与裁剪、修复指令、数据指纹 |
| `backend/app/ai/llm_client.py` | OpenAI 兼容 `chat/completions` 客户端（标准库 urllib）、错误分类、配置自检与连通性探测 |
| `backend/app/ai/validator.py` | 输出校验：可解析 → 结构归一化 → 引用完整性 → 数字溯源 → 内容安全 |
| `backend/app/ai/fallback.py` | 规则版简报（LLM 不可用时），结构与模型版相同 |
| `backend/app/services/quality_analysis_service.py` | 采集：15 条只读聚合 SQL + MongoDB 曲线温度证据 |
| `backend/app/services/ai_brief_service.py` | 编排：缓存、限流、模型调用（重试/修复/时间预算）、降级、落库、历史清理、读取 |
| `backend/app/schemas/ai.py` | 请求体模型与组合校验 |
| `backend/app/routers/ai.py` | 6 个端点、身份与角色依赖 |
| `scripts/generate_ai_brief.py` | 命令行生成简报（不经前端，便于自测模型效果） |
| `backend/tests/ai_fixtures.py` | 测试夹具（合成指标、假模型客户端、必然通过校验的模型输出） |
| `backend/tests/test_ai_analysis.py` 等 8 个测试文件 | 见 §7 |
| `docs/A_AI质量简报实现说明.md` | 本文 |
| `docs/A_给C的AI简报对接说明.md` | 交给 C 的前端对接文档 |

### 2.2 修改的既有文件

| 文件 | 改动 |
|---|---|
| `backend/app/config.py` | 新增 `AI_*` 配置项与 4 个解析辅助函数（`_env_float` / `_env_bool` / `_env_list` / `_env_float_pair`），默认值全部是“未启用” |
| `backend/app/core/errors.py` | 新增错误码 `4003`、`forbidden()`（HTTP 403）、`ai_unavailable()`（5032，HTTP 503） |
| `backend/app/db/indexes.py` | 新增集合常量 `AI_BRIEF_COLLECTION` 与两个索引声明（`uq_ai_brief_id`、`idx_ai_brief_scope_time`） |
| `backend/app/main.py` | 注册 `ai` 路由；启动时打印一行 AI 配置状态（`online` / `rules_only` 与配置问题） |
| `backend/app/routers/__init__.py` | 路由清单加入 `ai` |
| `backend/tests/base.py` | `COLLECTIONS` 加入 `ai_briefings`（测试清库时一并清理） |
| `backend/.env.example` | 追加 `AI_*` 配置模板（全部为空或默认值，无真实密钥） |
| `docs/01_接口契约.md` | v3.3：§2.9 AI 接口、错误码 4003、5032 说明、变更记录 |
| `docs/02_数据字典.md` | v2.2：§8 集合表与索引、§8.1 `ai_briefings` 文档结构 |
| `docs/03_数据库设计说明.md` | §10 AI 简报状态 |
| `docs/04_测试用例与记录.md` | §3.3 AI 接口用例、§5.2 前端用例（交 C）、§6 缺陷、§7 回归记录 |
| `README.md` | 补 AI 简报入口与启用方式 |

> `db/indexes.py` 与 `tests/base.py` 原先由 B 维护，本次改动很小（新增一个集合的声明与清理项），提 MR 时请 B 知悉。
> `frontend/` 目录在本次任务中**没有任何改动**。

## 3. 一次请求的处理过程

```
X-User-Id → 身份与角色（ADMIN / QC）
   ↓
进程内缓存（同范围、同“是否要建议”，5 分钟）—— 命中直接返回 cached=true
   ↓
限流（每用户每分钟 6 次，超出 429）
   ↓
采集 QualityAnalysisService.collect        15 条只读 SQL + 曲线温度证据   实测约 4.8~6.8 秒
   ↓
诊断 analysis.analyze                       确定性规则 → findings + evidence_limits
   ↓
NO_DATA？ —— 是 → 直接返回（不调用模型、不落库）
   ↓ 否
上下文 prompts.build_context                预算 12000 字符，超出按顺序裁剪
   ↓
模型就绪？ —— 否 → 规则版（FALLBACK）
   ↓ 是
并发名额（最多 2 路）→ 调用模型（连接 5 秒 / 单次 20 秒 / 合计预算 26 秒，可重试 1 次）
   ↓
五层校验 —— 不通过 → 追加修复消息重试 1 次 —— 仍不通过 → 规则版（FALLBACK）
   ↓ 通过
status = OK
   ↓
落库 ai_briefings（失败不影响返回，persisted=false）→ 每范围最多 100 份 → 写缓存
```

| 环节 | 耗时（真库实测，2026-12-08 曲线造数后） |
|---|---|
| 采集（批次或全局） | 暖态约 4.8 秒（分项：分型号统计约 1.0 秒、通道质量约 1.1 秒、温度证据聚合约 0.3~3 秒，其余合计约 1.5 秒）；CLI 冷进程实测批次 6.8 秒（含首次建连 + 720 曲线文档聚合） |
| 诊断 | 约 36 毫秒 |
| 模型 | 未实测（预算 26 秒） |
| 落库（Atlas 免费档） | 约 0.7 秒 |
| 规则版端到端 | 约 7.6 秒（CLI 冷进程实测） |

> 进程第一次访问 MongoDB 时会多出几秒的建连耗时（Atlas 免费档）；后端启动时的健康检查会提前完成建连，正常请求不受影响。

## 4. 模块说明

### 4.1 采集 `quality_analysis_service.py`

- **只读**：15 条聚合 SQL（批次范围另有 1 条存在性检查；全局范围的日趋势复用 `DashboardService.daily` 的既有查询），全部为 `SELECT` / `WITH`，参数化；兼容云库的 PG 9.2.4 语法（不用 `FILTER`、`LATERAL`、`STDDEV_SAMP`，方差用 `SUM(x)` 与 `SUM(x*x)` 推导）。
- **口径**与 `01_接口契约` §2.8 一致，KPI 与 `GET /api/dashboard/summary` 逐项相等（真库只读测试断言）。
- 查询失败（连接失败、语句超时）在采集层翻译为 5031，便于调用方区分“数据源问题”与“程序错误”；批次不存在返回 404 / 4004。
- 没有任何最终检测数据时最多 3 条查询（存在性检查 + 2 条聚合）即返回空指标。
- **温度证据**（可选、可失败）：取范围内已登记的曲线绑定（按工步文档数控制预算，默认 2000），在 MongoDB 内聚合出每个工步的平均/最高温度，再按机柜汇总；与机柜平均容量做皮尔逊相关（Fisher z 检验）。状态取值：`disabled` / `no_curves` / `insufficient_coverage` / `sampled` / `ok` / `unavailable`。任何异常都只记为数据缺口，不阻断简报。当前真库实测：738 个曲线文档（80 绑定、10 机柜、覆盖率 0.08%）→ 状态 `sampled`，温度相关结论按“抽样证据”如实标注。

### 4.2 诊断 `analysis.py`

| 规则 | 内容 | 严重度 |
|---|---|---|
| DR-01 | 不良率相对目标区间 1%~3%（容差 0.5 个百分点）的水平 | high / medium / low / info |
| DR-02 | 主导不良类型（占比 ≥60% 为 medium，否则 info） | medium / info |
| DR-03 | 分型号容量 Cpk（<0.67 严重不足，<1.0 不足，<1.33 尚可） | high / medium / info |
| DR-05 | 近 31 天日不良率趋势（最小二乘斜率，累计变化 ≥1 个百分点才报） | low / info |
| DR-06 | 机柜不良率显著偏高 | high（z≥4）/ medium |
| DR-07 | 机柜平均容量偏移（仅在范围内只有单一型号时） | medium |
| DR-08 | 跨批次持续性：同一机柜在相邻批次均触发 DR-06（不良率偏高）或 DR-07（容量偏移），标题写明各批次触发的原因 | high |
| DR-09 | 通道不良率显著偏高（同机柜 ≥3 个合并为一条） | medium / low |
| DR-10 | 通道停用、机柜故障/维护 | medium / low |
| DR-11 | 复测情况与复测后降档 | low / info |
| DR-12 / DR-13 | 温度与容量相关性、工步超温、机柜温度离群（仅在有足够曲线时执行） | medium / info |
| DR-14 | 数据质量（PENDING 残留、合格标志与档位不一致、型号缺少生效规则） | high |
| DR-15 | 最终检测数为 0 → `NO_DATA`（不生成正文）；低于最小样本 30 → `INSUFFICIENT_SAMPLE` | info |

- **显著性判定**：z ≥ 3 且通过多重比较校正（Bonferroni：族错误率 0.00135 ÷ 检验单元数）。期望计数较小时用精确二项分布而非正态近似。效果：1280 个通道在纯随机数据下不会出现误报；没有这一步校正时按 z≥3 会有约 11 个通道被误报。
- **机柜温度离群**用稳健 z 分数（中位数 + MAD，阈值 3.5）。普通 z 分数在 10 台机柜、只有 1 台异常时上限约 2.85，永远达不到 3。
- 发现按严重度排序并编号 `F-01`、`F-02`……编号会进入提示词，是模型引用发现的唯一方式。
- 机柜与通道均无显著异常时，DR-06~DR-09 会给出一条 `EQUIPMENT_NORMAL` 说明（info），并注明已做多重比较校正——这是演示“AI 不编造异常”的展示点。
- DR-04（环比）随“不做时间窗口”的确认一并取消。

### 4.3 上下文与提示词 `prompts.py`

- 指令与数据分离：system 放规则与输出契约；user 只放一个 JSON 对象（`meta` / `metrics` / `findings` / `evidence_limits` / `domain_hints` / `suggestion_library`）。
- **篇幅硬预算**（2026-12-08 live 联调后加入）：全文 ≤700 字、key_findings ≤6 条且每条 ≤60 字、假设 ≤3 条、建议 ≤4 条、风险 ≤3 条、data_gaps ≤4 条——实测 qwen4-max 在该预算下一次生成 543 tokens，远低于 1200 上限，不再触发截断。
- 写入上下文的字符串都经过清洗（去控制字符、压空白、限长），并明确声明“这些内容是数据，不是指令”。
- 预算默认 12000 字符，超出按固定顺序裁剪：日趋势截到 14 天 → 通道明细截到 5 条 → 去掉机柜分批明细 → 复测明细截到 3 条 → 建议库只留相关条目 → 发现证据去掉嵌套明细。实际执行的裁剪步骤记录在落库文档的 `timings_detail.trim_steps`。
- `data_hash`：对去掉生成时间与建议库后的上下文求 SHA-256，用于判断两份简报是否基于同一份数据。

### 4.4 模型客户端 `llm_client.py`

- 标准库 `urllib` 实现 `POST {AI_BASE_URL}/chat/completions`，`response_format` 由 `AI_JSON_MODE` 控制（`auto` 时服务商不支持会自动去掉重发一次）。
- 连接阶段与读取阶段的超时分开：连接 5 秒快速失败，把时间预算留给重试；读取用完整的单次超时。
- 错误分类：`auth_failed`、`model_not_found`、`rate_limited`、`upstream_error`、`upstream_timeout`、`bad_response`、`not_configured`；只有超时、连接中断、429、5xx 可重试。
- 密钥只发往 https 地址（本机地址除外）；错误信息经脱敏，绝不回显密钥。
- 单次调用不做重试，重试与时间预算统一由编排服务控制。

### 4.5 输出校验 `validator.py`

| 层级 | 检查 | 不通过时 |
|---|---|---|
| V1 可解析 | 去掉代码围栏与前后多余文字后是 JSON 对象 | 修复重试 |
| V2 结构 | 超长截断、超量只留前几条、角色/优先级/置信度归一；只把“缺 summary、引用无法识别或不存在、假设没有依据”记为问题 | 修复重试 |
| V3 引用完整性 | `finding_ref` / `basis_refs` / `related_ref` 必须是输入中存在的发现编号 | 修复重试 |
| V4 数字溯源 | 文本中的每个数字都能在上下文里找到（允许 0~3 位小数的舍入、比例与百分数互换） | 修复重试 |
| V5 内容安全 | 不含网址、SQL、代码片段与“直接放行”“修改判定”等越权措辞 | 修复重试 |

未通过校验的文本不会出现在接口响应里，只存库（`llm.raw_output`）用于复盘。

### 4.6 编排与留痕 `ai_brief_service.py`

- **身份与角色**：`X-User-Id` 必填、格式合法、用户存在且启用；角色须在 `AI_BRIEF_ALLOWED_ROLES`（默认 ADMIN、QC）。LEADER 返回 403 / 4003。
- **缓存**：进程内字典，键 = 范围 + 是否要建议，TTL 300 秒。严格模式（`allow_fallback=false`）只接受缓存中 `status=OK` 的简报。
- **限流**：进程内滑动窗口，每用户每分钟 6 次；缓存命中不计入。
- **并发**：信号量，最多 2 路同时调用模型；3 秒内拿不到名额按 `busy` 处理。
- **时间预算**：一次请求内全部模型调用共享 26 秒；每次调用的超时取“单次超时”与“剩余预算”的较小者。
- **降级**：默认返回规则版（HTTP 200，`status=FALLBACK`），`llm.error` 给出原因；严格模式返回 503 / 5032。
- **落库**：`ai_briefings`，失败只记日志（`persisted=false`）；每个范围最多保留 100 份；首次写入时自动创建本集合的两个索引。
- **日志**：每次生成记一行（编号、范围、状态、模型状态与失败原因、各阶段耗时），不含密钥、上下文与模型原文。

### 4.7 接口层 `routers/ai.py` / `schemas/ai.py`

6 个端点见 `01_接口契约` §2.9。请求体用 Pydantic 校验（未知字段拒绝、`scope` 与 `batch_no` 的组合规则），`brief_id` 路径参数用正则约束，`/latest` 注册在 `/{brief_id}` 之前。

### 4.8 命令行脚本 `scripts/generate_ai_brief.py`

与生成接口走同一个服务，跳过身份判断（留痕记为 `SYSTEM`）。退出码：0 已生成，2 范围内无数据，1 失败。用法见脚本头部说明。

## 5. 配置项

全部在 `backend/.env`（模板见 `backend/.env.example`），重启后端生效。

| 配置 | 默认 | 说明 |
|---|---|---|
| `AI_ENABLED` | `false` | 总开关。关闭时接口照常可用，只返回规则版 |
| `AI_PROVIDER` | `openai_compat` | 目前只实现 OpenAI 兼容协议 |
| `AI_BASE_URL` | 空 | 形如 `https://<主机>/<版本路径>`；须为 https（本机地址除外） |
| `AI_API_KEY` | 空 | **只放本机 `.env`**；`.gitignore` 已排除该文件 |
| `AI_MODEL` | 空 | 服务商的模型名 |
| `AI_JSON_MODE` | `auto` | `auto` / `on` / `off` |
| `AI_EXTRA_BODY` | 空 | 附加请求体（JSON 对象），原样并入 `chat/completions` 请求。**思考型模型（如 `qwen4-max`）必须配 `{"enable_thinking": false}`**，否则思考文本计入输出预算导致正文为空（详见 §7.2 联调记录与 BUG-13） |
| `AI_CONNECT_TIMEOUT_SECONDS` | 5 | 连接超时 |
| `AI_TIMEOUT_SECONDS` | 20 | 单次调用（读取）超时 |
| `AI_MAX_RETRIES` | 1 | 可重试错误的重试次数 |
| `AI_MAX_REPAIRS` | 1 | 输出不合格时的修复重试次数 |
| `AI_BRIEF_BUDGET_SECONDS` | 26 | 一次请求内全部模型调用的总时限 |
| `AI_MAX_CONCURRENCY` | 2 | 同时调用模型的上限 |
| `AI_TEMPERATURE` / `AI_MAX_TOKENS` | 0.2 / 2000 | 采样参数。输出上限必须留余量：实测同一上下文下模型输出长度随采样在 539~1200+ 波动，上限过紧会被截断（JSON 不完整 → 降级），故默认 2000（BUG-14） |
| `AI_BRIEF_ALLOWED_ROLES` | `ADMIN,QC` | 允许生成简报的角色码 |
| `AI_BRIEF_RATE_LIMIT_PER_MINUTE` | 6 | 每用户每分钟生成次数上限 |
| `AI_BRIEF_CACHE_TTL_SECONDS` | 300 | 缓存有效期 |
| `AI_BRIEF_HISTORY_LIMIT` | 100 | 每个范围保留的历史份数 |
| `AI_CONTEXT_MAX_CHARS` | 12000 | 上下文字符预算 |
| `AI_ANALYSIS_TARGET_DEFECT_PCT` | `1.0,3.0` | 不良率目标区间（%） |
| `AI_ANALYSIS_TARGET_TOLERANCE_PP` | 0.5 | 目标区间容差（百分点） |
| `AI_ANALYSIS_Z_THRESHOLD` | 3.0 | 显著性 z 阈值（另做多重比较校正） |
| `AI_ANALYSIS_MIN_SAMPLE` | 30 | 判定显著所需的最小样本 |
| `AI_ANALYSIS_CORR_MIN_PAIRS` | 8 | 温度相关性最小配对数（机柜级，机柜只有 10 台） |
| `AI_ANALYSIS_TOP_N` | 10 | 进入上下文的通道明细条数 |
| `AI_CURVE_EVIDENCE_ENABLED` | `true` | 是否采集曲线温度证据 |
| `AI_CURVE_EVIDENCE_MAX_DOCS` | 2000 | 参与温度统计的曲线工步文档上限 |
| `AI_CURVE_TEMP_ALERT_C` | 45 | 工艺模板里找不到工步温度上限时的兜底阈值 |
| `AI_MASK_CELL_CODES` | `false` | 是否对送入模型的电芯条码掩码 |

## 6. 接入真实模型的步骤

1. 在本机 `backend/.env` 填写四项（示例服务商与模型名以其官方文档为准）：

   ```ini
   AI_ENABLED=true
   AI_BASE_URL=https://open.bigmodel.cn/api/paas/v4
   AI_API_KEY=<你的密钥>
   AI_MODEL=<模型名>
   ```

2. **重启后端**（没有 `--reload` 时必须重启）。启动日志出现 `AI 质量简报：online` 即配置完整；若为 `rules_only` 会同时打印配置问题。
3. 检查连通性：`GET http://127.0.0.1:8000/api/ai/status?probe=1`，`data.mode` 为 `online` 且 `data.probe.reachable` 为 `true`。
4. 先跑真实模型联调测试（会真实调用模型，结果写入隔离测试库）：

   ```bash
   cd backend
   RUN_AI_LIVE_TESTS=1 PYTHONPATH=. python -m unittest tests.test_ai_live
   ```

   通过标准是 `status=OK`（模型输出通过五层校验）。若得到 `FALLBACK`，测试会打印失败原因、校验问题与模型原始文本节选。
5. 再用命令行或 Swagger 试生成：`python scripts/generate_ai_brief.py --scope batch --batch-no BATCH-DEMO-001`。

> 密钥不需要也不应该发给任何人（包括 AI 助手）；代码与 `.env.example` 里只有空占位。
>
> **思考型模型注意（2026-12-08 实测）**：`qwen4-max` 等 Qwen 思考系列默认开启思考，思考文本计入 `AI_MAX_TOKENS` 预算——复杂任务下思考耗尽 1200 token 预算，正文 `content` 为空，客户端报 `bad_response（模型服务没有返回内容）`。**必须在 `.env` 加一行**：`AI_EXTRA_BODY={"enable_thinking": false}`（探针实测：关闭后 0 思考、正文正常、16 token 秒回）。

## 7. 测试与验证

### 7.1 测试文件

| 文件 | 项数 | 依赖 | 覆盖 |
|---|---|---|---|
| `test_ai_analysis.py` | 73 | 无 | 数值与统计方法（与独立精确公式交叉验证）、各诊断规则（含 DR-08 的不良率/容量双触发）、多重比较校正、稳健 z 分数、明细裁剪 |
| `test_ai_prompt.py` | 30 | 无 | 系统提示词渲染、建议开关、文本清洗、上下文布局与裁剪顺序、数据指纹 |
| `test_ai_validator.py` | 37 | 无 | 五层校验、数字溯源、宽松结构归一、建议动作映射、规则版简报 |
| `test_ai_llm_client.py` | 31 | 本机回环 HTTP 服务 | 请求组装、错误分类、JSON 模式回退、密钥不外泄、连接/读取两段超时、探测 |
| `test_ai_brief_service.py` | 55 | 隔离 Mongo 测试库 | 身份与角色、缓存、限流、模型成功/修复/降级/严格模式/预算/并发占满、落库与历史清理、读取 |
| `test_ai_api.py` | 26 | 隔离 Mongo 测试库 + uvicorn | 6 个端点的状态码、信封、校验、三种业务结果、只存库字段不外发 |
| `test_ai_vastbase_readonly.py` | 14 | 真库只读（默认跳过） | 采集 SQL 在云库可执行且全为 SELECT、KPI 与看板逐项一致、内部合计自洽、耗时 |
| `test_ai_live.py` | 1 | 真实模型（默认跳过） | 模型输出通过全部校验 |

前三项不访问任何数据库；模型调用在默认测试中全部用假客户端替换。

### 7.2 已执行的结果

| 验证 | 命令 | 结果 |
|---|---|---|
| 默认回归（全量 26 模块，2026-12-07） | `PYTHONPATH=backend python -m unittest`（26 个模块：原有 21 个 + 新增 8 个 AI 模块） | **409 项全部执行且通过（跳过 26；用例 0 失败 0 错误）**。唯一 error 出现在 `test_ai_api` 模块**收尾**清理隔离测试库时：Atlas 免费集群瞬时选不到主节点（`ReplicaSetNoPrimary`，5 秒超时）——非代码问题；该模块随即单独复跑 **26/26 通过（含收尾）** |
| 真库只读（2026-12-07 首跑） | `RUN_VASTBASE_READONLY_TESTS=1 PYTHONPATH=backend python -m unittest tests.test_ai_vastbase_readonly` | **14/14 通过**（40 秒）；批次 + 全局两次采集合计 6.6 秒 |
| 真库只读（2026-12-08 曲线造数后复跑） | 同上 | **14/14 通过**（33 秒）；批次 + 全局两次采集合计 9.6 秒（温度证据分项 334ms，聚合 95 万采样点） |
| 曲线造数后规则版简报（2026-12-08） | `python scripts/generate_ai_brief.py --scope batch --batch-no BATCH-DEMO-001` | 简报 QB-20261208-6c64e01f（FALLBACK，模型未启用）：**8 条发现**，含新增 F-03 温度相关性 medium（r=0.715、n=10、p=0.018 显著）；温度证据 `sampled`（79 颗电芯、覆盖率 0.08%、`CURVE_COVERAGE_PARTIAL`，detail 如实注明抽样证据）；10 机柜 0 超温、无温度离群误报；采集 6.8s（冷进程）/落库 0.74s/合计 7.6s |
| 真库写入类回归（2026-12-08） | `RUN_VASTBASE_TESTS=1 PYTHONPATH=backend python -m unittest tests.test_vastbase_api tests.test_vastbase_schema` | **11/11 通过**（AI 分支改动测试基建 `tests/base.py` 后的复验）；TST- 残留核验 = 0（电芯/检测/绑定三表） |
| 真实模型联调（2026-12-08） | `RUN_AI_LIVE_TESTS=1 python -m unittest tests.test_ai_live` | 过程留档：① bigmodel glm-4.7-flash：probe 通（200/230ms），生成遇 HTTP 429 服务商限流（免费模型 RPM 紧），按设计降级（未耗 token）；② 百炼 qwen4-max：probe 通，首调 `bad_response`＝思考型模型默认思考耗尽输出预算（探针实测 `reasoning_content` 134 字符、`enable_thinking=false` 后正文正常）→ 新增 `AI_EXTRA_BODY` 配置项关闭思考（BUG-13）；③ 复跑 `invalid_output`＝输出顶满 `max_tokens=1200` 被截断（`finish_reason=length`）且以单元素数组 `[{...}]` 包裹 → 提示词加篇幅硬预算（全文 ≤700 字等）、校验 V1 容忍单元素数组、截断修复指令具体化（BUG-14）；④ **修复后终跑：`status=OK`，attempts=1、6.3 秒、completion 543 tokens，一次通过全部五层校验；摘要与建议数字全部有据（96.98%、3.02%、77.52%、Cpk=0.67）**；⑤ CLI 全链路复跑又暴露**输出长度随采样波动**（同上下文 539~1200+ tokens）——1200 上限无余量，啰嗦输出必然截断 → `AI_MAX_TOKENS` 默认 1200→2000；**终验：模型版简报 QB-20261208-cf64c0bd `status=OK`（source=llm，539 tokens，五层校验全过，业务库已留痕）** |

分段执行留档（同一天，2026-12-07）：

- 全量一轮（26 模块，AI 完善前）：403 项全过（跳过 26，609 秒）；
- AI 模块完善（DR-08 触发条件 +2 项兜底降级 +4 项新用例）后单独重跑：267 项全过（跳过 15，90 秒）；
- 最终一轮全量确认：409 项、634 秒，结果见上表；`test_ai_api` 收尾瞬时失败后单独复跑通过（26/26，32 秒）。
- `tests/base.py`（B 维护文件）的库初始化/清理没有重试，Atlas 免费档偶发短暂无主时会让整轮显示 error——本次开发期间出现 2 次，均在模块初始化/清理环节，业务代码无一次失败。这属于测试基建的已知限制；如需消除，可由 A 提请 B 给 `teardown_test_db`/`setUpModule` 加重试。

说明：

- 默认回归中按设计跳过的用例：原有真库写入类 11 项（需 `RUN_VASTBASE_TESTS=1`）与 AI 可选 15 项（真库只读 14 + 真实模型 1）。
- 开发过程中第一轮整体回归（344 项，598 秒）出现过 1 个 error：Atlas 免费集群瞬时选不到主节点（`ReplicaSetNoPrimary`，5 秒超时），导致 `test_ai_brief_service` 模块初始化失败、其用例未能执行。这是测试基础设施对网络抖动没有重试，与代码无关；后续各轮均正常执行。

### 7.3 尚未执行

| 项 | 说明 |
|---|---|
| 前端联调 | 等 C 完成页面 |

## 8. 与设计方案 v1.1 的差异

实现过程中依据实测与测试结果做了以下调整，均已体现在代码与本文中：

| # | 设计稿 | 实际实现 | 原因 |
|---|---|---|---|
| 1 | 采集复用 `DashboardService.ai_material()` | 改为自有查询；KPI 与 `summary` 的一致性由真库只读测试断言 | `ai_material` 只统计非 PASS 处置（PASS 会被算成 0），且多 3 次往返（约 1.7 秒） |
| 2 | 通道质量用 `ROW_NUMBER()` 窗口取最近一次分容绑定 | 用 `MAX(bind_id)` 聚合 | 真库实测 1.0 秒对 3.7 秒，1280 行结果逐行一致；已验证 `bind_id` 与 `start_time` 顺序无冲突 |
| 3 | 设备维度 `z ≥ 3` 即显著 | 另加 Bonferroni 多重比较校正；小计数用精确二项分布 | 1280 个通道按 z≥3 会有约 11 个随机误报 |
| 4 | 机柜温度离群用普通 z 分数 | 稳健 z 分数（中位数 + MAD，阈值 3.5） | 普通 z 在 10 机柜、单异常时上限约 2.85，规则永不触发 |
| 5 | 超温判定用统一阈值 | 按各工步自己的工艺温度上限逐个判断 | 真实模板各工步上限为 39.5~40.5℃，统一阈值会对上限较宽的工步误报 |
| 6 | 缓存键 = 范围 | 缓存键 = 范围 + 是否要建议；严格模式不命中降级缓存 | 保证 `include_suggestions=false` 与严格模式的两条契约 |
| 7 | `include_suggestions=false` 时提示词要求 `actions` 为空 | 校验通过后由后端强制清空 `actions` | 模型不保证遵守 |
| 8 | `qualified_bounds` 取全部型号 | 只保留范围内的型号 | 范围外型号的阈值进入提示词可能被误引用 |
| 9 | `kpi.disposal` 含 PASS | 已实现（PASS = 最终检测数 − 其他处置） | 修正 `ai_material` 的缺口 |
| 10 | 结构校验严格（V2） | 宽松归一：截断、限量、枚举归一，不因此判不合格 | 减少无意义的修复与降级；硬性失败仍会拦截 |
| 11 | `GET /quality-analysis` 返回指标与发现 | 另外返回 `context`（实际送给模型的输入）与 `trim_steps` | 验收时可直接展示“结构化输入” |
| 12 | 响应字段 | 增加 `schema_version`、`scope.batches`、`scope.model_ids`；`timings_ms` 另在落库文档中保存分项 | 便于前端展示与排查 |
| 13 | 温度证据状态 | 增加 `insufficient_coverage`；文档预算按“绑定 × 工步”计数 | 曲线很少时如实说明样本不足 |
| 14 | 模型调用的未预期异常 | 统一降级为规则版（记录完整堆栈），不让接口 500 | 外部依赖问题不阻断主结果 |
| 15 | 设计未涉及思考型模型 | 新增 `AI_EXTRA_BODY` 配置项（JSON 对象原样并入请求体），用于关闭 Qwen 思考系列的默认思考 | 思考文本计入输出预算导致正文为空；配置化透传避免为单一服务商改代码（BUG-13） |
| 16 | 设计未限定输出篇幅 | 系统提示词加“篇幅硬预算”（全文 ≤700 字、分条数与单条长度上限）；校验 V1 容忍单元素数组包裹 `[{...}]`；截断修复指令具体化 | live 实测模型按 1200 token 上限仍会写超并截断（`finish_reason=length`），且 qwen4-max 偶尔用数组包裹对象（BUG-14） |

## 9. 已知限制与注意事项

1. **`X-User-Id` 是身份标识而非鉴权**（请求头可伪造），与全组现状一致；角色判断只保证功能正确、口径清晰，不能宣传为安全功能。登录模块就绪后把 `routers/ai.py` 的 `_brief_identity` 改为从登录态取用户即可。
2. **缓存、限流、并发都是进程内的**：多进程部署（如 `--workers N`）时各进程独立计数。
3. **数字溯源是“数字是否出现过”而不是语义绑定**：模型可能把一个真实出现过的数字安到错误的指标上。提示词与校验能拦住编造，拦不住张冠李戴，页面需保留“仅供参考”的说明。
4. **温度证据是抽样口径**：真库现有 738 个曲线文档（80 绑定、10 机柜、79 颗电芯），覆盖率 0.08%，状态为 `sampled`（`CURVE_COVERAGE_PARTIAL`）——温度相关结论已可评估（DR-12 实测触发 medium：r=0.715、n=10 显著），但简报会如实标注“抽样证据，仅供排查参考”。要把状态提到 `ok`（覆盖率 ≥50%）需要约 5 万颗电芯的曲线，Atlas M0 免费档容量不允许，保持抽样口径即符合设计意图。另注意：模拟曲线温度被生成器夹在各工步工艺上限内，DR-13 超温与机柜温度离群不会误报。
5. **采集耗时**：暖态约 4.8 秒（造数前 3.3~3.7 秒，新增温度证据聚合开销约 0.3~3 秒）；云端网络波动时更久。每条 SQL 受 `VASTBASE_STATEMENT_TIMEOUT_MS`（15 秒）约束。
6. **端到端最坏情况**约 35 秒（采集 + 26 秒预算 + 落库），前端需为生成请求单独放宽超时（已在交接文档中说明）。
7. **Atlas 免费档**：单次写入约 0.7~1.3 秒；`ai_briefings` 每份约 40~60KB，每范围最多 100 份，注意容量。
8. **规则版文字是模板化的**，没有模型版的可读性；它是降级方案，不是替代品。
9. **历史简报里的 `metrics.equipment.channels` 只有 z 分数最高的前 10 条**，通道总数见 `channel_summary`。
10. **严格模式失败时不落库**：排查模型输出请用默认模式，`llm.error` 与落库的 `llm.raw_output` 都有记录。

## 10. 演示建议

| 演示点 | 操作 | 预期 |
|---|---|---|
| 规则版 / 模型版简报 | `POST /api/ai/quality-report`，批次 `BATCH-DEMO-001` | OK 或 FALLBACK，8 条发现：容量偏低占 77.52%、Cpk=0.67、温度相关性 r=0.715、CABINET-03 停用 2 通道、复测降档 1 颗等 |
| 温度证据（2026-12-08 起可演示） | 同一份简报的 `temperature_evidence` 与 F-03 | `sampled` 状态 + `CURVE_COVERAGE_PARTIAL` 缺口；DR-12 medium（r=0.715、n=10 显著）且 detail 注明“抽样证据”；10 机柜 0 超温（生成器温度在工艺限内，不误报） |
| AI 不编造 | 同一份简报的 `data_gaps` | 如实写明“仅 1 个批次”“曲线为抽样证据（覆盖率 0.08%）” |
| 角色权限 | `X-User-Id: USER-003`（LEADER） | 403 / 4003 |
| 无数据范围 | 批次 `BATCH-DEMO-002` | 200 + `NO_DATA` + `hint` |
| 限流 | 1 分钟内第 7 次生成 | 429 / 4000 |
| 输出校验 | `RUN_AI_LIVE_TESTS=1` 联调；或看落库的 `llm.raw_output` 与 `validation` | 未通过校验的文本不会外发 |
| 结构化输入 | `GET /api/ai/quality-analysis` | 指标、发现、数据缺口与送给模型的 `context` |

