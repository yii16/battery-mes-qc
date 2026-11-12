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

from app.db.vastbase import vastbase


class DashboardService:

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
