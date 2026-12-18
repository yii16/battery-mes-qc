# A 交付说明：Vastbase 核心业务后端模块（backend/app 之 A 侧）

| 项 | 内容 |
|---|---|
| 版本 | v1.0 |
| 交付日期 | 2026-11-12 |
| 交付人 | A（Vastbase / 核心业务后端） |
| 代码范围 | backend/app/schemas/production.py、services/{base_data,production,dashboard}_service.py、routers/{base_data,production,dashboard}.py、tests/test_vastbase_api.py；main.py 与 routers/__init__.py 追加注册 |
| 本文档用途 | 说明本次改动交付内容、真库验证结果、遗留问题与后续操作清单 |

## 一、环境核验结论（/api/health 实测）

```
"vastbase": {"status":"connected","database":"db10","schema":"public",
             "server":"PostgreSQL 9.2.4 on x86_64-pc-linux-gnu","latency_ms":32.0}
```

- **Vastbase 链路完全打通**（32ms 延迟），A 侧目标达成。
- 整体 `status:"degraded"` **属预期**：唯一降级项是 MongoDB——错误为 Atlas 域名在校园网 DNS（202.116.32.254 / 222.200.129.134）解析超时，与 Vastbase 无关，与 B 在 B_验收记录中遇到的是同一网络问题。
- `outbox: pending:null, failed:null` 是 Mongo 不可用时健康检查跳过统计的表现，非异常。

**Mongo 可达性可选方案**（按优先级）：
1. 切手机热点重试 Atlas（B 在验收时也是网络敏感）；
2. 本地 Docker 启动 `mongo:7`（端口如 27018），MONGODB_URI 指向本地——B 此前验证过该方式；
3. 暂不处理：Mongo 侧归 B 主责，A 侧 Vastbase 业务不受影响；待 B 决定演示环境的 Mongo 形态。

## 二、本次交付内容

### 2.1 接口（31 个，全部 ✅ 实现，见 01_接口契约.md §2.5~2.7）
- 基础主数据 17 个：models / rules / batches 各 5 个（列表/详情/新增/修改/删除），
  cabinets / channels 只读列表；
- 生产流程与质检 10 个：orders 创建 + release/start/finish、binds 上架 + complete、
  inspections 录入（复测事务）、batches/{no}/sorting、cells 分页列表、cells/{code}/trace、
  batches/{no}/quality；
- 统计看板 4 个：dashboard/daily、cabinets、defect-list、ai-material。

### 2.2 工程约定（与 B 完全一致）
- 前缀 /api、信封 {"code":200,"msg","data"}、错误码 4000/4001/4004/4006/4009/5031；
- 服务分层：router（薄）→ service（业务与 SQL）→ db/vastbase.py（连接池/事务）；
- 写接口 X-User-Id → `set_config('app.user_id')` → 审计触发器；
- 兼容 PG 9.2.4：全参数化、无 ON CONFLICT/FILTER/LATERAL，"先查后写"幂等；
- Python 3.9 兼容；未引入任何新依赖。

### 2.3 真库自动化测试（tests/test_vastbase_api.py，8 项）

```
Ran 8 tests in 30.420s — OK（2026-11-12，直连云端 db10 实测）
test_01 型号重复创建 4009          test_05 复测事务 is_final 切换 + 自动重判 REJECT
test_02 工单状态机全链 + 非法拒绝   test_06 追溯结构（cell/inspections/binds/curve_refs）
test_03 状态不匹配 4000           test_07 大表列表强制筛选 4000
test_04 上架防重占 4009 + 生命周期  test_08 看板与批次 KPI 读取
```

- 测试数据使用 `TST-` 前缀，结束自动清理：实测清理后 `TST-%` 电芯 = 0；
- 库基线复核：电芯 100000、检测 100001（含 000001 号复测记录）、
  **mes_process_curve_ref = 18（B 已登记测试曲线引用，双库联动实际在推进）**。

### 2.4 测试发现并已修复的问题（共 7 处）

| # | 问题 | 修复 |
|---|---|---|
| 1 | create_rule 对可选字段 priority/is_active 硬取键 → KeyError | 改为带默认值取值 |
| 2 | create_rule 显式传 NULL effective_from 违反 NOT NULL（该列有 DEFAULT） | 改为按需动态拼装列，缺省走库默认值 |
| 3 | 重复上架返回 4001（状态校验先于占用检查），语义应为 4009 | create_bind 前置"进行中绑定"预查，优先返回 4009（电芯/通道两个维度） |
| 4 | 检测录入未拦截中间态电芯：fn_apply_sorting 整批推进会撞逐级状态机触发器（FORMATION→SORTED 被拒，整批事务回滚） | add_inspection 前置校验：电芯须处于 GRADING/INSPECTED/SORTED 才可录入，否则 400 并提示；DB 函数已加固（推进仅作用于 INSPECTED 态电芯，05 脚本同步与 db10 重建） |
| 5 | 两处测试断言与实现不符（start_time 在 PROD 写入；业务错误码 4000） | 测试断言对齐（实现与 B 的触发器设计一致，未改动触发器） |
| 6 | **主数据写接口（PUT /api/rules 等 9 处）声明了 X-User-Id 请求头但未透传服务层，app.user_id 不生效，审计 user_id 恒为 NULL**（TC-API-10 联调发现） | base_data_service 全部写方法增加 user_id 参数并经 vastbase.transaction(user_id) 执行；路由层 9/9 透传；HTTP 端到端复验：PUT 带 X-User-Id=USER-001 → 审计行 user_id=USER-001 |
| 7 | **GET /api/inspections 真库 500：SQL 引用 c.model_id，但 mes_cell_instance 无该列**（model_id 在工单表；静态兼容审查无法发现，属列归属笔误——真库验收价值点，BUG-06） | 一行修复 c.model_id→o.model_id；修复后正例 total=100001、复测电芯 2 条、假批次 200 空分页、REJECT 筛选 2350 全部通过；已知会 B |

## 三、遗留问题与后续操作清单（需组内确认后执行）

| # | 事项 | 说明 | 责任 |
|---|---|---|---|
| 1 | **fn_apply_sorting 加固**：第二段 UPDATE 追加 `AND c.current_step='INSPECTED'`（05 号脚本同步 + db10 函数重建）。验证：含中间态电芯的批次整批分选 100001 行成功、中间态电芯保持原状、其检测仍正常定档；全套回归 8/8 | ✅ 已实施并验证（2026-11-12） | A 改，B 知会 |
| 2 | Mongo 可达性三选一（热点 / 本地 Docker / 暂缓），选型后跑 B 全量 60 项测试 + 双库完整性 | **等例会定** | B 主责 |
| 3 | TC-DB-17 备份恢复闭环（.dmp）截图；TC-DB-16 剩余两个场景截图（原子性回滚对比、"A 回滚 B 被拒"结局二）；TC-DB-18 整批归档——**操作步骤已写入指导书附录D（B1~B4），照做即可** | 部分完成：TC-DB-13/14/15 已销项（截图 12~16） | A |
| 4 | README「后端启动」段补全 | ✅ 已实施（新增 §3.2.1 Vastbase 侧 conda 启动与连接校验；保留 B 的 .venv 方式） | A |
| 5 | git 提交与 PR：dev-zhengxinyi → main，建议拆两个 commit（feat(backend) / docs）；requirements.txt 编码修复一并提交并知会 B | 等确认提交信息 | A |
| 6 | AI 质量简报 / NL2SQL（输入 = /api/dashboard/ai-material） | B 待开发 | B |
| 7 | 前端联调 TC-FE（契约已冻结 /api 前缀 + 统一信封） | 待 C | C |

## 四、变更记录

| 日期 | 版本 | 变更 |
|---|---|---|
| 2026-11-12 | v1.0 | 首版：31 端点交付 + 真库 8 项测试通过 + 5 处问题修复记录 |
| 2026-11-12 | v1.1 | 修复 BUG-05（X-User-Id 审计断链：服务层 9 方法透传 + 路由层 9/9 透传，HTTP 端到端复验通过）；TC-DB-13/14/15 销项（截图 12~16）；fn 加固与 README §3.2.1 完成；data/ 来源说明与样例交付；05 性能文档补空（实验 3/4/5、5 次重复测量、fn 16s） |
| 2026-11-13 | v1.2 | B 三查询接口真库只读验收完成（T1~T7，summary/视图对账一致、orders 空分页口径正确、性能 93~191ms）；发现并修复 BUG-06（inspections 的 c.model_id 列归属错误→500）；01 契约升 v3.2（34 端点 + 七条统计口径入档） |
