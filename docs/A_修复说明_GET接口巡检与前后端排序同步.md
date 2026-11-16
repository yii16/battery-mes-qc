# A 修复说明：GET 接口全量巡检 + 前端工单排序同步

| 项 | 内容 |
|---|---|
| 版本 | v1.0 |
| 日期 | 2026-11-13 |
| 修复与验证人 | A |
| 关联 | BUG-08（本轮发现并修复）；BUG-07（工单数据倒挂，已通过演示数据调整消除）；前端 App.vue 排序同步 |
| 触发背景 | 前端工单排序未同步 + Swagger 调 GET /api/cells 报 500，随即开展 GET 全量巡检 |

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


