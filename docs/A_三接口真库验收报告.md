# A 验收报告：三查询接口真库只读验收（T1~T7）

| 项 | 内容 |
|---|---|
| 报告版本 | v1.0 |
| 验收日期 | 2026-11-13 |
| 验收人 | A（Vastbase / 核心业务后端） |
| 验收对象 | GET /api/dashboard/summary、GET /api/inspections、GET /api/orders（B 第五阶段实现，已合入 dev） |
| 验收依据 | docs/B_新增接口真库只读验证清单.md（B 编写，A 按清单逐条执行） |
| 执行方式 | 只读验收：仅执行 SELECT / EXPLAIN，零写操作；服务层直调 + FastAPI HTTP（端口 8001 临时实例，验收后已清理）双通道 |
| 执行环境 | 云端 db10（Vastbase G100，兼容 PostgreSQL 9.2.4）；客户端 conda battery-mes（Python 3.9 + psycopg2/urllib） |
| 结论 | **通过（T1~T7 全部执行；发现 1 个真库缺陷 BUG-06，已当场修复并复验）** |

## 0. 授权与边界

按 B 清单约定：本轮只执行 SELECT / EXPLAIN，不执行 INSERT / UPDATE / DELETE / DDL；
不修改 A 侧 DDL 与数据字典；order_status 索引本轮不新增。执行前后各表行数复核一致
（电芯 100000 / 检测 100001 / 引用表 18），确认零数据污染（T7）。

## 1. T1 兼容性复核（A 独立复审）— 通过

B 的静态审查结论复核属实。新增 SQL 仅使用 PG 9.2 已支持能力
（INNER/LEFT JOIN、COUNT、SUM(CASE WHEN)、COALESCE、GROUP BY/ORDER BY、
参数化 LIMIT/OFFSET），未使用 ON CONFLICT、FILTER (WHERE)、LATERAL、窗口函数
等云端实例（PG 9.2.4 兼容内核）不支持的特性；全部参数化，标识符来自代码白名单。
A 侧补充复核手段：全仓 grep 三接口相关服务文件，禁用特性零命中。

> 本轮真库执行另暴露一个静态审查覆盖不到的问题（BUG-06，列归属笔误），
> 见第 6 节——**这正说明"静态审查 + 真库验收"缺一不可**。

## 2. T2 summary 对账 — 通过

### 2.1 批次口径 vs 视图（B 清单 §3.2，按字段名逐项对账）

| 字段 | summary 独立 SQL | v_batch_grade_summary | 一致 |
|---|---|---|---|
| total_cells / inspected_count | 100000 | 100000 | ✅ |
| grade_a_count | 48111 | 48111 | ✅ |
| grade_b_count | 48869 | 48869 | ✅ |
| grade_c_count | 670 | 670 | ✅ |
| reject_count | 2350 | 2350 | ✅ |
| 合格数（is_qualified=TRUE） | 96980 | 合格率 96.98% | ✅（96980/100000=96.98） |

### 2.2 全局计数（清单 §3.1）

inspected_count=100000，qualified=96980，unqualified=3020，
A/B/C/REJECT = 48111/48869/670/2350。

### 2.3 重复最终检测（清单 §3.3）

`GROUP BY cell_code HAVING COUNT(*)>1` 返回 **0 行** —— 部分唯一索引
uq_cell_final_inspection 的不变量在真库成立。

### 2.4 PENDING 检查（清单 §3.4）

is_final=TRUE 的档位分布中**无 PENDING**——确认"事务结束不允许停留 PENDING"
的业务口径在真库成立；summary 不设 PENDING 档位的决定维持不变。

### 2.5 与早期截图的数值漂移说明（诚实记录）

分选基线截图（04_分选结果.png）为 A 48111 / B 48870 / C 670 / REJECT 2349；
本次实测为 A 48111 / B 48869 / C 670 / REJECT 2350。差异 2 行，成因均为
**有意的演示操作**：① 000001 号电芯复测降档（A→REJECT）；② 改档审计演示
（一颗降级件人工改为 A，用于触发审计）。两笔均已在 04 文档留痕，
不属于数据异常；验收对账以本次实测为准。

## 3. T3 inspections 分页 — 发现 BUG-06，修复后通过

### 3.1 缺陷记录（BUG-06）

| 项 | 内容 |
|---|---|
| 现象 | GET /api/inspections 在真库稳定返回 **HTTP 500**：`column c.model_id does not exist`（正例/假批次均 500） |
| 根因 | SQL 选中列写作 `c.model_id`，但 mes_cell_instance **没有 model_id 列**（型号在工单表 o 上）——列归属笔误 |
| 为何静态审查没发现 | 兼容性审查只看语法特性，列归属需要表结构语义核对——**真库验收的必要性证明** |
| 修复 | `c.model_id` → `o.model_id`（一行；该文件为 A 侧服务文件，已修复并知会 B） |
| 修复后复验 | 见下表，全部通过 |

### 3.2 修复后验证结果

| 校验项（B 清单 §4） | 结果 |
|---|---|
| 正例分页 | code=200，total=**100001**（10 万初测 + 1 条复测），分页信封正确 |
| 字段核对 | 含 model_id / order_no / rule_id / inspected_by 等 19 列；**确认无 points 字段**（本接口不访问 MongoDB） |
| 同页无重复 result_id | ✅ |
| 复测电芯展示 | FC-BATCH-DEMO-001-000001 返回 2 条：①279.197→A/PASS(is_final=false) ②268.5→REJECT/SCRAP(is_final=true) |
| REJECT 筛选 | total=2350，与档位统计一致 |
| 假批次 | 200 空分页（口径 #5） |

## 4. T4 orders 分页 — 通过

| order_no | order_status | target_quantity | cell_count | completed_quantity |
|---|---|---|---|---|
| MO-DEMO-001 | PROD | 100000 | 100000 | 100000 |
| MO-DEMO-002 | DONE | 1000 | 0 | 0 |
| MO-DEMO-003 | CREATED | 5000 | 0 | 0 |

- cell_count 与 `COUNT(*) FROM mes_cell_instance WHERE order_id=...` 一致；
- completed_quantity = current_step='SORTED' 计数，与已确认口径 #1 一致；
- 假批次返回 200 空分页（口径 #5）。

## 5. T5 边界口径 — 基本通过，1 项截图待补

| 场景 | 预期（口径 #5） | 实测 | 状态 |
|---|---|---|---|
| 假批次 summary | 404/4004 | `{"code":4004,"msg":"批次不存在：NO-SUCH-BATCH"}` | ✅ |
| 假批次 inspections | 200 空分页 | total=0，items=[] | ✅（BUG-06 修复后） |
| 假批次 orders | 200 空分页 | total=0，items=[] | ✅ |
| 非法分页参数 page=0 | 422 校验 | HTTP 422 + `code:4001`，details 定位 `query.page`；参数校验(422)与业务规则(4000)双层防护分别验证 | ✅ |

## 6. T6 执行计划留档 — 完成（详见 05_性能对比记录.md §4.5）

| 接口场景 | Total runtime | 扫描方式 |
|---|---|---|
| summary 批次聚合 | 190.8 ms | Seq Scan on qms_inspection_result |
| inspections 档位筛选分页 | 181.0 ms | Seq Scan on mes_cell_instance |
| orders 分页聚合 | 93.4 ms | Seq Scan on mes_cell_instance |

说明：当前 10 万电芯全部属于单一批次（过滤命中 100%），优化器选全表扫即最优；
批次索引收益需"多批次、少数命中"场景（实验 1：COUNT 2.2×、不良列表部分索引 7.9×）。
多批次数据导入后建议复测一轮。

## 7. T7 只读确认 — 通过

- 本轮全部语句为 SELECT / EXPLAIN，**零 INSERT/UPDATE/DELETE/DDL**；
- 执行前后行数复核：电芯 100000 / 检测 100001 / 引用表 18，一致；
  **口径说明**：引用表 18 为 B 登记测试曲线引用时的**基准绑定子集计数**
  （对应 identities 样例所覆盖的绑定，非 20 万绑定的全量契约数），
  全量数字以曲线真实造数完成后 `reconcile_curve_refs.py` 的核对结果为准——
  按 B_最终验收总报告 §92 建议补充本说明；
- 历史回归不受影响（此前 test_vastbase_api 8/8 的数据基线未变化）。

## 8. 本轮验收发现并修复的问题汇总

| 编号 | 模块 | 描述 | 严重度 | 状态 |
|---|---|---|---|---|
| BUG-06 | inspections 只读接口 | SQL 列归属笔误（c.model_id 不存在）→ 真库 500，接口完全不可用 | 高 | ✅ 已修复并复验（本报告 §3）；已知会 B |

（历史缺陷 BUG-01~05 见 04_测试用例与记录.md §6。）

## 9. 结论与后续

**结论**：三查询接口真库只读验收**通过**，统计口径与 v_batch_grade_summary 完全一致，
性能满足看板联调需求（0.1~0.2s）；01_接口契约已升 v3.2 将三接口与七条统计口径入档。

**后续事项**：

| # | 事项 | 责任 |
|---|---|---|
| 1 | ~~非法分页 422 截图归档~~ | ✅ 已完成（21/22/23 号截图，2026-11-13） |
| 2 | ~~修复后审计截图~~ | ✅ 已完成（21审计日志带身份.png：user_id=USER-001 落库，与 20 号修复前对照） |
| 3 | 知会 B：BUG-06 已修复（其验收记录/契约由 B 按需同步） | A 已在交付说明标注，例会口头同步 |
| 4 | R3 全量回归（B 138 项 + A 8 项） | 等 Mongo 可达选型 |
| 5 | 曲线真实造数后：回填率核对（reconcile_curve_refs.py） | B 执行，A 复核 |
