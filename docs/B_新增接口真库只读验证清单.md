# B 新增接口真库只读验证清单

| 项 | 内容 |
|---|---|
| 适用接口 | `/api/dashboard/summary`、`/api/inspections`、`/api/orders` |
| 当前状态 | **A 已于 2026-11-13 执行 T1–T7 只读验收并通过（见 A 报告）；B 未自行执行写测试** |
| 执行前提 | 需单独授权；只执行 SELECT / EXPLAIN，不执行 INSERT/UPDATE/DELETE/DDL |
| 目标库 | Vastbase G100（项目记录的兼容版本为 PostgreSQL 9.2.4） |

## 1. 兼容性审查结论

新增 SQL 只使用 PostgreSQL 9.2 已支持的基础能力：

- `INNER JOIN` / `LEFT JOIN`
- `COUNT(*)` / `COUNT(column)`
- `SUM(CASE WHEN ... THEN 1 ELSE 0 END)`
- `COALESCE`
- `GROUP BY` / `ORDER BY`
- `LIMIT %s OFFSET %s`（参数化）

未使用：

- `ON CONFLICT`
- `FILTER (WHERE ...)`
- 新增窗口函数
- CTE（仅建议，不在当前 SQL）
- 数据库特有扩展语法

结论：静态兼容性为**通过**；仍需在授权后用 `EXPLAIN (ANALYZE, BUFFERS)` 实测执行计划。

## 2. 核对对象

### 表/字段

```text
mes_cell_instance(cell_code, order_id, batch_no, current_step, created_at)
mes_production_order(order_id, order_no, batch_no, model_id,
                     target_quantity, order_status, start_time,
                     finish_time, created_at)
mes_production_batch(batch_no, model_id, ...)
qms_inspection_result(result_id, cell_code, inspection_no, rule_id,
                      actual_capacity, ocv1_voltage, ocv2_voltage,
                      acir_value, calculated_k_val, allocated_grade,
                      is_qualified, disposal_action, is_final,
                      inspected_by, inspected_time)
```

### 现有索引

```text
idx_cell_batch_no             mes_cell_instance(batch_no)
idx_cell_order_id             mes_cell_instance(order_id)
idx_order_batch_no            mes_production_order(batch_no)
idx_inspection_cell_time      qms_inspection_result(cell_code, inspected_time DESC)
idx_inspection_stats          qms_inspection_result(allocated_grade,
                                                    is_qualified, inspected_time)
uq_cell_final_inspection      qms_inspection_result(cell_code) WHERE is_final=TRUE
```

`order_status` 目前无单独索引；仅按状态筛选时可能全表扫描，需看实际数据量。

## 3. summary 只读验证 SQL

### 3.1 全局计数

```sql
SELECT COUNT(*) AS total_cells
FROM mes_cell_instance;

SELECT COUNT(*) AS inspected_count,
       SUM(CASE WHEN i.is_qualified THEN 1 ELSE 0 END) AS qualified_count,
       SUM(CASE WHEN NOT i.is_qualified THEN 1 ELSE 0 END) AS unqualified_count,
       SUM(CASE WHEN i.allocated_grade='A' THEN 1 ELSE 0 END) AS grade_a_count,
       SUM(CASE WHEN i.allocated_grade='B' THEN 1 ELSE 0 END) AS grade_b_count,
       SUM(CASE WHEN i.allocated_grade='C' THEN 1 ELSE 0 END) AS grade_c_count,
       SUM(CASE WHEN i.allocated_grade='REJECT' THEN 1 ELSE 0 END) AS reject_count
FROM mes_cell_instance c
JOIN qms_inspection_result i
  ON i.cell_code = c.cell_code AND i.is_final = TRUE;
```

### 3.2 批次对比

```sql
-- summary 口径
SELECT COUNT(*) AS total_cells
FROM mes_cell_instance c
WHERE c.batch_no = 'BATCH-DEMO-001';

SELECT COUNT(*) AS inspected_count,
       SUM(CASE WHEN i.is_qualified THEN 1 ELSE 0 END) AS qualified_count,
       SUM(CASE WHEN NOT i.is_qualified THEN 1 ELSE 0 END) AS unqualified_count,
       SUM(CASE WHEN i.allocated_grade='A' THEN 1 ELSE 0 END) AS grade_a_count,
       SUM(CASE WHEN i.allocated_grade='B' THEN 1 ELSE 0 END) AS grade_b_count,
       SUM(CASE WHEN i.allocated_grade='C' THEN 1 ELSE 0 END) AS grade_c_count,
       SUM(CASE WHEN i.allocated_grade='REJECT' THEN 1 ELSE 0 END) AS reject_count
FROM mes_cell_instance c
JOIN qms_inspection_result i
  ON i.cell_code = c.cell_code AND i.is_final = TRUE
WHERE c.batch_no = 'BATCH-DEMO-001';

-- 现有视图
SELECT inspected_count, grade_a_count, grade_b_count, grade_c_count,
       reject_count, qualified_rate_pct
FROM v_batch_grade_summary
WHERE batch_no = 'BATCH-DEMO-001';
```

预期：`inspected_count`、四档数量、合格率与视图一致；
summary 额外多出 `total_cells`（含未检测）。

### 3.3 重复最终检测检查

```sql
SELECT cell_code, COUNT(*) AS cnt
FROM qms_inspection_result
WHERE is_final = TRUE
GROUP BY cell_code
HAVING COUNT(*) > 1;
```

预期：0 行（`uq_cell_final_inspection` 保证）。

### 3.4 PENDING 检查

```sql
SELECT i.allocated_grade, COUNT(*) AS cnt
FROM qms_inspection_result i
JOIN mes_cell_instance c ON c.cell_code = i.cell_code
WHERE i.is_final = TRUE
GROUP BY i.allocated_grade
ORDER BY i.allocated_grade;
```

若出现 `PENDING`：`inspected_count` 会包含它，但
`grade_distribution` 四档合计会小于 `inspected_count`。A 已确认
PENDING 是分选前临时状态、不进入档位分布；最终检测若仍有 PENDING
应作为异常数据，通过 `/api/inspections?allocated_grade=PENDING&is_final=true` 暴露。

## 4. inspections 只读验证 SQL

```sql
SELECT COUNT(*) AS total
FROM qms_inspection_result i
JOIN mes_cell_instance c ON c.cell_code = i.cell_code
WHERE c.batch_no = 'BATCH-DEMO-001'
  AND i.allocated_grade = 'A'
  AND i.is_final = TRUE;

SELECT i.result_id, i.cell_code, c.batch_no, o.order_no, c.model_id,
       i.inspection_no, i.actual_capacity, i.ocv1_voltage, i.ocv2_voltage,
       i.acir_value, i.calculated_k_val, i.allocated_grade,
       i.is_qualified, i.disposal_action, i.is_final, i.rule_id,
       i.inspected_by, i.inspected_time
FROM qms_inspection_result i
JOIN mes_cell_instance c ON c.cell_code = i.cell_code
LEFT JOIN mes_production_order o ON o.order_id = c.order_id
WHERE c.batch_no = 'BATCH-DEMO-001'
  AND i.allocated_grade = 'A'
  AND i.is_final = TRUE
ORDER BY i.inspected_time DESC, i.result_id DESC
LIMIT 20 OFFSET 0;
```

校验：

- count 与列表 total 一致；
- 同一页无重复 `result_id`；
- 第 2 页与第 1 页无交集；
- 与 `qms_inspection_result` 原始记录逐条一致；
- 确认无 `points` 字段（本接口不访问 MongoDB）。

## 5. orders 只读验证 SQL

```sql
SELECT o.order_id, o.order_no, o.batch_no, o.model_id,
       o.target_quantity, o.order_status, o.start_time, o.finish_time,
       o.created_at,
       COUNT(c.cell_code) AS cell_count,
       SUM(CASE WHEN c.current_step='SORTED' THEN 1 ELSE 0 END)
         AS completed_quantity
FROM mes_production_order o
LEFT JOIN mes_cell_instance c ON c.order_id = o.order_id
WHERE o.batch_no = 'BATCH-DEMO-001'
GROUP BY o.order_id, o.order_no, o.batch_no, o.model_id,
         o.target_quantity, o.order_status, o.start_time,
         o.finish_time, o.created_at
ORDER BY o.created_at DESC, o.order_id
LIMIT 20 OFFSET 0;
```

校验：

- `cell_count` 与 `SELECT COUNT(*) FROM mes_cell_instance WHERE order_id=...` 一致；
- `completed_quantity` 与 `SELECT COUNT(*) ... WHERE current_step='SORTED'` 一致；
- `target_quantity` 为原表计划数量；
- 批次不存在时返回 0 行（接口返回空分页）。

## 6. 执行计划

```sql
EXPLAIN (ANALYZE, BUFFERS)
SELECT /* summary 聚合 SQL */;

EXPLAIN (ANALYZE, BUFFERS)
SELECT /* inspections 列表 SQL */;

EXPLAIN (ANALYZE, BUFFERS)
SELECT /* orders 列表 SQL */;
```

重点：

- summary 批次过滤使用 `idx_cell_batch_no`；
- inspections 按 cell 查询使用 `idx_inspection_cell_time`；
- inspections 按 grade 查询使用 `idx_inspection_stats`；
- orders 按 batch 查询使用 `idx_order_batch_no`；
- 仅按 `order_status` 过滤可能全表扫描，记录耗时后再决定是否加索引（本轮不改 DDL）。

## 7. A 已确认的业务定义（2026-11-12）

1. `completed_quantity` 按 `current_step='SORTED'` 的电芯数统计；已确认。
2. PENDING 是分选前临时状态；正常事务结束后最终检测不允许停留 PENDING；
   档位分布不增加 PENDING；异常通过 inspections 的 PENDING 筛选暴露。
3. 合格率以 `is_qualified=TRUE` 为合格（A/B），C 降级、REJECT 报废；
   分母为 `is_final=TRUE` 最终检测数，保留 ROUND(...,2)。
4. `total_cells` 统计全部已建电芯（含未上架、未检测）；
   `inspected_count` 只统计最终检测；`completed_quantity` 只统计 SORTED；
   三者不合并。
5. 不存在批次：summary 返回 404/4004；inspections/orders 返回 200 空分页；
   非法分页参数 422。
6. 允许 summary 使用独立 SQL，但必须与 `v_batch_grade_summary` 完全一致；
   完整 SQL 已记录在 `docs/B_验收记录.md` §12。
7. `order_status` 暂不增加索引，不修改 DDL/数据字典。

## 8. A T1–T7 执行结果（2026-11-13，A 执行）

| 项 | 实测 |
|---|---|
| total_cells / inspected_count | 100000 / 100000 |
| A/B/C/REJECT | 48111 / 48869 / 670 / 2350 |
| 合格 / 不合格 | 96980 / 3020 |
| 合格率 | 96.98% |
| PENDING | 最终检测无 PENDING |
| summary vs 视图 | 逐字段一致 |
| inspections | 修复 BUG-06 后 total=100001；复测电芯 2 条；REJECT 2350；假批次空分页 |
| orders | MO-DEMO-001 cell_count=100000、completed=100000；假批次空分页 |
| EXPLAIN | summary 190.8ms、inspections 181.0ms、orders 93.4ms |
| T7 | 只读，前后表行数一致 |

BUG-06：inspections 原 `c.model_id` 改为 `o.model_id`，A 修复并复验；
B 已补静态测试 `test_inspections_uses_order_model_id` 与 opt-in
`test_vastbase_schema.py`（3 项只读，已执行通过）。

## 9. 当前结论

- SQL 静态兼容性：通过；
- A 真库只读验收 T1–T7：通过（A 报告）；
- 统计口径：与 `v_batch_grade_summary` 一致；
- B 的 Fake/静态测试不等于真库测试；A 8 项写入类真库测试仍默认 skip；
- 未执行 100k 曲线造数或共享库写入。
