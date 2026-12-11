"""质量指标采集服务（Vastbase 只读 + MongoDB 曲线温度证据）。

为 AI 质量简报提供输入，覆盖 GET /api/dashboard/ai-material 的全部内容并做了扩展：
- 复用：DashboardService.daily()（全局日趋势，来自 v_daily_production_summary）；
- 分型号测量统计与数据质量计数（Q2，档位与处置计数也来自这条单次扫描）、
  不良类型归类（Q3）、通道→机柜质量（Q4）、批次日趋势与复测（Q5~Q7）、
  机柜台账与有效通道数（Q8）、曲线温度证据（MongoDB 聚合）。

为什么不直接调用 ai_material：它只统计非 PASS 的处置（PASS 会被算成 0），
且多出 3 次往返（真库实测约 1.7 秒）。这里改为与 DashboardService.summary
同口径自行统计，并由 tests/test_ai_vastbase_readonly.py 在真库上断言逐项一致。

约束：
- 对 Vastbase 只执行 SELECT，不调用 fn_apply_sorting，不写任何业务表；
- 所有 SQL 参数化；兼容云库（PG 9.2.4 语法）：不用 FILTER / LATERAL / STDDEV_SAMP；
- 统计口径与 docs/01_接口契约.md §2.8 一致：合格 = is_qualified（A/B），
  不良 = C + REJECT，分母 = is_final=TRUE 的最终检测数；
- 查询失败统一翻译为 5031，让调用方能区分“数据源问题”与“程序错误”。
"""

import logging
import time
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from typing import Any, Dict, List, Optional, Sequence, Tuple

import psycopg2
from pymongo.errors import PyMongoError

from app.ai import analysis
from app.config import settings
from app.core.errors import AppError, not_found, vastbase_unavailable
from app.db.indexes import CURVE_COLLECTION, TEMPLATE_COLLECTION
from app.db.mongodb import mongodb
from app.db.vastbase import vastbase
from app.services.dashboard_service import DashboardService

logger = logging.getLogger(__name__)

GRADES = ("A", "B", "C", "REJECT")
DISPOSALS = ("PASS", "DOWNGRADE", "SCRAP", "RETEST")
DEFECT_KEYS = ("CAPACITY_LOW", "CAPACITY_HIGH", "ACIR_HIGH", "K_HIGH")

# 接口输出统一使用北京时间
DISPLAY_TZ = timezone(timedelta(hours=8))

TREND_DAYS = 31
RETEST_CHANGE_LIMIT = 20


def _run(
    sql: str, params: Sequence[Any], timings: Dict[str, int], label: str
) -> List[Dict[str, Any]]:
    """执行只读查询并计时；psycopg2 异常翻译为 5031。"""
    started = time.perf_counter()
    try:
        rows = vastbase.query_all(sql, params)
    except AppError:
        raise
    except psycopg2.Error as exc:
        raise vastbase_unavailable(
            "质量指标聚合失败（%s）：%s" % (label, str(exc).split("\n")[0][:200])
        )
    timings[label] = int((time.perf_counter() - started) * 1000)
    return list(rows or [])


def _num(value: Any) -> Optional[Decimal]:
    return None if value is None else Decimal(str(value))


def _float(value: Any, digits: Optional[int] = None) -> Optional[float]:
    if value is None:
        return None
    result = float(value)
    return analysis.round_half_up(result, digits) if digits is not None else result


def _int(value: Any) -> int:
    return int(value or 0)


def _iso(value: Any) -> Optional[str]:
    """TIMESTAMPTZ / DATE → 北京时间的 ISO 字符串。"""
    if value is None:
        return None
    if isinstance(value, datetime):
        if value.tzinfo is None:
            value = value.replace(tzinfo=timezone.utc)
        return value.astimezone(DISPLAY_TZ).isoformat(timespec="seconds")
    return str(value)


def _scope_filter(batch_no: Optional[str]) -> Tuple[str, List[Any]]:
    """scope=batch 追加批次条件；scope=global 不加任何条件。"""
    if batch_no:
        return " AND c.batch_no = %s", [batch_no]
    return "", []


# 生效规则的判定谓词，与 fn_apply_sorting 保持一致
_RULE_EFFECTIVE = (
    "sr.is_active = TRUE"
    " AND CURRENT_TIMESTAMP >= sr.effective_from"
    " AND (sr.effective_to IS NULL OR CURRENT_TIMESTAMP < sr.effective_to)"
)

_SQL_QUALIFIED_BOUNDS = """
    SELECT sr.model_id,
           MIN(sr.min_capacity) AS cap_floor_ah,
           MAX(sr.max_capacity) AS cap_ceil_ah,
           MAX(sr.max_acir)     AS acir_max_mohm,
           MAX(sr.max_k_value)  AS k_max_mv_h
    FROM qms_sorting_rule sr
    WHERE %s AND sr.grade_name IN ('A','B')
    GROUP BY sr.model_id
""" % _RULE_EFFECTIVE

# Q2：分型号的测量统计与数据质量计数（单次扫描；方差用 SUM/SUM(x*x) 推导）
_SQL_MODEL_STATS = """
    SELECT o.model_id,
           COUNT(*) AS inspected_count,
           SUM(CASE WHEN i.is_qualified THEN 1 ELSE 0 END) AS qualified_count,
           SUM(CASE WHEN NOT i.is_qualified THEN 1 ELSE 0 END) AS unqualified_count,
           SUM(CASE WHEN i.allocated_grade = 'A' THEN 1 ELSE 0 END) AS grade_a,
           SUM(CASE WHEN i.allocated_grade = 'B' THEN 1 ELSE 0 END) AS grade_b,
           SUM(CASE WHEN i.allocated_grade = 'C' THEN 1 ELSE 0 END) AS grade_c,
           SUM(CASE WHEN i.allocated_grade = 'REJECT' THEN 1 ELSE 0 END) AS grade_reject,
           SUM(CASE WHEN i.allocated_grade = 'PENDING' THEN 1 ELSE 0 END) AS pending_rows,
           SUM(CASE WHEN i.is_qualified <> (i.allocated_grade IN ('A','B'))
                    THEN 1 ELSE 0 END) AS inconsistent_rows,
           SUM(CASE WHEN i.disposal_action = 'DOWNGRADE' THEN 1 ELSE 0 END) AS downgrade_count,
           SUM(CASE WHEN i.disposal_action = 'SCRAP' THEN 1 ELSE 0 END) AS scrap_count,
           SUM(CASE WHEN i.disposal_action = 'RETEST' THEN 1 ELSE 0 END) AS retest_disposal_count,
           SUM(CASE WHEN i.inspection_no > 1 THEN 1 ELSE 0 END) AS retested_in_scope,
           SUM(i.actual_capacity)  AS sum_capacity,
           SUM(i.actual_capacity * i.actual_capacity) AS sumsq_capacity,
           MIN(i.actual_capacity)  AS min_capacity,
           MAX(i.actual_capacity)  AS max_capacity,
           SUM(i.acir_value)       AS sum_acir,
           SUM(i.acir_value * i.acir_value) AS sumsq_acir,
           MIN(i.acir_value)       AS min_acir,
           MAX(i.acir_value)       AS max_acir,
           SUM(i.calculated_k_val) AS sum_k,
           SUM(i.calculated_k_val * i.calculated_k_val) AS sumsq_k,
           MIN(i.calculated_k_val) AS min_k,
           MAX(i.calculated_k_val) AS max_k,
           MIN(i.inspected_time)   AS first_inspected_at,
           MAX(i.inspected_time)   AS last_inspected_at
    FROM qms_inspection_result i
    JOIN mes_cell_instance c ON c.cell_code = i.cell_code
    JOIN mes_production_order o ON o.order_id = c.order_id
    WHERE i.is_final = TRUE%s
    GROUP BY o.model_id
    ORDER BY o.model_id
"""

# Q3：不良类型归类（主因单标签 + 维度多标签）；阈值动态取自生效的 A/B 档规则
_SQL_DEFECT_TYPES = """
    WITH qual AS (%s),
    defect AS (
        SELECT CASE
                 WHEN q.model_id IS NULL                   THEN 'RULE_MISSING'
                 WHEN i.actual_capacity < q.cap_floor_ah   THEN 'CAPACITY_LOW'
                 WHEN i.acir_value > q.acir_max_mohm       THEN 'ACIR_HIGH'
                 WHEN i.calculated_k_val > q.k_max_mv_h    THEN 'K_HIGH'
                 WHEN i.actual_capacity > q.cap_ceil_ah    THEN 'CAPACITY_HIGH'
                 ELSE 'COMPLEX_MISMATCH'
               END AS primary_type,
               CASE WHEN i.actual_capacity < q.cap_floor_ah THEN 1 ELSE 0 END AS cap_low,
               CASE WHEN i.actual_capacity > q.cap_ceil_ah THEN 1 ELSE 0 END AS cap_high,
               CASE WHEN i.acir_value > q.acir_max_mohm THEN 1 ELSE 0 END AS acir_high,
               CASE WHEN i.calculated_k_val > q.k_max_mv_h THEN 1 ELSE 0 END AS k_high,
               i.allocated_grade
        FROM qms_inspection_result i
        JOIN mes_cell_instance c ON c.cell_code = i.cell_code
        JOIN mes_production_order o ON o.order_id = c.order_id
        LEFT JOIN qual q ON q.model_id = o.model_id
        WHERE i.is_final = TRUE AND NOT i.is_qualified%s
    )
    SELECT primary_type, allocated_grade, COUNT(*) AS cnt,
           SUM(cap_low) AS cap_low, SUM(cap_high) AS cap_high,
           SUM(acir_high) AS acir_high, SUM(k_high) AS k_high
    FROM defect
    GROUP BY primary_type, allocated_grade
    ORDER BY primary_type, allocated_grade
""" % (_SQL_QUALIFIED_BOUNDS, "%s")

# Q4：通道质量。每颗电芯只取最近一次分容绑定（复测会产生新的 bind_id，避免重复计数）：
# bind_id 递增，取 MAX(bind_id) 即最近一次上架；比 ROW_NUMBER() 窗口写法快 3 倍以上
# （真库 10 万电芯实测 1.0s 对 3.7s，结果逐行一致）。按通道 × 批次分组，
# 机柜层级在 Python 侧汇总；范围过滤放在与电芯表关联之后
_LATEST_GRADING_BIND = """
        SELECT b.cell_code, MAX(b.bind_id) AS bind_id
        FROM mes_channel_bind_log b
        WHERE b.process_type = 'GRADING'
        GROUP BY b.cell_code
"""

_SQL_CHANNEL_QUALITY = """
    WITH latest AS (%s)
    SELECT ch.channel_id, ch.channel_index, ch.channel_status,
           cab.cabinet_id, cab.cabinet_code,
           c.batch_no,
           COUNT(*) AS tested,
           SUM(CASE WHEN NOT i.is_qualified THEN 1 ELSE 0 END) AS unqualified,
           SUM(i.actual_capacity) AS sum_capacity,
           SUM(i.acir_value)      AS sum_acir
    FROM latest l
    JOIN mes_channel_bind_log b ON b.bind_id = l.bind_id
    JOIN equ_cabinet_channel ch ON ch.channel_id = b.channel_id
    JOIN equ_formation_cabinet cab ON cab.cabinet_id = ch.cabinet_id
    JOIN mes_cell_instance c ON c.cell_code = l.cell_code
    JOIN qms_inspection_result i ON i.cell_code = l.cell_code AND i.is_final = TRUE%s
    GROUP BY ch.channel_id, ch.channel_index, ch.channel_status,
             cab.cabinet_id, cab.cabinet_code, c.batch_no
"""

# Q8：机柜台账 + 有效通道数。active_channels 与 v_cabinet_utilization 同口径
# （状态为 NORMAL 的通道数）
_SQL_CABINETS = """
    SELECT cab.cabinet_id, cab.cabinet_code, cab.cabinet_type, cab.run_status,
           cab.total_channels,
           SUM(CASE WHEN ch.channel_status = 'NORMAL' THEN 1 ELSE 0 END)
             AS active_channels
    FROM equ_formation_cabinet cab
    LEFT JOIN equ_cabinet_channel ch ON ch.cabinet_id = cab.cabinet_id
    GROUP BY cab.cabinet_id, cab.cabinet_code, cab.cabinet_type, cab.run_status,
             cab.total_channels
    ORDER BY cab.cabinet_code
"""

_SQL_BATCH_TREND = """
    SELECT DATE(i.inspected_time) AS inspect_date, i.allocated_grade,
           COUNT(*) AS qty,
           SUM(CASE WHEN i.is_qualified THEN 1 ELSE 0 END) AS qualified_qty,
           SUM(CASE WHEN NOT i.is_qualified THEN 1 ELSE 0 END) AS unqualified_qty
    FROM qms_inspection_result i
    JOIN mes_cell_instance c ON c.cell_code = i.cell_code
    WHERE i.is_final = TRUE%s
    GROUP BY DATE(i.inspected_time), i.allocated_grade
    ORDER BY inspect_date DESC
"""

_SQL_BATCHES = """
    SELECT c.batch_no, COUNT(*) AS inspected_count
    FROM qms_inspection_result i
    JOIN mes_cell_instance c ON c.cell_code = i.cell_code
    WHERE i.is_final = TRUE%s
    GROUP BY c.batch_no
"""

_SQL_BATCH_MASTER = """
    SELECT batch_no, planned_start_time, actual_start_time
    FROM mes_production_batch
    WHERE batch_no = ANY(%s)
    ORDER BY batch_no
"""

_SQL_RETESTED_CELLS = """
    SELECT COUNT(*) AS retest_cells
    FROM (
        SELECT i.cell_code
        FROM qms_inspection_result i
        JOIN mes_cell_instance c ON c.cell_code = i.cell_code
        WHERE 1 = 1%s
        GROUP BY i.cell_code
        HAVING COUNT(*) > 1
    ) r
"""

# 最终记录为复测（inspection_no > 1）且相对首次检测降档的电芯
_SQL_RETEST_CHANGES = """
    SELECT f.cell_code, c.batch_no, p.allocated_grade AS first_grade,
           f.inspection_no, f.allocated_grade AS final_grade,
           f.disposal_action AS final_disposal, f.inspected_time AS final_time
    FROM qms_inspection_result f
    JOIN qms_inspection_result p
      ON p.cell_code = f.cell_code AND p.inspection_no = 1
    JOIN mes_cell_instance c ON c.cell_code = f.cell_code
    WHERE f.is_final = TRUE AND f.inspection_no > 1%s
    ORDER BY f.inspected_time DESC, f.cell_code
    LIMIT %s
"""

_SQL_RETEST_DOWNGRADED = """
    SELECT COUNT(*) AS cnt
    FROM qms_inspection_result f
    JOIN qms_inspection_result p
      ON p.cell_code = f.cell_code AND p.inspection_no = 1
    JOIN mes_cell_instance c ON c.cell_code = f.cell_code
    WHERE f.is_final = TRUE AND f.inspection_no > 1
      AND p.allocated_grade IN ('A','B')
      AND f.allocated_grade NOT IN ('A','B')%s
"""

_SQL_RULES_FOR_MODELS = """
    SELECT sr.rule_id, sr.model_id, sr.grade_name, sr.min_capacity, sr.max_capacity,
           sr.max_acir, sr.max_k_value, sr.priority
    FROM qms_sorting_rule sr
    WHERE %s AND sr.model_id = ANY(%%s)
    ORDER BY sr.model_id, sr.priority, sr.rule_id
""" % _RULE_EFFECTIVE

# 一个绑定会按工步登记多条曲线引用：按工步文档数控制预算（AI_CURVE_EVIDENCE_MAX_DOCS）。
# 取数顺序用 bind_id 取模打散：预算不足时若按 bind_id 升序截断，只会取到最早的一批曲线，
# 它们往往集中在少数机柜，机柜级相关性就失效了。
# （取模用 mod() 而不用 % 运算符：SQL 文本里的 % 会被 psycopg2 当成参数占位符）
_SQL_CURVE_BINDS = """
    SELECT r.bind_id, b.cell_code, COUNT(*) AS docs
    FROM mes_process_curve_ref r
    JOIN mes_channel_bind_log b ON b.bind_id = r.bind_id
    JOIN mes_cell_instance c ON c.cell_code = b.cell_code
    WHERE r.curve_status = 'AVAILABLE'%s
    GROUP BY r.bind_id, b.cell_code
    ORDER BY mod(r.bind_id, 7919), r.bind_id
    LIMIT %s
"""

_SQL_BIND_CABINETS = """
    SELECT b.bind_id, ch.channel_id, ch.channel_index, cab.cabinet_code
    FROM mes_channel_bind_log b
    JOIN equ_cabinet_channel ch ON ch.channel_id = b.channel_id
    JOIN equ_formation_cabinet cab ON cab.cabinet_id = ch.cabinet_id
    WHERE b.bind_id = ANY(%s)
"""


def _pivot_daily(rows: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """日 × 档位行 → 升序的日不良率序列。"""
    by_date: Dict[str, Dict[str, int]] = {}
    for row in rows:
        date = _iso(row.get("inspect_date"))
        bucket = by_date.setdefault(date, {"qty": 0, "unqualified": 0})
        bucket["qty"] += _int(row.get("qty"))
        bucket["unqualified"] += _int(row.get("unqualified_qty"))
    daily = []
    for date in sorted(by_date):
        qty = by_date[date]["qty"]
        unqualified = by_date[date]["unqualified"]
        daily.append({
            "date": date,
            "qty": qty,
            "unqualified": unqualified,
            "defect_rate_pct": analysis.rate_pct(unqualified, qty)
        })
    return daily[-TREND_DAYS:]


def _stat_block(
    count: int, total: Optional[Decimal], total_square: Optional[Decimal],
    minimum: Any, maximum: Any, digits: int
) -> Dict[str, Any]:
    average = _float(total / Decimal(count), digits) if count and total is not None else None
    std = analysis.sample_std(total, total_square, count)
    return {
        "avg": average,
        "std": analysis.round_half_up(std, digits) if std is not None else None,
        "min": _float(minimum, digits),
        "max": _float(maximum, digits)
    }


def _bounds_payload(
    rows: List[Dict[str, Any]], model_ids: Optional[List[str]] = None
) -> List[Dict[str, Any]]:
    """A/B 档合并后的合格包络；给定 model_ids 时只保留范围内的型号。"""
    scoped = set(model_ids or [])
    return [
        {
            "model_id": str(row["model_id"]),
            "cap_min_ah": _float(row["cap_floor_ah"], 3),
            "cap_max_ah": _float(row["cap_ceil_ah"], 3),
            "max_acir_mohm": _float(row["acir_max_mohm"], 4),
            "max_k_mv_h": _float(row["k_max_mv_h"], 4)
        }
        for row in rows
        if not scoped or str(row["model_id"]) in scoped
    ]


class QualityAnalysisService:
    """按范围采集 AI 简报需要的全部聚合指标。"""

    @staticmethod
    def collect(batch_no: Optional[str] = None) -> Dict[str, Any]:
        """返回 {"metrics": ..., "rules": [...], "qualified_bounds": [...], "timings_ms": {...}}。

        batch_no 为 None 表示全局范围。
        """
        timings: Dict[str, int] = {}
        where, params = _scope_filter(batch_no)

        if batch_no and vastbase.query_one(
            "SELECT 1 AS ok FROM mes_production_batch WHERE batch_no = %s",
            (batch_no,)
        ) is None:
            # 与 GET /api/dashboard/summary 的行为一致（契约 §2.8 第 5 条）
            raise not_found("批次不存在：%s" % batch_no)

        bounds_rows = _run(_SQL_QUALIFIED_BOUNDS, [], timings, "qualified_bounds")
        model_rows = _run(_SQL_MODEL_STATS % where, params, timings, "model_stats")
        model_ids = [str(row["model_id"]) for row in model_rows]

        # 没有任何最终检测数据时不必再跑后续聚合（结果必然为空）
        if not model_rows:
            return {
                "metrics": QualityAnalysisService._empty_metrics(batch_no),
                "rules": [],
                "qualified_bounds": [],
                "timings_ms": timings
            }

        # ---- Q3 不良类型 ----
        defect_rows = _run(
            _SQL_DEFECT_TYPES % where, params, timings, "defect_types"
        )

        # ---- Q4 通道质量 ----
        channel_rows = _run(
            _SQL_CHANNEL_QUALITY % (_LATEST_GRADING_BIND, where),
            params, timings, "channel_quality"
        )
        cabinet_rows = _run(_SQL_CABINETS, [], timings, "cabinets")

        # ---- 趋势、批次、复测 ----
        if batch_no:
            trend_rows = _run(_SQL_BATCH_TREND % where, params, timings, "daily_trend")
        else:
            started = time.perf_counter()
            try:
                trend_rows = DashboardService.daily(TREND_DAYS * 6)
            except AppError:
                raise
            except psycopg2.Error as exc:
                raise vastbase_unavailable(
                    "质量指标聚合失败（daily）：%s" % str(exc).split("\n")[0][:200]
                )
            timings["daily_trend"] = int((time.perf_counter() - started) * 1000)
        batch_rows = _run(_SQL_BATCHES % where, params, timings, "batches")
        retest_count = _run(
            _SQL_RETESTED_CELLS % where, params, timings, "retested_cells"
        )
        retest_changes = _run(
            _SQL_RETEST_CHANGES % (where, "%s"),
            params + [RETEST_CHANGE_LIMIT], timings, "retest_changes"
        )
        retest_downgraded = _run(
            _SQL_RETEST_DOWNGRADED % where, params, timings, "retest_downgraded"
        )

        batch_numbers = sorted(str(row["batch_no"]) for row in batch_rows)
        batch_master = _run(
            _SQL_BATCH_MASTER, [batch_numbers], timings, "batch_master"
        ) if batch_numbers else []
        rule_rows = _run(
            _SQL_RULES_FOR_MODELS, [model_ids], timings, "rules_for_models"
        ) if model_ids else []

        bounds = {
            str(row["model_id"]): row for row in bounds_rows
        }
        metrics = QualityAnalysisService._assemble(
            batch_no=batch_no,
            bounds=bounds,
            model_rows=model_rows,
            defect_rows=defect_rows,
            channel_rows=channel_rows,
            cabinet_rows=cabinet_rows,
            daily=_pivot_daily(trend_rows),
            batch_rows=batch_rows,
            batch_master=batch_master,
            retest_cells=_int(retest_count[0]["retest_cells"]) if retest_count else 0,
            retest_changes=retest_changes,
            retest_downgraded=_int(retest_downgraded[0]["cnt"]) if retest_downgraded else 0
        )

        # ---- 温度证据（可选、可失败） ----
        metrics["temperature_evidence"] = QualityAnalysisService._temperature_evidence(
            batch_no=batch_no,
            inspected=_int(metrics["kpi"]["inspected_count"]),
            model_ids=model_ids,
            cabinets=metrics["equipment"]["cabinets"],
            channels=metrics["equipment"]["channels"],
            timings=timings
        )

        rules = [
            {
                "rule_id": str(row["rule_id"]),
                "model_id": str(row["model_id"]),
                "grade": str(row["grade_name"]),
                "cap_min_ah": _float(row["min_capacity"], 3),
                "cap_max_ah": _float(row["max_capacity"], 3),
                "max_acir_mohm": _float(row["max_acir"], 4),
                "max_k_mv_h": _float(row["max_k_value"], 4),
                "priority": _int(row["priority"])
            }
            for row in rule_rows
        ]
        return {
            "metrics": metrics,
            "rules": rules,
            # 只保留范围内型号的合格包络：范围外型号的阈值对本次诊断没有意义，
            # 放进提示词反而可能被模型误当作本次数据的判定线
            "qualified_bounds": _bounds_payload(bounds_rows, model_ids),
            "timings_ms": timings
        }

    # ------------------------------------------------------------------
    # 组装
    # ------------------------------------------------------------------
    @staticmethod
    def _assemble(
        *,
        batch_no: Optional[str],
        bounds: Dict[str, Dict[str, Any]],
        model_rows: List[Dict[str, Any]],
        defect_rows: List[Dict[str, Any]],
        channel_rows: List[Dict[str, Any]],
        cabinet_rows: List[Dict[str, Any]],
        daily: List[Dict[str, Any]],
        batch_rows: List[Dict[str, Any]],
        batch_master: List[Dict[str, Any]],
        retest_cells: int,
        retest_changes: List[Dict[str, Any]],
        retest_downgraded: int
    ) -> Dict[str, Any]:
        # ---- KPI：与 DashboardService.summary 同口径 ----
        inspected = sum(_int(row["inspected_count"]) for row in model_rows)
        qualified = sum(_int(row["qualified_count"]) for row in model_rows)
        unqualified = sum(_int(row["unqualified_count"]) for row in model_rows)

        grade_counts = {
            "A": sum(_int(row["grade_a"]) for row in model_rows),
            "B": sum(_int(row["grade_b"]) for row in model_rows),
            "C": sum(_int(row["grade_c"]) for row in model_rows),
            "REJECT": sum(_int(row["grade_reject"]) for row in model_rows)
        }
        # 处置构成：PASS = 最终检测数 − 其他处置（ai-material 只统计非 PASS 项）
        downgrade = sum(_int(row["downgrade_count"]) for row in model_rows)
        scrap = sum(_int(row["scrap_count"]) for row in model_rows)
        retest_disposal = sum(
            _int(row["retest_disposal_count"]) for row in model_rows
        )
        disposal_counts = {
            "PASS": inspected - downgrade - scrap - retest_disposal,
            "DOWNGRADE": downgrade,
            "SCRAP": scrap,
            "RETEST": retest_disposal
        }

        kpi = {
            "inspected_count": inspected,
            "qualified_count": qualified,
            "unqualified_count": unqualified,
            "qualified_rate_pct": analysis.rate_pct(qualified, inspected),
            "defect_rate_pct": analysis.rate_pct(unqualified, inspected),
            "reject_rate_pct": analysis.rate_pct(grade_counts["REJECT"], inspected),
            "grade_distribution": dict(grade_counts),
            "grade_pct": {
                grade: analysis.rate_pct(count, inspected)
                for grade, count in grade_counts.items()
            },
            "disposal": disposal_counts
        }

        # ---- 分型号测量统计 ----
        models = []
        for row in model_rows:
            model_id = str(row["model_id"])
            count = _int(row["inspected_count"])
            bound = bounds.get(model_id) or {}
            capacity = _stat_block(
                count, _num(row["sum_capacity"]), _num(row["sumsq_capacity"]),
                row["min_capacity"], row["max_capacity"], 3
            )
            capacity["lsl"] = _float(bound.get("cap_floor_ah"), 3)
            capacity["usl"] = _float(bound.get("cap_ceil_ah"), 3)
            capacity["cpk"] = analysis.process_cpk(
                capacity["avg"], capacity["std"], capacity["lsl"], capacity["usl"]
            )
            models.append({
                "model_id": model_id,
                "inspected_count": count,
                "qualified_count": _int(row["qualified_count"]),
                "unqualified_count": _int(row["unqualified_count"]),
                "capacity_ah": capacity,
                "acir_mohm": _stat_block(
                    count, _num(row["sum_acir"]), _num(row["sumsq_acir"]),
                    row["min_acir"], row["max_acir"], 4
                ),
                "k_mv_h": _stat_block(
                    count, _num(row["sum_k"]), _num(row["sumsq_k"]),
                    row["min_k"], row["max_k"], 5
                ),
                "first_inspected_at": _iso(row["first_inspected_at"]),
                "last_inspected_at": _iso(row["last_inspected_at"])
            })
        primary_model = max(
            models, key=lambda item: item["inspected_count"]
        )["model_id"] if models else None

        # ---- 不良类型 ----
        primary: Dict[str, int] = {}
        multi_label = {key: 0 for key in DEFECT_KEYS}
        by_grade: Dict[str, Dict[str, int]] = {}
        for row in defect_rows:
            primary_type = str(row["primary_type"])
            count = _int(row["cnt"])
            primary[primary_type] = primary.get(primary_type, 0) + count
            for key, column in (
                ("CAPACITY_LOW", "cap_low"), ("CAPACITY_HIGH", "cap_high"),
                ("ACIR_HIGH", "acir_high"), ("K_HIGH", "k_high")
            ):
                multi_label[key] += _int(row[column])
            grade = str(row["allocated_grade"])
            bucket = by_grade.setdefault(grade, {})
            bucket[primary_type] = bucket.get(primary_type, 0) + count
        primary = dict(sorted(primary.items(), key=lambda item: -item[1]))
        unqualified_total = sum(primary.values())
        defect_types = {
            "unqualified_total": unqualified_total,
            "primary": primary,
            "primary_pct": {
                key: analysis.rate_pct(value, unqualified_total)
                for key, value in primary.items()
            },
            "multi_label": multi_label,
            "by_grade": {
                grade: dict(sorted(bucket.items(), key=lambda item: -item[1]))
                for grade, bucket in sorted(by_grade.items())
            }
        }

        # ---- 趋势 ----
        values = [day["defect_rate_pct"] for day in daily]
        slope = analysis.ols_slope(values)
        trend = {
            "days": len(daily),
            "slope_pp_per_day": (
                analysis.round_half_up(slope, 4) if slope is not None else None
            ),
            "daily": daily
        }

        # ---- 设备：机柜汇总 + 通道明细 ----
        cabinets: Dict[str, Dict[str, Any]] = {}
        for row in cabinet_rows:
            cabinets[str(row["cabinet_code"])] = QualityAnalysisService._empty_cabinet(
                str(row["cabinet_code"]),
                cabinet_type=row["cabinet_type"],
                run_status=row["run_status"],
                total_channels=_int(row["total_channels"]),
                active_channels=_int(row["active_channels"])
            )

        channels: Dict[int, Dict[str, Any]] = {}
        for row in channel_rows:
            channel_id = _int(row["channel_id"])
            code = str(row["cabinet_code"])
            batch = str(row["batch_no"])
            tested = _int(row["tested"])
            unqualified_here = _int(row["unqualified"])
            sum_capacity = _num(row["sum_capacity"]) or Decimal(0)
            sum_acir = _num(row["sum_acir"]) or Decimal(0)

            channel = channels.setdefault(channel_id, {
                "channel_id": channel_id,
                "channel_index": _int(row["channel_index"]),
                "channel_status": row["channel_status"],
                "cabinet_code": code,
                "tested": 0,
                "unqualified": 0,
                "avg_capacity_ah": None,
                "batches": {}
            })
            channel["tested"] += tested
            channel["unqualified"] += unqualified_here
            slot = channel["batches"].setdefault(
                batch, {"tested": 0, "unqualified": 0, "_sum": Decimal(0)}
            )
            slot["tested"] += tested
            slot["unqualified"] += unqualified_here
            slot["_sum"] += sum_capacity

            cabinet = cabinets.setdefault(
                code, QualityAnalysisService._empty_cabinet(code)
            )
            cabinet["tested"] += tested
            cabinet["unqualified"] += unqualified_here
            cabinet.setdefault("_sum_capacity", Decimal(0))
            cabinet["_sum_capacity"] += sum_capacity
            cabinet.setdefault("_sum_acir", Decimal(0))
            cabinet["_sum_acir"] += sum_acir
            cabinet_slot = cabinet["by_batch"].setdefault(
                batch, {"tested": 0, "unqualified": 0, "_sum": Decimal(0)}
            )
            cabinet_slot["tested"] += tested
            cabinet_slot["unqualified"] += unqualified_here
            cabinet_slot["_sum"] += sum_capacity

        channel_list = []
        for channel_id in sorted(channels):
            channel = channels[channel_id]
            if channel["tested"]:
                channel["avg_capacity_ah"] = _float(
                    sum(slot["_sum"] for slot in channel["batches"].values())
                    / Decimal(channel["tested"]), 3
                )
            for slot in channel["batches"].values():
                slot["avg_capacity_ah"] = _float(
                    slot.pop("_sum") / Decimal(slot["tested"]), 3
                ) if slot["tested"] else None
            channel_list.append(channel)

        cabinet_list = []
        for code in sorted(cabinets):
            cabinet = cabinets[code]
            tested = cabinet["tested"]
            if tested:
                cabinet["avg_capacity_ah"] = _float(
                    cabinet["_sum_capacity"] / Decimal(tested), 3
                )
                cabinet["avg_acir_mohm"] = _float(
                    cabinet["_sum_acir"] / Decimal(tested), 4
                )
            cabinet.pop("_sum_capacity", None)
            cabinet.pop("_sum_acir", None)
            for slot in cabinet["by_batch"].values():
                slot["avg_capacity_ah"] = _float(
                    slot.pop("_sum") / Decimal(slot["tested"]), 3
                ) if slot["tested"] else None
            cabinet_list.append(cabinet)

        equipment = {
            "cabinets": cabinet_list,
            "channels": channel_list,
            "cabinet_count": len(cabinet_list)
        }

        # ---- 复测 ----
        changes = [
            {
                "cell_code": str(row["cell_code"]),
                "batch_no": str(row["batch_no"]),
                "first_grade": str(row["first_grade"]),
                "final_grade": str(row["final_grade"]),
                "final_disposal": str(row["final_disposal"]),
                "inspected_at": _iso(row["final_time"])
            }
            for row in retest_changes
        ]
        retest = {
            "retest_cells": retest_cells,
            # 保留 3 位小数：复测率通常只有十万分之几
            "retest_rate_pct": analysis.rate_pct(retest_cells, inspected, 3),
            "downgraded_after_retest": retest_downgraded,
            "changes": changes,
            "changes_truncated": retest_downgraded > len(changes)
        }

        # ---- 范围内的批次（按计划开始时间排序，用于跨批次持续性判断）----
        master = {str(row["batch_no"]): row for row in batch_master}
        ordered_batches = sorted(
            (str(row["batch_no"]) for row in batch_rows),
            key=lambda number: (
                master.get(number, {}).get("planned_start_time") is None,
                master.get(number, {}).get("planned_start_time"),
                number
            )
        )
        counts = {str(row["batch_no"]): _int(row["inspected_count"]) for row in batch_rows}
        scope = {
            "batch_no": batch_no,
            "batches": [
                {"batch_no": number, "inspected_count": counts[number]}
                for number in ordered_batches
            ],
            "model_ids": [model["model_id"] for model in models]
        }

        # ---- 数据质量 ----
        missing_rules = [
            model["model_id"] for model in models
            if model["model_id"] not in bounds
        ]
        data_quality = {
            "pending_rows": sum(_int(row["pending_rows"]) for row in model_rows),
            "inconsistent_rows": sum(
                _int(row["inconsistent_rows"]) for row in model_rows
            ),
            "models_without_qualified_rule": missing_rules,
            "retained_retest_disposal": sum(
                _int(row["retest_disposal_count"]) for row in model_rows
            )
        }

        return {
            "kpi": kpi,
            "measurement": {
                "primary_model_id": primary_model,
                "models": models
            },
            "defect_types": defect_types,
            "trend": trend,
            "equipment": equipment,
            "retest": retest,
            "scope": scope,
            "data_quality": data_quality
        }

    @staticmethod
    def _empty_cabinet(
        code: str,
        cabinet_type: Optional[str] = None,
        run_status: Optional[str] = None,
        total_channels: Optional[int] = None,
        active_channels: Optional[int] = None
    ) -> Dict[str, Any]:
        """机柜汇总的初始结构；停用率 = (总通道数 - 有效通道数) / 总通道数。"""
        disabled_rate = (
            analysis.rate_pct(max(total_channels - active_channels, 0), total_channels)
            if total_channels and active_channels is not None else 0.0
        )
        return {
            "cabinet_code": code,
            "cabinet_type": cabinet_type,
            "run_status": run_status,
            "total_channels": total_channels,
            "active_channels": active_channels,
            "disabled_rate_pct": disabled_rate,
            "tested": 0,
            "unqualified": 0,
            "avg_capacity_ah": None,
            "avg_acir_mohm": None,
            "by_batch": {}
        }

    @staticmethod
    def _empty_metrics(batch_no: Optional[str]) -> Dict[str, Any]:
        """范围内没有最终检测数据时的空指标（此时不再执行后续聚合）。"""
        return {
            "kpi": {
                "inspected_count": 0,
                "qualified_count": 0,
                "unqualified_count": 0,
                "qualified_rate_pct": 0.0,
                "defect_rate_pct": 0.0,
                "reject_rate_pct": 0.0,
                "grade_distribution": {grade: 0 for grade in GRADES},
                "grade_pct": {grade: 0.0 for grade in GRADES},
                "disposal": {action: 0 for action in DISPOSALS}
            },
            "measurement": {"primary_model_id": None, "models": []},
            "defect_types": {
                "unqualified_total": 0, "primary": {}, "primary_pct": {},
                "multi_label": {key: 0 for key in DEFECT_KEYS}, "by_grade": {}
            },
            "trend": {"days": 0, "slope_pp_per_day": None, "daily": []},
            "equipment": {"cabinets": [], "channels": [], "cabinet_count": 0},
            "retest": {
                "retest_cells": 0, "retest_rate_pct": 0.0,
                "downgraded_after_retest": 0, "changes": [], "changes_truncated": False
            },
            "scope": {"batch_no": batch_no, "batches": [], "model_ids": []},
            "data_quality": {
                "pending_rows": 0, "inconsistent_rows": 0,
                "models_without_qualified_rule": [], "retained_retest_disposal": 0
            },
            "temperature_evidence": {
                "status": "no_data", "curve_binds": 0, "curve_cells": 0,
                "cells_in_scope": 0, "coverage_pct": 0.0, "doc_cap_reached": False,
                "temp_alert_c": None, "cabinets": [], "correlation": None,
                "channel_correlation": None, "limit_code": None, "detail": None
            }
        }

    # ------------------------------------------------------------------
    # 温度证据（MongoDB 曲线，可选、可失败）
    # ------------------------------------------------------------------
    @staticmethod
    def _curve_bind_budget(batch_no: Optional[str], budget: int) -> Dict[str, Any]:
        """按工步文档预算选取范围内的曲线绑定。

        一个绑定会登记多个工步（每个工步一条曲线文档）。返回
        {"bind_ids": [...], "cells": 覆盖电芯数, "cap_reached": 是否因预算截断}。
        """
        where, params = _scope_filter(batch_no)
        rows = _run(
            _SQL_CURVE_BINDS % (where, "%s"),
            params + [budget + 1], {}, "curve_refs"
        )
        bind_ids: List[int] = []
        cells = set()
        used_docs = 0
        for row in rows:
            docs = _int(row["docs"])
            # 每个绑定至少 1 个工步，所以最多只会多取一行
            if bind_ids and used_docs + docs > budget:
                break
            bind_ids.append(int(row["bind_id"]))
            cells.add(str(row["cell_code"]))
            used_docs += docs
        return {
            "bind_ids": bind_ids,
            "cells": len(cells),
            "cap_reached": len(bind_ids) < len(rows)
        }

    @staticmethod
    def _step_temperature_limits(
        model_ids: List[str]
    ) -> Dict[Tuple[str, int], float]:
        """启用工艺模板里各工序工步的温度上限：{(process_type, step_no): 上限℃}。

        同一工步对应多个启用模板时取最小值（最严格）。Mongo 不可用时返回空字典，
        由调用方回退到配置的 AI_CURVE_TEMP_ALERT_C。
        """
        limits: Dict[Tuple[str, int], float] = {}
        try:
            cursor = mongodb.get_collection(TEMPLATE_COLLECTION).find(
                {"is_active": True, "model_id": {"$in": model_ids}},
                {"process_type": 1, "steps.step_no": 1,
                 "steps.temperature_max_c": 1}
            )
            for document in cursor:
                process_type = str(document.get("process_type"))
                for step in document.get("steps") or []:
                    if step.get("temperature_max_c") is None:
                        continue
                    key = (process_type, _int(step.get("step_no")))
                    value = float(step["temperature_max_c"])
                    limits[key] = min(value, limits.get(key, value))
        except PyMongoError:
            return {}
        return limits

    @staticmethod
    def _curve_step_rows(bind_ids: List[int]) -> List[Dict[str, Any]]:
        """每个工步一条：该工步曲线的平均/最高温度（在库内聚合，不把采样点取回）。"""
        pipeline = [
            {"$match": {
                "bind_id": {"$in": bind_ids},
                "is_archived": {"$ne": True}
            }},
            {"$project": {
                "bind_id": 1, "process_type": 1, "step_no": 1,
                "temp_avg_c": {"$avg": "$points.temperature_c"},
                "temp_max_c": {"$max": "$points.temperature_c"}
            }},
            {"$match": {"temp_max_c": {"$ne": None}}}
        ]
        return list(mongodb.get_collection(CURVE_COLLECTION).aggregate(
            pipeline, allowDiskUse=True, maxTimeMS=8000
        ))

    @staticmethod
    def _temperature_evidence(
        *,
        batch_no: Optional[str],
        inspected: int,
        model_ids: List[str],
        cabinets: List[Dict[str, Any]],
        channels: List[Dict[str, Any]],
        timings: Dict[str, int]
    ) -> Dict[str, Any]:
        """曲线温度证据。

        status：disabled / no_curves / insufficient_coverage / sampled / ok / unavailable。
        覆盖率不足时仍返回已采集的机柜温度，但相关性不参与诊断
        （analysis._temperature 只在 ok / sampled 下执行）。
        """
        fallback_alert = settings.AI_CURVE_TEMP_ALERT_C
        started = time.perf_counter()

        def block(status: str, **extra: Any) -> Dict[str, Any]:
            data: Dict[str, Any] = {
                "status": status,
                "curve_binds": 0,
                "curve_cells": 0,
                "cells_in_scope": inspected,
                "coverage_pct": 0.0,
                "doc_cap_reached": False,
                "temp_alert_c": None,
                "cabinets": [],
                "correlation": None,
                "channel_correlation": None,
                "limit_code": None,
                "detail": None
            }
            data.update(extra)
            return data

        def finish(data: Dict[str, Any]) -> Dict[str, Any]:
            timings["temperature_evidence"] = int(
                (time.perf_counter() - started) * 1000
            )
            return data

        if not settings.AI_CURVE_EVIDENCE_ENABLED:
            return finish(block(
                "disabled",
                limit_code="CURVE_EVIDENCE_DISABLED",
                detail="温度证据采集已关闭，未评估温度与容量的相关性"
            ))

        try:
            budget = max(settings.AI_CURVE_EVIDENCE_MAX_DOCS, 1)
            selection = QualityAnalysisService._curve_bind_budget(batch_no, budget)
            bind_ids = selection["bind_ids"]
            curve_cells = selection["cells"]
            coverage = analysis.rate_pct(curve_cells, inspected)
            if not bind_ids:
                return finish(block(
                    "no_curves", coverage_pct=coverage,
                    limit_code="CURVE_COVERAGE_INSUFFICIENT",
                    detail="范围内没有已登记可用的化成/分容曲线，无法评估温度与容量的相关性"
                ))

            step_rows = QualityAnalysisService._curve_step_rows(bind_ids)
            if not step_rows:
                return finish(block(
                    "no_curves", curve_cells=curve_cells, coverage_pct=coverage,
                    limit_code="CURVE_COVERAGE_INSUFFICIENT",
                    detail="范围内的曲线引用没有对应的采样数据，无法评估温度与容量的相关性"
                ))
            owner_rows = _run(_SQL_BIND_CABINETS, [bind_ids], {}, "bind_cabinets")
            owners = {int(row["bind_id"]): row for row in owner_rows}

            # 工步 → 绑定：平均温度取各工步平均值的均值；超温按各工步自己的工艺上限判断
            # （各工步上限并不相同，用统一阈值会对上限较宽的工步误报）
            limits = QualityAnalysisService._step_temperature_limits(model_ids)
            used_limits: List[float] = []
            binds: Dict[int, Dict[str, Any]] = {}
            for row in step_rows:
                average = _float(row.get("temp_avg_c"), 2)
                maximum = _float(row.get("temp_max_c"), 2)
                if average is None or maximum is None:
                    continue
                key = (str(row.get("process_type")), _int(row.get("step_no")))
                limit = limits.get(key, fallback_alert)
                used_limits.append(limit)
                entry = binds.setdefault(int(row["bind_id"]), {
                    "temps": [], "temp_max_c": None, "over": []
                })
                entry["temps"].append(average)
                if entry["temp_max_c"] is None or maximum > entry["temp_max_c"]:
                    entry["temp_max_c"] = maximum
                if maximum > limit:
                    entry["over"].append({
                        "process_type": key[0], "step_no": key[1],
                        "temp_max_c": maximum, "limit_c": limit
                    })
            alert = min(used_limits) if used_limits else fallback_alert

            curve_cabinets: Dict[str, Dict[str, Any]] = {}
            curve_channels: Dict[int, Dict[str, Any]] = {}
            for bind_id, entry in binds.items():
                owner = owners.get(bind_id)
                if owner is None:
                    continue
                temperature = _float(
                    sum(entry["temps"]) / len(entry["temps"]), 2
                )
                if temperature is None:
                    continue
                code = str(owner["cabinet_code"])
                bucket = curve_cabinets.setdefault(code, {
                    "temperatures": [], "temp_max_c": None,
                    "over": [], "curve_binds": 0
                })
                bucket["temperatures"].append(temperature)
                bucket["curve_binds"] += 1
                if (bucket["temp_max_c"] is None
                        or entry["temp_max_c"] > bucket["temp_max_c"]):
                    bucket["temp_max_c"] = entry["temp_max_c"]
                bucket["over"].extend(entry["over"])

                slot = curve_channels.setdefault(int(owner["channel_id"]), {
                    "temperatures": []
                })
                slot["temperatures"].append(temperature)

            evidence_cabinets = []
            for code in sorted(curve_cabinets):
                bucket = curve_cabinets[code]
                # 超温最严重的工步（超出上限最多）
                hot_step = max(
                    bucket["over"],
                    key=lambda item: item["temp_max_c"] - item["limit_c"]
                ) if bucket["over"] else None
                evidence_cabinets.append({
                    "cabinet_code": code,
                    "curve_binds": bucket["curve_binds"],
                    "temp_avg_c": _float(
                        sum(bucket["temperatures"]) / len(bucket["temperatures"]), 2
                    ),
                    "temp_max_c": bucket["temp_max_c"],
                    "over_temp_steps": len(bucket["over"]),
                    "hot_step": hot_step
                })

            capacity_by_cabinet = {
                cabinet["cabinet_code"]: cabinet.get("avg_capacity_ah")
                for cabinet in cabinets
            }
            pairs = [
                (item["temp_avg_c"], capacity_by_cabinet.get(item["cabinet_code"]))
                for item in evidence_cabinets
                if capacity_by_cabinet.get(item["cabinet_code"]) is not None
            ]
            correlation = QualityAnalysisService._correlation(pairs)

            capacity_by_channel = {
                channel["channel_id"]: channel.get("avg_capacity_ah")
                for channel in channels
            }
            channel_pairs = [
                (
                    _float(
                        sum(slot["temperatures"]) / len(slot["temperatures"]), 2
                    ),
                    capacity_by_channel.get(channel_id)
                )
                for channel_id, slot in curve_channels.items()
                if capacity_by_channel.get(channel_id) is not None
            ]
            # 通道级配对要有足够多的通道才有意义，样本不足时不给结论
            channel_correlation = (
                QualityAnalysisService._correlation(channel_pairs)
                if len(channel_pairs) >= 30 else None
            )

            common = {
                "curve_binds": len(
                    [bind_id for bind_id in binds if bind_id in owners]
                ),
                "curve_cells": curve_cells,
                "coverage_pct": coverage,
                "doc_cap_reached": selection["cap_reached"],
                "temp_alert_c": alert,
                "cabinets": evidence_cabinets,
                "correlation": correlation,
                "channel_correlation": channel_correlation
            }
            if curve_cells < settings.AI_ANALYSIS_MIN_SAMPLE:
                return finish(block(
                    "insufficient_coverage", **common,
                    limit_code="CURVE_COVERAGE_INSUFFICIENT",
                    detail=(
                        "范围内仅 %d 颗电芯有可用曲线（覆盖率 %s%%），样本过少，"
                        "未评估温度与容量的相关性"
                        % (curve_cells, analysis.fmt(coverage))
                    )
                ))
            if coverage < 50.0:
                return finish(block(
                    "sampled", **common,
                    limit_code="CURVE_COVERAGE_PARTIAL",
                    detail=(
                        "曲线为抽样证据：%d/%d 颗电芯有可用曲线（覆盖率 %s%%），"
                        "温度相关结论仅供排查参考"
                        % (curve_cells, inspected, analysis.fmt(coverage))
                    )
                ))
            return finish(block("ok", **common))
        except AppError as exc:
            # 主流程的采集已经成功；温度证据失败只记录缺口，不阻断简报
            logger.warning("温度证据采集失败：%s", exc.msg)
            return finish(block(
                "unavailable",
                limit_code="CURVE_EVIDENCE_UNAVAILABLE",
                detail="曲线数据暂时不可用，未评估温度与容量的相关性（%s）"
                       % exc.msg[:80]
            ))
        except Exception as exc:  # pymongo / 聚合管道等任何异常都不阻断简报
            logger.warning(
                "温度证据采集失败：%s", str(exc)[:200], exc_info=True
            )
            return finish(block(
                "unavailable",
                limit_code="CURVE_EVIDENCE_UNAVAILABLE",
                detail="曲线数据暂时不可用，未评估温度与容量的相关性"
            ))

    @staticmethod
    def _correlation(
        pairs: List[Tuple[Optional[float], Optional[float]]]
    ) -> Optional[Dict[str, Any]]:
        """配对的皮尔逊相关系数及显著性；样本不足时 coefficient 为 None。"""
        xs = [pair[0] for pair in pairs if pair[0] is not None and pair[1] is not None]
        ys = [pair[1] for pair in pairs if pair[0] is not None and pair[1] is not None]
        count = len(xs)
        coefficient = analysis.pearson(xs, ys)
        p_value = analysis.fisher_z_p_value(coefficient, count)
        return {
            "n": count,
            "coefficient": (
                analysis.round_half_up(coefficient, 3)
                if coefficient is not None else None
            ),
            "p_value": p_value,
            "significant": bool(p_value is not None and p_value < 0.05)
        }
