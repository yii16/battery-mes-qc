# B 最终验收总报告（2026-11-14）

> 执行人：B  
> 范围：B 侧后端、双库联动、脚本、测试、前端构建检查、文档同步  
> 安全边界：未修改 `.env`，未删除验收数据，未执行共享 Vastbase 写入，未执行 10 万级造数，未提交 Git/推送/PR，未切换分支。

## 1. 项目总体状态

| 模块 | 状态 |
|---|---|
| A：Vastbase 核心业务 | ✅ 已合入 dev；T1–T7 真库只读验收通过（A 报告） |
| B：MongoDB / FastAPI / 批量登记 / 造数 | ✅ 已合入 dev；B 侧 131 项测试通过 |
| C：Vue3 前端 | ✅ 已合入 dev；真实数据接入；构建通过 |
| 三个新增查询接口 | ✅ A 真库验收通过（BUG-06 已修复） |
| 完整 R3 回归 | ✅ **142/142 全部通过**（A 报告，310.9s，`RUN_VASTBASE_TESTS=1`，含 A 8 项写入 + B 131 + Schema 3）；B 默认回归曾 142 项 OK (skipped=11) |
| 100k 曲线造数 | ⏳ 仅准备方案，未执行 |
| AI / 登录鉴权 | ⏳ 未开始 |

## 2. Git 状态

- 当前分支：`dev-xuebingrui`
- HEAD：`30abc49`（`origin/dev` 同步；R3 回归 BUG-08 修复已合入）
- 工作区：**本轮文档复查后可能有未提交修改**（尚未 commit/push）
- 本轮修改未提交、未推送、未创建 PR
- 未切换分支、未 reset/clean

本轮修改：

```text
backend/tests/test_business_query_service.py        +1 BUG-06 静态回归
backend/tests/test_vastbase_schema.py               新增 opt-in Schema 只读测试
docs/B_API契约.md
docs/B_验收记录.md
docs/B_新增接口真库只读验证清单.md
docs/B_双数据库联动测试记录.md
docs/B_前后端接口联调说明.md
frontend/package.json / package-lock.json          补 axios 依赖
```

## 3. B 侧代码审查

结论：未发现新的、会阻断验收的 B 侧代码 BUG；A 发现的 BUG-06 已在 dev 修复。

重点复核：

- 单条曲线创建仍自动登记，未改动；
- 批量 `bulk_upsert.items` 与 `BatchReferenceService` 未发现重复登记/覆盖业务键问题；
- 分块事务失败会回滚并转 Outbox；4xxx 不进入 Outbox；
- reconcile 默认只读，`--apply` 才补偿；
- 删除保护、归档、曲线详情/抽稀、分析、批次统计逻辑未回归；
- API 参数校验、统一信封、错误码保持原契约；
- Mongo/Vastbase 连接异常均有 5030/5031 或 Outbox 路径。

真实缺陷记录（均由 A 在真库验收中修复）：

- **BUG-06**：`GET /api/inspections` 使用 `c.model_id`，但 `mes_cell_instance` 无该列；A 已改为 `o.model_id`，B 已补静态/opt-in 回归。
- **BUG-08**：`GET /api/cells` SQL 字符串末尾少空格（`disposal_actionFROM`），真库 500；A 已补空格修复。B 的静态测试无法覆盖此类拼接笔误，需真库 GET 巡检兜底。

## 4. 文档同步

已把 A 的 T1–T7 真库结果写入 B 文档，并明确数据来源为 A，不冒充 B 真库测试：

- `docs/B_验收记录.md`：补 A 实测数字、BUG-06、18/22 差异；
- `docs/B_API契约.md`：补 A 真库通过、BUG-06、实际数字；
- `docs/B_新增接口真库只读验证清单.md`：状态改为 A 已执行通过，新增 T1–T7 结果表；
- `docs/B_双数据库联动测试记录.md`：补 18/22 只读核对；
- `docs/B_前后端接口联调说明.md`：更新 A 实测数字和 BUG-06。

Fake 测试、静态测试、A 真库测试分别标注，没有把 skip 写成 PASS。

## 5. 18 条与 22 条引用差异（已查明）

2026-11-14 只读核对：

```text
MongoDB battery_mes：
  曲线总数 22
  归档 1
  基准电芯 FC-BATCH-DEMO-001-000007 = 18 条

Vastbase db10：
  mes_process_curve_ref 全表 22 条
  bind_id 400114/400149（基准）18 条
  T07/T12/T13/T15 引用 curve_ref_id=19/20/21/22
  Outbox PENDING=0 FAILED=0 DONE=1
```

结论：

- 不是不同数据库实例；
- 不是测试数据被重置；
- **18 是基准绑定子集，22 是包含 T07/T12/T13/T15 测试引用的全量**；
- A 的 T7 报告写作“引用表 18”未注明过滤范围，建议 A 在报告中补一句“基准绑定子集”；
- 不需要 B 清理或改写任何数据。

## 6. MongoDB 连接状态

当前健康检查：

```text
status: connected
database: battery_mes
latency_ms: ~1.7s
```

全量回归第一次使用默认 5s 选主超时，遇到：

```text
pymongo.errors.ServerSelectionTimeoutError:
No replica set members match selector "Primary()"
```

这是 Atlas 副本集短暂无 Primary/网络抖动，不是代码错误。用
`MONGODB_SERVER_SELECTION_TIMEOUT_MS=15000`、`MONGODB_CONNECT_TIMEOUT_MS=15000`
重跑后通过。

最小修复建议：

- 运行测试/批处理时显式提高选主超时（无需修改 `.env`）；
- 如长期频繁出现，检查网络代理、Atlas 主节点健康状态；
- 不要把 Atlas 白名单改成 `0.0.0.0/0`；
- 不在日志中输出 URI/密码。

## 7. 测试结果

### 7.1 B 侧默认测试

```text
环境：MONGODB_SERVER_SELECTION_TIMEOUT_MS=15000
命令：python -m unittest discover -s backend/tests -t backend
结果：Ran 142 tests in 250.004s
      OK (skipped=11)
测试库：battery_mes_unittest_<uuid>（自动创建/删除）
```

- B 侧 131 项通过；
- A 的 11 项 opt-in 测试默认 skip：
  - `test_vastbase_api.py` 8 项（含写 TST- 数据，未运行）；
  - `test_vastbase_schema.py` 3 项（只读 Schema，默认 skip）。
- 未访问共享 Vastbase（默认运行）；
- 未写入共享业务库。

### 7.2 BUG-06 opt-in Schema 测试

在明确只读的前提下执行：

```text
RUN_VASTBASE_TESTS=1 python -m unittest tests.test_vastbase_schema
Ran 3 tests
OK
```

3 项：

- `information_schema.columns` 确认 `mes_cell_instance` 无 `model_id`、
  `mes_production_order` 有 `model_id`；
- 真实 `list_inspections(1,1)` 只读 SELECT 可执行；
- 5 个关键索引存在。

### 7.3 状态分类

| 类别 | 结果 |
|---|---|
| PASS | **R3 142/142**（A 报告）；R4 opt-in 11/11；B 默认 131 项；前端 build |
| FAIL | 无代码失败；默认 5s 超时的历史尝试曾因 Atlas 无 Primary 失败（环境，已用 15s 重试通过） |
| SKIP | 默认运行时 A 的 11 项 opt-in（8 写入 + 3 只读 Schema） |
| BLOCKED | 无（R3 已由 A 执行并闭环）；100k 性能/AI 仍未开始 |

## 8. BUG-06 防回归

新增：

1. 静态测试 `test_inspections_uses_order_model_id`：
   - 捕获 inspections 列表 SQL；
   - 断言含 `o.model_id`、不含 `c.model_id`。
2. `backend/tests/test_vastbase_schema.py`（opt-in，只读）：
   - 查询 `information_schema.columns`；
   - 执行一次 `LIMIT 1` SELECT；
   - 校验 5 个索引。

结果：静态测试随 B 131 项通过；opt-in 3 项在授权后实际执行通过。

## 9. 前端检查

- `npm ci` 成功（39 packages）；
- 构建首次失败：`src/api/http.js` 引用 `axios`，但 `package.json` 未声明；
- 最小修复：`frontend/package.json` / lock 增加 `axios ^1.21.1`；
- `npm run build` 通过，产物：
  - JS 1.25MB（gzip 421KB）
  - CSS 8.56KB
  - 警告：chunk >500KB；建议 C 后续做路由/图表懒加载；
- `package.json` 无 `test`/`lint` 脚本，未执行；
- Axios baseURL `http://127.0.0.1:8000/api`，CORS 允许 5173；
- 图表在重新渲染前 dispose、卸载时 dispose，生命周期正常；
- 发现 C 侧展示问题（未修改页面）：
  - `totalOutput` 使用 `summary.inspected_count`，不是 `total_cells`；
    如果卡片语义是“总电芯”，应改用 `total_cells`；
  - 容量显示为 `actual_capacity*1000` mAh，需标注单位；
  - 筛选/分页请求失败时只记录 console，页面缺少统一错误提示。

## 10. API 契约检查

实际注册：47 个 `/api` 唯一路径、63 个方法操作。

重点核对通过：

- `/api/dashboard/summary`：字段/404/空数据/A/B/C/REJECT；
- `/api/inspections`：筛选/分页/排序/无 points/404 变空分页/422；
- `/api/orders`：completed_quantity=SORTED；空分页；
- `/api/curves`、`/api/curves/batch`、`/api/curve-refs`、`/batch`、
  `/pending`、`/retry`、`/api/cells/{code}/trace`：契约未发现偏差。
- BUG-06 修复后 inspections 使用 `o.model_id`。

未发现文档虚构接口；B 文档已同步。

## 11. 100k 曲线性能测试准备（未执行）

100k 曲线 ≠ 100k 电芯：

- 若每电芯 FORMATION 10 + GRADING 8 = 18 个工步文档，
  100k 电芯约 **180 万曲线文档**；
- 100k 曲线文档约覆盖 **5,556 颗电芯**（按 18 工步/电芯）。

建议测试方案：

1. **隔离环境**：独立 MongoDB 测试库 `battery_mes_perf_<runid>`；
   Vastbase 使用独立 schema/测试批次（需 A 提供隔离能力），不使用共享验收批次；
2. **数据规模**：
   - 阶段 1：10k 曲线文档（约 556 电芯）；
   - 阶段 2：100k 曲线文档（约 5,556 电芯）；
   - 不直接生成 180 万文档；如必须，先评估 Atlas 配额/存储；
3. **采样点**：每文档 300–2000 点，抽稀参数 `max_points` 验证；
4. **批量登记**：每 100 条一个事务；记录 generated/registered/queued/errors；
5. **故障场景**：Vastbase 端口不可用、超时、进程中途终止、Outbox 重试；
6. **查询指标**：
   - 分页列表 p50/p95、总数查询；
   - 详情默认 2000 点/抽稀；
   - analysis 聚合耗时；
   - batch stats；
7. **资源**：MongoDB 存储增量、索引大小、内存、Atlas 连接数；
8. **清理**：只删除本次 `runid` 的测试库/测试批次；不触碰正式数据；
9. **回滚**：先 drop 测试 Mongo 库；Vastbase 引用按 runid 批次清理（需 A 执行/授权）；
10. **前置**：100k 造数前先跑 10k 规模、确认索引与 Outbox 退避。

## 12. AI 与权限遗留设计

### AI 质量简报

现有输入：`GET /api/dashboard/ai-material?batch_no=`
返回 `grade_distribution / defect_summary / cabinet_status`。

建议 `POST /api/ai/quality-report`：

```json
{
  "batch_no": "BATCH-DEMO-001",
  "scope": "batch",
  "include_suggestions": true
}
```

返回：

```json
{
  "generated_at": "...",
  "scope": "BATCH-DEMO-001",
  "summary": "批次质量总体描述",
  "grade_distribution": {...},
  "risks": ["..."],
  "suggestions": ["..."],
  "model": "...",
  "disclaimer": "AI 仅输出建议，不修改正式分选结果"
}
```

配置通过环境变量（`AI_PROVIDER`、`AI_MODEL`、`AI_API_KEY`），本轮不接入付费模型。

### 权限

现有 `sys_role`：ADMIN / LEADER / QC；`X-User-Id` 仅用于审计触发器，
不是鉴权。最小方案：

1. 登录接口签发 Token；
2. 依赖注入解析用户/角色；
3. 写接口按角色限制（ADMIN/LEADER 可写规则，QC 可录检测）；
4. 审计使用真实 user_id；
5. 未登录只读接口可保持开放或按课程要求收紧。

本轮不实现用户体系。

## 13. 未完成与下一步

| 优先级 | 事项 | 责任 |
|---|---|---|
| P0 | A 报告中注明“引用表 18”为基准子集；B 文档已注明 | A |
| P0 | R3 联合回归已完成：142/142（A 报告）；保留证据 | A+B |
| P1 | C 修正 `totalOutput` 字段语义、容量单位标注、错误提示 | C |
| P1 | C 最终页面回归、大量数据抽稀体验 | C |
| P1 | B 将本轮文档复查修改提交并推送（等待确认） | B |
| P2 | 100k 曲线分阶段性能测试（隔离环境） | B/A |
| P2 | AI 质量简报、登录/RBAC | B/A |
| P2 | 前端 bundle 1.25MB 优化 | C |

**结论**：核心系统已具备验收条件；A 真库 T1–T7 通过，R3 142/142 全量通过，前端构建通过。剩余是 C 侧字段语义/错误态小修、100k 性能测试与 AI/RBAC 后续阶段。
