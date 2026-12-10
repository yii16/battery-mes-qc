# A 后端工作汇报与回归记录（滚动更新）

| 项 | 内容 |
|---|---|
| 版本 | v3.0（2026-12-10 纳入 AI 质量简报后端交付与 R5~R7 回归；此前版本见 §六 变更说明） |
| 日期 | 2026-12-10 |
| 修复与验证人 | A |
| 关联 | BUG-08/09/10/11/12/13/14（详见 §七 与 04 §6）；前端 App.vue 排序同步 |
| 边界说明 | 本文档为 A 侧汇报；**未修改任何 B 侧文档**，B 侧过程数据以 docs/B_最终验收总报告.md 与 docs/B_验收记录.md 为准 |

## 一、问题一：GET /api/cells 真库 500（BUG-08）

**现象**：`GET /api/cells?batch_no=BATCH-DEMO-001` 返回 500：

```
syntax error at or near "c"
LINE 1: ...ualified, i.disposal_actionFROM mes_cell_instance c LEFT JOI...
```

**根因**：`production_service.list_cells` 拼 SQL 时字符串末尾少一个空格——
`"...i.disposal_action"` 与 `base_sql`（以 `FROM` 开头）直接相连，变成
`disposal_actionFROM`。拼接式 SQL 的经典笔误，**参数化测试跑不出来**
（不传该 SQL 就不报），只有真库 HTTP 调用才暴露。

**修复**：一行——`"i.disposal_action " + base_sql`（补尾部空格）。

**验证**：修复后该接口 200，电芯分页/档位筛选均正常；全套回归 8/8 通过。

## 二、问题二：前端工单排序未同步（前后端双端修复）

**现象**：前端工单管理页仍按"创建时间倒序"显示（MO-DEMO-003 → 002 → 001）。

**根因（两个叠加）**：
1. 后端 `list_orders` 原按 `created_at DESC` 排序——后端已改 `ORDER BY o.order_no ASC`
   （先于本说明完成，真库验证返回 MO-DEMO-001→002→003）；
2. **正在运行的 uvicorn 未重启**（启动命令未带 --reload），旧进程仍加载老排序代码；
3. 前端 `App.vue` 工单数据为懒加载缓存（首次切 Tab 拉取一次后不再请求），
   且无客户端排序——后端重启前，浏览器里永远是旧顺序。

**修复**：
- 后端：ORDER BY 改为 `o.order_no ASC, o.order_id ASC`（已真库验证）；
- 前端：`App.vue` 的 fetchOrdersData 增加客户端兜底排序
  （按 order_no 升序，6 行改动）——无论后端处于何种状态，页面展示都保证升序。

**生效操作**：重启后端进程（旧进程必须 Ctrl+C 停掉）→ 前端 F5 刷新
（清掉懒加载缓存）→ 工单页即按编号升序。

## 三、GET 全量巡检结果（33 用例，全部通过）

巡检方式：本地临时实例（端口 8001）+ urllib 逐个 GET，**全程零写操作**；
覆盖正例 / 404 / 422 / 按状态筛选 / Mongo 侧接口。

| 分组 | 用例 | 结果 |
|---|---|---|
| 健康检查 | /api/health、live、ready | 3/3 ✅ |
| 主数据读 | models 列表/详情/404、rules 列表/详情、batches 列表/详情/404、cabinets、channels | 8/8 ✅ |
| 生产流程读 | orders 列表/按状态筛选、inspections 分页/复测电芯(2条)/按档位筛选、cells 分页/档位筛选/追溯/追溯404、batches quality | 9/9 ✅ |
| 统计看板 | summary/summary404、daily、cabinets、defect-list、ai-material(全局/按批次) | 6/6 ✅ |
| 边界 | 非法分页 page=0 → HTTP 422 + code 4001（details 定位 query.page） | 1/1 ✅ |
| MongoDB 侧 | curves 列表、templates 列表、curve-refs/pending | 3/3 ✅（**本轮 Mongo 已恢复可达**） |

**汇总：通过 33 / 失败 0。** 巡检同时确认：GET /api/inspections 的复测电芯
（FC-BATCH-DEMO-001-000001）返回 2 条记录且 is_final=[false,true]，
与复测模型一致。

## 四、附带好消息：MongoDB 可达性恢复

此前 `/api/health` 中 mongodb=disconnected（校园网 DNS 解析 Atlas 超时），
本轮巡检中 curves/templates/curve-refs 三组接口均返回 200——**Atlas 已可达**
（网络环境变化或 B 侧已处理）。由此解锁两项待办：
- R3 全量回归：`$env:RUN_VASTBASE_TESTS="1"` 后运行 unittest discover，
  即可一次跑 B 138 项 + A 8 项；
- 曲线真实造数与回填率销项（TC-NOSQL-05/06、TC-API-11）可正式执行。

## 五、待办与依赖提示

| 待办 | 当前状态 | 依赖方 | 说明 |
|---|---|---|---|
| README「前端启动」段 | ✅ 已补（2026-12-10） | A/C | README §3.5 已由 A 按当前工程实测补全（axios 已在 package.json 声明、白屏风险消除）；frontend/README.md 仍为脚手架模板，由 C 在页面开发时一并改写 |
| 曲线造数回填率复核 | ✅ 已完成（2026-12-08） | A+B | A 导出多机柜身份文件 80 绑定并代跑 `generate_curves.py --apply`（created=716）；reconcile 全零、validate 0 异常，TC-NOSQL-05/06、TC-API-11 已销项（04 文档）。B 在 B_验收记录 §8.5 回填截图即可 |
| GET 巡检常态化建议 | 备忘 | 全组 | 每次接口合入 dev 后，跑一遍本文档 §三 的 33 用例巡检（约 3 分钟），作为合入门槛 |


## 六、R3 全量回归结果（2026-11-13）

**执行命令**：`RUN_VASTBASE_TESTS=1` + `python -m unittest discover -s backend/tests -t backend -v`
（后台执行，直连云端 db10 + MongoDB Atlas）

| 项 | 结果 |
|---|---|
| 总用例 | **142 项全部通过**（310.9s，零失败、零跳过） |
| 构成 | B 侧 131 项（曲线/模板/批量登记/补偿/三查询接口/故障注入）+ Schema 防回归 3 项 + A 侧业务 8 项 |
| A 侧回归 | test_01~08 全部 ok——BUG-05（审计身份）、BUG-06（列归属）修复的回归确认 |
| Schema 防回归 | model_id 列归属校验（BUG-06 专项）、只读可执行性、预期索引存在性——3 项全过 |
| 共享库零残留 | non_fc_cell=0（电芯表无非 FC- 条码）、工单 3 张状态符合演示设定、检测 100001 |
| 证据 | docs/screenshots/25_R3全量回归142项.txt（Ran 142 / OK）；截图 24 号为 11 项 opt-in 子集 |

> 本轮验收未修改任何 B 侧文档与 B 侧代码逻辑；B 侧接口的验收数据已由 B 写入其文档体系（B_最终验收总报告 / B_验收记录 / B_API契约），A 侧结果统一记录于本文档与 04_测试用例与记录.md。由此，**R3 全量回归正式闭环**：后端 34 个端点（A 31 + B 新增查询 3）+ 双库联动全部在真库环境验证通过。

## 七、AI 质量简报后端交付（2026-12-07 ~ 12-08）

**一句话**：新增“AI 质量简报”模块（6 个端点 + 命令行脚本）——后端只读聚合 Vastbase + MongoDB 曲线温度证据，确定性算法产出发现，LLM 只负责组织文字，输出过五层校验否则降级规则版。**真实模型（百炼 qwen4-max）联调一次通过 `status=OK`。**

- 接口契约：01_接口契约 §2.9（v3.4）；实现与差异全记录：**A_AI质量简报实现说明.md**（权威）；C 的对接：A_给C的AI简报对接说明.md（v1.1）
- 交付物：`backend/app/ai/`（诊断/提示词/校验/降级/客户端）+ `quality_analysis_service.py`（15 条只读聚合 SQL）+ `ai_brief_service.py`（缓存/限流/并发/预算/降级/落库）+ 8 个测试文件（267 项）
- 过程缺陷：**BUG-09~12**（诊断与契约缺陷，对照设计稿自查发现）、**BUG-13/14**（真实模型行为适配：思考型模型关思考 `AI_EXTRA_BODY`、提示词篇幅硬预算 + 校验容忍数组包裹、输出上限 1200→2000）——全部已修复入档（04 §6）
- 关联 B 维护文件的两处小改动：`backend/app/db/indexes.py`（ai_briefings 常量与 2 索引声明）、`backend/tests/base.py`（测试清库清单 +1）——已在 PR 说明中注明请 B review

## 八、R5 ~ R7 回归结果索引（2026-12-07 ~ 12-08）

| 轮次 | 范围 | 结果 | 明细 |
|---|---|---|---|
| R5 | 默认套件 26 模块（原有 142 + AI 267 = 409 项，假模型 + 隔离测试库） | **409 项用例全过（跳过 26）**；唯一 error 为 Atlas 瞬时无主（测试基建清理环节，非代码问题，复跑通过） | 04 §7 |
| R6 | 曲线造数（716 文档 + 引用 738 行）后复验：真库只读 14 项复跑 + CLI 规则版简报 | **14/14 通过**；简报 QB-20261208-6c64e01f：温度证据 sampled、DR-12 触发 medium（r=0.715，如实标注抽样证据）、0 超温误报；业务库 ai_briefings 自动建集合 | 04 §7、A_AI质量简报实现说明 §7.2 |
| R7 | 写入类真库回归 11 项（RUN_VASTBASE_TESTS=1，A 改动 tests/base.py 后的复验） | **11/11 全绿**；TST- 残留核验三表均为 0 | 04 §7 |

**真实模型联调（TC-API-29）**：bigmodel glm-4.7-flash 因免费档限流（429）弃用 → 百炼 qwen4-max 首调暴露思考型模型问题（BUG-13）→ 输出截断问题（BUG-14）→ **终验一次通过 OK（539 tokens，五层校验全过），模型版简报已留痕业务库**。历程完整留档于 A_AI质量简报实现说明 §7.2。

> 截至 2026-12-10 的口径：后端 40 个端点（A 34 + B 3 查询 + AI 6…… 其中 AI 6 个为 v3.3 新增）全部真库/自动化验证通过；AI 前端对接（TC-FE-07~10）由 C 进行中。
