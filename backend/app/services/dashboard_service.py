"""统计看板服务（Vastbase）：全部读视图，供 C 的页面与 B 的 AI 模块消费。

数据源：
- v_daily_production_summary  日 × 档位产量与合格/不合格数
- v_cabinet_utilization       机柜有效通道数 / 测试次数 / 平均通道负载
- v_cell_trace                不良清单（disposal_action <> 'PASS'）
- ai-material                 聚合 JSON（档位分布 / 不良构成 / 机柜状态），
                              只读，不修改任何质量判定（AI 仅输出建议）
"""

from datetime import datetime
from typing import Any, Dict, Optional

from app.core.errors import not_found
from app.db.vastbase import vastbase


class DashboardService:

    @staticmethod
    def summary(batch_no: Optional[str] = None) -> Dict[str, Any]:
        """全局/批次看板 KPI。

        口径：
        - total_cells：mes_cell_instance 数量（含未检测电芯）；
        - inspected_count：qms_inspection_result 中 is_final=TRUE 的记录数；
        - 合格率分母只使用已检测电芯，未检测电芯不计入不合格；
        - 档位统计与 v_batch_grade_summary 的 A/B/C/REJECT 口径一致。
        """

        if batch_no:
            exists = vastbase.query_one(
                "SELECT 1 AS ok FROM mes_production_batch WHERE batch_no = %s",
                (batch_no,)
            )
            if exists is None:
                raise not_found("批次不存在：%s" % batch_no)

        where = " WHERE c.batch_no = %s" if batch_no else ""
        params = [batch_no] if batch_no else []

        total_row = vastbase.query_one(
            "SELECT COUNT(*) AS c FROM mes_cell_instance c" + where,
            params
        )
        total_cells = int((total_row or {}).get("c") or 0)

        row = vastbase.query_one(
            """SELECT
                   COUNT(*) AS inspected_count,
                   COALESCE(SUM(CASE WHEN i.is_qualified THEN 1 ELSE 0 END),0)
                     AS qualified_count,
                   COALESCE(SUM(CASE WHEN NOT i.is_qualified THEN 1 ELSE 0 END),0)
                     AS unqualified_count,
                   COALESCE(SUM(CASE WHEN i.allocated_grade='A' THEN 1 ELSE 0 END),0)
                     AS grade_a_count,
                   COALESCE(SUM(CASE WHEN i.allocated_grade='B' THEN 1 ELSE 0 END),0)
                     AS grade_b_count,
                   COALESCE(SUM(CASE WHEN i.allocated_grade='C' THEN 1 ELSE 0 END),0)
                     AS grade_c_count,
                   COALESCE(SUM(CASE WHEN i.allocated_grade='REJECT' THEN 1 ELSE 0 END),0)
                     AS reject_count,
                   ROUND(
                     100.0 * SUM(CASE WHEN i.is_qualified THEN 1 ELSE 0 END)
                     / NULLIF(COUNT(*),0), 2
                   ) AS qualified_rate_pct,
                   ROUND(
                     100.0 * SUM(CASE WHEN NOT i.is_qualified THEN 1 ELSE 0 END)
                     / NULLIF(COUNT(*),0), 2
                   ) AS defect_rate_pct
               FROM mes_cell_instance c
               JOIN mes_production_order o ON o.order_id = c.order_id
               JOIN qms_inspection_result i
                 ON i.cell_code = c.cell_code AND i.is_final = TRUE"""
            + where,
            params
        ) or {}

        inspected = int(row.get("inspected_count") or 0)
        qualified = int(row.get("qualified_count") or 0)
        unqualified = int(row.get("unqualified_count") or 0)

        return {
            "batch_no": batch_no,
            "total_cells": total_cells,
            "inspected_count": inspected,
            "qualified_count": qualified,
            "unqualified_count": unqualified,
            "qualified_rate_pct": (
                float(row["qualified_rate_pct"])
                if row.get("qualified_rate_pct") is not None
                else (round(100.0 * qualified / inspected, 2) if inspected else 0.0)
            ),
            "defect_rate_pct": (
                float(row["defect_rate_pct"])
                if row.get("defect_rate_pct") is not None
                else (round(100.0 * unqualified / inspected, 2) if inspected else 0.0)
            ),
            "grade_distribution": {
                "A": int(row.get("grade_a_count") or 0),
                "B": int(row.get("grade_b_count") or 0),
                "C": int(row.get("grade_c_count") or 0),
                "REJECT": int(row.get("reject_count") or 0)
            }
        }

    @staticmethod
    def daily(limit: int = 60):
        return vastbase.query_all(
            "SELECT inspect_date, allocated_grade, qty, qualified_qty, unqualified_qty "
            "FROM v_daily_production_summary ORDER BY inspect_date DESC LIMIT %s",
            (limit,)
        )

    @staticmethod
    def cabinets():
        return vastbase.query_all(
            "SELECT cabinet_id, cabinet_code, cabinet_type, total_channels, "
            "active_channels, test_times, avg_loads_per_channel "
            "FROM v_cabinet_utilization ORDER BY cabinet_code"
        )

    @staticmethod
    def defect_list(limit: int = 200):
        return vastbase.query_all(
            """SELECT cell_code, batch_no, order_no, model_id, inspection_no,
                      actual_capacity, allocated_grade, disposal_action,
                      inspected_time
               FROM v_cell_trace
               WHERE disposal_action <> 'PASS'
               ORDER BY inspected_time DESC LIMIT %s""",
            (limit,)
        )

    @staticmethod
    def ai_material(batch_no: Optional[str] = None) -> Dict[str, Any]:
        if batch_no:
            grades = vastbase.query_all(
                """SELECT i.allocated_grade AS grade, COUNT(*) AS cnt,
                          ROUND(100.0*COUNT(*)/SUM(COUNT(*)) OVER (), 2) AS pct
                   FROM qms_inspection_result i
                   JOIN mes_cell_instance c ON c.cell_code = i.cell_code
                   WHERE c.batch_no = %s AND i.is_final = TRUE
                   GROUP BY i.allocated_grade ORDER BY i.allocated_grade""",
                (batch_no,)
            )
            defects = vastbase.query_all(
                """SELECT i.disposal_action, COUNT(*) AS cnt
                   FROM qms_inspection_result i
                   JOIN mes_cell_instance c ON c.cell_code = i.cell_code
                   WHERE c.batch_no = %s AND i.is_final = TRUE
                         AND i.disposal_action <> 'PASS'
                   GROUP BY i.disposal_action ORDER BY i.disposal_action""",
                (batch_no,)
            )
        else:
            grades = vastbase.query_all(
                """SELECT i.allocated_grade AS grade, COUNT(*) AS cnt,
                          ROUND(100.0*COUNT(*)/SUM(COUNT(*)) OVER (), 2) AS pct
                   FROM qms_inspection_result i
                   JOIN mes_cell_instance c ON c.cell_code = i.cell_code
                   WHERE i.is_final = TRUE
                   GROUP BY i.allocated_grade ORDER BY i.allocated_grade"""
            )
            defects = vastbase.query_all(
                """SELECT i.disposal_action, COUNT(*) AS cnt
                   FROM qms_inspection_result i
                   JOIN mes_cell_instance c ON c.cell_code = i.cell_code
                   WHERE i.is_final = TRUE AND i.disposal_action <> 'PASS'
                   GROUP BY i.disposal_action ORDER BY i.disposal_action"""
            )
        cabinets = DashboardService.cabinets()

        return {
            "generated_at": datetime.now().isoformat(timespec="seconds"),
            "scope": batch_no or "all",
            "grade_distribution": grades,
            "defect_summary": defects,
            "cabinet_status": cabinets
        }
